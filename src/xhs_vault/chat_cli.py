"""Read-only `xhs-vault chat` command group for Xiaohongshu group chats (群聊) and DMs (私信)."""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from typing import Any

import click
import yaml

from .chat_decoder import (
    decode_message,
    decode_preview,
    extract_shared_notes,
    ms_to_datetime,
    parse_since_to_ms,
    render_shared_notes_markdown,
    render_transcript_markdown,
    sanitize_filename,
)
from .client import VaultClient
from .cookies import load_saved_cookies, load_watermark, save_chat_watermark
from .exceptions import (
    IpBlockedError,
    NeedVerifyError,
    SessionExpiredError,
    XhsApiError,
)


def _open_chat_client(delay: float = 1.0) -> VaultClient:
    cookies = load_saved_cookies()
    if not cookies or not cookies.get("a1"):
        raise SessionExpiredError(
            "No saved Xiaohongshu cookies found. Run: xhs-vault login --cookie-source chrome "
            "(or: pbpaste | xhs-vault login --from-stdin)"
        )
    return VaultClient(cookies, request_delay=delay)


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


def _emit(payload: dict[str, Any], *, as_json: bool = False, as_yaml: bool = False) -> None:
    if as_yaml and not as_json:
        click.echo(yaml.safe_dump(payload, allow_unicode=True, sort_keys=False).rstrip())
    else:
        click.echo(json.dumps(payload, ensure_ascii=False, indent=2))


def _emit_error(code: str, message: str, *, as_json: bool = False, as_yaml: bool = False) -> None:
    _emit(
        {"ok": False, "schema_version": "1", "error": {"code": code, "message": message}},
        as_json=as_json,
        as_yaml=as_yaml,
    )
    sys.exit(1)


def normalize_group(g: dict[str, Any]) -> dict[str, Any]:
    info = g.get("info") if isinstance(g.get("info"), dict) else {}
    gid = str(g.get("group_id") or info.get("group_id") or "")
    name = str(info.get("group_name") or g.get("group_name") or "").strip()
    remark = str(info.get("group_remark") or g.get("group_remark") or "").strip()
    return {
        "group_id": gid,
        "name": remark or name or gid,
        "raw_name": name,
        "remark": remark,
        "user_num": int(info.get("user_num") or g.get("user_num") or 0),
        "max_store_id": int(g.get("max_store_id") or 0),
        "start_store_id": int(g.get("start_store_id") or 0),
        "last_msg_time": ms_to_datetime(g.get("last_msg_time")),
        "last_msg_time_ms": int(g.get("last_msg_time") or 0),
        "last_msg_preview": decode_preview(g.get("last_msg_content")),
        "mute": bool(g.get("mute") or info.get("mute")),
    }


def normalize_dm(d: dict[str, Any]) -> dict[str, Any]:
    info = d.get("info") if isinstance(d.get("info"), dict) else {}
    cid = str(d.get("chat_user_id") or "")
    nickname = str(info.get("nickname") or d.get("nickname") or info.get("user_name") or d.get("user_name") or "").strip()
    return {
        "chat_user_id": cid,
        "nickname": nickname or cid,
        "is_friend": bool(info.get("is_friend") or d.get("is_friend")),
        "is_official": bool(info.get("is_official") or d.get("is_official")),
        "max_store_id": int(d.get("max_store_id") or 0),
        "start_store_id": int(d.get("start_store_id") or 0),
        "last_msg_time": ms_to_datetime(d.get("last_msg_time")),
        "last_msg_time_ms": int(d.get("last_msg_time") or 0),
        "last_msg_preview": decode_preview(d.get("last_msg_content")),
    }


def resolve_group_ref(ref: str, groups: list[dict[str, Any]]) -> dict[str, Any]:
    q = ref.strip()
    for g in groups:
        if g["group_id"] == q:
            return g
    exact = [g for g in groups if g["name"] == q or g["raw_name"] == q]
    if len(exact) == 1:
        return exact[0]
    if len(exact) > 1:
        opts = ", ".join(f"{g['name']} (id={g['group_id']})" for g in exact)
        raise click.ClickException(f"Ambiguous group name {q!r}. Use exact group_id: {opts}")
    partial = [g for g in groups if q.lower() in g["name"].lower() or q.lower() in g["raw_name"].lower()]
    if len(partial) == 1:
        return partial[0]
    if len(partial) > 1:
        opts = ", ".join(f"{g['name']} (id={g['group_id']})" for g in partial[:8])
        raise click.ClickException(f"Multiple groups match {q!r}. Use exact group_id: {opts}")
    raise click.ClickException(f"Group not found: {q!r}. Run 'xhs-vault chat groups' to list all groups.")


