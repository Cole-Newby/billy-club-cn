"""Shared helpers for the Billy Club CN data scripts. Python standard library only."""
import datetime as dt
import json
import pathlib

ROOT = pathlib.Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
SCHEMAS = ROOT / "schemas"
RUN = ROOT / ".run"  # scratch output for one run; never committed

# Every file the site reads from data/, in the order the validator checks them.
DATA_FILES = ["meta", "team", "roster", "roster-notes", "standings", "odds", "news", "history"]
TEAM = "BUF"


def now_utc():
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0)


def iso(t):
    return t.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(s):
    """Parse ISO 8601 timestamps such as 2026-12-06T21:25Z, ...:00Z or ...-05:00."""
    if not isinstance(s, str) or not s:
        return None
    s = s.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"  # Python 3.10 doesn't read a trailing Z
    try:
        t = dt.datetime.fromisoformat(s)
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=dt.timezone.utc)


def _nth_sunday(year, month, n):
    d = dt.date(year, month, 1)
    d += dt.timedelta(days=(6 - d.weekday()) % 7)
    return d + dt.timedelta(weeks=n - 1)


def central(t):
    """Convert an aware datetime to US Central time (CST/CDT) without needing tzdata."""
    t = t.astimezone(dt.timezone.utc)
    y = t.year
    dst_start = dt.datetime.combine(_nth_sunday(y, 3, 2), dt.time(8), dt.timezone.utc)  # 2 AM CST
    dst_end = dt.datetime.combine(_nth_sunday(y, 11, 1), dt.time(7), dt.timezone.utc)   # 2 AM CDT
    offset = -5 if dst_start <= t < dst_end else -6
    return t.astimezone(dt.timezone(dt.timedelta(hours=offset)))


def central_date(t):
    return central(t).strftime("%Y-%m-%d")


def load_json(path, default=None):
    path = pathlib.Path(path)
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def save_json(path, value):
    """Write JSON atomically so a crash never leaves a half-written data file."""
    path = pathlib.Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")
    tmp.replace(path)


def data_path(name):
    return DATA / f"{name}.json"
