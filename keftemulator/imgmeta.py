"""Image metadata extractor: ExifTool (the engine behind exif.tools) + Pillow + forensic checks.

Everything runs locally. Uploaded files live in a throw-away temp dir and are deleted
after analysis; nothing is sent to third-party services.
"""
import base64
import hashlib
import io
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from PIL import Image, ImageChops, ImageFile

from .util import find_tool

Image.MAX_IMAGE_PIXELS = 200_000_000
ImageFile.LOAD_TRUNCATED_IMAGES = True

EXIF_TIMEOUT = 90
MAX_INLINE = 3 * 1024 * 1024      # biggest embedded preview we will return inline
ELA_MAX_PIXELS = 50_000_000

EDITORS = ("photoshop", "lightroom", "gimp", "snapseed", "picsart", "canva", "pixelmator", "affinity",
           "capture one", "luminar", "facetune", "paint.net", "illustrator", "darktable", "rawtherapee",
           "stable diffusion", "midjourney", "dall", "firefly", "comfyui", "automatic1111", "novelai")

# magic bytes that should not normally sit in the middle of an image file
SIGNATURES = {
    b"PK\x03\x04": "ZIP / Office / APK archive", b"Rar!\x1a\x07": "RAR archive", b"7z\xbc\xaf\x27\x1c": "7-Zip archive",
    b"%PDF-": "PDF document", b"\x89PNG\r\n\x1a\n": "PNG image", b"GIF89a": "GIF image", b"GIF87a": "GIF image",
    b"\xff\xd8\xff": "JPEG image / embedded thumbnail", b"\x1f\x8b\x08": "gzip stream", b"BZh": "bzip2 stream",
    b"SQLite format 3\x00": "SQLite database", b"\x7fELF": "ELF executable", b"MZ\x90\x00": "Windows executable",
    b"<?php": "PHP code", b"<script": "HTML script tag", b"#!/bin/": "shell script",
}


# ----------------------------------------------------------------- helpers
def _run(args, timeout=EXIF_TIMEOUT, binary=False):
    try:
        p = subprocess.run(args, capture_output=True, timeout=timeout)
    except (subprocess.TimeoutExpired, OSError) as e:
        return 1, b"" if binary else "", str(e)
    out = p.stdout if binary else p.stdout.decode("utf-8", "replace")
    return p.returncode, out, p.stderr.decode("utf-8", "replace")


def _hashes(data):
    return {n: hashlib.new(n, data).hexdigest() for n in ("md5", "sha1", "sha256", "sha512")}


def _entropy(data):
    if not data:
        return 0.0
    n = len(data)
    freq = [0] * 256
    for b in data:
        freq[b] += 1
    return round(-sum(c / n * math.log2(c / n) for c in freq if c), 4)


