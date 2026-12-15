"""个人账本 API。上报只把选中条目的副本推给企业端。"""

from __future__ import annotations

import base64
import json
import os
import uuid
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path

import httpx
from fastapi import Depends, FastAPI, Header, Response
from pydantic import BaseModel, Field
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from backend.personal.models import Base, Binding, Endpoint, LedgerItem, LoginGuard, RefreshToken, Report, User
from backend.personal.security import (
    decode_token,
    decrypt_code,
    encode_token,
    encrypt_code,
    hash_password,
    verify_password,
)
from backend.shared.categories import CATEGORIES
from backend.shared.db import make_engine, session_factory
from backend.shared.extractors import VoucherExtractorError, detect_media_type, extract_voucher
from backend.shared.intake_schema import IntakeSubmissionRequest
from backend.shared.lockout import ensure_guard, locked_message, record_failure, record_success
from backend.shared.metrics import METRICS, get_trace_id
from backend.shared.middleware import (
    ObservabilityMiddleware,
    RateLimitMiddleware,
    SecurityHeadersMiddleware,
    paginate,
)
from backend.shared.money import format_yuan, parse_yuan
from backend.shared.spa import register_spa
from backend.shared.ssrf import SSRFError, origin_of, validate_enterprise_url
from backend.shared.tokens import issue_refresh_token, revoke_refresh_token, rotate_refresh_token

ROOT = Path(__file__).resolve().parents[2]
PAGE = ROOT / "frontend" / "personal" / "index.html"
OPEN = {"rejected", "draft"}
SOURCE_LABELS = {
    "manual": "手填",
    "ocr": "识票",
    "einvoice": "数电归集",
    "payment": "企业支付",
    "travel": "商旅",
}
IMPORTS = (
    (
        "einvoice",
        "数电归集",
        (
            {
                "amount": "76.00",
                "spent_date": "2026-03-11",
                "category": "餐饮",
                "merchant": "澄川食堂",
                "note": "数电发票归集",
                "city": "上海",
                "invoice_number": "88007011",
                "item_name": "餐饮服务",
            },
        ),
    ),
    (
        "payment",
        "企业支付",
        (
            {
                "amount": "42.00",
                "spent_date": "2026-03-12",
                "category": "交通",
                "merchant": "地铁",
                "note": "企业支付夹具",
                "city": "上海",
                "invoice_number": "88007012",
                "item_name": "交通服务",
            },
        ),
    ),
    (
        "travel",
        "商旅",
        (
            {
                "amount": "360.00",
                "spent_date": "2026-03-08",
                "category": "住宿",
                "merchant": "江湾酒店",
                "note": "商旅订单夹具",
                "city": "上海",
                "invoice_number": "88007013",
                "item_name": "住宿",
            },
        ),
    ),
)


def _trust_for(source: str) -> str:
    if source in {"einvoice", "payment", "travel"}:
        return "L1"
    if source == "ocr":
        return "L2"
    return "L3"


@dataclass
class Settings:
    database_url: str
    jwt_secret: str
    personal_secret: str
    enterprise_base_url: str
    demo_password: str
    demo_binding_code: str
    allow_private_urls: bool = False
    uploads_dir: str = ""
    redis_url: str = ""
    rate_limit_per_min: int = 60


def settings_from_env() -> Settings:
    from backend.shared.env import load_local_env

    load_local_env()
    return Settings(
        database_url=os.environ.get("PERSONAL_DATABASE_URL", "sqlite:///./data/personal.sqlite"),
        jwt_secret=os.environ.get("PERSONAL_JWT_SECRET") or os.environ.get("JWT_SECRET") or "dev-personal-jwt-secret-change-me-32b",
        personal_secret=os.environ.get("PERSONAL_SECRET", "dev-personal-secret"),
        enterprise_base_url=os.environ.get("ENTERPRISE_BASE_URL", "http://127.0.0.1:8002"),
        demo_password=os.environ.get("DEMO_PASSWORD", "demo-pass-2026"),
        demo_binding_code=os.environ.get("DEMO_BINDING_CODE", "dev-bind-E012"),
        allow_private_urls=os.environ.get("ALLOW_PRIVATE_ENTERPRISE_URL", "0") == "1",
        uploads_dir=os.environ.get("PERSONAL_UPLOADS_DIR", ""),
        redis_url=(os.environ.get("REDIS_URL") or "").strip(),
        rate_limit_per_min=int(os.environ.get("RATE_LIMIT_PER_MIN", "60")),
    )


