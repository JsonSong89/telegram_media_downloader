---
name: pyrogram-telegram-bot-techniques
description: telegram_media_downloader 的 Pyrogram 实现备忘：消息链接解析、视频缩略图、caption 广告实体过滤，以及 HookClient/HookSession 遗留 hack 的位置与优化方向。Use when modifying Pyrogram-based code in this repo, parsing Telegram message links, handling video thumbnails or caption entities, or planning the Kurigram upgrade.
---

# Pyrogram 实现备忘（telegram_media_downloader）

本 skill 只记录本仓库 Pyrogram 相关实现的位置、易踩坑点与待优化 hack。
改动前先对照 `doc/功能优化.md` 总览与 `doc/升级与技术债.md`；当前依赖 `Kurigram 2.2.28`（Pyrofork 现名，原 `tangyoha/pyrogram` fork 的上游），代码层 HookClient 尚未适配。

## 1. 消息链接解析

- 实现：`utils/format.py` `extract_info_from_link()` + `module/pyrogram_extension.py` `parse_link()`
- 支持格式：
  - `https://t.me/<channel>/<id>`（公开频道）
  - `https://t.me/c/<internal>/<id>`（私有频道，自动拼成 `-100<internal>`）
  - `https://t.me/<channel>/<topic>/<id>`（话题）
  - `https://t.me/<channel>/<id>?comment=<id>`（评论）
  - `me` / `self`（收藏夹）
- 评论链接需用 `client.get_chat(group_id).linked_chat.id` 换成关联讨论群 ID
- 改解析逻辑同步改 `tests/utils/test_format.py` 的 `test_extract_info_from_link`

## 2. 视频缩略图（避免上传黑屏）

- 实现：`module/pyrogram_extension.py` `download_thumbnail()`，调用点在 `upload_telegram_chat` 等上传路径
- 上传视频必须带 `thumb` / `width` / `height` / `duration`，否则黑屏或没有预览
- 现状做法：先 `fetch_message` 刷新消息，再 `download_media` 下载缩略图并校验 `file_size`，失败重试 3 次（每次重新 `fetch_message` + sleep 2s）；临时文件写到 `<temp_save_path>/thumbnail/`
- 注意：失败返回 `None` 不应阻塞上传；循环内成功后仍有 `thumbnail = None` / `thumbnail_file = None` 赋值，改这段时留意
- 待优化：见 `doc/升级与技术债.md` §4（4.3）

## 3. caption 广告/内容过滤（实体偏移）

- 实现：`module/bot.py` `MessageProcessor` + `proc_replace_advertisement()`
- Telegram entity 的 offset/length 是 UTF-16 单位：用 `pyrogram.parser.utils.add_surrogates()` 把 caption/filter 转成 surrogate 串定位，再用 `get_utf16_length()`
- 提取时按保留实体跨度扩展 `total_span`，把实体 offset 平移后 `pyrogram.parser.Parser.unparse(text, entities, True)` 还原格式
- 注意：`process_entities()` 会原地修改 entity 的 offset；与过滤区间相交的实体整条保留
- 待优化：见 `doc/核心功能优化.md` §1（2.8）与 `doc/升级与技术债.md` §4（4.4）

## 4. HookClient / HookSession（遗留 hack，勿照抄）

- 位置：`module/pyrogram_extension.py` 末尾 `HookSession`、`HookClient`
- 现状：
  - `HookSession.start_timeout()` 只给 `self.START_TIMEOUT` 赋值；`HookClient.connect()` 重写父类逻辑，new `HookSession(...)` 后注入超时（配置项 `start_timeout`，默认 60s）
  - `HookClient.start()` 覆写父类，额外发起 takeout `InitTakeoutSession` 与 `updates.GetState`
- 这些 hack 硬耦合旧 Pyrogram 内部实现，**本身就是本次优化对象**：升级 Kurigram 时按上游 API 改写/删除（`session.START_TIMEOUT = ...`、删 `connect`/`start` 覆写），详见 `doc/升级与技术债.md` §2.2；不要把旧写法复制到新代码
- 兼容红线：收藏夹 `me`、历史分页、大文件下载、socks5/http 代理

## 5. 改动自检

- 文档先于实现：先更新 `doc/功能优化.md` 与对应子文档
- 纯文档/文案改动不跑测试；涉及代码按需跑 `pytest`、`make static_type_check`
- 上传缩略图、广告过滤、代理/下载等真实行为需真实账号 + 测试频道验证，未实测项写明
- 不提交凭据/session 文件；不主动 push