def resolve_dm_ref(ref: str, dms: list[dict[str, Any]]) -> dict[str, Any]:
    q = ref.strip()
    for d in dms:
        if d["chat_user_id"] == q:
            return d
    exact = [d for d in dms if d["nickname"] == q]
    if len(exact) == 1:
        return exact[0]
    partial = [d for d in dms if q.lower() in d["nickname"].lower()]
    if len(partial) == 1:
        return partial[0]
    if len(partial) > 1:
        opts = ", ".join(f"{d['nickname']} (id={d['chat_user_id']})" for d in partial[:8])
        raise click.ClickException(f"Multiple DMs match {q!r}. Use exact chat_user_id: {opts}")
    raise click.ClickException(f"DM not found: {q!r}. Run 'xhs-vault chat dms' to list DM conversations.")


def _fetch_chat_history(
    client: VaultClient,
    *,
    chat_ref: str,
    is_dm: bool,
    limit: int,
    max_pages: int,
    since_ms: int,
    incremental: bool,
    no_update_watermark: bool,
    include_system: bool,
    resolve_members: bool = True,
) -> dict[str, Any]:
    uid = client.get_self_user_id()
    wm = load_watermark(uid)
    wm_chats = wm.get("chat_store_ids") if isinstance(wm.get("chat_store_ids"), dict) else {}

    member_names: dict[str, str] = {}
    if is_dm:
        raw_dms, _ = client.list_dm_chats()
        dms = [normalize_dm(d) for d in raw_dms]
        target = resolve_dm_ref(chat_ref, dms)
        chat_id = target["chat_user_id"]
        chat_name = target["nickname"]
        chat_key = f"dm:{chat_id}"
        member_names[chat_id] = chat_name
        stop_sid = int(wm_chats.get(chat_key) or 0) if incremental else 0
        raw_msgs, hit_wm, max_seen = client.list_dm_messages(
            chat_id,
            max_store_id=target["max_store_id"],
            start_store_id=target["start_store_id"],
            limit=limit,
            max_pages=max_pages,
            stop_store_id=stop_sid,
            since_ms=since_ms,
        )
        chat_kind = "dm"
    else:
        raw_groups, _ = client.list_group_chats()
        groups = [normalize_group(g) for g in raw_groups]
        target = resolve_group_ref(chat_ref, groups)
        chat_id = target["group_id"]
        chat_name = target["name"]
        chat_key = f"group:{chat_id}"
        if resolve_members:
            try:
                raw_members, _ = client.list_group_members(chat_id, max_pages=5, page_size=100)
                for m in raw_members:
                    muid = str(m.get("user_id") or "")
                    mname = str(m.get("nickname") or m.get("account_name") or "").strip()
                    if muid and mname:
                        member_names[muid] = mname
            except Exception:
                pass
        stop_sid = int(wm_chats.get(chat_key) or 0) if incremental else 0
        raw_msgs, hit_wm, max_seen = client.list_group_messages(
            chat_id,
            max_store_id=target["max_store_id"],
            start_store_id=target["start_store_id"],
            limit=limit,
            max_pages=max_pages,
            stop_store_id=stop_sid,
            since_ms=since_ms,
        )
        chat_kind = "group"

    decoded = [decode_message(m, member_names=member_names, self_user_id=uid) for m in raw_msgs]
    decoded.sort(key=lambda m: (m["store_id"], m["created_at"]))

    if not include_system:
        decoded = [m for m in decoded if not m["is_system"]]

    if not no_update_watermark and max_seen > 0:
        save_chat_watermark(uid, chat_key, max_seen)

    return {
        "user_id": uid,
        "chat_kind": chat_kind,
        "chat_id": chat_id,
        "chat_name": chat_name,
        "incremental": bool(incremental and stop_sid > 0),
        "hit_watermark": hit_wm,
        "previous_watermark_store_id": stop_sid,
        "max_store_id": max_seen or target["max_store_id"],
        "messages": decoded,
    }


@click.group("chat")
def chat_group() -> None:
    """Strictly READ-ONLY Xiaohongshu group chat (群聊) & DM (私信) reader/exporter."""


