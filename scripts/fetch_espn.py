"""Refresh data/team.json, data/roster.json and data/standings.json from ESPN's public JSON feeds.

No AI is involved: the roster, schedule, scores and standings are copied from the feeds, so
the agent never has to retype them. Each file is written only if its feed loaded and the
result passes the validator; otherwise the previous file stays as it was. What happened
is recorded in .run/fetch-report.json for finalize.py.

  python scripts/fetch_espn.py
Exit code 0 = all three refreshed, 2 = some kept their previous data, 1 = none refreshed.
"""
import json
import re
import pathlib
import sys
import time
import urllib.request

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import common  # noqa: E402
import validate

API = "https://site.api.espn.com/apis"
FEEDS = {
    "team": f"{API}/site/v2/sports/football/nfl/teams/buf",
    "roster": f"{API}/site/v2/sports/football/nfl/teams/buf/roster",
    "schedule": f"{API}/site/v2/sports/football/nfl/teams/buf/schedule",
    "conference": f"{API}/v2/sports/football/nfl/standings",
    "division": f"{API}/v2/sports/football/nfl/standings?level=3",
}
PAGES = {
    "roster": ("ESPN: Bills roster", "https://www.espn.com/nfl/team/roster/_/name/buf/buffalo-bills"),
    "schedule": ("ESPN: Bills schedule and results", "https://www.espn.com/nfl/team/schedule/_/name/buf/buffalo-bills"),
    "standings": ("ESPN: NFL standings", "https://www.espn.com/nfl/standings"),
}
UNITS = {
    "offense": "Offense", "defense": "Defense", "specialTeam": "Special Teams",
    "injuredReserveOrOut": "Reserve", "suspended": "Reserve", "practiceSquad": "Practice Squad",
}
SHORT_DESIGNATION = {"Injured Reserve": "IR", "Physically Unable to Perform": "PUP", "Non-Football Injury": "NFI"}
QUESTIONABLE = {"Questionable"}
DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def get(url, attempts=3):
    last = None
    for i in range(attempts):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Billy Club CN fan site data refresh)"})
            with urllib.request.urlopen(req, timeout=25) as r:
                return json.loads(r.read().decode("utf-8"))
        except Exception as e:  # network error, HTTP error or bad JSON: retry, then give up
            last = e
            time.sleep(2 + 3 * i)
    raise RuntimeError(f"{url}: {last}")


def stat(entry, name, display=False):
    for s in entry.get("stats", []):
        if s.get("name") == name:
            return s.get("displayValue") if display else s.get("value")
    return None


def as_int(v):
    try:
        return int(round(float(v)))
    except (TypeError, ValueError):
        return None


def ordinal(n):
    return f"{n}{'th' if 10 <= n % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


def day_label(t):
    c = common.central(t)
    return f"{DAYS[c.weekday()]}, {MONTHS[c.month - 1]} {c.day}"


# ---------- standings ----------
def build_standings(conf, div):
    afc = next(c for c in conf["children"] if c.get("abbreviation") == "AFC")
    entries = afc["standings"]["entries"]
    if len(entries) != 16:
        raise ValueError(f"expected 16 AFC teams, got {len(entries)}")
    records = {}
    for c in conf["children"]:
        for e in c["standings"]["entries"]:
            records[e["team"]["abbreviation"]] = stat(e, "overall", True)
    ranked = sorted(entries, key=lambda e: stat(e, "playoffSeed") or 99)
    rows = [{
        "seed": as_int(stat(e, "playoffSeed")),
        "abbr": e["team"]["abbreviation"],
        "team": e["team"]["displayName"],
        "record": stat(e, "overall", True),
        "us": e["team"]["abbreviation"] == common.TEAM,
    } for e in ranked[:10]]
    us = next(e for e in entries if e["team"]["abbreviation"] == common.TEAM)

    # Division place: order the Bills' division by win percentage (ESPN's own order breaks ties).
    division_name, place, tied = None, None, False
    for conf_node in div.get("children", []):
        for d in conf_node.get("children", []):
            ents = d.get("standings", {}).get("entries", [])
            if any(e["team"]["abbreviation"] == common.TEAM for e in ents):
                conf_abbr = conf_node.get("abbreviation") or "AFC"
                division_name = d.get("name") or d.get("abbreviation") or ""
                if not division_name.upper().startswith(conf_abbr.upper()):
                    division_name = f"{conf_abbr} {division_name.title()}"
                pct = {e["team"]["abbreviation"]: stat(e, "winPercent") or 0 for e in ents}
                ours = pct[common.TEAM]
                place = 1 + sum(1 for v in pct.values() if v > ours)
                tied = sum(1 for v in pct.values() if v == ours) > 1
    facts = {
        "record": stat(us, "overall", True),
        "division": (("T-" if tied else "") + ordinal(place) + " in " + division_name) if place and division_name else None,
        "divRecord": stat(us, "vs. Div.", True),
        "confRecord": stat(us, "vs. Conf.", True),
        "pf": as_int(stat(us, "pointsFor")),
        "pa": as_int(stat(us, "pointsAgainst")),
        "streak": stat(us, "streak", True),
        "currentSeed": as_int(stat(us, "playoffSeed")),
    }
    return rows, facts, records


