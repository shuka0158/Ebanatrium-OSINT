"""Case report: self-contained HTML (inline SVG graph + location plot) and PDF via headless Chromium."""
import html
import json
import math
import os
import shutil
import subprocess
import tempfile
import time

from . import db, service, timeline

COLORS = {"username": "#2f9e7d", "email": "#2b6cb0", "domain": "#7c4dcc", "ip": "#d9730d", "phone": "#b7791f", "name": "#d6336c", "account": "#0c8599",
          "location": "#e03131", "image": "#9c36b5", "device": "#495057", "info": "#868e96", "url": "#1c7ed6", "company": "#e8a317", "breach": "#c92a2a",
          "document": "#6741d9"}
e = html.escape
HIDE_DATA = {"thumb", "root"}


def _data_dump(d):
    d = {k: v for k, v in (d or {}).items() if k not in HIDE_DATA and v not in (None, "", [], {})}
    return json.dumps(d, indent=1, default=str, ensure_ascii=False)[:1500] if d else ""


def _graph_svg(nodes, edges, limit=70):
    deg = {}
    for ed in edges:
        deg[ed["src"]] = deg.get(ed["src"], 0) + 1
        deg[ed["dst"]] = deg.get(ed["dst"], 0) + 1
    top = sorted(nodes, key=lambda n: -deg.get(n["id"], 0))[:limit]
    top.sort(key=lambda n: (n["type"], n["label"] or n["value"]))
    if len(top) < 2:
        return ""
    cx = cy = 430
    r = 300
    pos = {}
    for i, n in enumerate(top):
        a = 2 * math.pi * i / len(top) - math.pi / 2
        pos[n["id"]] = (cx + r * math.cos(a), cy + r * math.sin(a), a)
    parts = [f'<svg viewBox="0 0 860 860" width="100%" style="max-height:900px;background:#fafbfc;border:1px solid #d0d7de;border-radius:6px">']
    for ed in edges:
        if ed["src"] in pos and ed["dst"] in pos:
            x1, y1, _ = pos[ed["src"]]
            x2, y2, _ = pos[ed["dst"]]
            parts.append(f'<line x1="{x1:.0f}" y1="{y1:.0f}" x2="{x2:.0f}" y2="{y2:.0f}" stroke="#b6bec7" stroke-width="1"/>')
    for n in top:
        x, y, a = pos[n["id"]]
        col = COLORS.get(n["type"], "#868e96")
        label = e((n["label"] or n["value"])[:26])
        anchor = "start" if math.cos(a) >= 0 else "end"
        tx = x + (10 if anchor == "start" else -10)
        parts.append(f'<circle cx="{x:.0f}" cy="{y:.0f}" r="{5 + min(deg.get(n["id"], 0), 8)}" fill="{col}"/>')
        parts.append(f'<text x="{tx:.0f}" y="{y + 3:.0f}" font-size="10" text-anchor="{anchor}" fill="#24292f">{label}</text>')
    lx = 14
    for t in sorted({n["type"] for n in top}):
        parts.append(f'<circle cx="{lx + 5}" cy="16" r="5" fill="{COLORS.get(t, "#868e96")}"/><text x="{lx + 14}" y="20" font-size="11">{e(t)}</text>')
        lx += 22 + 7 * len(t)
    parts.append("</svg>")
    note = f"<p class=meta>Showing the {len(top)} best-connected of {len(nodes)} entities.</p>" if len(nodes) > len(top) else ""
    return "".join(parts) + note


def _geo_svg(points):
    if not points:
        return ""
    W, H = 720, 360
    parts = [f'<svg viewBox="0 0 {W} {H}" width="100%" style="max-width:760px;background:#f3f6fa;border:1px solid #d0d7de;border-radius:6px">']
    for lon in range(-180, 181, 30):
        x = (lon + 180) / 360 * W
        parts.append(f'<line x1="{x:.0f}" y1="0" x2="{x:.0f}" y2="{H}" stroke="#dde3ea"/>')
    for lat in range(-90, 91, 30):
        y = (90 - lat) / 180 * H
        parts.append(f'<line x1="0" y1="{y:.0f}" x2="{W}" y2="{y:.0f}" stroke="#dde3ea"/>')
    parts.append(f'<line x1="0" y1="{H / 2}" x2="{W}" y2="{H / 2}" stroke="#b6bec7"/><line x1="{W / 2}" y1="0" x2="{W / 2}" y2="{H}" stroke="#b6bec7"/>')
    for i, (lat, lon, label) in enumerate(points, 1):
        x, y = (lon + 180) / 360 * W, (90 - lat) / 180 * H
        parts.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="6" fill="#e03131" fill-opacity=".8"/><text x="{x + 8:.0f}" y="{y + 4:.0f}" font-size="11" fill="#24292f">{i}</text>')
    parts.append("</svg>")
    return "".join(parts) + "<p class=meta>Schematic plot (equirectangular, 30° grid). Numbers match the table below.</p>"


