#!/usr/bin/env python3
"""TakTube sitewide latest videos → markdown table with proxy mp4 links.

  latest  - newest posts via WP REST API + page scrape for takcdn mp4
  serve   - localhost referer proxy (required for playable links)

takcdn blocks hotlinks; links are http://127.0.0.1:8765/v?u=<mp4>
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from html import unescape
from pathlib import Path

from taktube_lib import (
    HOST,
    PORT,
    UA,
    editorial_title,
    extract_mp4,
    extract_title,
    has_persian,
    http_get,
    http_get_html_for_mp4,
    proxy_up,
    proxy_url,
    serve,
    translate_fa,
)
from taktube_tag_glossary import TAG_EN, tag_label_en

WP_POSTS = "https://www.taktube.net/wp-json/wp/v2/posts"
WP_CATEGORIES = "https://www.taktube.net/wp-json/wp/v2/categories"
WP_TAGS = "https://www.taktube.net/wp-json/wp/v2/tags"
SCRIPT = Path(__file__).resolve()
CATEGORY_CACHE = Path(__file__).with_name(".taktube_categories_cache.json")
TAG_CACHE = Path(__file__).with_name(".taktube_tags_cache.json")
ENRICH_CACHE = Path(__file__).with_name(".taktube_enrich_cache.json")
ENRICH_TTL_S = 7 * 24 * 3600
_enrich_lock = __import__("threading").Lock()
_scrape_sema = __import__("threading").Semaphore(10)  # cap concurrent page scrapes
_prefetch_inflight: set[str] = set()
_prefetch_lock = __import__("threading").Lock()
_live_enrich = __import__("threading").Event()  # set while user-facing enrich runs


def _load_enrich_cache() -> dict:
    if not ENRICH_CACHE.exists():
        return {}
    try:
        data = json.loads(ENRICH_CACHE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_enrich_cache(cache: dict) -> None:
    try:
        tmp = ENRICH_CACHE.with_suffix(".tmp")
        tmp.write_text(
            json.dumps(cache, ensure_ascii=False, separators=(",", ":")),
            encoding="utf-8",
        )
        tmp.replace(ENRICH_CACHE)
    except Exception as e:
        print(f"enrich cache save fail: {e}", file=sys.stderr)


def _cache_get(post_id: int | str | None) -> dict | None:
    if post_id is None:
        return None
    key = str(post_id)
    with _enrich_lock:
        cache = _load_enrich_cache()
        row = cache.get(key)
        if not isinstance(row, dict):
            return None
        ts = float(row.get("ts") or 0)
        if ts and (time.time() - ts) > ENRICH_TTL_S:
            return None
        if not row.get("mp4"):
            return None
        return row


def _cache_put_many(rows: list[dict]) -> None:
    if not rows:
        return
    now = time.time()
    with _enrich_lock:
        cache = _load_enrich_cache()
        for r in rows:
            pid = r.get("id")
            if pid is None or not r.get("mp4"):
                continue
            cache[str(pid)] = {
                "id": pid,
                "date": r.get("date"),
                "datetime": r.get("datetime"),
                "title_fa": r.get("title_fa"),
                "title_en": r.get("title_en"),
                "mp4": r.get("mp4"),
                "page": r.get("page"),
                "ts": now,
            }
        # prune oldest if huge
        if len(cache) > 4000:
            items = sorted(
                cache.items(),
                key=lambda kv: float((kv[1] or {}).get("ts") or 0),
                reverse=True,
            )
            cache = dict(items[:3000])
        _save_enrich_cache(cache)


def strip_html(s: str) -> str:
    return unescape(re.sub(r"<[^>]+>", "", s or "")).strip()


def fetch_latest_posts(
    limit: int,
    *,
    category_id: int | None = None,
    tag_id: int | None = None,
    page: int = 1,
) -> tuple[list[dict], int]:
    """Return one page of newest posts from WP API.

    Returns (posts, total_pages). ``page`` is 1-based.
    ``total_pages`` is -1 when the site is unreachable after retries.
    """
    page = max(1, int(page))
    per_page = min(100, max(1, limit))
    params: dict = {
        "per_page": per_page,
        "page": page,
        "orderby": "date",
        "order": "desc",
        "_fields": "id,date,link,title",
    }
    if category_id is not None:
        params["categories"] = category_id
    if tag_id is not None:
        params["tags"] = tag_id
    qs = urllib.parse.urlencode(params)
    url = f"{WP_POSTS}?{qs}"
    last_err: Exception | None = None
    raw = b""
    total_pages = 1
    for attempt in range(3):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=12) as r:
                raw = r.read()
                total_pages = int(r.headers.get("X-WP-TotalPages") or "1")
            last_err = None
            break
        except Exception as e:
            last_err = e
            # WP returns 400 when page is past the end
            if isinstance(e, urllib.error.HTTPError) and e.code == 400:
                return [], 0
            print(
                f"wp api fail page {page} try {attempt + 1}/3: {e}",
                file=sys.stderr,
            )
            if attempt < 2:
                time.sleep(1.5 * (attempt + 1))
    if last_err is not None:
        return [], -1

    batch = json.loads(raw.decode())
    out: list[dict] = []
    for p in batch:
        out.append(
            {
                "id": p["id"],
                "date": (p.get("date") or "")[:10],
                "datetime": p.get("date") or "",
                "page": p.get("link") or "",
                "title_fa": strip_html(p.get("title", {}).get("rendered", "")),
            }
        )
    return out, max(1, total_pages)


def fetch_categories(*, refresh: bool = False) -> list[dict]:
    """WP categories with English names (cached)."""
    if CATEGORY_CACHE.exists() and not refresh:
        try:
            rows = json.loads(CATEGORY_CACHE.read_text(encoding="utf-8"))
            if rows:
                return rows
        except Exception:
            pass

    out: list[dict] = []
    page = 1
    while True:
        qs = urllib.parse.urlencode(
            {
                "per_page": 100,
                "page": page,
                "orderby": "count",
                "order": "desc",
                "_fields": "id,name,count,slug",
            }
        )
        try:
            raw = http_get(f"{WP_CATEGORIES}?{qs}", timeout=45)
        except Exception as e:
            print(f"categories fail page {page}: {e}", file=sys.stderr)
            break
        batch = json.loads(raw.decode())
        if not batch:
            break
        for c in batch:
            name_fa = strip_html(c.get("name") or "")
            if not name_fa:
                continue
            out.append(
                {
                    "id": int(c["id"]),
                    "name_fa": name_fa,
                    "name_en": translate_fa(name_fa),
                    "count": int(c.get("count") or 0),
                    "slug": c.get("slug") or "",
                }
            )
            time.sleep(0.05)
        if len(batch) < 100:
            break
        page += 1
        time.sleep(0.05)

    CATEGORY_CACHE.write_text(
        json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return out


def fetch_tags(*, refresh: bool = False) -> list[dict]:
    """All WP tags with English names, ordered by count desc (cached)."""
    if TAG_CACHE.exists() and not refresh:
        try:
            rows = json.loads(TAG_CACHE.read_text(encoding="utf-8"))
            if rows:
                return rows
        except Exception:
            pass

    out: list[dict] = []
    page = 1
    while True:
        qs = urllib.parse.urlencode(
            {
                "per_page": 100,
                "page": page,
                "orderby": "count",
                "order": "desc",
                "_fields": "id,name,count,slug",
            }
        )
        try:
            raw = http_get(f"{WP_TAGS}?{qs}", timeout=45)
        except Exception as e:
            print(f"tags fail page {page}: {e}", file=sys.stderr)
            break
        batch = json.loads(raw.decode())
        if not batch:
            break
        for t in batch:
            name_fa = strip_html(t.get("name") or "")
            if not name_fa:
                continue
            out.append(
                {
                    "id": int(t["id"]),
                    "name_fa": name_fa,
                    "name_en": tag_label_en(name_fa, fallback=translate_fa(name_fa)),
                    "count": int(t.get("count") or 0),
                    "slug": t.get("slug") or "",
                }
            )
            if name_fa not in TAG_EN:
                time.sleep(0.04)
        if len(batch) < 100:
            break
        page += 1
        time.sleep(0.05)

    out.sort(key=lambda x: (-x.get("count", 0), x.get("name_en") or ""))
    TAG_CACHE.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    return out


def enrich(posts: list[dict], *, workers: int = 10, priority: bool = True) -> list[dict]:
    """Fetch post HTML + translate titles. Uses disk cache + parallel early-exit scrapes."""
    from concurrent.futures import ThreadPoolExecutor, as_completed

    if priority:
        _live_enrich.set()
    try:
        return _enrich_inner(posts, workers=workers)
    finally:
        if priority:
            _live_enrich.clear()


def _enrich_inner(posts: list[dict], *, workers: int = 10) -> list[dict]:
    from concurrent.futures import ThreadPoolExecutor, as_completed

    # One disk read for the batch (avoid N× lock+load under threads).
    with _enrich_lock:
        disk = _load_enrich_cache()
    now = time.time()
    hot: dict[str, dict] = {}
    for p in posts:
        key = str(p.get("id") or "")
        if not key:
            continue
        row = disk.get(key)
        if not isinstance(row, dict) or not row.get("mp4"):
            continue
        ts = float(row.get("ts") or 0)
        if ts and (now - ts) > ENRICH_TTL_S:
            continue
        hot[key] = row

    def _one(idx: int, p: dict) -> tuple[int, dict | None]:
        try:
            cached = hot.get(str(p.get("id") or ""))
            if cached:
                title_fa = p.get("title_fa") or cached.get("title_fa") or "untitled"
                mp4 = cached.get("mp4")
                # Always recompute editorial title (CDN stem keeps series consistent).
                title_en = editorial_title(title_fa, mp4=mp4)
                row = {
                    "id": p.get("id"),
                    "date": p.get("date") or cached.get("date"),
                    "datetime": p.get("datetime") or cached.get("datetime"),
                    "title_fa": title_fa,
                    "title_en": title_en,
                    "mp4": mp4,
                    "page": p.get("page") or cached.get("page"),
                }
                print(
                    f"[{idx}/{len(posts)}] cache {row['date']} {(row['title_en'] or '')[:70]}",
                    file=sys.stderr,
                )
                return idx, row

            with _scrape_sema:
                html = http_get_html_for_mp4(p["page"])
            title_fa = p.get("title_fa") or extract_title(html) or "untitled"
            mp4 = extract_mp4(html)
            title_en = editorial_title(title_fa, mp4=mp4)
            row = {
                "id": p.get("id"),
                "date": p["date"],
                "datetime": p["datetime"],
                "title_fa": title_fa,
                "title_en": title_en,
                "mp4": mp4,
                "page": p["page"],
            }
            print(
                f"[{idx}/{len(posts)}] {p['date']} {(title_en or title_fa)[:70]}",
                file=sys.stderr,
            )
            return idx, row
        except Exception as e:
            print(f"[{idx}/{len(posts)}] fail {p.get('page')}: {e}", file=sys.stderr)
            return idx, None

    if not posts:
        return []
    n = min(workers, len(posts))
    by_idx: dict[int, dict] = {}
    with ThreadPoolExecutor(max_workers=n) as pool:
        futs = [pool.submit(_one, i, p) for i, p in enumerate(posts, 1)]
        for fut in as_completed(futs):
            idx, row = fut.result()
            if row is not None:
                by_idx[idx] = row
    rows = [by_idx[i] for i in sorted(by_idx)]
    _cache_put_many(rows)
    return rows


def rows_titles_only(posts: list[dict]) -> list[dict]:
    """Instant rows (glossary titles, no mp4) for progressive Telegram replies."""
    out: list[dict] = []
    for p in posts:
        title_fa = p.get("title_fa") or "untitled"
        cached = _cache_get(p.get("id"))
        out.append(
            {
                "id": p.get("id"),
                "date": p.get("date"),
                "datetime": p.get("datetime"),
                "title_fa": title_fa,
                "title_en": (cached or {}).get("title_en") or translate_fa(title_fa),
                "mp4": (cached or {}).get("mp4"),
                "page": p.get("page"),
            }
        )
    return out


def prefetch_latest_page(
    page: int,
    *,
    tag_id: int | None = None,
    category_id: int | None = None,
) -> None:
    """Warm enrich cache for a page in a background thread (deduped)."""
    key = f"{tag_id or 0}:{category_id or 0}:{page}"
    with _prefetch_lock:
        if key in _prefetch_inflight:
            return
        _prefetch_inflight.add(key)

    def _run() -> None:
        try:
            # Don't compete with a live user fetch.
            if _live_enrich.is_set():
                return
            posts, _ = fetch_latest_posts(
                10, page=page, tag_id=tag_id, category_id=category_id
            )
            if posts and not _live_enrich.is_set():
                enrich(posts, priority=False)
        except Exception as e:
            print(f"prefetch fail {key}: {e}", file=sys.stderr)
        finally:
            with _prefetch_lock:
                _prefetch_inflight.discard(key)

    __import__("threading").Thread(target=_run, daemon=True).start()


def filter_hours(rows: list[dict], hours: float | None) -> list[dict]:
    if hours is None:
        return rows
    cutoff = datetime.now(timezone.utc) - timedelta(hours=hours)
    kept = []
    for r in rows:
        dt_s = r.get("datetime") or ""
        if not dt_s:
            kept.append(r)
            continue
        try:
            # WP local date without Z; treat as naive → assume site local ~UTC+3.5,
            # but for filtering compare as naive local vs utc-ish is fuzzy.
            # Prefer: parse as local naive and compare to now naive.
            dt = datetime.fromisoformat(dt_s)
            if dt.tzinfo is None:
                # compare against local now
                if dt >= datetime.now() - timedelta(hours=hours):
                    kept.append(r)
            else:
                if dt.astimezone(timezone.utc) >= cutoff:
                    kept.append(r)
        except Exception:
            kept.append(r)
    return kept


def print_table(rows: list[dict]) -> None:
    print("| Date | English title | Link |")
    print("|---|---|---|")
    for r in rows:
        if not r.get("mp4"):
            title = (r.get("title_en") or r.get("title_fa") or "").replace("|", "/")
            print(f"| {r.get('date','')} | {title} | (no video) |")
            continue
        title = (r.get("title_en") or r.get("title_fa") or "").replace("|", "/")
        print(f"| {r['date']} | {title} | {proxy_url(r['mp4'])} |")


def ensure_proxy(port: int = PORT) -> None:
    if proxy_up(port=port):
        return
    # Start detached serve
    subprocess.Popen(
        [sys.executable, str(SCRIPT), "serve", "--port", str(port)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    for _ in range(20):
        time.sleep(0.25)
        if proxy_up(port=port):
            print(f"started proxy on :{port}", file=sys.stderr)
            return
    print(
        f"warning: proxy not up on :{port}; links need: python {SCRIPT.name} serve",
        file=sys.stderr,
    )


def cmd_latest(args):
    # Over-fetch a bit when filtering by hours
    fetch_n = args.limit
    if args.hours is not None:
        fetch_n = max(args.limit, min(200, args.limit * 3))
    posts: list[dict] = []
    page = 1
    while len(posts) < fetch_n:
        batch, total_pages = fetch_latest_posts(
            min(100, fetch_n - len(posts)), page=page
        )
        if total_pages < 0:
            print("wp api unreachable", file=sys.stderr)
            break
        if not batch:
            break
        posts.extend(batch)
        if page >= total_pages:
            break
        page += 1
        time.sleep(0.05)
    rows = enrich(posts)
    rows = filter_hours(rows, args.hours)
    rows = rows[: args.limit]
    if not args.no_proxy:
        ensure_proxy(args.port)
    print_table(rows)


def cmd_serve(args):
    serve(HOST, args.port)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("latest", help="newest site videos with proxy mp4 links")
    p.add_argument("--limit", type=int, default=20, help="max videos (default 20)")
    p.add_argument(
        "--hours",
        type=float,
        default=None,
        help="only posts newer than N hours",
    )
    p.add_argument("--port", type=int, default=PORT)
    p.add_argument(
        "--no-proxy",
        action="store_true",
        help="do not auto-start referer proxy",
    )
    p.set_defaults(func=cmd_latest)

    s = sub.add_parser("serve", help="run local referer proxy")
    s.add_argument("--port", type=int, default=PORT)
    s.set_defaults(func=cmd_serve)

    args = ap.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
