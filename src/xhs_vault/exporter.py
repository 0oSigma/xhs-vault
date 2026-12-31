"""Full offline archive exporter for Xiaohongshu notes, images, Live Photos, videos, and comments."""

from __future__ import annotations

import datetime as dt
import json
import re
import shutil
import time
from collections import defaultdict
from pathlib import Path
from typing import Any
from urllib.parse import quote

import yaml

from .client import BoardClient
from .exceptions import XhsApiError

EXPORT_INDEX_FILENAME = ".export_index.json"
UNCATEGORIZED_DIR = "_未归类"
LIKES_DIR = "_赞过"
SINGLE_NOTES_DIR = "_单篇导出"

# Anti-detection safe export defaults (v0.6.0)
DEFAULT_SAFE_EXPORT_LIMIT = 40
DEFAULT_DAILY_FEED_BUDGET = 80
DEFAULT_EXPORT_DELAY = 3.5
DEFAULT_BREAK_EVERY = 15
DEFAULT_BREAK_SECONDS = 25.0

_UNSAFE_FS_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')
_WS_RE = re.compile(r"\s+")

# Prefer broadly compatible H.264 / EF4 streams first, then HEVC / higher-efficiency codecs
_CODEC_PRIORITY = ("h264", "EF4", "h265", "EF5", "EF6", "EF7", "av1")


def sanitize_filename(text: str, *, max_len: int = 45, fallback: str = "untitled") -> str:
    """Turn arbitrary note/album titles into safe, readable cross-platform path segments."""
    cleaned = _UNSAFE_FS_RE.sub(" ", str(text or ""))
    cleaned = _WS_RE.sub(" ", cleaned).strip(" .")
    if len(cleaned) > max_len:
        cleaned = cleaned[:max_len].rstrip(" .")
    return cleaned or fallback


def _ms_to_date(ms: Any) -> str:
    try:
        val = int(ms)
        if val <= 0:
            return ""
        ts = val / 1000.0 if val > 10_000_000_000 else float(val)
        return dt.datetime.fromtimestamp(ts).strftime("%Y-%m-%d")
    except (TypeError, ValueError, OSError):
        return ""


def _ms_to_iso(ms: Any) -> str:
    try:
        val = int(ms)
        if val <= 0:
            return ""
        ts = val / 1000.0 if val > 10_000_000_000 else float(val)
        return dt.datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError, OSError):
        return ""


