# xhs-vault

小红书个人知识库一体化 CLI & AI Agent Skill —— **收藏夹/专辑管理 + 赞过淘金 + 全量离线归档下载 + 群聊/私信只读信息压缩**。100% 独立纯 Python、零浏览器自动化，通过小红书网页端原生签名 API 直接运行：专辑整理改动实时同步手机 App，离线归档开箱导入 Obsidian/本地 AI 知识库，群聊模块严格只读不发消息、不消红点。

> **xhs-vault** (formerly `xhs-boards`): A standalone CLI and AI Agent Skill for Xiaohongshu (小红书 / RedNote) personal knowledge management — manage collection albums, curate liked notes, archive full notes locally (Markdown + images + Live Photos + HD videos + comments), and read/summarize/export group chats & DMs via native signed Web APIs.

---

## 核心特性

### 1. 收藏夹 / 专辑整理（实时同步手机 App）
- 原生签名 API 直写：`GET /api/sns/web/v1/board/user` · `/board/{id}` · `/board/note`，`POST/PUT/DELETE /board`，`POST /note/move`（传 `source_board_id` 实现**跨专辑原子移动**，无需取消收藏再重藏）。
- **周常增量模式（`--incremental`）**：本地记录最新 Top-30 水位线与各专辑条数，定期维护仅需 2–4 次请求。
- **工程级安全护栏 & 一键回滚（`rollback`）**：重名专辑强制 24 位 ID、`apply --dry-run` 预演、`--delay` 随机节流、`.state.json` 逐条断点续传、`--verify` 读回校验，以及 `rollback` 严格 LIFO 逆序撤销。

### 2. 赞过淘金（`likes` + `inspect`）
- 分页拉取「赞过」并与现有专辑实时交叉去重，隔离出**只赞未藏**候选；
- 对抽象/无标题笔记按需调用 `inspect` 读取完整正文和 `#标签`；
- 确认后通过 `promote_likes` 一键「收藏 → 移入指定专辑」。

### 3. 全量离线归档下载（`export` · 内置四层防风控护栏）
- 按小红书专辑自动镜像目录，生成总目录 `INDEX.md` + 各专辑 `INDEX.md`；
- 每篇笔记落盘 `note.md`（合法 YAML Frontmatter + 完整正文 + 本地相对路径图片/视频引用，**直接拖进 Obsidian 离线阅读**）与 `metadata.json`；
- 完整下载**全部高清多图**、**实况图动态 `.mp4`**、**高清 `.mp4` 原视频**（兼容旧 `h264`/`h265` 与新 `EF4`–`EF7` 流，流式写入 + `.part` 原子落盘 + `backup_urls` 备链切换）及可选精选评论（`--with-comments`）；
- **四层防风控机制（告别“一次狂下千篇弹验证”）**：
  - **两阶段零风险建库（`--index-only`）**：**0 次 `/feed` 详情接口请求**，几十秒直接把上千篇收藏的标题、作者、原帖链接和 CDN 封面按专辑目录落盘，后续再对核心专辑自动升级补抓完整正文与视频；
  - **默认安全批上限 + 每日软预算**：完整导出默认每次最多 **40 篇**（`--limit 40`）、每日累计详情请求上限 **80 篇**（`--daily-budget 80`，持久化在 `.export_index.json`），防手滑一次刷爆；
  - **拟人化随机节流 + 阶段性歇息**：默认随机抖动 `3.5s`（实际约 3.2～5.8 秒），每导 15 篇自动随机停顿 20～40 秒（`--break-every 15 --break-seconds 25`），遇 `429`/超时自动自适应拉长间隔；
  - **细水长流自动续传**：`.export_index.json` 自动记录每篇进度，每天重跑同一条命令秒跳过已下载笔记，几天即可无感安全备完全部专辑。

### 4. 群聊 & 私信只读信息压缩（`chat` · 严格只读）
- **100% 严格只读承诺**：仅调用 `GET /api/im/web/*` 只读接口（群列表、群信息、群成员、群历史、私信列表、私信历史），**绝不发消息、绝不删消息、也绝不调用 `/messages/read`（不会消除你的手机未读红点）**；
- 自动解析纯文本、分享的小红书笔记卡片（还原标准网页链接与标题）、商品卡片、表情/图片、撤回与系统通知；
- 支持 `--incremental` 每会话增量水位线（每天/每周只拉新消息让 AI 总结重点）、`--since` 日期过滤、`--search` 关键词检索、`--notes-only` 一键打捞群内分享的小红书笔记，以及 `chat export` 导出按日期分节的 `transcript.md` + `shared_notes.md`。

### 5. 100% 独立轻量 + 全平台无痛登录
- 仅依赖 5 个直接轻量包（`httpx`、`xhshow`、`browser-cookie3`、`click`、`pyyaml`），零 Playwright / 浏览器内核；
- 支持 Chrome / Arc / Edge / Firefox / Brave 自动提取 Cookie，同时支持 `--from-stdin`（`pbpaste | xhs-vault login --from-stdin`）和 `--cookie-file`，完美兼容 **Safari 沙盒 / Windows 加密锁 / 远程 Linux**，并自动兼容复用 `~/.xhs-boards/` 与 `~/.xiaohongshu-cli/` 已有登录态；
- 安装 `xhs-vault` 时自动保留 **`xhs-boards` 兼容命令别名**，老用户平滑升级零破坏。

