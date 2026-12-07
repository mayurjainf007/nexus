"""Acceptance tests for durable generation runs and source-edit cancellation."""

import asyncio
from queue import Queue
from threading import Event

import pytest

import nexus.app as nexus_app
from nexus.core import analyze_requirements
from nexus.generation import generate_project
from test_project_workbench import (
    UPDATED_DOCUMENT,
    analyze,
    connect,
    create_project,
    open_project,
    read,
    ready,
    running_client,
    send,
    start,
)


@pytest.fixture(autouse=True)
def offline(monkeypatch, tmp_path):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("NEXUS_DB_PATH", str(tmp_path / "projects.sqlite3"))


def list_runs(socket, project_id):
    send(socket, "list_runs")
    return read(socket, "runs", project_id=project_id)["items"]


def assert_run(run, approval, ids, events):
    state, reason = events[0]
    assert run["id"] == approval["approval_id"]
    assert run["revision"] == approval["revision"]
    assert run["approved_ids"] == ids
    assert run["state"] == state
    assert run["reason"] == reason
    assert run["updated_at"]
    assert [(event["state"], event["reason"]) for event in run["events"]] == events
    assert all(event["created_at"] for event in run["events"])


def test_pause_resume_and_preview_commit_follow_visible_run_order(monkeypatch):
    waiting = Queue()
    returned = Event()

    async def delayed_preview(requirements, **kwargs):
        release = asyncio.Event()
        waiting.put(release)
        await release.wait()
        preview = await generate_project(requirements, **kwargs)
        returned.set()
        return preview

    monkeypatch.setattr(nexus_app, "generate_project", delayed_preview)
    running = ("running", None)
    paused = ("paused", None)
    completed = ("completed", None)

    with running_client() as client, connect(client) as producer, connect(client) as observer:
        ready(producer)
        ready(observer)
        project = create_project(producer)
        project_id = project["id"]
        assert list_runs(producer, project_id) == []

        review = analyze(producer)
        revision = review["revision"]
        ids = [review["items"][1]["id"]]
        approval = start(producer, revision, ids)
        release = waiting.get(timeout=3)

        run, = list_runs(producer, project_id)
        assert_run(run, approval, ids, [running])

        send(producer, "pause")
        read(producer, "status", state="paused", operation="generation")
        run, = list_runs(producer, project_id)
        assert_run(run, approval, ids, [paused, running])

        client.portal.call(release.set)
        assert returned.wait(3)
        assert list_runs(producer, project_id) == [run]
        pending = open_project(observer, project_id)
        assert pending["snapshot"]["result"] is None
        assert pending["runs"] == [run]

        send(producer, "resume")
        read(producer, "status", state="resumed", operation="generation")
        preview = read(producer, "generation", revision=revision)["result"]
        durable = open_project(observer, project_id)
        assert durable["snapshot"]["result"] == preview
        run, = durable["runs"]
        assert_run(run, approval, ids, [completed, running, paused, running])
        assert list_runs(producer, project_id) == [run]


@pytest.mark.parametrize(
    ("action", "reason"),
    [
        ("stop", "user_stopped"),
        ("invalidate", "source_changed"),
        (None, "connection_closed"),
    ],
)
def test_cancelled_run_reopens_with_exact_reason_and_no_partial_preview(monkeypatch, action, reason):
    started = Event()
    cancelled = Event()

    async def blocked_preview(requirements, **kwargs):
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    monkeypatch.setattr(nexus_app, "generate_project", blocked_preview)

    with running_client() as client, connect(client) as socket:
        ready(socket)
        project = create_project(socket)
        review = analyze(socket)
        revision = review["revision"]
        ids = [review["items"][0]["id"]]
        approval = start(socket, revision, ids)
        assert started.wait(3)
        send(socket, "pause")
        read(socket, "status", state="paused", operation="generation")
        if action is not None:
            send(socket, action)
            read(socket, "status", state="stopped", operation="generation")
            assert cancelled.wait(3)

    assert cancelled.wait(3)
    with running_client() as client, connect(client) as reopened:
        ready(reopened)
        saved = open_project(reopened, project["id"])
        assert saved["snapshot"]["approval_id"] == approval["approval_id"]
        assert saved["snapshot"]["approved_ids"] == ids
        assert saved["snapshot"]["result"] is None
        run, = saved["runs"]
        assert_run(run, approval, ids, [("canceled", reason), ("paused", None), ("running", None)])
        assert list_runs(reopened, project["id"]) == [run]


