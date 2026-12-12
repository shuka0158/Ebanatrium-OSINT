"""Extras for the image/document tools: OCR, sun & shadow geolocation maths, near-duplicate memory,
PRNU camera fingerprint, lossless metadata stripping and 'save to case'."""
import base64
import io
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import time
import uuid
import zipfile
from collections import OrderedDict
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
from PIL import Image, ImageOps

from . import db
from .imgmeta import _run
from .util import find_tool

# ================================================================== result cache (for save-to-case)
_CACHE = OrderedDict()
_CACHE_MAX = 30


def cache_result(res):
    token = uuid.uuid4().hex
    _CACHE[token] = (time.time(), res)
    while len(_CACHE) > _CACHE_MAX:
        _CACHE.popitem(last=False)
    return token


def get_cached(token):
    item = _CACHE.get(token)
    if not item or time.time() - item[0] > 3600:
        return None
    return item[1]


# ================================================================== JPEG structure
def jpeg_end(data):
    """Offset just after the first top-level EOI marker, or None. Skips APP segments (embedded thumbnails)."""
    n, i = len(data), 2
    while i + 4 <= n:
        if data[i] != 0xFF:
            i += 1
            continue
        m = data[i + 1]
        if m == 0xFF:
            i += 1
            continue
        if m in (0xD8, 0x01) or 0xD0 <= m <= 0xD7:
            i += 2
            continue
        if m == 0xD9:
            return i + 2
        seglen = int.from_bytes(data[i + 2:i + 4], "big")
        i += 2 + seglen
        if m == 0xDA:                                   # entropy-coded data until the next real marker
            while True:
                j = data.find(b"\xff", i)
                if j == -1 or j + 1 >= n:
                    return None
                nxt = data[j + 1]
                if nxt == 0 or 0xD0 <= nxt <= 0xD7:
                    i = j + 2
                elif nxt == 0xFF:
                    i = j + 1
                else:
                    i = j
                    break
    return None


# ================================================================== OCR
_LANGS = None


def _tess_langs(exe):
    global _LANGS
    if _LANGS is None:
        _, out, _ = _run([exe, "--list-langs"], timeout=15)
        avail = set(out.split()[1:])
        _LANGS = "+".join(l for l in ("eng", "rus", "kat") if l in avail) or "eng"
    return _LANGS


def ocr(path):
    exe = shutil.which("tesseract")
    if not exe:
        return {"error": "tesseract is not installed"}
    tmp = tempfile.mkdtemp(prefix="ocr_")
    try:
        with Image.open(path) as im:
            im = ImageOps.exif_transpose(im).convert("L")
            m = max(im.size)
            if m > 2600:
                im = im.resize((int(im.width * 2600 / m), int(im.height * 2600 / m)), Image.LANCZOS)
            elif m < 1000:
                im = im.resize((im.width * 2, im.height * 2), Image.LANCZOS)
            im = ImageOps.autocontrast(im)
            src = os.path.join(tmp, "o.png")
            im.save(src)
        langs = _tess_langs(exe)
        rc, out, err = _run([exe, src, "stdout", "-l", langs, "--psm", "11", "tsv"], timeout=70)
        lines = {}
        for row in out.splitlines()[1:]:
            c = row.split("\t")
            if len(c) < 12 or not c[11].strip():
                continue
            try:
                conf = float(c[10])
            except ValueError:
                continue
            word = c[11].strip()
            if conf >= 65 and len(re.sub(r"\W", "", word)) >= 2:
                lines.setdefault((c[2], c[3], c[4]), []).append((int(c[6]), word, conf))
        text, seen = [], set()
        for key in sorted(lines, key=lambda k: tuple(map(int, k))):
            ws = [w for _, w, _ in sorted(lines[key])]
            line = " ".join(ws)
            alnum = re.sub(r"\W", "", line)
            letters = sum(c.isalpha() for c in alnum)
            if len(alnum) >= 4 and letters >= 0.5 * len(alnum) and len(set(alnum.lower())) >= 3 and line.lower() not in seen:
                seen.add(line.lower())
                text.append(line)
        return {"langs": langs, "lines": text[:60], "text": "\n".join(text[:60])}
    except Exception as e:  # noqa: BLE001
        return {"error": str(e)[:200]}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ================================================================== sun / shadow maths (NOAA)
