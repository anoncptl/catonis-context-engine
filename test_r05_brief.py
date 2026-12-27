"""Developments, evidence levels, storylines, policy fields and damaged archives. Synthetic data, no network."""
import json
import unittest

import context_engine as engine
from engine_case import DAY, NOW, EngineCase
from test_r00_auto_claude import FACTS


def development(**changes):
    return {'title': 'Oil producers discuss output', 'what_happened': 'Producers met.', 'why_it_matters': 'Energy costs may fall.', 'topic': 'commodities and energy',
            'region': 'Global', 'what_changed': 'First mention.', 'uncertain': 'The size of any change.', 'status': 'new', 'evidence': 'verified',
            'supporting_fact_ids': ['F2'], **changes}


def answer(*developments, **extra):
    return {'headline': 'Oil producers meet', 'what_happened': {'summary': 'Producers met.'}, 'developments': list(developments), **extra}


class DevelopmentTests(EngineCase):
    def make(self, *replies, s=None, day=DAY, slot='daily'):
        self.calls = self.answers(*replies)
        self.ledger = engine.scoring.Ledger(engine.LEDGER_FILE)
        return engine.make_brief(NOW, slot, day, [], {'status': {}, **(s or {})}, self.ledger, FACTS, None, None, {}, {})

    def test_the_evidence_level_never_exceeds_the_inputs(self):
        for claimed, refs, inputs, expected in (('verified', ['F2'], {}, 'verified'), ('verified', ['F99'], {}, 'reported'), ('verified', [], {'fed': ['x']}, 'reported'),
                                                ('official', [], {}, 'reported'), ('official', [], {'central_banks': ['x']}, 'official'),
                                                ('unconfirmed', ['F2'], {}, 'unconfirmed'), ('certain', ['F2'], {}, 'reported'), (None, [], {}, 'reported')):
            with self.subTest(claimed=claimed, refs=refs, inputs=inputs):
                made = {'developments': [development(evidence=claimed, supporting_fact_ids=refs)]}
                self.assertEqual(engine.clean_developments(made, {'F1', 'F2'}, bool(inputs)), {})
                self.assertEqual(made['developments'][0]['evidence'], expected)
                self.assertEqual(made['developments'][0]['supporting_fact_ids'], [r for r in refs if r != 'F99'])

    def test_incomplete_entries_go_and_repeats_are_merged(self):
        made = {'developments': [development(), development(title='Oil producers discuss the output'), development(title='Other', why_it_matters='12.5'), 'text', None,
                                 development(title='Yields rise', price_target=5)]}
        faults = engine.clean_developments(made, {'F2'})
        self.assertEqual([d['title'] for d in made['developments']], ['Oil producers discuss output', 'Yields rise'])
        self.assertNotIn('price_target', made['developments'][1])
        self.assertIn('entry 3 left out: missing or invalid why_it_matters', faults['developments'])
        titles = ('Oil', 'Trade', 'Wages', 'Housing', 'Banks', 'Metals', 'Shipping', 'Taxes')
        many = {'developments': [development(title=t) for t in titles]}
        engine.clean_developments(many, set())
        self.assertEqual(len(many['developments']), engine.MAX_DEVELOPMENTS)

    def test_a_malformed_list_costs_neither_the_briefing_nor_the_rest(self):
        made = self.make(*[answer(expectations='text', monetary_policy={'summary': 'Rates are on hold.', 'invented': 'x', 'divergence': 5}, cross_asset='Calm.', developments='F1')] * 2)
        self.assertNotIn('developments', made)
        self.assertEqual(made['monetary_policy'], {'summary': 'Rates are on hold.'})
        self.assertEqual(made['cross_asset'], 'Calm.')
        self.assertEqual(set(made['field_problems']), {'developments', 'expectations', 'monetary_policy.divergence'})

    def test_a_correction_cannot_lose_valid_developments(self):
        made = self.make(answer(development(), watch_list='wrong type', uncertainties=['Output']), {'headline': 'Oil producers meet', 'watch_list': ['Oil']})
        self.assertEqual(made['developments'][0]['title'], development()['title'])
        self.assertEqual(made['uncertainties'], ['Output'])
        self.assertEqual(made['watch_list'], ['Oil'])

    def test_a_story_of_an_earlier_brief_is_not_new(self):
        first = self.make(answer(development()), day='2026-01-09')
        self.assertEqual((first['developments'][0]['status'], first['developments'][0]['first_seen']), ('new', '2026-01-09'))
        second = self.make(answer(development(title='Oil producers discuss output again'), development(title='Wages accelerate', status='strengthening')))
        oil, wages = second['developments']
        self.assertEqual((oil['status'], oil['first_seen']), ('continuing', '2026-01-09'))
        self.assertNotIn('what_changed', oil)  # it said "First mention."
        self.assertEqual(wages['status'], 'strengthening')
        self.assertNotIn('first_seen', wages)  # nothing in the archive supports a date

    def test_the_original_date_survives_later_briefs(self):
        items = [development()]
        archive = [{'id': 'a', 'made_utc': '2026-01-07T14:00:00+00:00', 'developments': [dict(development(), first_seen='2026-01-05')]}, {'id': 'b', 'made_utc': None, 'developments': 'x'}]
        engine.link_storylines(items, archive, 'c', DAY)
        self.assertEqual(items[0]['first_seen'], '2026-01-05')
        items = [development()]
        engine.link_storylines(items, [dict(archive[0], made_utc='2025-11-01T14:00:00+00:00')], 'c', DAY)
        self.assertEqual((items[0]['status'], items[0]['first_seen']), ('new', DAY))

    def test_the_brief_keeps_the_observations_it_was_written_from(self):
        made = self.make(answer(development(), snapshot=['forged']))
        saved = self.read(engine.BRIEFS_DIR / (made['id'] + '.json'))
        self.assertEqual(saved['snapshot'], FACTS)

    def test_new_text_fields_pass_the_number_check(self):
        reply = answer(development(why_it_matters='Costs may fall by 987.65.'), cross_asset='Oil at 876.54.')
        made = self.make(reply, reply)
        self.assertEqual({f['number'] for f in made['number_flags']}, {'987.65', '876.54'})

    def test_earlier_developments_reach_the_next_prompt(self):
        self.make(answer(development()), day='2026-01-09')
        self.make(answer(development()))
        self.assertIn('"title": "Oil producers discuss output"', self.calls.call_args.args[0][0]['content'])


