"""The complete pipeline, data to brief to website to Discord, on synthetic services, and the pages it writes."""
import copy
import json
import re
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path
from unittest.mock import patch

import context_engine as engine
import minimal
import sitegen
from pipeline_case import NOW, Pipeline, sample_answer
from test_r00_auto_codex import brief as sample_brief, facts as sample_facts

VOID = {'meta', 'br', 'input', 'line', 'path', 'circle', 'rect', 'polygon', 'polyline'}


class Checker(HTMLParser):
    """Collects unbalanced tags, ids and links."""

    def __init__(self, text):
        super().__init__()
        self.open, self.errors, self.ids, self.links = [], [], [], []
        self.feed(text)
        self.errors += self.open

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        self.ids += [attrs['id']] if 'id' in attrs else []
        self.links += [attrs['href']] if 'href' in attrs else []
        if tag not in VOID:
            self.open.append(tag)

    def handle_startendtag(self, tag, attrs):
        pass

    def handle_endtag(self, tag):
        if tag not in VOID and (not self.open or self.open.pop() != tag):
            self.errors.append(tag)


class PipelineTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.run_ = Pipeline(folder.name)
        self.addCleanup(self.run_.close)
        self.web = self.run_.web

    def status(self):
        return self.run_.read('latest_status.json')['status']

    def status_of_sources(self):
        return [k for k in self.status() if k not in ('ai', 'discord')]

    def test_monthly_and_quarterly_values_name_their_period(self):
        self.run_.scheduled()
        dates = {f['source']: f['as_of'] for f in self.run_.read('latest_status.json')['facts']}
        self.assertEqual((dates['FRED PCOPPUSDM'], dates['FRED A191RL1Q225SBEA'], dates['FRED ICSA']), ('2025-11', '2025-Q3', '2026-01-07'))
        self.assertRegex(self.run_.page(), r'US GDP growth, annualised</td>.*?>Q3 2025</td>')

    def test_a_normal_day_reaches_every_output(self):
        self.run_.scheduled()
        saved = self.run_.read('briefs/2026-01-12-daily.json')
        self.assertEqual(saved['number_flags'], [])
        self.assertNotIn('field_problems', saved)
        self.assertEqual(len(saved['developments']), 4)
        self.assertEqual({x['horizon'] for x in self.run_.read('forecasts.json')}, {'next_day', 'next_week', 'next_month'})
        page, posted = self.run_.page(), '\n'.join(self.web.posted)
        for text in (saved['headline'], saved['developments'][0]['title'], saved['nasdaq_impact'][0]['transmission_mechanism'], 'US consumer price index'):
            self.assertIn(text, page)
            self.assertIn(text, posted)
        self.assertLessEqual(len(self.web.posted), 3)
        for anchor in ('briefing', 'developments', 'policy', 'markets', 'economy', 'calendar', 'nasdaq', 'outlook', 'record', 'quality'):
            self.assertIn('id="%s"' % anchor, page)
        self.assertLess(page.index('id="markets"'), page.index('id="nasdaq"'))
        self.assertNotIn('synthetic-key', json.dumps(self.web.prompts) + page + posted)
        count = re.search(r'\d+ of \d+ sources worked', posted).group()  # the AI call and the Discord post are not sources
        self.assertEqual(count, '%d of %d sources worked' % (len(self.status_of_sources()) - 2, len(self.status_of_sources())))
        self.assertEqual(page.count(count), 2)
        self.assertIn(count.split(' sources')[0] + ' working', self.run_.page('sources.html'))

    def test_the_model_sees_the_world_and_not_only_the_us(self):
        self.run_.scheduled()
        prompt = self.web.prompts[0]
        for text in ('Euro area 10-year government yield (AAA)', 'Japanese yen per US dollar', 'ECB deposit facility rate', 'Chicago Fed financial conditions', 'US total public debt',
                     '"bank": "Bank of Japan"', '"currency": "GBP"'):
            self.assertIn(text, prompt)
        self.assertNotIn('"utc"', prompt)

    def test_three_days_build_an_archive_with_storylines_and_grades(self):
        for day in (8, 9, 12):
            self.run_.at(datetime(2026, 1, day, 14, tzinfo=timezone.utc)).scheduled()
        saved = self.run_.read('briefs/2026-01-12-daily.json')
        self.assertEqual({(d['status'], d['first_seen']) for d in saved['developments'][:2]}, {('continuing', '2026-01-08')})
        self.assertEqual(sum(x['status'] == 'resolved' for x in self.run_.read('forecasts.json')), 2)
        site = self.run_.root / 'site'
        for path in site.rglob('*.html'):
            page = Checker(path.read_text())
            self.assertEqual(page.errors, [], path)
            self.assertEqual(len(page.ids), len(set(page.ids)), path)
            for link in page.links:
                if link.startswith('#'):
                    self.assertIn(link[1:], page.ids, path)
                elif not link.startswith('http'):
                    self.assertTrue((path.parent / link).is_file(), (path, link))
            self.assertNotRegex(path.read_text(), r'(?:src|href)="(?:https?:)?//(?:fonts|cdn)')

    def test_an_archived_page_cites_its_own_facts_after_ids_were_renumbered(self):
        self.run_.at(datetime(2026, 1, 9, 14, tzinfo=timezone.utc)).scheduled()
        old = self.run_.read('briefs/2026-01-09-daily.json')
        cited = {f['id']: f for f in old['impact_facts']}
        self.web.down['home.treasury.gov'] = 404  # the next run numbers its facts differently
        for path in (self.run_.root / 'data' / 'structured').glob('*.json'):
            path.unlink()
        self.run_.at(NOW).scheduled()
        newer = {f['id']: f for f in self.run_.read('latest_status.json')['facts']}
        self.assertTrue(any(newer.get(i, {}).get('label') != f['label'] for i, f in cited.items()), 'the ids did not move')
        page = self.run_.page('b/2026-01-09-daily.html')
        for f in cited.values():
            self.assertIn(minimal.e(minimal.fact_text(f)), page)
        self.assertNotIn('table unavailable', page)

    def test_a_dead_provider_is_filled_from_the_day_before_and_named(self):
        self.run_.at(datetime(2026, 1, 9, 14, tzinfo=timezone.utc)).scheduled()
        self.web.down.update({'home.treasury.gov': 503, 'data-api.ecb.europa.eu': TimeoutError('slow')})
        self.run_.at(NOW).scheduled()
        st = self.run_.read('latest_status.json')
        self.assertEqual(set(st['reused']), {'treasury', 'ecb'})
        self.assertFalse(st['status']['treasury']['ok'])
        self.assertIn('Filled from an earlier run: 2 parts', self.run_.page())
        self.assertIn('saved copy from 2026-01-09', self.web.prompts[-1])
        self.assertTrue(self.status()['ai']['ok'])

    def test_no_data_at_all_still_gives_an_honest_brief(self):
        for host in ('fred', 'treasury', 'ecb', 'bls', 'federalreserve', 'faireconomy', 'sec.gov', 'kalshi', 'polymarket', 'cftc', 'gdelt', 'google', 'cboe', 'bankofengland', 'boj'):
            self.web.down[host] = TimeoutError('offline')
        self.web.answers = [{'headline': 'No market data is available today', 'what_happened': {'summary': 'The sources could not be reached.'}}]
        self.run_.scheduled()
        self.assertIn('none available this run. Do not invent any data.', self.web.prompts[0])
        self.assertNotIn('snapshot', self.run_.read('briefs/2026-01-12-daily.json'))
        self.assertIn('No market data is available today', self.run_.page())
        self.assertIn('No separate impact assessment available.', '\n'.join(self.web.posted))

    def test_a_failed_model_keeps_the_last_briefing_and_says_so(self):
        self.run_.at(datetime(2026, 1, 9, 14, tzinfo=timezone.utc)).scheduled()
        self.web.posted.clear()
        self.web.down['api.anthropic.com'] = 401
        self.run_.at(NOW).scheduled()
        page = self.run_.page()
        self.assertIn('The run of Monday 12 January, 15:00 could not produce a new briefing', page)
        self.assertIn('Friday 09 January 2026', page)
        self.assertEqual(self.web.posted, [])
        self.web.down.clear()
        self.run_.scheduled()  # the same slot can be started again
        self.assertNotIn('could not produce', self.run_.page())
        self.assertTrue(self.web.posted)

    def test_an_interrupted_discord_post_is_finished_by_the_next_start(self):
        self.web.discord_errors = [None, 400]
        self.run_.scheduled()
        self.assertFalse(self.status()['discord']['ok'])
        self.assertEqual(len(self.web.posted), 1)
        prompts = len(self.web.prompts)
        self.run_.scheduled()
        self.assertTrue(self.status()['discord']['ok'])
        self.assertEqual(len(self.web.prompts), prompts, 'a second brief was requested')
        self.assertEqual(self.web.posted, self.run_.read('delivery/discord.json')['parts'])
        self.run_.scheduled()
        self.assertEqual(len(self.web.posted), len(set(self.web.posted)))

    def test_runs_log_names_the_failed_sources(self):
        self.web.down['data-api.ecb.europa.eu'] = 404
        self.run_.scheduled()
        self.assertIn('ecb', self.run_.read('runs.json')['log'][-1]['failed'])


