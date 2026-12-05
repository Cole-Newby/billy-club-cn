"""Record a refresh in data/meta.json and add today's row to data/history.json.

Run after fetch_espn.py and after the agent has edited odds/news/roster-notes:

  python scripts/finalize.py --summary "Benford upgraded; No. 1 seed 71% (+2)"
      A successful refresh. Section times come from each file's own updatedAt, so a
      section the agent couldn't verify this run keeps its older time and shows as stale.

  python scripts/finalize.py --failed "ESPN and NFL.com unreachable"
      A failed attempt: only meta.json's lastAttempt/lastResult change. The data from the
      last successful refresh stays live, and the site says the latest attempt failed.

Optional: --note odds="Models not updated since Tuesday" (repeatable) adds a note to a section.
"""
import argparse
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import common  # noqa: E402

SCHEDULE = "Twice daily, about 8 AM and 8 PM Central"
STALE_AFTER_HOURS = {"team": 18, "roster": 18, "standings": 18, "odds": 36, "news": 36, "roster-notes": 120}
SECTIONS = ["team", "roster", "standings", "odds", "news", "roster-notes"]


def main():
    ap = argparse.ArgumentParser(description="Record this refresh in meta.json and history.json")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--summary", help="one short line describing what changed")
    g.add_argument("--failed", metavar="REASON", help="record a failed attempt without touching other data")
    ap.add_argument("--note", action="append", default=[], metavar="SECTION=TEXT", help="note for a section")
    a = ap.parse_args()

    now = common.now_utc()
    meta = common.load_json(common.data_path("meta"), {}) or {}
    report = common.load_json(common.RUN / "fetch-report.json", {}) or {}
    notes = {}
    for item in a.note:
        key, _, text = item.partition("=")
        if key not in SECTIONS or not text:
            sys.exit(f"finalize: --note must look like odds=\"text\" with a section from {SECTIONS}")
        notes[key] = text.strip()[:300]
    for name, result in (report.get("files") or {}).items():
        if result != "updated" and name not in notes:
            notes[name] = result[:300]

    meta["schedule"] = SCHEDULE
    meta["staleAfterHours"] = STALE_AFTER_HOURS
    meta["lastAttempt"] = common.iso(now)
    sections = meta.get("sections") or {}
    for name in SECTIONS:
        doc = common.load_json(common.data_path(name), {}) or {}
        updated = doc.get("updatedAt") if isinstance(doc, dict) else None
        t = common.parse_iso(updated)
        fresh = t is not None and (now - t).total_seconds() <= STALE_AFTER_HOURS[name] * 3600
        sections[name] = {"updatedAt": updated, "status": "fresh" if fresh else "stale", "note": notes.get(name)}
    meta["sections"] = sections

    if a.failed:
        meta["lastResult"] = "failed"
        meta["lastMessage"] = a.failed.strip()[:300]
        meta.setdefault("lastSuccess", meta["lastAttempt"])
        meta.setdefault("date", common.central_date(now))
        common.save_json(common.data_path("meta"), meta)
        print("Recorded a failed attempt; the last good data stays live.")
        return

    stale = [n for n in SECTIONS if sections[n]["status"] == "stale"]
    meta["lastSuccess"] = common.iso(now)
    meta["lastResult"] = "partial" if stale else "ok"
    meta["lastMessage"] = a.summary.strip()[:300]
    meta["date"] = common.central_date(now)
    common.save_json(common.data_path("meta"), meta)

    odds = common.load_json(common.data_path("odds"), {}) or {}
    team = common.load_json(common.data_path("team"), {}) or {}
    history = common.load_json(common.data_path("history"), []) or []
    row = {
        "date": meta["date"],
        "record": (team.get("team") or {}).get("record"),
        "playoffs": odds.get("playoffs"),
        "division": odds.get("division"),
        "firstSeed": odds.get("firstSeed"),
        "expectedSeed": odds.get("expectedSeed"),
    }
    history = [r for r in history if r.get("date") != row["date"]] + [row]
    history.sort(key=lambda r: r["date"])
    common.save_json(common.data_path("history"), history[-400:])
    print(f"Recorded a {meta['lastResult']} refresh for {meta['date']}" + (f"; stale: {', '.join(stale)}" if stale else "") + ".")


if __name__ == "__main__":
    main()
