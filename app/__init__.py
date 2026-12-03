"""Flask 应用工厂。"""
from __future__ import annotations

import secrets
from pathlib import Path

from flask import Flask, jsonify, render_template

from . import config as cfg
from .db import close_db, init_db


def _load_secret_key(data_dir: Path) -> str:
    import os

    if os.environ.get("SECRET_KEY"):
        return os.environ["SECRET_KEY"]
    key_file = data_dir / "secret_key"
    if key_file.exists():
        key = key_file.read_text(encoding="utf-8").strip()
        if key:
            return key
    key = secrets.token_hex(32)
    key_file.write_text(key, encoding="utf-8")
    try:
        key_file.chmod(0o600)
    except OSError:
        pass
    return key


def create_app(config_overrides: dict | None = None) -> Flask:
    app = Flask(__name__)

    data_dir = cfg.data_dir()
    # 按本次生效的 DATA_DIR 建目录（测试中同一进程会切换数据目录）
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "images" / "frames").mkdir(parents=True, exist_ok=True)
    (data_dir / "images" / "orders").mkdir(parents=True, exist_ok=True)

    app.config.update(
        SECRET_KEY=_load_secret_key(data_dir),
        DATA_DIR=data_dir,
        DB_PATH=data_dir / "app.db",
        IMAGES_DIR=data_dir / "images",
        FRAMES_DIR=data_dir / "images" / "frames",
        ORDERS_DIR=data_dir / "images" / "orders",
        MAX_UPLOAD_MB=cfg.MAX_UPLOAD_MB,
        MAX_UPLOAD_BYTES=cfg.MAX_UPLOAD_BYTES,
        MAX_CONTENT_LENGTH=cfg.MAX_UPLOAD_BYTES + 8 * 1024 * 1024,
        JSON_AS_ASCII=False,
    )
    if config_overrides:
        app.config.update(config_overrides)

    app.teardown_appcontext(close_db)

    with app.app_context():
        init_db()

    from .routes import bp as web_bp
    from .api import bp as api_bp

    app.register_blueprint(web_bp)
    app.register_blueprint(api_bp)

    # 友好的错误页 / JSON 错误
    @app.errorhandler(404)
    def not_found(_err):
        if _request_wants_json():
            return jsonify(error="资源不存在"), 404
        return render_template("error.html", code=404,
                               message="页面或图片不存在，可能已被删除。"), 404

    @app.errorhandler(413)
    def too_large(_err):
        msg = f"上传内容超过单次上限 {app.config['MAX_UPLOAD_MB']}MB。"
        if _request_wants_json():
            return jsonify(error=msg), 413
        return render_template("error.html", code=413, message=msg), 413

    @app.errorhandler(500)
    def server_error(_err):
        if _request_wants_json():
            return jsonify(error="服务器内部错误"), 500
        return render_template("error.html", code=500,
                               message="服务器开小差了，请查看日志或重试。"), 500

    return app


def _request_wants_json() -> bool:
    from flask import request

    if request.path.startswith("/api/"):
        return True
    accept = request.headers.get("Accept", "")
    return "application/json" in accept
