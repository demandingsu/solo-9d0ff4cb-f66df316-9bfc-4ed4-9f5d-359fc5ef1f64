"""小工具：时间、ID、原子写文件。"""
from __future__ import annotations

import os
import uuid
from datetime import datetime, timezone
from pathlib import Path


def now_iso() -> str:
    """UTC ISO8601 秒级时间戳。"""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def save_bytes(path: Path, data: bytes) -> Path:
    """先写临时文件再 os.replace，避免读到半张图。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp-{uuid.uuid4().hex[:8]}")
    try:
        tmp.write_bytes(data)
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass
    return path


def read_bytes(path: str | Path) -> bytes:
    return Path(path).read_bytes()


def short_sha(sha: str, n: int = 10) -> str:
    return (sha or "")[:n]
