#!/usr/bin/env python3
"""Shared TakTube helpers: fetch, translate, mp4 extract, referer proxy."""

from __future__ import annotations

import json
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from html import unescape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)
REFERER = "https://www.taktube.net/"
# CDN host → Referer required for hotlink unlock
REFERER_BY_HOST = {
    "takcdn.com": "https://www.taktube.net/",
    "videooplayer.xyz": "https://www.canlitvnews3.xyz/",
    "canlitvnews": "https://www.canlitvnews3.xyz/",
}
HOST = "127.0.0.1"
PORT = 8765


def referer_for(url: str) -> str:
    """Pick upstream Referer from CDN host (TakTube / Doeda / etc.)."""
    host = (urllib.parse.urlparse(url).hostname or "").lower()
    for needle, ref in REFERER_BY_HOST.items():
        if needle in host:
            return ref
    return REFERER


def http_get(url: str, referer: str | None = None, timeout: int = 60) -> bytes:
    headers = {"User-Agent": UA}
    if referer:
        headers["Referer"] = referer
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def http_get_html_for_mp4(
    url: str,
    *,
    referer: str | None = None,
    timeout: int = 12,
    max_bytes: int = 65536,
    chunk_size: int = 8192,
) -> str:
    """Stream HTML until an mp4 URL appears (or caps), then stop reading.

    TakTube puts contentURL ~40KB in; avoids waiting on the rest of the page.
    """
    headers = {"User-Agent": UA}
    if referer:
        headers["Referer"] = referer
    req = urllib.request.Request(url, headers=headers)
    buf = bytearray()
    with urllib.request.urlopen(req, timeout=timeout) as r:
        while len(buf) < max_bytes:
            chunk = r.read(chunk_size)
            if not chunk:
                break
            buf.extend(chunk)
            # cheap precheck before decode
            if b".mp4" in buf or b"contentURL" in buf:
                text = buf.decode("utf-8", "ignore")
                if extract_mp4(text):
                    return text
    return buf.decode("utf-8", "ignore")


_PERSIAN_RE = re.compile(r"[\u0600-\u06FF]")

# --- Persian ordinals / numbers (compound forms first) ---------------------
_ORD_ONES = [
    ("یکم", 1),
    ("اول", 1),
    ("دوم", 2),
    ("سوم", 3),
    ("چهارم", 4),
    ("پنجم", 5),
    ("ششم", 6),
    ("هفتم", 7),
    ("هشتم", 8),
    ("نهم", 9),
]
_ORD_TEENS = [
    ("یازدهم", 11),
    ("دوازدهم", 12),
    ("سیزدهم", 13),
    ("چهاردهم", 14),
    ("پانزدهم", 15),
    ("شانزدهم", 16),
    ("هفدهم", 17),
    ("هجدهم", 18),
    ("نوزدهم", 19),
    ("دهم", 10),
]
_ORD_TENS = [
    ("نود", 90),
    ("هشتاد", 80),
    ("هفتاد", 70),
    ("شصت", 60),
    ("پنجاه", 50),
    ("چهل", 40),
    ("سی", 30),
    ("بیست", 20),
]
# Round tens as ordinals: بیستم، سی‌ام، چهلم، …
_ORD_TENS_ROUND = [
    ("نودم", 90),
    ("هشتادم", 80),
    ("هفتادم", 70),
    ("شصتم", 60),
    ("پنجاهم", 50),
    ("چهلم", 40),
    ("سی ام", 30),
    ("سی‌ام", 30),
    ("سیام", 30),
    ("بیستم", 20),
]

