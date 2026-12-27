import json
import os
import sys
import tempfile
import unittest
from contextlib import ExitStack
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock, patch

with patch.dict(sys.modules, {'sources': Mock(), 'sitegen': Mock(), 'discord': Mock()}):
    import context_engine as engine


class BriefPersistenceTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        enter = stack.enter_context
        self.root = Path(enter(tempfile.TemporaryDirectory()))
        data = self.root / 'data'
        data.mkdir()
        enter(patch.dict(os.environ, {'ANTHROPIC_API_KEY': 'synthetic-key'}, clear=True))
        enter(patch.multiple(engine, ROOT=self.root, DATA=data,
                             SITE_DIR=self.root / 'site', POSTS_DIR=data / 'posts',
                             BRIEFS_DIR=data / 'briefs', SNAP_DIR=data / 'structured',
                             MEMORY_FILE=data / 'memory.json', RUNS_FILE=data / 'runs.json',
                             LEDGER_FILE=data / 'forecasts.json'))
        engine.BRIEFS_DIR.mkdir()
        self.now = datetime(2026, 1, 12, 14, tzinfo=timezone.utc)
        self.day = '2026-01-12'
        self.ref = '2026-01-09'
        self.target = engine.BRIEFS_DIR / (self.day + '-daily.json')
        self.memory = {'running_thesis': 'Original', 'open_questions': ['Original question'],
                       'themes': {'existing': 'Retained'}}
        engine.MEMORY_FILE.write_text(json.dumps(self.memory))
        self.outlook = {'next_day': {'lower_pct': -1, 'upper_pct': 1,
                        'scenarios': [{'name': 'bear', 'prob': 20},
                                      {'name': 'base', 'prob': 50},
                                      {'name': 'bull', 'prob': 30}]}}
        ledger = engine.scoring.Ledger(engine.LEDGER_FILE)
        ledger.record('previous', '2026-01-09T20:00:00+00:00', self.ref,
                      self.outlook, None, {}, {})
        ledger.save()
        self.original_items = deepcopy(ledger.items)
        self.runs = {'done': {'daily': self.ref}, 'last_fingerprint': 'old', 'log': []}
        engine.RUNS_FILE.write_text(json.dumps(self.runs))
        source = enter(patch.object(engine, 'sources', Mock()))
        source.gather.side_effect = lambda now: {'status': {}}
        source.fred_history.return_value = {}
        source.to_prompt.return_value = 'Synthetic inputs'
        enter(patch.object(engine, 'refresh_posts', return_value=([], {
            'name': 'Synthetic', 'ok': True, 'detail': 'Available', 'latest': {}})))
        enter(patch.object(engine, 'sitegen', Mock()))
        enter(patch.object(engine, 'discord', Mock()))
        enter(patch.object(engine.urllib.request, 'urlopen',
                           side_effect=AssertionError('Unexpected network request')))
        self.ai = enter(patch.object(engine, 'call_claude'))
        self.ai.side_effect = lambda messages: self.answer('Recovered')
        clock = enter(patch.object(engine, 'datetime', wraps=datetime))
        clock.now.return_value = self.now
        enter(patch.object(sys, 'argv', ['context_engine.py', '--scheduled']))

    def answer(self, label):
        outlook = deepcopy(self.outlook)
        outlook['next_day']['lower_pct'] = -2
        return ({'headline': label, 'outlook': outlook,
                 'memory_update': {'running_thesis': label,
                                   'open_questions': [label],
                                   'themes': {label: 'Updated'}}}, '{}', {})

    def read(self, path):
        return json.loads(path.read_text())

    def test_interrupted_write_preserves_previous_brief_and_cleans_temporary(self):
        self.target.write_bytes(b'{"headline":"Previous"}')
        previous = self.target.read_bytes()
        original_factory = tempfile.NamedTemporaryFile
        created = []

        def interrupted_file(*args, **kwargs):
            stream = original_factory(*args, **kwargs)
            created.append(Path(stream.name))
            original_write = stream.write

            def interrupted_write(payload):
                original_write(payload[:5])
                stream.flush()
                raise OSError('Interrupted write')

            stream.write = interrupted_write
            return stream

        with patch.object(tempfile, 'NamedTemporaryFile', side_effect=interrupted_file):
            with self.assertRaisesRegex(OSError, 'Interrupted write'):
                engine.save_json(self.target, {'headline': 'Replacement'})
        self.assertEqual(len(created), 1)
        self.assertEqual(created[0].parent, self.target.parent)
        self.assertFalse(created[0].exists())
        self.assertEqual(self.target.read_bytes(), previous)
        self.assertEqual(list(engine.BRIEFS_DIR.iterdir()), [self.target])

    def test_sync_failure_does_not_publish_partial_new_brief(self):
        with patch.object(os, 'fsync', side_effect=OSError('Sync failed')):
            with self.assertRaisesRegex(OSError, 'Sync failed'):
                engine.save_json(self.target, {'headline': 'Incomplete'})
        self.assertFalse(self.target.exists())
        self.assertEqual(list(engine.BRIEFS_DIR.iterdir()), [])

    def test_replace_failure_preserves_existing_brief_and_staged_state(self):
        self.target.write_text(json.dumps({'id': 'previous', 'headline': 'Previous'}))
        previous = self.target.read_bytes()
        memory_bytes = engine.MEMORY_FILE.read_bytes()
        ledger = engine.scoring.Ledger(engine.LEDGER_FILE)
        observed = []

        def reject_replace(src, dst):
            self.assertEqual(Path(dst), self.target)
            self.assertEqual(Path(src).parent, self.target.parent)
            self.assertEqual(self.target.read_bytes(), previous)
            self.assertEqual(engine.MEMORY_FILE.read_bytes(), memory_bytes)
            self.assertEqual(ledger.items, self.original_items)
            observed.append(self.read(Path(src)))
            raise OSError('Replacement refused')

        with patch.object(os, 'replace', side_effect=reject_replace):
            with self.assertRaisesRegex(OSError, 'Replacement refused'):
                engine.make_brief(self.now, 'daily', self.day, [], {'status': {}},
                                  ledger, [], None, None, {}, {})
        self.assertEqual(len(observed), 1)
        self.assertEqual(observed[0]['headline'], 'Recovered')
        self.assertEqual(self.target.read_bytes(), previous)
        self.assertEqual(engine.MEMORY_FILE.read_bytes(), memory_bytes)
        self.assertEqual(ledger.items, self.original_items)
        self.assertEqual(self.read(engine.LEDGER_FILE), self.original_items)
        self.assertEqual(list(engine.BRIEFS_DIR.iterdir()), [self.target])

    def test_failed_save_then_retry_commits_only_successful_state_once(self):
        self.ai.side_effect = [self.answer('Rejected'), self.answer('Recovered')]
        original_save = engine.save_json
        attempted = []
        original_memory = engine.MEMORY_FILE.read_bytes()

        def fail_brief(path, obj):
            if Path(path) == self.target:
                attempted.append(obj['headline'])
                raise OSError('Brief persistence failed')
            return original_save(path, obj)

        with patch.object(engine, 'save_json', side_effect=fail_brief):
            engine.main()
        self.assertEqual(attempted, ['Rejected'])
        self.assertFalse(self.target.exists())
        self.assertEqual(engine.MEMORY_FILE.read_bytes(), original_memory)
        self.assertEqual(self.read(engine.LEDGER_FILE), self.original_items)
        failed = self.read(engine.RUNS_FILE)
        self.assertEqual(failed['done'], self.runs['done'])
        self.assertEqual(failed['last_fingerprint'], 'old')
        self.assertFalse(failed['log'][-1]['ai_call'])

        engine.main()
        brief = self.read(self.target)
        self.assertEqual(brief['headline'], 'Recovered')
        self.assertEqual(brief['outlook']['next_day']['probs_normalized'],
                         {'bear': 20.0, 'base': 50.0, 'bull': 30.0})
        self.assertIn('history_probs', brief['outlook']['next_day'])
        memory = self.read(engine.MEMORY_FILE)
        self.assertEqual(memory, {'running_thesis': 'Recovered',
                                  'open_questions': ['Recovered'],
                                  'themes': {'existing': 'Retained', 'Recovered': 'Updated'}})
        items = self.read(engine.LEDGER_FILE)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]['id'], self.ref + '|next_day')
        self.assertEqual(items[0]['brief'], brief['id'])
        self.assertEqual(items[0]['lower_pct'], -2)
        self.assertEqual(items[0]['probs'], brief['outlook']['next_day']['probs_normalized'])
        completed = self.read(engine.RUNS_FILE)
        self.assertEqual(completed['done']['daily'], self.day)
        self.assertEqual([x['ai_call'] for x in completed['log']], [False, True])
        self.assertNotEqual(completed['last_fingerprint'], 'old')
        self.assertNotIn('Rejected', self.ai.call_args_list[1].args[0][0]['content'])

        paths = [self.target, engine.MEMORY_FILE, engine.LEDGER_FILE, engine.RUNS_FILE]
        before_duplicate = {p: p.read_bytes() for p in paths}
        engine.main()
        self.assertEqual(self.ai.call_count, 2)
        self.assertEqual({p: p.read_bytes() for p in paths}, before_duplicate)

    def test_successful_replacement_keeps_scrubbing_and_json_format(self):
        self.target.write_text('{"old":true}')
        payload = {'headline': 'Synthetic synthetic-key', 'nested': [1, 2]}
        expected = engine.scrub(json.dumps(payload, indent=1, default=str))
        engine.save_json(self.target, payload)
        self.assertEqual(self.target.read_text(), expected)
        self.assertNotIn('synthetic-key', self.target.read_text())
        self.assertEqual(list(engine.BRIEFS_DIR.iterdir()), [self.target])


if __name__ == '__main__':
    unittest.main()
