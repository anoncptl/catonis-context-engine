"""
The briefing page: global briefing first, then Nasdaq Intelligence, then the graded legacy outlook.
Used for the main page (latest brief) and for each brief in the archive. The look lives in design.py.
"""
import re
from datetime import date, datetime
from zoneinfo import ZoneInfo

import design
import facts as evidence
import scoring
from design import e

CET = ZoneInfo("Europe/Vienna")
H_NAME = {"next_day": "Next session", "next_week": "Next week", "next_month": "Next month"}
STEPS = ("ai", "discord", "records")  # entries of a run status that are not data sources


def page(title, body, prefix=""):
    return design.shell(title, body)


def _fmt(v, dec=2):
    if isinstance(v, (int, float)):
        if abs(v) >= 1000:
            return "{:,.1f}".format(v) if dec else "{:,.0f}".format(v)
        return ("%." + str(dec) + "f") % v
    return e(v)


def _fact(facts, source=None, label_has=None):
    for f in facts or []:
        if source and f["source"] != source:
            continue
        if label_has and label_has.lower() not in f["label"].lower():
            continue
        return f
    return None


OBSERVATIONS = (("macro", "Rates and macro"), ("geopolitics", "Geopolitics"),
                ("market_action", "Market"), ("company_news", "Companies"))
POLICY = (("summary", "Policy"), ("divergence", "Divergence"), ("financial_conditions", "Financial conditions"))
DEVELOPMENT = ("title", "topic", "region", "what_happened", "why_it_matters", "what_changed", "uncertain", "status", "evidence", "first_seen")
EVIDENCE = {"verified": "Verified data", "official": "Official source", "older": "Older data", "reported": "Reported only", "unconfirmed": "Unconfirmed"}
DOCUMENTS = ("official", "scheduled", "unofficial")  # kinds of fact whose value is a text
KIND_NOTES = {"expectation": "market expectation", "estimate": "model estimate", "unofficial": "unofficial"}
LEGACY_OUTLOOK = "Legacy Nasdaq-100 outlook"


def text(value):
    return value.strip() if isinstance(value, str) else ""


def records(value):
    return [x for x in value if isinstance(x, dict)] if isinstance(value, list) else []


def strings(value):
    return [text(x) for x in value if text(x)] if isinstance(value, list) else []


def nav_prefix(value):
    if isinstance(value, str) and re.fullmatch(r'/?(?:(?:[A-Za-z0-9_-]+|\.{1,2})/)*', value):
        return value
    return ""


def local_time(value):
    try:
        return datetime.fromisoformat(value).astimezone(CET)
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def day_label(b):
    made = local_time(_mapping(b).get("made_utc"))
    return made.strftime("%A %d %B %Y") if made else text(_mapping(b).get("id"))


def checked_narrative(value):
    """Keep flagged statements in the verification notice, out of the lead and digest."""
    b = dict(_mapping(value))
    flags = records(b.get("number_flags"))
    if not flags:
        return b
    for name in ("headline", "what_happened", "dominant_driver", "driver_reason", "leader", "leader_reason",
                 "cross_asset", "monetary_policy", "watch_list", "expectations", "uncertainties", "unconfirmed",
                 "scheduled_events", "fan_reason", "record_comment"):
        if name in b:
            b[name] = evidence.without_flagged(b[name], flags)
    for name in ("developments", "nasdaq_impact"):
        b[name] = [dict(row) for row in records(b.get(name))]
    # Filter only forecast prose on a copy. Numeric probabilities and cut points
    # are part of the grading contract, even if an unrelated claim used that number.
    b["outlook"] = {h: dict(row) for h, row in _mapping(b.get("outlook")).items() if isinstance(row, dict)}
    for forecast in b["outlook"].values():
        if "confidence_reason" in forecast:
            forecast["confidence_reason"] = evidence.without_flagged(text(forecast["confidence_reason"]), flags)
        if isinstance(forecast.get("scenarios"), list):
            forecast["scenarios"] = [dict(row) for row in records(forecast["scenarios"])]
            for scenario in forecast["scenarios"]:
                for field in ("text", "invalidation"):
                    if field in scenario:
                        scenario[field] = evidence.without_flagged(text(scenario[field]), flags)
    evidence.limit_unsourced(b, flags)
    for row in b["developments"] + b["nasdaq_impact"]:
        for k, v in row.items():
            if evidence.states_flagged(v, evidence.flags_on(flags, k)):
                row[k] = evidence.without_flagged(v, flags) or "Figure withheld pending verification."
    return b


def brief_view(value):
    """Make a presentation copy. Never rewrite a stored brief or its forecasts."""
    b = checked_narrative(value)
    for key in ("headline", "dominant_driver", "driver_reason", "leader", "leader_reason",
                "fan_reason", "slot_label", "ref_date", "record_comment", "cross_asset"):
        b[key] = text(b.get(key))
    w = _mapping(b.get("what_happened"))
    b["what_happened"] = {key: text(w.get(key)) for key in ("summary",) + tuple(k for k, _ in OBSERVATIONS)}
    for key in ("watch_list", "unconfirmed", "expectations", "uncertainties"):
        b[key] = strings(b.get(key))
    policy = _mapping(b.get("monetary_policy"))
    b["monetary_policy"] = {key: text(policy.get(key)) for key, _ in POLICY}
    b["developments"] = [d for d in ({k: text(x.get(k)) for k in DEVELOPMENT} | {"refs": strings(x.get("supporting_fact_ids"))}
                                     for x in records(b.get("developments"))) if d["title"] and (d["what_happened"] or d["why_it_matters"])]
    table = fact_table(b) or {}
    for d in b["developments"]:
        d["evidence"] = evidence.evidence_level(d["evidence"], [table[k] for k in d["refs"] if k in table])
    b["scheduled_events"] = [x for x in records(b.get("scheduled_events")) if text(x.get("event"))]
    b["posts_used"] = records(b.get("posts_used"))
    b["outlook"] = _mapping(b.get("outlook"))
    b["number_flags"] = [x for x in records(b.get("number_flags")) if "number" in x and "context" in x]
    b["numbers_checked"] = (isinstance(_mapping(value).get("number_flags"), list)
                            and len(b["number_flags"]) == len(value["number_flags"]))
    ov = _mapping(b.get("overlap_with_previous"))
    b["overlap_with_previous"] = {k: strings(ov.get(k)) for k in ("continuing", "new", "fading")}
    b["overlap_with_previous"]["echo_check"] = text(ov.get("echo_check"))
    return b


