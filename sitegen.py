"""
Static website for the Context Engine. The look lives in design.py, the briefing page in minimal.py. No external files.

  site/index.html      latest brief, data, calendar and source health
  site/record.html     forecast record: every graded scenario and Brier scores
  site/archive.html    list of every brief
  site/b/<id>.html     each brief on its own page
"""
import html, json, os, shutil, tempfile
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from urllib.parse import quote, urlsplit

import design
import minimal
import scoring
from design import e

VIENNA = ZoneInfo("Europe/Vienna")
H_LABEL = {"next_day": "Next session", "next_week": "Next 5 sessions", "next_month": "Next 21 sessions"}

def fmt_time(iso):
    try:
        return datetime.fromisoformat(iso).astimezone(VIENNA).strftime("%a %d %b %Y, %H:%M %Z")
    except Exception:
        return e(iso)


def _safe_url(value):
    value = minimal.text(value)
    if not value or any(c.isspace() or ord(c) < 32 or c in '\\<>"' for c in value):
        return "#"
    try:
        parsed = urlsplit(value)
        if parsed.scheme in ("http", "https") and parsed.hostname and parsed.username is None and parsed.password is None:
            return value
    except ValueError:
        pass
    return "#"


def page(title, body, active, prefix="", lead=""):
    prefix = minimal.nav_prefix(prefix)
    return design.shell("Catonis Context Engine · " + title, design.header(active, prefix)
                        + '<section class="hero"><h1>%s</h1>%s</section>' % (e(title), '<p class="mid">%s</p>' % e(lead) if lead else "") + body
                        + '<footer>Coverage varies with source availability. Prices are historical. Nasdaq-100 scenarios are conditional and graded automatically. This is not investment advice.</footer>')


