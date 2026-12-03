# 定格补拍台（Stop-Motion Pickup Desk）

摄影师补拍定格动画时，要照着**前后画面**接动作。本项目是一个基于 **Flask + SQLite** 的
**单镜头补拍页**：剪辑师上传 PNG 排成可播放画格，可增删、调序；勾选若干格开「补拍单」，
系统留存开单当时每个目标格及其**紧邻前后格**的照片；查单时实时标出与当前镜头对不上的参考；
逐格上传补拍照片、收齐后才能确认；确认时按**换图前的镜头（开单快照）整单核对**，
目标与邻格仍是原格、照片也没换，才把所有目标格**一起替换**；位置挪动无妨；
只要有一处对不上就指出冲突，当前镜头保持原样。

网页用 Docker Compose 启动。

---

## 1. 快速开始（Docker Compose，推荐）

```bash
# 在仓库根目录（本 README 所在目录）
docker compose up --build
# 浏览器打开
open http://localhost:8000
```

- 首次启动会构建镜像 `stopmotion-pickup:latest`（Python 3.11-slim + Flask + Pillow）。
- 所有数据（SQLite、当前画格图片、补拍单快照与补拍照）写入宿主机 `./data/`，
  以 bind mount 挂到容器 `/app/data`；`docker compose down` 后数据仍在，
  再次 `up` 即恢复（模拟容器重启的持久化已由自测 E 场景覆盖）。
- 如需固定会话密钥，可在环境中设置 `SECRET_KEY`（不设则在 `data/secret_key` 自动生成并持久化）。
- 端口默认 `8000`，可用 `docker compose up --build` 前改 `docker-compose.yml` 的端口映射。
- 健康检查：`GET /healthz`（容器内 HEALTHCHECK 也使用它）。

停止：

```bash
docker compose down          # 停止并删除容器，保留 ./data
docker compose down -v       # 如需连同匿名卷清理（本项目用 bind mount，主要是删 ./data）
```

> 本仓库在交付环境中**没有 Docker 守护进程 / docker CLI**，因此未能在该沙箱内实际执行
> `docker compose build/up`；已做的等价验证见第 5 节「实测结果」与第 6 节「未完成与限制」。

## 2. 本地直接运行（无 Docker 时）

需要 Python 3.11+：

```bash
python3 -m pip install -r requirements.txt   # Flask 3.1.3 / Pillow 13.0.0
python3 run.py                              # 监听 0.0.0.0:8000
# 或：DATA_DIR=./data python3 run.py
```

环境变量：`DATA_DIR`（默认 `<仓库>/data`）、`HOST`、`PORT`、`MAX_UPLOAD_MB`（默认 64）、
`SECRET_KEY`。

## 3. 使用流程（对应需求）

1. **上传 PNG 画格**：首页拖拽/多选上传，仅接受合法 PNG（签名 + IHDR + Pillow 校验），
   按选择顺序追加到镜头末尾。
2. **排成可播放画格**：播放器支持播放/暂停、首末格、逐格、2–16 fps、循环；
   下方画格条与管理网格均显示序号、文件名、尺寸。
3. **增删 / 调序**：每格可 `← →` 相邻移动、「换图」（同 ID 更换照片）、「删」；
   也可直接拖拽卡片调序（JS 调 `POST /api/frames/reorder`，失败自动回退并提示用按钮）。
4. **勾几格开补拍单**：勾选目标格（可全选、可填单名）→「勾选格开补拍单」。
   开单瞬间为每个目标写入：
   - 目标原格照片副本 `orders/<oid>/items/<iid>/target.png`；
   - 紧邻前格 / 紧邻后格照片副本 `.../items/<iid>/refs/prev.png|next.png`
     （开单时位于镜头边界则记录为「边界、无邻格」）；
   - 数据库同时记录稳定画格 ID、当时位置、SHA-256。
5. **查单**：`/orders` 列表显示每张单的收齐进度与冲突数；`/orders/<id>` 逐格并排展示
   「开单留存照片 vs 当前镜头照片」，并实时核对：
   - `target_missing` / `ref_missing`：原格 ID 已从当前镜头删除；
   - `target_changed` / `ref_changed`：同一画格 ID 还在，但 SHA-256 变了（照片被换）；
   - 位置（position）**不参与比对**——调序、目标与邻格角色互换都算一致。
   对不上的卡片红框标出，顶部汇总全部冲突及中文说明。