def _jd(dt):
    y, m = dt.year, dt.month
    d = dt.day + (dt.hour + (dt.minute + dt.second / 60) / 60) / 24
    if m <= 2:
        y, m = y - 1, m + 12
    a = y // 100
    b = 2 - a + a // 4
    return int(365.25 * (y + 4716)) + int(30.6001 * (m + 1)) + d + b - 1524.5


def solar_declination_eot(dt):
    t = (_jd(dt) - 2451545.0) / 36525.0
    r = math.radians
    l0 = (280.46646 + t * (36000.76983 + t * 0.0003032)) % 360
    m = 357.52911 + t * (35999.05029 - 0.0001537 * t)
    e = 0.016708634 - t * (0.000042037 + 0.0000001267 * t)
    c = (math.sin(r(m)) * (1.914602 - t * (0.004817 + 0.000014 * t)) + math.sin(r(2 * m)) * (0.019993 - 0.000101 * t)
         + math.sin(r(3 * m)) * 0.000289)
    omega = 125.04 - 1934.136 * t
    lam = l0 + c - 0.00569 - 0.00478 * math.sin(r(omega))
    eps = 23 + (26 + (21.448 - t * (46.815 + t * (0.00059 - t * 0.001813))) / 60) / 60 + 0.00256 * math.cos(r(omega))
    decl = math.degrees(math.asin(math.sin(r(eps)) * math.sin(r(lam))))
    y = math.tan(r(eps) / 2) ** 2
    eot = 4 * math.degrees(y * math.sin(2 * r(l0)) - 2 * e * math.sin(r(m)) + 4 * e * y * math.sin(r(m)) * math.cos(2 * r(l0))
                           - 0.5 * y * y * math.sin(4 * r(l0)) - 1.25 * e * e * math.sin(2 * r(m)))
    return decl, eot


def subsolar_point(dt):
    decl, eot = solar_declination_eot(dt)
    hours = dt.hour + dt.minute / 60 + dt.second / 3600
    lon = -15 * (hours - 12 + eot / 60)
    return decl, (lon + 180) % 360 - 180


def sun_at(lat, lon, dt):
    decl, slon = subsolar_point(dt)
    r = math.radians
    h = (lon - slon + 180) % 360 - 180          # >0 after local solar noon
    sin_el = math.sin(r(lat)) * math.sin(r(decl)) + math.cos(r(lat)) * math.cos(r(decl)) * math.cos(r(h))
    el = math.degrees(math.asin(max(-1, min(1, sin_el))))
    az = (math.degrees(math.atan2(math.sin(r(h)), math.cos(r(h)) * math.sin(r(lat)) - math.tan(r(decl)) * math.cos(r(lat)))) + 180) % 360
    out = {"azimuth": round(az, 1), "elevation": round(el, 2), "above_horizon": el > 0}
    if el > 1:
        out["shadow_to_height_ratio"] = round(1 / math.tan(r(el)), 3)
        out["shadow_points_toward"] = round((az + 180) % 360, 1)
    return out


def destination(lat, lon, bearing, dist_deg):
    r, d = math.radians, math.radians(dist_deg)
    p1, l1, th = r(lat), r(lon), r(bearing)
    p2 = math.asin(math.sin(p1) * math.cos(d) + math.cos(p1) * math.sin(d) * math.cos(th))
    l2 = l1 + math.atan2(math.sin(th) * math.sin(d) * math.cos(p1), math.cos(d) - math.sin(p1) * math.sin(p2))
    return math.degrees(p2), (math.degrees(l2) + 540) % 360 - 180


