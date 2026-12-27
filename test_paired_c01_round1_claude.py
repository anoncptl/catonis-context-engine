"""Regression tests: what may be saved, posted and recorded from a model answer. Synthetic data, no network."""
import json
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import context_engine as engine
from engine_case import DAY, NOW, EngineCase, horizon

CALM = 'Stocks were calm.'


class BriefValidationTest(EngineCase):
    def saved_briefs(self):
        return sorted(p.name for p in engine.BRIEFS_DIR.glob('*.json'))

    def ai_status(self):
        return self.read(engine.DATA / 'latest_status.json')['status']['ai']

    def answer_arriving_at(self, moment, reply):
        """The model's reply, with the clock showing `moment` once it has arrived."""
        def call(messages):
            engine.datetime.now.return_value = moment
            return reply, json.dumps(reply), {}
        return self.enter(patch.object(engine, 'call_claude', side_effect=call))

    # ---------- minimum usable brief ----------
    def test_empty_answer_is_not_saved_or_posted_and_stays_retryable(self):
        self.answers({}, {})
        self.scheduled_run()
        self.assertEqual(self.saved_briefs(), [])
        self.discord.post.assert_not_called()
        self.assertNotIn('daily', self.read(engine.RUNS_FILE)['done'])
        self.assertFalse(self.ai_status()['ok'])

    def test_answers_without_content_are_rejected_before_anything_is_written(self):
        for reply in ({}, [], {'headline': '   '}, {'headline': '...', 'what_happened': {'summary': '...'}},
                      {'outlook': {'next_day': horizon(1.0, -1.0)}}):
            with self.subTest(reply=reply):
                self.answers(reply, reply)
                with self.assertRaises(RuntimeError):
                    self.brief()
                self.assertEqual(self.saved_briefs(), [])
                self.assertFalse(engine.MEMORY_FILE.exists())
                self.assertEqual(self.ledger.items, [])

    def test_unusable_answer_gets_one_correction(self):
        calls = self.answers({}, {'headline': CALM})
        made = self.brief()
        self.assertEqual(calls.call_count, 2)
        self.assertEqual(made['headline'], CALM)
        self.assertEqual(self.read(engine.BRIEFS_DIR / ('%s-daily.json' % DAY))['headline'], CALM)

    def test_narrative_only_brief_is_saved_and_posted(self):
        for reply in ({'headline': CALM}, {'what_happened': {'summary': CALM}}):
            with self.subTest(reply=reply):
                engine.RUNS_FILE.unlink(missing_ok=True)
                self.discord.post.reset_mock()
                self.answers(reply)
                self.scheduled_run()
                self.assertEqual(self.saved_briefs(), ['%s-daily.json' % DAY])
                self.discord.post.assert_called_once()
                self.assertEqual(self.read(engine.RUNS_FILE)['done'], {'daily': DAY})

    def test_correction_cannot_remove_the_narrative(self):
        self.answers({'headline': CALM, 'outlook': {'next_day': horizon(1.0, -1.0)}}, {})
        made = self.brief()
        self.assertEqual(made['headline'], CALM)
        self.assertEqual(made['outlook'], {})
        self.assertIn('next_day', made['outlook_problems'])

    # ---------- reserved metadata and malformed fields ----------
    def test_model_cannot_supply_engine_metadata(self):
        self.answers({'headline': CALM, 'outlook': {'next_day': horizon()}, 'id': 'forged',
                      'outlook_problems': 'none', 'field_problems': ['none']})
        self.scheduled_run()
        saved = self.read(engine.BRIEFS_DIR / ('%s-daily.json' % DAY))
        self.assertEqual(saved['id'], '%s-daily' % DAY)
        self.assertNotIn('outlook_problems', saved)
        self.assertNotIn('field_problems', saved)
        self.assertTrue(self.ai_status()['ok'])
        self.discord.post.assert_called_once()
        self.assertEqual(self.read(engine.RUNS_FILE)['done'], {'daily': DAY})

    def test_malformed_fields_are_left_out_and_memory_survives(self):
        engine.MEMORY_FILE.write_text(json.dumps({'running_thesis': 'Old thesis.', 'open_questions': ['Old question?'],
                                                  'themes': {'rates': 'steady'}}))
        reply = {'headline': CALM, 'what_happened': 'a string instead of an object',
                 'memory_update': {'running_thesis': 'New thesis.', 'open_questions': None, 'themes': ['x']}}
        self.answers(reply, reply)
        made = self.brief()
        self.assertNotIn('what_happened', made)
        self.assertEqual(set(made['field_problems']), {'what_happened', 'memory_update.themes'})
        self.assertEqual(self.read(engine.MEMORY_FILE), {'running_thesis': 'New thesis.', 'open_questions': ['Old question?'],
                                                         'themes': {'rates': 'steady'}})
        # the next run reads the saved brief back into its prompt
        self.assertIsNone(engine.recent_briefs(1)[0]['summary'])

    # ---------- corrections ----------
    def test_correction_keeps_the_numbers_of_valid_forecasts(self):
        valid = dict(horizon(-1.0, 1.0, (20, 50, 30)), confidence='low', confidence_reason='Thin data.')
        moved = dict(horizon(-3.0, 3.0, (5, 90, 5)), confidence='high')
        for scenario in moved['scenarios']:
            scenario['text'] = 'Reworded.'
        self.answers({'headline': CALM, 'outlook': {'next_day': valid, 'next_week': horizon(2.0, -2.0)}},
                     {'headline': CALM, 'outlook': {'next_day': moved, 'next_week': horizon(-2.0, 2.0)}})
        made = self.brief()
        day = made['outlook']['next_day']
        self.assertEqual((day['lower_pct'], day['upper_pct']), (-1.0, 1.0))
        self.assertEqual([s['prob'] for s in day['scenarios']], [20, 50, 30])
        self.assertEqual(day['confidence'].lower(), 'low')
        self.assertEqual(day['confidence_reason'], 'Thin data.')
        self.assertEqual({s['text'] for s in day['scenarios']}, {'Reworded.'})
        recorded = {x['horizon']: x for x in self.ledger.items}
        self.assertEqual((recorded['next_day']['lower_pct'], recorded['next_day']['upper_pct']), (-1.0, 1.0))
        self.assertEqual(recorded['next_day']['probs'], {'bear': 20.0, 'base': 50.0, 'bull': 30.0})
        self.assertEqual((recorded['next_week']['lower_pct'], recorded['next_week']['upper_pct']), (-2.0, 2.0))

    # ---------- eligibility at issuance ----------
    def test_answer_arriving_after_the_open_cannot_replace_a_forecast(self):
        self.answers({'headline': CALM, 'outlook': {'next_day': horizon(-1.0, 1.0)}})
        self.brief()
        opened = NOW + timedelta(minutes=45)  # 09:45 in New York; the run itself starts at 09:00
        self.answer_arriving_at(opened, {'headline': CALM, 'outlook': {'next_day': horizon(-2.0, 2.0)}})
        made = self.brief()
        self.assertEqual(len(self.ledger.items), 1)
        self.assertEqual(self.ledger.items[0]['lower_pct'], -1.0)
        self.assertEqual(self.ledger.items[0]['made_utc'], NOW.isoformat())
        self.assertEqual(made['made_utc'], opened.isoformat())

    def test_answer_arriving_after_the_close_issues_no_forecast(self):
        start = datetime(2026, 1, 12, 20, 55, tzinfo=timezone.utc)  # 15:55 in New York
        closed = start + timedelta(minutes=10)
        self.answer_arriving_at(closed, {'headline': CALM, 'outlook': {'next_day': horizon(), 'next_week': horizon()}})
        made = self.brief(slot='manual', now=start)
        self.assertEqual(self.ledger.items, [])
        self.assertEqual(made['headline'], CALM)
        self.assertEqual(made['outlook'], {})
        self.assertEqual(set(made['outlook_problems']), {'next_day', 'next_week'})
        self.assertIn('closed', made['outlook_problems']['next_day'])
        self.assertEqual(made['made_utc'], closed.isoformat())


if __name__ == '__main__':
    unittest.main()
