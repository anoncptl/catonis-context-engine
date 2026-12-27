"""Global-first prompt, nasdaq_impact validation and the legacy outlook label. Offline, synthetic data only."""
import json
import unittest

import context_engine as engine
from engine_case import DAY, NOW, REF, EngineCase, horizon

FACTS = [{'id': 'F1', 'group': 'Rates', 'label': 'Synthetic long yield', 'value': 4.25, 'unit': '%',
          'change': None, 'as_of': REF, 'source': 'Synthetic'},
         {'id': 'F2', 'group': 'Commodities', 'label': 'Synthetic oil price', 'value': 71.5, 'unit': 'USD',
          'change': None, 'as_of': REF, 'source': 'Synthetic'}]
IMPACT_FIELDS = {'development', 'transmission_mechanism', 'significance', 'direction', 'horizon', 'confidence',
                 'supporting_fact_ids'}


def impact(**changes):
    return {'development': 'Energy costs rose across importing economies.',
            'transmission_mechanism': 'Higher energy costs may keep policy rates up and weigh on valuations.',
            'significance': 'high', 'direction': 'negative', 'horizon': 'next_month', 'confidence': 'medium',
            'supporting_fact_ids': ['F1'], **changes}


def answer(**extra):
    return {'headline': 'Factory orders weaken as energy costs rise',
            'what_happened': {'summary': 'Factory orders weakened in several economies.',
                              'macro': 'Energy costs rose for importers.'},
            'outlook': {h: horizon() for h in ('next_day', 'next_week', 'next_month')}, **extra}


class GlobalFirstPrompt(EngineCase):
    def test_system_prompt_ranks_the_global_briefing_before_nasdaq(self):
        text = engine.SYSTEM
        self.assertLess(text.index('Global briefing first'), text.index('Nasdaq Intelligence second'))
        self.assertLess(text.index('Nasdaq Intelligence second'), text.index('legacy Nasdaq-100 outlook'))
        self.assertIn('as if the Nasdaq-100 did not exist', text)
        self.assertIn('Never imply that a region without data', text)
        self.assertNotIn('discretionary NQ', text)

    def test_inputs_put_official_data_before_legacy_nasdaq_and_cboe_blocks(self):
        prompt = engine.build_prompt({'now': NOW, 'slot': 'daily', 'ref_date': REF, 'memory': {}, 'briefs': [],
                                      'ledger_text': 'none', 'facts': FACTS, 'rates': None, 'structured': {},
                                      'posts': []})
        places = [prompt.index(h) for h in ('## FACTS', '## STRUCTURED DATA', '## LEGACY NASDAQ-100 OUTLOOK INPUTS',
                                            '## FORECAST RECORD', '## BASE RATES', '## CBOE POSTS')]
        self.assertEqual(places, sorted(places))
        self.assertNotIn('Base what_happened mainly on', prompt)
        self.assertIn('F1 | Synthetic long yield', prompt)

    def test_schema_describes_nasdaq_impact_between_narrative_and_outlook(self):
        schema = json.loads(engine.SCHEMA)
        self.assertEqual(set(schema['nasdaq_impact'][0]), IMPACT_FIELDS)
        keys = list(schema)
        self.assertLess(keys.index('what_happened'), keys.index('nasdaq_impact'))
        self.assertLess(keys.index('nasdaq_impact'), keys.index('outlook'))
        self.assertEqual(set(schema['what_happened']), set(engine.NARRATIVE_FIELDS))


