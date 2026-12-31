"""
xhs-vault CLI: Standalone Xiaohongshu (小红书) personal knowledge vault —
albums, likes curation, full offline archival & read-only group chat / DM digests.

Commands:
  Auth:      login (browser / --from-stdin / --cookie-file), status, logout
  Albums:    list, info, notes, create, update, delete, move
  Discovery: inventory (--incremental), likes (--incremental), inspect
  Archive:   export (Markdown + images + Live Photos + HD videos + optional comments)
  Chat (RO): chat groups, group-info, members, dms, history, export
  Batch:     apply (create_boards, moves, promote_likes, unfavorites, unlikes), rollback
"""

from __future__ import annotations

import json
import random
import re
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any

import click
import yaml

from . import __version__
from .chat_cli import chat_group
from .client import HOME_URL, MAX_BOARD_NAME_LEN, BoardClient
from .cookies import (
    clear_cookies,
    extract_browser_cookies,
    get_config_dir,
    load_saved_cookies,
    load_watermark,
    parse_cookie_input,
    save_cookies,
    save_watermark,
)
from .exceptions import (
    IpBlockedError,
    NeedVerifyError,
    SessionExpiredError,
    XhsApiError,
)
from .exporter import (
    DEFAULT_BREAK_EVERY,
    DEFAULT_BREAK_SECONDS,
    DEFAULT_DAILY_FEED_BUDGET,
    DEFAULT_EXPORT_DELAY,
    DEFAULT_SAFE_EXPORT_LIMIT,
    LIKES_DIR,
    SINGLE_NOTES_DIR,
    UNCATEGORIZED_DIR,
    export_note,
    export_note_index_only,
    get_daily_feed_count,
    increment_daily_feed_count,
    is_note_exported,
    is_note_index_only,
    load_export_index,
    rebuild_indexes,
    save_export_index,
)

BOARD_ID_RE = re.compile(r"^[0-9a-f]{24}$")
WATERMARK_KEEP_IDS = 30


def _open_client(delay: float = 1.0) -> BoardClient:
    cookies = load_saved_cookies()
    if not cookies or not cookies.get("a1"):
        raise SessionExpiredError(
            "No saved Xiaohongshu cookies found. Run: xhs-vault login --cookie-source chrome "
            "(or: pbpaste | xhs-vault login --from-stdin)"
        )
    return BoardClient(cookies, request_delay=delay)


def _privacy_label(privacy: Any) -> str:
    return "私密" if int(privacy or 0) == 1 else "公开"


def _normalize_user(info: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(info.get("user_id") or info.get("userid") or ""),
        "nickname": str(info.get("nickname") or ""),
        "red_id": str(info.get("red_id") or ""),
        "desc": str(info.get("desc") or ""),
        "guest": bool(info.get("guest", False)),
    }


def _normalize_board(b: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(b.get("id") or ""),
        "name": str(b.get("name") or ""),
        "privacy": int(b.get("privacy", 0)),
        "privacy_label": _privacy_label(b.get("privacy", 0)),
        "total": int(b.get("total", 0)),
        "desc": str(b.get("desc") or ""),
        "url": f"{HOME_URL}/board/{b.get('id')}" if b.get("id") else "",
    }


def _extract_cover_url(n: dict[str, Any]) -> str:
    cover = n.get("cover")
    if isinstance(cover, dict):
        for info in cover.get("info_list") or []:
            if isinstance(info, dict) and info.get("image_scene") == "WB_DFT" and info.get("url"):
                return str(info["url"])
        for key in ("url_default", "url", "url_pre"):
            if cover.get(key):
                return str(cover[key])
    return ""


def _normalize_note(n: dict[str, Any], *, xsec_source: str = "pc_collect") -> dict[str, Any]:
    nid = str(n.get("note_id") or n.get("id") or "")
    user = n.get("user") or {}
    interact = n.get("interact_info") or {}
    xsec_token = str(n.get("xsec_token") or "")
    url = f"{HOME_URL}/explore/{nid}"
    if xsec_token:
        url = f"{url}?xsec_token={xsec_token}&xsec_source={xsec_source}"
    return {
        "note_id": nid,
        "title": str(n.get("display_title") or n.get("title") or "").strip(),
        "type": str(n.get("type") or ""),
        "author": str(user.get("nickname") or user.get("nick_name") or "").strip(),
        "author_id": str(user.get("user_id") or user.get("userid") or "").strip(),
        "likes": str(interact.get("liked_count") or ""),
        "cover_url": _extract_cover_url(n),
        "publish_time_ms": n.get("time") or 0,
        "xsec_token": xsec_token,
        "url": url,
    }


def _normalize_note_detail(raw: dict[str, Any], fallback_id: str = "") -> dict[str, Any]:
    items = raw.get("items") if isinstance(raw, dict) else None
    item = items[0] if isinstance(items, list) and items else {}
    card = item.get("note_card") if isinstance(item, dict) else {}
    if not isinstance(card, dict):
        card = {}
    user = card.get("user") or {}
    interact = card.get("interact_info") or {}
    raw_tags = card.get("tag_list") or []
    tags = [
        str(t.get("name") or "").strip()
        for t in raw_tags
        if isinstance(t, dict) and t.get("name")
    ]
    nid = str(item.get("id") or card.get("note_id") or fallback_id)
    return {
        "note_id": nid,
        "title": str(card.get("title") or "").strip(),
        "desc": str(card.get("desc") or "").strip(),
        "type": str(card.get("type") or ""),
        "tags": tags,
        "author": str(user.get("nickname") or "").strip(),
        "author_id": str(user.get("user_id") or "").strip(),
        "liked_count": str(interact.get("liked_count") or ""),
        "collected_count": str(interact.get("collected_count") or ""),
        "comment_count": str(interact.get("comment_count") or ""),
        "liked": bool(interact.get("liked", False)),
        "collected": bool(interact.get("collected", False)),
        "url": f"{HOME_URL}/explore/{nid}" if nid else "",
    }


def _resolve_board_ref(ref: str, boards: list[dict[str, Any]]) -> dict[str, Any]:
    ref = ref.strip()
    for b in boards:
        if b["id"] == ref:
            return b
    matches = [b for b in boards if b["name"] == ref]
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        details = ", ".join(
            f"{m['id']} ({m['name']} / {m['privacy_label']} / {m['total']}条)"
            for m in matches
        )
        raise click.ClickException(
            f"Ambiguous album name {ref!r} matches {len(matches)} albums: {details}. "
            "Please specify the exact 24-char board_id instead."
        )
    raise click.ClickException(f"Album not found: {ref!r}")


def _emit(payload: dict[str, Any], *, as_json: bool, as_yaml: bool) -> None:
    if as_json:
        click.echo(json.dumps(payload, ensure_ascii=False, indent=2))
    elif as_yaml or not sys.stdout.isatty():
        click.echo(yaml.safe_dump(payload, allow_unicode=True, sort_keys=False))
    else:
        click.echo(json.dumps(payload, ensure_ascii=False, indent=2))


def _emit_error(code: str, message: str, *, as_json: bool, as_yaml: bool) -> None:
    payload = {"ok": False, "schema_version": "1", "error": {"code": code, "message": message}}
    _emit(payload, as_json=as_json, as_yaml=as_yaml)
    sys.exit(1)


def _sleep_paced(base_delay: float) -> None:
    if base_delay <= 0:
        return
    time.sleep(base_delay + random.uniform(0.2, 0.8))


def _sleep_human_paced(base_delay: float) -> None:
    """Human-like jittered delay (~0.9x..1.65x of base_delay) to avoid robotic intervals."""
    if base_delay <= 0:
        return
    time.sleep(base_delay * random.uniform(0.9, 1.65))


def _sleep_micro_break(base_seconds: float) -> float:
    """Human-like periodic reading break (~0.8x..1.6x of base_seconds)."""
    if base_seconds <= 0:
        return 0.0
    duration = base_seconds * random.uniform(0.8, 1.6)
    time.sleep(duration)
    return duration


def _error_code(exc: Exception) -> str:
    if isinstance(exc, NeedVerifyError):
        return "verification_required"
    if isinstance(exc, IpBlockedError):
        return "ip_blocked"
    if isinstance(exc, SessionExpiredError):
        return "not_authenticated"
    if isinstance(exc, XhsApiError):
        return "api_error"
    return "error"


def _merge_watermark_ids(new_ids: list[str], old_ids: list[str], limit: int = WATERMARK_KEEP_IDS) -> list[str]:
    merged: list[str] = []
    seen: set[str] = set()
    for nid in [*new_ids, *old_ids]:
        if nid and nid not in seen:
            seen.add(nid)
            merged.append(nid)
            if len(merged) >= limit:
                break
    return merged


