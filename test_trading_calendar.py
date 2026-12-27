import json
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

import scoring
import sitegen
import sources

NEW_YORK = ZoneInfo('America/New_York')
CLOSED = {  # full-day closures published by the New York Stock Exchange
    2024: '01-01 01-15 02-19 03-29 05-27 06-19 07-04 09-02 11-28 12-25',
    2025: '01-01 01-09 01-20 02-17 04-18 05-26 06-19 07-04 09-01 11-27 12-25',
    2026: '01-01 01-19 02-16 04-03 05-25 06-19 07-03 09-07 11-26 12-25',
    2027: '01-01 01-18 02-15 03-26 05-31 06-18 07-05 09-06 11-25 12-24',
    2028: '01-17 02-21 04-14 05-29 06-19 07-04 09-04 11-23 12-25',
}
OUTLOOK = {h: {'lower_pct': -1, 'upper_pct': 1, 'scenarios': [
    {'name': 'bear', 'prob': 20}, {'name': 'base', 'prob': 50}, {'name': 'bull', 'prob': 30}]} for h in scoring.HORIZONS}


def new_york(*parts):
    return datetime(*parts, tzinfo=NEW_YORK)


def utc(*parts):
    return new_york(*parts).astimezone(timezone.utc).isoformat()


def closes(first, last, skip=()):
    """{ISO date: close} for every weekday that is not in skip; the index gains one point a day from 100."""
    out, d = {}, date.fromisoformat(first)
    while d.isoformat() <= last:
        if d.weekday() < 5 and d.isoformat() not in skip:
            out[d.isoformat()] = 100.0 + len(out)
        d += timedelta(days=1)
    return out


class CalendarTests(unittest.TestCase):
    def test_matches_the_published_closures(self):
        for year, days in CLOSED.items():
            d, closed = date(year, 1, 1), []
            while d.year == year:
                if d.weekday() < 5 and not scoring.is_session(d):
                    closed.append(d.strftime('%m-%d'))
                d += timedelta(days=1)
            self.assertEqual(' '.join(closed), days, year)

    def test_last_completed_session_skips_holidays(self):
        for now, expected in ((new_york(2026, 11, 27, 8, 30), '2026-11-25'), (new_york(2026, 12, 28, 8, 30), '2026-12-24'),
                              (new_york(2027, 1, 4, 8, 30), '2026-12-31'), (new_york(2026, 12, 23, 8, 30), '2026-12-22'),
                              (new_york(2026, 12, 20, 12, 0), '2026-12-18')):
            self.assertEqual(scoring.last_completed_session(now), expected, now)

    def test_early_close_counts_from_thirteen_hundred(self):
        self.assertEqual(scoring.last_completed_session(new_york(2026, 12, 24, 13, 10)), '2026-12-23')
        self.assertEqual(scoring.last_completed_session(new_york(2026, 12, 24, 13, 20)), '2026-12-24')
        self.assertEqual(scoring.last_completed_session(new_york(2026, 12, 23, 13, 20)), '2026-12-22')

    def test_news_window_starts_at_the_last_real_close(self):
        for now, expected in ((new_york(2026, 12, 28, 8, 30), new_york(2026, 12, 24, 13)), (new_york(2026, 11, 27, 8, 30), new_york(2026, 11, 25, 16)),
                              (new_york(2026, 12, 22, 17, 0), new_york(2026, 12, 22, 16)), (new_york(2026, 12, 21, 8, 30), new_york(2026, 12, 18, 16))):
            self.assertEqual(sources.last_us_close(now), expected, now)


class LedgerTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / 'forecasts.json'
        self.ledger = scoring.Ledger(self.path)

    def record(self, brief, made, ref, outlook=OUTLOOK):
        return [x['horizon'] for x in self.ledger.record(brief, made, ref, outlook, None, {}, {})]

    def item(self, key):
        return next(x for x in self.ledger.items if x['id'] == key)

    def test_a_later_run_before_the_open_replaces_the_forecast(self):
        self.record('first', utc(2026, 1, 12, 8, 30), '2026-01-09')
        self.assertEqual(self.record('second', utc(2026, 1, 12, 9, 0), '2026-01-09'), list(scoring.HORIZONS))
        self.assertEqual({x['brief'] for x in self.ledger.items}, {'second'})

    def test_a_run_during_the_session_does_not_replace_the_forecast(self):
        self.record('before open', utc(2026, 1, 12, 8, 30), '2026-01-09')
        self.assertEqual(self.record('during session', utc(2026, 1, 12, 11, 0), '2026-01-09'), [])
        self.assertEqual({x['brief'] for x in self.ledger.items}, {'before open'})

    def test_a_first_run_during_the_session_is_still_recorded(self):
        self.assertEqual(self.record('during session', utc(2026, 1, 12, 11, 0), '2026-01-09'), list(scoring.HORIZONS))

    def test_nothing_is_recorded_after_the_first_session_closed(self):
        self.assertEqual(self.record('too late', utc(2026, 11, 27, 13, 5), '2026-11-25'), [])
        self.assertEqual(self.ledger.items, [])

    def test_inverted_cut_points_are_not_swapped(self):
        swapped = dict(OUTLOOK, next_day=dict(OUTLOOK['next_day'], lower_pct=1, upper_pct=-1))
        self.assertEqual(self.record('x', utc(2026, 1, 12, 8, 30), '2026-01-09', swapped), ['next_week', 'next_month'])

    def test_grades_on_the_calendar_date(self):
        self.record('x', utc(2026, 11, 25, 8, 30), '2026-11-24')
        history = closes('2026-11-20', '2026-12-02', skip=('2026-11-26',))
        self.assertEqual([x['horizon'] for x in self.ledger.resolve(history)], ['next_day', 'next_week'])
        self.assertEqual(self.item('2026-11-24|next_day')['end_date'], '2026-11-25')
        self.assertEqual(self.item('2026-11-24|next_week')['end_date'], '2026-12-02')
        self.assertEqual(self.item('2026-11-24|next_week')['change_pct'], round((107 / 102 - 1) * 100, 2))

    def test_a_missing_final_close_leaves_the_forecast_open(self):
        self.record('x', utc(2026, 1, 12, 8, 30), '2026-01-09')
        gap = closes('2026-01-05', '2026-01-14', skip=('2026-01-12',))
        self.assertEqual(self.ledger.resolve(gap), [])
        self.assertEqual(self.ledger.missing_closes(gap), ['2026-01-12'])
        self.assertEqual([x['horizon'] for x in self.ledger.resolve(closes('2026-01-05', '2026-01-14'))], ['next_day'])

    def test_a_missing_reference_close_leaves_the_forecast_open(self):
        self.record('x', utc(2026, 1, 12, 8, 30), '2026-01-09')
        self.assertEqual(self.ledger.resolve(closes('2026-01-05', '2026-01-14', skip=('2026-01-09',))), [])

    def test_a_close_that_is_not_published_yet_is_not_reported_missing(self):
        self.record('x', utc(2026, 1, 12, 8, 30), '2026-01-09')
        self.assertEqual(self.ledger.missing_closes(closes('2026-01-05', '2026-01-09')), [])

    def test_a_failed_save_keeps_the_previous_ledger(self):
        self.path.write_text('[]')
        self.record('x', utc(2026, 1, 12, 8, 30), '2026-01-09')
        with patch('os.replace', side_effect=OSError('disk full')), self.assertRaises(OSError):
            self.ledger.save()
        self.assertEqual(self.path.read_text(), '[]')
        self.assertEqual([f.name for f in self.path.parent.iterdir()], ['forecasts.json'])


def graded(ref, made, brier, history, horizon='next_day'):
    return {'id': '%s|%s' % (ref, horizon), 'brief': 'x', 'made_utc': made, 'horizon': horizon, 'sessions': scoring.HORIZONS[horizon],
            'ref_date': ref, 'lower_pct': -1.0, 'upper_pct': 1.0, 'probs': {'bear': 20, 'base': 50, 'bull': 30}, 'history_probs': None,
            'status': 'resolved', 'end_date': ref, 'change_pct': 0.1, 'outcome': 'base', 'brier': brier, 'brier_equal': 0.667,
            'brier_history': history}


class RecordPageTests(unittest.TestCase):
    HOLIDAY = graded('2026-11-26', utc(2026, 11, 27, 8, 30), 1.5, 0.1)
    TOO_LATE = graded('2026-11-25', utc(2026, 11, 27, 13, 29), 1.5, 0.1)
    GOOD = graded('2026-11-24', utc(2026, 11, 25, 8, 30), 0.4, 0.5)

    def summary(self, *items):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'forecasts.json'
            path.write_text(json.dumps(items))
            return scoring.Ledger(path).summary()

    def test_unfair_entries_do_not_count_in_the_averages(self):
        out = self.summary(self.HOLIDAY, self.TOO_LATE, self.GOOD)['by_horizon']['next_day']
        self.assertEqual((out['n'], out['brier'], out['brier_history']), (1, 0.4, 0.5))

    def test_unfair_entries_stay_visible_with_the_reason(self):
        page = sitegen.render_record([self.HOLIDAY, self.TOO_LATE, self.GOOD])
        self.assertIn('2 graded forecasts are not counted', page)
        self.assertIn('not counted: reference date was not a trading day', page)
        self.assertIn('not counted: made after the first session it covers had closed', page)
        self.assertIn('<td class="n">1</td><td class="n"><b>0.400</b>', page)

    def test_history_is_compared_on_the_same_forecasts(self):
        unpaired = graded('2026-11-23', utc(2026, 11, 24, 8, 30), 1.6, None)
        page = sitegen.render_record([self.GOOD, unpaired])
        self.assertIn('beats history', page)
        self.assertNotIn('worse than history', page)


if __name__ == '__main__':
    unittest.main()
