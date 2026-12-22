"""Standalone signed HTTP client for Xiaohongshu Web board, favorite, and like APIs."""

from __future__ import annotations

import json
import logging
import random
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
from xhshow import CryptoConfig, SessionManager, Xhshow

from .cookies import cookies_to_string
from .exceptions import (
    IpBlockedError,
    NeedVerifyError,
    SessionExpiredError,
    SignatureError,
    XhsApiError,
)

logger = logging.getLogger(__name__)

EDITH_HOST = "https://edith.xiaohongshu.com"
HOME_URL = "https://www.xiaohongshu.com"

CHROME_VERSION = "145"
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    f"Chrome/{CHROME_VERSION}.0.0.0 Safari/537.36"
)
SDK_VERSION = "4.2.6"
APP_ID = "xhs-pc-web"
PLATFORM = "macOS"
MAX_BOARD_NAME_LEN = 12

_crypto_config = CryptoConfig().with_overrides(
    PUBLIC_USERAGENT=USER_AGENT,
    SIGNATURE_DATA_TEMPLATE={
        "x0": SDK_VERSION,
        "x1": APP_ID,
        "x2": PLATFORM,
        "x3": "",
        "x4": "",
    },
    SIGNATURE_XSCOMMON_TEMPLATE={
        "s0": 5,
        "s1": "",
        "x0": "1",
        "x1": SDK_VERSION,
        "x2": PLATFORM,
        "x3": APP_ID,
        "x4": "4.86.0",
        "x5": "",
        "x6": "",
        "x7": "",
        "x8": "",
        "x9": -596800761,
        "x10": 0,
        "x11": "normal",
    },
)
_xhshow = Xhshow(_crypto_config)
_session = SessionManager(_crypto_config)


def sign_request(
    method: str,
    uri: str,
    cookies: dict[str, str],
    *,
    params: dict[str, Any] | None = None,
    payload: dict[str, Any] | None = None,
) -> dict[str, str]:
    """Generate Xiaohongshu signing headers (x-s, x-s-common, x-t, trace IDs)."""
    if method.upper() in ("GET", "DELETE"):
        return _xhshow.sign_headers_get(uri, cookies, params=params, session=_session)
    return _xhshow.sign_headers_post(uri, cookies, payload=payload, session=_session)


def build_uri(uri: str, params: dict[str, Any] | None = None) -> str:
    """Build URI with query string matching xhshow's signing normalization."""
    if not params:
        return uri
    return _xhshow.build_url(uri, params)


