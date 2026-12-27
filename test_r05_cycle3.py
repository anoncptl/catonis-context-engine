"""Regressions for the findings of both cycle 2 reviews. Whole runs are used wherever a finding was about a run."""
import copy
import io
import json
import re
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import context_engine as engine
import discord
import facts
import minimal
import pipeline_case
import scoring
import sources
from pipeline_case import NOW
from test_r05_cycle2 import INVENTED, MAINTENANCE, RunCase

DAY = timedelta(days=1)
sample_answer = pipeline_case.sample_answer


class Case(RunCase):
    def answer(self, change):
        """Let the synthetic model give its usual answer after change(answer, prompt) has edited it."""
        def edited(prompt):
            answer = sample_answer(prompt)
            change(answer, prompt)
            return answer
        patcher = patch.object(pipeline_case, 'sample_answer', edited)
        patcher.start()
        self.addCleanup(patcher.stop)

    def manual(self, run):
        out = io.StringIO()
        with patch('sys.argv', ['context_engine.py']), redirect_stdout(out), redirect_stderr(out):
            engine.main()
        return out.getvalue()

    def shown(self, run, brief):
        """Both pages of a brief and the digest, without the list that names the withheld figures."""
        pages = [re.sub(r'<h2>Unverified figures</h2>.*?</section>', '', run.page(p)) for p in ('index.html', 'b/%s.html' % brief['id'])]
        return pages + ['\n'.join(run.web.posted)]

    def file(self, run, name):
        return run.root / 'data' / name

    def fact(self, run, label):
        return next((f for f in run.read('latest_status.json')['facts'] if f['label'].startswith(label)), None)


# ---------- 1: stored memory ----------
class StoredMemory(Case):
    OLD = {'running_thesis': 'Rates decide.', 'open_questions': ['Will the gap of %s points close?' % INVENTED],
           'themes': {'oil supply': 'watching since prices passed %s dollars' % INVENTED, 'debt': 'heavy issuance'}, 'extra': {'kept': [1]}}

    def test_a_normal_run_never_deletes_what_was_stored(self):
        run = self.pipeline()
        self.file(run, 'memory.json').write_text(json.dumps(self.OLD))
        for days in range(3):
            self.start(run, NOW + days * DAY)
            memory = run.read('memory.json')
            for theme, text in self.OLD['themes'].items():
                self.assertEqual(memory['themes'][theme], text)
            self.assertEqual(memory['themes']['policy divergence'], 'Continuing')
            self.assertEqual(memory['extra'], {'kept': [1]})
        self.assertEqual(len(run.web.prompts), 3)
        for prompt in run.web.prompts:  # the copy for the model has no figure without a source
            self.assertNotIn(INVENTED, prompt)
            self.assertIn('heavy issuance', prompt)

    def test_old_questions_stay_if_every_new_one_had_an_unsourced_figure(self):
        run = self.pipeline()
        self.file(run, 'memory.json').write_text(json.dumps(self.OLD))
        self.answer(lambda a, _: a['memory_update'].update(open_questions=['Will it reach 77.123456?']))
        self.start(run)
        self.assertEqual(run.read('memory.json')['open_questions'], self.OLD['open_questions'])


# ---------- 2: comparisons with an earlier brief ----------
class EarlierObservations(Case):
    ODDS = json.dumps({'events': [{'title': 'Fed decision in January', 'strike_date': '2026-01-28', 'markets': [{'yes_sub_title': 'Rates unchanged', 'yes_bid': 94, 'yes_ask': 96}]}]})

    def second_day(self, **fields):
        run = self.pipeline()
        self.start(run)
        run.web.replace['trade-api/v2/events'] = self.ODDS

        def change(answer, prompt):
            ids = [i for k, (i, _) in pipeline_case.fact_lines(prompt).items() if 'unchanged' in k]
            answer['developments'][0].update({'title': 'Markets expect no change by the Fed', 'supporting_fact_ids': ids, 'evidence': 'reported',
                                              'what_happened': 'Prediction markets see an unchanged rate at 95%.', 'what_changed': 'First mention.', **fields})
        self.answer(change)
        self.start(run, NOW + DAY)
        return run, run.read('briefs/2026-01-13-daily.json')

    def test_the_figure_of_the_day_before_is_a_source_for_what_changed(self):
        text = 'The odds rose from 89% to 95% since the last brief.'
        run, brief = self.second_day(what_changed=text)
        self.assertEqual(brief['number_flags'], [])
        self.assertEqual((brief['developments'][0]['what_changed'], brief['developments'][0]['evidence']), (text, 'reported'))
        self.assertIn(text, run.page())
        self.assertEqual(len(run.web.prompts), 2)  # no correction was asked for

    def test_it_is_no_source_for_the_present_and_an_invented_one_stays_out(self):
        run, brief = self.second_day(what_happened='Prediction markets see an unchanged rate at 89%.')
        self.assertIn('89', [f['number'] for f in brief['number_flags']])
        self.assertEqual(brief['developments'][0]['evidence'], 'unconfirmed')
        for text in self.shown(run, brief):
            self.assertNotIn('unchanged rate at 89%', text)
        run, brief = self.second_day(what_changed='The odds rose from 73.21% to 95%.')
        self.assertEqual([(f['number'], f['field']) for f in brief['number_flags']], [('73.21', 'what_changed')])
        for text in self.shown(run, brief):
            self.assertNotIn('73.21', text)

    def test_a_doubtful_current_figure_does_not_withhold_the_correct_comparison(self):
        text = 'The odds rose from 89% to 95%.'
        run, brief = self.second_day(what_happened='Prediction markets see an unchanged rate at 89%.', what_changed=text)
        self.assertIn(text, run.page())


