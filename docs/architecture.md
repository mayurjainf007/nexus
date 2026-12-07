# Nexus architecture

Nexus turns source requirements into reviewable engineering artifacts. The main workflow is **analyze → review requirements → generate a project preview → inspect files and coverage**. Requirements, approval, artifacts, and validation evidence have separate lifecycles. The review surface centers on those objects and their relationships.

## Baseline and first increment

The starter included a FastAPI server, a browser page, line-based extraction, a single-file token stream, and two extraction tests. Requirements took ordinal IDs and began generation immediately. The starter branch is the implementation base while the default branch contains the initial README.

The first increment uses a local FastAPI process with a static browser UI. A WebSocket session owns the active analysis and generation state. Analysis proposes candidates with source locations. The user selects the requirements to send to generation. Generation returns an inert, validated multi-file preview with requirement references. This flow needs no database, agent coordinator, workspace checkout, or execution worker. Session state ends when the connection closes.

| Boundary | Responsibilities |
| --- | --- |
| Browser | Text and Markdown ingestion, candidate review, approval selection, pause/resume/stop controls, preview and coverage display |
| Session controller | Message validation, analysis revision, approval resolution, task lifecycle, error reporting, and delivery of current results |
| Requirements | Semantic extraction through a configured provider, deterministic rules offline, source provenance, canonicalization, and stable content identifiers |
| Generation | Bounded multi-file output, path and reference validation, coverage metadata, and an illustrative offline preview |
| Model provider | Proposes candidates and files through structured responses. The application assigns identity, resolves approvals, and validates all output. |

## Domain and state

- **Document and analysis revision.** A document is the submitted text. An analysis revision identifies the current session snapshot and guards decisions against stale or superseded input.
- **Requirement and source span.** A candidate has an ID, normalized statement, kind, and provenance in the submitted text. IDs derive from canonical content independently of source position. Reordering and formatting changes that preserve canonical content preserve its ID. Changed canonical content can produce a new ID. Exact policies and limitations are in [ADR 0001](adr/0001-revision-bound-in-memory-previews.md).
- **Approval.** The user selects requirement IDs from one revision. The server resolves those IDs to the analyzed candidates before sending any work to generation.
- **Project preview.** A result contains proposed paths and contents, their declared requirement links, and uncovered requirements. Traceability reports an association asserted by the generator. Independent validation would establish behavioral evidence against an approved requirement.
- **Generation state.** One active operation owns its result. Pausing controls delivery, and stopping cancels local work. A canceled or superseded operation cannot publish a new preview. The provider controls remote processing and billing.

## Evolution

Persist immutable document versions, approvals, and run events when projects need to survive reconnection. Use relational constraints for requirement revisions and artifact lineage. Add graph projections when impact queries need to traverse requirement, file, test, and decision links. Design persistent IDs and edited-requirement lineage before introducing graph infrastructure.

Add optimistic revision checks for atomic workspace patches. Schedule generation and validation as dependency-ordered jobs tied to immutable inputs. Publish results through a revision check at the artifact store. Run validation in a separate isolation boundary and attach its evidence by exact artifact and evaluator version. Link architecture branches to shared requirement snapshots so review can compare decisions, coverage, and evidence.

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