def parse_utc(s, offset_hours=0.0):
    """ISO / EXIF style timestamp -> aware UTC datetime. offset_hours applied when the string has no zone."""
    s = str(s).strip().replace("Z", "+00:00")
    m = re.match(r"^(\d{4})[:\-](\d{2})[:\-](\d{2})[T ](\d{2}):(\d{2}):(\d{2})(?:\.\d+)?\s*([+-]\d{2}:?\d{2})?$", s)
    if not m:
        raise ValueError("time format must look like 2024-05-01 12:00:00")
    y, mo, d, h, mi, se, tz = m.groups()
    dt = datetime(int(y), int(mo), int(d), int(h), int(mi), int(se))
    if tz:
        sign = -1 if tz[0] == "-" else 1
        tz = tz[1:].replace(":", "")
        off = sign * (int(tz[:2]) + int(tz[2:]) / 60)
    else:
        off = offset_hours
    return (dt - timedelta(hours=off)).replace(tzinfo=timezone.utc)


def sun_circle(time_str, offset_hours, elevation=None, height=None, shadow=None, bearing=None):
    """Where on Earth is the sun at this elevation at this instant? A circle around the sub-solar point,
    optionally narrowed to one point if the shadow's compass bearing is known."""
    dt = parse_utc(time_str, offset_hours)
    if elevation is None:
        if not height or not shadow or height <= 0 or shadow <= 0:
            raise ValueError("give an elevation angle, or object height and shadow length")
        elevation = math.degrees(math.atan2(height, shadow))
    if not 0 < elevation < 90:
        raise ValueError("sun elevation must be between 0 and 90 degrees")
    decl, slon = subsolar_point(dt)
    ang = 90 - elevation
    out = {"time_utc": dt.isoformat(), "elevation": round(elevation, 2), "subsolar": {"lat": round(decl, 4), "lon": round(slon, 4)},
           "radius_km": round(ang * 111.195, 1), "angular_radius_deg": round(ang, 3)}
    out["circle"] = [list(destination(decl, slon, b, ang)) for b in range(0, 360, 5)]
    if bearing is not None:
        plat, plon = destination(decl, slon, float(bearing) % 360, ang)
        out["point"] = {"lat": round(plat, 4), "lon": round(plon, 4)}
    return out


def sun_info(summary, num, gps):
    """Sun position at capture time for a photo that has GPS plus a usable timestamp."""
    if not gps:
        return None
    try:
        if num.get("GPSDateTime"):
            dt, src = parse_utc(str(num["GPSDateTime"]).rstrip("Z")), "GPS clock (UTC)"
        elif summary.get("taken") and summary.get("taken_offset"):
            dt, src = parse_utc(str(summary["taken"]).rstrip("Z") + " " + str(summary["taken_offset"])), "EXIF time + offset"
        else:
            return None
    except ValueError:
        return None
    info = sun_at(gps["lat"], gps["lon"], dt)
    info.update(time_utc=dt.isoformat(), source=src)
    if not info["above_horizon"]:
        info["note"] = "sun was BELOW the horizon at this place and time: night shot, or the timestamp/location is wrong or edited"
    return info


# ================================================================== near-duplicate memory
_TABLE_READY = False


def _ensure_table():
    global _TABLE_READY
    if not _TABLE_READY:
        db.x("""CREATE TABLE IF NOT EXISTS imgmeta_seen(
                id INTEGER PRIMARY KEY AUTOINCREMENT, sha256 TEXT, ahash TEXT, dhash TEXT, phash TEXT, name TEXT,
                size INTEGER, taken TEXT, camera TEXT, serial TEXT, lat REAL, lon REAL, thumb TEXT, seen REAL)""")
        _TABLE_READY = True


def thumb_uri(path, px=96):
    try:
        with Image.open(path) as im:
            im = ImageOps.exif_transpose(im).convert("RGB")
            im.thumbnail((px, px))
            buf = io.BytesIO()
            im.save(buf, "JPEG", quality=60)
            return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()
    except Exception:
        return None