class AuthBody(BaseModel):
    email: str
    password: str
    name: str = ""


class RefreshBody(BaseModel):
    refresh_token: str


class ItemBody(BaseModel):
    amount: str
    spent_date: str
    category: str
    merchant: str = ""
    note: str = ""
    city: str = "上海"
    invoice_number: str = ""
    invoice_code: str = ""
    item_name: str = ""
    source: str = "manual"
    attachment: str = ""
    attachment_filename: str = ""
    no_invoice: bool = False
    explanation: str = ""


class RecognizeBody(BaseModel):
    filename: str
    content_base64: str


class ImportBody(BaseModel):
    source: str
    confirm: bool = False


class BindingBody(BaseModel):
    base_url: str
    code: str


class ReportBody(BaseModel):
    item_ids: list[str] = Field(min_length=1)
    reason: str = ""
    reason_tags: list[str] = Field(default_factory=list)
    client_name: str = ""
    reason_note: str = ""
    resume_report_id: str = ""


class EndpointBody(BaseModel):
    name: str
    base_url: str
    code: str
    confirm: bool = False


class ActivateBody(BaseModel):
    confirm: bool = False


def _httpx_sender(base_url: str, code: str, payload: dict, idempotency_key: str):
    headers = {"Authorization": f"Bearer {code}", "Idempotency-Key": idempotency_key}
    trace_id = get_trace_id()
    if trace_id:
        headers["X-Trace-Id"] = trace_id
    with httpx.Client(base_url=base_url, timeout=30) as client:
        response = client.post(
            "/api/intake/submissions",
            json=payload,
            headers=headers,
        )
    try:
        body = response.json()
    except json.JSONDecodeError:
        body = {"detail": "企业端返回了无法读取的内容"}
    return response.status_code, body


def _httpx_status(base_url: str, code: str, claim_id: str):
    headers = {"Authorization": f"Bearer {code}"}
    trace_id = get_trace_id()
    if trace_id:
        headers["X-Trace-Id"] = trace_id
    with httpx.Client(base_url=base_url, timeout=30) as client:
        response = client.get(
            f"/api/intake/submissions/{claim_id}",
            headers=headers,
        )
    try:
        body = response.json()
    except json.JSONDecodeError:
        body = {"detail": "企业端返回了无法读取的内容"}
    return response.status_code, body


def _httpx_file_uploader(base_url: str, code: str, filename: str, content_base64: str):
    headers = {"Authorization": f"Bearer {code}"}
    trace_id = get_trace_id()
    if trace_id:
        headers["X-Trace-Id"] = trace_id
    with httpx.Client(base_url=base_url, timeout=30) as client:
        response = client.post(
            "/api/intake/files",
            json={"filename": filename, "content_base64": content_base64},
            headers=headers,
        )
    try:
        body = response.json()
    except json.JSONDecodeError:
        body = {"detail": "企业端返回了无法读取的内容"}
    return response.status_code, body