# ---------- schedule ----------
def build_schedule(sched, records):
    games, weeks = [], set()
    for ev in sched.get("events", []):
        comp = ev["competitions"][0]
        wk = as_int((ev.get("week") or {}).get("number"))
        weeks.add(wk)
        us = next(c for c in comp["competitors"] if c["team"]["abbreviation"] == common.TEAM)
        them = next(c for c in comp["competitors"] if c is not us)
        t = common.parse_iso(ev.get("date"))
        time_known = ev.get("timeValid", True) and t is not None
        status = (comp.get("status") or {}).get("type") or {}
        g = {
            "wk": wk,
            # A kickoff that isn't set yet comes as a placeholder (05:00 UTC); use its calendar day.
            "date": day_label(t) if time_known else (f"{DAYS[t.weekday()]}, {MONTHS[t.month - 1]} {t.day}" if t else None),
            "kickoff": common.iso(t) if time_known else None,
            "home": us.get("homeAway") == "home",
            "opp": them["team"]["abbreviation"],
            "oppName": them["team"].get("displayName"),
            "oppRecord": None,
            "tv": next((b.get("media", {}).get("shortName") for b in comp.get("broadcasts", []) if b.get("media")), None),
            "venue": (comp.get("venue") or {}).get("fullName"),
            "result": None,
        }
        if status.get("completed"):
            a = as_int((us.get("score") or {}).get("value"))
            b = as_int((them.get("score") or {}).get("value"))
            if a is None or b is None:
                raise ValueError(f"week {wk}: completed game without a score")
            g["result"] = f"{'W' if a > b else 'L' if a < b else 'T'} {a}-{b}"
        else:
            g["oppRecord"] = records.get(g["opp"])
        games.append(g)
    if len(games) < 17:
        raise ValueError(f"expected at least 17 regular-season games, got {len(games)}")
    # The bye is the week number missing from the game list (ESPN's own byeWeek field isn't reliable).
    last_week = max(w for w in weeks if w)
    for wk in range(1, last_week + 1):
        if wk not in weeks:
            games.append({"wk": wk, "bye": True})
    games.sort(key=lambda g: g["wk"])
    return games


def next_game(schedule, team_feed, records):
    for g in schedule:
        if not g.get("bye") and not g.get("result"):
            return {
                "label": f"Week {g['wk']}", "opponent": g["oppName"], "opp": g["opp"], "oppRecord": g["oppRecord"],
                "home": g["home"], "kickoff": g["kickoff"], "tv": g["tv"], "venue": g["venue"],
            }, g["wk"]
    # Regular season over: use ESPN's next event (playoffs) if there is one.
    for ev in (team_feed.get("team", {}).get("nextEvent") or []):
        comp = ev["competitions"][0]
        if (comp.get("status") or {}).get("type", {}).get("completed"):
            continue
        us = next((c for c in comp["competitors"] if c["team"]["abbreviation"] == common.TEAM), None)
        if not us:
            continue
        them = next(c for c in comp["competitors"] if c is not us)
        t = common.parse_iso(ev.get("date"))
        return {
            "label": (ev.get("seasonType") or {}).get("name") or ev.get("name") or "Playoffs",
            "opponent": them["team"].get("displayName"), "opp": them["team"]["abbreviation"],
            "oppRecord": records.get(them["team"]["abbreviation"]), "home": us.get("homeAway") == "home",
            "kickoff": common.iso(t) if t and ev.get("timeValid", True) else None,
            "tv": next((b.get("media", {}).get("shortName") for b in comp.get("broadcasts", []) if b.get("media")), None),
            "venue": (comp.get("venue") or {}).get("fullName"),
        }, None
    return None, None


