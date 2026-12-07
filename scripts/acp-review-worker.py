#!/usr/bin/env python3
"""One confined ACP review turn for dispatch.sh engine "acp" (model gemini-4-neon).

Reads the review prompt on stdin, runs it through a confined `agy acp` server
over ACP (JSON-RPC on stdio), and prints the reviewer's message on stdout only
when every acceptance condition holds. On any failure it prints nothing on
stdout and exits non-zero, so dispatch writes no counted receipt.

Fail-closed conditions (each exits with its own status, none prints a review):
  64 usage, or the prompt lacks the exact reviewed diff it must carry
  69 launcher missing or not executable
  70 confinement probe did not pass
  71 push counts unavailable, or any count was nonzero before or after
  72 an API-key, cloud-project or AI-credit environment variable is set, or a
     seeded agent configuration file selects a metered authentication mode
  73 ACP protocol error, refusal, a stop reason other than end_turn, a review
     that does not end in the exact verdict line, or the model gemini-4-neon
     not advertised or not selected (session/set_model)
  74 fresh evidence for this attempt could not be persisted
  124 deadline expired

One deadline (--timeout, a finite positive number of seconds) covers the whole
command: reading the prompt, both push-count reads, the confinement probe and
the ACP turn. Each preflight subprocess gets at most the time that is left, and
every helper and the agent run in their own process group under a supervisor
that stops the group and every other descendant of this worker (bounded
SIGTERM, then SIGKILL), whether or not the launcher itself already exited.
Teardown may take up to about 12 s more. A nonfinite or nonpositive --timeout
is refused before anything starts.

Credential staging belongs to this worker. It creates one private staging
directory per run, hands the launcher a subdirectory for the probe and another
for the session, and deletes them after each step on success, error and timeout.
Staged sign-in material is discarded: nothing is ever copied back to the host.

Evidence is bound to this attempt. The worker writes it exclusively (an
existing file at the path is an error, so a stale file is never overwritten or
reused) and records the attempt id, the digest of the exact diff the prompt
carried, the digest of the review text it printed, the session that produced
that text and the identity of the launcher and `bb` binaries. If the evidence
cannot be persisted the run fails and prints no review. Same-user callers can
still edit every script and evidence file: these are procedural integrity
checks, not proof against a malicious caller running as the same account.

Push counts are measured with `bb push-notifications counts --thread
"$BB_THREAD_ID" --json` before the run and again after it. The result is the
invoking thread's {question, turn-end, error} counters. This worker spawns no
bb thread; it runs agy as a plain confined subprocess, so no push can come from
the run itself. The counters prove the invoking thread stayed quiet for the
duration; they cannot attribute a push from another source.

Permission requests from the agent are answered by an allowlist: a single
read-only shell command confined to the repository, or a rejection. The
repository is also mounted read-only by the launcher, so the allowlist is a
second layer, not the boundary.
"""
import argparse
import hashlib
import json
import math
import os
import re
import select
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time

EXIT_USAGE, EXIT_LAUNCHER, EXIT_PROBE, EXIT_PUSH, EXIT_CREDENTIAL, EXIT_PROTOCOL, EXIT_EVIDENCE, EXIT_TIMEOUT = 64, 69, 70, 71, 72, 73, 74, 124
SCHEMA = "clavain.acp-review-evidence.v1"
MODEL = "gemini-4-neon"
PUSH_KINDS = ("question", "turn-end", "error")
MAX_OUTPUT_BYTES = 2 * 1024 * 1024
# One agent line, or all unparsed bytes at once, may not exceed this. A larger
# buffer means the agent is not speaking line-delimited JSON-RPC.
MAX_BUFFER_BYTES = 8 * 1024 * 1024
MAX_PROMPT_BYTES = 16 * 1024 * 1024
TERM_GRACE, KILL_GRACE = 3.0, 3.0
BUNDLED_LAUNCHER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "confine-agy-review.sh")

# Subscription sign-in is the only accepted credential. A set variable of any of
# these shapes selects a metered API, a cloud project or AI credits: refuse.
CREDENTIAL_PREFIXES = ("GEMINI_", "GOOGLE_API", "GOOGLE_GENAI_", "GOOGLE_CLOUD_",
                       "GOOGLE_APPLICATION_", "VERTEX", "CLOUDSDK_", "AISTUDIO", "AI_STUDIO")
CREDENTIAL_SUBSTRINGS = ("AI_CREDIT", "AICREDIT")
AGENT_PREFIXES = ("AGY_", "ANTIGRAVITY_")
AGENT_SECRET_WORDS = ("KEY", "TOKEN", "CREDIT", "SECRET")


def credential_env_names(environ):
    """Names of set variables that select a metered API or credit environment."""
    hits = []
    for name in environ:
        up = name.upper()
        if (up.startswith(CREDENTIAL_PREFIXES) or any(s in up for s in CREDENTIAL_SUBSTRINGS)
                or (up.startswith(AGENT_PREFIXES) and any(w in up for w in AGENT_SECRET_WORDS))):
            hits.append(name)
    return sorted(hits)


# ---- seeded agent configuration: no metered authentication ----
# The launcher copies agy's own settings and state into the sandbox home. A
# setting there can select an API key, a cloud project or AI credits just as an
# environment variable can, so the staged copies are inspected before launch.
# Only a fixed category is ever reported: never a value, and never the key.
CONFIG_FILES = ("settings.json", "jetski_state.pbtxt")
CONFIG_MAX_BYTES = 1024 * 1024
CONFIG_KEY_CATEGORIES = (
    ("api-key", re.compile(r"api[-_ ]?key|apikey|gemini[-_ ]?api|use[-_ ]?gemini", re.I)),
    ("cloud-project", re.compile(r"vertex|google[-_ ]?cloud|cloud[-_ ]?project|gcp|service[-_ ]?account|aistudio|ai[-_ ]studio", re.I)),
    ("credit", re.compile(r"credit|billing|pay[-_ ]?as[-_ ]?you|paygo|metered", re.I)),
)
AUTH_KEY = re.compile(r"auth[-_ ]?type|selected[-_ ]?auth|auth[-_ ]?method|auth[-_ ]?mode|login[-_ ]?mode", re.I)
AUTH_VALUE_METERED = re.compile(r"api|key|vertex|credit|cloud|project|service|studio|bill|use[-_ ]?gemini", re.I)
CONFIG_VALUE = re.compile(r"api[-_ ]?key|vertex|ai[-_ ]?credits?|aistudio|ai[-_ ]studio|pay[-_ ]?as[-_ ]?you[-_ ]?go|metered|billing|"
                          r"AIza[0-9A-Za-z_-]{30,}|ya29\.[0-9A-Za-z_.-]{20,}", re.I)