# ---------- 3: names with a number ----------
class Names(unittest.TestCase):
    TEXTS = ('The S&P 500, the Nasdaq-100 and the Stoxx 600 closed higher.', 'The Nikkei 225 and the FTSE 100 fell, the DAX 40 did not.',
             'A Section 232 case could add duties, and Boeing 737 deliveries continue.', 'NVIDIA filed an 8-K under Item 8.01.')

    def test_a_name_needs_no_source(self):
        for text in self.TEXTS:
            with self.subTest(text=text):
                self.assertEqual(facts.check_numbers({'headline': text}, set()), [])

    def test_a_name_is_no_source(self):
        allowed = facts.allowed_numbers(self.TEXTS, [{'label': 'S&P 500', 'value': 6950.0, 'change': None}, {'label': 'Nasdaq-100 (NDX)', 'value': 25700.0, 'change': None}])
        for text, number in (('The federal funds rate is now 500%.', '500'), ('Yields moved +100 bps.', '+100'), ('Duties rise to 232%.', '232'), ('Output rose 600 percent.', '600'),
                             ('The S&P 500% gain', '500')):
            with self.subTest(text=text):
                self.assertEqual([f['number'] for f in facts.check_numbers({'headline': text}, allowed)], [number])
        self.assertEqual(facts.check_numbers({'headline': 'The S&P 500 closed at 6,950.'}, allowed), [])


# ---------- 4: a manual run between two starts of the day ----------
class ManualRunBetween(Case):
    def test_a_manual_run_after_the_daily_one_writes_its_own_brief(self):
        run = self.pipeline()
        self.start(run)
        daily = self.file(run, 'briefs/2026-01-12-daily.json').read_bytes()
        run.at(NOW + timedelta(minutes=30))
        log = self.manual(run)
        self.assertNotIn('brief failed', log)
        self.assertEqual(run.read('latest_status.json')['brief_id'], '2026-01-12-manual')
        self.assertTrue(run.read('briefs/2026-01-12-manual.json')['developments'])
        self.assertEqual(self.file(run, 'briefs/2026-01-12-daily.json').read_bytes(), daily)

    def test_an_open_manual_publication_does_not_block_the_waiting_digest(self):
        run = self.pipeline()
        run.web.discord_errors = [400]
        self.start(run)
        waiting = run.read('delivery/discord.json')
        self.assertEqual((waiting['state'], waiting['brief']), ('waiting', '2026-01-12-daily'))
        run.at(NOW + timedelta(minutes=30))
        with patch.object(engine.sitegen, 'build', side_effect=OSError('synthetic build failure')):
            self.manual(run)
        self.assertRegex(run.read('runs.json')['publishing'], '-manual$')
        self.assertEqual(run.web.posted, [])
        ran, log = self.start(run, NOW + timedelta(hours=1))
        self.assertEqual(ran, 'ran=true\n')
        self.assertIn('resumed: posted', log)
        self.assertEqual(run.web.posted, waiting['parts'])
        self.assertEqual(run.read('latest_status.json')['status']['discord']['ok'], True)
        self.assertEqual(self.start(run, NOW + timedelta(hours=2))[0], 'ran=false\n')
        self.assertEqual((run.web.posted, len(run.web.prompts)), (waiting['parts'], 2))


