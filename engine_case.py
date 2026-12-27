"""Offline test fixture: a temporary data directory, synthetic inputs and no network."""
import json
import os
import sys
import tempfile
import unittest
from contextlib import ExitStack
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock, patch

import context_engine as engine
import sources as real_sources

NOW = datetime(2026, 1, 12, 14, tzinfo=timezone.utc)  # Monday, 09:00 in New York
DAY, REF = '2026-01-12', '2026-01-09'


def horizon(lower=-1.0, upper=1.0, probs=(20, 50, 30)):
    return {'lower_pct': lower, 'upper_pct': upper,
            'scenarios': [{'name': n, 'prob': p} for n, p in zip(('bear', 'base', 'bull'), probs)]}


class EngineCase(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.enter = enter = stack.enter_context
        self.root = Path(enter(tempfile.TemporaryDirectory()))
        data = self.root / 'data'
        self.output = self.root / 'workflow_output'
        enter(patch.dict(os.environ, {'ANTHROPIC_API_KEY': 'synthetic-key', 'GITHUB_OUTPUT': str(self.output),
                                      'DISCORD_WEBHOOK_URL': 'https://discord.invalid/synthetic'}, clear=True))
        enter(patch.multiple(engine, ROOT=self.root, DATA=data, SITE_DIR=self.root / 'site', POSTS_DIR=data / 'posts',
                             BRIEFS_DIR=data / 'briefs', SNAP_DIR=data / 'structured', MEMORY_FILE=data / 'memory.json',
                             RUNS_FILE=data / 'runs.json', LEDGER_FILE=data / 'forecasts.json'))
        engine.POSTS_DIR.mkdir(parents=True)
        engine.BRIEFS_DIR.mkdir()
        self.sources = enter(patch.object(engine, 'sources', Mock(_num=real_sources._num)))
        self.sources.gather.side_effect = lambda now: {'status': {}}
        self.sources.fred_history.return_value = {}
        self.sources.to_prompt.return_value = 'VIX closed at 15.32.'
        self.site = enter(patch.object(engine, 'sitegen', Mock()))
        self.discord = enter(patch.object(engine, 'discord', Mock()))
        enter(patch.object(engine.time, 'sleep'))
        enter(patch.object(engine.urllib.request, 'urlopen', side_effect=AssertionError('Unexpected network request')))
        clock = enter(patch.object(engine, 'datetime', wraps=datetime))
        clock.now.return_value = NOW

    def answers(self, *replies):
        """Queue the model's replies and return the mock that serves them."""
        return self.enter(patch.object(engine, 'call_claude', side_effect=[(r, json.dumps(r), {}) for r in replies]))

    def brief(self, slot='daily', now=NOW, ndx=None, vix=None, vix_now=None):
        self.ledger = engine.scoring.Ledger(engine.LEDGER_FILE)
        made = engine.make_brief(now, slot, DAY, [], {'status': {}}, self.ledger, [], None, vix_now, ndx or {}, vix or {})
        self.ledger.save()
        return made

    def scheduled_run(self):
        self.enter(patch.object(engine, 'refresh_posts', return_value=([], {
            'name': 'Synthetic', 'ok': True, 'detail': 'available', 'latest': {}})))
        self.enter(patch.object(sys, 'argv', ['context_engine.py', '--scheduled']))
        engine.main()

    @staticmethod
    def read(path):
        return json.loads(path.read_text())