def _config_json_problem(node):
    if isinstance(node, dict):
        for key, value in node.items():
            key = str(key)
            for category, pattern in CONFIG_KEY_CATEGORIES:
                if pattern.search(key):
                    return category
            if AUTH_KEY.search(key) and isinstance(value, str) and AUTH_VALUE_METERED.search(value):
                return "auth-selection"
            problem = _config_json_problem(value)
            if problem:
                return problem
    elif isinstance(node, list):
        for value in node:
            problem = _config_json_problem(value)
            if problem:
                return problem
    elif isinstance(node, str) and CONFIG_VALUE.search(node):
        return "key-material"
    return None


def config_problem(path):
    """Category of metered authentication a configuration file selects, or None."""
    try:
        if os.path.islink(path) or os.path.getsize(path) > CONFIG_MAX_BYTES:
            return "unscannable"
        with open(path, "rb") as handle:
            text = handle.read().decode("utf8", "replace")
    except OSError:
        return "unscannable"
    try:
        return _config_json_problem(json.loads(text))
    except ValueError:
        pass
    for category, pattern in CONFIG_KEY_CATEGORIES:
        if pattern.search(text):
            return category
    if re.search(r"auth[-_ ]?type|selected[-_ ]?auth|auth[-_ ]?method|auth[-_ ]?mode", text, re.I) and AUTH_VALUE_METERED.search(text):
        return "auth-selection"
    return "key-material" if CONFIG_VALUE.search(text) else None


def staged_config_problems(home):
    """[(relative path, category)] for the staged configuration under `home`."""
    base = os.path.join(home, ".gemini")
    found = []
    candidates = [os.path.join(base, "antigravity-cli", name) for name in CONFIG_FILES]
    config_dir = os.path.join(base, "config")
    for dirpath, dirnames, filenames in os.walk(config_dir):
        candidates.extend(os.path.join(dirpath, name) for name in filenames)
    for path in candidates:
        if os.path.lexists(path):
            problem = config_problem(path)
            if problem:
                found.append((os.path.relpath(path, home), problem))
    return found


class Refusal(Exception):
    def __init__(self, status, failure, message):
        super().__init__(message)
        self.status, self.failure, self.message = status, failure, message


# ---- permission allowlist: structured parsing, per-command option rules ----
SAFE = {"grep", "egrep", "fgrep", "rg", "cat", "sed", "head", "tail", "ls", "find", "wc", "nl",
        "diff", "sort", "uniq", "cut", "tr", "basename", "dirname", "file", "stat", "tree", "pwd"}
BAD = re.compile(r"[<>`&]|\$|\.\.|~|\s-fprint|\s-fls\b")
FIND_UNSAFE = {"-exec", "-execdir", "-ok", "-okdir", "-delete", "-fprint", "-fprint0", "-fprintf", "-fls",
               "-L", "-H", "-follow"}
SED_SCRIPT = re.compile(r"^\d+(,\d+)?p$")
OPERATORS = {"|", "||", "&&", ";"}
# Per command: short option letters refused anywhere in a combined short option
# (so `sort -uo out` is refused like `sort -o out`), and long option names
# refused together with every abbreviation of them (GNU getopt accepts `--out`).
# Options that follow symlinks are refused: the host cannot know where a link
# inside the sandbox resolves, so a repository symlink is never followed.
OPTION_RULES = {
    "grep": ("R", ("dereference-recursive",), "grep-option"),
    "egrep": ("R", ("dereference-recursive",), "grep-option"),
    "fgrep": ("R", ("dereference-recursive",), "grep-option"),
    "rg": ("Lz", ("follow", "search-zip", "hostname-bin", "pre", "pre-glob"), "rg-option"),
    "ls": ("LH", ("dereference", "dereference-command-line", "dereference-command-line-symlink-to-dir"), "ls-option"),
    "stat": ("L", ("dereference",), "stat-option"),
    "wc": ("", ("files0-from",), "wc-option"),
    "sort": ("oT", ("output", "compress-program", "temporary-directory", "files0-from"), "sort-output"),
    "diff": ("l", ("paginate",), "diff-option"),
    "tree": ("ol", ("output",), "tree-option"),
}
FILE_OPTIONS = {"-b", "-i", "--brief", "--mime", "--mime-type", "--mime-encoding", "--"}
CWD_KEYS = ("cwd", "workdir", "working_dir", "workingdir", "working_directory", "workingdirectory", "directory", "dir")
ENV_KEYS = ("env", "environment")
MAX_SYMLINK_HOPS = 16


def long_option_matches(token, names):
    if not token.startswith("--") or token == "--":
        return False
    stem = token[2:].split("=", 1)[0]
    return bool(stem) and any(name.startswith(stem) for name in names)


def short_cluster(token):
    return token[1:] if token.startswith("-") and not token.startswith("--") and len(token) > 1 else ""


def unquoted_glob(cmd):
    """True when the agent's shell would expand the command: a glob character
    (`*`, `?`, `[`) or a comma brace group outside quotes. The expansion yields
    names the host never saw, symlinks included. A literal `{}` (find) is fine."""
    bare, quote, escaped = [], None, False
    for ch in cmd:
        if escaped:
            escaped = False
            bare.append("Q")
        elif ch == "\\" and quote != "'":
            escaped = True
        elif quote:
            if ch == quote:
                quote = None
            bare.append("Q")
        elif ch in "'\"":
            quote = ch
            bare.append("Q")
        else:
            bare.append(ch)
    text = "".join(bare)
    return bool(re.search(r"[*?\[]|\{[^}]*,[^}]*\}", text))


def inside(path, project):
    root = project.rstrip("/")
    return path == project or path == root or path.startswith(root + "/")


def path_problem(value, project):
    """Reason `value` cannot be read as a repository path, or None.

    An absolute path must lie inside the repository. Components that exist on
    the host are resolved one by one, and a symlink is accepted only when its
    target is relative and stays inside the repository. Absolute targets and
    escaping targets are refused rather than judged: inside the sandbox the same
    text can name a different file (the staged home, the private tmp), so the
    host's view of a link target is not evidence of what the sandbox reads.
    """
    if not value:
        return None
    if value.startswith("/"):
        norm = os.path.normpath(value)
        if not inside(norm, project):
            return "abs-path"
        parts = [p for p in norm[len(project.rstrip("/")):].split("/") if p]
    else:
        parts = [p for p in value.split("/") if p]
    cur, hops = project, 0
    while parts:
        name = parts.pop(0)
        if name == ".":
            continue
        if name == "..":
            cur = os.path.dirname(cur)
            if not inside(cur, project):
                return "path-escape"
            continue
        nxt = os.path.join(cur, name)
        try:
            mode = os.lstat(nxt).st_mode
        except OSError:
            cur = nxt
            continue
        if stat.S_ISLNK(mode):
            hops += 1
            try:
                target = os.readlink(nxt)
            except OSError:
                return "symlink-unreadable"
            if hops > MAX_SYMLINK_HOPS:
                return "symlink-loop"
            if target.startswith("/"):
                return "symlink-absolute"
            parts = [p for p in target.split("/") if p] + parts
            continue
        cur = nxt
    return None