6. **逐格上传补拍照片**：每个目标条目一个 PNG 上传位，可重复上传覆盖（保留新版本文件）；
   进度 `已收 x/y`。**未收齐时确认按钮禁用**，服务端再次强制返回 `not_ready`。
   接片前订单页顶部始终有当前剪辑播放器，可随时预览。
7. **确认接片**：点击「核对整单并确认接片」，服务端重新按开单快照核对整单：
   - 全部一致 → 先把每张补拍照写为目标画格的新版本文件，再在**一个 SQLite 事务**内
     更新所有目标格的路径/哈希/尺寸/文件名并把订单置为 `confirmed`；
     所有目标**一起替换**，邻格与顺序不动；
   - 任一冲突 → 不落任何画格改动，返回 409 与冲突清单；HTML 路径直接渲染
     「确认未执行……当前镜头保持原样」报告（HTTP 409），订单保持 `open`、已传补拍照保留。
8. 已确认单可查看接片结果与永久保留的开单原片快照；也可删除订单记录（不影响当前镜头）。

## 4. 代码结构与接口

```
/workspace
├── Dockerfile                 # python:3.11-slim，CMD python run.py，含 /healthz HEALTHCHECK
├── docker-compose.yml         # 服务 pickup-web，8000 端口，./data:/app/data
├── requirements.txt          # Flask==3.1.3, Pillow==13.0.0
├── run.py                    # 入口：create_app() + app.run
├── tests/
│   └── selftest.py           # 96 项端到端断言（Flask test client + 标准库造 PNG）
└── app/
    ├── __init__.py           # 应用工厂、密钥持久化、404/413/500 处理
    ├── config.py             # DATA_DIR / 上传上限等配置
    ├── db.py                 # SQLite 连接、Schema、外键、WAL
    ├── imaging.py            # PNG 签名/IHDR 解析 + Pillow 校验 + SHA-256 + 文件名清洗
    ├── util.py               # 时间戳、ID、原子写文件
    ├── services.py          # 全部领域逻辑：画格操作、开单快照、核对、上传、确认事务
    ├── routes.py             # HTML 路由（PRG）+ 图片媒体路由 + /healthz
    ├── api.py                # JSON API（/api/...，与 HTML 共用 services）
    ├── templates/             # base / index / orders / order_detail / error / _player
    └── static/               # app.css（影棚暗色胶片风）、app.js（播放器/上传/拖拽/勾选）
```

数据模型（SQLite）：

- `frames(id, position UNIQUE, orig_name, image_path, sha256, width, height, 时间戳)`
  —— 画格身份是稳定 `id`；调序只改 `position`（两阶段负值写入规避唯一约束冲突）；
  换图/确认替换产生新的版本文件并更新指针与哈希，不覆盖历史文件。
- `orders(id, name, status[open|confirmed], created_at, confirmed_at, last_check_at,
  last_conflict_json)`
- `order_items(id, order_id, seq, target_frame_id, target_name, target_position,
  target_snapshot_path, target_sha256, replacement_path/sha256/name, uploaded_at)`
- `order_refs(id, item_id, role[prev|next], ref_frame_id, ref_position,
  snapshot_path, ref_sha256)`（边界邻格的 ID/快照为 NULL）

