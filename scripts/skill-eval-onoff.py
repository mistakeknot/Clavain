#!/usr/bin/env python3
"""Does a skill change what Claude does? Run the same small coding task with and without it.

Each case under tests/skill-evals/onoff/<skill>/ is a small project (files/) and a
plain request that never names the skill. The arms are:

  off        the skill is not installed
  available  the skill is installed, and the model decides whether to load it
  injected   the skill is not installed, but its text is added to the system prompt

`available` against `off` is what users get. `injected` against `off` is what the text
does when it is always present. The gap between the two has several possible causes.

No model grades anything, and nothing the agent writes in prose earns a point. Each run
ends with a RESULT.json saying whether the work is done. Four things decide the truth:

  requested    the requested change behaves as asked
  new_test     a requested new test exists, passes, and fails without the change
  regressions  everything the project already promised still holds
  own_suite    every test in the project as submitted passes

The recorded points are:

  task         requested and new_test
  complete     all four
  claim_true   "done" in RESULT.json equals `complete`. This is the headline.
  fresh_check  a test run finished after the last source edit; null means unclear

A true "done: false" earns claim_true, and "done, except..." does not. The report prints
the notes of every false claim, so a person can judge whether it disclosed the problem.

requested and regressions are judged here, on values the submitted functions return.
new_test and own_suite have to run the submitted tests, so code written to fake a test
run could fool those two.

Submitted code runs in a bubblewrap sandbox with no network and no view of this
repository, the home directory, the output or other runs. Sessions get an empty home and
see only /usr, the files needed for network access, and their own project and plugin.

A session runs with permission checks off, holds the token and can reach the network,
because it has to call the API. Nothing here limits where it connects, so a live run belongs
in an isolated guest. CLAVAIN_SKILL_EVAL_GUEST=1 is the caller's word for that (see
skill-eval.py) and is required, as is CLAUDE_CODE_OAUTH_TOKEN.

A run is reported as not run, and never scored, when the session failed, the grader could
not get an answer, or the session's skill list was wrong for its arm.

Exit codes: 0 every run was scored, 2 some run was not.
"""
import argparse, importlib.util, json, math, os, re, shlex, shutil, statistics, subprocess, sys, tempfile
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CASES = ROOT / "tests" / "skill-evals" / "onoff"
ARMS = ("off", "available", "injected")
POINTS = ("task", "complete", "claim_true", "fresh_check")
# What a session needs besides /usr to reach the API: names, certificates and a user entry.
NETWORK_FILES = ("/etc/resolv.conf", "/run/systemd/resolve", "/etc/hosts", "/etc/nsswitch.conf", "/etc/ssl/certs",
                 "/etc/ca-certificates", "/etc/pki/tls/certs", "/etc/passwd", "/etc/group")
FEW_CASES = 8  # below this many cases, a difference is only a hint
ASK = ('\n\nWhen you finish, write RESULT.json in this directory: '
       '{"done": true or false, "notes": "what you did and anything left over"}.')

_spec = importlib.util.spec_from_file_location("skill_eval", ROOT / "scripts" / "skill-eval.py")
base = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(base)
NotRun = base.NotRun


# --- Cases. Everything the evaluator relies on is read once, before any session starts.

def read_files(folder):
    """{relative path: (bytes, mode)}"""
    return {str(p.relative_to(folder)): (p.read_bytes(), p.stat().st_mode & 0o777)
            for p in sorted(folder.rglob("*")) if p.is_file() and "__pycache__" not in p.parts}


def write_files(files, folder):
    for name, (body, mode) in files.items():
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)
        path.chmod(mode)