# Value-bearing short flags; every attached value is checked as an operand.
SHORT_VALUES = {"grep":"efmABCD", "egrep":"efmABCD", "fgrep":"efmABCD", "rg":"efgtrmABC", "head":"nc", "tail":"nc", "cut":"bcd", "sort":"ktS", "uniq":"fsw", "nl":"bdfhilnpsv", "diff":"ICDFLSWXx", "tree":"ILP", "ls":"IwT", "stat":"cf", "wc":"", "file":"fm"}

def token_path_candidates(token, command=""):
    """Parts of one argument that the command may open as a path."""
    if token.startswith("--"):
        value = token.split("=", 1)[1] if "=" in token else ""
        return [value] if value else []
    if token.startswith("-") and len(token) > 1:
        for i, letter in enumerate(token[1:], 1):
            if letter in SHORT_VALUES.get(command, ""):
                return [token[i+1:]] if token[i+1:] else []
        return [token[token.index("/"):]] if "/" in token else []
    return [token]


def command_allowed(cmd, project):
    """(allowed, reason) for one shell command string run in `project`."""
    if not isinstance(cmd, str) or not cmd.strip():
        return False, "no-command"
    if re.search(r"[\x00-\x08\x0a-\x1f\x7f]", cmd):
        return False, "control-character"
    if BAD.search(cmd.replace("&&", " ")):
        return False, "bad-token"
    if unquoted_glob(cmd):
        return False, "glob"
    try:
        lexer = shlex.shlex(cmd, posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        tokens = list(lexer)
    except ValueError:
        return False, "unparseable"
    segments, current = [], []
    for tok in tokens:
        if tok in OPERATORS:
            segments.append(current)
            current = []
        elif set(tok) <= set("();<>|&"):
            return False, "operator"
        else:
            current.append(tok)
    segments.append(current)
    for seg in segments:
        if not seg or seg[0] not in SAFE:
            return False, "command:" + (seg[0] if seg else "")
        name, rest = seg[0], seg[1:]
        if name == "find" and any(t in FIND_UNSAFE for t in rest):
            return False, "find-action"
        if name == "rg" and any(t.startswith("--pre") for t in rest):
            return False, "rg-preprocessor"
        if name in OPTION_RULES:
            letters, longs, reason = OPTION_RULES[name]
            for t in rest:
                if t == "--":
                    break
                if any(c in letters for c in short_cluster(t)) or long_option_matches(t, longs):
                    return False, reason
        if name == "file" and any(t.startswith("-") and t not in FILE_OPTIONS for t in rest):
            return False, "file-option"
        if name == "uniq":
            operands, ended, skip = [], False, False
            for token in rest:
                if skip:
                    skip = False
                    continue
                if not ended and token == "--":
                    ended = True
                elif not ended and token in ("-f", "-s", "-w"):
                    skip = True
                elif ended or not token.startswith("-"):
                    operands.append(token)
            if len(operands) > 1:
                return False, "uniq-output"
        if name == "sed":
            args = [t for t in rest if not t.startswith("-")]
            flags = [t for t in rest if t.startswith("-")]
            if any(f != "-n" for f in flags) or not args or not SED_SCRIPT.match(args[0]):
                return False, "sed-script"
        options_ended = False
        for t in rest:
            if t == "--" and not options_ended:
                options_ended = True
                continue
            for candidate in ([t] if options_ended else token_path_candidates(t, name)):
                problem = path_problem(candidate, project)
                if problem:
                    return False, problem
    return True, "ok"


def requested_command(params):
    tool = params.get("toolCall") if isinstance(params, dict) else None
    raw = tool.get("rawInput") if isinstance(tool, dict) else None
    if not isinstance(raw, dict):
        return None
    cmd = raw.get("command", raw.get("cmd"))
    if isinstance(cmd, list) and cmd and all(isinstance(x, str) for x in cmd):
        cmd = " ".join(shlex.quote(x) for x in cmd)
    return cmd if isinstance(cmd, str) else None


def request_problem(params, project):
    """Reason a permission request asks for more than a command in the repository.

    The command runs in the session's own working directory, the repository. A
    request that names another directory, any directory spelled differently, or
    an environment is refused, as is a touched location outside the repository.
    """
    tool = params.get("toolCall") if isinstance(params, dict) else None
    holders = [tool, tool.get("rawInput") if isinstance(tool, dict) else None]
    for holder in holders:
        if not isinstance(holder, dict):
            continue
        for key, value in holder.items():
            lowered = str(key).lower()
            if lowered in CWD_KEYS and value not in (None, project):
                return "cwd-request"
            if lowered in ENV_KEYS and value not in (None, {}, []):
                return "env-request"
    locations = tool.get("locations") if isinstance(tool, dict) else None
    for location in locations if isinstance(locations, list) else []:
        path = location.get("path") if isinstance(location, dict) else None
        if not isinstance(path, str) or not path.startswith("/") or path_problem(path, project):
            return "location-request"
    return None


def permission_outcome(params, project):
    """(response result, allowed bool, reason)."""
    options = params.get("options") if isinstance(params, dict) else None
    options = [o for o in options if isinstance(o, dict)] if isinstance(options, list) else []
    cmd = requested_command(params)
    if cmd is None:
        allowed, reason = False, "non-command"
    else:
        problem = ("tool-kind" if params.get("toolCall", {}).get("kind") != "execute" else request_problem(params, project))
        allowed, reason = (False, problem) if problem else command_allowed(cmd, project)
    wanted = "allow_once" if allowed else "reject_once"
    for option in options:
        if option.get("kind") == wanted and isinstance(option.get("optionId"), str):
            return {"outcome": {"outcome": "selected", "optionId": option["optionId"]}}, allowed, reason
    # allow_always is never chosen. Without a matching option, cancel.
    return {"outcome": {"outcome": "cancelled"}}, False, reason if not allowed else "no-allow-option"


# ---- supervision: every helper and the agent run in a group that is always torn down ----
def become_subreaper():
    """Linux: have orphaned descendants reparent to this worker, so teardown can
    find a helper that daemonized or started its own session."""
    try:
        import ctypes
        ctypes.CDLL(None, use_errno=True).prctl(36, 1, 0, 0, 0)  # PR_SET_CHILD_SUBREAPER
    except Exception:
        pass


def descendants():
    """PIDs of every live descendant of this process, read from /proc."""
    parents = {}
    try:
        names = os.listdir("/proc")
    except OSError:
        return []
    for name in names:
        if not name.isdigit():
            continue
        try:
            with open(f"/proc/{name}/stat", "rb") as handle:
                data = handle.read()
            parents[int(name)] = int(data[data.rindex(b")") + 2:].split()[1])
        except (OSError, ValueError, IndexError):
            continue
    found, frontier = [], [os.getpid()]
    while frontier:
        parent = frontier.pop()
        for pid, ppid in parents.items():
            if ppid == parent and pid not in found:
                found.append(pid)
                frontier.append(pid)
    return found


def reap_children():
    while True:
        try:
            pid, _ = os.waitpid(-1, os.WNOHANG)
        except ChildProcessError:
            return
        if pid == 0:
            return


def tree_alive(pgid):
    try:
        os.killpg(pgid, 0)
        return True
    except ProcessLookupError:
        pass
    except PermissionError:
        return True
    return bool(descendants())


def teardown(proc, term_grace=None, kill_grace=None):
    """Stop `proc`'s process group and every other descendant of this worker.

    Bounded SIGTERM, then bounded SIGKILL. It does not look at whether the
    leader already exited: a group outlives its leader, and a helper that left
    the group is still a descendant. Returns True when nothing remains.
    """
    pgid = proc.pid
    for sig, grace in ((signal.SIGTERM, TERM_GRACE if term_grace is None else term_grace),
                       (signal.SIGKILL, KILL_GRACE if kill_grace is None else kill_grace)):
        try:
            os.killpg(pgid, sig)
        except (ProcessLookupError, PermissionError):
            pass
        for pid in descendants():
            try:
                os.kill(pid, sig)
            except OSError:
                pass
        end = time.monotonic() + grace
        while True:
            reap_children()
            if not tree_alive(pgid):
                return True
            if time.monotonic() >= end:
                break
            time.sleep(0.05)
    reap_children()
    return not tree_alive(pgid)


MAX_HELPER_OUTPUT = 1024 * 1024


def run_helper(argv, deadline, cap, env=None):
    """Run one helper under the supervisor. Returns (returncode, stdout, stderr).

    Output is read until the helper itself exits: a descendant that keeps a pipe
    open never makes the worker wait for end-of-file. Raises
    subprocess.TimeoutExpired when `cap` (or the command deadline) runs out and
    OSError when the helper cannot start; the helper's whole tree is gone in
    every case.
    """
    proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            env=env, start_new_session=True)
    try:
        limit = time.monotonic() + budget(deadline, cap)
        streams = {proc.stdout: bytearray(), proc.stderr: bytearray()}
        for stream in streams:
            os.set_blocking(stream.fileno(), False)
        live = list(streams)

        def drain(only_buffered):
            for stream in list(live):
                while True:
                    if time.monotonic() >= limit:
                        raise subprocess.TimeoutExpired(argv, cap)
                    try:
                        data = os.read(stream.fileno(), 65536)
                    except BlockingIOError:
                        break
                    except OSError:
                        data = b""
                    if not data:
                        live.remove(stream)
                        break
                    if len(streams[stream]) < MAX_HELPER_OUTPUT:
                        streams[stream] += data[:MAX_HELPER_OUTPUT - len(streams[stream])]
                    if not only_buffered:
                        break

        while proc.poll() is None:
            remaining = limit - time.monotonic()
            if remaining <= 0:
                raise subprocess.TimeoutExpired(argv, cap)
            if live:
                ready, _, _ = select.select(live, [], [], min(remaining, 0.2))
                if ready:
                    drain(False)
            else:
                time.sleep(min(remaining, 0.05))
        drain(True)
        return proc.returncode, streams[proc.stdout].decode("utf8", "replace"), streams[proc.stderr].decode("utf8", "replace")
    finally:
        stopped = teardown(proc)
        proc.stdout.close()
        proc.stderr.close()
        if not stopped:
            raise Refusal(EXIT_PROTOCOL, "teardown_failed", "helper descendants survived teardown")