FACT_ID = re.compile(r'F[1-9][0-9]*')


def _fact_id(value):
    return isinstance(value, str) and bool(FACT_ID.fullmatch(value))


def fact_table(b):
    """{id: fact} from the tables that the engine saved inside the brief, or None if it saved none.

    Fact ids are renumbered in every run. Only these tables can say what an archived id meant, never the latest status."""
    b = _mapping(b)
    if "impact_facts" not in b and "snapshot" not in b:
        return None
    table, ambiguous = {}, set()
    for rows in (records(b.get("snapshot")), records(b.get("impact_facts"))):
        seen = set()
        for fact in rows:
            fid = fact.get("id")
            if not _fact_id(fid):
                continue
            # One identical row in each table is expected. Duplicates within a table are ambiguous.
            complete = all(text(fact.get(k)) for k in ("label", "as_of", "source"))
            document = fact.get("kind") in DOCUMENTS and text(fact.get("value"))
            if (not complete or not (document or scoring.finite_number(fact.get("value"))) or
                    fid in seen or table.setdefault(fid, fact) != fact):
                ambiguous.add(fid)
            seen.add(fid)
    return {fid: fact for fid, fact in table.items() if fid not in ambiguous}


def _supplied_ids(b, st):
    """Ids that every supplied fact list agrees on, or None without any list. For briefs that saved no own table."""
    known = None
    for source in (b, _mapping(st)):
        if "facts" not in source:
            continue
        ids = [f["id"] for f in records(source.get("facts")) if _fact_id(f.get("id"))]
        unique = {fid for fid in ids if ids.count(fid) == 1}
        known = unique if known is None else known & unique
    return known


def value_text(fact):
    """A value with its unit, such as 4.25%, $71.50 or 1.0841."""
    value, unit = fact.get("value"), text(fact.get("unit"))
    if fact.get("kind") in DOCUMENTS:
        return text(value).rstrip(".")
    if not scoring.finite_number(value):
        return ""
    if unit in ("%", "% implied", "% of GDP"):
        return "%s%%%s" % (_fmt(value), unit[1:])
    if unit in ("pct pts", "pts"):  # a difference has a sign, a credit spread does not
        return ("%+.2f pts" if "minus" in text(fact.get("label")).lower() else "%.2f pts") % value
    if unit in ("USD", "JPY", "CNY"):
        return "%.4f" % value if abs(value) < 10 else "%.2f" % value
    if unit == "contracts":
        return "{:+,.0f} contracts".format(value)
    if unit in ("k", "thousand"):
        return "{:,.0f}k".format(value)
    if unit.startswith("$"):
        return "$" + _fmt(value) + {"$ trillion": "tn", "$ billion": "bn"}.get(unit, unit[1:])
    return _fmt(value) + ("" if unit in ("", "index") else " " + unit)


def fact_text(fact):
    """One cited observation in words: what, how much, when and from where."""
    parts = [" ".join(x for x in (text(fact.get("label")), value_text(fact)) if x), text(fact.get("as_of")), text(fact.get("source"))]
    parts.append(KIND_NOTES.get(text(fact.get("kind")), ""))
    if text(fact.get("saved_utc")):
        parts.append("saved " + fact["saved_utc"][:10])
    return ", ".join(p for p in parts if p) + (" (old value)" if fact.get("stale") is True else "")


def human(value):
    """A stored choice such as next_month as readable text. Other text stays as it is."""
    value = text(value)
    return (value[:1].upper() + value[1:]).replace("_", " ") if re.fullmatch(r"[a-z]+(?:_[a-z]+)*", value) else value


def impacts(b, st=None):
    """Complete impact entries whose citations can all be resolved, or be named as unchecked."""
    b = _mapping(b)
    table = fact_table(b)
    if isinstance(st, dict) and "brief_id" in st and (not st["brief_id"] or st["brief_id"] != b.get("id")):
        st = None
    known = set(table) if table is not None else _supplied_ids(b, st)
    result = []
    for item in records(b.get("nasdaq_impact")):
        refs = item.get("fact_ids", item.get("supporting_fact_ids"))
        entry = {key: text(item.get(key)) for key in ("development", "significance", "direction", "horizon", "confidence")}
        entry["mechanism"] = text(item.get("transmission_mechanism", item.get("mechanism", item.get("transmission"))))
        if not all(entry.values()) or not isinstance(refs, list) or not refs:
            continue
        if not all(_fact_id(fid) and (known is None or fid in known) for fid in refs):
            continue
        refs = list(dict.fromkeys(refs))
        entry.update(refs=refs, checked=known is not None, evidence=[fact_text(table[fid]) for fid in refs] if table else [])
        result.append(entry)
    return result


def citation(entry):
    return ("Fact IDs" if entry["checked"] else "Cited fact IDs (table unavailable)"), ", ".join(entry["refs"])


def impact_rows(b, st=None):
    """The same entries as (label, value) rows."""
    return [(("Development", x["development"]), ("Transmission to Nasdaq-100", x["mechanism"]), ("Significance", human(x["significance"])),
             ("Direction", human(x["direction"])), ("Horizon", human(x["horizon"])), ("Confidence", human(x["confidence"])))
            + ((("Evidence", "; ".join(x["evidence"])),) if x["evidence"] else ()) + (citation(x),) for x in impacts(b, st)]


