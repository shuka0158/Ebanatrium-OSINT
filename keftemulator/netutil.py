"""Safe outbound helpers shared by the Lab tools.

* SSRF guard: user-supplied hosts must resolve to PUBLIC addresses only, on every redirect hop.
* Redirect walker with body-size cap, TLS certificate reader, RDAP (WHOIS replacement) client.
"""
import ipaddress
import re
import socket
import ssl
import time
from datetime import datetime, timezone
from urllib.parse import urljoin, urlsplit

import requests

UA = "Mozilla/5.0 (X11; Linux x86_64; rv:128.0) Gecko/20100101 Firefox/128.0"
MAX_BODY = 1_500_000


class Blocked(Exception):
    """Target refused (non-public address, bad scheme, unresolvable)."""


def public_ips(host):
    try:
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError) as e:
        raise Blocked(f"cannot resolve {host}: {getattr(e, 'strerror', None) or e}")
    ips = []
    for info in infos:
        ip = ipaddress.ip_address(info[4][0].split("%")[0])
        if not ip.is_global:
            raise Blocked(f"{host} resolves to a non-public address ({ip}); refused")
        if str(ip) not in ips:
            ips.append(str(ip))
    return ips


def normalize_url(raw):
    raw = (raw or "").strip()
    if not raw:
        raise Blocked("empty URL")
    if not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", raw):
        raw = "https://" + raw.lstrip("/")
    return raw


def check_url(url):
    p = urlsplit(url)
    if p.scheme not in ("http", "https"):
        raise Blocked(f"scheme '{p.scheme}' not allowed (http/https only)")
    if not p.hostname:
        raise Blocked("URL has no host")
    return p.hostname, public_ips(p.hostname)


def fetch_chain(url, max_hops=15, timeout=12, max_bytes=MAX_BODY):
    """Walk redirects manually. Returns dict(hops, final_url, status, headers, body(bytes), text, tls_error)."""
    s = requests.Session()
    s.headers.update({"User-Agent": UA, "Accept": "text/html,application/xhtml+xml,*/*;q=0.8",
                      "Accept-Language": "en-US,en;q=0.7"})
    hops, cur, tls_error = [], url, None
    for _ in range(max_hops + 1):
        host, ips = check_url(cur)
        t0 = time.time()
        verify = tls_error is None
        try:
            r = s.get(cur, allow_redirects=False, stream=True, timeout=timeout, verify=verify)
        except requests.exceptions.SSLError as e:
            if not verify:
                raise
            tls_error = str(e)[:300]
            continue
        hop = {"url": cur, "status": r.status_code, "ip": ips[0], "server": r.headers.get("Server"),
               "content_type": r.headers.get("Content-Type"), "location": r.headers.get("Location"),
               "cookies": sorted({c.split("=", 1)[0].strip() for c in r.raw.headers.getlist("Set-Cookie")}) if hasattr(r.raw.headers, "getlist") else [],
               "ms": int((time.time() - t0) * 1000), "bytes": r.headers.get("Content-Length")}
        hops.append(hop)
        if r.is_redirect or r.status_code in (301, 302, 303, 307, 308):
            loc = r.headers.get("Location")
            r.close()
            if not loc:
                break
            cur = urljoin(cur, loc)
            continue
        body = r.raw.read(max_bytes, decode_content=True) or b""
        enc = r.encoding or "utf-8"
        r.close()
        try:
            text = body.decode(enc, "replace")
        except LookupError:
            text = body.decode("utf-8", "replace")
        return {"hops": hops, "final_url": cur, "status": r.status_code, "headers": dict(r.headers),
                "body": body, "text": text, "tls_error": tls_error, "truncated": len(body) >= max_bytes}
    return {"hops": hops, "final_url": cur, "status": None, "headers": {}, "body": b"", "text": "",
            "tls_error": tls_error, "truncated": False, "loop": True}


