"""Message decoder and Markdown / shared-notes exporter for Xiaohongshu Web IM (read-only)."""

from __future__ import annotations

import datetime as dt
import json
import re
import time
from collections import defaultdict
from pathlib import Path
from typing import Any
from urllib.parse import quote

import yaml

from .exporter import sanitize_filename

_XHS_EXPLORE_RE = re.compile(r"https?://(?:www\.)?xiaohongshu\.com/(?:explore|discovery/item)/([0-9a-f]{24})")
_XHS_DISCOVER_RE = re.compile(r"xhsdiscover://item/discovery\.([0-9a-f]{24})")
_XHSLINK_RE = re.compile(r"https?://xhslink\.com/[A-Za-z0-9/_-]+")


def ms_to_date(ms: Any) -> str:
    try:
        val = int(ms)
        if val <= 0:
            return ""
        ts = val / 1000.0 if val > 10_000_000_000 else float(val)
        return dt.datetime.fromtimestamp(ts).strftime("%Y-%m-%d")
    except (TypeError, ValueError, OSError):
        return ""


def ms_to_datetime(ms: Any) -> str:
    try:
        val = int(ms)
        if val <= 0:
            return ""
        ts = val / 1000.0 if val > 10_000_000_000 else float(val)
        return dt.datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError, OSError):
        return ""


def parse_since_to_ms(since_str: str | None) -> int:
    if not since_str:
        return 0
    s = since_str.strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            parsed = dt.datetime.strptime(s, fmt)
            return int(parsed.timestamp() * 1000)
        except ValueError:
            continue
    raise ValueError(f"Invalid --since date format {since_str!r}. Use YYYY-MM-DD or 'YYYY-MM-DD HH:MM'.")


def decode_preview(raw_content: Any) -> str:
    """Decode last_msg_content preview from group/DM list entries."""
    if not raw_content:
        return ""
    fake_msg = {"content": raw_content, "sender_id": "", "created_at": 0, "store_id": 0}
    return decode_message(fake_msg)["text"][:100]


def _try_json(val: Any) -> Any:
    if isinstance(val, (dict, list)):
        return val
    if isinstance(val, str):
        s = val.strip()
        if s and s[0] in "{[":
            try:
                return json.loads(s)
            except Exception:
                return val
    return val


def _clean_short_title(title: str, desc: str = "", max_len: int = 60) -> str:
    """Use explicit title or first non-empty line of desc (capped cleanly for readable cards)."""
    raw = (title or "").strip() or (desc or "").strip()
    if not raw:
        return "(无标题笔记)"
    first_line = next((ln.strip() for ln in raw.splitlines() if ln.strip()), raw)
    if len(first_line) > max_len:
        return first_line[:max_len].rstrip() + "…"
    return first_line


def _extract_note_id_from_link(link: str) -> str:
    if not link:
        return ""
    m = _XHS_DISCOVER_RE.search(link) or _XHS_EXPLORE_RE.search(link)
    return m.group(1) if m else ""


