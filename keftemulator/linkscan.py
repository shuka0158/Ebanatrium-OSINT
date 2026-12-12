"""Link / URL analyzer: unshorten, strip trackers, walk redirects, inspect the landing page. No JS is executed."""
import base64
import binascii
import re
import unicodedata
from html import unescape
from urllib.parse import parse_qsl, unquote, urlsplit, urlunsplit, urlencode

from . import netutil

TRACKING = {
    "fbclid": "Facebook click ID", "gclid": "Google Ads click ID", "gbraid": "Google Ads (iOS) click ID",
    "wbraid": "Google Ads (web-to-app) click ID", "dclid": "Google Display click ID", "msclkid": "Microsoft Ads click ID",
    "igshid": "Instagram share ID", "igsh": "Instagram share ID", "mc_eid": "Mailchimp recipient ID (identifies YOU)",
    "mc_cid": "Mailchimp campaign ID", "_hsenc": "HubSpot tracking", "_hsmi": "HubSpot tracking", "yclid": "Yandex click ID",
    "ttclid": "TikTok click ID", "twclid": "Twitter/X click ID", "li_fat_id": "LinkedIn click ID", "vero_id": "Vero recipient ID",
    "oly_enc_id": "Omeda recipient ID", "oly_anon_id": "Omeda anonymous ID", "wickedid": "Wicked Reports ID",
    "ref_src": "Twitter/X referral source", "ref_url": "Twitter/X referral URL", "si": "Share-tracking ID (Spotify/YouTube)",
    "feature": "YouTube share feature", "pp": "YouTube share token", "s_cid": "Adobe campaign ID", "trk": "LinkedIn tracking",
    "trkid": "tracking ID", "cid": "campaign / client ID", "sr_share": "Snapchat share", "epik": "Pinterest click ID",
    "_ga": "Google Analytics client ID", "_gl": "Google cross-domain linker", "spm": "Alibaba source tracking",
    "share_id": "share ID", "from": "referral source", "source": "referral source", "ref": "referrer tag",
}
TRACK_PREFIX = ("utm_", "pk_", "mtm_", "hsa_", "ga_", "vero_", "oly_", "mkt_tok")
SHORTENERS = {"bit.ly", "t.co", "tinyurl.com", "goo.gl", "ow.ly", "is.gd", "buff.ly", "rebrand.ly", "cutt.ly", "lnkd.in", "fb.me",
              "youtu.be", "amzn.to", "shorturl.at", "bit.do", "s.id", "tiny.cc", "rb.gy", "v.gd", "trib.al", "dlvr.it", "ift.tt",
              "adf.ly", "t.ly", "short.io", "l.instagram.com", "lm.facebook.com", "l.facebook.com", "wa.me", "t.me", "spoti.fi",
              "mcaf.ee", "snip.ly", "clck.ru", "vk.cc", "ya.cc", "u.to", "qr.ae", "tr.ee", "x.co", "ouo.io", "shorte.st", "linktr.ee"}
TRACKER_HOSTS = {
    "google-analytics.com": "Google Analytics", "googletagmanager.com": "Google Tag Manager", "doubleclick.net": "Google Ads / DoubleClick",
    "connect.facebook.net": "Facebook Pixel", "facebook.com/tr": "Facebook Pixel", "hotjar.com": "Hotjar", "clarity.ms": "Microsoft Clarity",
    "mc.yandex.ru": "Yandex Metrica", "segment.com": "Segment", "segment.io": "Segment", "mixpanel.com": "Mixpanel",
    "amplitude.com": "Amplitude", "analytics.tiktok.com": "TikTok Pixel", "snap.licdn.com": "LinkedIn Insight",
    "ads-twitter.com": "Twitter/X Ads", "criteo.com": "Criteo", "taboola.com": "Taboola", "outbrain.com": "Outbrain",
    "hs-scripts.com": "HubSpot", "hsforms.net": "HubSpot Forms", "cloudflareinsights.com": "Cloudflare Analytics",
    "sentry.io": "Sentry", "newrelic.com": "New Relic", "plausible.io": "Plausible", "fullstory.com": "FullStory",
    "intercom.io": "Intercom", "crisp.chat": "Crisp chat", "tawk.to": "Tawk.to chat", "matomo": "Matomo",
    "pixel.wp.com": "WordPress stats", "adsbygoogle": "Google AdSense", "mouseflow.com": "Mouseflow", "pinimg.com/ct": "Pinterest tag",
}
SUSPICIOUS_TLD = {"zip", "mov", "top", "xyz", "click", "loan", "work", "gq", "tk", "ml", "cf", "ga", "country", "kim", "men", "support", "rest"}
BAIT_WORDS = ("login", "signin", "verify", "secure", "account", "update", "wallet", "password", "confirm", "banking", "recover", "suspend")