# Common TakTube title tokens — local FA→EN that never needs the network.
_FA_GLOSSARY: list[tuple[str, str]] = [
    ("اندام نمایی", "figure showcase"),
    ("بدن نمایی", "body showcase"),
    ("فیلم مخفی", "hidden camera"),
    ("خودارضایی", "masturbation"),
    ("اتاق خواب", "bedroom"),
    ("دوست دختر", "girlfriend"),
    ("همخوابی", "sex"),
    ("سکس زوج", "couple sex"),
    ("کلیپ سکس", "sex clip"),
    ("مجموعه کلیپ", "clip collection"),
    ("مجموعه", "collection"),
    ("کلیپ", "clip"),
    ("وطنی", "homemade"),
    ("ایرانی", "iranian"),
    ("دلبری", "flirting"),
    ("سکسی", "sexy"),
    ("سکس", "sex"),
    ("هورنی", "horny"),
    ("حشری", "horny"),
    ("هات", "hot"),
    ("خوشگل", "pretty"),
    ("زیبا", "beautiful"),
    ("ناز", "cute"),
    ("تپل", "chubby"),
    ("لاغر", "skinny"),
    ("میلف", "milf"),
    ("نوجوان", "teen"),
    ("دختر", "girl"),
    ("دخی", "girl"),
    ("خانم", "woman"),
    ("زن", "woman"),
    ("مرد", "man"),
    ("زوجه", "couple"),
    ("زوج", "couple"),
    ("پارتنر", "partner"),
    ("همسر", "spouse"),
    ("پارت", "part"),
    ("قسمت", "part"),
    ("ساک زدن", "blowjob"),
    ("ساک", "blowjob"),
    ("داگی", "doggy"),
    ("از پشت", "from behind"),
    ("از جلو", "missionary"),
    ("کیر سواری", "cowgirl"),
    ("جلق", "handjob"),
    ("لخت", "nude"),
    ("حمام", "bathroom"),
    ("تو ", "in "),
    ("با ", "with "),
    ("از ", "from "),
    ("و ", "and "),
]

# CDN filename stems → stable series titles (parts share one name).
_CDN_STEM_EN: dict[str, str] = {
    "AndamNamaeiDokhtarSexyHot": "Figure Showcase Hot Girl",
    "AndamNamaeiDokhtarSexy": "Figure Showcase Sexy Girl",
    "AndamNamaeiDokhiSexy": "Figure Showcase Sexy Girl",
    "AndamNamaeiDokhtarKhoshgeloNaz": "Figure Showcase Pretty Cute Girl",
    "DelbariDokhiSexy": "Flirting Sexy Girl",
    "DelbariVaAndamNamaei": "Flirting Figure Showcase",
    "SexBaZanTopol": "Homemade Chubby Couple Sex",
    "KhoderzaeiOtaghKhab": "Hidden Camera Bedroom",
    "Khoderzaei-OtaghKhab": "Hidden Camera Bedroom",
}

# CamelCase / latin tokens seen in takcdn filenames.
_CDN_TOKEN_EN: dict[str, str] = {
    "AndamNamaei": "Figure Showcase",
    "Andam": "Figure",
    "Namaei": "Showcase",
    "Dokhtar": "Girl",
    "Dokhi": "Girl",
    "Delbari": "Flirting",
    "Sexy": "Sexy",
    "Hot": "Hot",
    "Horny": "Horny",
    "Khoshgel": "Pretty",
    "Naz": "Cute",
    "Topol": "Chubby",
    "Zan": "Woman",
    "Sex": "Sex",
    "Ba": "With",
    "Khoderzaei": "Hidden Camera",
    "OtaghKhab": "Bedroom",
    "Jalgh": "Masturbation",
    "Sak": "Blowjob",
}


def has_persian(text: str) -> bool:
    return bool(_PERSIAN_RE.search(text or ""))


