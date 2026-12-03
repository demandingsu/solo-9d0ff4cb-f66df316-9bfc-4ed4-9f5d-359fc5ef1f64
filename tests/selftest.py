#!/usr/bin/env python3
"""定格补拍台 · 端到端自测（不依赖 requests，PNG 用标准库生成）。

运行：
    PYTHONPATH=/tmp/pylibs python3 tests/selftest.py
（在装有 Flask/Pillow 的环境里直接 `python3 tests/selftest.py` 也可。）

覆盖：
  A 顺利流程：上传→调序→开单快照→位置挪动→逐格收齐门控→确认→一起替换→快照留存
  B 邻格换图冲突：查单实时标出、HTML 红框、确认 409、当前镜头一字节不变
  C 目标格被删：target_missing 冲突且拒绝替换
  D 边界单 + 调序：边界无邻格、位置互换仍核对通过
  E 持久化：同 DATA_DIR 重建应用（模拟容器重启）数据与订单仍在
  F 纯 HTML 表单流程：上传/开单/逐格上传/确认的 PRG 路径，以及冲突时 409 渲染
"""
from __future__ import annotations

import hashlib
import io
import os
import re
import struct
import sys
import tempfile
import zlib
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))


# ---------------------------------------------------------------------------
# 标准库生成合法 PNG（8-bit RGB，纯色 / 简单图案）
# ---------------------------------------------------------------------------

def _png_chunk(tag: bytes, data: bytes) -> bytes:
    return (struct.pack(">I", len(data)) + tag + data
            + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))