def case_html(cid):
    c = db.q("SELECT * FROM cases WHERE id=?", (cid,), one=True)
    if not c:
        raise KeyError("case not found")
    scans, nodes, edges = service.case_graph(cid)
    events = timeline.collect(cid)
    by_type = {}
    for n in nodes:
        by_type.setdefault(n["type"], []).append(n)
    fmt = lambda ts: time.strftime("%Y-%m-%d %H:%M", time.localtime(ts))
    out = [f"""<!doctype html><meta charset=utf-8><title>{e(c['name'])}: Eba[Na]trium case report</title>
<style>@page{{size:A4;margin:14mm}}body{{font:13px/1.45 system-ui,sans-serif;color:#1b1f24;max-width:1050px;margin:0 auto;padding:0 8px}}
h1{{margin:0 0 4px}}h2{{margin:26px 0 8px;border-bottom:2px solid #1b1f24;padding-bottom:3px;break-after:avoid}}h3{{margin:16px 0 6px}}
table{{border-collapse:collapse;width:100%;margin:6px 0 14px}}td,th{{border:1px solid #d0d7de;padding:5px 7px;vertical-align:top;text-align:left}}
th{{background:#f3f4f6}}code,pre{{font-size:11px;white-space:pre-wrap;word-break:break-all;margin:0}}.meta{{color:#57606a;font-size:12px}}
.card{{display:flex;gap:12px;border:1px solid #d0d7de;border-radius:6px;padding:8px;margin:8px 0;break-inside:avoid}}.card img{{width:130px;height:130px;object-fit:cover;border-radius:4px}}
.lvl{{font:700 10px monospace;text-transform:uppercase;padding:1px 5px;border-radius:3px;background:#eee;margin-right:6px}}tr{{break-inside:avoid}}
.pill{{display:inline-block;border:1px solid #d0d7de;border-radius:10px;padding:1px 8px;margin:2px;font-size:12px}}</style>
<h1>{e(c['name'])}</h1>
<p class=meta>Eba[Na]trium OSINT case report · generated {fmt(time.time())} · case created {fmt(c['created'])} · {len(scans)} scan(s) · {len(nodes)} entities · {len(edges)} relations</p>"""]
    if c["notes"]:
        out.append(f"<h2>Analyst notes</h2><p style='white-space:pre-wrap'>{e(c['notes'])}</p>")
    out.append("<h2>Summary</h2><p>" + " ".join(f"<span class=pill><b>{len(v)}</b> {e(t)}</span>" for t, v in sorted(by_type.items(), key=lambda kv: -len(kv[1]))) + "</p>")
    out.append("<table><tr><th>#</th><th>Scan target</th><th>Type</th><th>Status</th><th>Started</th></tr>" + "".join(
        f"<tr><td>{s['id']}</td><td>{e(s['target'])}</td><td>{e(s['ttype'])}</td><td>{e(s['status'])}</td><td>{fmt(s['created'])}</td></tr>" for s in scans) + "</table>")

    findings = [n for n in nodes if n["type"] == "info" and str(n["value"]).startswith("Finding:")]
    if findings:
        out.append("<h2>Key findings</h2><ul>" + "".join(f"<li><b>{e(n['value'][8:])}</b> <span class=meta>{e(str(n['data'].get('detail', '')))}</span></li>" for n in findings) + "</ul>")

    images = [n for n in nodes if n["type"] in ("image", "document") and (n["data"].get("sha256"))]
    if images:
        out.append("<h2>Analysed files</h2>")
        for n in images:
            d = n["data"]
            img = f"<img src='{e(d['thumb'])}'>" if str(d.get("thumb", "")).startswith("data:image/") else ""
            rows = [("Taken/created", d.get("taken") or d.get("created")), ("Camera", " ".join(str(x) for x in (d.get("camera_make"), d.get("camera_model")) if x) or None),
                    ("Serial", d.get("serial")), ("Software", d.get("software") or d.get("application")), ("Author", d.get("artist") or d.get("author")),
                    ("SHA-256", d.get("sha256")), ("pHash", (d.get("perceptual_hashes") or {}).get("phash"))]
            fl = "".join(f"<div><code>{e(x)}</code></div>" for x in d.get("findings", [])[:10])
            out.append(f"<div class=card>{img}<div><b>{e(n['label'] or n['value'])}</b><table style='margin:4px 0'>" +
                       "".join(f"<tr><th style='width:110px'>{k}</th><td><code>{e(str(v))}</code></td></tr>" for k, v in rows if v) + f"</table>{fl}</div></div>")

    locs = [n for n in nodes if n["data"].get("lat") is not None and n["data"].get("lon") is not None]
    if locs:
        pts = [(float(n["data"]["lat"]), float(n["data"]["lon"]), n["label"] or n["value"]) for n in locs]
        out.append("<h2>Locations</h2>" + _geo_svg(pts) + "<table><tr><th>#</th><th>Place</th><th>Coordinates</th><th>Source</th><th>Map</th></tr>" + "".join(
            f"<tr><td>{i}</td><td>{e(l)}</td><td>{la:.5f}, {lo:.5f}</td><td>{e(str(n['data'].get('accuracy') or n['module'] or ''))}</td>"
            f"<td><a href='https://www.openstreetmap.org/?mlat={la}&mlon={lo}#map=16/{la}/{lo}'>OSM</a></td></tr>"
            for i, ((la, lo, l), n) in enumerate(zip(pts, locs), 1)) + "</table>")

    if events:
        out.append(f"<h2>Timeline ({len(events)})</h2><table><tr><th style='width:150px'>When</th><th>Event</th><th>Source</th></tr>" + "".join(
            f"<tr><td>{e(ev['iso'])}</td><td>{e(ev['title'])}<br><span class=meta>{e(ev['detail'])}</span></td><td>{e(ev['source'])}</td></tr>" for ev in events[:400]) + "</table>")

    g = _graph_svg(nodes, edges)
    if g:
        out.append("<h2>Relationship graph</h2>" + g)

    out.append("<h2>All entities</h2>")
    for t in sorted(by_type):
        out.append(f"<h3>{e(t)} ({len(by_type[t])})</h3><table><tr><th>Value</th><th>Module</th><th>Details</th></tr>")
        for n in by_type[t][:300]:
            val = e(n["label"] or n["value"])
            if str(n["value"]).startswith("http"):
                val = f"<a href='{e(n['value'])}'>{val}</a>"
            out.append(f"<tr><td>{val}</td><td>{e(n['module'] or '')}</td><td><code>{e(_data_dump(n['data']))}</code></td></tr>")
        out.append("</table>")
    out.append("<p class=meta>Collect and use information lawfully and proportionately. Verify findings before acting on them.</p>")
    return "".join(out)


def case_pdf(cid):
    exe = shutil.which("chromium") or shutil.which("chromium-browser") or shutil.which("google-chrome")
    if not exe:
        raise RuntimeError("chromium is not installed, PDF export unavailable (HTML export still works)")
    tmp = tempfile.mkdtemp(prefix="casepdf_")
    try:
        src = os.path.join(tmp, "r.html")
        out = os.path.join(tmp, "r.pdf")
        with open(src, "w", encoding="utf-8") as fh:
            fh.write(case_html(cid))
        subprocess.run([exe, "--headless=new", "--disable-gpu", f"--user-data-dir={os.path.join(tmp, 'p')}", "--no-pdf-header-footer",
                        f"--print-to-pdf={out}", "file://" + src], capture_output=True, timeout=90)
        if not os.path.exists(out):
            raise RuntimeError("PDF rendering failed")
        with open(out, "rb") as fh:
            return fh.read()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
