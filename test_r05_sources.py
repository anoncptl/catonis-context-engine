"""Global sources, retries, saved copies, freshness and duplicate news. Synthetic data, no network."""
import io
import json
import tempfile
import unittest
import urllib.error
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import facts
import sources
from pipeline_case import NOW, FakeWeb


class Offline(unittest.TestCase):
    def setUp(self):
        self.web = FakeWeb()
        for p in (patch('urllib.request.urlopen', self.web), patch('time.sleep')):
            p.start()
            self.addCleanup(p.stop)
        sources._net.update(failures={}, deadline=None)
        self.addCleanup(sources._net.update, failures={}, deadline=None)


class FetchTests(Offline):
    URL = 'https://example.invalid/x'

    def answers(self, *steps):
        queue = list(steps)

        def respond(request, timeout=None):
            step = queue.pop(0)
            if isinstance(step, int):
                raise urllib.error.HTTPError(self.URL, step, 'synthetic', {}, io.BytesIO(b''))
            if isinstance(step, Exception):
                raise step
            return io.BytesIO(step)
        p = patch('urllib.request.urlopen', side_effect=respond)
        self.addCleanup(p.stop)
        return p.start()

    def test_a_temporary_failure_is_retried_and_a_permanent_one_is_not(self):
        for first in (503, 429, TimeoutError('slow'), ConnectionResetError('gone')):
            with self.subTest(first=first):
                self.answers(first, b'fine')
                self.assertEqual(sources._get(self.URL), 'fine')
        call = self.answers(404, b'never read')
        with self.assertRaises(urllib.error.HTTPError):
            sources._get(self.URL)
        self.assertEqual(call.call_count, 1)

    def test_a_dead_host_is_not_asked_forever(self):
        call = self.answers(*[TimeoutError('slow')] * 20)
        for _ in range(8):
            with self.assertRaises((TimeoutError, RuntimeError)):
                sources._get(self.URL)
        self.assertEqual(call.call_count, 2 * sources.HOST_FAILURES)

    def test_no_request_starts_after_the_deadline(self):
        call = self.answers(b'late')
        with patch.dict(sources._net, deadline=sources.time.monotonic() - 1), self.assertRaisesRegex(RuntimeError, 'no time left'):
            sources._get(self.URL)
        call.assert_not_called()


class GlobalSourceTests(Offline):
    def test_ecb_rates_give_dollar_crosses_and_the_euro_curve(self):
        data, errs = sources.ecb()
        self.assertEqual(errs, [])
        self.assertEqual(set(data), {'EURUSD', 'USDJPY', 'GBPUSD', 'USDCNY', 'EA2Y', 'EA10Y'})
        self.assertAlmostEqual(data['USDJPY']['observations'][-1]['value'], 183.4 / 1.1665, places=1)
        self.assertAlmostEqual(data['GBPUSD']['observations'][-1]['value'], 1.1665 / .868, places=3)
        self.assertIn('chg_bp', data['EA10Y']['observations'][-1])

    def test_one_failed_ecb_part_keeps_the_other(self):
        self.web.down['/YC/'] = 404
        data, errs = sources.ecb()
        self.assertIn('EURUSD', data)
        self.assertNotIn('EA10Y', data)
        self.assertEqual(len(errs), 1)
        self.web.down['/EXR/'] = 404
        with self.assertRaises(RuntimeError):
            sources.ecb()

    def test_every_world_series_reaches_the_facts_with_group_unit_and_date(self):
        s = {'generated_utc': NOW.isoformat(), 'world': sources.world(NOW.date())[0], 'ecb': None}
        made = facts.build_facts(s)
        for sid, (label, _, unit, group, every) in sources.WORLD_SERIES.items():
            fact = next(f for f in made if f['source'] == 'FRED ' + sid)
            self.assertEqual((fact['label'], fact['unit'], fact['group']), (label, unit, group))
            self.assertRegex(fact['as_of'], {'monthly': r'^\d{4}-\d\d$', 'quarterly': r'^\d{4}-Q[1-4]$'}.get(every, r'^\d{4}-\d\d-\d\d$'))
            self.assertNotIn('stale', fact, sid)
        self.assertAlmostEqual(next(f['value'] for f in made if f['source'] == 'FRED WALCL'), 6.57, places=1)

    def test_same_day_ecb_rates_replace_the_delayed_copies(self):
        s = {'world': sources.world(NOW.date())[0], 'ecb': sources.ecb()[0]}
        labels = [f['label'] for f in facts.build_facts(s)]
        for label in ('US dollars per euro', 'Japanese yen per US dollar', 'US dollars per British pound', 'Chinese yuan per US dollar'):
            self.assertEqual(labels.count(label), 1, label)
        self.assertIn('Federal funds upper limit minus ECB deposit rate', labels)

    def test_central_bank_feeds_include_the_dublin_core_dates_of_the_bank_of_japan(self):
        items, errs = sources.central_banks(NOW)
        self.assertEqual(errs, [])
        self.assertEqual({x['bank'] for x in items}, {b for b, _ in sources.BANK_FEEDS})
        self.web.down['www.ecb.europa.eu'] = 500
        items, errs = sources.central_banks(NOW)
        self.assertEqual(len(errs), 1)
        self.assertEqual({x['bank'] for x in items}, {'Bank of England', 'Bank of Japan'})

    def test_malformed_answers_are_failures_and_not_data(self):
        for name, body in (('fiscaldata', '{"data": []}'), ('fiscaldata', 'not json'), ('data-api.ecb', '<html>maintenance</html>')):
            with self.subTest(name=name, body=body):
                self.web.replace = {name: body}
                with self.assertRaises((RuntimeError, ValueError)):
                    (sources.fiscal if name == 'fiscaldata' else sources.ecb)()

    def test_consensus_covers_other_economies_but_only_their_main_releases(self):
        events = sources.consensus_calendar()
        self.assertEqual([(e['currency'], e['event']) for e in events], [('USD', 'CPI m/m'), ('GBP', 'GDP m/m')])


