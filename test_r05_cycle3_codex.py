"""Independent checks for the cycle 3 handoff. No external transport or clock required."""
import json
import unittest
from unittest.mock import patch

import context_engine as engine
import facts
import sources
from pipeline_case import NOW
from test_r05_cycle3 import Case, DAY

BID = '2026-01-12-daily'


class ReleaseIdentity(Case):
    def schedule(self):
        return {'generated_utc': NOW.isoformat(), 'calendar': [
            {'event': 'Consumer Price Index', 'source': 'BLS release schedule',
             'utc': '2026-01-13T13:30:00+00:00', 'when_vienna': 'Tue 13 Jan 14:30', 'when_new_york': 'Tue 13 Jan 08:30'},
            {'event': 'Employment Situation', 'source': 'BLS release schedule',
             'utc': '2026-01-16T13:30:00+00:00', 'when_vienna': 'Fri 16 Jan 14:30'}],
            'consensus': [
                {'event': 'French Flash CPI m/m', 'currency': 'EUR', 'when_vienna': 'Tue 13 Jan 09:00'},
                {'event': 'Empire State Manufacturing Index', 'currency': 'USD', 'when_vienna': 'Thu 15 Jan 14:30'}]}

    def pick(self, name, when='Thu 15 Jan 14:30', schedule=None, texts=()):
        return facts.check_events([{'event': name, 'when_vienna': when}], schedule or self.schedule(), texts)

    def test_a_time_or_currency_is_not_event_identity(self):
        for name in ('German CPI', 'CAD CPI', 'EUR CPI', 'Thai CPI', 'Argentina CPI', 'France and Germany CPI', 'Dallas Fed manufacturing survey',
                     'Nonfarm productivity', 'Cleveland Fed CPI nowcast', 'FOMC minutes', 'ADP employment report',
                     'New York Fed inflation expectations', 'State unemployment rate', 'US CPI and PPI'):
            with self.subTest(name=name):
                kept, errors = self.pick(name)
                self.assertEqual(kept, [])
                self.assertTrue(errors)

    def test_formal_names_codes_and_revisions(self):
        s = self.schedule()
        s['consensus'].append({'event': 'CPI y/y', 'currency': 'CAD', 'when_vienna': 'Wed 14 Jan 14:30'})
        s['calendar'].append({'event': 'Productivity and Costs', 'source': 'BLS release schedule', 'when_vienna': 'Fri 23 Jan 14:30'})
        for name, when in (('Nonfarm productivity', 'Fri 23 Jan 14:30'), ('US producer prices', None),
                           ('French CPI', 'Tue 13 Jan 09:00'), ('CAD CPI', 'Wed 14 Jan 14:30'),
                           ('US jobs report', 'Fri 16 Jan 14:30'), ('Empire State Manufacturing Index', 'Thu 15 Jan 14:30')):
            with self.subTest(name=name):
                rows, errors = self.pick(name, schedule=s)
                self.assertEqual([x['when_vienna'] for x in rows], [when] if when else [])

    def test_require_the_named_issuers_and_security(self):
        s = self.schedule()
        s['earnings'] = [{'date': '2026-01-21', 'ticker': 'MSFT'}]
        s['auctions'] = {'upcoming': [{'date': '2026-01-15', 'term': '10-Year'}]}
        for name in ('Microsoft and Apple earnings', 'Microsoft supplier earnings', '10-year TIPS auction',
                     '10-year and 30-year Treasury auction'):
            with self.subTest(name=name):
                self.assertFalse(self.pick(name, schedule=s)[0])
        for name in ('Microsoft earnings', '10-year Treasury auction'):
            self.assertTrue(self.pick(name, schedule=s)[0])
        s['earnings'].append({'date': '2026-01-21', 'ticker': 'AAPL'})
        self.assertTrue(self.pick('Microsoft and Apple earnings', schedule=s)[0])

    def test_date_in_unrelated_text_is_not_support(self):
        for name, when in (('FOMC minutes', 'Wed 14 Jan 09:00'), ('Oil summit', '2026-99-11 13:15'),
                           ('Japanese GDP', '14 January 09:00')):
            kept, errors = self.pick(name, when, texts=['Trade ministers meet on 14 January.'])
            self.assertFalse(kept)
            self.assertTrue(errors)

    def test_same_day_disagreement_preserves_estimate_and_uses_official_time(self):
        s = self.schedule()
        s['consensus'] = [{'currency': 'USD', 'utc': '2026-01-13T19:00:00+00:00', 'event': 'Core CPI m/m',
                           'when_vienna': 'Tue 13 Jan 20:00', 'forecast': '0.2%'}]
        facts.drop_contradicted(s)
        row = s['consensus'][0]
        self.assertEqual(row['forecast'], '0.2%')
        for k in ('utc', 'when_vienna'):
            self.assertEqual(row[k], s['calendar'][0][k])
        self.assertTrue(s.get('warnings'))

    def test_wrong_region_is_absent_from_page_and_digest(self):
        run = self.pipeline()
        self.answer(lambda a, _: a.update(scheduled_events=[{'event': 'CAD CPI report', 'when_vienna': 'Wed 14 Jan 10:00'}]))
        self.start(run)
        b = run.read(f'briefs/{BID}.json')
        self.assertFalse(b.get('scheduled_events'))
        self.assertIn('scheduled_events', b['field_problems'])
        for output in self.shown(run, b):
            self.assertNotIn('CAD CPI report', output)


