"""Narrative, correction, issuance-time and Discord regressions. Synthetic data only, no network."""
import json
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from engine_case import DAY, NOW, EngineCase, horizon
import context_engine as engine
import discord

AFTER_OPEN = datetime(2026, 1, 12, 14, 31, tzinfo=timezone.utc)  # 09:31 in New York
AFTER_CLOSE = datetime(2026, 1, 12, 21, 5, tzinfo=timezone.utc)  # 16:05 in New York


def attempt(case, call, *args, **kwargs):
    """Call it and turn an unexpected exception into an assertion failure."""
    try:
        return call(*args, **kwargs)
    except Exception as error:
        case.fail('%s raised %r' % (getattr(call, '__name__', call), error))


def worded(tag, probs=(20, 50, 30)):
    """A valid forecast whose texts all start with the tag."""
    forecast = horizon(probs=probs)
    for s in forecast['scenarios']:
        s.update(text='%s %s text.' % (tag, s['name']), invalidation='%s %s invalidation.' % (tag, s['name']))
    return dict(forecast, confidence='low', confidence_reason='%s reason.' % tag)


class NarrativeTests(EngineCase):
    def saved(self):
        return list(engine.BRIEFS_DIR.glob('*.json'))

    def test_text_without_words_or_in_unknown_fields_is_not_a_brief(self):
        for answer in ({'headline': '___'}, {'headline': '_-_ ...'}, {'driver_reason': '__'},
                       {'what_happened': {'summary': '___'}}, {'what_happened': {'invented': 'Stocks rose.'}}):
            with self.subTest(answer=answer):
                self.answers(answer, answer)
                with self.assertRaises(RuntimeError):
                    self.brief()
                self.assertEqual(self.saved(), [])
        # one supported field with words is still enough
        self.answers({'what_happened': {'macro': 'Yields fell.'}})
        made = attempt(self, self.brief)
        self.assertEqual(made['what_happened'], {'macro': 'Yields fell.'})
        self.assertEqual(made['outlook'], {})
        self.assertEqual(len(self.saved()), 1)

    def test_a_brief_without_words_is_not_posted(self):
        self.answers({'headline': '___'}, {'headline': '___'})
        attempt(self, self.scheduled_run)
        self.discord.post.assert_not_called()
        self.assertEqual(self.saved(), [])