def render_brief(b, prefix=""):
    b = minimal.brief_view(b)
    prefix = minimal.nav_prefix(prefix)
    out = [minimal.global_html(b, primary=False)]
    flags = b["number_flags"]
    check = ('<span class="chip bad">%d unsourced number%s</span>' % (len(flags), "" if len(flags) == 1 else "s") if flags else
             '<span class="chip">Numbers check <b>clean</b></span>' if b["numbers_checked"] else
             '<span class="chip">Numbers check unavailable</span>')
    out.append('<div class="meta"><span class="chip">%s</span><span class="chip">Made <b>%s</b></span>%s</div>' % (
        e(b["slot_label"]), fmt_time(minimal.text(b.get("made_utc"))), check))
    hz = []
    outlook = b.get("outlook")
    outlook = outlook if isinstance(outlook, dict) else {}
    has_warning = False
    for h in ("next_day", "next_week", "next_month"):
        o = outlook.get(h)
        if not isinstance(o, dict) or not o:
            continue
        if o.get("reference_only"):
            has_warning = True
            hz.append('<div class="h"><p>%s-session historical comparison only · earlier forecast %s stands; no new forecast issued.</p></div>' %
                      (scoring.HORIZONS[h], e(o.get("source_brief"))))
            continue
        hp = scoring.probability_map(o.get("history_probs"))
        probs = scoring.display_probs(o)
        entries = dict(scoring.scenario_items(o.get("scenarios")))
        bad_cuts = scoring.cut_problem(o)
        if bad_cuts or not probs:
            has_warning = True
            reason = "invalid cut points" if bad_cuts else "invalid probabilities"
            details = "".join('<p><b>%s</b> %s</p><p class="inv">%s</p>' % (
                n, e(entries[n].get("text")), e(entries[n].get("invalidation")))
                for n in scoring.BUCKET_NAMES if n in entries)
            hz.append('<div class="h"><h3>%s</h3><p class="warn">not gradable (%s)</p>%s<p class="small muted">%s</p></div>' % (
                H_LABEL[h], reason, details, e(o.get("confidence_reason"))))
            continue
        sc = []
        for n in scoring.BUCKET_NAMES:
            s = entries.get(n, {})
            p = probs[n]
            p = int(p) if isinstance(p, float) and p.is_integer() else p
            cond = {"bear": "below %+.2f%%" % o["lower_pct"], "bull": "above %+.2f%%" % o["upper_pct"],
                    "base": "%+.2f%% to %+.2f%%" % (o["lower_pct"], o["upper_pct"])}[n]
            hist = ' · history %s%%' % hp[n] if hp else ""
            sc.append('<div class="sc %s"><div class="row"><span>%s %s</span><span>%s%%</span></div>'
                      '<div class="bar"><i style="width:%s%%"></i>%s</div><p>%s</p><p class="inv">Invalid if: %s</p></div>' % (
                          e(n), e(n), '<span class="muted" style="text-transform:none;letter-spacing:0;font-weight:400">%s%s</span>' % (e(cond), e(hist)),
                          e(p), e(p), '<u style="left:%s%%"></u>' % hp[n] if hp else "", e(s.get("text")), e(s.get("invalidation"))))
        hz.append('<div class="h"><h3>%s</h3><div class="cut">Nasdaq-100 change vs the %s close · confidence %s</div>%s<p class="small muted" style="margin-top:8px">%s</p></div>' % (
            H_LABEL[h], e(b.get("ref_date")), e(o.get("confidence")), "".join(sc), e(o.get("confidence_reason"))))
    ev = b["scheduled_events"]
    if ev:
        out.append('<section class="panel"><h2>Scheduled events (engine)</h2><div class="scroll"><table><tr><th>When (CET)</th><th>Event</th><th>Why it matters</th><th>Source</th></tr>%s</table></div></section>' % ''.join(
            '<tr><td class="n">%s</td><td>%s</td><td>%s</td><td class="muted small">%s</td></tr>' % (
                e(x.get("when_vienna")), e(x.get("event")), e(x.get("why_it_matters")), e(x.get("source"))) for x in ev))
    ov = b["overlap_with_previous"]
    if any(ov[k] for k in ("continuing", "new", "fading")):
        out.append('<section class="grid g3">%s</section>' % ''.join(
            '<div class="panel"><h2>%s</h2><ul>%s</ul></div>' % (lab, ''.join('<li>%s</li>' % e(i) for i in ov[k]) or '<li class="muted">none</li>')
            for k, lab in (("continuing", "Continuing"), ("new", "New"), ("fading", "Fading"))))
    if ov["echo_check"] or b["watch_list"]:
        out.append('<section class="grid g2"><div class="panel"><h2>Echo check</h2><p>%s</p></div><div class="panel"><h2>Watch next session</h2><ul>%s</ul></div></section>' % (
            e(ov["echo_check"]), ''.join('<li>%s</li>' % e(i) for i in b["watch_list"]) or '<li class="muted">none</li>'))
    if flags:
        out.append('<section class="panel"><h2>Numbers the engine could not match to a source</h2>%s<p class="small muted">Treat these figures as unverified.</p></section>' % ''.join(
            '<div class="flag"><b class="mono">%s</b> · %s</div>' % (e(f["number"]), e(f["context"])) for f in flags))
    out.append(minimal.nasdaq_html(b))
    if hz:
        out.append(minimal.legacy_heading())
        if b["ref_date"]:
            out.append('<div class="meta"><span class="chip">Reference close <b>%s</b></span></div>' % e(b["ref_date"]))
        heading = "Scenarios" if has_warning else "Scenarios · graded automatically"
        out.append('<section><h2>%s</h2><div class="grid g3">%s</div>'
                   '<p class="small muted" style="margin-top:8px">The grey tick on each bar is how often that outcome happened historically with VIX in the same range. '
                   'The record page compares the engine and historical probabilities.</p></section>' % (heading, ''.join(hz)))
    out.append('<section class="panel"><h2>Record</h2><p>%s</p><p class="small"><a href="%srecord.html">Full forecast record</a></p></section>' % (
        e(b["record_comment"]), e(prefix)))
    posts = b["posts_used"]
    if posts:
        out.append('<section class="panel"><h2>Cboe posts read</h2><div class="scroll"><table><tr><th>Date</th><th>Title</th><th>Text</th></tr>%s</table></div></section>' % ''.join(
            '<tr><td class="n">%s</td><td><a href="%s">%s</a>%s</td><td class="small muted">%s</td></tr>' % (
                e(p.get("date") or "–"), e(_safe_url(p.get("url"))), e(p.get("title")), ' <span class="muted small">(%s)</span>' % e(p.get("tag")) if p.get("tag") and p.get("tag") != "new" else (' <span class="muted small">(seen before)</span>' if p.get("older") else ""),
                "full article" if p.get("text_source") == "full_article" else "summary only") for p in posts))
    return ''.join(out)