def decode_message(
    raw_msg: dict[str, Any],
    *,
    member_names: dict[str, str] | None = None,
    self_user_id: str = "",
) -> dict[str, Any]:
    """Decode a raw Xiaohongshu IM message record into a normalized structured dict."""
    names = member_names or {}
    mid = str(raw_msg.get("id") or raw_msg.get("uuid") or "")
    store_id = int(raw_msg.get("store_id") or 0)
    created_at = int(raw_msg.get("created_at") or 0)
    sender_id = str(raw_msg.get("sender_id") or "")
    revoked = bool(raw_msg.get("revoked", False))

    outer = _try_json(raw_msg.get("content"))
    outer_dict = outer if isinstance(outer, dict) else {}
    content_type = outer_dict.get("content_type")
    inner_raw = outer_dict.get("content") if isinstance(outer, dict) else raw_msg.get("content")
    inner = _try_json(inner_raw)

    sender_name = (
        str(outer_dict.get("nickname") or "").strip()
        or names.get(sender_id, "")
        or ("我" if self_user_id and sender_id == self_user_id else sender_id)
    )

    kind = "text"
    text = ""
    is_system = False
    image_url = ""
    shared_note: dict[str, Any] | None = None
    extra: dict[str, Any] = {}

    if revoked:
        kind = "revoked"
        text = "[已撤回消息]"
    elif content_type in (4, 10, 14):
        kind = "system"
        is_system = True
        if isinstance(inner, dict):
            text = str(inner.get("content") or "").strip() or "[系统通知]"
        else:
            text = str(inner or "").strip() or "[系统通知]"
    elif content_type == 16 or (isinstance(inner, dict) and inner.get("subType") == "greeting"):
        kind = "sticker"
        if isinstance(inner, dict):
            image_url = str(inner.get("url") or inner.get("image") or "").strip()
            emoji_key = str(inner.get("emojiKey") or "").strip()
            text = f"[表情] {emoji_key}" if emoji_key else "[表情贴纸]"
            extra = {
                "smile_id": inner.get("smileId"),
                "emoji_key": emoji_key,
                "is_gif": bool(inner.get("isGif")),
            }
        else:
            text = "[表情贴纸]"
    elif content_type == 3 and isinstance(inner, dict):
        if inner.get("goodsId") or inner.get("itemTitle"):
            kind = "goods_card"
            gtitle = str(inner.get("itemTitle") or inner.get("title") or "商品卡片").strip()
            glink = str(inner.get("buttonLink") or inner.get("link") or "").strip()
            text = f"[商品卡片] {gtitle}" + (f" ({glink})" if glink else "")
            extra = {"goods_id": str(inner.get("goodsId") or ""), "title": gtitle, "link": glink}
        else:
            kind = "note_card"
            raw_link = str(inner.get("link") or "").strip()
            nid = str(inner.get("id") or "").strip() or _extract_note_id_from_link(raw_link)
            title = _clean_short_title(str(inner.get("title") or ""), str(inner.get("desc") or ""))
            note_user = inner.get("user") if isinstance(inner.get("user"), dict) else {}
            author = str(note_user.get("nickname") or note_user.get("name") or "").strip()
            url = f"https://www.xiaohongshu.com/explore/{nid}" if nid else raw_link
            cover = str(inner.get("cover") or inner.get("image") or "").strip()
            shared_note = {
                "note_id": nid,
                "title": title,
                "author": author,
                "note_type": str(inner.get("noteType") or inner.get("type") or ""),
                "url": url,
                "cover": cover,
            }
            author_part = f" - {author}" if author else ""
            text = f"[分享笔记] {title}{author_part}" + (f" ({url})" if url else "")
    elif content_type == 2 or (isinstance(inner, dict) and any(k in inner for k in ("originUrl", "imageUrl", "url"))):
        kind = "image"
        if isinstance(inner, dict):
            image_url = str(inner.get("originUrl") or inner.get("imageUrl") or inner.get("url") or "").strip()
        text = f"[图片] {image_url}" if image_url else "[图片]"
    elif isinstance(inner, dict):
        kind = f"type_{content_type}"
        text = (
            str(inner.get("content") or inner.get("text") or inner.get("title") or inner.get("desc") or "").strip()
            or json.dumps(inner, ensure_ascii=False)[:200]
        )
    else:
        kind = "text"
        text = str(inner or "").strip()

    return {
        "id": mid,
        "store_id": store_id,
        "created_at": created_at,
        "date": ms_to_date(created_at),
        "time": ms_to_datetime(created_at),
        "sender_id": sender_id,
        "sender": sender_name,
        "is_self": bool(self_user_id and sender_id == self_user_id),
        "content_type": content_type,
        "kind": kind,
        "is_system": is_system,
        "revoked": revoked,
        "text": text,
        "image_url": image_url,
        "shared_note": shared_note,
        "extra": extra,
    }


