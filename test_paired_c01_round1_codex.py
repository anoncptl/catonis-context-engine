"""Offline reliability regressions using synthetic closes, briefs and ledger rows."""
import unittest
from copy import deepcopy
from datetime import date
from unittest.mock import patch

import minimal
import scoring
import sitegen


REF = '2026-01-09'
END = '2026-01-12'
MADE = '2026-01-12T14:00:00+00:00'
CLOSES = [('2026-01-05', 96), ('2026-01-06', 97), ('2026-01-07', 98),
          ('2026-01-08', 99), (REF, 100)]


def horizon(lower=-1, upper=1, probs=(20, 50, 30)):
    return {'lower_pct': lower, 'upper_pct': upper,
            'scenarios': [{'name': name, 'prob': p, 'text': name + ' explanation',
                           'invalidation': 'Invalid if rates rise.'}
                          for name, p in zip(('bear', 'base', 'bull'), probs)]}


def brief(outlook):
    return {'made_utc': MADE, 'ref_date': REF, 'headline': 'Synthetic brief',
            'what_happened': {'summary': 'A synthetic market summary.'},
            'outlook': outlook}


def ledger(rows=()):
    with patch.object(scoring.Path, 'exists', return_value=False):
        result = scoring.Ledger('synthetic-unused-ledger.json')
    result.items = list(rows)
    return result


def resolved(ref, end, score, historical):
    return {'id': ref + '|next_day', 'ref_date': ref, 'end_date': end,
            'status': 'resolved', 'horizon': 'next_day', 'sessions': 1,
            'lower_pct': -1, 'upper_pct': 1, 'change_pct': 0.0,
            'probs': {'bear': 20, 'base': 50, 'bull': 30}, 'outcome': 'base',
            'brier': score, 'brier_equal': 0.6667, 'brier_history': historical}


