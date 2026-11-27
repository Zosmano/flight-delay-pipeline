"""Build the public site from the latest run.

site/index.html  the interactive analysis: every flight in the database, pre-aggregated to
                 month x carrier x airport (and month x carrier x departure hour), embedded in the
                 page so visitors can filter and recompute in the browser. It includes a like-for-like
                 carrier comparison (the Simpson's paradox test) for any pair of carriers and airports.
site/report.html the run report rendered as HTML, with the seven charts.
plus the figures and tables. GitHub Actions publishes the folder to GitHub Pages.
"""
import html
import json
import shutil
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import markdown
import pandas as pd

from .config import ROOT, period_label

FIGURES = [("01_carrier_on_time.png", "On-time arrival rate by carrier"),
           ("02_on_time_heatmap.png", "On-time rate by carrier and month"),
           ("03_delay_causes.png", "What delay minutes are attributed to"),
           ("04_delay_by_hour.png", "How delays build through the day"),
           ("05_airports.png", "Departure performance by airport"),
           ("06_cancellations.png", "Cancellations by reason and month"),
           ("07_simpsons_paradox.png", "Overall ranking vs like-for-like comparison")]
REPO = "https://github.com/Zosmano/flight-delay-pipeline"
TEMPLATE = Path(__file__).with_name("app_template.html")

CSS = """
:root{--bg:#f7f7f5;--panel:#fff;--ink:#16181d;--ink2:#4c5059;--line:#e3e3df;--accent:#2a78d6;--ok:#1b7f4b;--bad:#b3261e;
--f:"Inter",system-ui,-apple-system,"Segoe UI",sans-serif;--fm:"JetBrains Mono",ui-monospace,Consolas,monospace}
@media (prefers-color-scheme:dark){:root{--bg:#111318;--panel:#191c22;--ink:#e8e9ec;--ink2:#a5a9b3;--line:#2b2f37;--accent:#6aa6ec;--ok:#4cc38a;--bad:#ff7a6e;color-scheme:dark}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.6 var(--f)}
.wrap{max-width:1040px;margin:0 auto;padding:32px max(16px,env(safe-area-inset-left,0px)) 64px max(16px,env(safe-area-inset-right,0px))}
header{border-bottom:1px solid var(--line);padding-bottom:20px;margin-bottom:24px}
.kicker{font:600 12px/1.4 var(--fm);letter-spacing:.08em;text-transform:uppercase;color:var(--accent)}
h1{font-size:clamp(26px,4vw,38px);line-height:1.15;margin:8px 0 10px;text-wrap:balance}
.meta{display:flex;flex-wrap:wrap;gap:8px 18px;color:var(--ink2);font-size:14px}.meta b{color:var(--ink)}
.status{display:inline-block;padding:2px 10px;border-radius:999px;font-weight:600;font-size:13px;border:1px solid currentColor}
.status.ok{color:var(--ok)}.status.bad{color:var(--bad)}
h2{font-size:22px;margin:40px 0 10px;padding-top:12px;border-top:1px solid var(--line)}
p,li{max-width:76ch}a{color:var(--accent)}code{font:13px var(--fm);background:var(--panel);border:1px solid var(--line);padding:1px 5px;border-radius:4px}
.tbl{overflow-x:auto;margin:12px 0}table{border-collapse:collapse;font-size:14px;min-width:100%}
th,td{padding:7px 10px;border-bottom:1px solid var(--line);text-align:left;vertical-align:top}th{color:var(--ink2);font-weight:600;white-space:nowrap}
img{max-width:100%;height:auto;border:1px solid var(--line);border-radius:8px;background:#fcfcfb}
.figs{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,460px),1fr));gap:18px}
figure{margin:0;background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:12px}
figcaption{font-size:14px;color:var(--ink2);margin-top:8px}
footer{margin-top:48px;border-top:1px solid var(--line);padding-top:16px;color:var(--ink2);font-size:13px}
"""

