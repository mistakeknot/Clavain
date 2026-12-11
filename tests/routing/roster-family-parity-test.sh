#!/usr/bin/env bash
# mk-5qvgh: review admission (intercore's producer_family_conflict) and the
# roster generator (config/roster-families.yaml) must partition models into
# the same families. Labels may differ ("openai/astra" vs openai + astra);
# which models share a family may not. An ID intercore refuses as an identity
# is skipped: it can never be admitted as a reviewer.
set -euo pipefail
cd "$(dirname "$0")/../.."
python3 - <<'PY'
import itertools, json, subprocess, yaml
rows = yaml.safe_load(open('config/roster-families.yaml'))['models']
ic_family, skipped = {}, []
for model in rows:
    r = subprocess.run(['ic', '--json', 'route', 'identity', '--policy=config/routing.yaml', f'--model={model}'],
                       text=True, capture_output=True)
    if r.returncode != 0:
        skipped.append(model)
        continue
    out = json.loads(r.stdout)
    assert 'family' in out, f"ic route identity --json lacks family; install an ic with mk-5qvgh: {out}"
    assert out['family'], f"{model}: intercore names no family, so another version of it could review it"
    ic_family[model] = out['family']
bad = []
for a, b in itertools.combinations(ic_family, 2):
    roster_same = (rows[a]['lab'], rows[a]['family']) == (rows[b]['lab'], rows[b]['family'])
    if roster_same != (ic_family[a] == ic_family[b]):
        bad.append(f"{a} / {b}: roster {'same' if roster_same else 'different'}, intercore {ic_family[a]} vs {ic_family[b]}")
assert not bad, "family partitions disagree:\n" + "\n".join(bad)
print(f"PASS: {len(ic_family)} roster models agree with intercore; skipped as non-identities: {', '.join(skipped) or 'none'}")
PY