def _validate_plan(
    plan: dict[str, Any],
    boards: list[dict[str, Any]],
) -> tuple[
    list[dict[str, Any]],
    list[dict[str, Any]],
    list[dict[str, Any]],
    list[dict[str, Any]],
    list[dict[str, Any]],
    set[str],
]:
    """Validate all sections of a batch organization plan before writing anything."""
    create_specs: list[dict[str, Any]] = plan.get("create_boards") or []
    move_specs: list[dict[str, Any]] = plan.get("moves") or []
    promote_specs: list[dict[str, Any]] = plan.get("promote_likes") or []
    unfav_specs: list[dict[str, Any]] = plan.get("unfavorites") or []
    unlike_specs: list[dict[str, Any]] = plan.get("unlikes") or []

    planned_new_names: set[str] = set()
    existing_names = {b["name"] for b in boards}
    for spec in create_specs:
        bname = str(spec.get("name") or "").strip()
        if not bname or len(bname) > MAX_BOARD_NAME_LEN:
            raise click.ClickException(
                f"Invalid new album name {bname!r} (must be 1..{MAX_BOARD_NAME_LEN} chars)."
            )
        if bname not in existing_names:
            planned_new_names.add(bname)

    def validate_ref(ref: str, *, allow_planned: bool = False) -> str:
        if BOARD_ID_RE.match(ref):
            return ref
        if allow_planned and ref in planned_new_names:
            return f"<planned:{ref}>"
        return _resolve_board_ref(ref, boards)["id"]

    for m in move_specs:
        t_ref = str(m.get("target_board") or m.get("target_board_id") or "").strip()
        s_ref = str(m.get("source_board") or m.get("source_board_id") or "").strip()
        if not m.get("note_id") or not t_ref:
            raise click.ClickException(f"Invalid move entry (needs note_id and target_board): {m}")
        validate_ref(t_ref, allow_planned=True)
        if s_ref:
            validate_ref(s_ref, allow_planned=False)

    for p in promote_specs:
        t_ref = str(p.get("target_board") or p.get("target_board_id") or "").strip()
        if not p.get("note_id") or not t_ref:
            raise click.ClickException(f"Invalid promote_likes entry (needs note_id and target_board): {p}")
        validate_ref(t_ref, allow_planned=True)

    for u in unfav_specs:
        nid = u.get("note_id") if isinstance(u, dict) else u
        if not nid:
            raise click.ClickException(f"Invalid unfavorites entry: {u}")

    for u in unlike_specs:
        nid = u.get("note_id") if isinstance(u, dict) else u
        if not nid:
            raise click.ClickException(f"Invalid unlikes entry: {u}")

    return create_specs, move_specs, promote_specs, unfav_specs, unlike_specs, planned_new_names


def _build_rollback_actions(
    state: dict[str, Any],
    *,
    delete_created_boards: bool = False,
) -> list[dict[str, Any]]:
    """Build exact LIFO rollback actions from an apply .state.json record."""
    history: list[dict[str, Any]] = list(state.get("history") or [])

    # Backward compatibility for pre-v0.3.0 state files without a structured `history` list
    if not history:
        for bname, bid in (state.get("created_boards") or {}).items():
            history.append({"op": "create_board", "board_id": bid, "name": bname})
        for nid in state.get("promoted_likes") or []:
            history.append({"op": "promote_like", "note_id": nid})
        for nid in state.get("unfavorited_notes") or []:
            history.append({"op": "unfavorite", "note_id": nid})
        for nid in state.get("unliked_notes") or []:
            history.append({"op": "unlike", "note_id": nid})

    actions: list[dict[str, Any]] = []
    for idx, entry in enumerate(reversed(history)):
        op = entry.get("op")
        key = f"{idx}:{op}:{entry.get('note_id') or entry.get('board_id') or ''}"
        if op == "move":
            nid = str(entry.get("note_id") or "")
            src = entry.get("source_board_id")
            dst = entry.get("target_board_id")
            if nid and src and dst:
                actions.append({
                    "key": key,
                    "action": "move_back",
                    "note_id": nid,
                    "from_board_id": dst,
                    "to_board_id": src,
                })
            elif nid and dst:
                actions.append({
                    "key": key,
                    "action": "unassign_board",
                    "note_id": nid,
                    "from_board_id": dst,
                })
        elif op == "promote_like":
            nid = str(entry.get("note_id") or "")
            if nid:
                actions.append({"key": key, "action": "unfavorite_promoted", "note_id": nid})
        elif op == "unfavorite":
            nid = str(entry.get("note_id") or "")
            if nid:
                actions.append({
                    "key": key,
                    "action": "refavorite",
                    "note_id": nid,
                    "restore_board_id": entry.get("source_board_id"),
                })
        elif op == "unlike":
            nid = str(entry.get("note_id") or "")
            if nid:
                actions.append({"key": key, "action": "relike", "note_id": nid})
        elif op == "create_board" and delete_created_boards:
            bid = str(entry.get("board_id") or "")
            if bid:
                actions.append({
                    "key": key,
                    "action": "delete_empty_board",
                    "board_id": bid,
                    "name": entry.get("name", ""),
                })
    return actions


@click.group()
@click.version_option(version=__version__, prog_name="xhs-vault")
def cli() -> None:
    """xhs-vault — Standalone Xiaohongshu albums, likes, offline archive & read-only chat CLI."""


cli.add_command(chat_group)


# ─── Auth Commands ────────────────────────────────────────────────────────────


@cli.command("login")
@click.option(
    "--cookie-source",
    default="auto",
    help="Browser to extract cookies from (auto, chrome, arc, edge, brave, firefox, safari...).",
)
@click.option(
    "--from-stdin",
    is_flag=True,
    default=False,
    help="Read Cookie header string or JSON (dict / Cookie-Editor list) from stdin (ideal for Safari/Windows/headless).",
)
@click.option(
    "--cookie-file",
    default=None,
    type=click.Path(exists=True, dir_okay=False),
    help="Read Cookie header string or JSON export from a local file.",
)
@click.option("--json", "as_json", is_flag=True)
@click.option("--yaml", "as_yaml", is_flag=True)
def cmd_login(
    cookie_source: str,
    from_stdin: bool,
    cookie_file: str | None,
    as_json: bool,
    as_yaml: bool,
) -> None:
    """Authenticate via local browser cookies, stdin paste, or exported cookie file."""
    if from_stdin and cookie_file:
        _emit_error("invalid_args", "Pass either --from-stdin or --cookie-file, not both.", as_json=as_json, as_yaml=as_yaml)

    try:
        if from_stdin:
            if sys.stdin.isatty():
                click.echo(
                    "Paste your Xiaohongshu Cookie header (or Cookie-Editor JSON), then press Ctrl-D:",
                    err=True,
                )
            raw_text = sys.stdin.read()
            cookies = parse_cookie_input(raw_text)
            save_cookies(cookies)
            source_label = "stdin"
        elif cookie_file:
            raw_text = Path(cookie_file).read_text(encoding="utf-8")
            cookies = parse_cookie_input(raw_text)
            save_cookies(cookies)
            source_label = f"file:{Path(cookie_file).name}"
        else:
            source_label, cookies = extract_browser_cookies(cookie_source)

        with BoardClient(cookies) as client:
            info = client.get_self_info()
        user = _normalize_user(info)
        if user["guest"] or not user["id"]:
            raise SessionExpiredError(
                f"Cookies loaded from {source_label}, but session is guest/expired. "
                "Refresh https://www.xiaohongshu.com/ in your browser and retry."
            )
        _emit(
            {
                "ok": True,
                "schema_version": "1",
                "data": {"authenticated": True, "source": source_label, "user": user},
            },
            as_json=as_json,
            as_yaml=as_yaml,
        )
    except Exception as exc:
        _emit_error(_error_code(exc), str(exc), as_json=as_json, as_yaml=as_yaml)


@cli.command("status")
@click.option("--json", "as_json", is_flag=True)
@click.option("--yaml", "as_yaml", is_flag=True)
def cmd_status(as_json: bool, as_yaml: bool) -> None:
    """Check current Xiaohongshu authentication status."""
    try:
        with _open_client() as client:
            info = client.get_self_info()
        user = _normalize_user(info)
        if user["guest"] or not user["id"]:
            raise SessionExpiredError("Saved cookies resolved to a guest session. Run: xhs-vault login")
        _emit(
            {"ok": True, "schema_version": "1", "data": {"authenticated": True, "user": user}},
            as_json=as_json,
            as_yaml=as_yaml,
        )
    except Exception as exc:
        _emit_error(_error_code(exc), str(exc), as_json=as_json, as_yaml=as_yaml)


@cli.command("logout")
@click.option("--json", "as_json", is_flag=True)
@click.option("--yaml", "as_yaml", is_flag=True)
def cmd_logout(as_json: bool, as_yaml: bool) -> None:
    """Clear ~/.xhs-vault/cookies.json."""
    removed = clear_cookies()
    _emit(
        {"ok": True, "schema_version": "1", "data": {"logged_out": True, "removed_cookie_file": removed}},
        as_json=as_json,
        as_yaml=as_yaml,
    )


# ─── Album Commands ───────────────────────────────────────────────────────────


@cli.command("list")
@click.option("--user-id", default=None, help="Target user ID (defaults to current logged-in user).")
@click.option("--json", "as_json", is_flag=True, help="Output JSON.")
@click.option("--yaml", "as_yaml", is_flag=True, help="Output YAML.")
def cmd_list(user_id: str | None, as_json: bool, as_yaml: bool) -> None:
    """List all collection albums (专辑)."""
    try:
        with _open_client() as client:
            uid = user_id or client.get_self_user_id()
            raw_boards = client.list_user_boards(uid)
            boards = [_normalize_board(b) for b in raw_boards]
            if not as_json and not as_yaml and sys.stdout.isatty():
                click.echo(f"共 {len(boards)} 个专辑 (user_id={uid}):")
                for i, b in enumerate(boards, 1):
                    click.echo(
                        f"  {i:2d}. [{b['privacy_label']}] {b['name']} ({b['total']} 条)  id={b['id']}"
                    )
            else:
                _emit(
                    {"ok": True, "schema_version": "1", "data": {"user_id": uid, "count": len(boards), "boards": boards}},
                    as_json=as_json,
                    as_yaml=as_yaml,
                )
    except Exception as exc:
        _emit_error(_error_code(exc), str(exc), as_json=as_json, as_yaml=as_yaml)


