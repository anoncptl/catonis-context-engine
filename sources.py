"""
Structured sources for the Context Engine. Python standard library only.

Every source fails soft: gather() never raises. Each source records a status
(working or failed, with a short reason) that the page shows in its health table.

Sources (all free):
  fred        FRED (St. Louis Fed): index closes, yields, real yield, breakeven, credit spread,
              oil, VIX, VXN, PCE inflation. FRED_API_KEY recommended (free).
  treasury    US Treasury daily par yield curve. Same-day official yields (FRED lags a day).
  bls         BLS API: CPI, core CPI, PPI, unemployment, payrolls. BLS_API_KEY optional (free).
  calendar    Official release dates: BLS schedule (with times), FRED release dates (BEA and others,
              needs FRED_API_KEY), and the Fed's FOMC meeting calendar.
  consensus   Unofficial weekly calendar with consensus forecasts (backup only, labelled unofficial).
  edgar       SEC EDGAR: recent 8-K filings from the ten largest Nasdaq-100 companies.
  odds        Fed decision odds from Kalshi and Polymarket public data.
  gdelt       GDELT: global and geopolitical news (titles only, unverified).
  headlines   Google News RSS searches since the last US close (titles only, unverified).
  fed         Federal Reserve press releases and speeches (official).
  cboe_idx    Cboe index history files: VIX, VXN, VVIX, SKEW, VIX9D, COR1M where published.
  world       FRED copies of global series: currencies, policy rates, foreign bond yields, credit, energy,
              liquidity, financial conditions, claims, retail sales, output, GDP and public debt.
  ecb         European Central Bank data portal: reference exchange rates and the euro area yield curve.
  fiscal      US Treasury Fiscal Data: total public debt, updated every business day.
  central_banks  Official news feeds of the ECB, the Bank of England and the Bank of Japan.

A failed source can be filled from an earlier saved run (recover). Such data keeps its own dates and is
named as a saved copy in the health table and in the prompt.
"""
import csv, http.client, io, json, math, os, re, time, urllib.error, urllib.parse, urllib.request
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
from datetime import date, datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import quote_plus
from zoneinfo import ZoneInfo

import scoring
from facts import similar

VIENNA = ZoneInfo("Europe/Vienna")
NEW_YORK = ZoneInfo("America/New_York")
BROWSER_UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
              "Chrome/124.0 Safari/537.36 personal-research-script")


def contact_ua():
    """SEC and BLS ask automated clients to identify themselves with a contact email."""
    email = os.environ.get("CONTACT_EMAIL", "").strip() or "no-email-set@example.com"
    return "ContextEngine personal research %s" % email


RETRY_CODES = (429, 500, 502, 503, 504)
HOST_FAILURES, GATHER_SECONDS = 4, 7 * 60  # stop asking a dead host, and stop gathering, before the job runs out of time
_net = {"failures": {}, "deadline": None}


def _retry_wait(error, attempt):
    """Seconds to wait before the next try: at least what the server asks for."""
    headers = getattr(error, "headers", None)
    return max(2 * (attempt + 1), (_num(headers.get("Retry-After")) if headers else None) or 0)


def _get(url, timeout=30, ua=None, data=None, headers=None, retries=1):
    """Fetch a text. A temporary failure is retried once; a host that keeps failing is skipped for the rest of the run."""
    h = {"User-Agent": ua or BROWSER_UA, "Accept": "*/*"}
    h.update(headers or {})
    host = urllib.parse.urlsplit(url).netloc
    if _net["failures"].get(host, 0) >= HOST_FAILURES:
        raise RuntimeError("%s skipped after %d failures in this run" % (host, HOST_FAILURES))
    for attempt in range(retries + 1):
        left = _net["deadline"] - time.monotonic() if _net["deadline"] else timeout
        if left < 1:
            raise RuntimeError("no time left for more sources in this run")
        req = urllib.request.Request(url, headers=h, data=data, method="POST" if data else "GET")
        try:
            with urllib.request.urlopen(req, timeout=min(timeout, left)) as r:
                text = r.read().decode("utf-8", errors="replace")
            _net["failures"].pop(host, None)
            return text
        except Exception as e:
            temporary = (e.code in RETRY_CODES if isinstance(e, urllib.error.HTTPError)
                         else isinstance(e, (OSError, http.client.HTTPException)))
            wait = _retry_wait(e, attempt)
            if temporary and attempt < retries and wait <= 20:
                time.sleep(wait)
                continue
            if temporary:
                _net["failures"][host] = _net["failures"].get(host, 0) + 1
            raise


def _num(v):
    try:
        x = float(str(v).replace(",", ""))
        return x if math.isfinite(x) else None
    except (TypeError, ValueError):
        return None


# =====================================================================
# FRED
# =====================================================================
# series id -> (description, change kind, unit). pct = % change, bp = basis-point change
SERIES = {
    "NASDAQ100": ("Nasdaq-100 index close", "pct", "index"),
    "SP500": ("S&P 500 index close", "pct", "index"),
    "VIXCLS": ("VIX close", "pct", "index"),
    "VXNCLS": ("VXN (Nasdaq-100 volatility) close", "pct", "index"),
    "DGS10": ("10-year Treasury yield", "bp", "%"),
    "DGS2": ("2-year Treasury yield", "bp", "%"),
    "T10Y2Y": ("10y minus 2y spread", "bp", "pct pts"),
    "DFII10": ("10-year real yield (TIPS)", "bp", "%"),
    "T10YIE": ("10-year breakeven inflation", "bp", "%"),
    "BAMLH0A0HYM2": ("High-yield credit spread (OAS)", "bp", "pct pts"),
    "DCOILWTICO": ("WTI crude oil", "pct", "$/bbl"),
    "DCOILBRENTEU": ("Brent crude oil", "pct", "$/bbl"),
}
MONTHLY_SERIES = {  # BEA's PCE inflation, distributed by FRED
    "PCEPI": ("PCE price index", "PCE inflation"),
    "PCEPILFE": ("Core PCE price index (ex food and energy)", "Core PCE inflation"),
}


def _iso_day(value):
    try:
        return date.fromisoformat(value).isoformat() == value
    except (ValueError, TypeError):
        return False


def fred_series(sid, start):
    """[(date, float)] from start. Missing values ('.') are skipped."""
    key = os.environ.get("FRED_API_KEY")
    if key:
        url = ("https://api.stlouisfed.org/fred/series/observations?series_id=%s&api_key=%s"
               "&file_type=json&observation_start=%s" % (sid, key, start))
        rows = [(o["date"], o["value"]) for o in json.loads(_get(url))["observations"]]
    else:
        url = "https://fred.stlouisfed.org/graph/fredgraph.csv?id=%s&cosd=%s" % (sid, start)
        rows = [(r[0], r[1]) for r in list(csv.reader(io.StringIO(_get(url))))[1:] if len(r) >= 2]
    out = {}
    for d, v in rows:
        x = _num(v)
        if not _iso_day(d) or x is None or abs(x) >= 1e30:
            continue
        if sid in ("NASDAQ100", "SP500", "VIXCLS", "VXNCLS") and x <= 0:
            continue
        if d in out and out[d] != x:
            raise ValueError("conflicting observations for %s on %s" % (sid, d))
        out[d] = x
    return sorted(out.items())


def _periods(earlier, later, every):
    """How many sessions, weeks, months or quarters lie between two dates of a series. 1 means consecutive."""
    if every == "weekly":
        return math.ceil((date.fromisoformat(later) - date.fromisoformat(earlier)).days / 7)
    if every in ("monthly", "quarterly"):
        return math.ceil(_month_gap(later, earlier) / (3 if every == "quarterly" else 1))
    return scoring.sessions_between(earlier, later) if every else 1


def with_changes(rows, kind, every=None):
    """Changes since the previous row, computed in code so the model never does the arithmetic.

    every="session": a US exchange close. Without the close of the session before there is no change.
    Otherwise, if a day, week or month is missing between the rows, "chg_from" names the day the change is counted from."""
    out = []
    for i, (d, v) in enumerate(rows):
        item = {"date": d, "value": round(v, 4)}
        gap = _periods(rows[i - 1][0], d, every) if i > 0 else 1
        if i > 0 and (every != "session" or (gap == 1 and scoring.is_session(date.fromisoformat(d))
                                             and scoring.is_session(date.fromisoformat(rows[i - 1][0])))):
            prev = rows[i - 1][1]
            if gap > 1 and kind:
                item["chg_from"] = rows[i - 1][0]
            if kind == "pct" and prev:
                item["chg_pct"] = round((v / prev - 1) * 100, 2)
            elif kind == "bp":
                item["chg_bp"] = round((v - prev) * 100, 1)
            elif kind == "abs":
                item["chg"] = round(v - prev, 4)
        out.append(item)
    return out


EXCHANGE_CLOSES = ("NASDAQ100", "SP500", "VIXCLS", "VXNCLS")


def _every(sid):
    return "session" if sid in EXCHANGE_CLOSES else "daily"


def _month_gap(a, b):
    return (int(a[:4]) - int(b[:4])) * 12 + int(a[5:7]) - int(b[5:7])


def fred_block(today):
    data, errs = {}, []
    start = (today - timedelta(days=24)).isoformat()
    for sid, (desc, kind, unit) in SERIES.items():
        try:
            rows = fred_series(sid, start)[-10:]
            if rows:
                data[sid] = {"description": desc, "unit": unit, "observations": with_changes(rows, kind, _every(sid))}
        except Exception as e:
            errs.append("%s: %s" % (sid, e))
    monthly = {}
    mstart = (today - timedelta(days=500)).isoformat()
    for sid, (desc, label) in MONTHLY_SERIES.items():
        try:
            rows = fred_series(sid, mstart)
            if len(rows) >= 13:
                last, prev, yago = rows[-1], rows[-2], rows[-13]
                if _month_gap(last[0], prev[0]) != 1 or _month_gap(last[0], yago[0]) != 12:
                    raise ValueError("gap in monthly observations")
                monthly[sid] = {"description": desc, "label": label, "month": last[0][:7],
                                "mom_pct": round((last[1] / prev[1] - 1) * 100, 2),
                                "yoy_pct": round((last[1] / yago[1] - 1) * 100, 2)}
        except Exception as e:
            errs.append("%s: %s" % (sid, e))
    return data, monthly, errs


def use_history(data, sid, history):
    """The separate history request can succeed even when the daily quotes failed."""
    if not history:
        return
    block = data.get("fred") or {}
    observations = block.get(sid, {}).get("observations") or []
    if observations and observations[-1]["date"] >= max(history):
        return
    description, kind, unit = SERIES[sid]
    block[sid] = {"description": description, "unit": unit, "observations": with_changes(sorted(history.items())[-10:], kind, _every(sid))}
    data["fred"] = block
    st = data.get("status", {}).get("fred")
    if st:
        st["detail"] += ", %s from price history" % sid


def fred_history(sid, start="2000-01-01"):
    """Long daily history for base rates. Returns {date: value}."""
    return dict(fred_series(sid, start))


