"""Validate everything in data/ before it is published. Python standard library only.

  python scripts/validate.py                       # schemas + sanity checks on data/
  python scripts/validate.py --against origin/main # also compare with the published data
  python scripts/validate.py --check-links         # also confirm cited pages exist (used in CI)

Errors block publishing (exit code 1). Warnings are printed but don't block.
The checks target the ways an automated update can go wrong: malformed files, impossible
numbers, made-up players or sources, links to unapproved sites, timestamps from the future,
and big unexplained losses of data compared with what's live.
"""
import argparse
import concurrent.futures
import json
import re
import socket
import subprocess
import pathlib
import sys
import urllib.error
import urllib.parse
import urllib.request

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import common  # noqa: E402

FUTURE_SLACK_MIN = 15
_schema_cache = {}


# ---------- a small JSON Schema validator (the subset these schemas use) ----------
def _schema(name):
    if name not in _schema_cache:
        _schema_cache[name] = json.loads((common.SCHEMAS / name).read_text(encoding="utf-8"))
    return _schema_cache[name]


def _resolve(ref, root):
    doc, _, pointer = ref.partition("#")
    target = _schema(doc) if doc else root
    node = target
    for part in pointer.strip("/").split("/"):
        node = node[part]
    return node, target


def _type_ok(v, t):
    return {
        "string": isinstance(v, str), "boolean": isinstance(v, bool), "null": v is None,
        "object": isinstance(v, dict), "array": isinstance(v, list),
        "integer": isinstance(v, int) and not isinstance(v, bool),
        "number": isinstance(v, (int, float)) and not isinstance(v, bool),
    }[t]


def schema_errors(v, schema, path, root):
    if "$ref" in schema:
        node, new_root = _resolve(schema["$ref"], root)
        return schema_errors(v, node, path, new_root)
    errs = []
    if "type" in schema:
        types = schema["type"] if isinstance(schema["type"], list) else [schema["type"]]
        if not any(_type_ok(v, t) for t in types):
            return [f"{path}: expected {' or '.join(types)}, got {type(v).__name__}"]
    if "enum" in schema and v not in schema["enum"]:
        errs.append(f"{path}: {v!r} is not one of {schema['enum']}")
    if isinstance(v, str):
        if len(v) < schema.get("minLength", 0):
            errs.append(f"{path}: shorter than {schema['minLength']} characters")
        if len(v) > schema.get("maxLength", 10**9):
            errs.append(f"{path}: longer than {schema['maxLength']} characters")
        if "pattern" in schema and not re.search(schema["pattern"], v):
            errs.append(f"{path}: {v!r} doesn't match {schema['pattern']}")
        fmt = schema.get("format")
        if fmt == "date-time" and not common.parse_iso(v):
            errs.append(f"{path}: {v!r} is not an ISO timestamp")
        if fmt == "date" and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", v):
            errs.append(f"{path}: {v!r} is not a YYYY-MM-DD date")
        if fmt == "https-url" and not (v.startswith("https://") and urllib.parse.urlparse(v).hostname):
            errs.append(f"{path}: {v!r} is not an https link")
    if _type_ok(v, "number"):
        if "minimum" in schema and v < schema["minimum"]:
            errs.append(f"{path}: {v} is below {schema['minimum']}")
        if "maximum" in schema and v > schema["maximum"]:
            errs.append(f"{path}: {v} is above {schema['maximum']}")
    if isinstance(v, list):
        if len(v) < schema.get("minItems", 0):
            errs.append(f"{path}: needs at least {schema['minItems']} items, has {len(v)}")
        if len(v) > schema.get("maxItems", 10**9):
            errs.append(f"{path}: allows at most {schema['maxItems']} items, has {len(v)}")
        if "items" in schema:
            for i, x in enumerate(v):
                errs += schema_errors(x, schema["items"], f"{path}[{i}]", root)
    if isinstance(v, dict):
        for k in schema.get("required", []):
            if k not in v:
                errs.append(f"{path}: missing \"{k}\"")
        props = schema.get("properties", {})
        extra = schema.get("additionalProperties", True)
        for k, x in v.items():
            if k in props:
                errs += schema_errors(x, props[k], f"{path}.{k}", root)
            elif extra is False:
                errs.append(f"{path}: unexpected field \"{k}\"")
            elif isinstance(extra, dict):
                errs += schema_errors(x, extra, f"{path}.{k}", root)
    return errs[:50]