def _status_view(value):
    st = dict(value) if isinstance(value, dict) else {}
    required = {"facts": ("label", "value", "source", "as_of"),
                "checks": ("what", "date", "a", "b", "agree", "note"),
                "calendar": ("when_vienna", "when_new_york", "event", "source"),
                "earnings": ("day", "ticker"), "consensus": ("when_vienna", "event"),
                "edgar": ("filed", "ticker"), "odds": ("venue", "event"),
                "fed": ("time_vienna", "title"), "central_banks": ("bank", "title"), "gdelt": ("headline",), "headlines": ("headline",)}
    for key, keys in required.items():
        rows = []
        for original in minimal.records(st.get(key)):
            if any(k not in original for k in keys):
                continue
            row = dict(original)
            if key in ("edgar", "fed", "central_banks", "gdelt", "headlines"):
                row["link"] = _safe_url(row.get("link"))
            if key == "facts":
                row["group"] = minimal.text(row.get("group")) or "Other"
                row.setdefault("unit", "")
            elif key == "checks" and not isinstance(row["agree"], bool):
                continue
            elif key == "earnings":
                for name in ("name", "timing", "estimate_eps"):
                    row.setdefault(name, None)
            elif key == "edgar":
                row["items"] = minimal.strings(row.get("items"))
                row["excerpt"] = minimal.text(row.get("excerpt"))
            elif key == "odds":
                row["markets"] = [m for m in minimal.records(row.get("markets")) if "outcome" in m and "prob_pct" in m]
            rows.append(row)
        st[key] = rows
    health = st.get("status")
    st["status"] = {k: {"name": minimal.text(v.get("name")) or k, "ok": v.get("ok") is True, "detail": v.get("detail", ""), "kind": minimal.text(v.get("kind"))}
                    for k, v in health.items() if isinstance(v, dict)} if isinstance(health, dict) else {}
    return st


