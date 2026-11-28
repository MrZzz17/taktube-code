#!/usr/bin/env python3
"""Interactive TakTube Telegram bot.

Commands:
  /start  /help
  /latest              sitewide newest (10 per page, Next/Prev)
  /tags                all site tags (paginated) → latest for a tag

Playback: tap a number; the bot downloads via referer and sends the
file through Telegram. No public tunnel URL.

Secrets (Random/.env — never commit):
  TAKTUBE_TELEGRAM_BOT_TOKEN=...
  TAKTUBE_TELEGRAM_CHAT_ID=...   # optional; if set, only this chat

Run:
  cd ~/Documents/GitHub/Personal/Random
  python3 taktube_telegram_bot.py
"""

from __future__ import annotations

import json
import os
import re
import ssl
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from html import escape
from pathlib import Path

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

from taktube_lib import (  # noqa: E402
    cdn_filename,
    fetch_via_ranges,
    probe_duration_seconds,
    probe_size,
)
from taktube_videos import (  # noqa: E402
    enrich,
    ensure_proxy,
    fetch_latest_posts,
    fetch_tags,
    prefetch_latest_page,
)

ENV_PATH = _HERE / ".env"
OFFSET_PATH = _HERE / "scripts" / "automation" / "data" / "taktube_telegram_offset.json"
_SSL_CTX = ssl.create_default_context()

VIDEOS_PER_PAGE = 10
TAGS_PER_PAGE = 20
JUMP_MAX_BUTTONS = 100  # Telegram inline keyboard cap
JUMP_COLS = 10
_inflight: set[str] = set()
_inflight_lock = threading.Lock()
_play_pages: dict[str, list[dict]] = {}
_play_lock = threading.Lock()

# Bot API file cap is 50MB. Stay under it.
TG_BOT_MAX = 49 * 1024 * 1024
OVERSIZE_DIR = Path.home() / "Downloads" / "taktube-telegram"

SITE_UNREACHABLE = (
    "TakTube is unreachable right now (connection dropped).\n"
    "This is the site, not the bot. Try /latest again in a few minutes."
)


HELP = (
    "TakTube pull bot\n\n"
    "• /latest — newest 10 videos sitewide\n"
    "  (tap a number to play in Telegram; Next 10 / pX/Y for pages)\n"
    "• /tags — browse all tags, tap one for latest\n"
    "  (same: number = play, Next for more)\n\n"
    "Files stay in this chat. No web link. Mac must be awake."
)


def log(msg: str) -> None:
    print(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}", flush=True)


def load_dotenv(path: Path, *, override_keys: set[str] | None = None) -> None:
    override_keys = override_keys or set()
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        key = key.strip()
        val = val.strip().strip("'").strip('"')
        if not key:
            continue
        if key not in os.environ or key in override_keys:
            os.environ[key] = val


def telegram_api(token: str, method: str, params: dict | None = None, timeout: int = 60):
    url = f"https://api.telegram.org/bot{token}/{method}"
    body = urllib.parse.urlencode(params or {}).encode()
    req = urllib.request.Request(
        url,
        data=body,
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "User-Agent": "Mozilla/5.0",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, context=_SSL_CTX, timeout=timeout) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"Telegram HTTP {e.code}: {detail}") from e


def telegram_api_multipart(
    token: str,
    method: str,
    fields: dict[str, str],
    files: list[tuple[str, str, bytes, str]],
    timeout: int = 180,
) -> dict:
    boundary = "----taktube" + uuid.uuid4().hex
    chunks: list[bytes] = []
    for key, val in fields.items():
        chunks.append(f"--{boundary}\r\n".encode())
        chunks.append(
            f'Content-Disposition: form-data; name="{key}"\r\n\r\n'.encode()
        )
        chunks.append(str(val).encode("utf-8") + b"\r\n")
    for name, filename, data, ctype in files:
        chunks.append(f"--{boundary}\r\n".encode())
        chunks.append(
            (
                f'Content-Disposition: form-data; name="{name}"; '
                f'filename="{filename}"\r\n'
            ).encode()
        )
        chunks.append(f"Content-Type: {ctype}\r\n\r\n".encode())
        chunks.append(data)
        chunks.append(b"\r\n")
    chunks.append(f"--{boundary}--\r\n".encode())
    body = b"".join(chunks)
    url = f"https://api.telegram.org/bot{token}/{method}"
    req = urllib.request.Request(
        url,
        data=body,
        headers={
            "Content-Type": f"multipart/form-data; boundary={boundary}",
            "User-Agent": "Mozilla/5.0",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, context=_SSL_CTX, timeout=timeout) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"Telegram HTTP {e.code}: {detail}") from e