@cli.command("info")
@click.argument("board_ref")
@click.option("--json", "as_json", is_flag=True)
@click.option("--yaml", "as_yaml", is_flag=True)
def cmd_info(board_ref: str, as_json: bool, as_yaml: bool) -> None:
    """Show metadata of a single album (by ID or unique name)."""
    try:
        with _open_client() as client:
            bid = board_ref
            if not BOARD_ID_RE.match(board_ref):
                uid = client.get_self_user_id()
                boards = [_normalize_board(b) for b in client.list_user_boards(uid)]
                bid = _resolve_board_ref(board_ref, boards)["id"]
            info = client.get_board_info(bid)
            _emit(
                {"ok": True, "schema_version": "1", "data": {"board": _normalize_board(info), "raw": info}},
                as_json=as_json,
                as_yaml=as_yaml,
            )
    except Exception as exc:
        _emit_error(_error_code(exc), str(exc), as_json=as_json, as_yaml=as_yaml)


@cli.command("notes")
@click.argument("board_ref")
@click.option("--all", "fetch_all", is_flag=True, default=True, help="Fetch all pages (default).")
@click.option("--max-pages", default=50, type=int, help="Maximum pages to fetch.")
@click.option("--json", "as_json", is_flag=True)
@click.option("--yaml", "as_yaml", is_flag=True)
def cmd_notes(board_ref: str, fetch_all: bool, max_pages: int, as_json: bool, as_yaml: bool) -> None:
    """List notes inside an album (by ID or unique name)."""
    try:
        with _open_client() as client:
            bid = board_ref
            board_name = ""
            if not BOARD_ID_RE.match(board_ref):
                uid = client.get_self_user_id()
                boards = [_normalize_board(b) for b in client.list_user_boards(uid)]
                resolved = _resolve_board_ref(board_ref, boards)
                bid, board_name = resolved["id"], resolved["name"]
            raw_notes, has_more, cursor = client.list_board_notes(
                bid, fetch_all=fetch_all, max_pages=max_pages
            )
            notes = [_normalize_note(n) for n in raw_notes]
            _emit(
                {
                    "ok": True,
                    "schema_version": "1",
                    "data": {
                        "board_id": bid,
                        "board_name": board_name,
                        "count": len(notes),
                        "has_more": has_more,
                        "cursor": cursor,
                        "notes": notes,
                    },
                },
                as_json=as_json,
                as_yaml=as_yaml,
            )
    except Exception as exc:
        _emit_error(_error_code(exc), str(exc), as_json=as_json, as_yaml=as_yaml)


# ─── Discovery Commands (Inventory, Likes, Inspect) ───────────────────────────


@cli.command("inventory")
@click.option("--incremental", is_flag=True, default=False, help="Fetch only new favorites since the last saved watermark.")
@click.option("--no-update-watermark", is_flag=True, default=False, help="Do not update ~/.xhs-vault/watermark.json.")
@click.option("--max-fav-pages", default=100, type=int, help="Max favorite pages to fetch.")
@click.option("--max-board-pages", default=50, type=int, help="Max pages per album.")
@click.option("--start-cursor", default="", help="Optional pagination cursor to resume older favorites.")
@click.option("--out", "out_path", default=None, help="Output JSON snapshot path.")
@click.option("--json", "as_json", is_flag=True)
@click.option("--yaml", "as_yaml", is_flag=True)
def cmd_inventory(
    incremental: bool,
    no_update_watermark: bool,
    max_fav_pages: int,
    max_board_pages: int,
    start_cursor: str,
    out_path: str | None,
    as_json: bool,
    as_yaml: bool,
) -> None:
    """Take a read-only snapshot of albums, favorites, and uncategorized notes (supports --incremental)."""
    try:
        target_path = Path(out_path) if out_path else (get_config_dir() / "boards_inventory.json")
        target_path.parent.mkdir(parents=True, exist_ok=True)

        with _open_client(delay=1.1) as client:
            uid = client.get_self_user_id()
            wm = load_watermark(uid)
            known_fav_ids: list[str] = list(wm.get("known_favorite_ids") or [])
            prev_board_totals: dict[str, int] = dict(wm.get("board_totals") or {})

            use_incremental = incremental and bool(known_fav_ids) and not start_cursor
            fallback_reason = None
            if incremental and not known_fav_ids:
                fallback_reason = "no_watermark_yet_ran_full"

            raw_boards = client.list_user_boards(uid)
            boards = [_normalize_board(b) for b in raw_boards]

            note_to_boards: dict[str, list[dict[str, Any]]] = {}
            board_details: list[dict[str, Any]] = []
            boards_fetched_count = 0

            for b in boards:
                bid = b["id"]
                if use_incremental:
                    # Only inspect boards whose count grew (or brand-new boards) since last watermark
                    prev_total = prev_board_totals.get(bid, -1)
                    should_fetch = b["total"] > 0 and (prev_total == -1 or b["total"] > prev_total)
                    if should_fetch:
                        raw_bn, has_more, _ = client.list_board_notes(bid, fetch_all=True, max_pages=2)
                        b_notes = [_normalize_note(n) for n in raw_bn]
                        boards_fetched_count += 1
                    else:
                        b_notes = []
                        has_more = False
                else:
                    if b["total"] == 0:
                        b_notes = []
                        has_more = False
                    else:
                        raw_bn, has_more, _ = client.list_board_notes(
                            bid, fetch_all=True, max_pages=max_board_pages
                        )
                        b_notes = [_normalize_note(n) for n in raw_bn]
                        boards_fetched_count += 1

                nids = [n["note_id"] for n in b_notes]
                for nid in nids:
                    note_to_boards.setdefault(nid, []).append(
                        {"id": bid, "name": b["name"], "privacy": b["privacy"]}
                    )
                board_details.append(
                    {
                        **b,
                        "fetched_count": len(b_notes),
                        "has_more": has_more,
                        "note_ids": nids,
                        "notes": b_notes,
                    }
                )

            stop_ids = set(known_fav_ids) if use_incremental else None
            raw_favs, fav_has_more, fav_cursor, hit_watermark = client.list_all_favorites(
                uid,
                max_pages=max_fav_pages,
                start_cursor=start_cursor,
                stop_ids=stop_ids,
            )

            favorites = []
            uncategorized = []
            for rf in raw_favs:
                fn = _normalize_note(rf, xsec_source="pc_collect")
                fn["boards"] = note_to_boards.get(fn["note_id"], [])
                favorites.append(fn)
                if not fn["boards"]:
                    uncategorized.append(fn)

            if not no_update_watermark and not start_cursor:
                new_ids = [f["note_id"] for f in favorites]
                save_watermark(
                    uid,
                    {
                        "known_favorite_ids": _merge_watermark_ids(new_ids, known_fav_ids),
                        "board_totals": {b["id"]: b["total"] for b in boards},
                    },
                )

            top_uncat_authors = Counter(
                n["author"] for n in uncategorized if n["author"]
            ).most_common(15)

            summary = {
                "user_id": uid,
                "captured_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                "incremental": use_incremental,
                "hit_watermark": hit_watermark,
                "incremental_fallback_reason": fallback_reason,
                "board_count": len(board_details),
                "boards_fetched_count": boards_fetched_count,
                "favorites_count": len(favorites),
                "favorites_has_more": fav_has_more,
                "favorites_cursor": fav_cursor,
                "categorized_count": len(favorites) - len(uncategorized),
                "uncategorized_count": len(uncategorized),
                "duplicate_board_names": [
                    name for name, cnt in Counter(b["name"] for b in board_details).items() if cnt > 1
                ],
                "top_uncategorized_authors": [
                    {"author": a, "count": c} for a, c in top_uncat_authors
                ],
                "snapshot_path": str(target_path),
            }

            snapshot = {
                "summary": summary,
                "boards": board_details,
                "favorites": favorites,
                "uncategorized": uncategorized,
            }
            target_path.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2), encoding="utf-8")
            target_path.chmod(0o600)

            _emit(
                {
                    "ok": True,
                    "schema_version": "1",
                    "data": {
                        "summary": summary,
                        "boards": [
                            {k: b[k] for k in ("id", "name", "privacy_label", "total", "fetched_count")}
                            for b in board_details
                        ],
                    },
                },
                as_json=as_json,
                as_yaml=as_yaml,
            )
    except Exception as exc:
        _emit_error(_error_code(exc), str(exc), as_json=as_json, as_yaml=as_yaml)