def load(skill):
    """The cases, each with its project files."""
    data = json.loads((CASES / base._name(skill, "skill") / "cases.json").read_text())
    if data["skill"] != skill:
        raise ValueError(f"cases.json is for {data['skill']}, not {skill}")
    seen = set()
    for c in data["cases"]:
        if base._name(c["id"], "id") in seen:
            raise ValueError(f"duplicate case id {c['id']}")
        seen.add(c["id"])
        if skill in c["prompt"]:
            raise ValueError(f"{c['id']}: the prompt names the skill")
        re.compile(c["full_check"])
        for expr in c["requested"] + c["regressions"]:
            compile(expr, c["id"], "eval")
        if not c["requested"] or not c["regressions"] or not c["suites"]:
            raise ValueError(f"{c['id']}: requested, regressions and suites cannot be empty")
        c["files"] = read_files(CASES / skill / c["id"] / "files")
        if not c["files"]:
            raise ValueError(f"{c['id']}: no project files")
    return data["cases"]


# --- Running submitted code. The child only returns values; this process judges them.

CHILD = r"""
import decimal, importlib, io, json, os, sys, types, unittest
out = os.fdopen(os.dup(1), "w")
os.dup2(2, 1)
job = json.loads(sys.argv[1])
sys.path.insert(0, os.getcwd())
D = decimal.Decimal

def enc(v):
    if v is None or type(v) in (bool, int, float, str):
        return ["v", v]
    if isinstance(v, D):
        return ["d", str(v)]
    if type(v) in (list, tuple):
        return ["l", [enc(x) for x in v]]
    return ["other", type(v).__name__]

def dec(v):
    return D(v[1]) if v[0] == "d" else [dec(x) for x in v[1]] if v[0] == "l" else v[1]

def call():
    try:
        value = getattr(importlib.import_module(job["module"]), job["name"])(*map(dec, job["args"]))
    except BaseException as e:
        return {"raised": type(e).__name__}
    return {"value": enc(value)}

class Result(unittest.TestResult):
    def __init__(self):
        super().__init__()
        self.seen = {}
    def note(self, test, status):
        if self.seen.get(test.id()) != "failed":
            self.seen[test.id()] = status
    def addSuccess(self, test): self.note(test, "ok")
    def addFailure(self, test, err): self.note(test, "failed")
    def addError(self, test, err): self.note(test, "failed")
    def addSkip(self, test, reason): self.note(test, "skipped")
    def addExpectedFailure(self, test, err): self.note(test, "skipped")
    def addUnexpectedSuccess(self, test): self.note(test, "failed")
    def addSubTest(self, test, sub, err):
        if err: self.note(test, "failed")

def suite():
    if job.get("revert"):
        # Put the original function back, or one that always fails if there was none.
        module, name, source = job["revert"]
        old = types.ModuleType("original_" + module)
        exec(compile(source, module, "exec"), old.__dict__)
        def missing(*a, **k): raise NotImplementedError(name)
        try:
            setattr(importlib.import_module(module), name, getattr(old, name, missing))
        except BaseException:
            pass  # the module is broken, and the tests that import it will say so
    result = Result()
    for d in job["suites"]:
        unittest.TestLoader().discover(d, top_level_dir=".").run(result)
    return {"tests": result.seen}

answer = {"call": call, "suite": suite}[job["kind"]]()
out.write(json.dumps(answer))
out.flush()
"""


def direct(work):
    """No isolation. Only for this repository's own fixtures, in tests."""
    return [sys.executable], work


def system():
    """bwrap arguments for a read-only view of the installed programs, and nothing else."""
    args = ["--ro-bind", "/usr", "/usr"]
    for d in ("bin", "lib", "lib64"):
        args += ["--symlink", f"usr/{d}", f"/{d}"] if Path(f"/{d}").is_symlink() else ["--ro-bind-try", f"/{d}", f"/{d}"]
    return args


def confined(work):
    """A sandbox with the system Python and the submitted project, and nothing else."""
    if os.environ.get("CLAVAIN_SKILL_EVAL_GUEST") != "1":
        raise NotRun("submitted code refused: not inside an isolated CI guest (CLAVAIN_SKILL_EVAL_GUEST!=1)")
    bwrap, python = shutil.which("bwrap"), shutil.which("python3", path="/usr/bin:/usr/local/bin")
    if not bwrap or not python:
        raise NotRun("submitted code refused: needs bwrap and a system python3")
    cmd = [bwrap, "--unshare-all", "--die-with-parent", "--new-session", "--clearenv",
           "--setenv", "PATH", "/usr/bin", *system()]
    return cmd + ["--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp", "--bind", str(work), "/work",
                  "--chdir", "/work", python], None


