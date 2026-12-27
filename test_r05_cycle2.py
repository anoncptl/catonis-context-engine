"""Regressions for the findings of both cycle 1 reviews. Whole runs are used wherever a finding was about a run."""
import copy
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import av_probe
import context_engine as engine
import design
import discord
import facts
import minimal
import pipeline_case
import scoring
import sitegen
import sources
from pipeline_case import NOW, Pipeline
from test_r05_brief import development

INVENTED = '88.7654321'
sample_answer = pipeline_case.sample_answer


class RunCase(unittest.TestCase):
    """A real run over the synthetic outside world, quiet unless it fails."""

    def pipeline(self, **env):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        run = Pipeline(folder.name, env=env)
        self.addCleanup(run.close)
        self.output = run.root / 'github_output'
        os.environ['GITHUB_OUTPUT'] = str(self.output)  # Pipeline restores the environment
        return run

    def start(self, run, now=None):
        """One scheduled start. Returns the "ran" line that the workflow would read, and everything printed."""
        if now:
            run.at(now)
        self.output.write_text('')
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(out):
            run.scheduled()
        return self.output.read_text(), out.getvalue()


# ---------- stories ----------
class Stories(unittest.TestCase):
    DIFFERENT = (
        ('Bank of Japan holds its policy rate steady', 'Bank of England holds its policy rate steady'),
        ('Apple earnings beat analyst estimates', 'Microsoft earnings beat analyst estimates'),
        ('US 2-year Treasury yield rises', 'US 10-year Treasury yield rises'),
        ('Treasury sells 2-year notes at a high yield', 'Treasury sells 30-year bonds at a high yield'),
        ('Two-year Treasury auction draws strong demand', '30 Yr Treasury auction draws strong demand'),
        ('Germany industrial output falls', 'France industrial output falls'))
    SAME = (
        ('Oil producers discuss output plan', 'Oil producers discuss the output plan again'),
        ('Fed keeps rates unchanged', 'Fed held rates unchanged'),
        ('US core inflation rises to 3.1%', 'US core inflation rises to 3.2%'),
        ('Two-year Treasury auction draws strong demand', '2 Yr Treasury auctions draw strong demand'))

    def test_an_exchanged_name_or_maturity_makes_another_story(self):
        for a, b in self.DIFFERENT:
            with self.subTest(a=a, b=b):
                self.assertFalse(facts.similar(a, b))
                self.assertFalse(facts.same_story({'title': a}, {'title': b}))
                answer = {'developments': [development(title=t, region='US', topic='x') for t in (a, b)]}
                engine.clean_developments(answer, {'F1', 'F2'})
                self.assertEqual([d['title'] for d in answer['developments']], [a, b])
                merged = sources.merge_reports([{'headline': a, 'publisher': 'A'}, {'headline': b, 'publisher': 'B'}])
                self.assertEqual([x['reports'] for x in merged], [1, 1])

    def test_new_figures_inflections_and_small_additions_keep_the_story(self):
        for a, b in self.SAME:
            with self.subTest(a=a, b=b):
                self.assertTrue(facts.same_story({'title': a}, {'title': b}))

    def test_a_bond_auction_does_not_inherit_the_history_of_a_note_auction(self):
        a, b = self.DIFFERENT[3]
        old = {'id': 'x', 'made_utc': '2026-01-08T14:00:00+00:00', 'developments': [development(title=a, first_seen='2026-01-02')]}
        today = [development(title=b, status='new'), development(title=a, status='new')]
        engine.link_storylines(today, [old], 'y', '2026-01-12')
        self.assertEqual([(d['status'], d['first_seen']) for d in today], [('new', '2026-01-12'), ('continuing', '2026-01-02')])


