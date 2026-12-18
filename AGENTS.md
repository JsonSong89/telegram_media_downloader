# AGENTS.md — telegram_media_downloader（JsonSong89 fork）

给在本仓库工作的 agent / 协作者。只写不做就会踩坑的事。

## 项目身份与来源（fork 链）

- 原始项目：`Dineshkarthik/telegram_media_downloader`（2019-07 起）
- 上游主维护 fork：`tangyoha/telegram_media_downloader`（中文续写，v2.2.6）
- **本仓库 fork 自**：`https://github.com/JsonSong89/telegram_media_downloader`
  - 当前基线 commit：`3cedf20c1bb94798ed1b95f5cf40079f098cca09`
    （= tangyoha/master 2026-12-04 `docs: add Swiftproxy sponsor to README`）
  - 与 tangyoha 相比目前仅锁定了 Kurigram 依赖（`requirements.txt`），**代码层尚未适配**；后续所有改动都在本仓库进行
- 功能定位：Telegram 媒体下载 / 转发 / 监听工具。核心是**用户账号 MTProto 客户端**
  （能读频道/群组历史、**收藏夹 `chat_id: me`**、下载大文件），不是 Bot API。

## 关键依赖（必读）

- MTProto 库：**Kurigram 2.2.28**（Pyrofork 现名，`requirements.txt` 已锁 `Kurigram==2.2.28`）。
  - 旧依赖 `tangyoha/pyrogram` 的 `patch` 分支 = Pyrofork `0cda4f9`（v2.1.22，TL Layer 184，2024-07-08）
    + tangyoha 的 2 个补丁（`5adb993 fix: get session`、`51a100c fix: can not use proxy`）
  - 上游原版 `pyrogram/pyrogram` 已归档（最后代码提交 2023-04-30，v2.0.106）
  - tangyoha fork 的两个补丁 Kurigram 上游均已覆盖（详见 `doc/升级与技术债.md` §2）；
    **代码层 `HookClient` 尚未适配 Kurigram**（升级后 connect/start 覆写、Cache import 待改）
  - `PyTgCrypto` 在 PyPI 无 cp315 wheel/sdist，`requirements.txt` 锁到源码提交 v1.2.12
  - 本机已有 `.venv`（Python 3.15.3，已装 runtime 依赖）；dev-requirements 尚未升级/安装
- 其他运行时依赖：`PyYAML` 已升到 `6.0.5`；`flask 2.2.2`、`Werkzeug 2.2.2`、`loguru 0.6.0`、
  `rich 12.5.1`、`ply 3.11`、`ruamel.yaml 0.17.21`、`pycryptodome 3.18.0` 仍偏老（待升级）；
  `PyTgCrypto` 已升到 1.2.12（源码构建）
- 本机：`python3` = 3.15.3（uv 管理，`/root/.local/bin/python3`）；系统 `/usr/bin/python3` 仍为 3.11.2；`uv` 0.14.0 在 `/root/.local/bin/uv`

## 目录结构

```
media_downloader.py         主入口：客户端启动、下载队列/worker、下载重试
module/
  app.py                    配置(Application)、TaskNode、状态机、yaml 持久化
  bot.py                    Bot 命令层（遥控器；实际执行走用户客户端）
  pyrogram_extension.py     HookClient/HookSession、转发/上传/caption/状态上报
  get_chat_history_v2.py    raw messages.GetHistory 分页（含收藏夹 me）
  send_media_group_v2.py    raw API 发媒体组
  web.py                    Flask Web UI（layui 静态资源）
  database.py               MySQL/SQLAlchemy 引擎、配置（config.yaml mysql 段 + TDL_MYSQL_* 环境变量）、启动 fail-fast
  models.py                 ORM 模型（tasks/download_history/media_fingerprints/chat_progress）
  migrate_data.py           旧 data.yaml/config.yaml 动态状态一次性迁移到 MySQL
  repository.py             运行期数据访问（chat_progress/download_history/media_fingerprints）
  task_store.py             任务 ID(MMDD-N)/pending message 队列/崩溃恢复
  throttle.py               全局冷却（FLOOD_WAIT）与低速限速检测状态
  notify.py                 通知回调枢纽
  filter.py                 ply 实现的 download_filter 表达式 DSL
  cloud_drive.py            rclone 上传（aligo 已定移除，待清理）
  language.py               多语言(EN/ZH/RU/UA)
utils/                      format / crypto / meta_data / file_management / updates 等
tests/                      pytest（约 2.6k 行）
migrations/                 Alembic 迁移脚本（初始 0001_initial）
doc/                        场景文档（索引见 doc/README.md）
.agents/skills/             pi / Agent Skills 规范的项目内 skill（SKILL.md）
config.yaml / data.yaml     配置与下载进度（运行期状态，勿提交真实凭据）
```

## 文档维护规则

- **方案/需求先行**：非平凡功能先写进 `doc/`，再实现；`doc/README.md` 是索引。
- 优化文档：`doc/功能优化.md` 是总览（依赖/冲突/路线图）；
  子文档 `doc/升级与技术债.md`（Kurigram + Python 3.15 + hack 清理）、
  `doc/核心功能优化.md`（Hermes 吸收、MySQL 历史+去重、资源包索引）、
  `doc/Web交互优化.md`（Web 控制台，React + Vite SPA）。索引见 `doc/README.md`。
- skill 统一放 `.agents/skills/<name>/SKILL.md`（Agent Skills 规范，frontmatter 含 `name`/`description`）；
  不用 `.claude/skills/`。
- 一次性流水/临时数据放 `memory/`（不要混进 `doc/`）。
- 用户明确要求「先文档、不动手」时，只维护文档，不改代码。

## 当前决策（2026-12 定调）

1. 先把 `doc/` 维护好，不急着动代码。
2. **暂缓 Node.js 重写**；继续 Python 路线（Web 前端例外：已定 React + Vite SPA）。
3. 优化吸收方向：Hermes（任务持久化/崩溃恢复/FLOOD_WAIT/事件驱动监听等）、
   **MySQL 单库**（外部服务，SQLAlchemy 2.x + Alembic + PyMySQL；不可用 fail-fast；
   旧 `data.yaml` 一次性迁移后 **yaml 只放配置**）下载历史 + 跨频道去重、资源包索引、Web 控制台强化。
   整理器与 SHA-256 内容去重放 P2。
4. 依赖升级方向：**Python 直接 3.15**（`.venv` 已建）；**Kurigram 2.2.28 已锁版本**，
   先做代码适配（HookClient），再升级其余依赖；**移除 aligo**。

## 验证（默认不主动跑）

- 单测：`pytest`（`make test` 需要 pytest/pytest-cov 等 dev 依赖）
- 静态检查：`make static_type_check`（mypy）、`make pylint`
- 改文案/文档不跑测试；只有用户要求 push / 打 tag 时才跑验证。
- 真实联调需要 Telegram 用户账号 + 测试频道/收藏夹；无法纯单测覆盖的改动在文档中写明待实测项。

## 红线

- **不主动 push**：改动先本地 commit，等用户明确要求再推。
- 不提交真实 `api_id/api_hash/bot_token/session` 文件、`config.yaml`/`data.yaml` 中的真实值。
- 不破坏收藏夹/历史分页/大文件下载/代理这些核心能力；改动前先对照 `doc/功能优化.md` 与对应子文档的兼容性说明。
