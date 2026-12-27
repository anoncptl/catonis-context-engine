"""E1: a cancelled or moved release keeps no other date in any text, on either page, in the digest or in a later prompt."""
import json
import unittest
from datetime import date

import facts
from test_r05_cycle3 import Case, DAY, NOW, Events, cpi, ics

PPI = Events.PPI
del Events
BID = 'briefs/2026-01-12-daily.json'
CANCELLED, MOVED = ics(cpi('20260113', 'STATUS:CANCELLED'), PPI), ics(cpi('20260113'), cpi('20260115', 'SEQUENCE:2'), PPI)
CLAIMS = ('The consumer price report is due on Tuesday', 'US consumer prices are due on Tuesday', 'Tuesday’s inflation report could change')


def row(event, when, source):
    return {'event': event, 'when_vienna': when, 'when_new_york': when, 'source': source, 'utc': '2026-01-13T13:30:00+00:00'}


class Sentences(unittest.TestCase):
    MONDAY = date(2026, 1, 12)
    GONE = {'generated_utc': NOW.isoformat(), 'calendar_passed': [], 'consensus': [{'event': 'CPI y/y', 'currency': 'GBP', 'when_vienna': 'Wed 14 Jan 08:00'}],
            'calendar': [row('Producer Price Index', 'Wed 14 Jan 14:30', facts.BLS), row('FOMC decision', 'Wed 21 Jan 20:00', facts.FOMC)]}
    LATER = {**GONE, 'calendar': GONE['calendar'] + [row('Consumer Price Index', 'Thu 15 Jan 14:30', facts.BLS)]}

    def withheld(self, text, s, today=MONDAY, written=None, **context):
        return bool(facts.date_check(s, today, written)(text, **context))

    def test_other_dates_are_found_in_common_phrasings(self):
        for text in ('The consumer price report is due on Tuesday.', 'Tuesday’s CPI could delay Fed rate cuts.', 'On Tuesday, the BLS publishes the consumer price index.',
                     'The CPI is out tomorrow.', 'CPI is due on Jan. 13.', 'Markets await US CPI on 13 January.', 'US consumer prices and bank earnings are due on Tuesday.',
                     'The CPI release was moved to Tuesday.', 'CPI is due Tuesday, two days before Thursday\'s retail sales.', 'After Tuesday\'s inflation data, attention turns to the Fed.',
                     'The Fed meets on Thursday 15 January.', 'BLS publishes CPI at 8:30 a.m. ET on Tuesday.'):
            for s in (self.GONE, self.LATER):
                with self.subTest(text=text, listed=len(s['calendar'])):
                    self.assertTrue(self.withheld(text, s))

    def test_correct_and_undecidable_dates_stay(self):
        for text in ('The consumer price report was cancelled and is no longer due on Tuesday.', 'UK CPI is due on Wednesday.', 'Producer prices are due on Wednesday.',
                     'Wednesday\'s inflation report covers producer prices.', 'The Fed decides on 21 January.', 'The two-day Fed meeting starts on Tuesday 20 January.',
                     'The Fed decision is due on 28 January.', 'Bond yields rose on Tuesday as the Fed decision approaches.', 'The FOMC minutes are due on Wednesday.',
                     'Core CPI stood at 2.6% in December.', 'German consumer prices are due on Friday.', 'Stocks fell on Friday while CPI remains the focus.',
                     'Retail sales are due on Friday.', 'The ECB meets on Thursday.', 'Consumer price expectations are due on Friday.'):
            for s in (self.GONE, self.LATER):
                with self.subTest(text=text, listed=len(s['calendar'])):
                    self.assertFalse(self.withheld(text, s))
        for text in ('CPI is due on Thursday.', 'CPI was moved from Tuesday to Thursday.', 'CPI and PPI are due this week.', 'Retail sales on Tuesday, CPI on Thursday.',
                     'Producer and consumer prices are due on Wednesday and Thursday.'):
            with self.subTest(text=text):
                self.assertFalse(self.withheld(text, self.LATER))

    def test_a_report_of_last_week_is_not_an_unlisted_one(self):
        wednesday = date(2026, 1, 14)
        for text in ('Payrolls grew by 50,000 in Friday\'s jobs report.', 'Friday\'s jobs report, which showed 50,000 new jobs, could support rate cuts.',
                     'Core inflation eased, Tuesday\'s CPI report showed.', 'Tuesday\'s CPI report still weighs on bonds.'):
            with self.subTest(text=text):
                self.assertFalse(self.withheld(text, self.GONE, wednesday))
        self.assertTrue(self.withheld('Tuesday\'s CPI report could move bonds after prices rose in November.', self.GONE))

    def test_a_calendar_part_that_failed_decides_nothing(self):
        self.assertFalse(self.withheld('US consumer prices are due on Tuesday.', {**self.GONE, 'calendar_failed': [facts.BLS]}))

    def test_a_release_that_is_out_today_was_not_cancelled(self):
        out = {**self.GONE, 'calendar_passed': [row('Consumer Price Index', 'Tue 13 Jan 14:30', facts.BLS)]}
        text, tuesday = 'US consumer prices are due on Tuesday.', date(2026, 1, 13)
        self.assertEqual([self.withheld(text, s, tuesday, self.MONDAY) for s in (out, self.GONE)], [False, True])

    def test_a_later_sentence_about_the_report_and_the_region_of_an_entry_count(self):
        found = []
        entry = {'title': 'US consumer prices are the next test', 'what_happened': 'Bonds are calm. The report is due on Tuesday. Core inflation is 2.6%.'}
        kept = facts.without_contradicted(entry, facts.date_check(self.LATER, self.MONDAY), found)
        self.assertEqual((kept['title'], kept['what_happened']), (entry['title'], 'Bonds are calm. Core inflation is 2.6%.'))
        self.assertEqual(found, ['consumer prices (listed for Thu 15 Jan 14:30)'])
        entry = {'title': 'Prices', 'region': 'Euro area', 'what_happened': 'Consumer prices are due on Friday.'}
        self.assertEqual(facts.without_contradicted(entry, facts.date_check(self.GONE, self.MONDAY), []), entry)


