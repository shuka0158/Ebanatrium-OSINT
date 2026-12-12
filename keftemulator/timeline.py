"""Case timeline: every dated fact in a case (scan runs, dates found on entities, photo capture times, registrations,
breach dates...) plus analyst-added events, on one sorted list."""
import json
import re
import time
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

from . import db

_ready = False
DATE_KEYS = re.compile(r"(date|time|created|taken|seen|breach|registered|expire|updated|modified|born|since|joined|first|last|published|posted|issued)", re.I)
SKIP_KEYS = re.compile(r"(thumb|hash|sha|md5|duration|timeout|offset|elapsed|time_utc)", re.I)
MIN_TS, MAX_TS = 631152000, 4102444800          # 1990 .. 2100


def _ensure():
    global _ready
    if not _ready:
        db.x("""CREATE TABLE IF NOT EXISTS timeline_events(
                id INTEGER PRIMARY KEY AUTOINCREMENT, case_id INTEGER, ts REAL, title TEXT, detail TEXT DEFAULT '', source TEXT DEFAULT '', created REAL)""")
        _ready = True


def parse_ts(v):
    """Best-effort parse to a UTC epoch (naive times are treated as UTC). Returns None when it is not a plausible date."""
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        x = float(v)
        if x > 1e12:
            x /= 1000
        return x if MIN_TS <= x <= MAX_TS else None
    s = str(v).strip()
    if not s or len(s) > 40:
        return None
    if re.fullmatch(r"\d{10}(\.\d+)?|\d{13}", s):
        return parse_ts(float(s))
    m = re.match(r"^(\d{4})[:\-/](\d{2})[:\-/](\d{2})(?:[T ](\d{2}):(\d{2})(?::(\d{2}))?)?(?:\.\d+)?\s*(Z|[+-]\d{2}:?\d{2})?$", s)
    if m:
        y, mo, d, h, mi, se, tz = m.groups()
        try:
            dt = datetime(int(y), int(mo), int(d), int(h or 0), int(mi or 0), int(se or 0), tzinfo=timezone.utc)
        except ValueError:
            return None
        if tz and tz != "Z":
            sign = -1 if tz[0] == "-" else 1
            t = tz[1:].replace(":", "")
            dt -= sign * timedelta(hours=int(t[:2]), minutes=int(t[2:]))
        ts = dt.timestamp()
        return ts if MIN_TS <= ts <= MAX_TS else None
    try:
        ts = parsedate_to_datetime(s).timestamp()
        if MIN_TS <= ts <= MAX_TS:
            return ts
    except (TypeError, ValueError, IndexError):
        pass
    for fmt in ("%B %d, %Y", "%d %B %Y", "%b %d, %Y", "%d %b %Y", "%d.%m.%Y", "%d/%m/%Y"):
        try:
            ts = datetime.strptime(s, fmt).replace(tzinfo=timezone.utc).timestamp()
            return ts if MIN_TS <= ts <= MAX_TS else None
        except ValueError:
            continue
    return None


def _iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def collect(case_id):
    _ensure()
    events, seen = [], set()

    def add(ts, title, detail, source, kind, **extra):
        if ts is None:
            return
        key = (int(ts), title)
        if key in seen:
            return
        seen.add(key)
        events.append({"ts": ts, "iso": _iso(ts), "title": title, "detail": detail, "source": source, "kind": kind, **extra})

    scans = db.q("SELECT * FROM scans WHERE case_id=? ORDER BY id", (case_id,))
    for s in scans:
        add(s["created"], f"Scan started: {s['target']}", f"type {s['ttype']}", f"scan #{s['id']}", "scan", scan_id=s["id"])
        if s["finished"]:
            add(s["finished"], f"Scan {s['status']}: {s['target']}", "", f"scan #{s['id']}", "scan", scan_id=s["id"])
    ids = [s["id"] for s in scans]
    if ids:
        ph = ",".join("?" * len(ids))
        for n in db.q(f"SELECT * FROM nodes WHERE scan_id IN ({ph})", ids):
            try:
                data = json.loads(n["data"] or "{}")
            except ValueError:
                continue
            for k, v in data.items():
                if SKIP_KEYS.search(k) or not DATE_KEYS.search(k) or isinstance(v, (dict, list)):
                    continue
                ts = parse_ts(v)
                if ts is not None:
                    add(ts, f"{n['label'] or n['value']}: {k.replace('_', ' ')}", f"{n['type']} · {v}", f"scan #{n['scan_id']}", "entity", scan_id=n["scan_id"], node_id=n["id"])
    for e in db.q("SELECT * FROM timeline_events WHERE case_id=? ORDER BY ts", (case_id,)):
        add(e["ts"], e["title"], e["detail"] or "", e["source"] or "analyst", "manual", id=e["id"])
    events.sort(key=lambda e: e["ts"])
    return events


def add_event(case_id, when, title, detail="", source="analyst"):
    _ensure()
    ts = parse_ts(when)
    if ts is None:
        raise ValueError("could not read that date: use YYYY-MM-DD or YYYY-MM-DD HH:MM")
    title = (title or "").strip()[:200]
    if not title:
        raise ValueError("title required")
    return db.x("INSERT INTO timeline_events(case_id,ts,title,detail,source,created) VALUES(?,?,?,?,?,?)",
                (case_id, ts, title, (detail or "")[:2000], (source or "analyst")[:80], time.time()))


def delete_event(eid):
    _ensure()
    db.x("DELETE FROM timeline_events WHERE id=?", (eid,))
