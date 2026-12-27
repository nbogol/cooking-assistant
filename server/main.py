#!/usr/bin/env python3
"""The web server: a REST API for the page in web/, and the page itself once it is built.

    python main.py

Ctrl+C stops a running program on the oven before the server closes.
"""

import asyncio
import logging
import os
import signal
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from concurrent.futures import TimeoutError as NotYet
from contextlib import asynccontextmanager
from dataclasses import asdict
from datetime import UTC, datetime
from typing import Literal
from urllib.parse import quote, urlsplit

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from config import ROOT, settings
from oven_control import FAIL_TO_START, PROGRAMS, READ_ERRORS, NotReady, OvenControl, OvenState
from pages import Pages
from planner import NO_KEY, Exchange, FoodFrom, Plan, PlanFailed, Planner, PlanStep
from runner import NOT_READY, BadStep, Runner, Step

log = logging.getLogger(__name__)
WEB_FILES = ROOT / "web" / "dist"


class StepRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    program_id: int
    celsius: int
    minutes: int = Field(gt=0)


class RunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    steps: list[StepRequest] = Field(min_length=1, max_length=settings.run.max_steps)


class PlanRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request: str = Field(min_length=1, max_length=settings.planner.max_question_chars)
    history: list[Exchange] = Field(max_length=100)
    steps: list[PlanStep] = Field(max_length=settings.run.max_steps)
    unit: Literal["F", "C"]
    food_from: FoodFrom | None = None


class Monitor:
    """The last reading of the oven, shared by all open pages. Never blocks them for long."""

    def __init__(self, runner: Runner):
        self.runner = runner
        self.state: OvenState | None = None
        self.read_at: datetime | None = None
        self.error: str | None = None
        self._finished = float("-inf")
        self._pending: Future | None = None
        self._lock = threading.Lock()
        self._pool = ThreadPoolExecutor(1, "monitor")

    def look(self) -> None:
        with self._lock:
            old = time.monotonic() - self._finished >= settings.server.oven_read_cache_seconds
            if old and (self._pending is None or self._pending.done()):
                self._pending = self._pool.submit(self._read)
            pending = self._pending
        if pending:
            try:
                pending.result(settings.server.oven_read_wait_seconds)
            except NotYet:
                pass

    def _read(self) -> None:
        started = time.monotonic()
        try:
            state = self.runner.control.read()
        except READ_ERRORS as error:
            log.warning("status read failed: %s", OvenControl.clean(error))
            self.error = f"The oven cannot be read: {OvenControl.clean(error)}"
        else:
            self.state, self.read_at, self.error = state, datetime.now(UTC), None
            self.runner.saw(state, started)
        finally:
            self._finished = time.monotonic()

    def close(self) -> None:
        self._pool.shutdown(wait=False)


