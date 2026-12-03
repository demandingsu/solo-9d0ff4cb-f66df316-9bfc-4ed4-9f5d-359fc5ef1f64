"""SQLite 连接与表结构。

四张核心表：
- frames        当前单镜头的画格（稳定 ID，调序只改 position；换图改 sha/path）
- orders        补拍单
- order_items  补拍单的每个目标格，含开单时目标原格快照与逐格补拍照
- order_refs    每个目标在开单瞬间的紧邻前/后格快照（边界格记录为 NULL）
"""
from __future__ import annotations

import sqlite3

from flask import current_app, g

SCHEMA = """
CREATE TABLE IF NOT EXISTS frames (
    id           TEXT PRIMARY KEY,
    position     INTEGER NOT NULL UNIQUE,
    orig_name    TEXT NOT NULL,
    image_path   TEXT NOT NULL,
    sha256       TEXT NOT NULL,
    width        INTEGER NOT NULL DEFAULT 0,
    height       INTEGER NOT NULL DEFAULT 0,
    created_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS orders (
    id                  TEXT PRIMARY KEY,
    name                TEXT NOT NULL,
    status              TEXT NOT NULL DEFAULT 'open'
                        CHECK (status IN ('open', 'confirmed')),
    created_at          TEXT NOT NULL,
    confirmed_at        TEXT,
    last_check_at       TEXT,
    last_conflict_json  TEXT
);

CREATE TABLE IF NOT EXISTS order_items (
    id                    TEXT PRIMARY KEY,
    order_id              TEXT NOT NULL
                          REFERENCES orders(id) ON DELETE CASCADE,
    seq                   INTEGER NOT NULL,
    target_frame_id       TEXT NOT NULL,
    target_name           TEXT NOT NULL DEFAULT '',
    target_position       INTEGER NOT NULL,
    target_snapshot_path  TEXT NOT NULL,
    target_sha256         TEXT NOT NULL,
    replacement_path      TEXT,
    replacement_sha256    TEXT,
    replacement_name      TEXT,
    uploaded_at           TEXT
);
CREATE INDEX IF NOT EXISTS idx_order_items_order ON order_items(order_id, seq);

CREATE TABLE IF NOT EXISTS order_refs (
    id             TEXT PRIMARY KEY,
    item_id        TEXT NOT NULL
                   REFERENCES order_items(id) ON DELETE CASCADE,
    role           TEXT NOT NULL CHECK (role IN ('prev', 'next')),
    ref_frame_id   TEXT,
    ref_position   INTEGER,
    snapshot_path  TEXT,
    ref_sha256     TEXT,
    UNIQUE (item_id, role)
);
CREATE INDEX IF NOT EXISTS idx_order_refs_item ON order_refs(item_id);
"""


def get_db() -> sqlite3.Connection:
    if "db" not in g:
        conn = sqlite3.connect(str(current_app.config["DB_PATH"]))
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA busy_timeout = 5000")
        g.db = conn
    return g.db


def close_db(_exc=None) -> None:
    db = g.pop("db", None)
    if db is not None:
        try:
            db.close()
        except sqlite3.Error:
            pass


def init_db() -> None:
    db = get_db()
    db.executescript(SCHEMA)
    db.commit()
