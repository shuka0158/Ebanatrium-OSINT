"""Document metadata extractor: PDF, Office (OOXML), OpenDocument, legacy OLE Office, RTF.

Runs fully locally; the upload lives in a temp dir that is deleted afterwards.
PDF extras: incremental-update history (earlier revisions are re-read, so text that was
"deleted" or redacted by a later save can be recovered), JavaScript/launch actions, embedded files, URIs.
Office extras: tracked-change and comment authors, external link targets, macros, hidden sheets,
usernames leaked in file paths, and EXIF/GPS of embedded pictures.
"""
import json
import os
import re
import shutil
import subprocess
import tempfile
import zipfile
from pathlib import Path

from defusedxml import ElementTree as ET

from .imgmeta import _find, _group, _hashes, _run
from .netutil import indicators
from .util import find_tool

MAX_UNZIPPED = 250 * 1024 * 1024
MAX_MEMBERS = 8000
MEDIA_EXT = (".jpg", ".jpeg", ".png", ".tif", ".tiff", ".gif", ".webp", ".heic", ".bmp", ".jfif")


def detect(data, path):
    if data[:5] == b"%PDF-":
        return "pdf"
    if data[:4] == b"PK\x03\x04":
        try:
            with zipfile.ZipFile(path) as z:
                names = z.namelist()
        except zipfile.BadZipFile:
            return None
        if "[Content_Types].xml" in names:
            return "ooxml"
        if "mimetype" in names:
            return "odf"
        return None
    if data[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
        return "ole"
    if data[:5] == b"{\\rtf":
        return "rtf"
    return None


def _et_all(path):
    exe = find_tool("exiftool")
    if not exe:
        return {}, "exiftool missing"
    rc, out, err = _run([exe, "-j", "-G1", "-a", "-u", "-ee3", "-struct", "-charset", "utf8", "-api", "RequestAll=3",
                         "-api", "LargeFileSupport=1", "--", path])
    try:
        tags = json.loads(out)[0]
    except (ValueError, IndexError):
        return {}, (err or out)[:300]
    tags.pop("SourceFile", None)
    return tags, None


def _strip_ns(tag):
    return tag.split("}", 1)[1] if "}" in tag else tag


def _xml_flat(raw):
    """Flatten a small XML part into {localname: text} (first occurrence wins)."""
    out = {}
    if not raw:
        return out
    try:
        for el in ET.fromstring(raw).iter():
            t = _strip_ns(el.tag)
            if el.text and el.text.strip() and t not in out:
                out[t] = el.text.strip()
    except ET.ParseError:
        pass
    return out


# ----------------------------------------------------------------- PDF
def _pdf(path, data, tmpdir):
    info = {}
    kw = {}
    for k in ("JavaScript", "JS", "OpenAction", "AA", "Launch", "EmbeddedFile", "SubmitForm", "RichMedia", "XFA", "Encrypt", "ObjStm", "AcroForm"):
        n = len(re.findall(rb"/" + k.encode() + rb"\b", data))
        if n:
            kw[k] = n
    info["keywords"] = kw
    info["uris"] = [m.decode("latin-1")[:300] for m in re.findall(rb"/URI\s*\(([^)]{1,300})\)", data)][:40]

    eofs = [m.end() for m in re.finditer(rb"%%EOF\s*", data)]
    info["revision_count"] = len(eofs)
    revisions = []
    texts = []
    pdftotext = shutil.which("pdftotext")
    et = find_tool("exiftool")
    picks = eofs if len(eofs) <= 8 else eofs[:4] + eofs[-4:]
    for idx, end in enumerate(picks):
        sl = os.path.join(tmpdir, f"rev{idx}.pdf")
        Path(sl).write_bytes(data[:end])
        rev = {"index": eofs.index(end) + 1, "bytes": end}
        if et:
            _, out, _ = _run([et, "-j", "-Title", "-Author", "-Creator", "-Producer", "-CreateDate", "-ModifyDate", "-Subject", "-Keywords", "--", sl])
            try:
                rev["meta"] = {k: v for k, v in json.loads(out)[0].items() if k != "SourceFile"}
            except (ValueError, IndexError):
                pass
        if pdftotext:
            _, txt, _ = _run([pdftotext, "-q", "-enc", "UTF-8", sl, "-"], timeout=40)
            texts.append(txt)
            rev["chars"] = len(txt)
        revisions.append(rev)
    info["revisions"] = revisions
    if len(texts) >= 2:
        norm = lambda t: {re.sub(r"\s+", " ", l).strip() for l in t.splitlines() if len(l.strip()) >= 4}
        final = norm(texts[-1])
        earlier = set().union(*[norm(t) for t in texts[:-1]])
        info["text_removed_later"] = sorted(earlier - final)[:80]
        info["text_added_later"] = sorted(final - norm(texts[0]))[:80]
    if pdftotext:
        _, full, _ = _run([pdftotext, "-q", "-enc", "UTF-8", path, "-"], timeout=60)
        info["text_chars"] = len(full)
        info["text_sample"] = re.sub(r"\n{3,}", "\n\n", full[:1500]).strip()
        info["indicators"] = indicators(full[:400000], 60)
    pdfimages = shutil.which("pdfimages")
    if pdfimages:
        _, out, _ = _run([pdfimages, "-list", path], timeout=40)
        info["embedded_images"] = max(0, len([l for l in out.splitlines() if l.strip()]) - 2)
    return info


# ----------------------------------------------------------------- OOXML / ODF
def _safe_zip(path):
    z = zipfile.ZipFile(path)
    infos = z.infolist()
    if len(infos) > MAX_MEMBERS or sum(i.file_size for i in infos) > MAX_UNZIPPED:
        raise ValueError("archive rejected: too many members or too large when unpacked (possible zip bomb)")
    return z


def _ooxml(path, tmpdir):
    z = _safe_zip(path)
    names = z.namelist()

    def read(n, limit=8_000_000):
        i = z.getinfo(n) if n in names else None
        return z.read(n) if i is not None and i.file_size <= limit else None

    info = {}
    core = _xml_flat(read("docProps/core.xml"))
    app = _xml_flat(read("docProps/app.xml"))
    info["core"], info["app"] = core, app
    titles = []
    raw_app = read("docProps/app.xml")
    if raw_app:
        try:
            titles = [e.text for e in ET.fromstring(raw_app).iter() if _strip_ns(e.tag) == "lpstr" and e.text]
        except ET.ParseError:
            pass
    info["titles_of_parts"] = titles[:60]
    custom = {}
    raw = read("docProps/custom.xml")
    if raw:
        try:
            for p in ET.fromstring(raw):
                val = next((c.text for c in p if c.text), None)
                custom[p.get("name")] = val
        except ET.ParseError:
            pass
    info["custom_props"] = custom

    # comment + tracked-change authors
    comment_authors, tracked = {}, {}
    for n in names:
        if re.search(r"(comments\d*|commentAuthors)\.xml$", n):
            raw = read(n)
            if not raw:
                continue
            try:
                for el in ET.fromstring(raw).iter():
                    t = _strip_ns(el.tag)
                    nm = None
                    if t == "author" and el.text and el.text.strip():          # xl/comments: <authors><author>
                        nm = el.text.strip()
                    elif t in ("comment", "cmAuthor"):                          # word / ppt
                        nm = next((v for k, v in el.attrib.items() if k.split("}")[-1] in ("author", "name")), None)
                    if nm:
                        comment_authors[nm] = comment_authors.get(nm, 0) + 1
            except ET.ParseError:
                pass
    doc = "word/document.xml"
    rsids = set()
    if doc in names and z.getinfo(doc).file_size <= 40_000_000:
        with z.open(doc) as fh:
            try:
                for _, el in ET.iterparse(fh):
                    t = _strip_ns(el.tag)
                    if t in ("ins", "del", "moveFrom", "moveTo", "rPrChange", "pPrChange"):
                        for k, v in el.attrib.items():
                            if k.endswith("}author"):
                                d = tracked.setdefault(v, {"count": 0, "first": None, "last": None})
                                d["count"] += 1
                                dt = next((vv for kk, vv in el.attrib.items() if kk.endswith("}date")), None)
                                if dt:
                                    d["first"] = min(filter(None, [d["first"], dt]))
                                    d["last"] = max(filter(None, [d["last"], dt]))
                    for k, v in el.attrib.items():
                        if "rsid" in k.lower():
                            rsids.add(v)
                    el.clear()
            except ET.ParseError:
                pass
    info["comment_authors"] = comment_authors
    info["tracked_changes"] = tracked
    info["rsid_count"] = len(rsids)

    # external relationships (links to local paths, UNC shares, internal hosts)
    external = []
    for n in names:
        if n.endswith(".rels"):
            raw = read(n)
            if not raw:
                continue
            try:
                for rel in ET.fromstring(raw):
                    if rel.get("TargetMode") == "External":
                        external.append({"part": n, "type": (rel.get("Type") or "").rsplit("/", 1)[-1], "target": (rel.get("Target") or "")[:400]})
            except ET.ParseError:
                pass
    info["external"] = external[:80]

    info["macros"] = any(n.lower().endswith("vbaproject.bin") for n in names)
    info["embeddings"] = [n for n in names if "/embeddings/" in n or "/activeX/" in n][:40]
    info["thumbnail"] = any(n.startswith("docProps/thumbnail") for n in names)
    hidden = []
    wb = read("xl/workbook.xml")
    if wb:
        try:
            for el in ET.fromstring(wb).iter():
                if _strip_ns(el.tag) == "sheet" and el.get("state") in ("hidden", "veryHidden"):
                    hidden.append({"sheet": el.get("name"), "state": el.get("state")})
        except ET.ParseError:
            pass
    info["hidden_sheets"] = hidden

    # EXIF / GPS inside embedded pictures
    media = [n for n in names if "/media/" in n.lower() and n.lower().endswith(MEDIA_EXT)][:30]
    info["media_count"] = len([n for n in names if "/media/" in n.lower()])
    mdir = os.path.join(tmpdir, "media")
    os.makedirs(mdir, exist_ok=True)
    written = []
    for i, n in enumerate(media):
        if z.getinfo(n).file_size <= 25_000_000:
            p = os.path.join(mdir, f"{i:02d}_{os.path.basename(n)}")
            Path(p).write_bytes(z.read(n))
            written.append((p, n))
    leaks = []
    et = find_tool("exiftool")
    if et and written:
        _, out, _ = _run([et, "-j", "-n", "-G0", "-Make", "-Model", "-SerialNumber", "-BodySerialNumber", "-Software", "-Artist", "-Creator",
                          "-OwnerName", "-DateTimeOriginal", "-GPSLatitude", "-GPSLongitude", "-GPSAltitude", "--"] + [p for p, _ in written])
        try:
            by = {p: n for p, n in written}
            for item in json.loads(out):
                src = item.pop("SourceFile", "")
                item = {k.split(":")[-1]: v for k, v in item.items()}
                if item:
                    leaks.append({"file": by.get(src, src), "tags": item})
        except ValueError:
            pass
    info["media_leaks"] = leaks
    return info


def _usernames_from_paths(strings):
    users = set()
    for s in strings:
        for pat in (r"[A-Za-z]:[\\/]+Users[\\/]+([^\\/\s\"']+)", r"/home/([^/\s\"']+)/", r"/Users/([^/\s\"']+)/", r"\\\\([^\\\s]+)\\"):
            for m in re.findall(pat, str(s)):
                if m.lower() not in ("public", "default", "all users", "shared"):
                    users.add(m)
    return sorted(users)


# ----------------------------------------------------------------- entry point
def analyze(storage_or_path, filename, data=None, path=None):
    """Either pass a werkzeug FileStorage as storage_or_path, or (None, filename, data, path) for an existing temp file."""
    tmpdir = tempfile.mkdtemp(prefix="docmeta_")
    try:
        if path is None:
            ext = re.sub(r"[^a-z0-9]", "", Path(filename or "").suffix.lower())[:8]
            path = os.path.join(tmpdir, "upload" + (("." + ext) if ext else ""))
            storage_or_path.save(path)
        data = Path(path).read_bytes()
        kind = detect(data, path)
        if kind is None:
            raise ValueError("not a recognised document (PDF, Office, OpenDocument, RTF)")
        tags, err = _et_all(path)
        res = {"kind": "document", "doctype": kind, "file": {"name": os.path.basename(filename or "upload"), "size": len(data), "hashes": _hashes(data)},
               "groups": _group(tags), "tag_count": len(tags), "notes": [err] if err else []}
        extra = {}
        if kind == "pdf":
            extra = _pdf(path, data, tmpdir)
        elif kind == "ooxml":
            extra = _ooxml(path, tmpdir)
        res["detail"] = extra

        g = lambda *n: _find(tags, *n)
        core, app = extra.get("core", {}), extra.get("app", {})
        summary = {
            "title": g("Title") or core.get("title"), "subject": g("Subject") or core.get("subject"),
            "author": g("Author", "Creator") or core.get("creator"), "last_modified_by": g("LastModifiedBy") or core.get("lastModifiedBy"),
            "company": g("Company") or app.get("Company"), "manager": g("Manager") or app.get("Manager"),
            "application": g("Software", "Application", "Producer", "Generator") or app.get("Application"),
            "creator_tool": g("Creator", "CreatorTool") if kind == "pdf" else None, "producer": g("Producer"),
            "app_version": g("AppVersion") or app.get("AppVersion"), "template": g("Template") or app.get("Template"),
            "created": g("CreateDate") or core.get("created"), "modified": g("ModifyDate") or core.get("modified"),
            "revision": g("RevisionNumber") or core.get("revision"), "total_edit_time": g("TotalEditTime") or app.get("TotalTime"),
            "pages": g("PageCount", "Pages") or app.get("Pages"), "words": g("Words") or app.get("Words"),
            "keywords": g("Keywords") or core.get("keywords"), "pdf_version": g("PDFVersion"), "linearized": g("Linearized"),
            "encrypted": g("Encryption"), "mime": g("MIMEType"),
        }
        res["summary"] = {k: v for k, v in summary.items() if v not in (None, "", [])}

        # findings
        f = []
        add = lambda level, title, detail="": f.append({"level": level, "title": title, "detail": detail})
        kw = extra.get("keywords", {})
        if kw.get("JavaScript") or kw.get("JS"):
            add("high", "PDF contains JavaScript", "active content: open only in a sandbox")
        if kw.get("Launch"):
            add("high", "PDF has a /Launch action", "can start programs or open files when triggered")
        if kw.get("OpenAction") or kw.get("AA"):
            add("med", "PDF runs an action on open", "/OpenAction or /AA present")
        if kw.get("EmbeddedFile"):
            add("med", "Embedded files inside the PDF", f"{kw['EmbeddedFile']} attachment reference(s)")
        if kw.get("ObjStm") and not (kw.get("JavaScript") or kw.get("JS")):
            add("info", "Compressed object streams present", "keyword counts can under-report: scripts may hide inside compressed objects")
        if extra.get("revision_count", 0) > 1:
            add("high" if extra.get("text_removed_later") else "med", f"{extra['revision_count']} saved revisions in one file",
                "earlier versions are still inside the file" + (f"; {len(extra['text_removed_later'])} line(s) of text from earlier revisions are NOT in the final version (possible failed redaction or deleted content)" if extra.get("text_removed_later") else ""))
        if extra.get("macros"):
            add("high", "VBA macros present", "vbaProject.bin found")
        if extra.get("tracked_changes"):
            add("med", "Tracked changes by named authors", ", ".join(f"{a} ({d['count']})" for a, d in extra["tracked_changes"].items())[:300])
        if extra.get("comment_authors"):
            add("med", "Comment authors", ", ".join(extra["comment_authors"])[:300])
        if extra.get("hidden_sheets"):
            add("med", "Hidden worksheets", ", ".join(f"{h['sheet']} ({h['state']})" for h in extra["hidden_sheets"]))
        s = res["summary"]
        names = [s.get("author"), s.get("last_modified_by"), s.get("manager")]
        if any(names):
            add("med", "Person names in metadata", " / ".join(str(n) for n in names if n))
        if s.get("company"):
            add("med", "Organisation recorded", str(s["company"]))
        if s.get("application"):
            add("low", "Created with", " ".join(str(x) for x in (s.get("application"), s.get("app_version")) if x))
        ext_targets = [e["target"] for e in extra.get("external", [])]
        strings = list(ext_targets) + [v for v in tags.values() if isinstance(v, str)] + [i["value"] for i in extra.get("indicators", [])]
        users = _usernames_from_paths(strings)
        if users:
            add("high", "Usernames / hosts leaked in file paths", ", ".join(users[:8]))
        locals_ = [t for t in ext_targets if re.match(r"(file:|\\\\|[A-Za-z]:\\)", t)]
        if locals_:
            add("high", "Links to local or network-share paths", "; ".join(locals_[:4])[:300])
        for lk in extra.get("media_leaks", []):
            t = lk["tags"]
            if "GPSLatitude" in t:
                add("high", "GPS coordinates in an embedded picture", f"{lk['file']}: {t.get('GPSLatitude')}, {t.get('GPSLongitude')}")
            elif any(k in t for k in ("SerialNumber", "BodySerialNumber", "Make", "Model")):
                add("med", "Camera data in an embedded picture", f"{lk['file']}: {t.get('Make', '')} {t.get('Model', '')} {t.get('SerialNumber', '')}".strip())
        if s.get("created") and s.get("modified") and str(s["created"]) != str(s["modified"]):
            add("low", "Modified after creation", f"created {s['created']} / modified {s['modified']}")
        if extra.get("thumbnail"):
            add("low", "Embedded thumbnail", "docProps/thumbnail may show an earlier first page")
        if not res["summary"] and not extra.get("core"):
            add("info", "Almost no metadata", "stripped or generated by a tool that writes none")
        res["findings"] = f
        return res
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