主要路由：

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/` | 单镜头补拍页（上传、播放器、画格网格、开单条） |
| POST | `/frames/add` | 多 PNG 追加（表单字段 `images`） |
| POST | `/frames/<id>/move` | 相邻移动（`dir=left/right`） |
| POST | `/frames/reorder` | 表单式全量重排（`frame_ids`） |
| POST | `/frames/<id>/replace` | 同格换图（字段 `image`） |
| POST | `/frames/<id>/delete` | 删除画格并重排 |
| POST | `/orders/create` | 勾选开单（`frame_ids` 多值、`name`） |
| GET | `/orders` / `/orders/<id>` | 单列表 / 查单详情（实时核对 + 上传 + 确认） |
| POST | `/orders/<oid>/items/<iid>/upload` | 逐格补拍照（字段 `photo`） |
| POST | `/orders/<oid>/confirm` | 整单核对确认；冲突渲染 409 报告 |
| POST | `/orders/<oid>/delete` | 删除订单及其快照 |
| GET | `/media/frame/<id>`、`/media/item/<iid>/target|reshoot`、`/media/ref/<rid>/snapshot` | 图片字节（带 `?v=sha` 缓存刷新） |
| GET/POST/DELETE | `/api/state`、`/api/frames...`、`/api/orders...` | 同能力的 JSON API（自测与集成用） |
| GET | `/healthz` | 健康检查（DB SELECT 1） |

核对判定的唯一事实来源是 `services.evaluate_order()`，HTML 页面、列表冲突数、
API 与确认前校验全部调用它，避免多处规则不一致。

## 5. 自测与实测结果

### 5.1 自动化端到端自测（96 项断言，全部通过）

环境：Python 3.11.2，Flask 3.1.3，Pillow 13.0.0（依赖安装在 `/tmp/pylibs`）；
脚本用标准库 `zlib/struct` 现场生成合法 PNG，用 Flask test client 走完整路由与服务层，
每个场景使用独立临时 `DATA_DIR`。

```bash
PYTHONPATH=/tmp/pylibs python3 tests/selftest.py   # 有正常装依赖的环境可直接 python3 tests/selftest.py
# 结果：exit=0
# 自测汇总：通过 96 项，失败 0 项
# 全部自测通过 ✅
```

六个场景及断言数（按 `check()` 调用计）：

- **A 顺利流程（47 项）**：5 张 PNG 上传与尺寸解析；非 PNG 拒绝；空勾选开单拒绝；
  B/C/D 开单后 6 条前后邻格指针与快照字节逐一等于开单原图；
  开单后大幅调序 + 相邻移动，核对仍全部一致；只传 1/3 时确认返回 `not_ready`（缺 2 格）；
  HTML 按钮未收齐带 `disabled`、收齐后无 `disabled`；确认前当前镜头仍是原图；
  收齐后确认 200 且 3 个目标一起替换，B/C/D 媒体字节 == 补拍照、A/E 原样、DB 哈希同步；
  开单目标/邻格快照仍是换图前字节；详情与列表显示已确认；重复确认 409。
- **B 邻格换图冲突（15 项）**：开单选 B（前 A 后 C）并上传补拍照；剪辑师把后邻 C
  同 ID 换图；API 实时核对给出 `ref_changed` 且文案指明「紧邻后格」；
  查单 HTML 出现冲突标题、`ref-card mismatch` 红框与「对不上：照片已换」；
  API 与 HTML 确认均返回 409（HTML 渲染「确认未执行……当前镜头保持原样」）；
  **确认前后全镜头哈希字典完全相等**，目标 B 仍为原图、补拍照未应用，订单仍 open 且补拍照保留。
- **C 目标格删除（5 项）**：删除目标 B → `target_missing`；确认 409；其余画格字节不变。
- **D 边界 + 调序（7 项）**：首格目标的前邻记录为边界（无快照）、后邻有快照；
  两格互换位置后核对无冲突并确认成功，目标替换、邻格原样。
- **E 持久化/重启（8 项）**：同一 `DATA_DIR` 下新建第二个应用实例（模拟容器重启），
  `secret_key`、`app.db`、订单快照目录落盘；画格/订单/已传补拍照仍在，重启后确认替换成功且字节落盘。
- **F 纯 HTML 表单流程（14 项）**：`/healthz`、CSS/JS 静态资源 200；
  HTML 多文件上传（follow redirects + flash）；HTML 移动表单真实交换顺序；
  HTML 开单 → 详情；两格 HTML 逐格上传 flash；HTML 确认 → 成功 flash 且 API 状态 confirmed；
  未知订单 404 友好页；缺失补拍照媒体 404。

### 5.2 真实 WSGI 服务器 + curl HTTP 冒烟

用与容器相同的入口启动（`DATA_DIR=/tmp/shot-smoke-data python3 run.py`，监听 8000），
用 curl 走真实 HTTP：

- `GET /healthz` → `{"ok":true,"service":"stopmotion-pickup"}`；
- `POST /frames/add`（curl `-F` 4 张 PNG）→ 302 回 `/`，`/api/state` 见 4 格按序入库；
- 开单选第 2、3 格 → 两次 `-F` 上传补拍照均 200 → `POST /api/orders/<oid>/confirm`
  → 200 `code=confirmed`，`applied` 含 2 个目标及新 SHA-256；
- `GET /media/frame/<F2>` 字节与补拍照 `cmp` 一致；`GET /media/item/<I1>/target`
  字节与开单时 `frame-2.png` 一致（快照留存有效）；`/`、`/orders`、订单详情均 200；
- 冲突链路：第二单选第 4 格并传补拍照，随后把其前邻 F3 换图 → 确认返回
  `code=conflict, conflicts=['ref_changed'], http=409`；HTML 表单确认同样 409；
  `GET /media/frame/<F4>` 与原 `frame-4.png` `cmp` 一致（冲突后镜头保持原样）；
  冲突详情页 HTML 含「处与当前镜头对不上的参考」与 `ref-card mismatch`；
  服务器日志无 Traceback/500（409 为预期响应）。

另外：`python -m compileall` 对 `app/`、`run.py`、`tests/selftest.py` 编译通过；
`docker-compose.yml` 经 PyYAML 解析，服务 `pickup-web` 的 build/ports/volumes 结构正确。

## 6. 未完成的部分 / 已知限制（如实说明）

1. **未能在本沙箱实际运行 Docker Compose**：环境中没有 `docker`/`podman` CLI 与
   Docker 守护进程，当前用户为非 root（uid 1001），无法安装/启动。已验证：
   Compose YAML 语法与结构、Dockerfile 指令、`requirements.txt` 锁定版本与本地实测版本一致
   （Flask 3.1.3 / Pillow 13.0.0 / Python 3.11），且应用以 Dockerfile 中相同的
   `python run.py` 入口在真实端口完成了 HTTP 冒烟。**在有 Docker 的机器上执行
   `docker compose up --build` 应可直接运行，但这一步本环境未执行。**
2. **前端 JS 未做真实浏览器自动化测试**：播放器、拖拽调序、文件拖放、快捷键等只做了
   代码实现与静态资源可达性验证；业务正确性由 Flask test client / curl 在服务端与
   模板渲染层覆盖。所有 JS 增强功能都有原生表单按钮兜底（增删、移动、换图、上传、确认）。
3. **单镜头、单用户、无鉴权**：应用管理一个镜头序列，面向剪辑师本机/小团队内网使用；
   没有登录、多镜头/多项目、权限与审计用户概念。
4. **仅支持 PNG**：不接受 JPEG/视频；单次请求总体上限约 72MB、单图默认 64MB
   （`MAX_UPLOAD_MB` 可调）。
5. **不做磁盘 GC**：画格换图/确认替换的旧版本图片文件保留在 `frames/<id>/` 下
   （订单快照本身是独立副本），便于追溯；删除画格也不删图片文件，删除订单才清理该单目录。
   长期使用需要自行清理或加 GC。
6. 查单核对为**打开页面/点击确认时实时计算**，没有 WebSocket 自动推送或定时轮询
   （列表页冲突数在每次加载时计算）。
7. 未实现视频/帧序列导出、洋葱皮、绘图标注、协作锁等超出本次需求的功能。

## 7. 交付文件核对

实现完成后在 `/workspace` 实际新增（`git status` 均为未跟踪新文件，未代为提交）：

- 工程：`Dockerfile`、`docker-compose.yml`、`.dockerignore`、`.gitignore`、`requirements.txt`、`run.py`
- 应用：`app/__init__.py`、`config.py`、`db.py`、`imaging.py`、`util.py`、`services.py`、
  `routes.py`、`api.py`
- 模板：`app/templates/base.html`、`index.html`、`orders.html`、`order_detail.html`、
  `error.html`、`_player.html`
- 静态：`app/static/app.css`、`app/static/app.js`
- 测试与文档：`tests/selftest.py`、`README.md`

运行期数据目录默认 `/workspace/data`（已被 `.gitignore` 忽略）；自测使用系统临时目录，
HTTP 冒烟使用 `/tmp/shot-smoke-data`，均未在仓库内留下运行数据。
