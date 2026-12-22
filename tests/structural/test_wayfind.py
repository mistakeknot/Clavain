"""Wayfind tests: body helpers in isolation, then the four subcommands against a real bd."""
import datetime as dt
import json
import os
import shutil
import subprocess

import pytest

import wayfind


# ---------------------------------------------------------------------------
# Body helpers
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("text, expected", [
    ("Nothing about pricing.", ["Nothing about pricing."]),                          # prose, verbatim
    ("- billing\n* hosting", ["- billing", "- hosting"]),                            # bullets, normalised
    ("Not covered:\n- billing\nAnd hosting.", ["Not covered:", "- billing", "And hosting."]),   # mixed, in order
    ("", []), ("  \n ", []),                                                        # empty
])
def test_scope_lines_renders_prose_bullets_and_mixed_text(text, expected):
    assert wayfind.scope_lines(text) == expected


def test_tree_progress_counts_the_leaves_the_tree_lists():
    leaf = lambda s: {"id": "x", "title": "t", "status": s, "children": []}   # noqa: E731
    tree = [leaf("closed"), {"id": "p", "title": "t", "status": "in_progress",
                             "children": [leaf("closed"), leaf("open")]}]
    assert wayfind.tree_progress(tree) == (2, 3)
    assert wayfind.tree_progress([]) == (0, 0)


def test_a_dash_c_after_the_subcommand_is_refused_with_a_hint(capsys):
    assert wayfind.main(["render", "wm-1", "-C", "/tmp/x"]) == wayfind.EXIT_USAGE
    err = capsys.readouterr().err
    assert "-C must come before the subcommand" in err and "wayfind -C /tmp/x render" in err


def test_render_parse_round_trip_keeps_sections_and_source():
    sections = {"Destination": "A spec for X.", "Out of scope": "- billing", "Notes": "",
                "Not yet specified": "- storage\n- auth"}
    body = wayfind.render_body(sections, "card pick 2026-10-17")
    parsed = wayfind.parse_body(body)
    assert parsed["Destination"] == "A spec for X."
    assert wayfind.bullets(parsed["Not yet specified"]) == ["storage", "auth"]
    digest, source = wayfind.targets_marker(body)
    assert source == "card pick 2026-10-17"
    assert digest == wayfind.targets_digest(parsed)


def test_target_digest_ignores_non_target_sections():
    a = {"Destination": "D", "Out of scope": "O", "Notes": "one"}
    b = {"Destination": "D", "Out of scope": "O", "Notes": "two", "Not yet specified": "- x"}
    assert wayfind.targets_digest(a) == wayfind.targets_digest(b)
    assert wayfind.targets_digest(a) != wayfind.targets_digest({**a, "Destination": "D2"})


def test_source_cannot_close_the_marker_comment():
    body = wayfind.render_body({"Destination": "D"}, "evil --> <!-- x\nnewline")
    assert wayfind.targets_marker(body)[1] == "evil  <!-- x newline"


def test_check_targets_refuses_edited_destination():
    body = wayfind.render_body({"Destination": "D", "Out of scope": "O"}, "ruling")
    edited = body.replace("## Destination\nD", "## Destination\nD, and also build it")
    with pytest.raises(wayfind.RuleError, match="without a cited source"):
        wayfind.check_targets("m", edited, wayfind.parse_body(edited))


def test_ticket_type_requires_exactly_one_label():
    assert wayfind.ticket_type({"labels": ["wayfinder:research"]}) == "research"
    assert wayfind.ticket_type({"labels": ["wayfinder:research", "wayfinder:task"]}) is None
    assert wayfind.ticket_type({"labels": None}) is None


def test_spec_rejects_unknown_type(tmp_path):
    spec = tmp_path / "s.json"
    spec.write_text(json.dumps({"tickets": [{"type": "build", "title": "do it"}]}))
    with pytest.raises(wayfind.WayfindError, match="type must be one of"):
        wayfind.load_spec(str(spec))


def test_empty_out_of_scope_hashes_like_its_placeholder():
    body = wayfind.render_body({"Destination": "D", "Out of scope": ""}, "ruling")
    wayfind.check_targets("m", body, wayfind.parse_body(body))


@pytest.mark.parametrize("tickets, match", [
    ([{"key": "a", "type": "task", "title": "A"}, {"key": "a", "type": "task", "title": "B"}], "duplicate key"),
    ([{"type": "task", "title": "A", "blocked_by": ["nope"]}], "neither a spec key"),
    ([{"key": "a", "type": "task", "title": "A", "blocked_by": ["b"]},
      {"key": "b", "type": "task", "title": "B", "blocked_by": ["a"]}], "cycle"),
    ([{"type": "task", "title": 7}], "title must be a string"),
    ([{"type": "task", "title": "A", "extra": 1}], "unknown key"),
])
def test_bad_spec_is_refused_before_ordering(tmp_path, tickets, match):
    spec = tmp_path / "s.json"
    spec.write_text(json.dumps({"tickets": tickets}))
    with pytest.raises(wayfind.WayfindError, match=match):
        wayfind.creation_order(wayfind.load_spec(str(spec))["tickets"], set())


def test_creation_order_puts_blockers_first(tmp_path):
    spec = tmp_path / "s.json"
    spec.write_text(json.dumps({"tickets": [{"key": "b", "type": "task", "title": "B", "blocked_by": ["a"]},
                                            {"key": "a", "type": "task", "title": "A"}]}))
    order = wayfind.creation_order(wayfind.load_spec(str(spec))["tickets"], set())
    assert [t["key"] for t in order] == ["a", "b"]


def test_record_line_round_trips_and_cannot_close_its_comment():
    payload = {"v": 1, "kind": "resolved", "answer_sha256": "0" * 64, "summary": "a --> b <!-- c",
               "source": "s", "supersedes": ""}
    line = wayfind.record_line(payload)
    assert line.count("-->") == 1 and line.endswith("-->")
    assert wayfind.parse_records([{"text": f"Resolution:\nx\n\n{line}\n"}]) == ([payload], 0)
    bad = '<!-- wayfind:resolution v1 {"v": 2} -->'
    assert wayfind.parse_records([{"text": bad}, {"text": "plain"}]) == ([], 1)


def test_bd_timeout_exits_as_usage_error(monkeypatch, capsys):
    def slow(*args, **kwargs):
        raise subprocess.TimeoutExpired(args[0], 120)
    monkeypatch.setattr(wayfind.subprocess, "run", slow)
    assert wayfind.main(["lint", "wf-1"]) == wayfind.EXIT_USAGE
    assert "timed out" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# Real bd
# ---------------------------------------------------------------------------

BD = shutil.which("bd")
needs_bd = pytest.mark.skipif(BD is None, reason="bd not installed")


@pytest.fixture(scope="module")
def beads(tmp_path_factory):
    """One embedded beads database for the module; each test charts its own map."""
    root = tmp_path_factory.mktemp("beads")
    with pytest.MonkeyPatch.context() as mp:
        for name in [k for k in os.environ if k.startswith("BEADS_")]:
            mp.delenv(name)
        subprocess.run(["git", "init", "-q", str(root)], check=True)
        subprocess.run([str(BD), "init", "-q", "-p", "wf"], cwd=root, check=True, capture_output=True)
        yield root


def run(beads, *argv):
    return wayfind.main(["-C", str(beads), *argv])


def all_ids(bd):
    return {i["id"] for i in bd.json("list", "--all", "--limit", "0")}


