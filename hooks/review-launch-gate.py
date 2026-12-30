#!/usr/bin/env python3
"""PreToolUse: guard delegate_task launches against forbidden models and review-round limits.

1. Refuses any delegate_task call requesting a forbidden model (the GPT 6.2 family or
   any model marked status: forbidden in config/routing.yaml), regardless of role,
   with no silent fallback.
2. For calls with role "review", enforces the review-round limit. The first
   non-blank line of the task must read:

  Review: bead=<id> round=<n> class=prototype|live|protected [stage=plan] [replaces=<id>] [approved="..."]

Counting and limits live in scripts/review-round-limit.py. A launch that belongs to
an experiment registered with scripts/review-experiment.py needs no such line and
is recorded apart from reviews. Any error on a review call refuses it.

A session can run this hook twice for one launch, from the plugin and from its own
settings. Both copies see the same tool call, so that launch is counted once.
"""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import signal
import stat
import sys
import time

FORMAT = ('Review: bead=<id> round=<n> class=prototype|live|protected '
          '[stage=plan] [replaces=<clientRequestId or @n>] [approved="<where mk chose one more round>"]')
# A line of its own: older copies of this hook refuse unknown fields in the header, and an old and
# a new copy can both check one launch until a session restarts.
AUTHORS_FORMAT = 'Authors: <plan>[,<plan>] [named="<where the owner named this model or effort>"]'
AUTHORS = re.compile(r'Authors:\s*([^\s"]+)(?:\s+named="([^"]+)")?')
TOKEN = re.compile(r'\s+([a-z]+)=("[^"]*"|[^\s"]+)')
BEAD = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
KEYS = {"bead", "round", "class", "stage", "replaces", "approved"}
JOB_MODELS_MAX_BYTES = 64 * 1024
# Each provider reads only its own option; T3 ignores the others without a word.
EFFORT_KEYS = {"claude": "effort", "codex": "reasoningEffort", "neon": "thought_level"}
# How a provider or a model that isn't in the file shows whose it is.
LABS = {"claude": "claude|opus|sonnet|haiku|fable", "codex": "codex|gpt", "neon": "antigravity|gemini"}
PLAN_NAME = re.compile(r"[a-z][a-z0-9_-]*")
SETTING_VALUE = re.compile(r"[a-z0-9.-]+/[a-z]+")
# Same family rule as scripts/eval-skill-routing.py: any provider prefix, never gpt-6.20.
FORBIDDEN_GPT62 = re.compile(r"(?:^|[/:\s])gpt[-_]?0*6[._-]0*2(?=$|[^0-9])", re.I)
CODEX_MODEL = re.compile(r"(?:^|[/:\s])(?:gpt-|codex[/:\s])", re.I)
DATED_MODEL = re.compile(r"^(.+)-(?:[0-9]{8}|[0-9]{4}-[0-9]{2}-[0-9]{2})$")
POLICY_MAX_BYTES = 1 << 20
POLICY_SECONDS = 2  # hooks.json allows 10 for the policy and the review count together


