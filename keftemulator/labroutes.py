"""HTTP routes for the image-tool extras, the Lab tools, global search. Everything sits behind the app-wide login guard."""
import functools
import io
import json
import os
import re
import shutil
import tempfile
import traceback
from contextlib import contextmanager

from flask import Blueprint, jsonify, request, send_file

from . import ai, db, docmeta, imgextra, imgmeta, infra, linkscan, netutil, pivot, timeline

bp = Blueprint("lab", __name__)
BIG_UPLOAD = 150 * 1024 * 1024


def api(fn):
    @functools.wraps(fn)
    def wrapper(*a, **k):
        try:
            return fn(*a, **k)
        except ai.AIError as e:
            return jsonify(error=str(e)), e.status
        except netutil.Blocked as e:
            return jsonify(error=str(e)), 400
        except (ValueError, KeyError) as e:
            return jsonify(error=str(e).strip("'\"")), 400
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            return jsonify(error=f"{type(e).__name__}: {e}"), 500
    return wrapper


def _json():
    return request.get_json(force=True, silent=True) or {}


@contextmanager
def _uploads(field="files", limit=25):
    request.max_content_length = BIG_UPLOAD
    files = [f for f in request.files.getlist(field) if f and f.filename][:limit]
    if not files:
        raise ValueError("no files uploaded")
    tmp = tempfile.mkdtemp(prefix="labup_")
    try:
        items = []
        for i, f in enumerate(files):
            ext = re.sub(r"[^a-z0-9]", "", os.path.splitext(f.filename)[1].lower())[:8]
            p = os.path.join(tmp, f"{i}" + (("." + ext) if ext else ""))
            f.save(p)
            items.append((os.path.basename(f.filename), p))
        yield items
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ------------------------------------------------------------------ image tool
@bp.post("/api/imgmeta")
@api
def imgmeta_analyze():
    f = request.files.get("file")
    if not f or not f.filename:
        raise ValueError("no file uploaded")
    return jsonify(imgmeta.analyze(f, f.filename, ocr=request.form.get("ocr") == "1", remember=request.form.get("remember", "1") == "1"))


@bp.post("/api/imgmeta/save")
@api
def imgmeta_save():
    b = _json()
    cid = int(b["case_id"]) if b.get("case_id") else None
    return jsonify(imgextra.save_to_case(b.get("token", ""), cid, (b.get("new_case") or "").strip() or None))


@bp.post("/api/imgmeta/prnu")
@api
def imgmeta_prnu():
    with _uploads() as items:
        return jsonify(imgextra.prnu_compare(items))


@bp.post("/api/imgmeta/strip")
@api
def imgmeta_strip():
    with _uploads() as items:
        data, report = imgextra.strip_files(items)
    return jsonify(report=report, download=imgextra.stash_zip(data))


@bp.get("/api/imgmeta/strip/<token>")
def imgmeta_strip_download(token):
    data = imgextra.take_zip(token)
    if data is None:
        return jsonify(error="download expired, strip again"), 404
    return send_file(io.BytesIO(data), mimetype="application/zip", as_attachment=True, download_name="stripped_images.zip")


@bp.get("/api/imgmeta/history")
@api
def imgmeta_history():
    return jsonify(imgextra.history())


@bp.delete("/api/imgmeta/history")
@api
def imgmeta_history_clear():
    imgextra.clear_history()
    return jsonify(ok=True)


# ------------------------------------------------------------------ lab tools
@bp.post("/api/lab/doc")
@api
def lab_doc():
    f = request.files.get("file")
    if not f or not f.filename:
        raise ValueError("no file uploaded")
    res = docmeta.analyze(f, f.filename)
    res["token"] = imgextra.cache_result(res)
    return jsonify(res)


@bp.post("/api/lab/link")
@api
def lab_link():
    return jsonify(linkscan.analyze(_json().get("url", "")))


@bp.post("/api/lab/domain")
@api
def lab_domain():
    return jsonify(infra.analyze(_json().get("target", "")))


@bp.post("/api/lab/username")
@api
def lab_username():
    return jsonify(pivot.username(_json().get("username", "")))


@bp.post("/api/lab/screenshot")
@api
def lab_screenshot():
    b = _json()
    return jsonify(image=pivot.screenshot(b.get("site", ""), b.get("username", "")))


@bp.post("/api/lab/email")
@api
def lab_email():
    return jsonify(pivot.email(_json().get("email", "")))


@bp.post("/api/lab/sun")
@api
def lab_sun():
    b = _json()
    dt = imgextra.parse_utc(b.get("time", ""), float(b.get("offset") or 0))
    return jsonify(time_utc=dt.isoformat(), **imgextra.sun_at(float(b["lat"]), float(b["lon"]), dt))