# ---------- roster ----------
def build_roster(feed):
    players = []
    for group in feed.get("athletes", []):
        unit = UNITS.get(group.get("position"))
        if not unit:
            continue
        for a in group.get("items", []):
            injuries = a.get("injuries") or []
            inj = injuries[0].get("status") if injuries else None
            if unit == "Reserve" or (inj and inj not in QUESTIONABLE):
                status = "out"
            elif inj in QUESTIONABLE:
                status = "questionable"
            else:
                status = "active"
            p = {
                "number": as_int(a.get("jersey")) if re.fullmatch(r"\d{1,2}", str(a.get("jersey", ""))) else None,
                "name": a.get("fullName") or a.get("displayName"),
                "pos": (a.get("position") or {}).get("abbreviation"),
                "unit": unit,
                "status": status,
            }
            if inj:
                p["designation"] = SHORT_DESIGNATION.get(inj, inj)
            elif unit == "Reserve":
                p["designation"] = "Reserve"
            players.append(p)
    coach = (feed.get("coach") or [{}])[0]
    coach_name = " ".join(x for x in (coach.get("firstName"), coach.get("lastName")) if x) or None
    season = as_int((feed.get("season") or {}).get("year"))
    return players, coach_name, season


def main():
    now = common.now_utc()
    report = {"fetchedAt": common.iso(now), "files": {}}
    feeds, errors = {}, {}
    for key, url in FEEDS.items():
        try:
            feeds[key] = get(url)
        except Exception as e:
            errors[key] = str(e)[:300]

    def attempt(name, build):
        try:
            missing = [k for k in build.needs if k in errors]
            if missing:
                raise RuntimeError("feed unavailable: " + "; ".join(errors[k] for k in missing))
            doc = build()
            problems = validate.check_file(name, doc)
            if problems:
                raise ValueError("; ".join(problems[:5]))
            common.save_json(common.data_path(name), doc)
            report["files"][name] = "updated"
        except Exception as e:
            report["files"][name] = f"kept previous data: {e}"[:400]

    shared = {}

    def standings_doc():
        rows, facts, records = build_standings(feeds["conference"], feeds["division"])
        shared.update(facts=facts, records=records)
        return {
            "updatedAt": common.iso(now),
            "note": f"Seeds and records: ESPN standings, {day_label(now).split(', ')[1]}",
            "afc": rows,
            "sources": [{"label": PAGES["standings"][0], "url": PAGES["standings"][1]}],
        }
    standings_doc.needs = ["conference", "division"]

    def roster_doc():
        players, coach, season = build_roster(feeds["roster"])
        shared.update(coach=coach, season=season)
        return {"updatedAt": common.iso(now), "players": players,
                "sources": [{"label": PAGES["roster"][0], "url": PAGES["roster"][1]}]}
    roster_doc.needs = ["roster"]

    def team_doc():
        if "facts" not in shared:
            raise RuntimeError("standings didn't load, so the record and seed can't be confirmed")
        schedule = build_schedule(feeds["schedule"], shared["records"])
        nxt, week = next_game(schedule, feeds.get("team", {}), shared["records"])
        played = [g for g in schedule if g.get("result")]
        if week is None:
            week = (played[-1]["wk"] if played else None)
        season = shared.get("season") or as_int((feeds["schedule"].get("season") or {}).get("year"))
        team = dict(shared["facts"], coach=shared.get("coach"))
        return {
            "updatedAt": common.iso(now), "season": season, "week": week, "team": team,
            "nextGame": nxt, "schedule": schedule,
            "sources": [{"label": PAGES["schedule"][0], "url": PAGES["schedule"][1]},
                        {"label": PAGES["standings"][0], "url": PAGES["standings"][1]}],
        }
    team_doc.needs = ["schedule", "conference", "division"]

    attempt("standings", standings_doc)
    attempt("roster", roster_doc)
    attempt("team", team_doc)

    common.save_json(common.RUN / "fetch-report.json", report)
    for name, result in report["files"].items():
        print(f"{name}: {result}")
    ok = sum(1 for r in report["files"].values() if r == "updated")
    sys.exit(0 if ok == 3 else 1 if ok == 0 else 2)


if __name__ == "__main__":
    main()