class SignedFigures(Case):
    def check(self, source, claim):
        return facts.check_numbers({'headline': claim}, facts.allowed_numbers([source], []))

    def test_spacing_currency_and_negative_level(self):
        for s in ('− 3.75%', '−\u202f3.75%', '-€3.75', '−USD3.75', '- GBP 3.75', 'minus $3.75',
                  'negative EUR 3.75', '–3.75%', '- 3.75%', '−.375e1%'):
            with self.subTest(s=s):
                self.assertTrue(self.check('Rate 3.75%.', 'Rate ' + s))
        self.assertTrue(self.check('Rate -3.75%.', 'Rate 3.75%.'))
        self.assertFalse(self.check('Rate -3.75%.', 'Rate − 3.75%.'))

    def test_falling_words_apply_to_the_change_only(self):
        for s in ('Oil fell 5.1%. Policy stayed at 3.75%.', 'Inflation fell to 3.75%.',
                  'Rates were 3.75%, while demand fell.', 'A cut of 25 bp left rates at 3.75%.'):
            with self.subTest(s=s):
                self.assertTrue(self.check(s, 'Policy rate -3.75%.'))
        for s in ('Oil fell by 3.75%.', 'Oil saw a 3.75% decline.'):
            self.assertFalse(self.check(s, 'Return -3.75%.'))
            self.assertFalse(self.check('Oil -3.75%.', s))

    def test_a_fall_is_not_positive_and_a_date_is_no_range(self):
        self.assertTrue(self.check('Shares fell 3.75%.', 'Shares rose +3.75%.'))
        self.assertTrue(self.check('Shares rose +3.75%.', 'Shares fell by 3.75%.'))
        for label in ('Q1', '2026'):
            self.assertTrue(self.check('Shares rose +3.75%.', label + ' -3.75%'))

    def test_signed_changes_and_ranges_survive(self):
        self.assertFalse(self.check('Rate 3.75% to 4.00%', 'The range is 3.75% - 4.00%.'))
        self.assertFalse(self.check('Return -0.82%.', 'It closed after a 0.82% drop.'))
        self.assertTrue(self.check('Return -0.82%.', 'The price rose +0.82%.'))

    def test_one_wrong_sign_does_not_hide_the_valid_level_in_the_same_field(self):
        for source, valid, invalid in [('Rate 3.75%.', 'Rates remained at 3.75%.', 'Oil fell by 3.75%.'),
                                       ('Oil -3.75%.', 'Oil fell by 3.75%.', 'Rates remained at 3.75%.')]:
            claim = valid + ' ' + invalid
            flags = self.check(source, claim)
            self.assertEqual(len(flags), 1)
            self.assertEqual(facts.without_flagged(claim, flags), valid)

    def test_invented_sign_does_not_spread_to_other_outputs(self):
        run = self.pipeline()
        statement = 'Policy was set at − 3.75%.'

        def change(a, prompt):
            a['developments'][0]['what_happened'] = statement
            a['memory_update']['running_thesis'] = statement
            a['nasdaq_impact'][0].update(direction='positive', confidence='high',
                                           supporting_fact_ids=a['developments'][0]['supporting_fact_ids'])
        self.answer(change)
        for day in (NOW, NOW + DAY):
            first = len(run.web.prompts)
            self.start(run, day)
            b = run.read(f'briefs/{day.date()}-daily.json')
            self.assertNotIn(statement, run.web.prompts[first])
            self.assertEqual(b['developments'][0]['evidence'], 'unconfirmed')
            self.assertEqual(b['nasdaq_impact'][0]['direction'], 'unclear')
            for output in self.shown(run, b):
                self.assertNotIn(statement, output)


