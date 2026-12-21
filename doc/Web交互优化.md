# Web 交互优化

> 归属：[功能优化总览](功能优化.md) 的子文档。范围：Web 控制台信息架构、API 清单、
> 前端形态、登录与安全、实时状态。依赖 [升级与技术债.md](升级与技术债.md) 的 Flask 3 升级
> 与 [核心功能优化.md](核心功能优化.md) 的数据层 API。
> 状态约定：`待评估` → `计划` → `进行中` → `已完成` / `暂缓` / `不做`

## 1. 现状（已核对代码）

- 后端：`module/web.py`，Flask 2.2.2 + flask-login，路由很少：
  `/login`、`/`、`/get_download_status`、`/set_download_state`、`/get_app_version`、`/get_download_list`
- 模板：`module/templates/index.html`、`login.html`；静态资源：`module/static/`（layui + crypto-js AES）
- 状态：`module/download_stat.py` 全局 dict（下载速度/结果/状态），进程内共享
- 安全现状（待改）：
  - `_flask_app.secret_key = "tdl"` 硬编码
  - 登录用户表 `web_login_users` 来自配置 `web_login_secret`，明文比对；前端用 AES-CBC 加密口令
  - 无 CSRF、无登录限流、未见 `SameSite` 配置
- 并发与数据：下载状态为内存态，无任务/历史持久化查询接口（依赖核心功能的数据层）

## 2. 可吸收的参考实现

- Hermes：原生 HTML/CSS/JS 新 UI，4 标签页 + 暂停/恢复/删除/重试/搜索/无限滚动，
  并发数下拉动态调整，失败列表 + 重试，静默限速横幅
- bohe-bike：React 19 + Vite + TS SPA（NIGHT/LAB 主题），
  仪表盘/结果归档/整理计划/频道订阅/实时 SSE 日志/在线设置
- since25：Tasks 页提交资源包/评论链接、Prescan 预扫选择、资源包/频道/关键词监控页面
- imHansiy：细粒度任务暂停/恢复/取消、WebDAV 状态
- omwk：移动端响应式
- hylqs97：登录/onboarding 布局、频道下载目录直达、按 views/reactions 排序

## 3. 信息架构与 API 清单（先设计，后实现）

先出「页面 → 接口 → 数据来源」清单，再决定前端形态。初步页面与接口草案：

| 页面 | 主要接口（草案） | 数据来源 |
|---|---|---|
| 仪表盘/概览 | 总速度、队列长度、任务状态计数、限速横幅状态 | `download_stat` + MySQL `tasks` |
| 下载队列/任务 | 列表/分页/暂停/恢复/取消/重试/删除/动态并发 | MySQL `tasks` |
| 下载历史/归档 | 按状态/频道/关键词分页查询、单条/批量重试、移除指纹 | MySQL `download_history` / `media_fingerprints` |
| 频道与配置 | 读/写配置项（脱敏）、启停、语言、过滤规则 | `config.yaml` 配置层（yaml 只放配置；任务/进度等动态状态在 MySQL） |
| 资源包（P1 后） | 包列表/筛选/补扫/提交下载、频道扫描进度、关键词规则 | MySQL 索引表 + 扫描器 |
| 实时状态/日志 | SSE 或轮询：速度、进度、日志尾部、限速/冷却状态 | `download_stat` + 日志缓冲 |
| 登录 | 登录/登出、会话保持、可选 2FA/口令哈希 | 配置 `web_login_secret`（改造后） |

设计原则：

- 后端先提供稳定 JSON API（不把业务逻辑塞进模板），前端（React SPA）只消费 API
- 所有写操作要幂等/可重试，状态以 MySQL 为准（外部 MySQL 不可用时启动即退出），内存态只做实时指标缓存
- 新增接口统一 `@login_required`，写接口加 CSRF 或同源校验

## 4. 前端形态（已定：React + Vite SPA）

**决策（2026-12-18）：选 B —— React + Vite + TypeScript SPA**（参考 bohe-bike）。

- 后端：`module/web.py` 只保留 **JSON API** + 静态资源托管（不再渲染业务模板；登录页可保留极简入口）
- 前端：独立目录（如 `web/`）用 Vite + React + TS 构建，产物输出到 Flask 静态目录或独立发布；
  本机 Node 已可用（v26.13.1），构建链只在开发/打包阶段需要
- 注意：「暂缓 Node 重写」只针对后端（不重写下载/Bot 核心），前端构建链不影响该决策
- 实施时机：Flask 3 升级（1B）完成、MySQL 数据层 API 就绪后开始
- 可复用参考：bohe-bike 的主题/页面结构、Hermes 的交互细节（暂停/恢复/重试/搜索/无限滚动）

## 5. 安全加固（与 Flask 3 升级同批，P1，已落地后端部分）