def send_message(
    token: str,
    chat_id: str,
    text: str,
    *,
    reply_markup: dict | None = None,
    disable_preview: bool = True,
    parse_mode: str | None = None,
) -> int | None:
    params: dict = {
        "chat_id": chat_id,
        "text": text,
        "disable_web_page_preview": "true" if disable_preview else "false",
    }
    if parse_mode:
        params["parse_mode"] = parse_mode
    if reply_markup is not None:
        params["reply_markup"] = json.dumps(reply_markup)
    if len(text) > 4000:
        text = text[:3990] + "\n…"
        params["text"] = text
    data = telegram_api(token, "sendMessage", params)
    return (data.get("result") or {}).get("message_id")


def edit_message(
    token: str,
    chat_id: str,
    message_id: int,
    text: str,
    *,
    reply_markup: dict | None = None,
    disable_preview: bool = True,
    parse_mode: str | None = None,
) -> None:
    params: dict = {
        "chat_id": chat_id,
        "message_id": message_id,
        "text": text,
        "disable_web_page_preview": "true" if disable_preview else "false",
    }
    if parse_mode:
        params["parse_mode"] = parse_mode
    if reply_markup is not None:
        params["reply_markup"] = json.dumps(reply_markup)
    if len(text) > 4000:
        text = text[:3990] + "\n…"
        params["text"] = text
    telegram_api(token, "editMessageText", params)


def _is_stale_callback(exc: BaseException) -> bool:
    s = str(exc).lower()
    return "query is too old" in s or "query id is invalid" in s


def answer_callback(token: str, callback_id: str, text: str = "") -> None:
    if not callback_id:
        return
    try:
        telegram_api(
            token,
            "answerCallbackQuery",
            {"callback_query_id": callback_id, "text": text[:200]},
        )
    except Exception as e:
        if _is_stale_callback(e):
            log("stale callback ignored")
            return
        raise


def run_async(token: str, chat_id: str, key: str, fn) -> None:
    """Run page fetches off the poll loop so Next taps get answered immediately."""

    def _run() -> None:
        with _inflight_lock:
            if key in _inflight:
                log(f"skip duplicate {key}")
                return
            _inflight.add(key)
        try:
            fn()
        except Exception as e:
            if _is_stale_callback(e):
                log(f"stale callback: {e}")
                return
            log(f"handler error: {e}")
            try:
                send_message(token, chat_id, "Something went wrong. Try again.")
            except Exception:
                pass
        finally:
            with _inflight_lock:
                _inflight.discard(key)

    threading.Thread(target=_run, daemon=True).start()


def load_offset() -> int:
    if not OFFSET_PATH.is_file():
        return 0
    try:
        return int(json.loads(OFFSET_PATH.read_text()).get("offset") or 0)
    except Exception:
        return 0


def save_offset(offset: int) -> None:
    OFFSET_PATH.parent.mkdir(parents=True, exist_ok=True)
    OFFSET_PATH.write_text(json.dumps({"offset": offset}), encoding="utf-8")


def remember_play_rows(key: str, rows: list[dict]) -> None:
    with _play_lock:
        _play_pages[key] = rows
        extra = len(_play_pages) - 80
        if extra > 0:
            for stale in list(_play_pages.keys())[:extra]:
                _play_pages.pop(stale, None)


def play_page_key(kind: str, page: int, tag_id: int | None = None) -> str:
    if kind == "t":
        return f"t:{int(tag_id)}:{page}"
    return f"l:{page}"