def load_script(name, filename):
    """Import a sibling script without writing bytecode into an installed plugin."""
    sys.dont_write_bytecode = True
    scripts = Path(__file__).resolve().parent.parent / "scripts"
    if str(scripts) not in sys.path:
        sys.path.insert(0, str(scripts))
    spec = importlib.util.spec_from_file_location(name, scripts / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def model_names(value):
    """Every name a model string may carry: the whole string and each provider-separated part."""
    whole = value.strip().lower().split("[", 1)[0].strip()
    names = {whole, *re.split(r"[/:\s]+", whole)} - {""}
    return names | {match.group(1) for match in map(DATED_MODEL.match, names) if match}


def read_policy_text(path):
    """Read a regular file of bounded size. A FIFO or device is refused without blocking."""
    with open(os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC), "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError("routing policy is not a regular file")
        data = stream.read(POLICY_MAX_BYTES + 1)
    if len(data) > POLICY_MAX_BYTES:
        raise ValueError("routing policy is too large")
    return data.decode("utf-8")


def policy_forbidden_models():
    """Lowercase model IDs marked status: forbidden in routing.yaml.

    Empty when the policy cannot be read in time: the GPT 6.2 rule and the
    review-round limit do not depend on it.
    """
    def expire(signum, frame):
        raise TimeoutError("routing policy took too long")

    previous = signal.signal(signal.SIGALRM, expire)
    try:
        signal.setitimer(signal.ITIMER_REAL, POLICY_SECONDS)
        try:
            catalog = load_script("model_catalog", "model_catalog.py")
            raw = catalog.parse_policy_text(read_policy_text(catalog.resolve_policy_path()))
            return {model.lower() for model in catalog.ModelCatalog.from_dict(raw).forbidden_models()}
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0)
    except Exception:
        return set()
    finally:
        signal.signal(signal.SIGALRM, previous)


def forbidden_model_reason(args):
    """Return a refusal reason if delegate_task requests a forbidden model, else None."""
    target = args.get("target")
    requested = [target.get("model") if isinstance(target, dict) else None, args.get("model")]
    requested = [model for model in requested if isinstance(model, str) and model.strip()]
    if not requested:
        return None
    blocked = next((model for model in requested if FORBIDDEN_GPT62.search(model.strip())), None)
    if blocked is None:  # the policy is read only after the built-in rule has passed
        forbidden = policy_forbidden_models()
        blocked = next((model for model in requested if model_names(model) & forbidden), None)
    if blocked is None:
        return None
    return (f"Dispatch refused: model '{blocked}' is forbidden by policy "
            "(the GPT 6.2 family is prohibited as primary or fallback; use an "
            "allowed model from config/routing.yaml). No fallback applied.")


def parse_header(task):
    """The header's fields, or None when the line is missing or wrong."""
    if not isinstance(task, str):
        return None
    line = next((line.strip() for line in task.splitlines() if line.strip()), "")
    if not line.startswith("Review:"):
        return None
    rest, fields, at = line[len("Review:"):], {}, 0
    while at < len(rest):
        match = TOKEN.match(rest, at)
        if not match or match.group(1) not in KEYS or match.group(1) in fields:
            return None
        value = match.group(2)
        fields[match.group(1)] = value[1:-1].strip() if value.startswith('"') else value
        at = match.end()
    if (not BEAD.fullmatch(fields.get("bead", ""))
            or not re.fullmatch(r"[1-9][0-9]{0,2}", fields.get("round", ""))
            or fields.get("class") not in ("prototype", "live", "protected")
            or fields.get("stage", "plan") != "plan"
            or any(not value for value in fields.values())):
        return None
    return fields


def parse_authors(task):
    """(authors, named) from the one Authors: line just below the header, or (None, None)."""
    lines = [line.strip() for line in task.splitlines() if line.strip()][1:6]
    found = [line for line in lines if line.startswith("Authors:")]
    match = AUTHORS.fullmatch(found[0]) if len(found) == 1 else None
    return (match.group(1), (match.group(2) or "").strip() or None) if match else (None, None)


def labs(text):
    return {lab for lab, names in LABS.items() if isinstance(text, str) and re.search(names, text.lower())}


def provider_plans(target, all_plans):
    """The plans that the requested provider shows. More than one when its instance and driver disagree."""
    shown = [labs(name) or {plan for plan in all_plans if plan in name.lower()}
             for name in (target.get("providerInstanceId"), target.get("driverKind")) if isinstance(name, str)]
    return set().union(*([plans for plans in shown if len(plans) == 1] or shown))


