"""ResolveIQ gateway API.

Bank side (X-API-Key):   POST /v1/complaints  (Idempotency-Key header, 202 + case_id)
Console side (JWT):      GET /v1/cases, GET /v1/cases/{id},
                         POST /v1/cases/{id}/approve | edit | escalate
                         POST /v1/auth/login
                         POST /v1/cases/{id}/check (manager) | assistant
                         GET /v1/dashboard, /v1/reports/mis, /v1/quality
Ops:                     GET /health, GET /metrics (Prometheus), OpenAPI at /docs
                         GET /v1/healthz (no database; the hosting platform's health check)

APP_ENV=production turns /docs and /metrics off and delivers the outbox from this
process. DEMO_MODE=1 caps the requests that reach the LLM per day.

Every response for a case carries X-Correlation-ID (the case id); log lines carry it too.

Complaint text is redacted here, before it is stored or the pipeline sees it.
With REDIS_URL set, a new case is put on the Redis queue (only its id) and the
pipeline-worker process runs it (`python -m app.worker`); otherwise it runs in-process.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager, contextmanager
from datetime import date
from typing import Annotated

from fastapi import BackgroundTasks, Depends, FastAPI, Header, HTTPException, Query, Request, Response, status
from fastapi.responses import JSONResponse
from riq_pipeline import guardrails
from riq_pipeline.dedup_facts import extract_facts
from riq_pipeline.guardrails import DraftFacts
from riq_pipeline.hawkxdr import report_login
from riq_pipeline.logjson import set_correlation_id
from riq_pipeline.redact import redact
from slowapi import Limiter, _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from slowapi.util import get_remote_address

from app import assistant, auth, reports, workflow
from app.auth import User, require_bank_client, require_user
from app.config import Settings, get_settings
from app.db import CaseRepo, make_checkpointer_pool, make_pool
from app.models import (
    AssistantIn,
    CaseDetail,
    CaseStatus,
    CaseSummary,
    CheckIn,
    ComplaintAccepted,
    ComplaintIn,
    Dashboard,
    DecisionOut,
    EditIn,
    EscalateIn,
    LoginIn,
    MisReport,
    Quality,
    Status,
    Token,
)
from app.observability import COMPLAINTS, HEADER, instrument, register_ops_gauges
from app.outbox_loop import start_outbox_loop
from app.runner import NotWaiting, Pipeline, RunQueue

log = logging.getLogger(__name__)
PRODUCTION_PIPELINE_RUNS = 2  # each run holds a case's working memory, and there are 512 MB
STARTING = "the server is starting up (preparing the demo data); try again in a few minutes"


def _api_key_or_ip(request: Request) -> str:
    key = request.headers.get("x-api-key")
    return "key:" + hashlib.sha256(key.encode()).hexdigest()[:16] if key else get_remote_address(request)


def body_hash(body: ComplaintIn) -> str:
    return hashlib.sha256(json.dumps(body.model_dump(), sort_keys=True).encode()).hexdigest()


def build_pipeline(settings: Settings, repo: CaseRepo, checkpointer) -> Pipeline:
    from riq_pipeline.bank_client import BankClient
    from riq_pipeline.hawkxdr import guarded
    from riq_pipeline.llm import LLMChain
    from riq_pipeline.ml_client import MLClient
    from riq_pipeline.reliability import RetryingBank

    return Pipeline(repo, RetryingBank(BankClient.from_env()), MLClient.from_env(),
                    guarded(LLMChain.from_env()), checkpointer)


def build_queue(settings: Settings):
    """The pipeline job queue, or None (run in-process) when REDIS_URL is not set."""
    if not settings.redis_url:
        return None
    import redis
    from riq_pipeline.jobqueue import JobQueue

    return JobQueue(redis.Redis.from_url(settings.redis_url, decode_responses=True), "pipeline")


def enqueue_case(queue, case_id: str) -> None:
    """One job per case: the idempotency key makes a repeated enqueue a no-op."""
    queue.enqueue({"case_id": case_id}, idempotency_key=f"case:{case_id}")


class DailyCap:
    """DEMO_MODE: at most `limit` complaints plus assistant questions a day (None = no cap)."""

    def __init__(self, limit: int | None) -> None:
        self.limit, self.asking = limit, 0  # assistant calls not yet in the audit log
        self.lock = threading.Lock()

    def check(self, repo: CaseRepo) -> None:
        """Raise 429 when today's allowance is used up. Hold self.lock."""
        if self.limit is not None and repo.demo_usage_today() + self.asking >= self.limit:
            raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS,
                                f"this demo's daily limit of {self.limit} requests is used up; try again tomorrow")

    @contextmanager
    def question(self, repo: CaseRepo) -> Iterator[None]:
        with self.lock:
            self.check(repo)
            self.asking += 1
        try:
            yield
        finally:
            with self.lock:
                self.asking -= 1