# ---------- helpers ----------
def allowed_domains():
    path = common.ROOT / "agent" / "allowed-domains.txt"
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip().lower()
        if line:
            out.append(line)
    return out


def domain_ok(url, domains):
    host = (urllib.parse.urlparse(url).hostname or "").lower()
    return any(host == d or host.endswith("." + d) for d in domains)


def links(doc, path="$"):
    """Yield (path, url) for every url/href field in a document."""
    if isinstance(doc, dict):
        for k, v in doc.items():
            if k in ("url", "href") and isinstance(v, str):
                yield f"{path}.{k}", v
            else:
                yield from links(v, f"{path}.{k}")
    elif isinstance(doc, list):
        for i, v in enumerate(doc):
            yield from links(v, f"{path}[{i}]")


def timestamps(doc, path="$"):
    if isinstance(doc, dict):
        for k, v in doc.items():
            if k in ("updatedAt", "lastAttempt", "lastSuccess", "kickoff") and isinstance(v, str):
                yield f"{path}.{k}", k, v
            else:
                yield from timestamps(v, f"{path}.{k}")
    elif isinstance(doc, list):
        for i, v in enumerate(doc):
            yield from timestamps(v, f"{path}[{i}]")


def record_counts(rec):
    parts = [int(x) for x in str(rec).split("-")]
    return parts + [0] * (3 - len(parts))


