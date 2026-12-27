"""
Facts table, cross-source checks and the unsourced-number check.

Every number the engine shows is a fact with a value, unit, as-of date and source.
The model may only use numbers that appear in its inputs. After the model answers,
check_numbers() lists any figure in the brief that matches nothing it was given.
"""
import json, re
from datetime import date, datetime, timedelta, timezone
import scoring

# ---------- text ----------
STOPWORDS = frozenset("a an the its his her their has have is are was were".split())


def _words(text):
    """Keep ordered names and descriptors, including short names. Normalize equivalent bond terms."""
    text = re.sub(r"\bu\.(s|k)\.", r"u\1", str(text).lower()).translate(CURRENCY_WORDS)
    text = MATURITY.sub(lambda m: "term%s%s" % (COUNTS.get(m[1], m[1]), m[2][0]), text)
    # Index identifiers and reporting years are part of the name even when
    # the measurement in a continuing story changes between briefings.
    text = re.sub(r"\b(s&p|nasdaq|russell|ftse|stoxx|nikkei|dax)[ -]+(\d+)\b", r"\1index\2", text)
    text = re.sub(r"\b((?:19|20)\d\d)\b(?![.%]\d)", r"year\1", text)
    return [_stem(w) for w in re.findall(r"[^\W_]+", text) if not w.isdigit() and w not in STOPWORDS]


def _qualifiers(title):
    """Short country names, polarity and negation are material even in near-identical titles."""
    text = re.sub(r"\bu\.(s|k)\.", r"u\1", str(title).lower())
    words = set(re.findall(r"[a-z]+", text))
    return (words & {"us", "uk", "eu", "fed", "ecb", "boj", "boe", "pboc"},
            bool(words & {"not", "no", "never", "denies", "without"}),
            bool(words & {"cut", "cuts", "cutting", "fell", "falls", "fall", "lower", "lowers", "down", "slows", "drop", "drops"}),
            bool(words & {"rise", "rises", "rose", "hike", "hikes", "raises", "raise", "higher", "up", "accelerates"}))


SAME_WORD = {"keep": "hold", "kept": "hold", "leav": "hold", "maintain": "hold", "held": "hold"}
CURRENCY_WORDS = str.maketrans({"$": " dollar ", "€": " euro ", "£": " pound ", "¥": " yen ", "₹": " rupee "})
QUANTITY = re.compile(r"[+−-]?\d+(?:,\d{3})*(?:\.\d+)?%?")
COUNTS = {"one": "1", "two": "2", "three": "3", "five": "5", "seven": "7", "ten": "10", "twenty": "20", "thirty": "30"}
MATURITY = re.compile(r"\b(\d{1,3}|%s)[\s-]*(y|yr|year|month|week)s?\b" % "|".join(COUNTS), re.I)


def _stem(word):
    """Enough to match plurals and common verb forms, such as prices and price or raises and raised."""
    if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
        word = word[:-1]
    for ending in ("ing", "ed", "e"):
        if len(word) > len(ending) + 3 and word.endswith(ending):
            word = word[: -len(ending)]
            break
    return SAME_WORD.get(word, word)


def similar(a, b, threshold=0.6, numbers=True):
    """Do not drop a report when a name, subject, maturity, currency or material qualifier changes.
    Only a few filler words may differ. The threshold limits how much filler we ignore."""
    if numbers and QUANTITY.findall(str(a)) != QUANTITY.findall(str(b)):
        return False
    if _qualifiers(a) != _qualifiers(b):
        return False
    x, y = _words(a), _words(b)
    def material(words):
        return [w for w in words if w not in {"again", "still"}]
    terms = material(x)
    return bool(terms) and terms == material(y) and len(terms) / max(len(x), len(y)) >= threshold


def same_story(a, b, numbers=False):
    """Use location and topic when both are given. A new figure can update an ongoing story."""
    for k in ("region", "topic"):
        x, y = a.get(k), b.get(k)
        if isinstance(x, str) and isinstance(y, str) and x.strip() and y.strip() and x.strip().casefold() != y.strip().casefold():
            return False
    return similar(a["title"], b["title"], numbers=numbers)


def evidence_level(claimed, rows):
    """Limit a label to the kind of evidence cited. This cannot verify the sentence itself.

    A row without a kind is a figure from an official source. Expectations, model estimates and unofficial
    calendars support neither label. Official rows that are old or came from a saved copy give "older"."""
    if claimed not in ("verified", "official"):
        return claimed

    def supports(rows):
        figure = any(not r.get("kind") and type(r.get("value")) in (float, int) for r in rows)
        document = any(r.get("kind") in ("official", "scheduled") for r in rows)
        ranked = (("verified", figure), ("official", document))
        return next((level for level, ok in (ranked if claimed == "verified" else ranked[::-1]) if ok), None)

    current = supports([r for r in rows if not r.get("stale") and not r.get("saved_utc")])
    return current or ("older" if supports(rows) else "unconfirmed")


# ---------- facts ----------
# Days after which the newest value of a series counts as stale. A month or quarter is dated by its first day.
STALE_DAYS = {"daily": 5, "daily-late": 12, "weekly": 14, "monthly": 110, "quarterly": 280}


def age_in_days(as_of, now):
    """Days between an as-of date (YYYY-MM-DD, YYYY-MM or YYYY-Q3) and now, or None if there is no such date."""
    m = re.match(r"(\d{4})-(?:(\d\d)(?:-(\d\d))?|Q([1-4]))$", str(as_of))
    try:
        return (now.date() - date(int(m.group(1)), int(m.group(2) or 3 * int(m.group(4)) - 2), int(m.group(3) or 1))).days if m else None
    except (TypeError, ValueError):
        return None