def extract_shared_notes(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Collect deduplicated Xiaohongshu notes/links shared inside a conversation."""
    seen: set[str] = set()
    notes: list[dict[str, Any]] = []

    for m in messages:
        sn = m.get("shared_note")
        if isinstance(sn, dict) and (sn.get("note_id") or sn.get("url")):
            key = sn.get("note_id") or sn.get("url")
            if key not in seen:
                seen.add(key)
                notes.append(
                    {
                        "note_id": sn.get("note_id", ""),
                        "title": sn.get("title", ""),
                        "author": sn.get("author", ""),
                        "url": sn.get("url", ""),
                        "shared_by": m.get("sender", ""),
                        "shared_at": m.get("time", ""),
                        "source": "note_card",
                    }
                )

        txt = str(m.get("text") or "")
        for match in _XHS_EXPLORE_RE.finditer(txt):
            nid = match.group(1)
            if nid not in seen:
                seen.add(nid)
                notes.append(
                    {
                        "note_id": nid,
                        "title": "(文本内链接)",
                        "author": "",
                        "url": f"https://www.xiaohongshu.com/explore/{nid}",
                        "shared_by": m.get("sender", ""),
                        "shared_at": m.get("time", ""),
                        "source": "text_url",
                    }
                )
        for match in _XHSLINK_RE.finditer(txt):
            link = match.group(0)
            if link not in seen:
                seen.add(link)
                notes.append(
                    {
                        "note_id": "",
                        "title": "(小红书短链)",
                        "author": "",
                        "url": link,
                        "shared_by": m.get("sender", ""),
                        "shared_at": m.get("time", ""),
                        "source": "xhslink",
                    }
                )
    return notes


def render_transcript_markdown(
    *,
    chat_kind: str,
    chat_id: str,
    chat_name: str,
    messages: list[dict[str, Any]],
    image_rel_map: dict[str, str] | None = None,
    exported_at: str = "",
) -> str:
    """Render chronological chat messages grouped by date into clean Markdown."""
    img_map = image_rel_map or {}
    ts = exported_at or time.strftime("%Y-%m-%dT%H:%M:%S%z")
    fm = {
        "chat_kind": chat_kind,
        "chat_id": chat_id,
        "chat_name": chat_name,
        "message_count": len(messages),
        "date_range": (
            f"{messages[0]['date']} ~ {messages[-1]['date']}"
            if messages and messages[0].get("date") and messages[-1].get("date")
            else ""
        ),
        "exported_at": ts,
    }
    fm_yaml = yaml.safe_dump(fm, allow_unicode=True, sort_keys=False).strip()
    lines = ["---", fm_yaml, "---", "", f"# {chat_name}（{'群聊' if chat_kind == 'group' else '私信'}记录）", ""]
    lines.append(f"> 导出时间：{ts} · 共 **{len(messages)}** 条消息 · 仅本地只读归档")
    lines.append("")

    by_date: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for m in messages:
        by_date[m.get("date") or "未知日期"].append(m)

    for date_str in sorted(by_date.keys()):
        lines.extend([f"## {date_str}", ""])
        for m in by_date[date_str]:
            hhmmss = (m.get("time") or "")[-8:] or "--:--:--"
            sender = m.get("sender") or m.get("sender_id") or "未知"
            if m.get("is_system"):
                lines.append(f"- `{hhmmss}` *[系统]* {m.get('text', '')}")
                continue
            body = m.get("text") or ""
            sn = m.get("shared_note")
            if isinstance(sn, dict) and sn.get("url"):
                title = str(sn.get("title") or "(无标题笔记)").replace("[", "［").replace("]", "］")
                author_tag = f"（作者：{sn['author']}）" if sn.get("author") else ""
                body = f"[分享笔记：{title}]({sn['url']}){author_tag}"
            local_img = img_map.get(m.get("id", ""))
            if local_img:
                body = f"![图片]({quote(local_img)})"
            lines.append(f"- `{hhmmss}` **{sender}**：{body}")
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def render_shared_notes_markdown(chat_name: str, shared_notes: list[dict[str, Any]]) -> str:
    lines = [
        f"# {chat_name} — 群内/对话分享的小红书笔记汇总（{len(shared_notes)} 条）",
        "",
        "| 分享时间 | 分享人 | 标题 | 作者 | 链接 |",
        "|---|---|---|---|---|",
    ]
    for n in shared_notes:
        t = str(n.get("title") or "").replace("|", "｜")
        a = str(n.get("author") or "").replace("|", "｜")
        sb = str(n.get("shared_by") or "").replace("|", "｜")
        u = n.get("url") or ""
        link_md = f"[打开笔记]({u})" if u else ""
        lines.append(f"| {n.get('shared_at') or '-'} | {sb} | {t} | {a} | {link_md} |")
    return "\n".join(lines) + "\n"


__all__ = [
    "sanitize_filename",
    "ms_to_date",
    "ms_to_datetime",
    "parse_since_to_ms",
    "decode_preview",
    "decode_message",
    "extract_shared_notes",
    "render_transcript_markdown",
    "render_shared_notes_markdown",
]
