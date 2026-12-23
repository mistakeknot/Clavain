"""Adversarial Option C acceptance tests using local, disposable Git objects."""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
import clavain_verify_tier as verify


SCRIPT = SCRIPTS / "clavain_verify_tier.py"
POLICY = ROOT / "config/fleet-policy.yaml"
FIELDS = {
    "schema_version", "policy_version", "policy_sha256", "base_sha", "head_sha",
    "tier", "human_enforcer_change", "prod_hashes_unchanged", "reasons",
    "files_inspected", "tier_2_eligible_files", "tier_1_trigger_files",
}


class PolicyTests(unittest.TestCase):
    def test_policy_and_digest_cover_exact_bytes(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "policy.yaml"
            raw = POLICY.read_bytes().replace(b"\n", b"\r\n") + b"# trailing comment\r\n"
            path.write_bytes(raw)
            policy, digest = verify.load_ratified_policy(path)
            self.assertEqual(digest, hashlib.sha256(raw).hexdigest())
            self.assertEqual(policy["schema_version"], "1.3")
            self.assertEqual(len(policy["hard_invariants"]), 7)
            self.assertEqual(policy["review_reserves"]["providers"]["claude"]["pool_floor_points"], 30)
            self.assertFalse(policy["verification_tiers"]["self_classification_by_author_allowed"])

    def test_versions_are_numeric_components(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "policy.yaml"
            path.write_text(POLICY.read_text().replace('"1.3"', '"1.10"'))
            self.assertEqual(verify.load_ratified_policy(path)[0]["schema_version"], "1.10")

    def test_policy_bounds_and_strict_types(self):
        raw = POLICY.read_text()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "policy.yaml"
            for field, invalid in (
                ('schema_version: "1.3"', ['"2.0"', '"1.0"']),
                ("governor_max_level: 0", ["-1", "1", "false"]),
                ("per_inflight_points: 5", ["-1", "true"]),
                ("commitments_and_lag_points: 10", ["-1", "1.5"]),
                ("review_allowance_points: 10", ["-1", '"10"']),
                ("extra_usage_required: rejected", ["allowed"]),
                ("extra_credit_counted: false", ["true", "0"]),
                ("self_classification_by_author_allowed: false", ["true", "0"]),
                ("pool_floor_points: 30", ["-1", "0", "301"]),
                ("floor_points: 10", ["-1", "0", "101"]),
                ("pool_scale_points: 300", ["299", "301", "300.0"]),
                ("account_scale_points: 100", ["99", "101", "100.0"]),
                ("require_matching_plan_tiers: true", ["false", "1"]),
                ("mode: aggregate_pool_headroom_points", ["single_account_headroom_points"]),
                ("mode: single_account_headroom_points", ["aggregate_pool_headroom_points"]),
                ("accounts_in_pool: 3", ["0", "true"]),
            ):
                lines = raw.splitlines(keepends=True)
                indices = [i for i, line in enumerate(lines) if line.strip() == field]
                self.assertTrue(indices, field)
                for value in invalid:
                    # Exercise global and provider-specific flags independently.
                    for index in indices:
                        with self.subTest(field=field, value=value, index=index):
                            changed = lines.copy()
                            changed[index] = lines[index].split(":")[0] + ": " + value + "\n"
                            path.write_text("".join(changed))
                            with self.assertRaises(ValueError):
                                verify.load_ratified_policy(path)

    def test_each_canonical_invariant_required(self):
        raw = POLICY.read_text()
        ids = [item["id"] for item in verify.load_ratified_policy(POLICY)[0]["hard_invariants"]]
        self.assertEqual(len(ids), 7)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "policy.yaml"
            for identifier in ids:
                with self.subTest(identifier=identifier), self.assertRaises(ValueError):
                    path.write_text(raw.replace(identifier, "substitute"))
                    verify.load_ratified_policy(path)

    def test_each_invariant_requires_nonblank_rule(self):
        policy, _ = verify.load_ratified_policy(POLICY)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "policy.yaml"
            for item in policy["hard_invariants"]:
                rule = item.pop("rule")
                for value in (None, "", "  \n", 1):
                    with self.subTest(identifier=item["id"], rule=value):
                        if value is not None:
                            item["rule"] = value
                        path.write_text(json.dumps(policy))
                        with self.assertRaises(ValueError):
                            verify.load_ratified_policy(path)
                item["rule"] = rule

    def test_invalid_policy(self):
        raw = POLICY.read_text()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "policy.yaml"
            for bad in (
                None, "", "[]", "status: [", "schema_version: '1.1'\nstatus: ratified",
                raw.replace('schema_version: "1.3"', ""),
                raw.replace('"1.3"', '"1.0"'), raw.replace('"1.3"', '"1.3-draft"'),
                raw.replace("status: ratified", "status: draft"),
                "status: draft\n" + raw,
                raw.replace("review_reserves:", "other:"),
                raw.replace("tier_1_mandatory_cross_lab_review:", "other:"),
                raw.replace("    - ci_and_deploy_scripts\n", ""),
                raw.replace("    - live_install_swap_release_or_cutover\n", ""),
                raw.replace("      - separate_ratified_policy_pr\n", ""),
                raw.replace("human_owned_enforcers", "other"),
                raw.replace("self_classification_by_author_allowed: false",
                            "self_classification_by_author_allowed: true"),
                raw.replace("require_git_diff_path_verification: true",
                            "require_git_diff_path_verification: false"),
                raw.replace("require_isolated_ci_or_sandbox_pass: true",
                            "require_isolated_ci_or_sandbox_pass: false"),
            ):
                with self.subTest(case=str(bad)[:50]):
                    if bad is not None:
                        path.write_text(bad)
                    with self.assertRaisesRegex(ValueError, "policy"):
                        verify.load_ratified_policy(path)


class DiffTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.repo = self.root / "repo with spaces"
        self.repo.mkdir()
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        self.env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
        self.git("init", "-q", "--object-format=sha1", "--template=")
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "test@example.invalid")
        self.git("config", "core.filemode", "true")
        self.base = self.commit({
            "docs/guide.md": "before", "docs/notes.md": "notes",
            "src/foo.py": "x = 1", "src/auth.py": "secret = None",
            "assets/data.bin": b"\0before", "tests/test_old.py": "pass",
        })

    def git(self, *args):
        return subprocess.check_output(
            ["git", *args], cwd=self.repo, env=self.env, text=True
        ).strip()

    def commit(self, changes):
        for name, content in changes.items():
            path = self.repo / name
            if content is None:
                path.unlink()
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(content if isinstance(content, bytes) else content.encode())
        self.git("add", "-A")
        return self.commit_index()

    def commit_index(self):
        self.git("commit", "-qm", "[low-risk] tier=2")
        return self.git("rev-parse", "HEAD")

    def classify(self, head, base=None):
        return verify.classify_diff(self.repo, base or self.base, head, POLICY)

    def cli(self, head, policy=POLICY, *extra, code=0):
        result = subprocess.run(
            [sys.executable, str(SCRIPT), "--repo", str(self.repo), "--base", self.base,
             "--head", head, "--policy", str(policy), *extra],
            env=self.env, capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, code, result.stderr)
        data = json.loads(result.stdout)
        self.assertEqual(set(data), FIELDS)
        self.assertTrue(data["reasons"])
        if code:
            self.assertEqual(data["tier"], "TIER_1")
            self.assertFalse(data["prod_hashes_unchanged"])
        return data

    def assert_low(self, data, count=1):
        self.assertEqual(data["tier"], "TIER_2", data)
        self.assertTrue(data["prod_hashes_unchanged"])
        self.assertFalse(data["human_enforcer_change"])
        self.assertEqual(data["files_inspected"], count)
        self.assertEqual(data["tier_2_eligible_files"], count)
        self.assertEqual(data["tier_1_trigger_files"], [])

    def assert_high(self, data, *paths, human=False):
        self.assertEqual(data["tier"], "TIER_1", data)
        self.assertIs(data["human_enforcer_change"], human)
        self.assertCountEqual(data["tier_1_trigger_files"], paths)

    def test_docs_edit_cli_schema_and_digest(self):
        head = self.commit({"docs/guide.md": "after"})
        data = self.cli(head)
        self.assertEqual(data, self.classify(head))
        self.assertEqual(data["schema_version"], "1.0")
        self.assertEqual(data["policy_version"], "1.3")
        self.assertEqual(data["policy_sha256"], hashlib.sha256(POLICY.read_bytes()).hexdigest())
        self.assertEqual((data["base_sha"], data["head_sha"]), (self.base, head))
        self.assert_low(data)

    def test_strict_doc_allowlist(self):
        names = ["README.md", "CHANGELOG.md", "CONTRIBUTING.md", "LICENSE.md",
                 "docs/guide.rst", "docs/a b/file.md", "docs/a.png",
                 "docs/b.jpg", "docs/sub/c.webp"]
        self.assert_low(self.classify(self.commit({name: b"\0\xff" for name in names})), len(names))

    def test_unlisted_docs_and_instruction_paths(self):
        names = ["readme.md", "guide.rst", "sub/README.md", "src/foo.md", "docs/a.txt",
                 "docs/map.svg", "docs/AGENT.md", "docs/WARP.md", "docs/QWEN.md", "docs/CRUSH.md",
                 "docs/a.MD", "docs/a.jpeg", "commands/merge.md", "docs/SKILL.md",
                 "SKILL.md", "llms.txt", "fixtures/llms-full.txt", "docs/plans/a.md"]
        names += [f"docs/{d}/merge.md" for d in (
            ".agent", ".agents", ".cursor", ".windsurf", "commands", "agents",
            "workflows", "prompts", "skills", "rules", "hooks", ".clinerules", ".kiro",
        )]
        self.assert_high(self.classify(self.commit(dict.fromkeys(names, "x"))), *names)

    def test_non_ascii_paths_in_both_classes(self):
        names = ["docs/АGENTS.md", "docs/.cla\u200cude/note.md",
                 "tests/test_é.py", "fixtures/世界.md"]
        base = self.commit(dict.fromkeys(names, "x"))
        self.assert_high(self.classify(base), *names)
        name = "docs/AGENTS\u200c.md"
        self.assert_high(self.classify(self.commit({name: "x"}), base), name, human=True)

    def test_build_and_dependency_text(self):
        names = [prefix + name for prefix in ("", "docs/", "fixtures/") for name in (
            "CMakeLists.txt", "requirements/prod.txt", "requirements-dev.in",
            "constraints.txt", "constraints-extra.md", "runtime.txt",
        )]
        self.assert_high(self.classify(self.commit(dict.fromkeys(names, "x"))), *names)

    def test_instruction_imports_and_links_in_pinned_trees(self):
        base = self.commit({
            "AGENTS.override.md": "@docs/rules.md\n[read](docs/guide.md#start)",
            "pkg/CLAUDE.local.md": "@../docs/notes.md\n[x](../docs/a%20b.md \"title\")",
            "pkg/sub/GEMINI.md": "[more](../../docs/more.md)",
        })
        names = ["docs/rules.md", "docs/guide.md", "docs/notes.md", "docs/a b.md", "docs/more.md"]
        head = self.commit(dict.fromkeys(names, "new"))
        other = self.commit({"docs/other.md": "ok"})
        (self.repo / "AGENTS.override.md").write_text("uncommitted")
        self.assert_high(self.classify(head, base), *names)
        self.assert_low(self.classify(other, head))

    def test_references_from_either_revision(self):
        base = self.commit({"AGENTS.md": "@docs/guide.md"})
        head = self.commit({"AGENTS.md": "[new](docs/notes.md)",
                            "docs/guide.md": "changed", "docs/notes.md": "changed"})
        self.assert_high(self.classify(head, base), "AGENTS.md", "docs/guide.md",
                         "docs/notes.md", human=True)

    def test_markdown_labels_and_quoted_imports(self):
        base = self.commit({"CLAUDE.md": '[@team](docs/guide.md) @"docs/team notes.md"\n'
                                        '[relative](<./docs/sub/../notes.md>)'})
        names = ["docs/guide.md", "docs/team notes.md", "docs/notes.md"]
        self.assert_high(self.classify(self.commit(dict.fromkeys(names, "edited")), base), *names)

    def test_all_instruction_roots_seed_tracing(self):
        roots = ["AGENTS.local", "CLAUDE", "GEMINI.txt", "pkg/SKILL.md",
                 "AGENT.md", "WARP.md", "QWEN.md", "CRUSH.md"]
        roots += [f"pkg/{folder}/nested/instruct" for folder in (
            ".claude", ".codex", ".gemini", ".t3", ".agent", ".agents", ".cursor",
            ".windsurf", ".clinerules", ".kiro", "commands", "agents", "workflows",
            "prompts", "skills", "rules", "hooks",
        )]
        targets = [f"docs/target-{i}.md" for i in range(len(roots))]
        base = self.commit({root: f"@/{path}" for root, path in zip(roots, targets)})
        self.assert_high(self.classify(self.commit(dict.fromkeys(targets, "new")), base), *targets)

    def test_recursive_references_in_both_trees_and_cycles(self):
        base = self.commit({"CLAUDE.md": "@docs/a.md", "docs/a.md": "@docs/b.md",
                            "docs/b.md": "@a.md\n[old](guide.md)"})
        head = self.commit({"docs/b.md": "@a.md\n[new](notes.md)",
                            "docs/guide.md": "new", "docs/notes.md": "new"})
        self.assert_high(self.classify(head, base), "docs/b.md", "docs/guide.md", "docs/notes.md")
        self.assert_low(self.classify(self.commit({"docs/other.md": "ok"}), head))

    def test_literal_imports_root_paths_and_case_insensitive_links(self):
        base = self.commit({
            "pkg/CLAUDE.md": "@../docs/a%20b.md\n@../docs/a#b.md\n@/docs/root.md\n"
                             "@..\\DOCS\\Rules.md\n[inline](/docs/i.md#section)\n"
                             "[label]: /docs/ref%20link.md \"title\"\n"
                             "[other]: <../docs/with spaces.md>\n"
                             "<a HREF = '../docs/html.md'>html</a><img src=\"/docs/img.png\">",
            "docs/rules.md": "@Follow.md",
        })
        names = ["docs/" + name for name in ("a%20b.md", "a#b.md", "root.md", "rules.md",
                 "follow.md", "i.md", "ref link.md", "with spaces.md", "html.md", "img.png")]
        head = self.commit(dict.fromkeys(names, "new"))
        self.assert_high(self.classify(head, base), *names)
        self.assert_low(self.classify(self.commit({"docs/a b.md": "other"}), head))

    def test_symlinks_resolve_before_parent_segments(self):
        (self.repo / "Manual").symlink_to("docs/sub")
        (self.repo / "indirect").symlink_to("Manual/../more.md")
        base = self.commit({"CLAUDE.md": "@manual/../rules.md\n@indirect",
                            "docs/sub/index.md": "index", "docs/rules.md": "@guide.md"})
        names = ["docs/rules.md", "docs/more.md", "docs/guide.md"]
        self.assert_high(self.classify(self.commit(dict.fromkeys(names, "new")), base), *names)

    def test_symlinked_instruction_directory_seeds_tracing(self):
        (self.repo / "prompts").symlink_to("shared")
        base = self.commit({"shared/entry": "@../docs/guide.md"})
        head = self.commit({"docs/guide.md": "changed"})
        self.assert_high(self.classify(head, base), "docs/guide.md")

    def test_ambiguous_case_folded_references_fail_closed(self):
        base = self.commit({"AGENTS.md": "@docs/Rules.md", "docs/rules.md": "other"})
        # Use the index so this also exercises a collision on case-insensitive hosts.
        self.git("config", "core.ignorecase", "false")
        oid = self.git("rev-parse", "HEAD:docs/guide.md")
        self.git("update-index", "--add", "--cacheinfo", f"100644,{oid},docs/Rules.md")
        data = self.classify(self.commit_index(), base)
        self.assertEqual(data["tier"], "TIER_1")
        self.assertIn("ambiguous", str(data["reasons"]))

    def test_reference_depth_limit_fails_closed(self):
        chain = {f"docs/{i}.md": f"@{i+1}.md" for i in range(1, 11)}
        base = self.commit({"AGENTS.md": "@docs/1.md", **chain})
        data = self.classify(self.commit({"docs/11.md": "changed"}), base)
        self.assertEqual(data["tier"], "TIER_1")
        self.assertFalse(data["prod_hashes_unchanged"])

    def test_depth_ten_and_duplicate_references(self):
        chain = {f"docs/{i}.md": f"@{i+1}.md" for i in range(1, 10)}
        base = self.commit({"AGENTS.md": "@docs/1.md\n@DOCS/1.md", **chain})
        head = self.commit({"docs/10.md": "@1.md"})
        self.assert_high(self.classify(head, base), "docs/10.md")
        self.assert_low(self.classify(self.commit({"docs/other.md": "ok"}), head))

    def test_unchanged_human_policy_symlink(self):
        (self.repo / "gates.json").symlink_to("docs/notes.md")
        base = self.commit({})
        head = self.commit({"docs/notes.md": "edited"})
        self.assert_high(self.classify(head, base), "docs/notes.md", human=True)

    def test_unchanged_instruction_symlink_subtree(self):
        (self.repo / ".claude").mkdir()
        (self.repo / ".claude/commands").symlink_to("../docs/agent-cmds")
        base = self.commit({})
        name = "docs/agent-cmds/nested/merge.md"
        head = self.commit({name: "run"})
        (self.repo / ".claude/commands").unlink()
        self.assert_high(self.classify(head, base), name)
        (self.repo / ".claude/commands").symlink_to("../docs/agent-cmds")
        self.assert_low(self.classify(self.commit({"docs/agent-cmds-other/a.md": "ok"}), head))

    def test_unchanged_enforcer_symlink_chain(self):
        (self.repo / "scripts").symlink_to("alias")
        (self.repo / "alias").symlink_to("fixtures/tools")
        base = self.commit({})
        name = "fixtures/tools/fnmatch.py"
        self.assert_high(self.classify(self.commit({name: "x"}), base), name, human=True)

    def test_intermediate_instruction_symlink_remains_human_owned(self):
        (self.repo / "AGENTS.md").symlink_to("alias")
        alias = self.repo / "alias"
        alias.symlink_to("docs/guide.md")
        base = self.commit({})
        alias.unlink()
        alias.symlink_to("docs/notes.md")
        self.assert_high(self.classify(self.commit({}), base), "alias", human=True)

    def test_symlinked_instruction_blob_and_linked_directory(self):
        (self.repo / "AGENTS.md").symlink_to("docs/entry.md")
        (self.repo / "manual").symlink_to("docs")
        base = self.commit({"docs/entry.md": "@manual/notes.md\n[more](guide.md)"})
        head = self.commit({"docs/guide.md": "changed", "docs/notes.md": "changed"})
        self.assert_high(self.classify(head, base), "docs/guide.md", "docs/notes.md")

    def test_symlink_targets_from_either_revision(self):
        link = self.repo / "AGENTS.md"
        link.symlink_to("docs/guide.md")
        base = self.commit({})
        link.unlink()
        link.symlink_to("docs/notes.md")
        head = self.commit({"docs/guide.md": "edited", "docs/notes.md": "edited"})
        self.assert_high(self.classify(head, base), "AGENTS.md", "docs/guide.md",
                         "docs/notes.md", human=True)

    def test_raw_paths_preserved_in_json(self):
        name = "docs/☃ space\nAGENTS.md\nfile.py"
        self.assert_high(self.cli(self.commit({name: "pass"})), name)

    def test_human_boundaries_individually(self):
        base = self.base
        for name in (
            "AGENTS.md", "sub/AGENTS.md", "CLAUDE.md", "sub/GEMINI.md",
            "policy-v1.1/fleet-policy.yaml", "docs/policy-v2/readme.md",
            "tests/fleet-policy-new.yml", "tests/gates.json", "docs/fleet-policy-copy.md",
            "scripts/clavain-verify-tier.py", "scripts/clavain_verify_tier.py",
            "tests/test_review_gate.py", "tests/review-gate.md",
            "review-round-limit.py", "docs/admission-check.md", "src/enforcers/x.md",
            "AGENTS.override.md", "docs/CLAUDE.local.md", "tests/GEMINI.foo.md",
            "ci/fleet/new.py", "tests/structural/test_review_round_limit.py",
            "fixtures/hethor.py",
            "tests/clavain-review-gate.py", "tests/clavain_review_gate.py",
            "tests/test_admission.py", "tests/test_enforcer.py", "tests/test_verify_tier.py",
        ):
            with self.subTest(name=name):
                head = self.commit({name: "new"})
                data = self.classify(head, base)
                base = head
                self.assert_high(data, name, human=True)

    def test_any_script_is_human_owned_without_clavains_guard_list(self):
        base = self.base
        for name in ("scripts/fnmatch.py", "scripts/build.sh", "docs/scripts/helper.md"):
            with self.subTest(name=name):
                head = self.commit({name: "new"})
                self.assert_high(self.classify(head, base), name, human=True)
                base = head

    def as_clavain(self):
        """Treat this test's repository as Clavain."""
        started = patch.object(verify, "_CLAVAIN_ROOT", self.base)
        started.start()
        self.addCleanup(started.stop)

    def test_another_repository_cannot_use_the_guard_list(self):
        # Same path, same content as Clavain's own classifier.
        base = self.commit({"scripts/clavain_verify_tier.py": SCRIPT.read_text()})
        head = self.commit({"scripts/build.sh": "new"})
        self.assert_high(self.classify(head, base), "scripts/build.sh", human=True)

    def test_history_joined_to_another_project_keeps_the_wider_rule(self):
        self.as_clavain()
        self.git("checkout", "-q", "--orphan", "other")
        other = self.commit({"docs/other.md": "x"})
        self.git("checkout", "-q", "--detach", self.base)
        self.git("merge", "-q", "--allow-unrelated-histories", "-s", "ours",
                 "-m", "join", other)
        base = self.git("rev-parse", "HEAD").strip()
        head = self.commit({"scripts/build.sh": "new"})
        self.assert_high(self.classify(head, base), "scripts/build.sh", human=True)

    def test_shallow_clone_keeps_the_wider_rule(self):
        self.as_clavain()
        base = self.commit({"docs/more.md": "x"})
        head = self.commit({"scripts/build.sh": "new"})
        self.assert_high(self.classify(head, base), "scripts/build.sh")
        (self.repo / ".git/shallow").write_text(base + "\n")
        self.assert_high(self.classify(head, base), "scripts/build.sh", human=True)

    def test_failed_history_lookup_keeps_the_wider_rule(self):
        self.as_clavain()
        head = self.commit({"scripts/build.sh": "new"})
        self.assert_high(self.classify(head), "scripts/build.sh")
        git = verify._git

        def fail(repo, *args, **kwargs):
            if args[0] == "rev-list":
                raise ValueError("unreadable")
            return git(repo, *args, **kwargs)
        with patch.object(verify, "_git", side_effect=fail):
            self.assert_high(self.classify(head), "scripts/build.sh", human=True)

    def test_named_guards_and_import_shadows_need_a_human_merge(self):
        self.as_clavain()
        base = self.base
        for name in (
            *sorted(verify._GUARDS), "Scripts/Dispatch.sh", "scripts/clavain_review_gate.py",
            "scripts/review-round-limit.py", "AGENTS.md", "config/fleet-policy.yaml",
            "scripts/fnmatch.py", "scripts/yaml.py", "scripts/yaml/__init__.py",
            "scripts/json/decoder.py", "scripts/re.cpython-312-x86_64-linux-gnu.so",
            "scripts/model_catalog/__init__.py", "scripts/review_policy.abi3.so",
            "scripts/__pycache__/model_catalog.cpython-312.pyc", "hooks/signal.py",
            "yaml.py", "json.abi3.so", "yaml/__init__.py", "cmd/__init__.py",
        ):
            with self.subTest(name=name):
                self.git("checkout", "-q", "--detach", base)
                head = self.commit({name: "new"})
                self.assert_high(self.classify(head, base), name, human=True)

    def test_deleting_or_renaming_a_guard_needs_a_human_merge(self):
        self.as_clavain()
        base = self.commit({"scripts/dispatch.sh": "run"})
        self.git("mv", "scripts/dispatch.sh", "scripts/launch.sh")
        self.assert_high(self.classify(self.commit_index(), base),
                         "scripts/dispatch.sh", "scripts/launch.sh", human=True)

    def test_ordinary_scripts_need_review_but_not_a_human_merge(self):
        self.as_clavain()
        base = self.base
        for name in (
            "scripts/build.sh", "scripts/report.py", "scripts/notes.md", "scripts/data.json",
            "docs/scripts/helper.md", "tests/scripts/test_new.py", "scripts/tests/test_new.py",
            "scripts/elench/types.py", "hooks/session-start.sh", "config/other.yaml",
            "scripts/dispatch.sh.md", "cmd/tool/main.go", "json/data.txt", "config/not-guards.json",
        ):
            with self.subTest(name=name):
                self.git("checkout", "-q", "--detach", base)
                head = self.commit({name: "new"})
                self.assert_high(self.classify(head, base), name)

    def test_guard_symlinks_protect_their_targets(self):
        (self.repo / "scripts").mkdir()
        (self.repo / "scripts/dispatch.sh").symlink_to("../docs/run.md")
        (self.repo / "scripts/build.sh").symlink_to("../docs/build.md")
        (self.repo / "hooks").symlink_to("docs/hook-files")
        self.as_clavain()
        base = self.commit({})
        for name, human in (("docs/run.md", True), ("docs/build.md", False),
                            ("docs/hook-files/review-launch-gate.md", True)):
            with self.subTest(name=name):
                self.git("checkout", "-q", "--detach", base)
                head = self.commit({name: "new"})
                self.assert_high(self.classify(head, base), name, human=human)

    def test_instruction_and_ci_directories_even_under_tests(self):
        names = [f"tests/{folder}/note.md" for folder in (
            ".claude", ".codex", ".gemini", ".t3", "skills", "rules", "hooks",
            ".github", "ci", "migrations",
        )] + ["prompts/system.md", ".github/workflows/ci.yml", "ci/fleet/info.txt"]
        data = self.classify(self.commit(dict.fromkeys(names + ["docs/new.md"], "new")))
        self.assert_high(data, *names, human=True)
        self.assertEqual(data["tier_2_eligible_files"], 1)

    def test_build_schema_and_security_names_override_fixture_root(self):
        names = ["fixtures/" + name for name in (
            "Makefile", "Dockerfile.dev", "docker-compose.yml", "a.sh", "a.bash",
            "a.zsh", "a.ps1", "job.service", "job.timer", "package.json",
            "pnpm-lock.yaml", "go.mod", "go.sum", "Cargo.toml", "pyproject.toml",
            "requirements-dev.txt", "some-schema.txt", "x.sql", "auth.md",
            "sandbox/a.md", "confinement.md", "guard.md",
        )]
        self.assert_high(self.classify(self.commit(dict.fromkeys(names, "new"))), *names)

    def test_test_addition_only(self):
        head = self.commit({"tests/test_foo.py": "pass"})
        self.assert_low(self.classify(head))
        edited = self.commit({"tests/test_foo.py": "assert True"})
        self.assert_high(self.classify(edited, head), "tests/test_foo.py")

    def test_pure_test_and_static_fixture_allowlists(self):
        names = ["test/test_x.py", "tests/nested/x_test.PY", "__tests__/x_test.Go",
                 "tests/upper.test.TSX"]
        names += [f"tests/x.{tag}.{ext}" for tag in ("test", "spec")
                  for ext in ("ts", "tsx", "js", "jsx")]
        names += [f"{root}/nested/sample.{ext}" for root in ("fixtures", "testdata")
                  for ext in ("json", "csv", "md", "xml", "png", "jpg", "webp", "golden", "snap")]
        self.assert_low(self.classify(self.commit(dict.fromkeys(names, "new"))), len(names))

    def test_fixture_extensions_and_class_b_exclusions(self):
        names = [f"{root}/x.{ext}" for root in ("fixtures", "testdata")
                 for ext in ("py", "js", "ts", "ini", "toml", "cfg", "yaml", "yml", "sh", "txt")]
        names += ["fixtures/test_ok.py", "testdata/app.spec.ts", "fixtures/noext",
                  "fixtures/.data.json", "testdata/.snap", "tests/.hidden_test.go",
                  "__tests__/__mocks__/x.test.js", "testdata/nested/__MOCKS__/x.json",
                  "test/x", "tests/x", "__tests__/x", "tests/x.json", "tests/test_x.py.bak"]
        self.assert_high(self.classify(self.commit(dict.fromkeys(names, "x"))), *names)

    def test_test_basenames_outside_roots(self):
        names = ["src/foo_test.go", "src/plugins/test_evil.py", "src/a.test.ts",
                 "a.spec.ts", "src/a.test.js", "a.spec.js", "test_bar.py"]
        self.assert_high(self.classify(self.commit(dict.fromkeys(names, "new"))), *names)

    def test_harness_files_in_test_roots(self):
        names = ["tests/nested/" + name for name in (
            "conftest.py", "pytest.ini", "pyproject.toml", "setup.py", "setup.cfg",
            "__init__.py", ".gitattributes", "run.sh",
            ".pytest.ini", "tox.ini", "pytest.toml", "mod.py", "sitecustomize.py",
            "noxfile.py", "jest.config.js", "vitest.config.ts", ".mocharc.yml",
            "BUILD.bazel", "tsconfig.json", "fnmatch.py", "helpers.py",
        )]
        self.assert_high(self.classify(self.commit(dict.fromkeys(names, "x"))), *names)

    def test_existing_fixture_edits_and_deletions(self):
        base = self.commit({"fixtures/a.md": "a", "testdata/b.md": "b"})
        head = self.commit({"fixtures/a.md": "changed", "testdata/b.md": None})
        self.assert_high(self.classify(head, base), "fixtures/a.md", "testdata/b.md")

    def test_existing_enforcer_test_edit_is_human_owned(self):
        name = "tests/structural/test_review_round_limit.py"
        base = self.commit({name: "assert checked"})
        head = self.commit({name: "pass"})
        self.assert_high(self.classify(head, base), name, human=True)

    def test_markdown_fixture_and_docs_are_distinct_classes(self):
        head = self.commit({"fixtures/a.md": "fixture", "docs/a.md": "guide"})
        self.assert_high(self.classify(head), "fixtures/a.md")

    def test_test_and_production_edit(self):
        data = self.classify(self.commit({"tests/test_foo.py": "pass", "src/foo.py": "x = 2"}))
        self.assert_high(data, "src/foo.py")
        self.assertFalse(data["prod_hashes_unchanged"])

    def test_test_and_deleted_production_file(self):
        data = self.classify(self.commit({"tests/test_bar.py": "pass", "src/foo.py": None}))
        self.assert_high(data, "src/foo.py")
        self.assertFalse(data["prod_hashes_unchanged"])

    def test_test_deletion_is_not_an_addition_or_edit(self):
        self.assert_high(self.classify(self.commit({"tests/test_old.py": None})), "tests/test_old.py")

    def test_mixed_docs_and_test_code_not_pure_test_change(self):
        data = self.classify(self.commit({"tests/test_bar.py": "pass", "docs/guide.md": "new"}))
        self.assertEqual(data["tier"], "TIER_1")
        self.assertFalse(data["prod_hashes_unchanged"])

    def test_binary_edit_and_near_misses(self):
        changes = {"assets/data.bin": b"\0after", "src/tests/foo.py": "x",
                   "test_utils/data.json": "{}", "docs/code.py.md.exe": "x"}
        self.assert_high(self.classify(self.commit(changes)), *changes)

    def test_symlink(self):
        (self.repo / "docs/link.md").symlink_to("../src/foo.py")
        self.assert_high(self.classify(self.commit({})), "docs/link.md")

    def test_executable_bit(self):
        (self.repo / "docs/notes.md").chmod(0o755)
        self.assert_high(self.classify(self.commit({})), "docs/notes.md")

    def test_file_type_change(self):
        path = self.repo / "docs/notes.md"
        path.unlink()
        path.symlink_to("../src/foo.py")
        self.assert_high(self.classify(self.commit({})), "docs/notes.md")

    def test_rename_checks_both_sides(self):
        self.git("mv", "src/auth.py", "docs/auth.md")
        data = self.classify(self.commit_index())
        self.assert_high(data, "src/auth.py", "docs/auth.md")
        self.assertEqual(data["files_inspected"], 2)

    def test_rename_enforcer_to_apparent_doc(self):
        base = self.commit({"AGENTS.md": "instructions"})
        self.git("mv", "AGENTS.md", "docs/regular.md")
        self.assert_high(self.classify(self.commit_index(), base), "AGENTS.md", human=True)

    def test_gitlink_bump_even_with_ignore_config(self):
        self.git("update-index", "--add", "--cacheinfo", f"160000,{self.base},tests/lib")
        base = self.commit_index()
        self.git("update-index", "--cacheinfo", f"160000,{base},tests/lib")
        self.git("config", "diff.ignoreSubmodules", "all")
        self.assert_high(self.classify(self.commit_index(), base), "tests/lib")

    def test_empty_diff_fails_closed(self):
        self.assertIn("empty", str(self.cli(self.base, code=2)["reasons"]))

    def test_requires_ancestor_even_for_pure_docs(self):
        head = self.commit({"docs/guide.md": "new"})
        other = self.git("commit-tree", head + "^{tree}", "-m", "unrelated")
        for base, tip in ((self.base, other), (head, self.base)):
            with self.subTest(base=base, tip=tip):
                data = self.classify(tip, base)
                self.assertEqual(data["tier"], "TIER_1")
                self.assertFalse(data["prod_hashes_unchanged"])
                self.assertIn("merge-base", str(data["reasons"]))

    def test_missing_broken_and_draft_policy_cli(self):
        head = self.commit({"guide.md": "hello"})
        path = self.root / "bad.yaml"
        for raw in (None, "[", POLICY.read_text().replace("status: ratified", "status: draft")):
            if raw is not None:
                path.write_text(raw)
            self.assertIn("policy", str(self.cli(head, path, code=2)["reasons"]))

    def test_only_full_commit_ids(self):
        head = self.commit({"docs/guide.md": "hello"})
        for bad in ("HEAD", self.base[:12], "f" * 40, "0" * 39 + "z", self.base + "\n",
                    self.git("rev-parse", "HEAD^{tree}"), self.git("rev-parse", "HEAD:docs/guide.md")):
            with self.subTest(bad=bad):
                self.assertEqual(self.classify(head, bad)["tier"], "TIER_1")
                self.assertEqual(self.classify(bad)["tier"], "TIER_1")
        self.cli("HEAD", code=2)
        self.assert_low(self.classify(head.upper()))

    def test_non_repository(self):
        data = verify.classify_diff(self.root, self.base, self.base, POLICY)
        self.assertEqual(data["tier"], "TIER_1")
        self.assertIn("git", str(data["reasons"]))

    def test_nested_directory_cannot_select_parent_repo(self):
        head = self.commit({"docs/guide.md": "updated"})
        data = verify.classify_diff(self.repo / "docs", self.base, head, POLICY)
        self.assertEqual(data["tier"], "TIER_1")
        self.assertTrue(data["reasons"][0].startswith("error:"))

    def test_policy_pin_library_and_cli(self):
        head = self.commit({"docs/guide.md": "updated"})
        pin = hashlib.sha256(POLICY.read_bytes()).hexdigest()
        self.assert_low(self.cli(head, POLICY, "--expected-policy-sha256", pin.upper()))
        for bad in ("", "0" * 64, pin[:-1], "g" * 64, pin + "\n"):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    verify.load_ratified_policy(POLICY, expected_policy_sha256=bad)
                data = verify.classify_diff(self.repo, self.base, head, POLICY,
                                            expected_policy_sha256=bad)
                self.assertEqual(data, self.cli(head, POLICY, "--expected-policy-sha256",
                                                bad, code=2))
                self.assertIn("policy", str(data["reasons"]))

    def test_direct_execution_ignores_sibling_modules(self):
        script = self.root / SCRIPT.name
        script.write_bytes(SCRIPT.read_bytes())
        script.chmod(0o755)
        (self.root / "fnmatch.py").write_text("raise RuntimeError('shadowed')")
        head = self.commit({"docs/guide.md": "updated"})
        result = subprocess.run([str(script), "--repo", str(self.repo), "--base", self.base,
                                 "--head", head, "--policy", str(POLICY)],
                                env=self.env, text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_low(json.loads(result.stdout))

    def test_missing_unchanged_instruction_blob_fails_closed(self):
        base = self.commit({"AGENTS.md": "@docs/notes.md"})
        head = self.commit({"docs/notes.md": "changed"})
        oid = self.git("rev-parse", "HEAD:AGENTS.md")
        (self.repo / ".git/objects" / oid[:2] / oid[2:]).unlink()
        data = self.classify(head, base)
        self.assertEqual(data["tier"], "TIER_1")
        self.assertTrue(data["reasons"][0].startswith("error:"))

    def test_no_author_override_flags(self):
        head = self.commit({"foo.py": "pass"})
        for flag in ("--tier=TIER_2", "--low-risk", "--label=docs"):
            result = subprocess.run(
                [sys.executable, str(SCRIPT), "--repo", str(self.repo), "--base", self.base,
                 "--head", head, "--policy", str(POLICY), flag],
                env=self.env, capture_output=True, text=True,
            )
            self.assertEqual(result.returncode, 2)
            self.assertIn("unrecognized arguments", result.stderr)

    def test_replacement_ref_cannot_hide_change(self):
        docs = self.commit({"docs/new.md": "new"})
        head = self.commit({"src/foo.py": "x = 2"})
        self.git("replace", head, docs)
        self.assert_high(self.classify(head), "src/foo.py")

    def test_missing_blob_under_docs(self):
        head = self.commit({"guide.md": "unique missing contents"})
        oid = self.git("rev-parse", "HEAD:guide.md")
        (self.repo / ".git/objects" / oid[:2] / oid[2:]).unlink()
        self.cli(head, code=2)

    def test_missing_blob_does_not_erase_human_boundary(self):
        head = self.commit({"AGENTS.md": "missing instructions"})
        oid = self.git("rev-parse", "HEAD:AGENTS.md")
        (self.repo / ".git/objects" / oid[:2] / oid[2:]).unlink()
        self.assertTrue(self.cli(head, code=2)["human_enforcer_change"])

    def test_malformed_raw_stream_cannot_grant_tier_two(self):
        head = self.commit({"guide.md": "new"})
        header = b":000000 100644 " + b"0" * 40 + b" " + b"1" * 40
        # Git cannot normally emit truncated, unmerged or unknown records
        # between commits. Inject them only at the raw output boundary.
        git = verify._git
        for suffix in (b" X\0guide.md\0", b" U\0guide.md\0", b" R100\0a.md\0b.md\0",
                       b" A\0guide.md", b" A\0\0", b" M\0guide.md\0"):
            def read(repo, command, *args, **kwargs):
                if command == "diff":
                    return header + suffix
                return git(repo, command, *args, **kwargs)

            with self.subTest(suffix=suffix), patch.object(verify, "_git", read):
                data = self.classify(head)
                self.assertEqual(data["tier"], "TIER_1")
                self.assertTrue(data["reasons"][0].startswith("error:"))

    def test_r3_repo_root_markdown_links_from_commands_agents_and_hops(self):
        base = self.commit({
            ".claude/commands/deploy.md": "Follow [the runbook](docs/deploy.md)\n",
            ".claude/agents/rev.md": "See [checklist](docs/review.md)\n",
            "pkg/CLAUDE.md": "Obey [rules](docs/pkg_rules.md)\n",
            "CLAUDE.md": "@docs/a.md\n",
            "docs/a.md": "Next [b](docs/b.md)\n",
            "docs/deploy.md": "v1",
            "docs/review.md": "v1",
            "docs/pkg_rules.md": "v1",
            "docs/b.md": "v1",
            "docs/unrelated.md": "v1",
        })
        for path in ("docs/deploy.md", "docs/review.md", "docs/pkg_rules.md", "docs/b.md"):
            with self.subTest(path=path):
                self.git("reset", "--hard", base)
                self.assert_high(self.classify(self.commit({path: "v2"}), base), path)
        self.git("reset", "--hard", base)
        self.assert_low(self.classify(self.commit({"docs/unrelated.md": "v2"}), base))

    def test_r3_additional_link_syntaxes_html_escapes_blockquotes_backslashes(self):
        base = self.commit({
            "AGENTS.md": (
                "<a href=docs/unquoted.md>u</a>\n"
                "[esc](docs/my\\_rules.md)\n"
                "[ent](docs/ent&#46;md)\n"
                "[bs](docs\\win.md)\n"
                "> [q1]: docs/quoted_def.md\n"
                "- [l1]: docs/list_def.md\n"
            ),
            "docs/unquoted.md": "v1",
            "docs/my_rules.md": "v1",
            "docs/ent.md": "v1",
            "docs/win.md": "v1",
            "docs/quoted_def.md": "v1",
            "docs/list_def.md": "v1",
        })
        for path in ("docs/unquoted.md", "docs/my_rules.md", "docs/ent.md",
                     "docs/win.md", "docs/quoted_def.md", "docs/list_def.md"):
            with self.subTest(path=path):
                self.git("reset", "--hard", base)
                self.assert_high(self.classify(self.commit({path: "v2"}), base), path)

    def test_r3_binary_assets_and_root_links_do_not_break_unrelated_tier_two(self):
        png = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\xff\xfe"
        base = self.commit({
            "AGENTS.md": "![diagram](docs/diagram.png)\n[repo](/)\n",
            "docs/diagram.png": png,
            "skills/demo/assets/logo.png": png,
            "docs/unrelated.md": "v1",
        })
        # Binary assets referenced by instructions stay TIER_1 if edited...
        self.assert_high(self.classify(self.commit({"docs/diagram.png": png + b"1"}), base),
                         "docs/diagram.png")
        # ...but do not blow up UTF-8 decoding or taint unrelated docs edits.
        self.git("reset", "--hard", base)
        self.assert_low(self.classify(self.commit({"docs/unrelated.md": "v2"}), base))

    def test_r4_arbitrary_binary_assets_latin1_and_bad_percent_links_do_not_crash(self):
        zip_bytes = b"PK\x03\x04\x14\x00\x00\x00\x08\x00\xff\xfe"
        elf_bytes = b"\x7fELF\x02\x01\x01\x00\x00\x00\xff\xfe"
        latin1_md = b"See [rule](docs/caf\xe9_rule.md) and [ok](docs/linked.md)\n"
        base = self.commit({
            "AGENTS.md": "Read [bad](docs/%ff.md) and [good](docs/linked.md)\n",
            "skills/pptx/templates/deck.pptx": zip_bytes,
            ".claude/hooks/bin/guard": elf_bytes,
            "hooks/compiled.pyc": b"\xcb\r\r\n\x00\x00\x00\x00\xff",
            ".claude/commands/cafe.md": latin1_md,
            "docs/linked.md": "v1",
            "docs/unrelated.md": "v1",
            "src/app.py": "x = 1\n",
        })
        # Linked doc still triggers TIER_1 cleanly...
        self.assert_high(self.classify(self.commit({"docs/linked.md": "v2"}), base), "docs/linked.md")
        # ...unrelated doc stays TIER_2 without classifier_error...
        self.git("reset", "--hard", base)
        self.assert_low(self.classify(self.commit({"docs/unrelated.md": "v2"}), base))
        # ...and normal TIER_1 code PR classifies cleanly without error: reason!
        self.git("reset", "--hard", base)
        code = self.classify(self.commit({"src/app.py": "x = 2\n"}), base)
        self.assertEqual(code["tier"], "TIER_1")
        self.assertFalse(any(r.startswith("error:") for r in code["reasons"]), code)

    def test_r3_dot_dirs_prod_symlinks_extra_roots_and_abs_reentry_symlink(self):
        (self.repo / "src").mkdir(exist_ok=True)
        (self.repo / "src/plugins").symlink_to("../tests/plugins")
        (self.repo / "src/templates").symlink_to("../docs/tmpl")
        reentry = f"{self.repo}/../{self.repo.name}/docs/reentry.md"
        (self.repo / "AGENTS.md").symlink_to(reentry)
        base = self.commit({
            ".cursorrules": "Read [c](docs/cursor.md)\n",
            ".github/copilot-instructions.md": "Read [g](docs/copilot.md)\n",
            "docs/cursor.md": "v1",
            "docs/copilot.md": "v1",
            "docs/reentry.md": "v1",
            "docs/tmpl/page.md": "v1",
        })
        for path, body, human in (
            ("tests/.cfg/test_x.py", "pass", False),
            ("tests/plugins/test_evil.py", "pass", False),
            ("docs/tmpl/page.md", "v2", False),
            ("docs/reentry.md", "v2", True),
            ("docs/cursor.md", "v2", False),
            ("docs/copilot.md", "v2", False),
        ):
            with self.subTest(path=path):
                self.git("reset", "--hard", base)
                self.assert_high(self.classify(self.commit({path: body}), base), path, human=human)


if __name__ == "__main__":
    unittest.main()