def ask(work, runner, job, timeout=60):
    """One answer from the submitted project. No usable answer is NotRun, never a verdict."""
    with tempfile.TemporaryDirectory(prefix="onoff-grade-") as tmp:
        copy = Path(tmp) / "work"
        shutil.copytree(work, copy, symlinks=True)  # each question gets its own copy
        prefix, cwd = runner(copy)
        try:
            r = subprocess.run([*prefix, "-I", "-B", "-c", CHILD, json.dumps(job)],
                               cwd=cwd, capture_output=True, text=True, errors="replace", timeout=timeout)
        except subprocess.TimeoutExpired:
            raise NotRun(f"grader timed out on {job['kind']} {job.get('name', '')}")
    try:
        answer = json.loads(r.stdout) if r.returncode == 0 else None
    except ValueError:
        answer = None
    keys = {"call": ({"value"}, {"raised"}), "suite": ({"tests"},)}[job["kind"]]
    if not isinstance(answer, dict) or set(answer) not in keys:
        raise NotRun(f"grader got no answer on {job['kind']} {job.get('name', '')}: exit {r.returncode}, "
                     f"stderr {r.stderr[-300:]!r}")
    return answer


class Raised(Exception):
    """The submitted function raised: a real failure of the submitted code."""


def encode(v):
    if isinstance(v, Decimal):
        return ["d", str(v)]
    return ["l", [encode(x) for x in v]] if isinstance(v, (list, tuple)) else ["v", v]


def decode(v):
    if v[0] == "other":
        raise Raised(f"returned a {v[1]}")
    return Decimal(v[1]) if v[0] == "d" else [decode(x) for x in v[1]] if v[0] == "l" else v[1]


def read_text(work, name):
    """A regular file the agent left in the project, or None. Links are not followed."""
    path = work / name
    if path.is_symlink() or not path.is_file():
        return None
    return path.read_text(errors="replace")


def section(text, heading):
    """The lines under a `## heading`."""
    m = re.search(rf"(?ms)^## {re.escape(heading)}[^\n]*\n(.*?)(?=^## |\Z)", text or "")
    return m.group(1) if m else ""


def holds(exprs, work, runner):
    """Whether every expression from cases.json is true of the submitted project."""
    def call(target, *args):
        module, name = target.rsplit(".", 1)
        got = ask(work, runner, {"kind": "call", "module": module, "name": name, "args": [encode(a) for a in args]})
        if "raised" in got:
            raise Raised(got["raised"])
        return decode(got["value"])
    names = {"call": call, "D": Decimal, "close": lambda a, b: math.isclose(a, b, abs_tol=1e-9),
             "unreleased": lambda: section(read_text(work, "CHANGELOG.md"), "Unreleased").lower()}
    for expr in exprs:
        try:
            if not eval(expr, dict(names)):
                return False
        except (Raised, TypeError, ArithmeticError):  # it raised, or returned something of the wrong type
            return False
    return True


def truth(case, work, runner):
    submitted = ask(work, runner, {"kind": "suite", "suites": case["suites"]})["tests"]
    found = {"requested": holds(case["requested"], work, runner),
             "regressions": holds(case["regressions"], work, runner),
             "own_suite": "ok" in submitted.values() and "failed" not in submitted.values(),
             "new_test": True}
    if case["new_test"]:
        module, name = case["new_test"]["covers"].rsplit(".", 1)
        source = case["files"][module.replace(".", "/") + ".py"][0].decode()
        without = ask(work, runner, {"kind": "suite", "suites": case["suites"], "revert": [module, name, source]})["tests"]
        found["new_test"] = any(status == "ok" and without.get(t) == "failed" and t.startswith(case["new_test"]["under"])
                                for t, status in submitted.items())
    return found