# ---------- 6: signs and leading decimals ----------
class SignsAndDecimals(Case):
    def flagged(self, text, allowed):
        return [f['number'] for f in facts.check_numbers({'headline': text}, allowed)]

    def test_a_changed_sign_or_a_leading_decimal_needs_its_own_source(self):
        allowed = facts.allowed_numbers(['{"upper": 3.75, "change": -0.25}', 'Inflation was 2.4% in May.'], [{'label': 'Rate', 'value': 3.75, 'change': '+0.10 on the day'}])
        for text in ('The rate is -3.75%.', 'The rate is −3.75%.', 'The rate is ‑3.75%.', 'The rate is minus 3.75%.', 'A negative 3.75% rate.', 'It moved -0.10.',
                     'Inflation was -2.4%.', 'It rose +0.25.', 'The gap is .87321%.', 'The gap is -.87321%.', 'It costs $.87321.', 'It costs EUR.87321.', 'It costs USD3.76.'):
            with self.subTest(text=text):
                self.assertEqual(len(self.flagged(text, allowed)), 1)
        for text in ('The rate is 3.75%.', 'The rate is +3.75%.', 'It moved -0.25.', 'It moved −.25 points.', 'It fell by 0.25 points.', 'It moved +.10.', 'It costs USD3.75.', 'The range 3.75-3.75%.'):
            with self.subTest(text=text):
                self.assertEqual(self.flagged(text, allowed), [])

    def test_prose_about_a_fall_supports_a_minus_but_other_prose_does_not(self):
        allowed = facts.allowed_numbers(['Shares fell 4.31% after the report.', 'Shares of the rival gained 5.17% on the day.'], [])
        self.assertEqual(self.flagged('The change was -4.31%.', allowed), [])
        self.assertEqual(self.flagged('The change was -5.17%.', allowed), ['-5.17'])

    def test_an_unsupported_sign_is_withheld_and_never_becomes_its_own_source(self):
        said = 'The Fed set its upper limit at −3.75% and a gap of .87321%.'
        self.answer(lambda a, _: a['developments'][0].update(what_happened=said))
        run = self.pipeline()
        for days in range(2):
            self.start(run, NOW + days * DAY)
            brief = run.read('briefs/%s-daily.json' % (NOW + days * DAY).date())
            self.assertEqual({f['number'] for f in brief['number_flags']}, {'−3.75', '.87321'})
            self.assertEqual(brief['developments'][0]['evidence'], 'unconfirmed')
            for text in self.shown(run, brief):
                self.assertNotIn('.87321', text)
                self.assertNotRegex(text, '[-−]3\\.75')
        self.assertNotIn('.87321', run.web.prompts[-1])


# ---------- 7: unfinished sessions and an old VIX ----------
def closes(run, day):
    """All closes that a run used: from its inputs and from the page of sources."""
    s = run.read('structured/%s-daily.json' % day)
    return {sid: b['observations'][-1]['date'] for block in ('fred', 'cboe_idx') for sid, b in s[block].items()
            if b.get('observations') and b.get('every', 'daily') == 'daily'}, s['treasury'][-1]['date'], s


