import copy
import json
import os
import unittest
from pathlib import Path
from unittest.mock import patch

import discord
import minimal
import sitegen


def impact(**changes):
    item = {
        'development': 'Synthetic freight disruption',
        'transmission_mechanism': 'Higher input costs could compress hardware margins.',
        'significance': 'Material for equipment importers',
        'direction': 'Mixed',
        'horizon': 'Several weeks',
        'confidence': 'Moderate',
        'fact_ids': ['F1', 'F2'],
    }
    item.update(changes)
    return item


def facts():
    return [
        {'id': 'F1', 'label': 'Synthetic freight index', 'value': 102.0, 'unit': 'index',
         'group': 'Commodities', 'source': 'Synthetic survey', 'as_of': '2026-01-09'},
        {'id': 'F2', 'label': 'Synthetic input costs', 'value': 4.0, 'unit': '%',
         'group': 'Macro prints', 'source': 'Synthetic statistics', 'as_of': '2026-01-09'},
    ]


def horizon():
    return {'lower_pct': -1.0, 'upper_pct': 1.0, 'confidence': 'Low',
            'scenarios': [{'name': name, 'prob': prob, 'text': 'Conditional ' + name,
                           'invalidation': 'If the assumptions change.'}
                          for name, prob in [('bear', 20), ('base', 50), ('bull', 30)]]}


def brief():
    return {'id': '2026-01-12_daily', 'made_utc': '2026-01-12T14:00:00+00:00',
            'slot_label': 'Daily', 'ref_date': '2026-01-09',
            'headline': 'Global shipping developments',
            'what_happened': {'summary': 'A synthetic trade release was published.',
                              'macro': 'Export orders were revised.',
                              'geopolitics': 'Shipping negotiations resumed.'},
            'dominant_driver': 'Trade policy', 'driver_reason': 'The cost channel could matter.',
            'leader': 'Transport', 'leader_reason': 'Freight exposure is elevated.',
            'watch_list': ['Next trade release'], 'unconfirmed': ['Unverified port report'],
            'scheduled_events': [{'when_vienna': '14:30', 'event': 'Synthetic release'}],
            'number_flags': [], 'facts': facts(), 'nasdaq_impact': [impact()],
            'outlook': {'next_day': horizon()}, 'fan_reason': 'Conditional legacy explanation.'}


def card_text(b):
    embed = discord.card(b)['embeds'][0]
    return '\n'.join([embed['title'], embed['description']] + [f['name'] + '\n' + f['value'] for f in embed['fields']])


def views(b):
    return [minimal.render(b), sitegen.render_brief(b), '\n'.join(discord.messages(b)), card_text(b)]


def units(s):
    return len(s.encode('utf-16-le')) // 2


