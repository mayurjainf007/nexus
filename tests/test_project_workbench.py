"""Acceptance tests for durable workspaces through the public WebSocket protocol."""

import asyncio
from queue import Queue
from threading import Event

import pytest
from fastapi.testclient import TestClient

import nexus.app as nexus_app
from nexus.core import analyze_requirements
from nexus.generation import generate_project

ORIGIN = "http://localhost:8000"
STREAM = "ws://localhost:8000/stream"
TITLE = "Checkout validation"
RECEIPT = "The checkout service must issue a receipt."
AUDIT = "The checkout service must record a timestamp for completed orders."
DOCUMENT = f"# Checkout\n\n- {RECEIPT}\n- {AUDIT}"
UPDATED_DOCUMENT = f"# Checkout\n\n- {AUDIT}\n- The checkout service must mail a receipt."


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("NEXUS_DB_PATH", raising=False)


@pytest.fixture
def database(monkeypatch, tmp_path):
    path = tmp_path / "workspaces.sqlite3"
    monkeypatch.setenv("NEXUS_DB_PATH", str(path))
    return path


@pytest.fixture
def client(database):
    with running_client() as test_client:
        yield test_client


def running_client():
    return TestClient(nexus_app.app, base_url=ORIGIN)


def connect(client):
    return client.websocket_connect(STREAM, headers={"origin": ORIGIN})


def read(socket, event_type, **fields):
    message = socket.receive_json()
    assert message["type"] == event_type, message
    for key, expected in fields.items():
        assert message[key] == expected, message
    return message


def send(socket, action, **fields):
    socket.send_json({"action": action, **fields})


def ready(socket, enabled=True):
    read(socket, "ready", projects_enabled=enabled, mode="demo")


def open_project(socket, project_id):
    send(socket, "open_project", project_id=project_id)
    message = read(socket, "project")
    assert message["project"]["id"] == project_id
    return message


def create_project(socket):
    send(socket, "create_project", title=TITLE)
    message = read(socket, "project", snapshot=None)
    project = message["project"]
    assert project["title"] == TITLE
    assert project["id"] and project["created_at"]
    return project


def analyze(socket, document=DOCUMENT):
    send(socket, "analyze", document=document)
    read(socket, "status", state="analyzing", operation="analysis")
    return read(socket, "requirements")


def start(socket, revision, ids):
    send(socket, "start", revision=revision, requirement_ids=ids)
    read(socket, "status", state="generating", operation="generation")
    return read(socket, "approval", revision=revision)


def history_sequence(message):
    history = message["history"]
    assert all(entry["created_at"] for entry in history), history
    return [(entry["kind"], entry["revision"]) for entry in history]


def test_restart_restores_source_provenance_approval_preview_and_history(database):
    with running_client() as client, connect(client) as socket:
        ready(socket)
        send(socket, "list_projects")
        read(socket, "projects", items=[])
        project = create_project(socket)
        review = analyze(socket)
        revision = review["revision"]
        assert len(review["items"]) == 2
        receipt = next(item for item in review["items"] if "receipt" in item["text"])
        assert receipt["sources"][0]["start_line"] == 3
        assert RECEIPT in receipt["sources"][0]["quote"]
        assert history_sequence(review) == [
            ("analysis_saved", revision),
            ("project_created", None),
        ]

        approval = start(socket, revision, [receipt["id"]])
        assert approval["approval_id"]
        preview = read(socket, "generation", revision=revision)
        assert preview["result"]["uncovered_requirement_ids"] == [receipt["id"]]
        assert len(preview["result"]["files"]) >= 2

    assert database.is_file()
    with running_client() as client, connect(client) as socket:
        ready(socket)
        send(socket, "list_projects")
        read(socket, "projects", items=[project])
        restored = open_project(socket, project["id"])
        assert restored["project"] == project
        snapshot = restored["snapshot"]
        assert snapshot["revision"] == revision
        assert snapshot["document"] == DOCUMENT
        assert snapshot["items"] == review["items"]
        assert snapshot["approved_ids"] == [receipt["id"]]
        assert snapshot["approval_id"] == approval["approval_id"]
        assert snapshot["result"] == preview["result"]
        assert history_sequence(restored) == [
            ("preview_recorded", revision),
            ("approval_recorded", revision),
            ("analysis_saved", revision),
            ("project_created", None),
        ]
        assert restored["history"] == preview["history"]


