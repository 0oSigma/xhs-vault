---
name: xhs-boards
description: >-
  Standalone tool to manage and organize Xiaohongshu (小红书) collection albums
  (收藏夹 / 专辑) and liked notes (赞过) directly via native signed Web APIs —
  login via browser cookies or stdin paste, run full or incremental inventories,
  audit liked-only notes, inspect ambiguous note bodies/tags, create/update/delete
  albums, atomically move notes between albums, promote high-value likes into
  albums, execute confirmed batch plans with checkpointing, and safely rollback
  changes. Use whenever the user wants to organize Xiaohongshu favorites,
  mine/organize liked posts, run weekly incremental cleanup, create/rename/delete
  albums, or undo a batch move.
---

# xhs-boards — Xiaohongshu Album & Likes Organizer (小红书收藏夹 & 赞过整理)

**Executable:** `xhs-boards` (standalone Python CLI — zero browser automation required)
**Credentials:** Stored locally in `~/.xhs-boards/cookies.json` (and falls back to `~/.xiaohongshu-cli/cookies.json` if already configured).
**Watermarks:** Stored locally in `~/.xhs-boards/watermark.json` for fast `--incremental` weekly updates.

All changes call Xiaohongshu's native signed Web APIs (`edith.xiaohongshu.com/api/sns/web/v1/board*`, `/note/move`, `/note/collect`, `/note/like/page`, `/feed`) and **sync directly to the Xiaohongshu mobile App**.

---

## Setup & Authentication

```bash
# Install standalone CLI
uv tool install git+https://github.com/<owner>/xhs-boards.git

# Check auth first
xhs-boards status --yaml

# Option A: Extract cookies from local Chrome / Arc / Edge / Firefox / Brave
xhs-boards login --cookie-source chrome   # or: xhs-boards login (auto-detect)

# Option B (Safari / Windows Chrome lock / remote Linux): Paste Cookie header or Cookie-Editor JSON via stdin
pbpaste | xhs-boards login --from-stdin
# Or import from a local file:
xhs-boards login --cookie-file /path/to/cookies_export.json
```

> Never echo raw cookie values in chat logs. Prefer local browser extraction or `--from-stdin` / `--cookie-file`.

---

## Workflow A: Organizing Favorites (收藏夹 / 专辑整理)

### Stage 1: Verify Auth & Take Read-Only Inventory

1. Verify session: `xhs-boards status --yaml`.
2. Choose **full** (first run) or **incremental** (weekly/recurring runs):
   ```bash
   # First-time full inventory (records watermark automatically)
   xhs-boards inventory --out /tmp/xhs_inventory.json --json

   # Subsequent weekly/monthly incremental inventory (stops at watermark — ~2-4 requests!)
   xhs-boards inventory --incremental --out /tmp/xhs_inc.json --json
   ```
   If `summary.favorites_has_more` is `true` during a full run, continue older pages via `--start-cursor <summary.favorites_cursor>`.
   Always check `summary.duplicate_board_names` — use exact 24-char `board_id`s whenever duplicate names exist.

### Stage 2: Classify Locally & Confirm with User

- Analyze the inventory JSON locally (zero extra API calls).
- Respect the user's **existing album taxonomy** first; propose merging empty/duplicate/overlapping albums and creating new albums only for clear clusters.
- Enforce **≤ 12 characters** for album names; default new albums to **private (`privacy: 1`)**.
- Separate clutter / expired giveaways / outdated stage-specific posts into an explicit confirmation list — **never delete/unfavorite unseen notes automatically**.
- Present a clear summary table and get explicit confirmation before writing.

### Stage 3: Dry-Run, Execute, Verify (and Rollback if Needed)

