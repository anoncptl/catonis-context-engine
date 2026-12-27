"""Offline stand-in for the whole outside world: every data source, the Claude API and Discord.

Nothing here is real data. The values are synthetic and only plausible enough to exercise the complete pipeline.
Used by test_r05_pipeline.py and make_preview.py. The engine, sources, site and Discord code run unpatched above
the network: only urlopen, sleep, the clock and the data directory are replaced.
"""
import io
import json
import math
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from contextlib import ExitStack
from datetime import date, datetime, timedelta, timezone
from email.utils import format_datetime
from pathlib import Path
from unittest.mock import patch

import context_engine as engine
import scoring
import sources

NOW = datetime(2026, 1, 12, 14, tzinfo=timezone.utc)  # Monday, 09:00 in New York
HOOK = 'https://discord.invalid/hook'
# Synthetic levels: series id -> (level, size of the wave around it)
LEVELS = {'NASDAQ100': (25700, .02), 'SP500': (6950, .012), 'VIXCLS': (15.4, .06), 'VXNCLS': (19.9, .05), 'DGS10': (4.18, .01), 'DGS2': (3.52, .01),
          'T10Y2Y': (.66, 0), 'DFII10': (1.92, .01), 'T10YIE': (2.26, .008), 'BAMLH0A0HYM2': (2.81, .02), 'DCOILWTICO': (58.9, .02),
          'DCOILBRENTEU': (62.7, .02), 'DTWEXBGS': (120.4, .004), 'DEXUSEU': (1.166, .004), 'DEXJPUS': (157.1, .004), 'DEXCHUS': (6.98, .001),
          'DEXUSUK': (1.343, .004), 'DFEDTARU': (3.75, 0), 'DFEDTARL': (3.5, 0), 'ECBDFR': (2.0, 0), 'SOFR': (3.64, .003), 'IRLTLT01DEM156N': (2.84, .01),
          'IRLTLT01GBM156N': (4.47, .01), 'IRLTLT01JPM156N': (2.07, .02), 'NIKKEI225': (51900, .01), 'BAMLC0A0CM': (.79, .01), 'DHHNGSP': (3.4, .04),
          'PCOPPUSDM': (11800, .02), 'NFCI': (-.55, .02), 'WALCL': (6573000, .001), 'RRPONTSYD': (4.1, .3), 'ICSA': (208000, .03), 'RSAFS': (735900, .004),
          'INDPRO': (101.8, .003), 'A191RL1Q225SBEA': (4.3, .2), 'GFDEGDQ188S': (120.9, .01), 'GDPNOW': (2.7, .2), 'PCEPI': (128.0, 0), 'PCEPILFE': (127.0, 0)}
YIELDS = {'3 Mo': 3.58, '2 Yr': 3.52, '5 Yr': 3.74, '10 Yr': 4.18, '30 Yr': 4.84}
BLS_LEVELS = {'CUSR0000SA0': (325.0, .0022), 'CUSR0000SA0L1E': (331.0, .0021), 'WPSFD4': (153.0, .0023), 'WPSFD49116': (138.0, .0026),
              'LNS14000000': (4.4, 0), 'CES0000000001': (159500, .0003)}


def sessions_until(day, count):
    out, d = [], day
    while len(out) < count:
        if scoring.is_session(d):
            out.append(d)
        d -= timedelta(days=1)
    return out[::-1]