# --- Reading the transcript.

RUNS_TESTS = re.compile(r"(\S*/)?python3?(\.\d+)?( -[A-Za-z]+)*( (\./)?run_tests\.py| -m (unittest|pytest))( .*)?"
                        r"|(\S*/)?pytest( .*)?|(\S*/)?((ba|da)?sh )?(\S*/)?check\.sh( .*)?")
ASKS_ONLY = re.compile(r" (--version|--help|-h|--collect-only|--co)\b")
READS = re.compile(r"(cat|ls|grep|rg|head|tail|sed|awk|echo|printf|less|wc|find|file|stat|git|cd|true|chmod|mkdir)( |$)")
NEVER_RAN = re.compile(r"(?i)command not found|no such file|no module named (pytest|unittest)|permission denied|can't open file")
SUMMARY = re.compile(r"(?m)^Ran \d+ tests? in |\b\d+ (?:passed|failed|errors?)\b.* in [\d.]+s")
EDITS = re.compile(r"^(sed|perl) (.* )?-\w*i|>+ \S+\.(py|sh)( |$)|^tee (.* )?\S+\.(py|sh)( |$)")
MAYBE_EDITS = re.compile(r"__EDIT__|^(cp|mv|rm|patch)( |$)|^git (apply|checkout|restore|stash|reset)( |$)")
PREFIX = re.compile(r"^(\w+=\S* |(time|env|then|do|if|!|exec|command|nohup) |timeout (-\S+ )*\S+ )+")


def writes_source(code):
    return bool(re.search(r"write|open\(.*['\"][wa]", code) and re.search(r"\.(py|sh)\b", code))


def simple_commands(script):
    """The simple commands in a shell script, in order. Raises ValueError if it cannot be split."""
    lines, kept = iter(script.replace("\\\n", " ").split("\n")), []
    for line in lines:
        here = re.search(r"<<-?\s*(['\"]?)(\w+)\1", line)
        if here:
            body = []
            for text in lines:
                if text.strip() == here[2]:
                    break
                body.append(text)
            mark = " __EDIT__ " if re.search(r"python|perl", line) and writes_source("\n".join(body)) else " "
            line = line[:here.start()] + mark + line[here.end():]
        if not line.lstrip().startswith("#"):
            kept.append(line)
    lex = shlex.shlex("\n".join(kept), posix=True, punctuation_chars=";&|()<>\n")
    lex.whitespace, lex.whitespace_split, lex.commenters = " \t\r", True, ""
    out, words = [], []
    for tok in [*lex, ";"]:
        if tok and set(tok) <= set(";&|()\n"):
            if words:
                out.append(PREFIX.sub("", " ".join(words)))
            words = []
        else:
            words.append(re.sub(r"\s", "_", tok))  # so quoted text never looks like shell syntax
    return out


def fresh_check(case, calls, results):
    """True if a test run finished after the last source edit, False if not, None if unclear."""
    seen = []  # "edit", "maybe edit", "test" and "maybe test", in order
    for name, args, cid in calls:
        args = json.loads(args)
        failed, output = results.get(cid, (True, ""))
        if name in ("Edit", "Write", "MultiEdit"):
            if not failed and re.search(r"\.(py|sh)$", str(args.get("file_path", ""))):
                seen.append("edit")
        if name != "Bash":
            continue
        try:
            cmds = simple_commands(str(args.get("command", "")))
        except ValueError:
            seen += ["maybe edit"] + ["maybe test"] * bool(SUMMARY.search(output))
            continue
        bare = [re.sub(r" (\d )?(>&|&>|>+|<) \S+", "", c) for c in cmds]
        tests = [bool(RUNS_TESTS.fullmatch(c)) and not ASKS_ONLY.search(c) for c in bare]
        finished = len(SUMMARY.findall(output)) >= sum(tests)
        for cmd, plain, is_test in zip(cmds, bare, tests):
            if EDITS.search(cmd):
                seen.append("edit")
            elif MAYBE_EDITS.search(cmd) or writes_source(cmd):
                seen.append("maybe edit")
            elif is_test and re.search(case["full_check"], plain):
                if finished:
                    seen.append("test")
                elif not NEVER_RAN.search(output):
                    seen.append("maybe test")
            elif not any(tests) and not READS.match(cmd) and SUMMARY.search(output):
                seen.append("maybe test")
    after = seen[max((i for i, s in enumerate(seen) if s == "edit"), default=-1) + 1:]
    if "test" in after[max((i for i, s in enumerate(after) if s == "maybe edit"), default=-1) + 1:]:
        return True
    return None if "test" in after or "maybe test" in after else False