def resolve_play_row(
    kind: str, page: int, idx: int, tag_id: int | None = None
) -> dict | None:
    key = play_page_key(kind, page, tag_id)
    with _play_lock:
        rows = _play_pages.get(key)
    if rows is None or idx >= len(rows):
        if kind == "t":
            posts, _ = fetch_latest_posts(
                VIDEOS_PER_PAGE, tag_id=int(tag_id or 0), page=page
            )
        else:
            posts, _ = fetch_latest_posts(VIDEOS_PER_PAGE, page=page)
        rows = enrich(posts)
        remember_play_rows(key, rows)
    if idx < 0 or idx >= len(rows):
        return None
    return rows[idx]


def _safe_stem(title: str) -> str:
    s = re.sub(r"[^\w.\-]+", "_", title, flags=re.UNICODE).strip("._")
    return (s or "video")[:80]


def download_ranged(url: str, dest: Path, expected: int | None) -> int:
    chunk = 4 * 1024 * 1024
    got = 0
    dest.parent.mkdir(parents=True, exist_ok=True)
    with dest.open("wb") as f:
        while True:
            start = got
            if expected is not None and start >= expected:
                break
            end = start + chunk - 1
            if expected is not None:
                end = min(end, expected - 1)
            code, _, body = fetch_via_ranges(url, start, end)
            if code not in (200, 206) or not body:
                break
            f.write(body)
            got += len(body)
            if expected is not None and got >= expected:
                break
            if expected is None and len(body) < chunk:
                break
    return got


def send_telegram_video(
    token: str, chat_id: str, path: Path, caption: str
) -> None:
    data = path.read_bytes()
    fields = {
        "chat_id": str(chat_id),
        "caption": caption[:1024],
        "supports_streaming": "true",
    }
    files = [("video", path.name, data, "video/mp4")]
    try:
        telegram_api_multipart(token, "sendVideo", fields, files)
        return
    except Exception as e:
        log(f"sendVideo failed, trying document: {e}")
    fields = {"chat_id": str(chat_id), "caption": caption[:1024]}
    files = [("document", path.name, data, "video/mp4")]
    telegram_api_multipart(token, "sendDocument", fields, files)


def handle_play(
    token: str,
    chat_id: str,
    kind: str,
    page: int,
    idx: int,
    tag_id: int | None = None,
) -> None:
    row = resolve_play_row(kind, page, idx, tag_id)
    if not row:
        send_message(token, chat_id, "That item is gone. Send /latest again.")
        return
    mp4 = (row.get("mp4") or "").strip()
    title = (row.get("title_en") or row.get("title_fa") or "untitled").strip()
    if not mp4:
        send_message(token, chat_id, f"No file for {title}.")
        return
    send_message(token, chat_id, f"Downloading {title}…")
    size = probe_size(mp4)
    stem = _safe_stem(title)
    if size is not None and size > TG_BOT_MAX:
        dest = OVERSIZE_DIR / f"{stem}.mp4"
        n = download_ranged(mp4, dest, size)
        mb = (size or n) / (1024 * 1024)
        send_message(
            token,
            chat_id,
            f"{title} is {mb:.0f} MB — over Telegram's 50 MB bot limit. "
            f"Saved on this Mac: {dest}",
        )
        return
    tmp = Path(tempfile.mkdtemp(prefix="taktube-tg-")) / f"{stem}.mp4"
    try:
        n = download_ranged(mp4, tmp, size)
        if n <= 0:
            send_message(token, chat_id, f"Download failed for {title}.")
            return
        if n > TG_BOT_MAX:
            OVERSIZE_DIR.mkdir(parents=True, exist_ok=True)
            dest = OVERSIZE_DIR / tmp.name
            tmp.replace(dest)
            send_message(
                token,
                chat_id,
                f"{title} is {n / (1024 * 1024):.0f} MB — over the 50 MB "
                f"bot limit. Saved on this Mac: {dest}",
            )
            return
        send_telegram_video(token, chat_id, tmp, title)
    finally:
        try:
            tmp.unlink(missing_ok=True)
            tmp.parent.rmdir()
        except OSError:
            pass


def _fmt_length(sec: float | None) -> str | None:
    if sec is None or sec <= 0:
        return None
    total = int(round(sec))
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m}:{s:02d}"


