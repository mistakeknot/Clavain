# Draft a commit subject with one local model

Run this small workflow from a clean Git checkout with a nonempty commit.
Use Git, Python (tested on 3.13 and 3.14) and a local program that accepts a prompt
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

A matching checkout gives `verified`. The v2 packet includes
`checkout_sha256`, a digest of the run ID and the device and inode of
the worktree root, Git common directory and Git directory, in that order.
The workflow doctor reports paths and HEAD alone. A fresh clone that
reuses those paths fails verification when the directory identifiers differ.

Use a stable local POSIX filesystem view for drafting and same-checkout
verification. A missing directory or zero inode prevents the check.
Remounting can change device numbers. Inode reuse or matching numbers in
different containers can hide a replacement. Verify the host separately.
The digest cannot prove which machine ran the command.

To inspect a transferred copy in a different clone, add `--relocated`.
This flag always gives at most `verified-copy`, even in the original
checkout. This flag is required for older v1 packets, which contain
only path fingerprints for the checkout. The result shows source and
destination paths as digests. It cannot
resume the original worktree. Both modes require the same project name,
clean commit, tree, prompt and result. If a check fails, treat the gates
as unknown and use the original evidence.

This standalone operation drafts text. It never edits Git history, starts
a governed run or clears a gate. All results keep `acceptance: false`.
Independent review, compatibility and offline enforcement remain open.
Pass each additional outstanding gate with `--gate` and a public lowercase
slug. Keep the original governed run authoritative for any other work.

## Compatibility

[Current measurements](standalone-compat.json) and [earlier v1 results](standalone-compat-v1.json)
apply only to their respective script digests. A row's `measured` date
overrides the file date. Each passing row records the verifier result.
App-server rows give the reported binary version.
An operation marked `(copy)` uses
explicit relocation. The other app-server rows cover the original checkout.
Agent rows record the reported session model. A desktop app-server check
exercises the bundled executable. In the desktop chat that tested v1, the
user confirmed a separate v2 check. One read-only command verified the
original draft and the Linux copy. The copy required explicit relocation.
The command output and chat reply matched the terminal. The desktop
fixtures kept all four gates open.

### Compare clients

For a direct shell check in Codex CLI, type `!` followed by the verification
command in the interactive terminal. Use explicit paths and values there.
The shell might lack variables set in an earlier terminal. This shortcut
runs a command you supply. Interactive model turns remain untested.

For an agent check, give each client the same trusted verifier, checkout,
project name and independently saved run ID and pin. Ask it to run the
verification command and report the result without changing files.
Compare the actual command outputs with the terminal JSON. A fresh
Codex CLI session and a Claude Code review session on macOS agreed on
the original draft and the Linux copy. Both rejected a changed pin for
either draft and the copy without explicit relocation.

On Linux, Codex CLI verified an original fixed-output draft. Codex CLI
and Claude Code also checked two macOS drafts from commit `975da46d`
in another clone. Both agents matched the terminal comparison and kept
all eight gates open. One draft failed the separate subject format check.
Both agents checked changed pins. A separate Linux terminal check
rejected both copies when the operator omitted `--relocated`.
Use a clean checkout at the same commit with its parent available.
The receiving agent can leave the generator and weights on the original host.

Check the exit code and output of the verification command itself. In
one read-only Codex run, the comparison script tried to create a temporary
directory. The command failed, and the agent reported the failure. The
outer process still exited 0. Removing that extra directory request let
the same verifier run in the read-only sandbox.

### Check draft quality separately

