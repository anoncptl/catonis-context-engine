"""Cycle 3 claude independent reproducer, original test methods."""
import json, unittest
from datetime import timedelta
from unittest.mock import patch
import context_engine as engine, pipeline_case
from pipeline_case import NOW
from test_r05_cycle3 import Case, DAY
class Final(Case):
    def say(self, text, feed=None, field='what_happened', label=None):
        run=self.pipeline()
        if feed: run.web.replace['news.google.com']=pipeline_case.FakeWeb().feed([(feed,'')])
        def ch(a,p):
            if field=='expectations': a['expectations']=[text]; return
            ids=[i for k,(i,_) in pipeline_case.fact_lines(p).items() if label and k.startswith(label)]
            a['developments'][0].update(what_happened=text, evidence='verified' if ids else 'reported', **({'supporting_fact_ids':ids} if ids else {}))
        self.answer(ch); self.start(run); b=run.read('briefs/2026-01-12-daily.json')
        self.assertEqual([f['number'] for f in b['number_flags']],[]); self.assertEqual(len(run.web.prompts),1); self.assertTrue(any(text in x for x in self.shown(run,b)))
        if field!='expectations': self.assertNotEqual(b['developments'][0]['evidence'],'unconfirmed')
    def test_sign_dollar_against_euro(self): self.say('The dollar gained 0.03% against the euro.', label='US dollars per euro')
    def test_sign_25_basis_point_cut(self): self.say('Prediction markets put the odds of a 25-basis-point cut at 10%.', field='expectations')
    def test_sign_headline_slide(self): self.say('News titles report that Apple shares fell 2.6%.', feed='Apple shares slide 2.6% after downgrade - Synthetic Post')
    def test_sign_deficit(self): self.say('News titles report a $70.3 billion US trade deficit.', feed='US posts trade deficit of $70.3 billion - Synthetic Post')
    def test_sign_invented_still_withheld(self):
        for t in ('The upper limit is −3.75%.','The 10-year yield fell 3.75%.'):
            run=self.pipeline(); self.answer(lambda a,_: a['developments'][0].update(what_happened=t)); self.start(run); b=run.read('briefs/2026-01-12-daily.json')
            self.assertEqual(len(b['number_flags']),1); self.assertTrue(all(t not in x for x in self.shown(run,b)))
    def event(self,title,cur):
        run=self.pipeline(); when='Wed 14 Jan 08:00'
        run.web.replace['ff_calendar_thisweek']=json.dumps([{'title':title,'country':cur,'date':'2026-01-14T07:00:00+00:00','impact':'High','forecast':'3.5%','previous':'3.75%'}])
        self.answer(lambda a,_: a.update(scheduled_events=[{'event':title,'when_vienna':when,'why_it_matters':'It shapes policy.','source':'consensus (unofficial)'}]))
        self.start(run); b=run.read('briefs/2026-01-12-daily.json')
        self.assertEqual([x['when_vienna'] for x in b.get('scheduled_events',[])],[when],(title,cur,b.get('scheduled_events'))); self.assertIn(when,'\n'.join(run.web.posted))
    def test_event_bank_of_england(self): self.event('Official Bank Rate','GBP')
    def test_event_ecb(self): self.event('Main Refinancing Rate','EUR')
    def test_event_uk_cpi_has_uk_time(self): self.event('CPI y/y','GBP')
    def test_recovery_stale_runs_file(self):
        run=self.pipeline()
        with patch.object(engine.sitegen,'build',side_effect=OSError('x')): self.start(run)
        o=run.read('runs.json'); o.update(publishing='2026-01-09-daily',done={'daily':'2026-01-09'}); self.file(run,'runs.json').write_text(json.dumps(o))
        for m in (30,60): self.start(run,NOW+timedelta(minutes=m))
        self.assertTrue(run.web.posted)
