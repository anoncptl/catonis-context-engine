"""Discord digest, delivery record and recovery. A synthetic transport stands in for Discord."""
import io
import json
import os
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

import discord
from test_r00_auto_codex import brief as sample_brief, units


class DeliveryTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.record = Path(folder.name) / 'delivery' / 'discord.json'
        self.sent, self.steps, self.tries = [], [], 0
        for p in (patch.dict(os.environ, {'DISCORD_WEBHOOK_URL': 'https://discord.invalid/hook?thread_id=7'}, clear=True),
                  patch.object(discord.urllib.request, 'urlopen', self.transport)):
            p.start()
            self.addCleanup(p.stop)
        self.sleep = patch.object(discord.time, 'sleep').start()
        self.addCleanup(patch.stopall)
        self.brief = dict(sample_brief(), what_happened={'summary': 'Word. ' * 900})  # three messages or more
        self.expected = discord.messages(self.brief)

    def transport(self, request, timeout=None):
        self.tries += 1
        step = self.steps.pop(0) if self.steps else None
        if isinstance(step, tuple):
            raise urllib.error.HTTPError(request.full_url, step[0], 'synthetic', step[1], io.BytesIO(b'{}'))
        if step is not None:
            raise step
        self.assertEqual(request.full_url, 'https://discord.invalid/hook?thread_id=7&wait=true')
        self.sent.append(json.loads(request.data)['content'])
        return io.BytesIO(b'{}')

    def state(self):
        return json.loads(self.record.read_text())

    def test_rate_limits_and_server_errors_are_retried_as_asked(self):
        self.steps = [(429, {'Retry-After': '3.5'}), (503, {}), urllib.error.URLError(ConnectionRefusedError())]
        self.assertEqual(discord.post(self.brief, record=self.record), 'posted %d messages' % len(self.expected))
        self.assertEqual(self.sent, self.expected)
        self.assertEqual(self.sleep.call_args_list[0].args, (3.5,))
        self.assertEqual(self.state()['state'], 'done')

    def test_a_rejected_message_fails_at_once_and_a_long_limit_does_not_block_the_run(self):
        for step in ((400, {}), (404, {}), (429, {'Retry-After': '3600'})):
            with self.subTest(step=step):
                self.steps, self.tries = [step], 0
                with self.assertRaisesRegex(RuntimeError, 'HTTP %d' % step[0]) as caught:
                    discord.post(dict(self.brief, id=str(step)), record=self.record)
                self.assertEqual(self.tries, 1)
                self.assertNotIn('discord.invalid', str(caught.exception))

    def test_an_interrupted_post_continues_without_repeating_anything(self):
        self.steps = [None, (400, {})]
        with self.assertRaisesRegex(RuntimeError, 'message 2 of'):
            discord.post(self.brief, record=self.record)
        self.assertEqual(self.sent, self.expected[:1])
        self.assertIn('resumed: posted', discord.resume(self.record))
        self.assertEqual(self.sent, self.expected)
        self.assertIsNone(discord.resume(self.record))
        self.assertEqual(discord.post(self.brief, record=self.record), 'already posted')
        self.assertEqual(self.sent, self.expected)

    def test_a_message_that_may_have_arrived_is_not_sent_twice(self):
        self.steps = [TimeoutError('timed out')]
        self.assertIn('1 unconfirmed', discord.post(self.brief, record=self.record))
        self.assertEqual(self.sent, self.expected[1:])
        self.assertEqual(self.tries, len(self.expected))
        self.assertEqual((self.state()['state'], self.state()['unconfirmed']), ('done', [1]))
        self.assertIsNone(discord.resume(self.record))
        self.assertEqual(self.sent, self.expected[1:])

    def test_the_link_and_the_source_count_never_make_a_message_of_their_own(self):
        footer = 'Full briefing: <https://example.invalid/>\n-# 3 of 4 sources worked. Not investment advice.'
        for sizes, holder in (((1500, 1985), 0), ((1500, 1500), 1), ((1985, 1985), 2)):
            with self.subTest(sizes=sizes), patch.object(discord, 'text_sections', return_value=['x' * n for n in sizes] + [footer]):
                got = discord.messages({})
                self.assertEqual([footer in m for m in got], [n == holder for n in range(len(got))])
                self.assertTrue(all(discord._size(m) <= discord.LIMIT for m in got))

    def test_two_unclear_answers_in_a_row_leave_the_rest_for_a_later_start(self):
        self.steps = [TimeoutError('timed out'), (502, {})]
        with self.assertRaisesRegex(RuntimeError, 'message 2 of .* 2 unconfirmed, the rest waits'):
            discord.post(self.brief, record=self.record)
        self.assertEqual((self.tries, self.sent), (2, []))
        self.assertIn('2 unconfirmed', discord.resume(self.record))
        self.assertEqual(self.sent, self.expected[2:])
        self.assertEqual(self.state()['unconfirmed'], [1, 2])

    def test_a_process_that_ended_while_sending_counts_as_unconfirmed(self):
        self.steps = [None, KeyboardInterrupt()]
        with self.assertRaises(KeyboardInterrupt):
            discord.post(self.brief, record=self.record)
        self.assertEqual((self.state()['state'], self.state()['next']), ('sending', 1))
        self.assertIn('1 unconfirmed', discord.resume(self.record))
        self.assertEqual(self.sent, self.expected[:1] + self.expected[2:])

    def test_old_missing_or_damaged_records_are_not_resumed(self):
        self.assertIsNone(discord.resume(self.record))
        self.steps = [(400, {})]
        with self.assertRaises(RuntimeError):
            discord.post(self.brief, record=self.record)
        good = self.state()
        for bad in (dict(good, created_utc='2020-01-01T00:00:00+00:00'), dict(good, next=99), dict(good, parts='x'), dict(good, created_utc=None), dict(good, state=None), []):
            self.record.write_text(json.dumps(bad))
            self.assertIsNone(discord.resume(self.record))
        self.record.write_text('{')
        self.assertIsNone(discord.resume(self.record))
        self.assertEqual(self.sent, [])
        self.record.write_text(json.dumps(dict(good, state=None)))
        self.assertIn('posted', discord.post(self.brief, record=self.record))
        self.assertEqual(self.sent, self.expected)

    def test_a_changed_brief_with_the_same_id_is_posted_again(self):
        discord.post(self.brief, record=self.record)
        self.sent.clear()
        changed = dict(self.brief, headline='A corrected headline')
        self.assertIn('posted', discord.post(changed, record=self.record))
        self.assertIn('A corrected headline', self.sent[0])

    def test_keys_are_removed_before_escaping_and_from_the_record(self):
        secret = 'sk-ant-abc_def~123456'
        text = json.dumps(self.brief)
        dirty = dict(json.loads(text), headline='Key ' + secret)
        discord.post(dirty, scrub=lambda s: s.replace(secret, '[a much longer replacement text]'), record=self.record)
        everything = ''.join(self.sent) + self.record.read_text()
        self.assertNotIn('sk-ant', everything)
        self.assertTrue(all(units(m) <= 2000 for m in self.sent))


