"""共用静态前端 SPA 托管工具（无业务依赖，路径遍历防护）。"""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse


def register_spa(app: FastAPI, *, dist_dir: Path, fallback_index: Path) -> None:
    """挂载 `/` 与 `/assets/{asset_path}`；若尚未构建 dist/ 则平滑回退 fallback_index。"""
    assets_root = (dist_dir / "assets").resolve()

    @app.get("/")
    def index():
        built = dist_dir / "index.html"
        return FileResponse(built if built.is_file() else fallback_index)

    @app.get("/assets/{asset_path:path}")
    def assets(asset_path: str):
        if not assets_root.is_dir():
            raise HTTPException(status_code=404, detail="Not Found")
        target = (assets_root / asset_path).resolve()
        if not target.is_relative_to(assets_root) or not target.is_file():
            raise HTTPException(status_code=404, detail="Not Found")
        return FileResponse(target)
