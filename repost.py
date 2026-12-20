#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Telegram channel reposter.

Reads PUBLIC channels through their web preview (t.me/s/<name>), drops ad posts,
rewrites the caption (source channel IDs/links -> your channel) and publishes
the post to your own channel using a normal bot.

Only the Python standard library is used - nothing to install.
Works on Python 3.8+.

Usage:
    python repost.py              run forever (checks every N seconds)
    python repost.py --check      verify token / bot admin rights / sources
    python repost.py --dry-run    show what WOULD be posted, send nothing
    python repost.py --once       run a single cycle and exit
"""
import argparse
import datetime
import hashlib
import html
import io
import json
import logging
import os
import random
import re
import sys
import time
import urllib.error
import urllib.request
import uuid
from html.parser import HTMLParser

try:                                  # optional: used only to put your ID on photos
    from PIL import Image, ImageDraw, ImageFont
except Exception:                     # pragma: no cover
    Image = None

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")
MAX_UPLOAD = 49 * 1024 * 1024  # Bot API upload limit is 50 MB

DEFAULTS = {
    "bot_token": "",
    "target_channel": "",
    "sources": [],
    "check_every_seconds": 300,
    # Only the NEWEST post of each source is considered every time the program runs
    # (older ones are never copied). Source order is shuffled and posts are spaced out.
    "latest_only": True,
    "random_delay_seconds": [15, 60],   # random pause between two posts of one run
    "max_posts_per_run": 6,             # at most this many posts per round (0 = no limit)
    "interval_minutes": [30, 40],       # minimum gap between two posting rounds
    "utc_offset_minutes": 210,          # Iran time (UTC+3:30)
    "night_hours": [1, 6],              # from 01:00 until 05:59 ...
    "night_max_posts": 1,               # ... only this many posts per round ...
    "night_interval_minutes": [60, 70], # ... and one round per hour
    "watermark": True,                  # small ID in the corner of photos (never on videos)
    "watermark_text": "",               # empty = your channel ID
    "owner_id": 0,                      # filled automatically when you press Start in the bot
    "review_suspicious": True,          # send suspected ads to you with Send / Reject buttons
    "review_keyword_ads": False,        # also review posts with obvious betting words (noisy)
    "review_max_per_round": 3,
    # crisis mode: a sudden flood of posts (war, disaster ...)
    "crisis_interval_minutes": [10, 15],   # rounds are this far apart while it is on
    "crisis_posts_per_channel": 3,         # latest N new posts of every source (normally only 1)
    "crisis_max_posts": 15,                # at most this many posts per round
    "crisis_delay_seconds": [5, 15],       # pause between two posts
    "crisis_on_rate": 24,                  # auto-on: this many new posts (all sources) within 30 min ...
    "crisis_on_channels": 4,               # ... or this many sources with ...
    "crisis_channel_rate": 5,              # ... at least this many new posts each within 30 min
    "crisis_off_rate": 14,                 # auto-off: below this many per 30 min for 20 minutes
    "carry_over": True,                    # a good post that did not fit this round waits (max 2 h) for the next one
    "widen_max_layers": 4,                 # to reach the wanted post count: up to this many newest posts per source
    "widen_max_age_minutes": 60,           # ... but only posts younger than this (the newest one is always allowed)
    "manual_max_posts": 15,                # the highest number you can type in "manual" speed
    "crisis_max_hours": 8,                 # auto mode never stays on longer than this
    "report_time": [23, 30],               # daily report to the bot chat (Iran time)
    "initial_posts": 0,            # how many old posts to publish on the very first run
    "delay_between_posts": 3,
    "replacements": [],            # [["old text", "new text"], ...]
    "keep_mentions": [],           # @usernames that must NOT be replaced
    "add_footer": True,            # add your @channel at the end if it is missing
    "strip_all_links": False,      # True = remove every link, keep only the text
    "link_previews": False,
    "skip_forwarded": True,        # forwarded posts are never copied
    "skip_replies": True,
    "skip_invite_links": True,     # posts that contain t.me/+xxx or joinchat links
    # any of these pieces of text anywhere in the post => treated as an ad
    "ad_keywords": [
        "#تبلیغ", "#تبلیغات", "تبلیغات", "رزرو تبلیغ", "سفارش تبلیغ", "جهت تبلیغ",
        "#ad", "#ads", "sponsored", "#sponsored", "advertisement",
        "شرط بندی", "شرط‌بندی", "شرطبندی", "شرط بند", "کازینو", "پوکر", "اسلات",
        "رولت", "بونوس", "بونس", "تخفیف", "کد معرف", "ثبت نام و دریافت", "ثبت‌نام و دریافت",
        "betting", "casino", "poker", "1xbet", "bet365", "bonus", "jackpot", "slot",
    ],
    # whole words only (so "بت" matches the word "بت" but not "ثبت")
    "ad_words": ["بت", "بت‌ها", "bet", "bets"],
    # ads almost always carry a link to a site/app: skip every post that has a
    # link to anything other than Telegram (links to the domains below are allowed)
    "extra_ad_keywords": [],      # your own additional ad words (added to ad_keywords)
    "skip_other_mentions": True,   # skip posts that mention/link ANOTHER channel or bot
    "skip_posts_with_links": True,
    "allowed_domains": ["telegra.ph", "youtube.com", "youtu.be"],
    "blocked_domains": [],
    "incomplete_post": "skip",     # "skip" or "text_only" when media cannot be copied
    "proxy": "",                   # e.g. "http://127.0.0.1:10809" (empty = system settings)
    "source_aliases": {},           # {"sourcechannel": ["theirsecondid"]}: a second ID that a source puts under its posts is treated as ITS OWN ID (removed, yours added)
    "suggest_v2": True,             # channel suggestions that keep finding new channels (a growing map of related channels), only new + clean ones
    "skip_image_labels": True,     # a photo with another channel's @id / t.me link written ON it (watermark): the whole post is not reposted
    "skip_tiny_text": True,        # a text-only post that is just one word / one number / emoji: a mistake of the source, never posted
    "suggest_min_members": 100000, # suggested channels must have at least this many members
    "suggest_min_media": 0.5,      # ... and at least this share of their recent posts must have a photo/video
    "greeting_filter": True,       # empty "date + good-morning + wishes" posts: sure ones are skipped, unsure ones go to review
    "greeting_block_score": 5,     # score at/above this: skipped without asking
    "greeting_review_score": 2,    # score at/above this (but below the block score): sent to you with Send / Reject buttons
    "api_base": "https://api.telegram.org",
    "web_base": "https://t.me/s/",
}

log = logging.getLogger("repost")
IN_CLOUD = os.environ.get("GITHUB_ACTIONS") == "true"


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #
class ApiError(Exception):
    def __init__(self, desc, code=0, retry_after=0):
        Exception.__init__(self, desc)
        self.desc = desc
        self.code = code
        self.retry_after = retry_after


class NetError(Exception):
    pass


class Skip(Exception):
    pass


def die(msg):
    print("\nERROR: " + msg + "\n")
    sys.exit(2)


def plain(s):
    s = re.sub(r"<br\s*/?>", "\n", s, flags=re.I)
    return html.unescape(re.sub(r"<[^>]+>", "", s))


def vis_len(s):
    return len(plain(s))


def normalize_source(s):
    s = s.strip()
    s = re.sub(r"^(?:https?://)?(?:www\.)?(?:t|telegram)\.me/(?:s/)?", "", s, flags=re.I)
    return s.lstrip("@").split("/")[0].split("?")[0]


def load_config(path):
    """Config comes from the CONFIG_JSON environment variable (cloud mode, kept in a
    GitHub secret) or, if that is not set, from config.json next to this file."""
    env = os.environ.get("CONFIG_JSON", "").strip()
    try:
        if env:
            raw = json.loads(env)
        else:
            with open(path, "r", encoding="utf-8-sig") as f:
                raw = json.load(f)
    except FileNotFoundError:
        die("config.json not found next to repost.py")
    except ValueError as e:
        die("the config has a typing mistake (quotes/commas): %s" % e)
    cfg = dict(DEFAULTS)
    cfg.update(raw)
    extra = os.environ.get("SETTINGS_JSON", "").strip()   # optional second secret (no token inside)
    if extra:
        try:
            cfg.update(json.loads(extra))
        except ValueError as e:
            die("SETTINGS_JSON has a typing mistake (quotes/commas): %s" % e)
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip() or str(cfg["bot_token"]).strip()
    if not token or "PASTE" in token.upper():
        die("bot_token is empty in config.json - paste the token you got from @BotFather.")
    cfg["bot_token"] = token
    # Optional test mode: a file named target_override.txt next to this script
    # (line 1 = "@test_channel", optional line "initial_posts=5") replaces the target.
    ov = os.path.join(BASE_DIR, "target_override.txt")
    if os.path.exists(ov):
        with open(ov, "r", encoding="utf-8-sig") as f:
            lines = [l.strip() for l in f.read().splitlines() if l.strip()]
        if lines and lines[0].startswith("@"):
            cfg["target_channel"] = lines[0]
            for l in lines[1:]:
                if l.startswith("initial_posts="):
                    cfg["initial_posts"] = int(l.split("=", 1)[1])
            cfg["_test_mode"] = True
            print("*** TEST MODE: posting to the test channel from target_override.txt ***")
    tgt = str(cfg["target_channel"]).strip()
    if not tgt.startswith("@"):
        die('target_channel must look like "@YOUR_CHANNEL" (with the @).')
    cfg["target_channel"] = tgt
    srcs = [normalize_source(s) for s in cfg["sources"] if str(s).strip()]
    srcs = [s for s in srcs if s]
    if not srcs or any(re.match(r"^source_channel_\d+$", s) for s in srcs):
        die("sources in config.json still has the sample names - put the real source channel usernames.")
    cfg["sources"] = srcs
    cfg["ad_keywords"] = list(cfg["ad_keywords"]) + list(cfg["extra_ad_keywords"])
    return cfg


def load_state(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            st = json.load(f)
        if isinstance(st, dict) and isinstance(st.get("channels"), dict):
            return st
    except (OSError, ValueError):
        pass
    return {"channels": {}}


class SubState(dict):
    """The state of one extra destination channel (a 'profile'). It lives inside the main state under
    state["dests"], and save_state() always writes the whole main state."""
    root = None
    root_cfg = None


def save_state(path, state):
    if isinstance(state, SubState) and state.root is not None:
        state = state.root
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=1)
    os.replace(tmp, path)


# ---- several destination channels: every destination is a separate profile (own sources, speed, words,
# history, on/off, reports). The first one (p1) is the original channel and keeps living in the main state. ----
MAX_DESTS = 10
TAG = [""]                                         # prefix of bot messages when more than one destination exists
_PCACHE = {}


def hub_of(cfg, state):
    """(main cfg, main state) whatever profile was passed."""
    if isinstance(state, SubState) and state.root is not None:
        return state.root_cfg, state.root
    return cfg, state


def dest_list(cfg0, root):
    out = []
    for d in root.get("dests", []):
        st = d.get("st")
        if not isinstance(st, SubState):
            st = SubState(st if isinstance(st, dict) else {"channels": {}})
            d["st"] = st
        st.root, st.root_cfg = root, cfg0
        out.append(d)
    return out


def dest_cfg(cfg0, d):
    c = _PCACHE.get(d["id"])
    if c is None or c[0] != d["target"] or c[2] is not cfg0:
        ci = dict(cfg0)
        base_ad = list(cfg0.get("_base_ad", cfg0["ad_keywords"]))
        ci.update(target_channel=d["target"], sources=[], _base_sources=[], _base_ad=base_ad, ad_keywords=list(base_ad),
                  _allow_empty=True, _pid=d["id"], watermark_text=d.get("wm", ""))
        c = _PCACHE[d["id"]] = (d["target"], ci, cfg0)
    return c[1]


def profiles(cfg0, root):
    """[(id, cfg, state)] - the first one is always the original destination."""
    out = [("p1", cfg0, root)]
    for d in dest_list(cfg0, root):
        out.append((d["id"], dest_cfg(cfg0, d), d["st"]))
    return out


def active_profile(cfg0, root):
    ps = profiles(cfg0, root)
    want = root.get("active")
    return next((p for p in ps if p[0] == want), ps[0])


def set_tag(cfg, state):
    cfg0, root = hub_of(cfg, state)
    TAG[0] = ("🎯 %s" % cfg["target_channel"]) if root.get("dests") else ""


# --------------------------------------------------------------------------- #
# network
# --------------------------------------------------------------------------- #
def encode_multipart(fields, files):
    boundary = uuid.uuid4().hex
    parts = []
    for k, v in fields.items():
        if not isinstance(v, str):
            v = json.dumps(v, ensure_ascii=False)
        parts.append(('--%s\r\nContent-Disposition: form-data; name="%s"\r\n\r\n%s\r\n'
                      % (boundary, k, v)).encode("utf-8"))
    for k, (fname, data, ctype) in files.items():
        head = ('--%s\r\nContent-Disposition: form-data; name="%s"; filename="%s"\r\n'
                'Content-Type: %s\r\n\r\n' % (boundary, k, fname, ctype))
        parts.append(head.encode("utf-8"))
        parts.append(data)
        parts.append(b"\r\n")
    parts.append(("--%s--\r\n" % boundary).encode("utf-8"))
    return b"".join(parts), "multipart/form-data; boundary=" + boundary


class Net:
    def __init__(self, cfg):
        handlers = []
        if cfg["proxy"]:
            handlers.append(urllib.request.ProxyHandler(
                {"http": cfg["proxy"], "https": cfg["proxy"]}))
        self.opener = urllib.request.build_opener(*handlers)
        self.token = cfg["bot_token"]
        self.api_base = cfg["api_base"].rstrip("/")

    def tg_url(self, url):
        """tgfile:<file_id> = a file of a message sent to the bot -> its download link."""
        if not url.startswith("tgfile:"):
            return url
        try:
            info = self.api("getFile", {"file_id": url[7:]})
        except ApiError as e:
            raise NetError("Telegram will not give this file (%s)" % e.desc)
        return "%s/file/bot%s/%s" % (self.api_base, self.token, info["file_path"])

    def get(self, url, binary=False, timeout=40):
        url = self.tg_url(url)
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        try:
            with self.opener.open(req, timeout=timeout) as r:
                data = r.read()
        except (urllib.error.URLError, OSError) as e:
            raise NetError(str(e))
        return data if binary else data.decode("utf-8", "replace")

    sent = []

    def forget_and_delete_sent(self):
        """Delete everything of the current post that already reached the channel."""
        for chat, mid in self.sent:
            try:
                self.api("deleteMessage", {"chat_id": chat, "message_id": mid})
            except (ApiError, NetError) as e:
                log.warning("could not delete a half-sent message: %s", getattr(e, "desc", e))
        self.sent = []

    def get_range(self, url, nbytes):
        """First nbytes of a file plus its total size (for duplicate detection)."""
        if url.startswith("tgfile:"):
            data = self.get(url, binary=True, timeout=180)
            return data[:nbytes], len(data)
        req = urllib.request.Request(url, headers={"User-Agent": UA, "Range": "bytes=0-%d" % (nbytes - 1)})
        try:
            with self.opener.open(req, timeout=40) as r:
                data = r.read(nbytes)
                cr = r.headers.get("Content-Range", "")
                total = int(cr.rsplit("/", 1)[1]) if "/" in cr and cr.rsplit("/", 1)[1].isdigit() \
                    else int(r.headers.get("Content-Length", len(data)))
        except (urllib.error.URLError, OSError) as e:
            raise NetError(str(e))
        return data, total

    def api(self, method, payload=None, files=None):
        url = "%s/bot%s/%s" % (self.api_base, self.token, method)
        if files:
            body, ctype = encode_multipart(payload or {}, files)
        else:
            body, ctype = json.dumps(payload or {}).encode("utf-8"), "application/json"
        last = None
        for attempt in range(4):
            req = urllib.request.Request(
                url, data=body, headers={"Content-Type": ctype, "User-Agent": UA})
            try:
                with self.opener.open(req, timeout=120) as r:
                    data = json.loads(r.read().decode("utf-8"))
            except urllib.error.HTTPError as e:
                try:
                    data = json.loads(e.read().decode("utf-8"))
                except Exception:
                    data = {"ok": False, "description": "HTTP %s" % e.code,
                            "error_code": e.code}
            except (urllib.error.URLError, OSError, ValueError) as e:
                last = e
                time.sleep(5 * (attempt + 1))
                continue
            if data.get("ok"):
                res = data.get("result")
                if method.startswith("send") and payload and "chat_id" in payload:
                    for r in (res if isinstance(res, list) else [res]):
                        if isinstance(r, dict) and r.get("message_id"):
                            self.sent.append((payload["chat_id"], r["message_id"]))
                return res
            ra = (data.get("parameters") or {}).get("retry_after", 0)
            if data.get("error_code") == 429 and attempt < 3:
                log.info("Telegram asked to slow down, waiting %ss", ra + 1)
                time.sleep(min(ra + 1, 60))
                continue
            raise ApiError(data.get("description", "unknown error"),
                           data.get("error_code", 0), ra)
        raise NetError("cannot reach Telegram API (is your VPN on?): %s" % last)


# --------------------------------------------------------------------------- #
# reading the public channel page
# --------------------------------------------------------------------------- #
MSG_SPLIT = re.compile(r'<div class="tgme_widget_message_wrap')
TEXT_RE = re.compile(
    r'<div class="tgme_widget_message_text js-message_text[^"]*"[^>]*>(.*?)</div>', re.S)
MEDIA_RE = re.compile(
    r'tgme_widget_message_photo_wrap[^>]*?style="[^"]*?background-image:\s*url\(\s*[\'"]?([^\'")]+)[\'"]?\s*\)'
    r'|(<video\b[^>]*>)', re.S)
UNSUPPORTED = ("tgme_widget_message_poll",
               "tgme_widget_message_voice", "tgme_widget_message_document_wrap",
               "tgme_widget_message_sticker", "tgme_widget_message_tgsticker",
               "tgme_widget_message_location", "tgme_widget_message_contact",
               "tgme_widget_message_roundvideo")
UKIND = {"tgme_widget_message_poll": "نظرسنجی", "tgme_widget_message_voice": "ویس",
         "tgme_widget_message_document_wrap": "فایل یا سند (PDF، ZIP، APK و...)",
         "tgme_widget_message_sticker": "استیکر", "tgme_widget_message_tgsticker": "استیکر",
         "tgme_widget_message_location": "موقعیت مکانی", "tgme_widget_message_contact": "مخاطب",
         "tgme_widget_message_roundvideo": "ویدیوی گرد (video note)"}
EMOJI_RE = re.compile(r'<i class="emoji"[^>]*>\s*<b>(.*?)</b>\s*</i>', re.S)
INVITE_RE = re.compile(r"(?:t|telegram)\.me/(?:\+|joinchat/)", re.I)


PROXY_RE = re.compile(r'(?:[ \t]*[|•·–—][ \t]*)?<a\b[^>]*href="https?://t\.me/(?:proxy|socks)\?[^"]*"[^>]*>.*?</a>', re.S | re.I)


def strip_proxy_links(t):
    """Telegram proxy links ('| پروکسی' in footers) are not channels and not ads: drop them."""
    return PROXY_RE.sub("", t)


def parse_views(num, unit):
    try:
        v = float(num.replace(",", ""))
    except ValueError:
        return None
    return int(v * {"k": 1e3, "m": 1e6}.get(unit.lower(), 1))


def parse_ts(s):
    try:
        d = datetime.datetime.fromisoformat(s.strip().replace("Z", "+00:00"))
        if d.tzinfo is None:
            d = d.replace(tzinfo=datetime.timezone.utc)
        return int(d.timestamp())
    except ValueError:
        return None


VIDEO_META = {}        # video file url -> {"thumb": cover url, "w":, "h":, "d": seconds}


def remember_videos(chunk):
    for seg in chunk.split("tgme_widget_message_video_player")[1:]:
        vm = re.search(r"<video\b[^>]*>", seg)
        sm = re.search(r'\bsrc="([^"]+)"', vm.group(0)) if vm else None
        if not sm:
            continue
        meta = {}
        th = re.search(r"tgme_widget_message_video_thumb[^>]*?background-image:\s*url\(\s*['\"]?([^'\")]+)", seg)
        if th:
            meta["thumb"] = html.unescape(th.group(1))
        for k, a in (("w", "width"), ("h", "height")):
            am = re.search(r'\b%s="(\d+)"' % a, vm.group(0))
            if am:
                meta[k] = int(am.group(1))
        dm = re.search(r'message_video_duration[^>]*>\s*(?:(\d+):)?(\d+):(\d+)\s*<', seg)
        if dm:
            meta["d"] = int(dm.group(1) or 0) * 3600 + int(dm.group(2)) * 60 + int(dm.group(3))
        if meta:
            if len(VIDEO_META) > 600:
                VIDEO_META.clear()
            VIDEO_META[html.unescape(sm.group(1))] = meta


SRC_ALIAS = {}          # source username (lower) -> {second IDs (lower)} that belong to the same source channel


def alias_apply(posts, chan):
    """Some channels sign their posts with a second ID. For those, the second ID is rewritten to the source's
    own ID right after reading the page, so every later rule (other-channel check, ID removal, your footer)
    treats it exactly like the source's main ID."""
    chan = (chan or "").lstrip("@")
    names = SRC_ALIAS.get(chan.lower()) or ()
    for p in posts:
        p["src"] = chan
        for a in names:
            p["text_html"] = re.sub(r"(?<![\w@./])@%s(?!\w)" % re.escape(a), "@" + chan, p["text_html"], flags=re.I)
            p["text_html"] = re.sub(r"(?<![\w.])((?:https?://)?(?:www\.)?(?:t|telegram)\.me/)%s(?![\w])" % re.escape(a),
                                    lambda m: m.group(1) + chan, p["text_html"], flags=re.I)
            if a.startswith("+"):                      # an invite link: both spellings (t.me/+hash and t.me/joinchat/hash)
                p["text_html"] = re.sub(r"(?<![\w.])((?:https?://)?(?:www\.)?(?:t|telegram)\.me/)joinchat/%s(?![\w-])" % re.escape(a[1:]),
                                        lambda m: m.group(1) + chan, p["text_html"], flags=re.I)


def parse_page(page):
    posts = []
    for chunk in MSG_SPLIT.split(page)[1:]:
        m = re.search(r'data-post="([^"/]+)/(\d+)"', chunk)
        if not m:
            continue
        chan_ = m.group(1)
        tm = TEXT_RE.search(chunk)
        remember_videos(chunk)
        media = []
        for mm in MEDIA_RE.finditer(chunk):
            if mm.group(1):
                media.append(("photo", html.unescape(mm.group(1))))
                # an album is ONE block in the page: every photo's own message id is in its link (…/14591?single)
                a0 = chunk.rfind("<a", 0, mm.start(1))
                tag_end = chunk.find(">", mm.start(1))
                atag = chunk[a0:tag_end] if a0 >= 0 and tag_end > 0 else ""        # the whole <a ...> tag: href may come after style
                hm = re.search(r'href="[^"]*?/(\d+)(?:\?[^"]*)?"', atag)
                if hm:
                    PHOTO_SRC[html.unescape(mm.group(1))] = (chan_, int(hm.group(1)))
                else:                                 # no link found: a single-photo post is the post itself
                    PHOTO_SRC.setdefault(html.unescape(mm.group(1)), (chan_, int(m.group(2))))
            elif mm.group(2):
                tag = mm.group(2)
                cm = re.search(r'\bclass="([^"]*)"', tag)
                sm = re.search(r'\bsrc="([^"]+)"', tag)
                cls = cm.group(1) if cm else ""
                # real post video only: not the blurred copy, not animated custom emoji
                if sm and "js-message_video" in cls and "blured" not in cls:
                    media.append(("video", html.unescape(sm.group(1))))
        seen, uniq = set(), []
        for item in media:
            if item[1] not in seen:
                seen.add(item[1])
                uniq.append(item)
        vm = re.search(r'tgme_widget_message_views">\s*([\d.,]+)\s*([KkMm]?)\s*<', chunk)
        tmm = re.search(r'<time[^>]*\bdatetime="([^"]+)"', chunk)
        posts.append({
            "id": int(m.group(2)),
            "views": parse_views(vm.group(1), vm.group(2)) if vm else None,
            "ts": parse_ts(tmm.group(1)) if tmm else None,
            "text_html": strip_proxy_links(tm.group(1)) if tm else "",
            "media": uniq,
            "forwarded": "tgme_widget_message_forwarded_from" in chunk,
            "reply": "tgme_widget_message_reply" in chunk,
            "ukind": next((UKIND[u] for u in UNSUPPORTED if u in chunk), None)
                     or ("ویدیو (لینک مستقیم فایل در صفحه‌ی منبع نبود؛ معمولاً ویدیوی خیلی بزرگ)"
                         if "tgme_widget_message_video_wrap" in chunk and not any(k == "video" for k, _ in uniq)
                         else "عکس (لینک مستقیم فایل در صفحه‌ی منبع نبود)"),
            "unsupported": any(u in chunk for u in UNSUPPORTED) or (
                ("tgme_widget_message_video_wrap" in chunk
                 and not any(k == "video" for k, _ in uniq))
                or ("tgme_widget_message_photo_wrap" in chunk
                    and not any(k == "photo" for k, _ in uniq))),
        })
    if posts:
        alias_apply(posts, chan_)
    posts.sort(key=lambda p: p["id"])
    return posts


# --------------------------------------------------------------------------- #
# rewriting the caption
# --------------------------------------------------------------------------- #
TME_RE = re.compile(
    r"(?<![\w.])(?:https?://)?(?:www\.)?(?:t|telegram)\.me/[A-Za-z0-9_+/\-]+(?:\?[^\s<]*)?", re.I)
TME_HREF_RE = re.compile(r"^(?:https?:)?//(?:www\.)?(?:t|telegram)\.me/", re.I)
MENTION_RE = re.compile(r"(?<![\w@./])@([A-Za-z][A-Za-z0-9_]{3,31})(?!\w)")


SRC = "\ue000"            # placeholder for "the source channel's ID/link" while converting
CTA_RE = re.compile(r"join|follow|subscribe|عضو|دنبال|فالو|کانال\s*(?:ما|رسمی)|ما\s*را|ارتباط|پیج|ادمین|admin", re.I)
KEEP_END = ".:؟?!،,)»\"'"


HASHTAG_LINE = re.compile(r"^[\s\u200c\u200f]*(?:#[\w\u200c]+[\s\u200c\u200f]*)+$")


def drop_hashtag_lines(t):
    """A line that is nothing but hashtags (#Meti) says nothing without its channel: remove it.
    Hashtags inside a real sentence stay."""
    return "\n".join(l for l in t.split("\n") if not HASHTAG_LINE.match(re.sub(r"<[^>]+>", "", l)))


def drop_source_lines(t, own):
    """The source channel's ID is removed together with the decoration around it:
    a line that is only an ID footer (emoji, '| name', ...) disappears completely; an ID glued
    to the end of a real sentence is cut off and the sentence stays. Your ID is added by the
    caller on its own line."""
    out = []
    for line in t.split("\n"):
        if SRC not in line:
            out.append(line)
            continue
        pre, _, post = line.partition(SRC)
        post_plain = post.replace(SRC, "")
        post_words = re.search(r"\w", re.sub(r"<[^>]+>", "", post_plain))
        starts_sep = re.match(r"\s*(?:<[^>]+>)*\s*[|•·–—\-/]", post_plain)
        if post_words and not starts_sep:      # real text follows: ID in the middle of a sentence
            out.append(line.replace(SRC, own))
            continue
        pre_plain = re.sub(r"<[^>]+>", "", pre)
        if not re.search(r"\w", pre_plain):   # nothing but decoration before the ID: drop the line
            k = len(out)
            while k and not out[k - 1].strip():
                k -= 1
            if k:                              # ... and a short "Join Us"-style line just above it
                prev = re.sub(r"<[^>]+>", "", out[k - 1])
                if CTA_RE.search(prev) and len(re.findall(r"\w+", prev)) <= 6:
                    del out[k - 1:]
            continue
        if CTA_RE.search(pre_plain) or (len(re.findall(r"\w+", pre_plain)) <= 3 and any(x.strip() for x in out)):
            continue                           # "Join Us @source", "عضو شوید @source": a footer line
        # glued to a sentence: keep the sentence, drop trailing emoji/symbols but keep . : ! ? etc.
        keep = pre
        while keep and not re.search(r"[\w" + re.escape(KEEP_END) + r">]$", keep):
            keep = keep[:-1]
        out.append(keep.rstrip())
    return "\n".join(out)


def balance_tags(t):
    stack, out = [], []
    for m in re.finditer(r"<(/?)([a-z-]+)([^>]*)>|[^<]+|<", t):
        if m.group(2) is None:
            out.append(m.group(0))
            continue
        close, name = m.group(1), m.group(2)
        if not close:
            stack.append(name)
            out.append(m.group(0))
        elif name in stack:
            while stack and stack[-1] != name:
                out.append("</%s>" % stack.pop())
            stack.pop()
            out.append(m.group(0))
    while stack:
        out.append("</%s>" % stack.pop())
    return "".join(out)


class Rules:
    def __init__(self, cfg):
        self.own = cfg["target_channel"]
        self.keep = {self.own.lower()}
        for k in cfg["keep_mentions"]:
            self.keep.add("@" + str(k).lstrip("@").lower())
        self.repl = [(a, b) for a, b in cfg["replacements"]]
        self.strip_links = cfg["strip_all_links"]

    def text(self, s):
        for a, b in self.repl:
            s = s.replace(a, b)
        s = TME_RE.sub(SRC, s)
        return MENTION_RE.sub(
            lambda m: m.group(0) if m.group(0).lower() in self.keep else SRC, s)

    def link(self, href, inner):
        if TME_HREF_RE.match(href):
            return SRC
        if self.strip_links or not re.match(r"https?://", href, re.I):
            return inner
        return '<a href="%s">%s</a>' % (html.escape(href, quote=True), inner)


