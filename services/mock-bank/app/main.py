"""Mock core-banking API. Simulated data only; every endpoint is read-only (GET)."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import psycopg
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from psycopg_pool import ConnectionPool, PoolTimeout

from app.config import Settings, get_settings
from app.db import make_pool
from app.models import Account, Customer, Health, Loan, Transaction, TransactionPage
from app.webhooks import router as webhook_router

TXN_COLUMNS = (
    "id, txn_ref, account_id, loan_id, channel, direction, amount, status, "
    "counterparty, description, created_at"
)


def _pool(request: Request) -> ConnectionPool:
    return request.app.state.pool


def create_app(settings: Settings | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        cfg = settings or get_settings()
        app.state.pool = make_pool(cfg.database_url, cfg.schema)
        app.state.pool.open(wait=False)
        try:
            yield
        finally:
            app.state.pool.close()

    app = FastAPI(
        title="ResolveIQ Mock Bank",
        description="Simulated core-banking data for ResolveIQ. Read-only. Not real customers.",
        version="0.1.0",
        lifespan=lifespan,
    )
    app.include_router(webhook_router)

    @app.get("/health", response_model=Health)
    def health(request: Request) -> Health | JSONResponse:
        try:
            with _pool(request).connection(timeout=2) as conn:
                conn.execute("SELECT 1")
        except (psycopg.Error, PoolTimeout):
            return JSONResponse(status_code=503, content={"status": "degraded", "db": "down"})
        return Health(status="ok", db="ok")

    @app.get("/customers/{customer_id}", response_model=Customer)
    def get_customer(customer_id: int, request: Request) -> Customer:
        with _pool(request).connection() as conn:
            row = conn.execute("SELECT * FROM customers WHERE id = %s", (customer_id,)).fetchone()
            if row is None:
                raise HTTPException(status_code=404, detail="customer not found")
            accounts = conn.execute(
                "SELECT * FROM accounts WHERE customer_id = %s ORDER BY id", (customer_id,)
            ).fetchall()
            loans = conn.execute(
                "SELECT * FROM loans WHERE customer_id = %s ORDER BY id", (customer_id,)
            ).fetchall()
        return Customer(
            **row,
            accounts=[Account(**a) for a in accounts],
            loans=[Loan(**loan) for loan in loans],
        )

    @app.get("/accounts/{account_id}/transactions", response_model=TransactionPage)
    def list_transactions(
        account_id: int,
        request: Request,
        limit: int = Query(50, ge=1, le=500),
        offset: int = Query(0, ge=0),
    ) -> TransactionPage:
        with _pool(request).connection() as conn:
            exists = conn.execute("SELECT 1 FROM accounts WHERE id = %s", (account_id,)).fetchone()
            if exists is None:
                raise HTTPException(status_code=404, detail="account not found")
            total = conn.execute(
                "SELECT count(*) AS n FROM transactions WHERE account_id = %s", (account_id,)
            ).fetchone()["n"]
            rows = conn.execute(
                f"SELECT {TXN_COLUMNS} FROM transactions WHERE account_id = %s "
                "ORDER BY created_at DESC, id DESC LIMIT %s OFFSET %s",
                (account_id, limit, offset),
            ).fetchall()
        return TransactionPage(
            account_id=account_id, total=total, limit=limit, offset=offset,
            items=[Transaction(**r) for r in rows],
        )

    @app.get("/transactions/{txn_ref}", response_model=Transaction)
    def get_transaction(txn_ref: str, request: Request) -> Transaction:
        with _pool(request).connection() as conn:
            row = conn.execute(
                f"SELECT {TXN_COLUMNS} FROM transactions WHERE txn_ref = %s", (txn_ref,)
            ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="transaction not found")
        return Transaction(**row)

    return app


app = create_app()