# Boards: (title, ((label, (source or (source, words in the label), next choice, ...)), ...)). The first fact found is shown.
MARKET_BOARDS = (
    ("Government bonds", (("US 2-year", (("US Treasury", "2-year"), "FRED DGS2")), ("US 10-year", (("US Treasury", "10-year"), "FRED DGS10")),
                          ("US 30-year", (("US Treasury", "30-year"),)), ("US 10-year minus 2-year", ("FRED T10Y2Y",)),
                          ("Euro area 10-year, AAA", ("ECB EA10Y",)), ("Germany 10-year, monthly", ("FRED IRLTLT01DEM156N",)), ("UK 10-year, monthly", ("FRED IRLTLT01GBM156N",)),
                          ("Japan 10-year, monthly", ("FRED IRLTLT01JPM156N",)))),
    ("Currencies", (("US dollar, broad index", ("FRED DTWEXBGS",)), ("Dollars per euro", ("ECB EURUSD", "FRED DEXUSEU")),
                    ("Yen per dollar", ("ECB USDJPY", "FRED DEXJPUS")), ("Dollars per pound", ("ECB GBPUSD", "FRED DEXUSUK")),
                    ("Yuan per dollar", ("ECB USDCNY", "FRED DEXCHUS")))),
    ("Commodities", (("Brent crude oil", ("FRED DCOILBRENTEU",)), ("WTI crude oil", ("FRED DCOILWTICO",)),
                     ("Natural gas, Henry Hub", ("FRED DHHNGSP",)), ("Copper, monthly", ("FRED PCOPPUSDM",)))),
    ("Equities, credit and volatility", (("S&P 500", ("FRED SP500",)), ("Nikkei 225", ("FRED NIKKEI225",)), ("VIX", ("Cboe VIX", "FRED VIXCLS")),
                                         ("High-yield credit spread", ("FRED BAMLH0A0HYM2",)), ("Investment-grade spread", ("FRED BAMLC0A0CM",)))))
POLICY_BOARDS = (
    ("Policy and money market rates", (("Fed funds, upper limit", ("FRED DFEDTARU",)), ("ECB deposit rate", ("FRED ECBDFR",)), ("SOFR", ("FRED SOFR",)),
                                       ("Fed minus ECB", (("computed from FRED", "ECB deposit"),)))),
    ("Liquidity and conditions", (("Financial conditions, Chicago Fed", ("FRED NFCI",)), ("Fed total assets", ("FRED WALCL",)),
                                  ("Fed reverse repo", ("FRED RRPONTSYD",)), ("10-year real yield", ("FRED DFII10",)),
                                  ("10-year breakeven inflation", ("FRED T10YIE",)))))
ECONOMY_BOARDS = (
    ("Prices", (("US CPI, y/y", (("BLS CUSR0000SA0", "y/y"),)), ("US core CPI, y/y", (("BLS CUSR0000SA0L1E", "y/y"),)),
                ("US core PCE, y/y", (("FRED PCEPILFE", "y/y"),)))),
    ("Jobs, growth and public debt", (("US unemployment rate", ("BLS LNS14000000",)), ("US payrolls, monthly change", ("BLS CES0000000001",)),
                                      ("US jobless claims, weekly", ("FRED ICSA",)), ("US retail sales", ("FRED RSAFS",)),
                                      ("US GDP growth, annualised", ("FRED A191RL1Q225SBEA",)), ("US public debt", ("US Treasury Fiscal Data",)))))
NASDAQ_BOARDS = (
    ("Nasdaq indicators", (("Nasdaq-100", ("FRED NASDAQ100",)), ("VXN", ("Cboe VXN", "FRED VXNCLS")), ("VXN minus VIX", (("computed from Cboe/FRED", "VXN minus VIX"),)),
                           ("Nasdaq-100 minus S&P 500, 5 sessions", (("computed from FRED", "last 5 sessions"),)), ("Implied correlation, COR1M", ("Cboe COR1M",)))),)


def _short_day(as_of):
    """9 Jan for a date, Nov 2025 for a month, Q3 2025 for a quarter, otherwise the text itself."""
    if re.fullmatch(r"\d{4}-Q[1-4]", as_of):
        return as_of[5:] + " " + as_of[:4]
    for pattern, shown in (("%Y-%m-%d", "%-d %b"), ("%Y-%m", "%b %Y")):
        try:
            return datetime.strptime(as_of, pattern).strftime(shown)
        except ValueError:
            continue
    return as_of


def _change(fact):
    """A change over more than one session keeps the day it is counted from. For the debt that is the usual case."""
    amount, since, day = text(fact.get("change")).partition(" since ")
    return amount.replace("-", "\u2212") + (since + _short_day(day) if since and fact.get("source") != "US Treasury Fiscal Data" else "")


def boards_html(facts, boards):
    """Small tables of observations. A row without data is left out, and so is a board without rows."""
    facts = [dict(f, source=text(f.get("source")), label=text(f.get("label"))) for f in records(facts) if scoring.finite_number(f.get("value"))]
    out = []
    for title, wanted in boards:
        rows = []
        for label, choices in wanted:
            fact = next((f for f in (_fact(facts, *((c,) if isinstance(c, str) else c)) for c in choices) if f), None)
            if fact:
                day = text(fact.get("as_of"))
                old = ' <span class="old">old value</span>' if fact.get("stale") is True else ""
                if text(fact.get("saved_utc")):
                    old += ' <span class="old">saved copy</span>'
                rows.append('<tr title="%s"><td>%s%s</td><td class="v">%s</td><td class="c">%s</td><td class="c">%s</td></tr>' % (
                    e(", ".join(x for x in (fact["source"], day) if x)), e(label), old, e(value_text(fact)),
                    e(_change(fact)), e(_short_day(day))))
        if rows:
            out.append('<div><h4>%s</h4><table>%s</table></div>' % (e(title), "".join(rows)))
    return '<div class="boards">%s</div>' % "".join(out) if out else ""


def _mapping(value):
    return value if isinstance(value, dict) else {}


def _iso_day(value):
    try:
        return date.fromisoformat(value).isoformat() == value
    except (TypeError, ValueError):
        return False


def _dated_closes(closes, ref_date):
    """Keep usable history through an exact, unambiguous reference close."""
    if not _iso_day(ref_date) or not isinstance(closes, (list, tuple)):
        return []
    by_day = {}
    for row in closes:
        if not isinstance(row, (list, tuple)) or len(row) != 2:
            continue
        day, value = row
        if not _iso_day(day) or day > ref_date:
            continue
        if not scoring.finite_number(value) or value <= 0:
            if day == ref_date:
                return []
            continue
        if day in by_day and by_day[day] != value:
            return []
        by_day[day] = value
    return sorted(by_day.items()) if ref_date in by_day else []