def render_status(st):
    st = _status_view(st)
    out = []
    F = st["facts"]
    if F:
        groups = {}
        for f in F:
            groups.setdefault(f["group"], []).append(f)
        rows = ''.join('<tr><th colspan="5" style="padding-top:16px">%s</th></tr>' % e(g) + ''.join(
            '<tr><td>%s%s</td><td class="n">%s %s</td><td class="n muted">%s</td><td class="n">%s</td><td class="small muted">%s</td></tr>' % (
                '<span class="muted small">%s</span> ' % e(f["id"]) if minimal.text(f.get("id")) else '',
                e(f["label"]), e(f["value"]), e(f["unit"]), e(f.get("change") or ""), e(f["as_of"]) + (' <span class="old">old</span>' if f.get("stale") is True else ""),
                e(f["source"]) + (" · " + minimal.KIND_NOTES[f["kind"]] if minimal.text(f.get("kind")) in minimal.KIND_NOTES else "")
                + (" (saved %s)" % e(f["saved_utc"][:10]) if minimal.text(f.get("saved_utc")) else "")) for f in fs)
            for g, fs in groups.items())
        out.append('<section class="panel"><h2>Evidence · observations, expectations and official releases</h2><div class="scroll"><table>'
                   '<tr><th>What</th><th>Value</th><th>Change</th><th>As of</th><th>Source</th></tr>%s</table></div></section>' % rows)
    ch = st.get("checks") or []
    if ch:
        out.append('<section class="panel"><h2>Cross-source checks</h2><div class="scroll"><table><tr><th>What</th><th>Date</th><th>Source A</th><th>Source B</th><th>Result</th></tr>%s</table></div></section>' % "".join(
            '<tr><td>%s</td><td class="n">%s</td><td class="n">%s</td><td class="n">%s</td><td class="%s">%s, %s</td></tr>' % (
                e(c["what"]), e(c["date"]), e(c["a"]), e(c["b"]), "ok" if c["agree"] else "warn", "agree" if c["agree"] else "DISAGREE", e(c["note"])) for c in ch))
    cal = st.get("calendar") or []
    if cal:
        out.append('<section class="panel"><h2>Official calendar · next 14 days</h2><div class="scroll"><table><tr><th>CET/CEST</th><th>New York</th><th>Event</th><th>Source</th></tr>%s</table></div></section>' % "".join(
            '<tr><td class="n">%s</td><td class="n muted">%s</td><td>%s</td><td class="small muted">%s%s</td></tr>' % (
                e(c["when_vienna"]), e(c["when_new_york"]), e(c["event"]), e(c["source"]), " · " + e(c["time_note"]) if c.get("time_note") else "") for c in cal))
    ern = st.get("earnings") or []
    if ern:
        out.append('<section class="panel"><h2>Earnings · largest Nasdaq-100 names, next 45 days</h2><div class="scroll"><table><tr><th>Date</th><th>Company</th><th>When</th><th>EPS estimate</th></tr>%s</table></div></section>' % "".join(
            '<tr><td class="n">%s</td><td><b class="mono">%s</b> <span class="muted small">%s</span></td><td class="small muted">%s</td><td class="n">%s</td></tr>' % (
                e(x["day"]), e(x["ticker"]), e(x["name"]), e(x["timing"] or "time not given"), e(x["estimate_eps"] if x["estimate_eps"] is not None else "–")) for x in ern))
    cons = st.get("consensus") or []
    if cons:
        out.append('<details class="more"><summary>Consensus forecasts · unofficial</summary><div class="scroll"><table><tr><th>CET/CEST</th><th>Economy</th><th>Event</th><th>Forecast</th><th>Previous</th></tr>%s</table></div></details>' % "".join(
            '<tr><td class="n">%s</td><td>%s</td><td>%s</td><td class="n">%s</td><td class="n muted">%s</td></tr>' % (
                e(c["when_vienna"]), e(c.get("currency") or ""), e(c["event"]), e(c.get("forecast") or "–"), e(c.get("previous") or "–")) for c in cons))
    ed = st.get("edgar") or []
    out.append('<section class="panel"><h2>SEC 8-K filings · 10 largest Nasdaq-100 companies, last 4 days</h2>%s</section>' % (
        '<div class="scroll"><table><tr><th>Filed</th><th>Company</th><th>Items</th><th>Excerpt</th></tr>%s</table></div>' % "".join(
            '<tr><td class="n">%s</td><td class="n"><a href="%s">%s</a></td><td class="small">%s</td><td class="small muted">%s</td></tr>' % (
                e(f["filed"]), e(f["link"]), e(f["ticker"]), e("; ".join(f["items"])), e((f.get("excerpt") or "")[:260])) for f in ed)
        if ed else ('<p class="muted">No 8-K filings in the window.</p>' if st["status"].get("edgar", {}).get("ok")
                    else '<p class="muted">SEC filings unavailable for this run.</p>')))
    odds = st.get("odds") or []
    if odds:
        out.append('<section class="panel"><h2>Fed decision odds · prediction markets</h2><div class="grid g3">%s</div>'
                   '<p class="small muted" style="margin-top:8px">Market prices from public data, not CME FedWatch.</p></section>' % "".join(
                       '<div><p class="small"><b>%s</b> · %s%s</p><table>%s</table></div>' % (
                           e(o["venue"]), e(o["event"]), " · " + e(o["close"]) if o.get("close") else "",
                           "".join('<tr><td class="small">%s</td><td class="n">%s%%</td></tr>' % (e(m["outcome"]), e(m["prob_pct"])) for m in o["markets"])) for o in odds))
    fed = st.get("fed") or []
    if fed:
        out.append('<section class="panel"><h2>Federal Reserve · last 7 days</h2><ul>%s</ul></section>' % "".join(
            '<li><span class="mono small muted">%s</span> <a href="%s">%s</a></li>' % (e(f["time_vienna"]), e(f["link"]), e(f["title"])) for f in fed))
    banks = st.get("central_banks") or []
    if banks:
        out.append('<section class="panel"><h2>Other central banks · last 7 days</h2><ul>%s</ul></section>' % "".join(
            '<li><span class="mono small muted">%s</span> %s · <a href="%s">%s</a></li>' % (e(f.get("time_vienna")), e(f["bank"]), e(f["link"]), e(f["title"])) for f in banks))
    for key, lab in (("gdelt", "Global and geopolitical headlines (GDELT) · unverified"), ("headlines", "Market headlines since the last close (Google News) · unverified")):
        hs = st.get(key) or []
        if hs:
            out.append('<details class="more"><summary>%s · %d</summary><ul>%s</ul></details>' % (lab, len(hs), "".join(
                '<li><span class="mono small muted">%s</span> <a href="%s">%s</a> <span class="muted small">%s</span></li>' % (
                    e(h.get("time_vienna")), e(h.get("link")), e(h.get("headline")), e(h.get("publisher"))) for h in hs)))
    stt = st.get("status") or {}
    health = minimal.source_health(stt)
    n_ok = sum(1 for v in health if v["ok"])
    out.append('<section class="panel" id="health"><h2>Source health · %d of %d working · checked %s</h2><div class="scroll"><table><tr><th>Source</th><th>Status</th><th>Detail</th></tr>%s</table></div>'
               '<p class="small muted" style="margin-top:8px">A failed source is skipped or, where its detail says so, filled from an earlier run with its original dates.</p></section>' % (
                   n_ok, len(health), fmt_time(st.get("utc")), "".join(
                       '<tr><td>%s%s</td><td class="%s mono small">%s</td><td class="small muted">%s</td></tr>' % (
                           e(v["name"]), '<br><span class="muted small">%s</span>' % e(v["kind"]) if v["kind"] else "", "ok" if v["ok"] else "fail", "working" if v["ok"] else "failed", e(v["detail"])) for v in stt.values())))
    return "".join(out), n_ok, len(health)