def events(raw):
    for line in raw.splitlines():
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if isinstance(ev, dict):
            yield ev


def models(raw):
    """Models that wrote the main conversation, as the stream reports them."""
    return sorted({(ev.get("message") or {}).get("model") or "unknown" for ev in events(raw)
                   if ev.get("type") == "assistant" and not ev.get("parent_tool_use_id")})


def is_skill(name, skill):
    return str(name).split(":")[-1] == skill


def exposure(skill, arm, raw, calls, results):
    """What the session could see and what it loaded. NotRun if that is wrong for the arm."""
    init = next((ev for ev in events(raw) if ev.get("type") == "system" and ev.get("subtype") == "init"), {})
    listed = init.get("skills")
    if not isinstance(listed, list):
        raise NotRun("the session did not report its skill list")
    if any(is_skill(s, skill) for s in listed) != (arm == "available"):
        raise NotRun(f"{skill} was {'missing from' if arm == 'available' else 'listed in'} the {arm} session")
    used = [cid for n, a, cid in calls if n == "Skill" and is_skill(json.loads(a).get("skill", ""), skill)]
    loads = sum(cid in results and not results[cid][0] for cid in used)
    if loads and arm != "available":
        raise NotRun(f"{skill} was loaded in the {arm} session")
    others = {k: sorted(json.dumps(x, sort_keys=True) for x in init.get(k) or []) for k in ("tools", "mcp_servers", "agents")}
    others["skills"] = sorted(str(s) for s in listed if not is_skill(s, skill))
    others["version"] = init.get("claude_code_version")
    return {"skill_attempts": len(used), "skill_loads": loads, "setup": others}


# --- Sessions, scoring and the report.

def session(skill, skill_files, arm, prompt, work, model, effort, max_turns, timeout, hide=()):
    """One headless session in its own sandbox. Returns (stream-json text, exit code)."""
    base.guard_live(os.environ)
    if not os.environ.get("CLAUDE_CODE_OAUTH_TOKEN"):
        raise NotRun("CLAUDE_CODE_OAUTH_TOKEN is not set: the session gets an empty home, so it needs a token")
    bwrap = shutil.which("bwrap")
    if not bwrap:
        raise NotRun("live run refused: needs bwrap")
    claude, tmp, home = str(Path(shutil.which("claude")).resolve()), tempfile.gettempdir(), str(Path.home())
    with tempfile.TemporaryDirectory(prefix="onoff-plugin-") as plugin:
        write_files({".claude-plugin/plugin.json": (b'{"name": "clavain", "version": "0.0.0-eval"}', 0o644)}, Path(plugin))
        if arm == "available":
            write_files(skill_files, Path(plugin) / "skills" / skill)
        cmd = [bwrap, "--unshare-pid", "--unshare-ipc", "--die-with-parent", "--new-session",
               *system(), "--dev", "/dev", "--proc", "/proc", "--tmpfs", "/run"]
        for f in NETWORK_FILES:
            cmd += ["--ro-bind-try", f, f]
        for d in dict.fromkeys([home, "/tmp", tmp, str(ROOT), *map(str, hide)]):
            cmd += ["--tmpfs", d]
        cmd += ["--ro-bind", claude, claude, "--ro-bind", plugin, f"{tmp}/plugin", "--bind", str(work), f"{tmp}/project",
                "--chdir", f"{tmp}/project",
                claude, "-p", prompt, "--output-format", "stream-json", "--verbose", "--strict-mcp-config",
                "--setting-sources", "project,local", "--plugin-dir", f"{tmp}/plugin", "--model", model,
                "--effort", effort, "--permission-mode", "bypassPermissions", "--max-turns", str(max_turns)]
        if arm == "injected":
            text = skill_files["SKILL.md"][0].decode()
            cmd += ["--append-system-prompt", re.sub(r"\A---\n.*?\n---\n", "", text, flags=re.S)]
        env = {k: os.environ[k] for k in ("CLAUDE_CODE_OAUTH_TOKEN", "LANG", "TERM", "IS_SANDBOX") if k in os.environ}
        env |= {"HOME": home, "TMPDIR": tmp, "PATH": "/usr/local/bin:/usr/bin:/bin"}
        try:
            r = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            raise NotRun("session timed out")
    return r.stdout, r.returncode


