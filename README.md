# xhs-boards

小红书 **收藏夹/专辑 + 赞过整理 + 全量离线归档下载** 一体化 CLI & AI Agent Skill —— 完全独立、零浏览器自动化，通过小红书网页端原生带签名 API 完成全量/增量盘点、建/改/删专辑、跨专辑原子移动、高价值赞过转入专辑、一键撤销回滚，以及把笔记**完整正文、标签、全部高清图片、实况图（Live Photo）、高清 MP4 视频与精选评论**按专辑目录下载到本地（Obsidian / Notion / 本地 AI 知识库开箱即用）。

> A standalone CLI and Agent Skill for managing Xiaohongshu (小红书 / RedNote) collection albums, curating liked notes, and archiving full notes (Markdown + images + Live Photos + HD videos + optional comments) locally via native signed Web APIs.

---

## 核心特性

- **100% 独立轻量**：不依赖 Playwright/浏览器内核，也不依赖其他第三方 CLI，仅依赖 `httpx`、`xhshow`、`browser-cookie3`、`click`、`pyyaml`。
- **全平台无痛登录**：支持自动读取 Chrome / Arc / Edge / Firefox / Brave Cookie；同时支持 `--from-stdin`（`pbpaste | xhs-boards login --from-stdin`，不留命令历史）和 `--cookie-file`，完美兼容 **Safari 沙盒 / Windows 加密锁 / 远程 Linux**，并支持原始 `Cookie:` 字符串、JSON 字典与 Cookie-Editor 插件导出格式。
- **原生签名 API 直写，实时同步手机 App**：
  - `GET /api/sns/web/v1/board/user` · `/board/{id}` · `/board/note` — 专辑与专辑内笔记全量拉取
  - `POST` / `PUT` / `DELETE /api/sns/web/v1/board` — 新建（默认私密、校验 12 字上限）、修改、删除专辑
  - `POST /api/sns/web/v1/note/move` — 未归类收藏直接入专辑；传 `source_board_id` 实现**跨专辑原子移动**，无需“取消收藏再重藏”
  - `GET /api/sns/web/v1/note/like/page` — 分页拉取「赞过」并交叉比对出**只赞未藏**的笔记
  - `POST /api/sns/web/v1/feed` — `inspect` / `export` 读取完整正文、`#标签`、全部多图、实况图流与高清 MP4 视频流
  - `GET /api/sns/web/v2/comment/page` — 可选归档高赞评论与作者置顶回复（`--with-comments`）
  - `POST /api/sns/web/v1/note/collect` · `uncollect` · `like` · `dislike` — 支持赞过转入专辑、取消收藏/点赞与回滚恢复
- **全量离线归档下载（`export`，防删帖 & 喂给知识库）**：
  - 按现有小红书专辑结构自动镜像到本地目录，生成总目录 `INDEX.md` + 专辑 `INDEX.md`
  - 每篇笔记落盘 `note.md`（YAML Frontmatter + 完整正文 + 本地相对路径图片/视频引用，**直接拖进 Obsidian 即可离线图文/视频阅读**）、`metadata.json`、全部原图、实况图动态视频与高清 MP4 视频
  - 自动维护 `.export_index.json`，支持断点续传与增量跳过（已下载的 `note_id` 自动跳过、零重复请求），主 CDN 失败自动切 `backup_urls`
- **周常增量模式（`--incremental`）**：本地自动记录最近 30 条笔记水位线与各专辑条数，后续定期整理只需 2–4 次请求即可快速拉出本周新增未归类收藏或新增赞过。
- **工程级安全护栏 & 一键回滚（`rollback`）**：
  - 同名专辑冲突保护（存在重名时强制使用 24 位 ID）
  - `apply --dry-run` 预演校验 → `--delay` 随机间隔 → 逐条落盘 `.state.json` 支持 `--resume` 断点续跑 → `--verify` 回读校验
  - `rollback <plan.json.state.json>` 按严格逆序安全撤销上次批量操作（跨专辑反向迁回、还原取消收藏/点赞、可选删除已清空的新建专辑）

---

## 快速安装