def delegate_call(payload):
    """Return (antigravity, delegate_task arguments dict or None)."""
    call = payload.get("toolCall")
    antigravity = isinstance(call, dict)
    if antigravity:
        name, args = call.get("name"), call.get("args")
        if name == "call_mcp_tool" and isinstance(args, dict):
            name, args = args.get("ToolName"), args.get("Arguments")
    else:
        name, args = payload.get("tool_name"), payload.get("tool_input")
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except ValueError:
            args = None
    if isinstance(name, str) and name.endswith("delegate_task") and isinstance(args, dict):
        return antigravity, args
    return antigravity, None


def review_call(payload):
    """Return (antigravity, delegate_task arguments when this is a review)."""
    antigravity, args = delegate_call(payload)
    if args is not None and args.get("role") == "review":
        return antigravity, args
    return antigravity, None


def tool_call(payload):
    """The same value in every copy of this hook that sees this call, or None when the host does not name its calls."""
    ids = [payload.get("session_id"), payload.get("tool_use_id")]
    if not all(isinstance(value, str) and value for value in ids):
        return None
    return hashlib.sha256(json.dumps(ids).encode("utf-8")).hexdigest()


def load_job_models():
    """Return (review_plans, all_plans, model_to_plan), or None when no file exists."""
    path = Path(os.environ.get("CLAVAIN_JOB_MODELS") or Path.home() / ".config/clavain/job-models.json")
    try:
        os.lstat(path)
    except FileNotFoundError:
        return None
    except OSError as error:
        raise ValueError(f"job-models file cannot be read ({type(error).__name__}).") from None
    try:
        with open(os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC), "rb") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise ValueError("job-models file is not a regular file.")
            raw = stream.read(JOB_MODELS_MAX_BYTES + 1)
        if len(raw) > JOB_MODELS_MAX_BYTES:
            raise ValueError("job-models file exceeds 64 KB.")
        data = json.loads(raw.decode("utf-8"))
    except (json.JSONDecodeError, RecursionError):
        raise ValueError("job-models file is not valid JSON.") from None
    except ValueError:
        raise
    except (OSError, UnicodeDecodeError) as error:
        raise ValueError(f"job-models file cannot be read ({type(error).__name__}).") from None
    if not (isinstance(data, dict) and set(data) == {"version", "jobs"}
            and type(data["version"]) is int and data["version"] == 1
            and isinstance(data["jobs"], dict) and "review" in data["jobs"]):
        raise ValueError("job-models file has the wrong shape (need version 1 and jobs.review).")
    all_plans, model_to_plan = set(), {}
    for job, plans in data["jobs"].items():
        if not (isinstance(job, str) and job and job == job.strip() and isinstance(plans, dict)):
            raise ValueError("job-models file has an invalid job entry.")
        for plan, settings in plans.items():
            if not (isinstance(plan, str) and PLAN_NAME.fullmatch(plan) and isinstance(settings, list)
                    and all(isinstance(s, str) and SETTING_VALUE.fullmatch(s) for s in settings)):
                raise ValueError("job-models file has an invalid plan or setting entry.")
            all_plans.add(plan)
            for s in settings:
                if model_to_plan.setdefault(s.split("/", 1)[0], plan) != plan:
                    raise ValueError("job-models file assigns one model to multiple plans.")
    if not all_plans:
        raise ValueError("job-models file has no plans.")
    return data["jobs"]["review"], all_plans, model_to_plan


def extract_effort(target):
    """Return (option name, effort, error) from target.options (object or list of {id, value})."""
    options = target.get("options")
    if isinstance(options, dict):
        options = [{"id": k, "value": v} for k, v in options.items()]
    elif options is not None and not isinstance(options, list):
        return None, None, "target.options must be an object or list of {id, value}."
    found = [x for x in options or () if isinstance(x, dict) and x.get("id") in EFFORT_KEYS.values()]
    if not found:
        return None, None, None
    if len(found) > 1:
        return None, None, "set only one effort option."
    value = found[0].get("value")
    if not isinstance(value, str) or not value:
        return None, None, "effort option must be a non-empty string."
    return found[0]["id"], value, None