def _phashes(img):
    """aHash / dHash / pHash (64-bit, hex). Visually similar images give close hashes."""
    try:
        g = img.convert("L")
        out = {}
        px = list(g.resize((8, 8), Image.LANCZOS).getdata())
        avg = sum(px) / 64
        out["ahash"] = f"{int(''.join('1' if p > avg else '0' for p in px), 2):016x}"
        px = list(g.resize((9, 8), Image.LANCZOS).getdata())
        bits = "".join("1" if px[r * 9 + c] > px[r * 9 + c + 1] else "0" for r in range(8) for c in range(8))
        out["dhash"] = f"{int(bits, 2):016x}"
        n = 32
        px = list(g.resize((n, n), Image.LANCZOS).getdata())
        cos = [[math.cos((2 * x + 1) * u * math.pi / (2 * n)) for x in range(n)] for u in range(8)]
        rows = [[sum(px[y * n + x] * cos[u][x] for x in range(n)) for u in range(8)] for y in range(n)]
        dct = [[sum(rows[y][u] * cos[v][y] for y in range(n)) for u in range(8)] for v in range(8)]
        flat = [dct[v][u] for v in range(8) for u in range(8)]
        med = sorted(flat[1:])[len(flat[1:]) // 2]
        out["phash"] = f"{int(''.join('1' if f > med else '0' for f in flat), 2):016x}"
        return out
    except Exception:
        return {}


def _data_uri(raw, mime):
    return f"data:{mime};base64,{base64.b64encode(raw).decode()}"


def _sniff_mime(raw):
    if raw[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if raw[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if raw[:4] in (b"II*\x00", b"MM\x00*"):
        return "image/tiff"
    return None


# ----------------------------------------------------------------- exiftool
def _exiftool(path):
    exe = find_tool("exiftool")
    if not exe:
        return None, {}, {}, ["exiftool not found: install it for full tag coverage (Pillow fallback used)"], []
    base = [exe, "-api", "LargeFileSupport=1", "-api", "RequestAll=3", "-charset", "utf8"]
    notes = []

    rc, out, err = _run(base + ["-j", "-G1", "-a", "-u", "-ee3", "-struct", "--", path])
    try:
        tags = json.loads(out)[0] if out.strip() else {}
    except (ValueError, IndexError):
        tags = {}
        notes.append("exiftool returned unparsable output: " + (err or out)[:300])
    if err.strip():
        notes.append(err.strip()[:500])
    tags.pop("SourceFile", None)

    # numeric pass for clean GPS values (signed decimal degrees, metres)
    rc, out, _ = _run(base + ["-j", "-n", "-GPSLatitude", "-GPSLongitude", "-GPSAltitude", "-GPSImgDirection",
                              "-GPSSpeed", "-GPSDateTime", "-GPSHPositioningError", "-GPSDestLatitude",
                              "-GPSDestLongitude", "--", path])
    try:
        num = json.loads(out)[0] if out.strip() else {}
    except (ValueError, IndexError):
        num = {}

    # embedded previews / thumbnails (binary)
    previews = []
    for tag in ("ThumbnailImage", "PreviewImage", "JpgFromRaw", "OtherImage", "ThumbnailTIFF", "PreviewTIFF"):
        rc, raw, _ = _run(base + ["-b", f"-{tag}", "--", path], binary=True)
        if raw and len(raw) < MAX_INLINE:
            mime = _sniff_mime(raw)
            if mime in ("image/jpeg", "image/png"):
                item = {"tag": tag, "bytes": len(raw), "uri": _data_uri(raw, mime)}
                try:
                    with Image.open(io.BytesIO(raw)) as t:
                        item["width"], item["height"] = t.size
                except Exception:
                    pass
                previews.append(item)
    return exe, tags, num, notes, previews


def _group(tags):
    groups = {}
    for k, v in tags.items():
        g, _, name = k.partition(":") if ":" in k else ("Other", "", k)
        groups.setdefault(g, {})[name] = v
    return dict(sorted(groups.items(), key=lambda kv: (kv[0] not in ("File", "IFD0", "ExifIFD", "GPS", "XMP-x"), kv[0])))


def _find(tags, *names):
    """First value whose tag name (ignoring group) matches one of names, case-insensitive."""
    want = [n.lower() for n in names]
    for n in want:
        for k, v in tags.items():
            if k.rsplit(":", 1)[-1].lower() == n and v not in ("", None):
                return v
    return None


# ----------------------------------------------------------------- pillow
def _pillow(path):
    info = {}
    try:
        with Image.open(path) as im:
            info.update(format=im.format, format_description=getattr(im, "format_description", None),
                        mode=im.mode, width=im.width, height=im.height,
                        megapixels=round(im.width * im.height / 1e6, 2),
                        frames=getattr(im, "n_frames", 1), animated=getattr(im, "is_animated", False))
            meta = {}
            for k, v in im.info.items():
                if k in ("icc_profile", "exif", "xmp", "photoshop", "comment") or isinstance(v, (bytes, bytearray)):
                    meta[str(k)] = f"<{len(v)} bytes>" if hasattr(v, "__len__") else str(v)
                else:
                    meta[str(k)] = v if isinstance(v, (str, int, float, bool)) else str(v)[:300]
            info["info"] = meta
            if getattr(im, "quantization", None):
                info["jpeg_quant_tables"] = {str(k): list(v) for k, v in im.quantization.items()}
                info["jpeg_progressive"] = bool(im.info.get("progressive") or im.info.get("progression"))
            if im.format == "JPEG":
                try:
                    from PIL import JpegImagePlugin
                    info["jpeg_subsampling"] = JpegImagePlugin.get_sampling(im)
                except Exception:
                    pass
            img = im.copy() if (im.width * im.height) < 40_000_000 else im.resize((1024, 1024))
            info["hashes"] = _phashes(img)
            return info, im.format
    except Exception as e:
        info["error"] = f"Pillow could not open this file: {e}"
        return info, None


def _ela(path, fmt):
    """Error Level Analysis: recompress at q=90 and amplify the difference. JPEG only, heuristic."""
    if fmt != "JPEG":
        return None
    try:
        with Image.open(path) as im:
            if im.width * im.height > ELA_MAX_PIXELS:
                return None
            im = im.convert("RGB")
            buf = io.BytesIO()
            im.save(buf, "JPEG", quality=90)
            buf.seek(0)
            diff = ImageChops.difference(im, Image.open(buf))
            ext = max(hi for _, hi in diff.getextrema()) or 1
            diff = diff.point(lambda p: min(255, int(p * 255.0 / ext)))
            diff.thumbnail((1200, 1200))
            out = io.BytesIO()
            diff.save(out, "PNG", optimize=True)
            return _data_uri(out.getvalue(), "image/png")
    except Exception:
        return None


# ----------------------------------------------------------------- forensics
def _forensics(data, fmt):
    out = {"entropy": _entropy(data), "trailing_data": None, "embedded": []}
    end = None
    if fmt == "JPEG":
        from .imgextra import jpeg_end
        end = jpeg_end(data)
        if end is None:
            i = data.rfind(b"\xff\xd9")
            end = i + 2 if i != -1 else None
    elif fmt == "PNG":
        i = data.rfind(b"IEND")
        end = i + 8 if i != -1 else None
    elif fmt == "GIF":
        i = data.rfind(b";")
        end = i + 1 if i != -1 else None
    if end is not None and end < len(data):
        tail = data[end:]
        out["trailing_data"] = {"offset": end, "bytes": len(tail), "entropy": _entropy(tail),
                                "head_hex": tail[:32].hex(), "head_ascii": re.sub(rb"[^\x20-\x7e]", b".", tail[:64]).decode()}
    for sig, label in SIGNATURES.items():
        start = 16
        while len(out["embedded"]) < 25:
            i = data.find(sig, start)
            if i == -1:
                break
            out["embedded"].append({"offset": i, "type": label})
            start = i + len(sig)
    out["embedded"].sort(key=lambda e: e["offset"])

    strings = []
    seen = set()
    for m in re.finditer(rb"[\x20-\x7e]{6,}", data):
        s = m.group().decode()
        for pat, kind in ((r"https?://[^\s\"'<>]+", "url"), (r"[\w.+-]+@[\w-]+\.[\w.-]+", "email"),
                          (r"\b(?:\d{1,3}\.){3}\d{1,3}\b", "ip"), (r"(?:[A-Za-z]:\\|/(?:home|Users|var|tmp|mnt)/)[^\s\"'<>]{3,}", "path"),
                          (r"\b[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}\b", "uuid")):
            for hit in re.findall(pat, s):
                if (kind, hit) not in seen and len(seen) < 150:
                    seen.add((kind, hit))
                    strings.append({"kind": kind, "value": hit[:300]})
    out["strings"] = strings
    return out


# ----------------------------------------------------------------- summary / findings
def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _summary(tags, num):
    pick = lambda *n: _find(tags, *n)
    s = {
        "camera_make": pick("Make"), "camera_model": pick("Model", "CameraModelName"),
        "lens": pick("LensModel", "LensID", "Lens"), "software": pick("Software", "CreatorTool"),
        "taken": pick("DateTimeOriginal", "CreateDate", "DateCreated"), "taken_offset": pick("OffsetTimeOriginal", "OffsetTime", "OffsetTimeDigitized"), "modified": pick("ModifyDate", "MetadataDate"),
        "owner": pick("OwnerName", "CameraOwnerName"), "artist": pick("Artist", "Creator", "Author", "By-line"),
        "copyright": pick("Copyright", "Rights", "CopyrightNotice"), "title": pick("Title", "ObjectName", "ImageDescription", "Description", "Caption-Abstract"),
        "keywords": pick("Keywords", "Subject"), "serial": pick("SerialNumber", "BodySerialNumber", "InternalSerialNumber", "CameraSerialNumber"),
        "lens_serial": pick("LensSerialNumber"), "image_unique_id": pick("ImageUniqueID", "DocumentID", "OriginalDocumentID", "InstanceID"),
        "host_computer": pick("HostComputer"), "icc_profile": pick("ProfileDescription"), "orientation": pick("Orientation"),
        "exposure": " ".join(str(x) for x in (pick("ExposureTime"), ("f/" + str(pick("FNumber"))) if pick("FNumber") else None,
                                              ("ISO " + str(pick("ISO"))) if pick("ISO") else None, (str(pick("FocalLength")) if pick("FocalLength") else None)) if x) or None,
        "mime": pick("MIMEType"), "file_type": pick("FileType"), "dimensions": pick("ImageSize"),
    }
    return {k: v for k, v in s.items() if v not in (None, "")}


def _gps(num):
    lat, lon = _num(num.get("GPSLatitude")), _num(num.get("GPSLongitude"))
    if lat is None or lon is None or not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None
    g = {"lat": lat, "lon": lon, "alt_m": _num(num.get("GPSAltitude")), "direction": _num(num.get("GPSImgDirection")),
         "speed": _num(num.get("GPSSpeed")), "timestamp": num.get("GPSDateTime"), "accuracy_m": _num(num.get("GPSHPositioningError"))}
    dlat, dlon = _num(num.get("GPSDestLatitude")), _num(num.get("GPSDestLongitude"))
    if dlat is not None and dlon is not None:
        g["dest"] = {"lat": dlat, "lon": dlon}
    g["links"] = {"osm": f"https://www.openstreetmap.org/?mlat={lat}&mlon={lon}#map=17/{lat}/{lon}",
                  "google": f"https://www.google.com/maps?q={lat},{lon}"}
    return {k: v for k, v in g.items() if v is not None}


def _findings(summary, tags, gps, pil, forensics, previews, fmt):
    f = []
    add = lambda level, title, detail="": f.append({"level": level, "title": title, "detail": detail})
    if pil.get("error"):
        add("med", "Not a decodable image", "Pillow could not parse this file; it may be corrupt, a RAW/exotic format, or not an image at all")
    if gps:
        add("high", "GPS coordinates embedded", f"{gps['lat']:.6f}, {gps['lon']:.6f}: exact location where the photo was taken")
    if summary.get("serial"):
        add("high", "Device serial number present", f"{summary['serial']}: links this photo to one physical camera/phone")
    if summary.get("lens_serial"):
        add("med", "Lens serial number present", str(summary["lens_serial"]))
    if summary.get("owner") or summary.get("artist"):
        add("med", "Personal name in metadata", " / ".join(str(x) for x in (summary.get("owner"), summary.get("artist")) if x))
    if summary.get("host_computer"):
        add("med", "Host computer recorded", str(summary["host_computer"]))
    sw = str(summary.get("software") or "")
    if sw and any(e in sw.lower() for e in EDITORS):
        add("med", "Edited / generated with image software", sw)
    hist = _find(tags, "History", "HistorySoftwareAgent", "Action")
    if hist:
        add("med", "XMP edit history present", json.dumps(hist, ensure_ascii=False)[:400])
    if any("c2pa" in k.lower() or "jumbf" in k.lower() for k in tags):
        add("med", "C2PA / Content Credentials manifest", "provenance data (capture device, edits, AI generation) is embedded")
    ai = [k for k, v in tags.items() if re.search(r"parameters|prompt|workflow|sd-metadata|dream", k, re.I)
          and isinstance(v, str) and len(v) > 20]
    if ai:
        add("med", "Possible AI-generation parameters", ", ".join(k.split(":")[-1] for k in ai[:5]))
    t, m = summary.get("taken"), summary.get("modified")
    if t and m and str(t) != str(m):
        add("low", "Modified date differs from capture date", f"taken {t} / modified {m}")
    w, h = pil.get("width"), pil.get("height")
    if w and h:
        for p in previews:
            if p.get("width") and p.get("height"):
                a1, a2 = w / h, p["width"] / p["height"]
                if abs(a1 - a2) / max(a1, a2) > 0.02 and abs(a1 - 1 / a2) / max(a1, 1 / a2) > 0.02:
                    add("high", f"{p['tag']} aspect ratio differs from main image",
                        f"{p['width']}x{p['height']} vs {w}x{h}: image was probably cropped/resized after capture. "
                        "The embedded preview may still show the ORIGINAL framing.")
    if forensics.get("trailing_data"):
        td = forensics["trailing_data"]
        add("high" if td["bytes"] > 64 else "low", "Data appended after end of image",
            f"{td['bytes']} bytes at offset {td['offset']}: hidden payload, steganography, or a multi-picture/trailer format")
    risky = [e for e in forensics.get("embedded", []) if "thumbnail" not in e["type"] and "PNG" not in e["type"]]
    if risky:
        add("high", "Foreign file signatures inside the image", ", ".join(f"{e['type']} @ {e['offset']}" for e in risky[:5]))
    if forensics.get("entropy", 0) > 7.97 and fmt not in ("JPEG", "PNG", "WEBP", "HEIF", "AVIF"):
        add("low", "Very high file entropy", f"{forensics['entropy']} bits/byte")
    if not pil.get("error") and (not tags or not any(k.split(":")[0] in ("IFD0", "ExifIFD", "XMP-x", "GPS", "IPTC", "XMP-exif", "XMP-tiff") for k in tags)):
        add("info", "No EXIF/XMP/IPTC found", "metadata was stripped (typical of messengers/social media) or the image was generated or screenshotted")
    return f


# ----------------------------------------------------------------- entry point
def analyze(storage, filename, ocr=False, remember=True):
    """storage: werkzeug FileStorage. Returns a JSON-serialisable dict."""
    tmpdir = tempfile.mkdtemp(prefix="imgmeta_")
    try:
        ext = re.sub(r"[^a-z0-9]", "", Path(filename or "").suffix.lower())[:8]
        path = os.path.join(tmpdir, "upload" + (("." + ext) if ext else ""))
        storage.save(path)
        data = Path(path).read_bytes()
        if not data:
            raise ValueError("empty file")

        from . import docmeta, imgextra
        if docmeta.detect(data, path):                       # PDF / Office / OpenDocument / RTF
            doc = docmeta.analyze(None, filename, path=path)
            doc["token"] = imgextra.cache_result(doc)
            return doc

        pil, fmt = _pillow(path)
        res = _exiftool(path)
        exe, tags, num, notes, previews = res
        if not exe and not tags:                       # Pillow-only fallback
            try:
                with Image.open(path) as im:
                    for k, v in im.getexif().items():
                        tags[f"IFD0:{k}"] = str(v)
            except Exception:
                pass

        _, ftype, _ = _run(["file", "-b", path])
        forensics = _forensics(data, fmt)
        summary = _summary(tags, num)
        gps = _gps(num)
        result = {
            "kind": "image",
            "file": {"name": os.path.basename(filename or "upload"), "size": len(data), "hashes": _hashes(data),
                     "type": ftype.strip(), "mime": summary.get("mime"), "engine": f"exiftool {_run([exe, '-ver'])[1].strip()}" if exe else "Pillow only"},
            "summary": summary,
            "gps": gps,
            "findings": _findings(summary, tags, gps, pil, forensics, previews, fmt),
            "image": pil,
            "groups": _group(tags),
            "tag_count": len(tags),
            "previews": previews,
            "forensics": forensics,
            "ela": _ela(path, fmt),
            "notes": notes,
        }
        result["sun"] = imgextra.sun_info(summary, num, gps)
        if result["sun"] and result["sun"].get("note"):
            result["findings"].append({"level": "med", "title": "Sun below horizon at stated time/place", "detail": result["sun"]["note"]})
        result["ocr"] = imgextra.ocr(path) if ocr else None
        result["thumb"] = imgextra.thumb_uri(path, 220)
        result["dupes"] = imgextra.match_and_remember(result, path, remember)
        if result["dupes"]:
            top = result["dupes"][0]
            result["findings"].append({"level": "low", "title": f"Seen before: {top['kind']}", "detail": f"matches '{top['name']}' (distance {top['distance']})"})
        result["token"] = imgextra.cache_result(result)
        return result
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