# =====================================================================
# Global series: FRED copies, the ECB data portal and US public debt
# =====================================================================
# id -> (description, change kind, unit, group, how often it is published). "daily-late" = daily values released weekly.
WORLD_SERIES = {
    "DTWEXBGS": ("Broad US dollar index", "pct", "index", "Currencies", "daily-late"),
    "DEXUSEU": ("US dollars per euro", "pct", "USD", "Currencies", "daily-late"),
    "DEXJPUS": ("Japanese yen per US dollar", "pct", "JPY", "Currencies", "daily-late"),
    "DEXCHUS": ("Chinese yuan per US dollar", "pct", "CNY", "Currencies", "daily-late"),
    "DEXUSUK": ("US dollars per British pound", "pct", "USD", "Currencies", "daily-late"),
    "DFEDTARU": ("Federal funds target range, upper limit", "bp", "%", "Policy rates", "daily"),
    "DFEDTARL": ("Federal funds target range, lower limit", "bp", "%", "Policy rates", "daily"),
    "ECBDFR": ("ECB deposit facility rate", "bp", "%", "Policy rates", "daily"),
    "SOFR": ("Secured overnight financing rate (SOFR)", "bp", "%", "Policy rates", "daily"),
    "IRLTLT01DEM156N": ("Germany 10-year government yield, monthly average", "bp", "%", "World bonds", "monthly"),
    "IRLTLT01GBM156N": ("UK 10-year government yield, monthly average", "bp", "%", "World bonds", "monthly"),
    "IRLTLT01JPM156N": ("Japan 10-year government yield, monthly average", "bp", "%", "World bonds", "monthly"),
    "NIKKEI225": ("Nikkei 225 index close", "pct", "index", "World equities", "daily"),
    "BAMLC0A0CM": ("Investment-grade credit spread (OAS)", "bp", "pct pts", "Credit", "daily"),
    "DHHNGSP": ("Henry Hub natural gas", "pct", "$/MMBtu", "Commodities", "daily-late"),
    "PCOPPUSDM": ("Copper, monthly average", "pct", "$/tonne", "Commodities", "monthly"),
    "NFCI": ("Chicago Fed financial conditions index (above 0 = tighter than average)", "abs", "index", "Liquidity and conditions", "weekly"),
    "WALCL": ("Federal Reserve total assets", "pct", "$ trillion", "Liquidity and conditions", "weekly"),
    "RRPONTSYD": ("Federal Reserve overnight reverse repo", "abs", "$ billion", "Liquidity and conditions", "daily"),
    "ICSA": ("US initial jobless claims", "abs", "thousand", "Growth and jobs", "weekly"),
    "RSAFS": ("US retail sales", "pct", "$ billion", "Growth and jobs", "monthly"),
    "INDPRO": ("US industrial production", "pct", "index", "Growth and jobs", "monthly"),
    "A191RL1Q225SBEA": ("US real GDP growth, annualised", None, "%", "Growth and jobs", "quarterly"),
    "GFDEGDQ188S": ("US federal debt as a share of GDP", None, "% of GDP", "Fiscal", "quarterly"),
}
WORLD_SCALE = {"WALCL": 1e-6, "ICSA": 1e-3, "RSAFS": 1e-3}
WORLD_WINDOW = {"daily": 24, "daily-late": 30, "weekly": 45, "monthly": 220, "quarterly": 560}


def world(today):
    data, errs = {}, []
    for sid, (desc, kind, unit, group, every) in WORLD_SERIES.items():
        try:
            rows = fred_series(sid, (today - timedelta(days=WORLD_WINDOW[every])).isoformat())[-5:]
            if rows:
                scale = WORLD_SCALE.get(sid, 1)
                data[sid] = {"description": desc, "unit": unit, "group": group, "every": every,
                             "observations": with_changes([(d, v * scale) for d, v in rows], kind, every)}
        except Exception as e:
            errs.append("%s: %s" % (sid, str(e)[:80]))
    if not data:
        raise RuntimeError(errs[0] if errs else "no data")
    return data, errs


ECB_URL = "https://data-api.ecb.europa.eu/service/data/%s?lastNObservations=6&format=csvdata"
ECB_RATES = "EXR/D.USD+JPY+GBP+CNY.EUR.SP00.A"  # units of each currency per euro, set at 16:00 CET
ECB_CURVE = "YC/B.U2.EUR.4F.G_N_A.SV_C_YM.SR_2Y+SR_10Y"


def _ecb_rows(path):
    """{last part of the series that varies: [(date, value)]}"""
    out = {}
    for r in csv.DictReader(io.StringIO(_get(ECB_URL % path))):
        name = next((p for p in (r.get("KEY") or "").split(".") if p in ("USD", "JPY", "GBP", "CNY", "SR_2Y", "SR_10Y")), None)
        value = _num(r.get("OBS_VALUE"))
        if name and value is not None and _iso_day(r.get("TIME_PERIOD")) and (name.startswith("SR_") or value > 0):
            out.setdefault(name, []).append((r["TIME_PERIOD"], value))
    return {k: sorted(v) for k, v in out.items()}


def ecb():
    """Euro reference rates, the dollar crosses that follow from them, and the euro area AAA curve."""
    data, errs = {}, []

    def add(key, desc, unit, group, kind, rows):
        if rows:
            data[key] = {"description": desc, "unit": unit, "group": group, "every": "daily", "observations": with_changes(rows[-5:], kind, "daily")}
    try:
        fx = {k: dict(v) for k, v in _ecb_rows(ECB_RATES).items()}
        usd = fx.get("USD", {})

        def cross(cur, flip=False):
            both = sorted(d for d in usd if fx.get(cur, {}).get(d) and usd[d])
            return [(d, usd[d] / fx[cur][d] if flip else fx[cur][d] / usd[d]) for d in both]
        add("EURUSD", "US dollars per euro", "USD", "Currencies", "pct", sorted(usd.items()))
        add("USDJPY", "Japanese yen per US dollar", "JPY", "Currencies", "pct", cross("JPY"))
        add("GBPUSD", "US dollars per British pound", "USD", "Currencies", "pct", cross("GBP", flip=True))
        add("USDCNY", "Chinese yuan per US dollar", "CNY", "Currencies", "pct", cross("CNY"))
    except Exception as e:
        errs.append("exchange rates: %s" % str(e)[:80])
    try:
        curve = _ecb_rows(ECB_CURVE)
        add("EA2Y", "Euro area 2-year government yield (AAA)", "%", "World bonds", "bp", curve.get("SR_2Y"))
        add("EA10Y", "Euro area 10-year government yield (AAA)", "%", "World bonds", "bp", curve.get("SR_10Y"))
    except Exception as e:
        errs.append("yield curve: %s" % str(e)[:80])
    if not data:
        raise RuntimeError(errs[0] if errs else "no ECB data")
    return data, errs


DEBT_URL = ("https://api.fiscaldata.treasury.gov/services/api/fiscal_service/v2/accounting/od/debt_to_penny"
            "?fields=record_date,tot_pub_debt_out_amt&sort=-record_date&page%5Bsize%5D=30")


def fiscal():
    """Total US public debt and its change over the rows returned (about six weeks)."""
    rows = [(r.get("record_date"), _num(r.get("tot_pub_debt_out_amt"))) for r in json.loads(_get(DEBT_URL)).get("data", [])]
    rows = sorted((d, v) for d, v in rows if _iso_day(d) and v and v > 0)
    if len({d for d, v in rows}) < 2:
        raise RuntimeError("not enough public debt rows for comparison")
    (d0, v0), (d1, v1) = rows[0], rows[-1]
    return {"date": d1, "debt_usd_trillion": round(v1 / 1e12, 3), "compared_with": d0, "change_usd_billion": round((v1 - v0) / 1e9, 1)}


# =====================================================================
# US Treasury daily par yield curve (official, same day)
# =====================================================================
TREASURY_URL = ("https://home.treasury.gov/resource-center/data-chart-center/interest-rates/"
                "daily-treasury-rates.csv/%d/all?type=daily_treasury_yield_curve"
                "&field_tdr_date_value=%d&page&_format=csv")
TREASURY_TENORS = ["3 Mo", "2 Yr", "5 Yr", "10 Yr", "30 Yr"]


def treasury(today):
    rows = []
    for year in (today.year, today.year - 1):
        try:
            text = _get(TREASURY_URL % (year, year))
        except Exception:
            if year == today.year:
                raise
            continue
        for r in csv.DictReader(io.StringIO(text)):
            try:
                d = datetime.strptime(r["Date"], "%m/%d/%Y").date().isoformat()
            except Exception:
                continue
            vals = {t: _num(r.get(t)) for t in TREASURY_TENORS}
            if vals.get("10 Yr") is not None:
                rows.append((d, vals))
        if len(rows) >= 6:
            break
    rows.sort()
    rows = rows[-6:]
    if not rows:
        raise RuntimeError("no rows in Treasury file")
    out = []
    for i, (d, vals) in enumerate(rows):
        item = {"date": d}
        if i > 0 and scoring.sessions_between(rows[i - 1][0], d) > 1:
            item["chg_from"] = rows[i - 1][0]
        for t, v in vals.items():
            if v is None:
                continue
            item[t] = v
            if i > 0 and rows[i - 1][1].get(t) is not None:
                item[t + " chg_bp"] = round((v - rows[i - 1][1][t]) * 100, 1)
        out.append(item)
    return out


# =====================================================================
# BLS API: inflation and jobs prints
# =====================================================================
BLS_SERIES = {
    "CUSR0000SA0": ("CPI, all items (seasonally adjusted)", "index"),
    "CUSR0000SA0L1E": ("Core CPI, ex food and energy (SA)", "index"),
    "WPSFD4": ("PPI final demand (SA)", "index"),
    "WPSFD49116": ("PPI final demand ex food, energy, trade (SA)", "index"),
    "LNS14000000": ("Unemployment rate", "level"),
    "CES0000000001": ("Nonfarm payrolls, thousands", "diff"),
}


def bls(today):
    key = os.environ.get("BLS_API_KEY", "").strip()
    payload = {"seriesid": list(BLS_SERIES), "startyear": str(today.year - 2), "endyear": str(today.year)}
    if key:
        payload["registrationkey"] = key
        url = "https://api.bls.gov/publicAPI/v2/timeseries/data/"
    else:
        url = "https://api.bls.gov/publicAPI/v1/timeseries/data/"
    resp = json.loads(_get(url, ua=contact_ua(), data=json.dumps(payload).encode(),
                           headers={"Content-Type": "application/json"}))
    if resp.get("status") != "REQUEST_SUCCEEDED":
        raise RuntimeError("; ".join(resp.get("message", [])) or resp.get("status", "BLS error"))
    out = {}
    for s in resp["Results"]["series"]:
        sid = s["seriesID"]
        desc, kind = BLS_SERIES.get(sid, (sid, "level"))
        obs = []
        for o in s.get("data", []):
            if not o.get("period", "").startswith("M") or o["period"] == "M13":
                continue
            month = "%s-%s" % (o["year"], o["period"][1:])
            if _iso_day(month + "-01"):
                obs.append((month, _num(o.get("value"))))
        obs.sort()
        obs = [(m, v) for m, v in obs if v is not None]  # BLS uses '-' for missing months
        if len(obs) < 2:
            continue
        (m1, v1), (m0, v0) = obs[-1], obs[-2]
        item = {"description": desc, "month": m1, "value": v1}
        if kind != "level" and (_month_gap(m1, m0) != 1 or v0 == 0):
            continue
        if kind == "index":
            item["mom_pct"] = round((v1 / v0 - 1) * 100, 2)
            yago = dict(obs).get("%d-%s" % (int(m1[:4]) - 1, m1[5:]))
            item["yoy_pct"] = round((v1 / yago - 1) * 100, 2) if yago else None
            item["prev_mom_pct"] = round((v0 / obs[-3][1] - 1) * 100, 2) if len(obs) >= 3 and obs[-3][1] and _month_gap(m0, obs[-3][0]) == 1 else None
        elif kind == "diff":
            item["change"] = round(v1 - v0, 0)
        else:
            item["previous"] = v0
            if _month_gap(m1, m0) != 1:  # a month was not published
                item["previous_month"] = m0
        out[sid] = item
    if not out:
        raise RuntimeError("BLS returned no usable series")
    return out


