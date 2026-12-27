import io
import json
import os
import subprocess
import tempfile
import textwrap
import unittest
import urllib.error
from email.message import Message
from pathlib import Path
from unittest.mock import patch

import sitegen
import sources
from engine_case import DAY, NOW, EngineCase, engine, horizon

WORKFLOW = Path(__file__).parent / '.github' / 'workflows' / 'daily.yml'
REPLY = {'headline': 'Quiet session', 'outlook': {'next_day': horizon()}, 'memory_update': {'running_thesis': 'Updated'}}


class SourceFailureTests(unittest.TestCase):
    def test_eia_reports_why_every_series_failed(self):
        with patch.dict(os.environ, {'EIA_API_KEY': 'synthetic'}), patch.object(sources, '_get', side_effect=OSError('HTTP 503')):
            with self.assertRaisesRegex(RuntimeError, 'HTTP 503'):
                sources.eia()

    def test_eia_keeps_the_series_that_loaded(self):
        good = json.dumps({'response': {'data': [{'period': '2026-01-02', 'value': '10'}, {'period': '2026-01-09', 'value': '12'}]}})
        with patch.dict(os.environ, {'EIA_API_KEY': 'synthetic'}), patch.object(sources, '_get', side_effect=[good] + [OSError('HTTP 503')] * 5):
            self.assertEqual([(r['week'], r['change']) for r in sources.eia()], [('2026-01-09', 2.0)])

    def test_auctions_do_not_report_success_when_nothing_loaded(self):
        with patch.object(sources, '_get', side_effect=OSError('HTTP 500')), self.assertRaisesRegex(RuntimeError, 'HTTP 500'):
            sources.auctions(NOW)

    def test_auctions_may_be_empty_when_the_requests_worked(self):
        with patch.object(sources, '_get', return_value='[]'):
            self.assertEqual(sources.auctions(NOW), {'results': [], 'upcoming': []})


class SavingTests(EngineCase):
    HOOK = 'https://discord.com/api/webhooks/1/synthetic'

    def test_a_removed_key_leaves_valid_json(self):
        target = self.root / 'x.json'
        engine.save_json(target, {'a': [self.HOOK, 'kept'], 'b': 'see "%s"' % self.HOOK})
        saved = self.read(target)
        self.assertEqual(saved['a'], ['[key removed]', 'kept'])
        self.assertNotIn('webhooks', target.read_text())

    def test_a_removed_key_leaves_the_page_intact(self):
        data = self.root / 'site_data'
        data.mkdir()
        status = {'x': {'name': 'Synthetic', 'ok': False, 'detail': self.HOOK}}
        (data / 'latest_status.json').write_text(json.dumps({'utc': NOW.isoformat(), 'slot': 'daily', 'status': status}))
        sitegen.build(data, self.root / 'page')
        page = (self.root / 'page' / 'sources.html').read_text()
        self.assertNotIn('webhooks', page)
        self.assertIn('[removed]</td></tr>', page)

    def test_files_stay_readable_for_the_publishing_steps(self):
        self.answers(REPLY)
        self.scheduled_run()
        modes = {f.name: oct(f.stat().st_mode & 0o777) for f in engine.DATA.glob('*.json')}
        self.assertEqual(modes, dict.fromkeys(('memory.json', 'runs.json', 'forecasts.json', 'latest_status.json'), '0o644'))

    def test_the_original_error_survives_a_failed_undo(self):
        self.answers(REPLY)
        target, replace, unlink = engine.BRIEFS_DIR / (DAY + '-daily.json'), os.replace, Path.unlink

        def fail_memory(src, dst):
            if Path(dst) == engine.MEMORY_FILE:
                raise OSError('memory disk full')
            return replace(src, dst)

        def fail_undo(path, **options):
            if path == target:
                raise OSError('undo refused')
            return unlink(path, **options)
        with patch('os.replace', side_effect=fail_memory), patch.object(Path, 'unlink', autospec=True, side_effect=fail_undo):
            with self.assertRaisesRegex(OSError, 'memory disk full'):
                self.brief()

    def failing_save(self, target):
        replace = os.replace

        def fail(src, dst):
            if Path(dst) == target:
                raise OSError('disk full')
            return replace(src, dst)
        return patch('os.replace', side_effect=fail)

    def test_a_brief_that_cannot_be_saved_changes_nothing_else(self):
        self.answers(REPLY)
        with self.failing_save(engine.BRIEFS_DIR / (DAY + '-daily.json')):
            self.scheduled_run()
        self.assertEqual(self.read(engine.LEDGER_FILE), [])
        self.assertFalse(engine.MEMORY_FILE.exists())
        self.assertEqual(list(engine.BRIEFS_DIR.iterdir()), [])
        self.assertNotIn('daily', self.read(engine.RUNS_FILE)['done'])
        self.discord.post.assert_not_called()

    def test_discord_is_posted_after_the_forecasts_and_the_done_marker(self):
        self.answers(REPLY)
        seen = []
        self.discord.post.side_effect = lambda *a: seen.append((self.read(engine.RUNS_FILE)['done'].get('daily'),
                                                                len(self.read(engine.LEDGER_FILE))))
        self.scheduled_run()
        self.assertEqual(seen, [(DAY, 1)])

    def test_discord_is_not_posted_when_the_forecasts_cannot_be_saved(self):
        self.answers(REPLY)
        with self.failing_save(engine.LEDGER_FILE), self.assertRaisesRegex(OSError, 'disk full'):
            self.scheduled_run()
        self.discord.post.assert_not_called()

    def test_unsourced_numbers_and_left_out_forecasts_reach_the_status(self):
        bad = dict(REPLY, headline='VIX at 99.9', outlook={'next_day': horizon(1, -1)})
        self.answers(bad, bad)
        self.scheduled_run()
        detail = self.read(engine.DATA / 'latest_status.json')['status']['ai']['detail']
        self.assertIn('1 number(s) not found in the inputs: 99.9', detail)
        self.assertIn('next_day forecast left out: lower_pct 1 is not below upper_pct -1', detail)


