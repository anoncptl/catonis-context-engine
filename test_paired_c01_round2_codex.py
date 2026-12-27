import copy
import json
import unittest
from unittest.mock import patch

import minimal
import scoring
import sitegen


REF = '2026-01-09'
MADE = '2026-01-12T14:00:00+00:00'
CLOSES = [('2026-01-05', 96), ('2026-01-06', 97), ('2026-01-07', 98),
          ('2026-01-08', 99), (REF, 100), ('2026-01-12', 777)]


def horizon(probs=(20, 50, 30)):
    return {'lower_pct': -1, 'upper_pct': 1, 'confidence_reason': 'Breadth remains mixed.',
            'scenarios': [{'name': name, 'prob': p, 'text': text, 'invalidation': 'If breadth changes.'}
                          for name, p, text in zip((' BeAr ', ' BASE ', 'BuLL '), probs,
                                                   ('Weak breadth', 'Range holds', 'Strong breadth'))]}


def brief(o):
    return {'id': 'synthetic', 'ref_date': REF, 'made_utc': MADE,
            'headline': 'Markets await new data', 'what_happened': {'summary': 'Breadth was mixed.'},
            'outlook': {'next_day': o}}


def record(ref=REF, score=0.38, history=0.375):
    end = {'2026-01-07': '2026-01-08', '2026-01-08': REF, REF: '2026-01-12'}[ref]
    return {'id': ref + '|next_day', 'brief': 'synthetic', 'horizon': 'next_day', 'sessions': 1,
            'ref_date': ref, 'made_utc': ref + 'T22:00:00+00:00', 'end_date': end,
            'lower_pct': -1, 'upper_pct': 1, 'probs': {'bear': 20, 'base': 50, 'bull': 30},
            'history_probs': {'bear': 25, 'base': 50, 'bull': 25, 'n': 40},
            'status': 'resolved', 'outcome': 'base', 'change_pct': 0.0,
            'brier': score, 'brier_equal': 0.6667, 'brier_history': history}