class Converter(HTMLParser):
    """Turns the channel's HTML into the small HTML subset the Bot API accepts."""
    ALLOWED = {"b": "b", "strong": "b", "i": "i", "em": "i", "u": "u", "ins": "u",
               "s": "s", "strike": "s", "del": "s", "code": "code", "pre": "pre",
               "tg-spoiler": "tg-spoiler"}

    def __init__(self, rules):
        HTMLParser.__init__(self, convert_charrefs=True)
        self.rules = rules
        self.bufs = [[]]
        self.frames = []

    def handle_starttag(self, tag, attrs):
        if tag == "br":
            self.bufs[-1].append("\n")
        elif tag in self.ALLOWED or tag == "a":
            self.frames.append((tag, dict(attrs)))
            self.bufs.append([])

    def handle_startendtag(self, tag, attrs):
        if tag == "br":
            self.bufs[-1].append("\n")

    def _close(self):
        tag, attrs = self.frames.pop()
        inner = "".join(self.bufs.pop())
        if not inner.strip():
            out = inner
        elif tag == "a":
            out = self.rules.link(attrs.get("href") or "", inner)
        else:
            t = self.ALLOWED[tag]
            out = "<%s>%s</%s>" % (t, inner, t)
        self.bufs[-1].append(out)

    def handle_endtag(self, tag):
        if self.frames and self.frames[-1][0] == tag:
            self._close()

    def handle_data(self, data):
        self.bufs[-1].append(html.escape(self.rules.text(data), quote=False))

    def result(self):
        while self.frames:
            self._close()
        return "".join(self.bufs[0])


def build_text(cfg, rules, raw_html):
    raw_html = EMOJI_RE.sub(r"\1", raw_html)
    conv = Converter(rules)
    conv.feed(raw_html)
    conv.close()
    t = conv.result()
    t = balance_tags(drop_hashtag_lines(drop_source_lines(t, rules.own)))
    t = re.sub(r"[ \t]+\n", "\n", t)
    t = re.sub(r"\n{3,}", "\n\n", t).strip()
    # some sources start every post with a red dot: drop it (also when it sits inside a leading <b>/<i> tag)
    t = re.sub(r"^((?:<[^>]+>\s*)*)(?:\U0001F534\ufe0f?[ \t\u200c\u200f]*)+", r"\1", t).strip()
    if cfg["add_footer"] and rules.own.lower() not in plain(t).lower():
        t = (t + "\n\n" + rules.own) if t else rules.own
    return t


def other_channels(cfg, post):
    """Usernames mentioned in the post (as @name or t.me/name) that are neither the
    source channel(s) being copied, nor your channel, nor listed in keep_mentions."""
    allowed = {cfg["target_channel"].lstrip("@").lower()}
    allowed |= {x.lower() for x in cfg["sources"]}
    allowed |= {str(k).lstrip("@").lower() for k in cfg["keep_mentions"]}
    found = set()
    raw = post["text_html"]
    text = plain(raw)
    for m in MENTION_RE.finditer(text):
        found.add(m.group(1).lower())
    for src in [text] + [html.unescape(h) for h in re.findall(r'href="([^"]+)"', raw)]:
        for m in re.finditer(r"(?<![\w.])(?:https?://)?(?:www\.)?(?:t|telegram)\.me/([A-Za-z0-9_]{4,})", src, re.I):
            found.add(m.group(1).lower())
    return sorted(u for u in found if u not in allowed and u not in ("s", "joinchat", "proxy", "socks"))


# --------------------------------------------------------------------------- #
# duplicate detection (the source channels copy from each other)
# --------------------------------------------------------------------------- #
def norm_for_dedupe(text_html, own):
    t = plain(text_html).lower().replace(own.lower(), " ")
    t = re.sub(r"https?://\S+", " ", t)
    t = re.sub(r"@\w+", " ", t)
    t = t.replace("ي", "ی").replace("ك", "ک").replace("ة", "ه").replace("\u200c", " ").replace("\u200f", " ")
    t = re.sub(r"[\u064b-\u065f\u0670\u0640]", "", t)
    t = re.sub(r"[^\w\s]|_", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def text_fp(norm):
    words = norm.split()
    fp = {}
    if len(norm) >= 25:
        fp["x"] = hashlib.sha1(norm.encode("utf-8")).hexdigest()[:12]
    if len(words) >= 8:
        sh = {hashlib.sha1(" ".join(words[i:i + 3]).encode("utf-8")).hexdigest()[:8]
              for i in range(len(words) - 2)}
        fp["h"] = sorted(sh)[:80]
    cw = {w for w in words if len(w) >= 3}          # content words, order ignored (same news, other wording)
    if len(cw) >= 7:
        fp["w"] = sorted(hashlib.sha1(w.encode("utf-8")).hexdigest()[:8] for w in cw)[:80]
    return fp


def jaccard(a, b):
    a, b = set(a), set(b)
    return len(a & b) / float(len(a | b)) if a and b else 0.0


def find_dup_why(fp, entries):
    """(the earlier post it repeats, how we know) or (None, None)."""
    for e in entries:
        if fp.get("x") and fp["x"] == e.get("x"):
            return e, "متن دقیقاً یکسان است"
        if fp.get("h") and e.get("h") and jaccard(fp["h"], e["h"]) >= 0.8:
            return e, "متن تقریباً یکسان است"
        if fp.get("w") and e.get("w"):
            a, b = set(fp["w"]), set(e["w"])
            inter = len(a & b)
            if inter >= 6 and (inter / float(len(a | b)) >= 0.55
                               or (min(len(a), len(b)) >= 8 and inter / float(min(len(a), len(b))) >= 0.85)):
                return e, "همان خبر است با جمله‌بندی دیگر (کلمه‌های اصلی یکی است)"
        if fp.get("m") and set(fp["m"]) & set(e.get("m", [])):
            return e, "همان عکس یا ویدیو است"
        if fp.get("p") and e.get("p"):
            # the same picture in another size / quality / with a label is the same picture
            matched = sum(1 for a in fp["p"] if any(hamming(a, b) <= 3 for b in e["p"]))
            need = 1 if (fp.get("man") or e.get("man") or len(fp["p"]) == 1) else (len(fp["p"]) + 1) // 2
            if matched >= need:
                return e, "همان عکس است با اندازه‌ی دیگر"
        if fp.get("v") and e.get("v"):
            if any(hamming(a[0], b[0]) <= 4 and abs(a[1] - b[1]) <= 1 for a in fp["v"] for b in e["v"]):
                return e, "همان ویدیو است (کاور و مدتش یکی است)"
    return None, None


def find_dup(fp, entries):
    return find_dup_why(fp, entries)[0]


def explain_skip(reason, post):
    """Reason of skip_reason() in plain Persian, as precisely as possible."""
    m = re.match(r"ad (?:keyword|word) '(.*)'", reason)
    if m:
        return "کلمه‌ی تبلیغاتی «%s» دارد (اگر نمی‌خواهی جلویش را بگیرد: /unban %s)" % (m.group(1), m.group(1))
    m = re.match(r"link to blocked site (.*)", reason)
    if m:
        return "لینک سایت ممنوع‌شده دارد: %s" % m.group(1)
    m = re.match(r"contains a link to a site/app \((.*)\)", reason)
    if m:
        return "آدرس سایت یا اپ دارد: %s (پست‌های دارای آدرس سایت ارسال نمی‌شوند)" % m.group(1)
    m = re.match(r"mentions another channel/bot \(@(.*)\)", reason)
    if m and post.get("src"):
        return ("به کانال یا ربات دیگری اشاره می‌کند: @%s (اگر این آی‌دیِ دومِ خودِ همین منبع است: /alias %s %s)"
                % (m.group(1), post["src"], m.group(1)))
    m = re.match(r"mentions another channel/bot \(@(.*)\)", reason)
    if m:
        return "به کانال یا ربات دیگری اشاره می‌کند: @%s" % m.group(1)
    if reason.startswith("contains a channel invite"):
        return "لینک دعوت به کانال یا گروه دارد"
    if reason == "it is a reply":
        return "ریپلای به پست دیگری است"
    if reason == "it is forwarded":
        return "فورواردی از کانال دیگر است"
    if reason.startswith("media type"):
        return "رسانه‌ی غیرقابل‌کپی دارد: %s" % (post.get("ukind") or "نامشخص")
    if reason == "tiny text":
        return "فقط یک کلمه، یک عدد یا ایموجی است (پیامِ اشتباهیِ منبع)؛ بدون عکس و ویدیو ارسال نمی‌شود"
    if reason == "empty":
        return "پست خالی است (نه متن دارد نه عکس و ویدیو)"
    m = re.match(r"greeting (spam|maybe) \((.*)\)", reason)
    if m:
        return "پیام تبریک و صبح‌بخیرِ بی‌محتوا (%s)%s" % (
            m.group(2), "؛ اگر نمی‌خواهید این نوع پست‌ها رد شوند: /greet" if m.group(1) == "spam" else "")
    return reason


def dhash(data):
    """64-bit 'looks like' hash: the same picture in another size/quality gives (almost) the same value."""
    im = Image.open(io.BytesIO(data))
    im.load()
    im = im.convert("L").resize((9, 8))
    px = list(im.getdata())
    bits = 0
    for r in range(8):
        for c in range(8):
            bits = (bits << 1) | (1 if px[r * 9 + c] > px[r * 9 + c + 1] else 0)
    return "%016x" % bits


def hamming(a, b):
    return bin(int(a, 16) ^ int(b, 16)).count("1")


LABEL_RE = re.compile(r"(?:@|(?:t|telegram)\.me/)([A-Za-z][A-Za-z0-9_]{4,31})", re.I)
OCR_OK = [None]


def ocr_available():
    if OCR_OK[0] is None:
        import shutil
        OCR_OK[0] = bool(shutil.which("tesseract"))
        if not OCR_OK[0]:
            log.info("tesseract is not installed: the 'label on photo' filter is off")
    return OCR_OK[0]


def ocr_variants(data):
    """The same photo prepared 4 ways (text on a coloured sticker is read in one of them): plain, red channel, dark-on-light, light-on-dark."""
    from PIL import Image, ImageFilter, ImageChops
    im = Image.open(io.BytesIO(data))
    im.load()
    im = im.convert("RGB")
    w, h = im.size
    k = 2.0 if max(w, h) <= 1400 else 1.3
    if max(w, h) * k > 2600:
        k = 2600.0 / max(w, h)
    im = im.resize((max(1, int(w * k)), max(1, int(h * k))), Image.LANCZOS)
    gray = im.convert("L")
    yield gray
    yield im.split()[0]
    blur = gray.filter(ImageFilter.GaussianBlur(25))
    yield ImageChops.subtract(blur, gray).point(lambda v: 0 if v > 12 else 255)
    yield ImageChops.subtract(gray, blur).point(lambda v: 0 if v > 12 else 255)


def ocr_handles(data):
    """Every @id / t.me/id written inside the picture (lower case, no duplicates)."""
    import subprocess
    found = []
    for v in ocr_variants(data):
        b = io.BytesIO()
        v.save(b, "PNG")
        try:
            out = subprocess.run(["tesseract", "stdin", "stdout", "-l", "eng", "--psm", "11"], input=b.getvalue(),
                                 capture_output=True, timeout=40, env=dict(os.environ, OMP_THREAD_LIMIT="1")).stdout.decode("utf-8", "ignore")
        except Exception:
            continue
        for h in LABEL_RE.findall(out):
            if h.lower() not in found:
                found.append(h.lower())
    return found


def is_public_channel(cfg, net, state, handle):
    """True when t.me/s/<handle> is a public channel with posts (an X / Instagram id that is not a Telegram channel is NOT a label)."""
    cache = state.setdefault("lbl_ch", {})
    c = cache.get(handle)
    if c is not None and time.time() - c[1] < 14 * 86400:
        return bool(c[0])
    try:
        ok = bool(parse_page(net.get(cfg["web_base"] + handle)))
    except NetError:
        return False                                   # unknown right now: do not decide, do not remember
    cache[handle] = [1 if ok else 0, int(time.time())]
    if len(cache) > 800:
        for k_ in list(cache)[:200]:
            cache.pop(k_, None)
    return ok


def post_image_label(cfg, net, state, own, p):
    """The id of ANOTHER Telegram channel written on one of the post's photos (first 4), or None."""
    if not cfg.get("skip_image_labels", True) or not ocr_available():
        return None
    seen = state.setdefault("lbl", {})
    own = {o.lower().lstrip("@") for o in own if o}
    for kind, url in [m for m in p["media"] if m[0] == "photo"][:4]:
        try:
            data = net.get(url, binary=True, timeout=30)
            key = hashlib.sha1(data).hexdigest()[:12]
            if key not in seen:
                lab = ""
                for h in ocr_handles(data):
                    if h not in own and is_public_channel(cfg, net, state, h):
                        lab = h
                        break
                seen[key] = lab
                if len(seen) > 1500:
                    for k_ in list(seen)[:300]:
                        seen.pop(k_, None)
            if seen[key]:
                return seen[key]
        except Exception:
            log.info("label check failed for one photo (continuing)")
    return None


def media_info(net, media):
    """(exact file hashes, look-alike hashes of the photos) of the first 3 media files."""
    exact, look = [], []
    for kind, url in media[:3]:
        try:
            if kind == "photo":
                data = net.get(url, binary=True, timeout=30)
                exact.append(hashlib.sha1(data).hexdigest()[:12])
                try:
                    look.append(dhash(data))
                except Exception:
                    pass
            else:
                data, total = net.get_range(url, 262144)
                exact.append(hashlib.sha1(data + str(total).encode()).hexdigest()[:12])
        except Exception:
            pass
    return exact, look


def video_look(net, media):
    """[(cover look-alike hash, seconds)] of the first 3 videos: a re-uploaded clip has the same cover and length."""
    out = []
    for kind, url in media[:3]:
        if kind != "video":
            continue
        meta = VIDEO_META.get(url) or {}
        if not meta.get("thumb") or not meta.get("d"):
            continue
        try:
            out.append([dhash(net.get(meta["thumb"], binary=True, timeout=30)), int(meta["d"])])
        except Exception:
            pass
    return out


def media_hashes(net, media):
    return media_info(net, media)[0]


# --------------------------------------------------------------------------- #
# empty greeting posts: a date line + a wall of wishes ("good morning" spam) - scored, not guessed
# --------------------------------------------------------------------------- #
GREET_MONTHS = ("فروردین", "اردیبهشت", "خرداد", "تیر", "مرداد", "شهریور", "مهر", "آبان", "آذر", "دی", "بهمن", "اسفند")
GREET_DATE_FILL = ("شنبه", "یکشنبه", "دوشنبه", "سهشنبه", "چهارشنبه", "پنجشنبه", "جمعه", "یک", "دو", "سه", "چهار", "پنج",
                   "امروز", "تاریخ", "ماه", "مورخ", "سال")
GREET_WISH = [r"بخیر", r"موفق", r"زیبا", r"شاد", r"آرام", r"عشق|عاشق", r"رویا", r"برکت", r"سلامت", r"پناه خدا|خدا نگهدار",
              r"امیدوار|آرزو", r"دعا", r"انرژی", r"خوش", r"مبارک", r"پر ?از|پرشور", r"نغمه", r"سرنوشت", r"لبخند", r"عزیز"]
GREET_TOKEN = re.compile(r"[\u0621-\u06FFA-Za-z0-9]+")
GREET_MENTION_LINE = re.compile(r"[^\u0621-\u06FFA-Za-z0-9_@]*@[A-Za-z0-9_]+[^\u0621-\u06FFA-Za-z0-9_]*$")


def greeting_score(text_html):
    """(score, reason in Persian). 0 = an ordinary post. The more a post looks like a date line plus a wall of
    greetings / wishes with no real content, the higher the score. Only the text is judged. A plain
    'good morning' scores 0."""
    t = plain(text_html or "").translate(_DIG).replace("\u200c", " ").replace("ي", "ی").replace("ك", "ک")
    lines = [l.strip() for l in t.split("\n") if l.strip()]
    if not lines:
        return 0, ""

    def is_date(l):
        tk = GREET_TOKEN.findall(l)
        return (0 < len(tk) <= 7 and any(x.isdigit() for x in tk) and any(x in GREET_MONTHS for x in tk)
                and all(x.isdigit() or x in GREET_MONTHS or x in GREET_DATE_FILL for x in tk))

    date_lines = [l for l in lines if is_date(l)]
    body = [l for l in lines if l not in date_lines and not GREET_MENTION_LINE.match(l)]
    score, why = 0, []
    words = [w for l in body for w in GREET_TOKEN.findall(l)]
    tun = sum(1 for w in words if w.endswith("تون"))
    joined = " ".join(body)
    wish = sum(1 for p in GREET_WISH if re.search(p, joined))
    # a date line counts when the rest of the post is short, or when it also carries greeting words:
    # a match preview or a news item with a date line and a long body is not a greeting post
    if date_lines and (len(body) <= 3 or tun >= 1 or wish >= 2):
        score += 2
        why.append("خط تاریخ")
    if tun >= 2:
        score += 2 if tun >= 4 else 1
        why.append("%d کلمه‌ی «ـتون»" % tun)
    if wish >= 2:
        score += 2 if wish >= 4 else 1
        why.append("%d نوع کلمه‌ی تبریک و دعا" % wish)
    if len(body) >= 6 and sum(1 for l in body if not re.match(r"[\u0621-\u06FFA-Za-z0-9]", l)) >= 0.6 * len(body):
        score += 1
        why.append("خط‌های کوتاه و دکوری")
    if body and len(words) / float(len(body)) >= 8:        # long sentences: real text, not a wall of wishes
        score -= 2
    if any(ch.isdigit() for ch in joined):                 # numbers outside the date line: prices, news ...
        score -= 1
    return score, "، ".join(why)


def skip_reason(cfg, post):
    text = plain(post["text_html"]).lower()
    if post["reply"] and cfg["skip_replies"]:
        return "it is a reply"
    if post["forwarded"] and cfg["skip_forwarded"]:
        return "it is forwarded"
    for kw in cfg["ad_keywords"]:
        if kw.lower() in text:
            return "ad keyword '%s'" % kw
    for w in cfg["ad_words"]:
        if re.search(r"(?<!\w)%s(?!\w)" % re.escape(w.lower()), text):
            return "ad word '%s'" % w
    hosts = set()
    for href in re.findall(r'href="([^"]+)"', post["text_html"]):
        href = html.unescape(href)
        mh = re.match(r"https?://([^/:?#]+)", href, re.I)
        if mh and not TME_HREF_RE.match(href):
            h = mh.group(1).lower()
            hosts.add(h[4:] if h.startswith("www.") else h)
    for mh in re.finditer(r"(?<![\w@.])((?:[a-z0-9-]+\.)+(?:com|net|org|ir|io|bet|xyz|app|info|"
                          r"site|online|top|vip|live|club|win|apk))(?![\w.])", text):
        hosts.add(mh.group(1))
    for h in hosts:
        if any(h == d or h.endswith("." + d) for d in cfg["blocked_domains"]):
            return "link to blocked site %s" % h
    if cfg["skip_posts_with_links"]:
        for h in hosts:
            if not any(h == d or h.endswith("." + d) for d in cfg["allowed_domains"]):
                return "contains a link to a site/app (%s)" % h
    if cfg["skip_other_mentions"]:
        others = other_channels(cfg, post)
        if others:
            return "mentions another channel/bot (@%s)" % others[0]
    if cfg["skip_invite_links"] and INVITE_RE.search(post["text_html"]):
        return "contains a channel invite link"
    if cfg.get("skip_tiny_text", True) and not post["media"]:
        tt_ = plain(post["text_html"]).strip()
        if tt_ and len(re.findall(r"\w+", tt_)) <= 1:
            return "tiny text"
    if cfg.get("greeting_filter", True):
        gs, gw = greeting_score(post["text_html"])
        if gs >= int(cfg.get("greeting_block_score", 5)):
            return "greeting spam (%s)" % gw
        if gs >= int(cfg.get("greeting_review_score", 2)):
            return "greeting maybe (%s)" % gw
    if post["unsupported"] and cfg["incomplete_post"] == "skip":
        return "media type cannot be copied (voice/file/poll/sticker/large video)"
    if not post["text_html"].strip() and not post["media"]:
        return "empty"
    return None


# --------------------------------------------------------------------------- #
# publishing
# --------------------------------------------------------------------------- #
def call_html(net, method, payload, files=None):
    try:
        return net.api(method, payload, files)
    except ApiError as e:
        if "parse entities" in e.desc.lower() and payload.get("parse_mode"):
            p = dict(payload)
            p.pop("parse_mode")
            for k in ("caption", "text"):
                if k in p:
                    p[k] = plain(p[k])
            return net.api(method, p, files)
        raise


def split_text(t, limit=4000):
    if len(t) <= limit:
        return [t]
    chunks, cur = [], ""
    for line in t.split("\n"):
        while len(line) > limit:
            if cur:
                chunks.append(cur)
                cur = ""
            chunks.append(line[:limit])
            line = line[limit:]
        if len(cur) + len(line) + 1 > limit:
            chunks.append(cur)
            cur = line
        else:
            cur = (cur + "\n" + line) if cur else line
    if cur:
        chunks.append(cur)
    return chunks


def send_text(net, cfg, t):
    for part in split_text(t):
        call_html(net, "sendMessage", {
            "chat_id": cfg["target_channel"], "text": part, "parse_mode": "HTML",
            "disable_web_page_preview": not cfg["link_previews"]})
        time.sleep(1)


def wm_text(cfg):
    return cfg.get("watermark_text") or "t.me/" + cfg["target_channel"].lstrip("@")


def wm_on(cfg):
    return bool(cfg.get("watermark")) and Image is not None and not cfg.get("_no_wm")


def _font(size):
    for p in ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
              "/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf",
              "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
              "DejaVuSans-Bold.ttf", "arialbd.ttf"):
        try:
            return ImageFont.truetype(p, size)
        except Exception:
            pass
    try:
        return ImageFont.load_default(size)
    except Exception:
        return ImageFont.load_default()


