"""FastAPI-Schicht. Enthält keine Fachlogik, sondern ruft nur app.workflow.Workflow auf.

Start:  uvicorn app.main:app --reload     (Doku unter http://127.0.0.1:8000/docs)
"""
from __future__ import annotations

from contextlib import asynccontextmanager
import json
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, PlainTextResponse

from .ai import AIProvider, get_provider
from .config import get_settings
from .db import create_db_engine
from .domain import WorkflowError
from .repository import PostgresRepository
from .schemas import (
    ApproveRequest,
    CapacityRequest,
    EditRequest,
    HealthResponse,
    PostResponse,
    PublishResponse,
    RejectRequest,
    SubmitRequest,
)
from .workflow import Workflow


def create_app(
    data_dir: str | Path | None = None,
    ai: AIProvider | None = None,
    input_file: str | Path | None = None,
    database_url: str | None = None,
) -> FastAPI:
    settings = get_settings()
    resolved_data_dir = Path(data_dir) if data_dir is not None else settings.workflow_data_dir
    resolved_input_file = Path(input_file) if input_file is not None else settings.input_file
    resolved_db_url = database_url if database_url is not None else (
        settings.database_url if data_dir is None else None
    )

    eingabe = json.loads(resolved_input_file.read_text("utf-8"))
    provider = ai or get_provider(settings.ai_provider)

    engine = None
    if resolved_db_url:
        engine = create_db_engine(
            resolved_db_url,
            echo=settings.db_echo,
            pool_size=settings.db_pool_size,
            max_overflow=settings.db_max_overflow,
        )
        repo = PostgresRepository(engine, data_dir=resolved_data_dir, auto_init=(database_url is not None))
        wf = Workflow(data_dir=resolved_data_dir, ai=provider, eingabe=eingabe, repository=repo)
    else:
        wf = Workflow(data_dir=resolved_data_dir, ai=provider, eingabe=eingabe)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        if engine is not None:
            from .db import init_db
            init_db(engine)
            repo.initialized = True
            wf.sync_employees()
        try:
            yield
        finally:
            if engine is not None:
                engine.dispose()

    app = FastAPI(
        title="Optiker Social-Media-Workflow (Prototyp, simuliert)",
        version="0.1",
        lifespan=lifespan,
    )
    app.state.workflow = wf

    @app.exception_handler(WorkflowError)
    async def workflow_error_handler(_: Request, exc: WorkflowError):
        return JSONResponse(status_code=exc.http_status, content=exc.to_dict())

    @app.get("/health", response_model=HealthResponse)
    def health():
        db_connected = wf.repo.is_connected()
        return {
            "ok": db_connected,
            "ki_simuliert": wf.ai.simulated,
            "ki": wf.ai.name,
            "database": {
                "backend": wf.repo.backend_name,
                "connected": db_connected,
            },
        }

    @app.get("/input")
    def get_input():
        return wf.eingabe

    @app.post("/plan/generate")
    def plan_generate():
        return wf.generate_plan()

    @app.get("/plan")
    def plan_get():
        return wf.get_plan()

    @app.post("/plan/capacity")
    def plan_capacity(body: CapacityRequest):
        return wf.capacity(body.idea_ids)

    @app.post("/briefing/{idea_id}")
    def briefing(idea_id: str):
        return wf.generate_briefing(idea_id)

    @app.post("/posts/{idea_id}/draft")
    def draft(idea_id: str):
        return wf.create_draft(idea_id)

    @app.get("/posts")
    def posts_list():
        return wf.list_posts()

    @app.get("/posts/{idea_id}", response_model=PostResponse)
    def post_get(idea_id: str):
        return wf.get_post(idea_id)

    @app.patch("/posts/{idea_id}", response_model=PostResponse)
    def post_edit(idea_id: str, body: EditRequest):
        changes = {ch: c.model_dump(exclude_none=True) for ch, c in body.changes.items()}
        return wf.edit(idea_id, body.editor, changes)

    @app.post("/posts/{idea_id}/submit", response_model=PostResponse)
    def post_submit(idea_id: str, body: SubmitRequest):
        return wf.submit(idea_id, body.by)

    @app.post("/posts/{idea_id}/approve", response_model=PostResponse)
    def post_approve(idea_id: str, body: ApproveRequest):
        return wf.approve(idea_id, body.approver, body.content_hash)

    @app.post("/posts/{idea_id}/reject", response_model=PostResponse)
    def post_reject(idea_id: str, body: RejectRequest):
        return wf.reject(idea_id, body.reviewer, body.comment)

    @app.post("/posts/{idea_id}/publish", response_model=PublishResponse)
    def post_publish(idea_id: str):
        """Simulierte Übergabe (PostgreSQL / outbox/). Veröffentlicht nichts."""
        return wf.publish(idea_id)

    @app.get("/handovers")
    def handovers_list():
        return wf.handovers()

    @app.get("/report/week", response_class=PlainTextResponse)
    def report_week():
        return wf.weekly_report()

    return app


app = create_app()