class ChartReliabilityTests(unittest.TestCase):
    def test_each_available_horizon_has_its_own_threshold_caption(self):
        for key, label in [('next_day', 'Next session'), ('next_week', 'Next week'),
                           ('next_month', 'Next month')]:
            with self.subTest(horizon=key):
                result = minimal.fan(CLOSES, {key: horizon(-2, 3)}, {}, REF)
                self.assertIn(label + ' · bear below 98, bull above 103.', result)
                if key != 'next_day':
                    self.assertNotIn('Next session', result)
        mixed = {'next_week': horizon(-3, 4), 'next_day': horizon(-1, 1)}
        result = minimal.fan(CLOSES, mixed, {}, REF)
        self.assertIn('Next session · bear below 99, bull above 101.', result)

    def test_exact_reference_truncates_future_history_without_mutation(self):
        outlook = {'next_week': horizon(-2, 3)}
        closes = CLOSES + [(END, 900), ('2026-01-13', 1000)]
        original = deepcopy(closes)
        expected = minimal.fan(CLOSES, outlook, {}, REF)
        self.assertTrue(expected)
        self.assertEqual(minimal.fan(closes, outlook, {}, REF), expected)
        self.assertEqual(minimal.fan(list(reversed(closes)), outlook, {}, REF), expected)
        rendered = minimal.render(brief(outlook), {'ndx_recent': closes})
        self.assertIn('Measured from the 2026-01-09 close of 100.', rendered)
        self.assertIn('Next week · bear below 98, bull above 103.', rendered)
        self.assertNotIn('Next session', rendered)
        self.assertEqual(closes, original)

    def test_missing_or_unusable_reference_suppresses_only_the_fan(self):
        outlook = {'next_week': horizon()}
        missing = CLOSES[:-1] + [(END, 150)]
        for ref, closes in [(REF, missing), (None, CLOSES), ('bad-date', CLOSES),
                            (REF, CLOSES + [(REF, 101)]),
                            (REF, CLOSES[:-1] + [(REF, None)]),
                            (REF, CLOSES[:-1] + [(REF, True)]),
                            (REF, CLOSES[:-1] + [(REF, 0)]),
                            (REF, CLOSES[:-1] + [(REF, float('nan'))]),
                            (REF, CLOSES[:-1] + [(REF, float('inf'))])]:
            with self.subTest(ref=ref, final=closes[-1]):
                self.assertEqual(minimal.fan(closes, outlook, {}, ref), '')
        rendered = minimal.render(brief(outlook), {'ndx_recent': missing + [None]})
        self.assertNotIn('Outlook fan', rendered)
        self.assertIn('Next week', rendered)
        self.assertIn('A synthetic market summary.', rendered)
        narrative = brief({})
        narrative.pop('outlook')
        result = minimal.render(narrative, {'ndx_recent': CLOSES})
        self.assertIn('Synthetic brief', result)
        self.assertNotIn('Outlook fan', result)

    def test_fractional_reference_is_displayed_without_integer_rounding(self):
        closes = CLOSES[:-1] + [(REF, 123.45), (END, 999)]
        result = minimal.fan(closes, {'next_day': horizon()}, None, REF)
        self.assertIn('close of 123.45.', result)

    def test_legacy_chart_accepts_exact_reference_and_preserves_old_call(self):
        outlook = {'next_day': horizon()}
        expected = minimal.chart(CLOSES, outlook, '')
        self.assertIn('next session', expected)
        self.assertEqual(minimal.chart(CLOSES + [(END, 500)], outlook, '', ref_date=REF), expected)
        self.assertEqual(minimal.chart(CLOSES[:-1] + [(END, 500)], outlook, '', ref_date=REF), '')
        self.assertNotIn('next session', minimal.chart(CLOSES, {'next_week': horizon()}, ''))

    def test_missing_quantiles_do_not_invent_historical_edges(self):
        outlook = {'next_day': horizon()}
        empty = scoring.base_rates({}, {}, 17)
        samples = [empty, {}, None]
        for quantiles in [{'p10': None, 'p90': 2}, {'p10': -2, 'p90': None},
                          {'p10': float('nan'), 'p90': 2}, {'p10': -2, 'p90': float('inf')},
                          {'p10': False, 'p90': 2}, {'p10': 'unknown', 'p90': 2},
                          {'p10': 3, 'p90': 2}, {'p10': -2}]:
            samples.append({'horizons': {'next_day': {'same_regime': quantiles}}})
        for rates in samples:
            with self.subTest(rates=rates):
                result = minimal.fan(CLOSES, outlook, rates, REF)
                self.assertIn('Outlook fan', result)
                self.assertIn('class="fn"', result)
                self.assertNotIn('class="edge"', result)
                self.assertNotIn('Dashed', result)
                self.assertNotIn('nan', result.lower())
        valid = {'horizons': {'next_day': {'same_regime': {'p10': 0, 'p90': 3}}}}
        result = minimal.fan(CLOSES, outlook, valid, REF)
        self.assertEqual(result.count('class="edge"'), 2)
        self.assertIn('10th and 90th percentiles', result)
        outlook['next_week'] = horizon(-3, 3)
        partial = minimal.fan(CLOSES, outlook, valid, REF)
        self.assertIn('1 week', partial)
        self.assertNotIn('class="edge"', partial)

    def test_invalid_band_cannot_supply_a_daily_caption(self):
        for invalid in [{'lower_pct': -1}, {'lower_pct': True, 'upper_pct': 2},
                        {'lower_pct': -1, 'upper_pct': float('nan')},
                        {'lower_pct': 2, 'upper_pct': 1}]:
            with self.subTest(invalid=invalid):
                outlook = {'next_day': invalid, 'next_week': horizon(-2, 3)}
                result = minimal.render(brief(outlook), {'ndx_recent': CLOSES})
                self.assertIn('Next week · bear below 98, bull above 103.', result)
                self.assertNotIn('Next session', result)


