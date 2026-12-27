import json
import os
import sys
import tempfile
import unittest
from contextlib import ExitStack
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock, patch

with patch.dict(sys.modules, {'sources': Mock(), 'sitegen': Mock(), 'discord': Mock()}):
    import context_engine as engine


class ScheduledCompletionTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        enter = self.stack.enter_context
        root = Path(enter(tempfile.TemporaryDirectory()))
        data = root / 'data'
        data.mkdir()
        self.output = root / 'workflow_output'
        self.now = datetime(2026, 1, 12, 14, 0, tzinfo=timezone.utc)
        self.day = '2026-01-12'
        self.previous = '2026-01-09'
        enter(patch.dict(os.environ, {
            'ANTHROPIC_API_KEY': 'synthetic-key',
            'GITHUB_OUTPUT': str(self.output),
        }, clear=True))
        enter(patch.object(sys, 'argv', ['context_engine.py', '--scheduled']))
        enter(patch.multiple(engine, ROOT=root, DATA=data, SITE_DIR=root / 'site',
                             POSTS_DIR=data / 'posts', BRIEFS_DIR=data / 'briefs',
                             SNAP_DIR=data / 'structured', MEMORY_FILE=data / 'memory.json',
                             RUNS_FILE=data / 'runs.json', LEDGER_FILE=data / 'forecasts.json'))
        engine.RUNS_FILE.write_text(json.dumps({
            'done': {'daily': self.previous}, 'last_fingerprint': 'previous', 'log': []
        }))
        clock = enter(patch.object(engine, 'datetime', wraps=datetime))
        clock.now.return_value = self.now
        self.sources = enter(patch.object(engine, 'sources', Mock()))
        self.sources.gather.side_effect = lambda now: {'status': {}}
        self.sources.fred_history.return_value = {}
        self.sources.to_prompt.return_value = 'synthetic data'
        self.site = enter(patch.object(engine, 'sitegen', Mock()))
        self.discord = enter(patch.object(engine, 'discord', Mock()))
        self.refresh = enter(patch.object(engine, 'refresh_posts', return_value=([], {
            'name': 'Synthetic source', 'ok': True, 'detail': 'available', 'latest': {}
        })))
        self.ai = enter(patch.object(engine, 'call_claude'))
        self.ai.side_effect = lambda messages: ({'headline': 'Synthetic brief', 'outlook': {}}, '{}', {})
        enter(patch.object(engine.urllib.request, 'urlopen', side_effect=AssertionError('Unexpected network request')))
        self.brief_path = engine.BRIEFS_DIR / (self.day + '-daily.json')

    def runs(self):
        return json.loads(engine.RUNS_FILE.read_text())

    def assert_retryable(self):
        state = self.runs()
        self.assertEqual(state['done']['daily'], self.previous)
        self.assertEqual(state['last_fingerprint'], 'previous')
        self.assertFalse(state['log'][-1]['ai_call'])
        self.assertFalse(self.brief_path.exists())
        self.assertTrue((engine.DATA / 'latest_status.json').is_file())
        self.site.build.assert_called_once_with(engine.DATA, engine.SITE_DIR)
        self.assertEqual(self.output.read_text(), 'ran=true\n')
        self.discord.post.assert_not_called()

    def test_missing_key_leaves_daily_retryable(self):
        del os.environ['ANTHROPIC_API_KEY']
        engine.main()
        self.ai.assert_not_called()
        self.assert_retryable()

    def test_generation_failure_then_retry_then_duplicate(self):
        self.ai.side_effect = RuntimeError('Synthetic generation failure')
        engine.main()
        self.assert_retryable()
        self.ai.side_effect = None
        self.ai.return_value = ({'headline': 'Recovered', 'outlook': {}}, '{}', {})
        engine.main()
        state = self.runs()
        self.assertEqual(state['done']['daily'], self.day)
        self.assertEqual([entry['ai_call'] for entry in state['log']], [False, True])
        self.assertEqual(json.loads(self.brief_path.read_text())['headline'], 'Recovered')
        engine.main()
        self.assertEqual(self.ai.call_count, 2)
        self.assertEqual(self.refresh.call_count, 2)
        self.assertEqual(self.site.build.call_count, 2)
        self.assertEqual(self.runs(), state)
        self.assertEqual(self.output.read_text().splitlines(), ['ran=true', 'ran=true', 'ran=false'])

    def test_brief_persistence_failure_leaves_daily_retryable(self):
        original_save = engine.save_json
        attempted = []

        def fail_brief_only(path, obj):
            if Path(path) == self.brief_path:
                attempted.append(path)
                raise OSError('Synthetic write failure')
            return original_save(path, obj)

        with patch.object(engine, 'save_json', side_effect=fail_brief_only):
            engine.main()
        self.ai.assert_called_once()
        self.assertEqual(attempted, [self.brief_path])
        self.assert_retryable()
        engine.main()
        self.assertEqual(self.runs()['done']['daily'], self.day)
        self.assertTrue(self.brief_path.is_file())

    def test_discord_failure_does_not_reopen_saved_daily_brief(self):
        os.environ['DISCORD_WEBHOOK_URL'] = 'synthetic-hook'
        self.discord.post.side_effect = RuntimeError('Synthetic notification failure')
        engine.main()
        self.discord.post.assert_called_once()
        self.assertTrue(self.brief_path.is_file())
        self.assertEqual(self.runs()['done']['daily'], self.day)
        status = json.loads((engine.DATA / 'latest_status.json').read_text())['status']
        self.assertTrue(status['ai']['ok'])
        self.assertFalse(status['discord']['ok'])
        self.assertEqual(self.output.read_text(), 'ran=true\n')

    def test_outside_window_still_skips_publication(self):
        engine.datetime.now.return_value = self.now.replace(hour=12)
        engine.main()
        self.refresh.assert_not_called()
        self.ai.assert_not_called()
        self.site.build.assert_not_called()
        self.assertEqual(self.output.read_text(), 'ran=false\n')
        self.assertEqual(self.runs()['done']['daily'], self.previous)

    def test_manual_run_preserves_existing_bookkeeping(self):
        del os.environ['ANTHROPIC_API_KEY']
        with patch.object(sys, 'argv', ['context_engine.py']):
            engine.main()
        self.assertEqual(self.runs()['done'], {'daily': self.previous, 'manual': self.day})
        self.assertEqual(self.output.read_text(), 'ran=true\n')


if __name__ == '__main__':
    unittest.main()
