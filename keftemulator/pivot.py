"""Username / email pivot with confidence scoring.

Every site is probed twice, with the real username and with a random control username. A hit only counts as
confident when the control comes back 'absent': sites that answer 200 for everything are flagged 'unreliable'
instead of producing false positives. Profile screenshots use headless Chromium, loaded lazily per profile.
"""
import base64
import hashlib
import html as _html
import io
import os
import re
import secrets
import shutil
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor

import dns.exception
import dns.resolver
import requests
from PIL import Image

from .util import api_key

UA = "Mozilla/5.0 (X11; Linux x86_64; rv:128.0) Gecko/20100101 Firefox/128.0"
# (name, category, url template, mode, arg, username regex)
SITES = [
    ("GitHub", "code", "https://github.com/{u}", "status", None, r"[A-Za-z0-9-]{1,39}"),
    ("GitLab", "code", "https://gitlab.com/api/v4/users?username={u}", "json_nonempty", None, r"[A-Za-z0-9_.-]{2,255}"),
    ("Bitbucket", "code", "https://bitbucket.org/{u}/", "status", None, r"[A-Za-z0-9_-]{1,40}"),
    ("Codeberg", "code", "https://codeberg.org/{u}", "status", None, r"[A-Za-z0-9_.-]{1,40}"),
    ("Replit", "code", "https://replit.com/@{u}", "status", None, r"[A-Za-z0-9_]{1,30}"),
    ("CodePen", "code", "https://codepen.io/{u}", "status", None, r"[A-Za-z0-9_-]{1,30}"),
    ("DockerHub", "code", "https://hub.docker.com/v2/users/{u}/", "status", None, r"[a-z0-9_]{4,30}"),
    ("PyPI", "code", "https://pypi.org/user/{u}/", "status", None, r"[A-Za-z0-9_.-]{1,40}"),
    ("npm", "code", "https://registry.npmjs.org/-/user/org.couchdb.user:{u}", "status", None, r"[A-Za-z0-9_.-]{1,40}"),
    ("Keybase", "identity", "https://keybase.io/_/api/1.0/user/lookup.json?usernames={u}", "absent_marker", '"them":[null]', r"[A-Za-z0-9_]{2,16}"),
    ("Gravatar", "identity", "https://en.gravatar.com/{u}.json", "status", None, r"[A-Za-z0-9_-]{1,40}"),
    ("About.me", "identity", "https://about.me/{u}", "status", None, r"[A-Za-z0-9_.-]{1,40}"),
    ("Linktree", "identity", "https://linktr.ee/{u}", "status", None, r"[A-Za-z0-9_.-]{1,40}"),
    ("HackerNews", "social", "https://hacker-news.firebaseio.com/v0/user/{u}.json", "json_nonempty", None, r"[A-Za-z0-9_-]{2,15}"),
    ("Reddit", "social", "https://www.reddit.com/user/{u}/about.json", "status", None, r"[A-Za-z0-9_-]{3,20}"),
    ("Mastodon.social", "social", "https://mastodon.social/@{u}", "status", None, r"[A-Za-z0-9_]{1,30}"),
    ("VK", "social", "https://vk.com/{u}", "status", None, r"[A-Za-z0-9_.]{3,32}"),
    ("Pinterest", "social", "https://www.pinterest.com/{u}/", "status", None, r"[A-Za-z0-9_]{3,30}"),
    ("Snapchat", "social", "https://www.snapchat.com/add/{u}", "status", None, r"[A-Za-z0-9._-]{3,15}"),
    ("Medium", "blog", "https://medium.com/@{u}", "status", None, r"[A-Za-z0-9_.-]{1,40}"),
    ("Dev.to", "blog", "https://dev.to/{u}", "status", None, r"[A-Za-z0-9_]{1,30}"),
    ("Pastebin", "blog", "https://pastebin.com/u/{u}", "status", None, r"[A-Za-z0-9_]{3,30}"),
    ("Wikipedia", "blog", "https://en.wikipedia.org/wiki/User:{u}", "status", None, r"[A-Za-z0-9_.-]{1,40}"),
    ("YouTube", "media", "https://www.youtube.com/@{u}", "status", None, r"[A-Za-z0-9_.-]{3,30}"),
    ("Twitch", "media", "https://passport.twitch.tv/usernames/{u}", "status204", None, r"[A-Za-z0-9_]{4,25}"),
    ("SoundCloud", "media", "https://soundcloud.com/{u}", "status", None, r"[A-Za-z0-9_-]{3,25}"),
    ("Vimeo", "media", "https://vimeo.com/{u}", "status", None, r"[A-Za-z0-9_-]{1,30}"),
    ("Flickr", "media", "https://www.flickr.com/people/{u}/", "status", None, r"[A-Za-z0-9_@-]{1,40}"),
    ("Imgur", "media", "https://imgur.com/user/{u}", "status", None, r"[A-Za-z0-9_-]{4,30}"),
    ("Last.fm", "media", "https://www.last.fm/user/{u}", "status", None, r"[A-Za-z0-9_-]{2,15}"),
    ("Letterboxd", "media", "https://letterboxd.com/{u}/", "status", None, r"[A-Za-z0-9_]{2,15}"),
    ("Behance", "design", "https://www.behance.net/{u}", "status", None, r"[A-Za-z0-9_-]{3,30}"),
    ("Itch.io", "gaming", "https://{u}.itch.io/", "status", None, r"[a-z0-9-]{2,30}"),
    ("Steam", "gaming", "https://steamcommunity.com/id/{u}", "absent_marker", "The specified profile could not be found", r"[A-Za-z0-9_-]{2,32}"),
    ("Lichess", "gaming", "https://lichess.org/api/user/{u}", "status", None, r"[A-Za-z0-9_-]{2,30}"),
    ("Chess.com", "gaming", "https://api.chess.com/pub/player/{u}", "status", None, r"[A-Za-z0-9_-]{3,25}"),
    ("Minecraft", "gaming", "https://api.mojang.com/users/profiles/minecraft/{u}", "status", None, r"[A-Za-z0-9_]{3,16}"),
    ("Kaggle", "science", "https://www.kaggle.com/{u}", "status", None, r"[A-Za-z0-9_-]{1,40}"),
]
BY_NAME = {s[0]: s for s in SITES}
DISPOSABLE = {"mailinator.com", "guerrillamail.com", "10minutemail.com", "tempmail.com", "temp-mail.org", "yopmail.com", "trashmail.com", "getnada.com",
              "sharklasers.com", "throwawaymail.com", "maildrop.cc", "dispostable.com", "fakeinbox.com", "mailnesia.com", "mintemail.com", "moakt.com",
              "burnermail.io", "discard.email", "spamgourmet.com", "tempail.com", "emailondeck.com", "mytemp.email", "tmpmail.org", "guerrillamail.net"}
