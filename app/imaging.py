"""PNG 校验与哈希。

只接受真正的 PNG：检查文件签名与 IHDR 尺寸，并用 Pillow 做一次完整校验。
上传的原始字节原样落盘，保证画面与哈希都可追溯。
"""
from __future__ import annotations

import hashlib
import io
import struct

from PIL import Image

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


class PngError(ValueError):
    """上传内容不是合法 PNG。"""


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def parse_png_size(data: bytes) -> tuple[int, int]:
    if len(data) < 24 or data[:8] != PNG_SIGNATURE:
        raise PngError("文件头不是 PNG 签名")
    # 8 字节签名 + 4 字节长度 + 4 字节 "IHDR" + 4 宽 + 4 高
    if data[12:16] != b"IHDR":
        raise PngError("PNG 缺少 IHDR 数据块")
    width, height = struct.unpack(">II", data[16:24])
    if width <= 0 or height <= 0 or width > 20000 or height > 20000:
        raise PngError(f"PNG 尺寸异常：{width}x{height}")
    return width, height


def validate_png(data: bytes, max_bytes: int | None = None) -> tuple[int, int]:
    if not data:
        raise PngError("文件为空")
    if max_bytes is not None and len(data) > max_bytes:
        raise PngError(f"图片过大（{len(data) // 1024 // 1024}MB），上限 {max_bytes // 1024 // 1024}MB")
    width, height = parse_png_size(data)
    try:
        image = Image.open(io.BytesIO(data))
        if getattr(image, "format", None) != "PNG":
            raise PngError("文件内容声明的格式不是 PNG")
        image.verify()
    except PngError:
        raise
    except Exception as exc:  # Pillow 对损坏文件抛出各种异常
        raise PngError(f"PNG 已损坏或无法解码：{exc}") from exc
    return width, height


def safe_filename(name: str, default: str = "frame.png", limit: int = 120) -> str:
    """去掉路径与危险字符，保留中文文件名。"""
    name = (name or "").replace("\\", "/").split("/")[-1].strip()
    name = "".join(ch for ch in name if ch not in ("\x00",) and ord(ch) >= 32)
    if not name:
        name = default
    if len(name) > limit:
        stem, dot, ext = name.rpartition(".")
        if dot:
            name = f"{stem[: limit - len(ext) - 1]}.{ext[:10]}"
        else:
            name = name[:limit]
    return name
