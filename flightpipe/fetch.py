"""Fetch: download every published month of the configured year from BTS, plus the lookups.

BTS publishes each month as a zip of all 109 fields, about two months after it ends. This step
downloads the months not yet on disk (or revised since: BTS reissues months), keeps the 25
columns the pipeline uses under the names of the BTS table download, and writes one CSV per month
to raw_dir. The load step then treats them like any other monthly file.

DOT's Air Travel Consumer Report is not fetched: its site refuses automated downloads, so each
month's PDF is added to reference/atcr by hand. Months without a report on file are loaded and
charted but not reconciled.
"""
import io
import json
import logging
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

import pandas as pd

from .config import FLIGHT_COLS

log = logging.getLogger("flightpipe.fetch")

UA = {"User-Agent": "flightpipe/1.0 (monthly reporting pipeline; github.com/Zosmano/flight-delay-pipeline)"}
PREZIP = ("https://transtats.bts.gov/PREZIP/"
          "On_Time_Reporting_Carrier_On_Time_Performance_1987_present_{year}_{month}.zip")
LOOKUP = "https://www.transtats.bts.gov/Download_Lookup.asp?Y11x72={code}"
LOOKUP_CODES = {"L_UNIQUE_CARRIERS.csv": "Y_haVdhR_PNeeVRef", "L_AIRPORT.csv": "Y_NVecbeg",
                "L_CANCELLATION.csv": "Y_PNaPRYYNgVba"}
# BTS zip column -> the name the table download (and so the pipeline) uses
PREZIP_COLS = {
    "Year": "YEAR", "Month": "MONTH", "FlightDate": "FL_DATE", "Reporting_Airline": "OP_UNIQUE_CARRIER",
    "Tail_Number": "TAIL_NUM", "Origin": "ORIGIN", "OriginCityName": "ORIGIN_CITY_NAME",
    "OriginState": "ORIGIN_STATE_ABR", "Dest": "DEST", "CRSDepTime": "CRS_DEP_TIME", "DepTime": "DEP_TIME",
    "DepDelay": "DEP_DELAY", "CRSArrTime": "CRS_ARR_TIME", "ArrTime": "ARR_TIME", "ArrDelay": "ARR_DELAY",
    "ArrDel15": "ARR_DEL15", "Cancelled": "CANCELLED", "CancellationCode": "CANCELLATION_CODE",
    "Diverted": "DIVERTED", "Distance": "DISTANCE", "CarrierDelay": "CARRIER_DELAY",
    "WeatherDelay": "WEATHER_DELAY", "NASDelay": "NAS_DELAY", "SecurityDelay": "SECURITY_DELAY",
    "LateAircraftDelay": "LATE_AIRCRAFT_DELAY",
}
assert sorted(PREZIP_COLS.values()) == sorted(FLIGHT_COLS), "PREZIP_COLS must cover FLIGHT_COLS exactly"


def _open(url, method="GET", timeout=120):
    return urllib.request.urlopen(urllib.request.Request(url, headers=UA, method=method), timeout=timeout)


def remote_version(url):
    """(size, last-modified) of a published file, or None if BTS hasn't published it."""
    try:
        with _open(url, "HEAD", timeout=60) as r:
            return r.headers.get("Content-Length"), r.headers.get("Last-Modified")
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise


def convert(zip_bytes, out_path):
    """Extract the month's CSV from a BTS zip, keep the pipeline's columns, write it as CSV."""
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as z:
        name = next(n for n in z.namelist() if n.lower().endswith(".csv"))
        with z.open(name) as fh:
            df = pd.read_csv(fh, usecols=list(PREZIP_COLS), dtype=str, keep_default_na=False, encoding="latin-1")
    df = df.rename(columns=PREZIP_COLS)[FLIGHT_COLS]
    tmp = out_path.with_suffix(".part")
    df.to_csv(tmp, index=False)
    tmp.replace(out_path)
    return len(df)


def run(cfg):
    raw = Path(cfg["paths"]["raw_dir"])
    raw.mkdir(parents=True, exist_ok=True)
    year = int(cfg["load"]["year"])
    from .load import discover
    by_hand = [f.name for f in discover(raw)[0] if not f.name.startswith("bts_ontime_")]
    if by_hand:
        raise RuntimeError(f"{raw} already holds hand-downloaded months ({', '.join(by_hand[:3])}). Fetching here "
                           "would load the same flights twice: point FLIGHTPIPE_RAW_DIR at an empty folder instead.")
    state_file = raw / "fetch_state.json"
    state = json.loads(state_file.read_text(encoding="utf-8")) if state_file.exists() else {}
    result = {"downloaded": [], "unchanged": [], "not_published": []}

    for fname, code in LOOKUP_CODES.items():
        with _open(LOOKUP.format(code=code)) as r:
            (raw / fname).write_bytes(r.read())
    log.info("lookups refreshed: %s", ", ".join(LOOKUP_CODES))

    for month in range(1, 13):
        url = PREZIP.format(year=year, month=month)
        version = remote_version(url)
        key = f"{year}-{month:02d}"
        if version is None:
            result["not_published"].append(key)
            continue
        out = raw / f"bts_ontime_{year}_{month:02d}.csv"
        if out.exists() and state.get(key) == list(version):
            result["unchanged"].append(key)
            continue
        with _open(url, timeout=600) as r:
            data = r.read()
        rows = convert(data, out)
        state[key] = list(version)
        state_file.write_text(json.dumps(state, indent=2), encoding="utf-8")
        log.info("fetched %s: %s flights", key, f"{rows:,}")
        result["downloaded"].append(key)

    have = result["downloaded"] + result["unchanged"]
    if not have:
        raise RuntimeError(f"BTS has published no {year} months yet; check [load] year in pipeline.toml")
    log.info("BTS months on disk: %s to %s (%d downloaded this run); not yet published: %s",
             min(have), max(have), len(result["downloaded"]), ", ".join(result["not_published"]) or "none")
    return result