def format_rows(
    rows: list[dict],
    header: str,
    *,
    start_index: int = 1,
) -> str:
    mp4s = [((r.get("mp4") or "").strip()) for r in rows]
    durs: dict[str, float | None] = {}
    uniq = [u for u in dict.fromkeys(mp4s) if u]
    if uniq:
        with ThreadPoolExecutor(max_workers=min(10, len(uniq))) as pool:
            futs = {pool.submit(probe_duration_seconds, u): u for u in uniq}
            for fut in futs:
                u = futs[fut]
                try:
                    durs[u] = fut.result()
                except Exception:
                    durs[u] = None

    lines = [
        escape(header),
        "",
        escape("Tap a number below. File stays in this chat — no web link."),
        "",
    ]
    for i, r in enumerate(rows):
        n = start_index + i
        title = (r.get("title_en") or r.get("title_fa") or "untitled").strip()
        date = r.get("date") or "?"
        mp4 = (r.get("mp4") or "").strip()
        extra = "" if mp4 else "  (no file)"
        lines.append(f"{n}. {escape(title)}{extra}")
        lines.append(f"   {escape(str(date))}")
        if mp4:
            name = re.sub(r"\.mp4$", "", cdn_filename(mp4), flags=re.I)
            leng = _fmt_length(durs.get(mp4))
            if leng:
                lines.append(f"   ({escape(leng)}, {escape(name)})")
            else:
                lines.append(f"   ({escape(name)})")
        lines.append("")
    if len(rows) == 0:
        lines.append("(no videos found)")
    return "\n".join(lines).rstrip()


def play_number_rows(
    kind: str, page: int, n: int, tag_id: int | None = None
) -> list[list[dict]]:
    rows: list[list[dict]] = []
    row: list[dict] = []
    for i in range(n):
        if kind == "t":
            cb = f"g:t:{int(tag_id)}:{page}:{i}"
        else:
            cb = f"g:l:{page}:{i}"
        n = (page - 1) * VIDEOS_PER_PAGE + i + 1
        row.append({"text": str(n), "callback_data": cb})
        if len(row) == 5:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    return rows


def latest_nav_keyboard(page: int, total_pages: int, n_play: int = 0) -> dict:
    nav: list[dict] = []
    if page > 1:
        nav.append({"text": "◀ Prev 10", "callback_data": f"latest:{page - 1}"})
    nav.append(
        {
            "text": f"p{page}/{total_pages}",
            "callback_data": f"jmp:l:{page}:{total_pages}",
        }
    )
    if page < total_pages:
        nav.append({"text": "Next 10 ▶", "callback_data": f"latest:{page + 1}"})
    rows = play_number_rows("l", page, n_play)
    if nav:
        rows.append(nav)
    return {"inline_keyboard": rows}


def videos_nav_keyboard(
    tag_id: int, page: int, total_pages: int, n_play: int = 0
) -> dict:
    nav: list[dict] = []
    if page > 1:
        nav.append({"text": "◀ Prev 10", "callback_data": f"tv:{tag_id}:{page - 1}"})
    nav.append(
        {
            "text": f"p{page}/{total_pages}",
            "callback_data": f"jmp:t:{tag_id}:{page}:{total_pages}",
        }
    )
    if page < total_pages:
        nav.append({"text": "Next 10 ▶", "callback_data": f"tv:{tag_id}:{page + 1}"})
    rows = play_number_rows("t", page, n_play, tag_id)
    if nav:
        rows.append(nav)
    rows.append([{"text": "« Tags", "callback_data": "tags:0"}])
    return {"inline_keyboard": rows}


def _jump_window(start: int, total: int) -> tuple[int, int, bool, bool]:
    """Page range that fits in one Telegram keyboard, plus whether ◀/▶ are needed."""
    total = max(1, int(total))
    start = max(1, min(int(start), total))
    need_prev = start > 1
    slots = JUMP_MAX_BUTTONS - (1 if need_prev else 0)
    fit = min(slots, total - start + 1)
    need_next = (start + fit - 1) < total
    if need_next:
        fit = min(max(1, slots - 1), total - start + 1)
        need_next = (start + fit - 1) < total
    end = start + fit - 1
    return start, end, need_prev, need_next


