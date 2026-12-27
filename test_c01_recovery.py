"""Additional synthetic regressions for C01 independent review findings."""
import copy
import json
import unittest
from datetime import date, datetime, timedelta, timezone
from unittest.mock import patch

from engine_case import DAY, NOW, REF, EngineCase, engine, horizon
import discord
import minimal
import scoring
import sitegen

AFTER_OPEN = datetime(2026, 1, 12, 14, 31, tzinfo=timezone.utc)
AFTER_CLOSE = datetime(2026, 1, 12, 21, 5, tzinfo=timezone.utc)
CLOSES = [('2026-01-05', 96), ('2026-01-06', 97), ('2026-01-07', 98),
          ('2026-01-08', 99), (REF, 100)]


class BriefReliability(EngineCase):
    def narrative(self, **kw):
        return {'headline': 'Markets await data', **kw}

    def test_forecast_does_not_make_an_unsupported_narrative_publishable(self):
        for bad in ({'headline': '___'}, {'what_happened': {'invented': 'Stocks rose.'}}, {'driver_reason': '...'}):
            answer = dict(bad, outlook={'next_day': horizon()})
            self.answers(answer, answer)
            with self.assertRaises(RuntimeError):
                self.brief()
            self.assertEqual(list(engine.BRIEFS_DIR.iterdir()), [])
            self.assertEqual(self.ledger.items, [])

    def test_malformed_narrative_fields_are_removed_even_with_valid_forecast(self):
        answer = self.narrative(driver_reason='___', what_happened={'summary': '...', 'macro': 'Rates held.', 'invented': 'Not supported.'},
                                outlook={'next_day': horizon()})
        self.answers(answer, answer)
        made = self.brief()
        self.assertEqual(made['what_happened'], {'macro': 'Rates held.'})
        self.assertNotIn('driver_reason', made)
        self.assertEqual(set(made['field_problems']), {'driver_reason', 'what_happened.summary', 'what_happened.invented'})
        self.assertIn('next_day', made['outlook'])

    def test_omitted_unsourced_forecast_text_does_not_reappear(self):
        old = horizon()
        old['confidence_reason'] = 'VIX rose to 987.65.'
        old['scenarios'][0].update(text='Index rose to 987.65.', invalidation='Off at 987.65.')
        self.answers(self.narrative(outlook={'next_day': old, 'made_up_horizon': horizon()}),
                     self.narrative(outlook={'next_day': horizon()}))
        made = self.brief()
        self.assertNotIn('987.65', json.dumps(made))
        self.assertIn('made_up_horizon', made['outlook_problems'])
        self.assertEqual(made['number_flags'], [])

    def test_ledger_metadata_derived_from_actual_history(self):
        days = [(date(2025, 10, 1) + timedelta(days=i)).isoformat() for i in range(80)]
        ndx = {d: 100.0 + i % 3 for i, d in enumerate(days)}
        vix = {d: 16.0 for d in days}
        forged = dict(horizon(), probs_normalized={'bear': 1, 'base': 1, 'bull': 98},
                      history_probs={'bear': 1, 'base': 1, 'bull': 98, 'n': 999},
                      id='forged', brief='forged', horizon='forged', sessions=999, metric='forged')
        self.answers(self.narrative(outlook={'next_day': forged}))
        saved = self.brief(ndx=ndx, vix=vix, vix_now=16.0)['outlook']['next_day']
        self.assertEqual(saved['history_probs'], scoring.history_probs(ndx, vix, 16., 1, -1, 1))
        self.assertGreater(saved['history_probs']['n'], 0)
        self.assertEqual(saved['probs_normalized'], {'bear': 20, 'base': 50, 'bull': 30})
        self.assertFalse(set(saved) & {'id', 'brief', 'horizon', 'sessions', 'metric'})

    def test_preopen_narrative_only_rerun_cannot_orphan_existing_forecast(self):
        self.answers(self.narrative(outlook={'next_day': horizon()}), self.narrative())
        first = self.brief()
        path = engine.BRIEFS_DIR / (first['id'] + '.json')
        raw = path.read_bytes()
        rows = self.read(engine.LEDGER_FILE)
        second = self.brief()
        self.assertNotEqual(first['id'], second['id'])
        self.assertEqual(path.read_bytes(), raw)
        self.assertEqual(self.read(engine.LEDGER_FILE), rows)

    def test_rollover_reference_cannot_overwrite_earlier_daily_forecast(self):
        self.answers(self.narrative(outlook={'next_day': horizon()}),
                     self.narrative(outlook={'next_day': horizon(-2, 2)}))
        first = self.brief()
        path = engine.BRIEFS_DIR / (first['id'] + '.json')
        raw = path.read_bytes()
        second = self.brief(now=AFTER_CLOSE + timedelta(minutes=15))
        self.assertEqual(second['ref_date'], DAY)
        self.assertNotEqual(first['id'], second['id'])
        self.assertEqual(path.read_bytes(), raw)
        rows = self.read(engine.LEDGER_FILE)
        self.assertEqual({x['brief'] for x in rows}, {first['id'], second['id']})

    def test_scheduled_correction_crosses_open_and_posts_actual_new_narrative(self):
        self.answers(self.narrative(outlook={'next_day': horizon()}))
        first = self.brief()
        path = engine.BRIEFS_DIR / (first['id'] + '.json')
        raw, rows = path.read_bytes(), self.read(engine.LEDGER_FILE)
        reply = {'headline': 'New macro release', 'outlook': {'next_day': horizon(-2, 2)}}
        queue = [dict(reply, watch_list='wrong'), dict(reply, watch_list=['Rates'])]
        def serve(messages):
            item = queue.pop(0)
            if not queue:
                engine.datetime.now.return_value = AFTER_OPEN
            return item, json.dumps(item), {}
        self.enter(patch.object(engine, 'call_claude', side_effect=serve))
        self.scheduled_run()
        self.discord.post.assert_called_once()
        posted = self.discord.post.call_args.args[0]
        self.assertEqual(posted['headline'], reply['headline'])
        self.assertEqual(posted['outlook'], {})
        self.assertNotEqual(posted['id'], first['id'])
        self.assertEqual(path.read_bytes(), raw)
        self.assertEqual(self.read(engine.LEDGER_FILE), rows)

    def test_scheduled_correction_crosses_close_even_for_a_new_horizon(self):
        self.answers(self.narrative(outlook={'next_day': horizon()}))
        first = self.brief()
        path = engine.BRIEFS_DIR / (first['id'] + '.json')
        raw, rows = path.read_bytes(), self.read(engine.LEDGER_FILE)
        reply = {'headline': 'New macro release', 'outlook': {'next_week': horizon(-2, 2)}}
        queue = [dict(reply, watch_list='wrong'), dict(reply, watch_list=['Rates'])]
        def serve(messages):
            item = queue.pop(0)
            if not queue:
                engine.datetime.now.return_value = AFTER_CLOSE
            return item, json.dumps(item), {}
        self.enter(patch.object(engine, 'call_claude', side_effect=serve))
        self.scheduled_run()
        self.discord.post.assert_called_once()
        posted = self.discord.post.call_args.args[0]
        self.assertEqual(posted['outlook'], {})
        self.assertIn('closed', posted['outlook_problems']['next_week'])
        self.assertEqual(path.read_bytes(), raw)
        self.assertEqual(self.read(engine.LEDGER_FILE), rows)

    def test_suffixed_daily_briefs_are_buildable_and_latest_is_selected(self):
        self.answers(self.narrative(outlook={'next_day': horizon()}),
                     {'headline': 'Later narrative only'})
        first = self.brief()
        later = self.brief(now=AFTER_OPEN)
        self.assertNotEqual(first['id'], later['id'])
        output = self.root / 'rendered'
        self.assertEqual(sitegen.build(engine.DATA, output), 2)
        latest = (output / 'index.html').read_text()
        self.assertIn('Later narrative only', latest)
        self.assertNotIn('Outlook fan', latest)
        for item in (first, later):
            self.assertTrue((output / 'b' / (item['id'] + '.html')).exists())
        self.assertIn(first['id'], (output / 'archive.html').read_text())

    def test_manual_comparison_is_not_a_new_graded_forecast(self):
        days = [(date(2025, 10, 1) + timedelta(days=i)).isoformat() for i in range(80)]
        ndx = {d: 100.0 + i % 3 for i, d in enumerate(days)}
        vix = {d: 16.0 for d in days}
        self.answers(self.narrative(outlook={'next_day': horizon()}),
                     self.narrative(outlook={'next_day': horizon(-2, 2, (10, 20, 70))}))
        first = self.brief(ndx=ndx, vix=vix, vix_now=16.)
        later = self.brief('manual', AFTER_OPEN, ndx, vix, 16.)
        comparison = later.get('outlook', {}).get('next_day', {})
        self.assertTrue(comparison.get('reference_only'))
        self.assertEqual(comparison['source_brief'], first['id'])
        self.assertEqual(comparison['probs_normalized'], {'bear': 20, 'base': 50, 'bull': 30})
        self.assertEqual(comparison['lower_pct'], -1)
        self.assertIn('historical comparison only', minimal.render(later))
        self.assertNotIn('Outlook fan', minimal.render(later, {'ndx_recent': CLOSES}))
        self.assertNotIn('confidence', json.dumps(discord.card(later)))
        self.assertEqual(len(self.read(engine.LEDGER_FILE)), 1)


