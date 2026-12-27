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


class MemoryPersistenceTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        enter = stack.enter_context
        root = Path(enter(tempfile.TemporaryDirectory()))
        data = root / 'data'
        data.mkdir()
        enter(patch.dict(os.environ, {'ANTHROPIC_API_KEY': 'synthetic-token',
                                      'DISCORD_WEBHOOK_URL': 'synthetic-hook'}, clear=True))
        enter(patch.multiple(engine, ROOT=root, DATA=data, SITE_DIR=root / 'site',
                             POSTS_DIR=data / 'posts', BRIEFS_DIR=data / 'briefs',
                             SNAP_DIR=data / 'structured', MEMORY_FILE=data / 'memory.json',
                             RUNS_FILE=data / 'runs.json', LEDGER_FILE=data / 'forecasts.json'))
        engine.BRIEFS_DIR.mkdir()
        self.now = datetime(2026, 2, 10, 14, tzinfo=timezone.utc)
        self.day = '2026-02-10'
        self.ref = '2026-02-09'
        self.target = engine.BRIEFS_DIR / (self.day + '-daily.json')
        self.memory = {'running_thesis': 'Prior', 'open_questions': ['Prior question'],
                       'themes': {'retained': 'Café'}, 'extra': 'synthetic-token'}
        engine.MEMORY_FILE.write_text(json.dumps(self.memory, separators=(',', ':')))
        self.before = engine.MEMORY_FILE.read_bytes()
        engine.RUNS_FILE.write_text(json.dumps({'done': {'daily': self.ref},
                                                'last_fingerprint': 'prior', 'log': []}))
        self.outlook = {'next_day': {'lower_pct': -1, 'upper_pct': 1,
                                     'scenarios': [{'name': 'bear', 'prob': 25},
                                                   {'name': 'base', 'prob': 50},
                                                   {'name': 'bull', 'prob': 25}]}}
        self.ledger = engine.scoring.Ledger(engine.LEDGER_FILE)
        self.ledger.record('older', '2026-02-06T14:00:00+00:00', '2026-02-05', self.outlook, None, {}, {})
        self.ledger.resolve({'2026-02-05': 100, '2026-02-06': 101})
        self.ledger.record('unrelated', '2026-02-09T14:00:00+00:00', '2026-02-06', self.outlook, None, {}, {})
        self.ledger.record('replaceable', '2026-02-10T13:00:00+00:00', self.ref, self.outlook, None, {}, {})
        self.ledger.save()
        self.original = deepcopy(self.ledger.items)
        clock = enter(patch.object(engine, 'datetime', wraps=datetime))
        clock.now.return_value = self.now
        enter(patch.object(sys, 'argv', ['context_engine.py', '--scheduled']))
        source = enter(patch.object(engine, 'sources', Mock()))
        source.gather.side_effect = lambda now: {'status': {}}
        source.fred_history.return_value = {}
        source.to_prompt.return_value = 'Synthetic inputs'
        enter(patch.object(engine, 'refresh_posts', return_value=([], {
            'name': 'Fixture', 'ok': True, 'detail': 'Available', 'latest': {}})))
        enter(patch.object(engine, 'sitegen', Mock()))
        self.discord = enter(patch.object(engine, 'discord', Mock()))
        self.discord.post.return_value = 'Delivered'
        enter(patch.object(engine.urllib.request, 'urlopen',
                           side_effect=AssertionError('Unexpected network request')))
        self.ai = enter(patch.object(engine, 'call_claude'))
        self.ai.side_effect = lambda messages: self.answer('Accepted')

    def answer(self, label):
        outlook = deepcopy(self.outlook)
        outlook['next_day']['lower_pct'] = -2
        return ({'headline': label, 'what_happened': {'summary': label},
                 'outlook': outlook, 'memory_update': {'running_thesis': label,
                 'open_questions': [label], 'themes': {label: 'Updated'}}}, '{}', {})

    def make(self):
        return engine.make_brief(self.now, 'daily', self.day, [], {'status': {}},
                                 self.ledger, [], None, None, {}, {})

    def read(self, path):
        return json.loads(path.read_text())

    def assert_clean(self):
        self.assertEqual(list(engine.DATA.rglob('*.tmp')), [])

    def test_partial_memory_write_restores_exact_previous_brief(self):
        previous = b'{"headline":"Earlier", "id":"prior"}\n'
        self.target.write_bytes(previous)
        factory = tempfile.NamedTemporaryFile
        created = []

        def interrupt_memory(*args, **kwargs):
            stream = factory(*args, **kwargs)
            if Path(stream.name).parent == engine.MEMORY_FILE.parent and Path(stream.name).name.startswith('.memory.json.'):
                created.append(Path(stream.name))
                write = stream.write

                def partial(payload):
                    write(payload[:7])
                    stream.flush()
                    raise OSError('Interrupted memory write')

                stream.write = partial
            return stream

        with patch.object(tempfile, 'NamedTemporaryFile', side_effect=interrupt_memory):
            with self.assertRaisesRegex(OSError, 'Interrupted memory write'):
                self.make()
        self.assertEqual(len(created), 1)
        self.assertFalse(created[0].exists())
        self.assertEqual(engine.MEMORY_FILE.read_bytes(), self.before)
        self.assertEqual(self.target.read_bytes(), previous)
        self.assertEqual(self.ledger.items, self.original)
        self.assertEqual(self.read(engine.LEDGER_FILE), self.original)
        self.assert_clean()

    def test_first_memory_sync_failure_leaves_no_new_files(self):
        engine.MEMORY_FILE.unlink()
        factory = tempfile.NamedTemporaryFile
        sync = os.fsync
        memory_fds = set()
        failures = []

        def track(*args, **kwargs):
            stream = factory(*args, **kwargs)
            if Path(stream.name).name.startswith('.memory.json.'):
                memory_fds.add(stream.fileno())
            return stream

        def fail_memory_sync(fd):
            if fd in memory_fds:
                failures.append(fd)
                raise OSError('Memory sync failed')
            return sync(fd)

        with patch.object(tempfile, 'NamedTemporaryFile', side_effect=track), \
             patch.object(os, 'fsync', side_effect=fail_memory_sync):
            with self.assertRaisesRegex(OSError, 'Memory sync failed'):
                self.make()
        self.assertEqual(len(failures), 1)
        self.assertFalse(engine.MEMORY_FILE.exists())
        self.assertFalse(self.target.exists())
        self.assertEqual(self.ledger.items, self.original)
        self.assert_clean()

    def test_memory_replace_failure_then_scheduled_retry_and_duplicate(self):
        self.ai.side_effect = [self.answer('Discarded'), self.answer('Accepted')]
        replace = os.replace
        attempts = []

        def reject_memory(src, dst):
            if Path(dst) == engine.MEMORY_FILE:
                attempts.append((Path(src).parent, Path(src).read_text(),
                                 engine.MEMORY_FILE.read_bytes()))
                raise OSError('Memory replacement refused')
            return replace(src, dst)

        with patch.object(os, 'replace', side_effect=reject_memory):
            engine.main()
        self.assertEqual(len(attempts), 1)
        self.assertEqual(attempts[0][0], engine.MEMORY_FILE.parent)
        self.assertEqual(json.loads(attempts[0][1])['running_thesis'], 'Discarded')
        self.assertEqual(attempts[0][2], self.before)
        self.assertEqual(engine.MEMORY_FILE.read_bytes(), self.before)
        self.assertFalse(self.target.exists())
        self.assertEqual(self.read(engine.LEDGER_FILE), self.original)
        failed = self.read(engine.RUNS_FILE)
        self.assertEqual(failed['done'], {'daily': self.ref})
        self.assertEqual(failed['last_fingerprint'], 'prior')
        self.assertEqual([x['ai_call'] for x in failed['log']], [False])
        self.assertFalse(self.read(engine.DATA / 'latest_status.json')['status']['ai']['ok'])
        self.discord.post.assert_not_called()
        self.assert_clean()

        engine.main()
        self.assertEqual(self.ai.call_count, 2)
        self.assertNotIn('Discarded', self.ai.call_args_list[1].args[0][0]['content'])
        expected = deepcopy(self.memory)
        expected.update(running_thesis='Accepted', open_questions=['Accepted'])
        expected['themes']['Accepted'] = 'Updated'
        self.assertEqual(engine.MEMORY_FILE.read_text(), json.dumps(expected, indent=1))
        brief = self.read(self.target)
        self.assertEqual(brief['headline'], 'Accepted')
        self.assertEqual(list(engine.BRIEFS_DIR.glob('*.json')), [self.target])
        items = self.read(engine.LEDGER_FILE)
        self.assertEqual(len(items), 3)
        self.assertEqual(items[:2], self.original[:2])
        self.assertEqual(items[0]['status'], 'resolved')
        self.assertEqual(items[1]['status'], 'open')
        matching = [x for x in items if x['id'] == self.ref + '|next_day']
        self.assertEqual(len(matching), 1)
        self.assertEqual(matching[0]['brief'], brief['id'])
        self.assertEqual(matching[0]['lower_pct'], -2)
        self.assertEqual(matching[0]['probs'], brief['outlook']['next_day']['probs_normalized'])
        done = self.read(engine.RUNS_FILE)
        self.assertEqual(done['done']['daily'], self.day)
        self.assertNotEqual(done['last_fingerprint'], 'prior')
        self.assertEqual([x['ai_call'] for x in done['log']], [False, True])
        self.discord.post.assert_called_once()
        paths = (engine.MEMORY_FILE, self.target, engine.RUNS_FILE, engine.LEDGER_FILE)
        committed = {path: path.read_bytes() for path in paths}
        engine.main()
        self.assertEqual(self.ai.call_count, 2)
        self.discord.post.assert_called_once()
        self.assertEqual({path: path.read_bytes() for path in paths}, committed)
        self.assert_clean()


if __name__ == '__main__':
    unittest.main()
