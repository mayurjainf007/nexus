# Nexus architecture

Nexus turns source requirements into reviewable engineering artifacts. The main workflow is **analyze → review requirements → generate a project preview → inspect files and coverage**. Requirements, approval, artifacts, and validation evidence have separate lifecycles. The review surface centers on those objects and their relationships.

## Workbench and storage

A local FastAPI process serves the browser UI and controls the lifecycle of analysis and generation. The default in-memory workflow runs per WebSocket connection. With `NEXUS_DB_PATH` configured, SQLite also stores committed project revisions, approvals, successful previews, managed file snapshots, and run and activity events. The browser can reopen those records after disconnecting.

| Boundary | Responsibilities |
| --- | --- |
| Browser | Document ingestion, project and candidate review, approval, generation controls and run history, preview and coverage, and patch review and export |
| Session controller | Message validation, analysis revision, approval resolution, optimistic concurrency, task lifecycle and invalidation, error reporting, delivery of results, and tracking of the patch offered for review |
| Requirements | Semantic extraction through a configured provider, deterministic rules offline, source provenance, canonicalization, and stable content identifiers |
| Generation | Bounded multi-file output, path and reference validation, coverage metadata, and an illustrative offline preview |
| Model provider | Proposes candidates and files through structured responses. The application assigns identity, resolves approvals, and validates all output. |
| Patch planner | Builds structured file changes and a Git-compatible diff against an exact project file revision. Validates paths, content, and size before review and apply. |
| Project store | Opt-in SQLite storage for immutable analysis revisions, approvals, previews, file snapshots, run events, and activity. Transactions enforce the expected state and preserve artifact lineage. |

## Domain and state

- **Project, document, and analysis revision.** A project has an ordered history of snapshots. Each analysis revision records the submitted source and its candidates and guards decisions against stale or superseded input.
- **Requirement and source span.** A candidate has an ID, normalized statement, kind, and provenance in the submitted text. IDs derive from canonical content independently of source position. Reordering and formatting changes that preserve canonical content preserve its ID. Changed canonical content can produce a new ID. Exact policies and limitations are in [ADR 0001](adr/0001-revision-bound-in-memory-previews.md).
- **Approval.** The user selects requirement IDs from one revision. The server resolves those IDs to the analyzed candidates and records the explicit generation request before sending work to generation.
- **Project preview.** A result contains proposed paths and contents, their declared requirement links, and uncovered requirements. Traceability reports an association asserted by the generator. Independent validation would establish behavioral evidence against an approved requirement.
- **Generation run.** A saved project's run starts with its accepted approval and records lifecycle events. Pausing controls delivery. Stops, source edits, disconnections, and superseding revisions or approvals can revoke publication. The completion event and preview commit together. The provider controls remote processing and billing. See [ADR 0004](adr/0004-generation-runs-and-invalidation.md).
- **Activity and lineage.** A project records its analysis, approval, and preview events alongside the committed records. Unchanged IDs link requirements across revisions. Approval remains bound to its original revision. See [ADR 0002](adr/0002-durable-local-projects.md).
- **Patch plan and managed file revision.** A plan describes creates and replacements for an exact managed base. The session checks the reviewed plan and its approval context. The store verifies the expected state and commits a new SQLite file snapshot with its audit event. See [ADR 0003](adr/0003-reviewed-managed-patches.md).

## Evolution

Extend requirement lineage with explicit edit, split, and merge decisions. Add graph projections when impact queries need to traverse requirement, file, test, and decision links. Keep durable record relations as the source of those projections.

Schedule generation and validation as dependency-ordered jobs tied to immutable inputs. Run validation in a separate isolation boundary and attach its evidence by exact artifact and evaluator version. Link architecture branches to shared requirement snapshots so review can compare decisions, coverage, and evidence.

## Engineering ownership

The roles below identify review responsibilities for one shared backlog.

| Discipline | Responsibility and review gate |
| --- | --- |
| Principal software architecture | Domain boundaries, invariants, ADRs, and cross-component changes |
| Backend engineering | Protocol contracts, state transitions, concurrency, and persistence |
| Frontend and IDE engineering | Approval UX, accessible controls, artifact navigation, and browser regressions |
| AI and LLM engineering | Structured provider adapters, capability checks, evaluations, and request cost limits |
| Requirements intelligence | Source fidelity, semantic extraction precision and recall, identity, and change lineage |
| Knowledge graph and data engineering | Trace links, dependency graph, lineage, and impact queries |
| Security engineering | Threat model, isolation, secrets design, and privileges review |
| DevOps and infrastructure | Reproducible installation, CI checks, release provenance, and deploy controls |
| Quality assurance and validation | Independent acceptance criteria, fixture selection, evidence quality, and release gate |
| Product engineering and user experience | Workflow decisions, success metrics, accessibility, and user acceptance |

See [Engineering backlog](backlog.md), [Security model](security.md), and [Verification and release](verification.md).
