"""Which manual rounds were useful, and whether that is enough to schedule one (design T-2.3).

A round is a comparison of a candidate round with its baseline. A negative control's nested
comparison and a plugin delta are not rounds of their own. A round is useful when it surfaced a
confirmed regression or improvement, or when a human listed in `[waivers] authorities` recorded
that it informed a decision. The nightly job stays off while fewer than two rounds are useful.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from evalratchet.compare import NIGHTLY_USEFUL_ROUNDS, stored_runs
from evalratchet.config import Config
from evalratchet.errors import Refusal
from evalratchet.records import Comparison
from evalratchet.store import Store


def _comparisons(store: Store) -> list[Comparison]:
    found = []
    for cid in store.comparison_ids():
        try:
            path = store.comparison_path(cid)
            found.append(Comparison.model_validate_json(path.read_text(encoding="utf-8")))
        except ValueError:
            continue
    return found


def rounds(store: Store) -> list[Comparison]:
    """Every stored comparison that is a round of its own."""
    controls = {r.negative_control_run_id for r in stored_runs(store) if r.negative_control_run_id}
    return [
        c
        for c in _comparisons(store)
        if c.candidate_run_id not in controls and c.candidate_dimension != "plugin_arm"
    ]


def useful_rounds(cfg: Config) -> dict[str, Any]:
    """The round count, the useful ones and whether the nightly job may be enabled."""
    found = rounds(Store(cfg.records_path))
    useful = [c.comparison_id for c in found if c.useful]
    return {
        "rounds": len(found),
        "useful": len(useful),
        "useful_comparison_ids": useful,
        "required": NIGHTLY_USEFUL_ROUNDS,
        "nightly_allowed": len(useful) >= NIGHTLY_USEFUL_ROUNDS,
    }


def _require_human(cfg: Config, by: str) -> None:
    human = {a.id for a in cfg.waivers.authorities if a.kind == "human"}
    if by not in human:
        raise Refusal(f"{by!r} is not a human listed in [waivers] authorities")


def _round(cfg: Config, comparison_id: str) -> tuple[Store, Comparison]:
    store = Store(cfg.records_path)
    cmp = next((c for c in rounds(store) if c.comparison_id == comparison_id), None)
    if cmp is None:
        raise Refusal(f"no round {comparison_id!r} in {store.root}")
    return store, cmp


def review_revert(cfg: Config, comparison_id: str, outcome: str, by: str) -> Comparison:
    """Record a human's review of a revert: upheld, or overturned as a false revert. The review
    survives a re-run of the pair and feeds the false-revert rate calibration reports."""
    if outcome not in ("upheld", "overturned"):
        raise Refusal(f"--outcome must be upheld or overturned, not {outcome!r}")
    _require_human(cfg, by)
    store, cmp = _round(cfg, comparison_id)
    if cmp.verdict != "revert":
        raise Refusal(
            f"round {comparison_id!r} has verdict {cmp.verdict!r}; only a revert is reviewed"
        )
    reviewed = cmp.model_copy(
        update={"review_outcome": outcome, "reviewed_by": by, "reviewed_at": datetime.now(UTC)}
    )
    store.write_json(store.comparison_path(comparison_id), reviewed)
    return reviewed


def mark_useful(cfg: Config, comparison_id: str, by: str, reason: str) -> Comparison:
    """Record that a human found this round useful; the mark survives a re-run of the pair."""
    _require_human(cfg, by)
    if not reason.strip():
        raise Refusal("give the decision this round informed (--reason)")
    store, cmp = _round(cfg, comparison_id)
    marked = cmp.model_copy(
        update={
            "useful": True,
            "marked_useful_by": by,
            "marked_useful_at": datetime.now(UTC),
            "marked_useful_reason": reason.strip(),
        }
    )
    store.write_json(store.comparison_path(comparison_id), marked)
    return marked