class PageTests(unittest.TestCase):
    def test_boards_state_dates_units_and_old_values(self):
        rows = [{'id': 'F1', 'label': 'Federal funds target range, upper limit', 'value': 3.75, 'unit': '%', 'source': 'FRED DFEDTARU', 'as_of': '2026-01-09', 'change': None},
                {'id': 'F2', 'label': 'Federal Reserve total assets', 'value': 6.573, 'unit': '$ trillion', 'source': 'FRED WALCL', 'as_of': '2025-11-05', 'change': '-0.10%', 'stale': True}]
        html = minimal.boards_html(rows, minimal.POLICY_BOARDS)
        for text in ('3.75%', '9 Jan', '$6.57tn', '−0.10%', 'old value', '5 Nov'):
            self.assertIn(text, html)
        self.assertEqual(minimal.boards_html([], minimal.POLICY_BOARDS), '')
        self.assertEqual(minimal.boards_html([None, {'source': 'FRED WALCL', 'value': 'x'}], minimal.POLICY_BOARDS), '')

    def test_every_board_entry_names_an_existing_series(self):
        import sources
        known = {'FRED ' + s for s in (*sources.WORLD_SERIES, *sources.SERIES, *sources.MONTHLY_SERIES)} | {'Cboe ' + s for s in sources.CBOE_INDICES} | {'BLS ' + s for s in sources.BLS_SERIES} | {
            'ECB ' + s for s in ('EURUSD', 'USDJPY', 'GBPUSD', 'USDCNY', 'EA2Y', 'EA10Y')} | {'US Treasury', 'US Treasury Fiscal Data', 'computed from FRED', 'computed from Cboe/FRED'}
        for board in (minimal.MARKET_BOARDS, minimal.POLICY_BOARDS, minimal.ECONOMY_BOARDS, minimal.NASDAQ_BOARDS):
            for _, entries in board:
                for label, choices in entries:
                    for choice in choices:
                        self.assertIn(choice if isinstance(choice, str) else choice[0], known, label)

    def test_only_the_tables_of_the_brief_resolve_a_citation(self):
        b = sample_brief()
        b['impact_facts'] = b.pop('facts')
        moved = [dict(f, id={'F1': 'F2', 'F2': 'F1'}[f['id']]) for f in sample_facts()]
        for st in (None, {'facts': moved}, {'facts': []}):
            html = minimal.render(b, st)
            self.assertIn('Synthetic freight index 102.00, 2026-01-09, Synthetic survey; Synthetic input costs 4.00%', html)
            self.assertIn('Fact IDs: F1, F2', html)
        for table in ([], 'damaged', [dict(sample_facts()[0], value=1), *sample_facts()], sample_facts()[:1]):
            self.assertNotIn('Synthetic freight disruption', minimal.render(dict(b, impact_facts=table)))

    def test_malformed_new_fields_are_left_out(self):
        b = dict(sample_brief(), developments=[None, {'title': 5}, {'title': 'Only a title'}, {'title': 'Kept <b>', 'what_happened': 'x', 'status': [], 'evidence': 'proof', 'supporting_fact_ids': 'F1'}],
                 monetary_policy='x', cross_asset=[], expectations={'a': 1}, uncertainties=[3, 'Kept too'], snapshot='x', impact_facts=sample_facts())
        before = copy.deepcopy(b)
        html = minimal.render(b, {'consensus': [None, {'event': 5}], 'earnings': 'x', 'status': [], 'calendar': {}})
        self.assertEqual(b, before)
        self.assertIn('Kept &lt;b&gt;', html)
        self.assertIn('Evidence not stated', html)
        self.assertIn('Kept too', html)
        self.assertNotIn('Only a title', html)

    def test_a_damaged_status_or_record_costs_one_part_of_the_site(self):
        with tempfile.TemporaryDirectory() as folder:
            data, site = Path(folder) / 'data', Path(folder) / 'site'
            (data / 'briefs').mkdir(parents=True)
            (data / 'briefs' / 'a.json').write_text(json.dumps(dict(sample_brief(), id='a')))
            for name in ('latest_status.json', 'forecasts.json'):
                (data / name).write_text('{"cut')
            self.assertEqual(sitegen.build(data, site), 1)
            self.assertIn('Global shipping developments', (site / 'index.html').read_text())
            self.assertIn('could not be read', (site / 'record.html').read_text())
            self.assertEqual((data / 'forecasts.json').read_text(), '{"cut')

    def test_values_of_the_wrong_type_do_not_stop_the_site(self):
        with tempfile.TemporaryDirectory() as folder:
            run = Pipeline(folder)
            self.addCleanup(run.close)
            for day in (7, 8, 9):
                run.at(datetime(2026, 1, day, 14, tzinfo=timezone.utc)).scheduled()
            ledger, st = run.read('forecasts.json'), run.read('latest_status.json')
            graded = [x for x in ledger if x['status'] == 'resolved']
            self.assertEqual(len(graded), 2)
            graded[0]['end_date'] = [5]
            st['status']['fred'].update(name=7, ok=False)
            st['facts'][0].update(label=3, stale=True)
            st['checks'] = [{'what': ['x'], 'date': 1, 'a': 1, 'b': 2, 'agree': False, 'note': None}, {'what': 4, 'date': 1, 'a': 1, 'b': 2, 'agree': False, 'note': None}]
            data = run.root / 'data'
            (data / 'forecasts.json').write_text(json.dumps(ledger))
            (data / 'latest_status.json').write_text(json.dumps(st))
            (data / 'briefs' / 'long.json').write_text(json.dumps(dict(sample_brief(), id='x' * 300)))  # no file can have this name
            self.assertEqual(sitegen.build(data, run.root / 'site'), 3)
            self.assertIn('Not available: fred', run.page())
            self.assertIn('Graded forecasts', run.page('record.html'))

    def test_text_has_enough_contrast_in_both_themes(self):
        import design

        def light(color):
            color = color if len(color) == 7 else '#' + ''.join(c * 2 for c in color[1:])
            parts = [int(color[i:i + 2], 16) / 255 for i in (1, 3, 5)]
            return sum(w * (c / 12.92 if c <= .03928 else ((c + .055) / 1.055) ** 2.4) for w, c in zip((.2126, .7152, .0722), parts))
        for selector in (':root', 'html.paper'):
            block = re.search(re.escape(selector) + r'\{([^}]*)\}', design.CSS).group(1)
            colors = dict(re.findall(r'--(\w+):(#\w+)', block))
            for name in ('fg', 'mid', 'dim', 'warn', 'up', 'down'):
                high, low = sorted((light(colors[name]), light(colors['bg'])), reverse=True)
                self.assertGreaterEqual((high + .05) / (low + .05), 4.5, (selector, name))


class SampleTests(unittest.TestCase):
    def test_the_sample_answer_is_complete(self):
        reply = sample_answer('## FACTS\nF1 | ECB deposit facility rate | 2.0 % | as of 2026-01-09 | FRED ECBDFR\n\n## STRUCTURED DATA')
        self.assertEqual(set(engine.BRIEF_TYPES) | {'outlook'}, set(reply) | {'overlap_with_previous'})

    def test_the_preview_is_marked_as_synthetic(self):
        import make_preview
        with tempfile.TemporaryDirectory() as folder, patch('builtins.print'):
            make_preview.main(folder)
            pages = list(Path(folder).rglob('*.html'))
            self.assertEqual(len(pages), 7)
            self.assertTrue(all('Preview with synthetic data' in p.read_text() for p in pages))
            self.assertIn('# Catonis', (Path(folder) / 'discord_sample.md').read_text())


if __name__ == '__main__':
    unittest.main()