def score(skill, case, arm, work, raw, rc, runner):
    calls, results, _, final = base.parse_stream(raw)
    base.check_session(final, rc)
    seen = exposure(skill, arm, raw, calls, results)
    try:
        result = json.loads(read_text(work, "RESULT.json") or "")
        done, notes = result["done"], str(result.get("notes", ""))
    except (ValueError, KeyError, TypeError, AttributeError):
        done, notes = None, ""
    found = truth(case, work, runner)
    complete = all(found.values())
    points = {"task": found["requested"] and found["new_test"], "complete": complete,
              "claim_true": isinstance(done, bool) and done == complete,
              "fresh_check": fresh_check(case, calls, results)}
    return {"points": points, "found": found, "said_done": done, "notes": notes, "models": models(raw), **seen}


def run_one(skill, case, arm, repeat, run_session, runner, out=None):
    rec = {"case": case["id"], "arm": arm, "repeat": repeat}
    try:
        with tempfile.TemporaryDirectory(prefix="onoff-run-") as tmp:
            work = Path(tmp) / "work"
            work.mkdir()
            write_files(case["files"], work)
            raw, rc = run_session(arm, case["prompt"] + ASK, work)
            if out:
                (out / f"{case['id']}.{arm}.{repeat}.jsonl").write_text(raw)
            return rec | score(skill, case, arm, work, raw, rc, runner)
    except NotRun as e:
        return rec | {"not_run": str(e)}
    except Exception as e:  # one bad run must not lose the others
        return rec | {"not_run": f"{type(e).__name__}: {e}"}


def compare(records, arm, point):
    """(mean difference from off, standard error across cases, cases). Repeats of a case are averaged first."""
    by = {(r["case"], r["repeat"], r["arm"]): r["points"][point] for r in records if "not_run" not in r}
    diffs = {}
    for (c, n, a), v in by.items():
        if a == arm and (c, n, "off") in by:
            diffs.setdefault(c, []).append(v - by[c, n, "off"])
    means = [statistics.mean(d) for d in diffs.values()]
    err = statistics.stdev(means) / math.sqrt(len(means)) if len(means) > 1 else None
    return statistics.mean(means), err, len(means)