def check_job_models(args, by, named):
    """Check review model/effort and author separation against job-models.json, if present."""
    try:
        loaded = load_job_models()
    except ValueError as error:
        return str(error)
    if loaded is None:
        return None
    review_plans, all_plans, model_to_plan = loaded
    known = all_plans | set(EFFORT_KEYS)
    allowed = ", ".join(s for vals in review_plans.values() for s in vals) or "none"
    plans = ", ".join(sorted(known))
    target = args.get("target")
    model = target.get("model") if isinstance(target, dict) else None
    if model is not None and args.get("model") is not None and model != args["model"]:
        return "target.model and model disagree; set only target.model."
    if not isinstance(model, str) or not model:
        return f"set target.model explicitly (allowed review settings: {allowed})."
    if not by:
        return f"below the Review: line, add one line with who made the work (plans: {plans}):\n{AUTHORS_FORMAT}"
    authors = by.split(",")
    if any(p not in known for p in authors):
        return f"Authors: {by} has an unknown plan; use comma-separated plans from: {plans}."
    option, effort, effort_err = extract_effort(target)
    if effort_err is not None:
        return f"{effort_err} (allowed: {allowed})."
    # Without a provider, T3 picks one that this check can't see.
    if not any(isinstance(target.get(key), str) and target[key].strip() for key in ("providerInstanceId", "driverKind")):
        return "set target.providerInstanceId explicitly."
    provider = provider_plans(target, all_plans)
    # named= may bring a plan that isn't listed, but two plans never show who would answer.
    if len(provider) > 1 or not (named or provider):
        return f"the provider doesn't show which plan it is ({plans}); set target.driverKind too, or use another provider."
    # With named=, any spelling of a model still belongs to its plan or lab.
    names = model_names(model) if named else {model}
    listed = {p for m, p in model_to_plan.items() if names & (model_names(m) if named else {m})}
    # Whatever plan the file lists a model under, it also belongs to the lab in its name.
    reviewers = listed | labs(model) or provider
    for plan in sorted(reviewers & set(authors)):
        return f"the reviewer is from '{plan}', an author (Authors: {by}); another lab must review."
    # A provider that runs only its own lab's models can't answer with another lab's; antigravity runs several.
    own, asked = provider - {"neon"}, labs(model) or listed
    if own and asked and not own & asked:
        return f"this provider runs only {' or '.join(sorted(own))} models, not '{model}'."
    wanted = sorted({EFFORT_KEYS[p] for p in provider if p in EFFORT_KEYS})
    if option is not None and wanted and option not in wanted:
        return f"this provider reads the option {' or '.join(wanted)}, not {option}."
    if named:
        return None
    if effort is None:
        return f"set an effort option ({', '.join(EFFORT_KEYS.values())}) in target.options (allowed: {allowed})."
    # Only the settings of the plan that would run it: another plan's list says nothing about this one.
    [plan] = provider
    if not review_plans.get(plan):
        return f"plan '{plan}' may not do reviews (allowed: {allowed}; or name the owner's choice with named=\"...\")."
    if f"{model}/{effort}" not in review_plans[plan]:
        return f"setting '{model}/{effort}' is not an exact match for review (allowed: {allowed}; or name the owner's choice with named=\"...\")."
    return None


