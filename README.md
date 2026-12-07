# Nexus IDE

Experimental requirements-driven, steerable coding workspace. v0.1 is a local prototype, not production software.

## Run

Python 3.11+ recommended.

```sh
python -m venv .venv
source .venv/bin/activate
pip install -e '.[test]'
python -m uvicorn nexus.app:app --host 127.0.0.1 --port 8000
```

Open http://127.0.0.1:8000. Without an API key the app streams a deliberately incomplete demo scaffold. For live generation set OPENAI_API_KEY in your shell and optionally NEXUS_MODEL. Requirements are sent to the configured OpenAI model; use nonconfidential data only. Pause gates displayed output, not necessarily provider-side generation or billing. Stop cancels the local request. No generated code is executed or persisted. Requirement extraction is line-based, not semantic. Only text and Markdown are supported. No authentication; local use only.

Run `python -m pytest`.

## Roadmap

1. Semantic requirements extraction with human approval and stable IDs.
2. Structured multi-file plans and atomic patches, with Git checkpoints.
3. Real-time steering with cancellation and dependency-aware invalidation.
4. Independent acceptance tests in isolated execution environments.
5. Requirements traceability and evidence, architecture branches and drift detection.

## Import into GitHub

Clone your existing repository, copy these files into it (review README replacement), create a feature branch, run tests, commit and push, then open a pull request. Never commit API keys.