def _forecast(outlook, h, legacy_cuts=False):
    o = _mapping(_mapping(outlook).get(h))
    if o.get("reference_only") or scoring.cut_problem(o):
        return {}
    p = scoring.display_probs(o)
    if not p and not (legacy_cuts and "scenarios" not in o and "probs_normalized" not in o):
        return {}
    return dict(o, probs_normalized=p)


_OMITTED_REFERENCE = object()


def chart(closes, outlook, ref_note, ref_date=_OMITTED_REFERENCE):
    """Only legacy callers omitting the reference may use the final supplied date."""
    if ref_date is _OMITTED_REFERENCE and isinstance(closes, (list, tuple)) and closes:
        row = closes[-1]
        if isinstance(row, (list, tuple)) and len(row) == 2:
            ref_date = row[0]
    closes = _dated_closes(closes, ref_date)
    if len(closes) < 5:
        return ""
    o = _forecast(outlook, "next_day", legacy_cuts=True)
    p = o.get("probs_normalized") or {}
    last = closes[-1][1]
    lo_pct, up_pct = o.get("lower_pct"), o.get("upper_pct")
    has_band = bool(o)
    lo = last * (1 + lo_pct / 100) if has_band else last
    up = last * (1 + up_pct / 100) if has_band else last
    W, H, L, R, T, B = 680, 230, 8, 120, 14, 26
    n = len(closes)
    slot = (W - L - R) / n
    vals = [v for _, v in closes] + [lo, up]
    pad = (max(vals) - min(vals)) * 0.08 or 1
    ymin, ymax = min(vals) - pad, max(vals) + pad
    X = lambda i: L + i * slot
    Y = lambda v: T + (ymax - v) / (ymax - ymin) * (H - T - B)
    path = "M" + " L".join("%.1f %.1f" % (X(i), Y(v)) for i, (_, v) in enumerate(closes))
    hi = max(range(n), key=lambda i: closes[i][1])
    lw = min(range(n), key=lambda i: closes[i][1])
    xl, xn, bw, ext = X(n - 1), X(n), 14, 26
    d0 = datetime.fromisoformat(closes[0][0]).strftime("%-d %b")
    d1 = datetime.fromisoformat(closes[-1][0]).strftime("%-d %b")
    parts = ['<svg viewBox="0 0 %d %d" role="img" aria-label="Nasdaq-100 closes %s to %s%s">' % (
        W, H, d0, d1, ", next session bear below %s, bull above %s" % (_fmt(lo, 0), _fmt(up, 0)) if has_band else ""),
        '<line x1="%d" x2="%d" y1="%.1f" y2="%.1f" class="ref"/>' % (L, W - R + 30, Y(last), Y(last)),
        '<path d="%s" class="ln"/>' % path,
        '<circle cx="%.1f" cy="%.1f" r="2" class="pt"/><text x="%.1f" y="%.1f" class="lab" text-anchor="middle">%s</text>' % (X(hi), Y(closes[hi][1]), X(hi), Y(closes[hi][1]) - 7, _fmt(closes[hi][1], 0)),
        '<circle cx="%.1f" cy="%.1f" r="2" class="pt"/><text x="%.1f" y="%.1f" class="lab" text-anchor="middle">%s</text>' % (X(lw), Y(closes[lw][1]), X(lw), Y(closes[lw][1]) + 15, _fmt(closes[lw][1], 0))]
    if has_band:
        yu, yl = Y(up), Y(lo)
        parts += ['<line x1="%.1f" x2="%.1f" y1="%.1f" y2="%.1f" class="dash"/>' % (xl, xn - bw / 2, Y(last), Y(last)),
                  '<rect x="%.1f" y="%.1f" width="%d" height="%d" class="zu"/>' % (xn - bw / 2, yu - ext, bw, ext),
                  '<rect x="%.1f" y="%.1f" width="%d" height="%.1f" class="zn"/>' % (xn - bw / 2, yu, bw, max(1, yl - yu)),
                  '<rect x="%.1f" y="%.1f" width="%d" height="%d" class="zb"/>' % (xn - bw / 2, yl, bw, ext),
                  '<text x="%.1f" y="%.1f" class="pu">%s%%</text>' % (xn + bw / 2 + 8, yu - ext / 2 + 4, _fmt(p.get("bull"), 0)),
                  '<text x="%.1f" y="%.1f" class="pn">%s%%</text>' % (xn + bw / 2 + 8, (yu + yl) / 2 + 4, _fmt(p.get("base"), 0)),
                  '<text x="%.1f" y="%.1f" class="pb">%s%%</text>' % (xn + bw / 2 + 8, yl + ext / 2 + 4, _fmt(p.get("bear"), 0)),
                  '<text x="%.1f" y="%.1f" class="lab">%s</text>' % (xn + bw / 2 + 44, yu + 4, _fmt(up, 0)),
                  '<text x="%.1f" y="%.1f" class="lab">%s</text>' % (xn + bw / 2 + 44, yl + 4, _fmt(lo, 0))]
    parts += ['<circle cx="%.1f" cy="%.1f" r="3.5" class="now"/>' % (xl, Y(last)),
              '<text x="%d" y="%d" class="lab">%s</text>' % (L, H - 6, d0),
              '<text x="%.1f" y="%d" class="lab" text-anchor="end">%s</text>' % (xl - 4, H - 6, d1),
              '<text x="%.1f" y="%d" class="lab" text-anchor="middle">next</text>' % (xn, H - 6) if has_band else "", "</svg>"]
    note = ("White line: daily closes. The bar on the right is the next session measured from the %s close: red below %s, grey between, "
            "green above %s, with the engine's odds beside each part.%s" % (d1, _fmt(lo, 0), _fmt(up, 0), e(ref_note))) if has_band else "White line: daily closes."
    return ('<section class="ch"><h2>Nasdaq-100 · last %d sessions%s</h2><div class="chartbox">%s</div><p class="note">%s</p></section>'
            % (n, " and the next session's range" if has_band else "", "".join(parts), note))