@pytest.mark.parametrize("superseding_write", ["approval", "analysis"])
def test_superseded_worker_cannot_publish_even_after_provider_returns(monkeypatch, superseding_write):
    waiting = Queue()
    late_id = None

    async def delayed_preview(requirements, **kwargs):
        if [requirement.id for requirement in requirements] == [late_id]:
            release = asyncio.Event()
            waiting.put(release)
            await release.wait()
        return await generate_project(requirements, **kwargs)

    monkeypatch.setattr(nexus_app, "generate_project", delayed_preview)

    with running_client() as client, connect(client) as first, connect(client) as second:
        ready(first)
        ready(second)
        project = create_project(first)
        project_id = project["id"]
        review = analyze(first)
        revision = review["revision"]
        late_id, other_id = [item["id"] for item in review["items"]]
        old_approval = start(first, revision, [late_id])
        release = waiting.get(timeout=3)
        open_project(second, project_id)

        if superseding_write == "approval":
            new_approval = start(second, revision, [other_id])
            expected = read(second, "generation", revision=revision)["result"]
            winner_revision = revision
        else:
            winner_revision = analyze(second, UPDATED_DOCUMENT)["revision"]
            expected = None

        runs = list_runs(second, project_id)
        assert_run(runs[-1], old_approval, [late_id], [("canceled", "superseded"), ("running", None)])
        if superseding_write == "approval":
            assert len(runs) == 2
            assert_run(runs[0], new_approval, [other_id], [("completed", None), ("running", None)])
        else:
            assert len(runs) == 1

        client.portal.call(release.set)
        read(first, "error", code="project_conflict", operation="generation")
        reopened = open_project(first, project_id)
        assert reopened["snapshot"]["revision"] == winner_revision
        assert reopened["snapshot"]["result"] == expected
        assert reopened["runs"] == runs


def test_failed_run_redacts_provider_details_and_allows_new_run(monkeypatch, caplog):
    sensitive_detail = "provider diagnostic contained private test input"
    fail_next = True

    async def fail_once(requirements, **kwargs):
        nonlocal fail_next
        if fail_next:
            fail_next = False
            raise RuntimeError(sensitive_detail)
        return await generate_project(requirements, **kwargs)

    monkeypatch.setattr(nexus_app, "generate_project", fail_once)

    with running_client() as client, connect(client) as socket:
        ready(socket)
        project = create_project(socket)
        project_id = project["id"]
        review = analyze(socket)
        revision = review["revision"]
        ids = [review["items"][0]["id"]]
        rejected = start(socket, revision, ids)
        error = read(socket, "error", code="operation_failed", operation="generation")
        assert sensitive_detail not in error["message"]
        assert sensitive_detail not in caplog.text
        saved = open_project(socket, project_id)
        assert saved["snapshot"]["result"] is None
        failed, = saved["runs"]
        assert_run(failed, rejected, ids, [("failed", "generation_failed"), ("running", None)])
        assert sensitive_detail not in str(saved)

        completed = start(socket, revision, ids)
        read(socket, "generation", revision=revision)
        active, previous = list_runs(socket, project_id)
        assert_run(active, completed, ids, [("completed", None), ("running", None)])
        assert previous == failed


def test_source_invalidation_during_analysis_preserves_saved_revision_and_runs(monkeypatch):
    started = Event()
    cancelled = Event()

    async def delayed_analysis(document, **kwargs):
        if document == UPDATED_DOCUMENT:
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()
        return await analyze_requirements(document, **kwargs)

    monkeypatch.setattr(nexus_app, "analyze_requirements", delayed_analysis)
    with running_client() as client, connect(client) as socket:
        ready(socket)
        project = create_project(socket)
        project_id = project["id"]
        review = analyze(socket)
        revision = review["revision"]
        start(socket, revision, [review["items"][0]["id"]])
        read(socket, "generation", revision=revision)
        original = open_project(socket, project_id)

        send(socket, "analyze", document=UPDATED_DOCUMENT)
        read(socket, "status", state="analyzing", operation="analysis")
        assert started.wait(3)
        assert list_runs(socket, project_id) == original["runs"]
        send(socket, "invalidate")
        read(socket, "status", state="stopped", operation="analysis")
        assert cancelled.wait(3)
        assert open_project(socket, project_id) == original


def test_temporary_generation_invalidates_and_can_be_retried(monkeypatch):
    monkeypatch.delenv("NEXUS_DB_PATH")
    started = Event()
    cancelled = Event()

    async def pause_once(requirements, **kwargs):
        if not started.is_set():
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()
        return await generate_project(requirements, **kwargs)

    monkeypatch.setattr(nexus_app, "generate_project", pause_once)

    with running_client() as client, connect(client) as socket:
        ready(socket, enabled=False)
        send(socket, "invalidate")
        review = analyze(socket)
        revision = review["revision"]
        command = {"revision": revision, "requirement_ids": [review["items"][0]["id"]]}
        send(socket, "start", **command)
        read(socket, "status", state="generating", operation="generation")
        assert started.wait(3)
        send(socket, "invalidate")
        read(socket, "status", state="stopped", operation="generation")
        assert cancelled.wait(3)
        send(socket, "start", **command)
        read(socket, "status", state="generating", operation="generation")
        read(socket, "generation", revision=revision)