def num(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None


# ---------- per-file checks ----------
def check_file(name, doc):
    """Schema + sanity checks for one data file. Returns a list of error strings."""
    errs = schema_errors(doc, _schema(f"{name}.schema.json"), name, _schema(f"{name}.schema.json"))
    if errs:
        return errs
    now = common.now_utc()
    for path, key, value in timestamps(doc, name):
        t = common.parse_iso(value)
        if key != "kickoff" and t and (t - now).total_seconds() > FUTURE_SLACK_MIN * 60:
            errs.append(f"{path}: {value} is in the future")

    if name in ("odds", "news", "roster-notes"):
        domains = allowed_domains()
        for path, url in links(doc, name):
            if not domain_ok(url, domains):
                errs.append(f"{path}: {url} is not on an approved site (agent/allowed-domains.txt)")

    if name == "team":
        sched = doc["schedule"]
        weeks = [g["wk"] for g in sched]
        if len(weeks) != len(set(weeks)):
            errs.append("team.schedule: a week appears twice")
        if sum(1 for g in sched if g.get("bye")) > 1:
            errs.append("team.schedule: more than one bye week")
        for g in sched:
            if not g.get("bye") and "opp" not in g:
                errs.append(f"team.schedule week {g['wk']}: missing opponent")
        w = sum(1 for g in sched if (g.get("result") or "").startswith("W"))
        l_ = sum(1 for g in sched if (g.get("result") or "").startswith("L"))
        t_ = sum(1 for g in sched if (g.get("result") or "").startswith("T"))
        if record_counts(doc["team"]["record"]) != [w, l_, t_]:
            errs.append(f"team: record {doc['team']['record']} doesn't match the schedule results ({w}-{l_}-{t_})")

    if name == "roster":
        seen = set()
        for p in doc["players"]:
            key = (p["name"].lower(), p["pos"])
            if key in seen:
                errs.append(f"roster: {p['name']} ({p['pos']}) is listed twice")
            seen.add(key)

    if name == "standings":
        seeds = [r["seed"] for r in doc["afc"]]
        if len(seeds) != len(set(seeds)):
            errs.append("standings: a seed appears twice")
        if sum(1 for r in doc["afc"] if r["us"]) > 1:
            errs.append("standings: more than one row is marked as the Bills")
        for r in doc["afc"]:
            if r["us"] != (r["abbr"] == common.TEAM):
                errs.append(f"standings: {r['abbr']} has the wrong \"us\" flag")

    if name == "odds" and num(doc["playoffs"]) is not None:
        dist = {d["seed"]: d["pct"] for d in doc["seedDist"]}
        if sorted(dist) != sorted(["1", "2", "3", "4", "5", "6", "7", "Out"]) or len(doc["seedDist"]) != 8:
            errs.append("odds.seedDist: needs exactly one entry for each of seeds 1-7 and Out")
        else:
            total = sum(dist.values())
            if abs(total - 100) > 0.6:
                errs.append(f"odds.seedDist: adds up to {total:g}, not 100")
            if num(doc["firstSeed"]) is not None and abs(doc["firstSeed"] - dist["1"]) > 0.6:
                errs.append(f"odds: firstSeed {doc['firstSeed']} doesn't match seedDist seed 1 ({dist['1']})")
            if abs(doc["playoffs"] - (100 - dist["Out"])) > 0.6:
                errs.append(f"odds: playoffs {doc['playoffs']} doesn't match 100 minus seedDist Out ({100 - dist['Out']:g})")
            inside = sum(dist[str(s)] for s in range(1, 8))
            if inside > 0 and num(doc["expectedSeed"]) is not None:
                exp = sum(s * dist[str(s)] for s in range(1, 8)) / inside
                if abs(exp - doc["expectedSeed"]) > 0.15:
                    errs.append(f"odds: expectedSeed {doc['expectedSeed']} doesn't match seedDist ({exp:.2f})")
        if num(doc["division"]) is not None and doc["division"] > doc["playoffs"] + 0.6:
            errs.append("odds: division odds can't exceed playoff odds")
        sw = doc.get("swing") or {}
        if num(sw.get("ifWin")) is not None and num(sw.get("ifLose")) is not None and sw["ifWin"] < sw["ifLose"]:
            errs.append("odds.swing: odds with a win are lower than with a loss")
        if not doc["sources"]:
            errs.append("odds: odds need at least one source")
        abbrs = [a["abbr"] for a in doc["afc"]]
        if len(abbrs) != len(set(abbrs)):
            errs.append("odds.afc: a team appears twice")

    if name == "news":
        players = [t["player"].lower() for t in doc["threads"]]
        if len(players) != len(set(players)):
            errs.append("news: a player has two threads")

    if name == "meta":
        if common.parse_iso(doc["lastAttempt"]) < common.parse_iso(doc["lastSuccess"]):
            errs.append("meta: lastAttempt is earlier than lastSuccess")

    if name == "history":
        dates = [r["date"] for r in doc]
        if dates != sorted(set(dates)):
            errs.append("history: dates must be unique and in order")
    return errs


# ---------- whole-site checks ----------
def load_all(read):
    docs, errs = {}, []
    for name in common.DATA_FILES:
        try:
            docs[name] = read(name)
            if docs[name] is None:
                errs.append(f"{name}: data/{name}.json is missing")
        except json.JSONDecodeError as e:
            errs.append(f"{name}: not valid JSON ({e})")
            docs[name] = None
    return docs, errs


def check_all(docs):
    errs, warns, ok = [], [], set()
    for name in common.DATA_FILES:
        if docs.get(name) is not None:
            file_errs = check_file(name, docs[name])
            errs += file_errs
            if not file_errs:
                ok.add(name)

    # Cross-file checks run for every pair of files that passed on their own.
    if "roster" in ok:
        roster = {p["name"].lower(): p for p in docs["roster"]["players"]}
        notes = {n["name"].lower(): n for n in docs["roster-notes"]["notes"]} if "roster-notes" in ok else {}
        for key in notes:
            if key not in roster:
                errs.append(f"roster-notes: {notes[key]['name']} isn't on the roster (copy names exactly from data/roster.json)")
        for t in (docs["news"]["threads"] if "news" in ok else []):
            p = roster.get(t["player"].lower())
            if not p:
                errs.append(f"news: {t['player']} isn't on the roster (copy names exactly from data/roster.json)")
                continue
            status = (notes.get(t["player"].lower()) or {}).get("status") or p["status"]
            if t["status"] != status:
                warns.append(f"news: {t['player']} is '{t['status']}' in the thread but '{status}' on the roster")
    if {"standings", "team"} <= ok:
        us = next((r for r in docs["standings"]["afc"] if r["us"]), None)
        if us and us["record"] != docs["team"]["team"]["record"]:
            warns.append(f"standings shows the Bills at {us['record']} but team.json says {docs['team']['team']['record']}")
    if {"standings", "odds"} <= ok:
        known = {r["abbr"] for r in docs["standings"]["afc"]}
        for a in docs["odds"]["afc"]:
            if a["abbr"] not in known:
                warns.append(f"odds.afc: {a['abbr']} isn't in the AFC standings table, so its odds won't show")
    return errs, warns


def compare(docs, prev):
    """Compare with the previously published data (e.g. origin/main)."""
    errs, warns = [], []
    if prev.get("roster") and docs.get("roster"):
        before, after = len(prev["roster"]["players"]), len(docs["roster"]["players"])
        if after < before * 0.8:
            errs.append(f"roster shrank from {before} to {after} players in one update")
    if isinstance(prev.get("history"), list) and isinstance(docs.get("history"), list):
        new = {r["date"]: r for r in docs["history"]}
        today = (docs.get("meta") or {}).get("date")
        for r in prev["history"]:
            if r["date"] not in new:
                errs.append(f"history: the row for {r['date']} was removed")
            elif r["date"] != today and new[r["date"]] != r:
                errs.append(f"history: the row for {r['date']} was changed (only today's row may change)")
    pm, nm = prev.get("meta") or {}, docs.get("meta") or {}
    if pm.get("lastSuccess") and nm.get("lastSuccess"):
        if common.parse_iso(nm["lastSuccess"]) < common.parse_iso(pm["lastSuccess"]):
            errs.append("meta: lastSuccess went backwards")
    po, no = prev.get("odds") or {}, docs.get("odds") or {}
    pt, nt = prev.get("team") or {}, docs.get("team") or {}
    games_before = sum(1 for g in pt.get("schedule", []) if g.get("result"))
    games_after = sum(1 for g in nt.get("schedule", []) if g.get("result"))
    for key in ("playoffs", "firstSeed"):
        if num(po.get(key)) is not None and num(no.get(key)) is not None:
            if abs(no[key] - po[key]) > 35 and games_after == games_before:
                warns.append(f"odds.{key} moved {po[key]} -> {no[key]} with no new Bills result; double-check the source")
    return errs, warns


def check_links(docs):
    urls = sorted({u for name in ("odds", "news", "roster-notes") for _, u in links(docs.get(name) or {})})

    def probe(url):
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Billy Club CN link check)"})
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                return url, r.status, None
        except urllib.error.HTTPError as e:
            return url, e.code, None
        except urllib.error.URLError as e:
            return url, None, e.reason
        except Exception as e:  # timeouts and the like
            return url, None, e

    errs, warns = [], []
    with concurrent.futures.ThreadPoolExecutor(8) as pool:
        for url, status, err in pool.map(probe, urls[:60]):
            if status in (404, 410):
                errs.append(f"link not found ({status}), possibly made up: {url}")
            elif isinstance(err, socket.gaierror):
                errs.append(f"site doesn't exist: {url}")
            elif status is None or status >= 400:
                warns.append(f"couldn't confirm {url} ({status or err})")
    return errs, warns