def _inv(t):
    t = (t or "").strip().rstrip(".")
    for pre in ("Invalid if ", "invalid if ", "Invalidated if ", "If "):
        if t.startswith(pre):
            t = t[len(pre):]
    return (t[:1].lower() + t[1:] if t[:2] != t[:2].upper() else t) + "."


def fan(closes, outlook, rates, ref_date, run_day="", why=""):
    """Outlook fan: last 10 closes, then the engine's bear/base/bull zones at 1, 5 and 21 sessions, in index points.
    Faint dashed edge: historical 10th to 90th percentile move in the same VIX range."""
    hz = [("next_day", 1, "Next session"), ("next_week", 5, "1 week"), ("next_month", 21, "1 month")]
    out = {h: _forecast(outlook, h) for h, _, _ in hz}
    hz = [(h, k, lab) for h, k, lab in hz if out[h]]
    hist = _dated_closes(closes, ref_date)[-10:]
    if len(hist) < 3 or not hz:
        return ""
    last = hist[-1][1]
    rh = _mapping(_mapping(rates).get("horizons"))
    W, H, L, R, T, B = 680, 300, 8, 96, 18, 28
    xh = 150  # width of the history stub
    x0 = L + xh
    wf = W - R - x0
    X = lambda k: x0 + wf * (k / 21) ** 0.5
    pts = []
    for h, k, _ in hz:
        o = out[h]
        q = _mapping(_mapping(rh.get(h)).get("same_regime"))
        pts.append((k, o["lower_pct"], o["upper_pct"], q.get("p10"), q.get("p90")))
    # A continuous historical envelope needs both quantiles at every plotted horizon.
    show_history = all(scoring.finite_number(c) and scoring.finite_number(d) and c <= d
                       for _, _, _, c, d in pts)
    lv = [v for _, v in hist]
    for _, a, b, c, d in pts:
        values = (a, b, c, d) if show_history else (a, b)
        lv.extend(last * (1 + pct / 100) for pct in values)
    if not all(scoring.finite_number(v) for v in lv):
        return ""
    pad = (max(lv) - min(lv)) * 0.06 or 1
    ymin, ymax = min(lv) - pad, max(lv) + pad
    if not scoring.finite_number(ymax - ymin) or ymax <= ymin:
        return ""
    Y = lambda pct: T + (ymax - last * (1 + pct / 100)) / (ymax - ymin) * (H - T - B)
    Yv = lambda v: T + (ymax - v) / (ymax - ymin) * (H - T - B)
    poly = lambda top, bot: " ".join("%.1f,%.1f" % (X(k), Y(v)) for k, v in top) + " " + " ".join("%.1f,%.1f" % (X(k), Y(v)) for k, v in reversed(bot))
    lower = [(0, 0)] + [(k, a) for k, a, b, c, d in pts]
    upper = [(0, 0)] + [(k, b) for k, a, b, c, d in pts]
    sh = (xh - 10) / max(1, len(hist) - 1)
    hp = "M" + " L".join("%.1f %.1f" % (L + i * sh, Yv(v)) for i, (_, v) in enumerate(hist))
    g = ['<svg viewBox="0 0 %d %d" role="img" aria-label="Outlook fan for the Nasdaq-100 from the %s close">' % (W, H, e(ref_date)),
         '<line x1="%d" x2="%d" y1="%.1f" y2="%.1f" class="ref"/>' % (L, W - R, Yv(last), Yv(last)),
         '<polygon points="%s" class="fn"/>' % poly(upper, lower)]
    if show_history:
        bear_edge = [(0, 0)] + [(k, min(c, a)) for k, a, b, c, d in pts]
        bull_edge = [(0, 0)] + [(k, max(d, b)) for k, a, b, c, d in pts]
        g += ['<polygon points="%s" class="fb"/>' % poly(lower, bear_edge),
              '<polygon points="%s" class="fu"/>' % poly(bull_edge, upper)]
        for index in (3, 4):
            edge = [(0, 0)] + [(point[0], point[index]) for point in pts]
            g.append('<polyline points="%s" class="edge"/>' % " ".join(
                "%.1f,%.1f" % (X(k), Y(v)) for k, v in edge))
    g += ['<polyline points="%s" class="lb"/>' % " ".join("%.1f,%.1f" % (X(k), Y(v)) for k, v in lower),
          '<polyline points="%s" class="lu"/>' % " ".join("%.1f,%.1f" % (X(k), Y(v)) for k, v in upper),
          '<path d="%s" class="ln"/>' % hp]
    for (h, k, lab), (_, a, b, c, d) in zip(hz, pts):
        x = X(k)
        pr = out[h].get("probs_normalized") or {}
        g.append('<line x1="%.1f" x2="%.1f" y1="%d" y2="%d" class="tick"/>' % (x, x, T, H - B))
        g.append('<text x="%.1f" y="%d" class="lab" text-anchor="middle">%s</text>' % (x, H - 8, lab))
        g.append('<text x="%.1f" y="%.1f" class="pu" text-anchor="%s">%s%%</text>' % (x - (8 if k == 21 else 0), Y(b) - 6, "end" if k == 21 else "middle", _fmt(pr.get("bull"), 0)))
        g.append('<text x="%.1f" y="%.1f" class="pb" text-anchor="%s">%s%%</text>' % (x - (8 if k == 21 else 0), Y(a) + 14, "end" if k == 21 else "middle", _fmt(pr.get("bear"), 0)))
        g.append('<circle cx="%.1f" cy="%.1f" r="2.5" class="cu"/><circle cx="%.1f" cy="%.1f" r="2.5" class="cb"/>' % (x, Y(b), x, Y(a)))
    k, a, b, c, d = pts[-1]
    xr = X(k) + 10
    g += ['<text x="%.1f" y="%.1f" class="lab">%s</text>' % (xr, Y(b) + 4, _fmt(last * (1 + b / 100), 0)),
          '<text x="%.1f" y="%.1f" class="lab">%s</text>' % (xr, Y(a) + 4, _fmt(last * (1 + a / 100), 0)),
          '<text x="%.1f" y="%.1f" class="pn">%s%%</text>' % (xr, (Y(a) + Y(b)) / 2 + 4, _fmt((out[hz[-1][0]].get("probs_normalized") or {}).get("base"), 0)),
          '<circle cx="%.1f" cy="%.1f" r="3.5" class="now"/>' % (x0, Yv(last)),
          '<text x="%.1f" y="%.1f" class="lab" text-anchor="middle">%s</text>' % (x0, Yv(last) + 18, _fmt(last, 0)),
          '<text x="%.1f" y="%.1f" class="lab" text-anchor="middle">%s close</text>' % (x0, Yv(last) + 31, datetime.fromisoformat(hist[-1][0]).strftime("%-d %b")),
          '<text x="%d" y="%d" class="lab">%s</text>' % (L, H - 8, datetime.fromisoformat(hist[0][0]).strftime("%-d %b")),
          "</svg>"]
    first_horizon = hz[0][0]
    first = out[first_horizon]
    note = "Grey marks the engine's base case. Red and green mark bear and bull odds. "
    if show_history:
        note += "Dashed lines show the historical 10th and 90th percentiles for the same VIX range. "
    reference_value = _fmt(last, 0) if last == int(last) else format(last, ",")
    note += ("Measured from the %s close of %s. These scenarios are graded on the cash index. QQQ and NQ returns can differ. "
             "%s · bear below %s, bull above %s." % (e(ref_date), reference_value, H_NAME[first_horizon],
             _fmt(last * (1 + first["lower_pct"] / 100), 0), _fmt(last * (1 + first["upper_pct"] / 100), 0)))
    return '<section class="ch"><h2>Outlook fan · Nasdaq-100%s</h2><div class="chartbox">%s</div>%s<p class="note">%s</p></section>' % (" · " + e(run_day) + " run" if run_day else "", "".join(g), '<p class="why">%s</p>' % e(why) if why else "", note)


