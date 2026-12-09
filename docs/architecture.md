# Architecture

evalratchet is a small core with adapters at its edges. The adapters run trials with tools that
already exist; the core does the bookkeeping none of them does.

## Flow of one round

```mermaid
flowchart LR
    C[evalratchet.toml] --> E[engine]
    S[suites and cases] --> A[admission]
    A --> E
    E --> AD[admission command]
    E --> W[sealed workspace]
    W --> R[runner adapter]
    R --> G[graders]
    G --> ST[(record store, hash-chained)]
    ST --> B[bounds and report]
    ST --> CMP[compare: keep, hold or revert]
```

1. The engine loads the config at call time and resolves each case's runner and graders.
2. Admission has already validated each case: its reference solution passes, its null and
   adversarial solutions fail for the intended reason, and a reviewer of another model family (or
   a human) found no unstated requirement.
3. Before each trial the engine runs the admission command (a host's load check, for example),
   checks free space, reserves the trial's budget cap, and builds a sealed workspace: a fresh
   clone of one pinned commit with no other refs and the eval assets removed.
4. The runner adapter runs the trial and returns paths to its output, never the content. An
   agent runner starts the agent inside a bubblewrap sandbox holding only the clone, a fresh
   `HOME` and declared read-only paths, and routes every shell the agent starts through a second
   bwrap layer that cannot read the model credential the agent process holds. When usage arrives
   the ledger replaces the reservation with the actual cost; an overshoot or a cost it cannot
   read fails the round.
5. Graders decide the outcome. Deterministic graders can block; model judges stay advisory until
   a calibration policy allows them to block.
6. The runner-owned writer appends one record per trial to an append-only, hash-chained file
   outside every trial workspace.
7. `report` states each case's pass count with the failure-rate bound it supports. `compare`
   (`evalratchet.compare`) joins two runs case by case and refuses unless their comparability
   keys differ in exactly the declared candidate field. A case that went from always passing to
   failing holds the verdict until the comparison's preregistered confirmation plan settles it:
   fresh runs of both arms, launched through the same engine and ledger with the arms
   alternating, compared by Clopper-Pearson bounds, at most a fixed number of attempts. Waivers
   (`evalratchet.waivers`) validate only for a listed human authority. A suite's negative control
   runs beside every candidate round and folds its verdict in; after a keep, configured clauses
   are ablated one at a time to find dead ones, and a keep with a dead clause stays provisional
   until the candidate without them keeps too.
8. Before any trial, each grader's anchor set (`evalratchet.anchors`) must classify its known
   cases; the result goes into the comparability key, so a grader change that breaks its anchors
   makes the round not comparable.
9. `report --compare` (`evalratchet.report`) renders the advisory markdown for a pull request
   from records only, and `rounds` counts the useful rounds that a nightly job waits on.

## What is adopted and what is built

| Part | Adopted | Built here, and why |
|---|---|---|
| Trial execution for agents | Inspect AI (the `inspect` runner: a case's task, one epoch per trial), Claude Code's `claude plugin eval`, headless agent CLIs | Thin adapters only |
| Deterministic trials | Python `subprocess` | The `command` runner |
| Sandboxing | git (single-commit clones), bubblewrap, Claude Code's `CLAUDE_CODE_SHELL_PREFIX` and `CLAUDE_CODE_SUBPROCESS_ENV_SCRUB` | Orchestration: the trial sandbox around the agent, the shell guard around its shells, the negative probes |
| Records and schemas | pydantic v2, JSON Schema | The record fields, the hash chain |
| CLI | typer | Commands and exit codes |
| MCP server | the official `mcp` Python SDK (`MCPServer`, formerly FastMCP) | Tool wrappers over `evalratchet.commands`, the module the CLI calls |
| Agent plugin | Claude Code plugins (manifest, skills, `.mcp.json`, `claude plugin eval`) | One skill and the server registration |
| Logs | structlog | Bound fields |
| Telemetry | OpenTelemetry API, SDK, batch span processor and OTLP/HTTP exporter; the GenAI semantic conventions' `gen_ai.request.model` | Span names and attributes, one warning on a failed export |
| Plugins | Python entry points | Two groups |
| Comparator, bounds, budget ledger, admission, calibration | none found that implements them | All of it: these are the gaps |

## Decisions behind keep or revert

Vocabulary blinding rests on one practitioner source (the pstack Eval playbook), so the word
list is exploratory: it stays enforced at admission and is to be revisited once rounds show
whether blinding changes outcomes or costs admissions. Matching is by whole token with simple
inflections rather than by substring, because a substring match refused ordinary words such as
`latest` for `test`. The cost is that a derived word (`evaluation` for `eval`) no longer matches;
a project that wants it lists it.

Confirmation uses a preregistered fixed-N plan: the cases, trials per arm and maximum attempts
are recorded when a comparison first holds, every launched attempt counts, and each one-sided
bound is tested at `1 - (1 - confidence) / (2m)`, so the chance that a case with no real change
is confirmed in any of the `m` attempts stays within `1 - confidence`. A case clears only after
all `m` attempts complete. Before this, `compare --confirm` read the newest completed attempt,
so a caller could rerun it until a regression failed to confirm. A sequential test (Wald's SPRT,
or a group-sequential design with an alpha-spending function) was the alternative considered:
it would stop early on clear cases and spend fewer trials on average. Fixed-N was chosen because
the bounds comparison already in `evalratchet.bounds` is not a likelihood-ratio statistic, so a
sequential design would need a second test and a spending schedule to preregister, while the
fixed plan reuses the shipped bounds and lets the budget ledger reserve one attempt's cost up
front. The bound is per case; across several suspected cases it is not adjusted. An attempt that
was launched and did not complete still uses its place in the plan, because stopping an attempt
early is itself a way to look at the data.

A keep whose ablation finds a dead clause is a separate verdict, `keep-provisional`, rather than
a flag on `keep`, so a consumer reading only the verdict or the exit code (3) never sees a keep.
It becomes final when the reduced candidate, named by `[ablation] reduced`, runs as a candidate
round with its negative control and keeps against the same baseline. The reduced candidate is
one config value like the clauses' `without`, since the dead clauses are known only after the
ablation has run.

## Trust boundaries

The candidate (the harness change and any agent that wrote it) never gets write access to cases,
graders, fixtures, anchors, the sealed split, the record store or the signing key. On a machine
where every process runs as one user, the record chain proves integrity against trial processes
only; promotion re-runs the deciding comparison from pinned commits until a separate signing
identity exists.

## Front ends

The CLI (`evalratchet.cli`) and the MCP server (`evalratchet.mcp_server`, extra `mcp`) are two
front ends over one module, `evalratchet.commands`: each command loads the config at call time,
calls the engine and returns the payload that `--json` prints and the tool returns. The Claude
Code plugin in `plugins/claude-code/` registers the MCP server and carries a skill that tells an
agent the order of operations (validate, run, report, compare, verify). Optional extras (`mcp`, `otel`,
`inspect`) are imported only by the code that needs them, and a missing one is refused with the
install line.