class NewsTests(unittest.TestCase):
    def test_similar_titles_are_one_story_unless_the_figures_differ(self):
        self.assertTrue(facts.similar('Oil producers discuss output plan', 'Oil producers discuss the output plan again'))
        self.assertFalse(facts.similar('Fed cuts rates by 25 basis points', 'Fed cuts rates by 50 basis points'))
        self.assertTrue(facts.similar('Fed cuts rates by 25 basis points', 'Fed cuts rates by 50 basis points', numbers=False))
        self.assertFalse(facts.similar('Fed raises rates', 'Fed cuts rates'))
        self.assertFalse(facts.similar('', ''))

    def test_reports_count_publishers_and_not_repeats_by_one(self):
        rows = [{'headline': 'Oil producers discuss output plan', 'publisher': p} for p in ('A', 'A', 'B')] + [{'headline': 'Bond investors wait', 'publisher': 'A'}]
        self.assertEqual([(x['headline'], x['reports']) for x in sources.merge_reports(rows)], [('Oil producers discuss output plan', 2), ('Bond investors wait', 1)])


class FreshnessTests(unittest.TestCase):
    def test_age_limits_follow_the_publication_rhythm(self):
        def fact(day, every):
            day = day if isinstance(day, str) else (NOW - timedelta(days=day)).date().isoformat()
            s = {'generated_utc': NOW.isoformat(), 'world': {'X': {'description': 'Synthetic', 'unit': '%', 'group': 'Fiscal', 'every': every, 'observations': [{'date': day, 'value': 1.0}]}}}
            return facts.build_facts(s)[0]
        for every in ('daily', 'daily-late', 'weekly'):
            self.assertNotIn('stale', fact(facts.STALE_DAYS[every], every), every)
            self.assertTrue(fact(facts.STALE_DAYS[every] + 1, every)['stale'], every)
        for every, fresh, old, shown in (('monthly', '2025-10-01', '2025-09-01', '2025-09'), ('quarterly', '2025-07-01', '2025-04-01', '2025-Q2')):
            self.assertNotIn('stale', fact(fresh, every), every)
            self.assertEqual((fact(old, every)['stale'], fact(old, every)['as_of']), (True, shown))
        self.assertIn('STALE', facts.facts_prompt([fact(30, 'daily')]))

    def test_dates_that_are_not_dates_have_no_age(self):
        for text in ('open', '', None, '2026-13-01', '12 Jan', '2026-Q5'):
            self.assertIsNone(facts.age_in_days(text, NOW))

    def test_the_newer_of_two_volatility_or_yield_sources_is_used(self):
        def series(day, value):
            return {'description': 'S', 'unit': 'index', 'observations': [{'date': day, 'value': value}]}
        s = {'fred': {'VIXCLS': series('2026-01-09', 15.0), 'DGS10': series('2026-01-09', 4.2)}, 'cboe_idx': {'VIX': series('2026-01-06', 22.0)},
             'treasury': [{'date': '2026-01-05', '10 Yr': 4.9}]}
        self.assertEqual({f['source']: f['value'] for f in facts.build_facts(s)}, {'FRED VIXCLS': 15.0, 'FRED DGS10': 4.2})
        s['cboe_idx']['VIX'] = series('2026-01-09', 15.1)
        self.assertIn('Cboe VIX', [f['source'] for f in facts.build_facts(s)])


class SavedCopyTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name)

    def save(self, days_ago, name=None, **data):
        made = NOW - timedelta(days=days_ago)
        path = self.dir / (name or '%s-daily.json' % made.date())
        path.write_text(json.dumps({'generated_utc': made.isoformat(), **data}))
        return made.isoformat()

    @staticmethod
    def failed(*keys, **data):
        return {'status': {k: {'name': k, 'ok': False, 'detail': 'HTTP 503'} for k in keys}, 'warnings': [], **data}

    def test_a_failed_source_uses_the_newest_saved_copy_and_says_so(self):
        self.save(2, treasury=[{'date': 'older'}])
        made = self.save(1, treasury=[{'date': 'newer'}])
        s = self.failed('treasury', treasury=None)
        sources.recover(s, self.dir, NOW)
        self.assertEqual(s['treasury'], [{'date': 'newer'}])
        self.assertEqual(s['reused'], {'treasury': made})
        self.assertFalse(s['status']['treasury']['ok'])
        self.assertIn('saved copy', s['status']['treasury']['detail'])
        self.assertIn('saved copy', s['warnings'][0])

    def test_old_copies_news_and_copies_of_copies_are_not_used(self):
        self.save(sources.REUSE_DAYS['treasury'] + 1, treasury=[{'date': 'too old'}])
        self.save(1, headlines=[{'headline': 'yesterday'}], odds=[{'event': 'old odds'}], ecb={'EA10Y': {}}, reused={'ecb': '2026-01-01T00:00:00+00:00'})
        s = self.failed('treasury', 'headlines', 'odds', 'ecb')
        sources.recover(s, self.dir, NOW)
        self.assertEqual(s['reused'], {})
        self.assertFalse(any(s.get(k) for k in ('treasury', 'headlines', 'odds', 'ecb')))

    def test_a_single_missing_series_is_filled_without_touching_the_others(self):
        made = self.save(1, fred={'DGS10': 'old', 'SP500': 'old'})
        s = {'status': {'fred': {'name': 'FRED', 'ok': True, 'detail': '1/2'}}, 'fred': {'SP500': 'new'}}
        sources.recover(s, self.dir, NOW)
        self.assertEqual(s['fred'], {'SP500': 'new', 'DGS10': 'old'})
        self.assertEqual(s['reused'], {'fred:DGS10': made})
        self.assertTrue(s['status']['fred']['ok'])

    def test_an_empty_answer_of_a_working_source_stays_empty(self):
        self.save(1, calendar=[{'event': 'CPI', 'utc': (NOW + timedelta(days=1)).isoformat()}])
        s = {'status': {'calendar': {'name': 'c', 'ok': True, 'detail': '0 events'}}, 'calendar': []}
        sources.recover(s, self.dir, NOW)
        self.assertEqual(s['calendar'], [])

    def test_past_events_of_a_saved_calendar_are_dropped(self):
        self.save(1, calendar=[{'event': 'past', 'utc': (NOW - timedelta(days=1)).isoformat()}, {'event': 'next', 'utc': (NOW + timedelta(days=1)).isoformat()}, {'event': 'undated'}])
        s = self.failed('calendar', calendar=None)
        sources.recover(s, self.dir, NOW)
        self.assertEqual([e['event'] for e in s['calendar']], ['next'])

    def test_damaged_snapshots_are_ignored(self):
        for n, text in enumerate(('{', '[]', '{"generated_utc": 5}', '{"generated_utc": "2026-01-11"}', 'null')):
            (self.dir / ('2026-01-1%d-bad.json' % n)).write_text(text)
        s = self.failed('treasury')
        sources.recover(s, self.dir, NOW)
        self.assertEqual(s['reused'], {})


if __name__ == '__main__':
    unittest.main()