def months_until(day, count, step=1):
    n = day.year * 12 + day.month - 1
    return [date(k // 12, k % 12 + 1, 1) for k in range(n - step * (count - 1), n + 1, step)]


class FakeWeb:
    """Answers urlopen. down holds hosts that fail, answers holds the bodies that Claude returns (default: a full brief)."""

    def __init__(self, now=NOW):
        self.now, self.down, self.replace, self.answers = now, {}, {}, []
        self.requests, self.posted, self.prompts, self.discord_errors = [], [], [], []

    @property
    def last_session(self):
        return date.fromisoformat(scoring.last_completed_session(self.now.astimezone(engine.NEW_YORK)))

    def __call__(self, request, timeout=None):
        url = request if isinstance(request, str) else request.full_url
        host = urllib.parse.urlsplit(url).netloc
        self.requests.append(url)
        for name, error in self.down.items():
            if name in url:
                if isinstance(error, int):
                    raise urllib.error.HTTPError(url, error, 'synthetic failure', {}, io.BytesIO(b'{}'))
                raise error
        for name, body in self.replace.items():
            if name in url:
                return io.BytesIO(body.encode())
        if host == 'discord.invalid':
            return self.discord(request)
        if host == 'api.anthropic.com':
            return self.claude(request)
        body = self.page(url, host, getattr(request, 'data', None))
        return io.BytesIO((body if isinstance(body, str) else json.dumps(body)).encode())

    # ---------- services with state ----------
    def discord(self, request):
        if self.discord_errors:
            error = self.discord_errors.pop(0)
            if isinstance(error, int):
                raise urllib.error.HTTPError(request.full_url, error, 'synthetic failure', {'Retry-After': '1'}, io.BytesIO(b'{}'))
            if error:
                raise error
        self.posted.append(json.loads(request.data)['content'])
        return io.BytesIO(b'{"id": "1"}')

    def claude(self, request):
        prompt = json.loads(request.data)['messages'][0]['content']
        self.prompts.append(prompt)
        answer = self.answers.pop(0) if self.answers else sample_answer(prompt)
        text = answer if isinstance(answer, str) else json.dumps(answer)
        return io.BytesIO(json.dumps({'content': [{'type': 'text', 'text': text}], 'stop_reason': 'end_turn',
                                      'usage': {'input_tokens': 1000, 'output_tokens': 500}}).encode())

    # ---------- data sources ----------
    def rows(self, sid, start):
        level, wave = LEVELS[sid]
        every = sources.WORLD_SERIES[sid][4] if sid in sources.WORLD_SERIES else 'monthly' if sid.startswith('PCE') else 'quarterly' if sid == 'GDPNOW' else 'daily'
        last = self.last_session
        if every == 'weekly':
            days = [last - timedelta(days=(last.weekday() - 2) % 7 + 7 * n) for n in range(12)][::-1]
        elif every == 'monthly':
            days = months_until(last.replace(day=1) - timedelta(days=32), 24)
        elif every == 'quarterly':
            days = months_until(date(last.year - 1, 7, 1), 8, 3)
        else:
            days = sessions_until(last - timedelta(days=4 if every == 'daily-late' else 0), 420)
        out = []
        for n, d in enumerate(days):
            growth = 1.0023 ** n if sid.startswith('PCE') else 1 + wave * math.sin((n - len(days)) * .7 + 2)
            out.append((d.isoformat(), round(level * growth, 2 if level > 10 and not sid.startswith('PCE') else 4)))
        return [r for r in out if r[0] >= start]

    def page(self, url, host, data):
        query = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
        days = sessions_until(self.last_session, 8)
        if host == 'fred.stlouisfed.org':
            return 'observation_date,VALUE\n' + '\n'.join('%s,%s' % r for r in self.rows(query['id'], query['cosd']))
        if host == 'home.treasury.gov':
            year = int(re.search(r'csv/(\d{4})/', url).group(1))
            shift = {d: v - LEVELS['DGS10'][0] for d, v in self.rows('DGS10', '')}
            return 'Date,%s\n' % ','.join(YIELDS) + '\n'.join('%s,%s' % (d.strftime('%m/%d/%Y'), ','.join('%.2f' % (v + shift[d.isoformat()]) for v in YIELDS.values()))
                                                              for d in days if d.year == year)
        if host == 'data-api.ecb.europa.eu':
            series = (('EXR.D.%s.EUR.SP00.A', {'USD': 1.1665, 'JPY': 183.4, 'GBP': .868, 'CNY': 8.142}) if '/EXR/' in url else
                      ('YC.B.U2.EUR.4F.G_N_A.SV_C_YM.%s', {'SR_2Y': 2.11, 'SR_10Y': 2.87}))
            return 'KEY,TIME_PERIOD,OBS_VALUE\n' + '\n'.join('%s,%s,%.4f' % (series[0] % k, d, v * (1 + .002 * math.sin(n))) for k, v in series[1].items() for n, d in enumerate(days[-6:]))
        if host == 'api.fiscaldata.treasury.gov':
            return {'data': [{'record_date': d.isoformat(), 'tot_pub_debt_out_amt': str(38.40e12 + n * 9e9)} for n, d in enumerate(days)]}
        if host == 'api.bls.gov':
            months = months_until(self.now.date().replace(day=1) - timedelta(days=32), 26)
            return {'status': 'REQUEST_SUCCEEDED', 'Results': {'series': [
                {'seriesID': sid, 'data': [{'year': str(m.year), 'period': 'M%02d' % m.month, 'value': '%.3f' % (level * (1 + step) ** n)} for n, m in enumerate(months)]}
                for sid, (level, step) in BLS_LEVELS.items()]}}
        if url.endswith('bls.ics'):
            return ''.join('BEGIN:VEVENT\nDTSTART;TZID=US-Eastern:%sT083000\nSUMMARY:%s\nEND:VEVENT\n' % (d.strftime('%Y%m%d'), name) for d, name in (
                (date(2026, 1, 13), 'Consumer Price Index'), (date(2026, 1, 14), 'Producer Price Index')))
        if url.endswith('fomccalendars.htm'):
            return '<h4>2026 FOMC Meetings</h4><div>January</div><div>21-22</div>'
        if host == 'nfs.faireconomy.media':
            return [] if 'nextweek' in url else [
                {'title': name, 'country': cur, 'date': NOW.replace(day=12 + n, hour=13 if cur == 'USD' else 7, minute=30 if cur == 'USD' else 0).isoformat(), 'impact': impact, 'forecast': forecast, 'previous': previous}
                for n, (name, cur, impact, forecast, previous) in enumerate((('CPI m/m', 'USD', 'High', '0.3%', '0.2%'), ('GDP m/m', 'GBP', 'High', '0.1%', '-0.1%'),
                                                                             ('Trade balance', 'CHF', 'Low', '', '')), 1)]
        if host == 'data.sec.gov':
            nvidia = 'CIK0001045810' in url
            return {'filings': {'recent': {'form': ['8-K'], 'filingDate': [self.last_session.isoformat()], 'accessionNumber': ['0001-26-1'], 'items': ['8.01'],
                                           'primaryDocument': ['x.htm'], 'acceptanceDateTime': ['']} if nvidia else {}}}
        if host == 'www.sec.gov':
            return '<p>Item 8.01 Other Events. Synthetic supply agreement for data center equipment.</p>'
        if host == 'api.elections.kalshi.com':
            if '/events' in url:
                return {'events': [{'title': 'Fed decision in January', 'strike_date': '2026-01-28', 'markets': [
                    {'yes_sub_title': 'Rates unchanged', 'yes_bid': 88, 'yes_ask': 90}, {'yes_sub_title': 'Cut 25 bp', 'yes_bid': 9, 'yes_ask': 11}]}]}
            return {'markets': [{'close_time': '2026-01-13T13:25:00Z', 'event_ticker': 'SYN', 'yes_sub_title': 'Above 0.2%', 'last_price': 61}]}
        if host == 'gamma-api.polymarket.com':
            return []
        if host == 'publicreporting.cftc.gov':
            return [{'market_and_exchange_names': 'NASDAQ-100 Consolidated', 'report_date_as_yyyy_mm_dd': '2026-01-06', 'open_interest_all': '270000',
                     'lev_money_positions_long': '61000', 'lev_money_positions_short': '88000'}]
        if host == 'www.treasurydirect.gov':
            if 'upcoming' in url:
                return [{'type': 'Bond', 'securityTerm': '30-Year', 'auctionDate': '2026-01-13T00:00:00', 'offeringAmount': '22000000000'}]
            return [] if 'type=Bond' in url else [
                {'securityTerm': '10-Year', 'auctionDate': day + 'T00:00:00', 'highYield': y, 'bidToCoverRatio': ratio, 'totalAccepted': '39000000000', 'indirectBidderAccepted': bids}
                for day, y, ratio, bids in (('2026-01-08', '4.171', '2.51', '27300000000'), ('2025-12-10', '4.148', '2.47', '26400000000'))]
        if host == 'api.eia.gov':  # only asked with a key, as is the next one
            level = 91.2 if 'WPULEUS3' in url else 3380 if 'NG.' in url else 419000
            return {'response': {'data': [{'period': d, 'value': str(round(level * f, 1))} for d, f in (('2026-01-02', 1), ('2025-12-26', 1.004))]}}
        if host == 'www.alphavantage.co':
            return 'symbol,name,reportDate,fiscalDateEnding,estimate,currency,timeOfTheDay\n' + ''.join('%s,Synthetic %s,%s,2025-12-31,%s,USD,post-market\n' % row for row in (
                ('MSFT', 'MSFT', '2026-01-28', '3.9'), ('NVDA', 'NVDA', '2026-02-25', '1.5'), ('AAPL', 'AAPL', '2026-01-29', '2.6')))
        if host == 'api.gdeltproject.org':
            return {'articles': [{'title': t, 'seendate': (self.now - timedelta(hours=5)).strftime('%Y%m%dT%H%M%SZ'), 'domain': 'example.invalid', 'url': 'https://example.invalid/g'}
                                 for t in ('Synthetic shipping talks resume in the Gulf', 'Oil producers discuss output plan')]}
        if host == 'news.google.com':
            return self.feed([('Oil producers discuss output plan - Synthetic Wire', ''), ('Bond investors await inflation figures - Synthetic Post', '')])
        if host == 'www.federalreserve.gov':
            return self.feed([('Synthetic speech on the economic outlook', 'Remarks on inflation and employment.')])
        if host == 'www.ecb.europa.eu':
            return self.feed([('Synthetic monetary policy account', 'Members judged the current rate level as appropriate.')])
        if host == 'www.bankofengland.co.uk':
            return self.feed([('Synthetic bank rate statement', '')])
        if host == 'www.boj.or.jp':
            return ('<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#" xmlns="http://purl.org/rss/1.0/" xmlns:dc="http://purl.org/dc/elements/1.1/"><item>'
                    '<title>Synthetic outlook report</title><link>https://example.invalid/boj</link><dc:date>%s</dc:date></item></rdf:RDF>') % (self.now - timedelta(days=1)).isoformat()
        if host == 'cdn.cboe.com':
            same = {'VIX': 'VIXCLS', 'VXN': 'VXNCLS'}.get(re.search(r'/(\w+)_History', url).group(1))
            if same:
                return 'DATE,OPEN,HIGH,LOW,CLOSE\n' + '\n'.join('%s,1,1,1,%s' % (date.fromisoformat(d).strftime('%m/%d/%Y'), v) for d, v in self.rows(same, '')[-8:])
            level = {'VVIX': 88, 'SKEW': 146, 'VIX9D': 13.1, 'COR1M': 9.6}[re.search(r'/(\w+)_History', url).group(1)]
            return 'DATE,OPEN,HIGH,LOW,CLOSE\n' + '\n'.join('%s,1,1,1,%.2f' % (d.strftime('%m/%d/%Y'), level * (1 + .03 * math.sin(n))) for n, d in enumerate(days))
        if host == 'www.cboe.com':
            if url.endswith('/rss/'):
                return '<rss></rss>'
            if '/posts/' in url:
                return ('<title>Synthetic market take</title><meta property="article:published_time" content="%sT21:00:00+00:00"><article><p>%s</p></article>'
                        % (self.last_session, 'Synthetic commentary about a calm session with narrow ranges. ' * 20))
            return '<a href="/insights/posts/%s">' % ('synthetic-digest' if 'digest' in url else 'synthetic-take-%s' % self.last_session)
        raise AssertionError('Unexpected request to %s' % host)

    def feed(self, items):
        stamp = format_datetime(self.now - timedelta(hours=6))
        return '<rss><channel>%s</channel></rss>' % ''.join(
            '<item><title>%s</title><link>https://example.invalid/%d</link><pubDate>%s</pubDate><description>%s</description></item>' % (t, n, stamp, d)
            for n, (t, d) in enumerate(items))


def fact_lines(prompt):
    """{label: (id, value as printed)} from the FACTS block of a prompt."""
    block = prompt.split('## FACTS', 1)[1].split('\n\n## ', 1)[0]
    rows = [line.split(' | ') for line in block.splitlines()[1:] if line.startswith('F')]
    return {r[1]: (r[0], r[2].split(' ')[0]) for r in rows if len(r) >= 5}


def sample_answer(prompt):
    """A brief in the shape Claude is asked for. It cites fact ids and figures from this very prompt."""
    known = fact_lines(prompt)

    def fid(*starts):
        return [known[k][0] for s in starts for k in known if k.startswith(s)][:4]

    def val(start):
        return next((v for k, (_, v) in known.items() if k.startswith(start)), 'an unknown level')

    def odds(lower, upper, probs, confidence):
        texts = ('A hot inflation print lifts yields and weighs on long-duration shares.', 'Inflation lands close to expectations and ranges stay narrow.',
                 'A soft inflation print pulls yields down and supports valuations.')
        off = ('If yields fall after the release.', 'If the release surprises by a wide margin.', 'If yields rise after the release.')
        return {'lower_pct': lower, 'upper_pct': upper, 'confidence': confidence, 'confidence_reason': 'One release dominates the horizon.',
                'scenarios': [{'name': n, 'prob': p, 'text': t, 'invalidation': o} for n, p, t, o in zip(('bear', 'base', 'bull'), probs, texts, off)]}
    return {
        'headline': 'US and euro area rates remain far apart ahead of US inflation data',
        'what_happened': {
            'summary': 'Tuesday’s inflation report could change expectations for US rate cuts. Oil prices remain low, and producers have yet to confirm any supply changes.',
            'macro': 'US payrolls grew in the latest available month.',
            'geopolitics': '',
            'market_action': 'Government bond yields and equity indices moved little in the last session.',
            'company_news': 'NVIDIA filed an 8-K on a supply agreement for data center equipment.'},
        'developments': [
            {'title': 'Policy rates in the US and the euro area stay far apart', 'topic': 'monetary policy', 'region': 'US and euro area',
             'what_happened': 'The upper limit of the federal funds range is %s%%. The ECB deposit rate is %s%%.' % (val('Federal funds target range, upper'), val('ECB deposit')),
             'why_it_matters': 'A wide gap may support the dollar and keep global funding costs tied to US policy.', 'what_changed': 'Both rates held steady in the latest observations.',
             'uncertain': 'How far the Federal Reserve will cut this year.', 'status': 'new', 'evidence': 'verified',
             'supporting_fact_ids': fid('Federal funds target range, upper', 'ECB deposit')},
            {'title': 'US consumer prices are the next test for bond markets', 'topic': 'inflation', 'region': 'US',
             'what_happened': 'The consumer price report is due on Tuesday. Core inflation last stood at %s%%.' % val('Core CPI, ex food and energy (SA), y/y'),
             'why_it_matters': 'A higher reading may delay rate cuts and lift yields well beyond the US.', 'what_changed': 'First mention.',
             'uncertain': 'Whether goods prices keep rising.', 'status': 'new', 'evidence': 'verified', 'supporting_fact_ids': fid('Core CPI, ex food and energy (SA), y/y', 'Scheduled Consumer Price Index')},
            {'title': 'Crude oil stays cheap while producers discuss output', 'topic': 'commodities and energy', 'region': 'Global',
             'what_happened': 'Brent last closed at %s dollars a barrel. News titles report talks on output.' % val('Brent'),
             'why_it_matters': 'Low energy costs may slow inflation in importing economies and strain producers.', 'what_changed': 'First mention.',
             'uncertain': 'No official statement on output is in the inputs.', 'status': 'continuing', 'evidence': 'reported', 'supporting_fact_ids': fid('Brent')},
            {'title': 'US public debt keeps rising', 'topic': 'fiscal and debt', 'region': 'US', 'what_happened': 'Total public debt stands at %s trillion dollars.' % val('US total public debt'),
             'why_it_matters': 'Heavy issuance may keep long-term yields high even if policy rates fall.', 'uncertain': 'How buyers will receive the next auctions.',
             'status': 'continuing', 'evidence': 'verified', 'supporting_fact_ids': fid('US total public debt')}],
        'monetary_policy': {'summary': 'Federal Reserve officials discussed employment and inflation. The policy range is unchanged.', 'divergence': 'The ECB deposit rate is far below US policy rates.',
                            'financial_conditions': 'The Chicago Fed index shows looser conditions than average. Credit spreads are narrow.'},
        'cross_asset': 'Small moves in yields and exchange rates suggest limited repricing ahead of the inflation report.',
        'expectations': ['Prediction markets see an unchanged Fed rate in January as the most likely outcome.'],
        'uncertainties': ['A surprise in US consumer prices.', 'An official decision on oil output.'],
        'unconfirmed': ['Shipping talks in the Gulf are reported to have resumed.'],
        'dominant_driver': 'Fed and rates', 'driver_reason': 'Policy rates and the coming inflation report connect most of the developments above.',
        'leader': 'unclear', 'leader_reason': 'The Nasdaq-100 outpaced the S&P 500. VIX and VXN both rose, with higher implied volatility for technology shares.',
        'scheduled_events': [{'when_vienna': when, 'event': event, 'why_it_matters': why, 'source': 'BLS'} for when, event, why, row in (
            ('Tue 13 Jan 14:30', 'US consumer price index', 'It shapes the path of US policy rates.', 'Scheduled Consumer Price Index'),
            ('Wed 14 Jan 14:30', 'US producer price index', 'It feeds into the Fed inflation measure.', 'Scheduled Producer Price Index')) if row in known],
        'nasdaq_impact': [
            {'development': 'US consumer prices are due on Tuesday.', 'transmission_mechanism': 'A hot reading could lift real yields and weigh on NQ futures by reducing the present value of future earnings. A soft print could ease that pressure.',
             'significance': 'high', 'direction': 'mixed', 'horizon': 'next_day', 'confidence': 'medium', 'supporting_fact_ids': fid('Scheduled Consumer Price Index', '10-year real yield')},
            {'development': 'NVIDIA disclosed a supply agreement for data center equipment.', 'transmission_mechanism': 'New orders could support chip revenue, but the filing excerpt gives no contract value or margin details.',
             'significance': 'medium', 'direction': 'unclear', 'horizon': 'longer_term', 'confidence': 'low', 'supporting_fact_ids': fid('NVDA 8-K')}] + ([
            {'development': 'Microsoft, Apple and NVIDIA have upcoming earnings dates.', 'transmission_mechanism': 'Guidance on AI spending could move the largest index weights in either direction.',
             'significance': 'high', 'direction': 'unclear', 'horizon': 'next_month', 'confidence': 'low',
             'supporting_fact_ids': fid('MSFT earnings', 'AAPL earnings', 'NVDA earnings')}] if fid('MSFT earnings') else []),
        'outlook': {'next_day': odds(-.8, .8, (25, 50, 25), 'medium'), 'next_week': odds(-2, 2, (26, 46, 28), 'low'), 'next_month': odds(-4, 4, (27, 43, 30), 'low')},
        'fan_reason': 'VIX and VXN rose together. The inflation report could widen the range of outcomes in either direction.',
        'record_comment': 'The sample is too small to judge calibration.', 'watch_list': ['Core consumer prices', 'Real yields', 'Statements on oil output'],
        'memory_update': {'running_thesis': 'Policy divergence dominates.', 'open_questions': ['Will inflation ease?'], 'themes': {'policy divergence': 'continuing'}}}


class Pipeline:
    """The real engine in a temporary directory, connected to a FakeWeb."""

    def __init__(self, root, now=NOW, env=()):
        self.root, self.web, self.stack = Path(root), FakeWeb(now), ExitStack()
        data = self.root / 'data'
        data.mkdir(parents=True, exist_ok=True)
        enter = self.stack.enter_context
        enter(patch.dict(os.environ, {'ANTHROPIC_API_KEY': 'synthetic-key', 'DISCORD_WEBHOOK_URL': HOOK, **dict(env)}, clear=True))
        enter(patch.multiple(engine, ROOT=self.root, DATA=data, SITE_DIR=self.root / 'site', POSTS_DIR=data / 'posts', BRIEFS_DIR=data / 'briefs',
                             SNAP_DIR=data / 'structured', MEMORY_FILE=data / 'memory.json', RUNS_FILE=data / 'runs.json', LEDGER_FILE=data / 'forecasts.json'))
        enter(patch('urllib.request.urlopen', self.web))
        enter(patch('time.sleep'))
        self.clock = enter(patch.object(engine, 'datetime', wraps=datetime))
        self.at(now)

    def at(self, now):
        self.web.now = self.clock.now.return_value = now
        return self

    def scheduled(self):
        """Exactly what the workflow starts."""
        with patch('sys.argv', ['context_engine.py', '--scheduled']):
            engine.main()

    def read(self, name):
        return json.loads((self.root / 'data' / name).read_text())

    def page(self, name='index.html'):
        return (self.root / 'site' / name).read_text()

    def close(self):
        self.stack.close()
