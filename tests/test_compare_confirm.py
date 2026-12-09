"""Keep or revert with confirmation: a suspected regression holds, a fresh run of both arms
decides it, and the confirmation rule is the one-sided Clopper-Pearson bounds comparison."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from evalratchet import compare_runs, load_config
from evalratchet.compare import improvement_confirmed, regression_confirmed
from evalratchet.records import Comparison, PromotionRefused, require_promotable
from evalratchet.store import Store
from tests.conftest import git, make_repo
from tests.helpers import cli_json, write_case, write_config
from tests.runs import compare, compare_project, fixture_run

CASE = """
prompt = "unused"
[command]
argv = ["bash", "check.sh"]
[[graders]]
type = "exit_code"
spec = { equals = 0 }
"""
SELF = 'workspace = { repo = "@self", commit = "@candidate" }'


class Project:
    """A git repository holding the config, one case and the script the case runs."""

    def __init__(self, tmp_path: Path, extra: str = "") -> None:
        self.root = tmp_path / "p"
        self.cfg = write_config(self.root, tmp_path / "rec", extra=extra)
        write_case(self.root, "guard", CASE, workspace=SELF)
        self.store = Store(tmp_path / "rec")
        self.counter = tmp_path / "count"
        self.base = make_repo(self.root, {"check.sh": "exit 0\n"})

    def commit(self, script: str) -> str:
        (self.root / "check.sh").write_text(script, encoding="utf-8")
        git(self.root, "commit", "-qam", "change")
        return git(self.root, "rev-parse", "HEAD")

    def fail_first_call(self) -> str:
        """A candidate that fails the first trial it ever runs and passes after."""
        return self.commit(
            f"n=$(cat {self.counter} 2>/dev/null || echo 0)\necho $((n+1)) > {self.counter}\n"
            '[ "$n" -ne 0 ]\n'
        )

    def run(self, arm: str, commit: str, trials: int = 3) -> str:
        args = ["run", "--suite", "s", "--arm", arm, "--trials", str(trials)]
        args += ["--commit", commit, "--config", str(self.cfg)]
        if arm == "candidate":
            args += ["--candidate-dimension", "harness_commit"]
        _, data = cli_json(*args)
        return data["run"]["run_id"]


def test_given_a_seeded_regression_when_compared_then_it_holds_and_the_confirmation_run_reverts_it(
    tmp_path: Path,
) -> None:
    extra = '\n[admission]\ncommand = ["bash", "-c", "echo load-ok"]\n'
    p = Project(tmp_path, extra=extra)
    base = p.run("baseline", p.base)
    cand = p.run("candidate", p.commit("exit 1\n"))

    code, held = compare(p.cfg, base, cand)
    assert (code, held["verdict"], held["promotable"]) == (3, "hold-for-confirmation", False)
    assert [(c["case_id"], c["status"]) for c in held["regressions"]] == [("guard", "suspected")]
    assert p.store.read_suite_run(cand).state == "complete"

    code, data = compare(p.cfg, base, cand, "--confirm")
    assert (code, data["verdict"], data["promotable"]) == (4, "revert", False)
    (reg,) = data["regressions"]
    assert reg["status"] == "confirmed"
    assert reg["confirmation"] == {
        "baseline_passes": 10,
        "baseline_trials": 10,
        "candidate_passes": 0,
        "candidate_trials": 10,
    }
    assert p.store.read_suite_run(cand).state == "reverted"

    b_conf, c_conf = data["confirmation_run_ids"]
    runs = [p.store.read_suite_run(r) for r in (b_conf, c_conf)]
    assert [(r.arm, r.purpose, r.comparison_id) for r in runs] == [
        ("baseline", "confirmation", f"{base}__{cand}"),
        ("candidate", "confirmation", f"{base}__{cand}"),
    ]
    assert runs[0].case_set_sha256 == p.store.read_suite_run(base).case_set_sha256
    records = sorted(
        p.store.read_records(b_conf) + p.store.read_records(c_conf), key=lambda r: r.started_at
    )
    assert [r.arm for r in records] == ["baseline", "candidate"] * 10
    assert all(r.admission is not None and r.admission.output == "load-ok\n" for r in records)

    # Without --confirm the stored confirmation still decides; nothing new is launched.
    code, again = compare(p.cfg, "latest", cand)
    assert (code, again["verdict"]) == (4, "revert")
    assert again["confirmation_run_ids"] == data["confirmation_run_ids"]


def test_given_a_flaky_suspected_regression_when_the_confirmation_run_clears_it_then_it_is_changed_not_decisive_and_the_verdict_keeps(
    tmp_path: Path,
) -> None:
    p = Project(tmp_path)
    base = p.run("baseline", p.base)
    cand = p.run("candidate", p.fail_first_call())
    assert compare(p.cfg, base, cand)[1]["verdict"] == "hold-for-confirmation"

    code, data = compare(p.cfg, base, cand, "--confirm")
    assert (code, data["verdict"], data["promotable"]) == (0, "keep", True)
    assert data["regressions"] == []
    (moved,) = data["changed_not_decisive"]
    assert (moved["baseline_passes"], moved["candidate_passes"]) == (3, 2)
    assert moved["status"] == "not-confirmed"
    assert moved["confirmation"]["candidate_passes"] == 10
    assert p.store.read_suite_run(cand).state == "kept"


def test_given_a_config_that_no_longer_reproduces_an_arm_when_confirm_is_asked_then_nothing_launches_and_the_verdict_stays_held(
    tmp_path: Path,
) -> None:
    p = Project(tmp_path)
    base = p.run("baseline", p.base)
    cand = p.run("candidate", p.commit("exit 1\n"))
    with p.cfg.open("a", encoding="utf-8") as fh:
        fh.write("\n[runners.command]\ntimeout_s = 99\n")
    before = set(p.store.run_ids())

    code, data = compare(p.cfg, base, cand, "--confirm")
    assert code == 2
    assert "confirmation run was refused" in data["error"]
    assert "differs in resource_limits" in data["error"]
    assert data["verdict"] == "hold-for-confirmation"
    assert set(p.store.run_ids()) == before
    stored = Comparison.model_validate_json(p.store.comparison_path(f"{base}__{cand}").read_text())
    assert stored.verdict == "hold-for-confirmation"
    assert "resource_limits" in stored.refusals[0]


@pytest.mark.parametrize(
    ("candidate_passes", "verdict"),
    [(4, "revert"), (5, "keep")],
    ids=["6-of-10-failures-confirms", "5-of-10-failures-does-not"],
)
def test_given_a_confirmation_run_when_compared_then_a_regression_is_confirmed_only_when_the_candidate_lower_bound_exceeds_the_baseline_upper_bound(
    tmp_path: Path, candidate_passes: int, verdict: str
) -> None:
    cfg, store = compare_project(tmp_path)
    fixture_run(store, "base", {"a": "ppp"})
    fixture_run(store, "cand", {"a": "pff"}, arm="candidate", minute=5)
    conf = {"purpose": "confirmation", "comparison_id": "base__cand"}
    fixture_run(store, "base-conf", {"a": "p" * 10}, minute=10, **conf)
    outcomes = "p" * candidate_passes + "f" * (10 - candidate_passes)
    fixture_run(store, "cand-conf", {"a": outcomes}, arm="candidate", minute=10, **conf)
    code, data = compare(cfg, "base", "cand")
    assert data["verdict"] == verdict
    assert data["confirmation_run_ids"] == ["base-conf", "cand-conf"]
    assert code == {"revert": 4, "keep": 0}[verdict]


def test_given_the_confirmation_rule_when_evaluated_then_improvements_are_confirmed_symmetrically() -> (
    None
):
    assert regression_confirmed(0, 10, 6, 10, 0.95)
    assert not regression_confirmed(0, 10, 5, 10, 0.95)
    assert improvement_confirmed(6, 10, 0, 10, 0.95)
    assert not improvement_confirmed(5, 10, 0, 10, 0.95)


def test_given_a_confirmed_improvement_when_compared_then_it_stays_an_improvement_and_is_marked_confirmed(
    tmp_path: Path,
) -> None:
    cfg, store = compare_project(tmp_path)
    fixture_run(store, "base", {"a": "fff"})
    fixture_run(store, "cand", {"a": "ppp"}, arm="candidate", minute=5)
    conf = {"purpose": "confirmation", "comparison_id": "base__cand"}
    fixture_run(store, "base-conf", {"a": "f" * 10}, minute=10, **conf)
    fixture_run(store, "cand-conf", {"a": "p" * 10}, arm="candidate", minute=10, **conf)
    code, data = compare(cfg, "base", "cand")
    assert (code, data["verdict"]) == (0, "keep")
    assert [(c["case_id"], c["status"]) for c in data["improvements"]] == [("a", "confirmed")]


def test_given_a_confirmation_run_that_does_not_reproduce_its_arm_when_compared_then_refused(
    tmp_path: Path,
) -> None:
    cfg, store = compare_project(tmp_path)
    fixture_run(store, "base", {"a": "ppp"})
    fixture_run(store, "cand", {"a": "pff"}, arm="candidate", minute=5)
    conf = {"purpose": "confirmation", "comparison_id": "base__cand"}
    fixture_run(store, "base-conf", {"a": "p" * 10}, minute=10, **conf)
    fixture_run(
        store, "cand-conf", {"a": "f" * 10}, arm="candidate", minute=10,
        key_overrides={"effort": "high"}, **conf,
    )  # fmt: skip
    code, data = compare(cfg, "base", "cand")
    assert code == 2
    assert "cand-conf does not reproduce its arm" in data["error"]
    assert not store.comparison_path("base__cand").exists()


def test_given_a_candidate_kept_on_development_and_confirmed_regressing_on_sealed_when_promotion_is_checked_then_it_is_refused(
    tmp_path: Path,
) -> None:
    cfg, store = compare_project(tmp_path)
    fixture_run(store, "dev-base", {"a": "ppp"})
    fixture_run(store, "dev-cand", {"a": "ppp"}, arm="candidate", minute=5)
    fixture_run(store, "sealed-base", {"z": "ppp"}, split="sealed", suite="hidden")
    fixture_run(store, "sealed-cand", {"z": "fff"}, arm="candidate", minute=5, split="sealed", suite="hidden")  # fmt: skip
    conf = {"purpose": "confirmation", "comparison_id": "sealed-base__sealed-cand"}
    fixture_run(store, "sb-conf", {"z": "p" * 10}, minute=10, split="sealed", suite="hidden", **conf)  # fmt: skip
    fixture_run(store, "sc-conf", {"z": "f" * 10}, arm="candidate", minute=10, split="sealed", suite="hidden", **conf)  # fmt: skip
    loaded = load_config(cfg)
    dev = compare_runs(loaded, "dev-base", "dev-cand")
    sealed = compare_runs(loaded, "sealed-base", "sealed-cand")
    assert (dev.verdict, dev.promotable) == ("keep", True)
    assert (sealed.verdict, sealed.split) == ("revert", "sealed")
    require_promotable(dev)
    with pytest.raises(PromotionRefused, match="on the sealed split"):
        require_promotable(dev, sealed)
    assert json.loads(store.comparison_path("dev-base__dev-cand").read_text())["promotable"]