- [x] `secret_key` 改为环境变量 `TDL_WEB_SECRET_KEY` / 启动随机生成，移除硬编码 `"tdl"`
- [x] 登录口令支持 `sha256:<hex>` 哈希存储（兼容明文配置），比较改 `hmac.compare_digest`；
      前端 AES-CBC 传输暂保留兼容，后续随 SPA 切 HTTPS 直传
- [x] 会话 Cookie 加 `SameSite=Lax`/`HttpOnly`/`Secure`（`TDL_WEB_COOKIE_SECURE` 控制）
- [x] 登录失败限流（同 IP 5 次/5 分钟返回 429）；`/api/config` 脱敏不返回 api_id/api_hash/token
- [x] `/api/*` 写接口同源校验（Origin/Referer 与 Host 比对，跨源 403）
- [ ] 完整 CSRF token（SPA 上线后加）

## 5.1 已落地 JSON API（后端）

- `GET /api/status`：下载状态/速度、throttle 冷却与限速状态、`tasks` 状态计数、当前并发
- `GET /api/tasks`：`tasks` 分页查询（status/chat_id/limit/offset），返回 `message_id`（从 payload/task_key 解析）
- `POST /api/tasks/retry-failed`：把选中的（`task_keys`）或全部（`all: true`）`failed` 消息下载任务重置为 `pending` 并清空 `error`/`finished_at`，由 `pending_queue_loop` 自动重新入队；不处理非 `download_message` 任务
- `GET /api/tasks` 新增 `task_type` 过滤与 `total` 返回；`POST /api/maintenance/cleanup-temp` 清理超过 `max_age_days`（默认 1 天）的 `.temp/.bak` 临时文件
- `GET /api/history`：`download_history` 查询（status/chat_id/limit）
- `DELETE /api/fingerprints/<file_unique_id>`：移除去重指纹
- `GET/POST /api/concurrency`：读取/调整并发（1–6，调用 `app.set_concurrency` 动态增删 worker）
- `GET /api/config`：脱敏配置（语言/路径/媒体类型/并发/去重开关等）
- `GET /api/events`：SSE 实时状态流（速度/状态/冷却限速，2s 推送）
- `GET /api/downloads`：本次运行内存中的下载条目（进度/速度/状态：downloading/success/failed/skipped）
- `POST /api/download-state`：暂停/继续下载（`{"state":"pause"|"continue"}`）
- `GET /api/packages`、`GET /api/packages/<id>/items`、`GET /api/scan-state`、
  `GET/POST /api/keyword-rules`、`DELETE /api/keyword-rules/<id>`：资源包与关键词规则
- `GET /api/packages/<id>/items/<item_id>`：条目详情（DB 全字段 + 实时 Telegram 消息全量 JSON）
- `POST /api/packages/<id>/items/<item_id>/download`、`POST /api/packages/<id>/download`：
  单条 / 全部待下载条目加入下载队列（经 `app.enqueue_download_messages` 回调）
- `POST /api/packages/scan`：Web 触发频道资源包扫描（后台调度，重复扫描 409）；
  支持 `min_id`/`max_id` 消息 ID 范围与 `start_date`/`end_date` 日期范围过滤
- `GET /api/packages/<id>/items` 支持 keyset 分页与过滤：`limit`/`cursor`/`order=asc|desc`/
  `keyword`/`downloaded`/`types`/`exclude_types`，返回 `total`/`has_more`/`next_cursor`（不再用深 offset；缺日期时后台异步回填，不阻塞请求）；
  `types`/`exclude_types` 支持逗号分隔的媒体类型或分类（image/photo、video、audio、document、archive、animation、other）
- `PATCH/DELETE /api/packages/<id>`：编辑标题/类型、删除资源包及其条目
- `POST /api/packages/<id>/prune`：清理旧条目（`keep_last` / `min_id` / `before_date`）
- `DELETE /api/packages/<id>/items/<item_id>`：删除单个条目
- `POST /api/packages/<id>/backfill-dates`：后台补全缺失的消息日期（列表请求也会自动触发全包回填）
- `GET /app`（及 `/`）：托管构建后的 React SPA（`web/` 源码，`npm install && npm run build` 已验证通过，产物提交到 `module/static/spa`）；
  `/` 在 SPA 已构建时直接渲染 SPA，未构建时回退旧 layui 模板
- 未登录访问 `/api/*` 返回 JSON 401（页面访问仍重定向 `/login`），SPA 收到 401 自动跳登录页
- 旧接口 `/get_download_status`、`/set_download_state`、`/get_app_version`、
  `/get_download_list` 保留兼容；`/get_download_list` 新增 `status` 字段，旧模板表格新增“状态”列

## 5.2 SPA 页面（已落地）

`web/src/App.tsx`（深色响应式样式 `web/src/styles.css`，无额外 UI 依赖）：

