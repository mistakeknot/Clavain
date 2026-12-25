# Claude CLI error streams

Each file is the `--output-format stream-json` output of the real Claude CLI
2.1.357 (`claude -p --model claude-fable-5-2`) when a local fake API server
returned one error. No provider was contacted. Identifiers and timestamps were
replaced or removed and the `init` event was cut to its model and version;
nothing else was edited.

| File | What the fake server returned |
|---|---|
| `fable-limit.jsonl` | 429, the Fable-only limit is used up |
| `weekly-limit.jsonl` | 429, the weekly limit is used up |
| `session-limit.jsonl` | 429, the 5-hour limit is used up |
| `throttled.jsonl` | 429 with no limit headers (a passing throttle) |
| `overloaded.jsonl` | 529 |
| `login-rejected.jsonl` | 401, the login is not valid |
| `access-denied.jsonl` | 403, the account has no access |

The message wording comes from that CLI version, not from a limit reached on a
real account.