@cli.command("likes")
@click.option("--incremental", is_flag=True, default=False, help="Fetch only new liked notes since the last saved watermark.")
@click.option("--no-update-watermark", is_flag=True, default=False, help="Do not update ~/.xhs-vault/watermark.json.")
@click.option("--max-pages", default=30, type=int, help="Max liked-note pages to fetch (default 30 ≈ 300 notes).")
@click.option("--start-cursor", default="", help="Pagination cursor to fetch older likes.")
@click.option(
    "--inventory",
    "inventory_file",
    default=None,
    type=click.Path(exists=True, dir_okay=False),
    help="Existing inventory JSON to cross-check against without re-fetching boards.",
)
@click.option(
    "--cross-check/--no-cross-check",
    default=True,
    help="Cross-check likes against albums/favorites to isolate liked-only notes (default: enabled).",
)
@click.option("--out", "out_path", default=None, help="Output JSON snapshot path.")
@click.option("--json", "as_json", is_flag=True)
@click.option("--yaml", "as_yaml", is_flag=True)
def cmd_likes(
    incremental: bool,
    no_update_watermark: bool,
    max_pages: int,
    start_cursor: str,
    inventory_file: str | None,
    cross_check: bool,
    out_path: str | None,
    as_json: bool,
    as_yaml: bool,
) -> None:
    """Fetch liked notes (赞过) and identify liked-only notes not yet saved in albums (supports --incremental)."""
    try:
        target_path = Path(out_path) if out_path else (get_config_dir() / "likes_snapshot.json")
        target_path.parent.mkdir(parents=True, exist_ok=True)

        known_fav_ids: set[str] = set()
        note_to_boards: dict[str, list[dict[str, Any]]] = {}
        board_summary: list[dict[str, Any]] = []

        if cross_check and inventory_file:
            inv = json.loads(Path(inventory_file).read_text(encoding="utf-8"))
            for b in inv.get("boards", []):
                board_summary.append({k: b.get(k) for k in ("id", "name", "privacy_label", "total")})
                for nid in b.get("note_ids", []):
                    known_fav_ids.add(nid)
                    note_to_boards.setdefault(nid, []).append(
                        {"id": b.get("id"), "name": b.get("name"), "privacy": b.get("privacy")}
                    )
            for f in inv.get("favorites", []):
                if f.get("note_id"):
                    known_fav_ids.add(f["note_id"])

        with _open_client(delay=1.1) as client:
            uid = client.get_self_user_id()
            wm = load_watermark(uid)
            known_like_ids: list[str] = list(wm.get("known_like_ids") or [])
            use_incremental = incremental and bool(known_like_ids) and not start_cursor
            fallback_reason = "no_watermark_yet_ran_full" if (incremental and not known_like_ids) else None

            if cross_check and not inventory_file:
                raw_boards = client.list_user_boards(uid)
                for rb in raw_boards:
                    b = _normalize_board(rb)
                    board_summary.append({k: b[k] for k in ("id", "name", "privacy_label", "total")})
                    if b["total"] > 0:
                        raw_bn, _, _ = client.list_board_notes(
                            b["id"], fetch_all=True, max_pages=(2 if use_incremental else 50)
                        )
                        for n in raw_bn:
                            nid = str(n.get("note_id") or n.get("id") or "")
                            if nid:
                                known_fav_ids.add(nid)
                                note_to_boards.setdefault(nid, []).append(
                                    {"id": b["id"], "name": b["name"], "privacy": b["privacy"]}
                                )

            stop_ids = set(known_like_ids) if use_incremental else None
            raw_likes, has_more, next_cursor, hit_watermark = client.list_all_likes(
                uid, max_pages=max_pages, start_cursor=start_cursor, stop_ids=stop_ids
            )

        likes = []
        liked_only = []
        already_archived = []
        for rl in raw_likes:
            ln = _normalize_note(rl, xsec_source="pc_like")
            ln["boards"] = note_to_boards.get(ln["note_id"], [])
            ln["in_favorites_or_boards"] = ln["note_id"] in known_fav_ids
            likes.append(ln)
            if ln["in_favorites_or_boards"]:
                already_archived.append(ln)
            else:
                liked_only.append(ln)

        if not no_update_watermark and not start_cursor and likes:
            save_watermark(
                uid,
                {"known_like_ids": _merge_watermark_ids([n["note_id"] for n in likes], known_like_ids)},
            )

        summary = {
            "user_id": uid,
            "captured_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "incremental": use_incremental,
            "hit_watermark": hit_watermark,
            "incremental_fallback_reason": fallback_reason,
            "likes_count": len(likes),
            "likes_has_more": has_more,
            "likes_cursor": next_cursor,
            "cross_checked": cross_check,
            "already_archived_count": len(already_archived),
            "liked_only_count": len(liked_only),
            "top_liked_only_authors": [
                {"author": a, "count": c}
                for a, c in Counter(n["author"] for n in liked_only if n["author"]).most_common(15)
            ],
            "snapshot_path": str(target_path),
        }

        snapshot = {
            "summary": summary,
            "boards": board_summary,
            "likes": likes,
            "liked_only": liked_only,
        }
        target_path.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2), encoding="utf-8")
        target_path.chmod(0o600)

        _emit(
            {
                "ok": True,
                "schema_version": "1",
                "data": {
                    "summary": summary,
                    "sample_liked_only": [
                        {k: n[k] for k in ("note_id", "title", "type", "author", "likes")}
                        for n in liked_only[:10]
                    ],
                },
            },
            as_json=as_json,
            as_yaml=as_yaml,
        )
    except Exception as exc:
        _emit_error(_error_code(exc), str(exc), as_json=as_json, as_yaml=as_yaml)


@cli.command("inspect")
@click.argument("note_id")
@click.option("--xsec-token", default="", help="Optional xsec_token from snapshot (improves reliability).")
@click.option("--xsec-source", default="pc_like", help="xsec_source (default: pc_like).")
@click.option("--json", "as_json", is_flag=True)
@click.option("--yaml", "as_yaml", is_flag=True)
def cmd_inspect(
    note_id: str,
    xsec_token: str,
    xsec_source: str,
    as_json: bool,
    as_yaml: bool,
) -> None:
    """Inspect a note's full description, tags, and interaction status (for ambiguous titles)."""
    try:
        with _open_client() as client:
            raw = client.get_note_detail(note_id, xsec_token=xsec_token, xsec_source=xsec_source)
        detail = _normalize_note_detail(raw, fallback_id=note_id)
        _emit(
            {"ok": True, "schema_version": "1", "data": detail},
            as_json=as_json,
            as_yaml=as_yaml,
        )
    except Exception as exc:
        _emit_error(_error_code(exc), str(exc), as_json=as_json, as_yaml=as_yaml)


# ─── Write Commands ───────────────────────────────────────────────────────────


@cli.command("create")
@click.argument("name")
@click.option("--desc", default="", help="Album description.")
@click.option("--public", "is_public", is_flag=True, default=False, help="Make album public (default is private).")
@click.option("--private", "is_private", is_flag=True, default=False, help="Make album private (default).")
@click.option("--json", "as_json", is_flag=True)
@click.option("--yaml", "as_yaml", is_flag=True)
def cmd_create(
    name: str,
    desc: str,
    is_public: bool,
    is_private: bool,
    as_json: bool,
    as_yaml: bool,
) -> None:
    """Create a new Xiaohongshu collection album (max 12 chars)."""
    privacy = 0 if (is_public and not is_private) else 1
    try:
        with _open_client() as client:
            created = client.create_board(name=name, desc=desc, privacy=privacy)
            _emit(
                {
                    "ok": True,
                    "schema_version": "1",
                    "data": {
                        "id": created.get("id"),
                        "name": created.get("name", name),
                        "desc": created.get("desc", desc),
                        "privacy": privacy,
                        "privacy_label": _privacy_label(privacy),
                    },
                },
                as_json=as_json,
                as_yaml=as_yaml,
            )
    except Exception as exc:
        _emit_error(_error_code(exc), str(exc), as_json=as_json, as_yaml=as_yaml)


@cli.command("update")
@click.argument("board_ref")
@click.option("--name", default=None, help="New album name (max 12 chars).")
@click.option("--desc", default=None, help="New album description.")
@click.option("--public", "set_public", is_flag=True, default=False, help="Set album to public.")
@click.option("--private", "set_private", is_flag=True, default=False, help="Set album to private.")
@click.option("--json", "as_json", is_flag=True)
@click.option("--yaml", "as_yaml", is_flag=True)
def cmd_update(
    board_ref: str,
    name: str | None,
    desc: str | None,
    set_public: bool,
    set_private: bool,
    as_json: bool,
    as_yaml: bool,
) -> None:
    """Update an album's name, description, or privacy."""
    if set_public and set_private:
        _emit_error("invalid_args", "Cannot pass both --public and --private.", as_json=as_json, as_yaml=as_yaml)
    privacy = 0 if set_public else (1 if set_private else None)
    try:
        with _open_client() as client:
            bid = board_ref
            if not BOARD_ID_RE.match(board_ref):
                uid = client.get_self_user_id()
                boards = [_normalize_board(b) for b in client.list_user_boards(uid)]
                bid = _resolve_board_ref(board_ref, boards)["id"]
            updated = client.update_board(bid, name=name, desc=desc, privacy=privacy)
            _emit(
                {"ok": True, "schema_version": "1", "data": _normalize_board(updated)},
                as_json=as_json,
                as_yaml=as_yaml,
            )
    except Exception as exc:
        _emit_error(_error_code(exc), str(exc), as_json=as_json, as_yaml=as_yaml)


@cli.command("delete")
@click.argument("board_ref")
@click.option("--yes", "-y", "confirmed", is_flag=True, default=False, help="Confirm deletion.")
@click.option("--json", "as_json", is_flag=True)
@click.option("--yaml", "as_yaml", is_flag=True)
def cmd_delete(board_ref: str, confirmed: bool, as_json: bool, as_yaml: bool) -> None:
    """Delete an album (notes inside remain in general favorites). Requires --yes."""
    if not confirmed:
        _emit_error(
            "confirmation_required",
            "Refusing to delete album without --yes flag.",
            as_json=as_json,
            as_yaml=as_yaml,
        )
    try:
        with _open_client() as client:
            bid = board_ref
            if not BOARD_ID_RE.match(board_ref):
                uid = client.get_self_user_id()
                boards = [_normalize_board(b) for b in client.list_user_boards(uid)]
                bid = _resolve_board_ref(board_ref, boards)["id"]
            client.delete_board(bid)
            _emit(
                {"ok": True, "schema_version": "1", "data": {"deleted_board_id": bid}},
                as_json=as_json,
                as_yaml=as_yaml,
            )
    except Exception as exc:
        _emit_error(_error_code(exc), str(exc), as_json=as_json, as_yaml=as_yaml)