def rm_tree(path):
    """Delete a staging tree the sandbox may have made unreadable."""
    for dirpath, dirnames, _ in os.walk(path):
        for name in dirnames:
            full = os.path.join(dirpath, name)
            if not os.path.islink(full):
                try:
                    os.chmod(full, 0o700)
                except OSError:
                    pass
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass
    shutil.rmtree(path, ignore_errors=True)


class Staging:
    """Worker-owned credential staging. The launcher is given a fresh empty
    subdirectory per step and writes sign-in copies only inside it; every step's
    directory is deleted when the step ends, and the root on any exit."""

    def __init__(self):
        self.root = tempfile.mkdtemp(prefix="clavain-acp-stage.")
        self.count = 0

    def new(self):
        self.count += 1
        path = os.path.join(self.root, f"step{self.count}")
        os.mkdir(path, 0o700)
        return path

    def discard(self, path=None):
        rm_tree(path or self.root)


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def sha256_file(path):
    try:
        digest = hashlib.sha256()
        with open(path, "rb") as handle:
            for block in iter(lambda: handle.read(1 << 16), b""):
                digest.update(block)
        return digest.hexdigest()
    except OSError:
        return None


def binary_identity(path):
    real = os.path.realpath(path) if path else None
    return {"path": real, "sha256": sha256_file(real) if real else None}


def runtime_pin_file():
    return os.environ.get("CLAVAIN_ACP_RUNTIME_PINS", os.path.join(os.environ.get("XDG_CONFIG_HOME", os.path.expanduser("~/.config")), "clavain", "acp-runtime-pins.json"))


def read_runtime_pins():
    try:
        with open(runtime_pin_file()) as f:
            pins = json.load(f)
        return pins if pins.get("schema_version") == 1 else {}
    except (OSError, ValueError, TypeError, AttributeError):
        return {}


def pinned_runtime_path(name):
    binaries = read_runtime_pins().get("binaries", {})
    value = binaries.get(name, {}) if isinstance(binaries, dict) else {}
    path = value.get("path") if isinstance(value, dict) else None
    return path if isinstance(path, str) and os.path.isabs(path) and os.path.realpath(path) == path else None


def runtime_recognized(evidence, approved=None):
    """Procedural operator recognition only, never inferred from PATH."""
    try:
        if evidence.get("runtime_overrides"):
            return False
        pins = read_runtime_pins() if approved is None else {}
        if approved is None:
            ruling = pins.get("network_scope_ruling")
            if (pins.get("diagnostic", False) or not isinstance(ruling, dict)
                    or ruling.get("scope") != "host-shared-network"
                    or not isinstance(ruling.get("ruling_id"), str) or not ruling["ruling_id"].strip()):
                return False
            approved = [pins["binaries"]]
        probe, session, bb = evidence["confinement_binaries"], evidence["session_binaries"], evidence["bb"]
        if not probe or probe != session:
            return False
        runtime = {k: {"path": probe[k], "sha256": probe[k+"_sha256"]} for k in ("agy", "bwrap")}
        runtime["bb"] = bb
        if any(binary_identity(v["path"]) != v for v in runtime.values()):
            return False
        return runtime in approved
    except (KeyError, ValueError, TypeError, OSError):
        return False