def _dedupe_urls(urls: list[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for u in urls:
        s = str(u or "").strip()
        if s and s not in seen:
            seen.add(s)
            out.append(s)
    return out


def _select_stream_urls(stream_dict: dict[str, Any]) -> tuple[list[str], dict[str, Any]]:
    """Extract ordered best-quality stream URLs from both legacy (h264/h265) and 2026 (EF4..EF7) buckets."""
    if not isinstance(stream_dict, dict):
        return [], {}

    ordered_codecs: list[str] = []
    for c in _CODEC_PRIORITY:
        if c in stream_dict:
            ordered_codecs.append(c)
    for c in stream_dict:
        if c not in ordered_codecs:
            ordered_codecs.append(c)

    all_urls: list[str] = []
    best_meta: dict[str, Any] = {}

    for codec in ordered_codecs:
        entries = stream_dict.get(codec)
        if not isinstance(entries, list) or not entries:
            continue
        dict_entries = [e for e in entries if isinstance(e, dict)]
        if not dict_entries:
            continue

        def _score(entry: dict[str, Any]) -> tuple[int, int, int]:
            w = int(entry.get("width") or 0)
            h = int(entry.get("height") or 0)
            size = int(entry.get("size") or 0)
            weight = int(entry.get("weight") or 0)
            return (w * h, size, weight)

        ranked = sorted(dict_entries, key=_score, reverse=True)
        for entry in ranked:
            master = str(entry.get("master_url") or "").strip()
            backups = [str(b).strip() for b in (entry.get("backup_urls") or []) if b]
            if not best_meta and (master or backups):
                best_meta = {
                    "codec": codec,
                    "quality": str(entry.get("quality_type") or ""),
                    "width": int(entry.get("width") or 0),
                    "height": int(entry.get("height") or 0),
                    "size": int(entry.get("size") or 0),
                }
            if master:
                all_urls.append(master)
            all_urls.extend(backups)

    return _dedupe_urls(all_urls), best_meta


def extract_note_media(
    raw_detail: dict[str, Any],
    *,
    fallback_note: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Normalize a /api/sns/web/v1/feed response into metadata, images, Live Photos, and video streams."""
    items = raw_detail.get("items") or []
    item = items[0] if items and isinstance(items[0], dict) else {}
    card = item.get("note_card") or {}
    if not isinstance(card, dict) or not card:
        raise XhsApiError("Note detail unavailable (deleted, private, or inaccessible).")

    fb = fallback_note or {}
    nid = str(card.get("note_id") or item.get("id") or fb.get("note_id") or "")
    user = card.get("user") or {}
    interact = card.get("interact_info") or {}
    tags = [
        str(t.get("name") or "").strip()
        for t in (card.get("tag_list") or [])
        if isinstance(t, dict) and t.get("name")
    ]
    publish_ms = card.get("time") or 0
    update_ms = card.get("last_update_time") or 0

    meta = {
        "note_id": nid,
        "title": str(card.get("title") or fb.get("title") or "").strip(),
        "desc": str(card.get("desc") or "").strip(),
        "type": str(card.get("type") or fb.get("type") or "normal"),
        "tags": tags,
        "author": str(user.get("nickname") or fb.get("author") or "").strip(),
        "author_id": str(user.get("user_id") or fb.get("author_id") or "").strip(),
        "publish_time_ms": publish_ms,
        "publish_date": _ms_to_date(publish_ms),
        "publish_time": _ms_to_iso(publish_ms),
        "last_update_time": _ms_to_iso(update_ms),
        "ip_location": str(card.get("ip_location") or "").strip(),
        "likes": str(interact.get("liked_count") or fb.get("likes") or "0"),
        "collected_count": str(interact.get("collected_count") or "0"),
        "comment_count": str(interact.get("comment_count") or "0"),
        "share_count": str(interact.get("share_count") or "0"),
        "url": f"https://www.xiaohongshu.com/explore/{nid}",
    }

    images: list[dict[str, Any]] = []
    for idx, img in enumerate(card.get("image_list") or [], 1):
        if not isinstance(img, dict):
            continue
        scene_urls: dict[str, str] = {}
        for info in img.get("info_list") or []:
            if isinstance(info, dict) and info.get("url"):
                scene_urls[str(info.get("image_scene") or "")] = str(info["url"])

        img_urls = _dedupe_urls(
            [
                scene_urls.get("WB_DFT", ""),
                str(img.get("url_default") or ""),
                str(img.get("url") or ""),
                scene_urls.get("WB_PRV", ""),
                str(img.get("url_pre") or ""),
            ]
        )
        live_urls: list[str] = []
        if img.get("live_photo") and isinstance(img.get("stream"), dict):
            live_urls, _ = _select_stream_urls(img["stream"])

        if img_urls or live_urls:
            images.append(
                {
                    "index": idx,
                    "urls": img_urls,
                    "width": int(img.get("width") or 0),
                    "height": int(img.get("height") or 0),
                    "live_photo": bool(img.get("live_photo") and live_urls),
                    "live_urls": live_urls,
                }
            )

    video: dict[str, Any] | None = None
    raw_vid = card.get("video")
    if isinstance(raw_vid, dict) and raw_vid:
        vid_urls: list[str] = []
        vid_meta: dict[str, Any] = {}
        for media_key in ("media", "media_v2"):
            media = raw_vid.get(media_key)
            if isinstance(media, dict) and isinstance(media.get("stream"), dict):
                urls, vmeta = _select_stream_urls(media["stream"])
                vid_urls.extend(urls)
                if not vid_meta and vmeta:
                    vid_meta = vmeta

        consumer = raw_vid.get("consumer")
        if isinstance(consumer, dict) and consumer.get("origin_video_key"):
            origin_key = str(consumer["origin_video_key"]).lstrip("/")
            vid_urls.append(f"https://sns-video-bd.xhscdn.com/{origin_key}")

        vid_urls = _dedupe_urls(vid_urls)
        if vid_urls:
            capa = raw_vid.get("capa") or {}
            video = {
                "urls": vid_urls,
                "duration": int(capa.get("duration") or 0),
                **vid_meta,
            }

    return {"meta": meta, "images": images, "video": video}


def normalize_comments(
    raw_comments: list[dict[str, Any]],
    *,
    note_author_id: str = "",
) -> list[dict[str, Any]]:
    """Normalize Xiaohongshu comments and inline sub-comments."""
    out: list[dict[str, Any]] = []
    for c in raw_comments:
        if not isinstance(c, dict):
            continue
        u = c.get("user_info") or {}
        uid = str(u.get("user_id") or "")
        replies: list[dict[str, Any]] = []
        for sub in c.get("sub_comments") or []:
            if not isinstance(sub, dict):
                continue
            su = sub.get("user_info") or {}
            suid = str(su.get("user_id") or "")
            replies.append(
                {
                    "id": str(sub.get("id") or ""),
                    "author": str(su.get("nickname") or "").strip(),
                    "author_id": suid,
                    "is_author": bool(note_author_id and suid == note_author_id),
                    "content": str(sub.get("content") or "").strip(),
                    "likes": str(sub.get("like_count") or "0"),
                    "time": _ms_to_iso(sub.get("create_time")),
                    "ip_location": str(sub.get("ip_location") or "").strip(),
                }
            )
        out.append(
            {
                "id": str(c.get("id") or ""),
                "author": str(u.get("nickname") or "").strip(),
                "author_id": uid,
                "is_author": bool(note_author_id and uid == note_author_id),
                "content": str(c.get("content") or "").strip(),
                "likes": str(c.get("like_count") or "0"),
                "time": _ms_to_iso(c.get("create_time")),
                "ip_location": str(c.get("ip_location") or "").strip(),
                "replies": replies,
            }
        )
    return out


def render_note_markdown(
    meta: dict[str, Any],
    *,
    album_names: list[str],
    image_files: list[str],
    live_files: list[tuple[int, str]],
    video_file: str | None,
    comments: list[dict[str, Any]] | None = None,
    exported_at: str = "",
    index_only: bool = False,
) -> str:
    """Render an Obsidian/Markdown-friendly note.md with YAML frontmatter and local relative media links."""
    title = meta.get("title") or "(无标题)"
    frontmatter: dict[str, Any] = {
        "note_id": meta.get("note_id", ""),
        "title": title,
        "author": meta.get("author", ""),
        "author_id": meta.get("author_id", ""),
        "type": meta.get("type", "normal"),
        "published": meta.get("publish_time") or meta.get("publish_date") or "",
        "albums": album_names,
        "tags": meta.get("tags") or [],
        "likes": meta.get("likes", "0"),
        "collected": meta.get("collected_count", "0"),
        "comments": meta.get("comment_count", "0"),
        "source_url": meta.get("url", ""),
        "index_only": index_only,
        "exported_at": exported_at or time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }
    fm_yaml = yaml.safe_dump(frontmatter, allow_unicode=True, sort_keys=False).strip()

    lines: list[str] = ["---", fm_yaml, "---", "", f"# {title}", ""]

    info_parts = [f"作者：**{meta.get('author') or '未知'}**"]
    if meta.get("publish_date"):
        info_parts.append(f"发布：{meta['publish_date']}")
    if album_names:
        info_parts.append("专辑：" + " / ".join(f"`{a}`" for a in album_names))
    info_parts.append(f"点赞：{meta.get('likes', '0')} · 收藏：{meta.get('collected_count', '0')}")
    if meta.get("url"):
        info_parts.append(f"[原帖链接]({meta['url']})")
    lines.append("> " + " | ".join(info_parts))
    lines.append("")

    if index_only:
        nid = meta.get("note_id", "")
        lines.append(
            f"> *当前为 `--index-only` 零详情请求归档（仅含元数据与封面）。如需补抓完整正文、全部原图与视频，运行 `xhs-vault export --note {nid}` 或对所在专辑跑完整导出即可自动升级。*"
        )
        lines.append("")

    if meta.get("desc"):
        lines.append(meta["desc"])
        lines.append("")

    if meta.get("tags"):
        lines.append(" ".join(f"`#{t}`" for t in meta["tags"]))
        lines.append("")

    if video_file:
        lines.extend(
            [
                "## 视频",
                "",
                f"[观看本地视频 ({video_file})]({quote(video_file)})",
                "",
                f'<video src="{quote(video_file)}" controls width="480"></video>',
                "",
            ]
        )

    if image_files or live_files:
        lines.extend(["## 图片", ""])
        live_map = dict(live_files)
        for idx, rel in enumerate(image_files, 1):
            lines.append(f"![图 {idx}]({quote(rel)})")
            if idx in live_map:
                lines.append(f"- 实况视频：[图 {idx} Live Photo]({quote(live_map[idx])})")
        # Include any orphaned live clips if static image failed
        for idx, rel in live_files:
            if idx > len(image_files):
                lines.append(f"- 实况视频：[图 {idx} Live Photo]({quote(rel)})")
        lines.append("")

    if comments:
        lines.extend([f"## 精选评论（{len(comments)} 条）", ""])
        for c in comments:
            badge = " `[作者]`" if c.get("is_author") else ""
            meta_str = f"赞 {c.get('likes', '0')}"
            if c.get("time"):
                meta_str += f" · {c['time']}"
            lines.append(f"- **{c.get('author') or '匿名'}**{badge}（{meta_str}）：{c.get('content', '')}")
            for r in c.get("replies") or []:
                rbadge = " `[作者]`" if r.get("is_author") else ""
                lines.append(f"  - **{r.get('author') or '匿名'}**{rbadge}：{r.get('content', '')}")
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def today_key() -> str:
    return time.strftime("%Y-%m-%d")


def load_export_index(out_dir: Path) -> dict[str, Any]:
    path = out_dir / EXPORT_INDEX_FILENAME
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("notes"), dict):
                data.setdefault("daily_feed_requests", {})
                return data
        except Exception:
            pass
    return {"schema_version": "1", "updated_at": "", "daily_feed_requests": {}, "notes": {}}


def save_export_index(out_dir: Path, index: dict[str, Any]) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    index.setdefault("daily_feed_requests", {})
    index["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    path = out_dir / EXPORT_INDEX_FILENAME
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(index, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def get_daily_feed_count(index: dict[str, Any], date_key: str | None = None) -> int:
    key = date_key or today_key()
    daily = index.get("daily_feed_requests")
    if not isinstance(daily, dict):
        return 0
    return int(daily.get(key) or 0)


def increment_daily_feed_count(index: dict[str, Any], delta: int = 1, date_key: str | None = None) -> int:
    key = date_key or today_key()
    daily = index.setdefault("daily_feed_requests", {})
    new_val = int(daily.get(key) or 0) + int(delta)
    daily[key] = new_val
    return new_val


def is_note_exported(
    out_dir: Path,
    index: dict[str, Any],
    note_id: str,
    *,
    allow_index_only: bool = False,
) -> bool:
    rec = (index.get("notes") or {}).get(note_id)
    if not isinstance(rec, dict) or not rec.get("note_md"):
        return False
    if rec.get("index_only") and not allow_index_only:
        return False
    return (out_dir / rec["note_md"]).is_file()


def is_note_index_only(out_dir: Path, index: dict[str, Any], note_id: str) -> bool:
    rec = (index.get("notes") or {}).get(note_id)
    if not isinstance(rec, dict) or not rec.get("note_md") or not rec.get("index_only"):
        return False
    return (out_dir / rec["note_md"]).is_file()


def export_note_index_only(
    client: BoardClient,
    *,
    note_id: str,
    out_dir: Path,
    album_name: str,
    all_album_names: list[str] | None = None,
    fallback_note: dict[str, Any] | None = None,
    download_cover: bool = True,
) -> dict[str, Any]:
    """Zero-/feed-API export: writes note.md, metadata.json, and optional CDN cover image only."""
    fb = fallback_note or {}
    publish_ms = fb.get("publish_time_ms") or fb.get("time") or 0
    publish_date = _ms_to_date(publish_ms)
    meta = {
        "note_id": note_id,
        "title": str(fb.get("title") or "").strip(),
        "desc": "",
        "type": str(fb.get("type") or "normal"),
        "tags": [],
        "author": str(fb.get("author") or "").strip(),
        "author_id": str(fb.get("author_id") or "").strip(),
        "publish_time_ms": publish_ms,
        "publish_date": publish_date,
        "publish_time": _ms_to_iso(publish_ms),
        "last_update_time": "",
        "ip_location": "",
        "likes": str(fb.get("likes") or "0"),
        "collected_count": "0",
        "comment_count": "0",
        "share_count": "0",
        "url": f"https://www.xiaohongshu.com/explore/{note_id}",
    }

    album_dir_name = sanitize_filename(album_name, max_len=40, fallback=UNCATEGORIZED_DIR)
    title_slug = sanitize_filename(meta["title"], max_len=45, fallback="untitled")
    date_prefix = publish_date or "undated"
    note_dir = out_dir / album_dir_name / f"{date_prefix}_{title_slug}_{note_id}"
    note_dir.mkdir(parents=True, exist_ok=True)

    image_files: list[str] = []
    media_errors: list[str] = []
    total_bytes = 0
    cover_url = str(fb.get("cover_url") or "").strip()
    if download_cover and cover_url:
        try:
            saved, nbytes = client.download_media(
                [cover_url], note_dir / "images" / "01_cover", fallback_ext=".webp"
            )
            image_files.append(f"images/{saved.name}")
            total_bytes += nbytes
        except Exception as exc:
            media_errors.append(f"cover: {exc}")

    exported_at = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    album_list = all_album_names or [album_name]
    md_text = render_note_markdown(
        meta,
        album_names=album_list,
        image_files=image_files,
        live_files=[],
        video_file=None,
        comments=None,
        exported_at=exported_at,
        index_only=True,
    )
    md_path = note_dir / "note.md"
    md_path.write_text(md_text, encoding="utf-8")

    meta_payload = {
        "meta": meta,
        "albums": album_list,
        "index_only": True,
        "exported_at": exported_at,
        "local_files": {"note_md": "note.md", "images": image_files, "live_photos": [], "video": None},
        "media_errors": media_errors,
    }
    (note_dir / "metadata.json").write_text(
        json.dumps(meta_payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    return {
        "note_id": note_id,
        "title": meta["title"] or "(无标题)",
        "author": meta["author"],
        "type": meta["type"],
        "publish_date": publish_date,
        "album": album_name,
        "album_dir": album_dir_name,
        "dir": note_dir.relative_to(out_dir).as_posix(),
        "note_md": md_path.relative_to(out_dir).as_posix(),
        "images_count": len(image_files),
        "live_photos_count": 0,
        "has_video": False,
        "comments_count": 0,
        "bytes": total_bytes,
        "media_errors": media_errors,
        "index_only": True,
        "exported_at": exported_at,
    }


def export_note(
    client: BoardClient,
    *,
    note_id: str,
    out_dir: Path,
    album_name: str,
    all_album_names: list[str] | None = None,
    xsec_token: str = "",
    xsec_source: str = "pc_board",
    fallback_note: dict[str, Any] | None = None,
    download_images: bool = True,
    download_video: bool = True,
    download_live_photo: bool = True,
    with_comments: bool = False,
    comment_pages: int = 2,
    previous_record: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Fetch full note detail + download media + write note.md & metadata.json."""
    raw_detail = client.get_note_detail(note_id, xsec_token=xsec_token, xsec_source=xsec_source)
    extracted = extract_note_media(raw_detail, fallback_note=fallback_note)
    meta = extracted["meta"]
    images_spec: list[dict[str, Any]] = extracted["images"]
    video_spec: dict[str, Any] | None = extracted["video"]

    comments: list[dict[str, Any]] = []
    if with_comments:
        raw_comments = client.list_note_comments(note_id, xsec_token=xsec_token, max_pages=comment_pages)
        comments = normalize_comments(raw_comments, note_author_id=meta.get("author_id", ""))

    album_dir_name = sanitize_filename(album_name, max_len=40, fallback=UNCATEGORIZED_DIR)
    title_slug = sanitize_filename(meta.get("title") or "", max_len=45, fallback="untitled")
    date_prefix = meta.get("publish_date") or "undated"
    note_dir_name = f"{date_prefix}_{title_slug}_{note_id}"
    note_dir = out_dir / album_dir_name / note_dir_name
    note_dir.mkdir(parents=True, exist_ok=True)

    total_bytes = 0
    image_files: list[str] = []
    live_files: list[tuple[int, str]] = []
    video_file: str | None = None
    media_errors: list[str] = []

    if download_images and images_spec:
        img_dir = note_dir / "images"
        for img in images_spec:
            idx = int(img["index"])
            if img.get("urls"):
                try:
                    saved, nbytes = client.download_media(
                        img["urls"], img_dir / f"{idx:02d}", fallback_ext=".jpg"
                    )
                    image_files.append(f"images/{saved.name}")
                    total_bytes += nbytes
                except Exception as exc:
                    media_errors.append(f"image_{idx:02d}: {exc}")

            if download_live_photo and img.get("live_urls"):
                try:
                    saved_live, lbytes = client.download_media(
                        img["live_urls"], img_dir / f"{idx:02d}_live", fallback_ext=".mp4"
                    )
                    live_files.append((idx, f"images/{saved_live.name}"))
                    total_bytes += lbytes
                except Exception as exc:
                    media_errors.append(f"live_{idx:02d}: {exc}")

    if download_video and video_spec and video_spec.get("urls"):
        try:
            saved_vid, vbytes = client.download_media(
                video_spec["urls"], note_dir / "video", fallback_ext=".mp4"
            )
            video_file = saved_vid.name
            total_bytes += vbytes
        except Exception as exc:
            media_errors.append(f"video: {exc}")

    exported_at = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    album_list = all_album_names or [album_name]

    md_text = render_note_markdown(
        meta,
        album_names=album_list,
        image_files=image_files,
        live_files=live_files,
        video_file=video_file,
        comments=comments if with_comments else None,
        exported_at=exported_at,
    )
    md_path = note_dir / "note.md"
    md_path.write_text(md_text, encoding="utf-8")

    meta_payload = {
        "meta": meta,
        "albums": album_list,
        "exported_at": exported_at,
        "local_files": {
            "note_md": "note.md",
            "images": image_files,
            "live_photos": [rel for _, rel in live_files],
            "video": video_file,
        },
        "video_info": {k: v for k, v in (video_spec or {}).items() if k != "urls"} if video_spec else None,
        "comments_count": len(comments),
        "comments": comments if with_comments else [],
        "media_errors": media_errors,
    }
    meta_path = note_dir / "metadata.json"
    meta_path.write_text(json.dumps(meta_payload, ensure_ascii=False, indent=2), encoding="utf-8")

    rel_dir = note_dir.relative_to(out_dir).as_posix()
    rel_md = md_path.relative_to(out_dir).as_posix()

    # If upgrading from an older --index-only stub under a different folder name (e.g. undated_*), clean it up
    if isinstance(previous_record, dict) and previous_record.get("index_only") and previous_record.get("dir"):
        old_rel = str(previous_record["dir"])
        if old_rel != rel_dir:
            old_dir = (out_dir / old_rel).resolve()
            if old_dir.is_dir() and out_dir.resolve() in old_dir.parents:
                shutil.rmtree(old_dir, ignore_errors=True)

    return {
        "note_id": note_id,
        "title": meta.get("title") or "(无标题)",
        "author": meta.get("author") or "",
        "type": meta.get("type") or "normal",
        "publish_date": meta.get("publish_date") or "",
        "album": album_name,
        "album_dir": album_dir_name,
        "dir": rel_dir,
        "note_md": rel_md,
        "images_count": len(image_files),
        "live_photos_count": len(live_files),
        "has_video": bool(video_file),
        "comments_count": len(comments),
        "bytes": total_bytes,
        "media_errors": media_errors,
        "index_only": False,
        "exported_at": exported_at,
    }


def _human_bytes(num: int) -> str:
    val = float(max(0, num))
    for unit in ("B", "KB", "MB", "GB"):
        if val < 1024 or unit == "GB":
            return f"{val:.1f} {unit}" if unit != "B" else f"{int(val)} B"
        val /= 1024.0
    return f"{int(num)} B"


def rebuild_indexes(out_dir: Path, index: dict[str, Any]) -> None:
    """Write root INDEX.md and per-album INDEX.md files for easy offline browsing."""
    notes_map: dict[str, dict[str, Any]] = index.get("notes") or {}
    by_album: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for rec in notes_map.values():
        if isinstance(rec, dict) and rec.get("album_dir"):
            by_album[rec["album_dir"]].append(rec)

    index_only_total = sum(1 for r in notes_map.values() if isinstance(r, dict) and r.get("index_only"))
    full_total = len(notes_map) - index_only_total
    stats_note = (
        f"完整归档 **{full_total}** 篇 · 仅索引 **{index_only_total}** 篇"
        if index_only_total
        else f"共归档 **{len(notes_map)}** 篇笔记"
    )
    root_lines = [
        "# 小红书离线归档索引",
        "",
        f"> 更新时间：{index.get('updated_at') or time.strftime('%Y-%m-%dT%H:%M:%S%z')} · {stats_note}",
        "",
        "| 专辑目录 | 笔记数 | 图片 | 实况 | 视频 | 媒体体积 |",
        "|---|---:|---:|---:|---:|---:|",
    ]

    for album_dir in sorted(by_album.keys()):
        recs = sorted(
            by_album[album_dir],
            key=lambda r: (r.get("publish_date") or "", r.get("note_id") or ""),
            reverse=True,
        )
        display_name = recs[0].get("album") or album_dir
        img_total = sum(int(r.get("images_count") or 0) for r in recs)
        live_total = sum(int(r.get("live_photos_count") or 0) for r in recs)
        vid_total = sum(1 for r in recs if r.get("has_video"))
        bytes_total = sum(int(r.get("bytes") or 0) for r in recs)

        album_index_rel = f"{album_dir}/INDEX.md"
        root_lines.append(
            f"| [{display_name}]({quote(album_index_rel)}) | {len(recs)} | {img_total} | {live_total} | {vid_total} | {_human_bytes(bytes_total)} |"
        )

        # Write per-album INDEX.md
        album_lines = [
            f"# {display_name}（{len(recs)} 篇）",
            "",
            "[← 返回总目录](../INDEX.md)",
            "",
            "| 发布日期 | 标题 | 作者 | 媒体 | 体积 |",
            "|---|---|---|---|---:|",
        ]
        for r in recs:
            title = str(r.get("title") or "(无标题)").replace("|", "｜")
            author = str(r.get("author") or "").replace("|", "｜")
            rel_from_album = Path(r["note_md"]).relative_to(album_dir).as_posix()
            media_bits: list[str] = []
            if r.get("index_only"):
                media_bits.append("封面索引" if r.get("images_count") else "仅索引")
            else:
                if r.get("images_count"):
                    media_bits.append(f"{r['images_count']}图")
                if r.get("live_photos_count"):
                    media_bits.append(f"{r['live_photos_count']}实况")
                if r.get("has_video"):
                    media_bits.append("视频")
                if r.get("comments_count"):
                    media_bits.append(f"{r['comments_count']}评")
            album_lines.append(
                f"| {r.get('publish_date') or '-'} | [{title}]({quote(rel_from_album)}) | {author} | {' / '.join(media_bits) or '纯文'} | {_human_bytes(int(r.get('bytes') or 0))} |"
            )
        album_path = out_dir / album_dir
        album_path.mkdir(parents=True, exist_ok=True)
        (album_path / "INDEX.md").write_text("\n".join(album_lines) + "\n", encoding="utf-8")

    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "INDEX.md").write_text("\n".join(root_lines) + "\n", encoding="utf-8")