def create_app(runner: Runner | None = None, planner: Planner | None = None) -> FastAPI:
    runner = runner or Runner(OvenControl.connect)
    planner = planner or Planner()
    monitor, pages = Monitor(runner), Pages(runner)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        pages.start()
        yield
        pages.close()
        runner.shutdown()
        monitor.close()

    app = FastAPI(title="Cooking assistant", lifespan=lifespan)
    app.state.runner, app.state.pages = runner, pages
    app.state.closing = lambda: False

    @app.middleware("http")
    async def own_page_only(request: Request, call_next):
        """Another website open in the same browser must not control the oven."""
        origin = request.headers.get("origin")
        if (
            (request.method != "GET" or request.url.path == "/api/connected")
            and origin
            and urlsplit(origin).hostname not in settings.server.allowed_hosts
        ):
            return JSONResponse({"detail": "This page may not control the oven."}, 403)
        return await call_next(request)

    app.add_middleware(TrustedHostMiddleware, allowed_hosts=settings.server.allowed_hosts)

    @app.middleware("http")  # added last, so it also sees the requests refused above
    async def log_request(request: Request, call_next):
        started = time.monotonic()
        name = f"{request.method} {quote(request.url.path)}"  # quoted: it may hold line breaks
        try:
            response = await call_next(request)
        except Exception:
            log.error("page: %s failed after %.2f s", name, time.monotonic() - started)
            raise
        # Every open page asks for the status every few seconds.
        routine = request.url.path == "/api/status" and response.status_code == 200
        level = logging.DEBUG if routine else logging.INFO
        took = time.monotonic() - started
        log.log(level, "page: %s: HTTP %s in %.2f s", name, response.status_code, took)
        return response

    @app.exception_handler(NotReady)
    async def not_ready(_: Request, error: NotReady):
        log.info("refused: %s", error)
        return JSONResponse({"detail": str(error)}, 409)

    def unreachable(error: Exception) -> JSONResponse:
        message = f"The oven cannot be reached: {OvenControl.clean(error)}"
        log.warning(message)
        return JSONResponse({"detail": message}, 503)

    @app.get("/api/status")
    def status(live: bool = False) -> dict:
        """Asks Miele only if the page wants it (live), or if a run is active."""
        required = runner.active
        polling = live or required
        if polling:
            monitor.look()
        state, error = monitor.state, monitor.error if polling else None
        oven = None
        if state:
            oven = {**asdict(state), "ready": state.ready, "cooking": state.cooking,
                    "rinsing": state.rinsing, "device": runner.control.ident,
                    "started_here": runner.started_here(state)}  # fmt: skip
        run, alerts = runner.snapshot(), runner.alerts()
        active, stopping = runner.active, bool(run) and run["state"] == "stopping"
        reason = None
        if active:
            reason = "A run is active."
        elif error or not state or not polling:
            reason = "Waiting for a reading of the oven."
        elif not state.ready:
            reason = NOT_READY
        return {
            "oven": oven,
            "read_at": monitor.read_at,
            "error": error,
            "polling_required": required,
            # A page that was reloaded takes over again; otherwise the oven is stopped.
            "attach": runner.running,
            "quiet": not active and (bool(error) or state is None or state.quiet),
            "run": run,
            "alerts": alerts,
            "can_start": reason is None,
            "start_blocked": reason,
            # During an alarm the last reading may be missing or old; stop() reads the oven itself.
            "can_stop": not stopping
            and (active or bool(alerts) or bool(state and state.cooking)),
        }

    @app.get("/api/connected")
    async def connected():
        """Open for as long as a page is enabled."""

        async def alive():
            while not app.state.closing():
                yield ": connected\n\n"
                await asyncio.sleep(1)

        class Presence(StreamingResponse):
            async def __call__(self, scope, receive, send):
                pages.connect()
                try:
                    await super().__call__(scope, receive, send)
                finally:
                    pages.disconnect()

        return Presence(alive(), media_type="text/event-stream", headers={"Cache-Control": "no-store"})

    @app.post("/api/disable", status_code=202)
    def disable():
        pages.disable()
        return {"detail": "disabled"}

    @app.get("/api/programs")
    def programs() -> dict:
        web = settings.web
        return {
            "programs": list(PROGRAMS.values()),
            "max_steps": settings.run.max_steps,
            "refresh_seconds": web.refresh_seconds,
            "auto_disable_seconds": web.auto_disable_seconds,
            "new_step": web.new_step.model_dump(),
            "planner_missing": None if planner.available else NO_KEY,
            "max_question_chars": settings.planner.max_question_chars,
            "preheat_limit_minutes": settings.oven.preheat_limit_seconds / 60,
        }

    @app.post("/api/plan")
    async def plan(request: PlanRequest) -> Plan:
        """Asks Claude for steps. Nothing is sent to the oven."""
        if planner.busy:  # one at a time; each answer costs money
            raise NotReady("Another question is still being answered. Try again in a moment.")
        try:
            return await planner.plan(
                request.request, request.history, request.steps, request.unit, request.food_from
            )
        except PlanFailed as error:
            log.info("no plan: %s", error)
            return JSONResponse({"detail": str(error)}, 502)

    @app.get("/api/options")
    def options():
        """What the oven accepts and lists right now."""
        try:
            accepted = runner.control.accepted_actions()
        except READ_ERRORS as error:
            return unreachable(error)
        listed, programs_error = [], None
        try:
            for item in runner.control.listed_programs():
                listed.append(describe(item))
        except READ_ERRORS as error:  # sometimes HTTP 500 while the oven is off
            listed, programs_error = [], OvenControl.clean(error)
        return {"actions": accepted, "programs": listed, "programs_error": programs_error}

    @app.post("/api/run", status_code=202)
    def run(request: RunRequest):
        if not pages.connected:
            raise NotReady("Press Enable first: the oven only cooks while a page is connected.")
        steps = [Step(s.program_id, s.celsius, s.minutes) for s in request.steps]
        try:
            runner.start(steps)
        except BadStep as error:
            log.info("refused: %s", error)
            return JSONResponse({"detail": str(error)}, 422)
        except READ_ERRORS as error:
            return unreachable(error)
        return {"detail": "started"}

    @app.delete("/api/run")
    def clear_run():
        runner.clear()
        return {"detail": "cleared"}

    @app.post("/api/stop", status_code=202)
    def stop():
        try:
            runner.stop()
        except READ_ERRORS as error:
            return unreachable(error)
        return {"detail": "stopping"}

    if WEB_FILES.is_dir():
        app.mount("/", StaticFiles(directory=WEB_FILES, html=True))
    return app


def describe(program: dict) -> dict:
    program_id, limits = program["programId"], program.get("parameters") or {}
    temperature = limits.get("temperature") or {}
    longest = (limits.get("duration") or {}).get("max")
    return {
        "program_id": program_id,
        "name": program.get("program") or "",
        "min_c": temperature.get("min"),
        "max_c": temperature.get("max"),
        "step_c": temperature.get("step"),
        "max_minutes": longest[0] * 60 + longest[1] if longest else None,
        "status": "usable" if program_id in PROGRAMS
        else "fails" if program_id in FAIL_TO_START else "untested",
    }  # fmt: skip


def main() -> None:
    server = settings.server
    # The thread tells who asked: "monitor" reads for the page, "run" controls the oven.
    logging.basicConfig(
        level=server.log_level,
        format="%(asctime)s %(levelname)s %(name)s [%(threadName)s]: %(message)s",
    )
    log.info("starting on http://%s:%s, log level %s", server.host, server.port, server.log_level)
    # Closing the terminal must also stop the oven first.
    signal.signal(signal.SIGHUP, lambda *_: os.kill(os.getpid(), signal.SIGTERM))
    app = create_app()
    try:
        web_server = uvicorn.Server(
            uvicorn.Config(
                app,
                host=server.host,
                port=server.port,
                access_log=False,  # log_request does it
                log_config=None,  # use the format above
                timeout_graceful_shutdown=server.connection_close_seconds,
            )
        )
        app.state.closing = lambda: web_server.should_exit  # ends the pages' connections
        web_server.run()
        if not web_server.started:
            raise SystemExit("The server could not start; the reason is above.")
    except KeyboardInterrupt:
        pass
    finally:
        app.state.pages.close()
        app.state.runner.shutdown()  # also after a second Ctrl+C


if __name__ == "__main__":
    main()
