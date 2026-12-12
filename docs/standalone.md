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
This flag always gives at most `verified-copy`, even in the original
checkout. The result shows source and destination separately. It cannot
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
script digest. Each passing row records the verifier result. App-server
rows give the reported binary version. An operation marked `(copy)` uses
explicit relocation. The other app-server rows cover the original checkout.
Agent rows record the reported session model. Both agent client builds,
other UI behavior and unmeasured combinations remain unknown.

To repeat these checks, use a synthetic project and keep the packets private.

1. Draft and verify on each host with network access disabled and BB off
   PATH. Use the same commit. The Linux CPU trial used the recorded llama.cpp
   revision and a local Q8_0 model. A wrapper passed the stdin prompt to
   `llama-simple` with `-ngl 0 -n 20`, removed the echoed prompt and returned
   the first nonempty line. Matching subjects on one commit cannot establish
   model identity or general quality.
2. In the original macOS checkout, compare the terminal result with read-only
   app-server `command/exec` in both Codex clients and a fresh `codex exec`
   session. Require `verified`.
3. Verify each transferred draft in a second clean clone on the other host.
   Use the Linux CLI app-server for the macOS draft. Use both macOS
   app-servers and a fresh desktop chat for the Linux draft. Compare agent
   replies and command output with terminal JSON from the same checkout.
4. Require `verified-copy`, the original run ID, HEAD, source and full gate
   list, the new destination and `acceptance: false`. Omit `--relocated`,
   then separately change one digit of the pin with `--relocated` present.
   Both should exit nonzero with `unverified` and `open_gates: null`.