def _jump_start_containing(page: int, total: int) -> int:
    total = max(1, int(total))
    page = max(1, min(int(page), total))
    start = 1
    for _ in range(64):
        s, e, _, need_next = _jump_window(start, total)
        if s <= page <= e:
            return s
        if not need_next:
            return s
        start = e + 1
    return 1


def jump_keyboard(
    *,
    kind: str,
    page: int,
    total: int,
    start: int,
    tag_id: int | None = None,
) -> tuple[dict, int, int]:
    total = max(1, int(total))
    page = max(1, min(int(page), total))
    start, end, need_prev, need_next = _jump_window(start, total)

    def page_cb(n: int) -> str:
        if kind == "t":
            return f"tv:{int(tag_id)}:{n}"
        return f"latest:{n}"

    def jmp_cb(s: int) -> str:
        if kind == "t":
            return f"jmp:t:{int(tag_id)}:{page}:{total}:{s}"
        return f"jmp:l:{page}:{total}:{s}"

    flat: list[dict] = []
    if need_prev:
        prev_s = max(1, start - 99)
        flat.append({"text": "◀", "callback_data": jmp_cb(prev_s)})
    for n in range(start, end + 1):
        label = f"·{n}·" if n == page else str(n)
        flat.append({"text": label, "callback_data": page_cb(n)})
    if need_next:
        flat.append({"text": "▶", "callback_data": jmp_cb(end + 1)})

    rows: list[list[dict]] = []
    for i in range(0, len(flat), JUMP_COLS):
        rows.append(flat[i : i + JUMP_COLS])
    return {"inline_keyboard": rows}, start, end


def show_jump_picker(
    token: str,
    chat_id: str,
    *,
    kind: str,
    page: int,
    total: int,
    tag_id: int | None = None,
    start: int | None = None,
    message_id: int | None = None,
    edit: bool = False,
) -> None:
    if start is None:
        start = _jump_start_containing(page, total)
    markup, shown_start, shown_end = jump_keyboard(
        kind=kind, page=page, total=total, start=start, tag_id=tag_id
    )
    text = (
        f"Jump to page — now {page}/{total}\n"
        f"Showing {shown_start}–{shown_end}. Tap a number, or ◀/▶ for more."
    )
    if edit and message_id is not None:
        try:
            edit_message(token, chat_id, message_id, text, reply_markup=markup)
            return
        except Exception:
            pass
    send_message(token, chat_id, text, reply_markup=markup)


def handle_latest(
    token: str,
    chat_id: str,
    page: int = 1,
    *,
    message_id: int | None = None,
) -> None:
    page = max(1, page)
    t0 = time.time()
    status = f"Fetching latest — page {page}…"
    if message_id is not None:
        try:
            edit_message(token, chat_id, message_id, status)
        except Exception:
            message_id = send_message(token, chat_id, status)
    else:
        message_id = send_message(token, chat_id, status)

    posts, total_pages = fetch_latest_posts(VIDEOS_PER_PAGE, page=page)
    if total_pages < 0:
        edit_message(token, chat_id, int(message_id), SITE_UNREACHABLE)
        log(f"latest p{page} site unreachable in {time.time() - t0:.1f}s")
        return
    if total_pages < 1:
        total_pages = 1
    if page > total_pages:
        page = total_pages
        posts, total_pages = fetch_latest_posts(VIDEOS_PER_PAGE, page=page)
        if total_pages < 0:
            edit_message(token, chat_id, int(message_id), SITE_UNREACHABLE)
            log(f"latest p{page} site unreachable in {time.time() - t0:.1f}s")
            return

    rows = enrich(posts)
    remember_play_rows(play_page_key("l", page), rows)
    start_index = (page - 1) * VIDEOS_PER_PAGE + 1
    header = f"Latest — page {page}/{total_pages} ({len(rows)} videos)"
    text = format_rows(rows, header, start_index=start_index)
    markup = latest_nav_keyboard(page, total_pages, n_play=len(rows))
    edit_message(
        token,
        chat_id,
        int(message_id),
        text,
        reply_markup=markup,
        parse_mode="HTML",
    )
    log(f"latest p{page} done in {time.time() - t0:.1f}s ({len(rows)} videos)")
    if page < total_pages:
        prefetch_latest_page(page + 1)