class ScenarioReliabilityTests(unittest.TestCase):
    def test_canonical_identifiers_across_validation_ledger_and_both_renderers(self):
        o = horizon()
        for scenario, name in zip(o['scenarios'], (' BEAR ', 'Base', ' bUlL ')):
            scenario['name'] = name
        o['scenarios'].reverse()
        outlook = {'next_day': o}
        original = deepcopy(outlook)
        self.assertEqual(scoring.outlook_problems(outlook), {})
        expected = {'bear': 20.0, 'base': 50.0, 'bull': 30.0}
        self.assertEqual(scoring.normalize(o['scenarios']), expected)
        book = ledger()
        added = book.record('synthetic', MADE, REF, outlook, None, {}, {})
        self.assertEqual(len(added), 1)
        self.assertEqual(added[0]['probs'], expected)
        rendered = minimal.outlook_html(brief(outlook))
        self.assertIn('Bear 20%, base 50%, bull 30%', rendered)
        self.assertIn('bear explanation', rendered)
        self.assertIn('base explanation', rendered)
        self.assertIn('bull explanation', rendered)
        self.assertIn('Off if rates rise.', rendered)
        self.assertIn('>30%</text>', minimal.fan(CLOSES, outlook, None, REF))
        self.assertEqual(outlook, original)
        o['probs_normalized'] = {' Bear ': 25, 'BASE': 40, 'bull': 35}
        o['history_probs'] = {' BEAR ': 12, 'Base': 58, 'BULL': 30, 'n': 100}
        original = deepcopy(outlook)
        small = minimal.outlook_html(brief(outlook))
        self.assertIn('Bear 25%, base 40%, bull 35%', small)
        self.assertIn('History 12%, 58%, 30%', small)
        legacy = sitegen.render_brief(brief(outlook))
        self.assertLess(legacy.index('class="sc bear"'), legacy.index('class="sc base"'))
        self.assertLess(legacy.index('class="sc base"'), legacy.index('class="sc bull"'))
        self.assertIn('below -1.00% · history 12%', legacy)
        self.assertIn('width:25%', legacy)
        self.assertIn('left:12%', legacy)
        self.assertEqual(outlook, original)

    def test_normalization_does_not_allow_duplicates_or_unknown_identifiers(self):
        for name in (' BEAR ', 'sideways', '', None):
            with self.subTest(name=name):
                o = horizon()
                o['scenarios'][2]['name'] = name
                self.assertIn('next_day', scoring.outlook_problems({'next_day': o}))

    def test_probability_limits_and_sum_tolerance_are_inclusive(self):
        for probs in [(100, 0, 0), (0, 0, 100), (20, 49, 30), (20, 51, 30)]:
            with self.subTest(probs=probs):
                self.assertEqual(scoring.outlook_problems({'next_day': horizon(probs=probs)}), {})
        for probs in [(101, 0, 0), (100.01, 0, 0), (-0.01, 50, 50),
                      (True, 49, 50), (float('nan'), 50, 50), (20, 48.99, 30),
                      (20, 51.01, 30)]:
            with self.subTest(probs=probs):
                self.assertIn('next_day', scoring.outlook_problems({'next_day': horizon(probs=probs)}))