def _ham(a, b):
    try:
        return bin(int(a, 16) ^ int(b, 16)).count("1")
    except (TypeError, ValueError):
        return 64


def match_and_remember(res, path, remember=True):
    _ensure_table()
    hs = res.get("image", {}).get("hashes", {})
    sha = res["file"]["hashes"]["sha256"]
    matches = []
    for r in db.q("SELECT * FROM imgmeta_seen ORDER BY id DESC LIMIT 5000"):
        if r["sha256"] == sha:
            matches.append({"kind": "identical file", "distance": 0, "name": r["name"], "seen": r["seen"], "thumb": r["thumb"],
                            "taken": r["taken"], "camera": r["camera"]})
            continue
        d = min(_ham(hs.get("phash"), r["phash"]), _ham(hs.get("dhash"), r["dhash"])) if hs else 64
        if d <= 10:
            matches.append({"kind": "near-duplicate" if d > 3 else "visually identical", "distance": d, "name": r["name"], "seen": r["seen"],
                            "thumb": r["thumb"], "taken": r["taken"], "camera": r["camera"]})
    matches.sort(key=lambda m: m["distance"])
    already = any(m["kind"] == "identical file" for m in matches)
    if remember and not already and hs:
        s = res.get("summary", {})
        g = res.get("gps") or {}
        db.x("INSERT INTO imgmeta_seen(sha256,ahash,dhash,phash,name,size,taken,camera,serial,lat,lon,thumb,seen) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
             (sha, hs.get("ahash"), hs.get("dhash"), hs.get("phash"), res["file"]["name"], res["file"]["size"], s.get("taken"),
              " ".join(str(x) for x in (s.get("camera_make"), s.get("camera_model")) if x) or None, str(s.get("serial") or "") or None,
              g.get("lat"), g.get("lon"), thumb_uri(path), time.time()))
    return matches[:12]


def history(limit=200):
    _ensure_table()
    return [dict(r) for r in db.q("SELECT id,sha256,phash,name,size,taken,camera,serial,lat,lon,thumb,seen FROM imgmeta_seen ORDER BY id DESC LIMIT ?", (limit,))]


def clear_history():
    _ensure_table()
    db.x("DELETE FROM imgmeta_seen")


# ================================================================== PRNU camera fingerprint (experimental)
def _gauss_fft(a, sigma):
    fy = np.fft.fftfreq(a.shape[0])[:, None]
    fx = np.fft.rfftfreq(a.shape[1])[None, :]
    h = np.exp(-2 * (np.pi ** 2) * (sigma ** 2) * (fx ** 2 + fy ** 2))
    return np.fft.irfft2(np.fft.rfft2(a) * h, s=a.shape)


def _residual(path, size):
    with Image.open(path) as im:
        g = np.asarray(im.convert("L"), dtype=np.float32)       # raw orientation on purpose
    h, w = g.shape
    y0, x0 = (h - size) // 2, (w - size) // 2
    c = g[y0:y0 + size, x0:x0 + size]
    res = c - _gauss_fft(c, 1.2)
    local = np.sqrt(np.maximum(_gauss_fft(res * res, 4.0), 0))
    res = res / (local + 2.0)                                    # damp edges / texture that leak scene content
    res -= res.mean(axis=1, keepdims=True)
    res -= res.mean(axis=0, keepdims=True)
    return res