@chat_group.command("groups")
@click.option("--search", "keyword", default="", help="Filter groups by name substring.")
@click.option("--limit", default=0, show_default=True, type=int, help="Max groups to show (0 = all).")
@click.option("--json", "as_json", is_flag=True)
@click.option("--yaml", "as_yaml", is_flag=True)
def cmd_chat_groups(keyword: str, limit: int, as_json: bool, as_yaml: bool) -> None:
    """List Xiaohongshu group chats (群聊)."""
    try:
        with _open_chat_client() as client:
            raw_groups, total = client.list_group_chats()
        groups = [normalize_group(g) for g in raw_groups]
        if keyword:
            kw = keyword.lower()
            groups = [g for g in groups if kw in g["name"].lower() or kw in g["raw_name"].lower()]
        if limit > 0:
            groups = groups[:limit]
        _emit(
            {"ok": True, "schema_version": "1", "data": {"total": total, "count": len(groups), "groups": groups}},
            as_json=as_json,
            as_yaml=as_yaml,
        )
    except Exception as exc:
        _emit_error(_error_code(exc), str(exc), as_json=as_json, as_yaml=as_yaml)


@chat_group.command("group-info")
@click.argument("group_ref")
@click.option("--json", "as_json", is_flag=True)
@click.option("--yaml", "as_yaml", is_flag=True)
def cmd_chat_group_info(group_ref: str, as_json: bool, as_yaml: bool) -> None:
    """Show metadata of a group chat (by group_id or name)."""
    try:
        with _open_chat_client() as client:
            raw_groups, _ = client.list_group_chats()
            target = resolve_group_ref(group_ref, [normalize_group(g) for g in raw_groups])
            info = client.get_group_info(target["group_id"])
        _emit(
            {
                "ok": True,
                "schema_version": "1",
                "data": {
                    "group_id": target["group_id"],
                    "name": info.get("group_name") or target["name"],
                    "remark": info.get("group_remark") or "",
                    "introduction": info.get("group_introduction") or "",
                    "user_num": int(info.get("user_num") or target["user_num"]),
                    "max_store_id": int(info.get("max_store_id") or target["max_store_id"]),
                    "create_time": ms_to_datetime(info.get("create_time")),
                    "last_msg_time": ms_to_datetime(info.get("last_msg_time") or target["last_msg_time_ms"]),
                },
            },
            as_json=as_json,
            as_yaml=as_yaml,
        )
    except Exception as exc:
        _emit_error(_error_code(exc), str(exc), as_json=as_json, as_yaml=as_yaml)


@chat_group.command("members")
@click.argument("group_ref")
@click.option("--max-pages", default=5, show_default=True, type=int)
@click.option("--json", "as_json", is_flag=True)
@click.option("--yaml", "as_yaml", is_flag=True)
def cmd_chat_members(group_ref: str, max_pages: int, as_json: bool, as_yaml: bool) -> None:
    """List members of a group chat."""
    try:
        with _open_chat_client() as client:
            raw_groups, _ = client.list_group_chats()
            target = resolve_group_ref(group_ref, [normalize_group(g) for g in raw_groups])
            raw_members, total = client.list_group_members(target["group_id"], max_pages=max_pages)
        members = [
            {
                "user_id": str(m.get("user_id") or ""),
                "nickname": str(m.get("nickname") or m.get("account_name") or "").strip(),
                "role": m.get("role"),
            }
            for m in raw_members
        ]
        _emit(
            {
                "ok": True,
                "schema_version": "1",
                "data": {
                    "group_id": target["group_id"],
                    "group_name": target["name"],
                    "total": total,
                    "count": len(members),
                    "members": members,
                },
            },
            as_json=as_json,
            as_yaml=as_yaml,
        )
    except Exception as exc:
        _emit_error(_error_code(exc), str(exc), as_json=as_json, as_yaml=as_yaml)


