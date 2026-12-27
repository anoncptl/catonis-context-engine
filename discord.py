"""
Post each new brief to a Discord channel through a webhook (send-only, no bot).

Set the GitHub secret DISCORD_WEBHOOK_URL to turn it on. Without it, nothing is posted.
The post is a digest: headline, summary, the developments that matter most, what is ahead and, separately, what it
may mean for the Nasdaq-100. Everything else stays on the website. Long text is split at section boundaries.

Delivery is recorded message by message, so an interrupted post continues where it stopped. A message whose arrival
is unknown (a timeout after sending) is marked unconfirmed and skipped on resume.
"""
import hashlib, http.client, json, os, re, socket, time, urllib.error, urllib.request
import unicodedata
from datetime import datetime, timedelta, timezone
from pathlib import Path

import minimal
import scoring
from storage import atomic_write

H_LABEL = {"next_day": "Next session", "next_week": "Next 5 sessions", "next_month": "Next 21 sessions"}


def page_url():
    if os.environ.get("CONTEXT_ENGINE_PAGE_URL"):
        return os.environ["CONTEXT_ENGINE_PAGE_URL"]
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    if "/" in repo:
        owner, name = repo.split("/", 1)
        return "https://%s.github.io/%s/" % (owner.lower(), name)
    return None


def _link():
    """The address of the website if it is safe to print, or None."""
    url = page_url()
    return url if isinstance(url, str) and re.fullmatch(r'https?://[^\s<>@\\]+', url) and _size(url) <= 1800 else None


def _text(value):
    """The text without surrounding space, or "" for anything that is not text."""
    return value.strip() if isinstance(value, str) else ""


def _dict(value):
    return value if isinstance(value, dict) else {}


def _entries(value, kind):
    """The entries of a list that have the right type. Anything but a list has none."""
    return [x for x in value if isinstance(x, kind)] if isinstance(value, list) else []


def _probabilities(o):
    """Percentages by canonical scenario name, or None if the forecast is malformed and cannot be shown."""
    if o.get("reference_only") or scoring.cut_problem(o):
        return None
    return scoring.display_probs(o) or None


def _size(value):
    return len(value.encode('utf-16-le', 'surrogatepass')) // 2


def _prefix(value, n):
    return value[:max(0, n)].encode('utf-16-le', 'surrogatepass')[:2 * max(0, n)].decode('utf-16-le', 'ignore')


def _cut(text, n):
    text = _text(text)
    if n <= 0:
        return ""
    return text if _size(text) <= n else _prefix(text, n - 1).rstrip() + "…"


_MARKUP = str.maketrans({c: chr(ord(c) + 0xFEE0) for c in r'\`*_~|@<>[]#'})


def _plain(value):
    """Keep provider text inside a single trusted presentation line."""
    value = ' '.join(_text(value).split())
    value = ''.join(c for c in value if unicodedata.category(c) not in ('Cc', 'Cf', 'Cs'))
    value = re.sub(r'(?i)(?:https?://|www\.)\S+', '(link omitted)', value)
    return value.translate(_MARKUP)


def _observations(b):
    w = b["what_happened"]
    lines = [_plain(w["summary"])] if w["summary"] else []
    lines.extend('**%s:** %s' % (label, _plain(w[key])) for key, label in minimal.OBSERVATIONS if w[key])
    if not lines:
        lines.append('No observation summary available.')
    if b["unconfirmed"]:
        lines.append('**Unconfirmed:** ' + ' · '.join(_plain(x) for x in b["unconfirmed"]))
    if b["number_flags"]:
        lines.append('**Unverified figures:** %d' % len(b["number_flags"]))
    return '\n'.join(lines)


def _interpretations(b):
    rows = []
    for label, key, reason in (("Dominant driver", "dominant_driver", "driver_reason"),
                               ("Leader", "leader", "leader_reason")):
        value = ' · '.join(x for x in (_plain(b[key]), _plain(b[reason])) if x)
        if value:
            rows.append((label, value))
    return rows


def _agenda(b):
    rows = []
    events = [' '.join(x for x in (_plain(ev.get('when_vienna')), _plain(ev.get('event'))) if x)
              for ev in b['scheduled_events'][:6]]
    if any(events):
        rows.append(('Scheduled (CET)', '\n'.join(events)))
    if b['watch_list']:
        rows.append(('Watch', '\n'.join('• ' + _plain(x) for x in b['watch_list'][:4])))
    return rows