```bash
xhs-boards apply /tmp/xhs_plan.json --dry-run --json
xhs-boards apply /tmp/xhs_plan.json --delay 2.5 --verify --json

# If paused by captcha or network error, complete verification in browser then resume:
xhs-boards apply /tmp/xhs_plan.json --resume --delay 3.0 --verify --json

# Undo a previous batch run safely in reverse order (always dry-run first):
xhs-boards rollback /tmp/xhs_plan.json.state.json --dry-run --json
xhs-boards rollback /tmp/xhs_plan.json.state.json --delay 2.0 --json
# Add --delete-created-boards to also remove newly created albums if empty after rollback
```

---

## Workflow B: Organizing Liked Notes (赞过整理 / 淘金转入专辑)

Xiaohongshu App has **no "like folders"** — only favorites can belong to albums. Organizing likes means finding **high-value liked-only notes** and promoting them via `collect → move` into the user's albums (and optionally unliking clutter).

### Stage 1: Fetch Likes & Cross-Check Against Existing Albums

```bash
# First run (or reuse existing inventory file to avoid re-fetching boards):
xhs-boards likes --max-pages 30 --inventory /tmp/xhs_inventory.json --out /tmp/xhs_likes.json --json

# Subsequent weekly incremental check (only new likes since last watermark):
xhs-boards likes --incremental --out /tmp/xhs_likes_inc.json --json
```

Focus only on `liked_only` (notes that are liked but **not** yet saved in any album or favorites).

### Stage 2: 3-Layer High-Value Judging Rubric (高价值判定规范)

Never judge value by raw like count alone. Combine these three layers:

1. **Layer 1 — Align with the user's existing albums (Personal Value Axis)**:
   - The user's existing albums define what they actually want to retrieve later.
   - Notes strongly matching practical/knowledge albums (e.g., research, coding/AI, career/interviews, travel guides, tutorials, shopping references) are primary high-value candidates.
   - Pure entertainment, memes, gossip, emotional venting, or casual compliments default to **Skip** (leave untouched in likes).
2. **Layer 2 — Reusability / Reference Value (可复用性)**:
   - **High reference value (Recommend Promote)**: tutorials, frameworks, curated lists, reading/paper lists, actionable city/restaurant/travel guides, reproducible makeup/outfit/tool guides, deep experience write-ups.
   - **Low reference value (Skip)**: one-off jokes, reaction clips, aesthetic-only clips with no actionable info, expired promos.
   - **Ambiguous titles** (e.g., clickbait or vague titles like "绝了", "我悟了", "如题"): DO NOT guess — selectively call `xhs-boards inspect <note_id> --xsec-token <token> --json` (one by one, no parallelism) to read full `desc` and `tags` before classifying.
3. **Layer 3 — User Preferences & 3-Tier Presentation (Human-in-the-Loop)**:
   - Respect any user-specified filter (e.g., "only mine AI/work + travel from likes").
   - Present `liked_only` candidates in **3 clear tiers** for confirmation before writing:
     - **Tier 1 · 强烈推荐转入专辑 (Promote)**: clear reference value + confident target album match.
     - **Tier 2 · 待挑拣 (Borderline)**: nice-to-have inspiration, shopping/种草, or opinion pieces — let user pick.
     - **Tier 3 · 默认跳过 (Skip)**: casual/entertainment likes — keep count summary only, leave untouched unless user asks to `unlike`.

### Stage 3: Execute Confirmed `promote_likes` / `unlikes` Plan

```bash
xhs-boards apply /tmp/xhs_likes_plan.json --dry-run --json
xhs-boards apply /tmp/xhs_likes_plan.json --delay 2.5 --verify --json
```

---

## Command Reference