class BoardClient:
    """Standalone signed Xiaohongshu Web API client for albums, favorites, and likes."""

    def __init__(
        self,
        cookies: dict[str, str],
        *,
        timeout: float = 30.0,
        request_delay: float = 1.0,
        max_retries: int = 3,
    ) -> None:
        self.cookies = dict(cookies)
        self._http = httpx.Client(timeout=timeout, follow_redirects=True)
        self._request_delay = request_delay
        self._base_request_delay = request_delay
        self._max_retries = max_retries
        self._last_request_time = 0.0
        self._verify_count = 0

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> BoardClient:
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()

    def _rate_limit_delay(self) -> None:
        if self._request_delay <= 0:
            return
        elapsed = time.time() - self._last_request_time
        if elapsed < self._request_delay:
            jitter = max(0.0, random.gauss(0.3, 0.15))
            if random.random() < 0.05:
                jitter += random.uniform(1.5, 4.0)
            time.sleep(self._request_delay - elapsed + jitter)

    def _base_headers(self) -> dict[str, str]:
        return {
            "user-agent": USER_AGENT,
            "content-type": "application/json;charset=UTF-8",
            "cookie": cookies_to_string(self.cookies),
            "origin": HOME_URL,
            "referer": f"{HOME_URL}/",
            "sec-ch-ua": (
                f'"Not:A-Brand";v="99", "Google Chrome";v="{CHROME_VERSION}", '
                f'"Chromium";v="{CHROME_VERSION}"'
            ),
            "sec-ch-ua-mobile": "?0",
            "sec-ch-ua-platform": '"macOS"',
            "sec-fetch-dest": "empty",
            "sec-fetch-mode": "cors",
            "sec-fetch-site": "same-site",
            "accept": "application/json, text/plain, */*",
            "accept-language": "zh-CN,zh;q=0.9,en;q=0.8",
            "dnt": "1",
            "priority": "u=1, i",
        }

    def _request_with_retry(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        self._rate_limit_delay()
        last_exc: Exception | None = None
        resp: httpx.Response | None = None

        for attempt in range(self._max_retries):
            try:
                resp = self._http.request(method, url, **kwargs)
                for name, value in resp.cookies.items():
                    if value:
                        self.cookies[name] = value
                self._last_request_time = time.time()
                if resp.status_code in (429, 500, 502, 503, 504):
                    time.sleep((2**attempt) + random.uniform(0, 1))
                    continue
                return resp
            except (httpx.TimeoutException, httpx.NetworkError) as exc:
                last_exc = exc
                time.sleep((2**attempt) + random.uniform(0, 1))

        if last_exc:
            raise XhsApiError(f"Request failed after {self._max_retries} retries: {last_exc}") from last_exc
        status = resp.status_code if resp is not None else "unknown"
        raise XhsApiError(f"Request failed after {self._max_retries} retries: HTTP {status}")

    def _handle_response(self, resp: httpx.Response) -> Any:
        if resp.status_code in (461, 471):
            self._verify_count += 1
            cooldown = min(30, 5 * (2 ** (self._verify_count - 1)))
            self._request_delay = max(self._request_delay, self._base_request_delay * 2)
            time.sleep(cooldown)
            raise NeedVerifyError(
                verify_type=resp.headers.get("verifytype", "unknown"),
                verify_uuid=resp.headers.get("verifyuuid", "unknown"),
            )

        self._verify_count = 0
        text = resp.text
        if not text:
            return None

        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise XhsApiError(f"Non-JSON response (HTTP {resp.status_code}): {text[:200]}") from exc

        if data.get("success"):
            return data.get("data", data.get("success"))

        code = data.get("code")
        if code == 300012:
            raise IpBlockedError()
        if code == 300015:
            raise SignatureError()
        if code == -100:
            raise SessionExpiredError()

        raise XhsApiError(f"API error: {json.dumps(data, ensure_ascii=False)[:300]}", code=code, response=data)

    def _api_get(self, uri: str, params: dict[str, Any] | None = None) -> Any:
        headers = {**self._base_headers(), **sign_request("GET", uri, self.cookies, params=params)}
        url = f"{EDITH_HOST}{build_uri(uri, params)}"
        return self._handle_response(self._request_with_retry("GET", url, headers=headers))

    def _api_delete(self, uri: str, params: dict[str, Any] | None = None) -> Any:
        headers = {**self._base_headers(), **sign_request("DELETE", uri, self.cookies, params=params)}
        url = f"{EDITH_HOST}{build_uri(uri, params)}"
        return self._handle_response(self._request_with_retry("DELETE", url, headers=headers))

    def _api_json_write(self, method: str, uri: str, payload: dict[str, Any]) -> Any:
        headers = {**self._base_headers(), **sign_request(method, uri, self.cookies, payload=payload)}
        body = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
        return self._handle_response(
            self._request_with_retry(method, f"{EDITH_HOST}{uri}", headers=headers, content=body)
        )

    # ─── Account ──────────────────────────────────────────────────────────

    def get_self_info(self) -> dict[str, Any]:
        res = self._api_get("/api/sns/web/v2/user/me")
        return res if isinstance(res, dict) else {}

    def get_self_user_id(self) -> str:
        info = self.get_self_info()
        uid = str(info.get("user_id") or info.get("userid") or "").strip()
        if not uid or info.get("guest"):
            raise SessionExpiredError("Not logged in (guest session). Run: xhs-boards login --cookie-source chrome")
        return uid

    # ─── Boards (Albums) ──────────────────────────────────────────────────

    def list_user_boards(self, user_id: str, max_pages: int = 20) -> list[dict[str, Any]]:
        boards: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        page = 1
        while page <= max_pages:
            res = self._api_get("/api/sns/web/v1/board/user", {"user_id": user_id, "num": 30, "page": page})
            batch = (res.get("boards") or []) if isinstance(res, dict) else []
            added = 0
            for b in batch:
                bid = str(b.get("id") or "")
                if bid and bid not in seen_ids:
                    seen_ids.add(bid)
                    boards.append(b)
                    added += 1
            if not isinstance(res, dict) or not res.get("has_more") or added == 0:
                break
            page += 1
        return boards

    def get_board_info(self, board_id: str) -> dict[str, Any]:
        res = self._api_get(f"/api/sns/web/v1/board/{board_id}")
        return res if isinstance(res, dict) else {"raw": res}

    def list_board_notes(
        self,
        board_id: str,
        *,
        fetch_all: bool = True,
        max_pages: int = 100,
        page_size: int = 30,
    ) -> tuple[list[dict[str, Any]], bool, str]:
        notes: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        cursor = ""
        has_more = False
        pages = 0
        while pages < max_pages:
            res = self._api_get(
                "/api/sns/web/v1/board/note",
                {"board_id": board_id, "cursor": cursor, "num": page_size},
            )
            pages += 1
            batch = (res.get("notes") or []) if isinstance(res, dict) else []
            added = 0
            for n in batch:
                nid = str(n.get("note_id") or n.get("id") or "")
                if nid and nid not in seen_ids:
                    seen_ids.add(nid)
                    notes.append(n)
                    added += 1
            has_more = bool(res.get("has_more")) if isinstance(res, dict) else False
            next_cursor = str(res.get("cursor") or "") if isinstance(res, dict) else ""
            if not fetch_all or not has_more or not next_cursor or next_cursor == cursor or added == 0:
                cursor = next_cursor
                break
            cursor = next_cursor
        return notes, has_more, cursor

    def create_board(self, name: str, desc: str = "", privacy: int = 1) -> dict[str, Any]:
        name = name.strip()
        if not name:
            raise ValueError("Album name cannot be empty.")
        if len(name) > MAX_BOARD_NAME_LEN:
            raise ValueError(
                f"Album name {name!r} has {len(name)} chars; Xiaohongshu limit is {MAX_BOARD_NAME_LEN}."
            )
        res = self._api_json_write("POST", "/api/sns/web/v1/board", {
            "name": name,
            "desc": desc,
            "privacy": 1 if privacy else 0,
        })
        return res if isinstance(res, dict) else {"raw": res}

    def update_board(
        self,
        board_id: str,
        *,
        name: str | None = None,
        desc: str | None = None,
        privacy: int | None = None,
    ) -> dict[str, Any]:
        current = self.get_board_info(board_id)
        final_name = (name if name is not None else str(current.get("name") or "")).strip()
        if not final_name or len(final_name) > MAX_BOARD_NAME_LEN:
            raise ValueError(
                f"Invalid album name {final_name!r} (must be 1..{MAX_BOARD_NAME_LEN} chars)."
            )
        final_desc = desc if desc is not None else str(current.get("desc") or "")
        final_privacy = (1 if privacy else 0) if privacy is not None else int(current.get("privacy", 1))
        res = self._api_json_write("PUT", "/api/sns/web/v1/board", {
            "boardid": board_id,
            "name": final_name,
            "desc": final_desc,
            "privacy": final_privacy,
        })
        return res if isinstance(res, dict) else {"raw": res}

    def delete_board(self, board_id: str) -> Any:
        return self._api_delete("/api/sns/web/v1/board", {"board_id": board_id})

    def move_note(
        self,
        note_id: str,
        target_board_id: str,
        source_board_id: str | None = None,
    ) -> Any:
        payload: dict[str, Any] = {"target_board_id": target_board_id, "notes_id": note_id}
        if source_board_id:
            payload["source_board_id"] = source_board_id
        return self._api_json_write("POST", "/api/sns/web/v1/note/move", payload)

    # ─── Favorites, Likes, and Note Detail ────────────────────────────────

    def _paginate_user_notes(
        self,
        uri: str,
        user_id: str,
        *,
        max_pages: int = 100,
        page_size: int = 30,
        start_cursor: str = "",
        stop_ids: set[str] | None = None,
    ) -> tuple[list[dict[str, Any]], bool, str, bool]:
        """Paginate user favorites/likes with optional early-stop when hitting any ID in stop_ids.

        Returns: (notes, has_more, next_cursor, hit_watermark)
        """
        notes: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        cursor = start_cursor
        has_more = False
        hit_watermark = False
        pages = 0
        while pages < max_pages:
            res = self._api_get(uri, {"user_id": user_id, "num": page_size, "cursor": cursor})
            pages += 1
            batch = (res.get("notes") or []) if isinstance(res, dict) else []
            added = 0
            for n in batch:
                nid = str(n.get("note_id") or n.get("id") or "")
                if not nid or nid in seen_ids:
                    continue
                if stop_ids and nid in stop_ids:
                    hit_watermark = True
                    break
                seen_ids.add(nid)
                notes.append(n)
                added += 1
            has_more = bool(res.get("has_more")) if isinstance(res, dict) else False
            next_cursor = str(res.get("cursor") or "") if isinstance(res, dict) else ""
            if hit_watermark or not has_more or not next_cursor or next_cursor == cursor or added == 0:
                cursor = next_cursor
                break
            cursor = next_cursor
        return notes, has_more, cursor, hit_watermark

    def list_all_favorites(
        self,
        user_id: str,
        *,
        max_pages: int = 100,
        page_size: int = 30,
        start_cursor: str = "",
        stop_ids: set[str] | None = None,
    ) -> tuple[list[dict[str, Any]], bool, str, bool]:
        return self._paginate_user_notes(
            "/api/sns/web/v2/note/collect/page",
            user_id,
            max_pages=max_pages,
            page_size=page_size,
            start_cursor=start_cursor,
            stop_ids=stop_ids,
        )

    def list_all_likes(
        self,
        user_id: str,
        *,
        max_pages: int = 100,
        page_size: int = 30,
        start_cursor: str = "",
        stop_ids: set[str] | None = None,
    ) -> tuple[list[dict[str, Any]], bool, str, bool]:
        return self._paginate_user_notes(
            "/api/sns/web/v1/note/like/page",
            user_id,
            max_pages=max_pages,
            page_size=page_size,
            start_cursor=start_cursor,
            stop_ids=stop_ids,
        )

    def get_note_detail(
        self,
        note_id: str,
        *,
        xsec_token: str = "",
        xsec_source: str = "pc_like",
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "source_note_id": note_id,
            "image_formats": ["jpg", "webp", "avif"],
            "extra": {"need_body_topic": "1"},
            "xsec_source": xsec_source,
            "xsec_token": xsec_token,
        }
        res = self._api_json_write("POST", "/api/sns/web/v1/feed", payload)
        return res if isinstance(res, dict) else {"raw": res}

    def favorite_note(self, note_id: str) -> Any:
        return self._api_json_write("POST", "/api/sns/web/v1/note/collect", {"note_id": note_id})

    def unfavorite_note(self, note_id: str) -> Any:
        return self._api_json_write("POST", "/api/sns/web/v1/note/uncollect", {"note_ids": note_id})

    def like_note(self, note_id: str) -> Any:
        return self._api_json_write("POST", "/api/sns/web/v1/note/like", {"note_oid": note_id})

    def unlike_note(self, note_id: str) -> Any:
        return self._api_json_write("POST", "/api/sns/web/v1/note/dislike", {"note_oid": note_id})

    # ─── Comments & Media Download ────────────────────────────────────────

    def list_note_comments(
        self,
        note_id: str,
        *,
        xsec_token: str = "",
        max_pages: int = 2,
    ) -> list[dict[str, Any]]:
        comments: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        cursor = ""
        pages = 0
        while pages < max_pages:
            res = self._api_get(
                "/api/sns/web/v2/comment/page",
                {
                    "note_id": note_id,
                    "cursor": cursor,
                    "top_comment_id": "",
                    "image_formats": "jpg,webp,avif",
                    "xsec_token": xsec_token,
                },
            )
            pages += 1
            batch = (res.get("comments") or []) if isinstance(res, dict) else []
            added = 0
            for c in batch:
                cid = str(c.get("id") or "")
                if cid and cid not in seen_ids:
                    seen_ids.add(cid)
                    comments.append(c)
                    added += 1
            has_more = bool(res.get("has_more")) if isinstance(res, dict) else False
            next_cursor = str(res.get("cursor") or "") if isinstance(res, dict) else ""
            if not has_more or not next_cursor or next_cursor == cursor or added == 0:
                break
            cursor = next_cursor
        return comments

    def download_media(
        self,
        urls: list[str],
        dest_base: Path,
        *,
        fallback_ext: str = ".bin",
        timeout: float = 120.0,
    ) -> tuple[Path, int]:
        """Stream-download a media file from primary/backup CDN URLs atomically."""
        candidates = [u.strip() for u in urls if isinstance(u, str) and u.strip()]
        if not candidates:
            raise XhsApiError("No downloadable media URL provided.")

        dest_base.parent.mkdir(parents=True, exist_ok=True)
        headers = {
            "User-Agent": USER_AGENT,
            "Referer": f"{HOME_URL}/",
            "Accept": "*/*",
        }
        last_err: Exception | None = None

        for url in candidates:
            tmp_path: Path | None = None
            try:
                with httpx.stream(
                    "GET",
                    url,
                    headers=headers,
                    follow_redirects=True,
                    timeout=timeout,
                ) as resp:
                    if resp.status_code != 200:
                        last_err = XhsApiError(f"Media HTTP {resp.status_code} for {url[:80]}")
                        continue
                    ext = _infer_media_ext(resp.headers.get("content-type", ""), url, fallback_ext)
                    final_path = dest_base.with_suffix(ext)
                    tmp_path = final_path.with_name(f"{final_path.name}.part")
                    total_bytes = 0
                    with tmp_path.open("wb") as fh:
                        for chunk in resp.iter_bytes(chunk_size=65536):
                            if chunk:
                                fh.write(chunk)
                                total_bytes += len(chunk)
                    if total_bytes <= 0:
                        tmp_path.unlink(missing_ok=True)
                        last_err = XhsApiError(f"Empty media response for {url[:80]}")
                        continue
                    tmp_path.replace(final_path)
                    return final_path, total_bytes
            except Exception as exc:
                last_err = exc
                if tmp_path is not None:
                    tmp_path.unlink(missing_ok=True)

        raise XhsApiError(f"Failed to download media after {len(candidates)} URL(s): {last_err}")


_CONTENT_TYPE_EXT = {
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/gif": ".gif",
    "image/avif": ".avif",
    "image/heic": ".heic",
    "video/mp4": ".mp4",
    "video/quicktime": ".mov",
    "video/webm": ".webm",
}
_KNOWN_URL_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".avif", ".mp4", ".mov", ".webm"}


def _infer_media_ext(content_type: str, url: str, fallback_ext: str) -> str:
    ct = content_type.split(";", 1)[0].strip().lower()
    if ct in _CONTENT_TYPE_EXT:
        return _CONTENT_TYPE_EXT[ct]
    path_ext = Path(urlparse(url).path).suffix.lower()
    if path_ext == ".jpeg":
        return ".jpg"
    if path_ext in _KNOWN_URL_EXTS:
        return path_ext
    return fallback_ext if fallback_ext.startswith(".") else f".{fallback_ext}"