# ---------- evidence ----------
class Evidence(RunCase):
    def table(self, **env):
        run = self.pipeline(**env)
        self.start(run)
        return run, run.read('latest_status.json')['facts']

    def test_every_loaded_input_has_a_citable_row_that_names_its_nature(self):
        run, rows = self.table(ALPHAVANTAGE_API_KEY='synthetic-av', EIA_API_KEY='synthetic-eia')
        kinds = {(f['source'], f.get('kind')) for f in rows}
        for wanted in (('TreasuryDirect', None), ('TreasuryDirect', 'scheduled'), ('Atlanta Fed GDPNow', 'estimate'), ('Kalshi', 'expectation'),
                       ('Unofficial consensus calendar', 'unofficial'), ('Alpha Vantage', 'unofficial'), ('EIA', None)):
            self.assertIn(wanted, kinds)
        by = {f['label']: f for f in rows}
        self.assertEqual(by['10-Year Treasury auction, high yield']['change'], 'prior 4.148')
        self.assertEqual(by['10-Year Treasury auction, bid-to-cover']['value'], 2.51)
        self.assertEqual(by['NVDA earnings date']['value'], 'Wed 25 Feb, after the close, EPS estimate 1.5')
        self.assertIn('[unofficial]', run.web.prompts[0])
        page = run.page('sources.html')
        for text in ('model estimate', 'market expectation', 'NVDA earnings date', '30-Year Treasury auction'):
            self.assertIn(text, page)

    def test_weekly_inventories_are_citable(self):
        s = {'generated_utc': NOW.isoformat(), 'eia': [{'series': 'Crude stocks ex SPR', 'week': '2026-01-02', 'value': 419056.0, 'unit': 'thousand barrels', 'change': -3831.0, 'compared_with': '2025-12-26'}]}
        row, = facts.build_facts(s)
        self.assertEqual((row['source'], row['value'], row['change'], row.get('kind'), row.get('stale')), ('EIA', 419056.0, '-3,831 on the week', None, None))

    def test_official_figures_support_both_labels_and_the_other_kinds_neither(self):
        rows = {'number': {'value': 4.17}, 'document': {'value': 'text', 'kind': 'official'}, 'date': {'value': 'text', 'kind': 'scheduled'},
                'odds': {'value': 61.0, 'kind': 'expectation'}, 'model': {'value': 2.7, 'kind': 'estimate'}, 'earnings': {'value': 'text', 'kind': 'unofficial'},
                'old': {'value': 4.1, 'stale': True}, 'saved': {'value': 4.1, 'saved_utc': '2026-01-09'}}
        for claimed, cited, expected in (
                ('official', ['number'], 'verified'), ('official', ['document', 'number'], 'official'), ('verified', ['document', 'number'], 'verified'),
                ('verified', ['date'], 'official'), ('verified', ['odds'], 'unconfirmed'), ('official', ['model'], 'unconfirmed'),
                ('official', ['earnings'], 'unconfirmed'), ('verified', ['old'], 'older'), ('official', ['saved', 'odds'], 'older'),
                ('verified', ['old', 'number'], 'verified'), ('reported', ['number'], 'reported'), ('unconfirmed', ['number'], 'unconfirmed')):
            with self.subTest(claimed=claimed, cited=cited):
                self.assertEqual(facts.evidence_level(claimed, [rows[c] for c in cited]), expected)

    def test_upcoming_earnings_stay_in_the_brief_without_a_direction(self):
        def answer(prompt):
            a, known = sample_answer(prompt), pipeline_case.fact_lines(prompt)
            a['nasdaq_impact'] = [{'development': 'NVIDIA reports results on 25 February.', 'transmission_mechanism': 'Guidance on data center demand could move chip shares.',
                                   'significance': 'high', 'direction': 'positive', 'horizon': 'longer_term', 'confidence': 'high',
                                   'supporting_fact_ids': [known['NVDA earnings date'][0]] + extra(known)}]
            return a
        for extra, expected in ((lambda known: [], ('unclear', 'low')), (lambda known: [known['VIX'][0]], ('mixed', 'medium'))):
            with self.subTest(expected=expected), patch.object(pipeline_case, 'sample_answer', answer):
                run = self.pipeline(ALPHAVANTAGE_API_KEY='synthetic-av')
                self.start(run)
                entry, = run.read('briefs/2026-01-12-daily.json')['nasdaq_impact']
                self.assertEqual((entry['direction'], entry['confidence']), expected)
                for text in (run.page(), run.page('b/2026-01-12-daily.html'), ' '.join(run.web.posted)):
                    self.assertIn('NVDA earnings date Wed 25 Feb, after the close, EPS estimate 1.5, 2026-02-25, Alpha Vantage, unofficial', text)

    def test_an_index_level_is_never_printed_as_a_percentage(self):
        s = {'generated_utc': NOW.isoformat(), 'bls': {'CUSR0000SA0': {'description': 'CPI, all items', 'month': '2025-12', 'value': 325.0},
                                                       'LNS14000000': {'description': 'Unemployment rate', 'month': '2025-12', 'value': 4.4, 'previous': 4.5}}}
        self.assertEqual([(f['label'], f['value'], f['unit']) for f in facts.build_facts(s)], [('Unemployment rate', 4.4, '%')])

    def test_old_official_figures_are_called_older_data(self):
        b = {'headline': 'x', 'snapshot': [{'id': 'F1', 'label': 'Real yield', 'value': 1.9, 'unit': '%', 'as_of': '2025-12-01', 'source': 'FRED DFII10', 'stale': True}],
             'developments': [development(evidence='verified', supporting_fact_ids=['F1'])]}
        self.assertIn('Older data', minimal.render(b))
        self.assertIn('older data', '\n'.join(discord.messages(b)))


