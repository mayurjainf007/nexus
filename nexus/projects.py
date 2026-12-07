import json
import os
import sqlite3
import stat
from collections.abc import Iterator
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from pydantic import ValidationError

from nexus.generation import Generation
from nexus.patches import PatchPlan, build_patch, verify_patch_id

SCHEMA_VERSION = 3
HISTORY_LIMIT = 50
RUN_LIMIT = 20
RUN_EVENT_LIMIT = 50
_BUSY_TIMEOUT_SECONDS = 0.5
_ACTIVE_RUN_STATES = {"running", "paused"}
_RUN_REASONS = {
    "running": {None},
    "paused": {None},
    "completed": {None},
    "canceled": {"user_stopped", "source_changed", "connection_closed", "superseded"},
    "failed": {"generation_failed", "storage_failed"},
}

_SCHEMA_V1 = (
    """CREATE TABLE projects (
        id TEXT PRIMARY KEY NOT NULL,
        title TEXT NOT NULL,
        created_at TEXT NOT NULL
    )""",
    """CREATE TABLE analyses (
        sequence INTEGER PRIMARY KEY,
        project_id TEXT NOT NULL REFERENCES projects(id),
        revision TEXT NOT NULL,
        document TEXT NOT NULL,
        items TEXT NOT NULL,
        UNIQUE (project_id, revision)
    )""",
    """CREATE TABLE approvals (
        sequence INTEGER PRIMARY KEY,
        project_id TEXT NOT NULL,
        revision TEXT NOT NULL,
        id TEXT NOT NULL,
        approved_ids TEXT NOT NULL,
        UNIQUE (project_id, revision, id),
        FOREIGN KEY (project_id, revision) REFERENCES analyses(project_id, revision)
    )""",
    """CREATE TABLE previews (
        project_id TEXT NOT NULL,
        revision TEXT NOT NULL,
        approval_id TEXT NOT NULL,
        result TEXT NOT NULL,
        PRIMARY KEY (project_id, revision, approval_id),
        FOREIGN KEY (project_id, revision, approval_id)
            REFERENCES approvals(project_id, revision, id)
    )""",
    """CREATE TABLE events (
        sequence INTEGER PRIMARY KEY,
        project_id TEXT NOT NULL REFERENCES projects(id),
        kind TEXT NOT NULL,
        revision TEXT,
        approval_id TEXT,
        created_at TEXT NOT NULL
    )""",
    "CREATE INDEX analyses_head ON analyses(project_id, sequence DESC)",
    "CREATE INDEX approvals_head ON approvals(project_id, revision, sequence DESC)",
    "CREATE INDEX events_recent ON events(project_id, sequence DESC)",
)
_WORKSPACE_SCHEMA = (
    """CREATE TABLE workspace_revisions (
        sequence INTEGER PRIMARY KEY,
        project_id TEXT NOT NULL REFERENCES projects(id),
        revision TEXT NOT NULL,
        base_revision TEXT,
        analysis_revision TEXT NOT NULL,
        approval_id TEXT NOT NULL,
        plan_id TEXT NOT NULL,
        files TEXT NOT NULL,
        UNIQUE (project_id, revision),
        FOREIGN KEY (project_id, base_revision) REFERENCES workspace_revisions(project_id, revision),
        FOREIGN KEY (project_id, analysis_revision, approval_id)
            REFERENCES previews(project_id, revision, approval_id)
    )""",
    "CREATE INDEX workspace_head ON workspace_revisions(project_id, sequence DESC)",
    "ALTER TABLE events ADD COLUMN workspace_revision TEXT",
)
_RUN_SCHEMA = (
    """CREATE TABLE generation_runs (
        sequence INTEGER PRIMARY KEY,
        project_id TEXT NOT NULL,
        revision TEXT NOT NULL,
        approval_id TEXT NOT NULL,
        UNIQUE (project_id, revision, approval_id),
        FOREIGN KEY (project_id, revision, approval_id)
            REFERENCES approvals(project_id, revision, id)
    )""",
    """CREATE TABLE generation_run_events (
        sequence INTEGER PRIMARY KEY,
        run_sequence INTEGER NOT NULL REFERENCES generation_runs(sequence),
        state TEXT NOT NULL CHECK (state IN ('running', 'paused', 'completed', 'canceled', 'failed')),
        reason TEXT,
        created_at TEXT NOT NULL
    )""",
    "CREATE INDEX generation_runs_recent ON generation_runs(project_id, sequence DESC)",
    "CREATE INDEX generation_run_events_recent ON generation_run_events(run_sequence, sequence DESC)",
)