FREE = {"gmail.com", "googlemail.com", "outlook.com", "hotmail.com", "live.com", "yahoo.com", "icloud.com", "me.com", "proton.me", "protonmail.com",
        "mail.ru", "yandex.ru", "yandex.com", "gmx.com", "gmx.de", "aol.com", "zoho.com", "tutanota.com", "fastmail.com", "rambler.ru", "bk.ru", "inbox.ru"}
GENERIC_USER = re.compile(r"^[A-Za-z0-9._-]{1,40}$")


def valid_username(u):
    return bool(u and GENERIC_USER.fullmatch(u))


def _probe(url, mode, arg):
    """-> (state, status, title). state: exists | absent | unknown."""
    try:
        r = requests.get(url, headers={"User-Agent": UA, "Accept-Language": "en-US,en;q=0.8"}, timeout=9, allow_redirects=True, stream=True)
        body = r.raw.read(250_000, decode_content=True).decode("utf-8", "replace")
        r.close()
    except requests.RequestException:
        return "unknown", None, None
    st = r.status_code
    title = None
    m = re.search(r"<title[^>]*>(.*?)</title>", body, re.I | re.S)
    if m:
        title = _html.unescape(re.sub(r"\s+", " ", m.group(1))).strip()[:120]
    if title and re.search(r"just a moment|client challenge|attention required|access denied|sign up|sign in|log in|login|captcha|robot", title, re.I):
        return "unknown", st, title            # bot wall / login wall, not evidence either way
    if st in (403, 429, 503, 999) or st >= 500:
        return "unknown", st, title
    if mode == "status":
        return ("exists" if st == 200 else "absent" if st in (404, 410) else "unknown"), st, title
    if mode == "status204":
        return ("exists" if st == 204 else "absent" if st == 200 else "unknown"), st, title
    if mode == "absent_marker":
        if st == 200:
            return ("absent" if arg in body else "exists"), st, title
        return ("absent" if st == 404 else "unknown"), st, title
    if mode == "json_nonempty":
        if st == 404:
            return "absent", st, title
        return ("exists" if st == 200 and body.strip() not in ("", "[]", "null", "{}") else "absent" if st == 200 else "unknown"), st, title
    return "unknown", st, title


def _check(site, username, control):
    name, cat, url, mode, arg, rx = site
    if not re.fullmatch(rx, username):
        return {"site": name, "category": cat, "state": "skipped", "note": "username format not valid on this site"}
    u = url.format(u=username)
    state, st, title = _probe(u, mode, arg)
    res = {"site": name, "category": cat, "url": u, "status": st, "title": title, "state": state}
    if state == "exists":
        c_state = "n/a"
        if re.fullmatch(rx, control):
            c_state, _, _ = _probe(url.format(u=control), mode, arg)
        res["control"] = c_state
        if c_state == "exists":
            res["state"], res["confidence"] = "unreliable", 0.1
            res["note"] = "site also 'finds' a random username: cannot trust this result"
        else:
            conf = 0.9 if c_state == "absent" else 0.6
            if title and username.lower() in title.lower():
                conf = min(0.99, conf + 0.07)
            res["confidence"] = round(conf, 2)
    return res