def ticket_id(bd, map_id, title):
    return next(t["id"] for t in wayfind.map_tickets(bd, map_id) if t["title"] == title)


def chart_map(beads, tmp_path, tickets, fog=("storage layout",), source="card pick"):
    spec = tmp_path / "spec.json"
    spec.write_text(json.dumps({"tickets": tickets, "fog": list(fog)}))
    bd = wayfind.Bd(directory=str(beads))
    before = {i["id"] for i in bd.json("list", "--all", "--limit", "0")}
    assert run(beads, "chart", "--title", "spec for X", "--destination", "A spec for X.",
               "--out-of-scope", "- billing", "--source", source, "--tickets", str(spec)) == 0
    new = [i for i in bd.json("list", "--all", "--limit", "0") if i["id"] not in before]
    map_id = next(i["id"] for i in new if wayfind.MAP_LABEL in (i.get("labels") or []) and not i.get("parent"))
    return bd, map_id


@needs_bd
def test_chart_creates_typed_tickets_with_deps_and_no_map_label(beads, tmp_path):
    bd, map_id = chart_map(beads, tmp_path, [
        {"key": "q", "type": "grilling", "title": "Who owns X?"},
        {"key": "r", "type": "research", "title": "Prior art for X", "blocked_by": ["q"]},
    ])
    kids = {t["title"]: t for t in wayfind.map_tickets(bd, map_id)}
    assert kids["Who owns X?"]["labels"] == ["wayfinder:grilling"]
    assert kids["Prior art for X"]["labels"] == ["wayfinder:research"]
    blockers = [d["depends_on_id"] for d in kids["Prior art for X"].get("dependencies") or [] if d["type"] == "blocks"]
    assert blockers == [kids["Who owns X?"]["id"]]
    report = wayfind.evaluate(bd, map_id, 7, 14)
    assert report["errors"] == [] and report["warnings"] == []
    assert report["fog"] == 1 and report["open"] == 2


@needs_bd
def test_new_map_needs_source(beads, capsys):
    assert run(beads, "chart", "--title", "t", "--destination", "D") == wayfind.EXIT_RULE
    assert "--source" in capsys.readouterr().err


@needs_bd
def test_chart_refuses_over_cap(beads, tmp_path):
    spec = tmp_path / "many.json"
    spec.write_text(json.dumps({"tickets": [{"type": "research", "title": f"r{i}"} for i in range(8)]}))
    bd = wayfind.Bd(directory=str(beads))
    before = all_ids(bd)
    assert run(beads, "chart", "--title", "t", "--destination", "D", "--source", "s",
               "--tickets", str(spec)) == wayfind.EXIT_RULE
    assert all_ids(bd) == before


@needs_bd
def test_ready_holds_second_hitl_ticket_while_one_is_claimed(beads, tmp_path, capsys):
    bd, map_id = chart_map(beads, tmp_path, [
        {"type": "grilling", "title": "G1"}, {"type": "prototype", "title": "P1"},
        {"type": "research", "title": "R1"},
    ])
    capsys.readouterr()
    assert run(beads, "ready", map_id, "--json") == 0
    assert {t["title"] for t in json.loads(capsys.readouterr().out)["frontier"]} == {"G1", "P1", "R1"}
    g1 = next(t for t in wayfind.map_tickets(bd, map_id) if t["title"] == "G1")
    bd.claim(g1["id"])
    assert run(beads, "ready", map_id, "--json") == 0
    out = json.loads(capsys.readouterr().out)
    assert [t["title"] for t in out["frontier"]] == ["R1"]
    assert out["hitl_in_flight"] == [g1["id"]]


@needs_bd
def test_resolve_hitl_needs_source_then_records_decision(beads, tmp_path):
    bd, map_id = chart_map(beads, tmp_path, [{"type": "grilling", "title": "Who owns X?"}])
    ticket = wayfind.map_tickets(bd, map_id)[0]["id"]
    assert run(beads, "resolve", ticket, "--answer", "Team A.") == wayfind.EXIT_RULE
    assert run(beads, "resolve", ticket, "--answer", "Team A owns it.\nMore detail.",
               "--source", "card pick") == 0
    closed = bd.show(ticket)
    assert closed["status"] == "closed" and "source: card pick" in closed["close_reason"]
    records, malformed = wayfind.parse_records(bd.comments(ticket))
    assert malformed == 0 and len(records) == 1
    assert records[0]["summary"] == "Team A owns it." and records[0]["source"] == "card pick"
    report = wayfind.evaluate(bd, map_id, 7, 14)
    assert report["errors"] == []
    assert report["decisions"] == [{"id": ticket, "title": "Who owns X?", "summary": "Team A owns it.",
                                    "source": "card pick", "superseded_by": None}]


@needs_bd
def test_resolve_refuses_blocked_ticket(beads, tmp_path):
    bd, map_id = chart_map(beads, tmp_path, [
        {"key": "a", "type": "research", "title": "A"},
        {"key": "b", "type": "research", "title": "B", "blocked_by": ["a"]},
    ])
    b = next(t["id"] for t in wayfind.map_tickets(bd, map_id) if t["title"] == "B")
    assert run(beads, "resolve", b, "--answer", "x") == wayfind.EXIT_RULE
    assert bd.show(b)["status"] != "closed"


@needs_bd
def test_edited_destination_is_a_lint_error_and_blocks_resolve(beads, tmp_path):
    bd, map_id = chart_map(beads, tmp_path, [{"type": "research", "title": "R"}])
    body = bd.show(map_id)["description"]
    bd.set_description(map_id, body.replace("A spec for X.", "A spec for X, then build it."))
    assert run(beads, "lint", map_id) == wayfind.EXIT_RULE
    ticket = wayfind.map_tickets(bd, map_id)[0]["id"]
    assert run(beads, "resolve", ticket, "--answer", "found it") == wayfind.EXIT_RULE
    # Recording the change with a source makes the map valid again.
    assert run(beads, "chart", "--map", map_id, "--destination", "A spec for X, then build it.",
               "--source", "ruling r1") == 0
    assert run(beads, "lint", map_id) == 0


@needs_bd
def test_graduate_fog_and_supersede(beads, tmp_path):
    bd, map_id = chart_map(beads, tmp_path, [{"type": "research", "title": "R"}], fog=("storage", "auth"))
    r = wayfind.map_tickets(bd, map_id)[0]["id"]
    assert run(beads, "resolve", r, "--answer", "Use Postgres.") == 0
    spec = tmp_path / "next.json"
    spec.write_text(json.dumps({"graduate": ["storage"],
                                "tickets": [{"type": "revisit", "title": "Revisit storage"}]}))
    assert run(beads, "chart", "--map", map_id, "--tickets", str(spec)) == 0
    assert wayfind.evaluate(bd, map_id, 7, 14)["fog"] == 1
    rev = ticket_id(bd, map_id, "Revisit storage")
    # A revisit is HITL: it needs the owner's answer and the decision it replaces.
    assert run(beads, "resolve", rev, "--answer", "Use SQLite.", "--supersedes", r) == wayfind.EXIT_RULE
    assert run(beads, "resolve", rev, "--answer", "Use SQLite.", "--source", "ruling") == wayfind.EXIT_RULE
    assert run(beads, "resolve", rev, "--answer", "Use SQLite.", "--source", "ruling",
               "--supersedes", rev) == wayfind.EXIT_RULE
    assert bd.show(rev)["status"] != "closed"
    body = bd.show(map_id)["description"]
    assert run(beads, "resolve", rev, "--answer", "Use SQLite.", "--source", "ruling", "--supersedes", r) == 0
    assert bd.show(map_id)["description"] == body
    assert wayfind.SUPERSEDED_LABEL in bd.show(r)["labels"]
    assert wayfind.superseded_by(bd.comments(r)) == [rev]
    report = wayfind.evaluate(bd, map_id, 7, 14)
    assert report["errors"] == []
    assert {d["id"]: d["superseded_by"] for d in report["decisions"]} == {r: rev, rev: None}