class ProjectStoreError(Exception):
    """A local project storage operation failed."""


class ProjectNotFound(ProjectStoreError):
    """The requested project does not exist."""


class ProjectConflict(ProjectStoreError):
    """A write failed a project state or uniqueness check."""


def _timestamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _verify_file(info: os.stat_result) -> None:
    if not stat.S_ISREG(info.st_mode):
        raise ProjectStoreError("Project storage requires a regular database file.")
    if os.name == "posix" and (info.st_uid != os.geteuid() or info.st_mode & 0o077):
        raise ProjectStoreError("The database file must be private and owned by the current user.")


class ProjectStore:
    """SQLite-backed storage for immutable project snapshots and events."""

    def __init__(self, path: str):
        self.path = Path(path).expanduser().absolute()
        try:
            flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
            with os.fdopen(os.open(self.path, flags, 0o600), "rb") as file:
                _verify_file(os.fstat(file.fileno()))
        except OSError as exc:
            raise ProjectStoreError("Could not open the local project database.") from exc

        # Opening an initialized store only needs a read transaction.
        with self._transaction() as database:
            version = self._version(database)
        if version != SCHEMA_VERSION:
            self._initialize()

    @contextmanager
    def _transaction(self, *, write: bool = False) -> Iterator[sqlite3.Connection]:
        try:
            _verify_file(self.path.stat(follow_symlinks=False))
            with closing(sqlite3.connect(
                f"{self.path.as_uri()}?mode=rw",
                uri=True,
                timeout=_BUSY_TIMEOUT_SECONDS,
                isolation_level=None,
            )) as database:
                database.row_factory = sqlite3.Row
                database.execute("PRAGMA foreign_keys = ON")
                database.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                yield database
                database.commit()
        except (OSError, sqlite3.Error, json.JSONDecodeError) as exc:
            raise ProjectStoreError("The local project database operation failed.") from exc

    @staticmethod
    def _version(database: sqlite3.Connection) -> int:
        version = database.execute("PRAGMA user_version").fetchone()[0]
        if version not in (0, 1, 2, SCHEMA_VERSION):
            raise ProjectStoreError("The local project database schema version is unsupported.")
        return version

    def _initialize(self) -> None:
        with self._transaction(write=True) as database:
            version = self._version(database)
            if version == SCHEMA_VERSION:
                return
            if version == 0:
                if database.execute("SELECT 1 FROM sqlite_schema LIMIT 1").fetchone():
                    raise ProjectStoreError("The database already contains an unknown schema.")
                for statement in _SCHEMA_V1:
                    database.execute(statement)
            else:
                tables = {
                    row["name"] for row in database.execute("SELECT name FROM sqlite_schema WHERE type = 'table'")
                }
                required_tables = {"projects", "analyses", "approvals", "previews", "events"}
                if version >= 2:
                    required_tables.add("workspace_revisions")
                if not required_tables <= tables:
                    raise ProjectStoreError("The database does not contain a Nexus project schema.")
            if version < 2:
                for statement in _WORKSPACE_SCHEMA:
                    database.execute(statement)
            for statement in _RUN_SCHEMA:
                database.execute(statement)
            database.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")

    @staticmethod
    def _project(database: sqlite3.Connection, project_id: str) -> dict:
        row = database.execute(
            "SELECT id, title, created_at FROM projects WHERE id = ?", (project_id,)
        ).fetchone()
        if row is None:
            raise ProjectNotFound("Project does not exist.")
        return dict(row)

    @staticmethod
    def _analysis(database: sqlite3.Connection, project_id: str) -> sqlite3.Row | None:
        return database.execute(
            """SELECT revision, document, items FROM analyses
               WHERE project_id = ?
               ORDER BY sequence DESC LIMIT 1""",
            (project_id,),
        ).fetchone()

    @staticmethod
    def _approval(
        database: sqlite3.Connection, project_id: str, revision: str
    ) -> sqlite3.Row | None:
        return database.execute(
            """SELECT id, approved_ids FROM approvals
               WHERE project_id = ? AND revision = ?
               ORDER BY sequence DESC LIMIT 1""",
            (project_id, revision),
        ).fetchone()

    @staticmethod
    def _preview(
        database: sqlite3.Connection, project_id: str, revision: str, approval_id: str
    ) -> sqlite3.Row | None:
        return database.execute(
            """SELECT result FROM previews
               WHERE project_id = ? AND revision = ? AND approval_id = ?""",
            (project_id, revision, approval_id),
        ).fetchone()

    @staticmethod
    def _workspace_head(database: sqlite3.Connection, project_id: str) -> str | None:
        row = database.execute(
            """SELECT revision FROM workspace_revisions
               WHERE project_id = ?
               ORDER BY sequence DESC LIMIT 1""",
            (project_id,),
        ).fetchone()
        return row["revision"] if row else None

    @staticmethod
    def _workspace_files(
        database: sqlite3.Connection, project_id: str, revision: str | None
    ) -> dict[str, str]:
        if revision is None:
            return {}
        row = database.execute(
            "SELECT files FROM workspace_revisions WHERE project_id = ? AND revision = ?",
            (project_id, revision),
        ).fetchone()
        return json.loads(row["files"])

    @staticmethod
    def _event(
        database: sqlite3.Connection,
        project_id: str,
        kind: str,
        revision: str | None = None,
        approval_id: str | None = None,
        *,
        created_at: str | None = None,
        workspace_revision: str | None = None,
    ) -> None:
        database.execute(
            """INSERT INTO events (project_id, kind, revision, approval_id, created_at, workspace_revision)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (project_id, kind, revision, approval_id, created_at or _timestamp(), workspace_revision),
        )

    @staticmethod
    def _history(database: sqlite3.Connection, project_id: str) -> list[dict]:
        rows = database.execute(
            """SELECT kind, revision, approval_id, created_at, workspace_revision FROM events
               WHERE project_id = ?
               ORDER BY sequence DESC LIMIT ?""",
            (project_id, HISTORY_LIMIT),
        )
        return [dict(row) for row in rows]

    @staticmethod
    def _run_head(
        database: sqlite3.Connection, project_id: str, revision: str, approval_id: str
    ) -> sqlite3.Row | None:
        return database.execute(
            """SELECT run.sequence, event.state
               FROM generation_runs AS run
               JOIN generation_run_events AS event ON event.run_sequence = run.sequence
               WHERE run.project_id = ? AND run.revision = ? AND run.approval_id = ?
               ORDER BY event.sequence DESC LIMIT 1""",
            (project_id, revision, approval_id),
        ).fetchone()

    @staticmethod
    def _run_event(
        database: sqlite3.Connection, sequence: int, state: str, reason: str | None = None
    ) -> None:
        database.execute(
            """INSERT INTO generation_run_events (run_sequence, state, reason, created_at)
               VALUES (?, ?, ?, ?)""",
            (sequence, state, reason, _timestamp()),
        )

    def _start_run(
        self, database: sqlite3.Connection, project_id: str, revision: str, approval_id: str
    ) -> None:
        insert = database.execute(
            "INSERT INTO generation_runs (project_id, revision, approval_id) VALUES (?, ?, ?)",
            (project_id, revision, approval_id),
        )
        self._run_event(database, insert.lastrowid, "running")

    def _supersede_run(self, database: sqlite3.Connection, project_id: str, revision: str) -> None:
        approval = self._approval(database, project_id, revision)
        if approval is not None:
            head = self._run_head(database, project_id, revision, approval["id"])
            if head is not None and head["state"] in _ACTIVE_RUN_STATES:
                self._run_event(database, head["sequence"], "canceled", "superseded")

    @staticmethod
    def _runs(database: sqlite3.Connection, project_id: str) -> list[dict]:
        rows = database.execute(
            """SELECT run.sequence, run.revision, run.approval_id, approval.approved_ids
               FROM generation_runs AS run
               JOIN approvals AS approval ON approval.project_id = run.project_id
                    AND approval.revision = run.revision AND approval.id = run.approval_id
               WHERE run.project_id = ?
               ORDER BY run.sequence DESC LIMIT ?""",
            (project_id, RUN_LIMIT),
        ).fetchall()
        runs = []
        for row in rows:
            recent_events = database.execute(
                """SELECT state, reason, created_at FROM generation_run_events
                   WHERE run_sequence = ?
                   ORDER BY sequence DESC LIMIT ?""",
                (row["sequence"], RUN_EVENT_LIMIT),
            ).fetchall()
            if not recent_events:
                raise ProjectStoreError("A saved generation run is missing its state.")
            head = recent_events[0]
            runs.append({
                "id": row["approval_id"],
                "revision": row["revision"],
                "approved_ids": json.loads(row["approved_ids"]),
                "state": head["state"],
                "reason": head["reason"],
                "updated_at": head["created_at"],
                "events": [dict(event) for event in recent_events],
            })
        return runs

    def list_runs(self, project_id: str) -> list[dict]:
        with self._transaction() as database:
            self._project(database, project_id)
            return self._runs(database, project_id)

    def record_run_state(
        self,
        project_id: str,
        revision: str,
        approval_id: str,
        state: str,
        reason: str | None = None,
    ) -> None:
        if state not in _RUN_REASONS or reason not in _RUN_REASONS[state]:
            raise ProjectConflict("The generation run state or reason is invalid.")
        with self._transaction(write=True) as database:
            self._project(database, project_id)
            head = self._run_head(database, project_id, revision, approval_id)
            if head is None:
                raise ProjectConflict("The generation run does not exist in this project.")
            current = head["state"]
            if current == state or (
                current not in _ACTIVE_RUN_STATES and state in {"canceled", "failed"}
            ):
                return
            if current not in _ACTIVE_RUN_STATES:
                raise ProjectConflict("The generation run already finished.")
            if state == "completed":
                raise ProjectConflict("A generation run completes when its preview is saved.")
            self._require_current_approval(database, project_id, revision, approval_id)
            self._run_event(database, head["sequence"], state, reason)

    def list_projects(self) -> list[dict]:
        with self._transaction() as database:
            rows = database.execute(
                "SELECT id, title, created_at FROM projects ORDER BY created_at DESC, rowid DESC"
            )
            return [dict(row) for row in rows]

    def create_project(self, title: str) -> str:
        project_id = uuid4().hex
        created_at = _timestamp()
        with self._transaction(write=True) as database:
            database.execute(
                "INSERT INTO projects (id, title, created_at) VALUES (?, ?, ?)",
                (project_id, title, created_at),
            )
            self._event(database, project_id, "project_created", created_at=created_at)
        return project_id

    def open_project(self, project_id: str) -> dict:
        with self._transaction() as database:
            project = self._project(database, project_id)
            analysis = self._analysis(database, project_id)
            snapshot = None
            if analysis is not None:
                revision = analysis["revision"]
                approval = self._approval(database, project_id, revision)
                preview = self._preview(database, project_id, revision, approval["id"]) if approval else None
                snapshot = {
                    "revision": revision,
                    "document": analysis["document"],
                    "items": json.loads(analysis["items"]),
                    "approved_ids": json.loads(approval["approved_ids"]) if approval else [],
                    "approval_id": approval["id"] if approval else None,
                    "result": json.loads(preview["result"]) if preview else None,
                }
            return {
                "project": project,
                "snapshot": snapshot,
                "workspace_revision": self._workspace_head(database, project_id),
                "history": self._history(database, project_id),
                "runs": self._runs(database, project_id),
            }

    def save_analysis(
        self,
        project_id: str,
        expected_revision: str | None,
        revision: str,
        document: str,
        items: list[dict],
    ) -> list[dict]:
        encoded_items = json.dumps(items, allow_nan=False)
        with self._transaction(write=True) as database:
            self._project(database, project_id)
            previous = self._analysis(database, project_id)
            if (previous["revision"] if previous else None) != expected_revision:
                raise ProjectConflict("The project analysis changed. Reopen the project.")
            if database.execute(
                "SELECT 1 FROM analyses WHERE project_id = ? AND revision = ?",
                (project_id, revision),
            ).fetchone():
                raise ProjectConflict("This analysis revision already exists.")
            if previous is not None:
                self._supersede_run(database, project_id, previous["revision"])
            database.execute(
                """INSERT INTO analyses (project_id, revision, document, items)
                   VALUES (?, ?, ?, ?)""",
                (project_id, revision, document, encoded_items),
            )
            self._event(database, project_id, "analysis_saved", revision)
            return self._history(database, project_id)

    def record_approval(
        self, project_id: str, revision: str, ids: list[str]
    ) -> tuple[str, list[dict]]:
        approval_id = uuid4().hex
        with self._transaction(write=True) as database:
            analysis = self._require_current_analysis(database, project_id, revision)
            approved = set(ids)
            candidates = {item["id"] for item in json.loads(analysis["items"])}
            if not approved or len(approved) != len(ids) or not approved <= candidates:
                raise ProjectConflict("Select distinct requirements from this analysis.")
            self._supersede_run(database, project_id, revision)
            database.execute(
                """INSERT INTO approvals (project_id, revision, id, approved_ids)
                   VALUES (?, ?, ?, ?)""",
                (project_id, revision, approval_id, json.dumps(ids)),
            )
            self._event(database, project_id, "approval_recorded", revision, approval_id)
            self._start_run(database, project_id, revision, approval_id)
            return approval_id, self._history(database, project_id)

    def record_preview(
        self, project_id: str, revision: str, approval_id: str, result: dict
    ) -> list[dict]:
        encoded_result = json.dumps(result, allow_nan=False)
        with self._transaction(write=True) as database:
            self._require_current_approval(database, project_id, revision, approval_id)
            if self._preview(database, project_id, revision, approval_id) is not None:
                raise ProjectConflict("This approval already has a preview.")
            head = self._run_head(database, project_id, revision, approval_id)
            if head is not None and head["state"] != "running":
                if head["state"] == "paused":
                    raise ProjectConflict("Resume the generation run before saving its preview.")
                raise ProjectConflict("The generation run already finished.")
            database.execute(
                """INSERT INTO previews (project_id, revision, approval_id, result)
                   VALUES (?, ?, ?, ?)""",
                (project_id, revision, approval_id, encoded_result),
            )
            self._event(database, project_id, "preview_recorded", revision, approval_id)
            if head is not None:
                self._run_event(database, head["sequence"], "completed")
            return self._history(database, project_id)

    def _require_current_analysis(
        self, database: sqlite3.Connection, project_id: str, revision: str
    ) -> sqlite3.Row:
        self._project(database, project_id)
        analysis = self._analysis(database, project_id)
        if analysis is None or analysis["revision"] != revision:
            raise ProjectConflict("The project analysis changed. Reopen the project.")
        return analysis

    def _require_current_approval(
        self, database: sqlite3.Connection, project_id: str, revision: str, approval_id: str
    ) -> None:
        self._require_current_analysis(database, project_id, revision)
        approval = self._approval(database, project_id, revision)
        if approval is None or approval["id"] != approval_id:
            raise ProjectConflict("The project approval changed. Reopen the project.")

    def _reviewed_generation(
        self, database: sqlite3.Connection, project_id: str, revision: str, approval_id: str
    ) -> Generation:
        self._require_current_approval(database, project_id, revision, approval_id)
        preview = self._preview(database, project_id, revision, approval_id)
        if preview is None:
            raise ProjectConflict("Generate a project preview before reviewing a patch.")
        try:
            return Generation.model_validate_json(preview["result"])
        except ValidationError as exc:
            raise ProjectStoreError("The saved project preview could not be read.") from exc

    def prepare_patch(
        self, project_id: str, analysis_revision: str, approval_id: str
    ) -> PatchPlan:
        with self._transaction() as database:
            generation = self._reviewed_generation(database, project_id, analysis_revision, approval_id)
            base_revision = self._workspace_head(database, project_id)
            files = self._workspace_files(database, project_id, base_revision)
        return build_patch(base_revision, files, generation)

    def apply_patch(
        self,
        project_id: str,
        analysis_revision: str,
        approval_id: str,
        base_revision: str | None,
        plan_id: str,
    ) -> tuple[str, list[dict]]:
        with self._transaction(write=True) as database:
            generation = self._reviewed_generation(database, project_id, analysis_revision, approval_id)
            if self._workspace_head(database, project_id) != base_revision:
                raise ProjectConflict("The managed workspace changed. Review a new patch.")
            files = self._workspace_files(database, project_id, base_revision)
            updated = verify_patch_id(plan_id, base_revision, files, generation)
            workspace_revision = uuid4().hex
            database.execute(
                """INSERT INTO workspace_revisions (
                       project_id, revision, base_revision, analysis_revision, approval_id, plan_id, files
                   ) VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (project_id, workspace_revision, base_revision, analysis_revision, approval_id, plan_id,
                 json.dumps(updated, allow_nan=False)),
            )
            self._event(
                database, project_id, "patch_applied", analysis_revision, approval_id,
                workspace_revision=workspace_revision,
            )
            return workspace_revision, self._history(database, project_id)
