"""阶段 5：双独立 React/Vite 前端构建产物挂载、静态资源路由与路径遍历防护测试。"""

from __future__ import annotations

import re
from pathlib import Path

from fastapi.testclient import TestClient

from tests.test_iteration1 import _apps

ROOT = Path(__file__).resolve().parents[1]


def test_built_spa_assets_served_with_security_headers_and_traversal_guard(tmp_path):
    ent_dist = ROOT / "frontend" / "enterprise" / "dist" / "index.html"
    per_dist = ROOT / "frontend" / "personal" / "dist" / "index.html"
    assert ent_dist.is_file(), "企业端 dist/index.html 尚未构建"
    assert per_dist.is_file(), "个人端 dist/index.html 尚未构建"

    enterprise, personal = _apps(tmp_path)
    for app, expected_title in (
        (enterprise, "ExpenseGuard 企业风控审核台"),
        (personal, "个人账本 · ExpenseGuard"),
    ):
        with TestClient(app) as client:
            home = client.get("/")
            assert home.status_code == 200
            assert "text/html" in home.headers["content-type"]
            assert home.headers["x-content-type-options"] == "nosniff"
            assert home.headers["x-frame-options"] == "DENY"
            assert '<div id="root"></div>' in home.text
            assert expected_title in home.text

            match = re.search(r'src="(/assets/[^"]+\.js)"', home.text)
            assert match is not None, f"未在 index.html 中找到构建后的 JS 资源: {home.text}"
            asset_resp = client.get(match.group(1))
            assert asset_resp.status_code == 200
            assert len(asset_resp.text) > 1000

            assert client.get("/assets/missing-bundle.js").status_code == 404
            assert client.get("/assets/..%2F..%2Fbackend/enterprise/app.py").status_code == 404