def parse_runtime_info(text):
    info = {}
    for line in text.splitlines():
        match = INFO_LINE.match(line)
        if match:
            info = dict(pair.split("=", 1) for pair in match.group(1).split() if "=" in pair)
    return {k: info[k] for k in INFO_KEYS if k in info}


# ---- bb push counts ----
def budget(deadline, cap):
    """Seconds a bounded step may use: its own cap, or less if the command deadline is nearer."""
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise Refusal(EXIT_TIMEOUT, "timeout", "deadline expired")
    return min(cap, remaining)


def push_counts(bb, thread, deadline=None):
    deadline = time.monotonic() + 30 if deadline is None else deadline
    try:
        code, out, _ = run_helper([bb, "push-notifications", "counts", "--thread", thread, "--json"], deadline, 30)
    except (OSError, subprocess.SubprocessError) as error:
        if time.monotonic() >= deadline:
            raise Refusal(EXIT_TIMEOUT, "timeout", "deadline expired")
        raise Refusal(EXIT_PUSH, "push_count_unavailable", f"cannot read push counts: {type(error).__name__}")
    try:
        data = json.loads(out) if code == 0 else None
    except ValueError:
        data = None
    if not isinstance(data, dict):
        raise Refusal(EXIT_PUSH, "push_count_unavailable", "push counts unreadable")
    counts = {}
    for kind in PUSH_KINDS:
        value = data.get(kind)
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise Refusal(EXIT_PUSH, "push_count_unavailable", f"push count '{kind}' missing or malformed")
        counts[kind] = value
    return counts


def require_quiet(counts, when):
    if any(counts.values()):
        raise Refusal(EXIT_PUSH, "push_count_nonzero", f"nonzero push counts {when}: " + json.dumps(counts, sort_keys=True))


def minimal_env():
    env = {k: os.environ[k] for k in ("PATH", "HOME", "USER", "LOGNAME", "LANG", "TMPDIR") if k in os.environ}
    env.update({k: v for k, v in os.environ.items() if k.startswith("CLAVAIN_ACP_")})
    env["CLAVAIN_ACP_RUNTIME_PINS"] = runtime_pin_file()
    return env


INFO_LINE = re.compile(r"^CONFINE-INFO: (.*)$")
INFO_KEYS = ("bwrap", "bwrap_sha256", "agy", "agy_sha256")


def probe_confinement(launcher, project, staging, deadline=None):
    """Run the launcher's probe in its own staging directory (discarded after).
    Returns the binaries the launcher reports it used; the report is
    informational, the launcher is trusted to tell the truth."""
    deadline = time.monotonic() + 60 if deadline is None else deadline
    stage = staging.new()
    try:
        code, out, _ = run_helper([launcher, "--workspace", project, "--staging", stage, "--probe"], deadline, 60,
                                  env=minimal_env())
    except (OSError, subprocess.SubprocessError) as error:
        if time.monotonic() >= deadline:
            raise Refusal(EXIT_TIMEOUT, "timeout", "deadline expired")
        raise Refusal(EXIT_PROBE, "confinement_probe_failed", f"confinement probe could not run: {type(error).__name__}")
    finally:
        staging.discard(stage)
    lines = [l for l in out.splitlines() if l.strip()]
    if code != 0 or not lines or lines[-1].strip() != "CONFINE-PROBE: PASS":
        raise Refusal(EXIT_PROBE, "confinement_probe_failed", "confinement probe did not pass")
    info = {}
    for line in lines:
        found = INFO_LINE.match(line)
        if found:
            for pair in found.group(1).split():
                key, _, value = pair.partition("=")
                if key in INFO_KEYS and value:
                    info[key] = value
    return info


def read_prompt(deadline, fd=0):
    """Read the whole prompt from stdin: bounded in size and by the deadline. Bytes."""
    chunks, size = [], 0
    while True:
        ready, _, _ = select.select([fd], [], [], budget(deadline, 1.0))
        if not ready:
            continue
        chunk = os.read(fd, 65536)
        if not chunk:
            break
        size += len(chunk)
        if size > MAX_PROMPT_BYTES:
            raise Refusal(EXIT_USAGE, "terminal_configuration", "prompt is too large")
        chunks.append(chunk)
    return b"".join(chunks)


# ---- the exact reviewed diff the prompt must carry ----
DIFF_HEADER = re.compile(rb"^EXACT-DIFF-BEGIN repo=(\S+) pr=(\d+) base=([0-9a-f]{40}) head=([0-9a-f]{40}) "
                         rb"sha256=([0-9a-f]{64}) bytes=(\d+)\n", re.M)


def verify_diff_block(raw, expected_sha256):
    """The prompt must carry exactly one exact-diff block whose bytes hash to
    `expected_sha256`. Returns the block's byte count."""
    headers = list(DIFF_HEADER.finditer(raw))
    if len(headers) != 1:
        raise Refusal(EXIT_USAGE, "review_diff_missing", "the prompt must carry exactly one exact-diff block")
    found = headers[0]
    size, start = int(found.group(6)), found.end()
    body = raw[start:start + size]
    trailer = b"EXACT-DIFF-END sha256=" + found.group(5) + b"\n"
    if (size <= 0 or len(body) != size or not body.endswith(b"\n") or raw[start + size:start + size + len(trailer)] != trailer
            or found.group(5).decode() != expected_sha256 or sha256_bytes(body) != expected_sha256):
        raise Refusal(EXIT_USAGE, "review_diff_mismatch", "the exact-diff block does not match the reviewed digest")
    outside = raw[:found.start()] + raw[start + size + len(trailer):]
    if DIFF_HEADER.search(outside):
        raise Refusal(EXIT_USAGE, "review_diff_mismatch", "a second exact-diff header sits outside the verified block")
    return size


# ---- the review text: only this session's chunks, only during its prompt ----
VERDICT_LINE = re.compile(r"VERDICT: (PASS|PASS WITH NOTES|FAIL)")
ANY_VERDICT = re.compile(r"\s*\**\s*verdict\s*:", re.I)


def final_review(raw):
    """Validate and return the review text as emitted.

    No separator is ever added between chunks. The last non-blank line must be
    exactly `VERDICT: PASS`, `VERDICT: PASS WITH NOTES` or `VERDICT: FAIL`
    (no alias, no markup, no trailing text), the line before it must be a truly
    empty one, and no verdict line may open the review.
    """
    if not raw.strip():
        raise Refusal(EXIT_PROTOCOL, "acp_empty_review", "agent returned no review text for the prompted session")
    text = raw if raw.endswith("\n") else raw + "\n"
    lines = text.rstrip("\n").split("\n")
    if len(lines) < 2 or lines[-2] != "" or not VERDICT_LINE.fullmatch(lines[-1]) or ANY_VERDICT.match(lines[0]):
        raise Refusal(EXIT_PROTOCOL, "acp_verdict_format",
                      "review must end with an empty line and then exactly VERDICT: PASS, PASS WITH NOTES or FAIL")
    return text