def warm_up_redaction() -> None:
    """Load Presidio and spaCy in the background, so the first complaint after a cold
    start doesn't wait for them (the better part of a minute on 0.1 CPU)."""
    redact("warm up")


def exit_after_failed_start() -> None:
    """The background start-up failed. Exit, so the host restarts the service; staying up
    would pass health checks while never being able to answer."""
    os._exit(1)


def create_app(settings: Settings | None = None, pipeline_factory=build_pipeline,
               queue_factory=build_queue, prepare: Callable[[], None] | None = None) -> FastAPI:
    """`prepare` (the hosted first boot) seeds the database. It then runs in the background
    once the server is listening: /v1/healthz answers "starting", other routes answer 503."""
    settings = settings or get_settings()
    limiter = Limiter(key_func=_api_key_or_ip)
    cap = DailyCap(settings.demo_daily_cap)

    ready = threading.Event()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        from langgraph.checkpoint.postgres import PostgresSaver

        closers: list[Callable[[], None]] = []

        def connect() -> None:
            pool, cp_pool = make_pool(settings.app_database_url), make_checkpointer_pool(settings.app_database_url)
            for each in (pool, cp_pool):
                each.open(wait=True, timeout=30)
                closers.append(each.close)
            app.state.repo = CaseRepo(pool)
            app.state.pipeline = pipeline_factory(settings, app.state.repo, PostgresSaver(cp_pool))
            app.state.queue = queue_factory(settings)
            register_ops_gauges(app.state.repo, app.state.queue)
            if settings.production and app.state.queue is None:
                closers.append(start_outbox_loop(app.state.repo))
                app.state.runs = RunQueue(PRODUCTION_PIPELINE_RUNS)
                closers.append(app.state.runs.close)
                for case_id in app.state.repo.unstarted():  # were still waiting when we last stopped
                    app.state.runs.submit(app.state.pipeline.start_waiting, case_id)
            if settings.production:
                threading.Thread(target=warm_up_redaction, name="warm-up", daemon=True).start()
            ready.set()

        def prepare_then_connect() -> None:
            try:
                prepare()
                connect()
            except Exception:  # noqa: BLE001 - whatever it was, this process can't serve
                log.exception("start-up failed; exiting so the service is restarted")
                exit_after_failed_start()

        try:
            if prepare is None:
                connect()
            else:
                threading.Thread(target=prepare_then_connect, name="prepare", daemon=True).start()
            yield
        finally:
            for close in reversed(closers):
                close()

    hidden = {"docs_url": None, "redoc_url": None, "openapi_url": None} if settings.production else {}
    app = FastAPI(title="ResolveIQ Gateway", version="0.1.0", lifespan=lifespan, **hidden,
                  description="Complaint intake for banks, and the analyst case API. Simulated data only.")
    app.state.settings = settings
    app.state.queue = None
    app.state.runs = None  # production: the queue that limits concurrent pipeline runs
    app.state.limiter = limiter
    app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)
    instrument(app, "gateway-api", expose_metrics=not settings.production)  # request metrics, X-Correlation-ID

    if prepare is not None:
        @app.middleware("http")
        async def not_ready(request: Request, call_next):
            if ready.is_set() or request.url.path == "/v1/healthz":
                return await call_next(request)
            return JSONResponse({"detail": STARTING}, status.HTTP_503_SERVICE_UNAVAILABLE, {"Retry-After": "30"})

    def repo_of(request: Request) -> CaseRepo:
        return request.app.state.repo

    def pipeline_of(request: Request) -> Pipeline:
        return request.app.state.pipeline

    # ---------- ops ----------

    @app.get("/health")
    def health(request: Request) -> dict:
        with repo_of(request).pool.connection() as conn:
            conn.execute("SELECT 1")
        return {"status": "ok", "db": "ok"}

    @app.get("/v1/healthz", include_in_schema=False)
    def healthz() -> dict:
        # 200 as soon as the process serves; deliberately no database call. The console waits for "ok".
        return {"status": "ok" if prepare is None or ready.is_set() else "starting"}

    # ---------- bank side ----------

    @app.post("/v1/complaints", status_code=status.HTTP_202_ACCEPTED, response_model=ComplaintAccepted)
    @limiter.limit(settings.rate_complaints)
    def file_complaint(request: Request, response: Response, body: ComplaintIn, background: BackgroundTasks,
                       client: Annotated[str, Depends(require_bank_client)],
                       idempotency_key: Annotated[str, Header(min_length=8, max_length=128)]) -> ComplaintAccepted:
        repo, digest = repo_of(request), body_hash(body)
        seen = repo.find_idempotent(client, idempotency_key)
        if seen:
            return _replay(repo, seen, digest)
        redacted = redact(body.text)
        facts = extract_facts(body.text)  # raw text: ids are hashed, never stored as values
        with cap.lock:
            cap.check(repo)  # replays returned above, so a retry never costs allowance
            case_id, created = repo.create_case(client, idempotency_key, digest, body.customer_id, body.txn_ref,
                                                redacted.text, redacted.counts, facts.model_dump())
        if not created:
            return _replay(repo, repo.find_idempotent(client, idempotency_key), digest)
        COMPLAINTS.inc()
        set_correlation_id(case_id)  # the rest of this request's log lines name the case
        response.headers[HEADER] = case_id
        queue = request.app.state.queue
        if queue is not None:
            try:
                enqueue_case(queue, case_id)
                return ComplaintAccepted(case_id=case_id, status="received")
            except Exception:  # noqa: BLE001 - Redis down: don't lose the case, run it in-process
                log.exception("enqueue failed for %s; running in-process", case_id)
        runs = request.app.state.runs
        if runs is not None:
            runs.submit(pipeline_of(request).start_waiting, case_id)
        else:
            case = repo.get(case_id)
            background.add_task(pipeline_of(request).start, case_id, body.customer_id, body.txn_ref, redacted.text,
                                case["created_at"].isoformat(), facts.model_dump())
        return ComplaintAccepted(case_id=case_id, status="received")

    @app.get("/v1/complaints/{case_id}/status", response_model=CaseStatus)
    def complaint_status(case_id: str, request: Request,
                         client: Annotated[str, Depends(require_bank_client)]) -> CaseStatus:
        """Customer-safe status (Registered / In progress / Resolved) and the status messages sent."""
        views = repo_of(request).status_views(case_id=case_id, limit=1)
        if not views:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "case not found")
        return CaseStatus(**views[0])

    @app.get("/v1/customers/{customer_id}/complaints", response_model=list[CaseStatus])
    def customer_complaints(customer_id: int, request: Request,
                            client: Annotated[str, Depends(require_bank_client)]) -> list[CaseStatus]:
        """The "My complaints" page: one customer's cases, newest first."""
        return [CaseStatus(**v) for v in repo_of(request).status_views(customer_id=customer_id)]

    def _replay(repo: CaseRepo, seen: dict, digest: str) -> ComplaintAccepted:
        if seen["body_sha256"] != digest:
            raise HTTPException(status.HTTP_409_CONFLICT, "Idempotency-Key was already used with a different body")
        case = repo.get(seen["case_id"])
        queue = app.state.queue
        if case["status"] == "received" and queue is not None:
            try:  # covers a crash between saving the case and enqueueing it; a no-op otherwise
                enqueue_case(queue, seen["case_id"])
            except Exception:  # noqa: BLE001
                log.exception("re-enqueue failed for %s", seen["case_id"])
        return ComplaintAccepted(case_id=seen["case_id"], status=case["status"], duplicate_request=True)

    # ---------- console side ----------

    @app.post("/v1/auth/login", response_model=Token)
    @limiter.limit(settings.rate_login)
    def login(request: Request, body: LoginIn) -> Token:
        user = auth.authenticate(settings, body.username, body.password)
        report_login(user is not None, body.username, get_remote_address(request))
        if user is None:
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "wrong username or password")
        return Token(access_token=auth.issue_token(settings, user), role=user.role,
                     expires_in=settings.jwt_minutes * 60)

    @app.get("/v1/cases", response_model=list[CaseSummary])
    def list_cases(request: Request, user: Annotated[User, Depends(require_user)],
                   status_filter: Annotated[Status | None, Query(alias="status")] = None,
                   limit: Annotated[int, Query(ge=1, le=200)] = 50) -> list[dict]:
        return [workflow.decorate(c) for c in repo_of(request).list(status_filter, limit)]

    @app.get("/v1/cases/{case_id}", response_model=CaseDetail)
    def get_case(case_id: str, request: Request, user: Annotated[User, Depends(require_user)]) -> dict:
        return workflow.decorate(_case_or_404(repo_of(request), case_id))

    @app.post("/v1/cases/{case_id}/approve", response_model=DecisionOut)
    def approve(case_id: str, request: Request, user: Annotated[User, Depends(require_user)]) -> DecisionOut:
        case = _case_or_404(repo_of(request), case_id)
        _require_status(case, {"awaiting_approval", "escalated"})
        draft = case.get("draft") or {}
        body = (draft.get("draft") or {}).get("body")
        if draft.get("status") != "drafted" or case.get("needs_human_reasons") or not body:
            raise HTTPException(status.HTTP_409_CONFLICT, "there is no accepted draft to approve; edit it instead")
        return _close_or_propose(request, case, "approve", user, body)

    @app.post("/v1/cases/{case_id}/edit", response_model=DecisionOut)
    def edit(case_id: str, request: Request, payload: EditIn,
             user: Annotated[User, Depends(require_user)]) -> DecisionOut:
        case = _case_or_404(repo_of(request), case_id)
        _require_status(case, {"awaiting_approval", "needs_human", "escalated"})
        errors = check_edited_reply(case, payload.body)
        if errors:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, {"guardrail_errors": errors})
        return _close_or_propose(request, case, "edit", user, payload.body)

    @app.post("/v1/cases/{case_id}/check", response_model=DecisionOut)
    def check(case_id: str, request: Request, payload: CheckIn,
              user: Annotated[User, Depends(require_user)]) -> DecisionOut:
        repo = repo_of(request)
        case = _case_or_404(repo, case_id)
        _require_status(case, {"pending_checker"})
        if user.role != "manager":
            raise HTTPException(status.HTTP_403_FORBIDDEN, "only a manager can act as checker")
        if user.username == case["maker"]:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "the maker cannot also be the checker")
        if payload.decision == "return":
            if not (payload.note or "").strip():
                raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "say why you are returning it")
            back = {"status": case["pending_from"], "maker": None, "maker_action": None,
                    "proposed_reply": None, "pending_from": None}
            _transition(repo, case, "returned", user, back, payload.note)
            return DecisionOut(case_id=case_id, status=case["pending_from"])
        return _decide(request, case_id, {"action": case["maker_action"], "by": user.username,
                                          "body": case["proposed_reply"], "maker": case["maker"],
                                          "note": payload.note})

    @app.post("/v1/cases/{case_id}/escalate", response_model=DecisionOut)
    def escalate(case_id: str, request: Request, user: Annotated[User, Depends(require_user)],
                 payload: EscalateIn | None = None) -> DecisionOut:
        repo = repo_of(request)
        case = _case_or_404(repo, case_id)
        allowed = {"awaiting_approval", "needs_human", "escalated"}
        if not workflow.is_stalled(case):
            _require_status(case, allowed)
        _require_open(case)
        if case["escalation_level"] >= workflow.TOP_LEVEL:
            raise HTTPException(status.HTTP_409_CONFLICT, "already with the Principal Nodal Officer")
        _transition(repo, case, "escalated", user,
                    {"status": "escalated", "escalation_level": case["escalation_level"] + 1},
                    payload.note if payload else None)
        return DecisionOut(case_id=case_id, status="escalated")

    @app.post("/v1/cases/{case_id}/assistant", response_model=assistant.Reply)
    @limiter.limit("20/minute")
    def ask_assistant(request: Request, case_id: str, payload: AssistantIn,
                      user: Annotated[User, Depends(require_user)]) -> assistant.Reply:
        repo = repo_of(request)
        case = _case_or_404(repo, case_id)
        with cap.question(repo):
            reply = assistant.answer(case, payload.question, pipeline_of(request).llm)
            repo.note(case_id, user.username, "assistant_asked",
                      {"question": redact(payload.question).text, "refused": reply.refused, "by": reply.by})
        return reply

    @app.get("/v1/dashboard", response_model=Dashboard)
    def dashboard(request: Request, user: Annotated[User, Depends(require_user)]) -> dict:
        return reports.dashboard(repo_of(request), workflow.stall_minutes())

    @app.get("/v1/reports/mis", response_model=MisReport)
    def mis(request: Request, user: Annotated[User, Depends(require_user)], start: date, end: date) -> dict:
        if end < start:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "end is before start")
        return reports.mis(repo_of(request), start, end)

    @app.get("/v1/quality", response_model=Quality)
    def quality(user: Annotated[User, Depends(require_user)]) -> dict:
        return reports.quality()

    def _close_or_propose(request: Request, case: dict, action: str, user: User, body: str) -> DecisionOut:
        """Finish the case, or, over the limit, hand it to a checker."""
        case_id = case["case_id"]
        _require_open(case)
        if not workflow.needs_checker(case, body):
            return _decide(request, case_id, {"action": action, "by": user.username, "body": body})
        _transition(repo_of(request), case, "sent_to_checker", user,
                    {"status": "pending_checker", "maker": user.username, "maker_action": action,
                     "proposed_reply": body, "pending_from": case["status"]})
        return DecisionOut(case_id=case_id, status="pending_checker")

    def _transition(repo: CaseRepo, case: dict, action: str, user: User, changes: dict,
                    note: str | None = None) -> None:
        expect = {"status": case["status"], "escalation_level": case["escalation_level"]}
        if not repo.transition(case["case_id"], action, user.username, expect, changes, note):
            raise HTTPException(status.HTTP_409_CONFLICT, "someone else just changed this case; reload it")

    def _decide(request: Request, case_id: str, decision: dict) -> DecisionOut:
        try:
            pipeline_of(request).decide(case_id, decision)
        except NotWaiting:
            raise HTTPException(status.HTTP_409_CONFLICT, "case is not waiting for a decision") from None
        return DecisionOut(case_id=case_id, status=repo_of(request).get(case_id)["status"])

    return app