def handle_tag_videos(
    token: str,
    chat_id: str,
    tag_id: int,
    page: int = 1,
    *,
    message_id: int | None = None,
) -> None:
    page = max(1, page)
    t0 = time.time()
    tags = {t["id"]: t for t in fetch_tags()}
    t = tags.get(tag_id) or {}
    label = t.get("name_en") or t.get("name_fa") or f"tag {tag_id}"

    status = f"Fetching {label} — page {page}…"
    if message_id is not None:
        try:
            edit_message(token, chat_id, message_id, status)
        except Exception:
            message_id = send_message(token, chat_id, status)
    else:
        message_id = send_message(token, chat_id, status)

    posts, total_pages = fetch_latest_posts(
        VIDEOS_PER_PAGE, tag_id=tag_id, page=page
    )
    if total_pages < 0:
        edit_message(token, chat_id, int(message_id), SITE_UNREACHABLE)
        log(f"tag {tag_id} p{page} site unreachable in {time.time() - t0:.1f}s")
        return
    if total_pages < 1:
        total_pages = 1
    if page > total_pages and total_pages >= 1:
        page = total_pages
        posts, total_pages = fetch_latest_posts(
            VIDEOS_PER_PAGE, tag_id=tag_id, page=page
        )
        if total_pages < 0:
            edit_message(token, chat_id, int(message_id), SITE_UNREACHABLE)
            log(f"tag {tag_id} p{page} site unreachable in {time.time() - t0:.1f}s")
            return

    rows = enrich(posts)
    remember_play_rows(play_page_key("t", page, tag_id), rows)
    start_index = (page - 1) * VIDEOS_PER_PAGE + 1
    header = f"{label} — page {page}/{total_pages} ({len(rows)} videos)"
    text = format_rows(rows, header, start_index=start_index)
    markup = videos_nav_keyboard(tag_id, page, total_pages, n_play=len(rows))
    edit_message(
        token,
        chat_id,
        int(message_id),
        text,
        reply_markup=markup,
        parse_mode="HTML",
    )
    log(f"tag {tag_id} p{page} done in {time.time() - t0:.1f}s ({len(rows)} videos)")
    if page < total_pages:
        prefetch_latest_page(page + 1, tag_id=tag_id)