@chat_group.command("dms")
@click.option("--search", "keyword", default="", help="Filter DMs by nickname substring.")
@click.option("--limit", default=0, show_default=True, type=int, help="Max conversations to show (0 = all).")
@click.option("--json", "as_json", is_flag=True)
@click.option("--yaml", "as_yaml", is_flag=True)
def cmd_chat_dms(keyword: str, limit: int, as_json: bool, as_yaml: bool) -> None:
    """List 1-to-1 private message conversations (私信)."""
    try:
        with _open_chat_client() as client:
            raw_dms, total = client.list_dm_chats()
        dms = [normalize_dm(d) for d in raw_dms]
        if keyword:
            kw = keyword.lower()
            dms = [d for d in dms if kw in d["nickname"].lower()]
        if limit > 0:
            dms = dms[:limit]
        _emit(
            {"ok": True, "schema_version": "1", "data": {"total": total, "count": len(dms), "dms": dms}},
            as_json=as_json,
            as_yaml=as_yaml,
        )
    except Exception as exc:
        _emit_error(_error_code(exc), str(exc), as_json=as_json, as_yaml=as_yaml)


@chat_group.command("history")
@click.argument("chat_ref")
@click.option("--dm", "is_dm", is_flag=True, default=False, help="Read a 1-to-1 DM instead of a group chat.")
@click.option("--limit", default=100, show_default=True, type=int, help="Max messages to fetch (0 = up to --max-pages).")
@click.option("--max-pages", default=10, show_default=True, type=int, help="Max history pages (50 msgs/page).")
@click.option("--since", default=None, help="Only include messages on/after YYYY-MM-DD (or 'YYYY-MM-DD HH:MM').")
@click.option("--incremental", is_flag=True, default=False, help="Fetch only new messages since saved watermark.")
@click.option("--no-update-watermark", is_flag=True, default=False, help="Do not update watermark after reading.")
@click.option("--search", "keyword", default="", help="Filter fetched messages containing keyword (case-insensitive).")
@click.option("--include-system", is_flag=True, default=False, help="Include system/join notices.")
@click.option("--notes-only", is_flag=True, default=False, help="Return only shared Xiaohongshu notes/links found in history.")
@click.option("--out", "out_file", default=None, help="Optionally save full JSON result to a local file.")
@click.option("--json", "as_json", is_flag=True)
@click.option("--yaml", "as_yaml", is_flag=True)
def cmd_chat_history(
    chat_ref: str,
    is_dm: bool,
    limit: int,
    max_pages: int,
    since: str | None,
    incremental: bool,
    no_update_watermark: bool,
    keyword: str,
    include_system: bool,
    notes_only: bool,
    out_file: str | None,
    as_json: bool,
    as_yaml: bool,
) -> None:
    """Read message history of a group chat (default) or 1-to-1 DM (--dm)."""
    try:
        since_ms = parse_since_to_ms(since)
        with _open_chat_client(delay=1.0) as client:
            res = _fetch_chat_history(
                client,
                chat_ref=chat_ref,
                is_dm=is_dm,
                limit=limit,
                max_pages=max_pages,
                since_ms=since_ms,
                incremental=incremental,
                no_update_watermark=no_update_watermark,
                include_system=include_system,
            )

        messages = res["messages"]
        shared_notes = extract_shared_notes(messages)
        if keyword:
            kw = keyword.lower()
            messages = [
                m
                for m in messages
                if kw in (m.get("text") or "").lower() or kw in (m.get("sender") or "").lower()
            ]

        data: dict[str, Any] = {
            "chat_kind": res["chat_kind"],
            "chat_id": res["chat_id"],
            "chat_name": res["chat_name"],
            "incremental": res["incremental"],
            "hit_watermark": res["hit_watermark"],
            "max_store_id": res["max_store_id"],
            "message_count": len(messages),
            "shared_notes_count": len(shared_notes),
            "shared_notes": shared_notes,
        }
        if not notes_only:
            data["messages"] = messages

        if out_file:
            p = Path(out_file).expanduser().resolve()
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            p.chmod(0o600)
            data["saved_to"] = str(p)

        _emit({"ok": True, "schema_version": "1", "data": data}, as_json=as_json, as_yaml=as_yaml)
    except Exception as exc:
        _emit_error(_error_code(exc), str(exc), as_json=as_json, as_yaml=as_yaml)