def period(day, every):
    """FRED dates a month or quarter by its first day. Name the period instead, or it would look like one day's value."""
    if every == "quarterly":
        return "%s-Q%d" % (day[:4], (int(day[5:7]) + 2) // 3)
    return day[:7] if every == "monthly" else day


def _last(obs):
    return obs[-1] if obs else None


def _since(o):
    """Names the start of a change that spans more than one session. Such a change is not a daily move."""
    return " since " + o["chg_from"] if o.get("chg_from") else ""


def build_facts(s):
    """Flat list of facts from the structured data. Code computes every value."""
    F = []
    try:
        now = datetime.fromisoformat(s["generated_utc"])
    except (KeyError, TypeError, ValueError):
        now = None

    def add(label, value, unit, as_of, source, change=None, group="Markets", every="daily", *, parts=(), kind=None):
        if value is None:
            return
        F.append({"id": "F%d" % (len(F) + 1), "group": group, "label": label, "value": value, "unit": unit,
                  "change": change, "as_of": as_of, "source": source})
        if kind:
            F[-1]["kind"] = kind
        reused = s.get("reused") or {}
        saved = [reused.get(part) or reused.get(part.partition(":")[0]) for part in parts]
        if any(saved):
            F[-1]["saved_utc"] = min(t for t in saved if t)
        age = age_in_days(as_of, now) if now else None
        if age is not None and age > STALE_DAYS[every]:
            F[-1]["stale"] = True

    def newest(rows):
        return (_last(rows) or {}).get("date", "")

    fred = s.get("fred") or {}
    t = _last(s.get("treasury")) or {}
    fallback = []
    for tenor, sid in (("2 Yr", "DGS2"), ("10 Yr", "DGS10"), ("30 Yr", None)):
        # Dates and missing tenors vary independently across the two providers.
        if t.get(tenor) is None or t["date"] < newest((fred.get(sid) or {}).get("observations")):
            if sid:
                fallback.append((sid, "Rates"))
            continue
        ch = t.get(tenor + " chg_bp")
        add(tenor.split()[0] + "-year Treasury yield", t[tenor], "%", t["date"], "US Treasury",
            None if ch is None else "%+.1f bp" % ch + _since(t), "Rates", parts=("treasury",))
    order = [("NASDAQ100", "Markets"), ("SP500", "Markets"), ("VIXCLS", "Volatility"), ("VXNCLS", "Volatility"),
             ("DFII10", "Rates"), ("T10YIE", "Rates"), ("T10Y2Y", "Rates"), ("BAMLH0A0HYM2", "Credit"),
             ("DCOILBRENTEU", "Commodities"), ("DCOILWTICO", "Commodities")]
    order += fallback
    cboe = s.get("cboe_idx") or {}
    cb_have = {sym for sym, sid in (("VIX", "VIXCLS"), ("VXN", "VXNCLS")) if sym in cboe
               and newest(cboe[sym]["observations"]) >= newest((fred.get(sid) or {}).get("observations"))}
    for sid, grp in order:
        if sid not in fred or (sid == "VIXCLS" and "VIX" in cb_have) or (sid == "VXNCLS" and "VXN" in cb_have):
            continue  # same number from Cboe is shown; FRED's copy is used for the cross-check
        o = _last(fred[sid]["observations"])
        ch = "%+.2f%%" % o["chg_pct"] + _since(o) if "chg_pct" in o else ("%+.1f bp" % o["chg_bp"] + _since(o) if "chg_bp" in o else None)
        add(fred[sid]["description"], o["value"], fred[sid].get("unit", ""), o["date"], "FRED " + sid, ch, grp, parts=("fred:" + sid,))
    for sym, d in (s.get("cboe_idx") or {}).items():
        if sym in ("VIX", "VXN") and sym not in cb_have:
            continue  # FRED has a newer close, which is listed above
        o = _last(d["observations"])
        ch = "%+.2f%%" % o["chg_pct"] if "chg_pct" in o else None
        add(d["description"], o["value"], "index", o["date"], "Cboe " + sym, ch, "Volatility", parts=("cboe_idx:" + sym,))
    for sid, b in (s.get("bls") or {}).items():
        if "mom_pct" in b:
            add(b["description"] + ", m/m", b["mom_pct"], "%", b["month"], "BLS " + sid,
                None if b.get("prev_mom_pct") is None else "prior %+.2f%%" % b["prev_mom_pct"], "Macro prints", "monthly", parts=("bls:" + sid,))
            if b.get("yoy_pct") is not None:
                add(b["description"] + ", y/y", b["yoy_pct"], "%", b["month"], "BLS " + sid, None, "Macro prints", "monthly", parts=("bls:" + sid,))
        elif "change" in b:
            add(b["description"] + ", monthly change", b["change"], "k", b["month"], "BLS " + sid, None, "Macro prints", "monthly", parts=("bls:" + sid,))
        elif sid.startswith("LNS"):  # a rate. An index level or a number of jobs without its change is not shown as one
            add(b["description"], b["value"], "%", b["month"], "BLS " + sid,
                None if b.get("previous") is None else "prior %s" % b["previous"] + (" in " + b["previous_month"] if b.get("previous_month") else ""),
                "Macro prints", "monthly", parts=("bls:" + sid,))
    for sid, m in (s.get("fred_monthly") or {}).items():
        add(m["label"] + ", m/m", m["mom_pct"], "%", m["month"], "FRED " + sid, None, "Macro prints", "monthly", parts=("fred_monthly:" + sid,))
        add(m["label"] + ", y/y", m["yoy_pct"], "%", m["month"], "FRED " + sid, None, "Macro prints", "monthly", parts=("fred_monthly:" + sid,))
    add_global_facts(s, add)
    add_primary_sources(s, add)
    for ev in (s.get("odds") or []):
        if not isinstance(ev, dict) or not isinstance(ev.get("markets"), list) or not isinstance(ev.get("event"), str):
            continue
        for mk in ev["markets"][:4]:
            if (not isinstance(mk, dict) or not isinstance(mk.get("outcome"), str)
                    or type(mk.get("prob_pct")) not in (int, float) or not 0 <= mk["prob_pct"] <= 100):
                continue
            add("%s: %s" % (ev["event"][:60], mk["outcome"][:40]), mk["prob_pct"], "% implied",
                now.date().isoformat() if now else "retrieval date unknown", ev.get("venue") or "Market", None, "Fed odds", kind="expectation")
    rel = relative_strength(fred)
    if rel:
        pair = ("fred:NASDAQ100", "fred:SP500")
        if rel["d1"] is not None:
            add("Nasdaq-100 minus S&P 500, last session", rel["d1"], "pct pts", rel["date"], "computed from FRED", None, "Leadership", parts=pair)
        if rel["d5"] is not None:
            add("Nasdaq-100 minus S&P 500, last 5 sessions", rel["d5"], "pct pts", rel["date"], "computed from FRED", None, "Leadership", parts=pair)
    def volatility(symbol):
        block, part = (cboe, "cboe_idx:") if symbol in cb_have else (fred, "fred:")
        key = symbol if symbol in cb_have else symbol + "CLS"
        return _last((block.get(key) or {}).get("observations")), part + key

    (vxn, a), (vix, b) = volatility("VXN"), volatility("VIX")
    if vxn and vix and vxn["date"] == vix["date"]:
        add("VXN minus VIX", round(vxn["value"] - vix["value"], 2), "pts", vix["date"], "computed from Cboe/FRED", None, "Leadership", parts=(a, b))
    return F


def _dict(value):
    return value if isinstance(value, dict) else {}


def _records(value):
    return [r for r in value if isinstance(r, dict)] if isinstance(value, list) else []


def add_expected(s, add, rows):
    """Citable, but not official: a model estimate, market prices and unofficial calendars. The kind says which."""
    gdp = _dict(s.get("gdpnow"))
    if gdp.get("quarter_starting"):
        add("GDPNow estimate of US real GDP growth, annualised", gdp.get("estimate_pct"), "%", period(gdp["quarter_starting"], "quarterly"),
            "Atlanta Fed GDPNow", None, "Growth and jobs", "quarterly", parts=("gdpnow",), kind="estimate")
    today = str(s.get("generated_utc") or "")[:10] or "retrieval date unknown"
    for r in rows("kalshi_macro", 6):
        for outcome in _records(r.get("outcomes"))[:3]:
            if r.get("series") and outcome.get("outcome"):
                add("%s: %s" % (r["series"], outcome["outcome"][:60]), outcome.get("yes_pct"), "% implied", today, "Kalshi", None,
                    "Market expectations", kind="expectation")
    # The most important events first, then in order of time.
    expected = [r for r in rows("consensus", 200) if r.get("event") and r.get("utc") and (r.get("forecast") or r.get("previous"))]
    for r in sorted(sorted(expected, key=lambda r: r.get("impact") != "High")[:12], key=lambda r: r["utc"]):
        figures = ", ".join("%s %s" % (k, r[k]) for k in ("forecast", "previous") if r.get(k))
        add("%s %s, consensus" % (r.get("currency") or "", r["event"]), figures, "", r["utc"][:10], "Unofficial consensus calendar",
            group="Unofficial calendars", kind="unofficial")
    for r in rows("earnings", 20):
        if r.get("ticker") and r.get("date"):
            timing = ", ".join([r.get("day") or r["date"]] + [r["timing"]] * bool(r.get("timing"))
                               + ["EPS estimate %s" % r["estimate_eps"]] * (r.get("estimate_eps") is not None))
            add("%s earnings date" % r["ticker"], timing, "", r["date"], "Alpha Vantage", group="Unofficial calendars", kind="unofficial")


def _weekly_change(r):
    """Only a change over exactly seven days is one "on the week". Without the earlier date nothing is claimed."""
    if r.get("change") is None or not r.get("compared_with"):
        return None
    days = (date.fromisoformat(r["week"]) - date.fromisoformat(r["compared_with"])).days
    return "{:+,g} ".format(r["change"]) + ("on the week" if days == 7 else "since " + r["compared_with"])


def add_primary_sources(s, add):
    """Citable documents and events. Keep the date and source with the item when ids change."""
    def rows(key, count):
        data = s.get(key)
        return [r for r in data if isinstance(r, dict)][:count] if isinstance(data, list) else []

    for row in rows("edgar", 10):
        if all(isinstance(row.get(k), str) and row[k] for k in ("ticker", "form", "filed", "accession")):
            excerpt = " ".join(str(row.get("excerpt") or "").split())[:150]
            add("%s %s" % (row["ticker"], row["form"]), excerpt or "Filing received", "", row["filed"],
                "SEC EDGAR " + row["accession"], group="Filings", kind="official")
    for key in ("fed", "central_banks"):
        for row in rows(key, 12):
            if row.get("published_utc") and row.get("title"):
                add(row.get("bank") or "Federal Reserve", " ".join(row["title"].split())[:160], "",
                    row["published_utc"][:10], row.get("bank") or "Federal Reserve", group="Official releases", kind="official")
    for ev in rows("calendar", 12):
        if all(isinstance(ev.get(k), str) and ev[k] for k in ("event", "source", "utc", "when_vienna")):
            add("Scheduled " + ev["event"], ev["when_vienna"] + " (Central Europe)", "", ev["utc"][:10], ev["source"],
                group="Release calendar", parts=("calendar:" + ev["source"],), kind="scheduled")
    add_expected(s, add, rows)
    auctions = s.get("auctions") if isinstance(s.get("auctions"), dict) else {}
    for r in _records(auctions.get("results"))[:6]:
        if r.get("term") and r.get("date"):
            name, prior = "%s Treasury auction" % r["term"], _dict(r.get("previous_same_term"))
            for label, key, unit in (("high yield", "high_yield", "%"), ("bid-to-cover", "bid_to_cover", "times"), ("indirect bidders' share", "indirect_share_pct", "%")):
                add("%s, %s" % (name, label), r.get(key), unit, r["date"], "TreasuryDirect",
                    None if prior.get(key) is None else "prior %s" % prior[key], "Auctions", "weekly")
    for r in _records(auctions.get("upcoming"))[:6]:
        if r.get("term") and r.get("date"):
            size = "" if r.get("size_usd") is None else ", $%g billion offered" % (r["size_usd"] / 1e9)
            add("Scheduled %s Treasury auction" % r["term"], r["date"] + size, "", r["date"], "TreasuryDirect", group="Auctions", kind="scheduled")
    for r in rows("eia", 8):
        add(r["series"], r["value"], str(r.get("unit") or ""), r["week"], "EIA", _weekly_change(r), "Energy inventories", "weekly", parts=("eia",))
    cot = s.get("cot") or {}
    groups = cot.get("groups") if isinstance(cot, dict) else None
    for name, position in (groups.items() if isinstance(groups, dict) else ()):
        if isinstance(position, dict) and position.get("net_contracts") is not None and cot.get("week"):
            add("Nasdaq-100 futures net position, " + name, position["net_contracts"], "contracts", cot["week"],
                "CFTC", group="Positioning", every="weekly", parts=("cot",))


# Use the newer rate, preferring the ECB on matching dates.
ECB_REPLACES = {"DEXUSEU": "EURUSD", "DEXJPUS": "USDJPY", "DEXUSUK": "GBPUSD", "DEXCHUS": "USDCNY"}


def _change_text(o):
    """The change since the previous observation in words. A policy rate that did not move has none."""
    if o.get("chg_pct"):
        return "%+.2f%%" % o["chg_pct"] + _since(o)
    if o.get("chg_bp"):
        return "%+.1f bp" % o["chg_bp"] + _since(o)
    return ("%+.0f" if abs(o["chg"]) >= 10 else "%+.2g") % o["chg"] + _since(o) if o.get("chg") else None


def add_global_facts(s, add):
    """Currencies, foreign yields, policy rates, liquidity, activity and public debt, plus two spreads."""
    ecb, world = s.get("ecb") or {}, s.get("world") or {}
    preferred = {}
    for sid, cross in ECB_REPLACES.items():
        local = _last((ecb.get(cross) or {}).get("observations")) or {}
        delayed = _last((world.get(sid) or {}).get("observations")) or {}
        preferred[cross] = local.get("date", "") >= delayed.get("date", "")
    for prefix, block in (("ECB ", ecb), ("FRED ", world)):
        for sid, d in block.items():
            o = _last(d.get("observations"))
            if not o or (block is world and preferred.get(ECB_REPLACES.get(sid))) or (block is ecb and not preferred.get(sid, True)):
                continue
            every = d.get("every", "daily")
            add(d["description"], o["value"], d.get("unit", ""), period(o["date"], every), prefix + sid, _change_text(o), d.get("group", "World"), every,
                parts=(("ecb:" if block is ecb else "world:") + sid,))
    debt = s.get("fiscal")
    if debt:
        add("US total public debt", debt["debt_usd_trillion"], "$ trillion", debt["date"], "US Treasury Fiscal Data",
            "%s$%.1fbn since %s" % ("-" if debt["change_usd_billion"] < 0 else "+", abs(debt["change_usd_billion"]), debt["compared_with"]), "Fiscal", parts=("fiscal",))
    upper, deposit = ({o["date"]: o["value"] for o in (world.get(k) or {}).get("observations", [])}
                      for k in ("DFEDTARU", "ECBDFR"))
    common = upper.keys() & deposit.keys()
    if common:
        day = max(common)
        add("Federal funds upper limit minus ECB deposit rate", round(upper[day] - deposit[day], 2), "pct pts", day,
            "computed from FRED", None, "Policy rates", parts=("world:DFEDTARU", "world:ECBDFR"))
    bund = {o["date"]: o["value"] for o in (ecb.get("EA10Y") or {}).get("observations", [])}
    both = [(r["date"], r["10 Yr"] - bund[r["date"]]) for r in (s.get("treasury") or []) if r.get("date") in bund and r.get("10 Yr") is not None]
    if both:
        add("US 10-year minus euro area 10-year yield", round(both[-1][1], 2), "pct pts", both[-1][0], "computed from US Treasury and ECB", None, "World bonds", parts=("treasury", "ecb:EA10Y"))


def relative_strength(fred):
    """Leadership over exactly one and five exchange sessions. A missing close is never bridged."""
    a = {o["date"]: o["value"] for o in (fred.get("NASDAQ100") or {}).get("observations", [])}
    b = {o["date"]: o["value"] for o in (fred.get("SP500") or {}).get("observations", [])}
    common = sorted(d for d in a.keys() & b.keys() if scoring.is_session(date.fromisoformat(d)))
    if not common:
        return None
    d = common[-1]

    def over(n):
        q = scoring.session_before(d, n)
        if not a.get(q) or not b.get(q):
            return None
        return round((a[d] / a[q] - b[d] / b[q]) * 100, 2) + 0.0

    out = {"date": d, "d1": over(1), "d5": over(5)}
    return out if out["d1"] is not None or out["d5"] is not None else None


def facts_prompt(facts):
    return "\n".join("%s | %s | %s %s%s | as of %s%s | %s" % (
        f["id"], f["label"], f["value"], f["unit"], " (" + f["change"] + ")" if f["change"] else "", f["as_of"],
        (" STALE" if f.get("stale") else "") + (" SAVED" if f.get("saved_utc") else ""),
        f["source"] + (" [" + f["kind"] + "]" if f.get("kind") else ""))
        for f in facts)


# ---------- cross-source checks ----------

def disagreements(s):
    """Compare the same number from two sources on the same date."""
    out = []
    fred = s.get("fred") or {}
    tr = {r["date"]: r for r in (s.get("treasury") or [])}
    for sid, tenor, lab in (("DGS10", "10 Yr", "10-year yield"), ("DGS2", "2 Yr", "2-year yield")):
        for o in (fred.get(sid) or {}).get("observations", [])[-3:]:
            t = tr.get(o["date"], {}).get(tenor)
            if t is not None:
                diff = abs(t - o["value"]) * 100
                out.append({"what": lab, "date": o["date"], "a": "%.2f%% (Treasury)" % t, "b": "%.2f%% (FRED)" % o["value"],
                            "agree": diff <= 3, "note": "%.1f bp apart" % diff})
    cb = {o["date"]: o["value"] for o in ((s.get("cboe_idx") or {}).get("VIX") or {}).get("observations", [])}
    for o in (fred.get("VIXCLS") or {}).get("observations", [])[-3:]:
        if o["date"] in cb:
            diff = abs(cb[o["date"]] - o["value"])
            out.append({"what": "VIX close", "date": o["date"], "a": "%.2f (Cboe)" % cb[o["date"]],
                        "b": "%.2f (FRED)" % o["value"], "agree": diff <= 0.1, "note": "%.2f apart" % diff})
    cbx = {o["date"]: o["value"] for o in ((s.get("cboe_idx") or {}).get("VXN") or {}).get("observations", [])}
    for o in (fred.get("VXNCLS") or {}).get("observations", [])[-3:]:
        if o["date"] in cbx:
            diff = abs(cbx[o["date"]] - o["value"])
            out.append({"what": "VXN close", "date": o["date"], "a": "%.2f (Cboe)" % cbx[o["date"]],
                        "b": "%.2f (FRED)" % o["value"], "agree": diff <= 0.1, "note": "%.2f apart" % diff})
    # BLS CPI vs FRED-distributed values are the same publication, so no check there.
    return out


# ---------- scheduled events ----------
BLS, FRED_DATES, FOMC = "BLS release schedule", "FRED release calendar", "Federal Reserve FOMC calendar"
COMPLETE = {BLS, FOMC}  # what these do not list does not take place then
_BANKS = (r"fed|federal reserve|federal funds|ecb|european central bank|boe|boj|snb|swiss national bank|boc|rba|rbnz|pboc"
          r"|bank of (?:england|japan|canada)|reserve bank")
# Subject of an event -> how releases, calendars and the model name it, the calendar part that decides about the US release, and
# the words such a name may consist of. Any other word means another publication, such as a state, a survey or a forecast.
TOPICS = tuple((name, re.compile(pattern, re.I), part, frozenset(words.split())) for name, pattern, part, words in (
    ("consumer prices", r"consumer price|\b(?:cpi|hicp)\b|consumer inflation(?! expect)", BLS,
     "consumer price prices cpi hicp inflation core headline food energy ex excluding median trimmed mean common harmonised harmonized urban consumers all items"),
    ("producer prices", r"producer price|\bppi\b", BLS, "producer price prices ppi inflation core headline demand input output food energy ex excluding"),
    ("jobs report", r"employment situation|non-?farm|\bnfp\b|payroll|\bjobs (?:report|data|figures)|employment (?:report|change)|unemployment rate|average hourly earnings", BLS,
     "employment unemployment situation summary nonfarm non farm nfp payroll payrolls jobs job labor labour market average hourly earnings"),
    ("job openings", r"job openings|\bjolts\b", BLS, "job openings jolts labor labour turnover"),
    ("employment costs", r"employment cost", BLS, "employment cost costs eci wages civilian"),
    ("real earnings", r"real earnings", BLS, "real earnings average hourly weekly"),
    ("trade prices", r"(?:import|export)s?(?: and (?:import|export))? price", BLS, "import imports export exports price prices"),
    ("productivity", r"\bproductivity", BLS, "productivity cost costs unit labor labour nonfarm non farm business sector"),
    ("growth", r"gross domestic product|\bgdp\b", FRED_DATES, "gross domestic product gdp real growth price deflator"),
    ("personal income", r"personal income|\bpce\b|personal (?:consumption|spending)", FRED_DATES,
     "personal income pce consumption outlays spending expenditure expenditures core headline price prices inflation deflator"),
    ("retail sales", r"retail sales|sales for retail", FRED_DATES, "retail sales core headline food services control group ex excluding autos auto"),
    ("jobless claims", r"jobless claims|unemployment (?:insurance|claims)|(?:initial|continuing) claims", FRED_DATES,
     "jobless claims unemployment insurance initial continuing new"),
    ("housing", r"new residential construction|housing starts|building permits", FRED_DATES, "new residential construction housing starts building permits"),
    ("durable goods", r"durable goods", FRED_DATES, "durable goods core orders manufacturers shipments inventories ex excluding transportation"),
    ("industrial output", r"industrial production|capacity utili[sz]ation", FRED_DATES, "industrial production output capacity utilization utilisation manufacturing"),
    ("consumer sentiment", r"consumer sentiment|university of michigan", FRED_DATES, "consumer sentiment university michigan uom umich"),
    ("rate decision", r"\bfomc\b|\b(?:%s)\b.*\b(?:decision|meeting|rates?)\b|\b(?:bank|refinancing|policy|overnight|cash|loan prime) rate\b"
                      r"|\brate (?:decision|statement|announcement)|\bmonetary policy (?:decision|statement|summary|announcement|meeting)|\bpolicy (?:decision|meeting)" % _BANKS, FOMC,
     "fomc fed federal reserve funds target interest policy monetary meeting decision statement announcement summary outcome bank central main refinancing "
     "deposit facility overnight cash loan prime mpc votes governing council board two day ends concludes")))
PRIVATE = re.compile(r"\badp\b|\bchallenger\b", re.I)  # private estimates that borrow the name of an official release
ABROAD = tuple((currency, re.compile(r"\b(?:%s)\b" % names, re.I)) for currency, names in (
    ("EUR", r"european central bank|euro ?(?:zone|area)|euro|ecb|european(?: union)?|eu|german\w*|france|french|ital\w+|spain|spanish"),
    ("GBP", r"bank of england|united kingdom|uk|brit\w+|england|boe"), ("JPY", r"bank of japan|japan\w*|boj|tokyo"),
    ("CNY", r"people['’]?s bank of china|chin\w+|pboc"), ("CAD", r"bank of canada|canad\w+|boc"),
    ("AUD", r"reserve bank of australia|austral\w+|rba"), ("CHF", r"swiss national bank|swiss|switzerland|snb"),
    ("other", r"reserve bank of (?:new zealand|india)|new zealand|nz|rbnz|india\w*|brazil\w*|mexic\w*|korea\w*|turk\w+|swed\w+|norw\w+|riksbank|south africa\w*|opec\+?")))
US_NAME = re.compile(r"\b(?:us|usa|united states|american?)\b", re.I)
US_BODY = re.compile(r"\b(?:fed|federal reserve|federal funds|fomc|bls|bea|ism|jolts|adp|university of michigan|uom)\b", re.I)
CURRENCY_CODE = re.compile(r"\b(?:USD|EUR|GBP|JPY|CNY|CHF|CAD|AUD)\b", re.I)
COMPANIES = {"GOOGL": "alphabet|google", "META": "meta|facebook", "AMZN": "amazon", "AAPL": "apple", "MSFT": "microsoft", "NVDA": "nvidia", "AVGO": "broadcom",
             "TSLA": "tesla", "COST": "costco", "NFLX": "netflix", "AMD": "amd", "PLTR": "palantir", "ADBE": "adobe", "CSCO": "cisco", "QCOM": "qualcomm",
             "INTC": "intel", "MU": "micron", "AMAT": "applied materials", "PEP": "pepsico|pepsi", "TXN": "texas instruments"}
MONTH_NAMES = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
_MONTH = r"(?:%s)[a-z]*" % "|".join(MONTH_NAMES)
# Words that do not change which publication a name means.
FILLER = frozenset("a an the of for in on and to by from s its this report reports release releases data figures figure numbers number reading print update publication "
                   "scheduled schedule date time official expected latest next upcoming delayed rescheduled index indexes indices rate rates "
                   "change yoy mom qoq annual annualized annualised monthly quarterly weekly year month quarter week estimate seasonally adjusted sa nsa bls bea".split())
STAGES = {**dict.fromkeys(("flash", "prelim", "preliminary", "advance", "first"), "first"), **dict.fromkeys(("second", "revised"), "second"),
          **dict.fromkeys(("final", "third"), "final")}
AUCTION_WORDS = FILLER | set("treasury treasuries note notes bond bonds auction auctions sale reopening reopened nominal us usa united states yr y".split())
EARNINGS_WORDS = FILLER | set("earnings results quarter fiscal fy first second third fourth financial company call conference after before close open market big tech technology megacap "
                              "inc corp corporation platforms us".split())


def _slot(text):
    """((month, day) or None, "HH:MM" or None) from a date and time as the calendars or the model write them."""
    text = text if isinstance(text, str) else ""
    clock = re.search(r"\b([01]?\d|2[0-3]):([0-5]\d)\b", text)
    iso = re.search(r"\b\d{4}-(\d\d)-(\d\d)\b", text)
    named = (re.search(r"\b(\d{1,2})(?:st|nd|rd|th)?\.?\s+(%s)" % "|".join(MONTH_NAMES), text, re.I)
             or re.search(r"\b(%s)[a-z]*\.?\s+(\d{1,2})\b(?!:)" % "|".join(MONTH_NAMES), text, re.I))
    day = None
    if iso:
        day = int(iso[1]), int(iso[2])
    elif named:
        number, month = (named[1], named[2]) if named[1].isdigit() else (named[2], named[1])
        day = MONTH_NAMES.index(month.lower()) + 1, int(number)
    return day, "%02d:%s" % (int(clock[1]), clock[2]) if clock else None


_ZONE = r"(?:\s*\(?\b(?:CES?T|E[SD]?T|GMT|UTC|BST|Vienna|New York|London)\b(?:\s+time)?\)?)?"
WHEN_IN_NAME = re.compile(
    r"(?:\b(?:at|on|by|from|due|around)\s+)*(?:\b(?:[01]?\d|2[0-3]):[0-5]\d\b(?:\s*[ap]\.?m\b\.?)?%s|\b(?:1[0-2]|0?[1-9])\s*[ap]\.?m\b\.?%s|\b\d{4}-\d\d-\d\d\b"
    r"|(?:\b(?:mon|tue|wed|thu|fri|sat|sun)[a-z]*,?\s+)?\b\d{1,2}(?:st|nd|rd|th)?\.?\s+%s\b(?:\s+20\d\d)?|\b%s\.?\s+\d{1,2}(?:st|nd|rd|th)?\b(?:,?\s+20\d\d)?"
    r"|\b(?:(?:this|next)\s+)?(?:%s)\b(?:['’]s)?|\b(?:today|tomorrow|tonight)\b(?:['’]s)?)" % (_ZONE, _ZONE, _MONTH, _MONTH, "|".join(WEEKDAYS)), re.I)


def _event_name(name):
    """The name without a date or time. Those come from the schedule, so a different one in the name would contradict it."""
    name = re.sub(r"[(\[]\s*[)\]]", " ", WHEN_IN_NAME.sub(" ", name))
    return re.sub(r"\s+([,;:)])", r"\1", re.sub(r"\s+", " ", name)).strip(" ,;:-–—")


def _plain_name(name):
    """Normalize countries and reference periods while keeping qualifiers like "press conference"."""
    name = re.sub(r"\bu\.(s|k)\.?(?!\w)", r"u\1", name, flags=re.I)
    return re.sub(r"\b([myq])/([myq])\b", lambda m: {"m": "mom", "y": "yoy", "q": "qoq"}[m[1].lower()], name, flags=re.I)


def _name_words(name):
    """The words of a name that say what is published, without countries, reference periods and years."""
    name = _plain_name(name)
    for pattern in [CURRENCY_CODE, US_NAME] + [rx for _, rx in ABROAD] + list(REGIONS.values()):
        name = pattern.sub(" ", name)
    words = re.findall(r"[a-z]+(?:&[a-z]+)?|\d+", name.lower())
    return {w for w in words if not re.fullmatch(r"(?:19|20)\d\d|q", w) and w not in _MONTH_WORDS}


_MONTH_WORDS = frozenset(MONTH_NAMES) | set("january february march april june july august september sept october november december".split())


def _subjects(name):
    """Every release a name touches, whatever else it says."""
    name = _plain_name(name)
    found = {topic for topic, pattern, _, _ in TOPICS if pattern.search(name)}
    if "productivity" in found:
        found.discard("jobs report")  # nonfarm business sector productivity
    return found


def _topics(name):
    """The releases a name stands for. A word that no such release has in its name makes it another publication."""
    private = PRIVATE.search(name)
    if private:
        return {private[0].lower() + " jobs"} if re.search(r"employ|job|payroll|non-?farm|layoff", name, re.I) else set()
    found = _subjects(name)
    known = FILLER.union(STAGES, *(words for topic, _, _, words in TOPICS if topic in found))
    # The number of a quarter or estimate says nothing about the publication.
    return found if found and _name_words(name) <= known | {"1", "2", "3", "4"} else set()


# A shared currency does not give Germany and France the same release calendar.
REGIONS = {
    "Germany": r"german\w*|de", "France": "france|french", "Italy": r"ital\w+", "Spain": "spain|spanish",
    "Netherlands": "netherlands|dutch", "Portugal": "portugal|portuguese", "Austria": "austria|austrian",
    "Ireland": "ireland|irish", "Tokyo": "tokyo",
}
REGIONS = {k: re.compile(r"\b(?:%s)\b" % pattern, re.I) for k, pattern in REGIONS.items()}


def _area(name, default="USD"):
    """(currency, region) that a name states, or None if it states several. The default stands for a name that states none."""
    name = _plain_name(name)
    regions = {k for k, rx in REGIONS.items() if rx.search(name)}
    currencies = {c for c, rx in ABROAD if rx.search(name)} | {c.upper() for c in CURRENCY_CODE.findall(name)}
    if regions - {"Tokyo"}:
        currencies.add("EUR")
    if US_NAME.search(name) or US_BODY.search(name):
        currencies.add("USD")
    if len(currencies) > 1 or len(regions) > 1:
        return None
    return next(iter(currencies), default), next(iter(regions), None)


def _edition(name):
    """(stage, period) of a release: a flash estimate is not the final one and monthly GDP is not quarterly GDP."""
    words = _name_words(name)
    text = _plain_name(name).lower()
    period = "month" if re.search(r"\bmom\b|\bmonthly\b", text) else "quarter" if re.search(r"\bqoq\b|\bquarterly\b|\bq[1-4]\b", text) else None
    stages = {STAGES[w] for w in words if w in STAGES}
    return (next(iter(stages)) if len(stages) == 1 else None), period


def _same_release(name, row, official=False):
    """Compare subject, scope and edition. Time alone never identifies an event."""
    topics, listed = _topics(name), _topics(row)
    (stage, period), (row_stage, row_period) = _edition(name), _edition(row)
    if official:  # the official calendars list each release once, without its stage. US GDP is quarterly.
        row_stage, row_period = None, "quarter" if listed == {"growth"} else row_period
    if stage and row_stage and stage != row_stage:
        return False
    if topics or listed:
        if "growth" in topics | listed and period and row_period and period != row_period:
            return False
        return topics == listed
    same = [_name_words(x) - FILLER for x in (name, row)]
    return bool(same[0]) and same[0] == same[1]


def _reported_date(name, day, texts):
    """A date in commentary must belong to this event in the same sentence."""
    labels = set(re.findall(r"[a-z]{3,}", name.lower())) - {
        "the", "and", "for", "summit", "meeting", "release", "report", "announcement", "decision"}
    if len(labels) < 2:
        return False
    for t in texts:
        if not isinstance(t, str):
            continue
        for line in re.split(r"[\n;]|[.!?]\s+", t):
            if _slot(line)[0] == day and labels <= set(re.findall(r"[a-z]{3,}", line.lower())):
                return True
    return False


def _loaded_parts(s):
    """The parts of the official calendar that this run loaded itself."""
    failed = s.get("calendar_failed") if isinstance(s.get("calendar_failed"), list) else []
    return {part for _, _, part, _ in TOPICS if part not in failed} if isinstance(s.get("calendar"), list) else set()


def drop_contradicted(s):
    """Prefer the official schedule. Keep estimates when only their clock needs correction."""
    if not isinstance(s.get("consensus"), list):
        return
    decides = {topic for topic, _, part, _ in TOPICS if part in COMPLETE & _loaded_parts(s)}
    official = _records(s.get("calendar"))
    kept = []
    for r in s["consensus"]:
        name = str(r.get("event")) if isinstance(r, dict) else ""
        if name and r.get("currency") == "USD" and _topics(name) & decides:
            matches = [ev for ev in official if str(r.get("utc"))[:10] == str(ev.get("utc"))[:10]
                       and _same_release(name, str(ev.get("event")), True) and _area(name) == _area(str(ev.get("event")))]
            if not matches:
                s.setdefault("warnings", []).append("Unofficial calendar: %s on %s left out, the official calendar does not list it for that day" % (
                    name, r.get("when_vienna")))
                continue
            if len(matches) == 1 and r.get("utc") != matches[0].get("utc"):
                s.setdefault("warnings", []).append("Unofficial calendar: using the official time for %s" % name)
                r = {**r, **{k: matches[0][k] for k in ("utc", "when_vienna", "when_new_york") if k in matches[0]}}
        kept.append(r)
    s["consensus"] = kept


def _run_time(s):
    try:
        return datetime.fromisoformat(s["generated_utc"])
    except (KeyError, TypeError, ValueError):
        return datetime.now(timezone.utc)


US = ("USD", None)


def _schedule(s):
    """Every dated row of the official and the unofficial calendar, each with the economy it belongs to."""
    rows = [dict(r, when=r.get("when_vienna"), home=US, official=True) for r in _records(s.get("calendar"))]
    for r in _records(s.get("consensus")):
        area = _area(str(r.get("event")), None)
        currency = r.get("currency") or "USD"
        if not area or not isinstance(currency, str) or area[0] not in (None, currency):
            continue
        rows.append(dict(r, when=r.get("when_vienna"), source="consensus (unofficial)", official=False,
                         home=(currency, area[1])))
    return [r for r in rows if isinstance(r.get("event"), str) and isinstance(r["when"], str) and r["when"].strip()]


def check_events(events, s, texts=()):
    """Tie every event of a brief to the schedules of this run. Returns (events, what was wrong with the entries left out).

    The date and time always come from the supplied row, never from the model. For BLS statistics and Fed decisions the official
    calendar decides: an event it does not list, for example because it was cancelled, is left out. Everything else needs a row
    of the unofficial calendar, an earnings date, an auction or at least its date in a supplied text. A replaced time is kept
    in "corrected_from". A name without an economy gets one if only a foreign release fits its date and time."""
    now, rows, decisive, texts = _run_time(s), _schedule(s), COMPLETE & _loaded_parts(s), tuple(texts)

    def pick(rows, day, clock):
        """The row an event means: the same date if there is one, otherwise the only row."""
        same = [r for r in rows if day and _slot(r["when"])[0] == day]
        exact = [r for r in same if _slot(r["when"])[1] == clock]
        candidates = exact or same or rows
        return candidates[0] if len({r["when"] for r in candidates}) == 1 else None

    def economy(name, matching, day, clock):
        """(economy, whether to name it) for a name that states none, or the reason why it stays open."""
        homes = {r["home"] for r in matching}
        same_day = [r for r in matching if day and _slot(r["when"])[0] == day]
        slot = [r for r in same_day if _slot(r["when"])[1] == clock] or same_day
        if slot:
            copied = [r for r in slot if _plain_name(r["event"]).casefold() == name.casefold()]
            areas = {r["home"] for r in copied or slot}
            if len(areas) != 1:
                return "several economies publish it at that time"
            area = next(iter(areas))
            return area, area != US
        if homes == {US}:
            return US, False
        return "it names no economy and its date matches no supplied schedule" if homes else (US, False)

    def scheduled(name, day, clock):
        """(when, source, name to publish) from the calendars, a reason that settles it, or None if they do not cover it."""
        area, subject = _area(name, None), _topics(name)
        if not area:
            return "the event names multiple regions" if _subjects(name) else None
        if len(subject) > 1:
            return "the entry combines separate releases"
        matching = [r for r in rows if _same_release(name, r["event"], r["official"])]
        label = False
        if not area[0]:
            found = economy(name, matching, day, clock)
            if isinstance(found, str):
                return found
            area, label = found
        mine = [r for r in matching if r["home"] == area]
        official = [r for r in mine if r["official"]]
        row = pick(official, day, clock)
        if not row:
            if official:
                return "the official calendar has other dates for it"
            if area == US and any(part in decisive for topic, _, part, _ in TOPICS if topic in subject):
                return "the official calendar does not list it"
            row = pick(mine, day, clock)
        if row:
            return row["when"], row.get("source"), "%s %s" % (area[0], row["event"] if area[1] else name) if label else None
        return None

    def other(name, day):
        """The same for company earnings and Treasury auctions."""
        words = _name_words(name)
        if re.search(r"\b(?:earnings|results|reports?|quarter\w*)\b", name, re.I):
            issuers, rest = set(), name
            for sym, names in COMPANIES.items():
                pattern = r"\b(?:%s)\b|\b(?i:%s)\b" % (sym, names)
                if re.search(pattern, name):
                    issuers.add(sym)
                    rest = re.sub(pattern, " ", rest)
            found = [dict(r, when=r["date"]) for r in _records(s.get("earnings")) if isinstance(r.get("ticker"), str)
                     and r["ticker"] in issuers and _slot(r.get("date"))[0]]
            if issuers and ({r["ticker"] for r in found} != issuers or not all(w in EARNINGS_WORDS or w.isdigit() for w in _name_words(rest))):
                return "the earnings calendar does not cover every named issuer"
            if len({r["when"] for r in found}) > 1:
                return "the companies report on different days"
            if found:
                return ", ".join(x for x in (found[0].get("day") or found[0]["date"], found[0].get("timing")) if x), "earnings calendar (unofficial)", None
        if re.search(r"\bauction", name, re.I):
            terms = set(re.findall(r"\b(\d+)[\s-]*(?:year|yr|y)\b", _spelled(name), re.I))
            spelled = {w for w in words if w in COUNTS}
            if len(terms) != 1 or _area(name) != US or not all(w in AUCTION_WORDS or w.isdigit() for w in words - spelled):
                return "the nominal note and bond schedule cannot confirm the specified auction"
            found = [dict(r, when=r["date"]) for r in _records(_dict(s.get("auctions")).get("upcoming")) if _slot(r.get("date"))[0]
                     and re.fullmatch(r"%s[\s-]*year" % next(iter(terms)), str(r.get("term")), re.I)]
            row = pick(found, day, None)
            if row:
                return date.fromisoformat(row["date"]).strftime("%a %d %b"), "TreasuryDirect", None
        return None

    def supplied(name, day, clock):
        """(when, source, name to publish) from the inputs, or the reason why there is none."""
        if re.search(r"\bcancel?led\b|\bpostponed\b|\bcalled off\b", name, re.I):
            return "the entry says that it does not take place"
        plain = _plain_name(name)
        found = scheduled(plain, day, clock)
        if found is None:
            found = other(plain, day)
        if found is not None:
            return found
        if day and _reported_date(plain, day, texts):
            try:
                held = date(now.year + (day[0] < now.month - 6), *day)
            except ValueError:
                return "its date does not exist"
            return (held.strftime("%a %d %b"), "reported date (unconfirmed)", None) if held >= now.date() else "it is over"
        return found or "no supplied schedule has this event"

    kept, wrong = [], []
    for n, entry in enumerate(events, 1):
        item = {k: entry[k].strip() for k in ("when_vienna", "event", "why_it_matters", "source") if isinstance(entry.get(k), str) and entry[k].strip()}
        full = item.get("event", "")
        item["event"] = _event_name(full)
        if not any(c.isalpha() for c in item["event"]):
            wrong.append("entry %d left out: it names no event" % n)
            continue
        found = supplied(item["event"], *_slot(item.get("when_vienna", full)))
        if isinstance(found, str):
            wrong.append("entry %d (%s) left out: %s" % (n, item["event"][:60], found))
            continue
        said, (when, source, name) = item.get("when_vienna"), found
        item.update({"when_vienna": when}, **({"source": source} if source else {}))
        if name:
            item["event"] = name
        if said and _slot(said) != _slot(when):
            item["corrected_from"] = said
        if not any((x["event"].casefold(), x["when_vienna"]) == (item["event"].casefold(), when) for x in kept):
            kept.append(item)
    return kept, wrong


def _spelled(text):
    """Written maturities as digits: two-year becomes 2-year."""
    return MATURITY.sub(lambda m: "%s-%s" % (COUNTS.get(m[1].lower(), m[1]), m[2]), text)


# ---------- unsourced numbers ----------
CODES = "USD|EUR|GBP|JPY|CNY|CHF|CAD|AUD"
# A number may follow a currency code directly and may start with its decimal point. Digits inside a word or after "1." are no figure.
NUM_RE = re.compile(
    r"(?:(?<!\w)(?<!\d\.)|(?<=\b(?:%s)))"
    r"(?:(?<!%%)([-+−‐‑－–])\s*(?:(?:%s)\s*)?)?"
    r"([$€£¥]\s*)?(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?|(?<!\.)\.\d+)" % (CODES, CODES))
WORD_SIGN = re.compile(r"\b(?:minus|negative)\s+(?:(?:%s)\s*)?$" % CODES, re.I)
# The direction belongs to the amount of the change. It does not carry
# across a clause, or on to a level in "fell by 0.5 points to 3.75%".
FALL_BEFORE = re.compile(
    r"\b(?:fell|falls?|down|dropped|drops?|declin\w*|lost|loss(?:es)?|losing|slipped|slid(?:es?)?|shed|lower\w*|decreas\w*|"
    r"contracted|shr[aiu]nk|cuts?|tumbled|s[au]nk|plunged|retreated|eas(?:ed|es|ing)|narrowed|weakened|reduc\w*|"
    r"tightened|gave up|pulled back|deficit(?: widened to| reached| is expected at)?)"
    r"(?:\s+(?:its\s+)?(?:(?:policy|interest|target)\s+)?rates?\s+by)?"
    r"\s+(?:(?:by|of|about|around|nearly|roughly|another|over|just|as much as|more than|a further)\s+)*$", re.I)
FALL_AFTER = re.compile(
    r"[\s‑-]*(?:%|percent|bps?|(?:basis|percentage)[\s‑-]points?|points?|pts|billion|million|trillion)?[\s‑-]+"
    r"(?:fall|drop|decline|cut|contraction|slide|loss|lower|down|weaker|decrease|reduction|"
    r"(?:(?:US|UK) )?(?:trade )?deficit|below (?:zero|0))\b", re.I)

# The feed quotes EUR/USD, GBP/USD, USD/JPY and USD/CNY. Inverse wording
# reverses the direction. Never relax an explicit numeric sign.
INVERSE_FX = re.compile(
    r"\b(?:(?:US )?dollar (?:fell|slipped|weakened|rose|gained|strengthened) % against (?:the )?(?:euro|pound|sterling)"
    r"|(?:yen|yuan) (?:fell|slipped|weakened|rose|gained|strengthened) % against (?:the )?(?:US )?dollar)\b", re.I)


def _decline(head, tail):
    return bool(FALL_BEFORE.search(head) or FALL_AFTER.match(tail))


SKIP_KEYS = {"prob", "lower_pct", "upper_pct", "date", "when_vienna", "id", "name", "confidence", "first_seen", "corrected_from"}
MONTH = (r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|June?|July?|Aug(?:ust)?|Sept?(?:ember)?|Oct(?:ober)?"
         r"|Nov(?:ember)?|Dec(?:ember)?)\b")
NOT_FIGURES = re.compile(r"https?://\S+|\b(?:19|20)\d\d-(?:0[1-9]|1[0-2])(?:-(?:0[1-9]|[12]\d|3[01]))?\b|\b(?:[01]?\d|2[0-3]):[0-5]\d\b")
# Names with a number in them: indices, laws, aircraft and filing forms. "S&P 500" is neither a claim nor a source for "500%".
NAMED = re.compile(
    r"(?:\bS&P[\s‑-](?:100|400|500|600|1500)|\b(?:Nasdaq|NDX)[\s‑-]100|\bStoxx(?:[\s‑-]Europe)?[\s‑-](?:50|600)|\bFTSE[\s‑-](?:100|250|350)|\bNikkei[\s‑-]225"
    r"|\bRussell[\s‑-](?:1000|2000|3000)|\b(?:DAX|CAC|MIB)[\s‑-]40|\bCSI[\s‑-](?:300|500|1000)|\b(?:ASX|KOSPI)[\s‑-]200|\bIBEX[\s‑-]35|\bTSX[\s‑-]60|\bNifty[\s‑-]50"
    r"|\bDow(?:\sJones)?(?:\sIndustrials?)?[\s‑-]30|\bBoeing[\s‑-]7\d7|\b(?:Section|Article|Rule|Item|Resolution)\s\d+(?:\.\d+)?|\b(?:8|10)-[KQ]|\b(?:20|6)-[FK]"
    r"|(?<=\")\d\.0\d(?=\s(?:material|agreement|acquisition|results|restructuring|impairment|delisting|financials|officer|shareholder|Reg|other|exhibits)))"
    r"(?!\d|[.,]\d|\s*(?:%|per\s?cent\b))", re.I)
SCALES = {"thousand": 1e3, "k": 1e3, "million": 1e6, "m": 1e6, "mn": 1e6, "billion": 1e9, "b": 1e9, "bn": 1e9, "trillion": 1e12, "tn": 1e12}


def _blank(text):
    """The text with links, dates, times and names covered. Positions stay the same."""
    for pattern in (NOT_FIGURES, NAMED):
        text = pattern.sub(lambda m: "·" * len(m.group()), text)
    return text


def _figures(text, counts=True):
    """(match, sign, value, decimals, how to name it) for every figure in a text that needs a source.

    counts=False also yields plain small counts. A "minus" or "negative" in words is a sign and becomes part of the name."""
    text = _blank(text or "")
    for m in NUM_RE.finditer(text):
        digits = m.group(3)
        x, decimals = float(digits.replace(",", "")), len(digits.partition(".")[2])
        if _is_label(text, m, x, decimals, counts):
            continue
        head = text[max(0, m.start() - 40): m.start()]
        sign = {"": "", "+": "+"}.get(m.group(1) or "", "-")
        # A spaced hyphen between two values marks a range. A Unicode minus still means negative.
        if m.group(1) in ("-", "–") and m.group()[1:2].isspace() and re.search(r"\d%?\s+$", head):
            sign = ""
        said = "" if sign or not WORD_SIGN.search(head) else "-"
        yield m, sign or said, x, decimals, said + m.group()


def allowed_numbers(texts, facts):
    """{(value, sign)} for every figure in the inputs.

    A bare level is positive. A decline such as "fell 0.5%" gives the amount a negative sign.
    Structured measurements and explicit signs take precedence over prose. Pass facts as rows."""
    allowed = set()

    def add(text, data=False):
        if not isinstance(text, str):
            return
        for m, sign, x, _, _ in _figures(text, counts=False):
            head = text[max(0, m.start() - 4):m.start()]
            stated = data or head.endswith(('": "', '": '))
            allowed.add((x, sign or ("+" if stated else _claim_sign(text, m, sign))))

    for t in texts:
        add(t)
    for f in facts:
        value = f.get("value")
        if type(value) in (int, float):
            if not scoring.finite_number(value):
                continue  # Damaged archived observations cannot corroborate current prose.
            allowed.add((abs(float(value)), "-" if value < 0 else "+"))
        else:
            add(value, data=f.get("kind") in ("scheduled", "unofficial"))  # the other texts are quotations
        add(f.get("label"))
        add(f.get("change"), data=True)
    return allowed


def _strings(obj, key=None):
    if isinstance(obj, dict):
        for k, v in obj.items():
            if key == "themes":
                # Both the theme and its status are free text, even a theme named "id".
                yield "themes", k
                yield from _strings(v, "theme_status")
            elif k not in SKIP_KEYS:
                yield from _strings(v, k)
    elif isinstance(obj, list):
        for v in obj:
            yield from _strings(v, key)
    elif isinstance(obj, str):
        yield key, obj


def _is_label(text, m, x, decimals, counts=True):
    """Small counts, years, dates, clock times and horizons are not figures that need a source."""
    head, tail = text[max(0, m.start() - 24): m.start()], text[m.end(): m.end() + 24]
    if head.endswith('": ') and not re.match(r"\s*[A-Za-z]", tail):  # a number in JSON
        return False
    if decimals or m.group(1):
        return False
    if (m.group(2) or re.search(r"(?:[$€£¥]|\b(?:%s)\s?)$" % CODES, head) or
            re.match(r"\s*(%|(?:per ?cent|percentage|pct|pts|bp[s]?|basis|points?|dollars?|euros?|bn|mn|tn|trillion|billion|million|thousand)\b)", tail, re.I)):
        return False
    if counts and x <= 10:
        return True
    if re.match(r"s\b", tail) and 1900 <= x <= 2090 and x % 10 == 0:  # the 1970s
        return True
    plain = m.group().isdigit()
    if plain and 1990 <= x <= 2100:
        return True
    if re.match(r":\d\d|(?:st|nd|rd|th)\b|\s*(?:h|am|pm|AM|PM|ET|CET|CEST)\b", tail) or re.search(r"\d:$", head):
        return True
    if plain and x <= 31 and (re.match(r"\s+" + MONTH, tail) or re.search(MONTH + r"\.?\s+$", head)):
        return True
    return bool(re.match(r"[\s‑-]*(?:day|session|week|month|quarter|year|yr|mo|y)s?\b", tail, re.I))


# ---------- dates in the text ----------
# How a sentence names a release that has a date in the calendars. Minutes, speeches, surveys and private estimates are not in them.
_FED = r"\b(?:FOMC|Fed|Federal Reserve)"
_DATED_FED = _FED + r"['’]s\s+(?:\d{1,2}\s+(?:%s)|(?:%s)\s+\d{1,2})\s+(?:meeting|(?:rate )?decision)\b" % (MONTH, MONTH)
RELEASES = {**{topic: pattern for topic, pattern, _, _ in TOPICS}, "rate decision": re.compile(
    _DATED_FED + "|" + _FED + r"(?:['’]s)?\s+(?:(?:next|first|two-day|policy|interest|rates?|monetary|scheduled|upcoming|coming|%s)[\s-]+){0,4}(?:decision|meeting|announcement)\b"
    r"|%s\s+(?:(?:next|will|to)\s+){0,2}(?:meets?|decides?|announces? (?:its |the )?(?:rate )?decision)\b|\bFOMC\b(?!['’]?s?\s+(?:member|minutes|participant|official|voter|projection|speak))" % (MONTH, _FED), re.I)}
INFLATION = re.compile(r"\binflation\s+(?:report|data|release|figure|number|reading|print|update)", re.I)
INFLATION_TOPICS = ("consumer prices", "producer prices", "personal income")
NOT_THE_RELEASE = re.compile(r"\w*\s+(?:inflation\s+)?(?:expectation|forecast|swap|future|bet|fear|nowcast|estimate|minutes)", re.I)
DATE_NAMED = re.compile(
    r"\b(?P<iso>\d{4}-\d\d-\d\d)\b"
    r"|\b(?P<d1>\d{1,2})(?:st|nd|rd|th)?\.?\s+(?:of\s+)?(?P<m1>(?-i:%s))"
    r"|\b(?P<m2>(?-i:%s))\.?\s+(?P<d2>\d{1,2})(?:st|nd|rd|th)?\b(?![:.]\d)"
    r"|\b(?:(?P<which>last|past|previous|next|this|coming)\s+)?(?P<day>%s|(?-i:Mon|Tues?|Wed|Thu(?:rs?)?|Fri|Sat|Sun))\b"
    r"|\b(?P<week>this|next|coming)\s+week\b|\b(?P<near>today|tonight|tomorrow|this\s+(?:morning|afternoon|evening))\b" % (MONTH, MONTH, "|".join(WEEKDAYS)), re.I)
SENTENCE_END = re.compile(r"(?<=[\w%%)\"”’'][.!?])%s(?<![ap]\.m\.)\s+(?=[\"“‘(]?[A-Z0-9])" % "".join(
    r"(?<!\b%s\.)" % m for m in ("Jan", "Feb", "Mar", "Apr", "Jun", "Jul", "Aug", "Sep", "Sept", "Oct", "Nov", "Dec", "U.S", "U.K")))
AHEAD = re.compile(r"\b(?:due|scheduled|slated|upcoming|coming|expected (?:on|for|out)|set (?:for|to)|await\w*|looms?|ahead of|before|next|publishes|releases"
                   r"|will (?:be )?(?:release|publish|report|announce|come|bring|follow|arrive|decide|meet)\w*|(?:is|are) (?:released|published|announced|out))\b", re.I)
BEHIND = re.compile(r"\b(?:was|were|had|showed|rose|fell|came|beat|missed|lifted|jumped|dropped|drove|sent|pushed|surprised|eased|slowed|accelerated"
                    r"|climbed|reported|released|published|held|moved|grew|increased|decreased|declined|gained|added|lost|slid|sank|stood|hit|topped|exceeded"
                    r"|cooled|firmed|edged|tumbled|surged|soared|slipped|weakened|strengthened|softened|confirmed|revealed|triggered|prompted|disappointed|left|saw)\b", re.I)
OPEN = re.compile(r"\b(?:could|may|might|would|will)\b", re.I)
# Words after which a new statement starts, so a date does not belong to a release named on the other side.
NEW_CLAUSE = re.compile(r"\b(?:as|while|but|whereas|although|though|because|since|until|before|after|ahead|when|where|despite|than)\b|;", re.I)
RESCHEDULED = re.compile(r"\b(?:cancel?led|postponed|delayed|rescheduled|called off|pushed back|brought forward|(?:was|were|been|is|are) (?:moved|shifted))\b", re.I)
IT = re.compile(r"\b(?:it|they|(?:the|this|that|its) (?:\w+ )?(?:report|data|release|figures?|reading|print|publication|numbers|decision))\b", re.I)
LINK_WORDS = FILLER | set("is are was were due out came released published reported set us core headline new bls".split())
CALENDAR_DAYS = 13  # the calendars are loaded for the coming 14 days


def _dates_named(m, written, sentence):
    """The days a date in a sentence can mean, seen from the day on which the sentence was written."""
    if m["iso"] or m["d1"] or m["d2"]:
        try:
            if m["iso"]:
                return {date.fromisoformat(m["iso"])}
            month = MONTH_NAMES.index((m["m1"] or m["m2"])[:3].lower()) + 1
            near = [date(written.year + n, month, int(m["d1"] or m["d2"])) for n in (-1, 0, 1)]
            return {min(near, key=lambda d: abs((d - written).days))}
        except ValueError:
            return set()
    if m["near"]:
        return {written + timedelta(days=m["near"].lower() == "tomorrow")}
    if m["week"]:
        sunday = written + timedelta(days=6 - written.weekday())
        first, last = (written, sunday) if m["week"].lower() == "this" else (sunday + timedelta(days=1), sunday + timedelta(days=7))
        if m["week"].lower() == "coming":
            first = written
        return {first + timedelta(days=n) for n in range((last - first).days + 1)}
    wait = ([d[:3] for d in WEEKDAYS].index(m["day"][:3].lower()) - written.weekday()) % 7
    coming, gone, which = written + timedelta(days=wait), written + timedelta(days=wait - 7), (m["which"] or "").lower()
    if which in ("last", "past", "previous"):
        return {gone}
    if which == "next":
        return {coming, coming + timedelta(days=7)} - {written}
    if which or AHEAD.search(sentence) or RESCHEDULED.search(sentence):
        return {coming} if wait else {coming, coming + timedelta(days=7)}
    if BEHIND.search(sentence) and not (wait == 1 and OPEN.search(sentence)):
        return {gone} if wait else {gone, written}
    return {gone} if wait >= 4 else {coming}  # Tuesday's report is yesterday's on a Wednesday and tomorrow's on a Monday


def date_check(s, today, written=None):
    """A function that names the releases to which a sentence gives another day than the calendars of this run.

    The rules are those of check_events: the official calendar decides about US releases and Fed decisions. What it cannot decide
    stays: other economies, days after its last one, and past days unless it still lists the release as upcoming."""
    written, decisive, passed = written or today, COMPLETE & _loaded_parts(s), s.get("calendar_passed")
    rows = _schedule(s) + _schedule({"calendar": passed})
    parts = {topic: part for topic, _, part, _ in TOPICS}
    listed = {topic: [r for r in rows if topic in _subjects(r["event"])] for topic in parts}

    def days(rows):
        found = {_slot(r[k])[0] for r in rows for k in ("when", "when_new_york") if r.get(k)} - {None}
        return found

    def named(sentence):
        """[(topics, start, end)] for every release in a sentence. Inflation data can be any of three releases."""
        found = []
        if not PRIVATE.search(sentence):
            for topic, pattern in RELEASES.items():
                for m in pattern.finditer(sentence):
                    end = m.end() + re.match(r"\w*", sentence[m.end():]).end()
                    if not NOT_THE_RELEASE.match(sentence[end:]):
                        found.append(((topic,), m.start(), end))
        if not any(topics[0] in INFLATION_TOPICS for topics, _, _ in found):
            found += [(INFLATION_TOPICS, m.start(), m.end()) for m in INFLATION.finditer(sentence)]
        return found

    def abroad(sentence, start, end, region):
        """True if the release belongs to another economy, None if the sentence names none."""
        before = " ".join(sentence[:start].split()[-6:])
        after = " ".join(re.split(r"[,;:]", sentence[end:])[0].split()[:6])
        area = _area(before + " | " + after, None)
        if area is None:
            near = _area(" ".join(before.split()[-3:]), None)
            return not (near is None or near[0] == "USD")
        if area[0]:
            return area[0] != "USD"
        area = _area(region, None) if region else None
        return area[0] != "USD" if area and area[0] else None

    def belongs(sentence, start, end, a, b, groups, releases):
        """Whether the date at a:b is said of the release at start:end."""
        own = re.match(r"['’]s?\b", sentence[b:])
        first = end <= a
        gap = sentence[end:a] if first else sentence[b:start]
        if first and own or NEW_CLAUSE.search(gap) or len(gap.split()) > 9:
            return False
        if any(min(end, b) <= x and y <= max(start, a) for x, y in groups):
            return False
        joined = re.search(r"\band\b|&", gap)
        if first:
            tail = gap[joined.end():] if joined else ""
            return not joined or len(gap[:joined.start()].split()) <= 2 and bool(
                re.search(r"\b(?:are|both|will)\b", tail) or any(end + joined.end() <= x and y <= a for _, x, y in releases))
        if joined and not gap[:joined.start()].strip(" ,"):
            return False
        return bool(own) or not re.match(r"\s*,", gap) or len(sentence[:a].split()) <= 2

    def wrong(topics, dates, tight, meeting):
        rows = [r for topic in topics for r in listed[topic]]
        mine = [r for r in rows if r["home"] == US]
        known = days(mine)
        if meeting:  # A meeting may start a day earlier. The decision itself cannot.
            known |= {((date(today.year, *d) - timedelta(days=1)).month, (date(today.year, *d) - timedelta(days=1)).day) for d in known if d != (2, 29)}
        if not dates or {(d.month, d.day) for d in dates} & known or max(dates) > today + timedelta(days=CALENDAR_DAYS):
            return False
        if not any(r["official"] for r in mine) and not any(parts[topic] in decisive for topic in topics):
            return False
        if today in dates and not isinstance(passed, list):
            return False  # it can be out already
        if min(dates) >= today:
            return True
        # Past releases are no longer listed. One that is still to come has not been published a few days ago.
        return bool(known) and (max(dates) >= today or tight and len(topics) == 1 and parts[topics[0]] in decisive and (today - max(dates)).days <= 10)

    def check(sentence, about="", region=""):
        upcoming = {}
        weekday = False
        groups = []  # dates in a row belong together: Tuesday 13 January, Tuesday and Wednesday, Tuesday to Thursday
        for m in DATE_NAMED.finditer(sentence):
            dates = _dates_named(m, written, sentence)
            if groups and re.fullmatch(r"\s*(?:,|and|or|to|through)?\s*(?:the\s+)?", sentence[groups[-1][1]:m.start()], re.I):
                a, b, earlier = groups[-1]
                # In "Tuesday 13 January" the date resolves which Tuesday.
                explicit = weekday and (m['d1'] or m['d2'] or m['iso']) and not sentence[b:m.start()].strip(' ,')
                if explicit:
                    upcoming.pop(a, None)
                groups[-1] = (a, m.end(), dates if explicit else earlier | dates)
            else:
                groups.append((m.start(), m.end(), dates))
            weekday = bool(m['day'])
            if weekday and (m['which'] or '').lower() not in ('last', 'past', 'previous'):
                n = [d[:3] for d in WEEKDAYS].index(m['day'][:3].lower())
                upcoming.setdefault(groups[-1][0], set()).add(written + timedelta(days=(n - written.weekday()) % 7))
        if not groups:
            return []
        releases = named(sentence)
        if not releases and AHEAD.search(sentence) and IT.search(sentence) and _area(sentence, None) == (None, None):
            it = IT.search(sentence)
            releases = [(topics, *it.span()) for topics, start, end in named(about)[-1:] if not abroad(about, start, end, region)]
        spans, found = [(a, b) for a, b, _ in groups], []
        for topics, start, end in releases:
            foreign = abroad(sentence, start, end, region)
            if foreign:
                continue
            dates, alternatives, tight = set(), set(), False
            for a, b, meant in groups:
                if not belongs(sentence, start, end, a, b, [x for x in spans if x != (a, b)], releases):
                    continue
                head = sentence[:a]
                if re.search(r"\b(?:not|no longer)\s+(?:\w+\s+){0,4}$", head, re.I):
                    continue
                if RESCHEDULED.search(sentence) and not (re.search(r"\b(?:to|until|till|for)\s+$", head) or re.search(r"\bto\b", sentence[a:b])):
                    continue  # it says that this date no longer holds
                gap = sentence[end:a] if end <= a else sentence[b:start]
                tight = tight or all(w in LINK_WORDS for w in re.findall(r"[a-z]{2,}", _plain_name(gap).lower()))
                dates |= meant
                alternatives.update(upcoming.get(a, ()))
            if foreign is None:  # it can mean the release of another economy that the unofficial calendar has on that day
                other = days(r for topic in topics for r in listed[topic] if r["home"] != US)
                if {(d.month, d.day) for d in dates} & other:
                    continue
            # A bare weekday can refer to the next release even when another
            # clause uses past tense. Require a real matching listing to infer it.
            if alternatives and {(d.month, d.day) for d in alternatives} & days(
                    r for topic in topics for r in listed[topic] if r["home"] == US):
                continue
            meeting = ("rate decision" in topics and re.search(r"\bmeet(?:s|ing)?\b", sentence[start:end], re.I)
                       and not re.search(r"\b(?:ends?|concludes?|decision|announc\w*)\b", sentence[end:], re.I))
            if wrong(topics, dates, tight, meeting):
                when = sorted({r["when"] for topic in topics for r in listed[topic] if r["home"] == US and r["official"]})
                found.append("%s (%s)" % ("inflation data" if len(topics) > 1 else topics[0], "listed for " + ", ".join(when) if when else "not listed"))
        return found

    check.named = named
    return check


def without_contradicted(value, check, found, about="", region=""):
    """Text, list or object without the sentences whose date the calendars contradict. found collects the releases concerned.
    The title of an entry says what "the report" in its other texts is."""
    if isinstance(value, str):
        kept, whole = [], True
        for sentence in SENTENCE_END.split(value):
            problems = check(sentence, about, region)
            found.extend(problems)
            whole = whole and not problems
            if not problems:
                kept.append(sentence)
            if check.named(sentence):
                about = sentence
        return value if whole else " ".join(kept)
    if isinstance(value, list):
        cleaned = [(v, without_contradicted(v, check, found, about, region)) for v in value]
        return [x for v, x in cleaned if x != "" or v == ""]
    if isinstance(value, dict):
        title = next((value[k] for k in ("title", "development") if isinstance(value.get(k), str)), about)
        region = value["region"] if isinstance(value.get("region"), str) else region
        clean = {}
        for k, v in value.items():
            if isinstance(k, str) and check(k):
                found.extend(check(k))
                continue
            x = without_contradicted(v, check, found, title, region)
            if x != "" or v == "":
                clean[k] = x
        return clean
    return value


def flags_on(flags, field):
    """The flags that concern a field. what_changed may also use earlier observations, so only its own flags count there."""
    return [f for f in flags or [] if field != "what_changed" or not isinstance(f, dict) or f.get("field", field) == field]


def _claim_sign(text, match, sign):
    if sign:
        return sign
    head = text[max(0, match.start() - 60):match.start()]
    tail = text[match.end():match.end() + 60]
    if INVERSE_FX.search(head + tail):
        return "+" if _decline(head, tail) else "-"
    return "-" if _decline(head, tail) else "+"


def states_flagged(text, flags):
    """Distinguish a valid level from a flagged change of the same size.
    Older flags lacking a sign still match the original text."""
    if not flags or not isinstance(text, str):
        return False
    numbers = {(f["number"], f.get("sign") if f.get("sign") in ("+", "-") else None)
               for f in flags if isinstance(f, dict) and isinstance(f.get("number"), str)}
    return any((name, None) in numbers or (name, _claim_sign(text, m, sign)) in numbers
               for m, sign, _, _, name in _figures(text))


def without_flagged(value, flags):
    """Text, list or object without the sentences that state a flagged figure, so that no later run reads it as a source."""
    if isinstance(value, str):
        return " ".join(x for x in re.split(r"(?<=[a-z0-9%)][.!?])\s+", value) if not states_flagged(x, flags))
    if isinstance(value, list):
        return [x for x in (without_flagged(v, flags) for v in value) if x not in ("", None)]
    if isinstance(value, dict):
        clean = {}
        for k, v in value.items():
            if states_flagged(k, flags):
                continue
            x = without_flagged(v, flags_on(flags, k))
            if x not in ("", None) or x == v:
                clean[k] = x
        return clean
    if type(value) in (float, int) and states_flagged(str(value), flags):
        return None
    return value


def limit_unsourced(brief, flags):
    """Apply the same caution to newly generated rows and presentation copies of old ones."""
    if not flags:
        return

    def cites(row):
        ids = row.get("fact_ids", row.get("supporting_fact_ids"))
        return {i for i in ids if isinstance(i, str)} if isinstance(ids, list) else set()

    doubtful = [d for d in brief.get("developments", []) if any(states_flagged(v, flags_on(flags, k)) for k, v in d.items())]
    for d in doubtful:
        d["evidence"] = "unconfirmed"
    for item in brief.get("nasdaq_impact", []):
        if (any(states_flagged(v, flags) for v in item.values())
                or any(cites(item) & cites(d) or similar(item.get("development") or "", d.get("title") or "", numbers=False)
                       for d in doubtful)):
            item.update(direction="unclear", confidence="low")


def check_numbers(brief, allowed, thresholds=()):
    """Return [{number, sign, field, context}] for figures in the brief that match nothing in the inputs.

    A figure matches an input that equals it when rounded to the brief's own precision and does not carry the
    opposite sign. This does not prove that the figure belongs to the thing the sentence is about."""
    pool = set(allowed) | {(abs(float(t)), "-" if t < 0 else "+") for t in thresholds}
    rounded = {}

    def matches(x, sign, decimals, scale):
        if (decimals, scale) not in rounded:
            seen = rounded[(decimals, scale)] = {}
            for v, s in pool:
                seen.setdefault("%.*f" % (decimals, v / scale), set()).add(s)
        signs = rounded[(decimals, scale)].get("%.*f" % (decimals, x), set())
        return bool(signs - {"-" if sign == "+" else "+"}) if sign else bool(signs)

    flags, seen_flags = [], set()
    for key, text in _strings({k: v for k, v in brief.items() if k not in ("sources_used", "sources_unavailable", "number_flags")}):
        for m, sign, x, decimals, name in _figures(text):
            sign = _claim_sign(text, m, sign)
            if matches(x, sign, decimals, 1):
                continue
            unit = re.match(r"\s*([A-Za-z]+)", text[m.end():])
            scale = SCALES.get(unit.group(1).lower()) if unit else None
            if scale and any(matches(x, sign, decimals, scale / s) for s in (1, 1e3, 1e6) if s < scale):
                continue
            k = (name, sign, text[:40])
            if k in seen_flags:
                continue
            seen_flags.add(k)
            a, b = max(0, m.start() - 60), min(len(text), m.end() + 40)
            flags.append({"number": name, "sign": sign, "field": key, "context": ("…" if a else "") + text[a:b] + ("…" if b < len(text) else "")})
    return flags