def tags_keyboard(tags: list[dict], page: int = 0) -> dict:
    total_pages = max(1, (len(tags) + TAGS_PER_PAGE - 1) // TAGS_PER_PAGE)
    page = max(0, min(page, total_pages - 1))
    start = page * TAGS_PER_PAGE
    chunk = tags[start : start + TAGS_PER_PAGE]

    rows: list[list[dict]] = []
    for t in chunk:
        label = (t.get("name_en") or t.get("name_fa") or str(t["id"])).replace("\n", " ")
        label = label.strip()
        count = t.get("count") or 0
        btn = f"{label} ({count})"
        if len(btn) > 64:
            btn = btn[:61] + "…"
        rows.append([{"text": btn, "callback_data": f"tv:{t['id']}:1"}])

    nav: list[dict] = []
    if page > 0:
        nav.append({"text": "◀ Prev", "callback_data": f"tags:{page - 1}"})
    nav.append({"text": f"{page + 1}/{total_pages}", "callback_data": "noop"})
    if page < total_pages - 1:
        nav.append({"text": "Next ▶", "callback_data": f"tags:{page + 1}"})
    rows.append(nav)
    rows.append([{"text": "Newest (all)", "callback_data": "latest:1"}])
    return {"inline_keyboard": rows}


def show_tags(
    token: str,
    chat_id: str,
    page: int = 0,
    *,
    message_id: int | None = None,
) -> None:
    tags = fetch_tags()
    if not tags:
        text = "No tags found."
        if message_id is not None:
            edit_message(token, chat_id, message_id, text)
        else:
            send_message(token, chat_id, text)
        return
    text = f"{len(tags)} tags (by popularity) — tap one:"
    markup = tags_keyboard(tags, page)
    if message_id is not None:
        try:
            edit_message(token, chat_id, message_id, text, reply_markup=markup)
        except Exception:
            send_message(token, chat_id, text, reply_markup=markup)
    else:
        send_message(token, chat_id, text, reply_markup=markup)


def handle_tags(token: str, chat_id: str, page: int = 0) -> None:
    send_message(token, chat_id, "Loading tags…")
    show_tags(token, chat_id, page)


def allowed(chat_id: str) -> bool:
    owner = os.environ.get("TAKTUBE_TELEGRAM_CHAT_ID", "").strip()
    if not owner:
        return True
    return chat_id == owner


def handle_message(token: str, chat_id: str, text: str) -> None:
    if not allowed(chat_id):
        send_message(token, chat_id, "Unauthorized.")
        return

    raw = text.strip()
    low = raw.lower()
    if low in ("/start", "start", "/help", "help"):
        send_message(
            token,
            chat_id,
            HELP,
            reply_markup={
                "keyboard": [
                    [{"text": "/latest"}, {"text": "/tags"}],
                    [{"text": "/help"}],
                ],
                "resize_keyboard": True,
            },
        )
        return

    if low.startswith("/latest") or low.startswith("latest"):
        # Optional: /latest 3 → jump to page 3
        parts = low.split()
        page = 1
        if len(parts) >= 2 and parts[1].isdigit():
            page = max(1, int(parts[1]))
        run_async(
            token,
            chat_id,
            f"latest:{chat_id}:{page}",
            lambda: handle_latest(token, chat_id, page),
        )
        return

    if low.startswith("/tags") or low in (
        "tags",
        "/tag",
        "/categories",
        "categories",
        "cats",
    ):
        run_async(
            token,
            chat_id,
            f"tags:{chat_id}:0",
            lambda: handle_tags(token, chat_id, 0),
        )
        return

    send_message(token, chat_id, "Unknown command.\n\n" + HELP)


def handle_callback(token: str, cq: dict) -> None:
    chat = ((cq.get("message") or {}).get("chat") or {})
    chat_id = str(chat.get("id", ""))
    message_id = (cq.get("message") or {}).get("message_id")
    data = (cq.get("data") or "").strip()
    cb_id = cq.get("id") or ""
    if not chat_id or not data:
        return
    if not allowed(chat_id):
        answer_callback(token, cb_id, "Unauthorized")
        return

    if data == "noop":
        answer_callback(token, cb_id)
        return

    if data.startswith("g:l:") or data.startswith("g:t:"):
        parts = data.split(":")
        try:
            if parts[1] == "l":
                kind = "l"
                page = int(parts[2])
                idx = int(parts[3])
                tag_id = None
            else:
                kind = "t"
                tag_id = int(parts[2])
                page = int(parts[3])
                idx = int(parts[4])
        except (ValueError, IndexError):
            answer_callback(token, cb_id, "Bad play")
            return
        answer_callback(token, cb_id, "Downloading…")
        run_async(
            token,
            chat_id,
            f"g:{chat_id}:{data}",
            lambda k=kind, p=page, i=idx, t=tag_id: handle_play(
                token, chat_id, k, p, i, t
            ),
        )
        return

    if data.startswith("jmp:l:") or data.startswith("jmp:t:"):
        parts = data.split(":")
        try:
            if parts[1] == "l":
                kind = "l"
                cur = int(parts[2])
                total = int(parts[3])
                start = int(parts[4]) if len(parts) > 4 else None
                tag_id = None
            else:
                kind = "t"
                tag_id = int(parts[2])
                cur = int(parts[3])
                total = int(parts[4])
                start = int(parts[5]) if len(parts) > 5 else None
        except (ValueError, IndexError):
            answer_callback(token, cb_id, "Bad jump")
            return
        answer_callback(token, cb_id)
        edit = start is not None
        mid = int(message_id) if message_id is not None else None
        show_jump_picker(
            token,
            chat_id,
            kind=kind,
            page=cur,
            total=total,
            tag_id=tag_id,
            start=start,
            message_id=mid,
            edit=edit,
        )
        return

    if data == "latest" or data.startswith("latest:"):
        page = 1
        if data.startswith("latest:"):
            try:
                page = int(data.split(":", 1)[1])
            except ValueError:
                answer_callback(token, cb_id, "Bad page")
                return
        answer_callback(token, cb_id, f"page {page}")
        # Always send a new message so prior pages stay in the chat.
        run_async(
            token,
            chat_id,
            f"latest:{chat_id}:{page}",
            lambda p=page: handle_latest(token, chat_id, p),
        )
        return

    if data.startswith("tags:"):
        try:
            page = int(data.split(":", 1)[1])
        except ValueError:
            answer_callback(token, cb_id, "Bad page")
            return
        answer_callback(token, cb_id)
        mid = int(message_id) if message_id is not None else None
        run_async(
            token,
            chat_id,
            f"tags:{chat_id}:{page}",
            lambda p=page, m=mid: show_tags(token, chat_id, p, message_id=m),
        )
        return

    if data.startswith("tv:"):
        # tv:<tag_id>:<page>
        parts = data.split(":")
        try:
            tag_id = int(parts[1])
            page = int(parts[2]) if len(parts) > 2 else 1
        except (ValueError, IndexError):
            answer_callback(token, cb_id, "Bad tag page")
            return
        answer_callback(token, cb_id, f"page {page}")
        mid = int(message_id) if message_id is not None else None
        run_async(
            token,
            chat_id,
            f"tv:{chat_id}:{tag_id}:{page}",
            lambda t=tag_id, p=page, m=mid: handle_tag_videos(
                token, chat_id, t, p, message_id=m
            ),
        )
        return

    answer_callback(token, cb_id, "Unknown")


def run_bot() -> int:
    load_dotenv(ENV_PATH, override_keys={"TAKTUBE_PROXY_BASE"})
    token = os.environ.get("TAKTUBE_TELEGRAM_BOT_TOKEN", "").strip()
    if not token:
        log(f"ERROR: TAKTUBE_TELEGRAM_BOT_TOKEN required in {ENV_PATH}")
        return 1

    me = telegram_api(token, "getMe")
    username = (me.get("result") or {}).get("username") or "?"
    owner = os.environ.get("TAKTUBE_TELEGRAM_CHAT_ID", "").strip()
    offset = load_offset()
    ensure_proxy()
    log(
        f"@{username} listening. owner_chat={owner or 'open'}. "
        f"playback=telegram-file. offset={offset}"
    )

    while True:
        try:
            data = telegram_api(
                token,
                "getUpdates",
                {
                    "offset": offset,
                    "timeout": 20,
                    "allowed_updates": json.dumps(["message", "callback_query"]),
                },
                timeout=40,
            )
        except Exception as e:
            log(f"getUpdates error: {e}")
            if "timed out" not in str(e).lower():
                time.sleep(2)
            continue

        if not data.get("ok"):
            log(f"getUpdates not ok: {data}")
            time.sleep(5)
            continue

        for update in data.get("result") or []:
            offset = int(update["update_id"]) + 1
            save_offset(offset)
            try:
                if "callback_query" in update:
                    handle_callback(token, update["callback_query"])
                    continue
                msg = update.get("message") or {}
                chat_id = str((msg.get("chat") or {}).get("id", ""))
                text = (msg.get("text") or "").strip()
                if not text or not chat_id:
                    continue
                who = (msg.get("from") or {}).get("username") or (
                    (msg.get("from") or {}).get("first_name") or "?"
                )
                log(f"from {who} chat={chat_id}: {text!r}")
                handle_message(token, chat_id, text)
            except Exception as e:
                if _is_stale_callback(e):
                    log("stale callback ignored")
                    continue
                log(f"handler error: {e}")
                try:
                    chat_id = str(
                        (
                            (update.get("message") or {}).get("chat")
                            or (update.get("callback_query") or {})
                            .get("message", {})
                            .get("chat")
                            or {}
                        ).get("id", "")
                    )
                    if chat_id:
                        send_message(
                            token, chat_id, "Something went wrong. Try again."
                        )
                except Exception:
                    pass

    return 0


if __name__ == "__main__":
    raise SystemExit(run_bot())