def _replace_persian_numbers(text: str) -> str:
    """Convert Persian ordinal/number phrases to Arabic digits (longest first)."""
    out = text
    out = out.replace("\u200c", " ")
    out = re.sub(r"\s+", " ", out)

    for ten_w, ten_n in _ORD_TENS:
        for one_w, one_n in _ORD_ONES:
            for conj in (f"{ten_w} و {one_w}", f"{ten_w}و{one_w}", f"{ten_w} و{one_w}"):
                if conj in out:
                    out = out.replace(conj, str(ten_n + one_n))

    for w, n in _ORD_TENS_ROUND:
        out = out.replace(w, str(n))
    for w, n in _ORD_TEENS:
        out = out.replace(w, str(n))
    for w, n in _ORD_ONES:
        out = out.replace(w, str(n))

    def _bare_tens(m: re.Match) -> str:
        word = m.group(2)
        for ten_w, ten_n in _ORD_TENS:
            if word == ten_w:
                return f"{m.group(1)}{ten_n}"
        return m.group(0)

    out = re.sub(
        r"(?i)(part\s+|پارت\s+|قسمت\s+)(نود|هشتاد|هفتاد|شصت|پنجاه|چهل|سی|بیست)\b",
        _bare_tens,
        out,
    )
    for ten_w, ten_n in _ORD_TENS:
        out = re.sub(rf"(?<!\w){re.escape(ten_w)}(?!\w)", str(ten_n), out)
    return out


def _split_camel(stem: str) -> list[str]:
    known = sorted(_CDN_TOKEN_EN.keys(), key=len, reverse=True)
    parts: list[str] = []
    i = 0
    s = stem
    while i < len(s):
        matched = False
        for k in known:
            if s.startswith(k, i):
                parts.append(k)
                i += len(k)
                matched = True
                break
        if matched:
            continue
        m = re.match(r"[A-Z][a-z0-9]*|[A-Z]+(?![a-z])|[a-z0-9]+", s[i:])
        if not m:
            parts.append(s[i:])
            break
        parts.append(m.group(0))
        i += len(m.group(0))
    return parts


def _cdn_series_title(mp4: str | None) -> tuple[str | None, int | None]:
    """Return (series_title, part_num) from takcdn filename when possible."""
    if not mp4:
        return None, None
    name = urllib.parse.unquote(mp4.split("?")[0].rstrip("/").split("/")[-1])
    name = re.sub(r"\.mp4$", "", name, flags=re.I)
    part: int | None = None
    m = re.match(r"^(.+)-(\d+)$", name)
    if m:
        stem, part = m.group(1), int(m.group(2))
    else:
        stem = name
    if stem in _CDN_STEM_EN:
        return _CDN_STEM_EN[stem], part
    for k, v in sorted(_CDN_STEM_EN.items(), key=lambda kv: len(kv[0]), reverse=True):
        if stem.startswith(k) or k.startswith(stem):
            return v, part
    tokens = _split_camel(stem)
    words: list[str] = []
    for t in tokens:
        if t in _CDN_TOKEN_EN:
            words.append(_CDN_TOKEN_EN[t])
        elif t.isalpha() and t[0].isupper():
            words.append(t)
    if not words:
        return None, part
    cleaned: list[str] = []
    for w in words:
        if cleaned and cleaned[-1].lower() == w.lower():
            continue
        cleaned.append(w)
    return " ".join(cleaned), part


