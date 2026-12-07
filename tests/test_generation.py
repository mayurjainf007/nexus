import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from openai import AsyncOpenAI

from nexus.core import analyze_requirements
from nexus.generation import (
    MAX_FILE_CHARS,
    MAX_FILES,
    GeneratedFile,
    GenerationDraft,
    generate_project,
)


@pytest.fixture
def approved():
    return asyncio.run(analyze_requirements(
        "# Product brief\n\n"
        "The system must record events.\n"
        "The system must display a status page."
    ))


def provider(payload, *, refusal=None):
    parse = AsyncMock(return_value=SimpleNamespace(choices=[
        SimpleNamespace(message=SimpleNamespace(parsed=payload, refusal=refusal)),
    ]))
    return SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(parse=parse)))


def proposed_file(path, *requirement_ids, content=""):
    return {
        "path": path,
        "content": content,
        "purpose": "Support the implementation.",
        "requirement_ids": list(requirement_ids),
    }


def propose(approved, *files):
    response = {"summary": "Preview", "files": list(files)}
    return asyncio.run(generate_project(approved, client=provider(response)))


def test_demo_marks_all_requirements_uncovered(approved):
    result = asyncio.run(generate_project(approved))
    assert result.mode == "demo"
    assert [file.path for file in result.files] == ["README.md", "src/main.py"]
    assert all(not file.requirement_ids for file in result.files)
    assert result.uncovered_requirement_ids == [requirement.id for requirement in approved]


def test_provider_schema_and_approval_snapshot(approved):
    first, second = approved
    draft = GenerationDraft(
        summary="Record events. The status page is pending.",
        files=[
            GeneratedFile(**proposed_file("src/events.py", first.id, content="events = []\n")),
            GeneratedFile(**proposed_file("src/__init__.py")),
        ],
    )
    def respond(request):
        assert request.url.path == "/v1/chat/completions"
        payload = json.loads(request.content)
        assert payload["model"] == "test-model"
        assert payload["response_format"]["json_schema"]["strict"] is True
        assert payload["response_format"]["json_schema"]["name"] == "GenerationDraft"
        assert payload["max_completion_tokens"] > 0
        assert json.loads(payload["messages"][1]["content"]) == [
            {"id": item.id, "kind": item.kind, "text": item.text} for item in approved
        ]
        return httpx.Response(200, json={
            "id": "test-completion",
            "object": "chat.completion",
            "created": 0,
            "model": payload["model"],
            "choices": [{
                "index": 0,
                "finish_reason": "stop",
                "message": {"role": "assistant", "content": draft.model_dump_json()},
            }],
        })

    async def generate_with_sdk():
        transport = httpx.MockTransport(respond)
        async with AsyncOpenAI(
            api_key="mock-transport-test",
            base_url="https://nexus.example.invalid/v1",
            http_client=httpx.AsyncClient(transport=transport),
        ) as client:
            return await generate_project(approved, client=client, model="test-model")

    result = asyncio.run(generate_with_sdk())
    assert result.mode == "provider"
    assert result.files[0].requirement_ids == [first.id]
    assert result.uncovered_requirement_ids == [second.id]


@pytest.mark.parametrize("path", [
    "/entry.py",
    "../entry.py",
    "src/./entry.py",
    "src/../entry.py",
    "src//entry.py",
    "src/",
    "src\\entry.py",
    "C:/entry.py",
    ".GIT/config",
    "src/nul.txt",
    "src/entry.",
    "src/bad\x00file",
])
def test_rejects_nonportable_paths(approved, path):
    with pytest.raises(ValueError, match="portable project-relative"):
        propose(approved, proposed_file(path))


@pytest.mark.parametrize("first, second", [
    ("src/main.py", "src/main.py"),
    ("src/main.py", "src/Main.py"),
    ("src", "src/main.py"),
    ("Src", "src/main.py"),
    ("Src/main.py", "src/init.py"),
])
def test_rejects_colliding_paths(approved, first, second):
    with pytest.raises(ValueError, match="duplicate paths|conflicting paths"):
        propose(approved, proposed_file(first), proposed_file(second))


def test_rejects_unknown_or_duplicate_requirement_links(approved):
    with pytest.raises(ValueError, match="distinct and approved"):
        propose(approved, proposed_file("main.py", "unknown-id"))
    with pytest.raises(ValueError, match="distinct and approved"):
        propose(approved, proposed_file("main.py", approved[0].id, approved[0].id))


def test_rejects_excessive_preview_size(approved):
    with pytest.raises(ValueError, match="at most"):
        propose(approved, *[proposed_file(f"file-{i}.py") for i in range(MAX_FILES + 1)])
    with pytest.raises(ValueError, match="at most"):
        propose(approved, proposed_file("main.py", content="x" * (MAX_FILE_CHARS + 1)))
    with pytest.raises(ValueError, match="project size limit"):
        propose(approved, *[
            proposed_file(f"file-{i}.py", content="x" * MAX_FILE_CHARS) for i in range(3)
        ])


def test_rejects_missing_or_malformed_provider_output(approved):
    with pytest.raises(ValueError, match="structured project preview"):
        asyncio.run(generate_project(approved, client=provider(None, refusal="declined")))
    with pytest.raises(ValueError, match="validation error"):
        asyncio.run(generate_project(approved, client=provider({"files": []})))
    with pytest.raises(ValueError, match="control characters"):
        propose(approved, proposed_file("main.py", content="value = 1\x1b"))


def test_requires_distinct_approved_requirements(approved):
    with pytest.raises(ValueError, match="distinct approved requirements"):
        asyncio.run(generate_project([]))
    with pytest.raises(ValueError, match="distinct approved requirements"):
        asyncio.run(generate_project([approved[0], approved[0]]))