# =====================================================================
# Official release calendars
# =====================================================================
BLS_ICS = "https://www.bls.gov/schedule/news_release/bls.ics"
FOMC_URL = "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm"
BLS_KEEP = re.compile(r"Consumer Price|Producer Price|Employment Situation|Job Openings|"
                      r"Employment Cost|Real Earnings|Import and Export|Productivity", re.I)
FRED_RELEASES_KEEP = {  # FRED release names (BEA, Census, Fed) worth listing
    "Gross Domestic Product": "08:30", "Personal Income and Outlays": "08:30",
    "Advance Monthly Sales for Retail and Food Services": "08:30",
    "Unemployment Insurance Weekly Claims Report": "08:30", "New Residential Construction": "08:30",
    "Advance Durable Goods Manufacturers' Shipments, Inventories and Orders": "08:30",
    "Industrial Production and Capacity Utilization": "09:15",
    "University of Michigan: Consumer Sentiment": "10:00",
}


def _ics_events(text):
    text = re.sub(r"\r?\n[ \t]", "", text)  # unfold lines
    for block in text.split("BEGIN:VEVENT")[1:]:
        block = re.sub(r"BEGIN:VALARM.*?END:VALARM", "", block.split("END:VEVENT")[0], flags=re.S)
        f = {}
        for line in block.splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                f[k.split(";")[0].upper()] = (k, v.strip())
        yield f


CALLED_OFF = re.compile(r"\bcancel?led\b|\bpostponed\b|\bto be (?:announced|determined|rescheduled)\b|\btb[ad]\b", re.I)


def _current_events(text):
    """(event, whether it still stands) for the latest revision of each entry. A higher SEQUENCE replaces a lower one, then the
    later stamp counts, then a cancellation, then the later entry in the file. Copies of a cancelled entry without an own id
    do not stand either."""
    latest = {}
    method = re.search(r"^METHOD:\s*CANCEL\b", text, re.M | re.I)

    def value(f, key):
        return f.get(key, ("", ""))[1]

    def called_off(f):
        return bool(method or value(f, "STATUS").upper() == "CANCELLED" or CALLED_OFF.search(value(f, "SUMMARY")))

    for n, f in enumerate(_ics_events(text)):
        key = (value(f, "UID"), value(f, "RECURRENCE-ID")) if value(f, "UID") else n
        sequence = value(f, "SEQUENCE")
        rank = (int(sequence) if sequence.isdigit() else 0, value(f, "LAST-MODIFIED") or value(f, "DTSTAMP"), called_off(f), n)
        if key not in latest or rank > latest[key][0]:
            latest[key] = (rank, f)
    off = {(value(f, "SUMMARY").casefold(), value(f, "DTSTART")) for _, f in latest.values() if called_off(f)}
    return [(f, not called_off(f) and not (isinstance(key, int) and (value(f, "SUMMARY").casefold(), value(f, "DTSTART")) in off))
            for key, (_, f) in latest.items()]


def _ics_dt(field):
    k, v = field
    tz = re.search(r"TZID=([^;:]+)", k)
    if v.endswith("Z"):
        return datetime.strptime(v, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
    if "T" in v:
        dt = datetime.strptime(v[:15], "%Y%m%dT%H%M%S")
        zone = NEW_YORK
        if tz:
            try:
                zone = ZoneInfo(tz.group(1))
            except Exception:  # legacy names such as "US-Eastern" used by BLS
                zone = NEW_YORK
        return dt.replace(tzinfo=zone)
    return datetime.strptime(v[:8], "%Y%m%d").replace(hour=8, minute=30, tzinfo=NEW_YORK)


def _cal_item(dt, event, source, time_note=""):
    return {"sort": dt.astimezone(timezone.utc).isoformat(),
            "when_vienna": dt.astimezone(VIENNA).strftime("%a %d %b %H:%M"),
            "when_new_york": dt.astimezone(NEW_YORK).strftime("%a %d %b %H:%M"),
            "event": event, "source": source, "time_note": time_note}


def bls_calendar(now, days):
    out, dated = [], 0
    for f, stands in _current_events(_get(BLS_ICS, ua=contact_ua())):
        if "DTSTART" not in f or "SUMMARY" not in f:
            continue
        try:
            dt = _ics_dt(f["DTSTART"])
        except ValueError:
            continue
        dated += 1
        name = re.sub(r"\\([,;\\])", r"\1", f["SUMMARY"][1])
        if stands and BLS_KEEP.search(name) and now - timedelta(hours=12) <= dt <= now + timedelta(days=days):
            out.append(_cal_item(dt, name, CALENDAR_PARTS["BLS"]))
    if not dated:  # a maintenance page is not a calendar without events
        raise RuntimeError("the answer is not a release schedule")
    return out


def fred_release_calendar(now, days):
    key = os.environ.get("FRED_API_KEY")
    if not key:
        raise RuntimeError("needs FRED_API_KEY")
    url = ("https://api.stlouisfed.org/fred/releases/dates?api_key=%s&file_type=json"
           "&realtime_start=%s&realtime_end=%s&include_release_dates_with_no_data=true&limit=1000"
           % (key, now.date().isoformat(), (now + timedelta(days=days)).date().isoformat()))
    answer = json.loads(_get(url))
    dates = answer.get("release_dates") if isinstance(answer, dict) else None
    if not isinstance(dates, list):
        raise RuntimeError("the answer has no release dates")
    out = []
    for r in dates:
        name = r.get("release_name", "")
        if name not in FRED_RELEASES_KEEP:
            continue
        hh, mm = FRED_RELEASES_KEEP[name].split(":")
        dt = datetime.strptime(r["date"], "%Y-%m-%d").replace(hour=int(hh), minute=int(mm), tzinfo=NEW_YORK)
        out.append(_cal_item(dt, name, CALENDAR_PARTS["FRED releases"], "usual release time"))
    return out


class _Text(HTMLParser):
    def __init__(self):
        super().__init__(); self.parts = []; self.skip = 0
    def handle_starttag(self, tag, a):
        if tag in ("script", "style"): self.skip += 1
    def handle_endtag(self, tag):
        if tag in ("script", "style") and self.skip: self.skip -= 1
        if tag in ("div", "p", "li", "tr", "h1", "h2", "h3", "h4", "h5", "br", "td", "strong"):
            self.parts.append("\n")
    def handle_data(self, d):
        if not self.skip: self.parts.append(d)


def html_text(html):
    p = _Text(); p.feed(html)
    return re.sub(r"[ \t]+", " ", "".join(p.parts))


MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August",
          "September", "October", "November", "December"]


def fomc_calendar(now, days):
    """Parse meeting dates from the Fed's FOMC calendar page. Decision day = last day of the meeting, 14:00 ET."""
    text = html_text(_get(FOMC_URL))
    out, meetings = [], 0
    for ym in re.finditer(r"(20\d\d) FOMC Meetings", text):
        year = int(ym.group(1))
        nxt = re.search(r"20\d\d FOMC Meetings", text[ym.end():])
        chunk = text[ym.end(): ym.end() + (nxt.start() if nxt else 6000)]
        lines = [l.strip() for l in chunk.splitlines() if l.strip()]
        for i, l in enumerate(lines):
            m = re.match(r"^(%s)(?:/(%s))?$" % ("|".join(MONTHS), "|".join(MONTHS)), l)
            if not m or i + 1 >= len(lines):
                continue
            d = re.match(r"^(\d{1,2})(?:-(\d{1,2}))?(\*)?", lines[i + 1])
            if not d:
                continue
            month = MONTHS.index(m.group(2) or m.group(1)) + 1
            last_day = int(d.group(2) or d.group(1))
            if m.group(2) and d.group(2) and int(d.group(2)) < int(d.group(1)):
                month = MONTHS.index(m.group(2)) + 1
            try:
                dt = datetime(year, month, last_day, 14, 0, tzinfo=NEW_YORK)
            except ValueError:
                continue
            meetings += 1
            if re.search(r"cancel|notation vote", lines[i + 1], re.I):  # no decision will be announced on that day
                continue
            if now - timedelta(hours=12) <= dt <= now + timedelta(days=days):
                note = "with projections" if d.group(3) else ""
                out.append(_cal_item(dt, "FOMC decision" + (" (" + note + ")" if note else ""),
                                     CALENDAR_PARTS["FOMC"], "statement time 14:00 ET"))
    if not meetings:
        raise RuntimeError("the page lists no meeting dates")
    return out


# Part of the official calendar -> the source its events name. A failed part is recovered by that name.
CALENDAR_PARTS = {"BLS": "BLS release schedule", "FRED releases": "FRED release calendar", "FOMC": "Federal Reserve FOMC calendar"}


def official_calendar(now, days=14, passed=None):
    """Returns (events, per-part status). Raises only if every part fails. A list given as passed receives the events of
    the last hours, which tell a release that is already out from one that was cancelled."""
    events, parts = [], {}
    for name, fn in (("BLS", bls_calendar), ("FRED releases", fred_release_calendar), ("FOMC", fomc_calendar)):
        try:
            got = fn(now, days)
            events += got
            parts[name] = "ok, %d events" % len(got)
        except Exception as e:
            parts[name] = "failed: %s" % str(e)[:80]
    if not any(v.startswith("ok") for v in parts.values()):
        raise RuntimeError("; ".join("%s %s" % (k, v[:45]) for k, v in parts.items()))
    seen, uniq = set(), []
    for e in sorted(events, key=lambda e: e["sort"]):
        if not now <= datetime.fromisoformat(e["sort"]) <= now + timedelta(days=days):
            if passed is not None and datetime.fromisoformat(e["sort"]) < now:
                passed.append({**{k: v for k, v in e.items() if k != "sort"}, "utc": e["sort"]})
            continue
        k = (e["event"].casefold(), e["sort"][:10])
        if k not in seen:
            seen.add(k); uniq.append(e)
    for e in uniq:
        e["utc"] = e.pop("sort")
    return uniq, parts


# ---- unofficial weekly calendar: kept only for consensus forecasts
CONSENSUS_URLS = ["https://nfs.faireconomy.media/ff_calendar_thisweek.json",
                  "https://nfs.faireconomy.media/ff_calendar_nextweek.json"]


# US events of medium weight count; elsewhere only the most important ones do.
CONSENSUS_IMPACT = {"USD": ("High", "Medium"), **dict.fromkeys(("EUR", "GBP", "JPY", "CNY", "CAD", "AUD", "CHF"), ("High",))}