def render_record(ledger):
    res, opn, invalid = [], [], []
    for x in ledger:
        problem = scoring.record_problem(x)
        if problem:
            x = x if isinstance(x, dict) else {}
            h = x.get("horizon")
            label = H_LABEL.get(h, h) if isinstance(h, str) else "invalid horizon value"
            invalid.append('<li>%s · %s · %s · %s</li>' % (
                e(x.get("ref_date")), e(label), e(x.get("id")), e(problem)))
            continue
        row = dict(x, history_probs=scoring.probability_map(x.get("history_probs")))
        if "probs" in x:
            row["probs"] = scoring.probability_map(x["probs"])
        if x["status"] == "resolved":
            row["outcome"] = scoring.scenario_name(x.get("outcome"))
            res.append(row)
        elif x["status"] == "open":
            opn.append(row)
    out = ['<section class="panel"><h2>How to read this</h2><p>A brief can include forecasts of the Nasdaq-100 change from a reference close '
           'to the close 1, 5 or 21 sessions later, split into bear, base and bull by two cut points. Code grades them from FRED closes.</p>'
           '<p class="small muted">A Brier score of 0 is perfect and 2 is the worst. Equal odds (one third each) always score 0.667. '
           'History uses how often each outcome happened in the past with VIX in the same range. '
           'The paired engine and history scores cover the same forecasts with available historical probabilities.</p></section>']
    if invalid:
        out.append('<section class="panel"><h2>Archived forecasts · not gradable</h2><ul class="warn">%s</ul></section>' % "".join(invalid))
    rows, board = [], scoring.scoreboard(res)
    left_out = [x for x in res if scoring.left_out_reason(x)]
    for h in ("next_day", "next_week", "next_month"):
        r = board.get(h)
        if not r:
            rows.append('<tr><td>%s</td><td class="n" colspan="8"><span class="muted">no graded forecasts yet</span></td></tr>' % H_LABEL[h])
            continue
        paired, hist = r["brier_paired"], r["brier_history"]
        if hist is None:
            paired_text, hist_text, verdict = "–", "–", "n/a"
        else:
            paired_text, hist_text = r["paired_display"]
            verdict = r["paired_verdict"]
        rows.append('<tr><td>%s</td><td class="n">%d</td><td class="n"><b>%.3f</b></td><td class="n muted">%.3f</td>'
                    '<td class="n">%s</td><td class="n">%d</td><td class="n">%s</td><td class="n">%s</td><td class="n">%s</td></tr>' % (
            H_LABEL[h], r["n"], r["brier"], r["brier_equal"], ("%d/%d" % (r["top_pick_right"], r["n_top_pick"]) if r["n_top_pick"] else "n/a"), r["n_paired"], paired_text, hist_text, verdict))
    out.append('<section class="panel"><h2>Scoreboard</h2><div class="scroll"><table><tr><th>Horizon</th><th>Graded</th><th>Engine Brier (all)</th><th>Equal odds</th><th>Top pick right</th><th>Paired n</th><th>Engine Brier (paired)</th><th>History Brier (paired)</th><th>Paired result</th></tr>%s</table></div>'
               '<p class="small muted" style="margin-top:8px">%d forecasts still open. A fair verdict needs at least 20 graded forecasts per horizon. Check the paired count when comparing against history. Top-pick accuracy counts only forecasts with known odds and outcomes.%s</p></section>' % (
                   "".join(rows), len(opn), " %d graded forecast%s not counted in the averages; the reason is in the table below." % (
                       len(left_out), " is" if len(left_out) == 1 else "s are") if left_out else ""))
    score_rows = [x for x in res if scoring.score_only(x) or not scoring.finite_number(x.get("change_pct"))]
    if score_rows:
        out.append('<section class="panel"><h2>Legacy recorded scores</h2><p>Original forecast detail unavailable; only eligible recorded scores enter the averages.</p><ul>%s</ul></section>' % "".join(
            '<li>%s · %s · Brier %.3f%s</li>' % (e(x["ref_date"]), e(H_LABEL.get(x["horizon"], x["horizon"])), x["brier"],
                ' · not counted: %s' % e(scoring.left_out_reason(x)) if scoring.left_out_reason(x) else "") for x in score_rows))
    detailed = [x for x in res if x not in score_rows]
    if detailed:
        out.append('<section class="panel"><h2>Graded forecasts</h2><div class="scroll"><table><tr><th>Ref close</th><th>Horizon</th><th>Cut points</th><th>Bear / base / bull</th><th>Actual</th><th>Outcome</th><th>Brier</th><th>History</th></tr>%s</table></div></section>' % "".join(
            '<tr><td class="n">%s</td><td>%s</td><td class="n">%+.2f / %+.2f</td><td class="n">%s / %s / %s</td><td class="n">%+.2f%%</td><td class="mono small">%s%s</td><td class="n">%.3f</td><td class="n muted">%s</td></tr>' % (
                e(x["ref_date"]), H_LABEL[x["horizon"]], x["lower_pct"], x["upper_pct"], e(x["probs"]["bear"]), e(x["probs"]["base"]), e(x["probs"]["bull"]),
                x["change_pct"], e(x["outcome"]), '<br><span class="muted">not counted: %s</span>' % e(scoring.left_out_reason(x)) if scoring.left_out_reason(x) else "", x["brier"], "%.3f" % x["brier_history"] if x.get("brier_history") is not None else "–")
            for x in sorted(detailed, key=lambda x: (minimal.text(x.get("end_date")) or str(x["ref_date"]), x["horizon"]), reverse=True)))
    if opn:
        out.append('<section class="panel"><h2>Open forecasts</h2><div class="scroll"><table><tr><th>Ref close</th><th>Horizon</th><th>Cut points</th><th>Bear / base / bull</th><th>History</th></tr>%s</table></div></section>' % "".join(
            '<tr><td class="n">%s</td><td>%s</td><td class="n">%+.2f / %+.2f</td><td class="n">%s / %s / %s</td><td class="n muted">%s</td></tr>' % (
                e(x["ref_date"]), H_LABEL[x["horizon"]], x["lower_pct"], x["upper_pct"], e(x["probs"]["bear"]), e(x["probs"]["base"]), e(x["probs"]["bull"]),
                "%s / %s / %s" % (x["history_probs"]["bear"], x["history_probs"]["base"], x["history_probs"]["bull"]) if x.get("history_probs") else "–")
            for x in sorted(opn, key=lambda x: str(x["ref_date"]), reverse=True)))
    return "".join(out)


