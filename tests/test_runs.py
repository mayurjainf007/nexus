import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Barrier

import pytest

from nexus.projects import (
    RUN_EVENT_LIMIT,
    RUN_LIMIT,
    _SCHEMA_V1,
    _WORKSPACE_SCHEMA,
    ProjectConflict,
    ProjectStore,
    ProjectStoreError,
)

ITEMS = [{"id": "REQ-a"}]
PREVIEW = {"files": [{"path": "audit.py", "content": "# reviewable text"}]}


@pytest.fixture
def project_store(tmp_path):
    store = ProjectStore(str(tmp_path / "nexus.sqlite3"))
    project = store.create_project("Audit")
    store.save_analysis(project, None, "r1", "Record audit events", ITEMS)
    return store, project


def test_run_timeline_records_actual_transitions_and_survives_reopening(project_store, monkeypatch):
    store, project = project_store
    timestamp = "2026-12-07T12:00:00.000+00:00"
    monkeypatch.setattr("nexus.projects._timestamp", lambda: timestamp)
    approval, _ = store.record_approval(project, "r1", ["REQ-a"])

    restarted = ProjectStore(str(store.path))
    assert restarted.list_runs(project)[0]["state"] == "running"
    restarted.record_run_state(project, "r1", approval, "paused")
    restarted.record_run_state(project, "r1", approval, "paused")
    with pytest.raises(ProjectConflict, match="Resume the generation run"):
        restarted.record_preview(project, "r1", approval, PREVIEW)
    restarted.record_run_state(project, "r1", approval, "running")
    restarted.record_run_state(project, "r1", approval, "running")
    with pytest.raises(ProjectConflict, match="when its preview is saved"):
        restarted.record_run_state(project, "r1", approval, "completed")
    restarted.record_preview(project, "r1", approval, PREVIEW)

    run, = store.list_runs(project)
    assert run == {
        "id": approval,
        "revision": "r1",
        "approved_ids": ["REQ-a"],
        "state": "completed",
        "reason": None,
        "updated_at": timestamp,
        "events": [
            {"state": state, "reason": None, "created_at": timestamp}
            for state in ("completed", "running", "paused", "running")
        ],
    }
    opened = store.open_project(project)
    assert opened["runs"] == [run]
    assert opened["snapshot"]["result"] == PREVIEW
    restarted.record_run_state(project, "r1", approval, "canceled", "connection_closed")
    restarted.record_run_state(project, "r1", approval, "failed", "generation_failed")
    with pytest.raises(ProjectConflict, match="already finished"):
        restarted.record_run_state(project, "r1", approval, "running")
    assert store.list_runs(project) == [run]


@pytest.mark.parametrize(
    "state,reason",
    [("canceled", "user_stopped"), ("canceled", "source_changed"), ("failed", "generation_failed"),
     ("failed", "storage_failed")],
)
def test_terminal_run_does_not_accept_a_preview(project_store, state, reason):
    store, project = project_store
    approval, _ = store.record_approval(project, "r1", ["REQ-a"])
    store.record_run_state(project, "r1", approval, "paused")
    store.record_run_state(project, "r1", approval, state, reason)
    store.record_run_state(project, "r1", approval, "canceled", "connection_closed")
    before = store.open_project(project)

    with pytest.raises(ProjectConflict, match="already finished"):
        store.record_preview(project, "r1", approval, PREVIEW)
    run, = before["runs"]
    assert run["state"] == state and run["reason"] == reason
    assert [event["state"] for event in run["events"]] == [state, "paused", "running"]
    assert before["snapshot"]["result"] is None
    assert store.open_project(project) == before


def test_accepted_approval_and_analysis_supersede_the_previous_run(project_store):
    store, project = project_store
    first, _ = store.record_approval(project, "r1", ["REQ-a"])
    store.record_run_state(project, "r1", first, "paused")
    with pytest.raises(ProjectConflict, match="distinct requirements"):
        store.record_approval(project, "r1", ["REQ-does-not-exist"])
    assert store.list_runs(project)[0]["state"] == "paused"

    second, _ = ProjectStore(str(store.path)).record_approval(project, "r1", ["REQ-a"])
    current, stale = store.list_runs(project)
    assert (current["id"], current["state"]) == (second, "running")
    assert (stale["id"], stale["state"], stale["reason"]) == (first, "canceled", "superseded")
    with pytest.raises(ProjectConflict, match="approval changed"):
        store.record_preview(project, "r1", first, PREVIEW)
    store.record_run_state(project, "r1", first, "failed", "generation_failed")
    assert store.list_runs(project)[1] == stale

    store.save_analysis(project, "r1", "r2", "Store audit events", ITEMS)
    current, stale = store.list_runs(project)
    assert (current["id"], current["state"], current["reason"]) == (second, "canceled", "superseded")
    assert stale["id"] == first
    assert store.open_project(project)["snapshot"]["revision"] == "r2"


def test_run_events_are_scoped_to_project_revision_and_approval(project_store):
    store, project = project_store
    approval, _ = store.record_approval(project, "r1", ["REQ-a"])
    other = store.create_project("Other")
    store.save_analysis(other, None, "r1", "Record audit events", ITEMS)
    with pytest.raises(ProjectConflict, match="does not exist"):
        store.record_run_state(other, "r1", approval, "paused")
    with pytest.raises(ProjectConflict, match="does not exist"):
        store.record_run_state(project, "r2", approval, "paused")
    with pytest.raises(ProjectConflict, match="state or reason"):
        store.record_run_state(project, "r1", approval, "running", "user_stopped")
    assert store.list_runs(other) == []
    assert store.list_runs(project)[0]["state"] == "running"


