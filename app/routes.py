"""HTML 页面路由与图片媒体路由（PRG + 服务端渲染）。"""
from __future__ import annotations

import logging

from flask import (
    Blueprint, abort, flash, redirect, render_template, request,
    send_file, url_for,
)

from . import services as svc
from .db import get_db
from .imaging import PngError

bp = Blueprint("web", __name__)
logger = logging.getLogger("pickup.web")


def _redirect_back(default_endpoint: str = "web.index"):
    return redirect(request.referrer or url_for(default_endpoint))


# ---------------------------------------------------------------------------
# 健康检查
# ---------------------------------------------------------------------------

@bp.get("/healthz")
def healthz():
    db = get_db()
    db.execute("SELECT 1").fetchone()
    return {"ok": True, "service": "stopmotion-pickup"}


# ---------------------------------------------------------------------------
# 单镜头补拍页
# ---------------------------------------------------------------------------

@bp.get("/")
def index():
    db = get_db()
    frame_views = [svc.frame_view(r) for r in svc.list_frames(db)]
    orders = svc.list_orders(db)
    return render_template(
        "index.html",
        frame_views=frame_views,
        player_frames=frame_views,
        order_count=len(orders),
    )


@bp.post("/frames/add")
def frames_add():
    files = [f for f in request.files.getlist("images") if f and f.filename]
    if not files:
        flash("请先选择至少一个 PNG 文件。", "error")
        return _redirect_back()
    uploads = [(f.filename or "frame.png", f.read()) for f in files]
    try:
        added = svc.add_frames(get_db(), uploads)
        flash(f"已上传 {len(added)} 张 PNG 画格，按选择顺序排到镜头末尾。", "success")
    except PngError as exc:
        logger.warning("PNG 上传被拒：%s", exc)
        flash(f"上传失败：{exc}", "error")
    except Exception as exc:  # noqa: BLE001
        logger.exception("add frames failed")
        flash(f"上传失败：{exc}", "error")
    return _redirect_back()


@bp.post("/frames/<frame_id>/move")
def frame_move(frame_id: str):
    direction = request.form.get("dir", "right")
    delta = -1 if direction in ("left", "-1", "prev", "up") else 1
    try:
        svc.move_frame(get_db(), frame_id, delta)
    except LookupError:
        abort(404)
    return _redirect_back()


@bp.post("/frames/reorder")
def frames_reorder():
    ids = request.form.getlist("frame_ids")
    try:
        svc.reorder_frames(get_db(), ids)
        flash("画格顺序已更新。", "success")
    except ValueError as exc:
        flash(str(exc), "error")
    return redirect(url_for("web.index"))


@bp.post("/frames/<frame_id>/replace")
def frame_replace(frame_id: str):
    upload = request.files.get("image")
    if upload is None or not upload.filename:
        flash("请选择要替换成的 PNG 文件。", "error")
        return _redirect_back()
    try:
        svc.replace_frame_image(get_db(), frame_id, upload.filename, upload.read())
        flash("该格照片已更换。若它属于未确认的补拍单，查单时会标出此变化。", "success")
    except PngError as exc:
        flash(f"替换失败：{exc}", "error")
    except LookupError:
        abort(404)
    return _redirect_back()


@bp.post("/frames/<frame_id>/delete")
def frame_delete(frame_id: str):
    try:
        svc.delete_frame(get_db(), frame_id)
        flash("画格已删除，其余画格已重新排序。相关补拍单会在核对时标出冲突。", "success")
    except LookupError:
        abort(404)
    return _redirect_back()


# ---------------------------------------------------------------------------
# 补拍单
# ---------------------------------------------------------------------------

@bp.post("/orders/create")
def order_create():
    frame_ids = request.form.getlist("frame_ids")
    name = request.form.get("name", "")
    try:
        order_id = svc.create_order(get_db(), name, frame_ids)
    except ValueError as exc:
        flash(str(exc), "error")
        return redirect(url_for("web.index"))
    flash("补拍单已建立：目标格与紧邻前后格的开单照片均已留存。", "success")
    return redirect(url_for("web.order_detail", order_id=order_id))


@bp.get("/orders")
def order_list():
    return render_template("orders.html", orders=svc.list_orders(get_db()))