class NasdaqImpact(EngineCase):
    def make(self, *replies):
        self.calls = self.answers(*replies)
        self.ledger = engine.scoring.Ledger(engine.LEDGER_FILE)
        return engine.make_brief(NOW, 'daily', DAY, [], {'status': {}}, self.ledger, FACTS, None, None, {}, {})

    def saved(self, made):
        return self.read(engine.BRIEFS_DIR / (made['id'] + '.json'))

    def test_valid_entry_is_normalized_and_saved_with_its_facts(self):
        entry = impact(direction=' Negative ', horizon='Next month', confidence='MEDIUM',
                       supporting_fact_ids=['F2', 'F1', 'F2'], probability=70, price_target='21500')
        reply = answer(nasdaq_impact=[entry])
        saved = self.saved(self.make(reply, reply))
        self.assertEqual(saved['nasdaq_impact'], [impact(supporting_fact_ids=['F2', 'F1'])])
        self.assertEqual(saved['impact_facts'], FACTS)
        self.assertNotIn('nasdaq_impact', saved.get('field_problems', {}))
        self.assertEqual(saved['number_flags'], [])

    def test_references_to_facts_that_were_not_supplied_are_removed(self):
        reply = answer(nasdaq_impact=[impact(supporting_fact_ids=['F99']), impact(supporting_fact_ids=['F1', 'F98'])])
        saved = self.saved(self.make(reply, reply))
        self.assertEqual(saved['nasdaq_impact'], [impact()])
        self.assertEqual([f['id'] for f in saved['impact_facts']], ['F1'])
        self.assertIn('F99', saved['field_problems']['nasdaq_impact'])
        self.assertIn('F98', saved['field_problems']['nasdaq_impact'])

    def test_malformed_entries_are_dropped_with_a_reason(self):
        cases = {'not an object': 'F1',
                 'null entry': None,
                 'no mechanism': {k: v for k, v in impact().items() if k != 'transmission_mechanism'},
                 'mechanism without words': impact(transmission_mechanism='12.5'),
                 'unknown direction': impact(direction='guaranteed rally'),
                 'numeric confidence': impact(confidence=0.9),
                 'references not a list': impact(supporting_fact_ids='F1'),
                 'references of the wrong type': impact(supporting_fact_ids=[None, 1, {'id': 'F1'}, ['F1']]),
                 'no references': impact(supporting_fact_ids=[])}
        for name, entry in cases.items():
            with self.subTest(name):
                reply = {'nasdaq_impact': [entry, impact()]}
                faults = engine.clean_impact(reply, {'F1', 'F2'})
                self.assertEqual(reply['nasdaq_impact'], [impact()])
                self.assertIn('entry 1 left out', faults['nasdaq_impact'])
                alone = {'nasdaq_impact': [entry]}
                self.assertIn('nasdaq_impact', engine.clean_impact(alone, {'F1', 'F2'}))
                self.assertNotIn('nasdaq_impact', alone)

    def test_missing_or_empty_list_is_not_a_fault(self):
        for reply in ({}, {'nasdaq_impact': []}):
            with self.subTest(reply=reply):
                before = dict(reply)
                self.assertEqual(engine.clean_impact(reply, set()), {})
                self.assertEqual(reply, before)

    def test_wrong_container_type_does_not_cost_the_global_briefing(self):
        reply = answer(nasdaq_impact='F1')
        saved = self.saved(self.make(reply, reply))
        self.assertNotIn('nasdaq_impact', saved)
        self.assertNotIn('impact_facts', saved)
        self.assertIn('nasdaq_impact', saved['field_problems'])
        self.assertEqual(saved['headline'], answer()['headline'])

    def test_repair_request_names_the_fault_and_accepts_the_correction(self):
        made = self.make(answer(nasdaq_impact=[impact(supporting_fact_ids=['F99'])]), answer(nasdaq_impact=[impact()]))
        self.assertEqual(made['nasdaq_impact'], [impact()])
        self.assertNotIn('nasdaq_impact', made.get('field_problems', {}))
        request = self.calls.call_args_list[1].args[0][-1]['content']
        self.assertIn('nasdaq_impact', request)
        self.assertIn('F99', request)

    def test_correction_of_another_field_cannot_lose_valid_entries(self):
        made = self.make(answer(nasdaq_impact=[impact()], watch_list='wrong type'), answer(watch_list=['Oil supply']))
        self.assertEqual(made['nasdaq_impact'], [impact()])
        self.assertEqual(made['watch_list'], ['Oil supply'])
        self.assertEqual([f['id'] for f in made['impact_facts']], ['F1'])

    def test_unsourced_price_in_a_mechanism_is_flagged(self):
        reply = answer(nasdaq_impact=[impact(transmission_mechanism='A move to 987.65 may weigh on valuations.')])
        made = self.make(reply, reply)
        self.assertIn('987.65', [f['number'] for f in made['number_flags']])

    def test_nasdaq_impact_alone_is_not_a_briefing(self):
        reply = {'nasdaq_impact': [impact()]}
        with self.assertRaises(RuntimeError):
            self.make(reply, reply)
        self.assertEqual(list(engine.BRIEFS_DIR.glob('*.json')), [])

    def test_outlook_is_marked_as_legacy_nasdaq_and_the_model_cannot_change_it(self):
        reply = answer(outlook_scope='global', impact_facts=['forged'])
        saved = self.saved(self.make(reply, reply))
        self.assertEqual(saved['outlook_scope'], 'legacy_nasdaq_100')
        self.assertNotIn('impact_facts', saved)
        self.assertEqual(sorted(saved['outlook']), sorted(x['horizon'] for x in self.ledger.items))

    def test_older_brief_without_new_fields_is_read_and_left_unchanged(self):
        old = engine.BRIEFS_DIR / '2026-01-08-daily.json'
        old.write_text(json.dumps({'id': '2026-01-08-daily', 'made_utc': '2026-01-08T14:00:00+00:00',
                                   'ref_date': '2026-01-07', 'headline': 'Older headline',
                                   'what_happened': {'summary': 'Older synthetic summary.'}, 'outlook': {}}))
        before = old.read_bytes()
        reply = answer()
        made = self.make(reply, reply)
        self.assertEqual(old.read_bytes(), before)
        self.assertIn('Older synthetic summary.', self.calls.call_args_list[0].args[0][0]['content'])
        self.assertNotIn('nasdaq_impact', made)
        self.assertNotIn('nasdaq_impact', made.get('field_problems', {}))
        self.assertEqual(made['outlook_scope'], 'legacy_nasdaq_100')


if __name__ == '__main__':
    unittest.main()