class ForecastFollowup(unittest.TestCase):
    def public(self, fn, *args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except Exception as exc:
            self.fail('%s raised %s: %s' % (fn.__qualname__, type(exc).__name__, exc))

    def ledger(self, *rows):
        with patch.object(scoring, 'Path') as path:
            path.return_value.exists.return_value = False
            ledger = self.public(scoring.Ledger, 'synthetic-forecasts.json')
        ledger.items = list(rows)
        return ledger

    def test_exact_decimal_boundaries_and_outside_values(self):
        for good, bad in (((64.1, 33.3, 1.6), (64.1, 33.3, 1.59)),
                          ((64.4, 33.2, 3.4), (64.4, 33.2, 3.41))):
            with self.subTest(good=good):
                valid = {'next_day': horizon(good)}
                invalid = {'next_day': horizon(bad)}
                self.assertEqual(self.public(scoring.outlook_problems, valid), {})
                self.assertIn('next_day', self.public(scoring.outlook_problems, invalid))
                ledger = self.ledger()
                added = self.public(ledger.record, 'first', MADE, REF, valid, None, {}, {})
                self.assertEqual(len(added), 1)
                before = copy.deepcopy(ledger.items)
                self.assertEqual(self.public(ledger.record, 'bad', MADE, REF, invalid, None, {}, {}), [])
                self.assertEqual(ledger.items, before)

    def test_decimal_validation_preserves_small_excess_and_rejects_bad_types(self):
        for value in (1e-100, True, '0', float('nan'), float('inf'), 10 ** 400):
            with self.subTest(value=value):
                problems = self.public(scoring.outlook_problems, {'next_day': horizon((100, 1, value))})
                self.assertIn('next_day', problems)

    def test_chart_omission_is_distinct_from_missing_brief_reference(self):
        b = brief(horizon())
        outlook = b['outlook']
        legacy = self.public(minimal.chart, CLOSES, outlook, '')
        self.assertIn('class="zu"', legacy)
        anchored = self.public(minimal.chart, CLOSES, outlook, '', ref_date=REF)
        self.assertIn('bear below 99, bull above 101', anchored)
        self.assertNotIn('777', anchored)
        fan = self.public(minimal.fan, CLOSES, outlook, {}, REF)
        self.assertIn('Measured from the 2026-01-09 close of 100', fan)
        self.assertNotIn('777', fan)
        for ref in (None, '', '2026-01-10'):
            with self.subTest(ref=ref):
                b['ref_date'] = ref
                page = self.public(minimal.render, b, {'ndx_recent': CLOSES})
                self.assertNotIn('Outlook fan', page)
                self.assertEqual(self.public(minimal.fan, CLOSES, outlook, {}, ref), '')
                self.assertEqual(self.public(minimal.chart, CLOSES, outlook, '', ref_date=ref), '')
        b.pop('ref_date')
        self.assertNotIn('Outlook fan', self.public(minimal.render, b, {'ndx_recent': CLOSES}))

    def test_matched_means_retain_precision_in_prompt_and_record(self):
        rows = [record('2026-01-07', 0.2001, 0.2002), record('2026-01-08', 0.2002, 0.2002),
                record(REF, 1.75, None)]
        prompt = self.public(self.ledger(*rows).prompt_block)
        page = self.public(sitegen.render_record, rows)
        self.assertRegex(prompt, r'paired n=2, your Brier 0\.200150* vs history 0\.20020*')
        self.assertRegex(page, r'>2</td><td class="n">0\.200150*</td><td class="n">0\.20020*</td>')
        self.assertIn('beats history', page)
        self.assertNotIn('ties history', page)
        self.assertIn('next_day: n=3', prompt)

    def test_close_unequal_means_and_true_decimal_ties(self):
        for engine, hist, verdict in ((0.4, 0.4000000000001, 'beats history'),
                                      (0.4000000000001, 0.4, 'worse than history')):
            with self.subTest(verdict=verdict):
                rows = [record(REF, engine, hist)]
                page = self.public(sitegen.render_record, rows)
                prompt = self.public(self.ledger(*rows).prompt_block)
                self.assertIn(verdict, page)
                self.assertNotIn('ties history', page)
                self.assertIn('0.4000000000001', page)
                self.assertIn('0.4000000000001', prompt)
        tied = [record('2026-01-07', 0.1, 0.15), record('2026-01-08', 0.2, 0.15)]
        self.assertIn('ties history', self.public(sitegen.render_record, tied))

    def test_malformed_normalized_maps_fall_back_as_a_whole(self):
        for bad in ('broken', True, None, -1, 101, [], {'x': 1}, float('nan'), float('inf'), 10 ** 400):
            with self.subTest(bad=bad):
                o = horizon()
                o['probs_normalized'] = {' BEAR ': bad, 'Base': 40, 'bull': 30}
                o['history_probs'] = {'Bear': bad, 'base': 50, 'bull': 25, 'n': 80}
                b = brief(o)
                before = json.dumps(b, sort_keys=True)
                page = self.public(minimal.render, b, {'ndx_recent': CLOSES})
                full = self.public(sitegen.render_brief, b)
                chart = self.public(minimal.chart, CLOSES, b['outlook'], '', REF)
                self.assertIn('aria-label="Bear 20%, base 50%, bull 30%"', page)
                self.assertIn('>20%</text>', page)
                self.assertIn('>20%</text>', chart)
                self.assertIn('width:20%', full)
                self.assertIn('width:50%', full)
                self.assertNotIn('class="hist"', page)
                self.assertNotIn('<u style="left:', full)
                self.assertEqual(json.dumps(b, sort_keys=True), before)

    def test_unusable_distributions_keep_text_without_fabricated_odds(self):
        o = horizon((None, 50, 30))
        o['probs_normalized'] = {'bear': 40, 'base': 50, 'bull': 30}
        b = brief(o)
        before = copy.deepcopy(b)
        page = self.public(minimal.render, b, {'ndx_recent': CLOSES})
        full = self.public(sitegen.render_brief, b)
        for html in (page, full):
            self.assertIn('not gradable', html)
            self.assertIn('Weak breadth', html)
            self.assertNotIn('graded automatically', html)
        self.assertNotIn('Outlook fan', page)
        self.assertNotIn('class="strip"', page)
        self.assertNotIn('class="bar"', full)
        self.assertEqual(b, before)

    def test_archived_bad_cuts_are_visible_and_valid_siblings_survive(self):
        for lo, up in ((1, 1), (2, -1), (-1, None), (False, 1), ('-1', 1),
                       (float('nan'), 1), (-1, float('inf')), (-1, 10 ** 400)):
            with self.subTest(lo=lo, up=up):
                o = horizon()
                o.update(lower_pct=lo, upper_pct=up)
                b = brief(o)
                b['outlook']['next_week'] = horizon((25, 45, 30))
                before = json.dumps(b, sort_keys=True)
                page = self.public(minimal.render, b, {'ndx_recent': CLOSES})
                full = self.public(sitegen.render_brief, b)
                for html in (page, full):
                    self.assertIn('not gradable', html)
                    self.assertIn('invalid cut points', html)
                    self.assertIn('Weak breadth', html)
                    self.assertIn('Breadth remains mixed.', html)
                self.assertIn('Bear 25%, base 45%, bull 30%', page)
                self.assertIn('Next 5 sessions', full)
                self.assertNotIn('Scenarios · graded automatically', full)
                self.assertEqual(json.dumps(b, sort_keys=True), before)

    def test_invalid_ledger_cuts_remain_archived_and_ungraded(self):
        for lo, up in ((1, 1), (-1, None), (True, 2), (float('nan'), 1), (-1, float('inf'))):
            with self.subTest(lo=lo, up=up):
                pending = record()
                pending.update(status='open', lower_pct=lo, upper_pct=up)
                invalid = record('2026-01-08', 0.9, 0.1)
                invalid.update(lower_pct=lo, upper_pct=up)
                valid = record('2026-01-07', 0.2, 0.3)
                ledger = self.ledger(pending, invalid, valid)
                before = json.dumps(ledger.items, sort_keys=True)
                page = self.public(sitegen.render_record, ledger.items)
                self.assertIn('not gradable', page)
                self.assertIn('invalid cut points', page)
                self.assertIn(pending['id'], page)
                self.assertIn(invalid['id'], page)
                self.assertIn('beats history', page)
                self.assertEqual(self.public(ledger.resolve, {REF: 100, '2026-01-12': 100}), [])
                summary = self.public(ledger.summary)
                self.assertEqual(summary.get('resolved'), 1)
                self.assertEqual(summary.get('open'), 0)
                self.assertIn('not gradable', self.public(ledger.prompt_block))
                board = self.public(scoring.scoreboard, ledger.items)
                self.assertEqual(board.get('next_day', {}).get('n'), 1)
                self.assertEqual(json.dumps(ledger.items, sort_keys=True), before)

    def test_canonical_identifiers_across_scores_charts_and_archive(self):
        o = horizon()
        o['scenarios'].reverse()
        o['probs_normalized'] = {' BEAR ': 17, 'bASe ': 52, ' BULL': 31}
        o['history_probs'] = {' BEAR ': 24, 'bASe ': 50, ' BULL': 26, 'n': 40}
        b = brief(o)
        before = copy.deepcopy(b)
        self.assertEqual(self.public(scoring.outlook_problems, b['outlook']), {})
        self.assertEqual(self.public(scoring.normalize, o['scenarios']), {'bear': 20, 'base': 50, 'bull': 30})
        page = self.public(minimal.render, b, {'ndx_recent': CLOSES})
        chart = self.public(minimal.chart, CLOSES, b['outlook'], '', REF)
        full = self.public(sitegen.render_brief, b)
        self.assertIn('Bear 17%, base 52%, bull 31%', page)
        self.assertIn('History 24%, 50%, 26%', page)
        self.assertIn('>17%</text>', page)
        self.assertIn('>31%</text>', chart)
        self.assertIn('width:17%', full)
        self.assertIn('left:24%', full)
        self.assertLess(full.find('Weak breadth'), full.find('Strong breadth'))
        self.assertEqual(b, before)
        row = record()
        row['status'] = 'open'
        row['probs'] = {' BEAR ': 20, 'bASe ': 50, ' BULL': 30}
        row['history_probs'] = {' BeAr ': 25, 'base ': 50, 'BULL ': 25, 'n': 80}
        ledger = self.ledger(row)
        archived = copy.deepcopy(row)
        open_page = self.public(sitegen.render_record, ledger.items)
        self.assertIn('20 / 50 / 30', open_page)
        self.assertIn('25 / 50 / 25', open_page)
        self.assertEqual(row, archived)
        self.assertEqual(self.public(scoring.brier, row['probs'], ' BASE '), 0.38)
        done = self.public(ledger.resolve, {REF: 100, '2026-01-12': 100})
        self.assertEqual(len(done), 1)
        self.assertEqual(row.get('brier'), 0.38)
        self.assertEqual(row.get('brier_history'), 0.375)
        self.assertEqual(row['probs'], archived['probs'])
        self.assertEqual(row['history_probs'], archived['history_probs'])
        row['outcome'] = ' BaSe '
        resolved = copy.deepcopy(row)
        board = self.public(scoring.scoreboard, ledger.items)
        self.assertEqual(board.get('next_day', {}).get('top_pick_right'), 1)
        self.assertIn('-> base, Brier', self.public(ledger.prompt_block))
        self.assertIn('>base</td>', self.public(sitegen.render_record, ledger.items))
        self.assertEqual(row, resolved)

    def test_malformed_outlook_does_not_hide_narrative(self):
        for value in (['bad'], 'bad', 7, True, {'next_day': ['bad']}):
            with self.subTest(value=value):
                b = brief(horizon())
                b['outlook'] = value
                for html in (self.public(minimal.render, b, {'ndx_recent': CLOSES}),
                             self.public(sitegen.render_brief, b)):
                    self.assertIn('Markets await new data', html)
                    self.assertNotIn('Outlook fan', html)
                    self.assertNotIn('graded automatically', html)


if __name__ == '__main__':
    unittest.main()
