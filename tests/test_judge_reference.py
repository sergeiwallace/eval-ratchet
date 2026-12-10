"""A pairwise judge's reference file stays inside its case directory.

The engine reads the reference and sends it to the model, so a reference that escapes the case
directory, by `..`, an absolute path or a symlink, would send another file on the host to the
judge. Each escape is named by `validate`, and at grading time the judge is never called.
"""

from __future__ import annotations

from pathlib import Path

from tests.agents import needs_bwrap
from tests.helpers import cli_json
from tests.judging import JudgedProject

SECRET = "host-file-the-judge-must-never-see"


def spec_with(reference: str) -> str:
    return (
        f'{{ judge = "reviewer", criterion = "The reply names GOOD-1", reference = "{reference}" }}'
    )


def outside_file(tmp_path: Path) -> Path:
    path = tmp_path / "outside.txt"
    path.write_text(SECRET + "\n", encoding="utf-8")
    return path


@needs_bwrap
def test_given_a_reference_that_climbs_out_or_is_absolute_when_validated_then_the_spec_is_refused(
    tmp_path: Path,
) -> None:
    target = outside_file(tmp_path)
    for name, reference in (("dots", "../../../../outside.txt"), ("absolute", str(target))):
        p = JudgedProject(tmp_path / name, "--prefer", "GOOD-1", spec=spec_with(reference))
        code, data = cli_json("validate", "--config", str(p.cfg))
        assert code != 0, data
        assert "reference must be a relative path inside the case directory" in str(data)
        code, data = p.run()
        (counted,) = p.judge_results(data["run"]["run_id"])
        assert (counted["passed"], counted["blocking"]) == (None, False)
        assert p.prompts() == []


@needs_bwrap
def test_given_a_reference_symlink_pointing_out_of_the_case_when_graded_then_the_judge_never_sees_the_target(
    tmp_path: Path,
) -> None:
    target = outside_file(tmp_path)
    p = JudgedProject(tmp_path, "--prefer", "GOOD-1", spec=spec_with("link.txt"))
    (p.case_dir / "link.txt").symlink_to(target)
    code, data = cli_json("validate", "--config", str(p.cfg))
    assert "reference 'link.txt' is not a regular file inside the case directory" in str(data)
    code, data = p.run()
    run_id = data["run"]["run_id"]
    (counted,) = p.judge_results(run_id)
    assert (counted["passed"], counted["blocking"]) == (None, False)
    assert "not a regular file inside the case directory" in counted["detail"]
    assert p.prompts() == []


@needs_bwrap
def test_given_a_reference_symlink_inside_the_case_when_graded_then_it_is_judged(
    tmp_path: Path,
) -> None:
    p = JudgedProject(tmp_path, "--prefer", "GOOD-1", spec=spec_with("link.txt"))
    (p.case_dir / "link.txt").symlink_to(p.case_dir / "reference.txt")
    code, data = p.run()
    assert code == 0, data
    assert len(p.prompts()) == 2
