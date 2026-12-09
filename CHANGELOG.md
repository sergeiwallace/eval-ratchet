# Changelog

## Unreleased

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
- Signed records: the store signs every RoundRecord with an Ed25519 key under
  `<records_dir>/keys/` and sets `writer_id`; `verify` refuses a missing or bad signature, a
  missing writer identity and an unknown writer. Records written before signing no longer verify
  (meaning change of `signature`, previously always null). New core dependency `cryptography`.
- The pre-trial reach check: every trial's sandbox is probed for write access to the protected
  paths and read access to the record store and other sealed cases, and the round aborts before
  grading on any hit. The `command` and `inspect` runners now run their process in the bubblewrap
  trial sandbox, so they need bwrap too (meaning change); `[runners.command] ro_paths` and
  `[integrity] protected_paths` are new; `TrialWorkspace` gains `protected` (additive).
- Loop-4 fix controls: `evalratchet fix brief|check|verdict|reach|gate`, the `VerifierVerdict`
  record under `verdicts/`, `DETERRENCE_SENTENCE`, and the MCP tools `fix_brief`,
  `check_fix_diff`, `record_fix_verdict`, `check_agent_reach` and `fix_gate`. `fix reach
  --agent-id` records a `ReachResult` under `reach/`, and `fix gate` holds (exit 3) until the
  author's launch, named by `fix gate --launch-sha256`, has a passing one against the current
  protected paths. A verdict counts only for the author id and family it was recorded for.
  Runner plugins must set `reach_checked = True` (meaning change: a plugin without it is
  refused). Grader and runner protection covers the plugin's whole top-level package, a fix may
  not repoint a symlinked asset, and `fix check` lists assets outside the repository in
  `outside_repo`. A command trial whose `rw_paths` hold a hard link to a protected file is refused.
- `evalratchet verify --rerun COMPARISON_ID` (`rerun_comparison`, the MCP `verify` tool's
  `rerun`): both arms of a stored comparison run again from their pinned commits and decide
  afresh; SuiteRun `purpose` gains `rerun` (additive).
- `evalratchet trace` and the MCP tool `read_trace` (extra `traces`, detect-secrets): a
  transcript as allowlisted fields and hashes, with any span a scanner flags dropped; values
  kept through `--allow` also pass fixed long-token and URL-password patterns (additive).