class Clock:
    """Stands in for the time module; only the synthetic requests and waits take time."""
    def __init__(self):
        self.now, self.waits = 0.0, []

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.waits.append(seconds)
        self.now += seconds


class ApiTimeTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        for name, value in (('time', self.clock), ('STARTED', 0.0)):
            patcher = patch.object(engine, name, value, create=True)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_hanging_requests_end_before_the_job_is_stopped(self):
        def hang(request, timeout):
            self.clock.now += timeout
            raise TimeoutError('timed out')
        with patch.object(engine.urllib.request, 'urlopen', side_effect=hang):
            for _ in range(4):  # an answer, its JSON correction, the repair and its JSON correction
                with self.assertRaisesRegex(RuntimeError, 'timed out|no time left'):
                    engine._api([], 'synthetic')
        self.assertLessEqual(self.clock.now, 19 * 60)

    def test_the_wait_the_server_asks_for_is_respected(self):
        for asked, waited in (('40', 40), ('900', 60), ('soon', 5), (None, 5)):
            headers = Message()
            if asked:
                headers['retry-after'] = asked
            busy = urllib.error.HTTPError('https://api.invalid', 429, 'busy', headers, io.BytesIO(b'busy'))
            with patch.object(engine.urllib.request, 'urlopen', side_effect=[busy, io.BytesIO(b'{"ok": true}')]):
                self.assertEqual(engine._api([], 'synthetic'), {'ok': True})
            self.assertEqual(self.clock.waits.pop(), waited, asked)


class WorkflowModeTests(unittest.TestCase):
    def run_step(self, mode, python_exit=0):
        """Run the engine step the way GitHub does, with a stand-in for python. Returns (exit code, commands, output)."""
        step = WORKFLOW.read_text().split('- name: Run the engine\n')[1].split('\n      - ')[0]
        script = textwrap.dedent(step.split('run: |\n')[1]).replace('${{ inputs.mode }}', mode).replace('${{ github.event_name }}', 'workflow_dispatch')
        self.assertNotIn('${{', script)
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            # Source the stand-in rather than execute a temporary binary/script.
            # R00 intentionally mounts writable scratch directories noexec.
            (root / 'python_stub.sh').write_text(
                'python() { printf "%s\\n" "$*" >> "$R05_TEST_CALLS"; return "$R05_TEST_EXIT"; }\n'
            )
            (root / 'step.sh').write_text(script)
            for name in ('calls', 'output'):
                (root / name).touch()
            done = subprocess.run(['bash', '-e', str(root / 'step.sh')], capture_output=True, text=True,
                                  env={'PATH': os.environ['PATH'], 'MODE': mode, 'GITHUB_OUTPUT': str(root / 'output'),
                                       'BASH_ENV': str(root / 'python_stub.sh'), 'R05_TEST_CALLS': str(root / 'calls'),
                                       'R05_TEST_EXIT': str(python_exit)})
            return done.returncode, (root / 'calls').read_text().splitlines(), (root / 'output').read_text()

    def test_each_mode_starts_the_right_command(self):
        for mode, command, output in (('scheduled', 'context_engine.py --scheduled', ''), ('manual', 'context_engine.py', ''),
                                      ('publish', 'context_engine.py --site', 'ran=true\n'), ('check', 'av_probe.py', '')):
            self.assertEqual(self.run_step(mode), (0, [command], output), mode)

    def test_an_unknown_mode_does_not_start_a_run(self):
        for mode in ('Manual', 'sheduled', '"; python injected.py; "'):
            code, commands, output = self.run_step(mode)
            self.assertEqual((code, commands, output), (1, [], ''), mode)

    def test_a_failed_command_fails_the_step(self):
        for mode in ('scheduled', 'manual', 'publish', 'check'):
            code, _, output = self.run_step(mode, python_exit=3)
            self.assertEqual((code, output), (3, ''), mode)


if __name__ == '__main__':
    unittest.main()