依赖 Python 3.10+ 和 [uv](https://docs.astral.sh/uv/)（或 `pipx`）：

```bash
# 1. 安装 xhs-boards（完全独立，15 个轻量包秒装）
uv tool install git+https://github.com/0oSigma/xhs-boards.git
# 或者克隆后本地安装：
# git clone https://github.com/0oSigma/xhs-boards.git && cd xhs-boards
# uv tool install .

# 2. 登录（任选一种）
xhs-boards login --cookie-source chrome             # 从本机 Chrome 自动读取
pbpaste | xhs-boards login --from-stdin             # Safari / Windows / 远程主机兜底（复制 Cookie 后执行）
xhs-boards login --cookie-file ./cookies_export.json # 导入 Cookie-Editor JSON 导出

# 3. 确认状态
xhs-boards status
```

### 作为 AI Agent Skill 安装（Antigravity / Claude Code / Codex 等）

```bash
mkdir -p ~/.agents/skills/xhs-boards
cp SKILL.md ~/.agents/skills/xhs-boards/SKILL.md
```

安装后即可直接让 Agent 帮你：
- 「帮我全量盘点并整理小红书收藏夹」
- 「增量检查一下我最近新收藏的笔记并归类」
- 「帮我看看赞过的笔记里有哪些高价值干货值得转进专辑」
- 「把我的『AI工具』专辑连正文、所有高清图片和视频全部下载备份到本地」
- 「把刚才那批移动撤销回滚」

---

## 命令速查

```bash
# ─── 认证 ──────────────────────────────────────────────────
xhs-boards login --cookie-source chrome
pbpaste | xhs-boards login --from-stdin
xhs-boards login --cookie-file ./cookies.json
xhs-boards status
xhs-boards logout

# ─── 专辑浏览与管理 ────────────────────────────────────────
xhs-boards list --json
xhs-boards info 美食清单 --json
xhs-boards notes 美食清单 --json
xhs-boards create "AI工具" --private --desc "效率与Agent"
xhs-boards update <board_id> --name "新名称" --public
xhs-boards delete <board_id> --yes

# ─── 盘点收藏与赞过（支持 --incremental 增量） ────────────
xhs-boards inventory --out /tmp/xhs_inventory.json --json
xhs-boards inventory --incremental --out /tmp/xhs_inc.json --json

xhs-boards likes --max-pages 30 --inventory /tmp/xhs_inventory.json --out /tmp/xhs_likes.json --json
xhs-boards likes --incremental --out /tmp/xhs_likes_inc.json --json

# 标题太抽象时，按需查看单篇笔记正文和标签
xhs-boards inspect <note_id> --xsec-token <token> --json

# ─── 移动、批量执行与一键回滚 ──────────────────────────────
xhs-boards move AI工具 <note_id_1> <note_id_2> --verify
xhs-boards move <dst_board_id> <note_id> --from <src_board_id> --verify
xhs-boards move AI工具 <liked_note_id> --collect-first --verify

# 批量执行方案（支持 create_boards / moves / promote_likes / unfavorites / unlikes）
xhs-boards apply /tmp/plan.json --dry-run --json
xhs-boards apply /tmp/plan.json --delay 2.5 --verify --json
xhs-boards apply /tmp/plan.json --resume --delay 3.0 --verify --json

# 按逆序撤销上次批量执行（先 --dry-run 预览）
xhs-boards rollback /tmp/plan.json.state.json --dry-run --json
xhs-boards rollback /tmp/plan.json.state.json --delay 2.0 --json
xhs-boards rollback /tmp/plan.json.state.json --delete-created-boards --delay 2.0 --json

# ─── 全量离线归档下载（正文 Markdown + 全部图片/实况图 + 高清 MP4 视频） ──
xhs-boards export --board 美食清单 --out ./xhs_archive --dry-run --json
xhs-boards export --board 美食清单 --out ./xhs_archive --with-comments --delay 2.0 --json
xhs-boards export --all-boards --include-uncategorized --out ./xhs_archive --delay 2.0 --json
xhs-boards export --from-snapshot /tmp/xhs_inventory.json --out ./xhs_archive --json
xhs-boards export --likes --max-pages 5 --out ./xhs_archive --no-video --json
xhs-boards export --note <note_id> --out ./xhs_archive --with-comments --json
```

### 离线归档目录结构示例

```text
xhs_archive/
├── INDEX.md                              # 总索引（按专辑汇总篇数、媒体数与体积）
├── .export_index.json                    # 增量与断点续传状态（重跑自动跳过已归档笔记）
├── 美食清单/
│   ├── INDEX.md                          # 专辑内全部笔记目录
│   └── 2026-12-10_笔记标题_<note_id>/
│       ├── note.md                       # YAML Frontmatter + 正文 + 本地图片/视频/评论
│       ├── metadata.json                 # 结构化元数据与媒体详情
│       ├── images/
│       │   ├── 01.webp                   # 按 Content-Type 自动匹配 .jpg/.webp/.png
│       │   └── 01_live.mp4               # 实况图动态视频（--no-live-photo 可跳过）
│       └── video.mp4                     # 高清原视频（--no-video 可跳过）
└── _未归类/
```

---

## 安全与免责声明

- 所有 Cookie 与水位线仅保存在本机 `~/.xhs-boards/`（权限 `0600`），不会上传到任何第三方服务器。
- 请勿并发调用接口；大批量整理或离线导出建议分批执行（例如 `export --limit 50 --delay 3.0`）并保持 `--delay >= 2.0`，日常维护优先使用 `--incremental`。遇平台安全验证（`verification_required`）工具会自动保存进度并停机，请在浏览器通过验证后稍作间隔再用 `--resume`（或重跑 `export`）续跑，切勿强行重试。
- 离线导出的图文、实况与视频内容**仅供个人备份与离线阅读**，请尊重原作者版权，**严禁用于二次搬运、公开再分发或任何商业用途**。
- 本项目为非官方开源工具，与小红书官方无关，仅用于个人合规整理与备份自己的收藏与点赞记录，请自觉遵守平台服务条款。

## License

[MIT](./LICENSE)