def _impact_text(b):
    rows = minimal.impact_rows(b)
    if not rows:
        return 'No separate impact assessment available.'
    return 'Interpretation · potential effects on the Nasdaq-100\n' + '\n\n'.join(
        '\n'.join('**%s:** %s' % (label, _plain(value)) for label, value in row) for row in rows)


def _legacy_fields(brief):
    outlook = brief["outlook"]
    fields = []
    for h in ("next_day", "next_week", "next_month"):
        o = _dict(outlook.get(h))
        p = _probabilities(o)
        if not p:
            continue
        o = {**o, "confidence": _cut(_plain(o.get("confidence")), 80) or "?"}
        hp = scoring.probability_map(o.get("history_probs")) or {}
        lines = []
        for name in ("bear", "base", "bull"):
            cond = {"bear": "< %+.2f%%", "bull": "> %+.2f%%"}.get(name)
            rng = (cond % (o["lower_pct"] if name == "bear" else o["upper_pct"])) if cond else "%+.2f%% to %+.2f%%" % (o["lower_pct"], o["upper_pct"])
            val = p.get(name)
            val = int(val) if isinstance(val, float) and val.is_integer() else val
            hist = " (history %s%%)" % hp[name] if hp.get(name) is not None else ""
            lines.append("`%-4s` %s%% · NDX %s%s" % (name, val, rng, hist))
        fields.append(("%s · confidence %s" % (H_LABEL[h], o["confidence"]), '\n'.join(lines)))
    return fields


def _legacy_note(b, fields):
    notes = []
    if fields:
        notes.append('Conditional scenarios for the Nasdaq-100' + (' from the %s close.' % _plain(b['ref_date']) if b['ref_date'] else '.'))
    if b['fan_reason']:
        notes.append('**Outlook:** ' + _plain(b['fan_reason']))
    for h, label in H_LABEL.items():
        o = _dict(b['outlook'].get(h))
        if o.get('reference_only'):
            source = _plain(o.get('source_brief'))
            notes.append('%s · historical comparison only%s. No new forecast issued.' % (label, ' · ' + source if source else ''))
    return '\n'.join(notes)