def _normalize_editorial(text: str, part: int | None = None) -> str:
    """Stable tube-style English: one trailing part N, no MT ordinal junk."""
    out = (text or "").strip()
    out = out.replace("\u200c", " ")
    out = re.sub(r"\s+", " ", out).strip(" -_|,.")
    out = re.sub(r"(?i)\b(the|a|an|of|for|'s)\b", " ", out)
    nums = [int(m.group(1)) for m in re.finditer(r"(?i)\b(\d+)(?:st|nd|rd|th)?\b", out)]
    out = re.sub(r"(?i)\b\d+(?:st|nd|rd|th)\b", " ", out)
    out = re.sub(r"(?i)\bpart\s+\d+\b", " ", out)
    out = re.sub(
        r"(?i)\b(first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth|"
        r"eleventh|twelfth|thirteenth|fourteenth|fifteenth|sixteenth|"
        r"seventeenth|eighteenth|nineteenth|twentieth)\b",
        " ",
        out,
    )
    out = re.sub(r"(?i)\bhot\s+party\b", "hot", out)
    out = re.sub(r"(?i)\bparty\b", " ", out)
    out = re.sub(r"\s+", " ", out).strip(" -_|")
    words = [w for w in out.split(" ") if w]
    head, body, tail_adj = [], [], []
    for w in words:
        wl = w.lower()
        if wl in {
            "figure", "showcase", "body", "flirting", "hidden", "camera",
            "clip", "collection", "masturbation", "blowjob",
        }:
            head.append(w.capitalize())
        elif wl in {"girl", "woman", "couple", "partner", "milf", "teen", "spouse"}:
            body.append(w.capitalize())
        elif wl in {
            "sexy", "hot", "horny", "pretty", "cute", "beautiful",
            "chubby", "skinny", "nude", "homemade", "iranian", "sex",
        }:
            tail_adj.append(w.capitalize())
        else:
            body.append(w.capitalize() if w.islower() else w)
    ordered = head + body + tail_adj
    seen, final = set(), []
    for w in ordered:
        k = w.lower()
        if k in seen:
            continue
        seen.add(k)
        final.append(w)
    title = " ".join(final).strip()
    use_part = part if part is not None else (nums[-1] if nums else None)
    if use_part is not None:
        title = re.sub(r"(?i)\s*part\s+\d+\s*$", "", title).strip()
        title = f"{title} part {use_part}".strip()
    if title and title[0].islower():
        title = title[0].upper() + title[1:]
    return title or "Untitled"


def translate_fa_glossary(text: str) -> str:
    """Offline FA→EN for TakTube titles (ordinals + phrase glossary)."""
    out = (text or "").strip()
    if not out:
        return out
    out = _replace_persian_numbers(out)
    for fa, en in sorted(_FA_GLOSSARY, key=lambda x: len(x[0]), reverse=True):
        out = out.replace(fa, en)
    return re.sub(r"\s+", " ", out).strip(" -_|")


def _google_translate(text: str, timeout: int = 10) -> str | None:
    q = urllib.parse.urlencode(
        {"client": "gtx", "sl": "fa", "tl": "en", "dt": "t", "q": text}
    )
    raw = http_get(
        "https://translate.googleapis.com/translate_a/single?" + q,
        timeout=timeout,
    )
    arr = json.loads(raw.decode())
    en = "".join(part[0] for part in arr[0] if part and part[0]).strip()
    return en or None


_WORD_EN_CACHE: dict[str, str] = {}


def _translate_unknown_tokens(text: str) -> str:
    """Translate only leftover Persian tokens (never the full sentence)."""
    out = text
    tokens = re.findall(r"[\u0600-\u06FF]+", out)
    for tok in sorted(set(tokens), key=len, reverse=True):
        if tok in _WORD_EN_CACHE:
            en = _WORD_EN_CACHE[tok]
        else:
            en = None
            try:
                en = _google_translate(tok, timeout=6)
            except Exception:
                en = None
            if not en or has_persian(en):
                en = tok
            _WORD_EN_CACHE[tok] = en
        if en and not has_persian(en):
            out = out.replace(tok, f" {en} ")
    return re.sub(r"\s+", " ", out).strip()


def editorial_title(title_fa: str, mp4: str | None = None) -> str:
    """Tube-style English title — consistent across series parts, not literal MT.

    Prefer CDN series stem (same name for part 13/14), else offline glossary.
    Never uses full-sentence Google Translate.
    """
    fa = (title_fa or "").strip()
    series, part = _cdn_series_title(mp4)
    if series:
        # Keep curated stem wording stable — only append part N.
        if part is not None:
            return f"{series} part {part}"
        return series

    fa_nums = _replace_persian_numbers(fa)
    part_fa = None
    m = re.search(r"(?i)(?:part|پارت|قسمت)\s*(\d+)", fa_nums)
    if m:
        part_fa = int(m.group(1))
    else:
        m2 = re.search(r"(\d+)\s*$", fa_nums)
        if m2:
            part_fa = int(m2.group(1))

    glossed = translate_fa_glossary(fa)
    if has_persian(glossed):
        glossed = _translate_unknown_tokens(glossed)
    if has_persian(glossed):
        glossed = _PERSIAN_RE.sub(" ", glossed)
    return _normalize_editorial(glossed, part_fa)


