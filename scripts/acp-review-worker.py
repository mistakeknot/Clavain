#!/usr/bin/env python3
"""One confined ACP review turn for dispatch.sh engine "acp" (model gemini-4-neon).

Reads the review prompt on stdin, runs it through a confined `agy acp` server
over ACP (JSON-RPC on stdio), and prints the reviewer's message on stdout only
when every acceptance condition holds. On any failure it prints nothing on
stdout and exits non-zero, so dispatch writes no counted receipt.

Fail-closed conditions (each exits with its own status, none prints a review):
  69 launcher missing or not executable
  70 confinement probe did not pass
  71 push counts unavailable, or any count was nonzero before or after
  72 an API-key, cloud-project or AI-credit environment variable is set
  73 ACP protocol error, refusal, or a stop reason other than end_turn
  124 deadline expired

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
import json
import os
import re
import select
import shlex
import signal
import subprocess
import sys
import tempfile
import time

EXIT_USAGE, EXIT_LAUNCHER, EXIT_PROBE, EXIT_PUSH, EXIT_CREDENTIAL, EXIT_PROTOCOL, EXIT_TIMEOUT = 64, 69, 70, 71, 72, 73, 124
SCHEMA = "clavain.acp-review-evidence.v1"
MODEL = "gemini-4-neon"
PUSH_KINDS = ("question", "turn-end", "error")
MAX_OUTPUT_BYTES = 2 * 1024 * 1024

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


class Refusal(Exception):
    def __init__(self, status, failure, message):
        super().__init__(message)
        self.status, self.failure, self.message = status, failure, message


# ---- permission allowlist (port of the proven approver, with its gaps closed) ----
SAFE = {"grep", "egrep", "fgrep", "rg", "cat", "sed", "head", "tail", "ls", "find", "wc", "nl",
        "diff", "sort", "uniq", "cut", "tr", "basename", "dirname", "file", "stat", "tree", "pwd"}
BAD = re.compile(r"[<>`&]|\$|\.\.|~|\s-fprint|\s-fls\b")
FIND_UNSAFE = {"-exec", "-execdir", "-ok", "-okdir", "-delete", "-fprint", "-fprint0", "-fprintf", "-fls"}
SED_SCRIPT = re.compile(r"^\d+(,\d+)?p$")
OPERATORS = {"|", "||", "&&", ";"}


def command_allowed(cmd, project):
    """(allowed, reason) for one shell command string."""
    if not isinstance(cmd, str) or not cmd.strip():
        return False, "no-command"
    if re.search(r"[\x00-\x08\x0a-\x1f\x7f]", cmd):
        return False, "control-character"
    if BAD.search(cmd.replace("&&", " ")):
        return False, "bad-token"
    for m in re.finditer(r"(?:^|[\s'\"=])(/[^\s'\"]*)", cmd):
        path = m.group(1)
        if not (path == project or path.startswith(project.rstrip("/") + "/")) and os.path.lexists(path):
            return False, "abs-path"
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
        elif set(tok) <= set("();<>|&") :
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
        if name == "sort" and any(t in ("-o", "--output") or t.startswith("--output=") for t in rest):
            return False, "sort-output"
        if name == "sed":
            args = [t for t in rest if not t.startswith("-")]
            flags = [t for t in rest if t.startswith("-")]
            if any(f != "-n" for f in flags) or not args or not SED_SCRIPT.match(args[0]):
                return False, "sed-script"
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


def permission_outcome(params, project):
    """(response result, allowed bool, reason)."""
    options = params.get("options") if isinstance(params, dict) else None
    options = [o for o in options if isinstance(o, dict)] if isinstance(options, list) else []
    cmd = requested_command(params)
    allowed, reason = command_allowed(cmd, project) if cmd is not None else (False, "non-command")
    wanted = "allow_once" if allowed else "reject_once"
    for option in options:
        if option.get("kind") == wanted and isinstance(option.get("optionId"), str):
            return {"outcome": {"outcome": "selected", "optionId": option["optionId"]}}, allowed, reason
    # allow_always is never chosen. Without a matching option, cancel.
    return {"outcome": {"outcome": "cancelled"}}, False, reason if not allowed else "no-allow-option"


# ---- bb push counts ----
def push_counts(bb, thread):
    try:
        done = subprocess.run([bb, "push-notifications", "counts", "--thread", thread, "--json"],
                              capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError) as error:
        raise Refusal(EXIT_PUSH, "push_count_unavailable", f"cannot read push counts: {type(error).__name__}")
    try:
        data = json.loads(done.stdout) if done.returncode == 0 else None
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
    return env


def probe_confinement(launcher, project):
    try:
        done = subprocess.run([launcher, "--workspace", project, "--probe"], capture_output=True, text=True,
                              timeout=60, env=minimal_env(), stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError) as error:
        raise Refusal(EXIT_PROBE, "confinement_probe_failed", f"confinement probe could not run: {type(error).__name__}")
    lines = [l for l in done.stdout.splitlines() if l.strip()]
    if done.returncode != 0 or not lines or lines[-1].strip() != "CONFINE-PROBE: PASS":
        raise Refusal(EXIT_PROBE, "confinement_probe_failed", "confinement probe did not pass")


# ---- ACP session ----
class Session:
    def __init__(self, launcher, project, deadline, errlog):
        self.project, self.deadline, self.buf = project, deadline, b""
        self.proc = subprocess.Popen([launcher, "--workspace", project, "--", "acp", "--disable-telemetry"],
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=errlog,
                                     env=minimal_env(), start_new_session=True)
        os.set_blocking(self.proc.stdout.fileno(), False)
        self.next_id = 0
        self.segments, self.in_message = [], False
        self.approved = self.denied = 0
        self.size = 0

    def send(self, obj):
        try:
            self.proc.stdin.write((json.dumps(obj) + "\n").encode())
            self.proc.stdin.flush()
        except (BrokenPipeError, OSError):
            raise Refusal(EXIT_PROTOCOL, "acp_protocol_error", "agent closed its input")

    def request(self, method, params):
        self.next_id += 1
        rid = self.next_id
        self.send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
        while True:
            msg = self.read()
            if msg.get("id") == rid and "method" not in msg:
                if "error" in msg:
                    raise Refusal(EXIT_PROTOCOL, "acp_protocol_error", f"{method} failed")
                return msg.get("result") or {}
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
            remaining = self.deadline - time.monotonic()
            if remaining <= 0:
                raise Refusal(EXIT_TIMEOUT, "timeout", "deadline expired")
            ready, _, _ = select.select([self.proc.stdout], [], [], min(remaining, 1.0))
            if ready:
                chunk = os.read(self.proc.stdout.fileno(), 65536)
                if not chunk:
                    raise Refusal(EXIT_PROTOCOL, "acp_protocol_error", "agent exited before finishing the turn")
                self.buf += chunk
            elif self.proc.poll() is not None and b"\n" not in self.buf:
                raise Refusal(EXIT_PROTOCOL, "acp_protocol_error", "agent exited before finishing the turn")

    def handle(self, msg):
        method = msg.get("method")
        if method == "session/update":
            update = (msg.get("params") or {}).get("update") or {}
            kind = update.get("sessionUpdate")
            if kind == "agent_message_chunk":
                content = update.get("content") or {}
                if content.get("type") == "text" and isinstance(content.get("text"), str):
                    text = content["text"]
                    self.size += len(text.encode())
                    if self.size > MAX_OUTPUT_BYTES:
                        raise Refusal(EXIT_PROTOCOL, "output_too_large", "review output too large")
                    if not self.in_message:
                        self.segments.append("")
                        self.in_message = True
                    self.segments[-1] += text
            elif kind != "agent_thought_chunk":
                self.in_message = False
        elif method == "session/request_permission" and "id" in msg:
            result, allowed, _ = permission_outcome(msg.get("params") or {}, self.project)
            self.approved += allowed
            self.denied += not allowed
            self.send({"jsonrpc": "2.0", "id": msg["id"], "result": result})
        elif "id" in msg and method:
            # No filesystem, terminal or other client capability was advertised.
            self.send({"jsonrpc": "2.0", "id": msg["id"], "error": {"code": -32601, "message": "method not found"}})

    def review(self, prompt):
        init = self.request("initialize", {"protocolVersion": 1, "clientCapabilities": {
            "fs": {"readTextFile": False, "writeTextFile": False}, "terminal": False}})
        if not isinstance(init, dict):
            raise Refusal(EXIT_PROTOCOL, "acp_protocol_error", "bad initialize result")
        session = self.request("session/new", {"cwd": self.project, "mcpServers": []})
        sid = session.get("sessionId")
        if not isinstance(sid, str) or not sid:
            raise Refusal(EXIT_PROTOCOL, "acp_protocol_error", "no session id")
        result = self.request("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": prompt}]})
        stop = result.get("stopReason")
        if stop != "end_turn":
            raise Refusal(EXIT_PROTOCOL, "acp_stop_reason", f"stop reason '{stop}' is not end_turn")
        text = "\n\n".join(s.strip("\n") for s in self.segments if s.strip())
        if not text.strip():
            raise Refusal(EXIT_PROTOCOL, "acp_empty_review", "agent returned no review text")
        return text + "\n", stop

    def close(self):
        if self.proc.poll() is None:
            for sig in (signal.SIGTERM, signal.SIGKILL):
                try:
                    os.killpg(self.proc.pid, sig)
                except (ProcessLookupError, PermissionError):
                    break
                try:
                    self.proc.wait(timeout=5)
                    break
                except subprocess.TimeoutExpired:
                    continue
        for stream in (self.proc.stdin, self.proc.stdout):
            try:
                stream.close()
            except OSError:
                pass


def write_atomic(path, value):
    directory = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=".acp-evidence.")
    try:
        with os.fdopen(fd, "w", encoding="utf8") as handle:
            handle.write(json.dumps(value, sort_keys=True) + "\n")
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def run(args):
    started = time.time()
    evidence = {"schema": SCHEMA, "engine": "acp", "model": args.model, "outcome": "error",
                "failure_class": "unknown", "confinement_probe": "not_run",
                "push_counts_before": None, "push_counts_after": None,
                "stop_reason": None, "approvals": {"approved": 0, "denied": 0}, "started_at": started}
    review, session, errlog = None, None, None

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
        if not os.path.isdir(project):
            raise Refusal(EXIT_USAGE, "terminal_configuration", "project directory is not a directory")
        prompt = sys.stdin.read()
        if not prompt.strip():
            raise Refusal(EXIT_USAGE, "terminal_configuration", "empty prompt")
        thread = os.environ.get("BB_THREAD_ID", "")
        if not thread:
            raise Refusal(EXIT_PUSH, "push_count_unavailable", "BB_THREAD_ID is not set; push counts cannot be measured")
        bb = os.environ.get("CLAVAIN_ACP_BB_BIN", "bb")
        evidence["push_counts_before"] = push_counts(bb, thread)
        require_quiet(evidence["push_counts_before"], "before the run")
        probe_confinement(launcher, project)
        evidence["confinement_probe"] = "pass"
        errlog = tempfile.TemporaryFile()
        session = Session(launcher, project, time.monotonic() + args.timeout, errlog)
        review, evidence["stop_reason"] = session.review(prompt)
        evidence["approvals"] = {"approved": session.approved, "denied": session.denied}
        session.close()
        session = None
        evidence["push_counts_after"] = push_counts(bb, thread)
        require_quiet(evidence["push_counts_after"], "after the run")
        evidence.update(outcome="ok", failure_class=None)
        return 0, review
    except Refusal as refusal:
        evidence["failure_class"] = refusal.failure
        print(f"acp-review-worker: {refusal.message}", file=sys.stderr)
        if session is not None:
            evidence["approvals"] = {"approved": session.approved, "denied": session.denied}
            if errlog is not None:
                errlog.seek(0)
                tail = errlog.read()[-2000:].decode("utf8", "replace").strip()
                if tail:
                    print("acp-review-worker: agent stderr tail:\n" + tail, file=sys.stderr)
        return refusal.status, None
    finally:
        if session is not None:
            session.close()
        if errlog is not None:
            errlog.close()
        evidence["ended_at"] = time.time()
        if args.evidence:
            try:
                write_atomic(args.evidence, evidence)
            except OSError as error:
                print(f"acp-review-worker: cannot write evidence: {error}", file=sys.stderr)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check-env", action="store_true", help="exit 72 when a credential environment variable is set")
    parser.add_argument("--launcher")
    parser.add_argument("--project")
    parser.add_argument("--model", default=MODEL)
    parser.add_argument("--evidence")
    parser.add_argument("--timeout", type=float, default=1200)
    args = parser.parse_args(argv)
    if args.check_env:
        hits = credential_env_names(os.environ)
        if hits:
            print("subscription sign-in only; refusing credential environment variable(s): " + ", ".join(hits), file=sys.stderr)
            return EXIT_CREDENTIAL
        return 0
    if not args.project or args.timeout <= 0:
        parser.error("--project and a positive --timeout are required")
    status, review = run(args)
    if status == 0 and review is not None:
        sys.stdout.write(review)
        sys.stdout.flush()
    return status


if __name__ == "__main__":
    sys.exit(main())