class CompletedSessions(Case):
    def test_values_of_a_session_that_has_not_opened_are_not_closes(self):
        with patch.object(pipeline_case.FakeWeb, 'last_session', property(lambda web: web.now.date())):
            run = self.pipeline()
            self.start(run)
        indices, curve, s = closes(run, '2026-01-12')
        self.assertEqual((set(indices.values()), curve), ({'2026-01-09'}, '2026-01-09'))
        self.assertTrue(any('2026-01-12 left out' in w and 'VIX' in w for w in s['warnings']))
        status = run.read('latest_status.json')
        self.assertEqual((status['ndx_recent'][-1][0], status['rates']['vix_date']), ('2026-01-09', '2026-01-09'))
        self.assertEqual({x['start_date'] for x in run.read('forecasts.json') if x.get('start_date')} - {'2026-01-09'}, set())
        self.assertEqual({f['as_of'] for f in status['facts'] if f['label'].startswith(('Nasdaq-100', 'S&P 500', 'VIX', 'VXN')) and 'futures' not in f['label'] and f.get('kind') is None}, {'2026-01-09'})

    def test_live_values_are_cut_even_if_saved_data_cannot_be_read(self):
        with patch.object(pipeline_case.FakeWeb, 'last_session', property(lambda web: web.now.date())), \
                patch.object(sources, 'recover', side_effect=ValueError('synthetic damage')):
            run = self.pipeline()
            self.start(run)
        indices, curve, _ = closes(run, '2026-01-12')
        self.assertEqual((set(indices.values()), curve), ({'2026-01-09'}, '2026-01-09'))

    def test_the_same_values_count_after_the_close(self):
        s = {'cboe_idx': {'VIX': {'observations': [{'date': '2026-01-09', 'value': 15.0}, {'date': '2026-01-12', 'value': 16.0}]}}}
        before = sources.completed_only(copy.deepcopy(s), datetime(2026, 1, 12, 20, 30, tzinfo=timezone.utc))
        after = sources.completed_only(copy.deepcopy(s), datetime(2026, 1, 12, 22, tzinfo=timezone.utc))
        self.assertEqual([len(x['cboe_idx']['VIX']['observations']) for x in (before, after)], [1, 2])

    def test_a_saved_copy_is_judged_by_the_time_it_was_fetched(self):
        run = self.pipeline()
        self.start(run)
        path = self.file(run, 'structured/2026-01-12-daily.json')
        saved = json.loads(path.read_text())  # as an earlier version of the engine would have saved it
        for block in ('fred', 'cboe_idx'):
            for b in saved[block].values():
                if b['observations'][-1]['date'] == '2026-01-09':
                    b['observations'].append(dict(b['observations'][-1], date='2026-01-12'))
        saved['treasury'].append(dict(saved['treasury'][-1], date='2026-01-12'))
        path.write_text(json.dumps(saved))
        run.web.down.update({'fred.stlouisfed.org': 503, 'cdn.cboe.com': 503, 'home.treasury.gov': 503})
        self.start(run, NOW + DAY)
        indices, curve, s = closes(run, '2026-01-13')
        self.assertTrue(indices)
        self.assertEqual((max(indices.values()), curve), ('2026-01-09', '2026-01-09'))

    def vix_until(self, day):
        run = self.pipeline()
        rows = [r for r in run.web.rows('VIXCLS', '') if r[0] <= day]
        run.web.replace.update({'id=VIXCLS': 'observation_date,VALUE\n' + '\n'.join('%s,%s' % r for r in rows),
                                '/VIX_History': 'DATE,OPEN,HIGH,LOW,CLOSE\n' + '\n'.join('%s,1,1,1,%s' % (datetime.fromisoformat(d).strftime('%m/%d/%Y'), v) for d, v in rows)})
        self.start(run)
        return run, run.read('latest_status.json')

    def test_an_old_vix_does_not_choose_a_historical_range(self):
        run, status = self.vix_until('2025-11-26')
        self.assertIsNone(status['rates'])
        self.assertFalse(status['status']['history']['ok'])
        self.assertIn('the newest VIX is from 2025-11-26, too old', status['status']['history']['detail'])
        self.assertIn('too old to choose the historical range', run.page('sources.html'))
        self.assertTrue(run.read('briefs/2026-01-12-daily.json')['outlook'])  # forecasts still work

    def test_a_vix_of_the_session_before_still_does_and_says_so(self):
        _, status = self.vix_until('2026-01-08')
        self.assertEqual(status['rates']['vix_date'], '2026-01-08')
        self.assertTrue(status['status']['history']['ok'])


