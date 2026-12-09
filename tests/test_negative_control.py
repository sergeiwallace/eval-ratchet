"""Design D-16: a negative-control suite every candidate round also runs, whose regressions count
like any other, and a leave-one-out ablation after a keep that names dead clauses."""

from __future__ import annotations

import json
from pathlib import Path

from tests.runs import Project, compare, compare_project, fixture_run

CONTROL = '\n[[suites]]\nname = "ctl"\ntrials = 2\n'
CASES = {("s", "guard"): "check.sh", ("ctl", "unrelated"): "other.sh"}


def control_project(tmp_path: Path) -> Project:
    return Project(tmp_path, extra=CONTROL, cases=CASES, suite_extra='negative_control = "ctl"')


def test_given_a_suite_with_a_negative_control_when_a_candidate_round_runs_then_the_control_suite_runs_on_the_same_commit(
    tmp_path: Path,
) -> None:
    p = control_project(tmp_path)
    p.run("baseline", p.base, suite="ctl", trials=2)
    p.run("baseline", p.base)
    head = p.commit("exit 0\n# reworded\n")
    cand = p.run("candidate", head)
    control_id = p.store.read_suite_run(cand).negative_control_run_id
    control = p.store.read_suite_run(control_id)
    assert (control.suite, control.arm, control.trial_count, control.state) == (
        "ctl",
        "candidate",
        2,
        "complete",
    )
    assert {r.comparability_key.harness_commit for r in p.store.read_records(control_id)} == {head}


def test_given_a_regression_on_the_negative_control_when_compared_then_it_holds_then_reverts_the_candidate(
    tmp_path: Path,
) -> None:
    p = control_project(tmp_path)
    p.run("baseline", p.base, suite="ctl", trials=2)
    base = p.run("baseline", p.base)
    cand = p.run("candidate", p.commit("exit 1\n", name="other.sh"))

    code, data = compare(p.cfg, base, cand)
    assert (code, data["verdict"]) == (3, "hold-for-confirmation")
    assert data["regressions"] == []
    assert data["negative_control"]["verdict"] == "hold-for-confirmation"

    code, data = compare(p.cfg, base, cand, "--confirm")
    assert (code, data["verdict"], data["promotable"]) == (4, "revert", False)
    control = data["negative_control"]
    assert (control["suite"], control["verdict"]) == ("ctl", "revert")
    assert p.store.read_suite_run(cand).state == "reverted"


def test_given_a_suite_naming_a_negative_control_when_the_candidate_has_no_control_run_then_compare_refuses(
    tmp_path: Path,
) -> None:
    extra = CONTROL
    cfg, store = compare_project(tmp_path, extra=extra)
    text = cfg.read_text().replace('name = "s"\n', 'name = "s"\nnegative_control = "ctl"\n', 1)
    cfg.write_text(text)
    fixture_run(store, "base", {"a": "ppp"})
    fixture_run(store, "cand", {"a": "ppp"}, arm="candidate", minute=5)
    code, data = compare(cfg, "base", "cand")
    assert code == 2
    assert "has no control run" in data["error"]
    assert store.read_suite_run("cand").state == "complete"


def ablation_project(tmp_path: Path) -> tuple[Project, str, str]:
    """A candidate with two clauses: one fixes case `b`, the other only adds a comment to `a`."""
    cases = {("s", "a"): "a.sh", ("s", "b"): "b.sh"}
    p = Project(tmp_path, cases=cases)
    base = p.commit("exit 1\n", name="b.sh")
    without_fix = p.commit("exit 0\n# note\n", name="a.sh")
    candidate = p.commit("exit 0\n", name="b.sh")
    without_note = p.commit("exit 0\n", name="a.sh")
    clauses = (
        f'\n[ablation]\nclauses = [{{ id = "fix-b", without = "{without_fix}" }}, '
        f'{{ id = "note", without = "{without_note}" }}]\n'
    )
    with p.cfg.open("a", encoding="utf-8") as fh:
        fh.write(clauses)
    return p, p.run("baseline", base, trials=2), p.run("candidate", candidate, trials=2)


def test_given_a_kept_candidate_with_two_clauses_when_compared_with_confirm_then_a_leave_one_out_run_per_clause_names_the_dead_one(
    tmp_path: Path,
) -> None:
    p, base, cand = ablation_project(tmp_path)
    code, data = compare(p.cfg, base, cand)
    assert (code, data["verdict"]) == (0, "keep")
    assert [(e["clause_id"], e["run_id"]) for e in data["ablation"]] == [
        ("fix-b", None),
        ("note", None),
    ]

    code, data = compare(p.cfg, base, cand, "--confirm")
    assert (code, data["verdict"]) == (0, "keep")
    entries = {e["clause_id"]: e for e in data["ablation"]}
    assert (entries["fix-b"]["verdict_changed"], entries["fix-b"]["changed_case_ids"]) == (
        True,
        ["b"],
    )
    assert (entries["note"]["verdict_changed"], entries["note"]["changed_case_ids"]) == (False, [])
    runs = [p.store.read_suite_run(e["run_id"]) for e in data["ablation"]]
    assert [(r.purpose, r.ablation_clause, r.trial_count) for r in runs] == [
        ("ablation", "fix-b", 2),
        ("ablation", "note", 2),
    ]
    assert p.store.read_suite_run(cand).state == "kept"

    _, again = compare(p.cfg, base, cand)
    assert again["ablation"] == data["ablation"]


def test_given_fewer_than_two_clauses_or_a_held_verdict_when_compared_then_no_ablation_applies(
    tmp_path: Path,
) -> None:
    extra = '\n[ablation]\nclauses = [{ id = "only", without = "x" }]\n'
    cfg, store = compare_project(tmp_path, extra=extra)
    fixture_run(store, "base", {"a": "ppp"})
    fixture_run(store, "cand", {"a": "ppp"}, arm="candidate", minute=5)
    assert compare(cfg, "base", "cand")[1]["ablation"] is None

    extra = '\n[ablation]\nclauses = [{ id = "x", without = "x" }, { id = "y", without = "y" }]\n'
    cfg, store = compare_project(tmp_path / "held", extra=extra)
    fixture_run(store, "base", {"a": "ppp"})
    fixture_run(store, "cand", {"a": "ppf"}, arm="candidate", minute=5)
    assert compare(cfg, "base", "cand")[1]["ablation"] is None


def test_given_ablation_clauses_and_a_negative_control_when_a_keep_is_confirmed_then_only_the_candidate_suite_is_ablated(
    tmp_path: Path,
) -> None:
    p = control_project(tmp_path)
    p.run("baseline", p.base, suite="ctl", trials=2)
    base = p.run("baseline", p.base)
    cand = p.run("candidate", p.commit("exit 0\n# reworded\n"))
    clauses = (
        f'\n[ablation]\nclauses = [{{ id = "one", without = "{p.base}" }}, '
        f'{{ id = "two", without = "{p.base}" }}]\n'
    )
    with p.cfg.open("a", encoding="utf-8") as fh:
        fh.write(clauses)

    compare(p.cfg, base, cand, "--confirm")
    runs = [p.store.read_suite_run(r) for r in p.store.run_ids()]
    assert {r.suite for r in runs if r.purpose == "ablation"} == {"s"}
    control_cid = compare(p.cfg, base, cand)[1]["negative_control"]["comparison_id"]
    control = json.loads(p.store.comparison_path(control_cid).read_text(encoding="utf-8"))
    assert control["ablation"] is None
