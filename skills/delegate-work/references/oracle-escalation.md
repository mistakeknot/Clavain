# Oracle Escalation

Escalate to Oracle (policy-resolved frontier reasoning model per `config/fleet-policy.yaml`, e.g. `gpt-6.3-astra` or `claude-opus-5-5`, never forbidden `gpt-6.2-*`) for security, multi-system integration, performance architecture, or irreconcilable cross-lab disagreement:

```bash
DISPLAY=:99 CHROME_PATH=/usr/local/bin/google-chrome-wrapper \
  oracle --wait \
  -p "Review this technical decision. [summary]" \
  -f 'relevant/files/**' \
  --write-output /tmp/oracle-interserve-${TOPIC}.md
```

After Oracle: map all three positions, synthesize, present to user.