def git_reader(ref):
    def read(name):
        r = subprocess.run(["git", "show", f"{ref}:data/{name}.json"], cwd=common.ROOT, capture_output=True, text=True, encoding="utf-8")
        return json.loads(r.stdout) if r.returncode == 0 else None
    return read


def main():
    ap = argparse.ArgumentParser(description="Validate data/ before publishing")
    ap.add_argument("--against", metavar="GIT_REF", help="compare with the data at this git ref, e.g. origin/main")
    ap.add_argument("--check-links", action="store_true", help="confirm cited pages exist (needs network)")
    a = ap.parse_args()

    docs, errs = load_all(lambda n: common.load_json(common.data_path(n)))
    warns = []
    if not errs:
        e, w = check_all(docs)
        errs += e
        warns += w
        if a.against:
            prev, _ = load_all(git_reader(a.against))
            try:
                e, w = compare(docs, prev)
            except (KeyError, TypeError, ValueError) as ex:  # a malformed file was already reported above
                e, w = [f"couldn't compare with {a.against}: {ex!r}"], []
            errs += e
            warns += w
    if not errs and a.check_links:
        e, w = check_links(docs)
        errs += e
        warns += w

    for w in warns:
        print("warning:", w)
    for e in errs:
        print("ERROR:", e)
    if errs:
        print(f"Validation failed: {len(errs)} error(s). Nothing should be published.")
        sys.exit(1)
    print(f"Validation passed ({len(warns)} warning(s)).")


if __name__ == "__main__":
    main()