def tls_info(host, port=443, timeout=8):
    public_ips(host)
    ctx = ssl.create_default_context()
    out = {"host": host}
    try:
        with socket.create_connection((host, port), timeout=timeout) as sock:
            with ctx.wrap_socket(sock, server_hostname=host) as tls:
                cert = tls.getpeercert()
                out.update(protocol=tls.version(), cipher=tls.cipher()[0], valid=True)
    except ssl.SSLCertVerificationError as e:
        return {**out, "valid": False, "error": e.verify_message or str(e)}
    except (OSError, ssl.SSLError) as e:
        return {**out, "valid": None, "error": str(e)[:200]}
    flat = lambda t: {k: v for rdn in t for k, v in rdn}
    nb = datetime.strptime(cert["notBefore"], "%b %d %H:%M:%S %Y %Z").replace(tzinfo=timezone.utc)
    na = datetime.strptime(cert["notAfter"], "%b %d %H:%M:%S %Y %Z").replace(tzinfo=timezone.utc)
    out.update(subject=flat(cert.get("subject", ())), issuer=flat(cert.get("issuer", ())),
               not_before=nb.isoformat(), not_after=na.isoformat(),
               days_left=(na - datetime.now(timezone.utc)).days, age_days=(datetime.now(timezone.utc) - nb).days,
               san=[v for k, v in cert.get("subjectAltName", ()) if k == "DNS"], serial=cert.get("serialNumber"))
    return out


# ------------------------------------------------------------------ RDAP
def _vcard_name(entity):
    try:
        for item in entity["vcardArray"][1]:
            if item[0] == "fn":
                return item[3]
    except (KeyError, IndexError, TypeError):
        pass
    return None


def rdap_domain(host):
    """Find registration data for the registrable part of host. Returns dict or {'error':...}."""
    labels = host.lower().strip(".").split(".")
    last_err = "no RDAP record found"
    for i in range(0, max(1, len(labels) - 1)):
        cand = ".".join(labels[i:])
        if cand.count(".") < 1:
            break
        try:
            r = requests.get(f"https://rdap.org/domain/{cand}", timeout=12, headers={"Accept": "application/rdap+json"})
        except requests.RequestException as e:
            last_err = str(e)[:150]
            break
        if r.status_code == 404:
            continue
        if r.status_code != 200:
            last_err = f"RDAP HTTP {r.status_code}"
            break
        j = r.json()
        ev = {e.get("eventAction"): e.get("eventDate") for e in j.get("events", [])}
        registrar = next((_vcard_name(e) for e in j.get("entities", []) if "registrar" in e.get("roles", [])), None)
        out = {"domain": cand, "registered": ev.get("registration"), "changed": ev.get("last changed"),
               "expires": ev.get("expiration"), "status": j.get("status", []), "registrar": registrar,
               "nameservers": [n.get("ldhName") for n in j.get("nameservers", [])]}
        try:
            out["age_days"] = (datetime.now(timezone.utc) - datetime.fromisoformat(out["registered"].replace("Z", "+00:00"))).days
        except Exception:
            pass
        return out
    return {"error": last_err}


def rdap_ip(ip):
    try:
        r = requests.get(f"https://rdap.org/ip/{ip}", timeout=12, headers={"Accept": "application/rdap+json"})
        if r.status_code != 200:
            return {"error": f"RDAP HTTP {r.status_code}"}
        j = r.json()
        return {"name": j.get("name"), "handle": j.get("handle"), "country": j.get("country"), "type": j.get("type"),
                "range": f"{j.get('startAddress')} - {j.get('endAddress')}",
                "cidr": [f"{c.get('v4prefix') or c.get('v6prefix')}/{c.get('length')}" for c in j.get("cidr0_cidrs", [])]}
    except requests.RequestException as e:
        return {"error": str(e)[:150]}


# ------------------------------------------------------------------ text indicators
def indicators(text, limit=120):
    """URLs, emails, IPs, Windows/Unix user paths, UUIDs found in free text."""
    pats = (("url", r"https?://[^\s\"'<>)\]]+"), ("email", r"[\w.+-]+@[\w-]+\.[\w.-]+"),
            ("ip", r"\b(?:\d{1,3}\.){3}\d{1,3}\b"),
            ("path", r"(?:[A-Za-z]:\\|\\\\[\w.$-]+\\|/(?:home|Users|var|mnt|srv)/)[^\s\"'<>|]{3,}"),
            ("uuid", r"\b[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}\b"))
    seen, out = set(), []
    for kind, pat in pats:
        for m in re.findall(pat, text or ""):
            m = m.rstrip(".,;")[:300]
            if (kind, m) not in seen and len(out) < limit:
                seen.add((kind, m))
                out.append({"kind": kind, "value": m})
    return out