@cli.command("move")
@click.argument("target_board")
@click.argument("note_ids", nargs=-1, required=True)
@click.option(
    "--from",
    "source_board",
    default=None,
    help="Source album ID or unique name (required when moving a note already in another album).",
)
@click.option(
    "--collect-first",
    is_flag=True,
    default=False,
    help="Favorite (collect) each note before adding to target album (for liked-only notes).",
)
@click.option("--delay", default=2.0, type=float, help="Base delay in seconds between notes.")
@click.option("--verify", is_flag=True, default=False, help="Read back target album after moving to verify.")
@click.option("--json", "as_json", is_flag=True)
@click.option("--yaml", "as_yaml", is_flag=True)
def cmd_move(
    target_board: str,
    note_ids: tuple[str, ...],
    source_board: str | None,
    collect_first: bool,
    delay: float,
    verify: bool,
    as_json: bool,
    as_yaml: bool,
) -> None:
    """Add notes to TARGET_BOARD, or atomically move from --from SOURCE_BOARD to TARGET_BOARD."""
    try:
        with _open_client(delay=1.0) as client:
            boards_cache: list[dict[str, Any]] | None = None

            def resolve(ref: str) -> str:
                nonlocal boards_cache
                if BOARD_ID_RE.match(ref):
                    return ref
                if boards_cache is None:
                    uid = client.get_self_user_id()
                    boards_cache = [_normalize_board(b) for b in client.list_user_boards(uid)]
                return _resolve_board_ref(ref, boards_cache)["id"]

            target_id = resolve(target_board)
            source_id = resolve(source_board) if source_board else None

            succeeded: list[str] = []
            failed: list[dict[str, str]] = []
            for idx, nid in enumerate(note_ids):
                if idx > 0:
                    _sleep_paced(delay)
                try:
                    if collect_first:
                        client.favorite_note(nid)
                        time.sleep(0.8)
                    client.move_note(nid, target_id, source_board_id=source_id)
                    succeeded.append(nid)
                except (NeedVerifyError, IpBlockedError, SessionExpiredError) as exc:
                    failed.append({"note_id": nid, "code": _error_code(exc), "error": str(exc)})
                    _emit(
                        {
                            "ok": False,
                            "schema_version": "1",
                            "error": {"code": _error_code(exc), "message": str(exc)},
                            "data": {
                                "target_board_id": target_id,
                                "source_board_id": source_id,
                                "succeeded": succeeded,
                                "failed": failed,
                            },
                        },
                        as_json=as_json,
                        as_yaml=as_yaml,
                    )
                    sys.exit(1)
                except Exception as exc:
                    failed.append({"note_id": nid, "code": _error_code(exc), "error": str(exc)})

            verified_ids: list[str] | None = None
            if verify and succeeded:
                time.sleep(1.5)
                bnotes, _, _ = client.list_board_notes(target_id, fetch_all=True)
                present = {str(n.get("note_id") or n.get("id") or "") for n in bnotes}
                verified_ids = [nid for nid in succeeded if nid in present]

            _emit(
                {
                    "ok": len(failed) == 0,
                    "schema_version": "1",
                    "data": {
                        "target_board_id": target_id,
                        "source_board_id": source_id,
                        "succeeded": succeeded,
                        "failed": failed,
                        "verified": verified_ids,
                    },
                },
                as_json=as_json,
                as_yaml=as_yaml,
            )
            if failed:
                sys.exit(1)
    except Exception as exc:
        _emit_error(_error_code(exc), str(exc), as_json=as_json, as_yaml=as_yaml)


@cli.command("apply")
@click.argument("plan_file", type=click.Path(exists=True, dir_okay=False))
@click.option("--dry-run", is_flag=True, default=False, help="Validate plan and preview actions without writing.")
@click.option("--resume", is_flag=True, default=False, help="Skip actions already recorded as done in state file.")
@click.option("--delay", default=2.5, type=float, help="Base delay in seconds between write operations.")
@click.option("--verify", is_flag=True, default=False, help="Verify affected album membership after completion.")
@click.option("--json", "as_json", is_flag=True)
@click.option("--yaml", "as_yaml", is_flag=True)
def cmd_apply(
    plan_file: str,
    dry_run: bool,
    resume: bool,
    delay: float,
    verify: bool,
    as_json: bool,
    as_yaml: bool,
) -> None:
    """Apply a confirmed JSON plan (create_boards, moves, promote_likes, unfavorites, unlikes)."""
    plan_path = Path(plan_file)
    state_path = plan_path.with_suffix(plan_path.suffix + ".state.json")

    try:
        plan = json.loads(plan_path.read_text(encoding="utf-8"))
    except Exception as exc:
        _emit_error("invalid_plan", f"Failed to parse plan JSON: {exc}", as_json=as_json, as_yaml=as_yaml)

    state: dict[str, Any] = {
        "schema_version": "2",
        "created_boards": {},
        "moved_notes": [],
        "promoted_likes": [],
        "unfavorited_notes": [],
        "unliked_notes": [],
        "history": [],
        "failed": [],
    }
    if resume and state_path.exists():
        try:
            loaded = json.loads(state_path.read_text(encoding="utf-8"))
            for key in state:
                if key in loaded:
                    state[key] = loaded[key]
        except Exception:
            pass

    def save_state() -> None:
        if not dry_run:
            state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")

    try:
        with _open_client(delay=1.0) as client:
            uid = client.get_self_user_id()
            boards = [_normalize_board(b) for b in client.list_user_boards(uid)]

            create_specs, move_specs, promote_specs, unfav_specs, unlike_specs, planned_new_names = _validate_plan(
                plan, boards
            )

            if dry_run:
                _emit(
                    {
                        "ok": True,
                        "schema_version": "1",
                        "data": {
                            "dry_run": True,
                            "create_boards_count": len(planned_new_names),
                            "create_boards": sorted(planned_new_names),
                            "moves_count": len(move_specs),
                            "promote_likes_count": len(promote_specs),
                            "unfavorites_count": len(unfav_specs),
                            "unlikes_count": len(unlike_specs),
                            "already_moved": len(state["moved_notes"]),
                            "already_promoted": len(state["promoted_likes"]),
                            "already_unfavorited": len(state["unfavorited_notes"]),
                            "already_unliked": len(state["unliked_notes"]),
                        },
                    },
                    as_json=as_json,
                    as_yaml=as_yaml,
                )
                return

            existing_names = {b["name"] for b in boards}

            # Phase 1: create missing boards
            for spec in create_specs:
                bname = str(spec.get("name") or "").strip()
                if bname in existing_names or bname in state["created_boards"]:
                    continue
                priv = int(spec.get("privacy", 1))
                created = client.create_board(
                    name=bname,
                    desc=str(spec.get("desc") or ""),
                    privacy=priv,
                )
                new_id = str(created.get("id") or "")
                state["created_boards"][bname] = new_id
                state["history"].append({"op": "create_board", "board_id": new_id, "name": bname, "privacy": priv})
                boards.append(
                    {
                        "id": new_id,
                        "name": bname,
                        "privacy": priv,
                        "privacy_label": _privacy_label(priv),
                        "total": 0,
                        "desc": str(spec.get("desc") or ""),
                    }
                )
                existing_names.add(bname)
                save_state()
                _sleep_paced(delay)

            def resolve_target(ref: str) -> str:
                if ref in state["created_boards"]:
                    return state["created_boards"][ref]
                return _resolve_board_ref(ref, boards)["id"]

            affected_targets: dict[str, set[str]] = {}

            # Phase 2: moves (favorites -> album, or album A -> album B)
            done_moves = set(state["moved_notes"])
            for m in move_specs:
                nid = str(m["note_id"])
                if nid in done_moves:
                    continue
                t_ref = str(m.get("target_board") or m.get("target_board_id")).strip()
                s_ref = str(m.get("source_board") or m.get("source_board_id") or "").strip()
                target_id = resolve_target(t_ref)
                source_id = _resolve_board_ref(s_ref, boards)["id"] if s_ref else None
                try:
                    client.move_note(nid, target_id, source_board_id=source_id)
                    state["moved_notes"].append(nid)
                    state["history"].append({
                        "op": "move",
                        "note_id": nid,
                        "source_board_id": source_id,
                        "target_board_id": target_id,
                    })
                    done_moves.add(nid)
                    affected_targets.setdefault(target_id, set()).add(nid)
                    save_state()
                    _sleep_paced(delay)
                except (NeedVerifyError, IpBlockedError, SessionExpiredError) as exc:
                    state["failed"].append({"op": "move", "note_id": nid, "code": _error_code(exc), "error": str(exc)})
                    save_state()
                    _emit_error(
                        _error_code(exc),
                        f"Paused on move {nid}: {exc}. Resume with --resume after resolving.",
                        as_json=as_json,
                        as_yaml=as_yaml,
                    )
                except Exception as exc:
                    state["failed"].append({"op": "move", "note_id": nid, "code": _error_code(exc), "error": str(exc)})
                    save_state()

            # Phase 3: promote_likes (favorite_note -> short pause -> move_note)
            done_promoted = set(state["promoted_likes"])
            for p in promote_specs:
                nid = str(p["note_id"])
                if nid in done_promoted:
                    continue
                t_ref = str(p.get("target_board") or p.get("target_board_id")).strip()
                target_id = resolve_target(t_ref)
                try:
                    client.favorite_note(nid)
                    time.sleep(0.8)
                    client.move_note(nid, target_id)
                    state["promoted_likes"].append(nid)
                    state["history"].append({
                        "op": "promote_like",
                        "note_id": nid,
                        "target_board_id": target_id,
                    })
                    done_promoted.add(nid)
                    affected_targets.setdefault(target_id, set()).add(nid)
                    save_state()
                    _sleep_paced(delay)
                except (NeedVerifyError, IpBlockedError, SessionExpiredError) as exc:
                    state["failed"].append(
                        {"op": "promote_like", "note_id": nid, "code": _error_code(exc), "error": str(exc)}
                    )
                    save_state()
                    _emit_error(
                        _error_code(exc),
                        f"Paused on promote_like {nid}: {exc}. Resume with --resume after resolving.",
                        as_json=as_json,
                        as_yaml=as_yaml,
                    )
                except Exception as exc:
                    state["failed"].append(
                        {"op": "promote_like", "note_id": nid, "code": _error_code(exc), "error": str(exc)}
                    )
                    save_state()

            # Phase 4: unfavorites
            done_unfavs = set(state["unfavorited_notes"])
            for u in unfav_specs:
                nid = str(u["note_id"] if isinstance(u, dict) else u)
                src_hint = str(u.get("source_board_id") or u.get("source_board") or "").strip() if isinstance(u, dict) else ""
                if nid in done_unfavs:
                    continue
                try:
                    client.unfavorite_note(nid)
                    state["unfavorited_notes"].append(nid)
                    state["history"].append({
                        "op": "unfavorite",
                        "note_id": nid,
                        "source_board_id": src_hint or None,
                    })
                    done_unfavs.add(nid)
                    save_state()
                    _sleep_paced(delay)
                except (NeedVerifyError, IpBlockedError, SessionExpiredError) as exc:
                    state["failed"].append(
                        {"op": "unfavorite", "note_id": nid, "code": _error_code(exc), "error": str(exc)}
                    )
                    save_state()
                    _emit_error(
                        _error_code(exc),
                        f"Paused on unfavorite {nid}: {exc}. Resume with --resume after resolving.",
                        as_json=as_json,
                        as_yaml=as_yaml,
                    )
                except Exception as exc:
                    state["failed"].append(
                        {"op": "unfavorite", "note_id": nid, "code": _error_code(exc), "error": str(exc)}
                    )
                    save_state()

            # Phase 5: unlikes
            done_unlikes = set(state["unliked_notes"])
            for u in unlike_specs:
                nid = str(u["note_id"] if isinstance(u, dict) else u)
                if nid in done_unlikes:
                    continue
                try:
                    client.unlike_note(nid)
                    state["unliked_notes"].append(nid)
                    state["history"].append({"op": "unlike", "note_id": nid})
                    done_unlikes.add(nid)
                    save_state()
                    _sleep_paced(delay)
                except (NeedVerifyError, IpBlockedError, SessionExpiredError) as exc:
                    state["failed"].append(
                        {"op": "unlike", "note_id": nid, "code": _error_code(exc), "error": str(exc)}
                    )
                    save_state()
                    _emit_error(
                        _error_code(exc),
                        f"Paused on unlike {nid}: {exc}. Resume with --resume after resolving.",
                        as_json=as_json,
                        as_yaml=as_yaml,
                    )
                except Exception as exc:
                    state["failed"].append(
                        {"op": "unlike", "note_id": nid, "code": _error_code(exc), "error": str(exc)}
                    )
                    save_state()

            # Optional Phase 6: read-back verification
            verification: dict[str, Any] = {}
            if verify and affected_targets:
                time.sleep(1.5)
                for tid, expected_nids in affected_targets.items():
                    bnotes, _, _ = client.list_board_notes(tid, fetch_all=True)
                    present = {str(n.get("note_id") or n.get("id") or "") for n in bnotes}
                    missing = sorted(expected_nids - present)
                    verification[tid] = {
                        "expected_added": len(expected_nids),
                        "verified_present": len(expected_nids) - len(missing),
                        "missing": missing,
                        "board_total_now": len(bnotes),
                    }

            _emit(
                {
                    "ok": len(state["failed"]) == 0,
                    "schema_version": "1",
                    "data": {
                        "created_boards": state["created_boards"],
                        "moved_count": len(state["moved_notes"]),
                        "promoted_likes_count": len(state["promoted_likes"]),
                        "unfavorited_count": len(state["unfavorited_notes"]),
                        "unliked_count": len(state["unliked_notes"]),
                        "failed_count": len(state["failed"]),
                        "failed": state["failed"],
                        "state_file": str(state_path),
                        "verification": verification if verify else None,
                    },
                },
                as_json=as_json,
                as_yaml=as_yaml,
            )
    except Exception as exc:
        _emit_error(_error_code(exc), str(exc), as_json=as_json, as_yaml=as_yaml)