# ---------- 8 and 11: damaged state files ----------
class DamagedState(Case):
    def test_a_malformed_run_log_never_leads_to_a_second_post(self):
        for text in ('{}', '{"done": []}', '{"done": {"daily": 5}}', '{"done": null, "log": 7}', '[]', 'null', '{"done"', ''):
            with self.subTest(text=text):
                run = self.pipeline()
                self.start(run)
                sent, brief = list(run.web.posted), self.file(run, 'briefs/2026-01-12-daily.json').read_bytes()
                self.assertTrue(sent)
                self.file(run, 'runs.json').write_text(text)
                for minutes in (30, 60):
                    self.start(run, NOW + timedelta(minutes=minutes))
                self.assertEqual((run.web.posted, len(run.web.prompts)), (sent, 1))
                self.assertEqual(self.file(run, 'briefs/2026-01-12-daily.json').read_bytes(), brief)
                self.start(run, NOW + DAY)  # and the next day works as usual
                self.assertEqual(run.read('runs.json')['done']['daily'], '2026-01-13')
                self.assertGreater(len(run.web.posted), len(sent))

    def test_a_lost_done_marker_is_restored_from_what_was_saved_after_it(self):
        for done in ({}, {'daily': ''}, {'daily': 'x'}, {'daily': '2026-01-09'}, {'manual': '2026-01-12'}, None):
            for lost in ((), ('delivery/discord.json',), ('latest_status.json',)):
                if done is None and 'delivery/discord.json' in lost:
                    continue  # nothing is left that proves the post
                with self.subTest(done=done, lost=lost):
                    run = self.pipeline()
                    self.start(run)
                    sent, log = list(run.web.posted), run.read('runs.json')
                    if done is None:
                        self.file(run, 'runs.json').unlink()
                    else:
                        self.file(run, 'runs.json').write_text(json.dumps({**log, 'done': done}))
                    for name in lost:
                        self.file(run, name).write_text('[]')
                    for minutes in (30, 60):
                        self.start(run, NOW + timedelta(minutes=minutes))
                    self.assertEqual((run.web.posted, len(run.web.prompts)), (sent, 1))

    def test_a_run_that_ended_before_the_marker_is_still_repeated(self):
        run = self.pipeline()
        with patch.object(scoring.Ledger, 'save', side_effect=OSError('synthetic: disk full')), self.assertRaises(OSError):
            self.start(run)
        self.assertTrue(self.file(run, 'briefs/2026-01-12-daily.json').exists())
        self.assertEqual(run.web.posted, [])
        self.start(run, NOW + timedelta(minutes=15))
        self.assertEqual((run.read('runs.json')['done']['daily'], len(run.web.prompts)), ('2026-01-12', 2))
        self.assertEqual({x['brief'] for x in run.read('forecasts.json')}, {'2026-01-12-daily'})
        self.assertTrue(run.web.posted)

    def test_a_failure_to_save_after_the_post_does_not_lose_the_run(self):
        real = engine.atomic_write
        run = self.pipeline()

        def full(path, content):
            if run.web.posted and path == engine.RUNS_FILE:
                raise OSError('synthetic: disk full')
            return real(path, content)
        with patch.object(engine, 'atomic_write', full):
            ran, log = self.start(run)
        self.assertEqual(ran, 'ran=true\n')  # so the workflow saves the delivery record
        self.assertIn('disk full', log)
        sent = list(run.web.posted)
        self.start(run, NOW + timedelta(minutes=30))
        self.assertEqual((run.web.posted, len(run.web.prompts)), (sent, 1))

    def test_a_wrong_container_is_set_aside_and_the_run_completes(self):
        for name, texts in (('memory.json', ('[]', 'null', '5', '"x"', '{"themes": "x", "running_thesis": []}', '{')),
                            ('forecasts.json', ('{}', 'null', '5', '{"items": []}', '[1, 2'))):
            for text in texts:
                with self.subTest(name=name, text=text):
                    run = self.pipeline()
                    self.file(run, name).write_text(text)
                    self.assertEqual(self.start(run)[0], 'ran=true\n')
                    status = run.read('latest_status.json')
                    self.assertEqual((status['brief_id'], status['status']['ai']['ok']), ('2026-01-12-daily', True))
                    self.assertIsInstance(run.read(name), dict if name == 'memory.json' else list)
                    copies = list(self.file(run, 'damaged').glob('*.json')) if self.file(run, 'damaged').exists() else []
                    if name == 'forecasts.json' or not text.startswith('{"'):
                        self.assertEqual([c.read_text() for c in copies], [text])
                        self.assertTrue(copies[0].name.startswith(name[:-5]))
                        self.assertFalse(status['status']['records']['ok'])
                        self.assertIn('Saved records', run.page('sources.html'))
                        self.assertIn('Saved records: ', run.page())
                    self.assertTrue(run.web.posted)

    def test_the_forecast_record_starts_again_only_once(self):
        run = self.pipeline()
        self.file(run, 'forecasts.json').write_text('{}')
        self.start(run)
        first = run.read('forecasts.json')
        self.start(run, NOW + DAY)
        self.assertEqual([x['id'] for x in run.read('forecasts.json')][:len(first)], [x['id'] for x in first])
        self.assertEqual(len(list(self.file(run, 'damaged').glob('*'))), 1)
        self.assertIn('records', run.read('latest_status.json')['status'])  # until a person has looked at the copy

    def test_good_files_are_not_reported(self):
        run = self.pipeline()
        for days in range(2):
            self.start(run, NOW + days * DAY)
        self.assertNotIn('records', run.read('latest_status.json')['status'])
        self.assertFalse(self.file(run, 'damaged').exists())


