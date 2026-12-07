# Security model

## Operating boundary

Run this increment on loopback for one local operator. The operator controls the server process and selects the text sent through the UI. The application holds no tenant identity, persistent workspace, or execution capability. Remote exposure requires authentication, authorization, per-user limits, and a deployment review.

The browser, uploaded text, WebSocket messages, and provider results cross trust boundaries. The server keeps credentials in environment configuration. When configured for provider-assisted work it sends analysis input and approved generation inputs to the provider. Use documents suitable for external processing. Review the provider's data-handling terms before using organizational material.

| Surface | Requirement |
| --- | --- |
| Local endpoint | Bind the server to loopback. The HTTP and WebSocket handlers admit `localhost`, `127.0.0.1`, and `[::1]` as hosts. The WebSocket requires an exact same-origin browser header. Origin checks constrain browsers, and authentication is a prerequisite for remote access. |
| Message protocol | Validate action, value types, document size, and current analysis revision. Resolve selected IDs against server-owned candidates. On failure, return a usable status and log exception classes without user data. |
| Model instructions | Place uploaded text in the data portion of bounded provider requests with timeouts. Validate output structure and source references in application code. Quoted source and schema agreement provide structural checks. Semantic review remains the user's responsibility. |
| Generated files | Treat paths and contents as untrusted. Validate paths, enforce output bounds, and render source as plain text. A Content Security Policy limits scripts and styles to the shipped assets and connections to the local WebSocket. The preview grants no authority to write files, run commands, or fetch dependencies. |
| Cancellation | Tear down session work on close and prevent stale delivery. Pause controls what the browser receives. Provider-side cancellation or billing cessation depends on provider behavior. |
| Credentials | Exclude environment files from version control. Keep credential values out of UI state, model messages, error payloads, and artifacts. |

## Gates for expanded access

1. Authenticate project users and enforce access by project and operation. Add quotas, auditable approvals, retention, and deletion before storing real project data.
2. Require explicit approval and a reviewed base revision for filesystem writes. Resolve paths against a workspace root at apply time, check symlinks and concurrent changes, and apply updates atomically.
3. Run generated-code acceptance work in disposable workers with deny-by-default network access, no mounted host credentials, and bounded CPU, memory, filesystem, and wall time. Capture evidence outside the worker. Independently test confinement before offering execution.
4. Require Git review for changes to the generator, security boundaries, CI permissions, or deployment controls. Limit build and release credentials to the jobs that need them.