def _read(path, kind):
    """The saved object, an empty one if there is no file, or None if the file is damaged. The file is never changed."""
    if not path.exists():
        return kind()
    try:
        value = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    return value if isinstance(value, kind) else None


def track_html(ledger):
    """The forecast record in one small table. Lower scores are better."""
    if ledger is None:
        return '<p class="warn">The forecast record could not be read. It was not changed.</p>'
    board = scoring.scoreboard(ledger)
    waiting = sum(isinstance(x, dict) and x.get("status") == "open" and not scoring.record_problem(x) for x in ledger)
    rows = "".join('<tr><td>%s</td><td class="n">%d</td><td class="n">%.3f</td><td class="n">%s</td><td>%s</td></tr>' % (
        H_LABEL[h], r["n"], r["brier"], " / ".join(r["paired_display"]) if r["paired_display"] else "–", e(r["paired_verdict"])) for h, r in board.items())
    table = ('<div class="scroll"><table><tr><th>Horizon</th><th>Graded</th><th>Brier score</th><th>Engine / history</th><th>Result</th></tr>%s</table></div>' % rows
             if rows else '<p class="mid">No graded forecasts yet.</p>')
    return table + '<p class="note">Nasdaq-100 scenarios only. A perfect score is 0. Equal probabilities score 0.667. Small samples give little evidence of forecasting skill. %d forecast%s open. <a href="record.html">Full track record</a></p>' % (
        waiting, " is" if waiting == 1 else "s are")


def history_html(briefs):
    briefs = map(minimal.checked_narrative, briefs)
    rows = "".join('<tr><td class="n"><a href="b/%s.html">%s</a></td><td>%s</td></tr>' % (
        e(quote(_archive_id(b), safe="")), e(minimal.day_label(b) or _archive_id(b)), e(minimal.text(b.get("headline")) or "No headline")) for b in briefs)
    return '<table class="stack">%s</table><p class="note"><a href="archive.html">All briefings</a></p>' % rows if rows else ""