@cli.command("rollback")
@click.argument("state_file", type=click.Path(exists=True, dir_okay=False))
@click.option("--dry-run", is_flag=True, default=False, help="Preview exact reverse actions without executing.")
@click.option("--resume", is_flag=True, default=False, help="Resume an interrupted rollback from .rollback.json.")
@click.option("--delay", default=2.0, type=float, help="Base delay in seconds between reverse operations.")
@click.option(
    "--delete-created-boards",
    is_flag=True,
    default=False,
    help="Also delete newly created albums if they are empty after rolling back notes.",
)
@click.option("--json", "as_json", is_flag=True)
@click.option("--yaml", "as_yaml", is_flag=True)
def cmd_rollback(
    state_file: str,
    dry_run: bool,
    resume: bool,
    delay: float,
    delete_created_boards: bool,
    as_json: bool,
    as_yaml: bool,
) -> None:
    """Safely undo a previous `apply` run in reverse order using its .state.json file."""
    state_path = Path(state_file)
    rb_path = state_path.with_suffix(state_path.suffix + ".rollback.json")

    try:
        apply_state = json.loads(state_path.read_text(encoding="utf-8"))
    except Exception as exc:
        _emit_error("invalid_state", f"Failed to parse state file: {exc}", as_json=as_json, as_yaml=as_yaml)

    actions = _build_rollback_actions(apply_state, delete_created_boards=delete_created_boards)
    rb_state: dict[str, Any] = {"done_keys": [], "skipped": [], "failed": []}
    if resume and rb_path.exists():
        try:
            loaded = json.loads(rb_path.read_text(encoding="utf-8"))
            for key in rb_state:
                if key in loaded:
                    rb_state[key] = loaded[key]
        except Exception:
            pass

    def save_rb() -> None:
        if not dry_run:
            rb_path.write_text(json.dumps(rb_state, ensure_ascii=False, indent=2), encoding="utf-8")

    done_keys = set(rb_state["done_keys"])
    pending = [a for a in actions if a["key"] not in done_keys]

    if dry_run:
        _emit(
            {
                "ok": True,
                "schema_version": "1",
                "data": {
                    "dry_run": True,
                    "total_actions": len(actions),
                    "pending_actions": len(pending),
                    "by_action": dict(Counter(a["action"] for a in pending)),
                    "actions_preview": pending[:25],
                },
            },
            as_json=as_json,
            as_yaml=as_yaml,
        )
        return

    try:
        with _open_client(delay=1.0) as client:
            for idx, act in enumerate(pending):
                if idx > 0:
                    _sleep_paced(delay)
                kind = act["action"]
                try:
                    if kind == "move_back":
                        client.move_note(
                            act["note_id"],
                            target_board_id=act["to_board_id"],
                            source_board_id=act["from_board_id"],
                        )
                    elif kind == "unassign_board":
                        client.unfavorite_note(act["note_id"])
                        time.sleep(0.8)
                        client.favorite_note(act["note_id"])
                    elif kind == "unfavorite_promoted":
                        client.unfavorite_note(act["note_id"])
                    elif kind == "refavorite":
                        client.favorite_note(act["note_id"])
                        if act.get("restore_board_id"):
                            time.sleep(0.8)
                            client.move_note(act["note_id"], target_board_id=act["restore_board_id"])
                    elif kind == "relike":
                        client.like_note(act["note_id"])
                    elif kind == "delete_empty_board":
                        bnotes, _, _ = client.list_board_notes(act["board_id"], fetch_all=False, max_pages=1)
                        if bnotes:
                            rb_state["skipped"].append({
                                "action": kind,
                                "board_id": act["board_id"],
                                "reason": f"board_not_empty ({len(bnotes)} notes)",
                            })
                            rb_state["done_keys"].append(act["key"])
                            save_rb()
                            continue
                        client.delete_board(act["board_id"])

                    rb_state["done_keys"].append(act["key"])
                    save_rb()
                except (NeedVerifyError, IpBlockedError, SessionExpiredError) as exc:
                    rb_state["failed"].append({**act, "code": _error_code(exc), "error": str(exc)})
                    save_rb()
                    _emit_error(
                        _error_code(exc),
                        f"Rollback paused on {kind}: {exc}. Resume with --resume after resolving.",
                        as_json=as_json,
                        as_yaml=as_yaml,
                    )
                except Exception as exc:
                    rb_state["failed"].append({**act, "code": _error_code(exc), "error": str(exc)})
                    save_rb()

        _emit(
            {
                "ok": len(rb_state["failed"]) == 0,
                "schema_version": "1",
                "data": {
                    "rolled_back_count": len(rb_state["done_keys"]) - len(rb_state["skipped"]),
                    "skipped_count": len(rb_state["skipped"]),
                    "skipped": rb_state["skipped"],
                    "failed_count": len(rb_state["failed"]),
                    "failed": rb_state["failed"],
                    "rollback_state_file": str(rb_path),
                },
            },
            as_json=as_json,
            as_yaml=as_yaml,
        )
    except Exception as exc:
        _emit_error(_error_code(exc), str(exc), as_json=as_json, as_yaml=as_yaml)