class DigestTests(unittest.TestCase):
    def setUp(self):
        p = patch.dict(os.environ, {}, clear=True)
        p.start()
        self.addCleanup(p.stop)

    def developments(self, count):
        return [{'title': 'Story %s' % 'ABCDEFGH'[n], 'what_happened': 'Observed fact. ' * 40, 'why_it_matters': 'Reasoned effect. ' * 40, 'uncertain': 'Open point. ' * 40,
                 'status': 'new', 'evidence': 'reported'} for n in range(count)]

    def test_a_full_brief_stays_a_digest(self):
        b = dict(sample_brief(), developments=self.developments(5), cross_asset='Calm markets. ' * 60, driver_reason='A reason. ' * 90,
                 watch_list=['Item. ' * 60] * 6, scheduled_events=[{'when_vienna': 'Tue 14:30', 'event': 'Release %d' % n} for n in range(9)],
                 nasdaq_impact=[dict(sample_brief()['nasdaq_impact'][0], transmission_mechanism='A channel. ' * 90)] * 5)
        msgs = discord.messages(b)
        text = '\n'.join(msgs)
        self.assertLessEqual(len(msgs), 4)
        self.assertIn('Story C', text)
        self.assertNotIn('Story D', text)
        self.assertNotIn('Release 4', text)
        self.assertEqual(text.count('Synthetic freight disruption'), discord.MAX_IMPACTS)
        self.assertNotIn('Export orders were revised.', text)  # the developments already say it
        self.assertNotIn('…', text)  # long fields end with a sentence

    def test_evidence_and_uncertainty_are_labelled(self):
        text = '\n'.join(discord.messages(dict(sample_brief(), developments=self.developments(1))))
        for part in ('(new, reported only)', '*Why it matters:*', '*Uncertain:*', '**Unconfirmed:**'):
            self.assertIn(part, text)

    def test_the_link_and_source_count_come_last(self):
        with patch.dict(os.environ, {'GITHUB_REPOSITORY': 'Owner/engine'}):
            last = discord.messages(sample_brief(), 20, 24)[-1]
        self.assertTrue(last.endswith('Full briefing: <https://owner.github.io/engine/>\n-# 20 of 24 sources worked. Not investment advice.'))

    def test_saved_facts_explain_the_citation(self):
        b = sample_brief()
        b['impact_facts'] = b.pop('facts')
        text = '\n'.join(discord.messages(b))
        self.assertIn('Synthetic input costs 4.00%, 2026-01-09, Synthetic statistics (F1, F2)', text)


if __name__ == '__main__':
    unittest.main()