def outlook_html(b):
    out = []
    order = [("next_day", True), ("next_week", False), ("next_month", False)]
    outlook = _mapping(b.get("outlook"))
    for h, open_ in order:
        o = _mapping(outlook.get(h))
        if not o:
            continue
        if o.get("reference_only"):
            out.append('<div class="hz"><p>%s-session historical comparison only · earlier forecast %s stands; no new forecast issued.</p></div>' %
                       (scoring.HORIZONS[h], e(o.get("source_brief"))))
            continue
        sc = dict(scoring.scenario_items(o.get("scenarios")))
        items = ""
        for c, k in (("b", "bear"), ("n", "base"), ("u", "bull")):
            s = sc.get(k)
            if not s:
                continue
            inv = s.get("invalidation")
            off = '<small>Off if %s</small>' % e(_inv(inv)) if isinstance(inv, str) and inv.strip() else ""
            items += '<li class="%s"><p>%s</p>%s</li>' % (c, e(s.get("text")), off)
        p = scoring.display_probs(o)
        bad_cuts = scoring.cut_problem(o)
        if bad_cuts or not p:
            reason = "invalid cut points" if bad_cuts else "invalid probabilities"
            out.append('<div class="hz"><p>%s · not gradable (%s)</p><p class="mid">%s</p><ol class="if">%s</ol></div>' % (
                "%s-session unavailable forecast" % scoring.HORIZONS[h], reason, e(o.get("confidence_reason")), items))
            continue
        hp = scoring.probability_map(o.get("history_probs"))
        pb, pn, pu = (float(p[k]) for k in scoring.BUCKET_NAMES)
        strip = "".join('<i class="%s" style="flex:%s">%s</i>' % (c, v, _fmt(v, 0) if v >= 8 else "") for c, v in (("b", pb), ("n", pn), ("u", pu)))
        hist = ""
        if hp:
            hist = '<span class="hist" aria-label="History %s%%, %s%%, %s%%">%s</span>' % (
                _fmt(hp["bear"], 0), _fmt(hp["base"], 0), _fmt(hp["bull"], 0),
                "".join('<i class="%s" style="flex:%s"></i>' % (c, hp[k]) for c, k in (("b", "bear"), ("n", "base"), ("u", "bull"))))
        tot = pb + pn + pu
        cuts = '<span class="cuts"><em style="left:%.0f%%">%+.1f%%</em><em style="left:%.0f%%">%+.1f%%</em></span>' % (
            pb / tot * 100, o["lower_pct"], (pb + pn) / tot * 100, o["upper_pct"])
        out.append('<details class="hz"%s><summary><span class="hl">%s</span><span class="strip" aria-label="Bear %s%%, base %s%%, bull %s%%">%s</span>%s%s</summary><ol class="if">%s</ol></details>' % (
            " open" if open_ else "", H_NAME[h], _fmt(pb, 0), _fmt(pn, 0), _fmt(pu, 0), strip, hist, cuts, items))
    if not out:
        return ""
    return ('<section class="outlook"><h2>Outlook · Nasdaq-100 from the %s close</h2>%s<p class="note">Thick line: the engine\'s odds for bear, base and bull. '
            'Thin line: how often each happened historically with VIX in the same range. Tap a horizon for the conditions.</p></section>' % (e(b.get("ref_date")), "".join(out)))


