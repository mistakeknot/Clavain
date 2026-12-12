# Compare work across hosts

Run the diagnostic from your project on each host. Set `CLAVAIN` to a
trusted Clavain checkout. Any agent with a shell can read the same JSON.

```sh
python3 -I "$CLAVAIN/scripts/workflow-doctor.py"
```

In Codex CLI, add `--surface codex-cli`. In the desktop app, ask the
agent to run the command with `--surface codex-desktop`. The label
records your choice. Both use the Codex catalog entries. A new host can
start with the default `shell` label.

## Compare the reports

1. Check `binding.repository`, `binding.worktree` and `binding.head`.
   Linked worktrees share the repository digest. If worktree or HEAD
   differs, return to the intended checkout before resuming. A clone on
   another machine has its own paths. These identifiers alone cannot
   verify a transferred run, its files or its gates.
2. Check `package_path_sha256` and `policy.sha256`. The script locates
   its package by its own path. It fingerprints `--policy FILE` first,
   then a nonempty `CLAVAIN_ROUTING_POLICY`, then the packaged
   `config/routing.yaml`. A missing, unreadable, empty, oversized or
   symlinked policy stays unknown. Use a regular file up to 4 MiB. Compare
   the selected bytes against the policy for your run. Host installation,
   policy validity and actual selection during dispatch need separate
   verification.
3. Look up your operation in `requirements`, then read each named item in
   `evidence`. Orientation checks a checkout and policy. Governed work
   also needs a route, an enforceable quality floor and durable recording.
   Independent review adds the producer identity and an independent
   eligible reviewer. An executable on PATH proves only discovery. The
   `flock` entry describes the utility, which some modes strictly require.
   An alternative writer needs its own verification.
4. Compare `surface.instructions` and `surface.selector` separately.
   These fields describe entries in the host adapter and selector
   catalogs. A listed host may still lack hooks or usable tools. A
   missing catalog leaves the corresponding field unknown.

The diagnostic uses Python 3.9 or newer on macOS or Linux. Git supplies
the checkout identity. Use a trusted, stationary checkout. The tool reads
no prompts or result text and calls only Git. Keep reports private.
Digests of local paths can reveal repeated use and permit guesses.

## Check the commit and policy before taking work

Get the intended commit and policy digest from a trusted record of the
run, independent of the receiving checkout. Pass both in lowercase hex.
Use a full 40- or 64-character commit ID and a 64-character SHA-256 digest.

```sh
python3 -I "$CLAVAIN/scripts/workflow-doctor.py" \
  --expected-head "$COMMIT" --expected-policy-sha256 "$POLICY_DIGEST"
```

Read `pins.head`, `pins.policy` and `pins.policy_selection`. A worker must
stop if the command fails, the report is missing or malformed, or
`pins.overall` differs from `match`. A valid report exits 0 even when
the pins disagree. Omitting both options leaves the report unchanged.

| Observation | `pins.overall` | `pins.action` |
| --- | --- | --- |
| HEAD differs | `mismatch` | `reconcile-checkout` |
| Policy differs and HEAD has no known mismatch | `mismatch` | `reconcile-policy` |
| No known mismatch and either comparison is unavailable | `unknown` | `resolve-unknown` |
| Both match | `match` | `continue-own-gates` |

Different Git object formats leave the HEAD comparison unknown. A
dangling policy override stays unknown even if the packaged bytes match.
An empty environment override selects the packaged file. A match with
`--policy` says nothing about the default selection during dispatch.

On a match, check the repository, worktree, evidence and open gates
separately. Two clones can match both pins. Recheck after any change to
the checkout or selected policy. The diagnostic grants no authority.

## Check a recording store

With the owner’s permission, supply a quiescent store and the positive
schema version expected by the target build.

```sh
python3 -I "$CLAVAIN/scripts/workflow-doctor.py" \
  --store "$STORE" --expected-schema "$SCHEMA"
```

The command opens no SQLite connection. It compares only the header's
`user_version` with your expectation. A mismatch calls for checking the
selected database and binary before recording. No store is inferred or
created. An incomplete header, unreadable file, symbolic link or SQLite
sidecar leaves the comparison unknown. The check cannot establish
quiescence, integrity, ownership or write access. It never migrates a store.

A valid report exits 0 even on mismatch. Invalid arguments exit 2. The
`workflow-doctor/1` report always leaves runtime and authority unverified
and `acceptance` false. Resolve governed roles through the selected policy
and keep all review and release gates open until their own checks pass.
