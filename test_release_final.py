"""Independent date, unit and delivery checks recovered from the focused review."""
import json
from datetime import date, timedelta

import facts
from test_r05_cycle3 import Case, DAY, NOW, ics, cpi, Events

B='2026-01-12-daily'
T='2026-01-13-daily'
J='delivery/discord.json'
def brief(r,b): return r.read('briefs/'+b+'.json')
class Independent(Case):

    def previous(self,manual,swap):
        r=self.pipeline()
        if manual: self.manual(r)
        else: self.start(r)
        previous='2026-01-12-manual' if manual else B
        before=r.read(J)
        self.assertEqual((before['brief'],r.read('latest_status.json')['brief_id'],brief(r,previous)['id']),(previous,)*3)
        self.assertEqual(before['state'],'done')
        self.assertIn('12 January',before['parts'][0])
        self.assertEqual(before['parts'],r.web.posted)
        old=list(r.web.posted)
        if swap: self.file(r,J).write_text(json.dumps(dict(before,brief=T)))
        results=[self.start(r,NOW+DAY+timedelta(minutes=m))[0].strip() for m in (0,15,30)]
        st=r.read('latest_status.json')
        self.assertEqual(st['brief_id'],T)
        journal=r.read(J)
        self.assertTrue(st['status']['discord']['ok'])
        self.assertIn('13 January',journal['parts'][0])
        self.assertEqual(r.web.posted,old+journal['parts'])
        self.assertEqual(results,['ran=true','ran=false','ran=false'])
    def test_d2_control_manual(self): self.previous(True,False)
    def test_d2_control_daily_swap(self): self.previous(False,True)
    def test_d2_manual_swap(self): self.previous(True,True)
    def fed(self,decision):
        r=self.pipeline()
        r.web.replace['fomccalendars.htm']='<h4>2026 FOMC Meetings</h4><div>January</div><div>13-14</div>'
        good='The two-day Fed meeting starts on Tuesday.'
        statement='The Fed rate decision is due on '+decision+'.'
        def change(a,p):
            a['headline']=statement
            a['watch_list']=[good]
            a['scheduled_events']=[dict(event='FOMC decision',when_vienna='Tue 13 Jan 20:00',source='Federal Reserve')]
        self.answer(change)
        self.start(r)
        b=brief(r,B)
        self.assertEqual(b['scheduled_events'][0]['when_vienna'],'Wed 14 Jan 20:00')
        self.assertIn(good,b['watch_list'])
        kept=[statement in x for x in self.shown(r,b)]
        self.assertEqual(kept,[decision=='Wednesday']*3)
    def test_e1_decision_control(self): self.fed('Wednesday')
    def test_e1_decision_wrong(self): self.fed('Tuesday')
    def sign(self,words):
        r=self.pipeline()
        claim='The federal funds upper limit is 3.75'+words+' below zero.'
        def change(a,p):
            d=a['developments'][0]
            d.update(what_happened=claim)
            a['nasdaq_impact'][0].update(supporting_fact_ids=d['supporting_fact_ids'],direction='positive',confidence='high',development=claim)
            a['memory_update']['running_thesis']=claim
        self.answer(change)
        self.start(r)
        b=brief(r,B)
        f=self.fact(r,'Federal funds target range, upper')
        self.assertEqual(f['value'],3.75)
        self.assertIn(f['id'],b['developments'][0]['supporting_fact_ids'])
        visible=[claim in x for x in self.shown(r,b)]
        n=len(r.web.prompts)
        self.start(r,NOW+DAY)
        impact=b['nasdaq_impact'][0]
        observed=(b['developments'][0]['evidence'],impact['direction'],impact['confidence'],visible,claim in r.web.prompts[n])
        self.assertEqual(observed,('unconfirmed','unclear','low',[False]*3,False))
    def test_n1_control(self): self.sign('%')
    def test_n1_explicit_percentage_points(self): self.sign(' percentage points')

