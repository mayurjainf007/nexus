import asyncio
import base64
import hashlib
import logging
import os
import re
from contextlib import nullcontext
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse
from openai import AsyncOpenAI
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

from nexus.core import MAX_DOCUMENT_CHARS, MAX_REQUIREMENTS, Requirement, analyze_requirements
from nexus.generation import generate_project
from nexus.patches import PatchConflict, PatchError
from nexus.projects import ProjectConflict, ProjectNotFound, ProjectStore, ProjectStoreError

app = FastAPI(title="Nexus IDE")
logger = logging.getLogger(__name__)
LOCAL_HOST = re.compile(r"(?:localhost|127\.0\.0\.1|\[::1\])(?::[0-9]{1,5})?")
MAX_MESSAGE_CHARS = MAX_DOCUMENT_CHARS * 12 + 1024
Operation = Literal["analysis", "generation"]


def content_policy(html: str, socket_origin: str) -> str:
    inline_hashes = {}
    for tag in ("script", "style"):
        content = re.search(rf"<{tag}>(.*?)</{tag}>", html, re.DOTALL)
        if content is None:
            raise RuntimeError(f"Missing inline {tag} in the workspace")
        digest = hashlib.sha256(content.group(1).encode()).digest()
        inline_hashes[tag] = f"'sha256-{base64.b64encode(digest).decode()}'"
    return (
        f"default-src 'none'; script-src {inline_hashes['script']}; "
        f"style-src {inline_hashes['style']}; connect-src {socket_origin}; "
        "base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    )


@app.get("/")
def index(request: Request):
    host = request.headers.get("host", "").lower()
    if not LOCAL_HOST.fullmatch(host):
        return HTMLResponse("Nexus is available on the loopback interface.", status_code=403)
    html = Path(__file__).with_name("index.html").read_text(encoding="utf-8")
    scheme = "wss" if request.url.scheme == "https" else "ws"
    return HTMLResponse(
        html,
        headers={
            "Content-Security-Policy": content_policy(html, f"{scheme}://{host}"),
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


class Command(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Analyze(Command):
    action: Literal["analyze"]
    document: Annotated[str, Field(min_length=1, max_length=MAX_DOCUMENT_CHARS)]


class Start(Command):
    action: Literal["start"]
    revision: Annotated[str, Field(min_length=1, max_length=64)]
    requirement_ids: Annotated[
        list[Annotated[str, Field(min_length=1, max_length=80)]],
        Field(max_length=MAX_REQUIREMENTS),
    ]


class Control(Command):
    action: Literal["pause", "resume", "stop", "invalidate"]


class ProjectCommand(Command):
    action: Literal["list_projects", "close_project", "list_runs"]


class CreateProject(Command):
    action: Literal["create_project"]
    title: Annotated[str, Field(min_length=1, max_length=80)]


class OpenProject(Command):
    action: Literal["open_project"]
    project_id: Annotated[str, Field(pattern=r"^[a-f0-9]{32}$")]


class PatchCommand(Command):
    revision: Annotated[str, Field(pattern=r"^[a-f0-9]{32}$")]
    approval_id: Annotated[str, Field(pattern=r"^[a-f0-9]{32}$")]


class ReviewPatch(PatchCommand):
    action: Literal["review_patch"]


class ApplyPatch(PatchCommand):
    action: Literal["apply_patch"]
    base_revision: Annotated[str, Field(pattern=r"^[a-f0-9]{32}$")] | None
    plan_id: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]


COMMAND = TypeAdapter(Annotated[
    Analyze | Start | Control | ProjectCommand | CreateProject | OpenProject | ReviewPatch | ApplyPatch,
    Field(discriminator="action"),
])


@dataclass(frozen=True)
class Analysis:
    revision: str
    requirements: tuple[Requirement, ...]


@dataclass(frozen=True)
class ActiveRun:
    revision: str
    approval_id: str


class Workspace:
    def __init__(
        self, socket: WebSocket, client: AsyncOpenAI | None, model: str,
        store: ProjectStore | None = None,
    ):
        self.socket = socket
        self.client = client
        self.model = model
        self.store = store
        self.project_id: str | None = None
        self.project_revision: str | None = None
        self.reviewed_patch: ApplyPatch | None = None
        self.analysis: Analysis | None = None
        self.active_run: ActiveRun | None = None
        self.operation: Operation | None = None
        self.task: asyncio.Task | None = None
        self.lock = asyncio.Lock()
        self.delivery = asyncio.Event()
        self.delivery.set()

    async def send(self, event_type: str, **data):
        await self.socket.send_json({"type": event_type, **data})

    async def status(self, state: str, operation: Operation, message: str):
        await self.send("status", state=state, operation=operation, message=message)

    async def error(self, code: str, message: str, **data):
        await self.send("error", code=code, message=message, **data)

    async def project_error(self, exc: ProjectStoreError, **data):
        if isinstance(exc, ProjectConflict):
            await self.error("project_conflict", "The project changed. Reopen it before retrying.", **data)
        elif isinstance(exc, ProjectNotFound):
            await self.error("project_not_found", "This project is no longer available.", **data)
        else:
            # Store exceptions have fixed messages. Their chained OS/SQL errors may expose local data.
            logger.warning("Nexus project storage failed (%s)", exc)
            await self.error("project_unavailable", "Project storage is unavailable. Check the server log.", **data)

    async def receive(self, storage_error: ProjectStoreError | None = None):
        await self.send(
            "ready",
            mode="provider" if self.client else "demo",
            document_limit=MAX_DOCUMENT_CHARS,
            projects_enabled=self.store is not None,
        )
        if storage_error is not None:
            await self.project_error(storage_error)
        try:
            while True:
                message = await self.socket.receive()
                if message["type"] == "websocket.disconnect":
                    return
                async with self.lock:
                    await self.dispatch(message.get("text"))
        finally:
            if self.task is not None:
                self.task.cancel()
                await asyncio.gather(self.task, return_exceptions=True)
            failure = self.finish_run("canceled", "connection_closed")
            if failure is not None:
                logger.warning("Nexus could not finish a disconnected run (%s)", failure)

    async def dispatch(self, text: str | None):
        try:
            if text is None or len(text) > MAX_MESSAGE_CHARS:
                raise ValueError("Expected bounded text")
            command = COMMAND.validate_json(text)
        except (ValidationError, ValueError):
            await self.error("invalid_message", f"Send a valid command with up to {MAX_DOCUMENT_CHARS:,} document characters.")
            return

        if isinstance(command, Control):
            await self.control(command.action)
            return
        if isinstance(command, ProjectCommand) and command.action == "list_runs":
            await self.list_runs()
            return
        if self.operation is not None:
            await self.error("busy", "Finish or stop the active operation first.")
            return
        if isinstance(command, (ProjectCommand, CreateProject, OpenProject)):
            await self.select_project(command)
            return
        if isinstance(command, PatchCommand):
            await self.patch(command)
            return
        if isinstance(command, Analyze):
            if not command.document.strip():
                await self.error("invalid_message", "Enter requirements to analyze.")
                return
            self.analysis = None
            self.reviewed_patch = None
            self.operation = "analysis"
            self.delivery.set()
            await self.status("analyzing", "analysis", "Analyzing requirements.")
            self.task = asyncio.create_task(self.work("analysis", command.document))
            return

        snapshot = self.analysis
        if snapshot is None or snapshot.revision != command.revision:
            await self.error("stale_revision", "Analyze the current document before approving requirements.")
            return
        approved_ids = set(command.requirement_ids)
        known_ids = {requirement.id for requirement in snapshot.requirements}
        if not approved_ids or len(approved_ids) != len(command.requirement_ids) or not approved_ids <= known_ids:
            await self.error("invalid_approval", "Select distinct requirements from the current analysis.")
            return
        approved = [requirement for requirement in snapshot.requirements if requirement.id in approved_ids]
        approval_id = None
        if self.project_id is not None:
            try:
                approval_id, history = self.store.record_approval(
                    self.project_id, snapshot.revision, [item.id for item in approved],
                )
            except ProjectStoreError as exc:
                await self.project_error(exc)
                return
            self.active_run = ActiveRun(snapshot.revision, approval_id)
        self.reviewed_patch = None
        self.operation = "generation"
        self.delivery.set()
        await self.status("generating", "generation", "Generating a project preview.")
        if approval_id is not None:
            await self.send("approval", revision=snapshot.revision, approval_id=approval_id, history=history)
        self.task = asyncio.create_task(self.work("generation", approved, snapshot.revision, approval_id))

    async def select_project(self, command: ProjectCommand | CreateProject | OpenProject):
        if self.store is None:
            await self.error("project_unavailable", "Configure project storage to use saved projects.")
            return
        try:
            if command.action == "list_projects":
                await self.send("projects", items=self.store.list_projects())
                return
            if command.action == "close_project":
                project = {"project": None, "snapshot": None, "history": [], "workspace_revision": None, "runs": []}
            elif isinstance(command, CreateProject):
                title = command.title.strip()
                if not title or not title.isprintable():
                    await self.error("invalid_message", "Enter a printable project title.")
                    return
                project_id = self.store.create_project(title)
                project = self.store.open_project(project_id)
            else:
                project = self.store.open_project(command.project_id)
            snapshot = project["snapshot"]
            analysis = None
            if snapshot is not None:
                analysis = Analysis(
                    snapshot["revision"], tuple(Requirement.model_validate(item) for item in snapshot["items"]),
                )
        except ProjectStoreError as exc:
            await self.project_error(exc)
            return
        except ValidationError:
            await self.project_error(ProjectStoreError("Stored requirement format is invalid."))
            return
        self.project_id = project["project"]["id"] if project["project"] else None
        self.project_revision = analysis.revision if analysis else None
        self.analysis = analysis
        self.reviewed_patch = None
        await self.send("project", **project)

    async def list_runs(self):
        if self.store is None or self.project_id is None:
            await self.error("project_unavailable", "Open a saved project to view generation runs.", action="list_runs")
            return
        try:
            runs = self.store.list_runs(self.project_id)
        except ProjectStoreError as exc:
            await self.project_error(exc, action="list_runs")
            return
        await self.send("runs", project_id=self.project_id, items=runs)

    async def patch(self, command: ReviewPatch | ApplyPatch):
        if self.store is None or self.project_id is None:
            await self.error("patch_invalid", "Open a saved project with a preview to review a patch.")
            return
        if isinstance(command, ApplyPatch) and self.reviewed_patch != command:
            await self.error("project_conflict", "Review the current patch in this project before applying it.")
            return
        self.reviewed_patch = None
        try:
            if isinstance(command, ReviewPatch):
                plan = self.store.prepare_patch(self.project_id, command.revision, command.approval_id)
                self.reviewed_patch = ApplyPatch(
                    action="apply_patch",
                    revision=command.revision,
                    approval_id=command.approval_id,
                    base_revision=plan.base_revision,
                    plan_id=plan.id,
                )
                await self.send(
                    "patch",
                    revision=command.revision,
                    approval_id=command.approval_id,
                    plan=plan.model_dump(mode="json"),
                )
            else:
                workspace_revision, history = self.store.apply_patch(
                    self.project_id, command.revision, command.approval_id, command.base_revision, command.plan_id,
                )
                await self.send("patch_applied", workspace_revision=workspace_revision, history=history)
        except ProjectStoreError as exc:
            await self.project_error(exc)
        except PatchError as exc:
            if isinstance(command, ApplyPatch) and isinstance(exc, PatchConflict):
                await self.error("project_conflict", "The patch base changed. Reopen the project and review a new patch.")
            else:
                await self.error("patch_invalid", str(exc))

    def record_run_state(self, state: str, reason: str | None = None):
        run = self.active_run
        if run is not None:
            self.store.record_run_state(self.project_id, run.revision, run.approval_id, state, reason)

    def finish_run(self, state: str, reason: str) -> ProjectStoreError | None:
        try:
            self.record_run_state(state, reason)
        except ProjectStoreError as exc:
            return exc
        finally:
            self.active_run = None
        return None

    async def fail_project_operation(self, exc: ProjectStoreError, operation: Operation):
        if isinstance(exc, ProjectConflict):
            failure = self.finish_run("canceled", "superseded")
        else:
            failure = self.finish_run("failed", "storage_failed")
        if failure is not None:
            logger.warning("Nexus could not close a failed project run (%s)", failure)
        await self.project_error(exc, operation=operation)

    async def cancel_task(self):
        self.task.cancel()
        await asyncio.gather(self.task, return_exceptions=True)
        self.operation = None
        self.delivery.set()

    async def control(self, action: str):
        operation = self.operation
        if action == "invalidate" and operation is None:
            return
        if action in ("stop", "invalidate") and operation is not None:
            await self.cancel_task()
            reason = "source_changed" if action == "invalidate" else "user_stopped"
            failure = self.finish_run("canceled", reason)
            if failure is not None:
                await self.project_error(failure, operation=operation)
                return
            message = "Source changed. Operation stopped." if action == "invalidate" else "Operation stopped."
            await self.status("stopped", operation, message)
        elif action in ("pause", "resume") and operation == "generation":
            paused = action == "pause"
            try:
                self.record_run_state("paused" if paused else "running")
            except ProjectStoreError as exc:
                await self.cancel_task()
                await self.fail_project_operation(exc, operation)
                return
            if paused:
                self.delivery.clear()
                await self.status("paused", operation, "Preview delivery paused.")
            else:
                self.delivery.set()
                await self.status("resumed", operation, "Preview delivery resumed.")
        else:
            await self.error("invalid_state", "This control is unavailable for the current operation.")

    async def work(
        self,
        operation: Operation,
        source: str | list[Requirement],
        revision: str | None = None,
        approval_id: str | None = None,
    ):
        try:
            if isinstance(source, str):
                requirements = await analyze_requirements(source, client=self.client, model=self.model)
                snapshot = Analysis(uuid4().hex, tuple(requirements))
                payload = {
                    "revision": snapshot.revision,
                    "items": [item.model_dump(mode="json") for item in snapshot.requirements],
                }
            else:
                generation = await generate_project(source, client=self.client, model=self.model)
                payload = {"revision": revision, "result": generation.model_dump(mode="json")}
        except Exception as exc:
            # Provider exceptions may contain source material or credentials.
            logger.warning("Nexus %s failed (%s)", operation, type(exc).__name__)
            async with self.lock:
                self.operation = None
                failure = self.finish_run("failed", "generation_failed")
                if failure is not None:
                    await self.project_error(failure, operation=operation)
                    return
                await self.error(
                    "operation_failed",
                    f"{operation.capitalize()} failed. Check the server log and try again.",
                    operation=operation,
                )
            return

        while True:
            await self.delivery.wait()
            async with self.lock:
                if not self.delivery.is_set():
                    continue
                self.operation = None
                try:
                    if self.project_id is not None:
                        if isinstance(source, str):
                            payload["history"] = self.store.save_analysis(
                                self.project_id, self.project_revision, snapshot.revision, source, payload["items"],
                            )
                            self.project_revision = snapshot.revision
                        else:
                            payload["history"] = self.store.record_preview(
                                self.project_id, revision, approval_id, payload["result"],
                            )
                except ProjectStoreError as exc:
                    await self.fail_project_operation(exc, operation)
                    return
                self.active_run = None
                if isinstance(source, str):
                    self.analysis = snapshot
                    await self.send("requirements", **payload)
                else:
                    await self.send("generation", **payload)
                return


@app.websocket("/stream")
async def stream(socket: WebSocket):
    host = socket.headers.get("host", "").lower()
    scheme = "https" if socket.url.scheme == "wss" else "http"
    if not LOCAL_HOST.fullmatch(host) or socket.headers.get("origin") != f"{scheme}://{host}":
        await socket.close(code=1008)
        return
    key = os.getenv("OPENAI_API_KEY")
    async with (
        AsyncOpenAI(api_key=key, timeout=45.0, max_retries=0) if key else nullcontext()
    ) as client:
        await socket.accept()
        store = None
        storage_error = None
        database = os.getenv("NEXUS_DB_PATH")
        if database:
            try:
                store = ProjectStore(database)
            except ProjectStoreError as exc:
                storage_error = exc
        workspace = Workspace(socket, client, os.getenv("NEXUS_MODEL", "gpt-4.1-mini"), store)
        try:
            await workspace.receive(storage_error)
        except WebSocketDisconnect:
            return
