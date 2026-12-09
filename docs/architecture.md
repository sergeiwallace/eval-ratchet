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
   joins two runs case by case and refuses unless their comparability keys differ in exactly the
   declared candidate field.

## What is adopted and what is built

| Part | Adopted | Built here, and why |
|---|---|---|
| Trial execution for agents | Inspect AI (with Inspect SWE's Claude Code and Codex agents), Claude Code's `claude plugin eval`, headless agent CLIs | Thin adapters only |
| Deterministic trials | Python `subprocess` | The `command` runner |
| Sandboxing | git (single-commit clones), bubblewrap, Claude Code's `CLAUDE_CODE_SHELL_PREFIX` and `CLAUDE_CODE_SUBPROCESS_ENV_SCRUB` | Orchestration: the trial sandbox around the agent, the shell guard around its shells, the negative probes |
| Records and schemas | pydantic v2, JSON Schema | The record fields, the hash chain |
| CLI | typer | Commands and exit codes |
| MCP server | the official `mcp` Python SDK (FastMCP) | Tool wrappers over the Python API |
| Logs | structlog | Bound fields |
| Telemetry | OpenTelemetry API, SDK and OTLP exporter | Span names and attributes |
| Plugins | Python entry points | Two groups |
| Comparator, bounds, budget ledger, admission, calibration | none found that implements them | All of it: these are the gaps |

## Trust boundaries

The candidate (the harness change and any agent that wrote it) never gets write access to cases,
graders, fixtures, anchors, the sealed split, the record store or the signing key. On a machine
where every process runs as one user, the record chain proves integrity against trial processes
only; promotion re-runs the deciding comparison from pinned commits until a separate signing
identity exists.