def admit(args, call=None):
    fields = parse_header(args.get("task"))
    if fields is None:
        experiments = load_script("review_experiment", "review-experiment.py")
        try:
            if experiments.admit(args.get("task"), args.get("clientRequestId"), experiments.default_folder(), call):
                return None
        except experiments.ExperimentRefused as refusal:
            return str(refusal)
        return f"the first line of a review task must be:\n{FORMAT}"
    by, named = parse_authors(args["task"])
    model_reason = check_job_models(args, by, named)
    if model_reason is not None:
        return model_reason
    limiter = load_script("review_round_limit", "review-round-limit.py")
    state = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "clavain"
    reviews = Path(os.environ.get("CLAVAIN_REVIEW_RECEIPT_DIR") or state / "reviews")
    ledger = Path(os.environ.get("CLAVAIN_DISPATCH_RECEIPT_FILE") or state / "dispatch-receipts.jsonl")
    request = args.get("clientRequestId")
    try:
        limiter.admit_launch(fields["bead"], ledger, reviews, stage=fields.get("stage", "code"),
                             review_class=fields["class"], declared_round=int(fields["round"]),
                             client_request_id=request if isinstance(request, str) and request else None,
                             replaces=fields.get("replaces"), approved=fields.get("approved"),
                             tool_call=call, by=by, named=named)
    except limiter.LaunchRefused as refusal:
        return str(refusal)
    return None


def is_codex_target(args):
    """True only when delegate_task explicitly targets Codex or a GPT model."""
    target = args.get("target")
    if isinstance(target, dict):
        for key in ("providerInstanceId", "driverKind"):
            val = target.get(key)
            if isinstance(val, str) and ("codex" in val.strip().lower() or val.strip().lower() == "openai"):
                return True
        model = target.get("model")
        if isinstance(model, str) and CODEX_MODEL.search(model.strip()):
            return True
    top_model = args.get("model")
    return isinstance(top_model, str) and bool(CODEX_MODEL.search(top_model.strip()))


def _record_neon_gate_fault(call_id, error):
    """Best-effort trace when neon_helper_gate is missing, broken, or raises. Never emits private text."""
    err_type = type(error).__name__
    try:
        sys.stderr.write(f"neon-helper-gate: fault error={err_type}\n")
    except OSError:
        pass
    try:
        state = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "clavain"
        state.mkdir(parents=True, exist_ok=True)
        if state.is_symlink():
            raise OSError("symlink_state_dir")
        path = state / "neon-guard.jsonl"
        flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(path, flags, 0o600)
        try:
            os.fchmod(fd, 0o600)
            rec = {
                "schema_version": 1,
                "timestamp_utc": time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime()),
                "call_id": call_id,
                "is_target_launch": None,
                "decision": "allow",
                "outcome": "allow_gate_fault",
                "error_type": err_type,
            }
            os.write(fd, (json.dumps(rec, sort_keys=True) + "\n").encode("utf-8"))
        finally:
            os.close(fd)
    except Exception as log_err:
        try:
            sys.stderr.write(f"neon-helper-gate: log_write_failed error={type(log_err).__name__}\n")
        except OSError:
            pass


def main():
    hook_started = time.monotonic()
    try:
        payload = json.load(sys.stdin)
        antigravity, args = delegate_call(payload)
    except Exception:  # not a payload we can read
        return
    reason = None
    if args is not None:
        reason = forbidden_model_reason(args)
        if reason is None and args.get("role") == "review":
            try:
                review_reason = admit(args, tool_call(payload))
            except Exception as error:
                # Name the failure only: receipts may contain private data.
                review_reason = f"cannot check the review-round limit ({type(error).__name__})."
            if review_reason is not None:
                reason = f"Review launch refused: {review_reason}"
        elif reason is None and os.environ.get("CLAVAIN_NEON_HELPER_GATE", "1") != "0" and is_codex_target(args):
            call = tool_call(payload)
            try:
                gate = load_script("neon_helper_gate", "neon_helper_gate.py")
                reason = gate.check_codex_helper(args, call, hook_started=hook_started)
            except Exception as error:
                reason = None  # S1(a): never block a launch today's guard allows due to gate fault
                _record_neon_gate_fault(call, error)
    if antigravity:
        print(json.dumps({"decision": "allow"} if reason is None else {"decision": "deny", "reason": reason}))
    elif reason is not None:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                                 "permissionDecisionReason": reason}}))


if __name__ == "__main__":
    main()
