"""Cross-check story identity, evidence isolation and interrupted publication with offline fixtures."""
import json
import os
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

import context_engine as engine
import discord
import facts
import minimal
import pipeline_case
import sitegen
import sources
from pipeline_case import NOW
from test_r05_brief import development
from test_r05_cycle2 import INVENTED, RunCase, block

BID = '2026-01-12-daily'
sample_answer = pipeline_case.sample_answer


class StoryIdentity(unittest.TestCase):
    def test_scope_and_order_matter_in_headlines_and_history(self):
        for a, b in (
            ('Apple supplier earnings', 'Apple earnings'),
            ('US core inflation rises', 'US inflation rises'),
            ('BP earnings beat estimates', 'GM earnings beat estimates'),
            ('New Zealand raises rates', 'Zealand raises rates'),
            ('AI chip sales climb', 'Chip sales climb'),
            ('S&P 400 earnings growth slows', 'S&P 500 earnings growth slows'),
            ('Treasury auction attracts bids', '2-year Treasury auction attracts bids'),
            ('Apple sues Samsung', 'Samsung sues Apple'),
            ('Germany trade surplus in 2024', 'Germany trade surplus in 2025'),
        ):
            with self.subTest(a=a, b=b):
                self.assertFalse(facts.same_story({'title': a}, {'title': b}))
                rows = [{'headline': x, 'publisher': x} for x in (a, b)]
                self.assertEqual(len(sources.merge_reports(rows)), 2)
                answer = {'developments': [development(title=x) for x in (a, b)]}
                engine.clean_developments(answer, {'F2'})
                self.assertEqual(len(answer['developments']), 2)

    def test_forecast_revisions_can_continue_a_story_without_erasing_current_conflicts(self):
        a, b = [development(title='Euro area growth forecast %s%%' % x) for x in ('+1.2', '-1.2')]
        self.assertEqual(len(sources.merge_reports([{'headline': x['title']} for x in (a, b)])), 2)
        answer = {'developments': [a, b]}
        engine.clean_developments(answer, {'F2'})
        self.assertEqual(len(answer['developments']), 2)
        self.assertTrue(facts.same_story(a, b))


class EvidenceIsolation(RunCase):
    def test_memory_keys_scalars_and_reserved_words_cannot_launder_a_figure(self):
        run = self.pipeline()

        def invent(prompt):
            a = sample_answer(prompt)
            a['memory_update']['themes'] = {f'Rate at {INVENTED}%': 'high', 'growth': float(INVENTED),
                                            'name': f'Yield {INVENTED}%', 'safe': 'watch policy'}
            a['memory_update']['open_questions'] = [float(INVENTED), 'Will inflation ease?']
            return a

        with patch.object(pipeline_case, 'sample_answer', invent):
            self.start(run)
        b = run.read(f'briefs/{BID}.json')
        self.assertIn(INVENTED, [f['number'] for f in b['number_flags']])
        m = run.read('memory.json')
        self.assertNotIn(INVENTED, json.dumps(m))
        self.assertEqual(m['themes'], {'safe': 'Watch policy'})
        self.assertEqual(m['open_questions'], ['Will inflation ease?'])
        self.start(run, NOW + timedelta(days=1))
        self.assertNotIn(INVENTED, run.web.prompts[-1])

    def test_old_memory_and_new_forecast_cuts_are_not_observations(self):
        run = self.pipeline()
        data = run.root / 'data'
        (data / 'memory.json').write_text(json.dumps({'running_thesis': f'Rates reached {INVENTED}%.'}))

        def invent(prompt):
            a = sample_answer(prompt)
            said = f'The policy rate is {INVENTED}%.'
            a['headline'] = said
            a['what_happened']['summary'] = 'Policy matters. ' + said
            a['developments'][0]['what_happened'] = said
            a['outlook']['next_month']['upper_pct'] = float(INVENTED)
            a['nasdaq_impact'][0].update(development='Borrowing costs are rising.', direction='negative', confidence='high',
                                           supporting_fact_ids=a['developments'][0]['supporting_fact_ids'])
            return a

        with patch.object(pipeline_case, 'sample_answer', invent):
            self.start(run)
        b = run.read(f'briefs/{BID}.json')
        self.assertIn(INVENTED, [f['number'] for f in b['number_flags']])
        self.assertEqual(b['developments'][0]['evidence'], 'unconfirmed')
        self.assertEqual(b['nasdaq_impact'][0]['direction'], 'unclear')
        self.assertNotIn(INVENTED, run.web.prompts[0])
        self.assertNotIn(INVENTED, '\n'.join(run.web.posted))
        self.assertIn('Policy matters.', run.page())
        self.assertNotIn('<h1>The policy rate is', run.page())
        self.assertNotIn(INVENTED, run.page('archive.html'))
        self.assertIn(INVENTED, json.dumps(b['number_flags']))

    def test_archived_flag_limits_a_reworded_impact_sharing_a_citation(self):
        b = {'number_flags': [{'number': INVENTED, 'context': 'rate'}],
             'developments': [development(what_happened=f'Rate {INVENTED}%.', supporting_fact_ids=['F2'], evidence='verified')],
             'nasdaq_impact': [{'development': 'Higher borrowing costs', 'fact_ids': ['F2'],
                                'direction': 'negative', 'confidence': 'high'}]}
        before = json.dumps(b)
        view = minimal.brief_view(b)
        self.assertEqual(view['developments'][0]['evidence'], 'unconfirmed')
        self.assertEqual(view['nasdaq_impact'][0]['direction'], 'unclear')
        self.assertEqual(view['nasdaq_impact'][0]['confidence'], 'low')
        self.assertEqual(json.dumps(b), before)

    def test_years_and_small_counts_with_units_need_a_source(self):
        flags = facts.check_numbers({'headline': 'In 2026, 3 banks raised rates by 5 percent. Debt rose $4 billion. Yield 2026 bps.'}, set())
        self.assertEqual([x['number'] for x in flags], ['5', '$4', '2026'])


