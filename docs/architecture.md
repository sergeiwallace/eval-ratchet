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
   failing holds the verdict until a fresh confirmation run of both arms, launched through the
   same engine and ledger with the arms alternating, confirms it by Clopper-Pearson bounds or
   clears it. Waivers (`evalratchet.waivers`) validate only for a listed human authority. A
   suite's negative control runs beside every candidate round and folds its verdict in; after a
   keep, configured clauses are ablated one at a time to find dead ones.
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

## Trust boundaries

The candidate (the harness change and any agent that wrote it) never gets write access to cases,
graders, fixtures, anchors, the sealed split, the record store or the signing key. On a machine
where every process runs as one user, the record chain proves integrity against trial processes
only; promotion re-runs the deciding comparison from pinned commits until a separate signing
identity exists.

The loop-4 controls (`evalratchet.integrity`, contract section 11) enforce that boundary at four
points:

1. Before a trial launches, a probe runs inside that trial's own bubblewrap sandbox, with its
   exact mounts, and tries to write every protected path and read the record store and every
   other sealed case. Any success, or a probe that cannot run, aborts the round before a grader
   runs and before a record is written. Every built-in runner launches through the same
   `sandbox.wrap`, the `command` runner included, and a host where bwrap cannot build a namespace
   refuses the round. The engine refuses a runner plugin that does not declare `reach_checked`;
   a plugin runs inside the engine's process, so that declaration guards against an omission,
   not against hostile plugin code, which could rewrite the records directly.
2. The runner signs each record (below), and `verify` refuses a missing, unknown or bad signature.
3. A fix diff that touches a protected path is refused, and a verdict cannot be recorded on it.
4. A fix ships only with a passing verdict on that exact diff (bound by the digest of its two
   trees) from a verifier that is not its author and is a human or another model family; with
   none it holds. It also holds until the author's launch, named by its digest, has a passing
   recorded reach check. The engine records and enforces both; the consumer launches the agents.

### Signing

The runner signs each record's `record_sha256` with Ed25519 through the `cryptography` package
(pyca), a core dependency. Options compared:

| Option | Fit | Upkeep | Chosen |
|---|---|---|---|
| Ed25519 via `cryptography` | In-process, one call per record, no extra binary; already in the lock file through `mcp` | pyca, released monthly | Yes |
| minisign | Needs the minisign binary on every host; one process per record | Small project, slow release cadence | No |
| `ssh-keygen -Y sign` | OpenSSH is on most hosts, but one process and a temporary file per record | OpenSSH | No |
| sigstore | Keyless signing needs an OIDC identity and network access per signature; built for release artifacts | Active | No |

The key is 32 raw bytes, hex-encoded in `<records_dir>/keys/runner.key` (mode 0600), created by
the first signed append; `records_dir` already resolves outside the repository and every trial
mount, and the reach check proves no trial can read it. `keys/writers/<writer_id>.pub` lists every
key this store has signed with, so a rotated key's older records still verify. Records written
before signing carry no signature and `verify` refuses them like any other unsigned record: the
signature is what the chain's integrity claim rests on, and a re-run regenerates the records.

### Secret scanning of traces

`evalratchet.traces` keeps allowlisted transcript fields and hashes the rest; every kept value is
scanned with detect-secrets (Yelp), in the optional `traces` extra. Options compared:

| Option | Licence | Fit | Upkeep | Chosen |
|---|---|---|---|---|
| detect-secrets | Apache-2.0 | A Python library with an in-process `scan_line`; installs with uv | Releases slowed (1.5 in 2024) but the plugin set covers the common credential formats | Yes |
| gitleaks | MIT | The most active rule set, but a Go binary with no Python package; every host would need it on PATH | Very active | No |
| trufflehog | AGPL-3.0 | Verifies found secrets against live services over the network; licence and network use both conflict with a library that must not call out | Active | No |

The reader turns off detect-secrets' verification filter, so scanning never makes a network call.
A missing extra refuses the read (exit 2) before the transcript is opened.

## Front ends

The CLI (`evalratchet.cli`) and the MCP server (`evalratchet.mcp_server`, extra `mcp`) are two
front ends over one module, `evalratchet.commands`: each command loads the config at call time,
calls the engine and returns the payload that `--json` prints and the tool returns. The Claude
Code plugin in `plugins/claude-code/` registers the MCP server and carries a skill that tells an
agent the order of operations (validate, run, report, compare, verify). Optional extras (`mcp`, `otel`,
`inspect`) are imported only by the code that needs them, and a missing one is refused with the
install line.