# "NOT INDEXED" makes SQLite read the table straight through; through the (MONTH, carrier) index it fetches
# 5 million rows one by one, which takes many minutes. Derived fields match sql/00_views.sql.
SQL_ORIGIN = """
SELECT MONTH, OP_UNIQUE_CARRIER, ORIGIN, COUNT(*), SUM(ON_TIME), SUM(CANCELLED), SUM(DIVERTED),
       SUM(CASE WHEN OPERATED = 1 AND ARR_DELAY >= 180 THEN 1 ELSE 0 END),
       ROUND(SUM(COALESCE(CARRIER_DELAY, 0))), ROUND(SUM(COALESCE(LATE_AIRCRAFT_DELAY, 0))),
       ROUND(SUM(COALESCE(NAS_DELAY, 0))), ROUND(SUM(COALESCE(WEATHER_DELAY, 0))), ROUND(SUM(COALESCE(SECURITY_DELAY, 0)))
FROM flights NOT INDEXED GROUP BY 1, 2, 3"""
SQL_DEST = "SELECT MONTH, OP_UNIQUE_CARRIER, DEST, COUNT(*), SUM(ON_TIME) FROM flights NOT INDEXED GROUP BY 1, 2, 3"
SQL_HOUR = """
SELECT MONTH, OP_UNIQUE_CARRIER, MIN(CAST(CRS_DEP_TIME / 100 AS INTEGER), 23) AS h, COUNT(*), SUM(ON_TIME),
       ROUND(SUM(ARR_DELAY)), ROUND(SUM(COALESCE(LATE_AIRCRAFT_DELAY, 0))), ROUND(SUM(COALESCE(CARRIER_DELAY, 0))),
       ROUND(SUM(COALESCE(NAS_DELAY, 0))), ROUND(SUM(COALESCE(WEATHER_DELAY, 0)))
FROM flights NOT INDEXED WHERE OPERATED = 1 GROUP BY 1, 2, 3"""
SQL_CANCEL = """
SELECT MONTH, OP_UNIQUE_CARRIER, ORIGIN, CANCELLATION_CODE, COUNT(*)
FROM flights NOT INDEXED WHERE CANCELLED = 1 GROUP BY 1, 2, 3, 4"""


def _num(v):
    return int(v) if v is not None and float(v).is_integer() else (round(float(v), 1) if v is not None else 0)


def payload(cfg, con, record, months, flights, period):
    """Everything the interactive page needs, as compact arrays (carrier and airport by index)."""
    names = dict(cfg.get("carrier_names", {}))
    for (code,) in con.execute("SELECT DISTINCT OP_UNIQUE_CARRIER FROM flights"):
        names.setdefault(code, cfg.get("carriers", {}).get(code, code).title())
    codes = sorted(names, key=lambda c: names[c])
    ci = {c: i for i, c in enumerate(codes)}

    origin = con.execute(SQL_ORIGIN).fetchall()
    dest = con.execute(SQL_DEST).fetchall()
    hour = con.execute(SQL_HOUR).fetchall()
    cancel = con.execute(SQL_CANCEL).fetchall()
    used = sorted({r[2] for r in origin} | {r[2] for r in dest} | {r[2] for r in cancel})
    look = dict(con.execute("SELECT Code, Description FROM lkp_airports"))
    ai = {a: i for i, a in enumerate(used)}
    airports = []
    for a in used:
        city, _, name = (look.get(a) or a).partition(": ")
        airports.append([a, city, name])
    reasons = dict(con.execute("SELECT Code, Description FROM lkp_cancellation"))

    out = Path(cfg["paths"]["outputs"])
    recon = []
    rpath = out / "reconciliation_vs_dot.csv"
    if rpath.exists():
        r = pd.read_csv(rpath)
        for x in r.itertuples():
            recon.append([int(x.month), x.carrier, str(x.carrier_name).title() if x.carrier != "ALL" else "All carriers",
                          int(x.scheduled_flights), float(x.published_on_time_pct), float(x.computed_on_time_pct),
                          float(x.difference_pts), bool(x.match), str(x.source_report)])
    reconciled = {x[0] for x in recon}
    p = cfg.get("paradox", {})
    year = cfg["load"]["year"]
    last = max(months)
    return {
        "meta": {"year": year, "months": sorted(months), "period": period, "flights": flights,
                 "run_id": record.get("run_id", ""), "status": record.get("status", "unknown"),
                 "started": record.get("started_utc", ""),
                 "refreshed": datetime.now(timezone.utc).strftime("%B %d, %Y").replace(" 0", " "),
                 "data_through": datetime(year, last, 1).strftime("%B %Y"),
                 "recon": record.get("reconciliation") or {},
                 "unreconciled": [m for m in sorted(months) if m not in reconciled],
                 "repo": REPO},
        "carriers": [[c, names[c]] for c in codes],
        "airports": airports,
        "reasons": reasons,
        "O": [[r[0], ci[r[1]], ai[r[2]], *map(_num, r[3:])] for r in origin],
        "D": [[r[0], ci[r[1]], ai[r[2]], r[3], r[4]] for r in dest],
        "H": [[r[0], ci[r[1]], int(r[2]), *map(_num, r[3:])] for r in hour],
        "X": [[r[0], ci[r[1]], ai[r[2]], r[3], r[4]] for r in cancel],
        "dq": record.get("quality", []),
        "files": (record.get("load") or {}).get("files", []),
        "recon": recon,
        "pair": {"a": p.get("carrier_a", "OO"), "b": p.get("carrier_b", "WN"),
                 "airports": p.get("airports", ["OAK", "SFO", "SJC"]), "min": p.get("min_flights_per_carrier", 30)},
    }