@needs_bd
def test_supersedes_must_name_a_resolved_ticket_of_the_same_map(beads, tmp_path):
    bd, map_id = chart_map(beads, tmp_path, [{"type": "research", "title": "R"},
                                             {"type": "revisit", "title": "Rev"}])
    _, other_map = chart_map(beads, tmp_path, [{"type": "research", "title": "Elsewhere"}])
    r, rev = ticket_id(bd, map_id, "R"), ticket_id(bd, map_id, "Rev")
    elsewhere = ticket_id(bd, other_map, "Elsewhere")
    assert run(beads, "resolve", elsewhere, "--answer", "x") == 0
    base = ["resolve", rev, "--answer", "y", "--source", "ruling"]
    assert run(beads, *base, "--supersedes", r) == wayfind.EXIT_RULE          # still open
    assert run(beads, *base, "--supersedes", elsewhere) == wayfind.EXIT_RULE  # other map
    assert run(beads, *base, "--supersedes", r, "--invalidated") == wayfind.EXIT_USAGE
    assert bd.show(rev)["status"] != "closed"


@needs_bd
def test_divergence_alarm_and_stale_alarm(beads, tmp_path):
    bd, map_id = chart_map(beads, tmp_path, [{"type": "research", "title": f"R{i}"} for i in range(4)])
    ids = [t["id"] for t in wayfind.map_tickets(bd, map_id)]
    assert run(beads, "resolve", ids[0], "--answer", "kept") == 0
    for t in ids[1:3]:
        assert run(beads, "resolve", t, "--answer", "moot", "--invalidated") == 0
    report = wayfind.evaluate(bd, map_id, 7, 14)
    assert report["invalidated"] == 2 and report["resolved"] == 1
    assert any(a.startswith("diverging") for a in report["alarms"])
    assert run(beads, "lint", map_id) == wayfind.EXIT_ALARM
    later = dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=30)
    assert any(a.startswith("stale") for a in wayfind.evaluate(bd, map_id, 7, 14, now=later)["alarms"])


@needs_bd
def test_empty_out_of_scope_lints_clean(beads, tmp_path):
    spec = tmp_path / "spec.json"
    spec.write_text(json.dumps({"tickets": [{"type": "task", "title": "T"}]}))
    bd = wayfind.Bd(directory=str(beads))
    before = all_ids(bd)
    assert run(beads, "chart", "--title", "t", "--destination", "D", "--source", "s", "--tickets", str(spec)) == 0
    map_id = next(i for i in all_ids(bd) - before if wayfind.MAP_LABEL in (bd.show(i).get("labels") or []))
    assert run(beads, "lint", map_id) == 0


@needs_bd
def test_bad_spec_writes_nothing_even_without_dry_run(beads, tmp_path):
    bd, map_id = chart_map(beads, tmp_path, [{"key": "a", "type": "task", "title": "A"}])
    spec = tmp_path / "cycle.json"
    spec.write_text(json.dumps({"tickets": [{"key": "x", "type": "task", "title": "X", "blocked_by": ["y"]},
                                            {"key": "y", "type": "task", "title": "Y", "blocked_by": ["x"]}]}))
    before, body = all_ids(bd), bd.show(map_id)["description"]
    for extra in (["--dry-run"], []):
        assert run(beads, "chart", "--map", map_id, "--tickets", str(spec), *extra) == wayfind.EXIT_USAGE
    assert all_ids(bd) == before and bd.show(map_id)["description"] == body


@needs_bd
def test_chart_failure_part_way_leaves_the_body_unchanged(beads, tmp_path, monkeypatch, capsys):
    bd, map_id = chart_map(beads, tmp_path, [{"type": "task", "title": "A"}], fog=("storage", "auth"))
    body = bd.show(map_id)["description"]
    spec = tmp_path / "next.json"
    spec.write_text(json.dumps({"graduate": ["storage"], "tickets": [
        {"key": "p", "type": "research", "title": "P"}, {"key": "q", "type": "research", "title": "Q"}]}))
    real_create, calls = wayfind.Bd.create, []

    def flaky(self, *args, **kwargs):
        calls.append(args[0])
        if len(calls) == 2:
            raise wayfind.WayfindError("bd create failed: injected")
        return real_create(self, *args, **kwargs)
    monkeypatch.setattr(wayfind.Bd, "create", flaky)
    capsys.readouterr()
    assert run(beads, "chart", "--map", map_id, "--tickets", str(spec)) == wayfind.EXIT_USAGE
    assert "the map body is unchanged" in capsys.readouterr().err
    assert bd.show(map_id)["description"] == body
    assert wayfind.evaluate(bd, map_id, 7, 14)["fog"] == 2


@needs_bd
def test_resolve_finishes_a_partial_run_and_is_idempotent(beads, tmp_path, monkeypatch, capsys):
    bd, map_id = chart_map(beads, tmp_path, [{"type": "research", "title": "R"}])
    r = ticket_id(bd, map_id, "R")
    real_close = wayfind.Bd.close

    def broken(self, issue_id, reason):
        raise wayfind.WayfindError("bd close failed: injected")
    monkeypatch.setattr(wayfind.Bd, "close", broken)
    assert run(beads, "resolve", r, "--answer", "Use Postgres.") == wayfind.EXIT_USAGE
    monkeypatch.setattr(wayfind.Bd, "close", real_close)
    assert bd.show(r)["status"] != "closed"
    # The record is already there, so a different answer is refused, not added.
    assert run(beads, "resolve", r, "--answer", "Use SQLite.") == wayfind.EXIT_RULE
    assert run(beads, "resolve", r, "--answer", "Use Postgres.", "--summary", "other") == wayfind.EXIT_RULE
    # A retry with the same arguments finishes the job, then has nothing left to do.
    capsys.readouterr()
    assert run(beads, "resolve", r, "--answer", "Use Postgres.") == 0
    assert "finished an earlier partial run" in capsys.readouterr().out
    assert bd.show(r)["status"] == "closed"
    assert run(beads, "resolve", r, "--answer", "Use Postgres.") == 0
    assert "nothing to do" in capsys.readouterr().out
    assert len(wayfind.parse_records(bd.comments(r))[0]) == 1
    assert wayfind.evaluate(bd, map_id, 7, 14)["errors"] == []
    # A different answer after closing is a reversal, not a retry.
    assert run(beads, "resolve", r, "--answer", "Use SQLite.") == wayfind.EXIT_RULE


@needs_bd
def test_resolve_refuses_a_ticket_closed_outside_wayfind(beads, tmp_path):
    bd, map_id = chart_map(beads, tmp_path, [{"type": "research", "title": "R"}])
    r = ticket_id(bd, map_id, "R")
    bd.close(r, "done by hand")
    assert run(beads, "resolve", r, "--answer", "x") == wayfind.EXIT_RULE
    errors = wayfind.evaluate(bd, map_id, 7, 14)["errors"]
    assert any("closed without a wayfind resolution record" in e for e in errors)