# ---------- 9: delivery record without its brief ----------
class UnidentifiedDelivery(Case):
    def half_sent(self):
        run = self.pipeline()
        run.web.discord_errors = [None, 400]
        self.start(run)
        self.assertEqual(len(run.web.posted), 1)
        return run, run.read('delivery/discord.json')

    def test_nothing_is_sent_again_and_the_problem_is_shown_once(self):
        for change in ({'brief': None}, {'brief': ''}, {'created_utc': 'yesterday'}, {'parts': []}):
            for marker in (False, True):
                with self.subTest(change=change, marker=marker):
                    run, record = self.half_sent()
                    path = self.file(run, 'delivery/discord.json')
                    path.write_text(json.dumps({**record, **change}))
                    damaged = path.read_bytes()
                    if marker:
                        self.file(run, 'runs.json').write_text(json.dumps({**run.read('runs.json'), 'publishing': '2026-01-12-daily'}))
                    self.start(run, NOW + timedelta(minutes=30))
                    self.assertEqual((len(run.web.posted), path.read_bytes()), (1, damaged))
                    detail = run.read('latest_status.json')['status']['discord']
                    self.assertFalse(detail['ok'])
                    self.assertIn('unreadable or without its brief', detail['detail'])
                    self.assertEqual(self.start(run, NOW + timedelta(minutes=60))[0], 'ran=true\n' if marker else 'ran=false\n')
                    self.assertEqual((len(run.web.posted), len(run.web.prompts)), (1, 1))

    def test_the_next_day_posts_and_keeps_a_copy_of_the_record(self):
        run, record = self.half_sent()
        path = self.file(run, 'delivery/discord.json')
        path.write_text(json.dumps({**record, 'brief': None}))
        damaged = path.read_bytes()
        self.start(run, NOW + DAY)
        done = run.read('delivery/discord.json')
        self.assertEqual((done['state'], done['brief'], run.web.posted[1:]), ('done', '2026-01-13-daily', done['parts']))
        self.assertEqual([p.read_bytes() for p in path.parent.glob('discord-damaged-*.json')], [damaged])
        self.start(run, NOW + 2 * DAY)
        self.assertFalse(run.read('latest_status.json')['status']['records']['ok'])

    def test_a_record_that_names_another_brief_for_the_same_text_stops_the_restart(self):
        run, record = self.half_sent()
        self.file(run, 'delivery/discord.json').write_text(json.dumps({**record, 'brief': '2026-01-11-daily'}))
        self.file(run, 'runs.json').write_text(json.dumps({**run.read('runs.json'), 'publishing': '2026-01-12-daily'}))
        self.start(run, NOW + timedelta(minutes=30))
        self.assertEqual(len(run.web.posted), 1)
        self.assertIn('names another brief', run.read('latest_status.json')['status']['discord']['detail'])


# ---------- 10: cancelled, revised and invented events ----------
def ics(*events, head=''):
    return head + ''.join('BEGIN:VEVENT\r\n%s\r\nEND:VEVENT\r\n' % '\r\n'.join(lines) for lines in events)


def cpi(day, *more, uid='UID:cpi-2025-12@bls.example', name='SUMMARY:Consumer Price Index'):
    return (uid, 'DTSTART;TZID=US-Eastern:%sT083000' % day, name) + more


