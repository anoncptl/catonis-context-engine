"""Offline publication regressions for D1, D2 and D3."""
import json
from datetime import timedelta
from unittest.mock import patch

import context_engine as engine
from engine_case import horizon
from test_r05_cycle3 import Case, DAY, NOW


DAILY = '2026-01-12-daily'
TOMORROW = '2026-01-13-daily'
JOURNAL = 'delivery/discord.json'


class PendingDaily(Case):
    def test_failed_manual_build_keeps_exact_daily_and_single_delivery(self):
        run = self.pipeline()
        with patch.object(engine.sitegen, 'build', side_effect=OSError('no space')):
            self.start(run)
            old = self.file(run, 'briefs/' + DAILY + '.json').read_bytes()
            run.at(NOW + timedelta(minutes=5))
            self.manual(run)
        self.assertEqual(run.read('runs.json')['publishing'], DAILY)
        self.assertFalse(run.web.posted)
        self.assertEqual(self.start(run)[0], 'ran=true\n')
        journal = run.read(JOURNAL)
        self.assertEqual(journal['brief'], DAILY)
        self.assertEqual(self.start(run)[0], 'ran=false\n')
        self.assertEqual(run.web.posted, journal['parts'])
        self.assertEqual(len(run.web.prompts), 2)
        self.assertEqual(self.file(run, 'briefs/' + DAILY + '.json').read_bytes(), old)

    def test_daily_still_has_status_proof_after_both_builds_fail(self):
        run = self.pipeline()
        with patch.object(engine.sitegen, 'build', side_effect=OSError('no space')):
            self.start(run)
            before = self.file(run, 'latest_status.json').read_bytes()
            self.manual(run)
        self.assertEqual(self.file(run, 'latest_status.json').read_bytes(), before)
        self.file(run, 'runs.json').write_text(json.dumps(dict(run.read('runs.json'), publishing=None)))
        self.assertEqual(self.start(run)[0], 'ran=true\n')
        self.assertEqual(self.start(run)[0], 'ran=false\n')
        self.assertEqual(run.read(JOURNAL)['brief'], DAILY)
        self.assertEqual(run.web.posted, run.read(JOURNAL)['parts'])
        self.assertNotIn('publication_pending', run.read('latest_status.json'))
        self.assertTrue(run.read('latest_status.json')['status']['discord']['ok'])
        self.assertEqual(len(run.web.prompts), 2)

    def test_failed_manual_generation_does_not_clear_daily_on_successful_build(self):
        run = self.pipeline()
        with patch.object(engine.sitegen, 'build', side_effect=OSError('no space')):
            self.start(run)
        with patch.object(engine, 'call_claude', side_effect=RuntimeError('offline')):
            self.manual(run)
        self.start(run)
        self.assertEqual(run.read(JOURNAL)['brief'], DAILY)
        self.assertEqual(len(run.web.prompts), 1)

    def test_repair_keeps_original_run_bytes(self):
        for marker in (None, '  ', '2026-01-09-daily-2'):
            with self.subTest(marker=marker):
                run = self.pipeline()
                with patch.object(engine.sitegen, 'build', side_effect=OSError('no space')):
                    self.start(run)
                raw = json.dumps(dict(run.read('runs.json'), publishing=marker), indent=3).encode()
                self.file(run, 'runs.json').write_bytes(raw)
                self.assertEqual(self.start(run)[0], 'ran=true\n')
                self.assertEqual(run.web.posted, run.read(JOURNAL)['parts'])
                self.assertIn(raw, [p.read_bytes() for p in self.file(run, 'damaged').glob('runs-*.json')])
                self.assertNotIn('publishing', run.read('runs.json'))


