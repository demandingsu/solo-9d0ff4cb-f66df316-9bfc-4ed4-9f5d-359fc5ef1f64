"""单镜头补拍的全部领域逻辑。

核对规则（与需求一一对应）：
1. 开单时为每个勾选目标留存「目标原格」以及「紧邻前格 / 紧邻后格」的照片副本；
2. 查单时把快照与当前镜头逐格比对：画格 ID 还在且 sha256 未变 => 对得上；
   画格被删 => 原格缺失；同 ID 图片哈希变了 => 照片被换；
3. 位置（position）不参与比对 —— 剪辑师调序「位置挪动无妨」；
4. 逐格补拍照收齐才允许确认；
5. 确认时重新整单核对：任一冲突 => 不落任何改动，返回冲突清单；
   全部一致 => 在一个事务里把所有目标格的当前图片一起替换为补拍照，
   邻格与顺序不动。
"""
from __future__ import annotations

import json
import shutil
import sqlite3
from pathlib import Path
from typing import Any

from flask import current_app

from .imaging import PngError, safe_filename, sha256_hex, validate_png
from .util import new_id, now_iso, read_bytes, save_bytes, short_sha

ROLE_LABELS = {"prev": "紧邻前格", "next": "紧邻后格"}


class OrderConfirmed(RuntimeError):
    """订单已经确认接片，不允许再上传补拍照。"""


class MoveConflict(RuntimeError):
    """局部拖拽与保存时的最新镜头对不上（被拖格已删、落点失效），调用方应返回 409。"""


# ---------------------------------------------------------------------------
# 视图序列化（模板与 JSON API 共用）
# ---------------------------------------------------------------------------