def card(brief, sources_ok=None, sources_total=None):
    b = minimal.brief_view(brief)
    fields = []

    def add(name, value, inline=False):
        if _text(value):
            fields.append({'name': _cut(name, 250), 'value': _cut(value, 1000), 'inline': inline})

    for label, value in _interpretations(b):
        add(label, '**Interpretation**\n' + value, True)
    for label, value in _agenda(b):
        add(label, value)
    add('Nasdaq Intelligence', _impact_text(b))
    forecasts = _legacy_fields(b)
    note = _legacy_note(b, forecasts)
    if note:
        add(minimal.LEGACY_OUTLOOK, note)
    for label, value in forecasts:
        add(label, value)
    foot = ' · '.join(x for x in (_plain(b['slot_label']), _plain(b.get('id'))) if x)
    if type(sources_total) is int and type(sources_ok) is int and 0 <= sources_ok <= sources_total and sources_total:
        foot += ' · %d/%d sources' % (sources_ok, sources_total)
    check = '%d unsourced' % len(b['number_flags']) if b['number_flags'] else 'clean' if b['numbers_checked'] else 'unavailable'
    foot = _cut((foot + ' · numbers check ' + check).strip(' ·'), 300)
    title = _cut(_plain(b['headline']) or 'Context Engine', 250)
    description = _cut('**Global Briefing**\nCoverage depends on available inputs.\n**Observations**\n' + _observations(b), 1400)
    budget = 6000 - _size(title) - _size(description) - _size(foot) - sum(_size(f['name']) for f in fields)
    for remaining, field in zip(range(len(fields), 0, -1), sorted(fields, key=lambda f: _size(f['value']))):
        field['value'] = _cut(field['value'], min(1000, budget // remaining))
        budget -= _size(field['value'])
    embed = {'title': title, 'description': description, 'color': 0xE8E8E8, 'fields': fields, 'footer': {'text': foot}}
    url = _link()
    if url:
        embed['url'] = url
    content = 'New Context Engine brief' + (': <%s>' % url if url else '')
    return {'username': 'Context Engine', 'content': content, 'embeds': [embed], 'allowed_mentions': {'parse': []}}


LIMIT = 1990
MAX_DEVELOPMENTS, MAX_IMPACTS, MAX_EVENTS, MAX_WATCH = 3, 3, 4, 3


def _short(value, n):
    """Escaped text of at most n units, ending with a full sentence if one ends in the second half."""
    value = _plain(value)
    if _size(value) <= n:
        return value
    piece = _prefix(value, n - 1)
    end = max(piece.rfind(mark) for mark in ('. ', '? ', '! '))
    if end >= len(piece) // 2:
        return piece[:end + 1]
    return (piece.rpartition(' ')[0] or piece).rstrip(' ,;:') + '…'


def _briefing_section(b):
    w = b['what_happened']
    lines = ['## Global Briefing']
    if b['headline']:
        lines.append('**%s**' % _plain(b['headline']))
    if w['summary']:
        lines.append(_plain(w['summary']))
    rows = [] if b['developments'] else ['**%s:** %s' % (label, _short(w[key], 400)) for key, label in minimal.OBSERVATIONS if w[key]]
    if rows:
        lines += ['**Observations**'] + rows
    if len(lines) == 1:
        lines.append('No observation summary available.')
    if b['unconfirmed']:
        lines.append('**Unconfirmed:** ' + ' · '.join(_short(x, 160) for x in b['unconfirmed'][:3]))
    if b['number_flags']:
        lines.append('**Unverified figures:** %d, listed on the website' % len(b['number_flags']))
    return '\n'.join(lines)


def _development_section(b):
    out = []
    for n, d in enumerate(b['developments'][:MAX_DEVELOPMENTS], 1):
        tags = [minimal.human(d['status'])] if d['status'] else []
        tags.append(minimal.EVIDENCE.get(d['evidence'], 'Evidence not stated'))
        lines = ['**%d. %s** (%s)' % (n, _short(d['title'], 120), ', '.join(tags).lower())]
        lines += [prefix + _short(d[key], size) for prefix, key, size in (
            ('', 'what_happened', 200), ('*Why it matters:* ', 'why_it_matters', 240), ('*Uncertain:* ', 'uncertain', 160)) if d[key]]
        out.append('\n'.join(lines))
    return '## Major developments\n' + '\n\n'.join(out) if out else ''


def _interpretation_section(b):
    driver = ' · '.join(x for x in (_plain(b['dominant_driver']), _short(b['driver_reason'], 280)) if x)
    rows = [('Dominant driver', driver), ('Markets', _short(b['cross_asset'], 260))]
    rows = ['**%s:** %s' % row for row in rows if row[1]]
    return '## Interpretation\n' + '\n'.join(rows) if rows else ''


def _ahead_section(b):
    lines = ['• ' + ' · '.join(x for x in (_short(ev.get('when_vienna'), 40), _short(ev.get('event'), 120)) if x)
             for ev in b['scheduled_events'][:MAX_EVENTS]]
    if b['watch_list']:
        lines.append('**Watch:** ' + ' · '.join(_short(x, 120) for x in b['watch_list'][:MAX_WATCH]))
    made = minimal.local_time(b.get('made_utc'))
    zone = made.tzname() if made else 'CET/CEST'
    return '## Ahead (%s)\n' % zone + '\n'.join(lines) if lines else ''


def _nasdaq_section(b):
    out = []
    for x in minimal.impacts(b)[:MAX_IMPACTS]:
        label, ids = minimal.citation(x)
        source = '%s (%s)' % (_short('; '.join(x['evidence'][:3]), 220), ids) if x['evidence'] else '%s: %s' % (label, ids)
        out.append('**%s**\n%s · %s significance · %s · %s confidence\n%s\n-# %s' % (
            _short(x['development'], 200), *(_short(minimal.human(x[k]), 80) for k in ('direction', 'significance', 'horizon', 'confidence')),
            _short(x['mechanism'], 280), source))
    if not out:
        out.append('No separate impact assessment available.')
    leader = ' · '.join(x for x in (_plain(b['leader']), _short(b['leader_reason'], 200)) if x)
    if leader:
        out.append('**Market leadership:** ' + leader)
    return '## Nasdaq Intelligence\n' + '\n\n'.join(out)


def _outlook_section(b):
    """The graded legacy forecasts, one line per horizon. Conditions and historical odds are on the website."""
    lines = []
    for h, label in H_LABEL.items():
        o = _dict(b['outlook'].get(h))
        p = _probabilities(o)
        if p:
            odds = {k: '%g%%' % round(float(v), 1) for k, v in p.items()}
            lines.append('**%s:** bear %s (below %+.2f%%) · base %s · bull %s (above %+.2f%%)' % (
                label, odds['bear'], o['lower_pct'], odds['base'], odds['bull'], o['upper_pct']))
    note = _legacy_note(dict(b, fan_reason=_short(b['fan_reason'], 240)), lines)
    if not note and not lines:
        return ''
    return '## %s\n%s' % (minimal.LEGACY_OUTLOOK, '\n'.join(x for x in [note] + lines if x))


def text_sections(brief, sources_ok=None, sources_total=None):
    """The digest in reading order: the world first, the Nasdaq-100 after it, the legacy forecasts last."""
    b = minimal.brief_view(brief)
    day = _cut(_plain(minimal.day_label(b)), 180)
    sections = ['# Catonis' + (' · ' + day if day else ''), _briefing_section(b), _development_section(b), _interpretation_section(b),
                _ahead_section(b), _nasdaq_section(b), _outlook_section(b)]
    url, foot = _link(), []
    if url:
        foot.append('Full briefing: <%s>' % url)
    if type(sources_ok) is int and type(sources_total) is int and 0 <= sources_ok <= sources_total and sources_total:
        foot.append('-# %d of %d sources worked. Not investment advice.' % (sources_ok, sources_total))
    return [s for s in sections + ['\n'.join(foot)] if s]


def _chunks(text):
    """Bound UTF-16 length even for a single long sentence or unbroken token."""
    if _size(text) <= LIMIT:
        return [text]
    head, sep, body = text.partition('\n')
    if not sep or _size(head) > LIMIT - 32:
        head, body = '', text
    out, pos = [], 0
    while pos < len(body):
        heading = head + (' (continued)' if out and head else '')
        prefix = heading + '\n' if heading else ''
        room = LIMIT - _size(prefix)
        piece = _prefix(body[pos:pos + room], room)
        if not piece:
            pos += 1
            continue
        if pos + len(piece) < len(body):
            cut = piece.rfind('\n')
            if cut <= 0:
                cut = piece.rfind('. ') + 1
            if cut <= 0:
                cut = piece.rfind(' ')
            if cut > 0:
                piece = piece[:cut]
        out.append(prefix + piece)
        pos += len(piece)
        while pos < len(body) and body[pos] in ' \n':
            pos += 1
    return out or [_cut(head, LIMIT)]


def messages(brief, sources_ok=None, sources_total=None):
    """Keep complete sections together when they fit in a Discord message."""
    msgs, cur = [], ''
    for sec in text_sections(brief, sources_ok, sources_total):
        for piece in _chunks(sec):
            if cur and _size(cur) + 2 + _size(piece) > LIMIT:
                msgs.append(cur)
                cur = ''
            cur = cur + '\n\n' + piece if cur else piece
    if cur and msgs and cur.startswith(('Full briefing: ', '-# ')):
        # Only the link and the source count are left over. They go to the last message with room, not into one of their own.
        n = next((n for n in range(len(msgs) - 1, -1, -1) if _size(msgs[n]) + 2 + _size(cur) <= LIMIT), None)
        if n is not None:
            msgs[n] += '\n\n' + cur
            cur = ''
    if cur:
        msgs.append(cur)
    return msgs


TRIES, MAX_WAIT, RESUME_HOURS = 4, 30, 18


class Unconfirmed(RuntimeError):
    """The message was sent, but Discord's answer never came. It may have arrived."""


def _send(hook, content, scrub):
    """Post one message. Retry explicit rate limits, unavailable service and failures to connect."""
    payload = {"username": "Catonis", "content": content, "allowed_mentions": {"parse": []}, "flags": 4}  # 4 = no link previews
    body = scrub(json.dumps(payload)).encode()
    for attempt in range(TRIES):
        wait = 2 ** (attempt + 1)
        req = urllib.request.Request(hook + ("&" if "?" in hook else "?") + "wait=true", data=body, method="POST", headers={
            "Content-Type": "application/json", "User-Agent": "DiscordBot (context-engine, 1.0)"})
        try:
            with urllib.request.urlopen(req, timeout=30):
                return
        except urllib.error.HTTPError as e:
            if e.code == 429:
                try:
                    wait = max(1.0, float(e.headers.get("Retry-After")))
                except (AttributeError, TypeError, ValueError):
                    pass
            if e.code >= 500 and e.code != 503:
                # A gateway timeout or an internal error may follow a successful write.
                raise Unconfirmed("ambiguous response from Discord (HTTP %s)" % e.code) from None
            if e.code not in (429, 503) or attempt == TRIES - 1 or not wait <= MAX_WAIT:
                raise RuntimeError("Discord answered HTTP %s" % e.code) from None
        except (OSError, http.client.HTTPException) as e:  # includes incomplete HTTP answers
            reason = getattr(e, "reason", e)
            if not isinstance(reason, (ConnectionRefusedError, socket.gaierror)):
                raise Unconfirmed("no answer from Discord (%s)" % type(reason).__name__) from None
            if attempt == TRIES - 1:
                raise RuntimeError("Discord could not be reached") from None
        time.sleep(wait)


UNREADABLE = "delivery record unreadable or without its brief, check for existing messages before retrying"


def _age(state):
    """Time since the record was started, or None if it does not say."""
    try:
        return datetime.now(timezone.utc) - datetime.fromisoformat(state["created_utc"])
    except (KeyError, TypeError, ValueError):
        return None


def _load(path):
    """The delivery record, or None if there is none or it cannot be trusted to say what was sent."""
    try:
        state = json.loads(Path(path).read_text(encoding="utf-8")) if path else None
    except (OSError, ValueError, RecursionError):
        return None
    if not isinstance(state, dict) or state.get("state") not in ("waiting", "sending", "done"):
        return None
    if not _text(state.get("brief")) or _age(state) is None:  # without them nobody can tell which post this was
        return None
    parts, n, missing = state.get("parts"), state.get("next"), state.get("unconfirmed")
    if not (isinstance(parts, list) and parts and type(n) is int and 0 <= n <= len(parts)
            and all(isinstance(p, str) and p.strip() and _size(p) <= 2000 for p in parts)
            and isinstance(missing, list) and all(type(i) is int and 1 <= i <= n for i in missing)
            and missing == sorted(set(missing))):
        return None
    if state["state"] == "done" and n != len(parts) or state["state"] == "sending" and n == len(parts):
        return None
    return state


def _wrong_day(state):
    """A dated id cannot vouch for a digest headed with another date."""
    match = re.fullmatch(r"(\d{4}-\d\d-\d\d)-(?:daily|manual)(?:-\d+)?", state["brief"])
    if not match:
        return False
    try:
        day = datetime.fromisoformat(match[1]).strftime("%A %d %B %Y")
    except ValueError:
        return True
    return state["parts"][0].partition("\n")[0] != "# Catonis · " + day


def _preserve(record, raw):
    atomic_write(Path(record).with_name("discord-damaged-%s.json" % hashlib.sha256(raw).hexdigest()[:12]), raw)


def daily_receipt(record, previous):
    """Reconcile a wrong id only when the earlier status, saved brief and heading agree.
    Keep all progress, including unconfirmed parts, across a failed build of the new day."""
    state = _load(record)
    if not state:
        return None
    if _wrong_day(state):
        made = minimal.local_time(previous.get("made_utc")) if previous else None
        if not made or made.date().isoformat() != previous["id"][:10]:
            return None
        state["brief"] = previous["id"]
        if _wrong_day(state):
            return None
        _preserve(record, Path(record).read_bytes())
        atomic_write(record, json.dumps(state, indent=1))
    return state["brief"]


def unreadable(path):
    """Whether there is a delivery record that does not say what was sent."""
    if not path or not Path(path).exists():
        return False
    state = _load(path)
    return state is None or _wrong_day(state)


def _deliver(state, path, hook, scrub):
    """Send the parts that are left. The record is saved before and after every message."""
    def save(**changes):
        state.update(changes)
        if path:
            Path(path).parent.mkdir(parents=True, exist_ok=True)
            atomic_write(path, json.dumps(state, indent=1))

    total = len(state["parts"])
    if state["state"] == "sending" and state["next"] < total:  # the process ended between sending and recording
        save(state="waiting", next=state["next"] + 1, unconfirmed=state["unconfirmed"] + [state["next"] + 1])
    unclear = 0
    while state["next"] < total:
        n = state["next"]
        save(state="sending")
        try:
            _send(hook, state["parts"][n], scrub)
            unclear = 0
        except Unconfirmed as e:
            # This part may have arrived, so it is never sent again. The parts after it are still owed to the reader.
            unclear += 1
            save(state="waiting", next=n + 1, unconfirmed=state["unconfirmed"] + [n + 1])
            if unclear > 1 and n + 1 < total:  # Discord is not answering: keep the rest for a later start
                raise RuntimeError("message %d of %d: %s; %d unconfirmed, the rest waits" % (n + 1, total, e, len(state["unconfirmed"]))) from None
            if n + 1 < total:
                time.sleep(1)
            continue
        except Exception as e:
            save(state="waiting")
            raise RuntimeError("message %d of %d not sent: %s" % (n + 1, total, e)) from None
        save(state="waiting", next=n + 1)
        if n + 1 < total:
            time.sleep(1)
    save(state="done")
    text = "posted %d message%s" % (total - len(state["unconfirmed"]), "" if total - len(state["unconfirmed"]) == 1 else "s")
    return text + (", %d unconfirmed" % len(state["unconfirmed"]) if state["unconfirmed"] else "")


def recorded(record, bid):
    """Whether a durable delivery record can take over from the publication marker."""
    state = _load(record)
    return bool(state and bid and state.get("brief") == bid and not _wrong_day(state))


def post(brief, sources_ok=None, sources_total=None, scrub=lambda s: s, record=None, resume_saved=False):
    """Post a brief, resuming the exact saved parts on a restart of the same publication.
    A deliberate new post with a reused id still compares the text, including its footer."""
    hook = os.environ.get("DISCORD_WEBHOOK_URL", "").strip()
    if not hook:
        return "not set up (no DISCORD_WEBHOOK_URL secret)"
    try:  # keys must go before the text is escaped and split, or they would no longer be recognized
        brief = json.loads(scrub(json.dumps(brief, default=str)))
    except ValueError:
        pass
    parts = [piece for msg in messages(brief, sources_ok, sources_total) for piece in _chunks(scrub(msg))]
    name = _text(_dict(brief).get("id"))
    state = _load(record)
    if unreadable(record):
        if resume_saved:
            if state:
                raise RuntimeError("delivery record names another brief for this heading, check for existing messages before retrying")
            raise RuntimeError(UNREADABLE)
        # A newly generated digest may still repeat the day of a damaged record.
        # Neither an incomplete journal nor a regenerated footer disproves delivery.
        raw = Path(record).read_bytes()
        try:
            old = _dict(json.loads(raw))
        except (ValueError, RecursionError):
            old = {}
        saved = old.get("parts")
        same_heading = (isinstance(saved, list) and saved and isinstance(saved[0], str) and parts
                        and saved[0].partition("\n")[0] == parts[0].partition("\n")[0])
        if _dict(brief).get("slot") == "daily" and (same_heading or (name and old.get("brief") == name)):
            raise RuntimeError(UNREADABLE)
        _preserve(record, raw)
        state = None
    if resume_saved and state and state["brief"] != name and state["parts"][0] == parts[0]:
        raise RuntimeError("delivery record names another brief for the same text, check for existing messages before retrying")
    if not (state and name and state.get("brief") == name and (resume_saved or state["parts"] == parts)):
        state = {"brief": name, "created_utc": datetime.now(timezone.utc).isoformat(), "state": "waiting", "next": 0, "unconfirmed": [], "parts": parts}
    elif state.get("state") == "done":
        return "already posted" + (", %d unconfirmed" % len(state["unconfirmed"]) if state["unconfirmed"] else "")
    return _deliver(state, record, hook, scrub)


def resume(record, scrub=lambda s: s):
    """Finish an interrupted post of the last hours. Returns what happened, or None if nothing is waiting."""
    hook = os.environ.get("DISCORD_WEBHOOK_URL", "").strip()
    state = _load(record)
    if not hook or not state or _wrong_day(state) or state["state"] == "done" or not timedelta(0) <= _age(state) <= timedelta(hours=RESUME_HOURS):
        return None
    return "resumed: " + _deliver(state, record, hook, scrub)