class GradingReliabilityTests(unittest.TestCase):
    def test_cut_points_are_inclusive_without_rounding_nearby_changes(self):
        cases = [(100, 99, 'base'), (100, 101, 'base'),
                 (123.45, 122.2155, 'base'), (123.45, 124.6845, 'base'),
                 (100, 98.99999, 'bear'), (100, 101.00001, 'bull'),
                 (100, 99.00001, 'base'), (100, 100.99999, 'base')]
        for start, finish, outcome in cases:
            with self.subTest(start=start, finish=finish):
                book = ledger()
                book.record('synthetic', MADE, REF, {'next_day': horizon()}, None, {}, {})
                done = book.resolve({REF: start, END: finish})
                self.assertEqual(len(done), 1)
                self.assertEqual(done[0]['outcome'], outcome)
                self.assertEqual(done[0]['brier'], scoring.brier(done[0]['probs'], outcome))
                frozen = deepcopy(book.items)
                self.assertEqual(book.resolve({REF: start, END: 200}), [])
                self.assertEqual(book.items, frozen)

    def test_history_and_live_grading_share_exact_boundaries(self):
        ndx, vix = {}, {}
        day = date(2025, 2, 3)
        for finish in [99, 101, 98.99999, 101.00001] * 10:
            ndx[day.isoformat()] = 100
            vix[day.isoformat()] = 17
            day = scoring.session_after(day)
            ndx[day.isoformat()] = finish
            day = scoring.session_after(day)
        changes = scoring.forward_changes(ndx, vix, 1)
        self.assertEqual(changes[0][2], -1.0)
        self.assertEqual(changes[1][2], 1.0)
        self.assertEqual(scoring.history_probs(ndx, vix, 17, 1, -1, 1),
                         {'bear': 25.0, 'base': 50.0, 'bull': 25.0, 'n': 40})

    def test_paired_comparison_uses_matching_rows_in_prompt_and_record(self):
        rows = [resolved(REF, END, 0.8, 0.5),
                resolved('2026-01-08', REF, 0.0, None),
                resolved('2026-01-10', END, 1.5, 0.1)]
        original = deepcopy(rows)
        board = scoring.scoreboard(rows)['next_day']
        self.assertEqual(board['n'], 2)
        self.assertEqual(board['n_paired'], 1)
        self.assertAlmostEqual(board['brier'], 0.4)
        self.assertAlmostEqual(board['brier_paired'], 0.8)
        self.assertAlmostEqual(board['brier_history'], 0.5)
        book = ledger(rows)
        self.assertEqual(book.summary()['by_horizon']['next_day']['n_paired'], 1)
        prompt = book.prompt_block()
        self.assertIn('n=2, your Brier 0.400 vs equal-odds 0.667', prompt)
        self.assertIn('paired n=1, your Brier 0.800 vs history 0.500', prompt)
        result = sitegen.render_record(rows)
        self.assertIn('<th>Paired n</th><th>Engine Brier (paired)</th><th>History Brier (paired)</th>', result)
        self.assertIn('<td class="n">1</td><td class="n">0.800</td><td class="n">0.500</td>', result)
        self.assertIn('worse than history', result)
        self.assertNotIn('beats history', result)
        self.assertIn('not counted: reference date was not a trading day', result)
        self.assertEqual(rows, original)

    def test_ties_zero_scores_and_unpaired_samples(self):
        for score in (0.0, 0.5):
            with self.subTest(score=score):
                rows = [resolved(REF, END, score, score)]
                board = scoring.scoreboard(rows)['next_day']
                self.assertEqual(board['n_paired'], 1)
                result = sitegen.render_record(rows)
                self.assertIn('ties history', result)
                self.assertNotIn('worse than history', result)
        rows = [resolved(REF, END, 0.4, None)]
        board = scoring.scoreboard(rows)['next_day']
        self.assertEqual(board['n_paired'], 0)
        self.assertIsNone(board['brier_paired'])
        self.assertIsNone(board['brier_history'])
        self.assertIn('paired n=0, history n/a', ledger(rows).prompt_block())
        result = sitegen.render_record(rows)
        self.assertIn('n/a', result)
        self.assertNotIn('worse than history', result)
        self.assertNotIn('beats history', result)
        self.assertIn('colspan="8"', sitegen.render_record([]))

    def test_distinct_paired_scores_remain_distinguishable_when_rounded(self):
        result = sitegen.render_record([resolved(REF, END, 0.4001, 0.4002)])
        self.assertIn('beats history', result)
        self.assertIn('>0.4001</td>', result)
        self.assertIn('>0.4002</td>', result)


if __name__ == '__main__':
    unittest.main()
