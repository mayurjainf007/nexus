# Security model

## Operating boundary

Run Nexus on loopback for one local operator. The operator controls the server process and selects the text sent through the UI. A configured project database is shared by local workbench connections. Any local client with endpoint access can reach the same project records. Remote exposure requires authentication, authorization, per-user limits, and a deployment review.

The browser, uploaded text, WebSocket messages, and provider results cross trust boundaries. The server keeps credentials in environment configuration. When configured for provider-assisted work it sends analysis input and approved generation inputs to the provider. Use documents suitable for external processing. Review the provider's data-handling terms before using organizational material.

| Surface | Requirement |
| --- | --- |
| Local endpoint | Bind the server to loopback. The HTTP and WebSocket handlers admit `localhost`, `127.0.0.1`, and `[::1]` as hosts. The WebSocket requires an exact same-origin browser header. Origin checks constrain browsers, and authentication is a prerequisite for remote access. |
| Message protocol | Validate action, value types, document size, and current analysis revision. Resolve selected IDs against server-owned candidates. On failure, return a usable status and log exception classes without user data. |
| Model instructions | Place uploaded text in the data portion of bounded provider requests with timeouts. Validate output structure and source references in application code. Quoted source and schema agreement provide structural checks. Semantic review remains the user's responsibility. |
| Generated files | Treat paths and contents as untrusted. Validate paths, enforce output bounds, and render source as plain text. A Content Security Policy limits scripts and styles to the shipped assets and connections to the local WebSocket. The preview grants no authority to write files, run commands, or fetch dependencies. |
| Cancellation | Tear down session work on close and invalidate active work on source edits. Check the run, approval, and analysis at publication time. Pause controls delivery. Provider-side cancellation or billing cessation depends on provider behavior. |
| Credentials | Exclude environment files from version control. Keep credential values out of UI state, model messages, error payloads, and artifacts. |
| Project database | Store versioned project data in a private SQLite file and isolate it from source control. Use transactional writes so a record and its audit event commit together. Scope previews to their approval and reject stale updates. |
| Patch review and apply | Read the current managed base for review. Require an explicit apply request for the exact plan served on the connection. Revalidate the plan and approval context against the current persisted state inside the apply transaction. The server writes the resulting text snapshot to SQLite. Downloaded diffs contain generated code and should be handled as project data. |

## Stored project data

Persistence is opt-in through `NEXUS_DB_PATH`. The containing directory must already exist. Use a directory owned by the server's local operator and limit access to the operator. On POSIX systems the store requires a private database file. Keep permissions on the directory, database, SQLite sidecar files, and backups appropriately restricted.

The SQLite file holds project names, original analyzed documents, requirement provenance, approval and preview history, managed file snapshots, run events, and activity timestamps. Run records store bounded statuses and reasons. Provider exception details stay outside the database. Project records are stored in plaintext with operator-managed retention. The workbench restores the newest committed state and shows recent run and audit history. Older records accumulate in the database.

Use a SQLite-aware backup while the server is running or stop the server before copying the database. Protect backups like the source database. Any file copies keep their own retention lifecycle. To retire all data from one installation, stop its server and remove its database and the backups you intend to retire.

## Gates for expanded access

1. Authenticate project users and enforce access by project and operation. Add project-level quotas, tenant audit controls, retention, and deletion before offering shared projects.
2. Require explicit approval and a reviewed base revision for filesystem writes. Resolve paths against a workspace root at apply time, check symlinks and concurrent changes, and apply updates atomically.
3. Run generated-code acceptance work in disposable workers with deny-by-default network access, no mounted host credentials, and bounded CPU, memory, filesystem, and wall time. Capture evidence outside the worker. Independently test confinement before offering execution.
4. Require Git review for changes to the generator, security boundaries, CI permissions, or deployment controls. Limit build and release credentials to the jobs that need them.
