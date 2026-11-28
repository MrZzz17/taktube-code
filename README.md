# TakTube local tools

Source for review: WordPress listing, referer proxy, Telegram bot, and title glossary.

Secrets stay in `.env` (not in this repo). Copy `.env.example` locally.

Main files:
- `taktube_lib.py` — fetch, translate, mp4 extract, localhost referer proxy
- `taktube_videos.py` — latest listing CLI
- `taktube_telegram_bot.py` — Telegram pager / download bot
- `taktube_tag_glossary.py` — tag English labels
- `taktube_hairy.py` — hairy-tag listing only
- `.cursor/skills/taktube-videos/SKILL.md` — operator notes
