# Fixture directories contain intentionally failing sample tests copied into isolated temp
# workspaces by scripts/skill-eval.py; never collect them as part of Clavain's own suite.
collect_ignore_glob = ["*/*.py"]
