"""JSON API：与 HTML 路由共用 services 层，便于脚本化自测与外部集成。"""
from __future__ import annotations

import functools

from flask import Blueprint, jsonify, request

from . import services as svc
from .db import get_db
from .imaging import PngError

bp = Blueprint("api", __name__, url_prefix="/api")


def api_endpoint(fn):
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except PngError as exc:
            return jsonify(error=f"PNG 校验失败：{exc}"), 400
        except ValueError as exc:
            return jsonify(error=str(exc)), 400
        except LookupError as exc:
            return jsonify(error=str(exc)), 404
        except svc.MoveConflict as exc:
            return jsonify(error=str(exc), code="move_conflict",
                           frames=[svc.frame_view(r) for r in svc.list_frames(get_db())]), 409
        except svc.OrderConfirmed as exc:
            return jsonify(error=str(exc)), 409

    return wrapper


def _uploads_from_request(field: str = "images"):
    files = [f for f in request.files.getlist(field) if f and f.filename]
    return [(f.filename or "frame.png", f.read()) for f in files]


@bp.get("/health")
def health():
    get_db().execute("SELECT 1").fetchone()
    return jsonify(ok=True)


@bp.get("/state")
@api_endpoint
def state():
    db = get_db()
    return jsonify(
        frames=[svc.frame_view(r) for r in svc.list_frames(db)],
        orders=svc.list_orders(db),
    )


# ---------------- 画格 ----------------

@bp.post("/frames")
@api_endpoint
def frames_add():
    uploads = _uploads_from_request("images")
    if not uploads:
        return jsonify(error="缺少 images 文件字段"), 400
    added = svc.add_frames(get_db(), uploads)
    return jsonify(frames=added), 201


@bp.post("/frames/reorder")
@api_endpoint
def frames_reorder():
    payload = request.get_json(silent=True) or {}
    ids = payload.get("ids") or []
    if not isinstance(ids, list) or not all(isinstance(x, str) for x in ids):
        return jsonify(error="请求体需要 {\"ids\": [frame_id, ...]}"), 400
    frames = svc.reorder_frames(get_db(), ids)
    return jsonify(frames=frames)


def _optional_anchor(payload: dict, key: str):
    """落点邻格：JSON null 或缺省表示该侧留空（拖到首/尾）。"""
    value = payload.get(key, None)
    if value is None:
        return None
    if not isinstance(value, str) or not value:
        raise ValueError(f"字段 {key} 必须是画格 ID 或 null")
    return value


@bp.post("/frames/move-local")
@api_endpoint
def frames_move_local():
    """镜头页拖拽专用：只提交被拖格与落点左右两格 ID（首尾一侧传 null）。

    请求体：{"frame_id": "f_...", "left_id": "f_..." | null, "right_id": "f_..." | null}
    冲突（被拖格已删 / 落点失效）返回 409，并带回服务端最新格序供网页恢复。
    """
    payload = request.get_json(silent=True) or {}
    frame_id = payload.get("frame_id")
    if not isinstance(frame_id, str) or not frame_id:
        return jsonify(error="请求体需要 {\"frame_id\": ..., \"left_id\": ..., \"right_id\": ...}"), 400
    try:
        left_id = _optional_anchor(payload, "left_id")
        right_id = _optional_anchor(payload, "right_id")
    except ValueError as exc:
        return jsonify(error=str(exc)), 400
    result = svc.move_frame_local(get_db(), frame_id, left_id, right_id)
    return jsonify(result)


@bp.post("/frames/<frame_id>/move")
@api_endpoint
def frame_move(frame_id: str):
    payload = request.get_json(silent=True) or {}
    direction = payload.get("dir", 1)
    if isinstance(direction, str):
        delta = -1 if direction in ("left", "prev") else 1
    else:
        delta = -1 if int(direction) < 0 else 1
    frames = svc.move_frame(get_db(), frame_id, delta)
    return jsonify(frames=frames)


@bp.post("/frames/<frame_id>/replace")
@api_endpoint
def frame_replace(frame_id: str):
    upload = request.files.get("image")
    if upload is None or not upload.filename:
        return jsonify(error="缺少 image 文件字段"), 400
    view = svc.replace_frame_image(get_db(), frame_id, upload.filename, upload.read())
    return jsonify(frame=view)


@bp.delete("/frames/<frame_id>")
@api_endpoint
def frame_delete(frame_id: str):
    svc.delete_frame(get_db(), frame_id)
    return jsonify(ok=True)


# ---------------- 补拍单 ----------------

@bp.get("/orders")
@api_endpoint
def order_list():
    return jsonify(orders=svc.list_orders(get_db()))


@bp.post("/orders")
@api_endpoint
def order_create():
    payload = request.get_json(silent=True) or {}
    frame_ids = payload.get("frame_ids") or []
    if not isinstance(frame_ids, list) or not all(isinstance(x, str) for x in frame_ids):
        return jsonify(error="请求体需要 {\"frame_ids\": [frame_id, ...]}"), 400
    order_id = svc.create_order(get_db(), payload.get("name"), frame_ids)
    return jsonify(svc.build_order_detail(get_db(), order_id)), 201


@bp.get("/orders/<order_id>")
@api_endpoint
def order_detail(order_id: str):
    detail = svc.build_order_detail(get_db(), order_id)
    if detail is None:
        return jsonify(error="补拍单不存在"), 404
    return jsonify(detail)


@bp.post("/orders/<order_id>/items/<item_id>/upload")
@api_endpoint
def item_upload(order_id: str, item_id: str):
    upload = request.files.get("photo")
    if upload is None or not upload.filename:
        return jsonify(error="缺少 photo 文件字段"), 400
    svc.upload_reshoot(get_db(), order_id, item_id, upload.filename, upload.read())
    return jsonify(svc.build_order_detail(get_db(), order_id))


@bp.post("/orders/<order_id>/confirm")
@api_endpoint
def order_confirm(order_id: str):
    result = svc.confirm_order(get_db(), order_id)
    if result["ok"]:
        return jsonify(result)
    if result["code"] == "not_ready":
        return jsonify(result), 400
    if result["code"] == "already_confirmed":
        return jsonify(result), 409
    return jsonify(result), 409  # conflict


@bp.delete("/orders/<order_id>")
@api_endpoint
def order_delete(order_id: str):
    svc.delete_order(get_db(), order_id)
    return jsonify(ok=True)