# ─── Offline Archive Export Command ───────────────────────────────────────────


def _collect_candidates_from_snapshot(
    snap: dict[str, Any],
    *,
    board_filters: tuple[str, ...],
    include_uncategorized: bool,
) -> list[dict[str, Any]]:
    """Build export candidates from an existing `inventory` or `likes` snapshot JSON."""
    candidates: list[dict[str, Any]] = []
    by_id: dict[str, dict[str, Any]] = {}

    def add_candidate(
        nid: str,
        *,
        album: str,
        xsec_token: str = "",
        xsec_source: str = "pc_collect",
        fallback_note: dict[str, Any] | None = None,
    ) -> None:
        if not nid:
            return
        if nid in by_id:
            if album not in by_id[nid]["all_albums"]:
                by_id[nid]["all_albums"].append(album)
            if xsec_token and not by_id[nid]["xsec_token"]:
                by_id[nid]["xsec_token"] = xsec_token
                by_id[nid]["xsec_source"] = xsec_source
            return
        entry = {
            "note_id": nid,
            "album": album,
            "all_albums": [album],
            "xsec_token": xsec_token,
            "xsec_source": xsec_source,
            "fallback_note": fallback_note or {"note_id": nid},
        }
        by_id[nid] = entry
        candidates.append(entry)

    # Likes snapshot
    if "likes" in snap and "boards" in snap and "favorites" not in snap:
        source_notes = snap.get("likes") or []
        for n in source_notes:
            nid = str(n.get("note_id") or "")
            nboards = [b.get("name") for b in (n.get("boards") or []) if isinstance(b, dict) and b.get("name")]
            if board_filters:
                matched = [bn for bn in nboards if bn in board_filters]
                if not matched:
                    continue
                album_name = matched[0]
            else:
                album_name = nboards[0] if nboards else LIKES_DIR
            add_candidate(
                nid,
                album=album_name,
                xsec_token=str(n.get("xsec_token") or ""),
                xsec_source="pc_like",
                fallback_note=n,
            )
        return candidates

    # Inventory snapshot
    fav_lookup: dict[str, dict[str, Any]] = {}
    for f in snap.get("favorites") or []:
        if isinstance(f, dict) and f.get("note_id"):
            fav_lookup[str(f["note_id"])] = f

    snap_boards = snap.get("boards") or []
    selected_boards = snap_boards
    if board_filters:
        wanted = set(board_filters)
        selected_boards = [b for b in snap_boards if b.get("id") in wanted or b.get("name") in wanted]
        if not selected_boards:
            raise click.ClickException(f"No matching albums in snapshot for: {', '.join(board_filters)}")

    for b in selected_boards:
        bname = str(b.get("name") or b.get("id") or UNCATEGORIZED_DIR)
        for nid in b.get("note_ids") or []:
            fb = fav_lookup.get(str(nid), {"note_id": str(nid)})
            add_candidate(
                str(nid),
                album=bname,
                xsec_token=str(fb.get("xsec_token") or ""),
                xsec_source="pc_collect" if fb.get("xsec_token") else "pc_board",
                fallback_note=fb,
            )

    if include_uncategorized and not board_filters:
        for u in snap.get("uncategorized_favorites") or []:
            nid = str(u.get("note_id") or "")
            add_candidate(
                nid,
                album=UNCATEGORIZED_DIR,
                xsec_token=str(u.get("xsec_token") or ""),
                xsec_source="pc_collect",
                fallback_note=u,
            )

    return candidates


