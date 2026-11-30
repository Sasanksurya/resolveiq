"""ResolveIQ gateway API.

Bank side (X-API-Key):   POST /v1/complaints  (Idempotency-Key header, 202 + case_id)
Console side (JWT):      GET /v1/cases, GET /v1/cases/{id},
                         POST /v1/cases/{id}/approve | edit | escalate
                         POST /v1/auth/login
Ops:                     GET /health, GET /metrics (Prometheus), OpenAPI at /docs

Every response for a case carries X-Correlation-ID (the case id); log lines carry it too.

Complaint text is redacted here, before it is stored or the pipeline sees it.
With REDIS_URL set, a new case is put on the Redis queue (only its id) and the
pipeline-worker process runs it (`python -m app.worker`); otherwise it runs in-process.
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import BackgroundTasks, Depends, FastAPI, Header, HTTPException, Query, Request, Response, status
from riq_pipeline import guardrails
from riq_pipeline.dedup_facts import extract_facts
from riq_pipeline.guardrails import DraftFacts
from riq_pipeline.logjson import set_correlation_id
from riq_pipeline.redact import redact
from slowapi import Limiter, _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from slowapi.util import get_remote_address

from app import auth
from app.auth import User, require_bank_client, require_user
from app.config import Settings, get_settings
from app.db import CaseRepo, make_checkpointer_pool, make_pool
from app.models import (
    CaseDetail,
    CaseStatus,
    CaseSummary,
    ComplaintAccepted,
    ComplaintIn,
    DecisionOut,
    EditIn,
    EscalateIn,
    LoginIn,
    Status,
    Token,
)
from app.observability import COMPLAINTS, HEADER, instrument, register_ops_gauges
from app.runner import NotWaiting, Pipeline

log = logging.getLogger(__name__)


def _api_key_or_ip(request: Request) -> str:
    key = request.headers.get("x-api-key")
    return "key:" + hashlib.sha256(key.encode()).hexdigest()[:16] if key else get_remote_address(request)


def body_hash(body: ComplaintIn) -> str:
    return hashlib.sha256(json.dumps(body.model_dump(), sort_keys=True).encode()).hexdigest()


def build_pipeline(settings: Settings, repo: CaseRepo, checkpointer) -> Pipeline:
    from riq_pipeline.bank_client import BankClient
    from riq_pipeline.llm import LLMChain
    from riq_pipeline.ml_client import MLClient
    from riq_pipeline.reliability import RetryingBank

    return Pipeline(repo, RetryingBank(BankClient.from_env()), MLClient.from_env(), LLMChain.from_env(), checkpointer)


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


def create_app(settings: Settings | None = None, pipeline_factory=build_pipeline,
               queue_factory=build_queue) -> FastAPI:
    settings = settings or get_settings()
    limiter = Limiter(key_func=_api_key_or_ip)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        from langgraph.checkpoint.postgres import PostgresSaver

        pool, cp_pool = make_pool(settings.app_database_url), make_checkpointer_pool(settings.app_database_url)
        pool.open(wait=True, timeout=30)
        cp_pool.open(wait=True, timeout=30)
        try:
            app.state.repo = CaseRepo(pool)
            app.state.pipeline = pipeline_factory(settings, app.state.repo, PostgresSaver(cp_pool))
            app.state.queue = queue_factory(settings)
            register_ops_gauges(app.state.repo, app.state.queue)
            yield
        finally:
            cp_pool.close()
            pool.close()

    app = FastAPI(title="ResolveIQ Gateway", version="0.1.0", lifespan=lifespan,
                  description="Complaint intake for banks, and the analyst case API. Simulated data only.")
    app.state.settings = settings
    app.state.queue = None
    app.state.limiter = limiter
    app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)
    instrument(app, "gateway-api")  # GET /metrics, request metrics, X-Correlation-ID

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
        if user is None:
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "wrong username or password")
        return Token(access_token=auth.issue_token(settings, user), role=user.role,
                     expires_in=settings.jwt_minutes * 60)

    @app.get("/v1/cases", response_model=list[CaseSummary])
    def list_cases(request: Request, user: Annotated[User, Depends(require_user)],
                   status_filter: Annotated[Status | None, Query(alias="status")] = None,
                   limit: Annotated[int, Query(ge=1, le=200)] = 50) -> list[dict]:
        return repo_of(request).list(status_filter, limit)

    @app.get("/v1/cases/{case_id}", response_model=CaseDetail)
    def get_case(case_id: str, request: Request, user: Annotated[User, Depends(require_user)]) -> dict:
        return _case_or_404(repo_of(request), case_id)

    @app.post("/v1/cases/{case_id}/approve", response_model=DecisionOut)
    def approve(case_id: str, request: Request, user: Annotated[User, Depends(require_user)]) -> DecisionOut:
        case = _case_or_404(repo_of(request), case_id)
        _require_status(case, {"awaiting_approval"})
        body = (case.get("draft") or {}).get("draft", {}).get("body")
        return _decide(request, case_id, {"action": "approve", "by": user.username, "body": body})

    @app.post("/v1/cases/{case_id}/edit", response_model=DecisionOut)
    def edit(case_id: str, request: Request, payload: EditIn,
             user: Annotated[User, Depends(require_user)]) -> DecisionOut:
        case = _case_or_404(repo_of(request), case_id)
        _require_status(case, {"awaiting_approval", "needs_human"})
        errors = check_edited_reply(case, payload.body)
        if errors:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, {"guardrail_errors": errors})
        return _decide(request, case_id, {"action": "edit", "by": user.username, "body": payload.body})

    @app.post("/v1/cases/{case_id}/escalate", response_model=DecisionOut)
    def escalate(case_id: str, request: Request, user: Annotated[User, Depends(require_user)],
                 payload: EscalateIn | None = None) -> DecisionOut:
        case = _case_or_404(repo_of(request), case_id)
        _require_status(case, {"awaiting_approval", "needs_human"})
        note = payload.note if payload else None
        return _decide(request, case_id, {"action": "escalate", "by": user.username, "note": note})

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