# ---------- figures without a source ----------
class InventedFigures(RunCase):
    @staticmethod
    def invent(prompt):
        a = sample_answer(prompt)
        said = 'The upper limit of the federal funds range is %s%%.' % INVENTED
        a['what_happened']['summary'] = 'Oil prices remain low. ' + said
        a['developments'][0]['what_happened'] = said
        a['nasdaq_impact'] = [{'development': d, 'transmission_mechanism': 'Higher discount rates could weigh on valuations.', 'significance': 'high',
                               'direction': 'negative', 'horizon': 'next_day', 'confidence': 'high',
                               'supporting_fact_ids': a['developments'][0]['supporting_fact_ids']} for d in (said, a['developments'][0]['title'])]
        a['memory_update'] = {'running_thesis': 'Policy divergence dominates. ' + said, 'open_questions': ['Why is the rate %s%%?' % INVENTED, 'Will inflation ease?'],
                              'themes': {'rates': said, 'oil': 'cheap'}}
        return a

    def test_it_is_neither_verified_nor_directional_and_stays_unsourced_on_later_days(self):
        run = self.pipeline()
        with patch.object(pipeline_case, 'sample_answer', self.invent):
            for day in range(3):
                now = NOW + timedelta(days=day)
                asked = len(run.web.prompts)
                self.start(run, now)
                b = run.read('briefs/%s-daily.json' % now.date())
                with self.subTest(day=day):
                    self.assertNotIn(INVENTED, run.web.prompts[asked])
                    self.assertIn(INVENTED, [f['number'] for f in b['number_flags']])
                    self.assertEqual([d['evidence'] for d in b['developments'][:2]], ['unconfirmed', 'verified'])
                    self.assertEqual({(x['direction'], x['confidence']) for x in b['nasdaq_impact']}, {('unclear', 'low')})
                    self.assertEqual(run.read('memory.json')['running_thesis'], 'Policy divergence dominates.')
                    self.assertEqual(run.read('memory.json')['open_questions'], ['Will inflation ease?'])
                    self.assertEqual(run.read('memory.json')['themes'], {'oil': 'Cheap'})
                    self.assertNotIn(INVENTED, json.dumps(run.read('memory.json')))
        self.assertIn('(continuing, unconfirmed)', run.web.posted[-2] + run.web.posted[-1])

    def test_a_figure_that_an_older_version_already_wrote_to_memory_is_not_an_input(self):
        run = self.pipeline()
        with patch.object(pipeline_case, 'sample_answer', self.invent):
            self.start(run)
        path = run.root / 'data' / 'memory.json'
        path.write_text(json.dumps({'running_thesis': 'Rates matter. The rate is %s%%. Oil is cheap.' % INVENTED, 'open_questions': [], 'themes': {}}))
        self.start(run, NOW + timedelta(days=1))
        self.assertNotIn(INVENTED, run.web.prompts[-1])
        self.assertIn('Rates matter. Oil is cheap.', run.web.prompts[-1])

    def test_only_the_sentence_with_the_figure_is_left_out(self):
        flags = [{'number': '7'}, {'number': 5}, None]
        self.assertEqual(facts.without_flagged('U.S. growth held up. Rates rose 7%. All 7 members agreed. Oil at 71 dollars.', flags),
                         'U.S. growth held up. All 7 members agreed. Oil at 71 dollars.')
        self.assertEqual(facts.without_flagged({'a': '', 'b': 'Up 7%.', 'c': [1, 'Up 7%.', None]}, flags), {'a': '', 'c': [1]})
        self.assertEqual(facts.without_flagged('Up 7%.', []), 'Up 7%.')


# ---------- damaged ledger ----------
class DamagedLedger(RunCase):
    def test_a_damaged_end_date_stops_no_later_run_and_keeps_the_record(self):
        run = self.pipeline()
        self.start(run)
        self.start(run, NOW + timedelta(days=1))
        path = run.root / 'data' / 'forecasts.json'
        good = json.loads(path.read_text())
        n = next(i for i, x in enumerate(good) if x['status'] == 'resolved')
        for bad in ([5], {'a': 1}, 5, True, None, ''):
            with self.subTest(end_date=bad):
                rows = copy.deepcopy(good)
                rows.append(dict(rows[n], id='second', brief='second'))
                rows[n]['end_date'] = bad
                path.write_text(json.dumps(rows))
                for later in (2, 3):
                    now = NOW + timedelta(days=later)
                    (run.root / 'data' / 'briefs' / ('%s-daily.json' % now.date())).unlink(missing_ok=True)
                    (run.root / 'data' / 'runs.json').write_text(json.dumps({'done': {}}))
                    self.assertEqual(self.start(run, now)[0], 'ran=true\n')
                    self.assertTrue(run.read('latest_status.json')['status']['ai']['ok'])
                    self.assertEqual(run.read('runs.json')['done'], {'daily': str(now.date())})
                kept = [x for x in run.read('forecasts.json') if x.get('id') == good[n]['id']]
                self.assertEqual([x['end_date'] for x in kept], [bad])
                self.assertIn('Forecast', run.page('record.html'))