@pytest.mark.parametrize("stop", [True, False], ids=["stop", "disconnect"])
def test_cancelled_preview_keeps_approval_without_artifact(client, monkeypatch, stop):
    started = Event()
    cancelled = Event()

    async def block_generation(requirements, **kwargs):
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    monkeypatch.setattr(nexus_app, "generate_project", block_generation)

    with connect(client) as socket:
        ready(socket)
        project = create_project(socket)
        review = analyze(socket)
        revision = review["revision"]
        ids = [review["items"][0]["id"]]
        approval = start(socket, revision, ids)
        assert started.wait(3)
        if stop:
            send(socket, "stop")
            read(socket, "status", state="stopped", operation="generation")

    assert cancelled.wait(3)
    with connect(client) as socket:
        ready(socket)
        restored = open_project(socket, project["id"])
        snapshot = restored["snapshot"]
        assert snapshot["revision"] == revision
        assert snapshot["approved_ids"] == ids
        assert snapshot["approval_id"] == approval["approval_id"]
        assert snapshot["result"] is None
        assert restored["history"] == approval["history"]
        assert history_sequence(restored) == [
            ("approval_recorded", revision),
            ("analysis_saved", revision),
            ("project_created", None),
        ]


def test_stopping_analysis_preserves_entire_durable_snapshot(client, monkeypatch):
    started = Event()
    cancelled = Event()

    async def controlled_analysis(document, **kwargs):
        if document == UPDATED_DOCUMENT:
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()
        return await analyze_requirements(document, **kwargs)

    monkeypatch.setattr(nexus_app, "analyze_requirements", controlled_analysis)

    with connect(client) as socket:
        ready(socket)
        project = create_project(socket)
        review = analyze(socket)
        revision = review["revision"]
        start(socket, revision, [review["items"][0]["id"]])
        read(socket, "generation", revision=revision)
        before = open_project(socket, project["id"])

        send(socket, "analyze", document=UPDATED_DOCUMENT)
        read(socket, "status", state="analyzing", operation="analysis")
        assert started.wait(3)
        send(socket, "stop")
        read(socket, "status", state="stopped", operation="analysis")
        assert cancelled.wait(3)

    with connect(client) as socket:
        ready(socket)
        assert open_project(socket, project["id"]) == before


def test_concurrent_analyses_require_reopen_after_conflict(client, monkeypatch):
    pending = Queue()
    slow_document = "The service must notify staff of checkout failures."

    async def controlled_analysis(document, **kwargs):
        if document == slow_document:
            release = asyncio.Event()
            pending.put(release)
            await release.wait()
        return await analyze_requirements(document, **kwargs)

    monkeypatch.setattr(nexus_app, "analyze_requirements", controlled_analysis)

    with connect(client) as first, connect(client) as second:
        ready(first)
        ready(second)
        project = create_project(first)
        initial = analyze(first)
        open_project(second, project["id"])

        send(second, "analyze", document=slow_document)
        read(second, "status", state="analyzing", operation="analysis")
        release = pending.get(timeout=3)
        winner = analyze(first, UPDATED_DOCUMENT)
        assert winner["revision"] != initial["revision"]
        client.portal.call(release.set)
        read(second, "error", code="project_conflict", operation="analysis")

        reopened = open_project(second, project["id"])
        assert reopened["snapshot"]["revision"] == winner["revision"]
        assert reopened["snapshot"]["document"] == UPDATED_DOCUMENT
        assert reopened["snapshot"]["items"] == winner["items"]
        assert reopened["history"] == winner["history"]


