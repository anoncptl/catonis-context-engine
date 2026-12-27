"""
Testable scenarios, automatic grading (Brier scores) and historical base rates.

Every horizon in a brief is one forecast on a number code can check:
    Nasdaq-100 % change from the reference close to the close N sessions later
      next_day = 1 session, next_week = 5 sessions, next_month = 21 sessions.
The model picks two cut points (lower_pct, upper_pct) and gives probabilities to
    bear: change < lower_pct     base: between     bull: change > upper_pct
Code resolves it from FRED's NASDAQ100 closes and computes the Brier score.

Brier score (3 outcomes): sum of (probability - outcome)^2. 0 is perfect, 2 is worst.
Two baselines are scored on the same forecasts:
    equal odds  : 1/3 each, always 0.667
    history     : how often each bucket happened historically when VIX was in the same range
If the engine does not beat "history", its probabilities add nothing over base rates.
"""
import json, math
from decimal import Decimal, localcontext
from fractions import Fraction
from datetime import date, datetime, time, timedelta
from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo

from storage import atomic_write

NEW_YORK = ZoneInfo("America/New_York")

HORIZONS = {"next_day": 1, "next_week": 5, "next_month": 21}
VIX_BUCKETS = [(0, 15, "VIX under 15"), (15, 20, "VIX 15 to 20"), (20, 25, "VIX 20 to 25"), (25, 35, "VIX 25 to 35"), (35, 999, "VIX above 35")]
BUCKET_NAMES = ("bear", "base", "bull")


# ---------- New York Stock Exchange calendar ----------
SPECIAL_CLOSURES = {  # unscheduled full-day closures since 2000; add new ones here
    date(2001, 9, 11), date(2001, 9, 12), date(2001, 9, 13), date(2001, 9, 14), date(2004, 6, 11), date(2007, 1, 2),
    date(2012, 10, 29), date(2012, 10, 30), date(2018, 12, 5), date(2025, 1, 9)}


def _nth_weekday(year, month, weekday, n):
    first = date(year, month, 1)
    return first + timedelta(days=(weekday - first.weekday()) % 7 + 7 * (n - 1))


