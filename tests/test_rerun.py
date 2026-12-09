"""verify --rerun: promotion re-executes the deciding comparison from pinned commits instead of
trusting the stored records (contract section 11.5)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from tests.agents import needs_bwrap
from tests.helpers import cli_json
from tests.runs import Project, compare


def rerun(p: Project, cid: str) -> tuple[int, Any]:
    return cli_json("verify", "--rerun", cid, "--config", str(p.cfg))


def kept(p: Project, candidate_script: str) -> tuple[str, str, str]:
    base = p.run("baseline", p.base)
    cand = p.run("candidate", p.commit(candidate_script))
    code, data = compare(p.cfg, base, cand)
    assert (code, data["verdict"]) == (0, "keep"), data
    return base, cand, data["comparison_id"]


@needs_bwrap
def test_given_a_kept_comparison_when_rerun_then_both_arms_run_again_from_their_commits_and_it_keeps(
    tmp_path: Path,
) -> None:
    p = Project(tmp_path)
    base, cand, cid = kept(p, "exit 0\n# candidate\n")
    stored = p.store.comparison_path(cid).read_bytes()

    code, data = rerun(p, cid)

    assert (code, data["verdict"], data["agrees"]) == (0, "keep", True), data
    runs = [p.store.read_suite_run(r) for r in data["rerun_run_ids"]]
    assert [(r.arm, r.purpose, r.comparison_id) for r in runs] == [
        ("baseline", "rerun", cid),
        ("candidate", "rerun", cid),
    ]
    for fresh, old in zip(data["rerun_run_ids"], (base, cand), strict=True):
        fresh_keys = {r.comparability_key.model_dump_json() for r in p.store.read_records(fresh)}
        assert fresh_keys == {
            r.comparability_key.model_dump_json() for r in p.store.read_records(old)
        }
    assert p.store.comparison_path(cid).read_bytes() == stored
    code, again = compare(p.cfg, "latest", cand)
    assert again["baseline_run_id"] == base


@needs_bwrap
def test_given_a_candidate_that_no_longer_passes_when_its_kept_comparison_is_rerun_then_it_is_not_kept(
    tmp_path: Path,
) -> None:
    p = Project(tmp_path)
    broken = p.counter.parent / "broken"
    _, _, cid = kept(p, f"[ ! -e {broken} ]\n")
    broken.write_text("", encoding="utf-8")

    code, data = rerun(p, cid)

    assert (code, data["stored_verdict"], data["verdict"]) == (3, "keep", "hold-for-confirmation")
    assert data["agrees"] is False
    (regression,) = data["regressions"]
    assert (regression["baseline_passes"], regression["candidate_passes"]) == (3, 0)


@needs_bwrap
def test_given_a_config_that_no_longer_reproduces_the_key_when_rerun_then_nothing_runs(
    tmp_path: Path,
) -> None:
    p = Project(tmp_path)
    _, _, cid = kept(p, "exit 0\n# candidate\n")
    text = p.cfg.read_text(encoding="utf-8")
    p.cfg.write_text(text.replace("[runners.command]\n", "[runners.command]\ntimeout_s = 99\n"))
    before = set(p.store.run_ids())

    code, data = rerun(p, cid)

    assert code == 2
    assert "does not reproduce the recorded key" in data["error"]
    assert set(p.store.run_ids()) == before


def test_given_no_such_comparison_when_rerun_then_it_is_refused(tmp_path: Path) -> None:
    p = Project(tmp_path)
    code, data = rerun(p, "nope__nothing")
    assert code == 2
    assert "no comparison 'nope__nothing'" in data["error"]


@needs_bwrap
def test_given_a_rewritten_stored_record_when_rerun_then_it_is_refused_before_anything_runs(
    tmp_path: Path,
) -> None:
    p = Project(tmp_path)
    base, _, cid = kept(p, "exit 0\n# candidate\n")
    path = p.store.records_path(base)
    path.write_text(path.read_text().replace('"harness_commit":"', '"harness_commit":"0'))
    before = set(p.store.run_ids())

    code, data = rerun(p, cid)

    assert code == 2
    assert base in data["error"]
    assert set(p.store.run_ids()) == before