The optional `style` field in the matrix records a second test on the
complete draft. The [subject checker](https://github.com/mistakeknot/Sylveste/blob/b89aa6e15479bc8645910365c18801919f5d7923/examples/interverse-package/check-subject/scripts/check-subject.py)
expects one nonempty line with at most 72 trimmed characters and no
final period. Review the meaning yourself. A verified draft can still
fail this check.

On that same Sylveste commit, two local base models saw four changed
paths. The Mac used MLX with Qwen3 1.7B Base. Linux used Transformers
with Qwen3 0.6B Base on CPU. Both returned four-line numbered lists.
Repeating each command reproduced its own answer byte for byte.
Neither machine needed BB or a network connection for drafting.

To repeat the second trial, prepend these three examples to the prompt
inside your generator. For each example, repeat the prompt's opening
instruction line, then the two lines shown. Leave a blank line after
each example and append the original prompt unchanged. Use greedy
decoding and allow 36 new tokens for both trials. Keep the full output.

```text
["src/cache.py","tests/test_cache.py"]
Subject: Test the cache

["docs/export.md","src/export_csv.py","tests/test_export_csv.py"]
Subject: Document and test CSV export

["docs/filters.md","examples/filters.json","src/filters.py","tests/test_filters.py"]
Subject: Add examples and tests for filters
```

Both answers began with a possible subject, then repeated the instruction
and more text. The Linux suggestion closely followed the wording of the
third example. The Mac suggestion mentioned only the script. Read the
change before choosing a subject. All four complete drafts failed style.
Each verified at its original checkout and as an explicit copy on the
other machine.
Changing an example in the generator changed its executable digest for
the next run. Previous drafts still verified against their original pins.

For the Linux CPU trial, the first generator exited when PyTorch tried to
look up a username in an isolated environment. Setting
`TORCHINDUCTOR_CACHE_DIR` under the temporary home inside the generator
fixed that run. Keep client logs outside the checkout. A client wrote
an untracked file after verification and the next draft correctly
reported `dirty-checkout`.

Codex CLI and Claude Code on the Mac and two Claude Code sessions on
Linux ran the same comparisons. The child exit codes, standard output
and standard error matched the terminal on each host. The outer clients
did not expose every stream and exit code separately. Two of the four
final replies appended text to the requested JSON. Use the child
results for automation. These checks left all eight gates open.

### Reproduce the measurements

To repeat these checks, use a synthetic project and keep the packets private.

1. Draft and verify on each host with network access disabled and BB off
   PATH. Use the same commit. For the Linux x86_64 plain and three-example
   rows, follow [the draft quality trial](#check-draft-quality-separately)
   with Transformers and retain the full output. The earlier Linux arm64
   trial used the recorded llama.cpp revision and a local Q8_0 model.
   A wrapper passed the stdin prompt to
   `llama-simple` with `-ngl 0 -n 20`, removed the echoed prompt and returned
   the first nonempty line. Matching subjects on one commit cannot establish
   model identity or general quality.
2. In each original checkout, compare the terminal result with read-only
   app-server `command/exec` in Codex CLI. On macOS also compare the
   desktop binary and a fresh `codex exec` session. On Linux x86_64,
   use a fixed-output draft in its original checkout with `codex exec`.
   Require `verified`.
3. Verify each transferred draft in a second clean clone on the other host.
   Use the Linux CLI app-server for the macOS draft. On Linux x86_64,
   also check transferred drafts in fresh `codex exec` and `claude -p`
   sessions. Keep the verification step free of writes. Use both macOS
   app-servers for the Linux draft. Compare agent
   replies and command output with terminal JSON from the same checkout.
4. Require `verified-copy`, the original run ID, HEAD, source and full gate
   list, the new destination and `acceptance: false`. In the receiving
   terminal, omit `--relocated`. In each client, change one digit of the
   pin with `--relocated` present.
   Both should exit nonzero with `unverified` and `open_gates: null`.
5. In a disposable checkout, move the original aside and clone the same
   commit at the same path. Confirm the new directories have distinct
   identifiers. Verification must now require `--relocated`. Test an
   older v1 packet the same way.
6. For the interactive shell rows, start in a disposable home and clean
   clone with network access disabled. Create an original draft with a
   fixed-output generator and prepare a second draft from the other
   system. Run the verifier in a regular shell and through `!`. Compare
   the JSON for the original, the explicit copy, a changed pin for
   each and the copy without `--relocated`. Require matching results
   and `acceptance: false` in all five cases.