def test_run_event_failure_rolls_back_approval_and_preview(project_store, monkeypatch):
    store, project = project_store
    approval, _ = store.record_approval(project, "r1", ["REQ-a"])
    before = store.open_project(project)
    original = store._run_event

    def fail_for(state_to_fail):
        def write_event(database, sequence, state, reason=None):
            if state == state_to_fail:
                raise sqlite3.OperationalError("run event write failed")
            return original(database, sequence, state, reason)

        return write_event

    monkeypatch.setattr(store, "_run_event", fail_for("running"))
    with pytest.raises(ProjectStoreError, match="database operation failed"):
        store.record_approval(project, "r1", ["REQ-a"])
    assert store.open_project(project) == before

    monkeypatch.setattr(store, "_run_event", fail_for("completed"))
    with pytest.raises(ProjectStoreError, match="database operation failed"):
        store.record_preview(project, "r1", approval, PREVIEW)
    assert store.open_project(project) == before


def test_preview_and_cancellation_race_preserves_consistent_terminal_state(project_store):
    store, project = project_store
    approval, _ = store.record_approval(project, "r1", ["REQ-a"])
    other = ProjectStore(str(store.path))
    ready = Barrier(2, timeout=5)

    def save():
        ready.wait()
        try:
            store.record_preview(project, "r1", approval, PREVIEW)
            return True
        except ProjectConflict:
            return False

    def cancel():
        ready.wait()
        other.record_run_state(project, "r1", approval, "canceled", "user_stopped")

    with ThreadPoolExecutor(max_workers=2) as workers:
        saved = workers.submit(save)
        canceled = workers.submit(cancel)
        completed = saved.result()
        canceled.result()
    state = store.open_project(project)
    assert state["snapshot"]["result"] == (PREVIEW if completed else None)
    run, = state["runs"]
    assert run["state"] == ("completed" if completed else "canceled")
    assert len(run["events"]) == 2


def test_runs_and_events_have_bounded_views_without_pruning(project_store):
    store, project = project_store
    approvals = [store.record_approval(project, "r1", ["REQ-a"])[0] for _ in range(RUN_LIMIT + 1)]
    for index in range(RUN_EVENT_LIMIT + 1):
        state = "paused" if index % 2 == 0 else "running"
        store.record_run_state(project, "r1", approvals[-1], state)

    runs = store.list_runs(project)
    assert [run["id"] for run in runs] == list(reversed(approvals[1:]))
    assert len(runs[0]["events"]) == RUN_EVENT_LIMIT
    assert runs[0]["events"][0]["state"] == runs[0]["state"]
    with closing(sqlite3.connect(store.path)) as database:
        assert database.execute("SELECT count(*) FROM generation_runs").fetchone()[0] == RUN_LIMIT + 1
        assert database.execute(
            """SELECT count(*) FROM generation_run_events AS event
               JOIN generation_runs AS run ON event.run_sequence = run.sequence
               WHERE run.approval_id = ?""",
            (approvals[-1],),
        ).fetchone()[0] == RUN_EVENT_LIMIT + 2


@pytest.mark.parametrize("version", [1, 2])
def test_schema_upgrade_preserves_legacy_approvals_without_inventing_runs(tmp_path, version):
    path = tmp_path / "legacy.sqlite3"
    path.touch(mode=0o600)
    project, revision, approval = "legacy-project", "legacy-analysis", "legacy-approval"
    created = "2026-12-07T12:00:00.000+00:00"
    with closing(sqlite3.connect(path)) as database, database:
        for statement in _SCHEMA_V1:
            database.execute(statement)
        if version == 2:
            for statement in _WORKSPACE_SCHEMA:
                database.execute(statement)
        database.execute(f"PRAGMA user_version = {version}")
        database.execute("INSERT INTO projects VALUES (?, ?, ?)", (project, "Audit", created))
        database.execute(
            "INSERT INTO analyses (project_id, revision, document, items) VALUES (?, ?, ?, ?)",
            (project, revision, "Record audit events", json.dumps(ITEMS)),
        )
        database.execute(
            "INSERT INTO approvals (project_id, revision, id, approved_ids) VALUES (?, ?, ?, ?)",
            (project, revision, approval, '["REQ-a"]'),
        )

    store = ProjectStore(str(path))
    restored = store.open_project(project)
    assert restored["runs"] == []
    assert restored["snapshot"]["approval_id"] == approval
    store.record_preview(project, revision, approval, PREVIEW)
    assert store.open_project(project)["snapshot"]["result"] == PREVIEW
    assert store.list_runs(project) == []
    next_approval, _ = store.record_approval(project, revision, ["REQ-a"])
    run, = store.list_runs(project)
    assert (run["id"], run["state"]) == (next_approval, "running")
    with closing(sqlite3.connect(path)) as database:
        assert database.execute("PRAGMA user_version").fetchone() == (3,)
        assert database.execute("PRAGMA foreign_key_check").fetchall() == []
