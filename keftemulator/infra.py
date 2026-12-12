"""Domain & infrastructure profiler: DNS, mail security, RDAP, certificate transparency, IP/ASN/ports, HTTP/TLS fingerprint.
Only passive or normal-client lookups. No port scanning: open ports come from Shodan's free InternetDB."""
import ipaddress
import re
from concurrent.futures import ThreadPoolExecutor

import dns.exception
import dns.resolver
import dns.reversename
import requests

from . import netutil

RTYPES = ("A", "AAAA", "CNAME", "MX", "NS", "TXT", "SOA", "CAA")
DKIM_SELECTORS = ("default", "google", "selector1", "selector2", "k1", "k2", "mail", "dkim", "s1", "s2", "smtp", "mandrill", "zoho", "mxvault")
SEC_HEADERS = ("strict-transport-security", "content-security-policy", "x-frame-options", "x-content-type-options",
               "referrer-policy", "permissions-policy")


def _resolver():
    r = dns.resolver.Resolver()
    r.lifetime, r.timeout = 5, 3
    return r


def _q(name, rtype):
    try:
        return [a.to_text().strip('"') for a in _resolver().resolve(name, rtype)]
    except (dns.resolver.NoAnswer, dns.resolver.NXDOMAIN, dns.resolver.NoNameservers, dns.exception.Timeout, dns.name.LabelTooLong, dns.name.EmptyLabel):
        return []


def dns_records(domain):
    out = {}
    try:
        _resolver().resolve(domain, "NS")
    except dns.resolver.NXDOMAIN:
        return {"error": "domain does not exist (NXDOMAIN)"}
    except Exception:
        pass
    for t in RTYPES:
        out[t] = _q(domain, t)
    return {k: v for k, v in out.items() if v}


def mail_security(domain, txt):
    res = {}
    spf = next((t for t in txt if t.lower().startswith("v=spf1")), None)
    if spf:
        allq = re.search(r"([+\-~?]?)all\b", spf)
        q = allq.group(1) if allq else None
        res["spf"] = {"record": spf, "includes": re.findall(r"include:(\S+)", spf), "policy": {"-": "hard fail (strict)", "~": "soft fail", "?": "neutral", "+": "ALLOWS ANYONE", "": "ALLOWS ANYONE"}.get(q, "no 'all' mechanism")}
    else:
        res["spf"] = None
    dm = _q(f"_dmarc.{domain}", "TXT")
    dm = next((t for t in dm if t.lower().startswith("v=dmarc1")), None)
    if dm:
        tags = dict(p.strip().split("=", 1) for p in dm.split(";") if "=" in p)
        res["dmarc"] = {"record": dm, "policy": tags.get("p"), "subdomain_policy": tags.get("sp"), "reports_to": tags.get("rua"), "pct": tags.get("pct")}
    else:
        res["dmarc"] = None
    def dkim(sel):
        recs = _q(f"{sel}._domainkey.{domain}", "TXT")
        return sel, any(re.search(r"\bp=[A-Za-z0-9+/=]{20,}", r.replace(" ", "")) for r in recs)
    with ThreadPoolExecutor(8) as ex:
        hits = list(ex.map(dkim, DKIM_SELECTORS))
    found = [s for s, ok in hits if ok]
    res["dkim_selectors_found"] = found
    if len(found) == len(DKIM_SELECTORS):
        res["dkim_note"] = "every selector answers: wildcard DNS, treat as inconclusive"
    res["mta_sts"] = bool(_q(f"_mta-sts.{domain}", "TXT"))
    return res


def ip_intel(ip):
    info = {"ip": ip}
    try:
        info["ptr"] = [p.rstrip(".") for p in [a.to_text() for a in _resolver().resolve(dns.reversename.from_address(ip), "PTR")]]
    except Exception:
        info["ptr"] = []
    try:   # Team Cymru IP->ASN mapping over DNS
        if ipaddress.ip_address(ip).version == 4:
            q = ".".join(reversed(ip.split("."))) + ".origin.asn.cymru.com"
            row = _q(q, "TXT")
            if row:
                asn, prefix, cc, registry, date = [x.strip() for x in row[0].split("|")][:5]
                asn = asn.split()[0]
                info.update(asn=f"AS{asn}", prefix=prefix, country=cc, registry=registry, allocated=date)
                name = _q(f"AS{asn}.asn.cymru.com", "TXT")
                if name:
                    info["asn_name"] = name[0].split("|")[-1].strip()
    except Exception:
        pass
    try:
        r = requests.get(f"https://internetdb.shodan.io/{ip}", timeout=10)
        if r.status_code == 200:
            j = r.json()
            info["shodan"] = {"ports": j.get("ports"), "hostnames": j.get("hostnames"), "cpes": j.get("cpes"), "tags": j.get("tags"), "vulns": j.get("vulns")}
        elif r.status_code == 404:
            info["shodan"] = None
    except requests.RequestException:
        pass
    info["rdap"] = netutil.rdap_ip(ip)
    return info