class CorrectionTests(EngineCase):
    def test_forecast_metadata_from_the_model_is_never_saved(self):
        forged = dict(horizon(), probs_normalized={'bear': 1.0, 'base': 1.0, 'bull': 98.0},
                      history_probs={'bear': 1.0, 'base': 1.0, 'bull': 98.0}, status='resolved', outcome='bull', brier=0.0)
        self.answers({'headline': 'Stocks rose', 'outlook': {'next_day': forged}})
        saved = attempt(self, self.brief)['outlook'].get('next_day', {})
        self.assertEqual(saved.get('probs_normalized'), {'bear': 20.0, 'base': 50.0, 'bull': 30.0})
        self.assertIsNone(saved.get('history_probs'))
        for field in ('status', 'outcome', 'brier'):
            self.assertNotIn(field, saved)

    def test_unusable_replacements_do_not_displace_valid_forecast_text(self):
        for bad in (None, 5, ['Stocks'], {'note': 'Stocks'}, '', '___'):
            with self.subTest(bad=bad):
                broken = worded('Second')
                broken['confidence_reason'] = bad
                broken['scenarios'][0].update(text=bad, invalidation=bad)
                self.answers({'headline': 'Stocks rose', 'watch_list': 'wrong type', 'outlook': {'next_day': worded('First')}},
                             {'headline': 'Stocks rose', 'watch_list': ['Yields'], 'outlook': {'next_day': broken}})
                made = attempt(self, self.brief)
                saved = made['outlook'].get('next_day') or {}
                bear, base = (saved.get('scenarios') or [{}, {}])[:2]
                self.assertEqual([saved.get('confidence_reason'), bear.get('text'), bear.get('invalidation')],
                                 ['First reason.', 'First bear text.', 'First bear invalidation.'])
                self.assertEqual(base.get('text'), 'Second base text.')  # a usable rewording is still accepted
                self.assertEqual(made.get('watch_list'), ['Yields'])
                self.assertNotIn('field_problems', made)

    def test_a_correction_keeps_valid_fields_and_the_reasons_for_omissions(self):
        self.answers({'headline': 'Stocks rose', 'fan_reason': 'Volatility is calm.', 'watch_list': ['Yields'],
                      'what_happened': {'summary': 'Stocks rose.', 'macro': 'Yields fell.'}, 'scheduled_events': 'wrong type',
                      'outlook': {'next_day': horizon(), 'next_week': horizon(lower=2, upper=1)}},
                     {'headline': 'Stocks rose again', 'what_happened': {'summary': 'Stocks rose again.'},
                      'watch_list': 'wrong type', 'outlook': {'next_day': horizon()}})
        made = attempt(self, self.brief)
        self.assertEqual(made.get('headline'), 'Stocks rose again')
        self.assertEqual(made.get('what_happened'), {'summary': 'Stocks rose again.', 'macro': 'Yields fell.'})
        self.assertEqual(made.get('fan_reason'), 'Volatility is calm.')
        self.assertEqual(made.get('watch_list'), ['Yields'])
        self.assertEqual(set(made['outlook']), {'next_day'})
        self.assertEqual(set(made.get('outlook_problems', {})), {'next_week'})
        self.assertEqual(set(made.get('field_problems', {})), {'scheduled_events'})

    def test_a_removed_unsourced_number_does_not_come_back(self):
        def check(brief, allowed, extra):
            return [{'number': '987.65', 'context': 'synthetic'}] if '987.65' in json.dumps(brief) else []
        self.enter(patch.object(engine.facts, 'check_numbers', side_effect=check))
        self.answers({'headline': 'Stocks rose', 'fan_reason': 'VIX jumped to 987.65.', 'watch_list': ['Yields'],
                      'what_happened': {'summary': 'VIX rose to 987.65.', 'macro': 'Yields fell.'}},
                     {'headline': 'Stocks rose', 'what_happened': {}})
        made = attempt(self, self.brief)
        self.assertEqual(made.get('watch_list'), ['Yields'])
        self.assertEqual(made.get('what_happened'), {'macro': 'Yields fell.'})
        self.assertNotIn('fan_reason', made)
        self.assertEqual(made['number_flags'], [])


class IssuanceTests(EngineCase):
    def check_replacement(self, moment):
        """A daily rerun starts before the open, and its correction call returns at the given moment."""
        self.answers({'headline': 'First headline', 'fan_reason': 'First odds lean bear.',
                      'outlook': {'next_day': worded('First')}})
        original = attempt(self, self.brief)
        path = engine.BRIEFS_DIR / ('%s-daily.json' % DAY)
        before, graded = path.read_bytes(), self.read(engine.LEDGER_FILE)

        later = {'headline': 'Second headline', 'fan_reason': 'Second odds lean bull.',
                 'outlook': {'next_day': worded('Second', probs=(10, 30, 60))}}
        queue = [dict(later, watch_list='wrong type'), dict(later, watch_list=['Yields'])]

        def serve(messages):
            reply = queue.pop(0)
            if not queue:
                engine.datetime.now.return_value = moment
            return reply, json.dumps(reply), {}
        self.enter(patch.object(engine, 'call_claude', side_effect=serve))
        made = attempt(self, self.brief)

        self.assertEqual(queue, [], 'the correction call was not made')
        self.assertEqual(made['made_utc'], moment.isoformat())
        self.assertEqual(path.read_bytes(), before, 'the saved forecast was overwritten')
        self.assertEqual(self.read(engine.LEDGER_FILE), graded)
        self.assertNotEqual(made['id'], original['id'])
        saved = self.read(engine.BRIEFS_DIR / ('%s.json' % made['id']))
        self.assertEqual((saved.get('headline'), saved.get('outlook')), ('Second headline', {}))
        self.assertEqual(set(saved.get('outlook_problems', {})), {'next_day'})
        posted = '\n'.join(attempt(self, discord.messages, made)) + json.dumps(attempt(self, discord.card, made))
        self.assertIn('Second headline', posted)
        for text in ('First', 'odds lean', 'confidence'):
            self.assertNotIn(text, posted)

    def test_a_correction_that_crosses_the_open_leaves_the_saved_forecast_alone(self):
        self.check_replacement(AFTER_OPEN)

    def test_a_correction_that_crosses_the_close_leaves_the_saved_forecast_alone(self):
        self.check_replacement(AFTER_CLOSE)

    def test_after_the_open_a_brief_shows_only_forecasts_that_will_be_graded(self):
        self.answers({'headline': 'First headline', 'outlook': {'next_day': horizon()}},
                     {'headline': 'Second headline',
                      'outlook': {'next_day': horizon(probs=(10, 30, 60)), 'next_week': horizon()}})
        original = attempt(self, self.brief)
        made = attempt(self, self.brief, 'manual', now=AFTER_OPEN)
        self.assertEqual(set(made['outlook']), {'next_week'})
        self.assertEqual(set(made.get('outlook_problems', {})), {'next_day'})
        self.assertEqual({x['horizon']: x['brief'] for x in self.read(engine.LEDGER_FILE)},
                         {'next_day': original['id'], 'next_week': made['id']})