def calendar_html(b, st):
    """Events the briefing selected, then the official calendar and earnings dates of the run."""
    out = []
    if b["scheduled_events"]:
        out.append('<table class="stack"><thead><tr><th>When (CET/CEST)</th><th>Event</th><th>Why it matters</th></tr></thead><tbody>%s</tbody></table>' % "".join(
            '<tr><td class="n">%s</td><td>%s</td><td class="mid">%s</td></tr>' % (e(text(x.get("when_vienna"))), e(text(x["event"])), e(text(x.get("why_it_matters"))))
            for x in b["scheduled_events"][:8]))
    official = [x for x in records(st.get("calendar")) if text(x.get("event"))][:14]
    if official:
        out.append('<details class="more"%s><summary>Official release calendar, next 14 days</summary><table class="stack"><tbody>%s</tbody></table></details>' % (
            "" if out else " open", "".join('<tr><td class="n">%s</td><td>%s</td><td class="muted small">%s</td></tr>' % (
                e(text(x.get("when_vienna"))), e(text(x["event"])), e(text(x.get("source")))) for x in official)))
    expected = [x for x in records(st.get("consensus")) if text(x.get("event"))][:14]
    if expected:
        out.append('<details class="more"><summary>Major releases worldwide with forecasts (unofficial calendar)</summary><table class="stack"><thead>'
                   '<tr><th>When (CET/CEST)</th><th>Economy</th><th>Event</th><th>Forecast</th><th>Previous</th></tr></thead><tbody>%s</tbody></table></details>' % "".join(
            '<tr><td class="n">%s</td><td>%s</td><td>%s</td><td data-label="Forecast" class="n">%s</td><td data-label="Previous" class="n">%s</td></tr>' % tuple(
                e(text(x.get(k)) or ("USD" if k == "currency" else "–")) for k in ("when_vienna", "currency", "event", "forecast", "previous")) for x in expected))
    earnings = [x for x in records(st.get("earnings")) if text(x.get("ticker")) and text(x.get("day"))][:8]
    if earnings:
        out.append('<details class="more"><summary>Next earnings of large technology companies</summary><table class="stack"><tbody>%s</tbody></table></details>' % "".join(
            '<tr><td class="n">%s</td><td>%s</td><td class="muted small">%s</td></tr>' % (e(x["day"]), e(x["ticker"]), e(text(x.get("timing")) or "time not given")) for x in earnings))
    if b["watch_list"]:
        out.append('<div><h4>Watch</h4><ul>%s</ul></div>' % _items(b["watch_list"][:4]))
    return "".join(out)


def _items(values):
    return "".join("<li>%s</li>" % e(x) for x in values)


def _details(rows):
    return '<dl>%s</dl>' % ''.join('<dt>%s</dt><dd>%s</dd>' % (e(label), e(value)) for label, value in rows)


def developments_html(b):
    """Each major development: what happened, why it matters, what changed and what is still uncertain."""
    table = fact_table(b) or {}
    out = []
    for d in b["developments"]:
        tags = [("strong", human(d["status"]))] if d["status"] else []
        tags.append(("weak" if d["evidence"] in ("older", "reported", "unconfirmed") else "", EVIDENCE.get(d["evidence"], "Evidence not stated")))
        tags += [("", human(d[k])) for k in ("region", "topic") if d[k]]
        lines = [(label, d[key]) for key, label in (("why_it_matters", "Why it matters"), ("what_changed", "What changed"), ("uncertain", "Still uncertain")) if d[key]]
        evidence = [fact_text(table[fid]) for fid in dict.fromkeys(d["refs"]) if fid in table]
        if d["first_seen"] and d["status"] != "new":
            evidence.append("first covered on " + d["first_seen"])
        out.append('<article class="dev"><h3>%s</h3><div class="tags">%s</div>%s%s%s</article>' % (
            e(d["title"]), "".join('<span class="%s">%s</span>' % (("tag " + cls).strip(), e(label)) for cls, label in tags),
            "<p>%s</p>" % e(d["what_happened"]) if d["what_happened"] else "",
            "".join('<p><span class="k">%s:</span> %s</p>' % (label, e(value)) for label, value in lines),
            '<p class="ev">Evidence: %s</p>' % e("; ".join(evidence)) if evidence else ""))
    return "".join(out)


def interpretation_html(b):
    parts = []
    if b["dominant_driver"] or b["driver_reason"]:
        parts.append('<div class="driver"><div><h4>Dominant driver</h4><strong>%s</strong><p class="mid">%s</p></div></div>' % (e(human(b["dominant_driver"])), e(b["driver_reason"])))
    if b["uncertainties"]:
        parts.append('<div><h4>What could change this view</h4><ul>%s</ul></div>' % _items(b["uncertainties"]))
    return "".join(parts)


def global_html(b, primary=True, meta=""):
    """Render a normalized brief independently of market prices and forecasts."""
    w = b["what_happened"]
    day = day_label(b)
    parts = ['<section class="hero" id="briefing"><p class="kicker">Global Briefing%s</p>' % (" · " + e(day) if day else "")]
    if b["headline"]:
        parts.append(('<h1>%s</h1>' if primary else '<p class="big">%s</p>') % e(b["headline"]))
    if w["summary"]:
        parts.append('<p class="lead">%s</p>' % e(w["summary"]))
    parts.append('<p class="scope">%sCoverage is limited to the inputs available for this run.</p></section>' % meta)
    parts.append(design.row("Major developments", developments_html(b), "developments"))
    rows = [(label, w[key]) for key, label in OBSERVATIONS if w[key]]
    if rows:
        parts.append(design.row("Observations", _details(rows)))
    elif not w["summary"] and not b["developments"]:
        parts.append(design.row("Observations", '<p class="mid">No observation summary available.</p>'))
    parts.append(design.row("Unconfirmed", '<ul>%s</ul><p class="note">Headlines only. No primary source in the inputs supports them.</p>' % _items(b["unconfirmed"])
                            if b["unconfirmed"] else ""))
    parts.append(design.row("Interpretation", interpretation_html(b)))
    return ''.join(parts)


BOARD_NOTE = '<p class="note">Each row shows the latest value, change from the previous observation and date. Series are published with different delays.</p>'


def policy_html(b, facts):
    rows = [(label, b["monetary_policy"][key]) for key, label in POLICY if b["monetary_policy"][key]]
    out = [_details(rows)] if rows else []
    out.append(boards_html(facts, POLICY_BOARDS))
    if b["expectations"]:
        out.append('<div><h4>What markets and models expect</h4><ul>%s</ul><p class="note">Actual outcomes can differ from these estimates.</p></div>' % _items(b["expectations"]))
    return "".join(out)