def subdomains(domain):
    names, src = {}, None
    try:
        r = requests.get("https://crt.sh/", params={"q": f"%.{domain}", "output": "json"}, timeout=30, headers={"User-Agent": netutil.UA})
        if r.status_code == 200:
            src = "crt.sh"
            for e in r.json():
                for n in e.get("name_value", "").split("\n"):
                    n = n.strip().lower()
                    if n and not n.startswith("*") and n.endswith(domain):
                        d = names.setdefault(n, {"first_seen": e.get("not_before"), "issuer": e.get("issuer_name")})
                        if e.get("not_before") and (not d["first_seen"] or e["not_before"] < d["first_seen"]):
                            d["first_seen"] = e["not_before"]
    except (requests.RequestException, ValueError):
        pass
    if not names:
        try:
            r = requests.get("https://api.certspotter.com/v1/issuances", params={"domain": domain, "include_subdomains": "true", "expand": "dns_names"}, timeout=25)
            if r.status_code == 200:
                src = "certspotter"
                for e in r.json():
                    for n in e.get("dns_names", []):
                        n = n.lower()
                        if not n.startswith("*") and n.endswith(domain):
                            names.setdefault(n, {"first_seen": e.get("not_before")})
        except (requests.RequestException, ValueError):
            pass
    return src, names


def web_fingerprint(domain):
    out = {}
    try:
        res = netutil.fetch_chain(f"https://{domain}", timeout=10, max_bytes=300_000)
    except Exception as e:  # noqa: BLE001
        try:
            res = netutil.fetch_chain(f"http://{domain}", timeout=10, max_bytes=300_000)
            out["https"] = False
        except Exception as e2:  # noqa: BLE001
            return {"error": str(e2)[:200]}
    h = {k.lower(): v for k, v in res["headers"].items()}
    body = res["text"][:300000]
    tech = set()
    server = h.get("server", "")
    for pat, name in ((r"cloudflare", "Cloudflare"), (r"nginx", "nginx"), (r"apache", "Apache"), (r"iis", "Microsoft IIS"), (r"litespeed", "LiteSpeed"), (r"gws|google", "Google")):
        if re.search(pat, server, re.I):
            tech.add(name)
    if "cf-ray" in h: tech.add("Cloudflare")
    if any(k.startswith("x-amz") or k == "x-amz-cf-id" for k in h): tech.add("AWS")
    if "x-vercel-id" in h: tech.add("Vercel")
    if "x-powered-by" in h: tech.add(h["x-powered-by"])
    for pat, name in ((r"wp-content|wp-includes", "WordPress"), (r"/_next/", "Next.js"), (r"cdn\.shopify\.com", "Shopify"), (r"wix\.com|wixstatic", "Wix"),
                      (r"Joomla", "Joomla"), (r"Drupal", "Drupal"), (r"squarespace", "Squarespace"), (r"ghost\.org|ghost-", "Ghost"), (r"react", "React (hint)"), (r"jquery", "jQuery")):
        if re.search(pat, body, re.I):
            tech.add(name)
    gen = re.search(r'<meta[^>]+name=["\']generator["\'][^>]+content=["\']([^"\']+)', body, re.I)
    title = re.search(r"<title[^>]*>(.*?)</title>", body, re.I | re.S)
    out.update(final_url=res["final_url"], status=res["status"], redirects=len(res["hops"]) - 1, server=server or None,
               title=(re.sub(r"\s+", " ", title.group(1)).strip()[:150] if title else None), generator=gen.group(1) if gen else None,
               technologies=sorted(tech), security_headers={k: (k in h) for k in SEC_HEADERS},
               cookies=sorted({c for hop in res["hops"] for c in hop.get("cookies", [])}), hops=res["hops"])
    return out


def analyze(target):
    target = (target or "").strip().lower()
    target = re.sub(r"^[a-z]+://", "", target).split("/")[0].split("?")[0].split(":")[0].strip(".")
    if not target or not re.fullmatch(r"[a-z0-9._-]+|[0-9a-f:]+", target):
        raise ValueError("enter a domain name or IP address")
    out = {"target": target}
    is_ip = False
    try:
        ipaddress.ip_address(target)
        is_ip = True
    except ValueError:
        pass
    out["kind"] = "ip" if is_ip else "domain"
    if is_ip:
        out["ips"] = [ip_intel(target)]
        return out

    with ThreadPoolExecutor(5) as ex:
        f_dns = ex.submit(dns_records, target)
        f_rdap = ex.submit(netutil.rdap_domain, target)
        f_ct = ex.submit(subdomains, target)
        f_web = ex.submit(web_fingerprint, target)
        f_tls = ex.submit(lambda: _safe(netutil.tls_info, target))
        out["dns"] = f_dns.result()
        out["registration"] = f_rdap.result()
        src, subs = f_ct.result()
        out["web"] = f_web.result()
        out["tls"] = f_tls.result()
    if "error" not in out["dns"]:
        out["mail"] = mail_security(target, out["dns"].get("TXT", []))
    out["subdomains"] = {"source": src, "count": len(subs)}
    names = sorted(subs)[:60]
    with ThreadPoolExecutor(16) as ex:
        resolved = list(ex.map(lambda n: (n, _q(n, "A")[:3]), names))
    out["subdomains"]["list"] = [{"name": n, "ips": ips, "first_seen": subs[n].get("first_seen")} for n, ips in resolved]
    out["subdomains"]["truncated"] = len(subs) > len(names)
    ips = list(dict.fromkeys(out["dns"].get("A", []) + out["dns"].get("AAAA", [])))[:6]
    with ThreadPoolExecutor(6) as ex:
        out["ips"] = list(ex.map(ip_intel, ips))
    return out


def _safe(fn, *a):
    try:
        return fn(*a)
    except Exception as e:  # noqa: BLE001
        return {"error": str(e)[:200]}
