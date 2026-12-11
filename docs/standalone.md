# Draft a commit subject with one local model

Run this small workflow from a clean Git checkout with a nonempty commit.
Use Git, Python (tested on 3.12 and 3.14) and a local program that accepts a prompt
on standard input and writes its answer to standard output. You can verify
the evidence with just Git and Python.

## Install one file

From a Clavain checkout, copy the script into a directory outside the project.
Repeat the copy to upgrade this command. It has no managed configuration.

```sh
mkdir -p "$HOME/.local/bin"
cp scripts/commit-subject.py "$HOME/.local/bin/"
```

In the project you want to describe, run the diagnostic. It checks Git,
the working tree and the change. It never starts the model.

```sh
tool="$HOME/.local/bin/commit-subject.py"
python3 "$tool" diagnose
```

## Make a draft

Choose a stable project name to use on both hosts. The macOS check used
MLX with a local base model. Set `MODEL` to the absolute path to its
directory and run the following from the project root.

```sh
bundle="$(mktemp -d)/draft"
python3 "$tool" run --project my-project --gate maintainer --out "$bundle" \
  -- "$(command -v mlx_lm.generate)" --model "$MODEL" --prompt - \
  --ignore-chat-template --max-tokens 36 --temp 0 --verbose False
cat "$bundle/subject.txt"
```

Replace the command after `--` with your trusted generator and its arguments.
Use an absolute executable path. The generator receives only the changed
paths in the prompt, sorted and deduplicated across parents. The command
runs in a temporary directory with a fresh home and a minimal path.
Filenames can be sensitive. The generator runs with your permissions.
Enforce network and filesystem limits separately if you need them. The
generator has 120 seconds to return up to 64 KiB of UTF-8 text.
Git uses the local repository configuration and ignores global and system
settings. Use a trusted checkout.

Keep the private draft and packet together. Save the returned `run_id`
and `pin` separately in a trusted channel. The pin covers the packet bytes.
The packet binds the project, source repository and worktree, commit, tree,
prompt, generator executable, result and outstanding gates. An optional
`--reported-model` label is hashed. A label or executable hash cannot prove
which weights ran. The actual model remains unknown. Treat every file in
the bundle as private. Anyone with the packet can test guesses for a path,
label or project name against its digest. Never use secrets as labels.

## Verify from a second host

Any terminal or agent with shell access can run this command. In Codex CLI
or Desktop, provide the trusted run ID and pin and ask the agent to run
the verifier in the same clean checkout. It needs no model service or BB.

```sh
python3 "$tool" verify --project my-project --bundle "$bundle" \
  --run "$run_id" --pin "$pin"
```

A matching checkout gives `verified`. A different worktree fails the check.
To inspect a transferred copy in a different clone, add `--relocated`.
A `verified-copy` result shows source and destination separately. It cannot
resume the original worktree. Both modes require the same project name,
clean commit, tree, prompt and result. If a check fails, treat the gates
as unknown and use the original evidence.

This standalone operation drafts text. It never edits Git history, starts
a governed run or clears a gate. All results keep `acceptance: false`.
Independent review, compatibility and offline enforcement remain open.
Pass each additional outstanding gate with `--gate` and a public lowercase
slug. Keep the original governed run authoritative for any other work.

## Compatibility

[Measured combinations](standalone-compat.json) apply to the recorded
script digest. To repeat the checks, verify one draft in a terminal and
through each host's read-only app-server `command/exec`, then change one
digit of the pin and check for a nonzero exit. In a second clean clone,
confirm only copy verification succeeds and compare the run, commit, origin
and full gate list. Interactive sessions and unmeasured combinations remain
unknown.
