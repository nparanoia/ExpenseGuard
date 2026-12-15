"""企业审核 API 和页面。"""

from __future__ import annotations

import asyncio
import json
import os
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path

from fastapi import Depends, FastAPI, Header, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from backend.enterprise.agents.event_bus import AGENT_EVENT_BUS, format_sse
from backend.enterprise.company_data import employee_map, load_company
from backend.enterprise.db import make_engine, session_factory
from backend.enterprise.memory import list_episodic_memories, seed_episodic_memories
from backend.enterprise.models import Acknowledgement, Base, Claim, LoginGuard, RefreshToken, User
from backend.shared.cache import build_cache
from backend.shared.circuit_breaker import all_breaker_snapshots
from backend.shared.intake_schema import IntakeLine, IntakeSubmissionRequest
from backend.shared.lockout import ensure_guard, locked_message, record_failure, record_success
from backend.shared.metrics import METRICS
from backend.shared.middleware import (
    ObservabilityMiddleware,
    RateLimitMiddleware,
    SecurityHeadersMiddleware,
    paginate,
)
from backend.shared.schema import ensure_columns, ensure_indexes, schema_advisory_lock
from backend.shared.spa import register_spa
from backend.shared.storage import build_storage
from backend.shared.tokens import issue_refresh_token, revoke_refresh_token, rotate_refresh_token
from backend.enterprise.policy import (
    PolicyError,
    db_people_map,
    effective_company,
    public_policy,
    read_delegates,
    write_delegates,
    write_policy,
)
from backend.enterprise.seed import ensure_auditor, seed, seed_org
from backend.enterprise.security import decode_token, encode_token, verify_password
from backend.enterprise.service import (
    UPLOADS,
    LineInput,
    ServiceError,
    adapter_flags,
    backfill_claim_indexes,
    can_read_claim,
    claim_body,
    claim_versions,
    decide_claim,
    clear_lockout,
    create_user,
    export_approved,
    finance_queue,
    find_binding,
    issue_binding,
    list_audit_logs,
    list_binding_codes,
    list_users,
    no_invoice_quota,
    preview_claim,
    read_upload_bytes,
    reply_claim,
    resolve_approvers,
    revoke_binding,
    save_draft,
    save_upload,
    search_claims_page,
    set_adapter,
    spend_summary,
    submit_claim,
    withdraw_claim,
)

ROOT = Path(__file__).resolve().parents[2]
PAGE = ROOT / "frontend" / "enterprise" / "index.html"


@dataclass
class Settings:
    database_url: str
    jwt_secret: str
    binding_pepper: str
    demo_password: str
    demo_binding_code: str
    uploads_dir: str = ""
    worker_max_workers: int = 4
    worker_lease_seconds: int = 90
    worker_mode: str = "embedded"
    storage_backend: str = "local"
    redis_url: str = ""
    rate_limit_per_min: int = 60


def settings_from_env() -> Settings:
    from backend.shared.env import load_local_env

    load_local_env()
    return Settings(
        database_url=os.environ.get("ENTERPRISE_DATABASE_URL", "sqlite:///./data/enterprise.sqlite"),
        jwt_secret=os.environ.get("ENTERPRISE_JWT_SECRET") or os.environ.get("JWT_SECRET") or "dev-jwt-secret-change-me-32b",
        binding_pepper=os.environ.get("BINDING_PEPPER", "dev-binding-pepper"),
        demo_password=os.environ.get("DEMO_PASSWORD", "demo-pass-2026"),
        demo_binding_code=os.environ.get("DEMO_BINDING_CODE", "dev-bind-E012"),
        uploads_dir=os.environ.get("ENTERPRISE_UPLOADS_DIR", ""),
        worker_max_workers=int(os.environ.get("WORKER_MAX_WORKERS", "4")),
        worker_lease_seconds=int(os.environ.get("WORKER_LEASE_SECONDS", "90")),
        worker_mode=(os.environ.get("WORKER_MODE") or "embedded").strip().lower(),
        storage_backend=(os.environ.get("STORAGE_BACKEND") or "local").strip().lower(),
        redis_url=(os.environ.get("REDIS_URL") or "").strip(),
        rate_limit_per_min=int(os.environ.get("RATE_LIMIT_PER_MIN", "60")),
    )


class LoginBody(BaseModel):
    email: str
    password: str


class RefreshBody(BaseModel):
    refresh_token: str


LineBody = IntakeLine


class SubmitBody(BaseModel):
    reason: str = ""
    reason_tags: list[str] = Field(default_factory=list)
    client_name: str = ""
    reason_note: str = ""
    lines: list[IntakeLine] = Field(min_length=1)


IntakeBody = IntakeSubmissionRequest


class DecisionBody(BaseModel):
    decision: str
    reason: str = ""
    version: int
    confirm: bool = False


class ConfirmBody(BaseModel):
    confirm: bool = False


class ReplyBody(BaseModel):
    text: str = ""
    confirm: bool = False


class BindingIssueBody(BaseModel):
    employee_id: str
    confirm: bool = False


class DraftBody(SubmitBody):
    claim_id: str = ""


class FileBody(BaseModel):
    filename: str
    content_base64: str


class UserBody(BaseModel):
    email: str
    name: str = ""
    password: str
    employee_id: str = ""
    roles: list[str] = Field(default_factory=list)
    confirm: bool = False