def _clean_url(parts):
    """Return (clean_url, removed list[{param,value,meaning}])."""
    kept, removed = [], []
    for k, v in parse_qsl(parts.query, keep_blank_values=True):
        lk = k.lower()
        if lk in TRACKING and lk not in ("from", "source", "ref", "cid", "si", "pp", "feature", "trk"):
            removed.append({"param": k, "value": v[:80], "meaning": TRACKING[lk]})
        elif lk.startswith(TRACK_PREFIX):
            removed.append({"param": k, "value": v[:80], "meaning": "campaign / analytics parameter"})
        elif lk in TRACKING:       # ambiguous names: report but keep (may be functional)
            removed.append({"param": k, "value": v[:80], "meaning": TRACKING[lk] + " (ambiguous, kept)", "kept": True})
            kept.append((k, v))
        else:
            kept.append((k, v))
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(kept), "")), removed


def _embedded(parts):
    """URLs / base64 blobs hidden inside query values or the path."""
    found = []
    for k, v in parse_qsl(parts.query, keep_blank_values=True):
        dv = unquote(v)
        if re.match(r"^https?://", dv, re.I):
            found.append({"where": f"?{k}=", "kind": "url", "value": dv[:300]})
        elif re.fullmatch(r"[A-Za-z0-9+/_-]{20,}={0,2}", v):
            try:
                raw = base64.urlsafe_b64decode(v + "=" * (-len(v) % 4))
                txt = raw.decode("utf-8")
                if txt.isprintable() and len(txt) > 6:
                    found.append({"where": f"?{k}=", "kind": "base64", "value": txt[:300]})
            except (binascii.Error, UnicodeDecodeError, ValueError):
                pass
    return found


def _homograph(host):
    notes = []
    if host.startswith("xn--") or ".xn--" in host:
        try:
            notes.append(f"punycode host decodes to: {host.encode().decode('idna')}")
        except UnicodeError:
            notes.append("punycode host (undecodable)")
    scripts = set()
    for ch in host:
        if ord(ch) > 127:
            try:
                scripts.add(unicodedata.name(ch).split()[0])
            except ValueError:
                pass
    if scripts:
        notes.append("non-ASCII characters (" + ", ".join(sorted(scripts)) + "): possible look-alike domain")
    return notes


def _page(text, final_url):
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(text, "html.parser")
    meta = lambda **kw: (soup.find("meta", attrs=kw) or {}).get("content")
    host = urlsplit(final_url).hostname or ""
    page = {"title": (soup.title.string or "").strip()[:200] if soup.title and soup.title.string else None,
            "description": meta(name="description"), "og_title": meta(property="og:title"), "og_site": meta(property="og:site_name"),
            "og_image": meta(property="og:image"), "generator": meta(name="generator"), "lang": (soup.html or {}).get("lang") if soup.html else None,
            "canonical": (soup.find("link", rel="canonical") or {}).get("href")}
    refresh = soup.find("meta", attrs={"http-equiv": re.compile("refresh", re.I)})
    if refresh:
        page["meta_refresh"] = refresh.get("content")
    scripts = [s.get("src") for s in soup.find_all("script") if s.get("src")]
    haystack = " ".join(scripts) + " " + " ".join(i.get("src", "") for i in soup.find_all("img")) + text[:200000]
    page["trackers"] = sorted({name for key, name in TRACKER_HOSTS.items() if key in haystack})
    hosts = lambda urls: sorted({urlsplit(u).hostname for u in urls if u and urlsplit(u).hostname and urlsplit(u).hostname != host})
    links = [a.get("href") for a in soup.find_all("a", href=True)]
    page["external_link_hosts"] = hosts([l for l in links if l.startswith("http")])[:40]
    page["script_hosts"] = hosts(scripts)[:30]
    page["iframes"] = [i.get("src") for i in soup.find_all("iframe") if i.get("src")][:10]
    forms = []
    for f in soup.find_all("form"):
        forms.append({"action": f.get("action"), "method": (f.get("method") or "get").lower(),
                      "password_field": bool(f.find("input", attrs={"type": "password"})),
                      "fields": [i.get("name") for i in f.find_all("input") if i.get("name")][:12]})
    page["forms"] = forms
    page["social"] = sorted({l for l in links if re.search(r"(twitter|x)\.com/|facebook\.com/|instagram\.com/|t\.me/|linkedin\.com/|youtube\.com/|github\.com/|tiktok\.com/@", l or "")})[:20]
    page["js_redirect"] = bool(re.search(r"(window|document|top)\.location(\.href)?\s*=|location\.replace\(", text))
    page["obfuscation"] = bool(re.search(r"eval\(|atob\(|unescape\(|fromCharCode", text))
    page["indicators"] = netutil.indicators(unescape(soup.get_text(" ", strip=True))[:100000], 40)
    return page