def report_page(dest, out, record, flights, period, cfg):
    ok = record.get("status") == "success"
    rec = record.get("reconciliation") or {}
    body = (out / "run_report.md").read_text(encoding="utf-8").split("\n", 1)[1]  # drop the "# Run report" title
    report_html = markdown.markdown(body, extensions=["tables"])
    report_html = report_html.replace("<table>", '<div class="tbl"><table>').replace("</table>", "</table></div>")
    figs = "".join(f'<figure><a href="figures/{f}"><img src="figures/{f}" alt="{html.escape(c)}" loading="lazy"></a>'
                   f"<figcaption>{html.escape(c)}</figcaption></figure>"
                   for f, c in FIGURES if (dest / "figures" / f).exists())
    now = datetime.now(timezone.utc)
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Run Report, U.S. Flight Delays {period}</title>
<meta name="description" content="Monthly automated report on {flights:,} U.S. flights: on-time performance, delay causes and a Simpson's paradox test, reconciled with DOT's published figures.">
<style>{CSS}</style></head><body><div class="wrap">
<header>
  <div class="kicker">Run report · automated monthly pipeline</div>
  <h1>U.S. flight delays, {period}</h1>
  <div class="meta">
    <span><b>{flights:,}</b> flights</span>
    <span>Data through <b>{period.split(' ')[0].split(chr(8211))[-1]} {cfg['load']['year']}</b></span>
    <span>DOT figures reproduced: <b>{rec.get('matched', 0)} of {rec.get('published', 0)}</b></span>
    <span class="status {'ok' if ok else 'bad'}">{html.escape(record.get('status', 'unknown'))}</span>
  </div>
  <p class="meta"><a href="./">&larr; Interactive analysis</a> · Refreshed {now:%B %d, %Y} by GitHub Actions ·
  <a href="{REPO}">Code and method</a> · <a href="{REPO}/actions">Run history</a> ·
  <a href="tables/bi_extract_month_carrier_airport.csv">BI extract (CSV)</a></p>
</header>
<h2>Charts</h2>
<div class="figs">{figs}</div>
{report_html}
<footer>Source: U.S. Department of Transportation, Bureau of Transportation Statistics, Airline On-Time Performance
Data, and DOT's Air Travel Consumer Report (public domain). Built by Osman Zakaria, PMP.</footer>
</div></body></html>
"""


def build(cfg, dest=None):
    out = Path(cfg["paths"]["outputs"])
    dest = Path(dest or ROOT / "site")
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(out, dest, ignore=shutil.ignore_patterns("runs"))

    runs = sorted((out / "runs").glob("*.json"))
    record = json.loads(runs[-1].read_text(encoding="utf-8")) if runs else {}
    con = sqlite3.connect(cfg["paths"]["database"])
    months = [m for (m,) in con.execute("SELECT DISTINCT MONTH FROM flights")]
    flights = con.execute("SELECT COUNT(*) FROM flights").fetchone()[0]
    period = period_label(months, cfg["load"]["year"], sep="–")
    data = payload(cfg, con, record, months, flights, period)
    con.close()

    (dest / "report.html").write_text(report_page(dest, out, record, flights, period, cfg), encoding="utf-8")
    blob = json.dumps(data, separators=(",", ":"), ensure_ascii=False).replace("</", "<\\/")
    page = (TEMPLATE.read_text(encoding="utf-8")
            .replace("__PERIOD__", html.escape(period)).replace("__FLIGHTS__", f"{flights:,}")
            .replace("/*__DATA__*/null", blob))
    (dest / "index.html").write_text(page, encoding="utf-8")
    (dest / ".nojekyll").write_text("", encoding="utf-8")
    return dest