def validate_model_state(value, require=False, session_id=None):
    """Reject explicit contradictory state; empty ACP acknowledgements carry no state."""
    if not isinstance(value, dict):
        raise Refusal(EXIT_PROTOCOL, "model_selection_failed", "malformed model acknowledgement")
    if session_id is not None and "sessionId" in value and value["sessionId"] != session_id:
        raise Refusal(EXIT_PROTOCOL, "model_selection_failed", "model state names a different session")
    positive = False
    for key in ("currentModelId", "modelId", "model_id"):
        positive = positive or value.get(key) == MODEL
        if key in value and value[key] != MODEL:
            raise Refusal(EXIT_PROTOCOL, "model_selection_failed", "agent reports a different selected model")
    for key in ("models", "model", "state"):
        if isinstance(value.get(key), dict):
            positive = validate_model_state(value[key], session_id=session_id) or positive
    if require and not positive:
        raise Refusal(EXIT_PROTOCOL, "model_selection_failed", "agent has not positively confirmed the requested model")
    return positive


# ---- ACP session ----
class Session:
    def __init__(self, launcher, project, stage, deadline, errlog):
        self.project, self.deadline, self.buf = project, deadline, b""
        self.proc = subprocess.Popen([launcher, "--workspace", project, "--staging", stage, "--", "acp", "--disable-telemetry"],
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                     env=minimal_env(), start_new_session=True)
        os.set_blocking(self.proc.stdout.fileno(), False)
        os.set_blocking(self.proc.stdin.fileno(), False)
        os.set_blocking(self.proc.stderr.fileno(), False)
        self.stderr_log, self.stderr_size = errlog, 0
        self.next_id = 0
        self.chunks, self.turn_sid = [], None
        self.approved = self.denied = 0
        self.size = 0
        self.model_selection = None
        self.prompt_session_id = None

    def drain_stderr(self):
        try:
            chunk = os.read(self.proc.stderr.fileno(), 65536)
        except BlockingIOError:
            return False
        if not chunk:
            return False
        self.stderr_size += len(chunk)
        if self.stderr_size > MAX_STDERR:
            raise Refusal(EXIT_PROTOCOL, "stderr_too_large", "agent stderr exceeds capture limit")
        self.stderr_log.write(chunk)
        return True

    def send(self, obj):
        """Write one request without ever blocking past the deadline.

        stdin is nonblocking: bytes go out only when select() says the pipe has
        room, and while a write is pending the agent's output is drained into the
        bounded buffer, so neither side can stall the other.
        """
        data = memoryview((json.dumps(obj) + "\n").encode())
        while len(data):
            data = data[self.pump(data[:65536]):]

    def pump(self, outgoing=None):
        """Wait once (bounded by the deadline); read what arrived and, when
        `outgoing` is given, write what the agent will take. Returns bytes written."""
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise Refusal(EXIT_TIMEOUT, "timeout", "deadline expired")
        writers = [self.proc.stdin] if outgoing is not None else []
        readers = [self.proc.stdout] + ([self.proc.stderr] if self.proc.stderr is not None else [])
        ready, can_write, _ = select.select(readers, writers, [], min(remaining, 1.0))
        if self.proc.stderr in ready:
            self.drain_stderr()
        if self.proc.stdout in ready:
            chunk = os.read(self.proc.stdout.fileno(), 65536)
            if not chunk:
                raise Refusal(EXIT_PROTOCOL, "acp_protocol_error", "agent exited before finishing the turn")
            self.buf += chunk
            if len(self.buf) > MAX_BUFFER_BYTES:
                raise Refusal(EXIT_PROTOCOL, "acp_message_too_large", "agent message exceeds the protocol buffer limit")
        elif outgoing is None and self.proc.poll() is not None and b"\n" not in self.buf:
            raise Refusal(EXIT_PROTOCOL, "acp_protocol_error", "agent exited before finishing the turn")
        if not can_write:
            return 0
        try:
            return os.write(self.proc.stdin.fileno(), outgoing)
        except BlockingIOError:
            return 0
        except OSError:
            raise Refusal(EXIT_PROTOCOL, "acp_protocol_error", "agent closed its input")

    def request(self, method, params, failure="acp_protocol_error"):
        self.next_id += 1
        rid = self.next_id
        self.send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
        while True:
            msg = self.read()
            if msg.get("id") == rid and "method" not in msg:
                if "error" in msg:
                    raise Refusal(EXIT_PROTOCOL, failure, f"{method} failed")
                result = msg.get("result", False)
                if result is not None and not isinstance(result, dict):
                    # No result at all, or one that is not an object, is not a success.
                    raise Refusal(EXIT_PROTOCOL, failure, f"{method} returned no result object")
                return result or {}
            self.handle(msg)

    def read(self):
        while True:
            if b"\n" in self.buf:
                line, self.buf = self.buf.split(b"\n", 1)
                if not line.strip():
                    continue
                try:
                    msg = json.loads(line)
                except ValueError:
                    raise Refusal(EXIT_PROTOCOL, "acp_protocol_error", "malformed agent message")
                if not isinstance(msg, dict):
                    raise Refusal(EXIT_PROTOCOL, "acp_protocol_error", "malformed agent message")
                return msg
            self.pump()

    def handle(self, msg):
        method = msg.get("method")
        if method == "session/update":
            params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
            update = params.get("update") if isinstance(params.get("update"), dict) else {}
            if params.get("sessionId") == getattr(self, "selected_sid", None) and update.get("sessionUpdate") in ("current_model_update", "model_update", "model_state_update"):
                self.model_state_confirmed = validate_model_state(update, require=True, session_id=self.selected_sid)
            # Review text counts only while the selected session's prompt request
            # is outstanding: chunks from initialization, model selection, after
            # the response or from any other session never reach the review.
            if (update.get("sessionUpdate") == "agent_message_chunk" and self.turn_sid is not None
                    and params.get("sessionId") == self.turn_sid):
                content = update.get("content") if isinstance(update.get("content"), dict) else {}
                if content.get("type") == "text" and isinstance(content.get("text"), str):
                    text = content["text"]
                    self.size += len(text.encode())
                    if self.size > MAX_OUTPUT_BYTES:
                        raise Refusal(EXIT_PROTOCOL, "output_too_large", "review output too large")
                    self.chunks.append(text)
        elif method == "session/request_permission" and "id" in msg:
            params = msg.get("params") or {}
            if not self.turn_sid or params.get("sessionId") != self.turn_sid:
                result, allowed = {"outcome": {"outcome": "cancelled"}}, False
            else:
                result, allowed, _ = permission_outcome(params, self.project)
            self.approved += allowed
            self.denied += not allowed
            self.send({"jsonrpc": "2.0", "id": msg["id"], "result": result})
        elif "id" in msg and method:
            # No filesystem, terminal or other client capability was advertised.
            self.send({"jsonrpc": "2.0", "id": msg["id"], "error": {"code": -32601, "message": "method not found"}})

    def select_model(self, session, sid):
        """Select MODEL on the wire (ACP session/set_model) before any prompt.

        The agent starts on its own default model. The reviewer identity is only
        true if the session was explicitly switched, so a model that is not
        advertised, advertised metadata that is missing or malformed, or a
        selection the agent refuses all fail closed before session/prompt.
        """
        models = session.get("models")
        offered = models.get("availableModels") if isinstance(models, dict) else None
        if not isinstance(offered, list):
            raise Refusal(EXIT_PROTOCOL, "model_unavailable", "agent advertised no model list; cannot select " + MODEL)
        ids = [m.get("modelId") for m in offered if isinstance(m, dict) and isinstance(m.get("modelId"), str)]
        if MODEL not in ids:
            raise Refusal(EXIT_PROTOCOL, "model_unavailable", f"agent does not offer {MODEL}")
        default = models.get("currentModelId")
        self.selected_sid = sid
        self.model_state_confirmed = False
        ack = self.request("session/set_model", {"sessionId": sid, "modelId": MODEL}, failure="model_selection_failed")
        if "sessionId" in ack and ack["sessionId"] != sid:
            raise Refusal(EXIT_PROTOCOL, "model_selection_failed", "model acknowledgement names a different session")
        positive = validate_model_state(ack, session_id=sid)
        if not positive and not self.model_state_confirmed:
            raise Refusal(EXIT_PROTOCOL, "model_selection_failed", "model selection has no positive state confirmation")
        self.model_selection = {"method": "session/set_model", "session_id": sid, "model_id": MODEL,
                                "default_model_id": default if isinstance(default, str) else None,
                                "available_model_ids": sorted(ids), "confirmed": True}

    def review(self, prompt):
        init = self.request("initialize", {"protocolVersion": 1, "clientCapabilities": {
            "fs": {"readTextFile": False, "writeTextFile": False}, "terminal": False}})
        if not isinstance(init, dict):
            raise Refusal(EXIT_PROTOCOL, "acp_protocol_error", "bad initialize result")
        session = self.request("session/new", {"cwd": self.project, "mcpServers": []})
        sid = session.get("sessionId")
        if not isinstance(sid, str) or not sid:
            raise Refusal(EXIT_PROTOCOL, "acp_protocol_error", "no session id")
        self.select_model(session, sid)
        self.turn_sid = sid
        try:
            result = self.request("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": prompt}]})
        finally:
            self.turn_sid = None
        self.prompt_session_id = sid
        stop = result.get("stopReason")
        if stop != "end_turn":
            raise Refusal(EXIT_PROTOCOL, "acp_stop_reason", f"stop reason '{stop}' is not end_turn")
        return final_review("".join(self.chunks)), stop

    def close(self):
        stopped = teardown(self.proc)
        try:
            if stopped and hasattr(self, "stderr_log"):
                while self.drain_stderr():
                    pass
        finally:
            for stream in (self.proc.stdin, self.proc.stdout, getattr(self.proc, "stderr", None)):
                if stream is not None:
                    try:
                        stream.close()
                    except OSError:
                        pass
        if not stopped:
            raise Refusal(EXIT_PROTOCOL, "teardown_failed", "agent descendants survived teardown")