def create_app(
    settings: Settings | None = None,
    sender=None,
    status_reader=None,
    url_resolver=None,
    file_uploader=None,
) -> FastAPI:
    settings = settings or settings_from_env()
    engine = make_engine(settings.database_url)
    factory = session_factory(engine)
    default_origin = origin_of(settings.enterprise_base_url)
    trusted_origins = {default_origin} if default_origin else set()
    uploads_dir = Path(settings.uploads_dir) if settings.uploads_dir else ROOT / "data" / "personal-uploads"

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        from backend.shared.schema import ensure_columns, schema_advisory_lock

        with schema_advisory_lock(engine):
            Base.metadata.create_all(engine)
            ensure_columns(
                engine,
                [
                    ("ledger_items", "invoice_code", "TEXT DEFAULT ''"),
                    ("ledger_items", "trust", "TEXT DEFAULT 'L3'"),
                    ("ledger_items", "source", "TEXT DEFAULT 'manual'"),
                    ("ledger_items", "attachment", "TEXT DEFAULT ''"),
                    ("ledger_items", "attachment_filename", "TEXT DEFAULT ''"),
                    ("ledger_items", "no_invoice", "INTEGER DEFAULT 0"),
                    ("ledger_items", "explanation", "TEXT DEFAULT ''"),
                    ("reports", "endpoint_id", "TEXT"),
                ],
            )
            db = factory()
            try:
                _seed_demo(db, settings)
            finally:
                db.close()
        yield

    app = FastAPI(title="ExpenseGuard 个人账本", lifespan=lifespan)
    app.add_middleware(
        RateLimitMiddleware,
        limit=settings.rate_limit_per_min,
        window_seconds=60,
        protected_routes={
            ("POST", "/api/auth/login"),
            ("POST", "/api/auth/register"),
            ("POST", "/api/auth/refresh"),
        },
        redis_url=settings.redis_url,
    )
    app.add_middleware(SecurityHeadersMiddleware)
    app.add_middleware(ObservabilityMiddleware, service_name="personal")
    app.state.factory = factory
    app.state.sender = sender or _httpx_sender
    app.state.status_reader = status_reader or _httpx_status
    app.state.file_uploader = file_uploader or _httpx_file_uploader

    def _validate_url(url: str) -> str:
        try:
            return validate_enterprise_url(
                url,
                allow_private=settings.allow_private_urls,
                trusted_origins=trusted_origins,
                resolver=url_resolver,
            )
        except SSRFError as exc:
            raise _http(400, str(exc)) from exc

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
        user = db.get(User, user_id) if user_id else None
        if user is None:
            raise _http(401, "请先登录")
        return user

    register_spa(app, dist_dir=ROOT / "frontend" / "personal" / "dist", fallback_index=PAGE)

    @app.get("/api/health")
    def health():
        return {"ok": True, "service": "personal"}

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
        return {"ok": True, "db": "ok"}

    @app.post("/api/auth/register")
    def register(body: AuthBody, db: Session = Depends(get_db)):
        email = body.email.strip().lower()
        local, sep, domain = email.partition("@")
        if not sep or not local or not domain or " " in email:
            raise _http(400, "请填写有效邮箱")
        if len(body.password) < 8:
            raise _http(400, "密码至少 8 位")
        if db.scalars(select(User).where(User.email == email)).first():
            raise _http(409, "这个邮箱已经注册")
        user = User(id=str(uuid.uuid4()), email=email, password_hash=hash_password(body.password), name=body.name or email)
        db.add(user)
        refresh = issue_refresh_token(db, RefreshToken, user.id)
        db.commit()
        return {
            "token": encode_token(user.id, settings.jwt_secret),
            "refresh_token": refresh,
            "email": user.email,
        }

    @app.post("/api/auth/login")
    def login(body: AuthBody, db: Session = Depends(get_db)):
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
        return {
            "token": encode_token(user.id, settings.jwt_secret),
            "refresh_token": refresh,
            "email": user.email,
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

    @app.get("/api/ledger")
    def ledger(
        response: Response,
        limit: int = 100,
        offset: int = 0,
        user: User = Depends(current_user),
        db: Session = Depends(get_db),
    ):
        rows = db.scalars(select(LedgerItem).where(LedgerItem.user_id == user.id)).all()
        page, total = paginate([_item_body(row) for row in rows], limit, offset)
        response.headers["X-Total-Count"] = str(total)
        return page

    @app.post("/api/ledger")
    def add_item(body: ItemBody, user: User = Depends(current_user), db: Session = Depends(get_db)):
        try:
            fen = parse_yuan(body.amount)
        except ValueError as exc:
            raise _http(400, str(exc)) from exc
        if fen <= 0:
            raise _http(400, "金额要大于 0")
        item = LedgerItem(
            id=str(uuid.uuid4()),
            user_id=user.id,
            amount_fen=fen,
            spent_date=body.spent_date,
            category=body.category,
            merchant=body.merchant,
            note=body.note,
            city=body.city or "上海",
            invoice_number=body.invoice_number,
            invoice_code=body.invoice_code,
            item_name=body.item_name,
            trust=_trust_for(body.source),
            source=body.source if body.source in {"manual", "ocr", "einvoice", "payment", "travel"} else "manual",
            attachment=body.attachment,
            attachment_filename=body.attachment_filename,
            no_invoice=body.no_invoice,
            explanation=body.explanation,
            locked=False,
        )
        db.add(item)
        db.commit()
        return _item_body(item)

    @app.put("/api/ledger/{item_id}")
    def edit_item(item_id: str, body: ItemBody, user: User = Depends(current_user), db: Session = Depends(get_db)):
        item = db.get(LedgerItem, item_id)
        if item is None or item.user_id != user.id:
            raise _http(404, "找不到这条账本")
        if item.locked:
            raise _http(409, "这条正在报销，不能修改")
        try:
            fen = parse_yuan(body.amount)
        except ValueError as exc:
            raise _http(400, str(exc)) from exc
        if fen <= 0:
            raise _http(400, "金额要大于 0")
        item.amount_fen = fen
        item.spent_date = body.spent_date
        item.category = body.category
        item.merchant = body.merchant
        item.note = body.note
        item.city = body.city or "上海"
        item.invoice_number = body.invoice_number
        item.invoice_code = body.invoice_code
        item.item_name = body.item_name
        if body.attachment:
            item.attachment = body.attachment
            item.attachment_filename = body.attachment_filename
        item.no_invoice = body.no_invoice
        item.explanation = body.explanation
        db.commit()
        return _item_body(item)

    @app.post("/api/ledger/recognize")
    def recognize(body: RecognizeBody, user: User = Depends(current_user)):
        del user
        try:
            raw = base64.b64decode(body.content_base64, validate=True)
        except Exception as exc:
            raise _http(400, "文件内容无法读取") from exc
        if not raw or len(raw) > 10 * 1024 * 1024:
            raise _http(400, "文件不能为空，且不超过 10MB")
        try:
            media = detect_media_type(body.filename, raw)
            extracted = extract_voucher(raw, media_type=media, filename=body.filename) if media else None
        except VoucherExtractorError as exc:
            raise _http(400, str(exc)) from exc
        if media is None:
            raise _http(400, "只接受 XML / OFD / PDF / 图片或文本凭证")
        file_id = str(uuid.uuid4())
        uploads_dir.mkdir(parents=True, exist_ok=True)
        (uploads_dir / file_id).write_bytes(raw)
        fields = (
            extracted.to_recognize_fields()
            if extracted is not None
            else {
                "amount": "",
                "spent_date": "",
                "merchant": "",
                "invoice_code": "",
                "invoice_number": "",
                "item_name": "",
                "travel_route": "",
            }
        )
        has_values = any(fields.values())
        if extracted is not None and has_values:
            message = f"已从 {extracted.format.upper()} 自动提取票面字段（{extracted.extractor}），请核对后入账。"
        else:
            message = "未能自动识别票面，请手填。文件已保留，确认后按上传的票据入库。"
        return {
            "attachment": file_id,
            "filename": body.filename,
            "media_type": media,
            "trust": extracted.trust if extracted is not None else "L2",
            "confidence": extracted.confidence if extracted is not None else "none",
            "extractor": extracted.extractor if extracted is not None else "",
            "message": message,
            "fields": fields,
        }

    @app.get("/api/imports")
    def import_sources(user: User = Depends(current_user)):
        del user
        return [{"source": key, "label": label} for key, label, _items in IMPORTS]

    @app.post("/api/imports")
    def import_items(body: ImportBody, user: User = Depends(current_user), db: Session = Depends(get_db)):
        if not body.confirm:
            raise _http(400, "请确认导入")
        chosen = next((items for key, _label, items in IMPORTS if key == body.source), None)
        if chosen is None:
            raise _http(404, "没有这个导入来源")
        existing = {
            item.invoice_number
            for item in db.scalars(select(LedgerItem).where(LedgerItem.user_id == user.id)).all()
        }
        created = []
        for spec in chosen:
            if spec["invoice_number"] in existing:
                continue
            item = LedgerItem(
                id=str(uuid.uuid4()),
                user_id=user.id,
                amount_fen=parse_yuan(spec["amount"]),
                spent_date=spec["spent_date"],
                category=spec["category"],
                merchant=spec["merchant"],
                note=spec["note"],
                city=spec["city"],
                invoice_number=spec["invoice_number"],
                invoice_code="033002600111",
                item_name=spec["item_name"],
                trust="L1",
                source=body.source,
                locked=False,
            )
            db.add(item)
            created.append(item)
        db.commit()
        return [_item_body(item) for item in created]

    @app.put("/api/binding")
    def save_binding(body: BindingBody, user: User = Depends(current_user), db: Session = Depends(get_db)):
        cleaned_url = _validate_url(body.base_url)
        row = db.get(Binding, user.id)
        encrypted = encrypt_code(body.code.strip(), settings.personal_secret)
        if row is None:
            row = Binding(user_id=user.id, base_url=cleaned_url, code_encrypted=encrypted)
            db.add(row)
        else:
            row.base_url = cleaned_url
            row.code_encrypted = encrypted
        for ep in db.scalars(select(Endpoint).where(Endpoint.user_id == user.id, Endpoint.active.is_(True))).all():
            ep.active = False
        db.commit()
        return {"saved": True, "base_url": row.base_url}

    @app.get("/api/endpoints")
    def list_endpoints(user: User = Depends(current_user), db: Session = Depends(get_db)):
        binding = db.get(Binding, user.id)
        rows = db.scalars(select(Endpoint).where(Endpoint.user_id == user.id)).all()
        body = []
        if binding is not None and not any(row.active for row in rows):
            code = decrypt_code(binding.code_encrypted, settings.personal_secret)
            body.append(
                {
                    "id": "default",
                    "name": "当前绑定",
                    "base_url": binding.base_url,
                    "code_last4": code[-4:],
                    "active": True,
                }
            )
        for row in rows:
            code = decrypt_code(row.code_encrypted, settings.personal_secret)
            body.append(
                {
                    "id": row.id,
                    "name": row.name,
                    "base_url": row.base_url,
                    "code_last4": code[-4:],
                    "active": row.active,
                }
            )
        return body

    @app.post("/api/endpoints")
    def add_endpoint(body: EndpointBody, user: User = Depends(current_user), db: Session = Depends(get_db)):
        if not body.confirm:
            raise _http(400, "请确认添加这个上报端点")
        if not body.name.strip() or not body.base_url.strip() or not body.code.strip():
            raise _http(400, "请填写名称、地址和绑定码")
        cleaned_url = _validate_url(body.base_url)
        for row in db.scalars(select(Endpoint).where(Endpoint.user_id == user.id)).all():
            row.active = False
        created = Endpoint(
            id=str(uuid.uuid4()),
            user_id=user.id,
            name=body.name.strip(),
            base_url=cleaned_url,
            code_encrypted=encrypt_code(body.code.strip(), settings.personal_secret),
            active=True,
        )
        db.add(created)
        db.commit()
        return {"id": created.id, "active": True, "code_last4": body.code.strip()[-4:]}

    @app.post("/api/endpoints/{endpoint_id}/activate")
    def activate_endpoint(
        endpoint_id: str,
        body: ActivateBody,
        user: User = Depends(current_user),
        db: Session = Depends(get_db),
    ):
        if not body.confirm:
            raise _http(400, "请确认切换上报端点")
        row = db.get(Endpoint, endpoint_id)
        if row is None or row.user_id != user.id:
            raise _http(404, "找不到这个上报端点")
        for item in db.scalars(select(Endpoint).where(Endpoint.user_id == user.id)).all():
            item.active = item.id == row.id
        db.commit()
        return {"id": row.id, "active": True}

    @app.post("/api/reports")
    def report(body: ReportBody, user: User = Depends(current_user), db: Session = Depends(get_db)):
        clean_tags = [str(tag).strip() for tag in body.reason_tags if str(tag).strip()]
        if not body.reason.strip() and not clean_tags:
            raise _http(400, "请填写事由或选择事由标签")
        target = _report_target(db, user.id, settings.personal_secret)
        if target is None:
            raise _http(400, "请先保存公司绑定码")
        endpoint_id, base_url, code = target
        base_url = _validate_url(base_url)
        items = db.scalars(select(LedgerItem).where(LedgerItem.user_id == user.id, LedgerItem.id.in_(body.item_ids))).all()
        if len(items) != len(set(body.item_ids)):
            raise _http(404, "有条目不在你的账本里")
        if any(item.locked for item in items):
            raise _http(409, "有条目正在报销，不能再次上报")
        if any(item.category not in CATEGORIES for item in items):
            raise _http(400, "生活开支不能上报给公司")
        resume = None
        if body.resume_report_id:
            resume = db.get(Report, body.resume_report_id)
            if resume is None or resume.user_id != user.id:
                raise _http(404, "找不到这次上报")
            if resume.status not in OPEN:
                raise _http(409, "这张单还在处理，不能再次上报")
            report_id = resume.id
            idempotency_key = report_id + "-" + uuid.uuid4().hex[:8]
        else:
            report_id = str(uuid.uuid4())
            idempotency_key = report_id
        enterprise_file_ids: dict[str, str] = {}
        for item in items:
            if not item.attachment:
                continue
            path = uploads_dir / item.attachment
            if not path.is_file():
                continue
            b64 = base64.b64encode(path.read_bytes()).decode()
            fname = item.attachment_filename or f"{item.id}.bin"
            try:
                up_status, up_body = app.state.file_uploader(base_url, code, fname, b64)
            except httpx.HTTPError as exc:
                raise _http(502, "企业端暂时连不上") from exc
            if up_status >= 400:
                detail = up_body.get("detail", "附件上传未被接受") if isinstance(up_body, dict) else "附件上传未被接受"
                raise _http(up_status, detail)
            enterprise_file_ids[item.id] = up_body.get("id", "")
        display_reason = body.reason.strip() or "、".join(clean_tags)
        payload = IntakeSubmissionRequest.model_validate(
            {
                "external_ref": report_id,
                "reason": body.reason.strip(),
                "reason_tags": clean_tags,
                "client_name": body.client_name.strip(),
                "reason_note": body.reason_note.strip(),
                "lines": [_line_payload(item, file_id=enterprise_file_ids.get(item.id, "")) for item in items],
            }
        ).model_dump()
        try:
            status_code, result = app.state.sender(base_url, code, payload, idempotency_key)
        except httpx.HTTPError as exc:
            raise _http(502, "企业端暂时连不上") from exc
        if status_code >= 400:
            detail = result.get("detail", "上报没有被接受") if isinstance(result, dict) else "上报没有被接受"
            raise _http(status_code, detail)
        status = result.get("status", "")
        locked = status not in OPEN
        for item in items:
            item.locked = locked
            item.claim_id = result.get("id")
        if resume is None:
            db.add(
                Report(
                    id=report_id,
                    user_id=user.id,
                    endpoint_id=endpoint_id,
                    claim_id=result.get("id"),
                    status=status,
                    reason=display_reason,
                    detail=json.dumps(result, ensure_ascii=False),
                )
            )
        else:
            resume.endpoint_id = endpoint_id
            resume.claim_id = result.get("id") or resume.claim_id
            resume.status = status
            resume.reason = display_reason
            resume.detail = json.dumps(result, ensure_ascii=False)
        db.commit()
        return {"report_id": report_id, "locked": locked, "enterprise": result}

    @app.get("/api/reports")
    def reports(
        response: Response,
        limit: int = 100,
        offset: int = 0,
        user: User = Depends(current_user),
        db: Session = Depends(get_db),
    ):
        rows = db.scalars(select(Report).where(Report.user_id == user.id)).all()
        body = []
        for row in rows:
            detail = json.loads(row.detail or "{}")
            if not isinstance(detail, dict):
                detail = {}
            body.append(
                {
                    "report_id": row.id,
                    "claim_id": row.claim_id,
                    "status": row.status,
                    "reason": row.reason,
                    "reject_reason": detail.get("reject_reason") or "",
                    "summary": detail.get("summary") or "",
                }
            )
        page, total = paginate(body, limit, offset)
        response.headers["X-Total-Count"] = str(total)
        return page

    @app.get("/api/reports/{report_id}")
    def report_status(report_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
        row = db.get(Report, report_id)
        if row is None or row.user_id != user.id or not row.claim_id:
            raise _http(404, "找不到这次上报")
        target = _target_for_endpoint(db, user.id, row.endpoint_id, settings.personal_secret)
        if target is None:
            raise _http(400, "请先保存公司绑定码")
        base_url, code = target
        base_url = _validate_url(base_url)
        try:
            status_code, result = app.state.status_reader(base_url, code, row.claim_id)
        except httpx.HTTPError as exc:
            raise _http(502, "企业端暂时连不上") from exc
        if status_code >= 400:
            detail = result.get("detail", "暂时读不到调查结果") if isinstance(result, dict) else "暂时读不到调查结果"
            raise _http(status_code, detail)
        row.status = result.get("status", row.status)
        row.detail = json.dumps(result, ensure_ascii=False)
        for item in db.scalars(
            select(LedgerItem).where(LedgerItem.user_id == user.id, LedgerItem.claim_id == row.claim_id)
        ).all():
            item.locked = row.status not in OPEN
        db.commit()
        return result

    return app


def _report_target(db: Session, user_id: str, secret: str) -> tuple[str, str, str] | None:
    active = db.scalars(select(Endpoint).where(Endpoint.user_id == user_id, Endpoint.active.is_(True))).first()
    if active is not None:
        return active.id, active.base_url, decrypt_code(active.code_encrypted, secret)
    binding = db.get(Binding, user_id)
    if binding is None:
        return None
    return "default", binding.base_url, decrypt_code(binding.code_encrypted, secret)


def _target_for_endpoint(
    db: Session,
    user_id: str,
    endpoint_id: str | None,
    secret: str,
) -> tuple[str, str] | None:
    if endpoint_id == "default":
        binding = db.get(Binding, user_id)
        if binding is not None:
            return binding.base_url, decrypt_code(binding.code_encrypted, secret)
    elif endpoint_id:
        ep = db.get(Endpoint, endpoint_id)
        if ep is not None and ep.user_id == user_id:
            return ep.base_url, decrypt_code(ep.code_encrypted, secret)
    fallback = _report_target(db, user_id, secret)
    if fallback is None:
        return None
    return fallback[1], fallback[2]


def _seed_demo(db: Session, settings: Settings) -> None:
    if db.scalars(select(User).where(User.email == "personal@example.com")).first():
        return
    user = User(
        id=str(uuid.uuid4()),
        email="personal@example.com",
        password_hash=hash_password(settings.demo_password),
        name="演示个人",
    )
    db.add(user)
    db.add(
        Binding(
            user_id=user.id,
            base_url=settings.enterprise_base_url.rstrip("/"),
            code_encrypted=encrypt_code(settings.demo_binding_code, settings.personal_secret),
        )
    )
    db.add(
        LedgerItem(
            id=str(uuid.uuid4()),
            user_id=user.id,
            amount_fen=8000,
            spent_date="2026-03-02",
            category="餐饮",
            merchant="星海餐厅",
            note="工作餐",
            city="上海",
            invoice_number="88001001",
            item_name="餐饮服务",
            locked=False,
        )
    )
    db.add(
        LedgerItem(
            id=str(uuid.uuid4()),
            user_id=user.id,
            amount_fen=8650,
            spent_date="2026-03-06",
            category="生活",
            merchant="超市",
            note="个人超市，不报销",
            city="上海",
            invoice_number="",
            item_name="",
            locked=False,
        )
    )
    db.commit()


def _item_body(item: LedgerItem) -> dict:
    return {
        "id": item.id,
        "amount": format_yuan(item.amount_fen),
        "spent_date": item.spent_date,
        "category": item.category,
        "merchant": item.merchant,
        "note": item.note,
        "city": item.city,
        "invoice_number": item.invoice_number,
        "invoice_code": item.invoice_code or "",
        "item_name": item.item_name,
        "trust": item.trust or "L3",
        "source": item.source or "manual",
        "source_label": SOURCE_LABELS.get(item.source or "manual", "手填"),
        "attachment": item.attachment or "",
        "attachment_filename": item.attachment_filename or "",
        "no_invoice": bool(item.no_invoice),
        "explanation": item.explanation or "",
        "locked": item.locked,
        "claim_id": item.claim_id,
        "reportable": item.category in CATEGORIES and not item.locked,
    }


def _line_payload(item: LedgerItem, *, file_id: str = "") -> dict:
    return {
        "amount": format_yuan(item.amount_fen),
        "spent_date": item.spent_date,
        "category": item.category,
        "quantity": 1,
        "merchant": item.merchant,
        "description": item.note,
        "city": item.city,
        "no_invoice": bool(item.no_invoice),
        "explanation": item.explanation or "",
        "invoice_code": item.invoice_code or ("033002600111" if item.invoice_number else ""),
        "invoice_number": item.invoice_number,
        "item_name": item.item_name,
        "source_item_id": item.id,
        "file_id": file_id,
    }


def _http(status_code: int, detail: str):
    from fastapi import HTTPException

    return HTTPException(status_code=status_code, detail=detail)


app = create_app()