@cli.command("export")
@click.option("--board", "board_refs", multiple=True, help="Export specific album(s) by ID or unique name (repeatable).")
@click.option("--all-boards", is_flag=True, default=False, help="Export all collection albums.")
@click.option(
    "--include-uncategorized",
    is_flag=True,
    default=False,
    help="Also include uncategorized favorites under _未归类/ (with --all-boards or --from-snapshot).",
)
@click.option("--likes", "from_likes", is_flag=True, default=False, help="Export liked notes under _赞过/.")
@click.option("--from-snapshot", "snapshot_file", default=None, help="Reuse an existing inventory/likes JSON snapshot.")
@click.option("--note", "note_ids", multiple=True, help="Export specific note ID(s) directly (repeatable).")
@click.option("--xsec-token", default="", help="Optional xsec_token when exporting a single --note.")
@click.option("--out", "out_dir", default="./xhs_archive", show_default=True, help="Local destination archive directory.")
@click.option("--with-comments", is_flag=True, default=False, help="Also archive top comments and author replies.")
@click.option("--comment-pages", default=2, show_default=True, type=int, help="Max comment pages per note (with --with-comments).")
@click.option("--no-media", is_flag=True, default=False, help="Export Markdown and metadata only (skip all images/videos).")
@click.option("--no-video", is_flag=True, default=False, help="Skip downloading MP4 video files.")
@click.option("--no-live-photo", is_flag=True, default=False, help="Skip downloading Live Photo video clips.")
@click.option("--max-pages", default=10, show_default=True, type=int, help="Max pages when fetching --likes or --include-uncategorized.")
@click.option(
    "--index-only",
    is_flag=True,
    default=False,
    help="Zero-/feed-API fast archive: build local Markdown catalog + CDN cover images without hitting note detail APIs.",
)
@click.option(
    "--limit",
    default=None,
    type=int,
    help=f"Max pending notes per run (default: {DEFAULT_SAFE_EXPORT_LIMIT} for full export; 0/unlimited for --index-only).",
)
@click.option(
    "--daily-budget",
    default=DEFAULT_DAILY_FEED_BUDGET,
    show_default=True,
    type=int,
    help="Soft daily /feed detail request cap persisted in .export_index.json (0 = unlimited).",
)
@click.option("--force", is_flag=True, default=False, help="Re-download notes even if already archived in .export_index.json.")
@click.option(
    "--delay",
    default=DEFAULT_EXPORT_DELAY,
    show_default=True,
    type=float,
    help="Base human-jittered delay (seconds) between full /feed detail requests.",
)
@click.option(
    "--break-every",
    default=DEFAULT_BREAK_EVERY,
    show_default=True,
    type=int,
    help="Pause for a longer human-like break every N full notes (0 = disable).",
)
@click.option(
    "--break-seconds",
    default=DEFAULT_BREAK_SECONDS,
    show_default=True,
    type=float,
    help="Base duration (seconds, randomized 0.8x..1.6x) of each periodic micro-break.",
)
@click.option("--dry-run", is_flag=True, default=False, help="Preview how many notes will be exported without downloading.")
@click.option("--json", "as_json", is_flag=True)
@click.option("--yaml", "as_yaml", is_flag=True)
def cmd_export(
    board_refs: tuple[str, ...],
    all_boards: bool,
    include_uncategorized: bool,
    from_likes: bool,
    snapshot_file: str | None,
    note_ids: tuple[str, ...],
    xsec_token: str,
    out_dir: str,
    with_comments: bool,
    comment_pages: int,
    no_media: bool,
    no_video: bool,
    no_live_photo: bool,
    max_pages: int,
    index_only: bool,
    limit: int | None,
    daily_budget: int,
    force: bool,
    delay: float,
    break_every: int,
    break_seconds: float,
    dry_run: bool,
    as_json: bool,
    as_yaml: bool,
) -> None:
    """Download notes (Markdown, metadata, all images, Live Photos, HD videos, optional comments) to local folders."""
    try:
        if not any([board_refs, all_boards, from_likes, snapshot_file, note_ids]):
            raise click.ClickException(
                "Specify what to export: --board <name_or_id>, --all-boards, --likes, --from-snapshot <file>, or --note <id>."
            )

        out_path = Path(out_dir).expanduser().resolve()
        index = load_export_index(out_path)
        candidates: list[dict[str, Any]] = []
        seen_ids: dict[str, dict[str, Any]] = {}

        def enqueue(entry: dict[str, Any]) -> None:
            nid = entry["note_id"]
            if not nid:
                return
            if nid in seen_ids:
                for a in entry["all_albums"]:
                    if a not in seen_ids[nid]["all_albums"]:
                        seen_ids[nid]["all_albums"].append(a)
                if entry.get("xsec_token") and not seen_ids[nid].get("xsec_token"):
                    seen_ids[nid]["xsec_token"] = entry["xsec_token"]
                    seen_ids[nid]["xsec_source"] = entry["xsec_source"]
                return
            seen_ids[nid] = entry
            candidates.append(entry)

        if snapshot_file:
            snap = json.loads(Path(snapshot_file).read_text(encoding="utf-8"))
            for item in _collect_candidates_from_snapshot(
                snap, board_filters=board_refs, include_uncategorized=include_uncategorized
            ):
                enqueue(item)

        for nid in note_ids:
            enqueue(
                {
                    "note_id": nid.strip(),
                    "album": SINGLE_NOTES_DIR,
                    "all_albums": [SINGLE_NOTES_DIR],
                    "xsec_token": xsec_token,
                    "xsec_source": "pc_feed",
                    "fallback_note": {"note_id": nid.strip()},
                }
            )

        need_remote_discovery = (not snapshot_file and (bool(board_refs) or all_boards)) or from_likes
        need_auth = need_remote_discovery or (not dry_run and not index_only)
        client_ctx = _open_client(delay=1.1) if need_auth else BoardClient({}, request_delay=0.0)
        with client_ctx as client:
            if need_remote_discovery:
                uid = client.get_self_user_id()
                if (not snapshot_file) and (board_refs or all_boards):
                    boards = [_normalize_board(b) for b in client.list_user_boards(uid)]
                    target_boards = (
                        boards
                        if all_boards
                        else [_resolve_board_ref(ref, boards) for ref in board_refs]
                    )
                    categorized_ids: set[str] = set()
                    for b in target_boards:
                        if b["total"] <= 0:
                            continue
                        raw_bn, _, _ = client.list_board_notes(b["id"], fetch_all=True, max_pages=100)
                        for rn in raw_bn:
                            norm = _normalize_note(rn, xsec_source="pc_board")
                            categorized_ids.add(norm["note_id"])
                            enqueue(
                                {
                                    "note_id": norm["note_id"],
                                    "album": b["name"],
                                    "all_albums": [b["name"]],
                                    "xsec_token": norm["xsec_token"],
                                    "xsec_source": "pc_board",
                                    "fallback_note": norm,
                                }
                            )
                    if all_boards and include_uncategorized:
                        raw_favs, _, _, _ = client.list_all_favorites(uid, max_pages=max_pages)
                        for rf in raw_favs:
                            norm = _normalize_note(rf, xsec_source="pc_collect")
                            if norm["note_id"] not in categorized_ids:
                                enqueue(
                                    {
                                        "note_id": norm["note_id"],
                                        "album": UNCATEGORIZED_DIR,
                                        "all_albums": [UNCATEGORIZED_DIR],
                                        "xsec_token": norm["xsec_token"],
                                        "xsec_source": "pc_collect",
                                        "fallback_note": norm,
                                    }
                                )

                if from_likes:
                    raw_likes, _, _, _ = client.list_all_likes(uid, max_pages=max_pages)
                    for rl in raw_likes:
                        norm = _normalize_note(rl, xsec_source="pc_like")
                        enqueue(
                            {
                                "note_id": norm["note_id"],
                                "album": LIKES_DIR,
                                "all_albums": [LIKES_DIR],
                                "xsec_token": norm["xsec_token"],
                                "xsec_source": "pc_like",
                                "fallback_note": norm,
                            }
                        )

            already_done = [
                c
                for c in candidates
                if (not force and is_note_exported(out_path, index, c["note_id"], allow_index_only=index_only))
            ]
            all_pending = [
                c
                for c in candidates
                if (force or not is_note_exported(out_path, index, c["note_id"], allow_index_only=index_only))
            ]
            upgradeable = [
                c for c in all_pending if (not index_only and is_note_index_only(out_path, index, c["note_id"]))
            ]

            effective_limit = (0 if index_only else DEFAULT_SAFE_EXPORT_LIMIT) if limit is None else int(limit)
            daily_used_before = get_daily_feed_count(index)
            stopped_by_daily_budget = False

            pending = list(all_pending)
            if effective_limit > 0:
                pending = pending[:effective_limit]

            if not index_only and daily_budget > 0:
                remaining_today = max(0, daily_budget - daily_used_before)
                if len(pending) > remaining_today:
                    pending = pending[:remaining_today]
                    stopped_by_daily_budget = True
                elif len(all_pending) > 0 and remaining_today == 0:
                    stopped_by_daily_budget = True

            remaining_after_run = max(0, len(all_pending) - len(pending))
            est_breaks = (len(pending) // break_every) if (not index_only and break_every > 0 and len(pending) > break_every) else 0
            est_seconds = (
                len(pending) * (0.4 if index_only else (max(0.0, delay) * 1.25 + 1.5))
                + est_breaks * max(0.0, break_seconds) * 1.2
            )

            if dry_run:
                _emit(
                    {
                        "ok": True,
                        "schema_version": "1",
                        "data": {
                            "dry_run": True,
                            "out_dir": str(out_path),
                            "mode": "index_only" if index_only else "full",
                            "total_candidates": len(candidates),
                            "already_exported": len(already_done),
                            "upgradeable_from_index_only": len(upgradeable),
                            "pending_total": len(all_pending),
                            "to_export": len(pending),
                            "remaining_after_this_run": remaining_after_run,
                            "daily_budget": 0 if index_only else daily_budget,
                            "daily_used_today": daily_used_before,
                            "stopped_by_daily_budget": stopped_by_daily_budget,
                            "estimated_minutes": round(est_seconds / 60.0, 1),
                            "by_album": dict(Counter(c["album"] for c in pending)),
                            "options": {
                                "index_only": index_only,
                                "effective_limit": effective_limit,
                                "delay": delay,
                                "break_every": 0 if index_only else break_every,
                                "break_seconds": 0 if index_only else break_seconds,
                                "download_images": not no_media,
                                "download_video": False if index_only else (not (no_media or no_video)),
                                "download_live_photo": False if index_only else (not (no_media or no_live_photo)),
                                "with_comments": False if index_only else with_comments,
                                "force": force,
                            },
                        },
                    },
                    as_json=as_json,
                    as_yaml=as_yaml,
                )
                return

            exported_records: list[dict[str, Any]] = []
            failed: list[dict[str, Any]] = []
            total_bytes = 0
            micro_breaks_taken = 0

            for idx, item in enumerate(pending):
                if idx > 0 and not index_only:
                    if break_every > 0 and idx % break_every == 0:
                        _sleep_micro_break(break_seconds)
                        micro_breaks_taken += 1
                    else:
                        _sleep_human_paced(delay)
                nid = item["note_id"]
                try:
                    if index_only:
                        rec = export_note_index_only(
                            client,
                            note_id=nid,
                            out_dir=out_path,
                            album_name=item["album"],
                            all_album_names=item["all_albums"],
                            fallback_note=item.get("fallback_note"),
                            download_cover=not no_media,
                        )
                    else:
                        prev_rec = (index.get("notes") or {}).get(nid)
                        rec = export_note(
                            client,
                            note_id=nid,
                            out_dir=out_path,
                            album_name=item["album"],
                            all_album_names=item["all_albums"],
                            xsec_token=item.get("xsec_token", ""),
                            xsec_source=item.get("xsec_source", "pc_board"),
                            fallback_note=item.get("fallback_note"),
                            download_images=not no_media,
                            download_video=not (no_media or no_video),
                            download_live_photo=not (no_media or no_live_photo),
                            with_comments=with_comments,
                            comment_pages=comment_pages,
                            previous_record=prev_rec if isinstance(prev_rec, dict) else None,
                        )
                        increment_daily_feed_count(index, 1)
                    index["notes"][nid] = rec
                    save_export_index(out_path, index)
                    exported_records.append(rec)
                    total_bytes += int(rec.get("bytes") or 0)
                except (NeedVerifyError, IpBlockedError, SessionExpiredError) as exc:
                    if exported_records:
                        rebuild_indexes(out_path, index)
                    _emit_error(
                        _error_code(exc),
                        f"Export paused on {nid} ({len(exported_records)}/{len(pending)} done): {exc}. "
                        "Re-run the same command to resume automatically.",
                        as_json=as_json,
                        as_yaml=as_yaml,
                    )
                except Exception as exc:
                    if not index_only:
                        increment_daily_feed_count(index, 1)
                        save_export_index(out_path, index)
                    failed.append({"note_id": nid, "album": item["album"], "code": _error_code(exc), "error": str(exc)})

            if exported_records or (out_path / "INDEX.md").exists() or index["notes"]:
                rebuild_indexes(out_path, index)

        daily_used_after = get_daily_feed_count(index)
        daily_remaining_after = max(0, daily_budget - daily_used_after) if daily_budget > 0 else None
        _emit(
            {
                "ok": len(failed) == 0,
                "schema_version": "1",
                "data": {
                    "out_dir": str(out_path),
                    "index_md": str(out_path / "INDEX.md"),
                    "mode": "index_only" if index_only else "full",
                    "total_candidates": len(candidates),
                    "skipped_already_exported": len(already_done),
                    "exported_count": len(exported_records),
                    "remaining_pending_after_run": max(0, len(all_pending) - len(exported_records)),
                    "daily_budget": 0 if index_only else daily_budget,
                    "daily_used_today": daily_used_after,
                    "daily_remaining_today": None if index_only else daily_remaining_after,
                    "stopped_by_daily_budget": stopped_by_daily_budget,
                    "micro_breaks_taken": micro_breaks_taken,
                    "images_downloaded": sum(int(r["images_count"]) for r in exported_records),
                    "live_photos_downloaded": sum(int(r["live_photos_count"]) for r in exported_records),
                    "videos_downloaded": sum(1 for r in exported_records if r["has_video"]),
                    "comments_saved": sum(int(r["comments_count"]) for r in exported_records),
                    "total_bytes": total_bytes,
                    "failed_count": len(failed),
                    "failed": failed,
                    "exported": [
                        {
                            k: r[k]
                            for k in (
                                "note_id",
                                "album",
                                "title",
                                "note_md",
                                "index_only",
                                "images_count",
                                "live_photos_count",
                                "has_video",
                                "comments_count",
                                "bytes",
                                "media_errors",
                            )
                        }
                        for r in exported_records
                    ],
                },
            },
            as_json=as_json,
            as_yaml=as_yaml,
        )
    except Exception as exc:
        _emit_error(_error_code(exc), str(exc), as_json=as_json, as_yaml=as_yaml)


if __name__ == "__main__":
    cli()
