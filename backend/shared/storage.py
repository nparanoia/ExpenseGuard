"""可插拔附件存储协议（本地磁盘默认，环境变量切换 S3 / MinIO / OSS）。"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Protocol


class StorageBackend(Protocol):
    """附件二进制对象存储协议。"""

    backend_name: str

    def put_bytes(self, key: str, data: bytes) -> None:
        ...

    def get_bytes(self, key: str) -> bytes | None:
        ...

    def exists(self, key: str) -> bool:
        ...


class LocalFileStorage:
    """本地磁盘存储（带路径穿越校验）。"""

    backend_name: str = "local"

    def __init__(self, root: Path) -> None:
        self.root = root.resolve()

    def _safe_path(self, key: str) -> Path:
        clean_name = Path(key).name
        if not clean_name or clean_name in {".", ".."} or clean_name != key:
            raise ValueError("非法的附件存储键")
        target = (self.root / clean_name).resolve()
        if not target.is_relative_to(self.root):
            raise ValueError("附件路径越界")
        return target

    def put_bytes(self, key: str, data: bytes) -> None:
        target = self._safe_path(key)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)

    def get_bytes(self, key: str) -> bytes | None:
        target = self._safe_path(key)
        if not target.is_file():
            return None
        return target.read_bytes()

    def exists(self, key: str) -> bool:
        return self._safe_path(key).is_file()


class S3CompatibleStorage:
    """S3 / MinIO / 阿里云 OSS 兼容存储适配器（需按需安装 boto3）。"""

    backend_name: str = "s3"

    def __init__(
        self,
        *,
        bucket: str,
        endpoint_url: str = "",
        access_key: str = "",
        secret_key: str = "",
        region: str = "us-east-1",
        prefix: str = "uploads/",
    ) -> None:
        try:
            import boto3  # type: ignore[import-not-found]
        except ImportError as exc:
            raise RuntimeError("启用 STORAGE_BACKEND=s3 需要安装 boto3") from exc
        if not bucket.strip():
            raise RuntimeError("启用 STORAGE_BACKEND=s3 需要配置 S3_BUCKET")
        self.bucket = bucket.strip()
        self.prefix = prefix.strip("/") + "/" if prefix.strip("/") else ""
        self._bucket_ready = False
        self._client = boto3.client(
            "s3",
            endpoint_url=endpoint_url.strip() or None,
            aws_access_key_id=access_key.strip() or None,
            aws_secret_access_key=secret_key.strip() or None,
            region_name=region.strip() or "us-east-1",
        )

    def _ensure_bucket(self) -> None:
        if self._bucket_ready:
            return
        try:
            self._client.head_bucket(Bucket=self.bucket)
        except Exception:
            self._client.create_bucket(Bucket=self.bucket)
        self._bucket_ready = True

    def _full_key(self, key: str) -> str:
        clean = Path(key).name
        if not clean or clean in {".", ".."} or clean != key:
            raise ValueError("非法的附件存储键")
        return f"{self.prefix}{clean}"

    def put_bytes(self, key: str, data: bytes) -> None:
        self._ensure_bucket()
        self._client.put_object(Bucket=self.bucket, Key=self._full_key(key), Body=data)

    def get_bytes(self, key: str) -> bytes | None:
        try:
            obj = self._client.get_object(Bucket=self.bucket, Key=self._full_key(key))
            return obj["Body"].read()
        except Exception:
            return None

    def exists(self, key: str) -> bool:
        try:
            self._client.head_object(Bucket=self.bucket, Key=self._full_key(key))
            return True
        except Exception:
            return False


def build_storage(local_dir: Path, backend: str | None = None) -> StorageBackend:
    """按参数或环境变量构造存储实例；默认本地目录，zero-config 启动。"""
    chosen = (backend or os.environ.get("STORAGE_BACKEND") or "local").strip().lower()
    if chosen == "s3":
        return S3CompatibleStorage(
            bucket=os.environ.get("S3_BUCKET", ""),
            endpoint_url=os.environ.get("S3_ENDPOINT_URL", ""),
            access_key=os.environ.get("S3_ACCESS_KEY", ""),
            secret_key=os.environ.get("S3_SECRET_KEY", ""),
            region=os.environ.get("S3_REGION", "us-east-1"),
            prefix=os.environ.get("S3_PREFIX", "uploads/"),
        )
    return LocalFileStorage(local_dir)