class WholeRuns(Case):
    def test_no_surface_keeps_the_old_date(self):
        for calendar in (CANCELLED, MOVED):
            with self.subTest(moved=calendar == MOVED):
                run = self.pipeline()
                run.web.replace['bls.ics'] = calendar

                def change(answer, prompt):
                    answer['watch_list'] = ['US CPI on Tuesday', 'Real yields']
                    answer['memory_update']['running_thesis'] = 'Rates decide. US CPI is due on Tuesday.'
                    answer['outlook']['next_day']['scenarios'][0]['text'] = 'Tuesday’s CPI report runs hot. Shares fall.'
                self.answer(change)
                self.start(run)
                brief = run.read(BID)
                for text in self.shown(run, brief) + [run.page('sources.html')]:
                    for claim in CLAIMS + ('CPI on Tuesday', 'Tuesday’s CPI'):
                        self.assertNotIn(claim, text)
                self.assertEqual(run.read('memory.json')['running_thesis'], 'Rates decide.')
                self.assertEqual(brief['watch_list'], ['Real yields'])
                self.assertEqual(brief['outlook']['next_day']['scenarios'][0]['text'], 'Shares fall.')
                self.assertEqual(len(run.read('forecasts.json')), 3)
                self.assertIn('Core inflation last stood at', brief['developments'][1]['what_happened'])
                self.assertIn(('US producer price index', 'Wed 14 Jan 14:30'), [(e['event'], e['when_vienna']) for e in brief['scheduled_events']])
                self.assertEqual(any(e['when_vienna'] == 'Thu 15 Jan 14:30' for e in brief['scheduled_events']), calendar == MOVED)

    def test_the_model_can_correct_a_moved_date(self):
        run = self.pipeline()
        run.web.replace['bls.ics'] = MOVED
        calls = []

        def change(answer, prompt):
            calls.append(1)
            if len(calls) == 2:
                answer.update(json.loads(json.dumps(answer).replace('Tuesday', 'Thursday')))
        self.answer(change)
        self.start(run)
        brief = run.read(BID)
        self.assertEqual(len(calls), 2)
        self.assertIn('due on Thursday', brief['developments'][1]['what_happened'])
        self.assertEqual(brief['nasdaq_impact'][0]['development'], 'US consumer prices are due on Thursday.')

    def test_an_unchanged_calendar_changes_nothing(self):
        run = self.pipeline()
        self.start(run)
        brief = run.read(BID)
        self.assertEqual(len(run.web.prompts), 1)
        self.assertNotIn('field_problems', brief)
        for text in self.shown(run, brief)[:2]:
            self.assertIn('due on Tuesday', text)

    def test_a_date_that_changed_since_yesterday_does_not_enter_the_next_prompt(self):
        for calendar in (CANCELLED, MOVED, None):
            with self.subTest(calendar=calendar):
                run = self.pipeline()
                self.answer(lambda a, _: a['memory_update'].update(running_thesis='Rates decide. US CPI is due on Tuesday.'))
                self.start(run)
                saved = self.file(run, BID).read_bytes()
                if calendar:
                    run.web.replace['bls.ics'] = calendar
                self.start(run, NOW + DAY)
                context = run.web.prompts[1].split('## MEMORY', 1)[1].split('## FACTS', 1)[0]
                for claim in ('CPI is due on Tuesday', 'inflation report could change'):
                    self.assertEqual(claim in context, calendar is None)
                self.assertIn('Rates decide.', context)
                self.assertIn('Oil prices remain low', context)
                self.assertEqual(self.file(run, BID).read_bytes(), saved)


if __name__ == '__main__':
    unittest.main()