def consensus_calendar(now=None):
    events, errors, seen = [], [], set()
    for url in CONSENSUS_URLS:
        try:
            data = json.loads(_get(url))
        except Exception as e:
            errors.append(str(e)); continue
        for ev in data:
            wanted = CONSENSUS_IMPACT.get(ev.get("country"), ())
            if ev.get("impact") not in wanted:
                continue
            try:
                dt = datetime.fromisoformat(ev["date"])
            except Exception:
                continue
            if not dt.tzinfo or (now and not now <= dt <= now + timedelta(days=14)):
                continue
            k = (ev.get("country"), ev.get("title"), dt)
            if k in seen:
                continue
            seen.add(k)
            events.append({"utc": dt.astimezone(timezone.utc).isoformat(), "when_vienna": dt.astimezone(VIENNA).strftime("%a %d %b %H:%M"),
                           "currency": ev["country"], "impact": ev["impact"],
                           "event": ev.get("title", ""), "forecast": ev.get("forecast") or None,
                           "previous": ev.get("previous") or None})
    if not events and errors:
        raise RuntimeError(errors[0])
    return sorted(events, key=lambda x: x["utc"])


# =====================================================================
# EIA weekly petroleum and gas storage (official, free key)
# =====================================================================
EIA_URL = "https://api.eia.gov/v2/seriesid/%s?api_key=%s"
EIA_SERIES = [("PET.WCESTUS1.W", "Crude stocks ex SPR", "thousand barrels"),
              ("PET.WGTSTUS1.W", "Gasoline stocks", "thousand barrels"),
              ("PET.WDISTUS1.W", "Distillate stocks", "thousand barrels"),
              ("PET.WPULEUS3.W", "Refinery utilization", "%"),
              ("PET.WCSSTUS1.W", "SPR stocks", "thousand barrels"),
              ("NG.NW2_EPG0_SWO_R48_BCF.W", "Natural gas storage", "bcf")]


def eia():
    key = os.environ.get("EIA_API_KEY", "").strip()
    if not key:
        raise RuntimeError("needs EIA_API_KEY")
    out, err = [], None
    for sid, label, unit in EIA_SERIES:
        try:
            weeks = {}
            for r in json.loads(_get(EIA_URL % (sid, key)))["response"]["data"]:
                if _iso_day(r.get("period")) and _num(r.get("value")) is not None:
                    if weeks.setdefault(r["period"], _num(r["value"])) != _num(r["value"]):
                        raise ValueError("conflicting values for %s" % r["period"])
            earlier, week = sorted(weeks)[-2:]  # may lie more than a week apart, so the earlier date goes along
            out.append({"series": label, "week": week, "value": weeks[week], "unit": unit,
                        "change": round(weeks[week] - weeks[earlier], 2), "compared_with": earlier})
        except Exception as e:
            err = e
    if not out:
        raise RuntimeError("no series loaded, last error: %s" % err)
    return out


# =====================================================================
# Extra sources: Alpha Vantage news sentiment, Kalshi, CFTC positioning,
# Treasury auctions, Atlanta Fed GDPNow
# =====================================================================
AV_NEWS_URL = "https://www.alphavantage.co/query?function=NEWS_SENTIMENT&topics=technology&sort=LATEST&limit=200&apikey=%s"


def av_news(now):
    """Latest tech news with Alpha Vantage's per-ticker sentiment, filtered to the 20 largest Nasdaq names."""
    key = os.environ.get("ALPHAVANTAGE_API_KEY", "").strip()
    if not key:
        raise RuntimeError("needs ALPHAVANTAGE_API_KEY")
    time.sleep(1.5)  # free key allows about one request per second; earnings ran just before
    j = json.loads(_get(AV_NEWS_URL % key))
    if "feed" not in j:
        raise RuntimeError("Alpha Vantage: " + (j.get("Information") or j.get("Note") or j.get("Error Message") or "no feed")[:150])
    want = set(EARNINGS_TICKERS)
    out = []
    for a in j["feed"]:
        ts = [t for t in a.get("ticker_sentiment") or [] if t.get("ticker") in want and (_num(t.get("relevance_score")) or 0) >= 0.3]
        if not ts:
            continue
        tp = a.get("time_published", "")
        out.append({"time_utc": "%s-%s-%s %s:%s" % (tp[:4], tp[4:6], tp[6:8], tp[9:11], tp[11:13]) if len(tp) >= 13 else tp,
                    "title": a.get("title", "")[:200], "source": a.get("source", ""),
                    "tickers": {t["ticker"]: round(_num(t.get("ticker_sentiment_score")) or 0, 2) for t in ts},
                    "overall": a.get("overall_sentiment_label", "")})
        if len(out) >= 25:
            break
    return out


KMACRO_URL = "https://api.elections.kalshi.com/trade-api/v2/markets?series_ticker=%s&status=open&limit=200"
KMACRO_SERIES = [("KXECONSTATCPI", "CPI month over month"),
                 ("KXECONSTATCPICORE", "Core CPI month over month"), ("KXPCEHEAD", "Headline PCE inflation"), ("KXPAYROLLS", "Nonfarm payrolls")]


def _kalshi_percent(market):
    """The legacy fields are in cents. A price of 1 in those fields means 1%, not 100%."""
    def percent(name):
        for suffix, scale in (("_dollars", 100), ("", 1)):
            value = _num(market.get(name + suffix))
            if value is not None and 0 <= value * scale <= 100:
                return value * scale
        return None

    bid, ask = percent("yes_bid"), percent("yes_ask")
    if bid is not None and ask is not None and 0 < bid <= ask < 100:
        return (bid + ask) / 2
    return percent("last_price")


def _instant(value):
    """A provider timestamp must identify an instant, including the UTC offset."""
    try:
        dt = datetime.fromisoformat(value)
    except (ValueError, TypeError):
        return None
    return dt if dt.tzinfo else None


def _kalshi_close(market, now, fallback=None):
    if not isinstance(market, dict) or market.get("status", "active") not in ("open", "active"):
        return None
    value = market.get("close_time", fallback)
    # A date alone gives no assurance that trading continues on the closing day.
    close = datetime.fromisoformat(value).replace(tzinfo=timezone.utc) if _iso_day(value) else _instant(value)
    return close if close and (now is None or close > now) else None


def kalshi_macro(now=None):
    """Nearest event by parsed closing time. The engine passes its run clock to exclude expired quotes."""
    out = []
    for series, label in KMACRO_SERIES:
        try:
            j = json.loads(_get(KMACRO_URL % series, headers={"Accept": "application/json"}))
            ms = j.get("markets") or [m for ev in j.get("events") or [] for m in ev.get("markets") or []]
        except Exception:
            continue
        eligible = [(close, m) for m in ms if (close := _kalshi_close(m, now))]
        if not eligible:
            continue
        first = min(close for close, _ in eligible)
        ev = [m for close, m in eligible if close == first]
        rows = []
        for m in ev:
            px = _kalshi_percent(m)
            label_text = m.get("yes_sub_title") or m.get("subtitle") or m.get("title")
            if px is not None and isinstance(label_text, str) and label_text.strip():
                rows.append({"outcome": label_text[:80], "yes_pct": round(px, 1)})
        rows.sort(key=lambda r: -r["yes_pct"])
        if rows:
            out.append({"series": label, "event": ev[0].get("event_ticker", ""), "closes": first.date().isoformat(), "outcomes": rows[:6]})
    return out


COT_URL = ("https://publicreporting.cftc.gov/resource/gpe5-46if.json?$where=" +
           urllib.parse.quote("upper(market_and_exchange_names) like '%NASDAQ%'") +
           "&$order=report_date_as_yyyy_mm_dd%20DESC&$limit=12")


def cot():
    """CFTC Traders in Financial Futures: net positions in Nasdaq-100 futures, latest week and change."""
    rows = json.loads(_get(COT_URL, headers={"Accept": "application/json"}))
    if not rows:
        raise RuntimeError("no Nasdaq rows")
    names = {}
    for r in rows:
        market = r.get("market_and_exchange_names") or ""
        if re.search(r"NASDAQ[ -]*100\b", market, re.I):
            names.setdefault(market, []).append(r)
    if not names:
        raise RuntimeError("no Nasdaq-100 futures rows")
    name = next((n for n in names if "CONSOLIDATED" in n.upper()), None) or max(names, key=lambda n: len(names[n]))
    rs = sorted(names[name], key=lambda r: r.get("report_date_as_yyyy_mm_dd", ""), reverse=True)[:2]

    def f(r, part):
        for k, v in r.items():
            if k.startswith(part) and "spread" not in k and "pct" not in k and "chg" not in k and "trader" not in k:
                return _num(v)
        return None

    def position(r, prefix):
        long, short = f(r, prefix + "_long"), f(r, prefix + "_short")
        return long - short if long is not None and short is not None else None

    dates = [r.get("report_date_as_yyyy_mm_dd", "")[:10] for r in rs]
    # A report can move by a day around a holiday. After a missing week there is no weekly change.
    weekly = len(rs) > 1 and all(map(_iso_day, dates)) and 6 <= (date.fromisoformat(dates[0]) - date.fromisoformat(dates[1])).days <= 8
    out = {"market": name, "week": dates[0], "open_interest": f(rs[0], "open_interest_all"), "groups": {}}
    for grp, pre in (("Leveraged funds", "lev_money_positions"), ("Asset managers", "asset_mgr_positions"), ("Dealers", "dealer_positions")):
        net = position(rs[0], pre)
        if net is None:
            continue
        prev = position(rs[1], pre) if weekly else None
        out["groups"][grp] = {"net_contracts": net, "change": None if prev is None else net - prev}
    if not out["groups"] or not _iso_day(out["week"]):
        raise RuntimeError("no dated long/short pairs")
    return out


TD_URL = "https://www.treasurydirect.gov/TA_WS/securities/%s"


def auctions(now):
    """Treasury note and bond auctions from TreasuryDirect: results of the last 10 days (with the previous same-term result) and the next 7 days."""
    def day(x):
        return (x.get("auctionDate") or x.get("competitiveAuctionCloseDate") or x.get("closingTimeCompetitive") or "")[:10]
    def load(part, path):
        try:
            rows = json.loads(_get(TD_URL % path))
            if not isinstance(rows, list):
                raise ValueError("no list of auctions")
            return [x for x in rows if isinstance(x, dict)]
        except Exception as e:
            errs[part] = e
            return []
    errs = {}
    past = load("note results", "auctioned?format=json&type=Note&days=120") + load("bond results", "auctioned?format=json&type=Bond&days=120")
    past = [x for x in past if _num(x.get("highYield")) is not None]
    past.sort(key=day, reverse=True)
    now = now.astimezone(NEW_YORK)
    today = now.strftime("%Y-%m-%d")
    cut = (now - timedelta(days=10)).strftime("%Y-%m-%d")
    soon = (now + timedelta(days=7)).strftime("%Y-%m-%d")
    out = {"results": [], "upcoming": []}
    for x in past:
        d = day(x)
        if not d or d < cut or d > today:
            continue
        prev = next((y for y in past if y.get("securityTerm") == x.get("securityTerm") and day(y) < d), None)
        accepted, indirect = _num(x.get("totalAccepted")), _num(x.get("indirectBidderAccepted"))
        out["results"].append({"date": d, "term": x.get("securityTerm"), "high_yield": _num(x.get("highYield")),
                               "bid_to_cover": _num(x.get("bidToCoverRatio")),
                               "indirect_share_pct": round(100 * indirect / accepted, 1) if accepted and indirect is not None else None,
                               "previous_same_term": {"date": day(prev), "bid_to_cover": _num(prev.get("bidToCoverRatio")),
                                                      "high_yield": _num(prev.get("highYield"))} if prev else None})
    up = load("upcoming", "upcoming?format=json")
    if len(errs) == 3:
        raise RuntimeError("no auction data loaded, last error: %s" % errs["upcoming"])
    held = {(r["date"], r["term"]) for r in out["results"]}
    for x in up:
        d = day(x)
        if x.get("type") in ("Note", "Bond") and today <= d <= soon and (d, x.get("securityTerm")) not in held:
            out["upcoming"].append({"date": d, "term": x.get("securityTerm"), "size_usd": _num(x.get("offeringAmount"))})
    out["upcoming"].sort(key=lambda r: r["date"])
    if errs:
        out["failed"] = sorted(errs)
    return out