def _case_or_404(repo: CaseRepo, case_id: str) -> dict:
    case = repo.get(case_id)
    if case is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "case not found")
    return case


def _require_status(case: dict, allowed: set[str]) -> None:
    if case["status"] not in allowed:
        raise HTTPException(status.HTTP_409_CONFLICT,
                            f"case is {case['status']}; this action needs {' or '.join(sorted(allowed))}")


def _require_open(case: dict) -> None:
    if workflow.is_closed_escalation(case):
        raise HTTPException(status.HTTP_409_CONFLICT, "this case was closed by an earlier escalation")


def check_edited_reply(case: dict, body: str) -> list[str]:
    """An analyst's text gets the same checks as an LLM draft when code-computed facts exist."""
    draft_result = case.get("draft") or {}
    facts = draft_result.get("facts")
    if not facts:
        return guardrails.pii_errors(body)
    retrieval = case.get("retrieval") or {}
    clauses = list(retrieval.get("clauses", [])) + ([retrieval["escalation"]] if retrieval.get("escalation") else [])
    ids = [c["id"] for c in clauses]
    citations = (draft_result.get("draft") or {}).get("citations") or ids[:1]
    parsed = DraftFacts.model_validate(facts)
    return guardrails.check([body], citations, parsed.credit_by, parsed, ids, [c["text"] for c in clauses])