def username(u):
    u = (u or "").strip().lstrip("@")
    if not valid_username(u):
        raise ValueError("username: 1-40 characters, letters, digits, . _ -")
    control = "ebx" + secrets.token_hex(6)
    with ThreadPoolExecutor(14) as ex:
        results = list(ex.map(lambda s: _check(s, u, control), SITES))
    rank = {"exists": 0, "unreliable": 1, "unknown": 2, "absent": 3, "skipped": 4}
    results.sort(key=lambda r: (rank[r["state"]], -r.get("confidence", 0), r["site"]))
    counts = {k: sum(1 for r in results if r["state"] == k) for k in rank}
    return {"username": u, "checked": len(SITES), "counts": counts, "results": results}


# ----------------------------------------------------------------- screenshots
def screenshot(site, uname):
    s = BY_NAME.get(site)
    if not s or not valid_username(uname) or not re.fullmatch(s[5], uname):
        raise ValueError("unknown site or invalid username")
    exe = shutil.which("chromium") or shutil.which("chromium-browser") or shutil.which("google-chrome")
    if not exe:
        raise RuntimeError("chromium not installed")
    url = s[2].format(u=uname)
    tmp = tempfile.mkdtemp(prefix="pivotshot_")
    try:
        out = os.path.join(tmp, "s.png")
        subprocess.run([exe, "--headless=new", "--disable-gpu", "--hide-scrollbars", "--mute-audio", "--window-size=1100,780",
                        f"--user-data-dir={os.path.join(tmp, 'profile')}", "--virtual-time-budget=7000", f"--screenshot={out}", url],
                       capture_output=True, timeout=45)
        if not os.path.exists(out):
            raise RuntimeError("screenshot failed (page blocked headless browsers or timed out)")
        with Image.open(out) as im:
            im = im.convert("RGB")
            im.thumbnail((620, 450))
            buf = io.BytesIO()
            im.save(buf, "JPEG", quality=72)
        return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ----------------------------------------------------------------- email
def _mx(domain):
    try:
        r = dns.resolver.Resolver()
        r.lifetime = 5
        return sorted(a.to_text() for a in r.resolve(domain, "MX"))
    except (dns.exception.DNSException, Exception):
        return []


def email(addr):
    addr = (addr or "").strip().lower()
    if not re.fullmatch(r"[a-z0-9._%+'-]{1,64}@[a-z0-9.-]{1,255}\.[a-z]{2,}", addr):
        raise ValueError("not a valid email address")
    local, domain = addr.rsplit("@", 1)
    h = hashlib.md5(addr.encode()).hexdigest()
    out = {"email": addr, "domain": domain, "disposable": domain in DISPOSABLE, "free_provider": domain in FREE,
           "mx": _mx(domain)}
    out["deliverable_domain"] = bool(out["mx"])

    # Gravatar (public by design)
    try:
        r = requests.get(f"https://www.gravatar.com/{h}.json", headers={"User-Agent": UA}, timeout=10)
        if r.status_code == 200:
            e = r.json()["entry"][0]
            out["gravatar"] = {"display_name": e.get("displayName"), "username": e.get("preferredUsername"), "about": e.get("aboutMe"),
                               "location": e.get("currentLocation"), "profile": e.get("profileUrl"),
                               "accounts": [{"site": a.get("shortname"), "url": a.get("url"), "verified": a.get("verified")} for a in e.get("accounts", [])],
                               "urls": [u.get("value") for u in e.get("urls", [])], "avatar": f"https://www.gravatar.com/avatar/{h}?s=200"}
        else:
            out["gravatar"] = None
    except (requests.RequestException, ValueError, KeyError, IndexError):
        out["gravatar"] = None

    # GitHub accounts that publish this address
    try:
        hdr = {"User-Agent": UA, "Accept": "application/vnd.github+json"}
        tok = api_key("github_token")
        if tok:
            hdr["Authorization"] = f"Bearer {tok}"
        r = requests.get("https://api.github.com/search/users", params={"q": f"{addr} in:email"}, headers=hdr, timeout=10)
        if r.status_code == 200:
            out["github"] = [{"login": i["login"], "url": i["html_url"], "avatar": i["avatar_url"]} for i in r.json().get("items", [])][:5]
        elif r.status_code in (403, 429):
            out["github_note"] = "GitHub rate limit hit: set a token in Settings to raise it"
    except (requests.RequestException, ValueError):
        pass

    base = local.split("+")[0]
    cands = []
    for c in (base, base.replace(".", ""), base.replace(".", "_"), base.replace(".", "-"), re.sub(r"\d+$", "", base), (out.get("gravatar") or {}).get("username")):
        if c and valid_username(c) and len(c) >= 3 and c not in cands:
            cands.append(c)
    out["username_candidates"] = cands[:6]
    return out