---

## 快速安装

依赖 Python 3.10+ 和 [uv](https://docs.astral.sh/uv/)（或 `pipx`）：

```bash
# 1. 安装（同时提供 xhs-vault 与兼容别名 xhs-boards）
uv tool install git+https://github.com/0oSigma/xhs-vault.git
# 老用户从 xhs-boards 升级：
# uv tool uninstall xhs-boards && uv tool install git+https://github.com/0oSigma/xhs-vault.git

# 2. 登录（任选一种）
xhs-vault login --cookie-source chrome               # 从本机 Chrome 自动读取
pbpaste | xhs-vault login --from-stdin               # Safari / Windows / 远程主机兜底
xhs-vault login --cookie-file ./cookies_export.json  # 导入 Cookie-Editor JSON

# 3. 确认登录状态
xhs-vault status
```

### 作为 AI Agent Skill 安装（Antigravity / Claude Code / Codex / VS Code Copilot 等）

```bash
mkdir -p ~/.agents/skills/xhs-vault
cp SKILL.md ~/.agents/skills/xhs-vault/SKILL.md
```

安装后即可直接说人话指挥 AI：
- 「帮我全量盘点并整理小红书收藏夹」
- 「看看我最近赞过的有没有高价值干货，帮我转进专辑」
- 「把『AI工具』专辑连正文、高清多图、实况图和视频全部下载备份到本地」
- 「总结一下 XX 群最近 3 天的聊天重点，并把群里分享的小红书笔记全捞出来」
- 「把刚才那批移动撤销回滚」

---

## 命令速查

```bash
# ─── 认证 ──────────────────────────────────────────────────
xhs-vault login --cookie-source chrome
pbpaste | xhs-vault login --from-stdin
xhs-vault status
xhs-vault logout

# ─── 专辑浏览、管理与盘点 ──────────────────────────────────
xhs-vault list --json
xhs-vault notes 美食清单 --json
xhs-vault create "AI工具" --private --desc "效率与Agent"
xhs-vault update <board_id> --name "新名称" --public
xhs-vault delete <board_id> --yes

xhs-vault inventory --out /tmp/xhs_inventory.json --json
xhs-vault inventory --incremental --out /tmp/xhs_inc.json --json
xhs-vault likes --max-pages 20 --out /tmp/xhs_likes.json --json
xhs-vault likes --incremental --out /tmp/xhs_likes_inc.json --json
xhs-vault inspect <note_id> --xsec-token <token> --json

# ─── 移动、批量执行与一键回滚 ──────────────────────────────
xhs-vault move AI工具 <note_id> --verify
xhs-vault move <dst_board_id> <note_id> --from <src_board_id> --verify
xhs-vault apply /tmp/plan.json --dry-run --json
xhs-vault apply /tmp/plan.json --delay 2.5 --verify --json
xhs-vault rollback /tmp/plan.json.state.json --dry-run --json
xhs-vault rollback /tmp/plan.json.state.json --delay 2.0 --json

# ─── 全量离线归档下载（默认安全配额：单批 40 篇 / 每日预算 80 篇 / 拟人节流） ──
# 推荐两阶段法 Step 1：零 /feed 请求，瞬间把全量专辑落盘为本地目录 + CDN 封面
xhs-vault export --all-boards --index-only --out ./xhs_archive --json
# 推荐两阶段法 Step 2：对核心专辑每天细水长流安全升级补抓完整正文、多图、实况与视频
xhs-vault export --board 美食清单 --out ./xhs_archive --dry-run --json
xhs-vault export --board 美食清单 --out ./xhs_archive --with-comments --json
# 自定义单批上限、每日预算与长歇息节奏
xhs-vault export --all-boards --out ./xhs_archive --limit 30 --daily-budget 60 --delay 4.0 --break-every 15 --json

# ─── 群聊 & 私信只读检索与导出（不发消息、不消红点） ────────
xhs-vault chat groups --json
xhs-vault chat groups --search "学习" --json
xhs-vault chat dms --limit 20 --json
xhs-vault chat history <group_id_or_name> --limit 100 --json
xhs-vault chat history <group_id_or_name> --since 2026-12-20 --notes-only --json
xhs-vault chat history <group_id_or_name> --incremental --json
xhs-vault chat history <dm_id_or_nickname> --dm --limit 50 --json
xhs-vault chat export <group_id_or_name> --out ./xhs_chat_archive --limit 300 --json
```

---

## 安全与免责声明

- 所有 Cookie 与水位线仅保存在本机 `~/.xhs-vault/`（权限 `0600`），绝不上传到任何第三方服务器。
- 请勿并发调用 API；批量整理/导出请保持 `--delay >= 2.0`。遇平台安全验证（`verification_required`）工具会自动保存断点并停机，浏览器通过验证后重跑即可续传。
- `chat` 子命令组仅使用只读 `GET` 接口，不包含任何发消息/改已读逻辑，请勿自行魔改用于批量私信群发。
- 本项目为非官方开源工具，与小红书官方无关，仅用于个人合规整理和备份自己的收藏、点赞与聊天记录。

## License

[MIT](./LICENSE)