def quality_html(st):
    """What a reader should know about the inputs of the newest run before relying on them."""
    view = _status_view(st)
    health = minimal.source_health(view["status"])
    if not health:
        return ""
    failed = [v["name"] for v in health if not v["ok"]]
    old = [str(f["label"]) for f in view["facts"] if f.get("stale") is True]
    apart = [str(c["what"]) for c in view["checks"] if not c["agree"]]
    reused = st.get("reused") if isinstance(st.get("reused"), dict) else {}
    lines = ["%d of %d sources worked in the run of %s." % (len(health) - len(failed), len(health), fmt_time(st.get("utc")))]
    records = view["status"].get("records")
    lines += [e(text) for text in (
        "Not available: %s." % ", ".join(failed) if failed else "",
        "Saved records: %s." % records["detail"] if records and not records["ok"] else "",
        "Filled from an earlier run: %d part%s, with the original dates." % (len(reused), "" if len(reused) == 1 else "s") if reused else "",
        "Old values: %s." % ", ".join(old) if old else "",
        "Sources disagree on: %s." % ", ".join(sorted(set(apart))) if apart else "") if text]
    return '<ul>%s</ul><p class="note"><a href="sources.html">All sources, figures and checks</a></p>' % "".join("<li>%s</li>" % x for x in lines)


def build(data_dir, site_dir):
    """Write all pages to a folder beside the website and move them in only when every one is complete.
    Restore replaced files on installation errors. A hard process stop can still interrupt the swap."""
    data_dir, site_dir = Path(data_dir), Path(site_dir)
    site_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".%s-" % site_dir.name, dir=site_dir.parent) as folder:
        staged = Path(folder) / "site"
        (staged / "b").mkdir(parents=True)
        count = _build_all(data_dir, staged)
        pages = sorted(p for p in staged.rglob("*") if p.is_file())
        broken = [p.name for p in pages if p.suffix == ".html" and not p.read_text(encoding="utf-8").rstrip().endswith("</html>")]
        missing = [n for n in ("index.html", "sources.html", "record.html", "archive.html") if not (staged / n).is_file()]
        if broken or missing:
            raise RuntimeError("incomplete pages: %s" % ", ".join((missing + broken)[:5]))
        (site_dir / "b").mkdir(exist_ok=True)
        # Keep the old contents until the front page goes in last. Hard links
        # cost no extra file data. Copy on file systems without link support.
        installed = []
        try:
            for i, p in enumerate(sorted(pages, key=lambda p: (p.parent == staged, p.name == "index.html"))):
                dest = site_dir / p.relative_to(staged)
                backup = None
                if dest.exists():
                    backup = Path(folder) / str(i)
                    try:
                        os.link(dest, backup)
                    except OSError:
                        shutil.copy2(dest, backup)
                os.replace(p, dest)
                installed.append((dest, backup))
        except BaseException:
            for dest, backup in reversed(installed):
                if backup is None:
                    dest.unlink(missing_ok=True)
                else:
                    os.replace(backup, dest)
            raise
    return count


def _build_all(data_dir, site_dir):
    briefs = []
    for f in sorted((data_dir / "briefs").glob("*.json")) if (data_dir / "briefs").exists() else []:
        try:
            briefs.append(json.loads(f.read_text()))
        except Exception:
            continue
    briefs = [b for b in briefs if isinstance(b, dict) and _archive_id(b)]
    briefs.sort(key=lambda b: minimal.text(b.get("made_utc")) if minimal.local_time(b.get("made_utc")) else "")
    st = _read(data_dir / "latest_status.json", dict)
    st = {} if st is None else st
    ledger = _read(data_dir / "forecasts.json", list)
    latest = briefs[-1] if briefs else None
    if latest and st.get("brief_id") and st["brief_id"] != latest.get("id"):
        # The process can stop between saving the publication marker and the
        # new status. Never attach a different brief's boards to this one.
        st = {}
    status_html, n_ok, n_all = render_status(st) if st else ("", 0, 0)
    count = _build_pages(site_dir, briefs, st, ledger, status_html, n_ok, n_all, latest)
    for b in briefs:
        if not (site_dir / "b" / (_archive_id(b) + ".html")).is_file():
            raise RuntimeError("missing briefing page for %s" % _archive_id(b))
    return count