class DiscordTests(unittest.TestCase):
    STORY = {'headline': 'Stocks rose', 'what_happened': {'summary': 'Tech led.'}, 'dominant_driver': 'earnings',
             'driver_reason': 'Results beat.', 'made_utc': NOW.isoformat()}

    def test_scenario_names_are_matched_in_any_spelling(self):
        spelled = dict(horizon(), scenarios=[{'name': n, 'prob': p} for n, p in ((' Bear ', 20), ('BASE', 50), ('Bull', 30))])
        stored = dict(spelled, probs_normalized={'Bear': 20.0, 'BASE ': 50.0, 'bull': 30.0},
                      history_probs={'Bear': 25.0, 'Base': 45.0, 'Bull': 30.0})
        for label, forecast in (('scenarios', spelled), ('stored', stored)):
            with self.subTest(label):
                card = attempt(self, discord.card, dict(self.STORY, outlook={'next_day': forecast}))
                text = '\n'.join(f['value'] for f in card['embeds'][0]['fields'])
                for line in ('`bear` 20%', '`base` 50%', '`bull` 30%'):
                    self.assertIn(line, text)
                self.assertNotIn('None', text)
                self.assertEqual('(history 25.0%)' in text, label == 'stored')

    def test_a_malformed_outlook_leaves_the_narrative_intact(self):
        card, messages = discord.card(dict(self.STORY)), discord.messages(dict(self.STORY))
        for outlook in (None, {}, [], ['next_day'], 'text', 5, {'next_day': 'text'}, {'next_day': ['text']},
                        {'next_day': dict(horizon(), lower_pct='low')}, {'next_day': dict(horizon(), lower_pct=float('nan'))},
                        {'next_day': dict(horizon(), scenarios=['bear'])},
                        {'next_day': dict(horizon(), scenarios=None, probs_normalized=['bear'])}):
            with self.subTest(outlook=outlook):
                brief = dict(self.STORY, outlook=outlook)
                self.assertEqual(attempt(self, discord.card, brief), card)
                self.assertEqual(attempt(self, discord.messages, brief), messages)

    def test_messages_skip_values_of_the_wrong_type(self):
        text = '\n'.join(attempt(self, discord.messages, dict(
            self.STORY, what_happened={'summary': 'Tech led.', 'macro': ['Yields']}, fan_reason=5,
            unconfirmed=['A rumour.', 7])))
        self.assertIn('**Stocks rose**\nTech led.', text)
        self.assertIn('**Unconfirmed:** A rumour.', text)
        self.assertNotIn('Macro', text)
        self.assertNotIn('Outlook', text)

    def test_a_missing_headline_leaves_no_empty_heading(self):
        text = '\n'.join(attempt(self, discord.messages, {'what_happened': {'summary': 'Tech led.'}}))
        self.assertIn('Tech led.', text)
        self.assertNotIn('****', text)


if __name__ == '__main__':
    unittest.main()