def watermark_photo(data, text):
    """Small faint link on a random spot (4 corners, top-middle, bottom-middle): semi-transparent dark pill, white text."""
    im = Image.open(io.BytesIO(data))
    im.load()
    im = im.convert("RGBA")
    w, h = im.size
    if min(w, h) < 200:
        return data
    size = max(10, int(min(w, h) * 0.022))
    font = _font(size)
    ov = Image.new("RGBA", im.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(ov)
    b = d.textbbox((0, 0), text, font=font)
    tw, th = b[2] - b[0], b[3] - b[1]
    padx, pady, m = int(size * 0.55), int(size * 0.35), int(size * 0.7)
    bw, bh = tw + 2 * padx, th + 2 * pady
    where = random.choice(["tl", "tc", "tr", "bl", "bc", "br"])
    x0 = m if where[1] == "l" else (w - m - bw if where[1] == "r" else (w - bw) // 2)
    y0 = m if where[0] == "t" else h - m - bh
    x1, y1 = x0 + bw, y0 + bh
    d.rounded_rectangle([x0, y0, x1, y1], radius=int(size * 0.5), fill=(0, 0, 0, 50))
    d.text((x0 + padx - b[0], y0 + pady - b[1]), text, font=font, fill=(255, 255, 255, 150))
    out = Image.alpha_composite(im, ov).convert("RGB")
    buf = io.BytesIO()
    out.save(buf, "JPEG", quality=92, optimize=True)
    return buf.getvalue()


# --------------------------------------------------------------------------- #
# optional: full-quality photos through a spare Telegram account (userbot)
# Off unless TG_API_ID, TG_API_HASH and TG_SESSION exist. Any trouble -> the old way (public web page).
# --------------------------------------------------------------------------- #
PHOTO_SRC = {}                 # photo url of the public web page -> (channel, message id)
HD = {"root": None, "cfg": None, "client": None, "ents": {}, "run_off": False, "notify": None, "used": 0, "streak": 0}
HD_DEAD_ERRORS = ("AuthKey", "SessionRevoked", "SessionExpired", "UserDeactivated", "PhoneNumberBanned",
                  "Unauthorized", "ApiId", "AuthBytes")


def _hd_secret():
    a, h, ss = (os.environ.get(k, "").strip() for k in ("TG_API_ID", "TG_API_HASH", "TG_SESSION"))
    if a.isdigit() and h and ss:
        return int(a), h, ss
    return None


def _hd_fp(ss):
    return hashlib.sha1(ss.encode()).hexdigest()[:8]


def hd_enabled():
    sec = _hd_secret()
    if not sec or HD["run_off"]:
        return False
    st = (HD["root"] or {}).get("hd") or {}
    if st.get("fp") == _hd_fp(sec[2]) and (st.get("dead") or st.get("off_until", 0) > time.time()):
        return False                       # known broken (a NEW session secret resets this automatically)
    return True


def hd_status_line():
    if not _hd_secret():
        return ""
    st = (HD["root"] or {}).get("hd") or {}
    sec = _hd_secret()
    bad = st.get("fp") == _hd_fp(sec[2])
    if bad and st.get("dead"):
        return "عکس با کیفیت (اکانت کمکی): ⛔ از کار افتاده؛ عکس‌ها از صفحه‌ی وب (روش قبلی)"
    if bad and st.get("off_until", 0) > time.time():
        return "عکس با کیفیت (اکانت کمکی): ⚠️ موقتاً کنار گذاشته شده؛ عکس‌ها فعلاً از صفحه‌ی وب"
    return "عکس با کیفیت (اکانت کمکی): ✅ فعال"


def _hd_say(msg):
    try:
        if HD["notify"]:
            HD["notify"](msg)
    except Exception:
        pass


def _hd_alarm(why, detail, extra=""):
    """The helper account is out of the game: three messages in a row so it cannot be mistaken for a normal notification."""
    _hd_say("🚨🚨🚨🚨🚨🚨🚨🚨🚨🚨\n⛔ هشدار مهم ⛔\nاکانت کمکی (عکس با کیفیت) کنار گذاشته شد\n🚨🚨🚨🚨🚨🚨🚨🚨🚨🚨")
    time.sleep(2)
    _hd_say("🔎 چه شد؟\n%s\n\nجزئیات فنی: %s%s" % (why, detail or "-", ("\n\n" + extra) if extra else ""))
    time.sleep(2)
    _hd_say("✅ ربات خودش سالم است و همین الان به روش قبلی برگشت (عکس از صفحه‌ی عمومی منبع). "
            "هیچ پستی گم نمی‌شود؛ فقط کیفیت عکس‌ها مثل قبل از اکانت کمکی است.\n"
            "نیازی به کاری از شما نیست. اگر خواستید دوباره فعال شود: با make_session.py یک TG_SESSION تازه بسازید "
            "و در GitHub Secrets جایگزین کنید.")


def _hd_off(st, name, e, hard, wait=0):
    sec = _hd_secret()
    st["fp"] = _hd_fp(sec[2]) if sec else ""
    HD["run_off"] = True
    detail = ("%s: %s" % (name, str(e).strip().replace("\n", " ")[:180])).strip()
    if hard:
        st["dead"] = True
        st["why"] = name
        log.info("userbot account unusable (%s) - back to the normal way for good", name)
        if not st.get("told"):
            st["told"] = True
            _hd_alarm("اکانت کمکی از کار افتاد (احتمالاً بن شده، session باطل شده یا از دستگاه‌ها خارج شده).", detail)
    else:
        st["off_until"] = time.time() + wait
        log.info("userbot paused for %d min (%s)", wait // 60, name)
        _hd_alarm("تلگرام به اکانت کمکی محدودیت داد یا چند بار پشت‌سرهم ارتباط خطا داد؛ "
                  "حدود %d دقیقه کنارش می‌گذارم و بعد دوباره امتحان می‌کنم." % max(1, wait // 60), detail)


def _hd_fail(e):
    """One failed attempt. Never raises. A hiccup only costs this one photo; a real problem switches the account off."""
    st = HD["root"].setdefault("hd", {}) if HD["root"] is not None else {}
    name = type(e).__name__
    if name in ("RuntimeError", "Exception"):
        name = str(e).split(":")[0][:40] or name
    if any(k in name for k in HD_DEAD_ERRORS):
        _hd_off(st, name, e, True)
    elif "FloodWait" in name:
        _hd_off(st, name, e, False, min(6 * 3600, int(getattr(e, "seconds", 600) or 600) + 120))
    else:
        HD["streak"] = HD.get("streak", 0) + 1
        log.info("userbot hiccup %d/3 (%s: %s) - this photo uses the normal way", HD["streak"], name, str(e)[:120])
        hd_close()                                   # next photo starts a fresh connection
        if HD["streak"] >= 3:
            HD["streak"] = 0
            _hd_off(st, name, e, False, 6 * 3600)


def _hd_client():
    if HD["client"] is None:
        from telethon.sync import TelegramClient            # imported only when really used
        from telethon.sessions import StringSession
        a, h, ss = _hd_secret()
        c = TelegramClient(StringSession(ss), a, h, connection_retries=1, request_retries=1, timeout=20)
        c.connect()
        HD["client"] = c
        import atexit
        atexit.register(hd_close)
        if not c.is_user_authorized():
            raise RuntimeError("AuthKeyUnregistered: session not authorized")
    return HD["client"]


def hd_close():
    c, HD["client"] = HD["client"], None
    if c is not None:
        try:
            c.disconnect()
        except Exception:
            pass


def hd_photo(url):
    """The photo exactly as Telegram holds it (bytes), or None -> caller uses the public web copy."""
    info = PHOTO_SRC.get(url)
    HD["why"] = ""
    if not info:
        HD["why"] = "no_map"                      # not a photo of a public page (carried over / sent by you / link lost)
        return None
    if not hd_enabled():
        HD["why"] = "off"
        return None
    chan, mid = info
    try:
        c = _hd_client()
        ent = HD["ents"].get(chan)
        if ent is None:
            ent = HD["ents"][chan] = c.get_entity(chan)
        msg = c.get_messages(ent, ids=mid)
        mime = getattr(getattr(msg, "document", None), "mime_type", "") or ""
        if not msg or not (getattr(msg, "photo", None) or mime.startswith("image/")):
            HD["why"] = "no_photo"                # message not found / is not a photo for the helper account
            return None
        data = c.download_media(msg, file=bytes)
        if not data or len(data) < 3000 or data[:2] != b"\xff\xd8":
            HD["why"] = "bad_data"
            return None
        HD["streak"] = 0
        HD["used"] += 1
        return data
    except Exception as e:
        HD["why"] = "error"
        HD["why_err"] = type(e).__name__
        _hd_fail(e)
        return None


def photo_bytes(net, url):
    """(bytes, is_hd): the best copy of a photo we can get."""
    d = hd_photo(url)
    if d:
        return d, True
    return net.get(url, binary=True, timeout=60), False


def marked_photo(net, cfg, url):
    """Photo bytes with the ID on it, or (ID off) the full-quality bytes, or None when the plain URL should be used."""
    try:
        data, hd = photo_bytes(net, url)
    except Exception as e:
        log.info("could not download a photo (%s) - sending it as it is", e)
        return None
    if _hd_secret() and HD["root"] is not None and HD["cfg"] is not None:
        stat_add(HD["root"], HD["cfg"], "hd_ok" if hd else "hd_web")
        if not hd:
            w = HD.get("why") or "other"
            if w == "error":
                w = "error:" + str(HD.get("why_err") or "?")[:30]
            stat_add(HD["root"], HD["cfg"], "hd_why", w)
    if not wm_on(cfg):
        return data if hd else None
    try:
        return watermark_photo(data, wm_text(cfg))
    except Exception as e:
        log.info("could not put the ID on a photo (%s) - sending it as it is", e)
        return data if hd else None


def video_cover(net, url):
    """(extra fields, {name: file}) for a video of a source channel: its cover picture, size, length.
    Without them Telegram often shows a black box instead of a preview."""
    meta = VIDEO_META.get(url)
    if not meta:
        return {}, {}
    fields = {k: meta[k] for k in ("w", "h", "d") if k in meta}
    fields = {"width": fields.get("w"), "height": fields.get("h"), "duration": fields.get("d")}
    fields = {k: v for k, v in fields.items() if v}
    files = {}
    if meta.get("thumb"):
        try:
            data = net.get(meta["thumb"], binary=True, timeout=30)
            try:                                     # Telegram wants a JPEG, at most 320 px and 200 KB
                im = Image.open(io.BytesIO(data))
                im.load()
                im = im.convert("RGB")
                im.thumbnail((320, 320))
                buf = io.BytesIO()
                im.save(buf, "JPEG", quality=80)
                data = buf.getvalue()
            except Exception:
                pass
            if 200 < len(data) <= 200 * 1024:
                files["thumb"] = ("thumb.jpg", data, "image/jpeg")
        except Exception:
            pass
    return fields, files


def send_single(net, cfg, kind, url, caption):
    if kind == "video" and not url.startswith("tgfile:"):
        fields, tfiles = video_cover(net, url)
        if tfiles:                                   # upload the video together with its cover
            try:
                data = net.get(url, binary=True, timeout=180)
                if len(data) <= MAX_UPLOAD:
                    payload = {"chat_id": cfg["target_channel"], "supports_streaming": True,
                               "thumbnail": "attach://thumb"}
                    payload.update(fields)
                    if caption:
                        payload["caption"] = caption
                        payload["parse_mode"] = "HTML"
                    files = dict(tfiles, video=("video.mp4", data, "video/mp4"))
                    return call_html(net, "sendVideo", payload, files=files)
            except (NetError, ApiError) as e:
                log.info("video with cover failed (%s) - sending it the plain way", getattr(e, "desc", e))
    method = "sendPhoto" if kind == "photo" else "sendVideo"
    ref = url[7:] if url.startswith("tgfile:") else url      # a file id is sent as it is, no download
    payload = {"chat_id": cfg["target_channel"], kind: ref}
    if kind == "video":
        payload["supports_streaming"] = True
    if caption:
        payload["caption"] = caption
        payload["parse_mode"] = "HTML"
    if kind == "photo":
        data = marked_photo(net, cfg, url)
        if data:
            payload.pop(kind)
            try:
                return call_html(net, method, payload, files={kind: ("photo.jpg", data, "image/jpeg")})
            except ApiError as e:
                log.info("marked photo refused (%s) - sending the original", e.desc)
                payload[kind] = ref
    try:
        return call_html(net, method, payload)
    except ApiError as e:
        log.info("sending by link failed (%s) - uploading the file itself", e.desc)
    data = net.get(url, binary=True, timeout=180)
    if len(data) > MAX_UPLOAD:
        raise ApiError("file is bigger than the 50 MB bot limit")
    payload.pop(kind)
    fname, ctype = ("photo.jpg", "image/jpeg") if kind == "photo" else ("video.mp4", "video/mp4")
    return call_html(net, method, payload, files={kind: (fname, data, ctype)})


def send_group(net, cfg, media, caption):
    """Albums are always uploaded as files and sent as ONE album - never split into single
    messages (Telegram refuses video links, so the files are downloaded first)."""
    for i in range(0, len(media), 10):
        chunk = media[i:i + 10]
        cap = caption if i == 0 else ""
        if len(chunk) == 1:
            send_single(net, cfg, chunk[0][0], chunk[0][1], cap)
            continue
        items, files = [], {}
        for j, (kind, url) in enumerate(chunk):
            if kind == "video" and url.startswith("tgfile:"):     # a video you sent: use its file id
                it = {"type": "video", "media": url[7:], "supports_streaming": True}
                if cap and j == 0:
                    it["caption"] = cap
                    it["parse_mode"] = "HTML"
                items.append(it)
                continue
            data = marked_photo(net, cfg, url) if kind == "photo" else None
            if data is None:
                data = net.get(url, binary=True, timeout=180)
            if len(data) > MAX_UPLOAD:
                raise ApiError("file is bigger than the 50 MB bot limit")
            name = "m%d" % j
            files[name] = (name + (".jpg" if kind == "photo" else ".mp4"), data,
                           "image/jpeg" if kind == "photo" else "video/mp4")
            it = {"type": kind, "media": "attach://" + name}
            if kind == "video":
                it["supports_streaming"] = True
                fields, tfiles = video_cover(net, url)
                if tfiles:
                    files["t%d" % j] = tfiles["thumb"]
                    it["thumbnail"] = "attach://t%d" % j
                it.update(fields)
            if cap and j == 0:
                it["caption"] = cap
                it["parse_mode"] = "HTML"
            items.append(it)
        try:
            net.api("sendMediaGroup", {"chat_id": cfg["target_channel"], "media": items}, files)
        except ApiError as e:
            if "parse entities" in e.desc.lower() and cap:
                for it in items:
                    it.pop("parse_mode", None)
                    if "caption" in it:
                        it["caption"] = plain(it["caption"])
                net.api("sendMediaGroup", {"chat_id": cfg["target_channel"], "media": items}, files)
            else:
                raise
        time.sleep(1)


def deliver(net, cfg, post, text):
    net.sent = []
    try:
        _deliver(net, cfg, post, text)
    except BaseException:
        net.forget_and_delete_sent()      # never leave half of a post in the channel
        raise
    net.last_sent = list(net.sent)
    net.sent = []


def _deliver(net, cfg, post, text):
    media = post["media"]
    if not media:
        if not text:
            raise Skip("nothing to send")
        send_text(net, cfg, text)
        return
    cap = text if vis_len(text) <= 1024 else ""
    rest = "" if cap else text
    try:
        if len(media) == 1:
            send_single(net, cfg, media[0][0], media[0][1], cap)
        else:
            send_group(net, cfg, media, cap)
    except ApiError as e:
        if cfg["incomplete_post"] == "text_only" and text:
            log.info("media failed (%s) - sending text only", e.desc)
            send_text(net, cfg, text)
            return
        raise Skip("media could not be copied: %s" % e.desc)
    if rest:
        send_text(net, cfg, rest)


# --------------------------------------------------------------------------- #
# main loop
# --------------------------------------------------------------------------- #
def run_cycle(cfg, net, rules, state, state_path, dry):
    fails = run_cycle.fails
    for name in cfg["sources"]:
        # state keys are hashed, and in the cloud (public GitHub logs) names are hidden
        key = hashlib.sha1(name.lower().encode("utf-8")).hexdigest()[:10]
        label = key if IN_CLOUD else name
        try:
            page = net.get(cfg["web_base"] + name)
        except NetError as e:
            log.warning("[%s] cannot open channel page: %s", label, e)
            continue
        posts = parse_page(page)
        if not posts:
            log.warning("[%s] no posts found - is the username right and the channel public?", label)
            continue
        st = state["channels"].setdefault(key, {})
        if "last_id" not in st:
            n = max(cfg["initial_posts"], 3 if dry else 0)
            sel = posts[-n:] if n > 0 else []
            st["last_id"] = (sel[0]["id"] - 1) if sel else posts[-1]["id"]
            log.info("[%s] first run: starting after post %d", label, st["last_id"])
            if not dry:
                save_state(state_path, state)
        new = [p for p in posts if p["id"] > st["last_id"]]
        for p in new:
            tag = "%s/%d" % (label, p["id"])
            reason = skip_reason(cfg, p)
            if reason:
                log.info("[%s] skipped: %s", tag, reason)
            else:
                text = build_text(cfg, rules, p["text_html"])
                if dry:
                    log.info("[%s] WOULD POST (%d media):\n%s\n----", tag, len(p["media"]), text)
                else:
                    try:
                        deliver(net, cfg, p, text)
                        log.info("[%s] posted", tag)
                        time.sleep(cfg["delay_between_posts"])
                    except Skip as e:
                        log.warning("[%s] skipped: %s", tag, e)
                    except NetError as e:
                        log.warning("[%s] network problem, will retry: %s", tag, e)
                        break
                    except ApiError as e:
                        fails[tag] = fails.get(tag, 0) + 1
                        log.error("[%s] Telegram refused (%s) attempt %d/3", tag, e.desc, fails[tag])
                        if fails[tag] < 3:
                            break
                        log.error("[%s] giving up on this post", tag)
            if not dry:
                st["last_id"] = p["id"]
                save_state(state_path, state)


run_cycle.fails = {}

# --------------------------------------------------------------------------- #
# control from inside Telegram (on/off, review of suspected ads)
# --------------------------------------------------------------------------- #
BTN_OFF, BTN_ON, BTN_STATUS, BTN_REVIEW = "⏸ خاموش", "▶️ روشن", "📊 وضعیت", "🔍 مشکوک‌ها"
BTN_CR_ON, BTN_CR_OFF, BTN_CR_AUTO = "🚨 بحران روشن", "🛑 بحران خاموش", "🤖 بحران خودکار"
BTN_SP_NORMAL, BTN_SP_BOOST = "🐢 نرمال (۱ تا ۶ پست)", "🚀 بوست (۷ تا ۱۰ پست)"
BTN_SRC, BTN_BAN, BTN_HOURS, BTN_NOW = "📋 منبع‌ها", "🚫 کلمات ممنوع", "⏰ ساعت‌ها", "⚡ ارسال همین الان"
SEED_SOURCES = ["Daneshjoo", "FilmFarsiOrg", "Radiokocsher"]
BTN_SPEED, BTN_CRMENU, BTN_MORE = "🎚 سرعت ارسال", "🚨 بحران", "⚙️ بیشتر"
BTN_DEST = "🎯 مقصدها"
BTN_SUGG = "🔭 پیشنهاد کانال"
ALL_BTNS = {BTN_OFF, BTN_ON, BTN_STATUS, BTN_REVIEW, BTN_CR_ON, BTN_CR_OFF, BTN_CR_AUTO, BTN_SP_NORMAL, BTN_SP_BOOST,
            BTN_SRC, BTN_BAN, BTN_HOURS, BTN_NOW, BTN_SPEED, BTN_CRMENU, BTN_MORE, BTN_DEST, BTN_SUGG}
HELP_TEXT = ("📖 راهنما\n"
             "• 📊 وضعیت: حال ربات و توضیح آخرین دور\n"
             "• ⚡ ارسال همین الان: یک دور فوری\n"
             "• ▶️ روشن / ⏸ خاموش: شروع و توقف ارسال\n"
             "• 🎚 سرعت ارسال: کم، متوسط، زیاد، دستی (بازه‌ی دلخواه) یا خودکار (فرمول ساعت و تعطیلی)\n"
             "• 🚨 بحران: روشن، خاموش یا خودکار\n"
             "• 📋 منبع‌ها: لیست کانال‌های مبدا؛ اضافه کردن: /add name ، حذف: /del name ، بی‌صدا: /mute name 3\n"
             "• ⚙️ بیشتر: کلمات ممنوع، ساعت‌های پربازدید، بررسی مشکوک‌ها\n"
             "• 🎯 مقصدها: چند کانال مقصد با منبع‌ها و تنظیمات جدا؛ /dest add @channel ، /dest use 2\n"
             "• 🏷 لیبل کانال روی عکس: اگر روی عکسِ یک پست آی‌دی/لینکِ یک کانال تلگرامی نوشته شده باشد، کل پست ارسال نمی‌شود؛ روشن/خاموش: /imglabel\n"
             "• 🌅 فیلتر پیام تبریک بی‌محتوا (تاریخ + دعا و صبح‌بخیر): قطعی‌ها رد می‌شوند، مرزی‌ها برای تأیید شما می‌آیند؛ روشن/خاموش: /greet\n"
             "• 📎 آی‌دیِ دومِ یک منبع: «📋 منبع‌ها» ← دکمه‌ی 📎 کنار نام کانال ← «افزودن آی‌دی دوم» (یا در پیامِ مشکوک دکمه‌ی 📎 را بزنید). نوشتنی: /alias کانال آیدی_دوم\n"
             "• 🔭 پیشنهاد کانال: هر بار کانال‌های تازه‌تری پیدا می‌کند (مشابه‌ها، مشابهِ مشابه‌ها، فورواردها)؛ فقط کانالِ تازه و بدون تبلیغ\n"
             "• هر پستی را برای ربات فوروارد کنید، همان لحظه در کانال گذاشته می‌شود.\n"
             "• دستورها: /speed low|mid|high|auto ، /manual 8-10 ، /menu")

# texts of older keyboards still work until the phone refreshes its buttons
OLD_CR = {"🚨 بحران: روشن": BTN_CR_ON, "🛑 بحران: خاموش": BTN_CR_OFF, "🤖 بحران: خودکار": BTN_CR_AUTO}
OLD_HOURS, OLD_REVIEW = "⏰ ساعت‌های پربازدید", "🔍 بررسی مشکوک‌ها (روشن/خاموش)"


def btn(t):
    return {"text": t}


MENU_KB = {"keyboard": [[btn(BTN_STATUS), btn(BTN_NOW)],
                        [btn(BTN_ON), btn(BTN_OFF)],
                        [btn(BTN_SRC), btn(BTN_DEST), btn(BTN_MORE)]],
           "resize_keyboard": True}      # not persistent: the keyboard icon next to the message box hides it



# ---------------------------------------------------------------------------- #
# posting speed: low / mid / high / manual range / automatic (hour and holiday table)
# ---------------------------------------------------------------------------- #
SPEED_FIXED = {"low": ("کم", 1, 2), "mid": ("متوسط", 2, 4), "high": ("زیاد", 6, 8)}
# automatic: posts per HOUR, by hour of the day (Iran time). W = normal days, H = Thursday noon..Friday evening
AUTO_W = [(0, 1, 4, 5), (1, 7, 0, 1), (7, 11, 3, 4), (11, 16, 2, 3), (16, 20, 3, 4), (20, 24, 4, 5)]
AUTO_H = [(0, 2, 6, 6), (2, 8, 0, 1), (8, 12, 4, 4), (12, 17, 4, 4), (17, 20, 4, 5), (20, 24, 6, 6)]
_DIG = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")


def speed_mode(state):
    m = state.get("speed")
    return m if m in ("low", "mid", "high", "manual", "auto") else "auto"      # older values: auto


def parse_range(text, top=15):
    """'8 تا 10', '8-10', '۸ الی ۱۰', '8' -> (8, 10) / (8, 8); None when there is no number."""
    t = (text or "").translate(_DIG)
    m = re.search(r"(\d{1,3})\s*(?:تا|الی|الي|to|[-–—~،,/]|\s)\s*(\d{1,3})", t) or re.search(r"(\d{1,3})", t)
    if not m:
        return None
    a = int(m.group(1))
    b = int(m.group(2)) if m.lastindex and m.lastindex >= 2 else a
    lo, hi = sorted((a, b))
    lo, hi = max(1, min(lo, top)), max(1, min(hi, top))
    return lo, hi


def auto_rate(cfg, now):
    """(low, high posts per hour, is_holiday, hour) wanted right now by the automatic formula."""
    lt = time.gmtime(now + int(cfg["utc_offset_minutes"]) * 60)
    wd, h = lt.tm_wday, lt.tm_hour                         # Monday = 0 ... Thursday = 3, Friday = 4
    holiday = (wd == 3 and h >= 12) or (wd == 4 and h < 20) or (wd == 4 and False)
    for a, b, lo, hi in (AUTO_H if holiday else AUTO_W):
        if a <= h < b:
            return lo, hi, holiday, h
    return 3, 4, holiday, h


def mean_gap(cfg, night):
    a, b = cfg["night_interval_minutes"] if night else cfg["interval_minutes"]
    return (float(a) + float(b)) / 2.0


def round_target(cfg, state, now):
    """(how many posts this round should end with, is it a quiet-night round, short description)."""
    mode = speed_mode(state)
    if mode in SPEED_FIXED:
        name, lo, hi = SPEED_FIXED[mode]
        return random.randint(lo, hi), False, "%s (%d تا %d پست در هر دور)" % (name, lo, hi)
    if mode == "manual":
        lo, hi = state.get("manual_range") or [2, 4]
        return random.randint(int(lo), int(hi)), False, "دستی (%d تا %d پست در هر دور)" % (lo, hi)
    lo, hi, holiday, h = auto_rate(cfg, now)
    night = hi <= 1
    x = random.uniform(lo, hi) * mean_gap(cfg, night) / 60.0
    n = int(x) + (1 if random.random() < x - int(x) else 0)
    if night:
        n = min(n, int(cfg["night_max_posts"]))
    return n, night, "خودکار (%s، ساعت %d: %s پست در ساعت)" % (
        "تعطیلی" if holiday else "روز عادی", h, ("%d تا %d" % (lo, hi)) if lo != hi else str(lo))


def _speed_line(cfg, state, now=None):
    now = now or time.time()
    mode = speed_mode(state)
    rounds = 1440.0 / mean_gap(cfg, False)
    if mode in SPEED_FIXED:
        name, lo, hi = SPEED_FIXED[mode]
        return "🎚 سرعت: %s (%d تا %d پست در هر دور)" % (name, lo, hi)
    if mode == "manual":
        lo, hi = state.get("manual_range") or [2, 4]
        return "🎚 سرعت: دستی (%d تا %d پست در هر دور)" % (lo, hi)
    lo, hi, holiday, h = auto_rate(cfg, now)
    return "🎚 سرعت: 🤖 خودکار — الان ساعت %d و %s: %s پست در ساعت" % (
        h, "زمان تعطیلی (پنجشنبه ظهر تا جمعه)" if holiday else "روز عادی", ("%d تا %d" % (lo, hi)) if lo != hi else str(lo))


def _speed_apply(cfg, state, mode, rng=None):
    """Switch the speed and return the full explanation for the owner."""
    rounds = 1440.0 / mean_gap(cfg, False)
    tail = ("\n\nهمه‌ی فیلترها مثل قبل اجرا می‌شوند (تبلیغ، لینک، فوروارد، ریپلای، تکراری...) و عدد بالا تعداد "
            "پستِ نهاییِ ارسال‌شده است. اگر بعد از فیلترها به این تعداد نرسید، ربات از هر کانال پست‌های کمی قدیمی‌تر "
            "را هم (تا %d پست آخر و حداکثر %d دقیقه قدیمی) بررسی می‌کند؛ باز هم اگر پست قابل‌ارسال کافی نبود، همان تعدادِ "
            "موجود را می‌فرستد. اگر «بحران» روشن باشد، قانون خودش اولویت دارد." % (
                int(cfg["widen_max_layers"]), int(cfg["widen_max_age_minutes"])))
    state["next_run_ts"] = 0                          # start with the new speed in the next loop
    if mode in SPEED_FIXED:
        name, lo, hi = SPEED_FIXED[mode]
        state["speed"] = mode
        return ("%s حالت «%s» روشن شد.\nاز دور بعدی (همین حالا شروع می‌شود) هر دور %d تا %d پست می‌گذارم. دورها هر ۳۰ تا ۴۰ "
                "دقیقه‌اند (حدود %d دور در شبانه‌روز)، یعنی اگر پست قابل‌ارسال کافی باشد حدود %d تا %d پست در روز." % (
                    {"low": "🐢", "mid": "⚖️", "high": "🚀"}[mode], name, lo, hi, rounds, lo * rounds, hi * rounds) + tail)
    if mode == "manual":
        lo, hi = rng
        state["speed"] = "manual"
        state["manual_range"] = [lo, hi]
        state.pop("await_manual", None)
        return ("✏️ حالت «دستی» روشن شد.\nاز دور بعدی هر دور %s پست می‌گذارم (هر دور یک عدد تصادفی در این بازه). "
                "دورها هر ۳۰ تا ۴۰ دقیقه‌اند، یعنی اگر پست قابل‌ارسال کافی باشد حدود %d تا %d پست در روز." % (
                    ("%d تا %d" % (lo, hi)) if lo != hi else str(lo), lo * rounds, hi * rounds) + tail)
    state["speed"] = "auto"
    return ("🤖 حالت «خودکار» روشن شد. از این به بعد دقیقاً طبق این فرمول پست می‌گذارم (ساعت به وقت ایران):\n\n"
            "📅 روز عادی (شنبه تا پنجشنبه تا ظهر) — پست در هر ساعت:\n"
            "• ۰۰ تا ۰۱: ۴ تا ۵\n"
            "• ۰۱ تا ۰۷: ۰ تا ۱ (نیمه‌خاموش)\n"
            "• ۰۷ تا ۱۱: ۳ تا ۴\n"
            "• ۱۱ تا ۱۶: ۲ تا ۳\n"
            "• ۱۶ تا ۲۰: ۳ تا ۴\n"
            "• ۲۰ تا ۲۴: ۴ تا ۵\n"
            "جمع: حدود ۶۰ تا ۷۰ پست در شبانه‌روز.\n\n"
            "🎉 تعطیلی (پنجشنبه از ساعت ۱۲ تا جمعه ساعت ۲۰) — پست در هر ساعت:\n"
            "• ۰۰ تا ۰۲: ۶\n"
            "• ۰۲ تا ۰۸: ۰ تا ۱\n"
            "• ۰۸ تا ۱۲: ۴\n"
            "• ۱۲ تا ۱۷: ۴\n"
            "• ۱۷ تا ۲۰: ۴ تا ۵\n"
            "• ۲۰ تا ۲۴: ۶\n"
            "جمع: حدود ۸۰ تا ۸۵ پست در شبانه‌روز. جمعه شب بعد از ساعت ۲۰ دوباره مثل روز عادی می‌شود.\n\n"
            "🧮 محاسبه‌ی هر دور: نرخ ساعتِ فعلی (یک عدد تصادفی بین کمینه و بیشینه) × طول دور (حدود ۳۵ دقیقه ÷ ۶۰). "
            "مثلاً ساعت ۲۱ روز عادی: ۴ تا ۵ پست در ساعت × ۰٫۵۸ ≈ ۲ تا ۳ پست در هر دور. اعشار تصادفی گرد می‌شود؛ "
            "پس در ساعت‌های کم‌پست بعضی دورها پستی ندارند و بعضی یکی می‌فرستند." + tail
            + "\n\n" + speed_line(cfg, state))


_FA = str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")


def speed_apply(cfg, state, mode, rng=None):
    return _speed_apply(cfg, state, mode, rng).translate(_FA)


def speed_line(cfg, state, now=None):
    return _speed_line(cfg, state, now).translate(_FA)


def speed_menu():
    kb = {"inline_keyboard": [
        [{"text": "🐢 کم", "callback_data": "tx:sp_low"}, {"text": "⚖️ متوسط", "callback_data": "tx:sp_mid"}],
        [{"text": "🚀 زیاد", "callback_data": "tx:sp_high"}, {"text": "🤖 خودکار", "callback_data": "tx:sp_auto"}],
        [{"text": "✏️ تنظیم دستی", "callback_data": "tx:sp_manual"}]]}
    return kb


def speed_menu_text(cfg, state):
    return ("🎚 سرعت ارسال را انتخاب کنید (تعداد پستِ نهایی هر دور، بعد از همه‌ی فیلترها):\n"
            "🐢 کم: ۱ تا ۲ • ⚖️ متوسط: ۲ تا ۴ • 🚀 زیاد: ۶ تا ۸\n"
            "✏️ دستی: خودتان بازه را می‌نویسید (مثلاً ۸ تا ۱۰)\n"
            "🤖 خودکار: با ساعت شبانه‌روز و تعطیلات خودش تنظیم می‌کند\n\n"
            "الان: " + speed_line(cfg, state))


def crisis_menu():
    return {"inline_keyboard": [[{"text": "🚨 روشن", "callback_data": "tx:cr_on"}, {"text": "🛑 خاموش", "callback_data": "tx:cr_off"},
                                 {"text": "🤖 خودکار", "callback_data": "tx:cr_auto"}]]}


def more_menu(state):
    return {"inline_keyboard": [[{"text": "🎚 سرعت ارسال", "callback_data": "tx:speed"}, {"text": "🚨 بحران", "callback_data": "tx:crisis"}],
                                [{"text": "🔭 پیشنهاد کانال", "callback_data": "tx:sugg"}, {"text": "🚫 کلمات ممنوع", "callback_data": "tx:ban"}],
                                [{"text": "⏰ ساعت‌های پربازدید", "callback_data": "tx:hours"}, {"text": "🔍 مرور مشکوک‌ها", "callback_data": "tx:review"}],
                                [{"text": "🌅 فیلتر پیام تبریک", "callback_data": "tx:greet"}, {"text": "🏷 لیبل روی عکس", "callback_data": "tx:imglabel"}],
                                [{"text": "📖 راهنما", "callback_data": "tx:help"}]]}


TX_MAP = {"sp_low": "/speed low", "sp_mid": "/speed mid", "sp_high": "/speed high", "sp_auto": "/speed auto",
          "sp_manual": "/manual", "cr_on": BTN_CR_ON, "cr_off": BTN_CR_OFF, "cr_auto": BTN_CR_AUTO,
          "dest_add": "/dest add", "sugg": "🔭 پیشنهاد کانال", "ban": BTN_BAN, "hours": BTN_HOURS, "review": BTN_REVIEW, "help": "/help"}
TX_MAP["greet"] = "/greet"
TX_MAP["imglabel"] = "/imglabel"
TX_MAP["alias"] = "/alias"
TX_MAP["speed"] = BTN_SPEED
TX_MAP["crisis"] = BTN_CRMENU


def hours_update(cfg, net, state, now):
    """About every 3 hours read the public page of OUR channel and note the views of posts that are
    6-14 hours old, grouped by the Iran hour they were published. Needs a public channel."""
    if now - state.get("hv_ts", 0) < 3 * 3600:
        return
    state["hv_ts"] = int(now)
    name = normalize_source(str(cfg.get("target_channel", "")))
    if not re.match(r"^[A-Za-z][A-Za-z0-9_]{3,31}$", name):
        return
    try:
        posts = parse_page(net.get(cfg["web_base"] + name))
    except Exception:                              # statistics must never disturb posting
        log.info("could not read the destination page for the hour statistics")
        return
    hv, seen = state.setdefault("hv", {}), state.setdefault("hv_seen", [])
    for p in posts:
        if p.get("views") is None or p.get("ts") is None or p["id"] in seen:
            continue
        if not 6 * 3600 <= now - p["ts"] <= 14 * 3600:
            continue
        hour = str(time.gmtime(p["ts"] + int(cfg["utc_offset_minutes"]) * 60).tm_hour)
        b = hv.setdefault(hour, [0, 0])
        b[0] += p["views"]
        b[1] += 1
        seen.append(p["id"])
    del seen[:-300]


def hours_text(state):
    rows = [(int(h), b[0] / b[1], b[1]) for h, b in (state.get("hv") or {}).items() if b[1] >= 2]
    total = sum(b[1] for b in (state.get("hv") or {}).values())
    if total < 15 or not rows:
        return ("⏰ هنوز داده‌ی کافی نیست (%d پست سنجیده شده). ربات هر چند ساعت بازدید پست‌های ۶ تا ۱۴ ساعت "
                "پیشِ کانال خودتان را می‌خواند؛ بعد از چند روز اینجا ساعت‌های پربازدید را می‌بینید." % total)
    rows.sort(key=lambda r: -r[1])
    lines = ["⏰ بهترین ساعت‌های انتشار (به وقت ایران، میانگین بازدید هر پست، %d پست سنجیده شده):" % total]
    for h, avg, n in rows[:5]:
        lines.append("• %02d:00 تا %02d:59  ←  %d بازدید (از %d پست)" % (h, h, avg, n))
    worst = rows[-1]
    if len(rows) > 5:
        lines.append("کم‌بازدیدترین: %02d:00 با %d بازدید" % (worst[0], worst[1]))
    lines.append("\nبازدید پست‌ها وقتی ۶ تا ۱۴ ساعت از انتشارشان گذشته ثبت می‌شود تا با هم قابل مقایسه باشند. "
                 "ربات خودش ساعت ارسال را عوض نمی‌کند؛ این فقط راهنمای شماست.")
    return "\n".join(lines)


# ---- sources / banned words managed from the bot (kept in state.json, on top of the secret config) ----
def apply_overrides(cfg, state):
    """Merge what you changed in the bot with the base config: added/removed sources, banned words."""
    base_src = cfg.setdefault("_base_sources", list(cfg["sources"]))
    base_ad = cfg.setdefault("_base_ad", list(cfg["ad_keywords"]))
    now = time.time()
    mu = state.get("muted") or {}
    for k in [k for k, v in mu.items() if v <= now]:
        mu.pop(k)
    gone = {x.lower() for x in state.get("src_del", [])}
    srcs, seen = [], set()
    for s in list(base_src) + list(state.get("src_add", [])):
        if s.lower() not in gone and s.lower() not in seen:
            seen.add(s.lower())
            srcs.append(s)
    if srcs or cfg.get("_allow_empty"):
        cfg["sources"] = srcs
    off = {w.lower() for w in state.get("ban_off", [])}
    ads = [w for w in base_ad if w.lower() not in off]
    ads += [w for w in state.get("ban_words", []) if w.lower() not in {a.lower() for a in ads}]
    cfg["ad_keywords"] = ads
    cfg.setdefault("_base_greet", bool(cfg.get("greeting_filter", True)))
    cfg["greeting_filter"] = cfg["_base_greet"] and not state.get("greet_off")
    cfg.setdefault("_base_imglabel", bool(cfg.get("skip_image_labels", True)))
    cfg["skip_image_labels"] = cfg["_base_imglabel"] and not state.get("imglabel_off")
    al = {}
    for k_, v_ in list((cfg.get("source_aliases") or {}).items()) + list((state.get("src_alias") or {}).items()):
        al.setdefault(str(k_).lstrip("@").lower(), set()).update(str(x).lstrip("@").lower() for x in (v_ or []))
    SRC_ALIAS.clear()
    SRC_ALIAS.update(al)


def is_muted(state, name):
    return (state.get("muted") or {}).get(name.lower(), 0) > time.time()


FOREVER_DAYS = 3650
SRC_ACTS = ("mt", "dl", "ps", "ad", "ar", "ax", "sv", "sl", "mz", "mc")


def fmt_left(sec):
    if sec > 1000 * 86400:
        return "تا اطلاع بعد"
    return "%d ساعت" % max(1, round(sec / 3600)) if sec < 2 * 86400 else "%d روز" % round(sec / 86400)


def mute_phrase(sec):
    return "تا اطلاع بعد" if sec > 1000 * 86400 else "برای %s" % fmt_left(sec)


def alias_name(x):
    """One token -> an alias: 'name' (lower case) or '+hash' for an invite link; None when it is neither."""
    x = (x or "").strip()
    iv = re.match(r"^(?:https?://)?(?:www\.)?(?:t|telegram)\.me/(?:\+|joinchat/)([A-Za-z0-9_-]{6,})/?$", x, re.I)
    if iv:
        return "+" + iv.group(1)
    m = re.match(r"^(?:(?:https?://)?(?:www\.)?(?:t|telegram)\.me/)?@?([A-Za-z][A-Za-z0-9_]{3,31})/?(?:\?\S*)?$", x, re.I)
    return m.group(1).lower() if m else None


def alias_show(a):
    return a if a.startswith("+") else "@" + a


def alias_swap(text, name, target):
    """After the owner confirms that @name is the source's second id: put OUR id in its place."""
    t = str(target or "").lstrip("@")
    if not text or not re.match(r"^[A-Za-z][A-Za-z0-9_]{3,31}$", t) or name.startswith("+"):
        return text
    nm = re.escape(name)
    text = re.sub(r"(?i)(?:https?://)?(?:t|telegram)\.me/%s(?![A-Za-z0-9_])" % nm, "https://t.me/" + t, text)
    return re.sub(r"(?i)@%s(?![A-Za-z0-9_])" % nm, "@" + t, text)


def alias_panel(cfg, state, src, note=""):
    """Everything about ONE source: mute (any days / until you unmute), second id, delete."""
    pre = (cfg["_pid"] + "|") if cfg.get("_pid") else ""
    al = (state.get("src_alias") or {}).get(src.lower(), [])
    left = (state.get("muted") or {}).get(src.lower(), 0) - time.time()
    lines = [note, ""] if note else []
    lines.append("📌 %s\nhttps://t.me/%s" % (src, src))
    lines.append("")
    lines.append(("🔇 بی‌صدا: %s" % ("تا اطلاع بعد (خودتان باز کنید)" if left > 1000 * 86400 else fmt_left(left) + " دیگر"))
                 if left > 0 else "🟢 فعال است؛ پست‌هایش ارسال می‌شود")
    lines.append("")
    lines.append("📎 آی‌دیِ دومِ «%s»" % src)
    lines.append("\n".join("• " + alias_show(a) for a in al) if al else "هنوز آی‌دیِ دومی ثبت نشده.")
    lines.append("(اگر این کانال زیر پست‌هایش آی‌دی یا لینکِ دومی هم می‌گذارد، اضافه‌اش کنید تا «تبلیغ» حساب نشود.)")
    def mz(n_):
        return "mz:%s%s~%d" % (pre, src, n_)
    rows = [[{"text": "🔇 %s روز" % fa(n_), "callback_data": mz(n_)} for n_ in (1, 3, 7)],
            [{"text": "🔇 %s روز" % fa(30), "callback_data": mz(30)}, {"text": "🔇 تا اطلاع بعد", "callback_data": mz(FOREVER_DAYS)}],
            [{"text": "✏️ تعداد روز دلخواه", "callback_data": "mc:" + pre + src}]]
    if left > 0:
        rows.append([{"text": "🔊 باز کردن (پایان بی‌صدا)", "callback_data": mz(-1)}])
    rows.append([{"text": "➕ افزودن آی‌دی دوم", "callback_data": "ad:" + pre + src}])
    for i, a in enumerate(al):
        rows.append([{"text": "🗑 حذف " + alias_show(a), "callback_data": "ar:%s%s~%d" % (pre, src, i)}])
    rows.append([{"text": "🗑 حذف این منبع", "callback_data": "dl:" + pre + src},
                 {"text": "↩️ برگشت", "callback_data": "sv:" + pre + "x"}])
    return "\n".join(lines), {"inline_keyboard": rows}


def sources_view(cfg, state):
    """One full-width button per source (the whole name fits); tapping it opens that source's own panel."""
    rows, lines = [], ["📋 منبع‌های فعلی (%d):" % len(cfg["sources"])]
    pre = (cfg["_pid"] + "|") if cfg.get("_pid") else ""
    for s in cfg["sources"]:
        left = (state.get("muted") or {}).get(s.lower(), 0) - time.time()
        al = (state.get("src_alias") or {}).get(s.lower(), [])
        lines.append("• %s%s%s" % (s, "  🔇 بی‌صدا، %s" % (fmt_left(left) if left > 1000 * 86400 else fmt_left(left) + " دیگر") if left > 0 else "",
                                   "  📎 " + "، ".join(alias_show(a) for a in al) if al else ""))
        label = ("🔇 " if left > 0 else "🟢 ") + s + (" 📎%d" % len(al) if al else "")
        rows.append([{"text": label, "callback_data": "ps:" + pre + s}])
    lines.append("\n👆 روی نامِ هر کانال بزنید: بی‌صدا (هر چند روز یا تا اطلاع بعد)، آی‌دیِ دوم، حذف.")
    lines.append("➕ منبع جدید: لینک یا آیدی‌اش را همین‌جا بفرستید.")
    if cfg["sources"]:
        rows.append([{"text": "🔗 لینک مستقیم همه‌ی منبع‌ها", "callback_data": "sl:" + pre + "x"}])
    return "\n".join(lines), {"inline_keyboard": rows}


def bans_text(cfg, state):
    mine = state.get("ban_words", [])
    off = state.get("ban_off", [])
    base = [w for w in cfg.get("_base_ad", cfg["ad_keywords"]) if w.lower() not in {x.lower() for x in off}]
    lines = ["🚫 کلمات ممنوعِ شما (%d): %s" % (len(mine), "، ".join(mine) or "هیچ"),
             "کلمات ممنوعِ پیش‌فرض (%d): %s" % (len(base), "، ".join(base)),
             "\nاضافه: /ban کلمه\nحذف (از هر دو لیست): /unban کلمه",
             "هر پستی که این کلمه‌ها را داشته باشد ارسال نمی‌شود."]
    if off:
        lines.insert(2, "پیش‌فرض‌های غیرفعال‌شده: " + "، ".join(off))
    return "\n".join(lines)


def add_source(cfg, net, state, raw):
    name = normalize_source(raw)
    if not re.match(r"^[A-Za-z][A-Za-z0-9_]{3,31}$", name):
        return "❌ آیدی کانال درست نیست: %s" % raw
    cfg0, root = hub_of(cfg, state)
    if any(p[1]["target_channel"].lower().lstrip("@") == name.lower() for p in profiles(cfg0, root)):
        return ("❌ %s یکی از «مقصدهای» ربات است و نمی‌شود آن را منبع گذاشت. "
                "اگر می‌خواستید مقصد اضافه کنید: /dest add @%s" % (name, name))
    if name.lower() in {s.lower() for s in cfg["sources"]}:
        return "این کانال از قبل در لیست هست."
    try:
        posts = parse_page(net.get(cfg["web_base"] + name))
    except NetError:
        posts = []
    if not posts:
        return "❌ کانالی عمومی با این نام پیدا نشد یا پستی نداشت: %s" % name
    state["src_del"] = [x for x in state.get("src_del", []) if x.lower() != name.lower()]
    if name.lower() not in {s.lower() for s in cfg.get("_base_sources", [])}:
        state.setdefault("src_add", []).append(name)
    state.setdefault("channels", {}).setdefault(src_key(name), {})["last_id"] = posts[-1]["id"]
    apply_overrides(cfg, state)
    return "✅ %s اضافه شد. از پست‌های بعدی‌اش استفاده می‌شود (پست‌های قدیمی نه)." % name


def del_source(cfg, state, raw):
    name = normalize_source(raw)
    real = next((s for s in cfg["sources"] if s.lower() == name.lower()), None)
    if not real:
        return "این کانال در لیست نیست: %s" % raw
    if len(cfg["sources"]) <= 1 and not cfg.get("_allow_empty"):
        return "❌ آخرین منبع را نمی‌شود حذف کرد."
    state["src_add"] = [x for x in state.get("src_add", []) if x.lower() != real.lower()]
    if real.lower() in {s.lower() for s in cfg.get("_base_sources", [])}:
        state.setdefault("src_del", []).append(real)
    (state.get("muted") or {}).pop(real.lower(), None)
    apply_overrides(cfg, state)
    return "🗑 %s حذف شد." % real


def source_button(cfg, net, state, cb):
    """Inline buttons under the sources list: mute / unmute (mt:) and delete (dl:)."""
    act, _, name = (cb.get("data") or "").partition(":")
    if act == "sl":
        links = "\n".join("%d) https://t.me/%s" % (i, x) for i, x in enumerate(cfg["sources"], 1))
        m = cb.get("message") or {}
        try:
            net.api("sendMessage", {"chat_id": m["chat"]["id"], "text": "🔗 لینک مستقیم منبع‌ها (%d):\n\n%s" % (len(cfg["sources"]), links or "منبعی نیست"),
                                    "disable_web_page_preview": True})
        except (ApiError, NetError, KeyError):
            pass
        try:
            net.api("answerCallbackQuery", {"callback_query_id": cb["id"]})
        except (ApiError, NetError):
            pass
        return
    if act in ("ps", "ad", "ar", "ax", "sv", "mz", "mc"):
        return alias_button(cfg, net, state, cb, act, name)
    real = next((s for s in cfg["sources"] if s.lower() == name.lower()), None)
    note = "این کانال در لیست نیست"
    if real:
        mu = state.setdefault("muted", {})
        if act == "mt":
            if is_muted(state, real):
                mu.pop(real.lower(), None)
                note = "🔊 %s دوباره فعال شد" % real
            else:
                mu[real.lower()] = int(time.time() + 86400)
                note = "🔇 %s برای ۱ روز بی‌صدا شد" % real
        else:
            note = del_source(cfg, state, real)
    text, kb = sources_view(cfg, state)
    m = cb.get("message") or {}
    try:
        net.api("editMessageText", {"chat_id": m["chat"]["id"], "message_id": m["message_id"],
                                    "text": text, "reply_markup": kb})
    except (ApiError, NetError, KeyError):
        pass
    try:
        net.api("answerCallbackQuery", {"callback_query_id": cb["id"], "text": note[:150]})
    except (ApiError, NetError):
        pass


def alias_button(cfg, net, state, cb, act, name):
    """📎 (ps:) panel of one source, ➕ (ad:) wait for the id, ❌ (ax:) cancel, 🗑 (ar:) remove one, ↩️ (sv:) back."""
    idx = None
    if act in ("ar", "mz"):
        name, _, i_ = name.partition("~")
        idx = int(i_) if re.match(r"^-?\d+$", i_) else -2
    real = next((s for s in cfg["sources"] if s.lower() == name.lower()), None)
    note = ""
    if act == "sv":
        state.pop("await_alias", None)
        state.pop("await_mute", None)
        text, kb = sources_view(cfg, state)
        state["await_src"] = int(time.time())
    elif not real:
        note = "این کانال در لیست نیست"
        text, kb = sources_view(cfg, state)
    elif act == "ad":
        state["await_alias"] = {"src": real, "t": int(time.time())}
        state.pop("await_src", None)
        state.pop("await_mute", None)
        text = ("✏️ آی‌دی یا لینکِ دومِ «%s» را همین‌جا بفرستید.\n\nمثال: @abc یا https://t.me/abc یا لینکِ دعوتِ کانال.\n"
                "چند تا را هم می‌توانید پشت سر هم، با فاصله، بفرستید.") % real
        kb = {"inline_keyboard": [[{"text": "❌ انصراف", "callback_data": "ax:" + ((cfg["_pid"] + "|") if cfg.get("_pid") else "") + real}]]}
    elif act == "mc":
        state["await_mute"] = {"src": real, "t": int(time.time())}
        state.pop("await_src", None)
        state.pop("await_alias", None)
        text = "✏️ «%s» چند روز بی‌صدا شود؟\n\nفقط یک عدد بفرستید، مثلاً ۵ یا ۱۴ یا ۹۰. (برای «تا اطلاع بعد» دکمه‌ی خودش را بزنید.)" % real
        kb = {"inline_keyboard": [[{"text": "❌ انصراف", "callback_data": "ax:" + ((cfg["_pid"] + "|") if cfg.get("_pid") else "") + real}]]}
    else:
        if act == "ax":
            state.pop("await_alias", None)
            state.pop("await_mute", None)
        elif act == "mz":
            mu = state.setdefault("muted", {})
            if idx == -1:
                mu.pop(real.lower(), None)
                note = "🔊 %s دوباره فعال شد" % real
            elif idx > 0:
                mu[real.lower()] = int(time.time() + idx * 86400)
                note = "🔇 %s %s بی‌صدا شد" % (real, mute_phrase(idx * 86400))
        elif act == "ar":
            al = state.setdefault("src_alias", {})
            cur = al.get(real.lower(), [])
            if 0 <= idx < len(cur):
                note = "🗑 %s حذف شد" % alias_show(cur.pop(idx))
            if not cur:
                al.pop(real.lower(), None)
            apply_overrides(cfg, state)
        text, kb = alias_panel(cfg, state, real)
    m = cb.get("message") or {}
    try:
        net.api("editMessageText", {"chat_id": m["chat"]["id"], "message_id": m["message_id"], "text": text, "reply_markup": kb})
    except (ApiError, NetError, KeyError):
        pass
    try:
        net.api("answerCallbackQuery", {"callback_query_id": cb["id"], "text": note[:150]} if note else {"callback_query_id": cb["id"]})
    except (ApiError, NetError):
        pass


def _img_info(data):
    try:
        im = Image.open(io.BytesIO(data))
        return "%d×%d پیکسل، %d کیلوبایت" % (im.size[0], im.size[1], len(data) // 1024)
    except Exception:
        return "%d کیلوبایت" % (len(data) // 1024)


# --------------------------------------------------------------------------- #
# channel suggestions (needs the helper account): similar channels of your sources, checked by our own filters
# --------------------------------------------------------------------------- #
def persian_share(texts):
    letters = fa_ = 0
    for t in texts:
        for ch in t:
            if ch.isalpha():
                letters += 1
                if "\u0600" <= ch <= "\u06ff":
                    fa_ += 1
    return (fa_ / float(letters)) if letters else 0.0


def page_members(page):
    """Number of members written in the public page header (e.g. '12.3K subscribers'), or None."""
    m = re.search(r'counter_value">\s*([\d.,]+)\s*([KkMm]?)\s*</span>\s*<span class="counter_type">\s*(?:subscribers|members)', page)
    return parse_views(m.group(1), m.group(2)) if m else None


def check_candidate(cfg, net, name, now, members=None):
    """None if the channel is not good enough, else {score, sample, n, ms, members}: public page, alive, Persian, mostly postable,
    big enough, and mostly photos/videos (not a text channel)."""
    try:
        page = net.get(cfg["web_base"] + name)
        posts = parse_page(page)
    except NetError:
        return None
    members = members or page_members(page)
    if int(cfg.get("suggest_min_members", 100000)) and (not members or members < int(cfg.get("suggest_min_members", 100000))):
        return None
    if len(posts) < 6:
        return None
    last = posts[-12:]
    newest = max((p["ts"] or 0) for p in last)
    if not newest or now - newest > 3 * 86400:
        return None
    texts = [plain(p["text_html"]) for p in last if p["text_html"]]
    if texts and persian_share(texts) < 0.5:
        return None
    good = [p for p in last if (p["media"] or plain(p["text_html"]).strip()) and not skip_reason(cfg, p)]
    score = len(good) / float(len(last))
    if score < 0.5:
        return None
    ms = sum(1 for p in last if p["media"]) / float(len(last))
    if float(cfg.get("suggest_min_media", 0.5)) > 0 and (
            ms < float(cfg.get("suggest_min_media", 0.5)) or sum(1 for p in last if p["media"]) < 4):
        return None
    sample = ""
    for p in reversed(good):
        t = plain(p["text_html"]).strip().replace("\n", " ")
        sample = (t[:90] + ("…" if len(t) > 90 else "")) if t else ("[عکس]" if p["media"] else "")
        if sample:
            break
    return {"score": score, "sample": sample, "n": len(good), "ms": ms, "members": members}


SUGG_STOP = set("این برای است بود شود شده کرد کنید کنند باشد اینکه همچنین بعد قبل بیشتر کمتر خیلی بسیار همه هیچ چند چون "
                "اما اگر هنوز فقط حتی دیگر روز امروز ایران تهران عضو کانال لینک".split())


def sugg_auto_keywords(cfg, net, n=2):
    """The most frequent real words of the sources' recent posts -> search phrases for the SAME theme."""
    cnt = {}
    names = list(cfg["sources"])
    random.shuffle(names)
    for nm in names[:3]:
        try:
            posts = parse_page(net.get(cfg["web_base"] + nm))
        except NetError:
            continue
        for p in posts[-15:]:
            for w in re.findall(r"[\u0600-\u06FF]{4,}", plain(p["text_html"]).replace("\u200c", "")):
                if w.isalpha() and w not in SUGG_STOP:
                    cnt[w] = cnt.get(w, 0) + 1
    top = [w for w, c in sorted(cnt.items(), key=lambda kv: -kv[1]) if c >= 3][:10]
    random.shuffle(top)
    return top[:n]


def sugg_from_pages(cfg, net, limit=4):
    """Channels the sources forward from (strong hint) or mention: {username: weight}. Public pages only."""
    found = {}
    names = list(cfg["sources"])
    random.shuffle(names)
    for nm in names[:limit]:
        try:
            page = net.get(cfg["web_base"] + nm)
        except NetError:
            continue
        for m in re.finditer(r'tgme_widget_message_forwarded_from_name"[^>]*href="https?://t\.me/([A-Za-z][A-Za-z0-9_]{3,31})', page):
            found[m.group(1)] = found.get(m.group(1), 0) + 2
        try:
            for p in parse_page(page):
                for u_ in other_channels(cfg, p):
                    found[u_] = found.get(u_, 0) + 1
        except Exception:
            pass
    return found


def sugg_extras(cfg, net, state, name, members=None):
    """{uniq: share of its recent texts that are NEW for us (not a copy of what we already post), vr: usual views / members}."""
    try:
        posts = parse_page(net.get(cfg["web_base"] + name))
    except NetError:
        return {}
    last = posts[-12:]
    fps = hub_of(cfg, state)[1].get("fp") or []
    own = str(cfg.get("target_channel", ""))
    ev = dup = 0
    for p in last:
        if len(plain(p["text_html"]).strip()) < 40:
            continue
        fp = text_fp(norm_for_dedupe(p["text_html"], own))
        if not fp:
            continue
        ev += 1
        if find_dup(fp, fps):
            dup += 1
    r = {}
    if ev >= 3:
        r["uniq"] = 1.0 - dup / float(ev)
    vs = sorted(p["views"] for p in last if p.get("views"))
    if vs and members:
        r["vr"] = vs[len(vs) // 2] / float(members)
    return r


def _g_add(g, name, d, why, title=None, members=None, vote=False):
    """One channel of the map: d = distance from your sources, v = how many different channels point to it,
    c = when its own 'similar channels' were read, k = when it was checked, o = 1 good / 0 not good / None unknown."""
    k = name.lower()
    n = g.get(k)
    if n is None:
        n = g[k] = {"n": name, "d": d, "v": 0, "c": 0, "k": 0, "o": None, "w": why}
    else:
        n["d"] = min(n.get("d", d), d)
    if vote:
        n["v"] = n.get("v", 0) + 1
    if title:
        n["t"] = title
    if members:
        n["m"] = members
    return n


def _g_trim(g, keep=1200):
    if len(g) <= keep:
        return
    order = sorted(g.items(), key=lambda kv: (kv[1].get("o") == 1, kv[1].get("v", 0), kv[1].get("k", 0)))
    for k_, _ in order[:len(g) - int(keep * 0.85)]:
        g.pop(k_, None)


def find_suggestions_v2(cfg, net, state, want=3, budget=90):
    """(list of suggestions, problem text or None). Instead of asking Telegram once about your few sources, the bot keeps a
    growing map of related channels (stored in the state): every run it reads the 'similar channels' of a few more channels
    of the map (good ones first), also adds channels your sources forward from / mention and a keyword search from your
    sources' own main words, checks a batch of new ones (clean? alive? Persian? NEW for us?) and shows the best. Results of
    checks are remembered, so each run goes further and the suggestions do not run out."""
    sec = _hd_secret()
    if not sec:
        return [], "اکانت کمکی وصل نیست (TG_API_ID / TG_API_HASH / TG_SESSION)."
    if not hd_enabled():
        return [], "اکانت کمکی الان کنار گذاشته شده؛ پیشنهاد کانال فقط وقتی اکانت سالم است ممکن است."
    root = hub_of(cfg, state)[1]
    seen = root.setdefault("sugg", {})
    g = root.setdefault("sugg_graph", {})
    src_cr = root.setdefault("sugg_src_cr", {})
    known = {s_.lower() for s_ in cfg["sources"]}
    for pid_, pcfg, _ in profiles(hub_of(cfg, state)[0], root):
        known.add(str(pcfg["target_channel"]).lower().lstrip("@"))
    t0 = time.time()
    now = t0

    def usable(k):
        sv = seen.get(k) or {}
        return k not in known and sv.get("st") not in ("no", "added") and now - sv.get("t", 0) >= 30 * 86400

    def guard(e):
        nm = type(e).__name__
        if any(x_ in nm for x_ in HD_DEAD_ERRORS) or "FloodWait" in nm:
            raise e

    def take(chats, d, why, vote=True):
        for ch in chats or []:
            if getattr(ch, "megagroup", False) or getattr(ch, "broadcast", True) is False:
                continue
            un = (getattr(ch, "username", None) or "").strip()
            if not un or un.lower() in known or un.lower().endswith("bot"):
                continue
            _g_add(g, un, d, why, getattr(ch, "title", None), getattr(ch, "participants_count", None), vote)

    try:
        c = _hd_client()
        from telethon.tl.functions.channels import GetChannelRecommendationsRequest
        from telethon.tl.functions.contacts import SearchRequest
        # 1) grow the map: read the "similar channels" of a few more channels
        todo = []
        for sname in sorted(cfg["sources"], key=lambda x_: src_cr.get(x_.lower(), 0))[:2]:
            if now - src_cr.get(sname.lower(), 0) > 10 * 86400:
                todo.append((sname, 0, None))
        goods = sorted([n for n in g.values() if n.get("o") == 1 and not n.get("c")], key=lambda n: -n.get("v", 0))[:3]
        todo += [(n["n"], n.get("d", 1), n) for n in goods]
        if len(todo) < 4:
            mids = sorted([n for n in g.values() if n.get("o") is None and not n.get("c") and n.get("d", 1) <= 2],
                          key=lambda n: (n.get("d", 1), -n.get("v", 0)))[:4 - len(todo)]
            todo += [(n["n"], n.get("d", 1), n) for n in mids]
        for name, d, node in todo:
            if time.time() - t0 > budget * 0.35:
                break
            if node is None:
                src_cr[name.lower()] = int(now)
            else:
                node["c"] = int(now)
            try:
                res = c(GetChannelRecommendationsRequest(channel=c.get_entity(name)))
            except Exception as e:
                guard(e)
                continue
            take(getattr(res, "chats", None), d + 1,
                 ("شبیه به منبع شما: %s" % name) if node is None else ("شبیه به یک کانال مرتبط: @%s" % name))
        # 2) other doors into the map: channels your sources forward from / mention, and a search by their main words
        for un, w in sorted(sugg_from_pages(cfg, net).items(), key=lambda kv: -kv[1])[:8]:
            if un.lower() not in known and not un.lower().endswith("bot"):
                _g_add(g, un, 1, "منبع‌های شما از آن فوروارد می‌کنند یا اسمش را می‌برند", vote=True)
        for kw in sugg_auto_keywords(cfg, net):
            if time.time() - t0 > budget * 0.5:
                break
            try:
                res = c(SearchRequest(q=kw, limit=15))
            except Exception as e:
                guard(e)
                continue
            take(getattr(res, "chats", None), 2, "پیداشده با جستجوی «%s» (کلمه‌ی پرتکرارِ منبع‌هایت)" % kw, vote=False)
    except Exception as e:
        _hd_fail(e)
        return [], "ارتباط با اکانت کمکی خطا داد: %s" % type(e).__name__
    # 3) check a batch of channels nobody has looked at yet (results are remembered)
    pend = [n for n in g.values() if usable(n["n"].lower()) and (
        n.get("o") is None or (n.get("o") == 0 and now - n.get("k", 0) > 45 * 86400)
        or (n.get("o") == 1 and (now - n.get("k", 0) > 7 * 86400 or "ms" not in n)))]
    pend.sort(key=lambda n: (-(n.get("v", 0) * 2 - n.get("d", 1)), n.get("k", 0)))
    for n in pend[:14]:
        if time.time() - t0 > budget:
            break
        n["k"] = int(now)
        mn_ = int(cfg.get("suggest_min_members", 100000))
        if mn_ and n.get("m") and n["m"] < mn_:
            n["o"] = 0                                     # too small: no need to even open its page
            continue
        ck = check_candidate(cfg, net, n["n"], now, n.get("m"))
        if not ck:
            n["o"] = 0
            continue
        if ck.get("members"):
            n["m"] = ck["members"]
        ex = sugg_extras(cfg, net, state, n["n"], n.get("m"))
        if ex.get("uniq") is not None and ex["uniq"] < 0.4:
            n["o"] = 0                                     # mostly a copy of what we already post: nothing new
            continue
        n.update(o=1, s=ck["score"], x=ck["sample"], nn=ck["n"], u=ex.get("uniq"), r=ex.get("vr"), ms=ck["ms"])
    _g_trim(g)
    # 4) show the best of everything that is good and not shown yet
    def rank(n):
        return (n.get("s", 0) + (n["u"] if n.get("u") is not None else 0.5) + min(n.get("r") or 0, 0.5)
                + min(n.get("v", 0), 5) * 0.3 - (n.get("d", 1) - 1) * 0.2)
    good = sorted([n for n in g.values() if n.get("o") == 1 and n.get("ms") is not None and usable(n["n"].lower())],
                  key=lambda n: -rank(n))
    out = []
    for n in good[:want]:
        out.append({"name": n["n"], "title": n.get("t") or n["n"], "members": n.get("m"), "why": n.get("w", ""), "seed": "",
                    "score": n.get("s", 0), "sample": n.get("x", ""), "n": n.get("nn", 0), "uniq": n.get("u"),
                    "vr": n.get("r"), "votes": n.get("v", 0), "ms": n.get("ms")})
    return out, None


def find_suggestions(cfg, net, state, want=3, budget=75):
    """(list of suggestions, problem text or None)."""
    if cfg.get("suggest_v2", True):
        return find_suggestions_v2(cfg, net, state, want)
    sec = _hd_secret()
    if not sec:
        return [], "اکانت کمکی وصل نیست (TG_API_ID / TG_API_HASH / TG_SESSION)."
    if not hd_enabled():
        return [], "اکانت کمکی الان کنار گذاشته شده؛ پیشنهاد کانال فقط وقتی اکانت سالم است ممکن است."
    root = hub_of(cfg, state)[1]
    seen = root.setdefault("sugg", {})
    known = {s.lower() for s in cfg["sources"]}
    for pid_, pcfg, _ in profiles(hub_of(cfg, state)[0], root):
        known.add(str(pcfg["target_channel"]).lower().lstrip("@"))
    t0 = time.time()
    cands = {}
    try:
        c = _hd_client()
        from telethon.tl.functions.channels import GetChannelRecommendationsRequest
        seeds = list(cfg["sources"])
        random.shuffle(seeds)
        for sname in seeds[:5]:
            if time.time() - t0 > budget / 2:
                break
            try:
                res = c(GetChannelRecommendationsRequest(channel=c.get_entity(sname)))
            except Exception as e:
                nm = type(e).__name__
                if any(k in nm for k in HD_DEAD_ERRORS) or "FloodWait" in nm:
                    raise
                continue
            for ch in getattr(res, "chats", []) or []:
                un = (getattr(ch, "username", None) or "").strip()
                if not un or getattr(ch, "megagroup", False) or un.lower() in known:
                    continue
                if (seen.get(un.lower()) or {}).get("st") in ("no", "added"):
                    continue
                if time.time() - (seen.get(un.lower()) or {}).get("t", 0) < 30 * 86400:
                    continue
                cands.setdefault(un, {"title": getattr(ch, "title", un), "members": getattr(ch, "participants_count", None),
                                      "seed": sname})
    except Exception as e:
        _hd_fail(e)
        return [], "ارتباط با اکانت کمکی خطا داد: %s" % type(e).__name__
    out = []
    now = time.time()
    for un, info in list(cands.items())[:14]:
        if time.time() - t0 > budget or len(out) >= want:
            break
        ck = check_candidate(cfg, net, un, now, info.get("members"))
        if ck:
            out.append(dict(info, name=un, **dict(ck, members=ck.get("members") or info.get("members"))))
    out.sort(key=lambda x: -x["score"])
    return out[:want], None


def send_suggestions(cfg, net, state, owner, want=3):
    """Sends each suggestion as its own message with two buttons. Returns the number sent (or an explanation text)."""
    sg, problem = find_suggestions(cfg, net, state, want)
    if problem:
        return problem
    root = hub_of(cfg, state)[1]
    pid = cfg.get("_pid") or "p1"
    for x in sg:
        root.setdefault("sugg", {})[x["name"].lower()] = {"t": int(time.time()), "st": "shown"}
        lines = ["🔭 کانال پیشنهادی: @%s" % x["name"], "نام: %s" % x["title"]]
        if x.get("members"):
            lines.append("تعداد عضو: %s" % fa(x["members"]))
        lines.append(x["why"] if x.get("why") else "شبیه به منبع شما: %s" % x["seed"])
        if (x.get("votes") or 0) >= 2:
            lines.append("از %s کانالِ مرتبط با منبع‌هایت پیشنهاد شده" % fa(str(x["votes"])))
        if x.get("uniq") is not None:
            lines.append("تازه‌بودن برای ما: %s از پست‌های متنی‌اش تکراری نیست" % fa("%d%%" % int(x["uniq"] * 100)))
        if x.get("ms") is not None:
            lines.append("عکس/ویدیو دارد: %s از پست‌های اخیرش" % fa("%d%%" % int(x["ms"] * 100)))
        if x.get("vr"):
            lines.append("بازدید معمول هر پستش حدود %s اعضایش است" % fa("%d%%" % int(min(x["vr"], 9.99) * 100)))
        lines.append("از %d پست آخرش، %s به درد ما می‌خورد (بدون تبلیغ/لینک/ریپلای/فوروارد)" % (
            12, fa("%d%%" % int(x["score"] * 100))))
        if x.get("sample"):
            lines.append("نمونه: " + x["sample"])
        lines.append("لینک: t.me/%s" % x["name"])
        kb = {"inline_keyboard": [[{"text": "✅ اضافه کن", "callback_data": "sa:%s|%s" % (pid, x["name"])},
                                   {"text": "❌ نه", "callback_data": "sn:%s|%s" % (pid, x["name"])}]]}
        tell(net, owner, "\n".join(lines), kb)
        time.sleep(1)
    return len(sg)


def suggest_now(cfg, net, state):
    owner = owner_of(cfg, state)
    tell(net, owner, "🔭 دارم کانال‌های مشابه منبع‌هات را پیدا و بررسی می‌کنم (حدود یک دقیقه)…")
    r = send_suggestions(cfg, net, state, owner)
    if isinstance(r, str):
        return "🔭 " + r, None
    if not r:
        return "🔭 این بار کانالِ مناسب و تازه‌ای پیدا نکردم (یا همه‌ی مناسب‌ها قبلاً پیشنهاد شده‌اند). بعداً دوباره امتحان کنید.", None
    return "🔭 %s پیشنهاد فرستادم؛ با دکمه‌ی «✅ اضافه کن» یا «❌ نه» تصمیم بگیرید." % fa(r), None


def suggest_daily(cfg, net, state, now):
    """Once a day (daytime, Iran), at most 3 suggestions, only while the helper account is healthy."""
    if not _hd_secret() or not hd_enabled():
        return
    day, lt = iran_day(cfg, now)
    if 11 <= lt.tm_hour < 22 and now - state.get("sugg_ts", 0) > 20 * 3600 and owner_of(cfg, state):
        state["sugg_ts"] = int(now)
        try:
            send_suggestions(cfg, net, state, owner_of(cfg, state))
        except Exception:
            log.exception("channel suggestions failed (continuing)")


def suggest_button(cfg0, net, root, cb, act, arg):
    pid, _, name = arg.partition("|")
    p = next((q for q in profiles(cfg0, root) if q[0] == pid), None) or active_profile(cfg0, root)
    note_ = ""
    try:
        if act == "sa":
            note_ = add_source(p[1], net, p[2], name)
            root.setdefault("sugg", {})[name.lower()] = {"t": int(time.time()), "st": "added" if note_.startswith("✅") else "shown"}
        else:
            root.setdefault("sugg", {})[name.lower()] = {"t": int(time.time()), "st": "no"}
            note_ = "باشه، دیگر @%s را پیشنهاد نمی‌دهم." % name
    except Exception:
        log.exception("suggestion button failed")
        note_ = "خطا در انجام کار؛ دوباره امتحان کنید."
    try:
        net.api("answerCallbackQuery", {"callback_query_id": cb["id"]})
    except (ApiError, NetError):
        pass
    m0 = cb.get("message") or {}
    if m0.get("chat"):
        try:
            net.api("editMessageReplyMarkup", {"chat_id": m0["chat"]["id"], "message_id": m0["message_id"],
                                                "reply_markup": {"inline_keyboard": []}})
        except (ApiError, NetError):
            pass
        tell(net, m0["chat"]["id"], note_)


def qtest(cfg, net, state, arg=""):
    """Photo-quality probe (private chat only, nothing goes to any channel): compares the small picture of the
    public web page with the full photo the spare account gets from Telegram."""
    owner = owner_of(cfg, state)
    names = [normalize_source(arg)] if arg else list(cfg["sources"])
    if not owner or not names:
        return "اول باید حداقل یک منبع داشته باشید."
    out = ["🔬 آزمایش کیفیت عکس (فقط در همین چت؛ به هیچ کانالی چیزی نمی‌رود):"]
    st = state.get("hd") or {}
    if not _hd_secret():
        out.append("\nاکانت کمکی هنوز وصل نیست (TG_API_ID / TG_API_HASH / TG_SESSION در Secrets نیست)؛ ربات با روش معمولی کار می‌کند.")
    elif not hd_enabled():
        why = "از کار افتاده (%s)" % st.get("why") if st.get("dead") else "موقتاً کنار گذاشته شده تا %s" % time.strftime("%H:%M", time.localtime(st.get("off_until", 0)))
        out.append("\n⚠️ اکانت کمکی الان %s؛ ربات با روش معمولی کار می‌کند." % why)
    else:
        out.append("\n✅ اکانت کمکی وصل است.")
    tries = 0
    for name in names:
        if tries >= 4:
            break
        try:
            posts = parse_page(net.get(cfg["web_base"] + name))
        except NetError:
            continue
        for p in reversed(posts[-8:]):
            ph = [u for k, u in p["media"] if k == "photo"]
            if not ph or tries >= 4:
                continue
            tries += 1
            link = "t.me/%s/%s" % (name, p["id"])
            try:
                web = net.get(ph[0], binary=True, timeout=60)
            except NetError as e:
                out.append("\n• %s\n  خواندن عکس صفحه‌ی وب ممکن نشد: %s" % (link, e))
                continue
            hd = hd_photo(ph[0])
            line = "\n• %s\n  صفحه‌ی وب: %s" % (link, _img_info(web))
            line += ("\n  ✅ نسخه‌ی خود تلگرام: %s" % _img_info(hd)) if hd else "\n  (نسخه‌ی تلگرام گرفته نشد)"
            out.append(line)
    if tries == 0:
        out.append("\nپست عکس‌دار تازه‌ای در منبع‌ها پیدا نشد؛ کمی بعد دوباره امتحان کنید.")
    return "\n".join(out)


def manage_command(cfg, net, state, text):
    """Returns (reply, markup) when the text is a source / banned-word command, else None."""
    # forgiving format: "/add name", "add name", "add/name", "/add/name", "اضافه name"
    fm = re.match(r"^/?(add|del|mute|unmute|ban|unban|اضافه|حذف)(?:@\w+)?(?:[\s/:：]+(.*))?$", text, re.S | re.I)
    if fm and (fm.group(2) or text.startswith("/") or fm.group(1).lower() in ("add", "del", "mute", "unmute", "ban", "unban")):
        w = fm.group(1).lower()
        cmd, arg = "/" + {"اضافه": "add", "حذف": "del"}.get(w, w), (fm.group(2) or "").strip()
        if cmd in ("/add", "/del") and not arg:
            return ("مثال:\n%s besnr\n%s/besnr\n%s https://t.me/besnr" % (cmd, cmd[1:], cmd)), None
    else:
        cmd, _, arg = text.partition(" ")
        cmd, arg = cmd.split("@")[0].lower(), arg.strip()
    am = state.get("await_mute")
    if am:
        if time.time() - am.get("t", 0) > 600 or text.startswith("/") or text in ALL_BTNS:
            state.pop("await_mute", None)
        else:
            src_ = am.get("src", "")
            kb_ = {"inline_keyboard": [[{"text": "❌ انصراف", "callback_data": "ax:" + ((cfg["_pid"] + "|") if cfg.get("_pid") else "") + src_}]]}
            num = text.translate(str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩٫،", "01234567890123456789.."))
            try:
                dd = float(num.strip())
            except ValueError:
                dd = 0
            if not 0.1 <= dd <= FOREVER_DAYS:
                return "❓ فقط یک عدد بفرستید، مثلاً ۵ (تعداد روز).", kb_
            state.pop("await_mute", None)
            state.setdefault("muted", {})[src_.lower()] = int(time.time() + dd * 86400)
            return alias_panel(cfg, state, src_, "🔇 %s %s بی‌صدا شد" % (src_, mute_phrase(dd * 86400)))
    aw = state.get("await_alias")
    if aw:
        if time.time() - aw.get("t", 0) > 600 or text.startswith("/") or text in ALL_BTNS:
            state.pop("await_alias", None)
        else:
            src_ = aw.get("src", "")
            toks = [x for x in re.split(r"[\s,،]+", text) if x]
            names = [alias_name(x) for x in toks]
            kb_ = {"inline_keyboard": [[{"text": "❌ انصراف", "callback_data": "ax:" + ((cfg["_pid"] + "|") if cfg.get("_pid") else "") + src_}]]}
            if not toks or not all(names):
                return "❓ این را به‌عنوان آی‌دی یا لینکِ کانال نفهمیدم. فقط @آیدی یا لینکِ کانال را بفرستید (یا انصراف).", kb_
            names = [n for n in names if n != src_.lower()]
            if not names:
                return "این همان آی‌دیِ خودِ منبع است؛ آی‌دیِ «دوم» را بفرستید (یا انصراف).", kb_
            al = state.setdefault("src_alias", {})
            al[src_.lower()] = sorted(set(al.get(src_.lower(), [])) | set(names))
            state.pop("await_alias", None)
            apply_overrides(cfg, state)
            return alias_panel(cfg, state, src_, "✅ ثبت شد: %s" % "، ".join(alias_show(n) for n in names))
    if text == BTN_SRC or cmd == "/sources":
        state.pop("await_alias", None)
        state.pop("await_mute", None)
        state["await_src"] = int(time.time())          # for 10 minutes a bare link / id sent here is a SOURCE
        hub_of(cfg, state)[1].pop("await_dest", None)
        t, kb = sources_view(cfg, state)
        return t + "\n\n✏️ تا ۱۰ دقیقه‌ی دیگر هر لینک یا آیدی که همین‌جا بفرستید را «منبع» همین مقصد حساب می‌کنم.", kb
    if cmd == "/qtest":
        return qtest(cfg, net, state, arg), None
    if text == BTN_SUGG or cmd == "/suggest":
        return suggest_now(cfg, net, state)
    if text in (BTN_HOURS, OLD_HOURS) or cmd == "/hours":
        return hours_text(state), None
    if text == BTN_BAN or cmd == "/bans":
        return bans_text(cfg, state), None
    bare = not arg and re.match(r"^(?:(?:https?://)?(?:www\.)?(?:t|telegram)\.me/@?|@)?[A-Za-z][A-Za-z0-9_]{3,31}/?$", text)
    if bare and cmd != "/add" and state.get("await_src") and time.time() - state["await_src"] <= 600 \
            and not text.startswith("/") and text not in ALL_BTNS:
        return add_source(cfg, net, state, text), None
    if cmd == "/add" or (not arg and re.match(r"^(?:https?://)?(?:www\.)?(?:t|telegram)\.me/[A-Za-z]\w+/?$", text)):
        if cmd != "/add":                              # a bare link outside the sources / destinations sections
            return ("❓ این لینک را به‌عنوان چه می‌خواهید؟ برای امنیت، لینک یا آیدی تنها را جایی ثبت نمی‌کنم.\n"
                    "• اگر «منبع» است: دکمه‌ی «📋 منبع‌ها» را بزنید و همان‌جا لینک را بفرستید (یا /add آیدی)\n"
                    "• اگر «مقصد» است: «🎯 مقصدها ← ➕ مقصد جدید» (یا /dest add @آیدی)"), None
        r = add_source(cfg, net, state, arg or text)
        return r, None
    if cmd == "/del":
        return del_source(cfg, state, arg) if arg else "مثال: /del name", None
    if cmd in ("/mute", "/unmute"):
        parts = arg.split()
        name = normalize_source(parts[0]) if parts else ""
        real = next((s for s in cfg["sources"] if s.lower() == name.lower()), None)
        if not real:
            return "این کانال در لیست نیست. مثال: /mute name 3", None
        mu = state.setdefault("muted", {})
        if cmd == "/unmute":
            mu.pop(real.lower(), None)
            return "🔊 %s دوباره فعال شد." % real, None
        days = 1.0
        if len(parts) > 1:
            try:
                days = min(float(FOREVER_DAYS), max(0.1, float(parts[1])))
            except ValueError:
                if parts[1].lower() in ("forever", "always", "همیشه", "دائم", "دایم"):
                    days = float(FOREVER_DAYS)
        mu[real.lower()] = int(time.time() + days * 86400)
        return "🔇 %s %s بی‌صدا شد؛ در این مدت پستش ارسال نمی‌شود." % (real, mute_phrase(days * 86400)), None
    if cmd in ("/ban", "/unban"):
        w = arg.strip()
        if not w:
            return "مثال: %s کلمه" % cmd, None
        mine, off = state.setdefault("ban_words", []), state.setdefault("ban_off", [])
        lw = w.lower()
        if cmd == "/ban":
            if lw in {x.lower() for x in off}:
                state["ban_off"] = [x for x in off if x.lower() != lw]
            elif lw not in {x.lower() for x in mine} and lw not in {x.lower() for x in cfg.get("_base_ad", [])}:
                mine.append(w)
            r = "🚫 «%s» ممنوع شد." % w
        else:
            state["ban_words"] = [x for x in mine if x.lower() != lw]
            if lw in {x.lower() for x in cfg.get("_base_ad", [])} and lw not in {x.lower() for x in off}:
                off.append(w)
            r = "✅ «%s» از کلمات ممنوع برداشته شد." % w
        apply_overrides(cfg, state)
        return r, None
    if cmd == "/alias":
        def _nm(x):
            iv_ = re.search(r"(?:t|telegram)\.me/(?:\+|joinchat/)([A-Za-z0-9_-]{6,})", x or "")
            if iv_:
                return "+" + iv_.group(1)
            mm_ = re.search(r"(?:https?://)?(?:www\.)?(?:(?:t|telegram)\.me/)?@?([A-Za-z][A-Za-z0-9_]{3,31})", x or "")
            return mm_.group(1).lower() if mm_ else None
        al = state.setdefault("src_alias", {})
        parts = [x for x in re.split(r"[\s,،]+", arg) if x]
        delete = bool(parts) and parts[0].lower() in ("del", "rm", "remove", "حذف")
        if delete:
            parts = parts[1:]
        if not parts:
            if not al:
                return ("هنوز آی‌دیِ دومی ثبت نشده.\n\nبرای کانالی که زیر پست‌هایش آی‌دیِ دومی هم می‌گذارد:\n"
                        "/alias کانال_منبع آیدی_دوم\nمثال: /alias besnr besnr_backup\n"
                        "از آن به بعد آیدی دوم هم مثل آیدی خودِ آن کانال حساب می‌شود: «مشکوک» نمی‌شود، حذف می‌شود و آیدی شما جایش می‌آید.\n"
                        "حذف: /alias del کانال_منبع آیدی_دوم"), None
            return ("📎 آی‌دی‌های دومِ ثبت‌شده:\n" + "\n".join("• %s ← %s" % (k, "، ".join((x if x.startswith("+") else "@" + x) for x in v)) for k, v in sorted(al.items()))
                    + "\n\nافزودن: /alias کانال آیدی_دوم\nحذف: /alias del کانال آیدی_دوم"), None
        src_ = _nm(parts[0])
        names = [x for x in (_nm(y) for y in parts[1:]) if x]
        if not src_:
            return "نام کانال منبع را درست نفهمیدم. مثال: /alias besnr besnr_backup", None
        if delete:
            cur = al.get(src_, [])
            if not names:
                al.pop(src_, None)
            else:
                al[src_] = [x for x in cur if x not in names]
                if not al[src_]:
                    al.pop(src_, None)
            apply_overrides(cfg, state)
            return "🗑 آی‌دی(های) دومِ %s حذف شد." % src_, None
        if not names:
            return "آی‌دیِ دوم را هم بنویسید. مثال: /alias %s آیدی_دوم" % src_, None
        al[src_] = sorted(set(al.get(src_, [])) | set(names))
        apply_overrides(cfg, state)
        return ("✅ ثبت شد: از این به بعد %s در پست‌های «%s» مثل آی‌دیِ خودِ همان کانال حساب می‌شود؛ "
                "مشکوک نمی‌شود، حذف می‌شود و آی‌دیِ شما جایش می‌آید.\n(فقط برای همین کانال؛ کانال‌های دیگر بدون تغییر.)\n"
                "لیست: /alias ، حذف: /alias del %s %s") % ("، ".join((x if x.startswith("+") else "@" + x) for x in names), src_, src_, names[0]), None
    if cmd == "/imglabel":
        a = arg.strip().lower()
        if a in ("off", "خاموش") or (a not in ("on", "روشن") and not state.get("imglabel_off")):
            state["imglabel_off"] = True
        else:
            state.pop("imglabel_off", None)
        apply_overrides(cfg, state)
        return ("🏷 فیلتر لیبل کانال روی عکس: " + ("🛑 خاموش شد؛ این پست‌ها مثل بقیه ارسال می‌شوند." if state.get("imglabel_off") else "روشن شد.")
                + ("" if ocr_available() else "\n\n⚠️ ابزار خواندن متن عکس (tesseract) روی سرور نصب نیست؛ تا نصب نشود کاری نمی‌کند.")
                + "\n\nاگر روی یکی از عکس‌های پست، آی‌دی یا لینکِ یک کانال تلگرامیِ واقعی نوشته شده باشد (مثل @name)، کل آن پست ارسال نمی‌شود. "
                "آی‌دیِ شبکه‌های دیگر (توییتر، اینستاگرام و…) یا آدرس سایت‌ها حساب نمی‌شود و مشکلی ندارد.\nخاموش: /imglabel off ، روشن: /imglabel on"), None
    if cmd == "/greet":
        a = arg.strip().lower()
        if a in ("off", "خاموش"):
            state["greet_off"] = True
        elif a in ("on", "روشن"):
            state.pop("greet_off", None)
        elif state.get("greet_off"):
            state.pop("greet_off", None)
        else:
            state["greet_off"] = True
        apply_overrides(cfg, state)
        return ("🌅 فیلتر پیام‌های تبریک بی‌محتوا: " + ("🛑 خاموش شد؛ این نوع پست‌ها مثل بقیه ارسال می‌شوند." if state.get("greet_off") else "روشن شد.")
                + "\n\nپست‌هایی که تاریخ و دیوار دعا و تبریک دارند: قطعی‌ها رد می‌شوند و مرزی‌ها (مثلاً فقط خط تاریخ) با دکمه‌ی ارسال/رد برای شما می‌آیند. "
                "یک «صبح بخیر» ساده مشکلی ندارد و ارسال می‌شود.\nخاموش: /greet off ، روشن: /greet on"), None
    return None


SHOW_KB = [False]      # the menu keyboard is attached to an answer only when this is set (/start, one-time refresh)
REPLY_TO = [None]      # id of the owner's message the bot is answering right now: the answer quotes it


def tell(net, chat, text, markup=None):
    if TAG[0]:
        text = TAG[0] + "\n" + text
    p = {"chat_id": chat, "text": text, "disable_web_page_preview": True}
    if REPLY_TO[0]:
        p["reply_to_message_id"] = REPLY_TO[0]
        p["allow_sending_without_reply"] = True
    if markup is MENU_KB and not SHOW_KB[0]:
        markup = None                              # Telegram keeps the keyboard on screen; re-sending it would pop it open again
    if markup:
        p["reply_markup"] = markup
    try:
        return net.api("sendMessage", p)
    except (ApiError, NetError) as e:
        log.warning("could not message the owner: %s", getattr(e, "desc", e))


def owner_of(cfg, state):
    root = hub_of(cfg, state)[1]
    return int(cfg.get("owner_id") or root.get("owner_id") or 0)


def status_text(cfg, state):
    on = not state.get("paused")
    lines = ["🤖 وضعیت ربات: " + ("🟢 روشن" if on else "🔴 خاموش")]
    root = hub_of(cfg, state)[1]
    if root.get("dests"):
        lines.insert(0, "🎯 مقصد در حال مدیریت: %s (از %d مقصد؛ تغییر: «🎯 مقصدها»)\n" % (
            cfg["target_channel"], len(root["dests"]) + 1))
    lines.append("")
    nxt = state.get("next_run_ts", 0) - time.time()
    if on:
        lines.append("⏰ دور بعدی ارسال: " + ("به‌زودی" if nxt <= 0 else "حدود %s دقیقه دیگر" % fa(int(nxt // 60 + 1))))
        lines.append("")
    q = state.get("approved", [])
    nf = sum(1 for a in q if a.get("fwd"))
    lines.append("⏳ پست‌های منتظر تصمیم شما: %d" % len(state.get("pending", {})))
    lines.append("")
    lines.append("📥 تاییدشده و منتظر ارسال: %d" % len(q) + (" (%s فوروارد شما)" % fa(nf) if nf else ""))
    lines.append("")
    lines.append("🧐 بررسی پست‌های مشکوک: " + ("روشن" if not state.get("review_off") else "خاموش"))
    lines.append("")
    lines.append("🌅 فیلتر پیام‌های تبریک بی‌محتوا: " + ("🛑 خاموش" if state.get("greet_off") else "روشن"))
    lines.append("🏷 فیلتر لیبل کانال روی عکس: " + ("🛑 خاموش" if state.get("imglabel_off") else ("روشن" if ocr_available() else "⚠️ روشن ولی tesseract نصب نیست")))
    if state.get("src_alias"):
        lines.append("📎 منبع‌های دارای آیدی دوم: " + "، ".join("%s(%d)" % (k, len(v)) for k, v in sorted(state["src_alias"].items())))
    lines += ["", SEP, ""]
    lines.append(speed_line(cfg, state))
    if speed_mode(state) == "auto":
        lo, hi, hol, h = auto_rate(cfg, time.time())
        lines.append("")
        lines.append("   ↳ این ساعت %s پست در ساعت ≈ %s پست در هر دور (فرمول کامل: 🎚 سرعت ارسال ← خودکار)" % (
            ("%d تا %d" % (lo, hi)) if lo != hi else str(lo),
            ("%.1f تا %.1f" % (lo * mean_gap(cfg, hi <= 1) / 60, hi * mean_gap(cfg, hi <= 1) / 60))))
    mode = state.get("crisis_mode", "auto")
    lines += ["", "🚨 حالت بحران: " + {"on": "روشن (دستی)", "off": "🛑 خاموش (دستی)"}.get(
        mode, "فعال (خودکار)" if state.get("crisis_auto") else "🤖 خودکار (الان عادی)")]
    hl = hd_status_line()
    if hl:
        lines += ["", hl]
    lr, lm = state.get("last_round"), state.get("last_manual")
    lines += ["", SEP, ""]
    if lr:
        lines.append(round_text(cfg, lr, "آخرین دور ارسال"))
    if lm and (not lr or lm.get("t", 0) > lr.get("t", 0)):
        lines += ["", round_text(cfg, lm, "آخرین ارسال فوری (⚡)")]
    if not lr and not lm:
        lines.append("هنوز دوری با پست تازه انجام نشده.")
    return "\n".join(lines)


def round_text(cfg, r, title):
    tm = time.gmtime(r["t"] + int(cfg["utc_offset_minutes"]) * 60)
    ago = max(0, int((time.time() - r["t"]) / 60))
    when = "%d دقیقه پیش" % ago if ago < 60 else "%d ساعت و %d دقیقه پیش" % (ago // 60, ago % 60)
    names = {src_key(n): n for n in cfg["sources"]}
    out = ["📦 %s" % title,
           "🕒 ساعت %02d:%02d (%s)%s" % (tm.tm_hour, tm.tm_min, when, "، حالت بحران" if r.get("crisis") else ("، سرعت %s" % r["mode"]) if r.get("mode") else ""),
           "",
           "🆕 پست تازه پیدا شد: %d" % r["found"]]
    ignored = r["found"] - r.get("considered", r["found"])
    if ignored > 0:
        out += ["", "👁 نادیده (بعد از رسیدن به تعداد هدف، پست‌های قدیمی‌تر بررسی نمی‌شوند): %d" % ignored]
    if r.get("target") is not None and r.get("mode"):
        out += ["", "🎯 هدف این دور: %d پست%s" % (r["target"], ("\n    ⚠️ %d پست کمتر از هدف قابل‌ارسال بود (پست تازه‌ی تکراری/ردشده/نبود)" % r["short"]) if r.get("short") else "")]
    if r.get("rej"):
        out += ["", "⛔ ردشده: %d (%s)" % (sum(r["rej"].values()), "، ".join("%s %d" % kv for kv in sorted(r["rej"].items())))]
    if r.get("over"):
        out += ["", "🚫 جا نشد (سقف پست در هر دور): %d" % r["over"]]
    out += ["", "✅ ریپوست شد: %d" % r.get("posted", 0)]
    if r.get("carry"):
        out += ["", "⏳ جا نشد و برای دور بعد نگه داشته شد: %d" % r["carry"]]
    rows = sorted(r.get("src", {}).items(), key=lambda kv: (-kv[1][1], -kv[1][0]))
    if rows:
        out += ["", "📡 سهم کانال‌ها (تازه ← ریپوست):"]
        for key, (new, sent) in rows:
            out.append("   %s %s: %d ← %d" % ("✅" if sent else "▫️", names.get(key, "(کانال حذف‌شده)"), new, sent))
    if r.get("appr"):
        out.append("   + %d پست تاییدشده‌ی شما" % r["appr"])
    if r.get("fwd"):
        out.append("   + %d پست فوروارد شما" % r["fwd"])
    sent = r.get("sent") or []
    if sent:
        out += ["", SEP, "", "✅ پست‌هایی که ارسال شد:", ""]
        for n, (link, note_) in enumerate(sent[:15], 1):
            out.append("%d) %s" % (n, "\n    ".join(x for x in (link or "پست بدون لینک منبع", note_) if x)))
            out.append("")
        out.pop()
    why = r.get("why") or []
    ign = r.get("ign") or {}
    if why or ign:
        out += ["", SEP, "", "🔎 علت هر پستی که نرفت:", ""]
        for n, (key, pid, text) in enumerate(why[:12], 1):
            name = names.get(key)
            out.append("%d) %s\n    %s" % (n, ("t.me/%s/%s" % (name, pid)) if name and pid else
                                              (name or "کانال نامشخص"), text))
            out.append("")
        if len(why) > 12:
            out.append("... و %d مورد دیگر" % (len(why) - 12))
        if ign:
            out.append("• پست‌های قدیمی‌تر که نادیده ماندند (فقط تازه‌ترینِ هر کانال بررسی می‌شود): " + "، ".join(
                "%s %d" % (names.get(k, "؟"), v) for k, v in ign.items()))
        elif out and out[-1] == "":
            out.pop()
    return "\n".join(out)


def reseed(cfg, net, state):
    """After switching on: everything posted while off counts as seen, only newer posts are used."""
    for name in cfg["sources"]:
        key = hashlib.sha1(name.lower().encode("utf-8")).hexdigest()[:10]
        try:
            posts = parse_page(net.get(cfg["web_base"] + name))
        except NetError:
            continue
        if posts:
            state["channels"].setdefault(key, {})["last_id"] = posts[-1]["id"]

def process_updates(cfg, net, state, state_path, wait=0):
    """wait > 0 = long polling: Telegram holds the request and answers the moment you press a button."""
    cfg, state = hub_of(cfg, state)
    if FWD_BUF and wait:
        wait = min(wait, 2)                         # collecting album parts: look again in 2 s
    try:
        ups = net.api("getUpdates", {"offset": state.get("update_offset", 0), "timeout": int(wait),
                                     "allowed_updates": ["message", "callback_query"]})
    except (ApiError, NetError) as e:
        log.warning("cannot read bot messages: %s", getattr(e, "desc", e))
        return
    for u in ups or []:
        state["update_offset"] = u["update_id"] + 1
        REPLY_TO[0] = None
        SHOW_KB[0] = False
        try:
            handle_update(cfg, net, state, u)
        except Exception:
            log.exception("could not handle a bot message")
        REPLY_TO[0] = None
        SHOW_KB[0] = False
    TAG[0] = ""
    try:
        sync_pin(cfg, net, state)
    except Exception:
        log.exception("pin update failed")
    ow = owner_of(cfg, state)
    if ow and not state.get("seeded_src2"):       # one time: three new source channels
        out = []
        for nm in SEED_SOURCES:
            r = add_source(cfg, net, state, nm)
            out.append("• %s: %s" % (nm, r))
        if all(("پیدا نشد" not in x) for x in out) or state.get("seed_tries", 0) >= 3:
            state["seeded_src2"] = 1
        state["seed_tries"] = state.get("seed_tries", 0) + 1
        save_state(state_path, state)
        tell(net, ow, "📋 افزودن منبع‌های جدید:\n" + "\n".join(out) + "\n(از پست‌های قدیمی‌شان چیزی ارسال نمی‌شود؛ فقط پست‌های تازه.)")
    if ow and state.get("kb_v") != 5:             # one time: the lighter menu (3 rows); sent by itself, no command needed
        SHOW_KB[0] = True
        old = state.get("speed") in ("normal", "boost")
        msg = ("⌨️ منوی ربات به‌روز شد و سبک‌تر شد.\n"
               "• 📋 منبع‌ها ← کنار هر منبع دکمه‌ی 📎 برای آی‌دیِ دوم\n"
               "• ⚙️ بیشتر ← سرعت ارسال، بحران، پیشنهاد کانال، کلمات ممنوع، ساعت‌ها و بقیه")
        if old:
            msg += "\n\nℹ️ سرعت‌های قدیمی (نرمال/بوست) حذف شدند و الان روی «🤖 خودکار» هستید."
        if tell(net, ow, msg, MENU_KB) is not None:
            state["kb_v"] = 5
            if old:
                state["speed"] = "auto"
            save_state(state_path, state)
        SHOW_KB[0] = False
    if expire_pending(cfg, net, state) or flush_forwards(cfg, net, state) or ups:
        save_state(state_path, state)


def _handle_update(cfg, net, state, u):
    cb = u.get("callback_query")
    if cb:
        if cb["from"]["id"] != owner_of(cfg, state):
            return
        act, _, pid = (cb.get("data") or "").partition(":")
        if act == "tx":                            # a button inside one of the menus = the same as typing its command
            cmd = TX_MAP.get(pid)
            m0 = cb.get("message") or {}
            try:
                net.api("answerCallbackQuery", {"callback_query_id": cb["id"]})
            except (ApiError, NetError):
                pass
            if cmd and m0.get("chat"):
                fake = {"message": {"message_id": m0.get("message_id"), "chat": m0["chat"], "from": cb["from"], "text": cmd}}
                handle_update(cfg, net, state, fake)
            return
        if act in SRC_ACTS:
            source_button(cfg, net, state, cb)
            return
        if act in ("fw", "rm", "fn", "fq"):
            forward_button(cfg, net, state, cb, act, pid)
            return
        if act == "ca":
            crisis_button(cfg, net, state, cb, pid)
            return
        pend = state.setdefault("pending", {}).pop(pid, None)
        if pend is None:
            try:
                net.api("answerCallbackQuery", {"callback_query_id": cb["id"], "text": "این مورد منقضی شده"})
            except (ApiError, NetError):
                pass
            return
        if act in ("ok", "oa"):
            note = "✅ تایید شد؛ در دور بعدی ارسال می‌شود"
            if act == "oa" and pend.get("asrc") and pend.get("aname"):
                al = state.setdefault("src_alias", {})
                al[pend["asrc"].lower()] = sorted(set(al.get(pend["asrc"].lower(), [])) | {pend["aname"]})
                apply_overrides(cfg, state)
                pend["text"] = alias_swap(pend.get("text"), pend["aname"], cfg.get("target_channel"))
                note = "📎 @%s آی‌دیِ دومِ %s ثبت شد؛ پست ارسال می‌شود" % (pend["aname"], pend["asrc"])
            pend["t"] = int(time.time())
            state.setdefault("approved", []).append(pend)
            stat_add(state, cfg, "rev_ok")
        else:
            stat_add(state, cfg, "rev_no")
            note = "❌ رد شد"
        m = cb.get("message") or {}
        try:                                       # first: update the message (works even when late)
            net.api("editMessageText", {"chat_id": m["chat"]["id"], "message_id": m["message_id"],
                                        "text": (m.get("text") or "") + "\n\n" + note})
        except (ApiError, NetError, KeyError):
            pass
        try:                                       # Telegram refuses this one if we are too slow
            net.api("answerCallbackQuery", {"callback_query_id": cb["id"], "text": note})
        except (ApiError, NetError):
            pass
        return
    m = u.get("message")
    if not m or (m.get("chat") or {}).get("type") != "private":
        return
    uid, text = m["from"]["id"], (m.get("text") or "").strip()
    owner = owner_of(cfg, state)
    if not owner:
        if not text.lower().startswith("/start"):
            return
        hub_of(cfg, state)[1]["owner_id"] = owner = uid          # the first person who presses Start is the owner
        log.info("owner registered")
    if uid != owner:
        return
    REPLY_TO[0] = m.get("message_id")             # every answer below quotes this message
    SHOW_KB[0] = text.lower().startswith(("/start", "/menu"))
    if is_forward_or_media(m):                    # a post you forwarded / sent: process it and publish now
        gid = m.get("media_group_id")
        if gid:
            b = FWD_BUF.setdefault(gid, {"msgs": [], "t": 0, "pf": (cfg, state)})
            b["msgs"].append(m)
            b["t"] = time.time()
        else:
            handle_forward(cfg, net, state, owner, [m])
        return
    managed = manage_command(cfg, net, state, text)
    if managed:
        tell(net, owner, managed[0], managed[1] or MENU_KB)
        return
    if state.get("await_manual") and not text.startswith("/") and text not in ALL_BTNS:
        if time.time() - state["await_manual"] > 600:
            state.pop("await_manual", None)
        else:
            rng = parse_range(text, int(cfg["manual_max_posts"]))
            if rng:
                tell(net, owner, speed_apply(cfg, state, "manual", rng), MENU_KB)
                return
            tell(net, owner, "عدد را متوجه نشدم. مثلاً بنویسید «۸ تا ۱۰» یا «4».")
            return
    text = OLD_CR.get(text, text)
    if text in (OLD_REVIEW,):
        text = BTN_REVIEW
    if text == BTN_NOW or text.startswith("/now"):
        if state.get("paused"):
            tell(net, owner, "🔴 ربات خاموش است. اول «▶️ روشن» را بزنید.", MENU_KB)
        else:
            state["run_now"] = int(time.time())
            tell(net, owner, "⚡ دور فوری شروع شد؛ نتیجه را همین‌جا می‌فرستم. دور عادی سر وقت خودش اجرا می‌شود.", MENU_KB)
        return
    sm = re.match(r"^/?(speed|manual|boost|normal|auto)(?:@\w+)?(?:[\s:_]+(.*))?$", text, re.I | re.S)
    if text in (BTN_SPEED, BTN_SP_NORMAL, BTN_SP_BOOST) or (sm and (text.startswith("/") or sm.group(2))):
        word = (sm.group(1).lower() if sm else "")
        arg = ((sm.group(2) or "").strip().lower() if sm else "")
        if word in ("boost", "normal") or text in (BTN_SP_NORMAL, BTN_SP_BOOST):
            word, arg = "speed", "auto"           # the old two buttons: now the automatic mode
        if word == "auto":
            word, arg = "speed", "auto"
        if word == "manual":
            rng = parse_range(arg, int(cfg["manual_max_posts"])) if arg else None
            if rng:
                tell(net, owner, speed_apply(cfg, state, "manual", rng), MENU_KB)
            else:
                state["await_manual"] = int(time.time())
                tell(net, owner, "✏️ تنظیم دستی: بازه‌ی تعداد پستِ نهایی هر دور را بنویسید، مثلاً «۸ تا ۱۰» یا «3-5» "
                     "(یک عدد تنها هم قبول است؛ از ۱ تا %d). همین‌جا برایم بنویسید؛ تا ۱۰ دقیقه منتظرم." % int(cfg["manual_max_posts"]))
        elif word == "speed" and arg in ("low", "mid", "high", "auto"):
            tell(net, owner, speed_apply(cfg, state, arg), MENU_KB)
        else:
            tell(net, owner, speed_menu_text(cfg, state), speed_menu())
        return
    if text == BTN_CRMENU:
        mode = state.get("crisis_mode", "auto")
        tell(net, owner, "🚨 حالت بحران: وقتی کانال‌ها ناگهان پر از پست تازه می‌شوند (مثلاً خبر مهم)، ربات از هر کانال تا ۳ پست آخر "
             "را با فاصله‌ی کم (هر ۱۰ تا ۱۵ دقیقه، تا ۱۵ پست در هر دور) می‌فرستد و لیبل عکس را نمی‌گذارد.\n"
             "🚨 روشن = همیشه بحران • 🛑 خاموش = هرگز بحران • 🤖 خودکار = با هجوم پست‌ها فقط از شما می‌پرسد «فعال شوم؟» و با تأیید شما روشن می‌شود (با آرام شدن اوضاع خودش خاموش می‌شود).\n\n"
             "الان: " + {"on": "🚨 روشن (دستی)", "off": "🛑 خاموش (دستی)"}.get(
                 mode, "🚨 فعال (خودکار)" if state.get("crisis_auto") else "🤖 خودکار (الان عادی)"), crisis_menu())
        return
    if text == BTN_MORE:
        tell(net, owner, "⚙️ تنظیمات بیشتر:", more_menu(state))
        return
    if text.startswith("/help"):
        tell(net, owner, HELP_TEXT, MENU_KB)
        return
    if text.startswith("/crisis") or text in (BTN_CR_ON, BTN_CR_OFF, BTN_CR_AUTO):
        if text == BTN_CR_ON or text.startswith("/crisis_on"):
            state["crisis_mode"] = "on"
            state["next_run_ts"] = 0
            msg = "🚨 حالت بحران روشن شد (دستی). تا وقتی خاموش یا خودکار نکنید می‌ماند. لیبل عکس‌ها غیرفعال است."
        elif text == BTN_CR_OFF or text.startswith("/crisis_off"):
            state["crisis_mode"] = "off"
            msg = "🛑 حالت بحران خاموش شد (دستی). حتی اگر پست‌ها زیاد شوند، فعال نمی‌شود."
        else:
            state["crisis_mode"] = "auto"
            msg = "🤖 حالت بحران روی خودکار است: با هجوم پست‌ها روشن و با آرام شدن خاموش می‌شود."
        state["crisis_auto"] = 0
        state.pop("crisis_calm_since", None)
        tell(net, owner, msg, MENU_KB)
    elif text == BTN_REVIEW or text.startswith("/review"):
        state["review_off"] = not state.get("review_off")
        tell(net, owner, "بررسی پست‌های مشکوک: " + ("خاموش شد" if state["review_off"] else "روشن شد"), MENU_KB)
    elif "خاموش" in text or text.startswith("/stop") or text.startswith("/off"):
        state["paused"] = True
        tell(net, owner, "🔴 ارسال خاموش شد. هر وقت خواستید «روشن کردن» را بزنید.", MENU_KB)
    elif "روشن" in text or text.startswith("/on"):
        reseed(cfg, net, state)
        state["paused"] = False
        state["next_run_ts"] = 0
        tell(net, owner, "🟢 ارسال روشن شد. فقط پست‌هایی که از حالا منتشر شوند بررسی می‌شوند.", MENU_KB)
    else:
        extra = ""
        if text and text != BTN_STATUS and not text.lower().startswith(("/start", "/status", "/help", "/menu")):
            extra = "متوجه این پیام نشدم. برای فرستادن یک پست به کانال، همان پست را برای من فوروارد کنید.\n\n" + "اضافه کردن منبع (هر کدام از این شکل‌ها درست است):\n/add besnr\nadd besnr\nadd/besnr\nhttps://t.me/besnr\n\nحذف: /del besnr\nبی‌صدا برای ۳ روز: /mute besnr 3   (برگرداندن: /unmute besnr)\nکلمه ممنوع: /ban کلمه   (برداشتن: /unban کلمه)" + "\n\n"
        tell(net, owner, extra + status_text(cfg, state), MENU_KB)


# ---- posts you forward (or send) to the bot: processed like any other post, published at once ----
FWD_BUF = {}                                     # album parts arrive as separate messages: collect them
FWD_KEYS = ("forward_origin", "forward_from_chat", "forward_from", "forward_date", "forward_sender_name")
FWD_BAD = ("document", "voice", "audio", "sticker", "animation", "video_note", "poll", "location", "contact")


# ---------------------------------------------------------------------------- #
# destinations: add / switch / remove (every destination = a separate profile)
# ---------------------------------------------------------------------------- #
SPEED_FA = {"low": "کم", "mid": "متوسط", "high": "زیاد", "manual": "دستی", "auto": "خودکار"}


def check_dest(net, target):
    """(ok, message, title). The bot must be an admin that may post AND delete messages - checked before anything starts."""
    try:
        me = net.api("getMe")
        chat = net.api("getChat", {"chat_id": target})
    except ApiError as e:
        return False, ("❌ کانالی با آیدی %s پیدا نشد (%s).\nآیدی را درست و عمومی بنویسید، مثل @mychannel" % (target, e.desc)), None
    except NetError as e:
        return False, "⚠️ مشکل شبکه؛ چند دقیقه بعد دوباره امتحان کنید (%s)." % e, None
    title = chat.get("title") or target
    if chat.get("type") != "channel":
        return False, "❌ %s یک کانال نیست (فقط کانال تلگرام پشتیبانی می‌شود)." % target, None
    how = ("\n\nچطور: کانال %s ← بالا روی نامش بزنید ← Administrators ← Add Admin ← این ربات را انتخاب کنید ← "
           "گزینه‌های «Post Messages» و «Delete Messages» را روشن کنید ← Save. بعد دوباره همین‌جا آیدی کانال را بفرستید." % target)
    try:
        mem = net.api("getChatMember", {"chat_id": target, "user_id": me["id"]})
    except ApiError as e:
        return False, "❌ ربات هنوز در %s اضافه نشده یا مدیر آن نیست. اول باید ربات را مدیر کانال کنید.%s" % (target, how), None
    if mem.get("status") not in ("administrator", "creator"):
        return False, "❌ ربات در %s مدیر نیست.%s" % (target, how), None
    if mem.get("status") == "administrator":
        miss = []
        if not mem.get("can_post_messages"):
            miss.append("ارسال پیام (Post Messages)")
        if not mem.get("can_delete_messages"):
            miss.append("حذف پیام‌ها (Delete Messages)")
        if miss:
            return False, "❌ ربات در %s مدیر است ولی این دسترسی‌ها را ندارد: %s.%s" % (target, "، ".join(miss), how), None
    return True, "", title


def dest_summary(cfg0, root, active_id):
    rows = []
    for i, (pid_, c, st) in enumerate(profiles(cfg0, root), 1):
        rows.append("%d) %s%s\n    %d منبع • %s • سرعت: %s" % (
            i, c["target_channel"], "  ✅ (در حال مدیریت)" if pid_ == active_id else "", len(c["sources"]),
            "⏸ خاموش" if st.get("paused") else "🟢 روشن", SPEED_FA.get(speed_mode(st), "؟")))
    return "\n".join(rows)


def sync_pin(cfg0, net, root):
    """Keep ONE pinned message at the top of the bot chat that names the destination you are managing
    (only while there is more than one destination). Changing the destination edits that message."""
    owner = owner_of(cfg0, root)
    if not owner:
        return
    pin = root.get("pin") or {}
    if not root.get("dests"):
        if pin.get("mid"):
            for method, extra in (("unpinChatMessage", {}), ("deleteMessage", {})):
                try:
                    net.api(method, dict({"chat_id": owner, "message_id": pin["mid"]}, **extra))
                except (ApiError, NetError):
                    pass
            root.pop("pin", None)
        return
    want = "📌 مقصد در حال مدیریت: %s\nهمه‌ی دکمه‌ها و دستورها الان روی همین کانال اثر دارند." % active_profile(cfg0, root)[1]["target_channel"]
    if pin.get("text") == want and pin.get("mid"):
        return
    if pin.get("mid"):
        try:
            net.api("editMessageText", {"chat_id": owner, "message_id": pin["mid"], "text": want})
            root["pin"] = {"mid": pin["mid"], "text": want}
            return
        except ApiError as e:
            if "not modified" in str(e.desc).lower():
                root["pin"] = {"mid": pin["mid"], "text": want}
                return
        except NetError:
            return
        for method in ("unpinChatMessage", "deleteMessage"):          # the old one is gone or broken: replace it
            try:
                net.api(method, {"chat_id": owner, "message_id": pin["mid"]})
            except (ApiError, NetError):
                pass
    try:
        r = net.api("sendMessage", {"chat_id": owner, "text": want, "disable_notification": True})
        mid = (r or {}).get("message_id")
        if mid:
            net.api("pinChatMessage", {"chat_id": owner, "message_id": mid, "disable_notification": True})
            root["pin"] = {"mid": mid, "text": want}
    except (ApiError, NetError) as e:
        log.warning("could not pin the destination message: %s", getattr(e, "desc", e))


def dest_menu(cfg0, root):
    aid = active_profile(cfg0, root)[0]
    ps = profiles(cfg0, root)
    txt = ("🎯 مقصدها (%d از %d):\n%s\n\n"
           "هر مقصد کاملاً جداست: منبع‌ها، سرعت، کلمات ممنوع، تاریخچه‌ی ضدتکرار، روشن/خاموش و گزارش‌هایش. "
           "یک کانال مبدأ را می‌شود برای چند مقصد گذاشت (هر مقصد مستقل از آن استفاده می‌کند).\n"
           "دکمه‌های 📊 وضعیت، ⚡ ارسال، ▶️/⏸، 🎚 سرعت، 🚨 بحران، 📋 منبع‌ها و ⚙️ بیشتر همیشه روی «مقصد در حال مدیریت» (✅) اثر دارند؛ "
           "برای عوض کردنش روی نام مقصد بزنید.") % (len(ps), MAX_DESTS, dest_summary(cfg0, root, aid))
    rows = []
    for p in ps:
        row = [{"text": ("✅ " if p[0] == aid else "🎯 ") + p[1]["target_channel"], "callback_data": "dp:" + p[0]}]
        if p[0] != "p1":
            row.insert(0, {"text": "🗑", "callback_data": "dd:" + p[0]})    # on the left; Telegram gives every button in a row the same width
        rows.append(row)
    rows.append([{"text": "➕ مقصد جدید", "callback_data": "tx:dest_add"}])
    return txt, {"inline_keyboard": rows}


def dest_add(cfg0, net, root, raw):
    name = normalize_source(raw)
    if not re.match(r"^[A-Za-z][A-Za-z0-9_]{3,31}$", name):
        return "❌ آیدی کانال درست نیست: %s\nمثال: /dest add @mychannel" % raw, None
    target = "@" + name
    ps = profiles(cfg0, root)
    if any(p[1]["target_channel"].lower() == target.lower() for p in ps):
        return "این کانال از قبل در لیست مقصدها هست.", None
    if len(ps) >= MAX_DESTS:
        return "❌ سقف %d مقصد پر شده است. اول یکی را حذف کنید." % MAX_DESTS, None
    ok, msg, title = check_dest(net, target)
    if not ok:
        return msg, None
    n = int(root.get("dest_n", 1)) + 1
    root["dest_n"] = n
    st = SubState({"channels": {}, "fp": [], "next_run_ts": int(time.time() + random.uniform(120, 420))})
    root.setdefault("dests", []).append({"id": "d%d" % n, "target": target, "title": title, "st": st})
    root["active"] = "d%d" % n
    profiles(cfg0, root)
    return ("✅ مقصد جدید اضافه شد: %s (%s)\n"
            "ربات مدیر کانال است و دسترسی ارسال و حذف پیام را دارد.\n\n"
            "از همین لحظه %s «مقصد در حال مدیریت» است: دکمه‌های 📋 منبع‌ها، 🎚 سرعت، 🚨 بحران، ▶️/⏸ و ... همه روی همین کانال اثر دارند "
            "و تنظیمات ویماپرو و بقیه‌ی مقصدها دست نمی‌خورد.\n\n"
            "قدم بعد: منبع‌هایش را اضافه کنید، مثلاً /add besnr (هر منبعی که برای مقصد دیگر هم گذاشته‌اید مجاز است). "
            "تا وقتی منبعی نداشته باشد هیچ پستی به آن ارسال نمی‌شود. سرعت پیش‌فرضش «خودکار» است و آیدی و لیبل عکس‌هایش %s می‌شود. "
            "برای برگشتن به ویماپرو: 🎯 مقصدها ← نام کانال." % (target, title, target, target)), None


def dest_text(cfg0, net, root, text):
    """Hub-level texts. Returns True when handled."""
    owner = owner_of(cfg0, root)
    m = re.match(r"^/dests?(?:@\w+)?(?:\s+(add|use|del)(?:\s+(.*))?)?\s*$", text, re.I | re.S)
    awaiting = root.get("await_dest")
    if awaiting and time.time() - awaiting > 600:
        root.pop("await_dest", None)
        awaiting = None
    if text != BTN_DEST and not m and not (awaiting and text and not text.startswith("/") and text not in ALL_BTNS):
        return False
    TAG[0] = ""
    if awaiting and not m and text != BTN_DEST:
        root.pop("await_dest", None)
        msg, kb = dest_add(cfg0, net, root, text)
        if not msg.startswith("✅") and "از قبل" not in msg:
            root["await_dest"] = int(time.time())          # still waiting: send the link again after fixing it
            msg += "\n\n(تا ۱۰ دقیقه‌ی دیگر هر لینک یا آیدی که بفرستید را «مقصد» حساب می‌کنم، نه منبع.)"
        tell(net, owner, msg, kb or MENU_KB)
        return True
    cmd = (m.group(1) or "").lower() if m else ""
    arg = (m.group(2) or "").strip() if m else ""
    if cmd == "add":
        if not arg:
            root["await_dest"] = int(time.time())
            active_profile(cfg0, root)[2].pop("await_src", None)
            tell(net, owner, "➕ مقصد جدید: آیدی کانال را بفرستید، مثلاً @mychannel\n"
                 "قبلش ربات را در آن کانال مدیر کنید و دسترسی‌های «Post Messages» و «Delete Messages» را بدهید؛ "
                 "من قبل از شروع چک می‌کنم و اگر دسترسی‌ای کم باشد دقیقاً می‌گویم کدام. (تا ۱۰ دقیقه منتظرم)")
        else:
            msg, kb = dest_add(cfg0, net, root, arg)
            if not msg.startswith("✅") and "از قبل" not in msg:
                root["await_dest"] = int(time.time())
                msg += "\n\n(تا ۱۰ دقیقه‌ی دیگر هر لینک یا آیدی که بفرستید را «مقصد» حساب می‌کنم، نه منبع.)"
            tell(net, owner, msg, kb or MENU_KB)
        return True
    if cmd in ("use", "del"):
        ps = profiles(cfg0, root)
        pick = None
        if arg.translate(_DIG).isdigit() and 1 <= int(arg.translate(_DIG)) <= len(ps):
            pick = ps[int(arg.translate(_DIG)) - 1]
        else:
            pick = next((p for p in ps if p[1]["target_channel"].lower().lstrip("@") == arg.lower().lstrip("@")), None)
        if not pick:
            tell(net, owner, "این مقصد را پیدا نکردم. شماره یا آیدی را از 🎯 مقصدها ببینید، مثل /dest use 2")
        elif cmd == "use":
            tell(net, owner, dest_switch(cfg0, root, pick[0]))
        else:
            tell(net, owner, *dest_confirm(pick))
        return True
    txt, kb = dest_menu(cfg0, root)
    tell(net, owner, txt, kb)
    return True


def dest_switch(cfg0, root, pid_):
    root["active"] = pid_
    p = active_profile(cfg0, root)
    return ("🎯 حالا «%s» در حال مدیریت است.\nهمه‌ی دکمه‌ها (وضعیت، ارسال، روشن/خاموش، سرعت، بحران، منبع‌ها، بیشتر) "
            "و فوروارد کردن پست برای ربات از این لحظه روی همین کانال اثر دارند و بقیه‌ی مقصدها دست نمی‌خورند.\n\n%s" % (
                p[1]["target_channel"], status_text(p[1], p[2])))


def dest_confirm(p, stage=1):
    """Three confirmations before a destination is removed; the buttons change place each time."""
    n = p[1]["target_channel"]
    if stage == 1:
        return ("🗑 می‌خواهید مقصد %s را از ربات حذف کنید.\n\n"
                "با حذف: منبع‌ها، سرعت، کلمات ممنوع، تاریخچه و همه‌ی تنظیمات این مقصد پاک می‌شود و دیگر چیزی به آن ارسال نمی‌شود. "
                "پست‌های خود کانال دست نمی‌خورد.\n\nمطمئنید؟ (۱ از ۳)" % n,
                {"inline_keyboard": [[{"text": "↩️ نه، انصراف", "callback_data": "dx:0"},
                                      {"text": "بله، مطمئنم", "callback_data": "d2:" + p[0]}]]})
    if stage == 2:
        return ("⚠️ دوباره می‌پرسم: صد در صد مطمئنید که «%s» حذف شود؟\n"
                "این کار برگشت ندارد؛ تنظیمات و منبع‌های این مقصد از دست می‌رود و باید دوباره از اول بسازید. (۲ از ۳)" % n,
                {"inline_keyboard": [[{"text": "بله، صد در صد", "callback_data": "d3:" + p[0]},
                                      {"text": "↩️ نه، انصراف", "callback_data": "dx:0"}]]})
    return ("🚨 آخرین بار! دارید مقصد %s را برای همیشه از ربات حذف می‌کنید.\n"
            "اگر هیچ شکی ندارید دکمه‌ی قرمز را بزنید؛ بعد از آن راه برگشتی نیست. مراقب باشید. (۳ از ۳)" % n,
            {"inline_keyboard": [[{"text": "↩️ انصراف", "callback_data": "dx:0"}],
                                  [{"text": "🔴 شک ندارم، همین الان حذف شود", "callback_data": "dc:" + p[0]}]]})


def dest_button(cfg0, net, root, cb, act, pid_):
    owner = owner_of(cfg0, root)
    m = cb.get("message") or {}
    TAG[0] = ""
    note = ""
    try:
        net.api("answerCallbackQuery", {"callback_query_id": cb["id"]})
    except (ApiError, NetError):
        pass
    REPLY_TO[0] = m.get("message_id")
    ps = profiles(cfg0, root)
    pick = next((p for p in ps if p[0] == pid_), None)
    if act == "dp" and pick:
        tell(net, owner, dest_switch(cfg0, root, pick[0]))
    elif act in ("dd", "d2", "d3") and pick and pick[0] != "p1":
        tell(net, owner, *dest_confirm(pick, {"dd": 1, "d2": 2, "d3": 3}[act]))
    elif act == "dc" and pick and pick[0] != "p1":
        root["dests"] = [d for d in root.get("dests", []) if d["id"] != pick[0]]
        _PCACHE.pop(pick[0], None)
        if root.get("active") == pick[0]:
            root["active"] = "p1"
        tell(net, owner, "🗑 مقصد %s از ربات حذف شد و دیگر چیزی به آن ارسال نمی‌شود. حالا «%s» در حال مدیریت است." % (
            pick[1]["target_channel"], active_profile(cfg0, root)[1]["target_channel"]))
    elif act == "dx":
        tell(net, owner, "↩️ انصراف داده شد؛ چیزی حذف نشد.")
    else:
        tell(net, owner, "این مورد دیگر وجود ندارد.")
    REPLY_TO[0] = None
    txt, kb = dest_menu(cfg0, root)
    try:
        net.api("editMessageText", {"chat_id": m["chat"]["id"], "message_id": m["message_id"], "text": txt, "reply_markup": kb})
    except (ApiError, NetError, KeyError):
        pass


def handle_update(cfg, net, state, u):
    """Routes a bot message / button to the destination it belongs to (the one you manage, or the owner of a
    pending review / forward / source button)."""
    cfg0, root = hub_of(cfg, state)
    cb = u.get("callback_query")
    if cb:
        if cb["from"]["id"] != owner_of(cfg0, root):
            return
        data = cb.get("data") or ""
        act, _, pid = data.partition(":")
        if act in ("dp", "dd", "d2", "d3", "dc", "dx"):
            dest_button(cfg0, net, root, cb, act, pid)
            return
        if act in ("sa", "sn"):
            suggest_button(cfg0, net, root, cb, act, pid)
            return
        if act == "tx":
            cmd = TX_MAP.get(pid)
            m0 = cb.get("message") or {}
            try:
                net.api("answerCallbackQuery", {"callback_query_id": cb["id"]})
            except (ApiError, NetError):
                pass
            if cmd and m0.get("chat"):
                handle_update(cfg0, net, root, {"message": {"message_id": m0.get("message_id"), "chat": m0["chat"],
                                                            "from": cb["from"], "text": cmd}})
            return
        ps = profiles(cfg0, root)
        target = None
        if act in SRC_ACTS and "|" in pid:
            want, _, name = pid.partition("|")
            target = next((p for p in ps if p[0] == want), None)
            cb = dict(cb, data="%s:%s" % (act, name))
        elif act in ("ok", "no", "oa"):
            target = next((p for p in ps if pid in (p[2].get("pending") or {})), None)
        elif act == "fw":
            target = next((p for p in ps if pid in (p[2].get("fwd") or {})), None)
        elif act == "rm":
            target = next((p for p in ps if pid in (p[2].get("undo") or {})), None)
        elif act == "ca":
            target = next((p for p in ps if p[2].get("crisis_ask")), None)
        elif act in ("fn", "fq"):
            target = next((p for p in ps if any(a.get("pid") == pid for a in p[2].get("approved", []))), None)
        target = target or active_profile(cfg0, root)
        set_tag(target[1], target[2])
        _handle_update(target[1], net, target[2], dict(u, callback_query=cb))
        return
    m = u.get("message")
    if m and (m.get("chat") or {}).get("type") == "private" and (m.get("from") or {}).get("id") == owner_of(cfg0, root) \
            and not is_forward_or_media(m):
        REPLY_TO[0] = m.get("message_id")
        SHOW_KB[0] = (m.get("text") or "").lower().startswith(("/start", "/menu"))
        if dest_text(cfg0, net, root, (m.get("text") or "").strip()):
            return
    p = active_profile(cfg0, root)
    set_tag(p[1], p[2])
    _handle_update(p[1], net, p[2], u)


def is_forward_or_media(m):
    return any(k in m for k in FWD_KEYS) or bool(m.get("photo") or m.get("video") or m.get("animation")
                                                 or m.get("document") or m.get("voice") or m.get("sticker"))


def entities_to_html(text, ents):
    """Telegram message text + entities -> HTML (offsets are in UTF-16 units)."""
    u = text.encode("utf-16-le")
    n = len(u) // 2

    def seg(a, b):
        return html.escape(u[a * 2:b * 2].decode("utf-16-le", "replace"), quote=False)

    tags = []
    for e in ents or []:
        try:
            o, ln, t = int(e["offset"]), int(e["length"]), e.get("type")
        except (KeyError, TypeError, ValueError):
            continue
        if o < 0 or ln <= 0 or o + ln > n:
            continue
        simple = {"bold": "b", "italic": "i", "underline": "u", "strikethrough": "s", "code": "code",
                  "pre": "pre", "spoiler": "tg-spoiler"}
        if t in simple:
            tags.append((o, o + ln, "<%s>" % simple[t], "</%s>" % simple[t]))
        elif t == "text_link" and e.get("url"):
            tags.append((o, o + ln, '<a href="%s">' % html.escape(e["url"], quote=True), "</a>"))
        elif t == "url":
            link = u[o * 2:(o + ln) * 2].decode("utf-16-le", "replace")
            if not re.match(r"[a-z]+://", link, re.I):
                link = "http://" + link
            tags.append((o, o + ln, '<a href="%s">' % html.escape(link, quote=True), "</a>"))
    tags.sort(key=lambda x: (x[0], -x[1]))

    def build(a, b, items):
        out, pos, i = [], a, 0
        while i < len(items):
            st, en, op, cl = items[i]
            if st < pos:
                i += 1
                continue
            out.append(seg(pos, st))
            j, kids = i + 1, []
            while j < len(items) and items[j][0] < en:
                if items[j][1] <= en:
                    kids.append(items[j])
                j += 1
            out.append(op + build(st, en, kids) + cl)
            pos, i = en, j
        out.append(seg(pos, b))
        return "".join(out)

    return build(0, n, tags)


def crisis_active(state):
    mode = state.get("crisis_mode", "auto")
    return mode == "on" or (mode == "auto" and bool(state.get("crisis_auto")))


def forward_kb(pid, kind):
    if kind == "q":                               # waiting in the queue for its round
        return {"inline_keyboard": [[{"text": "⚡ ارسال فوری", "callback_data": "fn:%s" % pid},
                                     {"text": "🗑 حذف از صف", "callback_data": "fq:%s" % pid}]]}
    return {"inline_keyboard": [[{"text": "🔁 ارسال به‌هرحال" if kind == "fw" else "🗑 حذف از کانال",
                                  "callback_data": "%s:%s" % (kind, pid)}]]}


def hours_ago(t):
    h = max(0, (time.time() - t) / 3600.0)
    return "کمتر از ۱ ساعت" if h < 1 else "حدود %d ساعت" % round(h) if h < 48 else "%d روز" % round(h / 24)


def publish_forward(cfg, net, state, owner, ttext, media, fp, pid):
    """Send it to the channel now, remember it (so no later post repeats it), offer an undo button."""
    now = int(time.time())
    dcfg = dict(cfg, _no_wm=True) if crisis_active(state) else cfg
    net.last_sent = []
    try:
        deliver(net, dcfg, {"id": 0, "media": media}, ttext)
    except Skip as e:
        return "⚠️ ارسال نشد: %s" % e, None
    except ApiError as e:
        return "⚠️ تلگرام این پست را نپذیرفت: %s" % e.desc, None
    except NetError as e:
        return "⚠️ مشکل شبکه، ارسال نشد: %s" % e, None
    hist = state.setdefault("fp", [])
    hist.append(dict(fp, t=now, man=True, pid=pid, me=True, src=""))
    remember_origin(state, net, "", True)
    state["last_kind"] = "media" if media else "text"
    state.setdefault("posted_log", []).append(now)
    stat_add(state, cfg, "posted")
    stat_add(state, cfg, "fwd")
    und = state.setdefault("undo", {})
    und[pid] = {"ids": [list(x) for x in getattr(net, "last_sent", [])], "t": now}
    for k in [k for k, v in und.items() if now - v.get("t", 0) > 2 * 86400]:
        und.pop(k)
    return "✅ در کانال گذاشته شد.", forward_kb(pid, "rm")


def handle_forward(cfg, net, state, owner, msgs):
    msgs = sorted(msgs, key=lambda x: x.get("message_id", 0))
    REPLY_TO[0] = msgs[0].get("message_id") if msgs else None
    try:
        _handle_forward(cfg, net, state, owner, msgs)
    finally:
        REPLY_TO[0] = None


def forward_from_target(cfg, msgs):
    """Message ids of the channel when these forwarded messages come from my own channel, else None."""
    tgt = str(cfg.get("target_channel") or "").lstrip("@").lower()
    ids = []
    for m in msgs:
        fo = m.get("forward_origin") or {}
        ch = fo.get("chat") or m.get("forward_from_chat") or {}
        uname = str(ch.get("username") or "").lower()
        mid = fo.get("message_id") or m.get("forward_from_message_id")
        if ch and mid and ((tgt and uname == tgt) or str(ch.get("id")) == str(cfg.get("target_channel"))):
            ids.append(int(mid))
    return ids or None


def origin_reply(state, mids):
    o = state.get("origins") or {}
    lines, seen = [], set()
    for mid in mids:
        e = o.get(str(mid))
        if not e:
            return None
        key = (e.get("l") or "", bool(e.get("me")))
        if key in seen:
            continue
        seen.add(key)
        lines.append(e["l"] if e.get("l") else "✋ این پست را خودتان فرستاده بودید (فوروارد شما)؛ لینک مبدا ندارد.")
    return lines


def _handle_forward(cfg, net, state, owner, msgs):
    mids = forward_from_target(cfg, msgs)
    if mids:                                      # a post of MY channel: "where did this come from?"
        lines = origin_reply(state, mids)
        if lines:
            tell(net, owner, "🔗 منبع این پست:\n\n" + "\n\n".join(lines), MENU_KB)
        else:
            tell(net, owner, "🔍 منبعِ این پست را پیدا نکردم: یا بیش از ۷ روز از ارسالش گذشته، یا قبل از شروع این قابلیت "
                 "ارسال شده، یا ربات آن را نفرستاده است. (چون از کانال خودتان است، دوباره در صف ارسال نگذاشتمش.)", MENU_KB)
        return
    media, text, ents = [], "", []
    for m in msgs:
        if any(m.get(k) for k in FWD_BAD):
            tell(net, owner, "این نوع پیام (ویس، فایل، استیکر، گیف، نظرسنجی...) را نمی‌توانم بفرستم. "
                 "فقط متن، عکس و ویدیو.", MENU_KB)
            return
        if m.get("photo"):
            media.append(("photo", "tgfile:" + m["photo"][-1]["file_id"]))
        elif m.get("video"):
            media.append(("video", "tgfile:" + m["video"]["file_id"]))
        t = m.get("caption") if (m.get("photo") or m.get("video")) else m.get("text")
        if t and not text:
            text = t
            ents = m.get("caption_entities") or m.get("entities") or []
    if not text and not media:
        tell(net, owner, "متن یا عکس و ویدیویی برای ارسال پیدا نشد.", MENU_KB)
        return
    rules = Rules(cfg)
    ttext = build_text(cfg, rules, entities_to_html(text, ents))
    now = time.time()
    hist = state.setdefault("fp", [])
    hist[:] = [e for e in hist if now - e.get("t", 0) < 14 * 86400][-400:]
    fp = text_fp(norm_for_dedupe(ttext, rules.own))
    exact, look = media_info(net, media) if media else ([], [])
    fp["m"] = exact
    if look:
        fp["p"] = look
    fp["man"] = True
    pid = hashlib.sha1((ttext + repr(media) + str(int(now))).encode("utf-8")).hexdigest()[:8]
    dup = find_dup(fp, hist)
    if dup:
        fw = state.setdefault("fwd", {})
        fw[pid] = {"text": ttext, "media": [list(x) for x in media], "fp": fp, "t": int(now),
                   "mid": msgs[0].get("message_id")}
        for k in [k for k, v in fw.items() if now - v.get("t", 0) > 86400]:
            fw.pop(k)
        tell(net, owner, "⛔ تکراری است: مشابه همین پست قبلاً در کانال گذاشته شده (%s پیش). نفرستادم.\n"
             "اگر مطمئنید دوباره بفرستد، دکمه‌ی زیر را بزنید." % hours_ago(dup.get("t", now)), forward_kb(pid, "fw"))
        return
    queued = [dict(a.get("fp") or {}) for a in state.get("approved", [])]
    qd = find_dup(fp, queued) if queued else None
    if qd:
        tell(net, owner, "⛔ مشابه همین پست از قبل در صف ارسال است. دوباره اضافه‌اش نکردم.", MENU_KB)
        return
    q = state.setdefault("approved", [])
    q.append({"text": ttext, "media": [list(x) for x in media], "t": int(now), "fwd": True,
              "pid": pid, "fp": fp, "mid": msgs[0].get("message_id")})
    n = len(q)
    lab_w = ""
    if media and cfg.get("skip_image_labels", True):
        try:
            own_ = {str(cfg.get("target_channel", "")), rules.own}
            for pid_, pcfg, _ in profiles(hub_of(cfg, state)[0], hub_of(cfg, state)[1]):
                own_.add(str(pcfg.get("target_channel", "")))
            lab_ = post_image_label(cfg, net, state, own_, {"media": media})
            if lab_:
                lab_w = ("⚠️ هشدار: روی عکس آی‌دیِ یک کانال دیگر (@%s) نوشته شده؛ مثل لیبل/واترمارک است.\n"
                         "چون خودتان فرستادید، در صف ماند. اگر نمی‌خواهید ارسال شود «🗑 حذف از صف» را بزنید.\n\n" % lab_)
        except Exception:
            log.info("label check failed for a forwarded post (continuing)")
    tell(net, owner, lab_w + "✅ پذیرفته شد و در صف ارسال قرار گرفت.\n\n"
         "📥 جایگاه در صف: %s\n"
         "🕒 در دور بعدی (یا دورهای بعدی، اگر صف پر باشد) همراه پست‌های عادی در کانال گذاشته می‌شود.\n\n"
         "اگر همین حالا لازم است، دکمه‌ی «⚡ ارسال فوری» را بزنید." % fa(n), forward_kb(pid, "q"))


def flush_forwards(cfg, net, state):
    """Album parts that stopped arriving (2 s of silence) are published as one post."""
    done = False
    for gid in [g for g, b in FWD_BUF.items() if time.time() - b["t"] >= 2.0]:
        b = FWD_BUF.pop(gid)
        try:
            pc, ps = b.get("pf") or (cfg, state)
            set_tag(pc, ps)
            handle_forward(pc, net, ps, owner_of(cfg, state), b["msgs"])
        except Exception:
            log.exception("could not process a forwarded album")
        done = True
    return done


def forward_button(cfg, net, state, cb, act, pid):
    owner = owner_of(cfg, state)
    note = "این مورد منقضی شده"
    m = cb.get("message") or {}
    if act in ("fn", "fq"):
        q = state.get("approved", [])
        item = next((a for a in q if a.get("pid") == pid), None)
        if not item:
            note = "این مورد دیگر در صف نیست (شاید همین الان ارسال شده)."
        elif act == "fq":
            q.remove(item)
            note = "🗑 از صف ارسال برداشته شد."
        else:
            q.remove(item)
            REPLY_TO[0] = item.get("mid")
            msg, kb = publish_forward(cfg, net, state, owner, item["text"],
                                      [tuple(x) for x in item["media"]], item.get("fp") or {}, pid)
            REPLY_TO[0] = None
            note = msg
            if kb:
                tell(net, owner, msg, kb)
            else:
                q.insert(0, item)                 # sending failed: it stays in the queue
    elif act == "fw":
        item = (state.get("fwd") or {}).pop(pid, None)
        if item:
            REPLY_TO[0] = item.get("mid")
            msg, kb = publish_forward(cfg, net, state, owner, item["text"],
                                      [tuple(x) for x in item["media"]], item.get("fp") or {}, pid)
            note = msg
            if kb:
                tell(net, owner, msg, kb)
            REPLY_TO[0] = None
    else:
        item = (state.get("undo") or {}).pop(pid, None)
        if item:
            gone = 0
            for chat, mid in item.get("ids", []):
                try:
                    net.api("deleteMessage", {"chat_id": chat, "message_id": mid})
                    gone += 1
                except (ApiError, NetError) as e:
                    log.warning("could not delete a message: %s", getattr(e, "desc", e))
            state["fp"] = [e for e in state.get("fp", []) if e.get("pid") != pid]
            note = "🗑 از کانال حذف شد." if gone else "⚠️ حذف نشد (شاید قبلاً حذف شده یا مدتی گذشته)."
    try:
        net.api("editMessageText", {"chat_id": m["chat"]["id"], "message_id": m["message_id"],
                                    "text": (m.get("text") or "") + "\n\n" + note})
    except (ApiError, NetError, KeyError):
        pass
    try:
        net.api("answerCallbackQuery", {"callback_query_id": cb["id"], "text": note[:150]})
    except (ApiError, NetError):
        pass


def review_worthy(cfg, reason):
    if not cfg["review_suspicious"] or not reason:
        return False
    if reason.startswith("ad keyword"):
        return bool(cfg["review_keyword_ads"])
    if reason.startswith("greeting maybe"):
        return True
    return reason.startswith(("ad word", "contains a link", "mentions another", "contains a channel invite"))


def send_for_review(net, cfg, state, tag, src, p, text, reason):
    owner = owner_of(cfg, state)
    pid = hashlib.sha1(("%s/%s" % (tag, p["id"])).encode()).hexdigest()[:8]
    ocfg = dict(cfg, target_channel=owner, _no_wm=True)
    try:
        deliver(net, ocfg, p, text)
    except (Skip, ApiError, NetError) as e:
        log.warning("[%s] could not show it to the owner: %s", tag, getattr(e, "desc", e))
        return False
    state.setdefault("pending", {})[pid] = {
        "text": text, "media": [list(x) for x in p["media"]], "t": int(time.time()),
        "link": ("https://t.me/%s/%s" % (src, p["id"])) if src and p.get("id") else ""}
    ask = "☝️ این پست مشکوک به تبلیغ بود (%s) از کانال %s.\nارسال شود؟\n(اگر تا ۲۴ ساعت جواب ندهید، خودکار رد می‌شود.)" % (explain_skip(reason, dict(p, src=None)), src)
    if reason.startswith("greeting"):
        ask = ("☝️ این پست شبیه پیام تبریک/صبح‌بخیرِ بی‌محتوا بود (%s) از کانال %s.\nارسال شود؟\n"
               "(اگر تا ۲۴ ساعت جواب ندهید، خودکار رد می‌شود.)") % (reason.split("(", 1)[-1].rstrip(")"), src)
    mm = re.match(r"mentions another channel/bot \(@(.*)\)", reason)
    seen_ = ""
    if mm:
        seen_ = "https://t.me/" + mm.group(1)
    elif reason.startswith("contains a channel invite"):
        iv_ = re.search(r"(?:https?://)?(?:t|telegram)\.me/(?:\+|joinchat/)[A-Za-z0-9_-]+", "%s %s" % (p.get("text_html") or "", text or ""))
        seen_ = ("https://" + iv_.group(0).split("://")[-1]) if iv_ else ""
    else:
        ls_ = re.match(r"(?:contains a link to a site/app|link to blocked site) \(?(.*?)\)?$", reason)
        seen_ = ls_.group(1) if ls_ else ""
    if src and not reason.startswith("greeting"):
        ask += "\n\n🔗 کانال مبدأ: https://t.me/%s" % (p.get("src") or src)
        if seen_:
            ask += "\n🔗 لینک/آی‌دیِ داخل پست: %s" % seen_
    if mm and (p.get("src") or src):
        ask += "\n\nاگر @%s آی‌دیِ دومِ خودِ همین کانال است (نه تبلیغ)، دکمه‌ی 📎 را بزنید." % mm.group(1)
        state["pending"][pid].update(asrc=p.get("src") or src, aname=mm.group(1).lower())
    kb_rev = [[{"text": "✅ ارسال", "callback_data": "ok:" + pid},
               {"text": "❌ رد", "callback_data": "no:" + pid}]]
    if mm and (p.get("src") or src):
        kb_rev.append([{"text": "📎 آی‌دیِ دومِ همین منبع است (ثبت و ارسال)", "callback_data": "oa:" + pid}])
    r = tell(net, owner, ask, {"inline_keyboard": kb_rev})
    if isinstance(r, dict) and r.get("message_id"):
        state["pending"][pid].update(mid=r["message_id"], chat=owner, ask=ask)
    stat_add(state, cfg, "rev_ask")
    return True


PENDING_TTL = 24 * 3600
CARRY_TTL = 2 * 3600                              # a leftover post waits at most 2 hours for a free place


def expire_pending(cfg, net, state, now=None):
    """Same for every destination (called from the main loop)."""
    cfg0, root = hub_of(cfg, state)
    done = False
    for pid_, c, st in profiles(cfg0, root):
        done = _expire_pending(c, net, st, now) or done
    return done


def _expire_pending(cfg, net, state, now=None):
    """Posts waiting for your decision for more than 2 hours count as rejected."""
    now = now or time.time()
    old = [k for k, v in state.get("pending", {}).items() if now - v.get("t", 0) > PENDING_TTL]
    for k in old:
        v = state["pending"].pop(k)
        stat_add(state, cfg, "rev_exp")
        if v.get("mid"):
            try:
                net.api("editMessageText", {"chat_id": v["chat"], "message_id": v["mid"],
                                            "text": v.get("ask", "") + "\n\n⏳ ۲۴ ساعت بدون جواب ماند؛ خودکار رد شد."})
            except (ApiError, NetError):
                pass
    return bool(old)


def spread_by_channel(items):
    """Random order in which no source appears twice in a row (as far as the choice allows) and every
    source gets its turn before any source gets a second one - so a busy channel cannot fill a round."""
    approved = [i for i in items if i[0].startswith("approved/")]
    carried = [i for i in items if i[0].startswith("carry/")]       # older leftovers only fill what fresh posts leave free
    groups = {}
    for i in items:
        if not i[0].startswith(("approved/", "carry/")):
            groups.setdefault(i[0].split("/")[0], []).append(i)
    out, last = list(approved), None
    while groups:
        # sources with the fewest posts already placed come first: fair share
        placed = {}
        for i in out:
            placed[i[0].split("/")[0]] = placed.get(i[0].split("/")[0], 0) + 1
        low = min(placed.get(g, 0) for g in groups)
        pool = [g for g in groups if placed.get(g, 0) == low and g != last] or \
               [g for g in groups if g != last] or list(groups)
        g = random.choice(pool)
        it = max(groups[g], key=lambda i: i[1].get("id", 0))      # the newest post of that source first
        groups[g].remove(it)
        if not groups[g]:
            del groups[g]
        out.append(it)
        last = g
    return out + carried


def full_link(l):
    l = (l or "").strip()
    return ("https://" + l) if l.startswith("t.me/") else l


def remember_origin(state, net, link, me=False):
    """Which source post became which message of the channel (kept 7 days) - for the 'where is this from?' lookup."""
    now = int(time.time())
    o = state.setdefault("origins", {})
    for ch_, mid_ in getattr(net, "last_sent", None) or []:
        o[str(mid_)] = {"l": full_link(link), "t": now, "me": bool(me)}
    for k in [k for k, v in o.items() if now - v.get("t", 0) > 7 * 86400]:
        o.pop(k)


def psrc_of(media):
    return {u: list(PHOTO_SRC[u]) for k, u in media if k == "photo" and u in PHOTO_SRC}


def pick_and_order(items, limit, prev_text=False):
    """Take up to `limit` items (random order already) and arrange them so that no two
    text-only posts (no photo/video) are next to each other."""
    media = [i for i in items if i[1]["media"]]
    texts = [i for i in items if not i[1]["media"]]
    pick = []
    for i in items:                               # fair: first come in the random order
        if len(pick) >= limit:
            break
        pick.append(i)
    pm = [i for i in pick if i[1]["media"]]
    pt = [i for i in pick if not i[1]["media"]]
    spare = [i for i in media if i not in pick]
    while len(pt) > len(pm) + (0 if prev_text else 1):   # too many text posts to separate
        pt.pop()                                  # (prev_text: the last post in the channel was text, so media must open the round)
        if spare:
            pm.append(spare.pop(0))
    # alternate, starting with whichever group is bigger (media first on a tie or after a text post)
    out = []
    a, b = (pt, pm) if (len(pt) > len(pm) and not prev_text) else (pm, pt)
    while a or b:
        if a:
            out.append(a.pop(0))
        if b:
            out.append(b.pop(0))
    return out


SKIP_GROUPS = (("ad ", "تبلیغ"), ("link to blocked", "لینک/سایت"), ("contains a link", "لینک/سایت"),
               ("mentions another", "کانال یا ربات دیگر"), ("contains a channel invite", "کانال یا ربات دیگر"),
               ("it is forwarded", "فوروارد"), ("it is a reply", "ریپلای"), ("media type", "رسانه‌ی نامناسب"))
SKIP_GROUPS = SKIP_GROUPS + (("greeting", "پیام تبریک و صبح‌بخیر"), ("tiny text", "پیام یک‌کلمه‌ای"), ("image label", "لیبل کانال روی عکس"))


def iran_day(cfg, now):
    lt = time.gmtime(now + int(cfg["utc_offset_minutes"]) * 60)
    return "%04d-%02d-%02d" % (lt.tm_year, lt.tm_mon, lt.tm_mday), lt


def src_key(name):
    return hashlib.sha1(name.lower().encode("utf-8")).hexdigest()[:10]


def skip_group(what):
    return "تکراری" if what == "dup" else next((g for p, g in SKIP_GROUPS if what.startswith(p)), "سایر")


COUNTERS = ("hd_ok", "hd_web", "crisis", "seen", "found", "rounds", "send_now", "fwd", "appr", "carried", "rev_ask", "rev_ok", "rev_no", "rev_exp")


def stat_add(state, cfg, what, key=None, n=1):
    """Counters for the daily report: what = 'posted' | 'dup' | 'crisis' | a skip reason text."""
    day = iran_day(cfg, time.time())[0]
    st = state.get("stats")
    if not isinstance(st, dict) or st.get("day") != day:
        return                                   # daily_report() starts a fresh day
    if what == "posted":
        st["posted"] = st.get("posted", 0) + n
        if key:
            by = st.setdefault("by_src", {})
            by[key] = by.get(key, 0) + n
        hh = st.setdefault("by_hour", {})
        hk = str(iran_day(cfg, time.time())[1].tm_hour)
        hh[hk] = hh.get(hk, 0) + n
    elif what == "hd_why":
        d = st.setdefault("hd_why", {})
        d[key] = d.get(key, 0) + n
    elif what in COUNTERS:
        st[what] = st.get(what, 0) + n
    else:
        grp = skip_group(what)
        sk = st.setdefault("skip", {})
        sk[grp] = sk.get(grp, 0) + n


def fa(n):
    """Western digits -> Persian digits for the report."""
    return str(n).translate(str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹"))


SEP = "┄┄┄┄┄┄┄┄┄┄┄┄┄┄"


HD_WHY = {"no_map": "عکس از صفحه‌ی عمومی نیامده بود (مثلاً از دور قبل مانده یا فوروارد شما)",
          "off": "اکانت کمکی موقتاً/دائماً کنار گذاشته شده بود",
          "no_photo": "اکانت کمکی پیام/عکس را پیدا نکرد",
          "bad_data": "فایل دریافتی خراب یا خیلی کوچک بود",
          "error": "خطای ارتباط با تلگرام", "other": "نامشخص"}


def report_text(cfg, st):
    names = {src_key(n): n for n in cfg["sources"]}
    g = lambda k: int(st.get(k, 0))
    posted, fwd, appr = g("posted"), g("fwd"), g("appr")
    auto = max(0, posted - fwd - appr)
    sk = st.get("skip", {})
    rej = sum(sk.values())
    mine = auto + appr                      # chosen and sent by the bot itself
    seen = g("seen")
    left = max(0, seen - mine - rej)
    L = ["🟢 ربات فعال است", "",
         "📊 گزارش ۲۴ ساعت گذشته",
         "🗓 روز %s" % st["day"],
         "(از ۰۰:۰۰ تا ۲۴:۰۰ به وقت ایران)", "",
         SEP, "",
         "📤 ۱) کل پست‌های ارسال‌شده به کانال: %s" % fa(posted), "",
         "   • %s پست را خودِ ربات از منبع‌ها فرستاد" % fa(mine)]
    if appr:
        L.append("      (%s مستقیم + %s مشکوکِ تاییدشده‌ی شما)" % (fa(auto), fa(appr)))
    L += ["", "   • %s پست را شما فوروارد کردید و ربات فرستاد" % fa(fwd)]
    if g("carried"):
        L += ["", "   • %s پست از این‌ها در دور قبل جا نشده بود و در دور بعد رفت" % fa(g("carried"))]
    if g("hd_ok") or g("hd_web"):
        tot = g("hd_ok") + g("hd_web")
        L += ["", SEP, "", "🖼 کیفیت عکس‌ها (با اکانت کمکی)", "",
              "   📷 کل عکس‌های ارسال‌شده: %s" % fa(tot), "",
              "   ✅ با کیفیت اصلی (از خود تلگرام): %s" % fa(g("hd_ok")), "",
              "   ⚠️ با کیفیت معمولی (صفحه‌ی وب): %s" % fa(g("hd_web"))]
        wy = st.get("hd_why") or {}
        if wy:
            L += ["", "   علتِ کیفیت معمولی:"]
            for k, v in sorted(wy.items(), key=lambda x: -x[1]):
                L.append("      • %s: %s" % (HD_WHY.get(k.split(":")[0], k.split(":")[0]) + (" (%s)" % k.split(":", 1)[1] if ":" in k else ""), fa(v)))
    L += ["", SEP, "",
          "🔎 ۲) پست‌هایی که خودِ ربات بررسی کرد: %s" % fa(seen),
          "   (فورواردهای شما جزو این عدد نیست)", "",
          "   ✅ ارسال شد: %s" % fa(mine), "",
          "   ⛔ ردشد: %s" % fa(rej), "",
          "   ⏳ ارسال نشد (سقف هر دور / مانده برای دور بعد): %s" % fa(left), "",
          "   🆕 پست تازه‌ای که در منبع‌ها آمد: %s" % fa(g("found")),
          "", SEP, "", "⛔ ردشده‌ها", ""]
    if sk:
        L += ["   • %s: %s" % ("فورواردِ خودِ منبع (از جای دیگر)" if k == "فوروارد" else k, fa(v))
              for k, v in sorted(sk.items(), key=lambda x: -x[1])]
    else:
        L.append("   • هیچ‌کدام")
    if g("rev_ask"):
        L += ["", SEP, "", "🧐 پست‌های مشکوک (برای تصمیم شما)", "",
              "   • فرستاده شد برای شما: %s" % fa(g("rev_ask")),
              "   • شما تایید کردید: %s" % fa(g("rev_ok")),
              "   • شما رد کردید: %s" % fa(g("rev_no")),
              "   • بدون جواب ماند و رد شد: %s" % fa(g("rev_exp"))]
    by = sorted(st.get("by_src", {}).items(), key=lambda x: -x[1])
    if by:
        L += ["", SEP, "", "📡 سهم منبع‌ها از ارسال", ""]
        L += ["   • %s: %s" % (names.get(k, "(حذف‌شده)"), fa(v)) for k, v in by]
    hh = sorted(st.get("by_hour", {}).items(), key=lambda x: -x[1])[:3]
    L += ["", SEP, "", "⚙️ جزئیات اجرا", "",
          "   • دورهای ارسال: %s" % fa(g("rounds")),
          "   • ارسال فوری (⚡): %s" % fa(g("send_now"))]
    if hh:
        L += ["", "   • پرارسال‌ترین ساعت‌ها: " + "، ".join("%s (%s پست)" % (fa("%02d" % int(h)), fa(v)) for h, v in hh)]
    if g("crisis"):
        L += ["", "   • حالت بحران: %s بار فعال شد (با تأیید شما)" % fa(g("crisis"))]
    return "\n".join(L)


def daily_report(cfg, net, state, now):
    """One full report per day in the bot chat, sent right after midnight (Iran time) for the day that just ended."""
    owner = owner_of(cfg, state)
    day, lt = iran_day(cfg, now)
    st = state.get("stats")
    if not isinstance(st, dict) or "day" not in st:
        state["stats"] = {"day": day, "posted": 0}
        return
    if st["day"] != day:                          # a new day began: close the old one first
        if owner and state.get("rep_day") != st["day"]:
            tell(net, owner, report_text(cfg, st), MENU_KB)
            state["rep_day"] = st["day"]
        state["stats"] = {"day": day, "posted": 0}


def crisis_eval(cfg, net, state, now, counts):
    """Count the new posts of this scan, switch auto crisis on/off, return True while crisis is active."""
    arr = state.setdefault("arrivals", [])
    gap = now - state.get("last_scan_ts", now)
    state["last_scan_ts"] = int(now)
    if gap > 90 * 60:                              # the bot was away: that is catching up, not a burst
        counts = {}
    total_now = sum(counts.values())
    if total_now:
        arr.append([int(now), total_now, counts])
    arr[:] = [a for a in arr if now - a[0] < 3600]
    win = [a for a in arr if now - a[0] <= 1800]
    total = sum(a[1] for a in win)
    per = {}
    for a in win:
        for k, n in a[2].items():
            per[k] = per.get(k, 0) + n
    hot = sum(1 for n in per.values() if n >= int(cfg["crisis_channel_rate"]))
    mode = state.get("crisis_mode", "auto")
    owner = owner_of(cfg, state)
    if mode == "auto":
        if not state.get("crisis_auto"):
            ask = state.get("crisis_ask")
            if ask and now - ask.get("t", 0) > 30 * 60:       # no answer for 30 min = "no"; ask again later if it is still hot
                state.pop("crisis_ask", None)
                state["crisis_snooze"] = int(now) + 30 * 60
                ask = None
            if (total >= int(cfg["crisis_on_rate"]) or hot >= int(cfg["crisis_on_channels"])) and not ask \
                    and now >= state.get("crisis_snooze", 0):
                # it never switches itself on: it only asks you
                log.info("crisis detected (%d new posts in 30 min) - asking the owner", total)
                if owner:
                    try:
                        r = net.api("sendMessage", {"chat_id": owner, "text": (TAG[0] + "\n" if TAG[0] else "") +
                            "🚨 تعداد پست‌ها ناگهان بالا رفته (%s پست تازه در ۳۰ دقیقه).\n\n"
                            "حالت بحران فعال بشه؟\n"
                            "• بله: دورها کوتاه‌تر، تا ۳ پست آخر هر کانال و لیبل عکس‌ها غیرفعال\n"
                            "• نه: همین‌طور عادی ادامه می‌دهم (حدود یک ساعت دوباره نمی‌پرسم)" % fa(total),
                            "reply_markup": {"inline_keyboard": [[
                                {"text": "✅ بله، فعال شو", "callback_data": "ca:y"},
                                {"text": "❌ نه", "callback_data": "ca:n"}]]}})
                        state["crisis_ask"] = {"t": int(now), "total": total,
                                               "mid": (r.get("result") or {}).get("message_id") if isinstance(r, dict) else None}
                    except (ApiError, NetError) as e:
                        log.warning("could not ask about crisis mode: %s", e)
        else:
            off = False
            if total < int(cfg["crisis_off_rate"]):
                since = state.setdefault("crisis_calm_since", int(now))
                off = now - since >= 20 * 60
            else:
                state.pop("crisis_calm_since", None)
            if now - state["crisis_auto"] > float(cfg["crisis_max_hours"]) * 3600:
                off = True
            if off:
                state["crisis_auto"] = 0
                state.pop("crisis_calm_since", None)
                log.info("crisis mode switched OFF automatically")
                if owner:
                    tell(net, owner, "✅ اوضاع آرام شد؛ حالت بحران خودکار خاموش شد و ربات به حالت عادی برگشت.", MENU_KB)
    return mode == "on" or (mode == "auto" and bool(state.get("crisis_auto")))


def crisis_button(cfg, net, state, cb, ans):
    now = int(time.time())
    ask = state.pop("crisis_ask", None)
    m = cb.get("message") or {}
    if not ask:
        note = "این سؤال دیگر معتبر نیست."
    elif ans == "y":
        state["crisis_auto"] = now
        state["crisis_mode"] = "auto"
        state.pop("crisis_calm_since", None)
        state["next_run_ts"] = 0
        stat_add(state, cfg, "crisis")
        note = "🚨 حالت بحران فعال شد. با آرام شدن اوضاع خودش خاموش می‌شود (یا با «بحران: خاموش»)."
    else:
        state["crisis_snooze"] = now + 3600
        note = "❌ باشه، عادی ادامه می‌دهم. حدود یک ساعت دوباره نمی‌پرسم."
    try:
        net.api("editMessageText", {"chat_id": m["chat"]["id"], "message_id": m["message_id"],
                                    "text": (m.get("text") or "") + "\n\n" + note})
    except (ApiError, NetError, KeyError):
        pass
    try:
        net.api("answerCallbackQuery", {"callback_query_id": cb["id"], "text": note[:150]})
    except (ApiError, NetError):
        pass


SERVING = [False]          # True while the bot stays alive (--serve): buttons are answered even between two posts


def pause_serving(cfg, net, state, state_path, seconds):
    """The pause between two posts of a round. In stay-alive mode it listens for your buttons / messages
    meanwhile (instant answers). What you change (speed, sources, ...) counts from the NEXT round;
    the posts of the running round are already chosen."""
    end = time.time() + max(0.0, seconds)
    if not SERVING[0]:
        time.sleep(max(0.0, seconds))
        return
    while True:
        left = end - time.time()
        if left <= 0:
            return
        tag, t0 = TAG[0], time.time()
        try:
            process_updates(cfg, net, state, state_path, wait=max(1, min(15, left)))
        except Exception:
            log.exception("bot check between two posts failed (continuing)")
        TAG[0] = tag
        if time.time() - t0 < 1:
            time.sleep(min(1.0, max(0.0, end - time.time())))


def run_cycle_latest(cfg, net, rules, state, state_path, dry, force=False):
    """One posting round: the newest post of every source (in crisis mode the newest few), if new and
    not an ad, duplicates removed, random order, at most max_posts_per_run posts, then a pause."""
    now = time.time()
    notify = manual = False
    if not dry:
        set_tag(cfg, state)
        if not isinstance(state, SubState):        # the bot's messages are read once per loop (by the main destination)
            process_updates(cfg, net, state, state_path)
        set_tag(cfg, state)
        apply_overrides(cfg, state)                # sources / banned words changed from the bot
        daily_report(cfg, net, state, now)
        hours_update(cfg, net, state, now)
        if not isinstance(state, SubState):
            suggest_daily(cfg, net, state, now)
        state["posted_log"] = [t for t in state.get("posted_log", []) if now - t < 3 * 86400]
        if state.get("paused"):
            state.pop("run_now", None)
            log.info("switched OFF from the bot - nothing is posted")
            return
        notify = bool(state.pop("run_now", None))
        # "send now": an extra round right away. The regular schedule (next_run_ts) stays untouched.
        manual = notify and now < state.get("next_run_ts", 0)
    nxt = state.get("next_run_ts", 0)
    if not force and not dry and not manual and now < nxt:
        log.info("waiting - next posting round in about %d min", int((nxt - now) / 60) + 1)
        return
    if not cfg["sources"] and not dry:
        log.info("no sources for this destination yet - nothing to do")
        state["next_run_ts"] = time.time() + 600
        return
    # --- 1. read every source page, count what is new ---
    names = list(cfg["sources"])
    random.shuffle(names)
    pages, counts = [], {}
    for name in names:
        key = src_key(name)
        label = key if IN_CLOUD else name
        try:
            posts = parse_page(net.get(cfg["web_base"] + name))
        except NetError as e:
            log.warning("[%s] cannot open channel page: %s", label, e)
            continue
        if not posts:
            log.warning("[%s] no posts found - is the username right and the channel public?", label)
            continue
        st = state["channels"].setdefault(key, {})
        if is_muted(state, name):                  # muted from the bot: everything new counts as seen
            if not dry:
                st["last_id"] = posts[-1]["id"]
            log.info("[%s] muted - skipped", label)
            continue
        if "last_id" not in st:
            st["last_id"] = posts[-1]["id"] - 1   # first run: the newest post counts too
        new = [p for p in posts if p["id"] > st["last_id"]]
        if new:
            # an album shows up as several posts with the same time: it is ONE post; and one noisy channel
            # may not push the crisis counter alone, so each source counts at most 6 per scan
            groups = len({p["ts"] if p.get("ts") else ("id", p["id"]) for p in new})
            counts[key] = min(groups, 6)
        pages.append((name, key, label, st, new))
    crisis = False if dry else crisis_eval(cfg, net, state, now, counts)
    if crisis:
        log.info("CRISIS MODE is active: up to %d newest posts per source, short rounds, no photo label",
                 int(cfg["crisis_posts_per_channel"]))
    hour = time.gmtime(now + int(cfg["utc_offset_minutes"]) * 60).tm_hour
    n0, n1 = cfg["night_hours"]
    custom = (not dry) and (not crisis)           # speed modes (low/mid/high/manual/auto) apply
    night = False
    mode_desc = ""
    limit = 0
    if crisis:
        limit = int(cfg["crisis_max_posts"])
    elif custom:
        limit, night, mode_desc = round_target(cfg, state, now)
        if manual:
            limit = max(1, limit)                 # "send now" always tries for at least one post
        log.info("speed %s: this round should end with %d post(s)", mode_desc, limit)
        if limit <= 0:                            # a deliberately empty round (quiet hours): nothing consumed
            a, b = cfg["night_interval_minutes"] if night else cfg["interval_minutes"]
            state["next_run_ts"] = time.time() + random.uniform(float(a), float(b)) * 60
            state["last_round"] = {"t": int(time.time()), "found": sum(len(p[4]) for p in pages), "considered": 0,
                                   "posted": 0, "over": 0, "appr": 0, "rej": {}, "src": {}, "crisis": False,
                                   "mode": mode_desc, "target": 0, "why": [], "ign": {}}
            save_state(state_path, state)
            log.info("quiet round (target 0): nothing posted, posts stay available for the next round")
            return
    else:
        limit = int(cfg["max_posts_per_run"]) or 99
    # --- 2. choose candidates ---
    if not dry:
        stat_add(state, cfg, "found", n=len({p["ts"] if p.get("ts") else ("id", p["id"]) for pg in pages for p in pg[4]}))
    rec = {"found": sum(len(p[4]) for p in pages), "considered": 0, "posted": 0, "over": 0, "appr": 0,
           "rej": {}, "src": {p[1]: [len(p[4]), 0] for p in pages if p[4]}, "crisis": bool(crisis), "mode": mode_desc,
           "target": limit, "why": [], "ign": {}}

    def note(key, pid, text):
        if len(rec["why"]) < 40:
            rec["why"].append([key, pid, text])
    lab2key = {p[2]: p[1] for p in pages}
    names_by_key = {p[1]: p[0] for p in pages}
    reviewed = 0
    maxl = int(cfg["crisis_posts_per_channel"]) if crisis else int(cfg["widen_max_layers"]) if custom else 1
    maxage = float(cfg["widen_max_age_minutes"]) * 60
    done = {}                                     # how many of every source's new posts were looked at
    hist = state.setdefault("fp", [])
    hist[:] = [e for e in hist if now - e.get("t", 0) < 14 * 86400][-400:]
    eligible = []
    appr = state.get("approved", [])
    state["approved"] = []
    for a in appr:                                # posts you approved in the bot go first
        if now - a.get("t", 0) > 2 * 86400:
            continue
        fp = dict(a["fp"]) if a.get("fp") else text_fp(norm_for_dedupe(a["text"], rules.own))
        if not a.get("fp"):
            fp["m"] = []
        if a.get("fwd"):
            fp["man"] = True
            fp["pid"] = a.get("pid")
        if find_dup(fp, hist):
            continue
        eligible.append(("approved/" + hashlib.sha1(a["text"].encode()).hexdigest()[:6],
                         {"id": 0, "media": [tuple(x) for x in a["media"]] if a.get("fwd") else a["media"],
                          "fwd": bool(a.get("fwd")), "pid": a.get("pid"), "afp": a.get("fp"), "mid": a.get("mid"),
                          "alink": a.get("link") or ""},
                         a["text"], fp, None))
    carried_in = state.get("carry", [])
    state["carry"] = []
    if custom and not crisis and cfg["carry_over"]:
        for c in carried_in:                      # leftovers of earlier rounds (not sent only because the round was full)
            if now - c.get("t", 0) > CARRY_TTL:
                continue
            fp = text_fp(norm_for_dedupe(c["text"], rules.own))
            fp["m"] = []
            if find_dup(fp, hist):
                continue
            for u_, v_ in (c.get("ps") or {}).items():      # carried photos keep their original-quality source
                PHOTO_SRC.setdefault(u_, tuple(v_))
            eligible.append(("carry/" + hashlib.sha1(c["text"].encode()).hexdigest()[:6],
                             {"id": 0, "media": c["media"], "link": c.get("link"), "ckey": c.get("key"), "ct": c.get("t", now),
                              "ps": c.get("ps")},
                             c["text"], fp, None))
    elif carried_in:
        state["carry"] = carried_in               # crisis / dry run: keep them for a normal round
    _expire_pending(cfg, net, state, now)
    if not dry:
        for name, key, label, st, new in pages:
            if new:
                st["last_id"] = new[-1]["id"]     # whatever happens, these are never reconsidered
    chosen = []
    for layer in range(1, maxl + 1):
        cands = []
        for name, key, label, st, new in pages:
            if len(new) < layer:
                continue
            p = new[-layer]
            if layer >= 2 and not crisis and p.get("ts") and now - p["ts"] > maxage:
                continue                          # too old to be worth posting
            done[key] = done.get(key, 0) + 1
            rec["considered"] += 1
            if not dry:
                stat_add(state, cfg, "seen")
            reason = skip_reason(cfg, p)
            if reason and reason.startswith("greeting maybe") and not (
                    not dry and owner_of(cfg, state) and not state.get("review_off") and cfg["review_suspicious"]
                    and reviewed < int(cfg["review_max_per_round"])):
                reason = None                 # nobody can be asked right now: an unsure post is posted, not lost
            if reason:
                g = skip_group(reason)
                rec["rej"][g] = rec["rej"].get(g, 0) + 1
                why = explain_skip(reason, p)
                log.info("[%s/%d] skipped: %s", label, p["id"], reason)
                if not dry:
                    stat_add(state, cfg, reason)
                    if (owner_of(cfg, state) and not state.get("review_off") and review_worthy(cfg, reason)
                            and reviewed < int(cfg["review_max_per_round"])):
                        txt = build_text(cfg, rules, p["text_html"])
                        if send_for_review(net, cfg, state, label, name, p, txt, reason):
                            reviewed += 1
                            why += " ← برای تأیید شما فرستاده شد (پیام جدا با دکمه‌ی ارسال/رد)"
                            time.sleep(2)
                note(src_key(name), p["id"], why)
                continue
            cands.append((label, st, p))
        for label, st, p in cands:                # candidates are already in random order
            tag = "%s/%d" % (label, p["id"])
            lab_ = None
            if p["media"] and cfg.get("skip_image_labels", True):
                own_ = {str(cfg.get("target_channel", "")), rules.own}
                for pid_, pcfg, _ in profiles(hub_of(cfg, state)[0], hub_of(cfg, state)[1]):
                    own_.add(str(pcfg.get("target_channel", "")))
                lab_ = post_image_label(cfg, net, state, own_, p)
            if lab_:
                log.info("[%s] skipped: another channel's id (@%s) is written on a photo", tag, lab_)
                rec["rej"]["لیبل کانال روی عکس"] = rec["rej"].get("لیبل کانال روی عکس", 0) + 1
                note(lab2key.get(label, ""), p["id"], "روی عکس آی‌دیِ یک کانال دیگر (@%s) نوشته شده؛ مثل لیبل/واترمارک است و ارسال نشد" % lab_)
                if not dry:
                    stat_add(state, cfg, "image label")
                continue
            text = build_text(cfg, rules, p["text_html"])
            fp = text_fp(norm_for_dedupe(text, rules.own))
            fp["m"], look = media_info(net, p["media"]) if p["media"] else ([], [])
            if look:
                fp["p"] = look
            vl = video_look(net, p["media"]) if p["media"] else []
            if vl:
                fp["v"] = vl
            d, dwhy = find_dup_why(fp, hist + [c[3] for c in eligible])
            if d:
                log.info("[%s] skipped: duplicate of a post already sent/selected", tag)
                rec["rej"]["تکراری"] = rec["rej"].get("تکراری", 0) + 1
                note(lab2key.get(label, ""), p["id"], "تکراری: %s؛ %s" % (
                    dwhy, ("مشابهش %s پیش در کانال گذاشته شده بود" % hours_ago(d["t"])) if d.get("t") else
                    "در همین دور از کانال دیگری هم رسید و همان یکی ارسال شد"))
                if not dry:
                    stat_add(state, cfg, "dup")
                continue
            eligible.append((tag, p, text, fp, st))
        if not crisis:
            eligible = spread_by_channel(eligible)
        chosen = pick_and_order(eligible, limit, state.get("last_kind") == "text")
        if custom and not crisis and len(chosen) >= limit:
            break                                 # the wanted number is reached: no need to look further back
        if custom and not crisis and layer == 2 and len(chosen) < limit:
            log.info("only %d of %d wanted posts so far: also looking at older posts of each source", len(chosen), limit)
    for name, key, label, st, new in pages:
        if len(new) > done.get(key, 0):
            rec["ign"][key] = len(new) - done.get(key, 0)
    if custom and len(chosen) < limit:
        rec["short"] = limit - len(chosen)
    for item in eligible:
        if item not in chosen:
            log.info("[%s] not chosen this time", item[0])
            carry_it = custom and not crisis and not dry and bool(cfg["carry_over"])
            if item[0].startswith("carry/"):
                if carry_it and len(state["carry"]) < 12:   # still no place: wait for the next round (until it is too old)
                    state["carry"].append({"text": item[2], "media": item[1]["media"], "t": item[1].get("ct", int(now)),
                                           "link": item[1].get("link"), "key": item[1].get("ckey"),
                                           "ps": psrc_of(item[1]["media"])})
                continue
            if not item[0].startswith("approved/"):
                rec["over"] += 1
                kk = lab2key.get(item[0].split("/")[0], "")
                nm = names_by_key.get(kk)
                note(kk, item[1]["id"],
                     ("جا نشد: سقف %d پست در این دور پر شده بود" % limit) if len(chosen) >= limit else
                     "کنار گذاشته شد تا دو پست فقط‌متنی پشت‌سرهم نیایند")
                if carry_it and len(state["carry"]) < 12:
                    state["carry"].append({"text": item[2], "media": item[1]["media"], "t": int(now),
                                           "link": ("t.me/%s/%s" % (nm, item[1]["id"])) if nm and item[1].get("id") else None,
                                           "key": kk or None, "ps": psrc_of(item[1]["media"])})
                    rec["carry"] = rec.get("carry", 0) + 1
            if item[0].startswith("approved/"):   # approved by you: keep it for the next round
                keep = {"text": item[2], "media": [list(x) for x in item[1]["media"]], "t": int(now),
                        "link": item[1].get("alink") or ""}
                if item[1].get("fwd"):
                    keep.update(fwd=True, pid=item[1].get("pid"), fp=item[1].get("afp"), mid=item[1].get("mid"))
                state["approved"].append(keep)
    if not dry:
        save_state(state_path, state)
    lo, hi = cfg["crisis_delay_seconds"] if crisis else cfg["random_delay_seconds"]
    dcfg = dict(cfg, _no_wm=True) if crisis else cfg      # no ID label on photos during a crisis
    keys = {src_key(n): n for n in cfg["sources"]}
    posted = 0
    for i, (tag, p, text, fp, st) in enumerate(chosen):
        if dry:
            log.info("[%s] WOULD POST (%d media):\n%s\n----", tag, len(p["media"]), text)
            continue
        try:
            deliver(net, dcfg, p, text)
            log.info("[%s] posted", tag)
            _head = tag.split("/")[0]
            if _head in lab2key:
                _link = "https://t.me/%s/%s" % (names_by_key.get(lab2key[_head]), p["id"]) if names_by_key.get(lab2key[_head]) and p.get("id") else ""
            elif _head == "carry":
                _link = full_link(p.get("link"))
            elif p.get("fwd"):
                _link = ""
            else:
                _link = full_link(p.get("alink"))
            _me = bool(p.get("fwd"))
            hist.append(dict(fp, t=int(time.time()), src=_link, **({"me": True} if _me else {})))
            remember_origin(state, net, _link, _me)
            state["last_kind"] = "media" if p["media"] else "text"
            state.setdefault("posted_log", []).append(int(time.time()))
            stat_add(state, cfg, "posted", tag.split("/")[0] if tag.split("/")[0] in keys else None)
            if p.get("fwd") and p.get("pid"):
                und = state.setdefault("undo", {})
                und[p["pid"]] = {"ids": [list(x) for x in getattr(net, "last_sent", [])], "t": int(time.time())}
            posted += 1
            head = tag.split("/")[0]
            if head in lab2key:
                rec["src"].setdefault(lab2key[head], [0, 0])[1] += 1
                nm = names_by_key.get(lab2key[head])
                rec.setdefault("sent", []).append(["t.me/%s/%s" % (nm, p["id"]) if nm else "", ""])
            elif head == "carry":
                ck = p.get("ckey")
                if ck:
                    by = state["stats"].setdefault("by_src", {}) if isinstance(state.get("stats"), dict) else {}
                    by[ck] = by.get(ck, 0) + 1
                    rec["src"].setdefault(ck, [0, 0])[1] += 1
                rec["carried"] = rec.get("carried", 0) + 1
                stat_add(state, cfg, "carried")
                rec.setdefault("sent", []).append([p.get("link") or "", "از دور قبل مانده بود"])
            elif p.get("fwd"):
                rec["fwd"] = rec.get("fwd", 0) + 1
                stat_add(state, cfg, "fwd")
                rec.setdefault("sent", []).append(["", "پست فورواردیِ شما"])
                try:
                    tell(net, owner_of(cfg, state), "✅ پستی که فوروارد کرده بودید در کانال گذاشته شد.",
                         forward_kb(p["pid"], "rm"))
                except Exception:
                    log.exception("could not tell the owner about a sent forward")
            else:
                rec["appr"] += 1
                stat_add(state, cfg, "appr")
                rec.setdefault("sent", []).append(["", "پست تاییدشده‌ی شما"])
        except Skip as e:
            log.warning("[%s] skipped: %s", tag, e)
            note(lab2key.get(tag.split("/")[0], ""), p["id"], "ارسال نشد: %s" % e)
        except NetError as e:
            log.warning("[%s] network problem: %s", tag, e)
            note(lab2key.get(tag.split("/")[0], ""), p["id"], "ارسال نشد: مشکل شبکه (%s)" % e)
        except ApiError as e:
            log.error("[%s] Telegram refused: %s", tag, e.desc)
            note(lab2key.get(tag.split("/")[0], ""), p["id"], "ارسال نشد: تلگرام نپذیرفت (%s)" % e.desc)
        save_state(state_path, state)
        if i < len(chosen) - 1:
            pause_serving(cfg, net, state, state_path, random.uniform(float(lo), float(hi)))
    if posted and not dry:
        stat_add(state, cfg, "send_now" if manual else "rounds")
    if not dry and (rec["found"] or posted):      # what the bot's "status" button shows
        rec.update(t=int(time.time()), posted=posted)
        state["last_manual" if manual else "last_round"] = rec
    if not posted and not dry and not manual:
        state["next_run_ts"] = max(state.get("next_run_ts", 0), time.time() + 120)
        save_state(state_path, state)
    if posted and not dry and not manual:
        a, b = (cfg["crisis_interval_minutes"] if crisis
                else cfg["night_interval_minutes"] if night else cfg["interval_minutes"])
        state["next_run_ts"] = time.time() + random.uniform(float(a), float(b)) * 60
        save_state(state_path, state)
        log.info("round finished: %d posted, next round in %d-%d min or later", posted, a, b)
    if manual and not dry:
        save_state(state_path, state)
        log.info("send-now round finished: %d posted (regular schedule unchanged)", posted)
    if notify and not dry and owner_of(cfg, state):
        left = max(0, state.get("next_run_ts", 0) - time.time())
        tell(net, owner_of(cfg, state),
             ("⚡ ارسال فوری انجام شد: %d پست گذاشته شد." % posted) if posted else
             "⚡ الان پست تازه‌ی قابل‌ارسالی نیست (یا همه تکراری/ردشده‌اند).",
             MENU_KB)
        if manual:
            log.info("regular round in about %d min", left // 60 + 1)


def dump(cfg, net, rules, n, state=None, total=0):
    """TEST ONLY: send the last n posts of every source to the test channel exactly as they
    would be published (clean - no notes inside the channel). What was skipped and why goes
    to the owner's private chat with the bot."""
    if not cfg.get("_test_mode"):
        die("--dump works only in TEST MODE (target_override.txt must exist) so it can never "
            "flood your real channel.")
    owner = owner_of(cfg, state or {})
    seen = []
    sent_n = 0
    order = list(enumerate(cfg["sources"], 1))
    if total:
        random.shuffle(order)                      # fair: every source has the same chance
    for si, name in order:
        if total and sent_n >= total:
            break
        try:
            posts = parse_page(net.get(cfg["web_base"] + name))[-n:]
        except NetError as e:
            log.warning("[source %d] cannot open: %s", si, e)
            continue
        log.info("[source %d] %d posts", si, len(posts))
        report = ["📋 %s" % name]
        for p in posts:
            if total and sent_n >= total:
                break
            reason = skip_reason(cfg, p)
            text = build_text(cfg, rules, p["text_html"])
            fp = text_fp(norm_for_dedupe(text, rules.own))
            fp["m"] = media_hashes(net, p["media"]) if p["media"] else []
            dup = None if reason else find_dup(fp, [e for e, _ in seen])
            snippet = plain(p["text_html"]).replace("\n", " ")[:40]
            if reason:
                report.append("⛔ #%d رد شد: %s | %s" % (p["id"], reason, snippet))
                continue
            if dup:
                report.append("♻️ #%d تکراری (مثل %s) | %s" % (
                    p["id"], [t for e, t in seen if e is dup][0], snippet))
                continue
            seen.append((fp, "%s #%d" % (name, p["id"])))
            try:
                deliver(net, cfg, p, text)
                sent_n += 1
                report.append("✅ #%d ارسال شد | %s" % (p["id"], snippet))
            except (Skip, ApiError) as e:
                log.warning("[source %d/%d] not sent: %s", si, p["id"], getattr(e, "desc", e))
                report.append("⚠️ #%d ارسال نشد: %s" % (p["id"], getattr(e, "desc", e)))
            except NetError as e:
                log.warning("[source %d/%d] network problem: %s", si, p["id"], e)
            time.sleep(3.5)
    log.info("dump finished")


def check(cfg, net):
    ok = True
    shown = "your channel" if IN_CLOUD else cfg["target_channel"]  # cloud logs are public
    print("\n--- Checking bot and your channel ---")
    try:
        me = net.api("getMe")
        print("OK: bot token works (bot: @%s)" % me.get("username"))
    except (ApiError, NetError) as e:
        print("PROBLEM: cannot use the bot token / reach Telegram: %s" % getattr(e, "desc", e))
        print("  -> Turn your VPN on, or fix bot_token in config.json (or set 'proxy').")
        return False
    try:
        chat = net.api("getChat", {"chat_id": cfg["target_channel"]})
        can_post = None
        try:
            mem = net.api("getChatMember", {"chat_id": chat["id"], "user_id": me["id"]})
            can_post = mem.get("status") == "creator" or (
                mem.get("status") == "administrator" and mem.get("can_post_messages", True))
        except ApiError as e:
            # Telegram sometimes refuses this call; try an invisible probe instead
            print("   (member lookup said: %s - trying a direct test)" % e.desc)
            try:
                net.api("sendChatAction", {"chat_id": chat["id"], "action": "typing"})
                can_post = True
            except ApiError as e2:
                print("   (direct test said: %s)" % e2.desc)
                can_post = False
        if can_post:
            print("OK: the bot can post in %s" % shown)
        else:
            ok = False
            print("PROBLEM: this bot (@%s) cannot post in %s. Add exactly this bot as an"
                  " admin with 'Post messages' permission." % (me.get("username"), shown))
    except ApiError as e:
        ok = False
        print("PROBLEM: %s -> check target_channel spelling and add the bot as admin." % e.desc)
    except NetError as e:
        print("PROBLEM: network: %s" % e)
        return False
    print("\n--- Checking source channels ---")
    for i, src in enumerate(cfg["sources"]):
        name = ("source #%d" % (i + 1)) if IN_CLOUD else src  # logs are public in the cloud
        try:
            posts = parse_page(net.get(cfg["web_base"] + src))
        except NetError as e:
            ok = False
            print("PROBLEM: [%s] cannot open page: %s" % (name, e))
            continue
        if not posts:
            ok = False
            print("PROBLEM: [%s] no posts found - wrong username or the channel is not public" % name)
            continue
        reasons = {}
        for p in posts:
            r = skip_reason(cfg, p)
            if r:
                if IN_CLOUD:  # keep details (site names, words) out of public logs
                    r = re.sub(r"\s*\(.*?\)|\s*'.*?'", "", r)
                reasons[r] = reasons.get(r, 0) + 1
        skipped = sum(reasons.values())
        print("OK: [%s] %d recent posts visible, %d of them would be skipped (ads/unsupported)"
              % (name, len(posts), skipped))
        for r, c in sorted(reasons.items(), key=lambda x: -x[1]):
            print("   skipped %d x: %s" % (c, r))
        print("   with media: %d, text only: %d" % (
            sum(1 for p in posts if p["media"]), sum(1 for p in posts if not p["media"])))
        if skipped == len(posts) and len(posts) > 3:
            print("   WARNING: everything is being skipped - run  python repost.py --dry-run  to see why")
    print("\n" + ("ALL GOOD - you can start run.bat" if ok else "Fix the problems above, then run check again"))
    return ok


def state_digest(state):
    """What matters for saving: everything except the bot-message counter."""
    d = dict(state)
    d.pop("update_offset", None)
    return hashlib.sha1(json.dumps(d, sort_keys=True).encode()).hexdigest()


def git_push_state(path):
    """Cloud only: keep state.json safe in the repository while the long run is still alive."""
    import subprocess
    try:
        run = lambda *a: subprocess.run(a, check=False, capture_output=True, timeout=120)
        run("git", "config", "user.name", "repost-bot")
        run("git", "config", "user.email", "repost-bot@users.noreply.github.com")
        run("git", "add", path)
        if run("git", "diff", "--cached", "--quiet").returncode != 0:
            run("git", "commit", "-m", "update state")
            if run("git", "push").returncode != 0:
                run("git", "pull", "--rebase", "--autostash")
                run("git", "push")
    except Exception as e:
        log.warning("could not save state to the repository yet: %s", e)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=os.path.join(BASE_DIR, "config.json"))
    ap.add_argument("--state", default=os.path.join(BASE_DIR, "state.json"))
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--serve", type=int, default=0, metavar="MINUTES",
                    help="stay alive this many minutes: answer bot buttons every ~20 s, post rounds on schedule")
    ap.add_argument("--force", action="store_true", help="ignore the pause between rounds")
    ap.add_argument("--dump", type=int, default=0, metavar="N",
                    help="TEST MODE only: send the last N posts of every source")
    ap.add_argument("--dump-total", type=int, default=0, metavar="T",
                    help="with --dump: stop after T posts in total")
    args = ap.parse_args()

    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S",
        handlers=[logging.StreamHandler(sys.stdout),
                  logging.FileHandler(os.path.join(BASE_DIR, "repost.log"), encoding="utf-8")])

    cfg = load_config(args.config)
    net = Net(cfg)
    if args.check:
        sys.exit(0 if check(cfg, net) else 1)
    rules = Rules(cfg)
    if args.dump:
        dump(cfg, net, rules, args.dump, load_state(args.state), args.dump_total)
        return
    state = load_state(args.state)
    apply_overrides(cfg, state)
    HD["root"] = state
    HD["cfg"] = cfg
    HD["notify"] = lambda m: net.api("sendMessage", {"chat_id": owner_of(cfg, state), "text": m}) if owner_of(cfg, state) else None
    force = args.force
    log.info("Started. %d source channel(s) -> %s", len(cfg["sources"]),
             "your channel" if IN_CLOUD else cfg["target_channel"])
    deadline = time.time() + args.serve * 60
    SERVING[0] = bool(args.serve) and not args.dry_run
    saved = state_digest(state)
    first = True
    while True:
        try:
            if cfg["latest_only"]:
                run_cycle_latest(cfg, net, rules, state, args.state, args.dry_run, force and first)
            else:
                run_cycle(cfg, net, rules, state, args.state, args.dry_run)
        except Exception:
            log.exception("cycle failed (will try again)")
        for pid_, pcfg, pst in profiles(cfg, state)[1:]:     # the other destinations: each one is a separate round
            try:
                run_cycle_latest(pcfg, net, Rules(pcfg), pst, args.state, args.dry_run, force and first)
            except Exception:
                log.exception("cycle of %s failed (will try again)", pcfg["target_channel"])
        first = False
        if args.serve:
            TAG[0] = ""
            d = state_digest(state)
            if d != saved and IN_CLOUD:
                git_push_state(args.state)
                saved = d
            if time.time() + 20 < deadline:
                end = time.time() + 20             # wait for bot buttons with long polling = instant
                while time.time() < end:
                    t0 = time.time()
                    try:
                        process_updates(cfg, net, state, args.state, wait=max(1, min(15, end - t0)))
                    except Exception:
                        log.exception("bot check failed (will try again)")
                    if any(p[2].get("run_now") for p in profiles(cfg, state)):
                        break
                    if time.time() - t0 < 1:       # never spin faster than once a second
                        time.sleep(1)
                continue
            break
        if args.once or args.dry_run:
            break
        time.sleep(max(60, int(cfg["check_every_seconds"])))


if __name__ == "__main__":
    main()