class PublicationProof(Case):
    def test_stray_identifier_cannot_suppress_a_fresh_day(self):
        for where in ('runs', 'delivery', 'status'):
            with self.subTest(where=where):
                p = self.pipeline()
                self.file(p, 'runs.json').write_text(json.dumps({'done': {'daily': '2026-01-12'} if where == 'runs' else {}}))
                if where == 'status':
                    self.file(p, 'latest_status.json').write_text(json.dumps({'brief_id': BID}))
                if where == 'delivery':
                    journal = self.file(p, 'delivery/discord.json')
                    journal.parent.mkdir()
                    journal.write_text(json.dumps({'brief': BID}))
                self.start(p)
                self.assertEqual(len(p.web.prompts), 1)
                self.assertIn('Policy rates', p.page())
                if where != 'delivery':
                    self.assertTrue(p.web.posted)
                else:
                    self.assertFalse(p.web.posted)
                    self.assertFalse(p.read('latest_status.json')['status']['discord']['ok'])

    def test_recover_build_when_markers_are_missing(self):
        for state in (None, {}, {'done': {}}, {'done': {'daily': '2026-01-12'}}):
            with self.subTest(state=state):
                p = self.pipeline()
                with patch.object(engine.sitegen, 'build', side_effect=OSError('synthetic')):
                    self.start(p)
                path = self.file(p, 'runs.json')
                if state is None:
                    path.unlink()
                else:
                    path.write_text(json.dumps(state))
                self.assertFalse(p.web.posted)
                self.start(p)
                self.assertTrue(p.web.posted)
                self.assertEqual(p.web.posted, p.read('delivery/discord.json')['parts'])
                self.assertIn('Policy rates', p.page())
                self.assertEqual(self.start(p)[0], 'ran=false\n')
                self.assertEqual(len(p.web.prompts), 1)

    def test_lost_markers_do_not_replay_the_same_unidentified_digest(self):
        p = self.pipeline()
        self.start(p)
        sent = list(p.web.posted)
        record = p.read('delivery/discord.json')
        del record['brief']
        path = self.file(p, 'delivery/discord.json')
        path.write_text(json.dumps(record))
        self.file(p, 'runs.json').unlink()
        self.file(p, 'latest_status.json').unlink()
        self.start(p)
        self.assertEqual(p.web.posted, sent)
        self.assertEqual(json.loads(path.read_text()), record)

    def test_malformed_runs_file_and_interruption_before_ledger_save(self):
        p = self.pipeline()
        self.file(p, 'runs.json').write_text('{"unfinished"')
        with patch.object(engine.scoring.Ledger, 'save', side_effect=OSError('disk full')), self.assertRaises(OSError):
            self.start(p)
        self.assertFalse(p.web.posted)
        self.start(p)
        self.assertTrue(p.web.posted)
        self.assertEqual(len(p.read('forecasts.json')), 3)


class MarketCutoff(unittest.TestCase):
    def test_premarket_closes_removed_without_losing_policy_or_international_data(self):
        def block():
            return {'description': 'Series', 'observations': [{'date': '2026-01-12', 'value': 3.75}]}
        s = {'fred': {'NASDAQ100': block()}, 'world': {'DFEDTARU': block(), 'NIKKEI225': block()},
             'ecb': {'EURUSD': block()}, 'status': {'fred': {'ok': True, 'detail': '1 series'}}}
        sources.completed_only(s, NOW)
        self.assertFalse(s['fred'])
        self.assertFalse(s['status']['fred']['ok'])
        for series in (s['world']['DFEDTARU'], s['world']['NIKKEI225'], s['ecb']['EURUSD']):
            self.assertEqual(series, block())


if __name__ == '__main__':
    unittest.main()