class ConflictingJournal(Case):
    def test_wrong_id_then_failed_build_preserves_receipt_and_sends_new_day_once(self):
        run = self.pipeline()
        run.web.discord_errors = [TimeoutError('synthetic')]
        self.start(run)
        posted = list(run.web.posted)
        record = run.read(JOURNAL)
        self.assertEqual(record['unconfirmed'], [1])
        raw = json.dumps(dict(record, brief=TOMORROW), indent=3).encode()
        path = self.file(run, JOURNAL)
        path.write_bytes(raw)
        with patch.object(engine.sitegen, 'build', side_effect=OSError('no space')):
            self.start(run, NOW + DAY)
        self.assertEqual(run.web.posted, posted)
        self.assertEqual(run.read(JOURNAL), record)
        self.assertEqual(run.read('runs.json')['publishing'], TOMORROW)
        self.assertEqual(self.start(run)[0], 'ran=true\n')
        self.assertEqual(self.start(run)[0], 'ran=false\n')
        self.assertEqual([p.read_bytes() for p in path.parent.glob('discord-damaged-*.json')], [raw])
        sent = run.read(JOURNAL)
        self.assertEqual(sent['brief'], TOMORROW)
        self.assertIn('13 January', sent['parts'][0])
        self.assertEqual(run.web.posted, posted + sent['parts'])
        self.assertEqual(len(run.web.prompts), 2)

    def test_wrong_id_with_lost_markers_cannot_repeat_todays_digest(self):
        run = self.pipeline()
        self.start(run)
        posted = list(run.web.posted)
        path = self.file(run, JOURNAL)
        raw = json.dumps(dict(run.read(JOURNAL), brief='2026-01-09-daily')).encode()
        path.write_bytes(raw)
        self.file(run, 'runs.json').unlink()
        self.file(run, 'latest_status.json').unlink()
        self.start(run)
        self.start(run)
        self.assertEqual(run.web.posted, posted)
        self.assertEqual(path.read_bytes(), raw)
        self.assertFalse(run.read('latest_status.json')['status']['discord']['ok'])


class FilteredNarrative(Case):
    def test_forecast_does_not_save_a_filtered_empty_brief(self):
        run = self.pipeline()
        original = b'{"running_thesis": "Existing observation."}'
        self.file(run, 'memory.json').write_bytes(original)
        empty = {'driver_reason': 'The yield is 88.7654321%.', 'outlook': {'next_day': horizon()},
                 'memory_update': {'running_thesis': 'Do not store this.'}}
        run.web.answers = [empty, empty]
        self.start(run)
        self.assertFalse(run.read('latest_status.json')['status']['ai']['ok'])
        self.assertEqual(self.file(run, 'memory.json').read_bytes(), original)
        self.assertFalse(list(self.file(run, 'briefs').glob('*.json')))
        self.assertEqual(run.read('forecasts.json'), [])
        self.assertNotIn('daily', run.read('runs.json')['done'])
        self.assertFalse(run.web.posted)
        self.start(run)
        self.assertEqual(run.read(JOURNAL)['brief'], DAILY)
        self.assertEqual(len(run.web.prompts), 3)

    def test_usable_repair_with_a_missing_forecast_supplies_only_the_lead(self):
        run = self.pipeline()
        run.web.answers = [{'headline': 'The yield is 88.7654321%.', 'outlook': {'next_day': horizon()}},
                           {'headline': 'Bonds steadied.'}]
        self.start(run)
        self.assertIn('Bonds steadied.', run.web.posted[0])
        self.assertNotIn('88.7654321', run.web.posted[0])
        self.assertEqual([x['horizon'] for x in run.read('forecasts.json')], ['next_day'])
        self.assertEqual(len(run.web.prompts), 2)

    def test_clean_sentence_survives_withholding(self):
        run = self.pipeline()
        lead = 'Bonds steadied. The yield is 88.7654321%.'
        run.web.answers = [{'headline': lead}] * 2
        self.start(run)
        self.assertIn('Bonds steadied.', run.web.posted[0])
        self.assertNotIn('88.7654321', run.web.posted[0])