class DelegateBody(BaseModel):
    level1: str
    finance: str
    finance_delegate: str
    confirm: bool = False


class UnlockBody(BaseModel):
    email: str
    confirm: bool = False


class AdapterBody(BaseModel):
    enabled: bool
    confirm: bool = False


class PolicyBody(BaseModel):
    confirm: bool = False
    standards: dict
    no_invoice: dict
    rules: dict


class FinanceAskBody(BaseModel):
    question: str
    department_id: str = ""
    month: str = ""
    history: list[dict[str, str]] = Field(default_factory=list)


class BatchAuditBody(BaseModel):
    month: str = ""


def _line(body: LineBody) -> LineInput:
    return LineInput(**body.model_dump())


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or settings_from_env()
    company = load_company()
    people = employee_map(company)
    engine = make_engine(settings.database_url)
    factory = session_factory(engine)
    uploads_dir = Path(settings.uploads_dir) if settings.uploads_dir else UPLOADS
    storage = build_storage(uploads_dir, settings.storage_backend)
    cache = build_cache(settings.redis_url, name="enterprise")
    if (settings.redis_url or "").strip():
        AGENT_EVENT_BUS.configure_redis(settings.redis_url)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        with schema_advisory_lock(engine):
            Base.metadata.create_all(engine)
            ensure_columns(
                engine,
                [
                    ("claims", "reject_reason", "TEXT DEFAULT ''"),
                    ("claims", "investigation_rounds", "INTEGER DEFAULT 0"),
                    ("claims", "trace_id", "TEXT"),
                    ("claims", "tool_trace_json", "TEXT DEFAULT '[]'"),
                    ("claims", "department_id", "TEXT DEFAULT ''"),
                    ("claims", "spend_month", "TEXT DEFAULT ''"),
                    ("claims", "min_spent_date", "TEXT DEFAULT ''"),
                    ("claims", "max_spent_date", "TEXT DEFAULT ''"),
                    ("claims", "search_text", "TEXT DEFAULT ''"),
                    ("claim_versions", "trace_id", "TEXT"),
                    ("claim_versions", "tool_trace_json", "TEXT DEFAULT '[]'"),
                    ("risk_jobs", "version", "INTEGER DEFAULT 1"),
                    ("risk_jobs", "locked_by", "TEXT"),
                    ("risk_jobs", "locked_at", "TEXT"),
                    ("risk_jobs", "attempts", "INTEGER DEFAULT 0"),
                    ("risk_jobs", "max_attempts", "INTEGER DEFAULT 3"),
                    ("risk_jobs", "last_error", "TEXT DEFAULT ''"),
                    ("risk_jobs", "created_at", "TEXT DEFAULT ''"),
                    ("risk_jobs", "updated_at", "TEXT DEFAULT ''"),
                    ("stored_files", "claim_id", "TEXT"),
                ],
            )
            ensure_indexes(
                engine,
                [
                    "CREATE INDEX IF NOT EXISTS ix_claims_department_id ON claims (department_id)",
                    "CREATE INDEX IF NOT EXISTS ix_claims_spend_month ON claims (spend_month)",
                    "CREATE INDEX IF NOT EXISTS ix_claims_emp_status_created ON claims (employee_id, status, created_at)",
                    "CREATE INDEX IF NOT EXISTS ix_claims_dept_month_status ON claims (department_id, spend_month, status)",
                    "CREATE INDEX IF NOT EXISTS ix_claims_status_risk_created ON claims (status, risk, created_at)",
                    "CREATE INDEX IF NOT EXISTS ix_claims_created_id ON claims (created_at, id)",
                    "CREATE INDEX IF NOT EXISTS ix_claim_lines_dept_cmonth_status_cat ON claim_lines (department_id, claim_month, claim_status, category)",
                    "CREATE INDEX IF NOT EXISTS ix_claim_lines_emp_noinv_date_status ON claim_lines (employee_id, no_invoice, spent_date, claim_status)",
                    "CREATE INDEX IF NOT EXISTS ix_claim_lines_claim_smonth ON claim_lines (claim_id, spend_month)",
                    "CREATE INDEX IF NOT EXISTS ix_episodic_dept_cat_created ON episodic_memories (department_id, category, created_at)",
                ],
            )
            db = factory()
            try:
                seed(
                    db,
                    company,
                    password=settings.demo_password,
                    pepper=settings.binding_pepper,
                    binding_code=settings.demo_binding_code,
                )
                seed_org(db, company)
                ensure_auditor(db, settings.demo_password)
                backfill_claim_indexes(db, db_people_map(db, people, cache=cache))
                seed_episodic_memories(db)
            finally:
                db.close()
        from backend.enterprise.worker import start_worker, stop_worker

        if settings.worker_mode != "external":
            start_worker(
                app,
                factory,
                company,
                max_workers=settings.worker_max_workers,
                lease_seconds=settings.worker_lease_seconds,
                cache=cache,
            )
        yield
        if settings.worker_mode != "external":
            stop_worker(app)

    app = FastAPI(title="ExpenseGuard 企业端", lifespan=lifespan)
    app.add_middleware(
        RateLimitMiddleware,
        limit=settings.rate_limit_per_min,
        window_seconds=60,
        protected_routes={
            ("POST", "/api/auth/login"),
            ("POST", "/api/auth/refresh"),
            ("POST", "/api/intake/submissions"),
            ("POST", "/api/intake/files"),
        },
        redis_url=settings.redis_url,
    )
    app.add_middleware(SecurityHeadersMiddleware)
    app.add_middleware(ObservabilityMiddleware, service_name="enterprise")
    app.state.settings = settings
    app.state.company = company
    app.state.people = people
    app.state.factory = factory
    app.state.storage = storage
    app.state.cache = cache

    def get_db():
        db = factory()
        try:
            yield db
        finally:
            db.close()

    def current_user(authorization: str | None = Header(default=None), db: Session = Depends(get_db)) -> User:
        if not authorization or not authorization.startswith("Bearer "):
            raise _http(401, "请先登录")
        user_id = decode_token(authorization.removeprefix("Bearer ").strip(), settings.jwt_secret)
        if not user_id:
            raise _http(401, "登录已过期")
        user = db.get(User, user_id)
        if user is None:
            raise _http(401, "请先登录")
        return user

    register_spa(app, dist_dir=ROOT / "frontend" / "enterprise" / "dist", fallback_index=PAGE)

    @app.get("/api/health")
    def health():
        return {"ok": True, "service": "enterprise", "worker_mode": settings.worker_mode}

    @app.get("/metrics")
    def metrics():
        return Response(
            content=METRICS.render_prometheus(),
            media_type="text/plain; version=0.0.4; charset=utf-8",
        )

    @app.get("/api/ready")
    def ready(db: Session = Depends(get_db)):
        try:
            db.execute(text("SELECT 1"))
        except Exception as exc:
            raise _http(503, f"数据库未就绪: {type(exc).__name__}") from exc
        return {
            "ok": True,
            "db": "ok",
            "storage": storage.backend_name,
            "worker_mode": settings.worker_mode,
            "cache": cache.stats(),
            "circuit_breakers": all_breaker_snapshots(),
        }

    @app.post("/api/auth/login")
    def login(body: LoginBody, db: Session = Depends(get_db)):
        email = body.email.strip().lower()
        guard = ensure_guard(db, LoginGuard, email)
        message = locked_message(guard)
        if message:
            db.commit()
            raise _http(401, message)
        user = db.scalars(select(User).where(User.email == email)).first()
        if user is None or not verify_password(body.password, user.password_hash):
            record_failure(guard)
            db.commit()
            raise _http(401, "邮箱或密码不正确")
        record_success(guard)
        refresh = issue_refresh_token(db, RefreshToken, user.id)
        db.commit()
        profile = _profile(user, db_people_map(db, people, cache=cache))
        profile["acknowledged"] = db.get(Acknowledgement, user.id) is not None
        return {
            "token": encode_token(user.id, settings.jwt_secret),
            "refresh_token": refresh,
            "profile": profile,
        }

    @app.post("/api/auth/refresh")
    def refresh_auth(body: RefreshBody, db: Session = Depends(get_db)):
        rotated = rotate_refresh_token(db, RefreshToken, body.refresh_token)
        if rotated is None:
            db.commit()
            raise _http(401, "刷新令牌无效或已过期")
        user_id, new_refresh = rotated
        user = db.get(User, user_id)
        if user is None:
            db.commit()
            raise _http(401, "请先登录")
        db.commit()
        return {"token": encode_token(user.id, settings.jwt_secret), "refresh_token": new_refresh}

    @app.post("/api/auth/logout")
    def logout(body: RefreshBody, db: Session = Depends(get_db)):
        revoke_refresh_token(db, RefreshToken, body.refresh_token)
        db.commit()
        return {"ok": True}

    @app.get("/api/me")
    def me(user: User = Depends(current_user), db: Session = Depends(get_db)):
        profile = _profile(user, db_people_map(db, people, cache=cache))
        profile["acknowledged"] = db.get(Acknowledgement, user.id) is not None
        return profile

    @app.post("/api/auth/acknowledgement")
    def acknowledge(user: User = Depends(current_user), db: Session = Depends(get_db)):
        if db.get(Acknowledgement, user.id) is None:
            db.add(Acknowledgement(user_id=user.id))
            db.commit()
        return {"acknowledged": True}

    @app.get("/api/quota")
    def quota(year: str = "", user: User = Depends(current_user), db: Session = Depends(get_db)):
        if not user.employee_id:
            raise _http(403, "这个账号没有无票额度")
        return no_invoice_quota(db, effective_company(company, db, cache=cache), user.employee_id, year=year or None)

    def _require_submitter(user: User) -> str:
        roles = _roles(user)
        if "finance" in roles:
            raise _http(403, "职责分离：财务审核账号不可直接填报报销单")
        if "admin" in roles and not user.employee_id:
            raise _http(403, "管理员不能提交报销")
        if not user.employee_id:
            raise _http(403, "这个账号不能提交报销")
        return user.employee_id

    @app.post("/api/claims/drafts")
    def draft(body: DraftBody, user: User = Depends(current_user), db: Session = Depends(get_db)):
        employee_id = _require_submitter(user)
        try:
            return save_draft(
                db,
                employee_id=employee_id,
                reason=body.reason,
                raw_lines=[_line(line) for line in body.lines],
                claim_id=body.claim_id or None,
                reason_tags=body.reason_tags,
                client_name=body.client_name,
                reason_note=body.reason_note,
                uploads_dir=uploads_dir,
                storage=storage,
                cache=cache,
            )
        except ServiceError as exc:
            raise _http(exc.status_code, exc.detail) from exc

    @app.post("/api/files")
    def upload(body: FileBody, user: User = Depends(current_user), db: Session = Depends(get_db)):
        if not user.employee_id:
            raise _http(403, "这个账号不能上传附件")
        try:
            return save_upload(
                db,
                user.employee_id,
                body.filename,
                body.content_base64,
                uploads_dir=uploads_dir,
                storage=storage,
            )
        except ServiceError as exc:
            raise _http(exc.status_code, exc.detail) from exc

    @app.get("/api/files/{file_id}")
    def download_file(file_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
        try:
            stored, raw = read_upload_bytes(
                db,
                file_id,
                user,
                db_people_map(db, people, cache=cache),
                uploads_dir=uploads_dir,
                storage=storage,
            )
        except ServiceError as exc:
            raise _http(exc.status_code, exc.detail) from exc
        return Response(
            content=raw,
            media_type=stored.media_type,
            headers={"X-File-SHA256": stored.sha256},
        )

    @app.post("/api/claims/preview")
    def preview(body: SubmitBody, user: User = Depends(current_user), db: Session = Depends(get_db)):
        employee_id = _require_submitter(user)
        try:
            return preview_claim(
                db,
                effective_company(company, db, cache=cache),
                employee_id=employee_id,
                reason=body.reason,
                raw_lines=[_line(line) for line in body.lines],
                reason_tags=body.reason_tags,
                client_name=body.client_name,
                reason_note=body.reason_note,
                uploads_dir=uploads_dir,
                storage=storage,
            )
        except ServiceError as exc:
            raise _http(exc.status_code, exc.detail) from exc

    @app.post("/api/claims")
    def create_claim(body: SubmitBody, user: User = Depends(current_user), db: Session = Depends(get_db)):
        employee_id = _require_submitter(user)
        try:
            payload, status = submit_claim(
                db,
                effective_company(company, db, cache=cache),
                employee_id=employee_id,
                channel="FORM",
                reason=body.reason,
                raw_lines=[_line(line) for line in body.lines],
                reason_tags=body.reason_tags,
                client_name=body.client_name,
                reason_note=body.reason_note,
                uploads_dir=uploads_dir,
                storage=storage,
                cache=cache,
            )
        except ServiceError as exc:
            raise _http(exc.status_code, exc.detail) from exc
        return _status(payload, status)

    @app.get("/api/claims")
    def my_claims(
        response: Response,
        limit: int = 100,
        offset: int = 0,
        user: User = Depends(current_user),
        db: Session = Depends(get_db),
    ):
        if not user.employee_id:
            if "audit" in _roles(user):
                raise _http(403, "审计请查看全部单据列表")
            raise _http(403, "管理员不能查看报销明细")
        clamped_limit = max(1, min(int(limit), 500))
        clamped_offset = max(0, int(offset))
        total = int(
            db.scalar(select(func.count()).select_from(Claim).where(Claim.employee_id == user.employee_id)) or 0
        )
        rows = db.scalars(
            select(Claim)
            .where(Claim.employee_id == user.employee_id)
            .order_by(Claim.created_at.desc(), Claim.id.desc())
            .offset(clamped_offset)
            .limit(clamped_limit)
        ).all()
        response.headers["X-Total-Count"] = str(total)
        return [claim_body(row) for row in rows]

    @app.get("/api/claims/search")
    def claims_search(
        response: Response,
        department_id: str = "",
        employee: str = "",
        status: str = "",
        risk: str = "",
        channel: str = "",
        month: str = "",
        since: str = "",
        until: str = "",
        q: str = "",
        min_amount: str = "",
        max_amount: str = "",
        limit: int = 50,
        offset: int = 0,
        user: User = Depends(current_user),
        db: Session = Depends(get_db),
    ):
        try:
            page, total = search_claims_page(
                db,
                user,
                db_people_map(db, people, cache=cache),
                department_id=department_id,
                employee=employee,
                status=status,
                risk=risk,
                channel=channel,
                month=month,
                since=since,
                until=until,
                q=q,
                min_amount=min_amount,
                max_amount=max_amount,
                limit=limit,
                offset=offset,
            )
        except ServiceError as exc:
            raise _http(exc.status_code, exc.detail) from exc
        response.headers["X-Total-Count"] = str(total)
        return page

    @app.get("/api/org/departments")
    def org_departments(user: User = Depends(current_user), db: Session = Depends(get_db)):
        roles = _roles(user)
        if "admin" in roles and not user.employee_id:
            raise _http(403, "管理员不能查看业务组织统计")
        people_map = db_people_map(db, people, cache=cache)
        dept_map = {
            str(p["department_id"]): str(p["department_name"])
            for p in people_map.values()
            if p.get("department_id")
        }
        if "finance" not in roles and "audit" not in roles:
            actor = people_map.get(user.employee_id or "")
            if actor and actor.get("department_id"):
                did = str(actor["department_id"])
                return [{"id": did, "name": str(actor.get("department_name") or did)}]
            return []
        return [{"id": did, "name": name} for did, name in sorted(dept_map.items())]

    @app.get("/api/claims/{claim_id}")
    def claim_detail(claim_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
        claim = db.get(Claim, claim_id)
        if claim is None:
            raise _http(404, "找不到报销单")
        if not can_read_claim(user, claim, db_people_map(db, people, cache=cache)):
            raise _http(403, "不能查看这张报销单")
        return claim_body(claim)

    @app.get("/api/claims/{claim_id}/versions")
    def claim_history_versions(claim_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
        claim = db.get(Claim, claim_id)
        if claim is None:
            raise _http(404, "找不到报销单")
        if not can_read_claim(user, claim, db_people_map(db, people, cache=cache)):
            raise _http(403, "不能查看这张报销单")
        return claim_versions(db, claim_id)

    @app.get("/api/claims/{claim_id}/stream")
    async def claim_stream(claim_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
        claim = db.get(Claim, claim_id)
        if claim is None:
            raise _http(404, "找不到报销单")
        if not can_read_claim(user, claim, db_people_map(db, people, cache=cache)):
            raise _http(403, "不能查看这张报销单")
        initial_status = claim.status
        initial_risk = claim.risk
        initial_trace = json.loads(claim.tool_trace_json or "[]")

        async def _event_stream():
            yield format_sse(
                "snapshot",
                {
                    "claim_id": claim_id,
                    "status": initial_status,
                    "risk": initial_risk,
                    "tool_trace": initial_trace,
                },
            )
            if initial_status != "checking":
                yield format_sse(
                    "completed",
                    {"claim_id": claim_id, "status": initial_status, "risk": initial_risk},
                )
                return

            async with AGENT_EVENT_BUS.subscribe(claim_id) as (replay, queue):
                seen_seq = 0
                for evt in replay:
                    seq = int(evt.get("seq") or 0)
                    if seq <= seen_seq:
                        continue
                    seen_seq = seq
                    yield format_sse(str(evt.get("event") or "message"), dict(evt.get("data") or {}), event_id=seq)
                    if evt.get("event") == "completed":
                        return

                deadline = asyncio.get_running_loop().time() + 120.0
                while asyncio.get_running_loop().time() < deadline:
                    try:
                        evt = await asyncio.wait_for(queue.get(), timeout=1.5)
                        seq = int(evt.get("seq") or 0)
                        if seq > seen_seq:
                            seen_seq = seq
                            yield format_sse(
                                str(evt.get("event") or "message"),
                                dict(evt.get("data") or {}),
                                event_id=seq,
                            )
                            if evt.get("event") == "completed":
                                return
                    except asyncio.TimeoutError:
                        with factory() as poll_db:
                            cur = poll_db.get(Claim, claim_id)
                            cur_status = cur.status if cur is not None else "missing"
                            cur_risk = cur.risk if cur is not None else None
                        if cur_status != "checking":
                            yield format_sse(
                                "completed",
                                {"claim_id": claim_id, "status": cur_status, "risk": cur_risk},
                            )
                            return
                        yield format_sse("heartbeat", {"status": "checking"})

        return StreamingResponse(
            _event_stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.get("/api/approvals")
    def approvals(
        response: Response,
        limit: int = 100,
        offset: int = 0,
        user: User = Depends(current_user),
        db: Session = Depends(get_db),
    ):
        if not user.employee_id:
            raise _http(403, "管理员不能查看报销明细")
        current_company = effective_company(company, db, cache=cache)
        rows = db.scalars(select(Claim).where(Claim.status.in_(("mgr_review", "fin_review")))).all()
        visible = []
        for claim in rows:
            resolved = resolve_approvers(claim.employee_id, current_company)
            if claim.status == "mgr_review" and resolved.get("level1") == user.employee_id:
                visible.append(claim_body(claim))
            elif claim.status == "fin_review" and resolved.get("level2") == user.employee_id:
                visible.append(claim_body(claim))
        page, total = paginate(visible, limit, offset)
        response.headers["X-Total-Count"] = str(total)
        return page

    @app.post("/api/claims/{claim_id}/submit")
    def resubmit(claim_id: str, body: SubmitBody, user: User = Depends(current_user), db: Session = Depends(get_db)):
        employee_id = _require_submitter(user)
        try:
            payload, status = submit_claim(
                db,
                effective_company(company, db, cache=cache),
                employee_id=employee_id,
                channel="FORM",
                reason=body.reason,
                raw_lines=[_line(line) for line in body.lines],
                reason_tags=body.reason_tags,
                client_name=body.client_name,
                reason_note=body.reason_note,
                claim_id=claim_id,
                uploads_dir=uploads_dir,
                storage=storage,
                cache=cache,
            )
        except ServiceError as exc:
            raise _http(exc.status_code, exc.detail) from exc
        return _status(payload, status)

    @app.post("/api/claims/{claim_id}/withdraw")
    def withdraw(claim_id: str, body: ConfirmBody, user: User = Depends(current_user), db: Session = Depends(get_db)):
        try:
            return withdraw_claim(db, claim_id, user, body.confirm, cache=cache)
        except ServiceError as exc:
            raise _http(exc.status_code, exc.detail) from exc

    @app.post("/api/claims/{claim_id}/replies")
    def reply(claim_id: str, body: ReplyBody, user: User = Depends(current_user), db: Session = Depends(get_db)):
        try:
            return reply_claim(
                db,
                claim_id,
                user,
                body.text,
                body.confirm,
                company=effective_company(company, db, cache=cache),
                cache=cache,
            )
        except ServiceError as exc:
            raise _http(exc.status_code, exc.detail) from exc

    @app.post("/api/claims/{claim_id}/decision")
    def decision(claim_id: str, body: DecisionBody, user: User = Depends(current_user), db: Session = Depends(get_db)):
        try:
            return decide_claim(
                db,
                effective_company(company, db, cache=cache),
                claim_id=claim_id,
                actor=user,
                decision=body.decision,
                reason=body.reason,
                version=body.version,
                confirm=body.confirm,
                cache=cache,
            )
        except ServiceError as exc:
            raise _http(exc.status_code, exc.detail) from exc

    @app.post("/api/intake/files")
    def intake_upload(
        body: FileBody,
        db: Session = Depends(get_db),
        authorization: str | None = Header(default=None),
    ):
        code = _bearer(authorization)
        binding = find_binding(db, code, settings.binding_pepper) if code else None
        if binding is None:
            raise _http(401, "绑定码无效或已作废")
        try:
            return save_upload(
                db,
                binding.employee_id,
                body.filename,
                body.content_base64,
                uploads_dir=uploads_dir,
                storage=storage,
            )
        except ServiceError as exc:
            raise _http(exc.status_code, exc.detail) from exc

    @app.post("/api/intake/submissions")
    def intake(
        body: IntakeBody,
        db: Session = Depends(get_db),
        authorization: str | None = Header(default=None),
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ):
        code = _bearer(authorization)
        binding = find_binding(db, code, settings.binding_pepper) if code else None
        if binding is None:
            raise _http(401, "绑定码无效或已作废")
        try:
            payload, status = submit_claim(
                db,
                effective_company(company, db, cache=cache),
                employee_id=binding.employee_id,
                channel="INTAKE",
                reason=body.reason,
                raw_lines=[_line(line) for line in body.lines],
                reason_tags=body.reason_tags,
                client_name=body.client_name,
                reason_note=body.reason_note,
                external_ref=body.external_ref,
                idempotency_key=idempotency_key,
                code_hash=binding.code_hash,
                uploads_dir=uploads_dir,
                storage=storage,
                cache=cache,
            )
        except ServiceError as exc:
            raise _http(exc.status_code, exc.detail) from exc
        return _status(payload, status)

    @app.get("/api/intake/submissions/{claim_id}")
    def intake_status(
        claim_id: str,
        db: Session = Depends(get_db),
        authorization: str | None = Header(default=None),
    ):
        code = _bearer(authorization)
        binding = find_binding(db, code, settings.binding_pepper) if code else None
        if binding is None:
            raise _http(401, "绑定码无效或已作废")
        claim = db.get(Claim, claim_id)
        if claim is None or claim.employee_id != binding.employee_id or claim.channel != "INTAKE":
            raise _http(404, "找不到这张已上报的单据")
        body = claim_body(claim)
        return {
            "id": body["id"],
            "status": body["status"],
            "version": body["version"],
            "fast_path": body["fast_path"],
            "risk": body["risk"],
            "evidence_chain": body["evidence_chain"],
            "reject_reason": body.get("reject_reason") or "",
            "summary": body.get("summary") or "",
        }

    @app.get("/api/admin/adapters")
    def list_adapters(user: User = Depends(current_user), db: Session = Depends(get_db)):
        if "admin" not in _roles(user):
            raise _http(403, "只有管理员可以查看数据源开关")
        return adapter_flags(db)

    @app.post("/api/admin/adapters/{name}")
    def update_adapter(name: str, body: AdapterBody, user: User = Depends(current_user), db: Session = Depends(get_db)):
        if "admin" not in _roles(user):
            raise _http(403, "只有管理员可以开关数据源")
        if not body.confirm:
            raise _http(400, "请确认这次切换")
        try:
            return set_adapter(db, name, body.enabled, actor=user.email)
        except ServiceError as exc:
            raise _http(exc.status_code, exc.detail) from exc

    @app.get("/api/finance/queue")
    def finance(
        response: Response,
        limit: int = 100,
        offset: int = 0,
        user: User = Depends(current_user),
        db: Session = Depends(get_db),
    ):
        if "finance" not in _roles(user):
            raise _http(403, "只有财务可以查看财务队列")
        page, total = paginate(finance_queue(db, user, effective_company(company, db, cache=cache)), limit, offset)
        response.headers["X-Total-Count"] = str(total)
        return page

    @app.get("/api/finance/summary")
    def summary(
        department_id: str = "",
        month: str = "",
        user: User = Depends(current_user),
        db: Session = Depends(get_db),
    ):
        if "finance" not in _roles(user):
            raise _http(403, "只有财务可以查看费用分布")
        try:
            return spend_summary(
                db,
                db_people_map(db, people, cache=cache),
                department_id=department_id,
                month=month,
                cache=cache,
            )
        except ServiceError as exc:
            raise _http(exc.status_code, exc.detail) from exc

    @app.get("/api/team/summary")
    def team_summary(
        month: str = "",
        user: User = Depends(current_user),
        db: Session = Depends(get_db),
    ):
        roles = _roles(user)
        if "admin" in roles or "manager" not in roles or not user.employee_id:
            raise _http(403, "只有团队负责人可以查看团队开销")
        people_map = db_people_map(db, people, cache=cache)
        actor = people_map.get(user.employee_id)
        if not actor or not actor.get("department_id"):
            raise _http(404, "未找到所属部门")
        try:
            return spend_summary(
                db,
                people_map,
                department_id=str(actor["department_id"]),
                month=month,
                cache=cache,
            )
        except ServiceError as exc:
            raise _http(exc.status_code, exc.detail) from exc

    @app.post("/api/finance/ask")
    def finance_ask(body: FinanceAskBody, user: User = Depends(current_user), db: Session = Depends(get_db)):
        from backend.enterprise.agents.analytics_agent import ask_finance_analytics

        try:
            return ask_finance_analytics(
                db,
                effective_company(company, db, cache=cache),
                db_people_map(db, people, cache=cache),
                actor=user,
                question=body.question,
                department_id=body.department_id,
                month=body.month,
                history=body.history,
                cache=cache,
            )
        except ServiceError as exc:
            raise _http(exc.status_code, exc.detail) from exc

    @app.post("/api/finance/exports")
    def export_payments(body: ConfirmBody, user: User = Depends(current_user), db: Session = Depends(get_db)):
        try:
            return export_approved(db, user, db_people_map(db, people, cache=cache), body.confirm, cache=cache)
        except ServiceError as exc:
            raise _http(exc.status_code, exc.detail) from exc

    @app.post("/api/policy/ask")
    def ask(body: ReplyBody, user: User = Depends(current_user), db: Session = Depends(get_db)):
        del user
        from backend.enterprise.policy_ask import ask_policy

        if not body.text.strip():
            raise _http(400, "请输入想查的制度问题")
        return ask_policy(body.text, effective_company(company, db, cache=cache))

    @app.get("/api/memories")
    def memories(
        department_id: str = "",
        limit: int = 50,
        user: User = Depends(current_user),
        db: Session = Depends(get_db),
    ):
        roles = _roles(user)
        if "admin" in roles:
            raise _http(403, "管理员不能查看业务判例记忆库")
        if "finance" in roles or "audit" in roles:
            target_dept = department_id
        elif "manager" in roles and user.employee_id:
            actor_person = db_people_map(db, people, cache=cache).get(user.employee_id)
            target_dept = str((actor_person or {}).get("department_id") or "__NONE__")
        else:
            raise _http(403, "只有团队负责人、财务或审计可以查看判例记忆库")
        return list_episodic_memories(db, department_id=target_dept, limit=limit)

    @app.post("/api/admin/binding-codes")
    def create_binding(body: BindingIssueBody, user: User = Depends(current_user), db: Session = Depends(get_db)):
        if "admin" not in _roles(user):
            raise _http(403, "只有管理员可以发放绑定码")
        try:
            return issue_binding(
                db,
                effective_company(company, db),
                settings.binding_pepper,
                body.employee_id,
                body.confirm,
                actor=user.email,
            )
        except ServiceError as exc:
            raise _http(exc.status_code, exc.detail) from exc

    @app.post("/api/admin/binding-codes/{binding_id}/revoke")
    def revoke(binding_id: str, body: ConfirmBody, user: User = Depends(current_user), db: Session = Depends(get_db)):
        if "admin" not in _roles(user):
            raise _http(403, "只有管理员可以作废绑定码")
        try:
            return revoke_binding(db, binding_id, body.confirm, actor=user.email)
        except ServiceError as exc:
            raise _http(exc.status_code, exc.detail) from exc

    @app.get("/api/admin/users")
    def users(
        response: Response,
        limit: int = 100,
        offset: int = 0,
        user: User = Depends(current_user),
        db: Session = Depends(get_db),
    ):
        _require_admin(user)
        page, total = paginate(list_users(db), limit, offset)
        response.headers["X-Total-Count"] = str(total)
        return page

    @app.post("/api/admin/users")
    def add_user(body: UserBody, user: User = Depends(current_user), db: Session = Depends(get_db)):
        _require_admin(user)
        if not body.confirm:
            raise _http(400, "请确认创建这个账号")
        try:
            return create_user(
                db,
                effective_company(company, db),
                email=body.email,
                name=body.name,
                password=body.password,
                employee_id=body.employee_id,
                roles=body.roles,
                actor=user.email,
            )
        except ServiceError as exc:
            raise _http(exc.status_code, exc.detail) from exc

    @app.post("/api/admin/lockouts/clear")
    def unlock(body: UnlockBody, user: User = Depends(current_user), db: Session = Depends(get_db)):
        _require_admin(user)
        if not body.confirm:
            raise _http(400, "请确认解锁")
        return clear_lockout(db, body.email, actor=user.email)

    @app.get("/api/admin/delegates")
    def delegates(user: User = Depends(current_user), db: Session = Depends(get_db)):
        _require_admin(user)
        return read_delegates(db, effective_company(company, db))

    @app.post("/api/admin/delegates")
    def update_delegates(body: DelegateBody, user: User = Depends(current_user), db: Session = Depends(get_db)):
        _require_admin(user)
        try:
            return write_delegates(db, effective_company(company, db, cache=cache), user.email, body.model_dump(), cache=cache)
        except PolicyError as exc:
            raise _http(exc.status_code, exc.detail) from exc

    @app.get("/api/admin/binding-codes")
    def bindings(
        response: Response,
        limit: int = 100,
        offset: int = 0,
        user: User = Depends(current_user),
        db: Session = Depends(get_db),
    ):
        _require_admin(user)
        page, total = paginate(list_binding_codes(db), limit, offset)
        response.headers["X-Total-Count"] = str(total)
        return page

    @app.get("/api/admin/employees")
    def employees(user: User = Depends(current_user), db: Session = Depends(get_db)):
        _require_admin(user)
        current = effective_company(company, db)
        return [
            {"id": person["id"], "name": person["name"], "department": person["department_name"], "rank": person["rank"]}
            for person in current["employees"]
        ]

    @app.get("/api/admin/policy")
    def get_policy(user: User = Depends(current_user), db: Session = Depends(get_db)):
        return public_policy(effective_company(company, db, cache=cache))

    @app.post("/api/admin/policy")
    def update_policy(body: PolicyBody, user: User = Depends(current_user), db: Session = Depends(get_db)):
        if "admin" not in _roles(user):
            raise _http(403, "只有管理员可以修改制度参数")
        try:
            return write_policy(db, company, user.email, body.model_dump(), cache=cache)
        except PolicyError as exc:
            raise _http(exc.status_code, exc.detail) from exc

    @app.get("/api/audit/claims")
    def audit_claims(
        response: Response,
        limit: int = 100,
        offset: int = 0,
        user: User = Depends(current_user),
        db: Session = Depends(get_db),
    ):
        _require_auditor(user)
        clamped_limit = max(1, min(int(limit), 500))
        clamped_offset = max(0, int(offset))
        total = int(db.scalar(select(func.count()).select_from(Claim)) or 0)
        rows = db.scalars(
            select(Claim)
            .order_by(Claim.created_at.desc(), Claim.id.desc())
            .offset(clamped_offset)
            .limit(clamped_limit)
        ).all()
        response.headers["X-Total-Count"] = str(total)
        return [claim_body(row) for row in rows]

    @app.get("/api/audit")
    def audit(
        response: Response,
        limit: int = 100,
        offset: int = 0,
        user: User = Depends(current_user),
        db: Session = Depends(get_db),
        object_id: str = "",
        actor: str = "",
        since: str = "",
        until: str = "",
    ):
        _require_log_reader(user)
        try:
            items = list_audit_logs(db, object_id=object_id, actor=actor, since=since, until=until)
        except ServiceError as exc:
            raise _http(exc.status_code, exc.detail) from exc
        page, total = paginate(items, limit, offset)
        response.headers["X-Total-Count"] = str(total)
        return page

    @app.post("/api/audit/batch-runs")
    def trigger_batch_audit(body: BatchAuditBody, user: User = Depends(current_user), db: Session = Depends(get_db)):
        from backend.enterprise.agents.batch_audit import run_batch_audit

        _require_log_reader(user)
        try:
            return run_batch_audit(
                db,
                effective_company(company, db, cache=cache),
                db_people_map(db, people, cache=cache),
                triggered_by=user.employee_id or user.email,
                month=body.month,
            )
        except ServiceError as exc:
            raise _http(exc.status_code, exc.detail) from exc

    @app.get("/api/audit/batch-runs")
    def list_batch_audits(limit: int = 20, user: User = Depends(current_user), db: Session = Depends(get_db)):
        from backend.enterprise.agents.batch_audit import list_batch_audit_reports

        _require_log_reader(user)
        return list_batch_audit_reports(db, limit=limit)

    @app.get("/api/audit/batch-runs/{report_id}")
    def get_batch_audit(report_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
        from backend.enterprise.agents.batch_audit import get_batch_audit_report

        _require_log_reader(user)
        try:
            return get_batch_audit_report(db, report_id)
        except ServiceError as exc:
            raise _http(exc.status_code, exc.detail) from exc

    return app


def _require_admin(user: User) -> None:
    if "admin" not in _roles(user):
        raise _http(403, "只有管理员可以做这项操作")


def _roles(user: User) -> set[str]:
    return set(user.roles.split(","))


def _require_log_reader(user: User) -> None:
    roles = _roles(user)
    if "admin" in roles:
        raise _http(403, "管理员不能查看业务日志明细")
    if "audit" not in roles and "finance" not in roles:
        raise _http(403, "不能查看审计记录")


def _require_auditor(user: User) -> None:
    roles = _roles(user)
    if "audit" not in roles or "admin" in roles:
        raise _http(403, "只有审计可以查看全部单据")


def _profile(user: User, people: dict) -> dict:
    person = people.get(user.employee_id or "")
    return {
        "email": user.email,
        "name": user.name,
        "employee_id": user.employee_id,
        "roles": sorted(_roles(user)),
        "department": None if person is None else person["department_name"],
    }


def _bearer(authorization: str | None) -> str:
    if not authorization or not authorization.startswith("Bearer "):
        return ""
    return authorization.removeprefix("Bearer ").strip()


def _http(status_code: int, detail: str):
    from fastapi import HTTPException

    return HTTPException(status_code=status_code, detail=detail)


def _status(payload: dict, status: int):
    from fastapi.responses import JSONResponse

    return JSONResponse(payload, status_code=status)


app = create_app()