def row(e,w,src=facts.BLS): return {'event':e,'when_vienna':w,'when_new_york':w,'source':src,'utc':'2026-01-13T13:30:00+00:00'}
base={'generated_utc':'2026-01-12T14:00:00+00:00','consensus':[],'calendar_passed':[]}
CASES=[({**base,'calendar':[row('Employment Situation','Fri 06 Feb 14:30')]},[date(2026,2,d) for d in (2,3,4,5)],
 ['The US jobs report on Friday is the main event.','Friday’s jobs report is the main event of the week.','Friday’s jobs report could move yields.','The week’s key release is the US jobs report on Friday.','The jobs report lands on Friday.','US payrolls arrive on Friday.','The jobs report is due on Friday.']),
 ({**base,'calendar':[row('Consumer Price Index','Tue 13 Jan 14:30')]},[date(2026,1,d) for d in (7,8,9,12)],
 ['US CPI on Tuesday is the main event.','Tuesday’s CPI report could move yields.','The CPI report lands on Tuesday.','US consumer prices arrive on Tuesday.','US CPI is due on Tuesday.','Yields rose and US CPI on Tuesday is the main risk.','Core inflation held at 2.6%, and the CPI report on Tuesday is the main test.']),
 ({**base,'calendar':[row('FOMC decision','Wed 28 Jan 20:00',facts.FOMC)]},[date(2026,1,d) for d in (22,23,26,27)],
 ['The Fed decision on Wednesday is the main event.','Wednesday’s Fed decision could move the dollar.','The Fed decides on Wednesday.','The Fed meeting ends on Wednesday.'])]

PPI=Events.PPI; del Events
JOBS=('UID:nfp@bls.example','DTSTART;TZID=US-Eastern:20260116T083000','SUMMARY:Employment Situation')
class Weekday(Case):
    def test_short_brief(self):
        r=self.pipeline(); r.web.replace['bls.ics']=ics(cpi('20260113'),PPI,JOBS)
        def ch(a,p):
            a['headline']='Friday’s US jobs report is the main event of the week'
            a['what_happened']={'summary':'The US jobs report on Friday is the main event.'}; a.pop('driver_reason',None)
        self.answer(ch)
        out=[self.start(r,NOW+timedelta(minutes=m))[0].strip() for m in (0,20,40)]
        self.assertEqual(out,['ran=true','ran=false','ran=false'])
        self.assertEqual(len(r.web.prompts),1)
        self.assertEqual(r.read(J)['parts'],r.web.posted)

    def test_correct_days(self):
        for schedule, dates, texts in CASES:
            for d in dates:
                check=facts.date_check(schedule,d)
                for text in texts:
                    with self.subTest(day=d,text=text):
                        self.assertEqual(check(text),[])

    def test_decision_is_distinct_from_the_first_meeting_day(self):
        meeting = 'Markets expect no change at the Fed’s 28 January meeting.'
        for event in ([], [row('FOMC decision','Thu 29 Jan 20:00',facts.FOMC)]):
            check = facts.date_check({**base, 'calendar':event + [row('Producer Price Index','Wed 21 Jan 14:30')]},
                                     date(2026,1,22))
            self.assertEqual(bool(check(meeting)), not event)
            for text in ('The Fed decides on Wednesday 28 January.',
                         'On 28 January, the Federal Reserve announces its rate decision.',
                         'The Fed meeting ends on 28 January.'):
                self.assertTrue(check(text), text)

    def test_explicit_date_decides(self):
        for day in (7,8,9,12):
            for schedule in ([row('Producer Price Index','Wed 14 Jan 14:30')],
                             [row('Consumer Price Index','Thu 15 Jan 14:30')]):
                check=facts.date_check({**base,'calendar':schedule},date(2026,1,day))
                for label in ('Tuesday 13 January','Tuesday, January 13','Tuesday 2026-01-13'):
                    with self.subTest(day=day,label=label,schedule=schedule):
                        self.assertTrue(check('US CPI lands on '+label+'.'))

    def test_manual_preserves_daily_proof(self):
        for mode in ('lost','stale','malformed'):
            with self.subTest(mode=mode):
                r=self.pipeline()
                self.start(r)
                r.at(NOW+timedelta(minutes=5))
                self.manual(r)
                self.assertEqual(r.read(J)['brief'],'2026-01-12-manual')
                sent=list(r.web.posted)
                path=self.file(r,'runs.json')
                if mode=='lost':
                    path.unlink()
                elif mode=='stale':
                    path.write_text(json.dumps({'done':{'daily':'2026-01-09'},'publishing':'2026-01-09-daily'}))
                else:
                    path.write_text('{"done":')
                self.assertEqual(self.start(r,NOW+timedelta(minutes=15))[0],'ran=false\n')
                self.assertEqual(r.web.posted,sent)
                self.assertEqual(len(r.web.prompts),2)
                self.assertEqual(self.start(r,NOW+DAY)[0],'ran=true\n')
                self.assertEqual(r.web.posted,sent+r.read(J)['parts'])