def _archive_id(b):
    value = b.get("id") if isinstance(b, dict) else None
    if isinstance(value, int) and not isinstance(value, bool):
        value = str(value)
    if not isinstance(value, str) or not value.strip() or value in (".", "..") or len(value.encode("utf-8", "replace")) > 200:
        return ""  # 200 bytes: the id becomes a file name
    if any(c in '/\\' or ord(c) < 32 or 0xD800 <= ord(c) <= 0xDFFF for c in value):
        return ""
    return value


def _build_pages(site_dir, briefs, st, ledger, status_html, n_ok, n_all, latest):
    briefs = [b for b in briefs if _archive_id(b)]

    import os, re as _re
    def _scrub(h):
        for n in ("ANTHROPIC_API_KEY", "FRED_API_KEY", "BLS_API_KEY", "CONTACT_EMAIL", "DISCORD_WEBHOOK_URL", "ALPHAVANTAGE_API_KEY", "EIA_API_KEY"):
            v = os.environ.get(n, "").strip()
            if len(v) >= 6:
                h = h.replace(html.escape(v), "[removed]").replace(v, "[removed]")
        h = _re.sub(r"https://(?:\w+\.)?discord(?:app)?\.com/api/webhooks/[^\s\"'<>\\]+", "[removed]", h)
        return _re.sub(r"sk-ant-[A-Za-z0-9_\-]{8,}", "[key removed]", h)

    def save(path, content):
        path.write_text(_scrub(content), encoding="utf-8")

    def title_for(b):
        day = minimal.day_label(b)
        return "Catonis Context Engine · Global Briefing" + (" · " + day if day else "")

    def link(b, word):
        return '<a href="%s.html">%s: %s</a>' % (e(quote(_archive_id(b), safe="")), word, e(minimal.day_label(b) or _archive_id(b)))

    if isinstance(latest, dict) and latest:
        earlier = [b for b in reversed(briefs) if b is not latest][:6]
        extra = [(anchor, name, design.row(heading, body, anchor)) for anchor, name, heading, body in (
            ("record", "Record", "Forecast track record", track_html(ledger)), ("history", "History", "Previous briefings", history_html(earlier)),
            ("quality", "Data quality", "Sources and data quality", quality_html(st)))]
        save(site_dir / "index.html", minimal.page(title_for(latest), minimal.render(latest, st, extra=extra)))
    else:
        save(site_dir / "index.html", minimal.page("Catonis Context Engine", design.header("latest") + '<section class="hero"><h1>No brief yet</h1></section>'))
    save(site_dir / "sources.html", page("Sources and data", status_html or "<p>No data yet.</p>", "sources", lead="Every input of the newest run, with its value, date, origin and state."))
    save(site_dir / "record.html", page("Forecast record", minimal.legacy_heading() + (
        render_record(ledger) if ledger is not None else '<section class="panel">%s</section>' % track_html(None)), "record"))
    rows = "".join('<tr data-t="%s"><td class="n"><a href="b/%s.html">%s</a></td><td>%s</td><td>%s</td><td class="small muted">%s</td></tr>' % (
        e(" ".join(minimal.text(x) for x in (minimal.day_label(b), _archive_id(b), b.get("headline"), b.get("dominant_driver"))).lower()),
        e(quote(_archive_id(b), safe='')), e(_archive_id(b)), e(minimal.day_label(b)), e(b.get("headline")), e(b.get("dominant_driver")))
        for b in map(minimal.checked_narrative, reversed(briefs)))
    save(site_dir / "archive.html", page("Archive", '<input id="filter" type="search" placeholder="Filter by date, headline or driver" aria-label="Filter briefings">'
        '<table class="stack"><thead><tr><th>Brief</th><th>Day</th><th>Headline</th><th>Driver</th></tr></thead><tbody>%s</tbody></table>' % (
            rows or '<tr><td colspan="4" class="muted">none yet</td></tr>'), "archive", lead="Every saved briefing, newest first, with the figures it was written from."))
    for n, b in enumerate(briefs):
        near = ([link(briefs[n - 1], "Previous")] if n else []) + ([link(briefs[n + 1], "Next")] if n + 1 < len(briefs) else [])
        save(site_dir / "b" / (_archive_id(b) + ".html"), minimal.page(title_for(b), minimal.render(
            b, None, "../", [("", "", design.row("Other briefings", '<p>%s</p>' % "<br>".join(near) if near else ""))])))
    save(site_dir / ".nojekyll", "")
    return len(briefs)