def gdpnow(now):
    """FRED dates GDPNow by quarter start; the latest row is the running estimate for the current quarter."""
    rows = fred_series("GDPNOW", (now - timedelta(days=200)).strftime("%Y-%m-%d"))
    if not rows:
        raise RuntimeError("no GDPNow values")
    return {"quarter_starting": rows[-1][0], "estimate_pct": round(rows[-1][1], 2),
            "previous_quarter_final_estimate_pct": round(rows[-2][1], 2) if len(rows) > 1 else None}


# =====================================================================
# Earnings dates: Alpha Vantage earnings calendar (free key, one request per run)
# =====================================================================
EARNINGS_URL = "https://www.alphavantage.co/query?function=EARNINGS_CALENDAR&horizon=3month&apikey=%s"
EARNINGS_TICKERS = ["NVDA", "MSFT", "AAPL", "AMZN", "META", "GOOGL", "AVGO", "TSLA", "COST", "NFLX",
                    "AMD", "PLTR", "ADBE", "CSCO", "QCOM", "INTC", "MU", "AMAT", "PEP", "TXN"]
EARNINGS_DAYS = 45


def earnings(now):
    key = os.environ.get("ALPHAVANTAGE_API_KEY", "").strip()
    if not key:
        raise RuntimeError("needs ALPHAVANTAGE_API_KEY")
    text = _get(EARNINGS_URL % key)
    if text.lstrip().startswith("{"):  # Alpha Vantage answers errors and rate limits as JSON
        msg = json.loads(text)
        raise RuntimeError(str(msg.get("Information") or msg.get("Note") or msg.get("Error Message") or msg)[:120])
    today = now.astimezone(NEW_YORK).date()
    table = csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
    if not {"symbol", "reportDate"} <= set(table.fieldnames or ()):
        raise RuntimeError("the answer is not an earnings calendar")
    out, dated = [], 0
    for r in table:
        try:
            d = date.fromisoformat(r.get("reportDate") or "")
        except ValueError:
            continue
        dated += 1
        sym = (r.get("symbol") or "").upper()
        if sym not in EARNINGS_TICKERS or not (today <= d <= today + timedelta(days=EARNINGS_DAYS)):
            continue
        when = (r.get("timeOfTheDay") or "").strip().lower()
        out.append({"date": d.isoformat(), "day": d.strftime("%a %d %b"), "ticker": sym, "name": r.get("name", ""),
                    "timing": {"pre-market": "before the open", "post-market": "after the close"}.get(when, ""),
                    "estimate_eps": _num(r.get("estimate"))})
    if not dated:  # the calendar covers every US company for three months
        raise RuntimeError("the earnings calendar has no dated rows")
    out.sort(key=lambda x: (x["date"], EARNINGS_TICKERS.index(x["ticker"])))
    return out


# =====================================================================
# SEC EDGAR: 8-K filings of the largest Nasdaq-100 companies
# =====================================================================
EDGAR_COMPANIES = {
    "NVDA": 1045810, "MSFT": 789019, "AAPL": 320193, "AMZN": 1018724, "META": 1326801,
    "GOOGL": 1652044, "AVGO": 1730168, "TSLA": 1318605, "COST": 909832, "NFLX": 1065280,
}
EDGAR_ITEMS = {
    "1.01": "material agreement", "1.02": "agreement ended", "2.01": "acquisition or sale",
    "2.02": "results of operations", "2.05": "restructuring costs", "2.06": "impairment",
    "3.01": "delisting notice", "4.02": "financials not reliable", "5.02": "officer or director change",
    "5.07": "shareholder vote", "7.01": "Reg FD disclosure", "8.01": "other events", "9.01": "exhibits",
}
EDGAR_DAYS = 4


def edgar(now):
    out, errs = [], []
    today = now.astimezone(NEW_YORK).date()
    cutoff = today - timedelta(days=EDGAR_DAYS)
    start = datetime.combine(cutoff, datetime.min.time(), NEW_YORK)
    for tkr, cik in EDGAR_COMPANIES.items():
        try:
            sub = json.loads(_get("https://data.sec.gov/submissions/CIK%010d.json" % cik, ua=contact_ua()))
        except Exception as e:
            errs.append("%s: %s" % (tkr, e)); continue
        r = sub.get("filings", {}).get("recent", {})
        accepted = r.get("acceptanceDateTime") or []
        for i, (form, filed) in enumerate(zip(r.get("form", []), r.get("filingDate", []))):
            if form not in ("8-K", "8-K/A") or not _iso_day(filed) or not cutoff <= date.fromisoformat(filed) <= today:
                continue
            stamp = accepted[i] if i < len(accepted) else ""
            if stamp not in ("", None):
                instant = _instant(stamp)
                if instant is None or not start <= instant <= now:
                    continue
            acc = r["accessionNumber"][i]
            items = [x.strip() for x in (r.get("items", [""] * (i + 1))[i] or "").split(",") if x.strip()]
            link = "https://www.sec.gov/Archives/edgar/data/%d/%s/%s" % (cik, acc.replace("-", ""), r["primaryDocument"][i])
            out.append({"ticker": tkr, "form": form, "filed": filed,
                        "accepted": stamp or "",
                        "items": ["%s %s" % (x, EDGAR_ITEMS.get(x, "")) for x in items],
                        "accession": acc, "link": link, "excerpt": ""})
        time.sleep(0.15)  # SEC allows 10 requests per second
    if errs and not out and len(errs) == len(EDGAR_COMPANIES):
        raise RuntimeError(errs[0])
    out.sort(key=lambda x: x["accepted"] or x["filed"], reverse=True)
    for f in out[:6]:  # short excerpt of the filing itself; skip pure exhibits/results-only noise
        try:
            t = re.sub(r"\s+", " ", html_text(_get(f["link"], ua=contact_ua())))
            m = re.search(r"Item\s+(5\.02|8\.01|1\.01|2\.0[1-6]|7\.01|4\.02)", t)
            f["excerpt"] = t[m.start(): m.start() + 900].strip() if m else ""
        except Exception:
            pass
        time.sleep(0.15)
    return out, errs


# =====================================================================
# Fed decision odds: Kalshi and Polymarket public data
# =====================================================================
KALSHI_URL = ("https://api.elections.kalshi.com/trade-api/v2/events?series_ticker=%s"
              "&status=open&with_nested_markets=true&limit=5")
KALSHI_SERIES = ["KXFEDDECISION", "KXFED"]
POLY_URL = "https://gamma-api.polymarket.com/events?closed=false&limit=20&tag_slug=%s"
POLY_TAGS = ["fed-rates", "fed"]


def kalshi(now=None):
    now = now or datetime.now(timezone.utc)
    out = []
    for s in KALSHI_SERIES:
        try:
            data = json.loads(_get(KALSHI_URL % s, headers={"Accept": "application/json"}))
        except Exception:
            continue
        for ev in data.get("events", [])[:3]:
            mk = []
            for m in ev.get("markets", []):
                if not _kalshi_close(m, now, ev.get("strike_date")):
                    continue
                p = _kalshi_percent(m)
                label = m.get("yes_sub_title") or m.get("subtitle") or m.get("title")
                if p is not None and isinstance(label, str) and label.strip():
                    mk.append({"outcome": label, "prob_pct": round(p, 1)})
            if mk:
                mk.sort(key=lambda x: -x["prob_pct"])
                out.append({"venue": "Kalshi", "event": ev.get("title", s), "close": ev.get("strike_date") or "",
                            "markets": mk[:6]})
        if out:
            break
    return out


def polymarket():
    out = []
    for tag in POLY_TAGS:
        try:
            data = json.loads(_get(POLY_URL % tag))
        except Exception:
            continue
        for ev in data:
            title = ev.get("title", "")
            if not re.search(r"\bFed\b|FOMC|interest rate", title, re.I):
                continue
            mk = []
            for m in ev.get("markets", []):
                try:
                    outcomes = json.loads(m.get("outcomes") or "[]")
                    prices = [float(x) for x in json.loads(m.get("outcomePrices") or "[]")]
                except Exception:
                    continue
                if outcomes[:1] == ["Yes"] and prices and 0 <= prices[0] <= 1:
                    mk.append({"outcome": m.get("groupItemTitle") or m.get("question", ""),
                               "prob_pct": round(prices[0] * 100, 1)})
            if mk:
                mk.sort(key=lambda x: -x["prob_pct"])
                out.append({"venue": "Polymarket", "event": title, "close": (ev.get("endDate") or "")[:10],
                            "markets": mk[:6]})
        if out:
            break
    out.sort(key=lambda e: e["close"] or "9999")
    return out[:3]


# =====================================================================
# GDELT global news, Google News headlines, Fed releases
# =====================================================================
GDELT_URL = ("https://api.gdeltproject.org/api/v2/doc/doc?query=%s&mode=artlist&format=json"
             "&maxrecords=40&timespan=%dh&sort=datedesc")
GDELT_QUERY = ('(Iran OR OPEC OR "oil prices" OR tariffs OR sanctions OR Taiwan OR Ukraine OR '
               '"Strait of Hormuz" OR "trade war" OR "central bank" OR "debt crisis") sourcelang:english')
MAX_GDELT = 15


def _norm(title):
    return " ".join(title.casefold().split())


def last_us_close(now=None):
    """Close of the most recent US trading session, allowing for holidays and early closes."""
    now = (now or datetime.now(timezone.utc)).astimezone(NEW_YORK)
    d = scoring.session_on_or_before(now.date())
    if scoring.session_close(d) > now:
        d = scoring.session_on_or_before(d - timedelta(days=1))
    return scoring.session_close(d)