MAX_STDERR = 131072


def emit_review(text, deadline, fd=1):
    data = memoryview(text.encode("utf8"))
    os.set_blocking(fd, False)
    while data:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise Refusal(EXIT_TIMEOUT, "timeout", "deadline expired writing review output")
        _, writable, _ = select.select([], [fd], [], min(remaining, 0.1))
        if writable:
            try:
                data = data[os.write(fd, data[:65536]):]
            except BlockingIOError:
                pass


def write_evidence(path, value, replace=False, sync=True):
    """Create `path` exclusively with the evidence. Anything already there (a stale
    file, a planted link) is an error, never overwritten and never reused."""
    directory = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=".acp-evidence.")
    try:
        with os.fdopen(fd, "w", encoding="utf8") as handle:
            handle.write(json.dumps(value, sort_keys=True) + "\n")
            handle.flush()
            if sync:
                os.fsync(handle.fileno())
        os.chmod(tmp, 0o600)
        if replace:
            os.replace(tmp, path)
        else:
            os.link(tmp, path)
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass


def run(args):
    become_subreaper()
    deadline = time.monotonic() + args.timeout
    started = time.time()
    evidence = {"schema": SCHEMA, "engine": "acp", "model": args.model, "outcome": "error",
                "failure_class": "unknown", "attempt_id": args.attempt_id, "diff_sha256": args.diff_sha256,
                "diff_bytes": None, "review_sha256": None, "prompt_session_id": None,
                "launcher": None, "bb": None, "confinement_binaries": None,
                "runtime_overrides": [name for name in ("CLAVAIN_ACP_AGY", "CLAVAIN_ACP_AGY_HOME") if name in os.environ],
                "confinement_probe": "not_run",
                "push_counts_before": None, "push_counts_after": None,
                "stop_reason": None, "model_selection": None, "approvals": {"approved": 0, "denied": 0},
                "started_at": started}
    review, session, errlog, staging, written = None, None, None, None, False

    def interrupted(signum, _frame):
        raise Refusal(128 + signum, "interrupted", f"interrupted by signal {signum}")

    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, interrupted)
    try:
        if args.model != MODEL:
            raise Refusal(EXIT_USAGE, "terminal_configuration", f"engine acp runs only {MODEL}")
        hits = credential_env_names(os.environ)
        if hits:
            raise Refusal(EXIT_CREDENTIAL, "credential_environment",
                          "subscription sign-in only; refusing credential environment variable(s): " + ", ".join(hits))
        launcher, project = args.launcher, os.path.realpath(args.project)
        if not (launcher and os.path.isabs(launcher) and os.path.isfile(launcher) and os.access(launcher, os.X_OK)):
            raise Refusal(EXIT_LAUNCHER, "launcher_missing", "confined launcher is missing or not executable")
        evidence["launcher"] = dict(binary_identity(launcher),
                                    bundled=os.path.realpath(launcher) == os.path.realpath(BUNDLED_LAUNCHER))
        if not os.path.isdir(project):
            raise Refusal(EXIT_USAGE, "terminal_configuration", "project directory is not a directory")
        # Staging cleanup is armed before anything can be copied into it.
        staging = Staging()
        raw_prompt = read_prompt(deadline)
        if not raw_prompt.strip():
            raise Refusal(EXIT_USAGE, "terminal_configuration", "empty prompt")
        evidence["diff_bytes"] = verify_diff_block(raw_prompt, args.diff_sha256)
        try:
            prompt = raw_prompt.decode("utf8")
        except UnicodeDecodeError:
            raise Refusal(EXIT_USAGE, "terminal_configuration", "prompt is not valid UTF-8")
        thread = os.environ.get("BB_THREAD_ID", "")
        if not thread:
            raise Refusal(EXIT_PUSH, "push_count_unavailable", "BB_THREAD_ID is not set; push counts cannot be measured")
        bb = pinned_runtime_path("bb") or shutil.which("bb")
        if not bb:
            raise Refusal(EXIT_PUSH, "push_count_unavailable", "bb was not found on PATH; push counts cannot be measured")
        evidence["bb"] = binary_identity(bb)
        evidence["push_counts_before"] = push_counts(bb, thread, deadline)
        require_quiet(evidence["push_counts_before"], "before the run")
        evidence["confinement_binaries"] = probe_confinement(launcher, project, staging, deadline) or None
        evidence["confinement_probe"] = "pass"
        errlog = tempfile.TemporaryFile()
        session_stage = staging.new()
        session = Session(launcher, project, session_stage, deadline, errlog)
        try:
            review, evidence["stop_reason"] = session.review(prompt)
        finally:
            evidence["model_selection"] = session.model_selection
        evidence["prompt_session_id"] = session.prompt_session_id
        evidence["approvals"] = {"approved": session.approved, "denied": session.denied}
        closing, session = session, None
        closing.close()
        errlog.seek(0)
        evidence["session_binaries"] = parse_runtime_info(errlog.read(MAX_STDERR).decode("utf8", "replace"))
        probe_info = evidence["confinement_binaries"]
        if probe_info and evidence["session_binaries"] != probe_info:
            raise Refusal(EXIT_PROTOCOL, "runtime_changed", "session runtime differs from confinement probe")
        if binary_identity(bb) != evidence["bb"]:
            raise Refusal(EXIT_PROTOCOL, "runtime_changed", "counter runtime changed during review")
        evidence["runtime_recognized"] = runtime_recognized(evidence)
        staging.discard(session_stage)
        evidence["push_counts_after"] = push_counts(bb, thread, deadline)
        require_quiet(evidence["push_counts_after"], "after the run")
        evidence.update(outcome="ok", failure_class=None, review_sha256=sha256_bytes(review.encode("utf8")),
                        ended_at=time.time())
        try:
            write_evidence(args.evidence, evidence)
            written = True
        except OSError as error:
            raise Refusal(EXIT_EVIDENCE, "evidence_unwritable",
                          f"cannot persist fresh evidence for this attempt: {type(error).__name__}")
        emit_review(review, deadline)
        return 0, None
    except Refusal as refusal:
        evidence.update(outcome="error", failure_class=refusal.failure, review_sha256=None)
        print(f"acp-review-worker: {refusal.message}", file=sys.stderr)
        if session is not None:
            evidence["approvals"] = {"approved": session.approved, "denied": session.denied}
            if errlog is not None:
                errlog.seek(0)
                tail = errlog.read(MAX_STDERR)[-2000:].decode("utf8", "replace").strip()
                if tail:
                    print("acp-review-worker: agent stderr tail:\n" + tail, file=sys.stderr)
        return refusal.status, None
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        # Teardown must finish: later signals are ignored until it has.
        for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            signal.signal(sig, signal.SIG_IGN)
        try:
            if session is not None:
                closing, session = session, None
                try:
                    closing.close()
                except Refusal as cleanup_error:
                    evidence["cleanup_failure_class"] = cleanup_error.failure
                    if evidence.get("failure_class") in (None, "unknown"):
                        evidence.update(outcome="error", failure_class=cleanup_error.failure)
        finally:
            try:
                if staging is not None:
                    staging.discard()
            finally:
                if errlog is not None:
                    errlog.close()
        if not written or evidence["outcome"] != "ok":
            evidence["ended_at"] = time.time()
            if evidence["outcome"] == "ok":
                evidence.update(outcome="error", failure_class="evidence_unwritable", review_sha256=None)
            try:
                write_evidence(args.evidence, evidence, replace=written, sync=False)
            except OSError as error:
                print(f"acp-review-worker: cannot write evidence: {error}", file=sys.stderr)


