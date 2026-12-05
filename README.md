# Billy Club CN

An unofficial Buffalo Bills fan site: playoff odds, roster health, player news and the AFC race,
refreshed twice a day by a Claude cloud scheduled task and hosted free on GitHub Pages.

No servers, no database, no AWS. The page is static HTML that reads JSON files; a cloud agent
updates the JSON; GitHub Actions checks every update before it goes live.

## How it fits together

```
Claude cloud scheduled task (8 AM + 8 PM Central, runs on your Claude subscription)
  │  1. scripts/fetch_espn.py   → data/team.json, roster.json, standings.json   (no AI)
  │  2. Claude researches        → data/odds.json, news.json, roster-notes.json  (cited)
  │  3. scripts/finalize.py      → data/meta.json, history.json
  │  4. scripts/validate.py, then push branch claude/data-<time>
  ▼
GitHub Actions: promote-data.yml
  │  only data/*.json changed? → validate against live data → cited links exist?
  │  yes: move main forward, start deploy        no: nothing published, owner emailed
  ▼
GitHub Actions: deploy.yml → GitHub Pages (validates again, then publishes)
```

## Repository layout

| Path | What it is | Who changes it |
| --- | --- | --- |
| `index.html` | The whole site: layout, styles and rendering. | You |
| `data/*.json` | Everything that changes day to day (see below). | The agent and scripts |
| `schemas/*.schema.json` | JSON Schema for each data file. | You |
| `scripts/fetch_espn.py` | Copies roster, schedule, scores and standings from ESPN's feeds. | You |
| `scripts/validate.py` | Schema, sanity, regression and link checks. | You |
| `scripts/finalize.py` | Writes the refresh log and the daily trend row. | You |
| `agent/ROUTINE.md` | Step-by-step instructions the scheduled agent follows. | You |
| `agent/brief.md` | Editorial brief: what to compute and emphasize (shown on the site). | You |
| `agent/allowed-domains.txt` | Sites the agent may cite; links anywhere else are rejected. | You |
| `.github/workflows/` | `promote-data.yml` (gate for agent updates) and `deploy.yml` (Pages). | You |

### Data files

| File | Contents | Source |
| --- | --- | --- |
| `meta.json` | Last successful refresh, last attempt and result, per-section freshness | finalize.py |
| `team.json` | Record, division place, next game, full schedule and results | ESPN feed |
| `roster.json` | Every player (active, reserve, practice squad) with status | ESPN feed |
| `standings.json` | AFC seeds 1-10 with records | ESPN feed |
| `roster-notes.json` | Injury and practice notes, cited; may correct a status with a source | Claude |
| `odds.json` | Playoff, division and No. 1 seed odds, seed distribution, swing, take | Claude |
| `news.json` | 4-6 player update threads, each message cited | Claude |
| `history.json` | One row per day for the trend chart | finalize.py |

## Safeguards

- **Bad data never replaces good data.** The agent validates before pushing; `promote-data.yml`
  validates again against the live data; `deploy.yml` validates a third time. Any failure means
  nothing changes on the site.
- **The agent can only touch `data/`.** Its updates arrive on a `claude/data-*` branch, and the
  gate rejects any change outside `data/*.json`. `deploy.yml` also refuses agent commits that touch
  other files.
- **Hallucination checks.** The roster, schedule, scores and standings come from ESPN's feeds, not
  the model. Players named in news and notes must exist on the roster. Every cited link must be on
  an approved site, and the gate checks that each link exists. Odds must agree internally (the seed
  distribution sums to 100 and matches the headline numbers). Timestamps can't be in the future.
  History rows can't be rewritten.
- **Stale data is labeled.** Each section shows "Not updated since …" when it's older than its
  limit in `meta.json`. A banner appears if the last successful refresh is more than 14 hours old,
  or if the latest attempt failed.
- **Failed runs.** If research or validation fails, the agent records the failed attempt and keeps
  the last good data. If a run doesn't happen at all, the page's own clock shows it as late.
- **Token use.** Scripts do the bulk work, the agent researches odds only once a day (unless a game
  was just played), and it has a budget of about 8 searches and 10 page reads per run.

## One-time setup (already done)

- **GitHub Pages:** Settings → Pages → Source: GitHub Actions. The site is
  https://cole-newby.github.io/billy-club-cn/ and only `main` may deploy to it.
- **Cloud scheduled task:** "Billy Club CN: data refresh" at
  https://claude.ai/code/routines/trig_01HemBHTSVzb81RcNm6phqHS. It runs on schedule
  `CRON_TZ=America/Chicago 5 8,20 * * *` (8:05 AM and 8:05 PM Central, through daylight saving
  changes) with model Sonnet 5.5, no connectors, and this repository on the Default cloud
  environment. Its prompt says to follow `agent/ROUTINE.md`.
- **Claude's GitHub access:** GitHub is connected to Claude, limited to this repository.
- **Cloud environment network:** Limited, with "Allow package managers" on and every site in
  `agent/allowed-domains.txt` listed in "Allowed domains" (as `site.com` and `*.site.com`). If you
  add a site to `allowed-domains.txt`, add it there too: edit the scheduled task → Cloud
  environment → hover over Default → settings icon.

## Day-to-day operations

- **Change what the agent focuses on:** edit `agent/brief.md` (and `agent/ROUTINE.md` for process
  changes), then commit and push to `main`.
- **Change the design:** edit `index.html` and push to `main`; `deploy.yml` publishes it.
- **Pause or reschedule updates:** go to https://claude.ai/code/routines and open the scheduled task.
- **Run an update now:** use "Run now" on the same page.
- **A refresh failed:** GitHub emails you. Open the repository's Actions tab, look at the failed
  "Promote data refresh" run, and check its `claude/data-*` branch. The live site is unaffected.

### Local preview

```
python -m http.server 8766
# then open http://localhost:8766
python scripts/validate.py                  # check data/
python scripts/fetch_espn.py                # refresh the ESPN-sourced files
```

## Costs

GitHub Pages and GitHub Actions are free for public repositories. The scheduled task uses your
existing Claude subscription's usage, with no API billing. Total extra cost: $0 a month.
