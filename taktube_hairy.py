#!/usr/bin/env python3
"""TakTube hairy-tag extractor + local referer proxy.

takcdn blocks hotlinks (no Referer) and often resets full GETs; ranged
requests with Referer: https://www.taktube.net/ work. This script:

  list   - scrape hairy tag, print markdown table with proxy links
  serve  - run localhost proxy that streams mp4s with the required Referer
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.parse
from pathlib import Path

from taktube_lib import (
    HOST,
    PORT,
    extract_date,
    extract_mp4,
    extract_title,
    http_get,
    proxy_url,
    serve,
    translate_fa,
)

TAG_PAGES = [
    "https://www.taktube.net/tag/%d8%af%d8%ae%d8%aa%d8%b1-%d9%be%d8%b4%d9%85%d8%a7%d9%84%d9%88-%d8%a7%db%8c%d8%b1%d8%a7%d9%86%db%8c/",
    "https://www.taktube.net/tag/%d8%af%d8%ae%d8%aa%d8%b1-%d9%be%d8%b4%d9%85%d8%a7%d9%84%d9%88-%d8%a7%db%8c%d8%b1%d8%a7%d9%86%db%8c/page/2/",
    "https://www.taktube.net/tag/%d8%af%d8%ae%d8%aa%d8%b1-%d9%be%d8%b4%d9%85%d8%a7%d9%84%d9%88-%d8%a7%db%8c%d8%b1%d8%a7%d9%86%db%8c/page/3/",
]
CACHE = Path(__file__).with_name(".taktube_hairy_cache.json")


def collect_posts() -> list[dict]:
    import re

    posts: list[dict] = []
    seen: set[str] = set()
    for page in TAG_PAGES:
        try:
            html = http_get(page).decode("utf-8", "ignore")
        except Exception as e:
            print(f"tag page fail: {page} ({e})", file=sys.stderr)
            continue
        for m in re.finditer(
            r'href="(https://www\.taktube\.net/(20\d{2})/(\d{2})/[^"]+/)"', html
        ):
            url = m.group(1).split("#")[0]
            if url in seen:
                continue
            seen.add(url)
            posts.append({"page": url, "year": m.group(2), "month": m.group(3)})
    return posts


def scrape(force: bool = False) -> list[dict]:
    if CACHE.exists() and not force:
        rows = json.loads(CACHE.read_text(encoding="utf-8"))
        if rows:
            return rows

    posts = collect_posts()
    rows: list[dict] = []
    for i, post in enumerate(posts, 1):
        try:
            html = http_get(post["page"]).decode("utf-8", "ignore")
            title_fa = extract_title(html) or urllib.parse.unquote(
                post["page"].rstrip("/").split("/")[-1]
            ).replace("-", " ")
            date = extract_date(html, f"{post['year']}-{post['month']}-01")
            mp4 = extract_mp4(html)
            title_en = translate_fa(title_fa)
            rows.append(
                {
                    "date": date,
                    "title_fa": title_fa,
                    "title_en": title_en,
                    "mp4": mp4,
                    "page": post["page"],
                }
            )
            print(f"[{i}/{len(posts)}] {date} {title_en[:70]}", file=sys.stderr)
            time.sleep(0.2)
        except Exception as e:
            print(f"[{i}] fail {e}", file=sys.stderr)
    CACHE.write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
    return rows


def print_table(rows: list[dict]) -> None:
    print("| Date | English title | Link |")
    print("|---|---|---|")
    for r in sorted(rows, key=lambda x: x.get("date") or "", reverse=True):
        if not r.get("mp4"):
            continue
        title = (r.get("title_en") or r.get("title_fa") or "").replace("|", "/")
        print(f"| {r['date']} | {title} | {proxy_url(r['mp4'])} |")


def cmd_list(args):
    rows = scrape(force=args.refresh)
    print_table(rows)
    print(
        f"\nProxy links need: python {Path(__file__).name} serve",
        file=sys.stderr,
    )


def cmd_serve(args):
    scrape(force=args.refresh)
    serve(HOST, args.port)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_list = sub.add_parser("list", help="print markdown table of hairy videos")
    p_list.add_argument("--refresh", action="store_true")
    p_list.set_defaults(func=cmd_list)

    p_serve = sub.add_parser("serve", help="run local referer proxy")
    p_serve.add_argument("--port", type=int, default=PORT)
    p_serve.add_argument("--refresh", action="store_true")
    p_serve.set_defaults(func=cmd_serve)

    args = ap.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