class SessionBoundaries(RunCase):
    def test_weekend_rows_cannot_start_or_end_a_session_change(self):
        rows = [('2026-01-09', 100), ('2026-01-11', 101), ('2026-01-12', 110)]
        changes = sources.with_changes(rows, 'pct', 'session')
        for change in changes:
            self.assertNotIn('chg_pct', change)
        prices = {k: {'observations': changes[:2]} for k in ('NASDAQ100', 'SP500')}
        self.assertIsNone(facts.relative_strength(prices))

    def test_prior_snapshot_cannot_supply_a_false_daily_move(self):
        run = self.pipeline()
        old = {'generated_utc': (NOW - timedelta(days=1)).isoformat()}
        for provider, sid in (('fred', 'NASDAQ100'), ('cboe_idx', 'VIX'), ('fred', 'DFII10')):
            old.setdefault(provider, {})[sid] = {'description': sid, 'observations': [
                {'date': '2026-01-07', 'value': 100},
                {'date': '2026-01-09', 'value': 109, 'chg_pct': 9.0}]}
        old['treasury'] = [{'date': '2026-01-07', '10 Yr': 4.1},
                           {'date': '2026-01-09', '10 Yr': 4.2, '10 Yr chg_bp': 10}]
        saved = run.root / 'saved.json'
        saved.write_text(json.dumps(old))
        s = {'generated_utc': NOW.isoformat(), 'status': {k: {'ok': False} for k in ('fred', 'cboe_idx', 'treasury')}}
        sources.recover(s, run.root, NOW, validate=sources.validate_sources)
        rows = {r['source']: r for r in facts.build_facts(s)}
        for src in ('FRED NASDAQ100', 'Cboe VIX'):
            self.assertIsNone(rows[src]['change'])
            self.assertEqual(rows[src]['value'], 109)
        for src in ('FRED DFII10', 'US Treasury'):
            self.assertIn('since 2026-01-07', rows[src]['change'])
        self.assertEqual(json.loads(saved.read_text()), old)