def frame_view(row: sqlite3.Row | dict) -> dict[str, Any]:
    return {
        "id": row["id"],
        "position": row["position"],
        "name": row["orig_name"],
        "sha256": row["sha256"],
        "width": row["width"],
        "height": row["height"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "url": f"/media/frame/{row['id']}?v={short_sha(row['sha256'], 12)}",
    }


def _item_target_url(item_id: str, sha: str) -> str:
    return f"/media/item/{item_id}/target?v={short_sha(sha, 12)}"


def _item_reshoot_url(item_id: str, sha: str | None) -> str | None:
    if not sha:
        return None
    return f"/media/item/{item_id}/reshoot?v={short_sha(sha, 12)}"


def _ref_snapshot_url(ref_id: str, sha: str | None) -> str | None:
    if not sha:
        return None
    return f"/media/ref/{ref_id}/snapshot?v={short_sha(sha, 12)}"


# ---------------------------------------------------------------------------
# 当前镜头：画格增删 / 换图 / 调序
# ---------------------------------------------------------------------------

def list_frames(db: sqlite3.Connection) -> list[sqlite3.Row]:
    return db.execute("SELECT * FROM frames ORDER BY position ASC, rowid ASC").fetchall()


def get_frame(db: sqlite3.Connection, frame_id: str) -> sqlite3.Row | None:
    return db.execute("SELECT * FROM frames WHERE id = ?", (frame_id,)).fetchone()


def add_frames(db: sqlite3.Connection, uploads: list[tuple[str, bytes]]) -> list[dict[str, Any]]:
    """uploads: [(原始文件名, 文件字节), ...]，按顺序追加到镜头末尾。"""
    frames_dir: Path = current_app.config["FRAMES_DIR"]
    max_row = db.execute("SELECT COALESCE(MAX(position), -1) AS m FROM frames").fetchone()
    next_position = int(max_row["m"]) + 1
    ts = now_iso()
    added: list[dict[str, Any]] = []

    for filename, data in uploads:
        width, height = validate_png(data, current_app.config["MAX_UPLOAD_BYTES"])
        digest = sha256_hex(data)
        frame_id = new_id("f")
        dest = frames_dir / frame_id / f"{short_sha(digest, 12)}_{new_id('x')[-8:]}.png"
        save_bytes(dest, data)
        db.execute(
            """INSERT INTO frames
               (id, position, orig_name, image_path, sha256, width, height, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (frame_id, next_position, safe_filename(filename), str(dest), digest,
             width, height, ts, ts),
        )
        next_position += 1
        added.append(frame_view(db.execute("SELECT * FROM frames WHERE id=?", (frame_id,)).fetchone()))

    db.commit()
    return added


def replace_frame_image(db: sqlite3.Connection, frame_id: str, filename: str, data: bytes) -> dict[str, Any]:
    frame = get_frame(db, frame_id)
    if frame is None:
        raise LookupError(f"画格不存在：{frame_id}")
    width, height = validate_png(data, current_app.config["MAX_UPLOAD_BYTES"])
    digest = sha256_hex(data)
    frames_dir: Path = current_app.config["FRAMES_DIR"]
    dest = frames_dir / frame_id / f"{short_sha(digest, 12)}_{new_id('x')[-8:]}.png"
    save_bytes(dest, data)
    db.execute(
        """UPDATE frames
           SET image_path = ?, sha256 = ?, width = ?, height = ?,
               orig_name = ?, updated_at = ?
           WHERE id = ?""",
        (str(dest), digest, width, height, safe_filename(filename), now_iso(), frame_id),
    )
    db.commit()
    return frame_view(get_frame(db, frame_id))


def delete_frame(db: sqlite3.Connection, frame_id: str) -> None:
    frame = get_frame(db, frame_id)
    if frame is None:
        raise LookupError(f"画格不存在：{frame_id}")
    db.execute("DELETE FROM frames WHERE id = ?", (frame_id,))
    _reindex(db)
    db.commit()


def _apply_order(db: sqlite3.Connection, ordered_ids: list[str]) -> None:
    """按给定 ID 顺序写入 position。

    两阶段写入：先全部改成互不相同的负位置，再写回 0..n-1，
    避免交换/重排过程中某行临时撞到 position 的 UNIQUE 约束。
    """
    for tmp_pos, fid in enumerate(ordered_ids, start=1):
        db.execute("UPDATE frames SET position = ? WHERE id = ?", (-tmp_pos, fid))
    for pos, fid in enumerate(ordered_ids):
        db.execute("UPDATE frames SET position = ? WHERE id = ?", (pos, fid))


def _reindex(db: sqlite3.Connection) -> None:
    rows = db.execute("SELECT id FROM frames ORDER BY position ASC, rowid ASC").fetchall()
    _apply_order(db, [row["id"] for row in rows])


def move_frame(db: sqlite3.Connection, frame_id: str, delta: int) -> list[dict[str, Any]]:
    """相邻交换：delta=-1 前移（靠近第 1 格），+1 后移。边界处静默 no-op。"""
    frames = list_frames(db)
    ids = [f["id"] for f in frames]
    if frame_id not in ids:
        raise LookupError(f"画格不存在：{frame_id}")
    i = ids.index(frame_id)
    j = i + (1 if delta >= 0 else -1)
    if 0 <= j < len(ids):
        ids[i], ids[j] = ids[j], ids[i]
        _apply_order(db, ids)
        db.commit()
    return [frame_view(get_frame(db, fid)) for fid in ids]


def reorder_frames(db: sqlite3.Connection, ordered_ids: list[str]) -> list[dict[str, Any]]:
    """按前端拖出的完整 ID 顺序重排；必须与当前画格集合完全一致。

    全量调序接口，保留给外部集成与表单兜底；页面拖拽改走 move_frame_local()，
    只提交被拖格与落点左右两格。
    """
    current_ids = [f["id"] for f in list_frames(db)]
    if len(ordered_ids) != len(current_ids) or len(set(ordered_ids)) != len(ordered_ids):
        raise ValueError("调序序列无效：包含重复或多余的画格")
    if set(ordered_ids) != set(current_ids):
        raise ValueError("调序序列与当前镜头画格不一致，请刷新后重试")
    _apply_order(db, ordered_ids)
    db.commit()
    return [frame_view(get_frame(db, fid)) for fid in ordered_ids]


# 临时停泊位：正常 position 恒为非负连续整数，取一个远离任何在役格号的负值，
# 保证停泊期间既不撞 UNIQUE，也不会与移位过程中的目标格号（始终 >= 0）冲突。
_PARK_POSITION = -(10 ** 9)


def _set_position(db: sqlite3.Connection, frame_id: str, position: int) -> None:
    db.execute("UPDATE frames SET position = ? WHERE id = ?", (position, frame_id))


def move_frame_local(db: sqlite3.Connection, frame_id: str,
                     left_id: str | None, right_id: str | None) -> dict[str, Any]:
    """局部拖拽调序：只凭被拖格与落点左右两格的 ID 完成移动。

    以保存时数据库里的最新镜头为准，先把被拖格从当前序列里扣除，再校验落点：
    - 给了左右两格：扣除被拖格后二者必须仍按原顺序相邻；
    - 只给一侧：该侧画格必须仍位于镜头指定的首/尾；
    - 两侧都空：视为原地放下（no-op）。
    校验通过才移动，其他窗口在别处保存的顺序原样保留。被拖格已删或落点失效
    抛 MoveConflict，调用方提示冲突并让网页恢复最新格序。

    SQLite 只对格号确有变化的画格执行 UPDATE：移动区间外的画格一条语句都不发；
    利用远离在役格号的负值临时停泊位绕开 position 的 UNIQUE 约束，
    保存后格号仍是连续的 0..n-1。
    """
    frames = list_frames(db)
    ids = [f["id"] for f in frames]
    pos_of = {f["id"]: f["position"] for f in frames}

    # ---- 1. 结构校验（不依赖镜头当前顺序，请求本身不合法直接 400） ----
    if not isinstance(frame_id, str) or not frame_id:
        raise ValueError("缺少被拖画格 ID")
    anchors = [x for x in (left_id, right_id) if x]
    if len(anchors) != len(set(anchors)):
        raise ValueError("落点左右两格不能是同一个画格")
    if frame_id in anchors:
        raise ValueError("被拖画格不能同时作为落点邻格")

    # ---- 2. 以保存时的镜头为准：被拖格必须还在 ----
    if frame_id not in pos_of:
        raise MoveConflict("被拖画格已在其他窗口被删除，已恢复网页上的最新格序")
    for anchor in anchors:
        if anchor not in pos_of:
            raise MoveConflict("落点邻格已在其他窗口被删除或调走，已恢复网页上的最新格序")

    source = pos_of[frame_id]

    # ---- 3. 扣除被拖格后确定目标位置，并校验落点仍成立 ----
    # 前端给的是落点「缺口」的左右两格 ID（首/尾一侧为 None）。统一处理：
    # 先在当前序列里把被拖格扣除，再把它插回缺口；插入下标完全按扣除后的序列换算，
    # 这样被拖格原本就在缺口旁边时自然得到 no-op，不会误移到首尾。
    remaining = [fid for fid in ids if fid != frame_id]

    if left_id is None and right_id is None:
        # 两侧都空：原地放下（no-op，不写任何格号）
        target = source
    elif left_id is None:
        # 缺口在首部：右侧格扣除被拖格后必须仍是首格
        if right_id not in remaining or remaining[0] != right_id:
            raise MoveConflict("落点已失效：指定的首格邻格当前不在镜头首部，已恢复最新格序")
        target = 0
    elif right_id is None:
        # 缺口在尾部：左侧格扣除被拖格后必须仍是尾格
        if left_id not in remaining or remaining[-1] != left_id:
            raise MoveConflict("落点已失效：指定的尾格邻格当前不在镜头尾部，已恢复最新格序")
        target = len(remaining)
    else:
        # 中间缺口：扣除被拖格后左右两格必须仍按原顺序相邻
        if left_id not in remaining or right_id not in remaining:
            raise MoveConflict("落点已失效：落点邻格已不在最新镜头中，已恢复最新格序")
        li = remaining.index(left_id)
        if li + 1 >= len(remaining) or remaining[li + 1] != right_id:
            raise MoveConflict("落点已失效：左右两格在最新镜头中已不相邻，已恢复最新格序")
        target = li + 1

    # ---- 4. 只改写格号确有变化的画格 ----
    changed: dict[str, int] = {frame_id: target}
    if target > source:
        # 后移：区间内其它格各自前移一位，被拖格落到 target
        for fid in ids:
            p = pos_of[fid]
            if source < p <= target and fid != frame_id:
                changed[fid] = p - 1
    elif target < source:
        # 前移：区间内其它格各自后移一位，被拖格落到 target
        for fid in ids:
            p = pos_of[fid]
            if target <= p < source and fid != frame_id:
                changed[fid] = p + 1
    # target == source：no-op，changed 只剩被拖格自身且格号不变，不发任何 UPDATE
    if target != source:
        # 先把被拖格泊到 -1 腾出原格号，再按不撞 UNIQUE 的顺序写新区间，
        # 最后把被拖格写回目标格号。区间外画格完全不碰：
        # - 后移时区间内画格格号 -1，按当前格号正向写（目标位先腾空）；
        # - 前移时区间内画格格号 +1，按当前格号反向写（先写离原格号远的）。
        # 停泊后重新取一次顺序，避免沿用包含被拖格旧位置的列表。
        _set_position(db, frame_id, _PARK_POSITION)
        parked_rows = db.execute(
            "SELECT id FROM frames WHERE id != ? ORDER BY position ASC, rowid ASC",
            (frame_id,),
        ).fetchall()
        span_ids = [row["id"] for row in parked_rows]
        if target < source:
            span_ids.reverse()
        for fid in span_ids:
            if fid in changed:
                _set_position(db, fid, changed[fid])
        _set_position(db, frame_id, changed[frame_id])

        # 显式按格号升序复核：保存后必须仍是连续的 0..n-1（此时已无 -1 停泊行）
        final_rows = db.execute(
            "SELECT position FROM frames ORDER BY position ASC, rowid ASC"
        ).fetchall()
        final_positions = [row["position"] for row in final_rows]
        if final_positions != list(range(len(final_positions))):
            db.rollback()
            raise MoveConflict("保存后格号不连续，已回滚本次移动并恢复最新格序")
        db.commit()

    final_frames = [frame_view(r) for r in list_frames(db)]
    moved_any = target != source
    return {
        "moved": frame_id,
        "changed": moved_any,
        "changed_count": len(changed) if moved_any else 0,
        "frames": final_frames,
    }


# ---------------------------------------------------------------------------
# 补拍单：开单 + 快照
# ---------------------------------------------------------------------------

def _dedupe(items: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for x in items:
        if x and x not in seen:
            seen.add(x)
            out.append(x)
    return out


def create_order(db: sqlite3.Connection, name: str | None, frame_ids: list[str]) -> str:
    ids = _dedupe(frame_ids)
    if not ids:
        raise ValueError("请至少勾选一个画格再开补拍单")

    frames = list_frames(db)
    by_id = {f["id"]: f for f in frames}
    missing = [fid for fid in ids if fid not in by_id]
    if missing:
        raise ValueError("勾选的画格已不存在，请刷新镜头后重新勾选")

    # 补拍单内的格序按它们在当前镜头中的位置排列
    selected = sorted((by_id[fid] for fid in ids), key=lambda f: f["position"])
    position_index = {f["id"]: i for i, f in enumerate(frames)}

    seq_no = int(db.execute("SELECT COUNT(*) AS c FROM orders").fetchone()["c"]) + 1
    order_id = new_id("o")
    order_name = (name or "").strip()[:80] or f"补拍单-{seq_no:03d}"
    ts = now_iso()

    orders_dir: Path = current_app.config["ORDERS_DIR"]
    db.execute(
        "INSERT INTO orders (id, name, status, created_at) VALUES (?, ?, 'open', ?)",
        (order_id, order_name, ts),
    )

    for seq, frame in enumerate(selected, start=1):
        item_id = new_id("i")
        item_dir = orders_dir / order_id / "items" / item_id

        # 1) 留存目标格当时的照片副本
        target_snapshot = item_dir / "target.png"
        save_bytes(target_snapshot, read_bytes(frame["image_path"]))

        db.execute(
            """INSERT INTO order_items
               (id, order_id, seq, target_frame_id, target_name, target_position,
                target_snapshot_path, target_sha256)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (item_id, order_id, seq, frame["id"], frame["orig_name"], frame["position"],
             str(target_snapshot), frame["sha256"]),
        )

        # 2) 留存紧邻前 / 后格当时的照片副本（边界没有邻格，写 NULL 记录）
        i = position_index[frame["id"]]
        neighbors = (("prev", frames[i - 1] if i > 0 else None),
                     ("next", frames[i + 1] if i + 1 < len(frames) else None))
        for role, neighbor in neighbors:
            ref_id = new_id("r")
            if neighbor is None:
                db.execute(
                    """INSERT INTO order_refs
                       (id, item_id, role, ref_frame_id, ref_position,
                        snapshot_path, ref_sha256)
                       VALUES (?, ?, ?, NULL, NULL, NULL, NULL)""",
                    (ref_id, item_id, role),
                )
                continue
            snapshot = item_dir / "refs" / f"{role}.png"
            save_bytes(snapshot, read_bytes(neighbor["image_path"]))
            db.execute(
                """INSERT INTO order_refs
                   (id, item_id, role, ref_frame_id, ref_position,
                    snapshot_path, ref_sha256)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (ref_id, item_id, role, neighbor["id"], neighbor["position"],
                 str(snapshot), neighbor["sha256"]),
            )

    db.commit()
    return order_id


def list_orders(db: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = db.execute("SELECT * FROM orders ORDER BY created_at DESC, rowid DESC").fetchall()
    result: list[dict[str, Any]] = []
    for o in rows:
        counts = db.execute(
            """SELECT COUNT(*) AS item_count,
                      SUM(CASE WHEN replacement_path IS NOT NULL THEN 1 ELSE 0 END) AS uploaded_count
               FROM order_items WHERE order_id = ?""",
            (o["id"],),
        ).fetchone()
        conflict_count = 0
        if o["status"] == "open":
            conflict_count = len(evaluate_order(db, o["id"])["conflicts"])
        result.append({
            "id": o["id"],
            "name": o["name"],
            "status": o["status"],
            "created_at": o["created_at"],
            "confirmed_at": o["confirmed_at"],
            "item_count": int(counts["item_count"]),
            "uploaded_count": int(counts["uploaded_count"] or 0),
            "conflict_count": conflict_count,
        })
    return result


def get_order(db: sqlite3.Connection, order_id: str) -> sqlite3.Row | None:
    return db.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()


# ---------------------------------------------------------------------------
# 核对：快照 vs 当前镜头（只读）
# ---------------------------------------------------------------------------

def _conflict(code: str, item_id: str, seq: int, message: str, **extra: Any) -> dict[str, Any]:
    out = {"code": code, "item_id": item_id, "seq": seq, "message": message}
    out.update(extra)
    return out


def evaluate_order(db: sqlite3.Connection, order_id: str) -> dict[str, Any]:
    """对整单做一次只读核对，返回每个格的视图与全部冲突。"""
    order = get_order(db, order_id)
    if order is None:
        raise LookupError(f"补拍单不存在：{order_id}")

    item_rows = db.execute(
        "SELECT * FROM order_items WHERE order_id = ? ORDER BY seq ASC, rowid ASC",
        (order_id,),
    ).fetchall()

    conflicts: list[dict[str, Any]] = []
    items: list[dict[str, Any]] = []
    uploaded_count = 0

    for item in item_rows:
        item_conflicts: list[dict[str, Any]] = []
        uploaded = bool(item["replacement_path"])
        if uploaded:
            uploaded_count += 1

        # ---- 目标格 ----
        cur_target = get_frame(db, item["target_frame_id"])
        if cur_target is None:
            target_status = "missing"
            target_reason = "目标格已从当前镜头删除（不再是原格）"
            c = _conflict(
                "target_missing", item["id"], item["seq"],
                f"第 {item['seq']} 格目标「{item['target_name'] or item['target_frame_id'][:8]}」"
                f"（开单时第 {item['target_position'] + 1} 格）已从当前镜头删除",
                role="target",
            )
            conflicts.append(c)
            item_conflicts.append(c)
        elif cur_target["sha256"] != item["target_sha256"]:
            target_status = "changed"
            target_reason = "目标格仍是同一画格，但照片已被更换"
            c = _conflict(
                "target_changed", item["id"], item["seq"],
                f"第 {item['seq']} 格目标「{item['target_name']}」的照片已更换"
                f"（开单 {short_sha(item['target_sha256'])} → 当前 {short_sha(cur_target['sha256'])}）",
                role="target",
            )
            conflicts.append(c)
            item_conflicts.append(c)
        else:
            target_status = "ok"
            target_reason = None

        target_view = {
            "id": item["id"],
            "seq": item["seq"],
            "target_frame_id": item["target_frame_id"],
            "target_name": item["target_name"],
            "target_position": item["target_position"],
            "target_sha256": item["target_sha256"],
            "target_snapshot_url": _item_target_url(item["id"], item["target_sha256"]),
            "target_status": target_status,
            "target_reason": target_reason,
            "target_current": frame_view(cur_target) if cur_target is not None else None,
            "target_current_url": frame_view(cur_target)["url"] if cur_target is not None else None,
            "uploaded": uploaded,
            "replacement_name": item["replacement_name"],
            "uploaded_at": item["uploaded_at"],
            "reshoot_url": _item_reshoot_url(item["id"], item["replacement_sha256"]),
            "replacement_sha256": item["replacement_sha256"],
            "conflicts": item_conflicts,
            "refs": [],
        }

        # ---- 紧邻前后格 ----
        ref_rows = db.execute(
            "SELECT * FROM order_refs WHERE item_id = ? ORDER BY role ASC", (item["id"],)
        ).fetchall()
        for ref in ref_rows:
            label = ROLE_LABELS[ref["role"]]
            ref_view: dict[str, Any] = {
                "id": ref["id"],
                "role": ref["role"],
                "role_label": label,
                "boundary": ref["ref_frame_id"] is None,
                "ref_frame_id": ref["ref_frame_id"],
                "ref_position": ref["ref_position"],
                "snapshot_url": _ref_snapshot_url(ref["id"], ref["ref_sha256"]),
                "snapshot_sha": ref["ref_sha256"],
                "current": None,
                "current_url": None,
                "status": "boundary" if ref["ref_frame_id"] is None else "ok",
                "reason": None,
            }
            if ref["ref_frame_id"] is not None:
                cur_ref = get_frame(db, ref["ref_frame_id"])
                if cur_ref is None:
                    ref_view["status"] = "missing"
                    ref_view["reason"] = f"{label}已从当前镜头删除"
                    c = _conflict(
                        "ref_missing", item["id"], item["seq"],
                        f"第 {item['seq']} 格的{label}（开单时第 {ref['ref_position'] + 1} 格）"
                        f"已删除，参考对不上",
                        role=ref["role"], ref_id=ref["id"],
                    )
                    conflicts.append(c)
                    item_conflicts.append(c)
                elif cur_ref["sha256"] != ref["ref_sha256"]:
                    ref_view["status"] = "changed"
                    ref_view["reason"] = f"{label}照片已更换"
                    ref_view["current"] = frame_view(cur_ref)
                    ref_view["current_url"] = frame_view(cur_ref)["url"]
                    c = _conflict(
                        "ref_changed", item["id"], item["seq"],
                        f"第 {item['seq']} 格的{label}（开单时第 {ref['ref_position'] + 1} 格）"
                        f"照片已更换（{short_sha(ref['ref_sha256'])} → {short_sha(cur_ref['sha256'])}），参考对不上",
                        role=ref["role"], ref_id=ref["id"],
                    )
                    conflicts.append(c)
                    item_conflicts.append(c)
                else:
                    ref_view["current"] = frame_view(cur_ref)
                    ref_view["current_url"] = frame_view(cur_ref)["url"]
            target_view["refs"].append(ref_view)

        items.append(target_view)

    item_count = len(item_rows)
    return {
        "items": items,
        "conflicts": conflicts,
        "item_count": item_count,
        "uploaded_count": uploaded_count,
        "all_uploaded": item_count > 0 and uploaded_count == item_count,
        "has_conflicts": bool(conflicts),
    }


def build_order_detail(db: sqlite3.Connection, order_id: str) -> dict[str, Any] | None:
    order = get_order(db, order_id)
    if order is None:
        return None
    evaluation = evaluate_order(db, order_id)
    return {"order": dict(order), "evaluation": evaluation}


# ---------------------------------------------------------------------------
# 逐格上传补拍照
# ---------------------------------------------------------------------------

def upload_reshoot(db: sqlite3.Connection, order_id: str, item_id: str,
                   filename: str, data: bytes) -> dict[str, Any]:
    order = get_order(db, order_id)
    if order is None:
        raise LookupError(f"补拍单不存在：{order_id}")
    if order["status"] == "confirmed":
        raise OrderConfirmed("补拍单已确认接片，不能再上传或更换补拍照")
    item = db.execute(
        "SELECT * FROM order_items WHERE id = ? AND order_id = ?", (item_id, order_id)
    ).fetchone()
    if item is None:
        raise LookupError(f"补拍单条目不存在：{item_id}")

    width, height = validate_png(data, current_app.config["MAX_UPLOAD_BYTES"])
    digest = sha256_hex(data)
    orders_dir: Path = current_app.config["ORDERS_DIR"]
    dest = (orders_dir / order_id / "items" / item_id
            / f"reshoot_{short_sha(digest, 12)}_{new_id('x')[-8:]}.png")
    save_bytes(dest, data)
    db.execute(
        """UPDATE order_items
           SET replacement_path = ?, replacement_sha256 = ?, replacement_name = ?,
               uploaded_at = ?
           WHERE id = ?""",
        (str(dest), digest, safe_filename(filename, default="reshoot.png"), now_iso(), item_id),
    )
    db.commit()
    return {"item_id": item_id, "sha256": digest, "width": width, "height": height}


# ---------------------------------------------------------------------------
# 确认：按换图前的镜头（开单快照）核对整单，通过后一起替换
# ---------------------------------------------------------------------------

def confirm_order(db: sqlite3.Connection, order_id: str) -> dict[str, Any]:
    order = get_order(db, order_id)
    if order is None:
        raise LookupError(f"补拍单不存在：{order_id}")

    if order["status"] == "confirmed":
        return {"ok": False, "code": "already_confirmed", "conflicts": []}

    evaluation = evaluate_order(db, order_id)

    if not evaluation["all_uploaded"]:
        missing = [
            {"item_id": it["id"], "seq": it["seq"], "target_name": it["target_name"]}
            for it in evaluation["items"] if not it["uploaded"]
        ]
        return {"ok": False, "code": "not_ready", "missing": missing, "conflicts": []}

    if evaluation["conflicts"]:
        ts = now_iso()
        db.execute(
            "UPDATE orders SET last_check_at = ?, last_conflict_json = ? WHERE id = ?",
            (ts, json.dumps(evaluation["conflicts"], ensure_ascii=False), order_id),
        )
        db.commit()
        # 关键：有一处对不上就返回冲突，frames 表与图片一个字节都不动
        return {"ok": False, "code": "conflict", "conflicts": evaluation["conflicts"]}

    # ---- 全部一致：先把每张补拍照写成目标画格的新版本文件 ----
    frames_dir: Path = current_app.config["FRAMES_DIR"]
    planned: list[tuple[sqlite3.Row, Path, bytes]] = []
    applied: list[dict[str, str]] = []
    for it in evaluation["items"]:
        item_row = db.execute(
            "SELECT * FROM order_items WHERE id = ?", (it["id"],)
        ).fetchone()
        reshoot_path = Path(item_row["replacement_path"])
        data = read_bytes(reshoot_path)
        # 上传时已校验，这里再确认一次，防止文件被外部改动
        validate_png(data, current_app.config["MAX_UPLOAD_BYTES"])
        digest = item_row["replacement_sha256"] or sha256_hex(data)
        target_id = item_row["target_frame_id"]
        new_path = frames_dir / target_id / f"{short_sha(digest, 12)}_{new_id('x')[-8:]}.png"
        save_bytes(new_path, data)
        planned.append((item_row, new_path, data))
        applied.append({"item_id": item_row["id"], "frame_id": target_id, "sha256": digest})

    # ---- 一个事务内更新所有目标格 + 订单状态 ----
    ts = now_iso()
    try:
        for item_row, new_path, data in planned:
            digest = item_row["replacement_sha256"] or sha256_hex(data)
            width, height = _png_size_quick(data)
            db.execute(
                """UPDATE frames
                   SET image_path = ?, sha256 = ?, width = ?, height = ?,
                       orig_name = ?, updated_at = ?
                   WHERE id = ?""",
                (str(new_path), digest, width, height,
                 item_row["replacement_name"] or "reshoot.png", ts,
                 item_row["target_frame_id"]),
            )
        db.execute(
            """UPDATE orders
               SET status = 'confirmed', confirmed_at = ?, last_check_at = ?,
                   last_conflict_json = NULL
               WHERE id = ?""",
            (ts, ts, order_id),
        )
        db.commit()
    except Exception:
        db.rollback()
        raise

    return {"ok": True, "code": "confirmed", "applied": applied, "confirmed_at": ts}


def _png_size_quick(data: bytes) -> tuple[int, int]:
    from .imaging import parse_png_size
    return parse_png_size(data)


def delete_order(db: sqlite3.Connection, order_id: str) -> None:
    order = get_order(db, order_id)
    if order is None:
        raise LookupError(f"补拍单不存在：{order_id}")
    db.execute("DELETE FROM orders WHERE id = ?", (order_id,))
    db.commit()
    # 快照与补拍照随单删除；当前镜头的画格文件在 frames 目录，不受影响
    shutil.rmtree(current_app.config["ORDERS_DIR"] / order_id, ignore_errors=True)