# ---------- missing sessions ----------
class MissingSessions(RunCase):
    def test_leadership_needs_the_exact_sessions(self):
        days = ('2026-01-02', '2026-01-05', '2026-01-06', '2026-01-07', '2026-01-08', '2026-01-09')

        def fred(*without):
            return {sid: {'observations': [{'date': d, 'value': v + n * step} for n, d in enumerate(days) if d not in without]}
                    for sid, v, step in (('NASDAQ100', 25000, 100), ('SP500', 7000, 7))}
        self.assertEqual({k: v is not None for k, v in facts.relative_strength(fred()).items()}, {'date': True, 'd1': True, 'd5': True})
        got = facts.relative_strength(fred('2026-01-08'))
        self.assertEqual((got['d1'], got['d5'] is not None), (None, True))
        self.assertIsNone(facts.relative_strength(fred('2026-01-08', '2026-01-02')))
        got = facts.relative_strength(fred('2026-01-06'))
        self.assertTrue(got['d1'] is not None and got['d5'] is not None)

    def test_a_holiday_is_not_a_missing_session(self):
        # 19 January 2026 is Martin Luther King Day.
        rows = [{'date': d, 'value': v} for d, v in (('2026-01-16', 100.0), ('2026-01-20', 101.0))]
        self.assertEqual(facts.relative_strength({'NASDAQ100': {'observations': rows}, 'SP500': {'observations': [dict(r, value=100.0) for r in rows]}})['d1'], 1.0)
        self.assertEqual(sources.with_changes([(r['date'], r['value']) for r in rows], 'pct', 'session')[-1]['chg_pct'], 1.0)

    def test_history_samples_never_span_a_missing_close(self):
        days = [d.isoformat() for d in pipeline_case.sessions_until(datetime(2026, 1, 9).date(), 40)]
        ndx, vix = {d: 100.0 + n for n, d in enumerate(days)}, dict.fromkeys(days, 15.0)
        for n in (1, 5, 21):
            full = {d: c for d, _, c in scoring.forward_changes(ndx, vix, n)}
            self.assertEqual(len(full), 40 - n)
            gap = {k: v for k, v in ndx.items() if k != days[30]}
            got = {d: c for d, _, c in scoring.forward_changes(gap, vix, n)}
            self.assertEqual(got, {d: c for d, c in full.items() if d not in (days[30], days[30 - n])})
        self.assertEqual(scoring.forward_changes({}, {}, 1), [])

    def test_past_emergency_closures_are_no_gaps(self):
        for before, after in (('2001-09-10', '2001-09-17'), ('2004-06-10', '2004-06-14'), ('2006-12-29', '2007-01-03'),
                              ('2012-10-26', '2012-10-31'), ('2018-12-04', '2018-12-06'), ('2025-01-08', '2025-01-10')):
            self.assertEqual(scoring.session_before(after), before)

    def test_a_whole_run_reports_no_daily_move_across_a_gap(self):
        run = self.pipeline()
        rows = run.web.rows
        gone = ('NASDAQ100', 'SP500', 'VIXCLS', 'VXNCLS', 'DFII10')
        run.web.rows = lambda sid, start: [r for r in rows(sid, start) if r[0] != '2026-01-08' or sid not in gone]
        self.start(run)
        st = run.read('latest_status.json')
        by = {f['label']: f for f in st['facts']}
        self.assertNotIn('Nasdaq-100 minus S&P 500, last session', by)
        self.assertIn('Nasdaq-100 minus S&P 500, last 5 sessions', by)
        for label in ('Nasdaq-100 index close', 'S&P 500 index close', 'VIX', 'VXN (Nasdaq-100 vol)'):
            self.assertIsNone(by[label]['change'], label)
        self.assertRegex(by['10-year real yield (TIPS)']['change'], r'^[+-]\d+\.\d bp since 2026-01-07$')
        self.assertIn('bp since 7 Jan', run.page())
        whole = scoring.base_rates(dict(rows('NASDAQ100', '')), dict(rows('VIXCLS', '')), 15.4)
        self.assertEqual(st['rates']['horizons']['next_day']['all']['count'], whole['horizons']['next_day']['all']['count'] - 2)