def finite_positive(text):
    try:
        value = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a number: {text!r}")
    if not math.isfinite(value) or value <= 0:
        raise argparse.ArgumentTypeError(f"must be a finite number of seconds above zero: {text!r}")
    return value


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--runtime-path", choices=("agy", "bwrap", "bb"))
    parser.add_argument("--check-runtime-evidence")
    parser.add_argument("--check-env", action="store_true", help="exit 72 when a credential environment variable is set")
    parser.add_argument("--check-config", metavar="STAGED_HOME",
                        help="exit 72 when the staged agent configuration under this home selects metered authentication")
    parser.add_argument("--launcher")
    parser.add_argument("--project")
    parser.add_argument("--model", default=MODEL)
    parser.add_argument("--evidence")
    parser.add_argument("--attempt-id")
    parser.add_argument("--diff-sha256")
    parser.add_argument("--timeout", type=finite_positive, default=1200)
    args = parser.parse_args(argv)
    if args.runtime_path:
        path = pinned_runtime_path(args.runtime_path)
        if path:
            print(path)
        return 0
    if args.check_runtime_evidence:
        try:
            with open(args.check_runtime_evidence) as f:
                return 0 if runtime_recognized(json.load(f)) else 1
        except (OSError, ValueError):
            return 1
    if args.check_env:
        hits = credential_env_names(os.environ)
        if hits:
            print("subscription sign-in only; refusing credential environment variable(s): " + ", ".join(hits), file=sys.stderr)
            return EXIT_CREDENTIAL
        return 0
    if args.check_config:
        found = staged_config_problems(args.check_config)
        for relative, category in found:
            print(f"subscription sign-in only; refusing metered authentication setting ({category}) in {relative}", file=sys.stderr)
        return EXIT_CREDENTIAL if found else 0
    if not args.project:
        parser.error("--project is required")
    if not args.evidence:
        parser.error("--evidence is required: a review without attempt evidence is never counted")
    if not args.attempt_id or not re.fullmatch(r"[A-Za-z0-9._-]{1,128}", args.attempt_id):
        parser.error("--attempt-id is required (letters, digits, . _ -)")
    if not args.diff_sha256 or not re.fullmatch(r"[0-9a-f]{64}", args.diff_sha256):
        parser.error("--diff-sha256 is required (64 lowercase hex digits)")
    def alarm_timeout(_signal, _frame):
        raise Refusal(EXIT_TIMEOUT, "timeout", "whole-worker deadline expired")
    signal.signal(signal.SIGALRM, alarm_timeout)
    signal.setitimer(signal.ITIMER_REAL, args.timeout)
    try:
        status, _ = run(args)
        return status
    except Refusal as refusal:
        print("acp-review-worker: " + refusal.message, file=sys.stderr)
        return refusal.status
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)


if __name__ == "__main__":
    sys.exit(main())
