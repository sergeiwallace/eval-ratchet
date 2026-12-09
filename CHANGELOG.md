# Changelog

## Unreleased

- Contract version 1: config schema, case format, runner and grader protocols, records and CLI
  exit codes ([docs/contracts.md](docs/contracts.md)).
- Vocabulary blinding at admission (`[admission].vocabulary`, case `vocabulary_exempt`) and
  neutral trial directory names (additive).
- Benchmark fields: RoundRecord `wall_seconds` and `admission`, `cost_usd` null for runners that
  do not spend; SuiteRun `solved_cases`, `cost_per_solved_case_usd`,
  `wall_seconds_per_solved_case` (additive). Reserved names for negative controls and ablation.