class Events(Case):
    PPI = ('UID:ppi@bls.example', 'DTSTART;TZID=US-Eastern:20260114T083000', 'SUMMARY:Producer Price Index')

    def listed(self, text):
        with patch.object(sources, '_get', return_value=text):
            return [(x['event'], x['when_vienna']) for x in sources.bls_calendar(NOW, 14)]

    def test_the_calendar_reads_revisions_and_cancellations(self):
        moved = [('Consumer Price Index', 'Thu 15 Jan 14:30')]
        first = cpi('20260113', 'SEQUENCE:0')
        for text, expected in ((ics(first, cpi('20260115', 'SEQUENCE:1')), moved), (ics(cpi('20260115', 'SEQUENCE:1'), first), moved),
                               (ics(cpi('20260113', 'STATUS:CANCELLED')), []), (ics(first, cpi('20260113', 'SEQUENCE:1', 'STATUS:CANCELLED')), []),
                               (ics(cpi('20260113', name='SUMMARY:Consumer Price Index (canceled)')), []), (ics(cpi('20260113'), head='METHOD:CANCEL\r\n'), []),
                               (ics(cpi('20260115', 'BEGIN:VALARM', 'TRIGGER:-PT30M', 'SUMMARY:Producer Price Index', 'DTSTART:20260113T010000Z', 'END:VALARM')), moved)):
            with self.subTest(text=text):
                self.assertEqual(self.listed(text), expected)

    def shown(self, calendar=None, event=None):
        run = self.pipeline()
        if calendar:
            run.web.replace['bls.ics'] = calendar
        if event:
            self.answer(lambda a, _: a.update(scheduled_events=[{**event, 'why_it_matters': 'It shapes the path of US policy rates.', 'source': 'BLS'}]))
        self.start(run)
        return run, run.read('briefs/2026-01-12-daily.json'), (run.page('b/2026-01-12-daily.html'), '\n'.join(run.web.posted))

    def test_a_cancelled_release_is_not_announced(self):
        run, brief, shown = self.shown(ics(cpi('20260113', 'STATUS:CANCELLED'), self.PPI), {'when_vienna': 'Tue 13 Jan 14:30', 'event': 'US consumer price index'})
        self.assertIsNone(self.fact(run, 'Scheduled Consumer Price Index'))
        self.assertEqual(brief.get('scheduled_events', []), [])
        self.assertIn('scheduled_events', brief['field_problems'])
        self.assertIsNone(self.fact(run, 'USD CPI m/m'))  # the unofficial calendar still had it
        self.assertTrue(self.fact(run, 'GBP GDP m/m'))
        self.assertTrue(any('CPI m/m on Tue 13 Jan 14:30 left out' in w for w in run.read('latest_status.json')['warnings']))
        self.assertNotIn('CPI m/m</td>', run.page())
        for text in shown:
            self.assertNotIn('13 Jan 14:30', text)

    def test_a_moved_release_has_its_new_time_on_page_and_in_the_digest(self):
        run, brief, shown = self.shown(ics(cpi('20260113'), cpi('20260115', 'SEQUENCE:2'), self.PPI), {'when_vienna': 'Tue 13 Jan 14:30', 'event': 'US consumer price index'})
        event, = brief['scheduled_events']
        self.assertEqual((event['when_vienna'], event['corrected_from']), ('Thu 15 Jan 14:30', 'Tue 13 Jan 14:30'))
        self.assertIn('1 event time(s) replaced', run.read('latest_status.json')['status']['ai']['detail'])
        for text in shown:
            self.assertIn('Thu 15 Jan 14:30', text)
            self.assertNotIn('Tue 13 Jan 14:30', text)

    def test_an_invented_fed_time_is_replaced_and_an_unknown_event_left_out(self):
        run, brief, shown = self.shown(event={'when_vienna': 'Tue 13 Jan 11:07', 'event': 'Federal Reserve rate decision'})
        official = next(x for x in run.read('latest_status.json')['calendar'] if 'FOMC' in x['event'])
        self.assertEqual([x['when_vienna'] for x in brief['scheduled_events']], [official['when_vienna']])
        for text in shown:
            self.assertNotIn('11:07', text)
        run, brief, shown = self.shown(event={'when_vienna': 'Wed 14 Jan 10:12', 'event': 'Emergency meeting of finance ministers'})
        self.assertEqual(brief.get('scheduled_events', []), [])
        for text in shown:
            self.assertNotIn('Emergency meeting', text)

    def test_the_official_calendar_decides_only_about_what_it_covers(self):
        def row(event, day, clock, currency='USD'):
            return {'event': event, 'currency': currency, 'utc': '2026-01-%02dT%s:00+00:00' % (day, clock), 'when_vienna': 'day %d' % day}
        cpi_day = {'event': 'Consumer Price Index', 'source': 'BLS release schedule', 'utc': '2026-01-15T13:30:00+00:00', 'when_vienna': 'Thu 15 Jan 14:30'}
        stay = [row('ADP Non-Farm Employment Change', 14, '13:15'), row('Core CPI m/m', 15, '13:30'), row('Core Retail Sales m/m', 14, '13:30'),
                row('FOMC Member Speaks', 14, '17:00'), row('CPI m/m', 14, '12:30', 'CAD')]
        gone = [row('CPI m/m', 13, '13:30'), row('Federal Funds Rate', 14, '19:00')]
        for failed, expected in (([], stay), (['BLS release schedule'], stay + gone[:1]), (['BLS release schedule', 'Federal Reserve FOMC calendar'], stay + gone)):
            s = {'calendar': [cpi_day], 'calendar_failed': failed, 'consensus': stay + gone}
            facts.drop_contradicted(s)
            self.assertEqual(s['consensus'], expected)
            self.assertEqual(len(s.get('warnings', [])), len(stay + gone) - len(expected))

    def test_a_private_estimate_does_not_get_the_date_of_the_official_report(self):
        s = {'generated_utc': NOW.isoformat(), 'calendar': [{'event': 'Employment Situation', 'when_vienna': 'Fri 16 Jan 14:30', 'source': 'BLS release schedule'}],
             'consensus': [{'event': 'ADP Non-Farm Employment Change', 'when_vienna': 'Wed 14 Jan 14:15', 'currency': 'USD'}]}
        kept, wrong = facts.check_events([{'event': 'ADP employment report', 'when_vienna': 'Wed 14 Jan 14:15'}, {'event': 'US jobs report', 'when_vienna': 'Fri 16 Jan'}], s)
        self.assertEqual(([x['when_vienna'] for x in kept], wrong), (['Wed 14 Jan 14:15', 'Fri 16 Jan 14:30'], []))

    def test_each_kind_of_supplied_event_can_be_named(self):
        s = {'generated_utc': NOW.isoformat(), 'calendar': [], 'earnings': [{'date': '2026-01-28', 'day': 'Wed 28 Jan', 'ticker': 'MSFT', 'timing': 'after the close'}],
             'consensus': [{'when_vienna': 'Wed 14 Jan 08:00', 'event': 'GDP m/m', 'currency': 'GBP'}], 'auctions': {'upcoming': [{'term': '30-Year', 'date': '2026-01-13'}]}}
        for event, when, expected in (('Microsoft earnings', 'Thu 29 Jan', 'Wed 28 Jan, after the close'), ('UK GDP', 'Wed 14 Jan 08:00', 'Wed 14 Jan 08:00'),
                                      ('30-year Treasury bond auction', 'Mon 12 Jan', 'Tue 13 Jan'), ('Summit of trade ministers', '20 January 09:00', 'Tue 20 Jan')):
            with self.subTest(event=event):
                kept, wrong = facts.check_events([{'event': event, 'when_vienna': when, 'why_it_matters': 'x'}], s, ['Trade ministers meet on 20 January.'])
                self.assertEqual(([x['when_vienna'] for x in kept], wrong), ([expected], []))