class DamagedArchiveTests(EngineCase):
    def test_damaged_files_do_not_stop_a_run_and_stay_untouched(self):
        broken = engine.BRIEFS_DIR / '2026-01-08-daily.json'
        broken.write_text('{"id": "2026-01-08-daily", ')
        odd = engine.BRIEFS_DIR / '2026-01-07-daily.json'
        odd.write_text(json.dumps({'id': '2026-01-07-daily', 'what_happened': [], 'outlook': {'next_day': 'x'}, 'developments': [None, {'title': 5}], 'made_utc': 7}))
        (engine.POSTS_DIR / 'broken.json').write_text('[')
        before = broken.read_bytes(), odd.read_bytes()
        self.answers(answer(development(supporting_fact_ids=[])))
        self.scheduled_run()
        self.assertTrue((engine.BRIEFS_DIR / (DAY + '-daily.json')).is_file())
        self.assertEqual((broken.read_bytes(), odd.read_bytes()), before)


class SchemaTests(unittest.TestCase):
    def test_schema_and_validation_name_the_same_fields(self):
        schema = json.loads(engine.SCHEMA)
        self.assertEqual(set(schema['developments'][0]), {*engine.DEVELOPMENT_TEXT, *engine.DEVELOPMENT_NOTES, 'status', 'evidence', 'supporting_fact_ids'})
        self.assertEqual(set(schema['monetary_policy']), set(engine.POLICY_FIELDS))
        self.assertEqual(set(schema) - {'outlook'}, set(engine.BRIEF_TYPES))
        for key, choices in (('status', engine.DEVELOPMENT_STATUS), ('evidence', engine.EVIDENCE)):
            self.assertEqual(tuple(schema['developments'][0][key].split(' | ')), choices)


if __name__ == '__main__':
    unittest.main()