def translate_fa(text: str, *, prefer_google: bool = False, mp4: str | None = None) -> str:
    """English title for a Persian TakTube title. Editorial, never Persian script.

    ``prefer_google`` ignored — full-sentence MT made series names inconsistent.
    """
    _ = prefer_google
    return editorial_title(text, mp4=mp4)



def extract_mp4(html: str) -> str | None:
    for pat in [
        r'<source[^>]+src=["\'](https?://[^"\']+\.mp4[^"\']*)["\']',
        r'<video[^>]+src=["\'](https?://[^"\']+\.mp4[^"\']*)["\']',
        r'(https?://[^"\'\s<>]*takcdn\.com[^"\'\s<>]*\.mp4)',
        r'(https?://[^"\'\s<>]+\.mp4)',
    ]:
        m = re.search(pat, html, re.I)
        if m:
            return unescape(m.group(1))
    return None


def extract_title(html: str) -> str | None:
    m = re.search(r"<title>([^<]+)</title>", html, re.I)
    if not m:
        return None
    return re.sub(r"\s*[-|].*$", "", unescape(m.group(1))).strip()


def extract_date(html: str, fallback: str = "") -> str:
    for pat in [
        r'<time[^>]+datetime=["\']([^"\']+)["\']',
        r'property=["\']article:published_time["\'][^>]+content=["\']([^"\']+)["\']',
        r'content=["\']([^"\']+)["\'][^>]+property=["\']article:published_time["\']',
        r'"datePublished"\s*:\s*"([^"]+)"',
    ]:
        m = re.search(pat, html, re.I)
        if m:
            return m.group(1)[:10]
    return fallback[:10] if fallback else ""


def is_quick_tunnel_base(base: str | None) -> bool:
    """True for a real trycloudflare quick-tunnel host (not api.trycloudflare.com)."""
    if not base:
        return False
    host = (urllib.parse.urlparse(base.strip()).hostname or "").lower()
    if not host.endswith(".trycloudflare.com"):
        return False
    left = host[: -len(".trycloudflare.com")]
    return bool(left) and "-" in left and left not in ("api", "www")


def proxy_public_base() -> str | None:
    """Optional public base for phone/Telegram, e.g. https://xxxx.trycloudflare.com"""
    import os

    base = (os.environ.get("TAKTUBE_PROXY_BASE") or "").strip().rstrip("/")
    if base and "trycloudflare.com" in base and not is_quick_tunnel_base(base):
        return None
    return base or None


def _resolve_a(host: str) -> str | None:
    """Resolve A record via 1.1.1.1 (local DNS often fails on VPN)."""
    import subprocess

    for dns in ("1.1.1.1", "8.8.8.8"):
        try:
            out = subprocess.run(
                ["dig", "+short", f"@{dns}", host, "A"],
                capture_output=True,
                text=True,
                timeout=4,
            ).stdout
        except Exception:
            continue
        for line in out.splitlines():
            line = line.strip()
            if line.count(".") == 3 and all(p.isdigit() for p in line.split(".")):
                return line
    return None


def public_proxy_ok(base: str | None = None, timeout: int = 8) -> bool:
    """True if public tunnel base serves our /health."""
    import subprocess

    base = (base or proxy_public_base() or "").rstrip("/")
    if not base.startswith("http"):
        return False
    host = urllib.parse.urlparse(base).hostname or ""
    ip = _resolve_a(host) if host else None
    cmd = ["curl", "-sS", "-m", str(int(timeout)), "-A", UA]
    if ip and host:
        cmd += ["--resolve", f"{host}:443:{ip}"]
    cmd.append(f"{base}/health")
    try:
        body = subprocess.run(
            cmd, capture_output=True, text=True, timeout=timeout + 2
        ).stdout
        return "referer proxy ok" in body
    except Exception:
        return False


