"""容器 / 本地统一入口：python run.py"""
from app import create_app
from app.config import HOST, PORT

app = create_app()

if __name__ == "__main__":
    # 单镜头补拍工具，面向剪辑师本机/小团队使用，Werkzeug 自带服务器足够
    app.run(host=HOST, port=PORT, debug=False)