@chat_group.command("export")
@click.argument("chat_ref")
@click.option("--dm", "is_dm", is_flag=True, default=False, help="Export a 1-to-1 DM instead of a group chat.")
@click.option("--out", "out_dir", default="./xhs_chat_archive", show_default=True, help="Output directory.")
@click.option("--limit", default=500, show_default=True, type=int, help="Max messages to export (0 = up to --max-pages).")
@click.option("--max-pages", default=20, show_default=True, type=int, help="Max history pages (50 msgs/page).")
@click.option("--since", default=None, help="Only export messages on/after YYYY-MM-DD.")
@click.option("--incremental", is_flag=True, default=False, help="Export only new messages since last watermark.")
@click.option("--include-system", is_flag=True, default=False, help="Include system/join notices.")
@click.option("--download-images", is_flag=True, default=False, help="Also download image/sticker attachments locally.")
@click.option("--json", "as_json", is_flag=True)
@click.option("--yaml", "as_yaml", is_flag=True)
def cmd_chat_export(
    chat_ref: str,
    is_dm: bool,
    out_dir: str,
    limit: int,
    max_pages: int,
    since: str | None,
    incremental: bool,
    include_system: bool,
    download_images: bool,
    as_json: bool,
    as_yaml: bool,
) -> None:
    """Export a group chat or DM to local Markdown transcript, JSON, and shared_notes.md."""
    try:
        since_ms = parse_since_to_ms(since)
        out_root = Path(out_dir).expanduser().resolve()

        with _open_chat_client(delay=1.0) as client:
            res = _fetch_chat_history(
                client,
                chat_ref=chat_ref,
                is_dm=is_dm,
                limit=limit,
                max_pages=max_pages,
                since_ms=since_ms,
                incremental=incremental,
                no_update_watermark=False,
                include_system=include_system,
            )

            chat_slug = sanitize_filename(res["chat_name"], max_len=40, fallback=res["chat_id"])
            prefix = "dm" if is_dm else "group"
            chat_dir = out_root / f"{prefix}_{chat_slug}_{res['chat_id']}"
            chat_dir.mkdir(parents=True, exist_ok=True)

            image_rel_map: dict[str, str] = {}
            img_bytes = 0
            if download_images:
                img_dir = chat_dir / "images"
                for idx, m in enumerate(res["messages"], 1):
                    if m.get("image_url"):
                        try:
                            saved, nb = client.download_media(
                                [m["image_url"]], img_dir / f"{idx:04d}_{m['store_id']}", fallback_ext=".jpg"
                            )
                            image_rel_map[m["id"]] = f"images/{saved.name}"
                            img_bytes += nb
                        except Exception:
                            pass

        messages = res["messages"]
        shared_notes = extract_shared_notes(messages)
        exported_at = time.strftime("%Y-%m-%dT%H:%M:%S%z")

        md_text = render_transcript_markdown(
            chat_kind=res["chat_kind"],
            chat_id=res["chat_id"],
            chat_name=res["chat_name"],
            messages=messages,
            image_rel_map=image_rel_map,
            exported_at=exported_at,
        )
        transcript_path = chat_dir / "transcript.md"
        transcript_path.write_text(md_text, encoding="utf-8")

        json_path = chat_dir / "messages.json"
        json_path.write_text(
            json.dumps(
                {
                    "chat_kind": res["chat_kind"],
                    "chat_id": res["chat_id"],
                    "chat_name": res["chat_name"],
                    "exported_at": exported_at,
                    "max_store_id": res["max_store_id"],
                    "message_count": len(messages),
                    "shared_notes": shared_notes,
                    "messages": messages,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        json_path.chmod(0o600)

        shared_notes_path = None
        if shared_notes:
            shared_notes_path = chat_dir / "shared_notes.md"
            shared_notes_path.write_text(
                render_shared_notes_markdown(res["chat_name"], shared_notes), encoding="utf-8"
            )

        _emit(
            {
                "ok": True,
                "schema_version": "1",
                "data": {
                    "chat_kind": res["chat_kind"],
                    "chat_id": res["chat_id"],
                    "chat_name": res["chat_name"],
                    "incremental": res["incremental"],
                    "hit_watermark": res["hit_watermark"],
                    "message_count": len(messages),
                    "shared_notes_count": len(shared_notes),
                    "images_downloaded": len(image_rel_map),
                    "image_bytes": img_bytes,
                    "output_dir": str(chat_dir),
                    "transcript_md": str(transcript_path),
                    "messages_json": str(json_path),
                    "shared_notes_md": str(shared_notes_path) if shared_notes_path else None,
                },
            },
            as_json=as_json,
            as_yaml=as_yaml,
        )
    except Exception as exc:
        _emit_error(_error_code(exc), str(exc), as_json=as_json, as_yaml=as_yaml)
