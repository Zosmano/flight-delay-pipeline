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
:root{--bg:#f2f5fa;--panel:#fff;--panel2:#f1f4f9;--ink:#0f1b2d;--ink2:#56637a;--line:#e2e8f1;--accent:#2563eb;--c3:#14a58a;--ok:#12965a;--bad:#d93a2f;
--shadow:0 1px 2px rgba(15,27,45,.05),0 8px 24px -14px rgba(15,27,45,.22);--hero-a:#07152b;--hero-b:#0d2a52;--hero-c:#134a86;--gold:#ffb547;
--f:"Inter",system-ui,-apple-system,"Segoe UI",sans-serif;--fm:"JetBrains Mono",ui-monospace,Consolas,monospace}
@media (prefers-color-scheme:dark){:root{--bg:#08101c;--panel:#101a2a;--panel2:#16223a;--ink:#e8eef7;--ink2:#a0b1c8;--line:#1f2d45;--accent:#5b93f5;--c3:#2cc8a6;--ok:#3fcf8e;--bad:#ff6b5e;
--shadow:0 1px 2px rgba(0,0,0,.3),0 10px 28px -14px rgba(0,0,0,.6);--hero-a:#040a14;--hero-b:#0a1d3a;--hero-c:#0f3566;color-scheme:dark}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.6 var(--f)}
.wrap{max-width:1080px;margin:0 auto;padding:24px max(16px,env(safe-area-inset-left,0px)) 64px max(16px,env(safe-area-inset-right,0px))}
header{position:relative;overflow:hidden;color:#fff;border-radius:20px;padding:28px 26px 24px;margin-bottom:28px;box-shadow:0 18px 40px -22px rgba(7,21,43,.6);
 background:radial-gradient(700px 300px at 90% -20%,rgba(255,181,71,.28),transparent 60%),radial-gradient(600px 360px at 0% 130%,rgba(56,132,255,.35),transparent 60%),
 linear-gradient(135deg,var(--hero-a),var(--hero-b) 55%,var(--hero-c))}
.kicker{display:inline-flex;align-items:center;gap:8px;font:600 12px/1.4 var(--fm);letter-spacing:.1em;text-transform:uppercase;color:var(--gold)}
.kicker::before{content:"";width:8px;height:8px;border-radius:50%;background:var(--gold);box-shadow:0 0 0 4px rgba(255,181,71,.2)}
h1{font-size:clamp(28px,4.4vw,42px);line-height:1.1;margin:10px 0 12px;letter-spacing:-.02em;font-weight:800;text-wrap:balance}
.meta{display:flex;flex-wrap:wrap;gap:8px;font-size:13.5px;color:rgba(255,255,255,.8)}
header .meta span{background:rgba(255,255,255,.08);border:1px solid rgba(255,255,255,.14);padding:3px 11px;border-radius:999px}
header .meta b{color:#fff}header a{color:#9cc3ff}p.meta{margin:12px 0 0}
.status{display:inline-block;padding:3px 11px;border-radius:999px;font-weight:600;font-size:13px}
.status.ok{background:rgba(63,207,142,.16)!important;border-color:rgba(63,207,142,.4)!important;color:#7ff0b8}.status.bad{background:rgba(255,107,94,.16)!important;color:#ffb0a8}
h2{display:flex;align-items:center;gap:10px;font-size:22px;margin:40px 0 12px;letter-spacing:-.01em}
h2::before{content:"";width:5px;height:22px;border-radius:3px;background:linear-gradient(var(--accent),var(--c3))}
p,li{max-width:76ch}a{color:var(--accent)}code{font:13px var(--fm);background:var(--panel2);border:1px solid var(--line);padding:1px 5px;border-radius:5px}
.tbl{overflow-x:auto;margin:12px 0;background:var(--panel);border:1px solid var(--line);border-radius:14px;box-shadow:var(--shadow)}
table{border-collapse:collapse;font-size:14px;min-width:100%}
th,td{padding:8px 12px;border-bottom:1px solid var(--line);text-align:left;vertical-align:top}
th{color:var(--ink2);font-weight:700;font-size:11.5px;letter-spacing:.05em;text-transform:uppercase;white-space:nowrap;background:var(--panel2)}
tr:last-child td{border-bottom:0}
img{max-width:100%;height:auto;border-radius:10px;background:#fcfcfb}
.figs{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,460px),1fr));gap:18px}
figure{margin:0;background:var(--panel);border:1px solid var(--line);border-radius:16px;padding:14px;box-shadow:var(--shadow)}
figcaption{font-size:14px;font-weight:600;color:var(--ink2);margin-top:10px}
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
<link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;600;700;800&family=JetBrains+Mono:wght@600&display=swap" rel="stylesheet">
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
  <p class="meta" style="display:block"><a href="./">&larr; Interactive analysis</a> · Refreshed {now:%B %d, %Y} by GitHub Actions ·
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