# ---------- publishing ----------
class Publishing(RunCase):
    def broken(self, when='after one page'):
        def build(site_dir, *args):
            (site_dir / 'index.html').write_text('<html>half a page')
            if when == 'after one page':
                raise OSError('synthetic: no space left')
            return 1
        return patch.object(sitegen, '_build_pages', build)

    def test_a_failed_build_sends_nothing_and_the_next_start_finishes_the_job(self):
        run = self.pipeline()
        with self.broken():
            ran, log = self.start(run)
        self.assertEqual((ran, run.web.posted), ('ran=true\n', []))
        self.assertIn('could not be built', log)
        self.assertFalse((run.root / 'site' / 'index.html').exists())
        self.assertEqual((run.read('runs.json')['done'], run.read('runs.json')['publishing']), ({'daily': '2026-01-12'}, '2026-01-12-daily'))
        self.assertEqual(run.read('runs.json')['log'][-1]['failed'][-1:], ['website'])
        saved = {n: (run.root / 'data' / n).read_bytes() for n in ('forecasts.json', 'memory.json', 'briefs/2026-01-12-daily.json')}
        ran, log = self.start(run)
        self.assertEqual(ran, 'ran=true\n')
        self.assertIn('website is built now', log)
        self.assertEqual(len(run.web.prompts), 1)
        self.assertEqual(run.web.posted, run.read('delivery/discord.json')['parts'])
        self.assertIn('Policy rates in the US and the euro area stay far apart', run.page())
        self.assertIn('Discord post', run.page('sources.html'))
        self.assertNotIn('publishing', run.read('runs.json'))
        self.assertEqual({n: (run.root / 'data' / n).read_bytes() for n in saved}, saved)
        before, sent = (run.root / 'data' / 'runs.json').read_bytes(), list(run.web.posted)
        self.assertEqual(self.start(run)[0], 'ran=false\n')
        self.assertEqual(((run.root / 'data' / 'runs.json').read_bytes(), run.web.posted), (before, sent))

    def test_the_published_pages_survive_a_failed_or_incomplete_build(self):
        run = self.pipeline()
        self.start(run)
        site = run.root / 'site'
        before = {p: p.read_bytes() for p in site.rglob('*') if p.is_file()}
        for n, when in enumerate(('after one page', 'cut off page'), 1):
            with self.subTest(when=when), self.broken(when):
                self.start(run, NOW + timedelta(days=n))
                self.assertEqual({p: p.read_bytes() for p in site.rglob('*') if p.is_file()}, before)
        self.assertEqual(sorted(p.name for p in run.root.iterdir()), ['data', 'github_output', 'site'])

    def test_the_job_stays_open_while_the_website_keeps_failing(self):
        run = self.pipeline()
        with self.broken():
            self.start(run)
            self.assertEqual(self.start(run)[0], 'ran=false\n')
            self.assertEqual(self.start(run)[0], 'ran=false\n')
        self.assertEqual((run.web.posted, len(run.web.prompts)), ([], 1))
        self.start(run)
        self.assertTrue(run.web.posted)

    def test_the_post_follows_the_page_and_a_failed_refresh_loses_nothing(self):
        run, steps = self.pipeline(), []
        build, post = sitegen.build, discord.post

        def built(*args):
            steps.append('build')
            if steps.count('build') == 2:
                raise OSError('synthetic')
            return build(*args)
        with patch.object(sitegen, 'build', built), patch.object(discord, 'post', lambda *a: steps.append('post') or post(*a)):
            self.assertEqual(self.start(run)[0], 'ran=true\n')
        self.assertEqual(steps, ['build', 'post', 'build'])
        self.assertTrue(run.web.posted)
        self.assertNotIn('publishing', run.read('runs.json'))
        self.assertTrue(run.read('latest_status.json')['status']['discord']['ok'])
        self.assertIn('Policy rates in the US', run.page())

    def test_without_discord_the_website_is_still_finished(self):
        run = self.pipeline(DISCORD_WEBHOOK_URL='')
        with self.broken():
            self.start(run)
        self.assertEqual(self.start(run)[0], 'ran=true\n')
        self.assertIn('Policy rates in the US', run.page())
        self.assertEqual(self.start(run)[0], 'ran=false\n')
        self.assertEqual(run.web.posted, [])

    def test_a_damaged_marker_or_status_does_not_stop_the_start(self):
        for marker, status in (([5], None), ('../../outside', None), ('2026-01-12-daily', '[]'), ('2026-01-12-daily', '{"status": {"fred": 5}}')):
            with self.subTest(marker=marker, status=status):
                run = self.pipeline()
                with self.broken():
                    self.start(run)
                path = run.root / 'data' / 'runs.json'
                path.write_text(json.dumps(dict(json.loads(path.read_text()), publishing=marker)))
                if status:
                    (run.root / 'data' / 'latest_status.json').write_text(status)
                self.start(run)
                self.assertEqual(bool(run.web.posted), marker == '2026-01-12-daily')