def ensure_public_proxy(timeout_s: float = 45.0) -> str | None:
    """Ensure local proxy + public Cloudflare tunnel; refresh TAKTUBE_PROXY_BASE.

    Restarts the Cloudflare LaunchAgent when the public URL is offline.
    Never starts ngrok. Returns the public base URL, or None if only localhost.
    """
    import os
    import subprocess
    import time
    from pathlib import Path

    # Local proxy first
    if not proxy_up():
        app = Path.home() / "Library/Application Support/taktube-proxy/run.sh"
        if app.is_file():
            subprocess.Popen(
                ["/bin/bash", str(app)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        deadline = time.time() + 10
        while time.time() < deadline and not proxy_up():
            time.sleep(0.25)

    env_path = Path(__file__).resolve().parent / ".env"
    # Also accept App Support bot cwd missing .env — Random/.env is canonical
    if not env_path.is_file():
        env_path = Path(
            "/Users/szmachynski/Documents/GitHub/Personal/Random/.env"
        )

    def _read_base() -> str | None:
        if not env_path.is_file():
            return (os.environ.get("TAKTUBE_PROXY_BASE") or "").strip().rstrip("/") or None
        for line in env_path.read_text(encoding="utf-8").splitlines():
            if line.startswith("TAKTUBE_PROXY_BASE="):
                v = line.split("=", 1)[1].strip().strip('"').strip("'").rstrip("/")
                if v:
                    os.environ["TAKTUBE_PROXY_BASE"] = v
                    return v
        return (os.environ.get("TAKTUBE_PROXY_BASE") or "").strip().rstrip("/") or None

    base = _read_base()
    if base and not is_quick_tunnel_base(base):
        base = None
    if base and public_proxy_ok(base):
        return base

    # VPN/DNS on this Mac can fail trycloudflare lookups even when the tunnel
    # is live. Do not rotate the hostname if cloudflared is already running.
    try:
        alive = False
        try:
            for line in subprocess.run(
                ["ps", "-axo", "pid=,args="],
                capture_output=True,
                text=True,
                timeout=3,
            ).stdout.splitlines():
                parts = line.split(None, 1)
                if parts and parts[-1].startswith("/opt/homebrew/bin/cloudflared "):
                    alive = True
                    break
        except Exception:
            alive = False
    except Exception:
        alive = False
    if alive:
        if base and is_quick_tunnel_base(base):
            return base
        return None

    # Start the dedicated cloudflared LaunchAgent only if the binary is gone.
    # Never kickstart the watcher job — that used to kill the tunnel child.
    label = f"gui/{os.getuid()}/com.personal.taktube-cloudflared"
    try:
        subprocess.run(
            ["launchctl", "kickstart", "-k", label],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=10,
        )
    except Exception:
        watch = Path.home() / "Library/Application Support/taktube-cf/run.sh"
        if watch.is_file():
            subprocess.Popen(
                ["/bin/bash", str(watch)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )

    deadline = time.time() + timeout_s
    while time.time() < deadline:
        time.sleep(1.5)
        base = _read_base()
        if base and public_proxy_ok(base):
            return base
        # Also accept freshly advertised local ngrok API URL
        try:
            raw = urllib.request.urlopen(
                "http://127.0.0.1:4040/api/tunnels", timeout=2
            ).read()
            data = json.loads(raw)
            for t in data.get("tunnels") or []:
                url = (t.get("public_url") or "").rstrip("/")
                if url.startswith("https://") and public_proxy_ok(url):
                    os.environ["TAKTUBE_PROXY_BASE"] = url
                    if env_path.is_file():
                        lines = env_path.read_text(encoding="utf-8").splitlines()
                        out, found = [], False
                        for line in lines:
                            if line.startswith("TAKTUBE_PROXY_BASE="):
                                out.append(f"TAKTUBE_PROXY_BASE={url}")
                                found = True
                            else:
                                out.append(line)
                        if not found:
                            out += ["", f"TAKTUBE_PROXY_BASE={url}"]
                        env_path.write_text("\n".join(out) + "\n", encoding="utf-8")
                    return url
        except Exception:
            pass
    return _read_base()


def proxy_url(mp4: str, host: str = HOST, port: int = PORT) -> str:
    path = f"/v?u={urllib.parse.quote(mp4, safe='')}"
    base = proxy_public_base()
    if base:
        return f"{base}{path}"
    return f"http://{host}:{port}{path}"


def fetch_via_ranges(
    url: str, start: int | None, end: int | None
) -> tuple[int, dict, bytes]:
    headers = {"User-Agent": UA, "Referer": referer_for(url)}
    if start is not None:
        if end is not None:
            headers["Range"] = f"bytes={start}-{end}"
        else:
            headers["Range"] = f"bytes={start}-"
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            body = r.read()
            hdrs = {k.lower(): v for k, v in r.headers.items()}
            return r.status, hdrs, body
    except urllib.error.HTTPError as e:
        body = e.read()
        hdrs = {k.lower(): v for k, v in e.headers.items()}
        return e.code, hdrs, body


def probe_size(url: str) -> int | None:
    code, hdrs, _ = fetch_via_ranges(url, 0, 0)
    cr = hdrs.get("content-range", "")
    m = re.search(r"/(\d+)$", cr)
    if m:
        return int(m.group(1))
    if code == 200 and hdrs.get("content-length"):
        return int(hdrs["content-length"])
    return None


def cdn_filename(url: str) -> str:
    name = urllib.parse.unquote(url.split("?")[0].rstrip("/").split("/")[-1])
    return name or "?"


def _mvhd_seconds(data: bytes) -> float | None:
    i = 0
    while True:
        j = data.find(b"mvhd", i)
        if j < 0 or j + 28 > len(data):
            return None
        ver = data[j + 4]
        if ver == 0:
            timescale = int.from_bytes(data[j + 16 : j + 20], "big")
            duration = int.from_bytes(data[j + 20 : j + 24], "big")
        elif ver == 1 and j + 36 <= len(data):
            timescale = int.from_bytes(data[j + 24 : j + 28], "big")
            duration = int.from_bytes(data[j + 28 : j + 36], "big")
        else:
            i = j + 4
            continue
        if timescale > 0 and duration > 0:
            return duration / timescale
        i = j + 4


_dur_lock = threading.Lock()
_dur_cache: dict[str, float | None] = {}


def _read_range_capped(url: str, start: int, end: int, timeout: int = 20) -> bytes:
    want = max(0, end - start + 1)
    headers = {
        "User-Agent": UA,
        "Referer": referer_for(url),
        "Range": f"bytes={start}-{end}",
    }
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read(want)
    except urllib.error.HTTPError as e:
        return e.read(want)


def probe_duration_seconds(url: str) -> float | None:
    with _dur_lock:
        if url in _dur_cache:
            return _dur_cache[url]
    head = _read_range_capped(url, 0, 1024 * 1024 - 1)
    sec = _mvhd_seconds(head)
    if sec is None:
        total = probe_size(url)
        if total and total > 1024 * 1024:
            start = max(0, total - 2 * 1024 * 1024)
            tail = _read_range_capped(url, start, total - 1)
            sec = _mvhd_seconds(tail)
    with _dur_lock:
        _dur_cache[url] = sec
    return sec


_PLAYER_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover"/>
<title>video</title>
<style>
html,body{margin:0;background:#000;height:100%;}
video{width:100%;height:100%;object-fit:contain;background:#000;}
</style>
</head>
<body>
<video controls autoplay playsinline src="__SRC__"></video>
</body>
</html>
"""


class ProxyHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, HEAD, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Range")
        self.send_header("Access-Control-Expose-Headers", "Content-Length, Content-Range, Accept-Ranges")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_HEAD(self):
        self._serve(head_only=True)

    def do_GET(self):
        self._serve(head_only=False)

    def _cors(self) -> None:
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Expose-Headers", "Content-Length, Content-Range, Accept-Ranges")

    def _wants_html_player(self, qs: dict) -> bool:
        if (qs.get("raw") or [None])[0] in ("1", "true", "yes"):
            return False
        if self.headers.get("Range"):
            return False
        accept = (self.headers.get("Accept") or "").lower()
        ua = (self.headers.get("User-Agent") or "").lower()
        if "text/html" in accept or "telegram" in ua:
            return True
        return False

    def _serve(self, head_only: bool):
        try:
            self._serve_inner(head_only)
        except BrokenPipeError:
            return
        except Exception as e:
            sys.stderr.write(f"proxy error: {type(e).__name__}: {e}\n")
            try:
                self.send_error(500, "proxy error")
            except Exception:
                pass

    def _serve_inner(self, head_only: bool):
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path in ("/", "/health"):
            body = b"taktube referer proxy ok\n"
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if not head_only:
                self.wfile.write(body)
            return

        if parsed.path != "/v":
            self.send_error(404)
            return

        qs = urllib.parse.parse_qs(parsed.query)
        url = (qs.get("u") or [None])[0]
        if not url or not url.startswith("http"):
            self.send_error(400, "missing u=")
            return

        if self._wants_html_player(qs):
            # Safari / Telegram WebView show a blank page if a navigation
            # request (no Range) is answered with 206 + video/mp4.
            q = dict(urllib.parse.parse_qsl(parsed.query, keep_blank_values=True))
            q["raw"] = "1"
            src = "/v?" + urllib.parse.urlencode(q)
            body = _PLAYER_HTML.replace("__SRC__", src).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self._cors()
            self.end_headers()
            if not head_only:
                self.wfile.write(body)
            return

        req_range = self.headers.get("Range")
        start = end = None
        if req_range:
            m = re.match(r"bytes=(\d+)-(\d+)?", req_range.strip())
            if m:
                start = int(m.group(1))
                end = int(m.group(2)) if m.group(2) is not None else None

        total = probe_size(url)
        chunk = 1024 * 1024
        if start is None:
            start = 0
        if end is None:
            end = (total - 1) if total is not None else (start + chunk - 1)

        if head_only:
            self.send_response(200)
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Accept-Ranges", "bytes")
            if total is not None:
                self.send_header("Content-Length", str(total))
            self._cors()
            self.end_headers()
            return

        # 206 only when the client asked for a range. Unsolicited 206
        # makes iOS Safari / Telegram in-app browser render a blank page.
        use_206 = bool(req_range)
        self.send_response(206 if use_206 else 200)
        self.send_header("Content-Type", "video/mp4")
        self.send_header("Accept-Ranges", "bytes")
        length = end - start + 1
        self.send_header("Content-Length", str(length))
        if use_206 and total is not None:
            self.send_header("Content-Range", f"bytes {start}-{end}/{total}")
        self._cors()
        self.end_headers()

        pos = start
        while pos <= end:
            piece_end = min(pos + chunk - 1, end)
            try:
                code, hdrs, body = fetch_via_ranges(url, pos, piece_end)
            except Exception as e:
                sys.stderr.write(f"upstream fail at {pos}: {e}\n")
                break
            if code not in (200, 206) or not body:
                sys.stderr.write(f"bad upstream {code} at {pos}\n")
                break
            try:
                self.wfile.write(body)
            except BrokenPipeError:
                break
            pos = piece_end + 1


def serve(host: str = HOST, port: int = PORT) -> None:
    httpd = ThreadingHTTPServer((host, port), ProxyHandler)
    print(
        f"Serving on http://{host}:{port}/  (Referer proxy for takcdn/doeda)",
        flush=True,
    )
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nbye", flush=True)


def proxy_up(host: str = HOST, port: int = PORT) -> bool:
    try:
        http_get(f"http://{host}:{port}/health", timeout=2)
        return True
    except Exception:
        return False