class ArchiveReliability(unittest.TestCase):
    def ledger(self, rows):
        with patch.object(scoring.Path, 'exists', return_value=False):
            book = scoring.Ledger('synthetic-unused')
        book.items = copy.deepcopy(rows)
        return book

    def row(self, ref=REF, score=.5, history=.5):
        return {'id': ref+'|next_day', 'ref_date': ref, 'end_date': DAY,
                'status': 'resolved', 'horizon': 'next_day', 'sessions': 1,
                'lower_pct': -1, 'upper_pct': 1, 'change_pct': 0.0, 'outcome': 'base',
                'probs': {'bear': 20, 'base': 50, 'bull': 30},
                'brier': score, 'brier_equal': .6667, 'brier_history': history}

    def test_precise_means_that_round_to_same_binary_float_are_distinguished(self):
        rows = [self.row('2026-01-08', .5, .5), self.row(REF, .5000000000000001, .5)]
        self.assertIn('worse than history', sitegen.render_record(rows))
        r = scoring.scoreboard(rows)['next_day']
        self.assertEqual(r.get('paired_verdict'), 'worse than history')
        self.assertNotEqual(*r['paired_display'])
        self.assertNotIn('ties history', sitegen.render_record(rows))
        self.assertIn('0.50000000000000005', self.ledger(rows).prompt_block())

    def test_legacy_score_only_rows_and_invalid_full_rows_are_consistent(self):
        old = self.row()
        for k in ('lower_pct', 'upper_pct', 'sessions', 'probs', 'change_pct'):
            old.pop(k)
        invalid = self.row('2026-01-08')
        invalid['probs'] = {'bear': 40, 'base': 50, 'bull': 30}
        rows = [old, invalid]
        before = copy.deepcopy(rows)
        board = scoring.scoreboard(rows)['next_day']
        summary = self.ledger(rows).summary()
        self.assertEqual(board['n'], 1)
        self.assertEqual(summary['resolved'], 1)
        self.assertEqual(summary['not_gradable'], 1)
        self.assertIn('legacy stored Brier', self.ledger(rows).prompt_block())
        page = sitegen.render_record(rows)
        self.assertIn('Legacy recorded scores', page)
        self.assertIn('invalid probabilities', page)
        self.assertEqual(rows, before)

    def test_invalid_archive_is_not_silently_removed_by_an_early_rerun(self):
        row = dict(self.row(), status='open', lower_pct=5, upper_pct=1)
        book = self.ledger([row])
        added = book.record('new', NOW.isoformat(), REF, {'next_day': horizon()}, None, {}, {})
        self.assertEqual(added, [])
        self.assertEqual(book.items, [row])

    def test_discord_uses_same_distributions_as_website(self):
        o = dict(horizon(), probs_normalized={'Bear': 40, 'Base': 50, 'Bull': 30},
                 history_probs={'bear': 80, 'base': 70, 'bull': -50})
        b = {'headline': 'Rates held.', 'made_utc': NOW.isoformat(), 'ref_date': REF,
             'outlook': {'next_day': o}}
        text = json.dumps(discord.card(b))
        self.assertIn('20%', text)
        self.assertNotIn('history 80', text)
        self.assertIn('Bear 20%, base 50%, bull 30%', minimal.outlook_html(b))
        o['probs_normalized'] = {'Bear': 17, 'Base': 52, 'Bull': 31}
        text = json.dumps(discord.card(b))
        self.assertIn('17%', text)
        self.assertIn('52%', text)
        self.assertIn('31%', text)

    def test_cut_only_legacy_chart_does_not_create_new_fan(self):
        cut = {'lower_pct': -1, 'upper_pct': 1}
        b = {'headline': 'Rates held.', 'made_utc': NOW.isoformat(), 'ref_date': REF, 'outlook': {'next_day': cut}}
        self.assertIn('next session', minimal.chart(CLOSES, b['outlook'], ''))
        self.assertNotIn('Outlook fan', minimal.render(b, {'ndx_recent': CLOSES}))
        self.assertIn('not gradable', minimal.render(b))