# ---------- saved copies ----------
def block(day, value):
    return {'description': 'Synthetic', 'unit': '%', 'observations': [{'date': day, 'value': value}]}


class SavedCopies(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def save(self, age, **parts):
        made = (NOW - timedelta(days=age)).isoformat()
        (self.root / ('snapshot%d.json' % age)).write_text(json.dumps({'generated_utc': made, **parts}))
        return made

    def recover(self, *failed, **present):
        s = {'status': {k: {'ok': False, 'detail': 'timeout'} for k in failed}, **present}
        sources.recover(s, self.root, NOW, validate=sources.validate_sources)
        return s

    def test_the_newest_observation_wins_over_the_newest_file(self):
        self.save(1, fred={'VIXCLS': block('2026-01-02', 14.0)}, cot={'week': '2025-12-30', 'groups': {'Dealers': {'net_contracts': 1.0}}},
                  bls={'LNS14000000': {'description': 'Rate', 'month': '2025-10', 'value': 4.6}}, treasury=[{'date': '2026-01-02', '10 Yr': 4.0}])
        made = self.save(2, fred={'VIXCLS': block('2026-01-09', 16.0)}, cot={'week': '2026-01-06', 'groups': {'Dealers': {'net_contracts': 2.0}}},
                         bls={'LNS14000000': {'description': 'Rate', 'month': '2025-12', 'value': 4.4}}, treasury=[{'date': '2026-01-09', '10 Yr': 4.2}])
        s = self.recover('fred', 'cot', 'bls', 'treasury')
        self.assertEqual(s['fred']['VIXCLS']['observations'][-1]['value'], 16.0)
        self.assertEqual((s['cot']['week'], s['bls']['LNS14000000']['value'], s['treasury'][-1]['10 Yr']), ('2026-01-06', 4.4, 4.2))
        self.assertEqual(s['reused'], dict.fromkeys(('fred', 'cot', 'bls', 'treasury'), made))
        self.assertEqual({f['saved_utc'] for f in facts.build_facts(s)}, {made})

    def test_equal_observations_come_from_the_newest_file_and_live_data_is_kept(self):
        made = self.save(1, fred={'VIXCLS': block('2026-01-09', 16.1), 'DGS10': block('2026-01-09', 9.9)})
        self.save(2, fred={'VIXCLS': block('2026-01-09', 16.0)})
        s = self.recover(fred={'DGS10': block('2026-01-08', 4.2)})
        self.assertEqual(s['fred']['VIXCLS']['observations'][-1]['value'], 16.1)
        self.assertEqual(s['fred']['DGS10']['observations'][-1]['value'], 4.2)
        self.assertEqual(s['reused'], {'fred:VIXCLS': made})

    def test_a_row_from_the_future_does_not_discard_the_series(self):
        rows = [{'date': '2026-01-08', 'value': 4.1}, {'date': '2026-01-09', 'value': 4.2, 'chg_bp': 10.0}]
        late = {'date': '2026-02-09', 'value': 9.9}
        data = {'fred': {'DGS10': {'description': 'x', 'observations': rows + [late]}, 'DGS2': {'description': 'x', 'observations': [rows[0], late, rows[1]]}},
                'treasury': [{'date': '2026-01-09', '10 Yr': 4.2}, {'date': '2026-02-09', '10 Yr': 9.9}], 'status': {'fred': {'ok': True, 'detail': ''}, 'treasury': {'ok': True, 'detail': ''}}}
        sources.validate_sources(data, NOW.date())
        self.assertEqual(data['fred'], {'DGS10': {'description': 'x', 'observations': rows}})  # a wrong date in the middle still rejects the series
        self.assertEqual(data['treasury'], [{'date': '2026-01-09', '10 Yr': 4.2}])
        self.assertEqual(len(data['warnings']), 2)
        self.assertTrue(all(v['ok'] and 'invalid data removed' in v['detail'] for v in data['status'].values()))

    def test_diagnostics_apply_the_same_check(self):
        out = io.StringIO()
        with redirect_stdout(out):
            av_probe.show('ecb', lambda: {'EA2Y': dict(block('2026-01-09', 2.1), every='daily'), 'EA10Y': {'observations': 'private'}}, ('EA2Y', 'EA10Y'))
        self.assertIn('partial 1 entries, damaged EA10Y', out.getvalue())
        self.assertNotIn('private', out.getvalue())


# ---------- calendars ----------
MAINTENANCE = '<html><title>Scheduled maintenance</title><p>We will be back soon.</p></html>'


class Calendars(RunCase):
    DAY2 = NOW + timedelta(days=1)

    def events(self, run):
        return [(e['event'], e['source']) for e in run.read('latest_status.json')['calendar']]

    def test_a_maintenance_page_is_a_failure_and_not_an_empty_calendar(self):
        for part in ('bls_calendar', 'fomc_calendar'):
            with patch.object(sources, '_get', return_value=MAINTENANCE), self.assertRaises(RuntimeError):
                getattr(sources, part)(NOW, 14)
        with patch.object(sources, '_get', return_value='{"error_code": 400}'), patch.dict(os.environ, {'FRED_API_KEY': 'x'}), self.assertRaises(RuntimeError):
            sources.fred_release_calendar(NOW, 14)
        ics = 'BEGIN:VEVENT\nDTSTART:20270113T083000\nSUMMARY:Consumer Price Index\nEND:VEVENT\nBEGIN:VEVENT\nDTSTART:soon\nSUMMARY:Consumer Price Index\nEND:VEVENT\n'
        with patch.object(sources, '_get', return_value=ics):
            self.assertEqual(sources.bls_calendar(NOW, 14), [])  # a real calendar without an event in the window

    def test_a_complete_outage_keeps_the_saved_events_that_are_still_ahead(self):
        run = self.pipeline()
        self.start(run)
        made = run.read('latest_status.json')['utc']
        run.web.replace.update({'bls.ics': MAINTENANCE, 'fomccalendars.htm': MAINTENANCE})
        self.start(run, self.DAY2)
        st = run.read('latest_status.json')
        self.assertFalse(st['status']['calendar']['ok'])
        self.assertEqual(self.events(run), [('Producer Price Index', 'BLS release schedule'), ('FOMC decision', 'Federal Reserve FOMC calendar')])
        self.assertEqual(st['reused'], {'calendar:BLS release schedule': made, 'calendar:Federal Reserve FOMC calendar': made})
        self.assertEqual({f['saved_utc'] for f in st['facts'] if f.get('kind') == 'scheduled' and f['source'] != 'TreasuryDirect'}, {made})
        self.start(run, self.DAY2 + timedelta(days=1))  # still the copy of day 1, never a copy of the copy
        self.assertEqual(run.read('latest_status.json')['reused'], {'calendar:Federal Reserve FOMC calendar': made})

    def test_a_partial_outage_fills_only_the_part_that_failed(self):
        run = self.pipeline()
        self.start(run)
        made = run.read('latest_status.json')['utc']
        run.web.replace['bls.ics'] = MAINTENANCE
        self.start(run, self.DAY2)
        st = run.read('latest_status.json')
        self.assertEqual(self.events(run), [('Producer Price Index', 'BLS release schedule'), ('FOMC decision', 'Federal Reserve FOMC calendar')])
        self.assertEqual(st['reused'], {'calendar:BLS release schedule': made})
        self.assertIn('BLS failed', st['status']['calendar']['detail'])
        self.assertIn('1 saved part from an earlier run', st['status']['calendar']['detail'])
        self.assertEqual([bool(f.get('saved_utc')) for f in st['facts'] if f['label'] in ('Scheduled Producer Price Index', 'Scheduled FOMC decision')], [True, False])

    def test_a_release_that_was_moved_does_not_come_back(self):
        with tempfile.TemporaryDirectory() as folder:
            event = sources._cal_item(NOW + timedelta(days=2), 'Consumer Price Index', 'BLS release schedule')
            event['utc'] = event.pop('sort')
            for age, content in ((2, {'calendar': [event], 'calendar_failed': []}), (1, {'calendar': [], 'calendar_failed': []})):
                Path(folder, '%d.json' % age).write_text(json.dumps({'generated_utc': (NOW - timedelta(days=age)).isoformat(), **content}))
            s = {'status': {'calendar': {'ok': False}}, 'calendar': None, 'calendar_failed': ['BLS release schedule']}
            sources.recover(s, folder, NOW, validate=sources.validate_sources)
            self.assertEqual((s['calendar'], s['reused']), (None, {}))
            # If the source had failed in that newer run as well, the older copy is the last known state.
            Path(folder, '1.json').write_text(json.dumps({'generated_utc': (NOW - timedelta(days=1)).isoformat(), 'calendar': [], 'calendar_failed': ['BLS release schedule']}))
            sources.recover(s, folder, NOW, validate=sources.validate_sources)
            self.assertEqual([e['event'] for e in s['calendar']], ['Consumer Price Index'])


# ---------- auctions and headlines ----------
class AuctionsAndHeadlines(RunCase):
    NOTE = {'securityTerm': '10-Year', 'auctionDate': '2026-01-08T00:00:00', 'highYield': '4.171', 'bidToCoverRatio': '2.51', 'totalAccepted': '39000000000'}

    def auctions(self, notes=(), upcoming=(), bonds=()):
        def get(url, **_):
            body = upcoming if 'upcoming' in url else bonds if 'type=Bond' in url else notes
            if isinstance(body, Exception):
                raise body
            return json.dumps(body if isinstance(body, dict) else list(body))
        with patch.object(sources, '_get', get):
            return sources.auctions(NOW)

    def test_missing_participation_is_not_zero(self):
        self.assertIsNone(self.auctions([self.NOTE])['results'][0]['indirect_share_pct'])
        self.assertEqual(self.auctions([dict(self.NOTE, indirectBidderAccepted='0')])['results'][0]['indirect_share_pct'], 0.0)
        s = {'generated_utc': NOW.isoformat(), 'auctions': self.auctions([self.NOTE])}
        self.assertEqual([f['label'] for f in facts.build_facts(s)], ['10-Year Treasury auction, high yield', '10-Year Treasury auction, bid-to-cover'])

    def test_an_auction_of_today_is_listed_until_its_result_is_known(self):
        today = {'type': 'Note', 'securityTerm': '10-Year', 'auctionDate': '2026-01-12T00:00:00', 'offeringAmount': '39000000000'}
        self.assertEqual([x['date'] for x in self.auctions(upcoming=[today])['upcoming']], ['2026-01-12'])
        held = self.auctions([dict(self.NOTE, auctionDate='2026-01-12T00:00:00')], [today])
        self.assertEqual((len(held['results']), held['upcoming']), (1, []))

    def test_a_failed_part_is_named(self):
        got = self.auctions([self.NOTE], {'message': 'maintenance'}, OSError('down'))
        self.assertEqual(got['failed'], ['bond results', 'upcoming'])
        self.assertNotIn('failed', self.auctions())
        run = self.pipeline()
        run.web.down['upcoming'] = 503
        self.start(run)
        status = run.read('latest_status.json')['status']['auctions']
        self.assertEqual((status['ok'], status['detail']), (True, '1 results, 0 upcoming; failed: upcoming'))
        run.web.down['type=Note'] = 503
        self.start(run, NOW + timedelta(days=1))
        self.assertFalse(run.read('latest_status.json')['status']['auctions']['ok'])

    def test_the_same_title_from_two_publishers_counts_twice(self):
        run = self.pipeline()
        run.web.replace['news.google.com'] = run.web.feed([('Oil producers discuss output plan - Synthetic Wire', ''), ('Oil producers discuss output plan - Synthetic Post', ''),
                                                           ('Oil producers discuss output plan - Synthetic Post', '')])
        self.start(run)
        row, = run.read('latest_status.json')['headlines']
        self.assertEqual((row['headline'], row['reports']), ('Oil producers discuss output plan', 2))


# ---------- pages ----------
class Pages(RunCase):
    def test_hidden_rows_stay_hidden_where_the_phone_layout_sets_a_display(self):
        self.assertIn('[hidden]{display:none!important}', design.CSS)
        run = self.pipeline()
        self.start(run)
        page = run.page('archive.html')
        self.assertIn('[hidden]{display:none!important}', page)
        self.assertIn('.hidden=', page.replace(' ', ''))

    def test_random_damage_to_status_and_ledger_never_stops_a_start(self):
        run = self.pipeline()
        self.start(run)
        self.start(run, NOW + timedelta(days=1))
        rows = run.read('forecasts.json')
        for n, bad in enumerate((None, [5], {}, 'x', 5, float('nan'), True), 2):
            damaged = copy.deepcopy(rows)
            for i, x in enumerate(damaged):
                x[sorted(x)[(n * 7 + i) % len(x)]] = bad
            (run.root / 'data' / 'forecasts.json').write_text(json.dumps(damaged))
            (run.root / 'data' / 'latest_status.json').write_text(json.dumps({'status': bad, 'facts': [bad, {'id': bad}]}))
            now = datetime.combine(scoring.session_after(NOW.date(), n), NOW.timetz())
            with self.subTest(bad=bad, day=now.date()):
                self.start(run, now)
                self.assertTrue(run.read('latest_status.json')['status']['ai']['ok'])


if __name__ == '__main__':
    unittest.main()