def nasdaq_html(b, st=None, facts=None):
    out = []
    if b["leader"] or b["leader_reason"]:
        out.append('<div class="driver"><div><h4>Market leadership</h4><strong>%s</strong><p class="mid">%s</p></div></div>' % (e(human(b["leader"])), e(b["leader_reason"])))
    entries = impacts(b, st)
    for x in entries:
        label, ids = citation(x)
        out.append('<article class="dev"><h3>%s</h3><div class="tags"><span class="tag strong">%s for the Nasdaq-100</span><span class="tag">Significance: %s</span>'
                   '<span class="tag">Horizon: %s</span><span class="tag">Confidence: %s</span></div><p><span class="k">Transmission:</span> %s</p>%s<p class="ev">%s: %s</p></article>' % (
                       e(x["development"]), e(human(x["direction"])), e(human(x["significance"])), e(human(x["horizon"])), e(human(x["confidence"])), e(x["mechanism"]),
                       '<p class="ev">Evidence: %s</p>' % e("; ".join(x["evidence"])) if x["evidence"] else "", e(label), e(ids)))
    out.append('<p class="note">Direction describes a potential effect. Prices can move differently as other conditions change.</p>' if entries else
               '<p class="mid">No separate impact assessment available.</p>')
    out.append(boards_html(facts, NASDAQ_BOARDS))
    positions = [f for f in records(facts) if f.get("source") == "CFTC" and scoring.finite_number(f.get("value"))]
    if positions:
        out.append('<div><h4>NQ futures positioning</h4><ul>%s</ul>'
                   '<p class="note">Weekly long contracts minus shorts. Positions can reflect hedges and may have changed since the report.</p></div>'
                   % _items([fact_text(f) for f in positions]))
    return design.row("Nasdaq Intelligence", "".join(out), "nasdaq", "brief-title")


def legacy_heading():
    return '<section class="panel"><h2 class="brief-title">%s</h2><p class="mid">Conditional scenarios for the Nasdaq-100.</p></section>' % LEGACY_OUTLOOK


def freshness_note(b, st):
    """Tell the reader when the newest run produced no briefing, so an older one is not mistaken for today's."""
    ai = _mapping(_mapping(st.get("status")).get("ai"))
    run, made = local_time(st.get("utc")), local_time(b.get("made_utc"))
    if run and made and run > made and (ai.get("ok") is False or ("brief_id" in st and not st["brief_id"])):
        return '<p class="notice">The run of %s could not produce a new briefing. This is the most recent one. The figures below may be newer than its text.</p>' % e(run.strftime("%A %d %B, %H:%M"))
    return ""


def source_health(status):
    """The data sources of a run status. The AI call and the Discord post are steps of the run and do not count as sources."""
    return [v for k, v in _mapping(status).items() if k not in STEPS and isinstance(v, dict)]


def render(b, st=None, prefix="", extra=()):
    """The page body. st is the status of the newest run, for the latest brief only. An archived page uses what its brief saved.
    extra holds more sections as (anchor, short name, html)."""
    b = brief_view(b)
    st = _mapping(st)
    made = local_time(b.get("made_utc"))
    prefix = nav_prefix(prefix)
    # An empty current feed is a real outage, not an invitation to relabel an old snapshot as current.
    facts = records(st["facts"]) if "facts" in st else records(b.get("snapshot"))
    health = source_health(st.get("status"))
    meta = ("Made %s. " % made.strftime("%H:%M %Z") if made else "") + (
        "%d of %d sources worked. " % (sum(v.get("ok") is True for v in health), len(health)) if health else "")
    sections = [("briefing", "Briefing", freshness_note(b, st) + global_html(b, meta=e(meta)))]
    if b["developments"]:
        sections.append(("developments", "Developments", ""))
    if b["number_flags"]:
        sections.append(("", "", design.row("Unverified figures", '<ul>%s</ul>' % ''.join(
            '<li>%s · %s</li>' % (e(f["number"]), e(f["context"])) for f in b["number_flags"]))))
    # The Nasdaq-100 itself is shown in its own section, below the global picture.
    sections.append(("policy", "Policy", design.row("Monetary policy and financial conditions", policy_html(b, facts), "policy")))
    markets = boards_html(facts, MARKET_BOARDS)
    cross = ('<div><h4>Interpretation</h4><p>%s</p></div>' % e(b["cross_asset"]) if b["cross_asset"] else "") + (markets + BOARD_NOTE if markets else "")
    sections.append(("markets", "Markets", design.row("Cross-asset conditions", cross, "markets")))
    sections.append(("economy", "Economy", design.row("Economic data", boards_html(facts, ECONOMY_BOARDS), "economy")))
    sections.append(("calendar", "Calendar", design.row("Economic calendar", calendar_html(b, st), "calendar")))
    sections.append(("nasdaq", "Nasdaq", nasdaq_html(b, st, facts)))
    outlook = outlook_html(b)
    if outlook:
        week = _mapping(b["outlook"].get("next_week"))
        chart_html = fan(st["ndx_recent"], b["outlook"], st.get("rates"), b["ref_date"], made.strftime("%-d %b") if made else "",
                         b["fan_reason"] or text(week.get("confidence_reason"))) if st.get("ndx_recent") else ""
        sections.append(("outlook", "Outlook", design.row(LEGACY_OUTLOOK, '<p class="mid">Conditional scenarios for the Nasdaq-100. Code grades them later.</p>'
                                                          + chart_html + outlook, "outlook", "brief-title")))
    sections += extra
    toc = '<nav class="toc" aria-label="Sections">%s</nav>' % "".join('<a href="#%s">%s</a>' % (a, label) for a, label, body in sections if a and (body or a == "developments"))
    foot = [b["slot_label"]] if b["slot_label"] else []
    if b["ref_date"]:
        foot.append("Nasdaq-100 reference close " + b["ref_date"])
    return ''.join([design.header("" if prefix else "latest", prefix), toc] + [body for _, _, body in sections] + [
        '<footer>%s<span>The Sources page describes the latest run. Archived citations use the evidence saved with each brief. Headlines may be unconfirmed. Scenarios are conditional. This is not investment advice.</span></footer>' % (
            '<span>%s</span>' % e(' · '.join(foot)) if foot else '')])
