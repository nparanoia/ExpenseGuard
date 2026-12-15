"""阶段 8：双层 PDF 20位票号兜底、可插拔存储/限流/外部 Worker 与就绪探针测试。"""

from __future__ import annotations

import base64

import pymupdf
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.enterprise.app import Settings as EnterpriseSettings
from backend.enterprise.app import create_app as create_enterprise_app
from backend.personal.app import Settings as PersonalSettings
from backend.personal.app import create_app as create_personal_app
from backend.shared.extractors import extract_voucher
from backend.shared.middleware import RateLimitMiddleware
from backend.shared.storage import LocalFileStorage
from tests.test_iteration1 import _login
from tests.test_stage4_eval import _sta_xml_bytes


class _MemoryStorage:
    backend_name = "memory"

    def __init__(self) -> None:
        self.blobs: dict[str, bytes] = {}

    def put_bytes(self, key: str, data: bytes) -> None:
        self.blobs[key] = data

    def get_bytes(self, key: str) -> bytes | None:
        return self.blobs.get(key)

    def exists(self, key: str) -> bool:
        return key in self.blobs


class _FixedCounterLimiter:
    def __init__(self, limit_override: int = 2) -> None:
        self.hits: dict[str, int] = {}
        self.limit_override = limit_override

    def check_and_hit(self, key: str, limit: int, window_seconds: int) -> tuple[bool, int]:
        del limit, window_seconds
        count = self.hits.get(key, 0) + 1
        self.hits[key] = count
        if count > self.limit_override:
            return False, 15
        return True, 0


def test_two_layer_pdf_20digit_invoice_number_fallback():
    doc = pymupdf.open()
    page = doc.new_page()
    y = 48
    for line in [
        "电子发票（普通发票）",
        "发票号码：",
        "开票日期：",
        "销售方信息",
        "名称：测试出行科技有限公司",
        "价税合计（小写） ¥37.57",
        "26119221152000939044",
    ]:
        page.insert_text((42, y), line, fontname="china-s", fontsize=11)
        y += 22
    raw = doc.tobytes()
    doc.close()

    extracted = extract_voucher(raw, filename="two_layer.pdf")
    assert extracted is not None
    assert extracted.amount == "37.57"
    assert extracted.invoice_number == "26119221152000939044"


def test_local_storage_traversal_guard_and_custom_storage_backend(tmp_path):
    store = LocalFileStorage(tmp_path / "vault")
    for bad_key in ("../secret.txt", "a/b.txt", "..", ""):
        with pytest.raises(ValueError):
            store.put_bytes(bad_key, b"x")
    store.put_bytes("abc.xml", b"<ok/>")
    assert store.exists("abc.xml") is True
    assert store.get_bytes("abc.xml") == b"<ok/>"

    # 测试通过自定义内存 StorageBackend 端到端支撑企业端上传、零信任 L1 裁定与下载
    enterprise = create_enterprise_app(
        EnterpriseSettings(
            database_url=f"sqlite:///{tmp_path / 'ent_mem.sqlite'}",
            jwt_secret="stage8-jwt-secret-change-me-32bytes",
            binding_pepper="stage8-pepper",
            demo_password="demo-pass-2026",
            demo_binding_code="stage8-bind",
            uploads_dir=str(tmp_path / "unused_uploads"),
            worker_mode="external",
            rate_limit_per_min=0,
        )
    )
    mem = _MemoryStorage()
    enterprise.state.storage = mem

    from backend.enterprise import service as ent_service

    xml_raw = _sta_xml_bytes(eiid="26318888777766665555", amount="120.00", seller="澄川餐馆")
    with TestClient(enterprise) as client:
        with enterprise.state.factory() as db:
            up = ent_service.save_upload(
                db,
                "E012",
                "lunch.xml",
                base64.b64encode(xml_raw).decode(),
                storage=mem,
            )
            assert up["id"] in mem.blobs
            assert not (tmp_path / "unused_uploads" / up["id"]).exists()

            payload, _ = ent_service.submit_claim(
                db,
                enterprise.state.company,
                employee_id="E012",
                channel="FORM",
                reason="自定义存储后端测试",
                raw_lines=[
                    ent_service.LineInput(
                        amount="120.00",
                        spent_date="2026-03-18",
                        category="餐饮",
                        quantity=1,
                        merchant="澄川餐馆",
                        description="工作餐",
                        city="上海",
                        no_invoice=False,
                        explanation="",
                        invoice_code="",
                        invoice_number="",
                        item_name="餐饮服务",
                        file_id=up["id"],
                    )
                ],
                storage=mem,
            )
            assert payload["lines"][0]["primary_voucher"]["trust"] == "L1"
            assert payload["lines"][0]["primary_voucher"]["invoice_number"] == "26318888777766665555"

        _ = _login(client, "e012@example.com")


def test_worker_mode_and_readiness_probes(tmp_path):
    ent_ext = create_enterprise_app(
        EnterpriseSettings(
            database_url=f"sqlite:///{tmp_path / 'ent_ext.sqlite'}",
            jwt_secret="stage8-jwt-secret-change-me-32bytes",
            binding_pepper="stage8-pepper",
            demo_password="demo-pass-2026",
            demo_binding_code="stage8-bind",
            uploads_dir=str(tmp_path / "up_ext"),
            worker_mode="external",
            rate_limit_per_min=0,
        )
    )
    personal = create_personal_app(
        PersonalSettings(
            database_url=f"sqlite:///{tmp_path / 'per.sqlite'}",
            jwt_secret="stage8-per-jwt-secret-32bytes-min",
            personal_secret="stage8-per-secret",
            enterprise_base_url="http://127.0.0.1:8002",
            demo_password="demo-pass-2026",
            demo_binding_code="stage8-bind",
            allow_private_urls=True,
            uploads_dir=str(tmp_path / "up_per"),
            rate_limit_per_min=0,
        )
    )

    with TestClient(ent_ext) as ce:
        assert getattr(ent_ext.state, "worker_thread", None) is None
        assert ce.get("/api/health").json() == {"ok": True, "service": "enterprise", "worker_mode": "external"}
        rdy = ce.get("/api/ready")
        assert rdy.status_code == 200
        rdy_body = rdy.json()
        for key, val in {"ok": True, "db": "ok", "storage": "local", "worker_mode": "external"}.items():
            assert rdy_body.get(key) == val
        assert "cache" in rdy_body
        assert "circuit_breakers" in rdy_body

    with TestClient(personal) as cp:
        assert cp.get("/api/health").json() == {"ok": True, "service": "personal"}
        prdy = cp.get("/api/ready")
        assert prdy.status_code == 200
        assert prdy.json() == {"ok": True, "db": "ok"}


def test_pluggable_rate_limit_backend():
    mini = FastAPI()

    @mini.post("/ping")
    def ping():
        return {"ok": True}

    mini.add_middleware(
        RateLimitMiddleware,
        limit=2,
        window_seconds=60,
        protected_routes={("POST", "/ping")},
        backend=_FixedCounterLimiter(2),
    )
    with TestClient(mini) as cli:
        assert cli.post("/ping").status_code == 200
        assert cli.post("/ping").status_code == 200
        blocked = cli.post("/ping")
        assert blocked.status_code == 429
        assert blocked.headers["retry-after"] == "15"