def gdelt(now):
    hours = max(6, min(72, math.ceil((now - last_us_close(now)).total_seconds() / 3600)))
    cutoff = now - timedelta(hours=hours)
    url = GDELT_URL % (quote_plus(GDELT_QUERY), hours)
    try:
        text = _get(url, retries=0)
    except urllib.error.HTTPError as e:
        if e.code != 429:
            raise
        time.sleep(8)  # GDELT allows one request every 5 seconds per address
        text = _get(url)
    data = json.loads(text or "{}")
    out, seen = [], set()
    for a in data.get("articles", []):
        k = _norm(a.get("title") or "")  # the whole title: a different figure can stand at its end
        if not k or k in seen:
            continue
        try:
            dt = datetime.strptime(a["seendate"], "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
        except (KeyError, TypeError, ValueError):
            continue
        if not cutoff <= dt <= now:
            continue
        seen.add(k)
        when = dt.astimezone(VIENNA).strftime("%a %d %b %H:%M")
        out.append({"time_vienna": when, "headline": a.get("title", ""), "publisher": a.get("domain", ""),
                    "link": a.get("url", "")})
        if len(out) >= MAX_GDELT:
            break
    return out


# Global economy first, then the topics that Nasdaq Intelligence needs.
GNEWS_QUERIES = ["global economy", "central bank interest rate decision", "ECB OR \"Bank of England\" OR \"Bank of Japan\" policy",
                 "China economy", "inflation CPI jobs report", "government debt bond yields", "dollar euro yen currency markets",
                 "oil prices OPEC", "Nasdaq", "AI chips semiconductor earnings"]
GNEWS_URL = "https://news.google.com/rss/search?q=%s&hl=en-US&gl=US&ceid=US:en"
HEADLINES_PER_QUERY = 5
MAX_HEADLINES = 25
FED_URLS = ["https://www.federalreserve.gov/feeds/press_all.xml",
            "https://www.federalreserve.gov/feeds/speeches_and_testimony.xml"]
FED_DAYS = 7
MAX_FED_ITEMS = 10


def _local(tag):
    return tag.rsplit("}", 1)[-1]


def _child_text(el, *names):
    for c in el:
        if _local(c.tag) in names and (c.text or "").strip():
            return c.text.strip()
    return ""


def _link(el):
    for c in el:
        if _local(c.tag) == "link":
            return (c.text or "").strip() or c.attrib.get("href", "")
    return ""


def _parse_dt(text):
    if not text:
        return None
    try:
        dt = parsedate_to_datetime(text)
    except Exception:
        try:
            dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except Exception:
            return None
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _entries(xml_text):
    root = ET.fromstring(xml_text)
    for el in root.iter():
        if _local(el.tag) not in ("item", "entry"):
            continue
        yield {"title": _child_text(el, "title"),
               "dt": _parse_dt(_child_text(el, "pubDate", "published", "updated", "date")),
               "link": _link(el), "summary": _child_text(el, "description", "summary"),
               "category": _child_text(el, "category"), "source": _child_text(el, "source")}


def merge_reports(items):
    """One entry per story, in the given order. "reports" counts the publishers that carried it, which is not proof."""
    out, publishers = [], []
    for x in items:
        name = (x.get("publisher") or "").casefold()
        for n, kept in enumerate(out):
            if _norm(kept["headline"]) == _norm(x["headline"]) or similar(kept["headline"], x["headline"]):
                publishers[n].add(name)
                break
        else:
            out.append(dict(x))
            publishers.append({name})
    for x, names in zip(out, publishers):
        x["reports"] = max(1, len(names - {""}))  # a report without a named publisher may be one that is counted already
    return out


def headlines(now=None):
    now = now or datetime.now(timezone.utc)
    cutoff = last_us_close(now).astimezone(timezone.utc)
    hours = max(1, math.ceil((now - cutoff).total_seconds() / 3600))
    window = "%dh" % hours if hours < 24 else "%dd" % math.ceil(hours / 24)
    items, seen, errors, ok = [], set(), [], 0
    for q in GNEWS_QUERIES:
        try:
            entries = list(_entries(_get(GNEWS_URL % quote_plus("%s when:%s" % (q, window)))))
        except Exception as e:
            errors.append("%s: %s" % (q, e)); continue
        ok += 1
        taken = 0
        for en in entries:
            title, pub, dt = en["title"], en["source"], en["dt"]
            if pub and title.endswith(" - " + pub):
                title = title[: -len(pub) - 3].strip()
            elif " - " in title and not pub:
                title, _, pub = title.rpartition(" - ")
            key = (_norm(title), (pub or "").casefold())  # the same title from another publisher is a second report
            if not title or dt is None or dt < cutoff or dt > now + timedelta(minutes=5) or key in seen:
                continue
            seen.add(key)
            items.append({"dt": dt, "query": q, "headline": title, "publisher": pub, "link": en["link"]})
            taken += 1
            if taken >= HEADLINES_PER_QUERY:
                break
    if ok == 0:
        raise RuntimeError("; ".join(errors) or "no searches ran")
    items.sort(key=lambda x: x["dt"], reverse=True)
    out = [{"time_vienna": x["dt"].astimezone(VIENNA).strftime("%a %d %b %H:%M"), "query": x["query"], "headline": x["headline"],
            "publisher": x["publisher"], "reports": x["reports"], "link": x["link"]} for x in merge_reports(items)[:MAX_HEADLINES]]
    return out, "%d/%d searches, %d headlines since the %s close" % (ok, len(GNEWS_QUERIES), len(out),
                                                                     last_us_close(now).strftime("%a %d %b"))


def fed_press(now=None):
    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(days=FED_DAYS)
    entries, errors = [], []
    for u in FED_URLS:  # each feed counts on its own; fail only if every feed fails
        try:
            entries += list(_entries(_get(u)))
        except Exception as e:
            errors.append("%s: %s" % (u.rsplit("/", 1)[-1], e))
    if errors and not entries:
        raise RuntimeError("; ".join(errors))
    out, seen = [], set()
    for en in entries:
        if en["link"] in seen or not en["title"] or en["dt"] is None or not cutoff <= en["dt"] <= now:
            continue
        seen.add(en["link"])
        text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", en["summary"])).strip()
        out.append({"dt": en["dt"], "title": en["title"], "category": en["category"],
                    "summary": text[:280], "link": en["link"]})
    out.sort(key=lambda x: x["dt"], reverse=True)
    return [{"published_utc": x["dt"].astimezone(timezone.utc).isoformat(), "time_vienna": x["dt"].astimezone(VIENNA).strftime("%a %d %b %H:%M"),
             "title": x["title"], "category": x["category"], "summary": x["summary"], "link": x["link"]}
            for x in out[:MAX_FED_ITEMS]]


BANK_FEEDS = (("European Central Bank", "https://www.ecb.europa.eu/rss/press.html"),
              ("Bank of England", "https://www.bankofengland.co.uk/rss/news"),
              ("Bank of Japan", "https://www.boj.or.jp/en/rss/whatsnew.xml"))
MAX_PER_BANK = 4


def central_banks(now):
    """Newest official items of central banks outside the US. The Federal Reserve has its own source."""
    out, errs = [], []
    for bank, url in BANK_FEEDS:
        try:
            entries = list(_entries(_get(url)))
            if not any(en["title"] and en["dt"] for en in entries):
                raise ValueError("no dated feed entries")
            found = [en for en in entries if en["title"] and en["dt"] is not None
                     and now - timedelta(days=FED_DAYS) <= en["dt"] <= now]
        except Exception as e:
            errs.append("%s: %s" % (bank, str(e)[:60]))
            continue
        for en in sorted(found, key=lambda en: en["dt"], reverse=True)[:MAX_PER_BANK]:
            text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", en["summary"])).strip()
            out.append({"published_utc": en["dt"].astimezone(timezone.utc).isoformat(),
                        "time_vienna": en["dt"].astimezone(VIENNA).strftime("%a %d %b %H:%M"), "bank": bank,
                        "title": en["title"], "summary": text[:200], "link": en["link"]})
    if len(errs) == len(BANK_FEEDS):
        raise RuntimeError("; ".join(errs))
    return out, errs


# =====================================================================
# Cboe index history files
# =====================================================================
CBOE_IDX_URL = "https://cdn.cboe.com/api/global/us_indices/daily_prices/%s_History.csv"
CBOE_INDICES = {"VIX": "VIX", "VXN": "VXN (Nasdaq-100 vol)", "VVIX": "VVIX (vol of VIX)",
                "SKEW": "SKEW", "VIX9D": "VIX9D (9-day vol)", "COR1M": "COR1M (1-month implied correlation)"}


def cboe_index(sym):
    rows = list(csv.reader(io.StringIO(_get(CBOE_IDX_URL % sym))))
    head = [h.strip().upper() for h in rows[0]]
    col = head.index("CLOSE") if "CLOSE" in head else len(head) - 1
    out = []
    for r in rows[1:]:
        if len(r) <= col:
            continue
        v = _num(r[col])
        try:
            d = datetime.strptime(r[0].strip(), "%m/%d/%Y").date().isoformat()
        except ValueError:
            try:
                d = datetime.strptime(r[0].strip(), "%Y-%m-%d").date().isoformat()
            except ValueError:
                continue
        if v is not None:
            out.append((d, v))
    out.sort()
    return with_changes(out[-6:], "pct", "session")


def cboe_indices():
    data, errs = {}, []
    for sym, desc in CBOE_INDICES.items():
        try:
            obs = cboe_index(sym)
            if obs:
                data[sym] = {"description": desc, "observations": obs}
        except Exception as e:
            errs.append("%s: %s" % (sym, str(e)[:60]))
    if not data:
        raise RuntimeError(errs[0] if errs else "no data")
    return data, errs


# =====================================================================
# orchestration
# =====================================================================
SOURCE_NAMES = {
    "fred": "FRED", "treasury": "US Treasury yield curve", "bls": "BLS inflation and jobs",
    "calendar": "Official release calendars", "consensus": "Consensus calendar (unofficial)",
    "earnings": "Earnings dates (Alpha Vantage)",
    "eia": "EIA weekly oil and gas inventories",
    "kalshi_macro": "Kalshi CPI, PCE and payrolls markets",
    "cot": "CFTC positioning in Nasdaq-100 futures",
    "auctions": "Treasury note and bond auctions",
    "gdpnow": "Atlanta Fed GDPNow",
    "edgar": "SEC EDGAR 8-K filings", "odds": "Fed odds (Kalshi, Polymarket)", "gdelt": "GDELT global news",
    "headlines": "Google News headlines", "fed": "Federal Reserve releases", "cboe_idx": "Cboe index history",
    "world": "Global series (FRED)", "ecb": "ECB rates and yield curve", "fiscal": "US public debt (Fiscal Data)",
    "central_banks": "ECB, Bank of England and Bank of Japan news",
}
# What a reader may conclude from each source.
SOURCE_KINDS = {**dict.fromkeys(("fred", "treasury", "bls", "calendar", "eia", "cot", "auctions", "edgar", "fed", "cboe_idx", "world", "ecb",
                                 "fiscal", "central_banks"), "official data"),
                **dict.fromkeys(("consensus", "earnings"), "unofficial calendar"),
                **dict.fromkeys(("kalshi_macro", "odds"), "market expectations"),
                "gdpnow": "model estimate", **dict.fromkeys(("gdelt", "headlines"), "unverified news")}

# How many days a saved copy may replace a failed source. News, odds and filings are never reused.
REUSE_DAYS = {"fred": 7, "treasury": 7, "cboe_idx": 7, "ecb": 7, "world": 14, "fiscal": 10, "bls": 45, "fred_monthly": 45,
              "calendar": 5, "eia": 14, "cot": 14, "gdpnow": 14}
REUSE_SERIES = ("fred", "world", "ecb", "bls", "fred_monthly", "cboe_idx")  # single missing series can be filled too


def completed_only(data, now):
    """Take off market closes dated later than the last US session that had ended at this time. A provider may already list the
    current day, but its value is not a close yet. Applies to live data and, with the time of their fetch, to saved copies."""
    last, gone = scoring.last_completed_session(now.astimezone(NEW_YORK)), {}

    def cut(name, rows):
        while isinstance(rows, list) and rows and isinstance(rows[-1], dict) and _iso_day(rows[-1].get("date")) and rows[-1]["date"] > last:
            gone.setdefault(rows.pop()["date"], []).append(name)

    for key in ("fred", "cboe_idx"):
        block = data.get(key)
        for sid, series in list(block.items()) if isinstance(block, dict) else ():
            if isinstance(series, dict):
                cut(sid, series.get("observations"))
                if series.get("observations") == []:
                    del block[sid]
    cut("Treasury curve", data.get("treasury"))
    for key in ("fred", "cboe_idx", "treasury"):
        status = (data.get("status") or {}).get(key)
        if gone and key in data and not data[key] and isinstance(status, dict) and status.get("ok"):
            status.update(ok=False, detail="no completed session observations available")
    for day, names in sorted(gone.items()):
        data.setdefault("warnings", []).append("Values dated %s left out, that US session had not ended: %s" % (day, ", ".join(names)))
    return data


def validate_sources(data, as_of):
    """Check the inputs to grading, fingerprinting and the facts table, including local copies.

    Reject a damaged series independently. Keeping only some observations of a damaged series
    could turn a multi-day move into what looks like a daily change.
    """
    def day(value):
        try:
            d = date.fromisoformat(value)
            return d.isoformat() == value and d <= as_of
        except (ValueError, TypeError):
            return False

    def finite(x):
        return type(x) in (float, int) and abs(x) < 1e30

    def ahead(rows):
        """Take off closing rows dated after the run. The earlier rows and their changes do not depend on them."""
        n = len(rows)
        while rows and isinstance(rows[-1], dict) and _iso_day(rows[-1].get("date")) and rows[-1]["date"] > as_of.isoformat():
            rows.pop()
        removed.extend([True] * (n - len(rows)))

    def validate_changes(rows, exchange=False, every="daily"):
        """Older snapshots may call a change across a gap a daily, weekly or monthly move.
        Check endpoints even when the change itself is a valid number."""
        previous = None
        for o in rows:
            d = date.fromisoformat(o["date"])
            changes = [k for k in o if k in ("chg", "chg_bp", "chg_pct") or k.endswith(" chg_bp")]
            if changes and exchange:
                if not previous or not scoring.is_session(d) or scoring.session_before(o["date"]) != previous:
                    for k in changes:
                        del o[k]
                    removed.append(True)
            elif changes and previous and _periods(previous, o["date"], every) > 1 and (not every.startswith("daily") or scoring.is_session(d)):
                o["chg_from"] = previous
            previous = o["date"]

    def series_ok(key, sid, row):
        if not isinstance(row, dict):
            return False
        label = row.get("label" if key == "fred_monthly" else "description")
        if not isinstance(label, str) or not label.strip():
            return False
        if key in ("bls", "fred_monthly"):
            if not day(str(row.get("month")) + "-01"):
                return False
            if key == "fred_monthly":
                return all(finite(row.get(k)) for k in ("mom_pct", "yoy_pct"))
            return finite(row.get("value")) and all(
                row.get(k) is None or finite(row[k]) for k in ("previous", "prev_mom_pct", "mom_pct", "yoy_pct", "change"))
        if str(row.get("every", "daily")) not in WORLD_WINDOW or not isinstance(row.get("observations"), list):
            return False
        ahead(row["observations"])
        previous = ""
        for o in row["observations"]:
            if not isinstance(o, dict) or not day(o.get("date")) or o["date"] <= previous or not finite(o.get("value")):
                return False
            if sid in ("NASDAQ100", "SP500", "VIXCLS", "VXNCLS", "VIX", "VXN") and o["value"] <= 0:
                return False
            if any(k in o and not finite(o[k]) for k in ("chg", "chg_bp", "chg_pct")) or ("chg_from" in o and not day(o["chg_from"])):
                return False
            previous = o["date"]
        exchange = key == "cboe_idx" or sid in EXCHANGE_CLOSES
        validate_changes(row["observations"], exchange, row.get("every", "daily"))
        if exchange:
            trading = [o for o in row["observations"] if scoring.is_session(date.fromisoformat(o["date"]))]
            if len(trading) != len(row["observations"]):
                removed.append(True)
                row["observations"] = trading
        return bool(row["observations"])

    def event_ok(row):
        if not isinstance(row, dict) or not all(isinstance(row.get(k), str) and row[k].strip()
                                                for k in ("event", "source", "utc", "when_vienna", "when_new_york")):
            return False
        try:
            return datetime.fromisoformat(row["utc"]).tzinfo is not None
        except ValueError:
            return False

    for key in REUSE_DAYS:
        raw = data.get(key)
        if raw is None:
            continue
        removed = []
        if key == "calendar":
            good = [row for row in raw if event_ok(row)] if isinstance(raw, list) else []
        elif key == "eia":
            good = [r for r in raw if isinstance(r, dict) and day(r.get("week")) and finite(r.get("value"))
                    and finite(r.get("change")) and isinstance(r.get("series"), str)
                    and (r.get("compared_with") is None or day(r["compared_with"]) and r["compared_with"] < r["week"])] if isinstance(raw, list) else []
        elif key == "cot":
            good = None
            if isinstance(raw, dict) and day(raw.get("week")) and isinstance(raw.get("groups"), dict):
                groups = {k: r for k, r in raw["groups"].items() if isinstance(r, dict) and finite(r.get("net_contracts"))
                          and (r.get("change") is None or finite(r["change"]))}
                if groups:
                    good = {**raw, "groups": groups}
        elif key == "gdpnow":
            good = raw if (isinstance(raw, dict) and day(raw.get("quarter_starting")) and finite(raw.get("estimate_pct"))) else None
        elif key == "treasury":
            if isinstance(raw, list):
                ahead(raw)
            good = raw if isinstance(raw, list) and all(
                isinstance(r, dict) and day(r.get("date")) and finite(r.get("10 Yr")) and ("chg_from" not in r or day(r["chg_from"]))
                and all(finite(v) for k, v in r.items() if k not in ("date", "chg_from")) for r in raw) else []
            good = sorted(good, key=lambda x: x["date"])
            validate_changes(good)
        elif key == "fiscal":
            good = raw if (isinstance(raw, dict) and day(raw.get("date")) and day(raw.get("compared_with"))
                           and finite(raw.get("debt_usd_trillion")) and finite(raw.get("change_usd_billion"))) else None
        else:
            good = {sid: x for sid, x in raw.items() if series_ok(key, sid, x)} if isinstance(raw, dict) else {}
        data[key] = good
        if removed or (raw != good and (key != "treasury" or not good)):
            st = data.get("status", {}).get("fred" if key == "fred_monthly" else key)
            if isinstance(st, dict):
                if not good and key != "fred_monthly":
                    st["ok"] = False
                st["detail"] = "%s, invalid data removed" % st.get("detail", "")
            data.setdefault("warnings", []).append("%s: invalid data removed" % key)


def _upcoming(events, now):
    """Events of a saved calendar that still lie ahead. An event without an exact time cannot be placed."""
    out = []
    for ev in events if isinstance(events, list) else []:
        try:
            if datetime.fromisoformat(ev["utc"]) >= now:
                out.append(ev)
        except (KeyError, TypeError, ValueError):
            continue
    return out


def _observed(value):
    """Date, week, month or quarter of the newest observation in a source or series, or "" if none is stated."""
    if isinstance(value, list):
        return max(map(_observed, value), default="")
    if not isinstance(value, dict):
        return ""
    if isinstance(value.get("observations"), list):
        return _observed(value["observations"])
    return next((value[k] for k in ("date", "week", "month", "quarter_starting") if re.match(r"\d{4}-\d\d", str(value.get(k)))), "")


def _recover_calendar(structured, usable, now, lost):
    """Fill the parts of the official calendar that failed, each from the last run in which it worked."""
    failed = structured.get("calendar_failed")
    if not isinstance(failed, list):  # the run does not say which part failed
        failed = [None] if lost else []
    reused, events = structured["reused"], list(structured.get("calendar") or [])
    for name in failed:
        part = "calendar:%s" % name if name else "calendar"
        for made, old, earlier in usable:
            gone = old.get("calendar_failed") if isinstance(old.get("calendar_failed"), list) else None
            if part in earlier or (gone is not None and name in gone):
                continue
            found = [e for e in _upcoming(old.get("calendar"), now) if name is None or e.get("source") == name]
            if found:
                events += found
                reused[part] = made.isoformat()
            if found or gone is not None:
                break  # this part worked then, so an older run would only bring back what was moved or cancelled
    if any(p.partition(":")[0] == "calendar" for p in reused):
        seen, structured["calendar"] = set(), []
        for e in sorted(events, key=lambda e: datetime.fromisoformat(e["utc"])):
            k = (str(e.get("event")).casefold(), e["utc"][:10])
            if k not in seen:
                seen.add(k)
                structured["calendar"].append(e)


def recover(structured, snapshot_dir, now, validate=None):
    """Fill failed sources and missing series from earlier saved runs, in place. Never raises for a bad snapshot.

    Of several saved copies the one with the newest observation is used. A later run can hold an older value,
    for example after a provider served an old file.

    structured["reused"] names every filled part and the time it was fetched. A filled source still counts as failed."""
    # Optional schema check before merging. The engine provides the same check for fresh and saved inputs.
    if validate:
        validate(structured, now.date())
    completed_only(structured, now)
    runs = []
    for path in sorted(Path(snapshot_dir).glob("*.json"), reverse=True)[:2 * max(REUSE_DAYS.values()) + 2]:
        try:
            old = json.loads(path.read_text(encoding="utf-8"))
            made = datetime.fromisoformat(old["generated_utc"])
            if made < now and isinstance(old.get("reused", {}), dict):
                # Never trust a cached status or its warnings. Neither is used for this run.
                old = {"reused": {}, **{k: old[k] for k in (*REUSE_DAYS, "reused", "calendar_failed") if k in old}}
                if validate:
                    validate(old, made.date())
                completed_only(old, made)  # that run may have stored the current day before its close
                runs.append((made, old))
        except (OSError, ValueError, KeyError, TypeError, RecursionError, OverflowError):
            continue
    reused = structured.setdefault("reused", {})
    status = structured.setdefault("status", {})
    runs.sort(key=lambda r: r[0], reverse=True)
    for key, days in REUSE_DAYS.items():
        failed = status.get("fred" if key == "fred_monthly" else key)
        # An empty answer from a working source is an answer.
        lost = not structured.get(key) and (key == "fred_monthly" or bool(failed) and not failed.get("ok"))
        usable = [(made, old, old["reused"]) for made, old in runs if now - made <= timedelta(days=days) and key not in old["reused"]]
        if key == "calendar":
            _recover_calendar(structured, usable, now, lost)
        elif key in REUSE_SERIES:
            present = structured.get(key) or {}
            if not isinstance(present, dict) or not (present or lost):
                continue
            best = {}  # series -> (fetch time, copy) with the newest observation, whatever run it was saved by
            for made, old, earlier in usable:
                for sid, series in old[key].items() if isinstance(old.get(key), dict) else ():
                    if ("%s:%s" % (key, sid) not in earlier
                            and (sid not in best or _observed(series) > _observed(best[sid][1]))):
                        best[sid] = (made, series)
            # An older live release may reflect a withdrawal. Warn without
            # restoring the missing observation or resetting its timestamp.
            for sid in sorted(present.keys() & best.keys()):
                live, saved = _observed(present[sid]), _observed(best.pop(sid)[1])
                if live and live < saved:
                    structured.setdefault("warnings", []).append(
                        "%s %s: provider now ends at %s. Saved observation dated %s left out." % (key, sid, live, saved))
            if best:
                whole = not present and len({made for made, _ in best.values()}) == 1
                structured[key] = {**present, **{sid: series for sid, (_, series) in best.items()}}
                reused.update({key if whole else "%s:%s" % (key, sid): made.isoformat() for sid, (made, _) in best.items()})
        elif lost:
            copies = [(made, old[key]) for made, old, _ in usable if old.get(key)]
            if copies:
                made, structured[key] = max(copies, key=lambda c: (_observed(c[1]), c[0]))
                reused[key] = made.isoformat()
    for part, made in sorted(reused.items()):
        key, _, sid = part.partition(":")
        name = SOURCE_NAMES.get("fred" if key == "fred_monthly" else key, key) + (" " + sid if sid else "")
        structured.setdefault("warnings", []).append("%s: could not be loaded, saved copy from %s used" % (name, made[:16]))
    for key in sorted({p.partition(":")[0] for p in reused}):
        st = status.get("fred" if key == "fred_monthly" else key)
        if st:
            n = sum(p.startswith(key + ":") for p in reused)
            st["detail"] = "%s; %s from an earlier run" % (st.get("detail", ""), "saved copy" if key in reused else "%d saved %s" % (
                n, "series" if key != "calendar" else "part" if n == 1 else "parts"))
    return structured


def gather(now=None):
    now = now or datetime.now(timezone.utc)
    today = now.astimezone(NEW_YORK).date()
    out = {"generated_utc": now.isoformat(), "warnings": [], "status": {}}
    _net.update(failures={}, deadline=time.monotonic() + GATHER_SECONDS)

    def status(key, ok, detail):
        out["status"][key] = {"name": SOURCE_NAMES[key], "ok": bool(ok), "detail": detail, "kind": SOURCE_KINDS[key]}

    def run_parts(key, fn, describe):
        """A source that returns (data, errors of single parts)."""
        try:
            out[key], errs = fn()
            status(key, True, describe(out[key]) + ("; failed: " + ", ".join(e.split(":")[0] for e in errs) if errs else ""))
        except Exception as e:
            out[key] = None
            out["warnings"].append("%s unavailable: %s" % (SOURCE_NAMES[key], str(e)[:160]))
            status(key, False, str(e)[:120])

    def run(key, fn, describe):
        try:
            val = fn()
            out[key] = val
            status(key, bool(val), describe(val))
        except Exception as e:
            out[key] = None
            out["warnings"].append("%s unavailable: %s" % (SOURCE_NAMES[key], str(e)[:160]))
            status(key, False, str(e)[:120])

    try:
        daily, monthly, errs = fred_block(today)
        out["fred"], out["fred_monthly"] = daily, monthly
        if errs:
            out["warnings"].append("FRED: %d series failed, first: %s" % (len(errs), errs[0][:120]))
        status("fred", daily, "%d/%d daily series, %d monthly" % (len(daily), len(SERIES), len(monthly)))
    except Exception as e:
        out["fred"], out["fred_monthly"] = {}, {}
        status("fred", False, str(e)[:120])

    run("treasury", lambda: treasury(today), lambda v: "latest %s" % v[-1]["date"])
    run_parts("world", lambda: world(today), lambda v: "%d/%d series" % (len(v), len(WORLD_SERIES)))
    run_parts("ecb", ecb, lambda v: "%d series, latest %s" % (len(v), max(x["observations"][-1]["date"] for x in v.values())))
    run("fiscal", fiscal, lambda v: "latest %s" % v["date"])
    run("bls", lambda: bls(today), lambda v: "%d series, latest month %s" % (len(v), max(x["month"] for x in v.values())))

    try:
        passed = []
        out["calendar"], parts = official_calendar(now, passed=passed)
        out["calendar_passed"] = passed
        out["calendar_failed"] = [CALENDAR_PARTS[k] for k, v in parts.items() if not v.startswith("ok")]
        status("calendar", True, "%d events next 14 days (%s)" % (
            len(out["calendar"]), ", ".join("%s %s" % (k, v.split(",")[0]) for k, v in parts.items())))
    except Exception as e:
        out["calendar"], out["calendar_failed"] = None, list(CALENDAR_PARTS.values())
        status("calendar", False, str(e)[:200])

    run("consensus", lambda: consensus_calendar(now), lambda v: "%d events" % len(v))
    run("earnings", lambda: earnings(now), lambda v: "%d reports from the 20 largest Nasdaq names in %d days" % (len(v), EARNINGS_DAYS))
    run("kalshi_macro", lambda: kalshi_macro(now), lambda v: "%d series" % len(v))
    run("cot", cot, lambda v: "week of %s" % v["week"])
    run("auctions", lambda: auctions(now), lambda v: "%d results, %d upcoming%s" % (
        len(v["results"]), len(v["upcoming"]), "; failed: " + ", ".join(v["failed"]) if v.get("failed") else ""))
    if out.get("auctions") and out["auctions"].get("failed") and not out["auctions"]["results"] and not out["auctions"]["upcoming"]:
        out["status"]["auctions"]["ok"] = False  # nothing loaded and a part failed: that is not "no auctions"
    run("gdpnow", lambda: gdpnow(now), lambda v: "%s%% for the quarter starting %s" % (v["estimate_pct"], v["quarter_starting"]))
    run("eia", eia, lambda v: "%d series, week of %s" % (len(v), max(x["week"] for x in v)))
    if out.get("earnings") == []:
        out["status"]["earnings"]["ok"] = True  # an empty window is a valid answer

    try:
        out["edgar"], errs = edgar(now)
        status("edgar", True, "%d 8-Ks in %d days from %d companies%s" % (
            len(out["edgar"]), EDGAR_DAYS, len(EDGAR_COMPANIES), ", %d lookups failed" % len(errs) if errs else ""))
    except Exception as e:
        out["edgar"] = None
        status("edgar", False, str(e)[:120])

    def odds():
        k, p = kalshi(now), polymarket()
        if not k and not p:
            raise RuntimeError("no open Fed markets found on Kalshi or Polymarket")
        return k + p
    run("odds", odds, lambda v: ", ".join(sorted({e["venue"] for e in v})) + ", %d events" % len(v))
    run("gdelt", lambda: gdelt(now), lambda v: "%d articles" % len(v))

    try:
        out["headlines"], info = headlines(now)
        status("headlines", out["headlines"], info)
    except Exception as e:
        out["headlines"] = None
        status("headlines", False, str(e)[:120])

    if out.get("gdelt") and out.get("headlines"):  # the same story once, under the source that dates it better
        out["gdelt"] = [g for g in out["gdelt"] if not any(similar(g["headline"], h["headline"]) for h in out["headlines"])]
    run("fed", lambda: fed_press(now), lambda v: "%d items in %d days" % (len(v), FED_DAYS))
    run_parts("central_banks", lambda: central_banks(now), lambda v: "%d items in %d days" % (len(v), FED_DAYS))

    try:
        out["cboe_idx"], errs = cboe_indices()
        status("cboe_idx", True, "%s%s" % (", ".join(out["cboe_idx"]), "; missing " + ", ".join(e.split(":")[0] for e in errs) if errs else ""))
    except Exception as e:
        out["cboe_idx"] = None
        status("cboe_idx", False, str(e)[:120])
    _net.update(failures={}, deadline=None)
    return out


PROMPT_KEYS = ("world", "ecb", "fiscal", "central_banks", "fred", "fred_monthly", "treasury", "bls", "cboe_idx", "calendar", "consensus", "earnings", "eia", "kalshi_macro", "cot", "auctions", "gdpnow",
               "edgar", "odds", "fed", "headlines", "gdelt")


def to_prompt(structured):
    if not structured or not any(structured.get(k) for k in PROMPT_KEYS):
        return "none available this run. Do not invent any data.\nWarnings: " + json.dumps((structured or {}).get("warnings", []))
    slim = {k: structured.get(k) for k in PROMPT_KEYS}
    for keys, omit in ((("calendar", "consensus"), {"utc"}),
                       (("headlines", "gdelt", "fed", "central_banks"), {"link"}),
                       (("edgar",), {"link", "accession"})):
        for key in keys:
            rows = slim[key] if isinstance(slim[key], list) else []
            slim[key] = [{k: v for k, v in row.items() if k not in omit} for row in rows if isinstance(row, dict)]
    slim["warnings"] = structured.get("warnings", [])
    note = ("Notes: world holds global series, ecb holds euro area rates and same-day exchange rates, fiscal is total US public debt; "
            "read the date of every observation, because currencies, foreign yields and activity data arrive with different delays. "
            "central_banks are official items of the ECB, the Bank of England and the Bank of Japan. "
            "A warning that a saved copy was used means the data is older than this run: say so if it matters. "
            "consensus covers the largest economies, see currency. reports counts publishers of a headline and does not verify it. "
            "FRED daily series lag about one business day. treasury is the official same-day curve. "
            "bls and fred_monthly are official prints with month-over-month changes computed in code. "
            "calendar is official (BLS, FRED release dates, FOMC); earnings lists report dates of the largest Nasdaq names "
            "(Alpha Vantage), include any in the next two sessions as scheduled events; consensus is an unofficial calendar, "
            "use it only for forecast/previous and say so. eia is the official weekly EIA inventory report (released Wednesdays 16:30 CET, gas Thursdays 16:30 CET); change is computed in code from the week named in compared_with to this week, so call it weekly only if they lie seven days apart; there is no consensus, so never call a change a surprise. kalshi_macro holds regulated prediction-market odds on upcoming CPI, PCE and payroll prints (market-implied, not forecasts by economists). In odds, compare Kalshi's Fed odds with Polymarket and say when they disagree. cot is weekly CFTC positioning in Nasdaq-100 futures (as of the Tuesday of the report week): use it for crowding context, not timing. auctions are official Treasury results: compare bid_to_cover with the previous same-term auction and say what the yield move could mean for tech; upcoming auctions in the next two sessions belong in scheduled_events (results come out at 19:00 CET). gdpnow is the Atlanta Fed's model estimate of current-quarter real GDP growth, not an official print. edgar items are SEC filings (primary sources). "
            "odds are prediction-market prices, not CME FedWatch. fed items are official. headlines and gdelt "
            "are unverified titles: label them as headlines, never state them as fact.")
    return note + "\n" + json.dumps(slim, indent=1, default=str)
