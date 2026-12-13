"""HTTP contracts and status codes for the local demo."""

import os
import sqlite3
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated

from fastapi import FastAPI, Header, Path as PathParam, Request, Response
from fastapi.responses import JSONResponse

from .forms import FORMS, VALUES, Answer, Question, Receipt, Start
from .store import Conflict, Forbidden, Ledger, Missing

IDENTIFIER = r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$"
RunId = Annotated[str, PathParam(pattern=IDENTIFIER)]
RetryKey = Annotated[str, Header(alias="Idempotency-Key", pattern=IDENTIFIER)]


def create_app(database: Path | None = None) -> FastAPI:
    ledger = Ledger(database or Path(os.getenv("LEDGER_DB", "var/attempts.db")))

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        ledger.initialize()
        yield

    api = FastAPI(title="AttemptLedger", version="1.0.0", lifespan=lifespan)

    async def rejected(_: Request, exc: Exception):
        code = {Missing: 404, Conflict: 409, Forbidden: 403}[type(exc)]
        return JSONResponse({"detail": str(exc)}, status_code=code)

    for error in (Missing, Conflict, Forbidden):
        api.add_exception_handler(error, rejected)

    @api.exception_handler(sqlite3.OperationalError)
    async def database_error(_: Request, exc: sqlite3.OperationalError):
        if getattr(exc, "sqlite_errorcode", None) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            return JSONResponse(
                {"detail": "Database busy, retry the same request"},
                status_code=503,
                headers={"Retry-After": "1"},
            )
        raise exc

    @api.put("/runs/{run_id}", responses={409: {"description": "Run already bound"}})
    def open_run(run_id: RunId, body: Start) -> Question:
        """Bind a run to a form version and mode. Reopen with the same values."""
        ledger.start(run_id, body.form, body.mode)
        run = ledger.run(run_id)
        return Question(
            run_id=run_id, form=run.form, mode=run.mode, closed=run.closed,
            prompt=FORMS[run.form].prompt, choices=VALUES,
        )

    @api.post("/runs/{run_id}/hint", responses={
        403: {"description": "Exam mode"},
        404: {"description": "Unknown run"},
        409: {"description": "Run already closed"},
    })
    def hint(run_id: RunId) -> dict[str, str]:
        """Only an open study run may request a hint."""
        ledger.record_hint(run_id)
        return {"hint": FORMS[ledger.run(run_id).form].hint}

    @api.post("/runs/{run_id}/finish", status_code=201, responses={
        200: {"model": Receipt, "description": "Replay of the first receipt"},
        404: {"description": "Unknown run"},
        409: {"description": "Run or key already used for another submission"},
        503: {"description": "Database busy"},
    })
    def finish(run_id: RunId, key: RetryKey, body: Answer, response: Response) -> Receipt:
        """Finalize a selection once. Reordering choices is a safe retry."""
        form = ledger.run(run_id).form  # immutable once created

        def evaluate() -> dict:
            correct = frozenset(body.choices) == FORMS[form].solution
            return Receipt(run_id=run_id, form=form, correct=correct).model_dump()

        saved, replayed = ledger.finish(run_id, key, body.fingerprint(), evaluate)
        response.status_code = 200 if replayed else 201
        response.headers["Idempotency-Replayed"] = str(replayed).lower()
        return Receipt.model_validate(saved)

    return api


app = create_app()