def analyze(raw):
    url = netutil.normalize_url(raw)
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    clean, removed = _clean_url(parts)
    out = {"input": raw.strip(), "normalized": url, "host": host, "clean_url": clean, "tracking": removed,
           "embedded": _embedded(parts), "is_shortener": host in SHORTENERS, "homograph": _homograph(host)}
    risk, reasons = 0, []
    add = lambda pts, why: (reasons.append({"points": pts, "why": why}))
    if parts.username or "@" in parts.netloc:
        add(3, "URL contains user-info before '@' (classic disguise trick)")
    if re.fullmatch(r"[\d.]+", host) or ":" in host:
        add(2, "host is a bare IP address")
    if host.count(".") >= 4:
        add(1, "very deep subdomain chain")
    if out["homograph"]:
        add(3, "look-alike characters / punycode in the host")
    if host.rsplit(".", 1)[-1] in SUSPICIOUS_TLD:
        add(1, f"TLD .{host.rsplit('.', 1)[-1]} is heavily abused")
    if any(w in (host + parts.path).lower() for w in BAIT_WORDS):
        add(1, "credential-bait words in host/path")

    try:
        res = netutil.fetch_chain(url)
    except netutil.Blocked as e:
        out["error"] = str(e)
        out["risk"] = {"score": risk, "level": "unknown", "reasons": reasons}
        return out
    except Exception as e:  # noqa: BLE001
        out["error"] = f"fetch failed: {e}"
        out["risk"] = {"score": risk, "level": "unknown", "reasons": reasons}
        return out

    out["hops"] = res["hops"]
    out["final_url"] = res["final_url"]
    out["status"] = res["status"]
    out["truncated"] = res["truncated"]
    fhost = urlsplit(res["final_url"]).hostname or host
    out["final_host"] = fhost
    if len(res["hops"]) > 1:
        out["redirects"] = len(res["hops"]) - 1
        hosts = [urlsplit(h["url"]).hostname for h in res["hops"]]
        if len(set(hosts)) > 2:
            add(1, f"redirect chain crosses {len(set(hosts))} different hosts")
        if len(res["hops"]) > 4:
            add(1, f"{len(res['hops']) - 1} redirects")
    if res.get("loop"):
        add(2, "redirect loop / too many redirects")
    if res["tls_error"]:
        out["tls_error"] = res["tls_error"]
        add(3, "TLS certificate failed verification")
    if res["headers"].get("Content-Disposition", "").lower().startswith("attachment") or \
            "octet-stream" in (res["headers"].get("Content-Type") or ""):
        out["download"] = True
        add(2, "link triggers a file download")
    ctype = (res["headers"].get("Content-Type") or "").lower()
    if "html" in ctype and res["text"]:
        out["page"] = _page(res["text"], res["final_url"])
        pg = out["page"]
        if any(f["password_field"] for f in pg["forms"]):
            add(1, "page has a password form")
            if any(f["action"] and f["action"].startswith("http") and urlsplit(f["action"]).hostname not in (None, fhost) for f in pg["forms"]):
                add(3, "login form posts to a different domain")
        if pg.get("meta_refresh") or pg["js_redirect"]:
            add(1, "page redirects itself (meta refresh / JS)")
        if pg["obfuscation"]:
            add(1, "obfuscated JavaScript patterns (eval/atob/fromCharCode)")
    if urlsplit(res["final_url"]).scheme == "https":
        try:
            out["tls"] = netutil.tls_info(fhost)
        except Exception as e:  # noqa: BLE001
            out["tls"] = {"error": str(e)[:150]}
    else:
        add(1, "final page is plain HTTP")
    out["registration"] = netutil.rdap_domain(fhost) if not re.fullmatch(r"[\d.]+", fhost) else None
    age = (out["registration"] or {}).get("age_days")
    if age is not None and age < 30:
        add(3, f"domain registered only {age} day(s) ago")
    elif age is not None and age < 180:
        add(1, f"domain is young ({age} days)")
    risk = sum(r["points"] for r in reasons)
    out["risk"] = {"score": risk, "level": "high" if risk >= 6 else "medium" if risk >= 3 else "low", "reasons": reasons}
    return out