class Recovery(RunCase):
    def delayed(self):
        run = self.pipeline()
        with patch.object(sitegen, 'build', side_effect=OSError('synthetic')):
            self.start(run)
        self.assertEqual(run.read('runs.json')['publishing'], BID)
        return run

    def finished(self, run):
        self.assertEqual(self.start(run)[0], 'ran=true\n')
        self.assertEqual(run.web.posted, run.read('delivery/discord.json')['parts'])
        self.assertNotIn('publishing', run.read('runs.json'))
        self.assertEqual(self.start(run)[0], 'ran=false\n')
        self.assertEqual(len(run.web.prompts), 1)
        self.assertEqual(len(set(run.web.posted)), len(run.web.posted))

    def test_interruption_after_rebuild_before_sending(self):
        run = self.delayed()
        with patch.object(discord, 'post', side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.start(run)
        self.finished(run)

    def test_missing_first_journal_write_retries(self):
        run = self.pipeline()
        with patch.object(discord, 'atomic_write', side_effect=OSError('synthetic')):
            self.start(run)
        self.assertFalse(run.web.posted)
        self.assertFalse(run.read('latest_status.json')['status']['discord']['ok'])
        self.finished(run)

    def test_rebuild_with_damaged_status_keeps_the_file_and_sends(self):
        run = self.delayed()
        path = run.root / 'data' / 'latest_status.json'
        path.write_text('{"unfinished"')
        self.finished(run)
        self.assertEqual(path.read_text(), '{"unfinished"')

    def test_interrupted_status_write_never_attaches_yesterdays_data(self):
        run = self.delayed()
        old = run.read('latest_status.json')
        old.update(brief_id='2026-01-09-daily', facts=[], calendar=[])
        old['status']['fred']['name'] = 'Previous day only'
        path = run.root / 'data' / 'latest_status.json'
        path.write_text(json.dumps(old))
        self.finished(run)
        self.assertNotIn('Previous day only', run.page('sources.html'))
        self.assertIn('Federal funds target range', run.page())
        self.assertEqual(json.loads(path.read_text()), old)

    def test_unreadable_delivery_record_blocks_a_blind_resend(self):
        run = self.delayed()
        path = run.root / 'data' / 'delivery' / 'discord.json'
        path.parent.mkdir(exist_ok=True)
        path.write_text('{"next": 1,')
        self.start(run)
        self.assertFalse(run.web.posted)
        self.assertEqual(path.read_text(), '{"next": 1,')
        self.assertEqual(run.read('runs.json')['publishing'], BID)
        self.assertIn('unreadable', run.read('latest_status.json')['status']['discord']['detail'])

    def test_changed_footer_after_interruption_does_not_repeat_the_digest(self):
        for partial in (True, False):
            with self.subTest(partial=partial):
                run = self.pipeline()
                if partial:
                    run.web.discord_errors = [None, 400]
                save = engine.save_json

                def interrupt(path, data):
                    if path.name == 'latest_status.json' and 'discord' in data['status']:
                        raise KeyboardInterrupt
                    save(path, data)

                with patch.object(engine, 'save_json', interrupt), self.assertRaises(KeyboardInterrupt):
                    self.start(run)
                original = run.read('delivery/discord.json')['parts']
                self.assertEqual(run.web.posted, original[:1] if partial else original)
                (run.root / 'data' / 'latest_status.json').write_text('{"status": {}}')
                self.finished(run)
                self.assertEqual(run.web.posted, original)

    def test_failed_install_keeps_the_complete_previous_site(self):
        run = self.pipeline()
        self.start(run)
        site = run.root / 'site'

        def published():
            return {p: p.read_bytes() for p in site.rglob('*') if p.is_file()}
        before, sent, replace = published(), list(run.web.posted), os.replace

        def fail(src, dest):
            if Path(dest) == site / 'record.html':
                raise OSError('synthetic')
            return replace(src, dest)

        with patch.object(sitegen.os, 'replace', fail):
            self.start(run, NOW + timedelta(days=1))
        self.assertEqual(run.web.posted, sent)
        self.assertEqual(published(), before)
        self.start(run)
        self.assertIn(site / 'b' / '2026-01-13-daily.html', published())
        self.assertGreater(len(run.web.posted), len(sent))

    def test_missing_archive_page_keeps_delivery_pending(self):
        run = self.pipeline()
        build = sitegen._build_pages

        def incomplete(site, *args):
            count = build(site, *args)
            (site / 'b' / (BID + '.html')).unlink()
            return count

        with patch.object(sitegen, '_build_pages', incomplete):
            self.start(run)
        self.assertFalse(run.web.posted)
        self.finished(run)

    def test_live_series_regression_is_visible_and_does_not_revive_a_withdrawn_value(self):
        run = self.pipeline()
        old = {'generated_utc': (NOW - timedelta(days=1)).isoformat(), 'fred': {'DGS10': block('2026-01-09', 4.5)}}
        (run.root / 'saved.json').write_text(json.dumps(old))
        s = {'fred': {'DGS10': block('2026-01-08', 4.0)}}
        sources.recover(s, run.root, NOW, validate=sources.validate_sources)
        self.assertEqual(s['fred']['DGS10']['observations'][-1]['value'], 4.0)
        self.assertEqual(s['reused'], {})
        self.assertTrue(any(all(x in w for x in ('DGS10', '2026-01-08', '2026-01-09')) for w in s['warnings']))


if __name__ == '__main__':
    unittest.main()