@needs_bd
@pytest.mark.parametrize("configured_actor", ["Configured Owner", None], ids=["config-actor", "caller-git-name"])
def test_stock_claim_resumes_and_releases_with_directory_override(tmp_path, monkeypatch, capsys, configured_actor):
    """Stock bd resolves Git identity before applying -C, unless the tracker sets an actor."""
    for key in list(os.environ):
        if key.startswith(("BEADS_", "BD_")) or key in ("T3CODE_THREAD_ID", "BB_THREAD_ID", "WAYFIND_BD"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("WAYFIND_LOCK_DIR", str(tmp_path / "locks"))
    tracker, caller = tmp_path / "tracker", tmp_path / "caller"
    for repo, name in [(tracker, "Tracker User"), (caller, "Caller User")]:
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        subprocess.run(["git", "config", "user.name", name], cwd=repo, check=True)
        subprocess.run(["git", "config", "user.email", "test@example.invalid"], cwd=repo, check=True)
    subprocess.run([BD, "init", "-q", "-p", "wf"], cwd=tracker, check=True, capture_output=True)
    if configured_actor:
        with (tracker / ".beads" / "config.yaml").open("a") as config:
            config.write(f'\nactor: "{configured_actor}"\n')
    monkeypatch.chdir(caller)
    bd, map_id = chart_map(tracker, tmp_path, [{"type": "grilling", "title": "Question"}])
    ticket = ticket_id(bd, map_id, "Question")
    capsys.readouterr()
    for resumed in (False, True):
        assert run(tracker, "ready", map_id, "--claim", "--json") == 0
        result = json.loads(capsys.readouterr().out)
        assert result["claimed"] == ticket and result["resumed"] is resumed
        assert result["lease"] == (configured_actor or "Caller User")
    assert run(tracker, "resolve", ticket, "--answer", "yes", "--source", "reply") == 0
    assert bd.show(map_id)["status"] == "open"


@needs_bd
def test_ready_claim_resumes_the_callers_own_ticket(beads, tmp_path, capsys):
    bd, map_id = chart_map(beads, tmp_path, [{"type": "research", "title": "R1"},
                                             {"type": "research", "title": "R2"}])
    capsys.readouterr()
    assert run(beads, "--actor", "agent-a", "ready", map_id, "--claim", "--json") == 0
    first = json.loads(capsys.readouterr().out)
    assert first["claimed"] and not first["resumed"]
    assert run(beads, "--actor", "agent-a", "ready", map_id, "--claim", "--json") == 0
    again = json.loads(capsys.readouterr().out)
    assert again["claimed"] == first["claimed"] and again["resumed"]
    assert again["in_progress"] == [{"id": first["claimed"], "type": "research", "assignee": "agent-a"}]
    assert run(beads, "--actor", "agent-b", "ready", map_id, "--claim", "--json") == 0
    other = json.loads(capsys.readouterr().out)
    assert other["claimed"] not in (None, first["claimed"]) and not other["resumed"]


def two_actors(beads):
    return wayfind.Bd(directory=str(beads), actor="agent-a"), wayfind.Bd(directory=str(beads), actor="agent-b")


@needs_bd
@pytest.mark.parametrize("a_takes", ["smaller", "larger"])
def test_hitl_lease_keeps_exactly_one_claim(beads, tmp_path, a_takes):
    bd, map_id = chart_map(beads, tmp_path, [{"type": "grilling", "title": "G1"},
                                             {"type": "grilling", "title": "G2"}])
    low, high = sorted(t["id"] for t in wayfind.map_tickets(bd, map_id))
    mine, theirs = (low, high) if a_takes == "smaller" else (high, low)
    a, b = two_actors(beads)
    # Both read the same frontier before either claimed anything.
    stale_a, stale_b = [bd.show(mine)], [bd.show(theirs)]
    claimed, held = wayfind.claim_one(a, map_id, stale_a)
    assert claimed["id"] == mine and held is None
    claimed, held = wayfind.claim_one(b, map_id, stale_b)
    assert claimed is None and "leased to agent-a" in held
    assert bd.show(theirs)["status"] == "open" and not bd.show(theirs).get("assignee")
    report = wayfind.evaluate(bd, map_id, 7, 14)
    assert report["hitl_in_flight"] == [mine] and report["lease"] == "agent-a"
    assert report["errors"] == [] and report["warnings"] == []


@needs_bd
def test_resolve_frees_the_lease_for_the_next_hitl_ticket(beads, tmp_path, capsys):
    bd, map_id = chart_map(beads, tmp_path, [{"type": "grilling", "title": "G1"},
                                             {"type": "grilling", "title": "G2"}])
    capsys.readouterr()
    assert run(beads, "--actor", "agent-a", "ready", map_id, "--claim", "--json") == 0
    first = json.loads(capsys.readouterr().out)["claimed"]
    assert run(beads, "--actor", "agent-b", "ready", map_id, "--claim", "--json") == 0
    out = json.loads(capsys.readouterr().out)
    assert out["claimed"] is None and out["frontier"] == [] and out["lease"] == "agent-a"
    assert run(beads, "--actor", "agent-a", "resolve", first, "--answer", "yes", "--source", "card pick") == 0
    assert bd.show(map_id)["status"] == "open"
    capsys.readouterr()
    assert run(beads, "--actor", "agent-b", "ready", map_id, "--claim", "--json") == 0
    second = json.loads(capsys.readouterr().out)
    assert second["claimed"] not in (None, first) and second["lease"] == "agent-b"


@needs_bd
def test_only_the_holder_frees_the_lease(beads, tmp_path, capsys):
    bd, map_id = chart_map(beads, tmp_path, [{"type": "grilling", "title": "G1"},
                                             {"type": "grilling", "title": "G2"},
                                             {"type": "grilling", "title": "G3"}])
    g1, g2, g3 = (ticket_id(bd, map_id, t) for t in ("G1", "G2", "G3"))
    a, b = two_actors(beads)
    claimed, held = wayfind.claim_one(a, map_id, [bd.show(g1)])
    assert claimed["id"] == g1 and held is None
    assert run(beads, "--actor", "agent-a", "resolve", g1, "--answer", "yes", "--source", "card pick") == 0
    assert bd.show(map_id)["status"] == "open"
    # A takes the lease for its next ticket and pauses before claiming it ...
    a.claim(map_id)
    # ... while B retries the old resolution. That must not free A's new lease.
    capsys.readouterr()
    assert run(beads, "--actor", "agent-b", "resolve", g1, "--answer", "yes", "--source", "card pick") == 0
    assert "nothing to do" in capsys.readouterr().out
    assert bd.show(map_id)["assignee"] == "agent-a"
    claimed, held = wayfind.claim_one(b, map_id, [bd.show(g3)])
    assert claimed is None and "leased to agent-a" in held
    claimed, held = wayfind.claim_one(a, map_id, [bd.show(g2)])
    assert claimed["id"] == g2 and held is None
    # B resolving A's ticket leaves the lease with A, whose next ready reuses it.
    assert run(beads, "--actor", "agent-b", "resolve", g2, "--answer", "no", "--source", "card pick") == 0
    assert bd.show(map_id)["assignee"] == "agent-a"
    capsys.readouterr()
    assert run(beads, "--actor", "agent-a", "ready", map_id, "--claim", "--json") == 0
    out = json.loads(capsys.readouterr().out)
    assert out["claimed"] == g3 and out["lease"] == "agent-a"
    report = wayfind.evaluate(bd, map_id, 7, 14)
    assert report["errors"] == [] and report["hitl_in_flight"] == [g3]


@needs_bd
def test_lint_reports_conflicting_records_on_an_open_ticket(beads, tmp_path):
    bd, map_id = chart_map(beads, tmp_path, [{"type": "research", "title": "R"}])
    r = ticket_id(bd, map_id, "R")
    for answer in ("one", "two"):
        payload = {"v": 1, "kind": "resolved", "answer_sha256": wayfind.hashlib.sha256(answer.encode()).hexdigest(),
                   "summary": answer, "source": "", "supersedes": ""}
        bd.comment(r, f"Resolution:\n{answer}\n\n{wayfind.record_line(payload)}\n")
    errors = wayfind.evaluate(bd, map_id, 7, 14)["errors"]
    assert any(f"{r}: conflicting resolution records on an open ticket" in e for e in errors)
    assert run(beads, "resolve", r, "--answer", "one") == wayfind.EXIT_RULE


@needs_bd
def test_lease_holder_with_no_ticket_can_still_claim(beads, tmp_path, capsys):
    bd, map_id = chart_map(beads, tmp_path, [{"type": "grilling", "title": "G1"}])
    a, _ = two_actors(beads)
    a.claim(map_id)  # a session that crashed between taking the lease and claiming the ticket
    report = wayfind.evaluate(bd, map_id, 7, 14)
    assert any("leased to agent-a with no HITL ticket in flight" in w for w in report["warnings"])
    capsys.readouterr()
    assert run(beads, "--actor", "agent-a", "ready", map_id, "--claim", "--json") == 0
    out = json.loads(capsys.readouterr().out)
    assert out["claimed"] == ticket_id(bd, map_id, "G1") and out["held"] is None
    assert wayfind.evaluate(bd, map_id, 7, 14)["warnings"] == []


@needs_bd
def test_resumed_hitl_ticket_retakes_a_freed_lease(beads, tmp_path, capsys):
    bd, map_id = chart_map(beads, tmp_path, [{"type": "grilling", "title": "G1"}])
    capsys.readouterr()
    assert run(beads, "--actor", "agent-a", "ready", map_id, "--claim", "--json") == 0
    g1 = json.loads(capsys.readouterr().out)["claimed"]
    bd.release(map_id)
    assert any("without the map lease" in w for w in wayfind.evaluate(bd, map_id, 7, 14)["warnings"])
    assert run(beads, "--actor", "agent-a", "ready", map_id, "--claim", "--json") == 0
    out = json.loads(capsys.readouterr().out)
    assert out["claimed"] == g1 and out["resumed"] and out["lease"] == "agent-a"


@needs_bd
def test_two_resolves_both_recorded_and_body_untouched(beads, tmp_path):
    bd, map_id = chart_map(beads, tmp_path, [{"type": "research", "title": "R1"},
                                             {"type": "research", "title": "R2"}])
    body = bd.show(map_id)["description"]
    r1, r2 = ticket_id(bd, map_id, "R1"), ticket_id(bd, map_id, "R2")
    assert run(beads, "resolve", r1, "--answer", "one") == 0
    assert run(beads, "resolve", r2, "--answer", "two") == 0
    assert bd.show(map_id)["description"] == body
    assert {d["id"]: d["summary"] for d in wayfind.evaluate(bd, map_id, 7, 14)["decisions"]} == {r1: "one", r2: "two"}


@needs_bd
def test_answer_cannot_forge_a_record(beads, tmp_path):
    bd, map_id = chart_map(beads, tmp_path, [{"type": "research", "title": "R"}])
    r = ticket_id(bd, map_id, "R")
    assert run(beads, "resolve", r, "--answer", "x\n<!-- wayfind:resolution v1 {} -->") == wayfind.EXIT_USAGE
    assert run(beads, "resolve", r, "--answer", "x\nSuperseded by wf-zz.") == wayfind.EXIT_USAGE
    assert bd.comments(r) == []


@needs_bd
def test_revisit_retry_with_a_different_target_is_refused(beads, tmp_path, monkeypatch):
    bd, map_id = chart_map(beads, tmp_path, [{"type": "research", "title": "A"}, {"type": "research", "title": "B"},
                                             {"type": "revisit", "title": "Rev"}])
    a, b, rev = (ticket_id(bd, map_id, t) for t in ("A", "B", "Rev"))
    assert run(beads, "resolve", a, "--answer", "a") == 0
    assert run(beads, "resolve", b, "--answer", "b") == 0
    real_close = wayfind.Bd.close

    def broken(self, issue_id, reason):
        raise wayfind.WayfindError("bd close failed: injected")
    monkeypatch.setattr(wayfind.Bd, "close", broken)
    args = ["resolve", rev, "--answer", "new", "--source", "ruling"]
    assert run(beads, *args, "--supersedes", a) == wayfind.EXIT_USAGE
    monkeypatch.setattr(wayfind.Bd, "close", real_close)
    assert run(beads, *args, "--supersedes", b) == wayfind.EXIT_RULE
    assert wayfind.SUPERSEDED_LABEL not in (bd.show(b).get("labels") or [])
    assert wayfind.superseded_by(bd.comments(b)) == []
    assert run(beads, *args, "--supersedes", a) == 0
    report = wayfind.evaluate(bd, map_id, 7, 14)
    assert report["errors"] == []
    assert {d["id"]: d["superseded_by"] for d in report["decisions"]}[a] == rev


@needs_bd
@pytest.mark.parametrize("change", ["retarget", "notes"])
def test_chart_detects_a_concurrent_body_change(beads, tmp_path, monkeypatch, capsys, change):
    bd, map_id = chart_map(beads, tmp_path, [{"type": "task", "title": "A"}], fog=("storage", "auth"))
    spec = tmp_path / "next.json"
    spec.write_text(json.dumps({"graduate": ["storage"], "tickets": [{"type": "research", "title": "P"}]}))
    real_create = wayfind.Bd.create

    def racing(self, *args, **kwargs):
        # A writer outside wayfind's lock (wayfind charts now wait for each other) writes the body
        # while this chart is creating tickets; the read-back still detects it.
        if change == "retarget":
            sections = wayfind.parse_body(bd.show(map_id)["description"])
            sections["Destination"] = "A spec for Y."
            bd.set_description(map_id, wayfind.render_body(sections, "ruling 2"))
        else:
            body = bd.show(map_id)["description"]
            bd.set_description(map_id, body.replace("- storage\n", ""))
        return real_create(self, *args, **kwargs)
    monkeypatch.setattr(wayfind.Bd, "create", racing)
    raced = bd.show(map_id)["description"]
    capsys.readouterr()
    assert run(beads, "chart", "--map", map_id, "--tickets", str(spec)) == wayfind.EXIT_USAGE
    err = capsys.readouterr().err
    assert "the map body was not written" in err and "created" in err
    after = bd.show(map_id)["description"]
    assert after != raced  # the other writer's change stands
    if change == "retarget":
        assert "A spec for Y." in after
    else:
        assert "- auth" in after and "storage" not in after


@needs_bd
def test_cleared_map_points_to_strategy(beads, tmp_path, capsys):
    bd, map_id = chart_map(beads, tmp_path, [{"type": "task", "title": "T"}], fog=())
    assert run(beads, "resolve", wayfind.map_tickets(bd, map_id)[0]["id"], "--answer", "done") == 0
    capsys.readouterr()
    assert run(beads, "lint", map_id) == 0
    assert "/clavain:strategy" in capsys.readouterr().out


# ---------------------------------------------------------------------------
# Thread-attributed claim policy (fake bd)
# ---------------------------------------------------------------------------


def make_policy_bd(tmp_path, *, enforce_policy=True):
    """Create a fake bd executable that enforces thread attribution on claims."""
    state_file = tmp_path / "fake_bd_state.json"
    log_file = tmp_path / "fake_bd_calls.jsonl"
    beads_dir = tmp_path / "repo" / ".beads"
    beads_dir.mkdir(parents=True)

    sections = {"Destination": "A spec for X.", "Out of scope": "- billing", "Notes": "", "Not yet specified": ""}
    map_body = wayfind.render_body(sections, "owner reply")
    initial_state = {
        "issues": {
            "wf-map1": {
                "id": "wf-map1",
                "title": "[map] spec for X",
                "status": "open",
                "assignee": "",
                "labels": [wayfind.MAP_LABEL],
                "description": map_body,
                "parent": None,
                "comments": [],
            },
            "wf-t1": {
                "id": "wf-t1",
                "title": "G1",
                "status": "open",
                "assignee": "",
                "labels": ["wayfinder:grilling"],
                "description": "Map: wf-map1\nType: grilling\n\nG1\n",
                "parent": "wf-map1",
                "comments": [],
            },
            "wf-t2": {
                "id": "wf-t2",
                "title": "G2",
                "status": "open",
                "assignee": "",
                "labels": ["wayfinder:grilling"],
                "description": "Map: wf-map1\nType: grilling\n\nG2\n",
                "parent": "wf-map1",
                "comments": [],
            },
        }
    }
    state_file.write_text(json.dumps(initial_state), encoding="utf-8")

    fake_bd = tmp_path / "fake-bd"
    fake_bd.write_text(
        f"""#!/usr/bin/env python3
import json, os, re, subprocess, sys
from pathlib import Path

STATE = Path({str(state_file)!r})
LOG = Path({str(log_file)!r})
BEADS_DIR = {str(beads_dir)!r}
ENFORCE = {enforce_policy!r}
VALID_THREAD = re.compile(
    r"^(thr_[a-z0-9]{{10}}|[0-9a-f]{{8}}-[0-9a-f]{{4}}-4[0-9a-f]{{3}}-[89ab][0-9a-f]{{3}}-[0-9a-f]{{12}})$"
)

def stock_actor(explicit):
    for candidate in (explicit, os.environ.get("BD_ACTOR"), os.environ.get("BEADS_ACTOR")):
        if candidate:
            return candidate
    try:
        name = subprocess.run(["git", "config", "user.name"], capture_output=True, text=True, timeout=10).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        name = ""
    return name or os.environ.get("USER") or "default-user"

raw_argv = sys.argv[1:]
with LOG.open("a", encoding="utf-8") as fh:
    fh.write(json.dumps({{
        "argv": raw_argv,
        "env": {{k: os.environ.get(k) for k in ("T3CODE_THREAD_ID", "BB_THREAD_ID", "BD_ACTOR", "BEADS_ACTOR")}},
    }}) + "\\n")

actor = None
args = []
i = 0
while i < len(raw_argv):
    tok = raw_argv[i]
    if tok == "--actor" and i + 1 < len(raw_argv):
        actor = raw_argv[i + 1]
        i += 2
    elif tok.startswith("--actor="):
        actor = tok.split("=", 1)[1]
        i += 1
    elif tok == "-C" and i + 1 < len(raw_argv):
        i += 2
    else:
        args.append(tok)
        i += 1

state = json.loads(STATE.read_text(encoding="utf-8"))
issues = state["issues"]

def save():
    STATE.write_text(json.dumps(state), encoding="utf-8")

def resolve_actor():
    for candidate in (actor, os.environ.get("T3CODE_THREAD_ID"), os.environ.get("BB_THREAD_ID")):
        if candidate and VALID_THREAD.fullmatch(candidate):
            return candidate
    return None

cmd = args[0] if args else ""
if cmd == "where":
    print(json.dumps({{"path": BEADS_DIR}}))
elif cmd == "show":
    issue = issues.get(args[1])
    if not issue:
        sys.exit(f"not found: {{args[1]}}")
    print(json.dumps([issue]))
elif cmd == "list":
    parent = args[args.index("--parent") + 1] if "--parent" in args else None
    out = [it for it in issues.values() if parent is None or it.get("parent") == parent]
    print(json.dumps(out))
elif cmd == "ready":
    if "--claim" in args:
        sys.exit("policy refused: bd ready --claim is not allowed; list then bd update ID --claim")
    parent = args[args.index("--parent") + 1] if "--parent" in args else None
    unassigned = "--unassigned" in args
    out = [
        it for it in issues.values()
        if (parent is None or it.get("parent") == parent)
        and it["status"] == "open"
        and (not unassigned or not it.get("assignee"))
    ]
    print(json.dumps(out))
elif cmd == "update":
    issue_id = args[1]
    issue = issues[issue_id]
    if "--claim" in args:
        if ENFORCE:
            tid = resolve_actor()
            if not tid:
                sys.exit("Claim needs thread id. Pass --actor or set T3CODE_THREAD_ID/BB_THREAD_ID.")
        else:
            tid = stock_actor(actor)
        if issue["status"] == "in_progress" and issue.get("assignee") and issue["assignee"] != tid:
            sys.exit("Issue already claimed by another thread.")
        issue["status"] = "in_progress"
        issue["assignee"] = tid
        save()
    else:
        if "--status" in args:
            issue["status"] = args[args.index("--status") + 1]
        if "--assignee" in args:
            issue["assignee"] = args[args.index("--assignee") + 1]
        save()
elif cmd == "comments":
    if len(args) >= 2 and args[1] == "add":
        issue = issues[args[2]]
        path = args[args.index("-f") + 1]
        issue["comments"].append({{"text": Path(path).read_text(encoding="utf-8")}})
        save()
    else:
        print(json.dumps(issues[args[1]]["comments"]))
elif cmd == "close":
    issue = issues[args[1]]
    issue["status"] = "closed"
    issue["close_reason"] = args[args.index("--reason") + 1] if "--reason" in args else ""
    save()
else:
    sys.exit(f"unsupported fake-bd command: {{args}}")
""",
        encoding="utf-8",
    )
    fake_bd.chmod(0o755)
    return fake_bd, state_file, log_file


def read_bd_calls(log_file):
    if not log_file.exists():
        return []
    return [json.loads(line) for line in log_file.read_text(encoding="utf-8").splitlines() if line.strip()]


@pytest.mark.parametrize("env_key, thread_id", [
    ("T3CODE_THREAD_ID", "11111111-1111-4111-8111-111111111111"),
    ("BB_THREAD_ID", "thr_test000001"),
])
def test_wayfind_uses_thread_env_as_actor_across_claim_resume_and_release(tmp_path, monkeypatch, capsys, env_key, thread_id):
    fake_bd, state_file, log_file = make_policy_bd(tmp_path, enforce_policy=True)
    monkeypatch.setenv("WAYFIND_BD", str(fake_bd))
    monkeypatch.setenv("WAYFIND_LOCK_DIR", str(tmp_path / "locks"))
    for key in ("T3CODE_THREAD_ID", "BB_THREAD_ID", "BD_ACTOR", "BEADS_ACTOR"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv(env_key, thread_id)

    # The initial lease lets bd select the actor. Pin that owner for the ticket.
    assert wayfind.main(["ready", "wf-map1", "--claim", "--json"]) == wayfind.EXIT_OK
    first = json.loads(capsys.readouterr().out)
    assert first["claimed"] == "wf-t1"
    assert first["resumed"] is False
    assert first["lease"] == thread_id

    calls = read_bd_calls(log_file)
    ready_calls = [c["argv"] for c in calls if "ready" in c["argv"]]
    assert ready_calls and all("--unassigned" in argv and "--claim" not in argv for argv in ready_calls)
    claim_calls = [c["argv"] for c in calls if "update" in c["argv"] and "--claim" in c["argv"]]
    assert len(claim_calls) == 2
    assert "--actor" not in claim_calls[0]
    assert claim_calls[1][claim_calls[1].index("--actor") + 1] == thread_id

    # 2. Resume in the same working thread: whoami matches assignee and resumes wf-t1.
    assert wayfind.main(["ready", "wf-map1", "--claim", "--json"]) == wayfind.EXIT_OK
    resumed = json.loads(capsys.readouterr().out)
    assert resumed["claimed"] == "wf-t1"
    assert resumed["resumed"] is True
    assert resumed["lease"] == thread_id

    # 3. Resolve releases the map lease using the same actor.
    assert wayfind.main(["resolve", "wf-t1", "--answer", "Option A.", "--source", "owner reply"]) == wayfind.EXIT_OK
    capsys.readouterr()
    state = json.loads(state_file.read_text(encoding="utf-8"))
    assert state["issues"]["wf-map1"]["status"] == "open"
    assert state["issues"]["wf-map1"]["assignee"] == ""
    release_calls = [
        c["argv"] for c in read_bd_calls(log_file)
        if "update" in c["argv"] and "wf-map1" in c["argv"] and "--status" in c["argv"] and "open" in c["argv"]
    ]
    assert release_calls and "--actor" in release_calls[-1]
    assert release_calls[-1][release_calls[-1].index("--actor") + 1] == thread_id


def test_wayfind_refusal_propagates_when_unattributed_claim_is_rejected(tmp_path, monkeypatch, capsys):
    fake_bd, state_file, log_file = make_policy_bd(tmp_path, enforce_policy=True)
    monkeypatch.setenv("WAYFIND_BD", str(fake_bd))
    monkeypatch.setenv("WAYFIND_LOCK_DIR", str(tmp_path / "locks"))
    for key in ("T3CODE_THREAD_ID", "BB_THREAD_ID", "BD_ACTOR", "BEADS_ACTOR"):
        monkeypatch.delenv(key, raising=False)

    assert wayfind.main(["ready", "wf-map1", "--claim", "--json"]) == wayfind.EXIT_USAGE
    err = capsys.readouterr().err
    assert "Claim needs thread id" in err
    assert "was kept" not in err
    state = json.loads(state_file.read_text(encoding="utf-8"))
    assert state["issues"]["wf-map1"]["status"] == "open"
    assert state["issues"]["wf-t1"]["status"] == "open"
    assert not any("ready" in c["argv"] and "--claim" in c["argv"] for c in read_bd_calls(log_file))


def test_wayfind_without_policy_and_without_thread_env_keeps_default_bd_actor(tmp_path, monkeypatch, capsys):
    fake_bd, _, log_file = make_policy_bd(tmp_path, enforce_policy=False)
    monkeypatch.setenv("WAYFIND_BD", str(fake_bd))
    monkeypatch.setenv("WAYFIND_LOCK_DIR", str(tmp_path / "locks"))
    for key in ("T3CODE_THREAD_ID", "BB_THREAD_ID", "BD_ACTOR", "BEADS_ACTOR"):
        monkeypatch.delenv(key, raising=False)

    assert wayfind.main(["ready", "wf-map1", "--claim", "--json"]) == wayfind.EXIT_OK
    out = json.loads(capsys.readouterr().out)
    assert out["claimed"] == "wf-t1"
    claim_calls = [c["argv"] for c in read_bd_calls(log_file) if "update" in c["argv"] and "--claim" in c["argv"]]
    assert claim_calls and all("--actor" not in argv for argv in claim_calls)


def test_wayfind_explicit_non_thread_actor_with_bb_env_does_not_strand_lease(tmp_path, monkeypatch, capsys):
    """P2-1 regression: explicit role alias + valid BB_THREAD_ID must not split actor and assignee."""
    fake_bd, state_file, _ = make_policy_bd(tmp_path, enforce_policy=True)
    monkeypatch.setenv("WAYFIND_BD", str(fake_bd))
    monkeypatch.setenv("WAYFIND_LOCK_DIR", str(tmp_path / "locks"))
    for key in ("T3CODE_THREAD_ID", "BD_ACTOR", "BEADS_ACTOR"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("BB_THREAD_ID", "thr_test000001")

    assert wayfind.main(["--actor", "role-alias", "ready", "wf-map1", "--claim", "--json"]) == wayfind.EXIT_USAGE
    err = capsys.readouterr().err
    assert "Claim needs thread id" in err
    state = json.loads(state_file.read_text(encoding="utf-8"))
    assert state["issues"]["wf-map1"]["status"] == "open"
    assert state["issues"]["wf-map1"]["assignee"] == ""
    assert state["issues"]["wf-t1"]["status"] == "open"


def test_wayfind_invalid_t3_env_falls_through_to_valid_bb_env(tmp_path, monkeypatch, capsys):
    """P2-1 regression: invalid T3CODE_THREAD_ID + valid BB_THREAD_ID agrees across claim, resume, release."""
    fake_bd, state_file, log_file = make_policy_bd(tmp_path, enforce_policy=True)
    monkeypatch.setenv("WAYFIND_BD", str(fake_bd))
    monkeypatch.setenv("WAYFIND_LOCK_DIR", str(tmp_path / "locks"))
    for key in ("BD_ACTOR", "BEADS_ACTOR"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("T3CODE_THREAD_ID", "not-a-valid-thread-id")
    monkeypatch.setenv("BB_THREAD_ID", "thr_test000001")

    assert wayfind.main(["ready", "wf-map1", "--claim", "--json"]) == wayfind.EXIT_OK
    first = json.loads(capsys.readouterr().out)
    assert first["claimed"] == "wf-t1"
    assert first["resumed"] is False
    assert first["lease"] == "thr_test000001"

    assert wayfind.main(["ready", "wf-map1", "--claim", "--json"]) == wayfind.EXIT_OK
    again = json.loads(capsys.readouterr().out)
    assert again["claimed"] == "wf-t1"
    assert again["resumed"] is True
    assert again["lease"] == "thr_test000001"

    assert wayfind.main(["resolve", "wf-t1", "--answer", "Option B.", "--source", "owner reply"]) == wayfind.EXIT_OK
    capsys.readouterr()
    state = json.loads(state_file.read_text(encoding="utf-8"))
    assert state["issues"]["wf-map1"]["status"] == "open"
    assert state["issues"]["wf-map1"]["assignee"] == ""
    claim_calls = [c["argv"] for c in read_bd_calls(log_file) if "update" in c["argv"] and "--claim" in c["argv"]]
    assert len(claim_calls) == 2 and "--actor" not in claim_calls[0]
    assert claim_calls[1][claim_calls[1].index("--actor") + 1] == "thr_test000001"


def test_stock_claim_with_bb_env_keeps_git_owner(tmp_path, monkeypatch, capsys):
    fake_bd, state_file, _ = make_policy_bd(tmp_path, enforce_policy=False)
    monkeypatch.setenv("WAYFIND_BD", str(fake_bd))
    monkeypatch.setenv("WAYFIND_LOCK_DIR", str(tmp_path / "locks"))
    for key in ("T3CODE_THREAD_ID", "BD_ACTOR", "BEADS_ACTOR"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "user.name")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "Example User")
    for thread, resumed in [("thr_test000001", False), ("thr_test000001", True), ("thr_test000002", True)]:
        monkeypatch.setenv("BB_THREAD_ID", thread)
        assert wayfind.main(["ready", "wf-map1", "--claim", "--json"]) == 0
        result = json.loads(capsys.readouterr().out)
        assert result["claimed"] == "wf-t1" and result["resumed"] is resumed
        assert result["lease"] == "Example User"
    assert wayfind.main(["resolve", "wf-t1", "--answer", "yes", "--source", "reply"]) == 0
    assert json.loads(state_file.read_text())["issues"]["wf-map1"]["status"] == "open"


@pytest.mark.parametrize("sibling_claimed", [False, True])
def test_wayfind_claim_owner_mismatch_preserves_transferred_lease(tmp_path, monkeypatch, sibling_claimed):
    """A transfer before verification must not undo the new owner's lease."""
    fake_bd, state_file, _ = make_policy_bd(tmp_path, enforce_policy=False)
    monkeypatch.setenv("WAYFIND_BD", str(fake_bd))
    monkeypatch.setenv("WAYFIND_LOCK_DIR", str(tmp_path / "locks"))
    for key in ("T3CODE_THREAD_ID", "BB_THREAD_ID", "BD_ACTOR", "BEADS_ACTOR"):
        monkeypatch.delenv(key, raising=False)

    bd = wayfind.Bd(actor="expected-actor")
    real_claim = bd.claim

    def rewriting_claim(issue_id: str) -> None:
        real_claim(issue_id)
        data = json.loads(state_file.read_text(encoding="utf-8"))
        data["issues"][issue_id]["assignee"] = "thr_other00002"
        if sibling_claimed:
            data["issues"]["wf-t2"].update(status="in_progress", assignee="thr_other00002")
        state_file.write_text(json.dumps(data), encoding="utf-8")

    monkeypatch.setattr(bd, "claim", rewriting_claim)
    with pytest.raises(wayfind.WayfindError, match="bd recorded assignee 'thr_other00002', not expected actor 'expected-actor'"):
        wayfind.claim_one(bd, "wf-map1", [bd.show("wf-t1")])
    state = json.loads(state_file.read_text(encoding="utf-8"))
    assert state["issues"]["wf-map1"]["status"] == "in_progress"
    assert state["issues"]["wf-map1"]["assignee"] == "thr_other00002"


def test_same_actor_sibling_survives_failed_reread(tmp_path, monkeypatch):
    fake_bd, state_file, _ = make_policy_bd(tmp_path)
    bd = wayfind.Bd(binary=str(fake_bd), actor="thr_test000001")
    ticket = bd.show("wf-t1")
    show = bd.show

    def fail_after_sibling_claim(issue_id):
        if issue_id == "wf-t1":
            bd.claim("wf-t2")
            raise wayfind.WayfindError("reread failed")
        return show(issue_id)

    monkeypatch.setattr(bd, "show", fail_after_sibling_claim)
    with pytest.raises(wayfind.WayfindError, match="reread failed"):
        wayfind.claim_one(bd, "wf-map1", [ticket])
    issues = json.loads(state_file.read_text())["issues"]
    assert issues["wf-t2"]["status"] == issues["wf-map1"]["status"] == "in_progress"


def test_map_metadata_failure_releases_idle_lease(tmp_path, monkeypatch):
    fake_bd, state_file, _ = make_policy_bd(tmp_path)
    bd = wayfind.Bd(binary=str(fake_bd), actor="thr_test000001")
    claim = bd.claim

    def fail_after_commit(issue_id):
        claim(issue_id)
        raise wayfind.WayfindError("map metadata failed")

    monkeypatch.setattr(bd, "claim", fail_after_commit)
    with pytest.raises(wayfind.WayfindError, match="map metadata failed"):
        wayfind.claim_one(bd, "wf-map1", [bd.show("wf-t1")])
    assert all(i["status"] == "open" and not i["assignee"]
               for i in json.loads(state_file.read_text())["issues"].values())


def test_wayfind_partial_claim_cleanup_and_error_preservation(tmp_path, monkeypatch):
    """Partial claim edge cases: reread failure releases lease, committed ticket keeps lease, cleanup error never masks refusal."""
    fake_bd, state_file, _ = make_policy_bd(tmp_path, enforce_policy=True)
    monkeypatch.setenv("WAYFIND_BD", str(fake_bd))
    monkeypatch.setenv("WAYFIND_LOCK_DIR", str(tmp_path / "locks"))
    for key in ("T3CODE_THREAD_ID", "BB_THREAD_ID", "BD_ACTOR", "BEADS_ACTOR"):
        monkeypatch.delenv(key, raising=False)

    # 1. Failed reread after map lease claim releases map_id.
    bd = wayfind.Bd(actor="thr_test000001")
    ticket = bd.show("wf-t1")
    real_show = bd.show

    def fail_ticket_reread(issue_id: str) -> dict:
        if issue_id == "wf-t1":
            raise wayfind.WayfindError("simulated show failure")
        return real_show(issue_id)

    monkeypatch.setattr(bd, "show", fail_ticket_reread)
    with pytest.raises(wayfind.WayfindError, match="simulated show failure"):
        wayfind.claim_one(bd, "wf-map1", [ticket])
    monkeypatch.setattr(bd, "show", real_show)
    assert json.loads(state_file.read_text(encoding="utf-8"))["issues"]["wf-map1"]["status"] == "open"

    # 2. Ticket claim commits in_progress then fails follow-up write: map lease must be kept.
    real_claim = bd.claim

    def commit_then_fail_ticket(issue_id: str) -> None:
        real_claim(issue_id)
        if issue_id == "wf-t1":
            raise wayfind.WayfindError("metadata write failed after claim")

    monkeypatch.setattr(bd, "claim", commit_then_fail_ticket)
    with pytest.raises(wayfind.WayfindError, match="metadata write failed after claim.*lease state of wf-map1 unchanged"):
        wayfind.claim_one(bd, "wf-map1", [ticket])
    state = json.loads(state_file.read_text(encoding="utf-8"))
    assert state["issues"]["wf-t1"]["status"] == "in_progress"
    assert state["issues"]["wf-map1"]["status"] == "in_progress"

    # Reset state for case 3: ticket claim refused without committing, and map release also fails.
    bd.release("wf-t1")
    bd.release("wf-map1")
    monkeypatch.setattr(bd, "claim", real_claim)
    real_release = bd.release

    def refuse_ticket(issue_id: str) -> None:
        if issue_id == "wf-t1":
            raise wayfind.WayfindError("Claim needs thread id")
        real_claim(issue_id)

    def fail_release(issue_id: str) -> None:
        raise wayfind.WayfindError("release io error")

    monkeypatch.setattr(bd, "claim", refuse_ticket)
    monkeypatch.setattr(bd, "release", fail_release)
    with pytest.raises(wayfind.WayfindError, match="Claim needs thread id.*also failed to release map lease wf-map1: release io error"):
        wayfind.claim_one(bd, "wf-map1", [ticket])
    monkeypatch.setattr(bd, "release", real_release)