def test_stale_tab_cannot_approve_obsolete_revision(client):
    with connect(client) as first, connect(client) as second:
        ready(first)
        ready(second)
        project = create_project(first)
        obsolete = analyze(first)
        open_project(second, project["id"])

        winner = analyze(first, UPDATED_DOCUMENT)
        send(
            second,
            "start",
            revision=obsolete["revision"],
            requirement_ids=[obsolete["items"][0]["id"]],
        )
        read(second, "error", code="project_conflict")

        restored = open_project(second, project["id"])
        assert restored["snapshot"]["revision"] == winner["revision"]
        assert restored["snapshot"]["approved_ids"] == []
        assert restored["snapshot"]["result"] is None
        assert restored["history"] == winner["history"]
        start(second, winner["revision"], [winner["items"][0]["id"]])
        read(second, "generation", revision=winner["revision"])


def test_superseding_approval_blocks_another_tabs_pending_preview(client, monkeypatch):
    pending = Queue()
    slow_id = None

    async def controlled_generation(requirements, **kwargs):
        if [item.id for item in requirements] == [slow_id]:
            release = asyncio.Event()
            pending.put(release)
            await release.wait()
        return await generate_project(requirements, **kwargs)

    monkeypatch.setattr(nexus_app, "generate_project", controlled_generation)

    with connect(client) as first, connect(client) as second:
        ready(first)
        ready(second)
        project = create_project(first)
        review = analyze(first)
        revision = review["revision"]
        slow_id, other_id = [item["id"] for item in review["items"]]
        open_project(second, project["id"])

        old_approval = start(first, revision, [slow_id])
        release = pending.get(timeout=3)
        new_approval = start(second, revision, [other_id])
        assert new_approval["approval_id"] != old_approval["approval_id"]
        winner = read(second, "generation", revision=revision)
        client.portal.call(release.set)
        read(first, "error", code="project_conflict", operation="generation")

        reopened = open_project(first, project["id"])
        snapshot = reopened["snapshot"]
        assert snapshot["revision"] == revision
        assert snapshot["approval_id"] == new_approval["approval_id"]
        assert snapshot["approved_ids"] == [other_id]
        assert snapshot["result"] == winner["result"]
        assert reopened["history"] == winner["history"]


def test_unrecognized_project_and_return_to_temporary_mode(client):
    with connect(client) as socket:
        ready(socket)
        send(socket, "open_project", project_id="f" * 32)
        read(socket, "error", code="project_not_found")

        project = create_project(socket)
        saved = analyze(socket)
        send(socket, "close_project")
        read(socket, "project", project=None, snapshot=None, history=[])

        temporary = analyze(socket, UPDATED_DOCUMENT)
        assert temporary["revision"] != saved["revision"]
        send(
            socket,
            "start",
            revision=temporary["revision"],
            requirement_ids=[temporary["items"][0]["id"]],
        )
        read(socket, "status", state="generating", operation="generation")
        read(socket, "generation", revision=temporary["revision"])

        restored = open_project(socket, project["id"])
        assert restored["snapshot"]["revision"] == saved["revision"]
        assert restored["snapshot"]["document"] == DOCUMENT


def test_project_commands_unavailable_without_database_configuration():
    with running_client() as client, connect(client) as socket:
        ready(socket, enabled=False)
        send(socket, "create_project", title=TITLE)
        read(socket, "error", code="project_unavailable")

        review = analyze(socket)
        revision = review["revision"]
        send(socket, "start", revision=revision, requirement_ids=[review["items"][0]["id"]])
        read(socket, "status", state="generating", operation="generation")
        read(socket, "generation", revision=revision)


def test_invalid_database_path_reports_error_and_keeps_temporary_mode(monkeypatch, tmp_path):
    invalid_path = tmp_path / "nonexistent" / "store.sqlite3"
    monkeypatch.setenv("NEXUS_DB_PATH", str(invalid_path))

    with running_client() as client, connect(client) as socket:
        ready(socket, enabled=False)
        error = read(socket, "error", code="project_unavailable")
        assert str(invalid_path) not in error["message"]
        review = analyze(socket)
        assert len(review["items"]) == 2
    assert not invalid_path.exists()