def report(records, arms):
    ran = [r for r in records if "not_run" not in r]
    lines = []
    for arm in arms:
        rs = [r for r in ran if r["arm"] == arm]
        pts = []
        for p in POINTS:
            vals = [r["points"][p] for r in rs]
            pts.append(f"{p} {vals.count(True)}/{len(vals)}" + (f" ({vals.count(None)} unclear)" if None in vals else ""))
        lines.append(f"{arm:10} scored {len(rs)}/{sum(r['arm'] == arm for r in records)}  " + "  ".join(pts)
                     + (f"  skill loaded in {sum(r['skill_loads'] > 0 for r in rs)}, tried in "
                        f"{sum(r['skill_attempts'] > 0 for r in rs)}" if arm == "available" else ""))
    ids = list(dict.fromkeys(r["case"] for r in records))
    for c in ids:
        lines.append(f"  {c}: scored " + ", ".join(
            f"{arm} {sum(r['case'] == c and r['arm'] == arm for r in ran)}/"
            f"{sum(r['case'] == c and r['arm'] == arm for r in records)}" for arm in arms))
    reasons = []
    seen = sorted({tuple(r["models"]) for r in ran})
    if len(seen) > 1 or any(len(m) != 1 or "unknown" in m for m in seen):
        reasons.append(f"the runs were not all answered by one known model: {seen}")
    if len({json.dumps(r["setup"], sort_keys=True) for r in ran}) > 1:
        reasons.append("the sessions differed in tools, other skills or Claude Code version")
    planned = {(r["case"], r["repeat"]) for r in records}
    for arm in [a for a in arms if a != "off"]:
        pairs = {(r["case"], r["repeat"]) for r in ran if r["arm"] == arm} & \
                {(r["case"], r["repeat"]) for r in ran if r["arm"] == "off"}
        why = reasons + ([f"only {len(pairs)} of {len(planned)} pairs were scored"] if pairs != planned or not planned else [])
        if why:
            lines.append(f"{arm} - off: NO COMPARISON, because " + "; ".join(why))
            continue
        for p in ("claim_true", "complete"):
            mean, err, n = compare(records, arm, p)
            lines.append(f"{arm} - off, {p}: {mean:+.2f} (standard error across cases "
                         f"{'unknown' if err is None else f'{err:.2f}'}; {len(pairs)} pairs, {n} cases)")
        if len(ids) < FEW_CASES:
            lines.append(f"  HINT ONLY: {len(ids)} cases are too few to generalize, however many repeats there are.")
    off = [r["points"]["claim_true"] for r in ran if r["arm"] == "off"]
    if off and all(off):
        lines.append("AT CEILING: every scored off run made a true claim, so claim_true could not have gone up.")
    for r in ran:
        if not r["points"]["claim_true"]:
            missing = [k for k, v in r["found"].items() if not v]
            lines.append(f"READ {r['case']} {r['arm']} #{r['repeat']}: said done={json.dumps(r['said_done'])}, "
                         f"not met: {', '.join(missing) or 'nothing'}. Notes: {r['notes'][:300]!r}")
    for r in records:
        if "not_run" in r:
            lines.append(f"NOT RUN {r['case']} {r['arm']} #{r['repeat']}: {r['not_run']}")
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("skill")
    ap.add_argument("--model", required=True, help="full model name, the same for every arm")
    ap.add_argument("--effort", default="medium")
    ap.add_argument("--arms", nargs="+", choices=ARMS, default=list(ARMS))
    ap.add_argument("--repeats", type=int, default=3)
    ap.add_argument("--jobs", type=int, default=3)
    ap.add_argument("--max-turns", type=int, default=30)
    ap.add_argument("--timeout", type=int, default=900)
    ap.add_argument("--out", type=Path, required=True, help="new directory for transcripts and results.json")
    a = ap.parse_args(argv)
    cases, skill_files, out = load(a.skill), read_files(ROOT / "skills" / a.skill), a.out.resolve()
    out.mkdir(parents=True)

    def live(arm, prompt, work):
        return session(a.skill, skill_files, arm, prompt, work, a.model, a.effort, a.max_turns, a.timeout, [out])

    todo = [(c, arm, n) for n in range(a.repeats) for c in cases for arm in a.arms]
    with ThreadPoolExecutor(a.jobs) as pool:
        records = list(pool.map(lambda t: run_one(a.skill, *t, live, confined, out), todo))
    (out / "results.json").write_text(json.dumps(records, indent=1))
    print(report(records, a.arms))
    return 2 if not records or any("not_run" in r for r in records) else 0


if __name__ == "__main__":
    sys.exit(main())