def _easter(year):
    a, b, c = year % 19, year // 100, year % 100
    d = (19 * a + b - b // 4 - (b - (b + 8) // 25 + 1) // 3 + 15) % 30
    e = (32 + 2 * (b % 4) + 2 * (c // 4) - d - c % 4) % 7
    f = d + e - 7 * ((a + 11 * d + 22 * e) // 451) + 114
    return date(year, f // 31, f % 31 + 1)


@lru_cache(maxsize=None)
def holidays(year):
    """Scheduled full-day closures. A Saturday holiday moves to Friday, a Sunday one to Monday."""
    out = {_nth_weekday(year, 1, 0, 3), _nth_weekday(year, 2, 0, 3), _easter(year) - timedelta(days=2),
           _nth_weekday(year, 6, 0, 1) - timedelta(days=7), _nth_weekday(year, 9, 0, 1), _nth_weekday(year, 11, 3, 4)}
    fixed = [date(year, 1, 1), date(year, 7, 4), date(year, 12, 25)] + ([date(year, 6, 19)] if year >= 2022 else [])
    for d in fixed:
        if d.weekday() == 6:
            out.add(d + timedelta(days=1))
        elif d.weekday() < 5:
            out.add(d)
        elif d.month != 1:  # a Saturday New Year's Day is not observed
            out.add(d - timedelta(days=1))
    return frozenset(out)


def is_session(d):
    return d.weekday() < 5 and d not in holidays(d.year) and d not in SPECIAL_CLOSURES


def session_after(d, n=1):
    """The n-th trading session after d."""
    while n:
        d += timedelta(days=1)
        n -= is_session(d)
    return d


def session_before(day, n=1):
    """The n-th trading session before an ISO date, as an ISO date."""
    d = date.fromisoformat(day)
    while n:
        d -= timedelta(days=1)
        n -= is_session(d)
    return d.isoformat()


@lru_cache(maxsize=8)
def _sessions(first, last):
    """Every trading session from one ISO date to another, both included."""
    d, end, out = date.fromisoformat(first), date.fromisoformat(last), []
    while d <= end:
        if is_session(d):
            out.append(d.isoformat())
        d += timedelta(days=1)
    return tuple(out)


def session_on_or_before(d):
    while not is_session(d):
        d -= timedelta(days=1)
    return d


def session_open(d):
    return datetime.combine(d, time(9, 30), NEW_YORK)


def session_close(d):
    """16:00 New York, or 13:00 the day after Thanksgiving, on Christmas Eve and on July 3."""
    early = d == _nth_weekday(d.year, 11, 3, 4) + timedelta(days=1) or (d.month, d.day) in ((12, 24), (7, 3))
    return datetime.combine(d, time(13 if early else 16), NEW_YORK)


def last_completed_session(now_ny):
    """Date of the most recent US cash session that closed at least 15 minutes ago."""
    d = session_on_or_before(now_ny.date())
    if now_ny < session_close(d) + timedelta(minutes=15):
        d = session_on_or_before(d - timedelta(days=1))
    return d.isoformat()


def sessions_between(earlier, later):
    """Trading sessions after one ISO date, up to and including another."""
    d, end, n = date.fromisoformat(earlier), date.fromisoformat(later), 0
    while d < end:
        d += timedelta(days=1)
        n += is_session(d)
    return n


# ---------- base rates ----------

def vix_bucket(v):
    for lo, hi, name in VIX_BUCKETS:
        if lo <= v < hi:
            return lo, hi, name
    return VIX_BUCKETS[-1]


def _change_pct(start, end):
    """Compute from decimal close values before converting to the public float format."""
    from decimal import Decimal
    base = Decimal(str(start))
    return float((Decimal(str(end)) - base) * 100 / base)


def forward_changes(ndx, vix, n):
    """[(date, vix_that_day, % change over exactly the next n sessions)] from aligned histories.

    The end date comes from the exchange calendar. If its close is missing there is no sample, because the next
    available close would turn a longer move into an n-session one."""
    days = _sessions(min(ndx), max(ndx)) if ndx else ()
    return [(d, vix[d], _change_pct(ndx[d], ndx[end])) for d, end in zip(days, days[n:])
            if d in ndx and end in ndx and vix.get(d) is not None]


def _q(xs, p):
    if not xs:
        return None
    xs = sorted(xs)
    k = (len(xs) - 1) * p
    f, c = math.floor(k), math.ceil(k)
    return round(xs[f] + (xs[c] - xs[f]) * (k - f), 2)


def base_rates(ndx, vix, current_vix):
    """Quantiles of forward Nasdaq-100 changes, overall and for the current VIX range."""
    lo, hi, name = vix_bucket(current_vix)
    out = {"vix_now": current_vix, "regime": name, "since": min(ndx) if ndx else None, "horizons": {}}
    for h, n in HORIZONS.items():
        rows = forward_changes(ndx, vix, n)
        same = [c for _, v, c in rows if lo <= v < hi]
        allc = [c for _, _, c in rows]
        out["horizons"][h] = {
            "sessions": n,
            "same_regime": {"count": len(same), **{"p%d" % int(p * 100): _q(same, p) for p in (0.1, 0.25, 0.5, 0.75, 0.9)}},
            "all": {"count": len(allc), **{"p%d" % int(p * 100): _q(allc, p) for p in (0.1, 0.25, 0.5, 0.75, 0.9)}},
        }
    return out


def history_probs(ndx, vix, current_vix, n, lower, upper):
    """Historical frequency of bear/base/bull for these cut points, same VIX range."""
    if not (ndx and vix and current_vix):
        return None
    lo, hi, _ = vix_bucket(current_vix)
    same = [c for _, v, c in forward_changes(ndx, vix, n) if lo <= v < hi]
    if len(same) < 30:
        return None
    bear = sum(c < lower for c in same) / len(same)
    bull = sum(c > upper for c in same) / len(same)
    return {"bear": round(bear * 100, 1), "base": round((1 - bear - bull) * 100, 1), "bull": round(bull * 100, 1), "n": len(same)}


# ---------- forecasts ----------

def brier(probs, outcome):
    probs, outcome = scenario_map(probs), scenario_name(outcome)
    return round(sum(((probs[k] / 100.0) - (1.0 if k == outcome else 0.0)) ** 2 for k in BUCKET_NAMES), 4)


def finite_number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def scenario_name(value):
    return str(value).strip().lower()


def scenario_items(scen):
    """Return canonical identifiers alongside the original, unmodified scenarios."""
    try:
        entries = iter(scen)
    except TypeError:
        return []
    return [(scenario_name(s.get("name", "")), s) for s in entries if isinstance(s, dict)]


def scenario_map(values):
    return {scenario_name(k): v for k, v in values.items()} if isinstance(values, dict) else {}


def normalize(scen):
    """Map the model's scenarios to bear/base/bull probabilities summing to 100."""
    p = {k: 0.0 for k in BUCKET_NAMES}
    for n, s in scenario_items(scen):
        if n in p:
            try:
                value = float(s.get("prob", 0))
            except (TypeError, ValueError, OverflowError):
                continue
            if math.isfinite(value):
                p[n] = max(0.0, value)
    tot = sum(p.values())
    if tot <= 0:
        return {k: round(100 / 3, 1) for k in BUCKET_NAMES}
    return {k: round(v * 100 / tot, 1) for k, v in p.items()}


def outlook_problems(outlook):
    """{horizon: why it cannot be graded as written}. A missing horizon is allowed, a malformed one is not."""
    if outlook is None:
        return {}
    if not isinstance(outlook, dict):
        return {"outlook": "it is not an object"}
    return {h: p for h, p in ((h, _horizon_problem(h, o)) for h, o in outlook.items()) if p}


def cut_problem(o):
    if not isinstance(o, dict):
        return "it is not an object"
    lo, up = o.get("lower_pct"), o.get("upper_pct")
    if not (finite_number(lo) and finite_number(up)):
        return "lower_pct and upper_pct must be numbers"
    if lo >= up:
        return "lower_pct %s is not below upper_pct %s" % (lo, up)
    return None


def _probability_total(probs):
    if not all(finite_number(p) and 0 <= p <= 100 for p in probs):
        return None
    parts = [Decimal(str(p)) for p in probs]
    with localcontext() as ctx:
        # Three percentages need at most three integer digits. Keep every fractional digit.
        ctx.prec = 3 + max(0, -min(p.as_tuple().exponent for p in parts))
        return sum(parts, Decimal(0))


def _horizon_problem(h, o):
    if h not in HORIZONS:
        return "unknown horizon"
    problem = cut_problem(o)
    if problem:
        return problem
    scen = o.get("scenarios")
    if not (isinstance(scen, list) and all(isinstance(x, dict) for x in scen)
            and sorted(scenario_name(x.get("name")) for x in scen) == sorted(BUCKET_NAMES)):
        return "scenarios must be exactly one each of bear, base and bull"
    total = _probability_total([x.get("prob") for x in scen])
    if total is None:
        return "every prob must be a number from 0 to 100"
    if not 99 <= total <= 101:
        display = str(total)
        if len(display) > 30:
            return "probabilities are outside the inclusive 99 to 101 total (exact decimal check)"
        if "." in display and "E" not in display:
            display = display.rstrip("0").rstrip(".")
        return "probabilities sum to %s, not 100" % display
    return None


def probability_map(values):
    """Return a validated copy of the three percentages, ignoring metadata such as n."""
    if not isinstance(values, dict):
        return {}
    canonical = scenario_map(values)
    if len(canonical) != len(values):
        return {}  # ambiguous identifiers after case and whitespace normalization
    p = {k: canonical.get(k) for k in BUCKET_NAMES}
    total = _probability_total(list(p.values()))
    return p if total is not None and 99 <= total <= 101 else {}


def display_probs(o):
    """Prefer a complete saved distribution, otherwise use the complete raw distribution."""
    if not isinstance(o, dict):
        return {}
    saved = probability_map(o.get("probs_normalized"))
    if saved:
        return saved
    entries = scenario_items(o.get("scenarios"))
    if len(entries) != len(BUCKET_NAMES):
        return {}
    return probability_map({name: s.get("prob") for name, s in entries})


def score_only(x):
    """Legacy reduced resolved rows may provide scores without the original forecast detail."""
    return x.get("status") == "resolved" and not any(k in x for k in ("lower_pct", "upper_pct", "sessions", "metric"))


def _reference(value):
    """Parse canonical ISO session dates; reject malformed and unrepresentable horizons."""
    try:
        ref = date.fromisoformat(value)
        # Leave room for all supported forward sessions and holiday calculations.
        return ref if isinstance(value, str) and ref.isoformat() == value and 2 <= ref.year <= 9998 else None
    except (TypeError, ValueError):
        return None


def _moment(text):
    try:
        t = datetime.fromisoformat(text)
        return t if t.utcoffset() is not None else None
    except (TypeError, ValueError, OverflowError):
        return None


def record_matches(x, ref_date, horizon):
    """Match the canonical ID or legacy reference/horizon, without hashing raw archive values."""
    return isinstance(x, dict) and (x.get("id") == "%s|%s" % (ref_date, horizon)
                                    or (x.get("ref_date") == ref_date and x.get("horizon") == horizon))


def record_problem(x):
    """Identify ungradable ledger entries without modifying the archived record."""
    if not isinstance(x, dict):
        return "not gradable (invalid record object)"
    status = x.get("status")
    if status not in ("open", "resolved"):
        return "not gradable (invalid status)"
    h, ref = x.get("horizon"), _reference(x.get("ref_date"))
    if not isinstance(h, str) or h not in HORIZONS:
        return "not gradable (invalid horizon)"
    if ref is None:
        return "not gradable (invalid reference date)"
    reduced = score_only(x)
    if not reduced and cut_problem(x):
        return "not gradable (invalid cut points)"
    if ("probs" in x or not reduced) and not probability_map(x.get("probs")):
        return "not gradable (invalid probabilities)"
    if not reduced and (type(x.get("sessions")) is not int or x["sessions"] != HORIZONS[h]):
        return "not gradable (invalid session count)"
    if status == "open":
        if not is_session(ref):
            return "not gradable (reference date was not a trading day)"
        made = _moment(x.get("made_utc"))
        if made is None or made >= session_close(session_after(ref)):
            return "not gradable (invalid or too-late issuance timestamp)"
    if status == "resolved":
        for key in ("brier", "brier_equal", "brier_history"):
            if key == "brier_history" and x.get(key) is None:
                continue
            value = x.get(key)
            if not finite_number(value) or not 0 <= value <= 2:
                return "not gradable (invalid stored score)"
    return None


def forecast_detail_available(x):
    """A stored score alone cannot supply an original forecast or its odds."""
    return (not record_problem(x) and not score_only(x)
            and not left_out_reason(x))


def left_out_reason(x):
    """Why a forecast stays on the record but out of the averages, or None."""
    if not isinstance(x, dict):
        return record_problem(x)
    ref = _reference(x.get("ref_date"))
    if ref is None:
        return "invalid reference date"
    if not is_session(ref):
        return "reference date was not a trading day"
    made = _moment(x.get("made_utc"))
    if made and made >= session_close(session_after(ref)):
        return "made after the first session it covers had closed"
    return record_problem(x)


def scoreboard(items):
    """Use one eligibility rule and the same paired forecasts for both score means."""
    def exact_mean(rows, key):
        return sum((Fraction(str(x[key])) for x in rows), Fraction()) / len(rows) if rows else None

    def mean(rows, key):
        value = exact_mean(rows, key)
        return float(value) if value is not None else None

    def picked(x):
        p = probability_map(x.get("probs"))
        return bool(p) and max(p, key=p.get) == scenario_name(x.get("outcome"))

    out = {}
    for h in HORIZONS:
        r = [x for x in items if isinstance(x, dict) and x.get("status") == "resolved" and x.get("horizon") == h and not left_out_reason(x)]
        if not r:
            continue
        paired = [x for x in r if x.get("brier_history") is not None]
        picks = [x for x in r if probability_map(x.get("probs")) and scenario_name(x.get("outcome")) in BUCKET_NAMES]
        engine, history = exact_mean(paired, "brier"), exact_mean(paired, "brier_history")
        display = paired_brier_text(engine, history) if paired else None
        verdict = ("ties history" if engine == history else "beats history" if engine < history else "worse than history") if paired else "n/a"
        out[h] = {"n": len(r), "n_paired": len(paired), "brier": mean(r, "brier"), "brier_equal": mean(r, "brier_equal"),
                  "brier_history": float(history) if paired else None, "brier_paired": float(engine) if paired else None,
                  "paired_display": display, "paired_verdict": verdict,
                  "top_pick_right": sum(picked(x) for x in picks), "n_top_pick": len(picks)}
    return out


def paired_brier_text(engine, history):
    """Display three or more places; choose the verdict before any binary float conversion."""
    values = tuple(x if isinstance(x, Fraction) else Fraction(str(x)) for x in (engine, history))
    def display(value, places):
        with localcontext() as ctx:
            ctx.prec = max(places + 10, 40)
            dec = Decimal(value.numerator) / Decimal(value.denominator)
            whole, fraction = format(dec, ".%df" % places).split(".")
        return whole + "." + fraction.rstrip("0").ljust(3, "0")

    pair = tuple(display(x, 6) for x in values)
    if values[0] != values[1]:
        for places in range(7, 25):
            if pair[0] != pair[1]:
                break
            pair = tuple(display(x, places) for x in values)
        if pair[0] == pair[1]:
            # Extremely close means cannot be safely distinguished at display precision.
            pair = tuple(str(x) for x in values)
    return pair


class Ledger:
    def __init__(self, path, items=None):
        """items replaces what the file holds, for a caller that has already read and checked it."""
        self.path = Path(path)
        self.items = items if items is not None else json.loads(self.path.read_text()) if self.path.exists() else []

    def save(self):
        atomic_write(self.path, json.dumps(self.items, indent=1))

    def record(self, brief_id, made_utc, ref_date, outlook, vix_now, ndx_hist, vix_hist, *, preserve_briefs=()):
        """Store one forecast per (reference session, horizon). A later run replaces the earlier one until the next
        session opens, unless its archived brief is preserved. From then on an existing forecast stands,
        and once that session closes nothing is added. Invalid issuance timestamps cannot create or replace rows."""
        added = []
        ref, made = _reference(ref_date), _moment(made_utc)
        if ref is None or not is_session(ref) or made is None:
            return added
        first = session_after(ref)
        if made >= session_close(first):
            return added
        opened = made >= session_open(first)
        for h, n in HORIZONS.items():
            o = outlook.get(h) if isinstance(outlook, dict) else None
            if _horizon_problem(h, o):
                continue
            lo, up = float(o["lower_pct"]), float(o["upper_pct"])
            probs = normalize(o["scenarios"])
            hist = history_probs(ndx_hist, vix_hist, vix_now, n, lo, up)
            item = {"id": "%s|%s" % (ref_date, h), "brief": brief_id, "made_utc": made_utc, "horizon": h, "sessions": n,
                    "metric": "Nasdaq-100 % change", "ref_date": ref_date, "lower_pct": lo, "upper_pct": up,
                    "probs": probs, "history_probs": hist, "status": "open"}
            existing = [x for x in self.items if record_matches(x, ref_date, h)]
            if any(record_problem(x) or x.get("status") != "open" or (isinstance(x.get("brief"), str) and x["brief"] in preserve_briefs) for x in existing):
                continue  # keep invalid archives, resolved rows and forecasts of preserved briefs
            if existing and opened:
                continue
            if existing:
                self.items = [x for x in self.items if not record_matches(x, ref_date, h)]
            self.items.append(item)
            added.append(item)
        return added

    def resolve(self, ndx_hist):
        """Grade every open forecast whose reference and final closes are both in the data. A gap in the data
        leaves the forecast open instead of grading it on the wrong day."""
        done = []
        for x in self.items:
            if record_problem(x) or x["status"] != "open":
                continue
            ref, end = self._closes(x)
            if ref not in ndx_hist or end not in ndx_hist:
                continue
            chg = _change_pct(ndx_hist[ref], ndx_hist[end])
            outcome = "bear" if chg < x["lower_pct"] else ("bull" if chg > x["upper_pct"] else "base")
            hist = probability_map(x.get("history_probs"))
            x.update({"status": "resolved", "ref_close": ndx_hist[ref], "end_date": end, "end_close": ndx_hist[end],
                      "change_pct": round(chg, 2), "outcome": outcome, "brier": brier(x["probs"], outcome),
                      "brier_equal": brier({k: 100 / 3 for k in BUCKET_NAMES}, outcome),
                      "brier_history": brier(hist, outcome) if hist else None})
            done.append(x)
        return done

    @staticmethod
    def _closes(x):
        """(reference, final) session dates of a forecast."""
        d = date.fromisoformat(x["ref_date"])
        return d.isoformat(), session_after(d, HORIZONS[x["horizon"]]).isoformat()

    def missing_closes(self, ndx_hist):
        """Dates that open forecasts need but that the price data has skipped."""
        newest = max(ndx_hist, default="")
        return sorted({d for x in self.items if not record_problem(x) and x["status"] == "open"
                       for d in self._closes(x) if d < newest and d not in ndx_hist})

    def summary(self):
        valid = [x for x in self.items if not record_problem(x)]
        res = [x for x in valid if x["status"] == "resolved" and not left_out_reason(x)]
        out = {"open": sum(x["status"] == "open" for x in valid), "resolved": len(res), "by_horizon": {}}
        if len(valid) != len(self.items):
            out["not_gradable"] = len(self.items) - len(valid)
        for h, v in scoreboard(valid).items():
            out["by_horizon"][h] = {k: round(b, 3) if isinstance(b, float) else b for k, b in v.items()}
        # A damaged end date keeps its record and its score. It must not stop the run that reads it.
        out["recent"] = sorted(res, key=lambda x: x["end_date"] if isinstance(x.get("end_date"), str) else str(x.get("ref_date") or ""),
                               reverse=True)[:12]
        return out

    def prompt_block(self):
        s = self.summary()
        lines = ["Forecasts are graded by code, not by you. Resolved so far: %d, open: %d." % (s["resolved"], s["open"])]
        if s.get("not_gradable"):
            lines.append("Archived forecasts not gradable due to invalid record fields: %d." % s["not_gradable"])
        for h, v in s["by_horizon"].items():
            comparison = "paired n=0, history n/a"
            if v["n_paired"]:
                paired, hist = v["paired_display"]
                comparison = "paired n=%d, your Brier %s vs history %s" % (v["n_paired"], paired, hist)
            top = "%d/%d" % (v["top_pick_right"], v["n_top_pick"]) if v["n_top_pick"] else "n/a"
            lines.append("%s: n=%d, your Brier %.3f vs equal-odds %.3f (lower is better). %s. Top pick right %s" % (
                h, v["n"], v["brier"], v["brier_equal"], comparison, top))
        for x in s["recent"][:6]:
            if score_only(x) or not finite_number(x.get("change_pct")):
                lines.append("- %s %s: legacy stored Brier %.3f; original forecast detail unavailable" %
                             (x["ref_date"], x["horizon"], x["brier"]))
                continue
            lines.append("- %s %s: cut points %.2f/%.2f, probs %s, actual %+.2f%% -> %s, Brier %.3f" % (
                x["ref_date"], x["horizon"], x["lower_pct"], x["upper_pct"], probability_map(x["probs"]),
                x["change_pct"], scenario_name(x["outcome"]), x["brier"]))
        return "\n".join(lines)