class GlobalPresentationTests(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, {}, clear=True)
        env.start()
        self.addCleanup(env.stop)
        network = patch.object(discord.urllib.request, 'urlopen', side_effect=AssertionError('Unexpected network request'))
        self.network = network.start()
        self.addCleanup(network.stop)

    def test_global_first_complete_impact_and_legacy_forecast(self):
        b = brief()
        original = copy.deepcopy(b)
        for output in views(b):
            with self.subTest(output=output[:70]):
                self.assertLess(output.index('Global Briefing'), output.index('Nasdaq Intelligence'))
                self.assertLess(output.index('Export orders were revised.'), output.index('Nasdaq Intelligence'))
                self.assertLess(output.index('Interpretation'), output.index('Nasdaq Intelligence'))
                self.assertLess(output.index('Nasdaq Intelligence'), output.index('Synthetic freight disruption'))
                self.assertLess(output.index('Synthetic freight disruption'), output.index('Legacy Nasdaq-100 outlook'))
                for fragment in ('Observations', 'Unconfirmed', 'Higher input costs', 'Material for equipment importers',
                                 'Mixed', 'Several weeks', 'Moderate', 'F1, F2', 'Conditional'):
                    self.assertIn(fragment, output)
        self.assertIn('Bear 20%', minimal.render(b))
        self.assertIn('20%', sitegen.render_brief(b))
        self.assertIn('20%', '\n'.join(discord.messages(b)))
        self.assertEqual(original, b)

    def test_global_independent_of_market_data(self):
        b = {'headline': 'Regional supply update', 'what_happened': {'macro': 'Synthetic import survey.'}}
        for output in views(b):
            self.assertIn('Global Briefing', output)
            self.assertIn('Synthetic import survey.', output)
            self.assertIn('Nasdaq Intelligence', output)
            self.assertNotIn('Legacy Nasdaq-100 outlook', output)
            self.assertNotIn('20%', output)
            self.assertNotIn('FRED NASDAQ100', output)
        page = minimal.render(b, {'facts': [{'id': 'F9', 'source': 'FRED NASDAQ100', 'value': 12345,
                                             'label': 'Synthetic index', 'group': 'Markets'}]})
        self.assertLess(page.index('Nasdaq Intelligence'), page.index('12,345.0'))
        self.assertNotIn('US Treasury and TreasuryDirect', page)

    def test_legacy_and_reference_only(self):
        b = brief()
        del b['nasdaq_impact'], b['facts']
        b['outlook']['next_week'] = {'reference_only': True, 'source_brief': 'earlier-run'}
        for output in views(b):
            self.assertIn('Global shipping developments', output)
            self.assertIn('Legacy Nasdaq-100 outlook', output)
            self.assertIn('historical comparison only', output)
            self.assertNotIn('Synthetic freight disruption', output)
        html = minimal.render(b, None, '../')
        for name in ('index', 'record', 'archive', 'sources'):
            self.assertIn('href="../%s.html"' % name, html)
        self.assertIn('href="../record.html"', sitegen.render_brief(b, '../'))

    def test_unknown_ambiguous_and_malformed_references(self):
        for refs in (['F1', 'F99'], ['F1', []], [], 'F1', None, [True], ['F0'], ['F1 '], ['F1\n'], ['F1<script>']):
            b = brief()
            b['nasdaq_impact'] = [impact(fact_ids=refs)]
            for output in views(b):
                self.assertNotIn('Synthetic freight disruption', output, repr(refs))
                self.assertIn('Export orders were revised.', output)
        b = brief()
        b['facts'].append(dict(b['facts'][0]))
        for output in views(b):
            self.assertNotIn('Synthetic freight disruption', output)
        b = brief()
        self.assertNotIn('Synthetic freight disruption', minimal.render(b, {'facts': facts()[:1]}))
        self.assertNotIn('Synthetic freight disruption', minimal.render(b, {'facts': []}))
        self.assertNotIn('Synthetic freight disruption', minimal.render(b, {'facts': 'invalid'}))

    def test_missing_table_keeps_citations_explicitly_unchecked(self):
        b = brief()
        del b['facts']
        item = b['nasdaq_impact'][0]
        item['mechanism'] = item.pop('transmission_mechanism')
        item['supporting_fact_ids'] = item.pop('fact_ids')
        for output in views(b):
            self.assertIn('Cited fact IDs (table unavailable)', output)
            self.assertIn('F1, F2', output)
        self.assertIn('Higher input costs', minimal.render(b, {'facts': facts()}))
        self.assertNotIn('table unavailable', minimal.render(b, {'facts': facts()}))
        self.assertNotIn('Synthetic freight disruption', minimal.render(b, {'facts': facts()[:1]}))

    def test_malformed_nested_data_does_not_hide_valid_entries(self):
        b = brief()
        b.update({'made_utc': [], 'what_happened': ['bad'], 'unconfirmed': ['Kept', None, {}],
                  'dominant_driver': {}, 'leader': False, 'watch_list': 'invalid',
                  'posts_used': [None], 'scheduled_events': [None, {}, {'event': 'Retained event'}],
                  'overlap_with_previous': {'continuing': 3}, 'number_flags': [None, {}],
                  'outlook': {'next_day': 'wrong'}, 'fan_reason': [],
                  'nasdaq_impact': [None, 42, {}, impact(confidence={}), impact(direction=''),
                                    impact(development='Only complete row', transmission_mechanism='Conditional channel')]})
        for output in views(b):
            self.assertIn('Only complete row', output)
            self.assertIn('Retained event', output)
            self.assertNotIn('Synthetic freight disruption', output)
            self.assertNotIn('Legacy Nasdaq-100 outlook', output)
        self.assertIn('Only complete row', minimal.render(b, {'earnings': [None, {}], 'ndx_recent': True}))
        for value in (None, [], 'invalid', 5):
            for output in views(value):
                self.assertIn('Global Briefing', output)
                self.assertIn('Nasdaq Intelligence', output)

    def test_bad_forecast_keeps_existing_ungradable_warning(self):
        b = brief()
        b['outlook']['next_day']['lower_pct'] = 3.0
        for output in (minimal.render(b), sitegen.render_brief(b)):
            self.assertIn('Legacy Nasdaq-100 outlook', output)
            self.assertIn('not gradable', output)
            self.assertIn('invalid cut points', output)
        self.assertNotIn('NDX <', card_text(b))
        self.assertNotIn('NDX <', '\n'.join(discord.messages(b)))

    def test_html_escaping_and_external_links(self):
        b = brief()
        b['headline'] = '<script>alert(1)</script>'
        b['nasdaq_impact'][0]['development'] = '<img src=x onerror=alert(1)> & trade'
        b['nasdaq_impact'][0]['direction'] = 'Mixed <strong>risk</strong>'
        b['posts_used'] = [{'title': '<svg onload=bad>', 'url': 'javascript:alert(1)'},
                           {'title': 'Valid', 'url': 'https://example.invalid/a?x=1&y=2'}]
        for output in (minimal.render(b, prefix='javascript:bad'), sitegen.render_brief(b, 'javascript:bad')):
            self.assertIn('&lt;script&gt;', output)
            self.assertIn('&lt;img', output)
            self.assertIn('&lt;strong&gt;risk', output)
            self.assertNotIn('<script>alert', output)
            self.assertNotIn('<img src=x', output)
            self.assertNotIn('href="javascript:', output)
        self.assertIn('https://example.invalid/a?x=1&amp;y=2', sitegen.render_brief(b))
        status = {'facts': facts() + [None, {}], 'earnings': [None], 'edgar': [False],
                  'fed': [{'title': '<unsafe>', 'link': 'data:text/html,bad', 'time_vienna': '08:00'}],
                  'headlines': [{'headline': 'Headline', 'link': 'javascript:bad'}],
                  'status': {'one': {'name': 'Synthetic', 'ok': True, 'detail': 'available'}, 'bad': []}}
        html, ok, total = sitegen.render_status(status)
        self.assertEqual((ok, total), (1, 1))
        self.assertIn('F1', html)
        self.assertIn('&lt;unsafe&gt;', html)
        self.assertNotIn('href="data:', html)
        self.assertNotIn('href="javascript:', html)

    def test_archive_pages_use_historical_brief_without_latest_facts(self):
        b = brief()
        del b['facts']
        old = copy.deepcopy(b)
        old['id'] = 'old run'
        old['made_utc'] = 'invalid'
        old.pop('nasdaq_impact')
        written = {}
        def capture(path, data, *args, **kwargs):
            written[str(path)] = data
            return len(data)
        root = Path('synthetic-site')
        with patch.object(Path, 'write_text', new=capture):
            count = sitegen._build_pages(root, [old, b, {'id': '../outside'}], {'facts': facts()[:1]}, [], '', 0, 0, b)
        self.assertEqual(count, 2)
        self.assertIn('b/old%20run.html', written[str(root / 'archive.html')])
        self.assertIn('b/2026-01-12_daily.html', written[str(root / 'archive.html')])
        self.assertNotIn('Synthetic freight disruption', written[str(root / 'index.html')])
        archived = written[str(root / 'b' / '2026-01-12_daily.html')]
        self.assertIn('Cited fact IDs (table unavailable)', archived)
        self.assertIn('href="../archive.html"', archived)
        self.assertIn('Global Briefing', written[str(root / 'b' / 'old run.html')])
        self.assertIn('Legacy Nasdaq-100 outlook', written[str(root / 'record.html')])
        self.assertFalse(any('outside' in path for path in written))

    def test_discord_neutralizes_untrusted_markup_and_bounds_messages(self):
        b = brief()
        attack = '@everyone <@123> **bold** `code` [open](https://example.invalid/x)\n## forged'
        b['headline'] = attack
        b['nasdaq_impact'][0]['development'] = attack
        b['what_happened']['summary'] = '🌍' * 3100 + 'Z' * 4500
        b['driver_reason'] = 'A' * 4000
        b['leader_reason'] = 'B' * 4000
        b['watch_list'] = ['Q' * 3000]
        b['scheduled_events'] = [{'event': 'R' * 3000}]
        msgs = discord.messages(b)
        self.assertGreater(len(msgs), 2)
        self.assertTrue(all(0 < units(msg) <= discord.LIMIT for msg in msgs))
        combined = '\n'.join(msgs)
        self.assertEqual(combined.count('🌍'), 3100)
        self.assertEqual(combined.count('Z'), 4500)
        self.assertIn('Nasdaq Intelligence', combined)
        payload = discord.card(b)
        self.assertEqual(payload['allowed_mentions'], {'parse': []})
        embed = payload['embeds'][0]
        self.assertLessEqual(len(embed['fields']), 25)
        size = units(embed['title']) + units(embed['description']) + units(embed['footer']['text'])
        for field in embed['fields']:
            self.assertTrue(0 < units(field['value']) <= 1024)
            self.assertTrue(0 < units(field['name']) <= 256)
            size += units(field['name']) + units(field['value'])
        self.assertLessEqual(size, 6000)
        for output in (combined, card_text(b)):
            for fragment in ('@everyone', '<@123>', '**bold**', '`code`', 'https://example.invalid/x', '\n## forged'):
                self.assertNotIn(fragment, output)
        self.network.assert_not_called()

    def test_post_preserves_webhook_contract_with_mock_transport(self):
        b = brief()
        self.assertIn('not set up', discord.post(b))
        self.network.assert_not_called()
        with patch.dict(os.environ, {'DISCORD_WEBHOOK_URL': 'https://discord.invalid/synthetic'}, clear=True), \
             patch.object(discord.urllib.request, 'urlopen') as transport, patch.object(discord.time, 'sleep'):
            result = discord.post(b, scrub=lambda value: value.replace('Synthetic freight', 'Redacted freight'))
        self.assertIn('posted', result)
        self.assertTrue(transport.called)
        contents = []
        for call in transport.call_args_list:
            request = call.args[0]
            body = json.loads(request.data.decode())
            self.assertEqual(request.get_method(), 'POST')
            self.assertEqual(body['allowed_mentions'], {'parse': []})
            self.assertEqual(body['flags'], 4)
            self.assertLessEqual(units(body['content']), 2000)
            contents.append(body['content'])
        output = '\n'.join(contents)
        self.assertIn('Redacted freight disruption', output)
        self.assertLess(output.index('Global Briefing'), output.index('Nasdaq Intelligence'))


if __name__ == '__main__':
    unittest.main()
