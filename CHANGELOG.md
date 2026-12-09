# Changelog

## Unreleased

- Vocabulary blinding matches whole tokens and simple inflections instead of substrings, so
  `latest` no longer counts as `test` and `evaluation` no longer counts as `eval` (meaning
  change of `[admission].vocabulary`).
- Preregistered confirmation: Comparison gains `confirmation_plan` and `confirmation_attempts`;
  `[compare] max_confirmation_attempts` (default 1) caps `compare --confirm` attempts, every
  launched attempt counts, and an attempt past the cap exits 2. `confidence` is now the
  family-wise confidence per case over every allowed attempt, each one-sided bound tested at
  `1 - (1 - confidence) / (2m)` (meaning change: at one attempt a bound is now at 0.975 for
  `confidence = 0.95`). A case is cleared only once every allowed attempt completed.
- The confirmation plan, its attempts, the ablation runs and the reduction belong to the arms
  key (Comparison and ConfirmationPlan `arms_key`, SuiteRun `arms_key`), not to the run ids: a
  rerun of either arm on the same value meets the same plan and cap, and every planned case
  stays suspected until it settles. The plan lives in `plans/<arms_key>.json` and lists
  `regression_case_ids` and `improvement_case_ids`. `compare --confirm` past the cap exits 2
  before the negative control runs, with no file written.
- Provisional keep: verdict `keep-provisional` (exit 3, never promotable) while any ablation
  clause has no result, and for a keep whose ablation found a dead clause until `[ablation]
  reduced` keeps against the same baseline and negative control. The reduced candidate is pinned
  in `reductions/<arms_key>.json` when it first runs; a later different value, or one equal to
  the candidate, is refused. A reduced candidate that confirms a regression sets the dead
  clauses' `refuted_by`. Comparison gains `reduction`, SuiteRun gains `reduction_of`.
- Comparison `arms_key`, `confirmation_plan`, `confirmation_attempts` and `reduction` are
  required: a comparison an older evalratchet wrote is refused, not loaded (breaking, before
  1.0). AblationEntry gains the required `refuted_by`.
- A negative control's comparison is no longer ablated.

- Contract version 1: config schema, case format, runner and grader protocols, records and CLI
  exit codes ([docs/contracts.md](docs/contracts.md)).
- Vocabulary blinding at admission (`[admission].vocabulary`, case `vocabulary_exempt`) and
  neutral trial directory names (additive).
- Benchmark fields: RoundRecord `wall_seconds` and `admission`, `cost_usd` null for runners that
  do not spend; SuiteRun `solved_cases`, `cost_per_solved_case_usd`,
  `wall_seconds_per_solved_case` (additive).
- `compare` and `compare_runs` (previously not implemented): the comparability refusal naming each
  difference, `latest` baseline selection, hold-for-confirmation, `compare --confirm` launching
  the alternating confirmation run, Clopper-Pearson confirmation, waivers that validate only for a
  listed human, `require_promotable`, and the ComparisonRefusal record. SuiteRun gains `purpose`,
  `comparison_id`, `negative_control_run_id`, `ablation_clause` and `control_of`; Comparison gains
  `comparison_id`, `split`, `compared_at`, `refusals`, `waiver_problems`, `negative_control`,
  `ablation` and the useful-round fields; each case entry gains `status` and `confirmation`
  (additive).
- Negative-control suites (`[[suites]] negative_control`), leave-one-out ablation
  (`[ablation] clauses`), grader anchor sets (`[anchors] dir`) feeding `anchor_set_version`, and
  the `claude-plugin` runner's no-plugin arm recorded as its own run (additive).
- `report --compare ID --format markdown`, `rounds`, `mark-useful`, the MCP `rounds` tool and the
  API `useful_rounds` and `mark_useful` (additive).
- Budget ledger (`evalratchet.budget`, `ledgers/<round_id>.json`): per-trial reservation of the cap
  plus one declared overshoot, settlement to actual cost, overshoot and unresolved usage fail the
  round, judge-call reservations, `[budget.pricing]`, `limit_source` must be `decision:<ref>`, and
  `[[suites]] blocking` refusing uncapped spending runners. A paid round with no hard limit or no
  decision source now refuses (meaning change of `limit_source`, previously any non-empty text).
- Runners `claude-cli` and `claude-plugin` with the score-tier agent sandbox (`evalratchet.sandbox`)
  and the case `[plugin]` table (additive). `TrialResult.cost_usd` may be null and carries
  `refusal`; `RunnerIdentity` gains `call_max_input_tokens`, `call_max_output_tokens`,
  `overshoot_calls` and `plugin_arm` (additive).
- `evalratchet mcp` (extra `mcp`, MCP Python SDK 2.x): the tools `list_suites`, `validate`,
  `run_suite`, `report`, `compare` and `verify`, each returning the CLI's
  `--json` payload; the CLI and the tools share `evalratchet.commands` (additive).
- OTLP/HTTP span export when `[telemetry] otlp_endpoint` is set (extra `otel`): one
  `telemetry.export_failed` warning on a failed export, and a configured endpoint without the
  extra now refuses (exit 2) instead of warning (meaning change).
- The `inspect` runner (extra `inspect`) and the case `[inspect]` table; `RunnerIdentity`
  gains `batch_trials`, `TrialSpec` gains `trials`, and the engine reserves a batch runner's whole
  launch before it starts (additive).
- A Claude Code plugin in `plugins/claude-code/` with the `evalratchet` skill, the MCP server
  registration and one plugin eval case.