- 顶栏：运行/暂停状态、总速度、活跃下载数、并发数下拉（实时调 `/api/concurrency`）、暂停/继续按钮
- 概览：状态卡片、冷却/静默限速横幅、任务状态计数、当前下载（进度条/速度/状态）
- 下载：按状态筛选（全部/下载中/失败/已跳过/成功），显示进度、速度、状态
- 任务：`/api/tasks` 分页查询，支持状态/频道过滤；新增失败任务管理区：一键查出 `failed` 消息任务、多选/全选、恢复选中、恢复全部失败（显示频道/消息 ID/错误/更新时间）
- 历史：`/api/history` 查询，支持状态/频道过滤与移除去重指纹
- 资源包：触发频道扫描（支持消息 ID / 日期范围过滤）、资源包列表/条目查看
  （keyset 翻页、ID 升降序切换、文件名搜索、消息日期、查看全量 JSON 详情、单条/全部加入下载）、
  资源包编辑/删除/清理旧条目/重扫、条目删除
- 关键词规则：独立页面，说明条件语义（必须/包含/排除）与当前状态（P2 监控任务未接入），
  支持新增/启停/删除规则
- 配置：`/api/config` 脱敏配置展示

## 6. 待定

- [x] 前端形态 → **React + Vite SPA**（见 §4）
- [ ] 登录/会话安全方案（见 §5）
- [x] 加 SSE 实时状态流 `/api/events`（前端消费与断线重连待完善）
- [x] 动态并发由 Web API `/api/concurrency` 控制（1–6）
- [ ] 资源包页面在 P1 是否一起上（依赖核心 §3）

## 7. 依赖与实施顺序

1. 1B：Flask/Werkzeug/flask-login 升到兼容 Python 3.15 的版本 + 安全项 §5
2. 2.0：MySQL 数据层（单库：tasks/history/fingerprints）提供查询接口
3. 3.1：信息架构 + API 清单定稿（本文 §3）
4. 3.2：搭建 `web/`（Vite + React + TS）骨架与登录/鉴权对接
5. 3.3：按页面分批实现（先队列/历史/状态，再配置/资源包/SSE）

## 8. 变更记录

- 2026-12-18：从 `doc/功能优化.md` 拆出（原 §5 Web 控制台强化）；补充现状路由/安全核对、
  API 清单草案与依赖顺序。
- 2026-12-18：按决策更新——前端定为 **React + Vite SPA**；数据源由 SQLite 改为 MySQL。
- 2026-12-18：配置页数据源明确为 `config.yaml`（yaml 只放配置，动态状态在 MySQL）。
- 2026-12-18：落地 Web 后端 JSON API（status/tasks/history/fingerprints/concurrency/config）
  与安全加固（secret_key/哈希口令/限流/SameSite/同源/脱敏）；React SPA 前端待搭建。
- 2026-12-19：资源包条目日期只显示 Telegram 消息日期（不再回退到入库时间）；缺失日期改为全包后台回填并自动刷新；
  移动端样式优化（顶部/标签横向滚动、工具栏自适应、表格横向滚动不挤压、弹窗与表单单列）。
- 2026-12-19：资源包条目翻页改为 keyset 游标 + 升降序切换；修复翻页慢（移除请求内同步 Telegram 日期回填，
  改为后台异步）；新增资源包编辑/删除、旧条目清理（keep_last/min_id/before_date）、单条删除与重扫入口。
- 2026-12-19：资源包条目接口改为分页（默认 100/页，修复此前固定 limit=500 导致只看到前 500 条的问题）；
  扫描支持消息 ID 与日期范围过滤。
- 2026-12-20：资源包条目新增媒体类型筛选：可按类型只看（视频/图片/文档/压缩包等），
  也可勾选隐藏图片、压缩包、音频、动画、文档；分页游标随筛选条件重置。
- 2026-12-21：任务页新增失败任务批量恢复：`POST /api/tasks/retry-failed`，支持勾选/全部恢复，重置为 pending 由队列自动重跑。
  恢复后默认断点续传；下载完成/续传校验发现大小不符时自动丢弃断点从头重下一次（仍失败才标记 failed）。
  同时修复目标文件存在但大小不符时误判“已下载跳过”的问题。
- 2026-12-21：任务页失败任务列表显示总数/截断提示，新增“清理过期临时文件”按钮（调用 `cleanup-temp`）；
  任务状态计数与错误原因落库展示；并发调整持久化到 config.yaml。
- 2026-12-18：资源包条目新增 `message_date`（迁移 0003，旧条目首次查看时从 Telegram 回填）、
  条目详情 JSON 与加入下载能力。
- 2026-12-18：下载列表增加状态字段（`module/download_stat.py` 记录 downloading/success/failed/skipped，
  旧模板与 SPA 均展示）；新增 `/api/downloads`、`/api/download-state` 与 API 401 JSON；
  SPA 扩展为概览/下载/任务/历史/资源包/配置六个页面，`/` 默认渲染 SPA。