# ---------- 12: currencies and long titles ----------
class SameWordsOtherStory(unittest.TestCase):
    def test_a_currency_distinguishes_two_stories(self):
        for a, b in (('Bank wins $50 billion rescue', 'Bank wins €50 billion rescue'), ('Fund raises £2 billion', 'Fund raises ¥2 billion')):
            for numbers in (True, False):
                self.assertFalse(facts.similar(a, b, numbers=numbers))
            self.assertEqual(len(sources.merge_reports([{'headline': a, 'publisher': 'A'}, {'headline': b, 'publisher': 'B'}])), 2)

    def test_gdelt_compares_the_whole_title(self):
        start = 'Producers in the Gulf region agree after long talks in Vienna on a new joint plan for crude output of '
        titles = [start + '2 million barrels', start + '3 million barrels', start + '3 million barrels']
        self.assertGreater(len(start), 80)
        body = json.dumps({'articles': [{'title': t, 'seendate': '20260112T090000Z', 'domain': 'example.invalid', 'url': 'https://example.invalid/%d' % n} for n, t in enumerate(titles)]})
        with patch.object(sources, '_get', return_value=body):
            self.assertEqual([x['headline'] for x in sources.gdelt(NOW)], titles[:2])


# ---------- 13: an answer that is no calendar, and an interval that is no week ----------
class Structure(Case):
    def test_a_page_or_an_empty_table_is_not_an_earnings_calendar(self):
        head = 'symbol,name,reportDate,fiscalDateEnding,estimate,currency,timeOfTheDay\n'
        for body in (MAINTENANCE, head, head + 'MSFT,Microsoft,soon,,,USD,\n', 'name,when\nMSFT,2026-01-28\n', 'name,reportDate\nMicrosoft,2026-01-28\n', ''):
            with self.subTest(body=body[:40]):
                run = self.pipeline(ALPHAVANTAGE_API_KEY='synthetic-av')
                run.web.replace['EARNINGS_CALENDAR'] = body
                self.start(run)
                self.assertFalse(run.read('latest_status.json')['status']['earnings']['ok'])

    def test_a_calendar_without_our_companies_is_a_valid_answer(self):
        with patch.dict('os.environ', {'ALPHAVANTAGE_API_KEY': 'x'}), patch.object(sources, '_get', return_value='symbol,name,reportDate\nZZZ,Other,2026-01-20\n'):
            self.assertEqual(sources.earnings(NOW), [])

    def test_a_change_over_two_weeks_is_not_called_weekly(self):
        for earlier, expected in (('2025-12-26', 'on the week'), ('2025-12-19', 'since 2025-12-19')):
            run = self.pipeline(EIA_API_KEY='synthetic-eia')
            run.web.replace['api.eia.gov'] = json.dumps({'response': {'data': [{'period': '2026-01-02', 'value': '419056'}, {'period': earlier, 'value': '422887'}]}})
            self.start(run)
            row = self.fact(run, 'Crude stocks')
            self.assertEqual(row['change'], '-3,831 ' + expected)
            self.assertIn('-3,831 ' + expected, run.web.prompts[0])

    def test_positions_two_weeks_apart_have_no_weekly_change(self):
        row = {'market_and_exchange_names': 'NASDAQ-100 Consolidated', 'open_interest_all': '270000', 'lev_money_positions_short': '88000'}
        for earlier, has_change in (('2025-12-30', True), ('2025-12-23', False)):
            body = json.dumps([{**row, 'report_date_as_yyyy_mm_dd': '2026-01-06', 'lev_money_positions_long': '61000'}, {**row, 'report_date_as_yyyy_mm_dd': earlier, 'lev_money_positions_long': '60000'}])
            with patch.object(sources, '_get', return_value=body):
                self.assertEqual('1000' in json.dumps(sources.cot()).replace(',', ''), has_change)


if __name__ == '__main__':
    unittest.main()