| Command | Description | Example |
|---|---|---|
| `xhs-boards login` | Auth via browser cookies, `--from-stdin`, or `--cookie-file` | `pbpaste \| xhs-boards login --from-stdin` |
| `xhs-boards status` | Check authentication status | `xhs-boards status --json` |
| `xhs-boards logout` | Remove `~/.xhs-boards/cookies.json` | `xhs-boards logout` |
| `xhs-boards list` | List all albums (`id`, `name`, `privacy`, `total`) | `xhs-boards list --json` |
| `xhs-boards info <id_or_name>` | Show single album metadata | `xhs-boards info 美食清单 --json` |
| `xhs-boards notes <id_or_name>` | List all notes inside an album | `xhs-boards notes 美食清单 --json` |
| `xhs-boards inventory` | Snapshot albums + favorites + uncategorized (`--incremental`) | `xhs-boards inventory --incremental --json` |
| `xhs-boards likes` | Snapshot liked notes & isolate `liked_only` (`--incremental`) | `xhs-boards likes --incremental --json` |
| `xhs-boards inspect <note_id>` | Read note description, tags, and collect/like state | `xhs-boards inspect <note_id> --xsec-token <tok> --json` |
| `xhs-boards create <name>` | Create album (`--private` default, `--public`, `--desc`) | `xhs-boards create "AI工具" --private` |
| `xhs-boards update <id_or_name>` | Rename / edit desc / change privacy | `xhs-boards update <board_id> --name "新名称"` |
| `xhs-boards delete <id_or_name> --yes` | Delete album container (notes stay in favorites) | `xhs-boards delete <board_id> --yes` |
| `xhs-boards move <target> <nid>...` | Add to album, `--from <src>` to move, `--collect-first` for likes | `xhs-boards move <dst> <nid> --from <src> --verify` |
| `xhs-boards apply <plan.json>` | Execute batch plan (`--dry-run`, `--resume`, `--delay`, `--verify`) | `xhs-boards apply /tmp/plan.json --delay 2.5 --verify` |
| `xhs-boards rollback <state.json>` | Undo a previous `apply` run in reverse order (`--dry-run`, `--resume`) | `xhs-boards rollback /tmp/plan.json.state.json --dry-run` |

---

## Plan JSON Schema (`apply`)

```json
{
  "create_boards": [
    {"name": "AI工具", "desc": "Agent与效率工具", "privacy": 1}
  ],
  "moves": [
    {
      "note_id": "000000000000000000000001",
      "title": "未归类收藏示例",
      "target_board": "AI工具"
    },
    {
      "note_id": "000000000000000000000002",
      "title": "跨专辑原子移动示例",
      "source_board": "111111111111111111111111",
      "target_board": "222222222222222222222222"
    }
  ],
  "promote_likes": [
    {
      "note_id": "000000000000000000000004",
      "title": "高价值赞过转收藏并入专辑示例",
      "target_board": "AI工具"
    }
  ],
  "unfavorites": [
    {"note_id": "000000000000000000000003", "title": "已过期活动贴"}
  ],
  "unlikes": [
    {"note_id": "000000000000000000000005", "title": "确认取消点赞示例"}
  ]
}
```

---

## Verified API Rules & Safety Guardrails

- **Uncategorized favorite → Album**: `POST /api/sns/web/v1/note/move` with `{"target_board_id": ..., "notes_id": "<single_note_id>"}`.
- **Album A → Album B (atomic move)**: MUST include `"source_board_id": "<src_board_id>"`; omitting it on an already-categorized note is silently ignored.
- **Liked-only → Album (`promote_likes`)**: Calls `POST /api/sns/web/v1/note/collect` followed by `POST /api/sns/web/v1/note/move`.
- **Single note per request**: Comma-separated `notes_id` returns `code: -1`; always send one `note_id` per request.
- **Album name limit**: Maximum **12 characters**.
- **Duplicate album names**: Ambiguous names are rejected with an error listing matching 24-char `board_id`s.
- **Safe pacing**: Never parallelize API requests. Keep `--delay >= 2.0`. On `verification_required` (`461`/`471`) or `ip_blocked`, stop immediately (progress is already saved to `.state.json`) and resume via `--resume` after completing browser verification.
- **Cookie privacy**: Never echo raw cookie values in chat or commit `cookies.json` / `watermark.json` / inventory snapshots to version control.