@bp.get("/orders/<order_id>")
def order_detail(order_id: str):
    detail = svc.build_order_detail(get_db(), order_id)
    if detail is None:
        abort(404)
    player_frames = [svc.frame_view(r) for r in svc.list_frames(get_db())]
    return render_template(
        "order_detail.html",
        d=detail,
        ev=detail["evaluation"],
        player_frames=player_frames,
        confirm_conflicts=None,
    )


@bp.post("/orders/<order_id>/items/<item_id>/upload")
def item_upload(order_id: str, item_id: str):
    upload = request.files.get("photo")
    if upload is None or not upload.filename:
        flash("请选择该格的补拍 PNG 照片。", "error")
        return redirect(url_for("web.order_detail", order_id=order_id) + f"#item-{item_id}")
    try:
        svc.upload_reshoot(get_db(), order_id, item_id, upload.filename, upload.read())
        flash("补拍照片已上传；逐格收齐后即可确认。", "success")
    except PngError as exc:
        flash(f"补拍照片上传失败：{exc}", "error")
    except svc.OrderConfirmed as exc:
        flash(str(exc), "error")
    except LookupError:
        abort(404)
    return redirect(url_for("web.order_detail", order_id=order_id) + f"#item-{item_id}")


@bp.post("/orders/<order_id>/confirm")
def order_confirm(order_id: str):
    db = get_db()
    try:
        result = svc.confirm_order(db, order_id)
    except LookupError:
        abort(404)

    if result["ok"]:
        flash(
            f"整单核对通过：{len(result['applied'])} 个目标格已一起替换为补拍照片，"
            "邻格与画格顺序保持原样。",
            "success",
        )
        return redirect(url_for("web.order_detail", order_id=order_id))

    if result["code"] == "not_ready":
        names = "、".join(f"第{m['seq']}格" for m in result.get("missing", []))
        flash(f"还有补拍照片未收齐（{names}），全部上传后才能确认。", "error")
        return redirect(url_for("web.order_detail", order_id=order_id))

    # code == conflict：不做任何替换，直接渲染冲突报告（HTTP 409）
    detail = svc.build_order_detail(db, order_id)
    player_frames = [svc.frame_view(r) for r in svc.list_frames(db)]
    return render_template(
        "order_detail.html",
        d=detail,
        ev=detail["evaluation"],
        player_frames=player_frames,
        confirm_conflicts=result["conflicts"],
    ), 409


@bp.post("/orders/<order_id>/delete")
def order_delete(order_id: str):
    try:
        svc.delete_order(get_db(), order_id)
        flash("补拍单及其留存照片已删除；当前镜头未受影响。", "success")
    except LookupError:
        abort(404)
    return redirect(url_for("web.order_list"))


# ---------------------------------------------------------------------------
# 图片媒体（路径全部来自数据库，且文件由本应用写入）
# ---------------------------------------------------------------------------

@bp.get("/media/frame/<frame_id>")
def media_frame(frame_id: str):
    row = svc.get_frame(get_db(), frame_id)
    if row is None:
        abort(404)
    return send_file(row["image_path"], mimetype="image/png", conditional=True)


@bp.get("/media/item/<item_id>/target")
def media_item_target(item_id: str):
    row = get_db().execute(
        "SELECT target_snapshot_path FROM order_items WHERE id = ?", (item_id,)
    ).fetchone()
    if row is None:
        abort(404)
    return send_file(row["target_snapshot_path"], mimetype="image/png", conditional=True)


@bp.get("/media/item/<item_id>/reshoot")
def media_item_reshoot(item_id: str):
    row = get_db().execute(
        "SELECT replacement_path FROM order_items WHERE id = ?", (item_id,)
    ).fetchone()
    if row is None or not row["replacement_path"]:
        abort(404)
    return send_file(row["replacement_path"], mimetype="image/png", conditional=True)


@bp.get("/media/ref/<ref_id>/snapshot")
def media_ref_snapshot(ref_id: str):
    row = get_db().execute(
        "SELECT snapshot_path FROM order_refs WHERE id = ?", (ref_id,)
    ).fetchone()
    if row is None or not row["snapshot_path"]:
        abort(404)
    return send_file(row["snapshot_path"], mimetype="image/png", conditional=True)