@bp.post("/api/lab/sun/circle")
@api
def lab_sun_circle():
    b = _json()
    num = lambda k: float(b[k]) if b.get(k) not in (None, "") else None
    return jsonify(imgextra.sun_circle(b.get("time", ""), float(b.get("offset") or 0), num("elevation"), num("height"), num("shadow"), num("bearing")))


# ------------------------------------------------------------------ timeline
@bp.get("/api/lab/timeline")
@api
def lab_timeline():
    cid = int(request.args.get("case_id", 0))
    if not db.q("SELECT 1 FROM cases WHERE id=?", (cid,), one=True):
        raise KeyError("case not found")
    return jsonify(timeline.collect(cid))


@bp.post("/api/lab/timeline")
@api
def lab_timeline_add():
    b = _json()
    return jsonify(id=timeline.add_event(int(b["case_id"]), b.get("when"), b.get("title"), b.get("detail", "")))


@bp.delete("/api/lab/timeline/<int:eid>")
@api
def lab_timeline_del(eid):
    timeline.delete_event(eid)
    return jsonify(ok=True)


# ------------------------------------------------------------------ global search
def _like(q):
    return "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


@bp.get("/api/search")
@api
def search():
    q = (request.args.get("q") or "").strip()
    if len(q) < 2:
        raise ValueError("type at least 2 characters")
    like, ql = _like(q), q.lower()
    out = {"q": q, "nodes": [], "scans": [], "cases": [], "events": [], "images": []}
    rows = db.q("""SELECT n.id,n.scan_id,n.type,n.value,n.label,n.data,s.target,s.case_id,c.name AS case_name
                   FROM nodes n JOIN scans s ON s.id=n.scan_id LEFT JOIN cases c ON c.id=s.case_id
                   WHERE n.value LIKE ? ESCAPE '\\' OR n.label LIKE ? ESCAPE '\\' OR n.data LIKE ? ESCAPE '\\' LIMIT 1500""", (like, like, like))
    for r in rows:
        try:
            data = json.loads(r["data"] or "{}")
        except ValueError:
            data = {}
        data.pop("thumb", None)
        snippet = None
        if ql in str(r["value"]).lower() or ql in str(r["label"] or "").lower():
            snippet = ""
        else:
            for k, v in data.items():
                if ql in json.dumps(v, ensure_ascii=False, default=str).lower():
                    snippet = f"{k}: {json.dumps(v, ensure_ascii=False, default=str)[:140]}"
                    break
            if snippet is None:
                continue
        out["nodes"].append({"id": r["id"], "scan_id": r["scan_id"], "type": r["type"], "value": r["value"], "label": r["label"], "snippet": snippet,
                             "scan_target": r["target"], "case_id": r["case_id"], "case_name": r["case_name"]})
        if len(out["nodes"]) >= 300:
            break
    out["scans"] = [dict(r) for r in db.q("SELECT id,target,ttype,status,created,case_id FROM scans WHERE target LIKE ? ESCAPE '\\' OR notes LIKE ? ESCAPE '\\' ORDER BY id DESC LIMIT 100", (like, like))]
    out["cases"] = [dict(r) for r in db.q("SELECT id,name,created FROM cases WHERE name LIKE ? ESCAPE '\\' OR notes LIKE ? ESCAPE '\\' LIMIT 50", (like, like))]
    try:
        out["events"] = [dict(r) for r in db.q("SELECT id,case_id,ts,title,detail FROM timeline_events WHERE title LIKE ? ESCAPE '\\' OR detail LIKE ? ESCAPE '\\' LIMIT 100", (like, like))]
    except Exception:
        out["events"] = []
    try:
        out["images"] = [dict(r) for r in db.q("SELECT id,name,taken,camera,serial,lat,lon,thumb,seen FROM imgmeta_seen WHERE name LIKE ? ESCAPE '\\' OR camera LIKE ? ESCAPE '\\' OR serial LIKE ? ESCAPE '\\' OR sha256 LIKE ? ESCAPE '\\' LIMIT 50", (like, like, like, like))]
    except Exception:
        out["images"] = []
    return jsonify(out)


# ---- AI analysis of findings (explicit click only; sends the findings to Anthropic via the local Claude login)
@bp.post("/api/scans/<int:sid>/ai")
@api
def scan_ai(sid):
    return jsonify(ai.analyze_scan(sid, str(_json().get("focus") or "")[:500]))


@bp.get("/api/scans/<int:sid>/ai")
@api
def scan_ai_latest(sid):
    return jsonify(report=ai.latest(scan_id=sid), available=bool(ai.claude_bin()))


@bp.post("/api/cases/<int:cid>/ai")
@api
def case_ai(cid):
    return jsonify(ai.analyze_case(cid, str(_json().get("focus") or "")[:500]))


@bp.get("/api/cases/<int:cid>/ai")
@api
def case_ai_latest(cid):
    return jsonify(report=ai.latest(case_id=cid), available=bool(ai.claude_bin()))