def _pce(a, b):
    fa, fb = np.fft.rfft2(a), np.fft.rfft2(b)
    cc = np.fft.irfft2(fa * np.conj(fb), s=a.shape) / (np.linalg.norm(a) * np.linalg.norm(b) + 1e-9)
    iy, ix = np.unravel_index(np.argmax(np.abs(cc)), cc.shape)
    peak = float(cc[iy, ix])
    mask = np.ones_like(cc, dtype=bool)
    for dy in range(-5, 6):
        for dx in range(-5, 6):
            mask[(iy + dy) % cc.shape[0], (ix + dx) % cc.shape[1]] = False
    energy = float(np.mean(cc[mask] ** 2)) + 1e-18
    return {"ncc": round(float(cc[0, 0]), 5), "peak": round(peak, 5), "pce": round(math.copysign(peak * peak / energy, peak), 1),
            "shift": [int(((iy + cc.shape[0] // 2) % cc.shape[0]) - cc.shape[0] // 2), int(((ix + cc.shape[1] // 2) % cc.shape[1]) - cc.shape[1] // 2)]}


def prnu_compare(items):
    """items: [(name, path)]. Returns pair table. Needs same-size, unscaled originals."""
    dims = {}
    for name, path in items:
        try:
            with Image.open(path) as im:
                dims[name] = im.size
        except Exception:
            dims[name] = None
    out = {"images": [{"name": n, "size": dims[n]} for n, _ in items], "pairs": [], "notes": []}
    ok = [(n, p) for n, p in items if dims[n]]
    if len(ok) < 2:
        out["notes"].append("need at least two readable images")
        return out
    by_dim = {}
    for n, p in ok:
        by_dim.setdefault(dims[n], []).append((n, p))
    cache = {}
    for dim, group in by_dim.items():
        if len(group) < 2:
            continue
        size = min(1024, (min(dim) // 64) * 64)
        if size < 512:
            out["notes"].append(f"{dim[0]}x{dim[1]} is too small for reliable fingerprinting")
            continue
        for n, p in group:
            cache[n] = _residual(p, size)
        for i in range(len(group)):
            for j in range(i + 1, len(group)):
                a, b = group[i][0], group[j][0]
                r = _pce(cache[a], cache[b])
                r.update(a=a, b=b, size=f"{dim[0]}x{dim[1]}",
                         verdict="likely the same camera sensor" if (r["pce"] >= 60 and r["ncc"] >= 0.02) else "possible match" if (r["pce"] >= 40 and r["ncc"] >= 0.01) else "no evidence of a shared sensor")
                out["pairs"].append(r)
    if not out["pairs"]:
        out["notes"].append("no two images share the same pixel dimensions, so nothing is comparable")
    out["pairs"].sort(key=lambda r: -r["pce"])
    out["notes"].append("Experimental. Works on original, unscaled camera files; messengers (WhatsApp, Telegram, Instagram) resize and recompress and destroy the fingerprint. "
                        "PCE >= 60 with a clearly positive NCC is strong; < 25 means nothing either way. Photos of the same static scene can also correlate (scene leakage), so prefer comparing different scenes.")
    return out


# ================================================================== lossless-ish metadata stripping
SENSITIVE = {"GPSLatitude", "GPSLongitude", "Make", "Model", "SerialNumber", "BodySerialNumber", "LensSerialNumber", "Artist", "Creator",
             "OwnerName", "Software", "HostComputer", "DateTimeOriginal", "CreateDate", "ModifyDate", "Copyright", "Author", "XPAuthor", "ImageUniqueID"}
TECH_GROUPS = {"File", "System", "ExifTool", "Composite", "JFIF", "PNG", "GIF", "BMP", "RIFF", "Photoshop", "ICC_Profile", "ICC-header", "APP14", "Adobe"}


def _count_tags(exe, path):
    _, out, _ = _run([exe, "-j", "-G1", "-a", "-u", "--", path])
    try:
        tags = json.loads(out)[0]
    except (ValueError, IndexError):
        return {}, 0
    tags.pop("SourceFile", None)
    meta = {k: v for k, v in tags.items() if k.split(":")[0] not in TECH_GROUPS}
    return meta, len(meta)


IMAGE_MAGIC = (b"\xff\xd8\xff", b"\x89PNG", b"GIF8", b"II*\x00", b"MM\x00*", b"RIFF", b"\x00\x00\x00")


def strip_one(exe, src, dst):
    with open(src, "rb") as fh:
        head = fh.read(16)
    if not head.startswith(IMAGE_MAGIC) and b"ftyp" not in head:
        raise ValueError("not an image file; refusing to touch it")
    shutil.copy(src, dst)
    before, nb = _count_tags(exe, dst)
    _run([exe, "-overwrite_original", "-all=", "-tagsfromfile", "@", "-icc_profile:all", "-Orientation", "--", dst], timeout=120)
    data = Path(dst).read_bytes()
    trimmed = 0
    if data[:3] == b"\xff\xd8\xff":
        end = jpeg_end(data)
        if end and end < len(data):
            trimmed = len(data) - end
            Path(dst).write_bytes(data[:end])
    elif data[:8] == b"\x89PNG\r\n\x1a\n":
        i = data.rfind(b"IEND")
        if i != -1 and i + 8 < len(data):
            trimmed = len(data) - (i + 8)
            Path(dst).write_bytes(data[:i + 8])
    after, na = _count_tags(exe, dst)
    left = sorted({k.split(":")[-1] for k in after} & SENSITIVE)
    return {"tags_before": nb, "tags_after": na, "removed": max(0, nb - na), "trailing_bytes_removed": trimmed,
            "sensitive_left": left, "clean": not left,
            "had_gps": any(k.split(":")[-1] == "GPSLatitude" for k in before)}


def strip_files(items):
    """items: [(name, path)] -> (zip_bytes, report list)."""
    exe = find_tool("exiftool")
    if not exe:
        raise RuntimeError("exiftool not installed")
    tmp = tempfile.mkdtemp(prefix="strip_")
    report = []
    buf = io.BytesIO()
    try:
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            for i, (name, src) in enumerate(items):
                stem, ext = os.path.splitext(os.path.basename(name))
                safe = re.sub(r"[^\w.\- ]", "_", stem)[:80] or "image"
                out_name = f"{safe}.stripped{ext.lower()}"
                dst = os.path.join(tmp, f"{i}{ext.lower()}")
                try:
                    r = strip_one(exe, src, dst)
                    z.write(dst, out_name)
                    r.update(name=name, output=out_name, size_before=os.path.getsize(src), size_after=os.path.getsize(dst))
                except Exception as e:  # noqa: BLE001
                    r = {"name": name, "error": str(e)[:200]}
                report.append(r)
            z.writestr("strip_report.json", json.dumps(report, indent=2))
        return buf.getvalue(), report
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


_STRIPPED = OrderedDict()


def stash_zip(data):
    tok = uuid.uuid4().hex
    _STRIPPED[tok] = (time.time(), data)
    while len(_STRIPPED) > 5:
        _STRIPPED.popitem(last=False)
    return tok


def take_zip(tok):
    item = _STRIPPED.get(tok)
    return item[1] if item and time.time() - item[0] < 900 else None


# ================================================================== save to case
def _mk_case(name):
    return db.x("INSERT INTO cases(name,created) VALUES(?,?)", (name.strip()[:120], time.time()))


def save_to_case(token, case_id=None, new_case=None):
    res = get_cached(token)
    if not res:
        raise KeyError("result expired: analyse the file again")
    if new_case:
        case_id = _mk_case(new_case)
    elif case_id and not db.q("SELECT 1 FROM cases WHERE id=?", (case_id,), one=True):
        raise KeyError("case not found")
    f = res["file"]
    sha8 = f["hashes"]["sha256"][:8]
    sid = db.create_scan(f["name"], "image" if res.get("kind") != "document" else "document", ["imgmeta"], 0)
    if case_id:
        db.x("UPDATE scans SET case_id=? WHERE id=?", (case_id, sid))
    s = res.get("summary", {})
    root_data = {"sha256": f["hashes"]["sha256"], "md5": f["hashes"]["md5"], "size": f["size"], "root": True,
                 "findings": [f"[{x['level']}] {x['title']}: {x['detail']}"[:300] for x in res.get("findings", [])][:30], **{k: v for k, v in s.items() if v not in (None, "")}}
    if s.get("taken") and s.get("taken_offset"):          # make the capture time zone-aware so timelines compare correctly
        root_data["taken"] = f"{s['taken']}{s['taken_offset']}"
    if res.get("image", {}).get("hashes"):
        root_data["perceptual_hashes"] = res["image"]["hashes"]
    if res.get("thumb"):
        root_data["thumb"] = res["thumb"]
    rtype = "image" if res.get("kind") != "document" else "document"
    root, _ = db.add_node(sid, rtype, f"{f['name']} [{sha8}]", f["name"], root_data, "imgmeta", 0)

    def child(etype, value, label=None, data=None, rel=""):
        if value in (None, ""):
            return
        nid, _ = db.add_node(sid, etype, str(value), label or str(value), data or {}, "imgmeta", 1)
        db.add_edge(sid, root, nid, rel)

    g = res.get("gps")
    if g:
        child("location", f"{g['lat']:.6f}, {g['lon']:.6f}", f"Photo location {g['lat']:.5f}, {g['lon']:.5f}",
              {"lat": g["lat"], "lon": g["lon"], "accuracy": "EXIF GPS", "altitude_m": g.get("alt_m"), "source": f["name"]}, "taken at")
    cam = " ".join(str(x) for x in (s.get("camera_make"), s.get("camera_model")) if x)
    if cam or s.get("serial"):
        val = cam + (f" #{s['serial']}" if s.get("serial") else "")
        child("device", val.strip(), None, {"make": s.get("camera_make"), "model": s.get("camera_model"), "serial": s.get("serial"), "lens": s.get("lens"), "lens_serial": s.get("lens_serial")}, "shot with")
    for key, rel in (("owner", "owner"), ("artist", "author"), ("author", "author"), ("last_modified_by", "last edited by"), ("manager", "manager")):
        child("name", s.get(key), None, {}, rel)
    child("company", s.get("company"), None, {}, "organisation")
    child("info", f"Software: {s['software'] if s.get('software') else s.get('application')}" if (s.get("software") or s.get("application")) else None, None, {}, "made with")
    if s.get("taken"):
        child("info", f"Taken {s['taken']}", None, {}, "captured")
    for x in res.get("findings", []):
        if x["level"] == "high":
            child("info", f"Finding: {x['title']}", None, {"detail": x["detail"]}, "finding")
    ind = res.get("forensics", {}).get("strings") or res.get("detail", {}).get("indicators") or []
    kinds = {"email": "email", "url": "url", "ip": "ip"}
    for it in ind[:25]:
        if it["kind"] in kinds:
            child(kinds[it["kind"]], it["value"], None, {"found_in": f["name"]}, "found in file")
        elif it["kind"] == "path":
            child("info", f"Path: {it['value']}", None, {}, "found in file")
    for line in (res.get("ocr") or {}).get("lines", [])[:8]:
        child("info", f"Text in image: {line}", None, {"ocr": True}, "visible text")
    for m in res.get("dupes", [])[:4]:
        child("info", f"{m['kind']} of {m['name']} (distance {m['distance']})", None, {}, "matches")
    if res.get("sun"):
        sun = res["sun"]
        child("info", f"Sun at capture: azimuth {sun['azimuth']}°, elevation {sun['elevation']}°", None, {"time_utc": sun.get("time_utc")}, "sun position")
    for x in res.get("detail", {}).get("media_leaks", []):
        t = x["tags"]
        if "GPSLatitude" in t:
            child("location", f"{t['GPSLatitude']:.6f}, {t['GPSLongitude']:.6f}", f"Embedded picture location", {"lat": t["GPSLatitude"], "lon": t["GPSLongitude"], "accuracy": "EXIF GPS in embedded picture"}, "embedded picture")
    db.finish_scan(sid, "finished")
    return {"scan_id": sid, "case_id": case_id}