def make_png(width: int, height: int, rgb: tuple[int, int, int],
             pattern: str = "solid") -> bytes:
    raw = bytearray()
    for y in range(height):
        raw.append(0)  # filter type 0
        for x in range(width):
            r, g, b = rgb
            if pattern == "checker" and ((x // 8 + y // 8) % 2):
                r, g, b = min(255, r + 70), min(255, g + 70), min(255, b + 70)
            elif pattern == "gradient":
                r = (r + x * 3) % 256
                g = (g + y * 3) % 256
            raw += bytes((r & 255, g & 255, b & 255))
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + _png_chunk(b"IHDR", ihdr)
            + _png_chunk(b"IDAT", zlib.compress(bytes(raw), 9))
            + _png_chunk(b"IEND", b""))


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


# ---------------------------------------------------------------------------
# 测试小框架
# ---------------------------------------------------------------------------

class Report:
    def __init__(self) -> None:
        self.passed = 0
        self.failed = 0
        self.failures: list[tuple[str, str]] = []

    def check(self, cond: bool, name: str, detail: str = "") -> None:
        if cond:
            self.passed += 1
            print(f"  ✅ {name}")
        else:
            self.failed += 1
            self.failures.append((name, detail))
            print(f"  ❌ {name}  | {detail}")

    def section(self, title: str) -> None:
        print(f"\n{'=' * 72}\n{title}\n{'=' * 72}")


def fresh_app(report: Report, prefix: str, secret: str = "selftest-secret"):
    data_dir = tempfile.mkdtemp(prefix=prefix)
    os.environ["DATA_DIR"] = data_dir
    if secret is None:
        os.environ.pop("SECRET_KEY", None)
    else:
        os.environ["SECRET_KEY"] = secret
    from app import create_app  # 延迟导入，确保 env 先生效
    app = create_app()
    return app, app.test_client(), data_dir


def upload_pngs(client, pngs: list[tuple[str, bytes]], url: str = "/api/frames",
                field: str = "images"):
    payload = {field: [(io.BytesIO(data), name) for name, data in pngs]}
    return client.post(url, data=payload, content_type="multipart/form-data")


def upload_one(client, url: str, name: str, data: bytes, field: str = "photo"):
    return client.post(url, data={field: (io.BytesIO(data), name)},
                       content_type="multipart/form-data")


def get_ids(client) -> list[str]:
    return [f["id"] for f in client.get("/api/state").get_json()["frames"]]


def ref_view(item: dict, role: str) -> dict:
    return next(r for r in item["refs"] if r["role"] == role)


def confirm_button_tag(html_text: str) -> str:
    m = re.search(r'<button[^>]*class="btn btn-confirm btn-large"[^>]*>',
                  html_text, re.S)
    return m.group(0) if m else ""


# ---------------------------------------------------------------------------
# 场景 A：完整顺利流程
# ---------------------------------------------------------------------------

def scenario_happy(rep: Report) -> None:
    rep.section("场景 A：开单快照 → 调序无妨 → 收齐门控 → 核对 → 整单一起替换")
    app, client, data_dir = fresh_app(rep, "pickup-a-")

    colors = [(220, 60, 60), (60, 200, 90), (60, 110, 230),
             (235, 200, 60), (170, 80, 220)]
    names = ["a-red.png", "b-green.png", "c-blue.png", "d-yellow.png", "e-purple.png"]
    originals = [make_png(64, 48, c) for c in colors]

    r = upload_pngs(client, list(zip(names, originals)))
    rep.check(r.status_code == 201, "一次上传 5 张 PNG → 201", f"status={r.status_code} body={r.data[:120]!r}")

    state = client.get("/api/state").get_json()
    ids = [f["id"] for f in state["frames"]]
    rep.check(len(ids) == 5, "当前镜头共 5 格", str(len(ids)))
    rep.check([f["position"] for f in state["frames"]] == [0, 1, 2, 3, 4],
              "画格位置初始为 0..4")
    rep.check(all(f["width"] == 64 and f["height"] == 48 for f in state["frames"]),
              "PNG 尺寸被正确解析")

    bad = client.post("/api/frames",
                       data={"images": [(io.BytesIO(b"this is not png"), "fake.png")]},
                       content_type="multipart/form-data")
    rep.check(bad.status_code == 400, "伪装成 PNG 的文本被拒 → 400", str(bad.status_code))

    r = client.post("/api/orders", json={"name": "自测顺利单", "frame_ids": []})
    rep.check(r.status_code == 400, "未勾选任何格开单 → 400", str(r.status_code))

    r = client.post("/api/orders", json={"name": "自测顺利单",
                                        "frame_ids": [ids[1], ids[2], ids[3]]})
    rep.check(r.status_code == 201, "勾选 B/C/D 开补拍单 → 201", f"status={r.status_code}")
    detail = r.get_json()
    oid = detail["order"]["id"]
    ev = detail["evaluation"]
    rep.check(detail["order"]["status"] == "open", "新单状态为 open")
    rep.check(ev["item_count"] == 3, "订单含 3 个目标条目", str(ev["item_count"]))
    items = ev["items"]

    rep.check(ref_view(items[0], "prev")["ref_frame_id"] == ids[0]
             and ref_view(items[0], "next")["ref_frame_id"] == ids[2],
             "B 的紧邻前后格快照指向 A、C")
    rep.check(ref_view(items[1], "prev")["ref_frame_id"] == ids[1]
             and ref_view(items[1], "next")["ref_frame_id"] == ids[3],
             "C 的紧邻前后格快照指向 B、D")
    rep.check(ref_view(items[2], "prev")["ref_frame_id"] == ids[2]
             and ref_view(items[2], "next")["ref_frame_id"] == ids[4],
             "D 的紧邻前后格快照指向 C、E")

    # 留存照片字节与开单时一致
    rep.check(client.get(items[0]["target_snapshot_url"]).data == originals[1],
              "B 目标快照字节 == 开单时 B 原图")
    rep.check(client.get(ref_view(items[0], "prev")["snapshot_url"]).data == originals[0],
              "前邻 A 快照字节 == A 原图")
    rep.check(client.get(ref_view(items[2], "next")["snapshot_url"]).data == originals[4],
              "后邻 E 快照字节 == E 原图")

    # 开单后剪辑师大幅调序：[A, D, B, C, E]，身份与照片均未变
    new_order = [ids[0], ids[3], ids[1], ids[2], ids[4]]
    r = client.post("/api/frames/reorder", json={"ids": new_order})
    rep.check(r.status_code == 200 and [f["id"] for f in r.get_json()["frames"]] == new_order,
              "拖拽调序接口按新顺序保存")
    detail2 = client.get(f"/api/orders/{oid}").get_json()
    ev2 = detail2["evaluation"]
    rep.check(not ev2["has_conflicts"], "调序后整单核对仍无冲突（位置挪动无妨）",
              str([c["message"] for c in ev2["conflicts"]]))
    rep.check(all(it["target_status"] == "ok" for it in ev2["items"]),
              "调序后三个目标均判定原格未换")
    rep.check(all(r["status"] == "ok" for it in ev2["items"] for r in it["refs"]
                  if not r["boundary"]),
              "调序后全部邻格仍判定对得上（不看角色/位置）")

    # 相邻移动（页面 ← → 按钮走同一服务函数），验证两阶段 position 写入
    r = client.post(f"/api/frames/{ids[1]}/move", json={"dir": -1})
    moved = [f["id"] for f in r.get_json()["frames"]]
    rep.check(r.status_code == 200 and moved == [ids[0], ids[1], ids[3], ids[2], ids[4]],
              "move 左移一格与相邻格交换", str(moved))
    r = client.post(f"/api/frames/{ids[1]}/move", json={"dir": 1})
    moved_back = [f["id"] for f in r.get_json()["frames"]]
    rep.check(moved_back == new_order, "move 右移一格恢复调序后的顺序", str(moved_back))

    # 补拍照：先只传第 1 格，确认必须被门控
    reshoots = [make_png(64, 48, (10, 250, 250), "gradient"),
                make_png(64, 48, (250, 10, 250), "checker"),
                make_png(64, 48, (250, 250, 10), "checker")]
    iid0 = items[0]["id"]
    r = upload_one(client, f"/api/orders/{oid}/items/{iid0}/upload", "b-reshoot.png", reshoots[0])
    rep.check(r.status_code == 200, "第 1 格补拍照上传成功")
    r = client.post(f"/api/orders/{oid}/confirm")
    body = r.get_json()
    rep.check(r.status_code == 400 and body["code"] == "not_ready"
              and len(body["missing"]) == 2,
              "只收 1/3 时确认被拒（not_ready，缺 2 格）", f"status={r.status_code} body={body}")

    # 未收齐时 HTML 确认按钮带 disabled
    page = client.get(f"/orders/{oid}").get_data(as_text=True)
    btn_tag = confirm_button_tag(page)
    rep.check(bool(btn_tag) and "disabled" in btn_tag,
              "未收齐时确认按钮渲染为 disabled", btn_tag[:200])

    # 接片前预览当前剪辑：B 仍是原图
    rep.check(client.get(f"/media/frame/{ids[1]}").data == originals[1],
              "确认前当前镜头中 B 仍是原照片（预览的是当前剪辑）")
    home = client.get("/")
    rep.check(home.status_code == 200 and "单镜头补拍页" in home.get_data(as_text=True),
              "镜头页 200 且含标题")
    rep.check(b'"url": "/media/frame/' in home.data or "/media/frame/" in home.get_data(as_text=True),
              "镜头页嵌入播放器画格数据")

    # 收齐剩余两格
    for k in (1, 2):
        iid = items[k]["id"]
        r = upload_one(client, f"/api/orders/{oid}/items/{iid}/upload",
                      f"target-{k}.png", reshoots[k])
        rep.check(r.status_code == 200, f"第 {k + 1} 格补拍照上传成功")

    detail3 = client.get(f"/api/orders/{oid}").get_json()
    rep.check(detail3["evaluation"]["all_uploaded"], "三格补拍照收齐")
    page2 = client.get(f"/orders/{oid}").get_data(as_text=True)
    btn_tag2 = confirm_button_tag(page2)
    rep.check(bool(btn_tag2) and "disabled" not in btn_tag2,
              "收齐后确认按钮可用（无 disabled）", btn_tag2[:200])
    rep.check(client.get(f"/media/item/{iid0}/reshoot").data == reshoots[0],
              "补拍照媒体路由可读取已上传照片")
    rep.check(client.get(f"/media/item/{items[1]['id']}/reshoot").status_code == 200,
              "其余补拍照可读取")

    # 正式确认
    r = client.post(f"/api/orders/{oid}/confirm")
    body = r.get_json()
    rep.check(r.status_code == 200 and body.get("ok") is True
              and len(body["applied"]) == 3,
              "确认 → 200，3 个目标一起替换", f"status={r.status_code} body={body}")

    # 替换结果：B/C/D 变为补拍照，A/E 原样
    for k, frame_idx in enumerate((1, 2, 3)):
        got = client.get(f"/media/frame/{ids[frame_idx]}").data
        rep.check(got == reshoots[k],
                   f"目标 {names[frame_idx]} 已替换为第 {k + 1} 张补拍照")
    rep.check(client.get(f"/media/frame/{ids[0]}").data == originals[0], "邻格 A 保持原照片")
    rep.check(client.get(f"/media/frame/{ids[4]}").data == originals[4], "邻格 E 保持原照片")

    state_after = client.get("/api/state").get_json()
    sha_by_id = {f["id"]: f["sha256"] for f in state_after["frames"]}
    rep.check(sha_by_id[ids[1]] == sha(reshoots[0])
              and sha_by_id[ids[2]] == sha(reshoots[1])
              and sha_by_id[ids[3]] == sha(reshoots[2]),
              "数据库中三个目标哈希更新为补拍照哈希")
    rep.check(sha_by_id[ids[0]] == sha(originals[0])
              and sha_by_id[ids[4]] == sha(originals[4]),
              "数据库中邻格哈希未变")

    # 开单快照仍保留换图前的原格照片
    rep.check(client.get(items[0]["target_snapshot_url"]).data == originals[1],
              "确认后开单目标快照仍是换图前原照片")
    rep.check(client.get(ref_view(items[1], "prev")["snapshot_url"]).data == originals[1],
              "邻格快照（C 的前邻 B）保留的是原 B")

    done = client.get(f"/api/orders/{oid}").get_json()
    rep.check(done["order"]["status"] == "confirmed" and done["order"]["confirmed_at"],
              "订单状态 confirmed 且有确认时间")
    page3 = client.get(f"/orders/{oid}").get_data(as_text=True)
    rep.check("已完成接片" in page3 and "已替换" in page3, "详情页展示已接片状态")
    list_page = client.get("/orders").get_data(as_text=True)
    rep.check("自测顺利单" in list_page and "已确认接片" in list_page,
              "补拍单列表展示该单已确认")

    r = client.post(f"/api/orders/{oid}/confirm")
    rep.check(r.status_code == 409 and r.get_json()["code"] == "already_confirmed",
              "重复确认被拒（already_confirmed → 409）")


# ---------------------------------------------------------------------------
# 场景 B：邻格换图冲突（API + HTML 确认路径）
# ---------------------------------------------------------------------------

def scenario_conflict(rep: Report) -> None:
    rep.section("场景 B：查单标出邻格换图冲突；确认失败且当前镜头保持原样")
    app, client, _ = fresh_app(rep, "pickup-b-")
    colors = [(200, 40, 40), (40, 180, 80), (40, 90, 220), (230, 200, 50)]
    pngs = [make_png(48, 48, c, "checker") for c in colors]
    names = ["a.png", "b.png", "c.png", "d.png"]
    upload_pngs(client, list(zip(names, pngs)))
    ids = get_ids(client)

    r = client.post("/api/orders", json={"name": "冲突单-邻格换图", "frame_ids": [ids[1]]})
    detail = r.get_json()
    oid = detail["order"]["id"]
    item = detail["evaluation"]["items"][0]
    iid = item["id"]
    rep.check(ref_view(item, "prev")["ref_frame_id"] == ids[0]
              and ref_view(item, "next")["ref_frame_id"] == ids[2],
              "B 单记录前 A 后 C")

    reshoot_b = make_png(48, 48, (1, 2, 3), "gradient")
    upload_one(client, f"/api/orders/{oid}/items/{iid}/upload", "b-new.png", reshoot_b)

    # 剪辑师在查单前后把后邻 C 换成了另一张 PNG（同 frame id，哈希变）
    new_c = make_png(48, 48, (9, 9, 9), "checker")
    r = client.post(f"/api/frames/{ids[2]}/replace",
                    data={"image": (io.BytesIO(new_c), "c-replaced.png")},
                    content_type="multipart/form-data")
    rep.check(r.status_code == 200, "剪辑师更换 C 格照片成功")

    before = {f["id"]: f["sha256"] for f in client.get("/api/state").get_json()["frames"]}

    checked = client.get(f"/api/orders/{oid}").get_json()["evaluation"]
    codes = [c["code"] for c in checked["conflicts"]]
    rep.check("ref_changed" in codes, "实时核对给出 ref_changed", str(codes))
    msg = checked["conflicts"][0]["message"]
    rep.check("后格" in msg and "对不上" in msg, "冲突文案指出紧邻后格对不上", msg)
    ref_next = ref_view(checked["items"][0], "next")
    rep.check(ref_next["status"] == "changed" and ref_next["current_url"] is not None,
              "后邻视图状态 changed 且给出当前图 URL")

    html = client.get(f"/orders/{oid}").get_data(as_text=True)
    rep.check("与当前镜头对不上的参考" in html, "查单页渲染冲突总览标题")
    rep.check("ref-card mismatch" in html, "对不上的邻格卡片带 mismatch 红框 class")
    rep.check("对不上：照片已换" in html, "页面标出「对不上：照片已换」")

    # API 确认 → 409
    r = client.post(f"/api/orders/{oid}/confirm")
    body = r.get_json()
    rep.check(r.status_code == 409 and body["code"] == "conflict"
              and len(body["conflicts"]) == 1,
              "API 确认返回 409 conflict 且整单仅 1 处冲突", f"status={r.status_code}")

    # HTML 表单确认 → 409 并渲染冲突报告
    r = client.post(f"/orders/{oid}/confirm")
    rep.check(r.status_code == 409, "HTML 确认表单冲突时返回 409", str(r.status_code))
    html_conf = r.get_data(as_text=True)
    rep.check("确认未执行：整单核对发现 1 处冲突，当前镜头保持原样" in html_conf,
              "冲突页明确提示当前镜头保持原样")

    # 关键：当前镜头所有哈希与确认前完全一致；B 的补拍照没有被应用
    after = {f["id"]: f["sha256"] for f in client.get("/api/state").get_json()["frames"]}
    rep.check(before == after, "失败确认未改动任何画格（哈希前后一致）")
    rep.check(client.get(f"/media/frame/{ids[1]}").data == pngs[1],
              "目标 B 仍是开单原照片，补拍照未替换")
    rep.check(client.get(f"/media/frame/{ids[2]}").data == new_c,
              "后邻 C 保持剪辑师换入的当前照片（确认不回滚也不替换）")

    still_open = client.get(f"/api/orders/{oid}").get_json()
    rep.check(still_open["order"]["status"] == "open"
              and still_open["evaluation"]["uploaded_count"] == 1,
              "冲突单仍为 open，已上传补拍照保留")


# ---------------------------------------------------------------------------
# 场景 C：目标格被删除
# ---------------------------------------------------------------------------

def scenario_target_deleted(rep: Report) -> None:
    rep.section("场景 C：目标格被删除 → target_missing，整单拒绝替换")
    app, client, _ = fresh_app(rep, "pickup-c-")
    pngs = [make_png(40, 40, c) for c in [(10, 100, 200), (200, 100, 10), (20, 160, 90)]]
    upload_pngs(client, list(zip(["a.png", "b.png", "c.png"], pngs)))
    ids = get_ids(client)

    oid = client.post("/api/orders", json={"name": "目标被删单", "frame_ids": [ids[1]]}).get_json()["order"]["id"]
    item = client.get(f"/api/orders/{oid}").get_json()["evaluation"]["items"][0]
    upload_one(client, f"/api/orders/{oid}/items/{item['id']}/upload",
               "b-r.png", make_png(40, 40, (7, 7, 7)))

    r = client.delete(f"/api/frames/{ids[1]}")
    rep.check(r.status_code == 200, "删除目标格 → 200")
    remaining = get_ids(client)
    rep.check(ids[1] not in remaining and len(remaining) == 2, "镜头剩 2 格并重排")

    checked = client.get(f"/api/orders/{oid}").get_json()["evaluation"]
    codes = [c["code"] for c in checked["conflicts"]]
    rep.check("target_missing" in codes, "核对给出 target_missing", str(codes))

    r = client.post(f"/api/orders/{oid}/confirm")
    rep.check(r.status_code == 409 and r.get_json()["code"] == "conflict",
              "删除目标后确认 → 409")
    rep.check(client.get(f"/media/frame/{ids[0]}").data == pngs[0]
              and client.get(f"/media/frame/{ids[2]}").data == pngs[2],
              "其余画格照片不受影响")


# ---------------------------------------------------------------------------
# 场景 D：边界格 + 位置互换
# ---------------------------------------------------------------------------

def scenario_boundary_reorder(rep: Report) -> None:
    rep.section("场景 D：开单时目标在镜头首格（无前邻）；之后位置挪到末尾仍通过")
    app, client, _ = fresh_app(rep, "pickup-d-")
    a = make_png(56, 40, (12, 12, 12), "gradient")
    b = make_png(56, 40, (240, 240, 240), "checker")
    upload_pngs(client, [("a-first.png", a), ("b-second.png", b)])
    ids = get_ids(client)

    detail = client.post("/api/orders", json={"name": "边界单", "frame_ids": [ids[0]]}).get_json()
    oid = detail["order"]["id"]
    item = detail["evaluation"]["items"][0]
    prev_ref = ref_view(item, "prev")
    next_ref = ref_view(item, "next")
    rep.check(prev_ref["boundary"] is True and prev_ref["snapshot_url"] is None,
              "首格目标的前邻记录为边界（无快照）")
    rep.check(next_ref["ref_frame_id"] == ids[1] and next_ref["snapshot_url"] is not None,
              "后邻 B 有快照")

    ra = make_png(56, 40, (0, 200, 200))
    upload_one(client, f"/api/orders/{oid}/items/{item['id']}/upload", "a-reshoot.png", ra)

    r = client.post("/api/frames/reorder", json={"ids": [ids[1], ids[0]]})
    rep.check(r.status_code == 200, "交换两格顺序")

    checked = client.get(f"/api/orders/{oid}").get_json()["evaluation"]
    rep.check(not checked["has_conflicts"], "互换位置后核对通过（位置挪动无妨）",
              str([c["message"] for c in checked["conflicts"]]))
    r = client.post(f"/api/orders/{oid}/confirm")
    rep.check(r.status_code == 200 and r.get_json()["ok"], "边界单调序后确认成功")
    rep.check(client.get(f"/media/frame/{ids[0]}").data == ra, "首格 A 被补拍照替换")
    rep.check(client.get(f"/media/frame/{ids[1]}").data == b, "原后邻 B 保持原样")


# ---------------------------------------------------------------------------
# 场景 E：持久化 / 重启
# ---------------------------------------------------------------------------

def scenario_persistence(rep: Report) -> None:
    rep.section("场景 E：同一 DATA_DIR 重建应用（模拟 docker 容器重启）")
    data_dir = tempfile.mkdtemp(prefix="pickup-e-")
    os.environ["DATA_DIR"] = data_dir
    os.environ.pop("SECRET_KEY", None)
    from app import create_app

    app1 = create_app()
    c1 = app1.test_client()
    pngs = [make_png(32, 32, (100, 100, 200)), make_png(32, 32, (200, 100, 100))]
    upload_pngs(c1, [("p1.png", pngs[0]), ("p2.png", pngs[1])])
    ids = get_ids(c1)
    oid = c1.post("/api/orders", json={"name": "持久化单", "frame_ids": [ids[0]]}).get_json()["order"]["id"]
    iid = c1.get(f"/api/orders/{oid}").get_json()["evaluation"]["items"][0]["id"]
    rshot = make_png(32, 32, (1, 255, 128))
    upload_one(c1, f"/api/orders/{oid}/items/{iid}/upload", "r.png", rshot)

    rep.check(Path(data_dir, "secret_key").exists(), "首次启动自动生成并持久化 SECRET_KEY")
    rep.check(Path(data_dir, "app.db").exists(), "SQLite 数据库文件已落盘")
    rep.check(Path(data_dir, "images", "orders", oid).exists(), "补拍单快照目录已落盘")

    # 模拟重启：新建 app（新连接、读同一数据卷）
    app2 = create_app()
    c2 = app2.test_client()
    state = c2.get("/api/state").get_json()
    rep.check(len(state["frames"]) == 2, "重启后画格仍在")
    rep.check(state["frames"][0]["sha256"] == sha(pngs[0]), "重启后图片哈希一致")
    detail = c2.get(f"/api/orders/{oid}").get_json()
    rep.check(detail["order"]["name"] == "持久化单"
              and detail["evaluation"]["uploaded_count"] == 1,
              "重启后补拍单与已上传补拍照仍在")
    r = c2.post(f"/api/orders/{oid}/confirm")
    rep.check(r.status_code == 200 and r.get_json()["ok"], "重启后仍可完成确认替换")
    rep.check(c2.get(f"/media/frame/{ids[0]}").data == rshot, "重启后确认的替换真实落盘")


# ---------------------------------------------------------------------------
# 场景 F：纯 HTML 表单流程 + 静态资源 + 健康检查
# ---------------------------------------------------------------------------

def scenario_html_flow(rep: Report) -> None:
    rep.section("场景 F：HTML 表单全流程（PRG）、静态资源、健康检查")
    app, client, _ = fresh_app(rep, "pickup-f-")

    hz = client.get("/healthz")
    rep.check(hz.status_code == 200 and hz.get_json()["ok"] is True, "/healthz 健康检查 200")

    css = client.get("/static/app.css")
    js = client.get("/static/app.js")
    rep.check(css.status_code == 200 and b"frame-card" in css.data, "CSS 静态资源可访问")
    rep.check(js.status_code == 200 and b"shot-player" in js.data, "JS 静态资源可访问")

    p1, p2 = make_png(80, 60, (30, 30, 30), "gradient"), make_png(80, 60, (200, 120, 30), "checker")
    r = client.post("/frames/add",
                    data={"images": [(io.BytesIO(p1), "h1.png"), (io.BytesIO(p2), "h2.png")]},
                    content_type="multipart/form-data", follow_redirects=True)
    rep.check(r.status_code == 200 and "已上传 2 张".encode() in r.data,
              "HTML 上传表单提交后重定向回镜头页并显示成功 flash")
    ids = get_ids(client)

    r = client.post(f"/frames/{ids[0]}/move", data={"dir": "right"},
                    follow_redirects=True)
    rep.check(r.status_code == 200, "HTML 移动表单提交后回到镜头页")
    rep.check(get_ids(client) == [ids[1], ids[0]], "HTML ← → 按钮实际交换了顺序")

    r = client.post("/orders/create",
                    data={"name": "表单流程单", "frame_ids": [ids[0], ids[1]]},
                    follow_redirects=True)
    text = r.get_data(as_text=True)
    rep.check(r.status_code == 200 and "表单流程单" in text and "逐格补拍" in text,
              "HTML 开单表单 → 补拍单详情页")
    oid = client.get("/api/orders").get_json()["orders"][0]["id"]
    items = client.get(f"/api/orders/{oid}").get_json()["evaluation"]["items"]

    for k, it in enumerate(items):
        rp = make_png(80, 60, (10 + k * 50, 200 - k * 40, 200), "gradient")
        r = client.post(f"/orders/{oid}/items/{it['id']}/upload",
                        data={"photo": (io.BytesIO(rp), f"html-r{k}.png")},
                        content_type="multipart/form-data", follow_redirects=True)
        rep.check(r.status_code == 200 and "补拍照片已上传".encode() in r.data,
                  f"HTML 第 {k + 1} 格补拍照上传 → 详情页 flash")

    r = client.post(f"/orders/{oid}/confirm", follow_redirects=True)
    rep.check(r.status_code == 200 and "整单核对通过".encode() in r.data,
              "HTML 确认表单 → 重定向详情页并提示核对通过")
    rep.check(client.get(f"/api/orders/{oid}").get_json()["order"]["status"] == "confirmed",
              "HTML 流程后订单已确认")
    rep.check(client.get(f"/media/frame/{ids[0]}").data != p1, "HTML 流程确认后目标图已更新")

    # 404 页面
    r404 = client.get("/orders/o_does_not_exist")
    rep.check(r404.status_code == 404 and "页面或图片不存在".encode() in r404.data,
              "未知订单返回友好 404 页")
    rmedia = client.get("/media/item/i_nope/reshoot")
    rep.check(rmedia.status_code == 404, "不存在的补拍照媒体 → 404")


# ---------------------------------------------------------------------------
# 场景 G：局部拖拽调序（三 ID 提交、最小改写、两窗口交错、冲突恢复）
# ---------------------------------------------------------------------------

def scenario_local_move(rep: Report) -> None:
    rep.section("场景 G：拖拽只提交三 ID；最小 SQL 改写；两窗口交错调序与冲突恢复")
    app, client, _ = fresh_app(rep, "pickup-g-")
    n = 8
    pngs = [make_png(24, 24, (i * 25 % 256, 80, 160)) for i in range(n)]
    upload_pngs(client, [(f"g{i}.png", pngs[i]) for i in range(n)])
    ids = get_ids(client)
    A, B, C, D, E, F, G, H = ids

    def order():
        return [f["id"] for f in client.get("/api/state").get_json()["frames"]]

    def positions():
        return [f["position"] for f in client.get("/api/state").get_json()["frames"]]

    # --- 1. 短拖动：只发被拖格 + 落点左右两格 ---
    r = client.post("/api/frames/move-local", json={"frame_id": A, "left_id": B, "right_id": C})
    rep.check(r.status_code == 200, "局部拖拽接口 200", str(r.status_code))
    body = r.get_json()
    rep.check([f["id"] for f in body["frames"]] == [B, A, C, D, E, F, G, H],
              "A 拖入 B|C 缺口后顺序正确", str([x[:4] for x in order()]))
    rep.check(body["changed"] is True and body["changed_count"] == 2,
              "短拖动仅 2 个画格格号变化（A 与 B）", str(body))
    rep.check(positions() == list(range(n)), "保存后格号仍连续 0..n-1")

    # --- 2. 请求体只含 3 个 ID，与镜头长度无关 ---
    local_body = b'{"frame_id": "%s", "left_id": "%s", "right_id": "%s"}' % (A.encode(), B.encode(), C.encode())
    full_payload = ('{"ids": [' + ",".join(f'"{x}"' for x in ids) + "]}").encode()
    rep.check(len(local_body) < len(full_payload) and local_body.count(b"f_") == 3,
              f"短拖动请求只含 3 个 ID（{len(local_body)}B vs 全量 {len(full_payload)}B）")

    # --- 3. 首/尾单侧留空 ---
    r = client.post("/api/frames/move-local", json={"frame_id": A, "left_id": None, "right_id": B})
    rep.check(r.status_code == 200 and order() == [A, B, C, D, E, F, G, H],
              "拖回首部（left 留空）顺序正确")
    r = client.post("/api/frames/move-local", json={"frame_id": H, "left_id": G, "right_id": None})
    rep.check(r.status_code == 200 and order() == [A, B, C, D, E, F, G, H],
              "尾部原地（right 留空）被识别为 no-op")
    rep.check(r.get_json()["changed"] is False and r.get_json()["changed_count"] == 0,
              "no-op 返回 changed=false 且不改写")

    # --- 4. SQL 只改写格号确有变化的画格：用 sqlite trace 数 UPDATE 语句 ---
    import re
    with app.app_context():
        from app.db import get_db
        from app import services as svc
        db = get_db()
        counter = {"n": 0}
        db.set_trace_callback(lambda sql: counter.__setitem__(
            "n", counter["n"] + 1) if re.match(r"\s*UPDATE\s+frames\b", sql, re.I) else None)
        counter["n"] = 0
        # 1 格短拖动（C 前移到 A|B 之间）
        res = svc.move_frame_local(db, C, A, B)
        stmts_short = counter["n"]
        changed_short = res["changed_count"]
        counter["n"] = 0
        svc.move_frame_local(db, C, A, B)  # 立刻 no-op
        stmts_noop = counter["n"]
        # 全量调序（两阶段，每格两条 UPDATE）
        counter["n"] = 0
        cur = [f["id"] for f in svc.list_frames(db)]
        svc.reorder_frames(db, cur)
        stmts_full = counter["n"]
        db.set_trace_callback(None)
    rep.check(changed_short == 2, f"短拖动实际改格号的画格数=2（实测 {changed_short}）")
    rep.check(stmts_short == changed_short + 1,
              f"短拖动 UPDATE 语句数=改格号画格数+1（停泊位），实测 {stmts_short}")
    rep.check(stmts_noop == 0, f"no-op 零 UPDATE（实测 {stmts_noop} 条）")
    rep.check(stmts_full == 2 * n, f"全量调序仍是两阶段 {2*n} 条 UPDATE（实测 {stmts_full}）")
    rep.check(stmts_short < stmts_full, "局部拖拽改写次数远少于全量调序")

    # --- 5. 两窗口交错：窗口2 先在别处保存顺序，窗口1 的旧落点失效 ---
    # 当前顺序恢复为 A B C D E F G H；窗口2 用全量接口调成 A C B D E F G H
    client.post("/api/frames/reorder", json={"ids": [A, C, B, D, E, F, G, H]})
    rep.check(order() == [A, C, B, D, E, F, G, H], "窗口2 的全量调序已保存")
    # 窗口1 仍以为 B|C 相邻，拖 A 进这个旧缺口
    r = client.post("/api/frames/move-local", json={"frame_id": A, "left_id": B, "right_id": C})
    rep.check(r.status_code == 409 and r.get_json().get("code") == "move_conflict",
              "旧落点失效 → 409 move_conflict", str(r.status_code))
    rep.check([f["id"] for f in r.get_json()["frames"]] == [A, C, B, D, E, F, G, H],
              "409 响应带回服务端最新格序供网页恢复")
    rep.check(order() == [A, C, B, D, E, F, G, H], "冲突时镜头顺序保持窗口2 保存的结果")

    # --- 6. 被拖格已在另一窗口删除 ---
    client.delete(f"/api/frames/{H}")
    r = client.post("/api/frames/move-local", json={"frame_id": H, "left_id": F, "right_id": G})
    rep.check(r.status_code == 409 and r.get_json()["code"] == "move_conflict",
              "被拖格已删 → 409 冲突")
    # 邻格被删
    r = client.post("/api/frames/move-local", json={"frame_id": A, "left_id": H, "right_id": C})
    rep.check(r.status_code == 409 and r.get_json()["code"] == "move_conflict",
              "落点邻格已删 → 409 冲突")

    # --- 7. 结构非法 → 400 ---
    for bad in (
        {"frame_id": A, "left_id": A, "right_id": B},
        {"frame_id": A, "left_id": B, "right_id": B},
        {"frame_id": "", "left_id": None, "right_id": None},
    ):
        rr = client.post("/api/frames/move-local", json=bad)
        rep.check(rr.status_code == 400, f"非法请求结构 → 400（{bad}）", str(rr.status_code))

    # --- 8. 冲突恢复后，按最新格序发起的新拖拽正常完成且连续 ---
    latest = order()
    r = client.post("/api/frames/move-local",
                    json={"frame_id": latest[-1], "left_id": latest[1], "right_id": latest[2]})
    rep.check(r.status_code == 200, "恢复最新格序后新拖拽成功")
    rep.check([f["position"] for f in r.get_json()["frames"]] == list(range(len(latest))),
              "恢复后保存的格号依旧连续")

    # --- 9. 原全量调序接口与相邻移动按钮不受影响 ---
    r = client.post("/api/frames/reorder", json={"ids": list(reversed(latest))})
    rep.check(r.status_code == 200 and [f["id"] for f in r.get_json()["frames"]] == list(reversed(latest)),
              "原全量调序接口照常可用")
    r = client.post(f"/api/frames/{latest[0]}/move", json={"dir": "left"})
    rep.check(r.status_code == 200, "相邻移动按钮接口照常可用")


def main() -> int:
    rep = Report()
    scenario_happy(rep)
    scenario_conflict(rep)
    scenario_target_deleted(rep)
    scenario_boundary_reorder(rep)
    scenario_persistence(rep)
    scenario_html_flow(rep)
    scenario_local_move(rep)

    print(f"\n{'#' * 72}\n自测汇总：通过 {rep.passed} 项，失败 {rep.failed} 项")
    if rep.failures:
        print("\n失败明细：")
        for name, detail in rep.failures:
            print(f"  - {name} :: {detail}")
        return 1
    print("全部自测通过 ✅")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
