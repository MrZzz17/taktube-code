---
name: taktube-videos
description: >-
  List the latest videos from taktube.net with direct playable mp4 links
  (via local referer proxy) and English-translated titles. Use when the user
  asks for the latest, newest, or recent videos on TakTube / taktube.net /
  tak tube. Always returns proxy video links (never bare page URLs) and never
  re-discovers what the site is.
---

# TakTube Videos (latest)

Run the script at `~/Documents/GitHub/Personal/Random/taktube_videos.py`. It
pulls newest posts from the WordPress REST API, scrapes each post page for the
takcdn `.mp4`, translates Farsi titles to English, and prints a markdown table
of **localhost proxy links** (takcdn requires `Referer: https://www.taktube.net/`).

Related but separate: hairy-tag list lives in `taktube_hairy.py` / prior hairy
workflow — do **not** use that for “latest on the site”.

## Rules

- Never explain or re-discover what taktube.net is — go straight to the script.
- Always emit proxy links (`http://127.0.0.1:8765/v?u=...`), never TakTube page URLs as the Video/Link column.
- Always include English titles (script translates).
- Pipe the script’s markdown table to the user **verbatim** — do not rewrite rows.
- The script auto-starts the referer proxy if it is down. If links fail, run `serve` manually.

## Commands

```bash
cd ~/Documents/GitHub/Personal/Random

# newest N (default 20) — also ensures proxy is up
python3 taktube_videos.py latest --limit 20

# newest in the last N hours
python3 taktube_videos.py latest --hours 24 --limit 40

# run / restart referer proxy only
python3 taktube_videos.py serve
```

## Output

Markdown table columns:

`| Date | English title | Link |`

Posts with no embedded mp4 show `(no video)` in the Link column.

## Mapping user requests to commands

| User says | Command |
|---|---|
| "latest taktube" / "what's new on taktube" | `latest --limit 20` |
| "newest 40 taktube" | `latest --limit 40` |
| "taktube in the last N hours/days" | `latest --hours <N or N*24> --limit 50` |

## Telegram bot

Separate always-on bot (not this Cursor skill). `/latest` lists titles; tap a
number to have the bot download via referer and **send the file in Telegram**.
No public Cloudflare / trycloudflare URL.

```bash
cd ~/Documents/GitHub/Personal/Random
python3 taktube_telegram_bot.py
# or: bash scripts/automation/run_taktube_telegram_bot.sh
```

Token: `TAKTUBE_TELEGRAM_BOT_TOKEN` in `Random/.env` (do not use Fundstrat’s `TELEGRAM_BOT_TOKEN`).  
Open in Telegram: search `@Taktubepull_bot` → `/start` → `/latest` or `/tags`.
Files over Telegram’s 50 MB bot cap are saved to `~/Downloads/taktube-telegram`.

## Notes

- Shared proxy/helpers: `taktube_lib.py` (port **8765**).
- Hairy-only tag scrape remains `taktube_hairy.py list`.
- Adult content only; site labels are 18+.
