# Changelog

## Unreleased

- Contract version 1: config schema, case format, runner and grader protocols, records and CLI
  exit codes ([docs/contracts.md](docs/contracts.md)).
- Vocabulary blinding at admission (`[admission].vocabulary`, case `vocabulary_exempt`) and
  neutral trial directory names (additive).
- Benchmark fields: RoundRecord `wall_seconds` and `admission`, `cost_usd` null for runners that
  do not spend; SuiteRun `solved_cases`, `cost_per_solved_case_usd`,
  `wall_seconds_per_solved_case` (additive). Reserved names for negative controls and ablation.
- Budget ledger (`evalratchet.budget`, `ledgers/<round_id>.json`): per-trial reservation of the cap
  plus one declared overshoot, settlement to actual cost, overshoot and unresolved usage fail the
  round, judge-call reservations, `[budget.pricing]`, `limit_source` must be `decision:<ref>`, and
  `[[suites]] blocking` refusing uncapped spending runners. A paid round with no hard limit or no
  decision source now refuses (meaning change of `limit_source`, previously any non-empty text).
- Runners `claude-cli` and `claude-plugin` with the score-tier agent sandbox (`evalratchet.sandbox`)
  and the case `[plugin]` table (additive). `TrialResult.cost_usd` may be null and carries
  `refusal`; `RunnerIdentity` gains `call_max_input_tokens`, `call_max_output_tokens`,
  `overshoot_calls` and `plugin_arm` (additive).
