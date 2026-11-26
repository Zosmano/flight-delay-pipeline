"""Build the public results page from the latest run: site/index.html plus the figures and tables.

The page is the run report rendered as HTML, with the seven charts shown inline, the period
the data covers and when it was refreshed. GitHub Actions publishes the folder to GitHub Pages.
"""
import html
import json
import shutil
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import markdown

from .config import ROOT, period_label

FIGURES = [("01_carrier_on_time.png", "On-time arrival rate by carrier"),
           ("02_on_time_heatmap.png", "On-time rate by carrier and month"),
           ("03_delay_causes.png", "What delay minutes are attributed to"),
           ("04_delay_by_hour.png", "How delays build through the day"),
           ("05_airports.png", "Departure performance by airport"),
           ("06_cancellations.png", "Cancellations by reason and month"),
           ("07_simpsons_paradox.png", "Overall ranking vs like-for-like comparison")]
REPO = "https://github.com/Zosmano/flight-delay-pipeline"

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
    con.close()
    period = period_label(months, cfg["load"]["year"], sep="–")
    ok = record.get("status") == "success"
    rec = record.get("reconciliation") or {}

    body = (out / "run_report.md").read_text(encoding="utf-8").split("\n", 1)[1]  # drop the "# Run report" title
    report_html = markdown.markdown(body, extensions=["tables"])
    report_html = report_html.replace("<table>", '<div class="tbl"><table>').replace("</table>", "</table></div>")
    figs = "".join(f'<figure><a href="figures/{f}"><img src="figures/{f}" alt="{html.escape(c)}" loading="lazy"></a>'
                   f"<figcaption>{html.escape(c)}</figcaption></figure>"
                   for f, c in FIGURES if (dest / "figures" / f).exists())
    now = datetime.now(timezone.utc)
    page = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>U.S. Flight Delays, {period}</title>
<meta name="description" content="Monthly automated report on {flights:,} U.S. flights: on-time performance, delay causes and a Simpson's paradox test, reconciled with DOT's published figures.">
<style>{CSS}</style></head><body><div class="wrap">
<header>
  <div class="kicker">Automated monthly pipeline · BTS on-time data</div>
  <h1>U.S. flight delays, {period}</h1>
  <div class="meta">
    <span><b>{flights:,}</b> flights</span>
    <span>Data through <b>{period.split(' ')[0].split(chr(8211))[-1]} {cfg['load']['year']}</b></span>
    <span>DOT figures reproduced: <b>{rec.get('matched', 0)} of {rec.get('published', 0)}</b></span>
    <span class="status {'ok' if ok else 'bad'}">{html.escape(record.get('status', 'unknown'))}</span>
  </div>
  <p class="meta">Refreshed {now:%B %d, %Y} by GitHub Actions. <a href="{REPO}">Code and method</a> ·
  <a href="{REPO}/actions">Run history</a> · <a href="tables/bi_extract_month_carrier_airport.csv">BI extract (CSV)</a></p>
</header>
<h2>Charts</h2>
<div class="figs">{figs}</div>
{report_html}
<footer>Source: U.S. Department of Transportation, Bureau of Transportation Statistics, Airline On-Time Performance
Data, and DOT's Air Travel Consumer Report (public domain). Built by Osman Zakaria, PMP.</footer>
</div></body></html>
"""
    (dest / "index.html").write_text(page, encoding="utf-8")
    (dest / ".nojekyll").write_text("", encoding="utf-8")
    return dest
