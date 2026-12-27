"""Cycle 3 astra independent reproducer, original test methods."""
import os, re, json, io, contextlib, unittest, copy
from datetime import datetime, date, timedelta, timezone
from unittest.mock import patch
from pathlib import Path
import facts, context_engine as eng, sources, discord, scoring, pipeline_case
from test_r05_cycle3 import Case, DAY, ics, cpi, NOW
bid='2026-01-12-daily'
def getb(r, name=bid):return r.read('briefs/'+name+'.json')
def emit(label, *info): print(label, *info,flush=True)
import minimal
from html.parser import HTMLParser
from urllib.parse import urlsplit,unquote
from test_r05_cycle3 import Events as Helpers
PPI=Helpers.PPI
del Helpers
class Links(HTMLParser):
    def __init__(self,t):
        super().__init__()
        self.urls=[]; self.ids=[]
        self.feed(t)
    def handle_starttag(self,tag,attrs):
        a=dict(attrs)
        if 'id' in a:self.ids.append(a['id'])
        if 'href' in a:self.urls.append(a['href'])
class Review(Case):
    def test_preview_navigation(self):
        pages={x.resolve():Links(x.read_text()) for x in Path('preview').rglob('*.html')}
        self.assertEqual(len(pages),7)
        n=0
        for p,t in pages.items():
            for href in t.urls:
                url=urlsplit(href)
                if url.scheme or url.netloc:continue
                q=(p.parent/unquote(url.path)).resolve() if url.path else p
                self.assertIn(q,pages.keys())
                if url.fragment:self.assertIn(unquote(url.fragment),pages[q].ids)
                n+=1
        emit('Verified links including fragments',n)
    def test_seed_regressions_and_legacy(self):
        r=self.pipeline()
        self.start(r)
        b=getb(r)
        self.assertIn("**"+b["headline"]+"**\n"+b["what_happened"]["summary"],r.web.posted[0])
        fid=b['nasdaq_impact'][0]['supporting_fact_ids'][0]
        self.assertIn('Consumer Price Index',minimal.fact_table(b)[fid]['label'])
        old=self.file(r,'briefs/'+bid+'.json').read_bytes()
        r.web.down['home.treasury.gov']=503
        self.start(r,NOW+DAY)
        st=r.read('latest_status.json')
        st['facts']=[{'id':fid,'label':'Other date','as_of':'2026-01-13','source':'test','value':847.2}]
        self.assertIn('Consumer Price Index',minimal.impacts(b,st)[0]['evidence'][0])
        self.assertEqual(self.file(r,'briefs/'+bid+'.json').read_bytes(),old)
        self.assertIn('Scheduled Consumer Price Index',r.page('b/'+bid+'.html'))
        self.assertTrue(any(x.get('status')=='resolved' for x in r.read('forecasts.json')))
    def test_matching_controls(self):
        for a,b in [('Bank of Japan leaves rates unchanged','Bank of England leaves rates unchanged'),('30-year Treasury auction','10-year Treasury auction'),('Sales rise by $3 billion','Sales rise by €3 billion'),('Apple earnings surprise','Apple supplier earnings surprise')]:
            self.assertFalse(facts.same_story({'title':a},{'title':b}))
        self.assertFalse(scoring.forward_changes({'2026-01-07':100,'2026-01-09':125},{'2026-01-07':15},1))
        self.assertFalse(facts.relative_strength({k:{'observations':[{'date':'2026-01-07','value':100},{'date':'2026-01-09','value':v}]} for k,v in [('NASDAQ100',110),('SP500',103)]}))
    def test_recovery_controls(self):
        r=self.pipeline()
        self.file(r,'runs.json').write_text('{"log":1,"done":false}')
        self.file(r,'forecasts.json').write_text('{}')
        self.file(r,'memory.json').write_text('[]')
        with patch.object(eng.sitegen,'build',side_effect=OSError('synthetic')):
            self.start(r)
        self.assertFalse(r.web.posted)
        self.file(r,'runs.json').unlink()
        r.web.discord_errors=[TimeoutError('synthetic timeout')]
        self.start(r)
        j=r.read('delivery/discord.json')
        self.assertEqual((j['unconfirmed'],r.web.posted),([1],j['parts'][1:]))
        self.assertFalse(r.read('latest_status.json')['status']['discord']['ok'])
        self.assertEqual(self.start(r)[0],'ran=false\n')
        self.assertEqual(len(r.web.prompts),1)
        self.assertEqual(len(list(self.file(r,'damaged').glob('*.json'))),3)
    def test_no_replay_distinct_day(self):
        r=self.pipeline()
        self.start(r)
        j=r.read('delivery/discord.json')
        del j['brief']
        raw=json.dumps(j)
        self.file(r,'delivery/discord.json').write_text(raw)
        self.start(r)
        self.assertEqual(r.web.posted,j['parts'])
        self.start(r,NOW+DAY)
        self.assertEqual(r.web.posted,j['parts']+r.read('delivery/discord.json')['parts'])
        self.assertEqual([x.read_text() for x in self.file(r,'delivery').glob('discord-damaged-*.json')],[raw])
    def test_repair_pending(self):
        for bad in (None, '', '2026-01-09-daily'):
            with self.subTest(marker=bad):
                r=self.pipeline()
                with patch.object(eng.sitegen,'build',side_effect=OSError('synthetic')):
                    self.start(r)
                self.assertTrue(r.read('latest_status.json')['publication_pending'])
                self.file(r,'runs.json').write_text(json.dumps({**r.read('runs.json'),'publishing':bad}))
                results=[self.start(r)[0].strip() for _ in range(2)]
                self.assertEqual((results, (r.root/'site/index.html').is_file(),len(r.web.posted),len(r.web.prompts)),(['ran=true','ran=false'], True,2,1))
    def test_one_wrong_id_cannot_suppress_tomorrow(self):
        r=self.pipeline()
        self.start(r)
        j=r.read('delivery/discord.json')
        self.assertIn('12 January',j['parts'][0])
        j['brief']='2026-01-13-daily'
        self.file(r,'delivery/discord.json').write_text(json.dumps(j))
        report=[self.start(r,NOW+DAY+timedelta(minutes=m))[0].strip() for m in (0,15)]
        self.assertEqual((report,len(r.web.prompts),r.read('latest_status.json')['brief_id']),(['ran=true','ran=false'],2,'2026-01-13-daily'))
    def test_unbuilt_daily_survives_failed_manual(self):
        r=self.pipeline()
        with patch.object(eng.sitegen,'build',side_effect=OSError('synthetic')):
            self.start(r)
            r.at(NOW+timedelta(minutes=1))
            self.manual(r)
        self.start(r,NOW+timedelta(minutes=10))
        self.assertTrue((r.root/'site/index.html').is_file() and r.web.posted, 'both builds failed, retry skipped both')
    def test_corrected_dates_in_all_surfaces(self):
        for events in [ics(cpi('20260113','STATUS:CANCELLED'),PPI),ics(cpi('20260113'),cpi('20260115','SEQUENCE:2'),PPI)]:
            with self.subTest(moved='SEQUENCE:2' in events):
                r=self.pipeline()
                r.web.replace['bls.ics']=events
                self.start(r)
                b=getb(r)
                self.assertFalse(any('Tue 13' in e['when_vienna'] for e in b['scheduled_events']))
                claim='The consumer price report is due on Tuesday.'
                emit('calendar vs CPI',[(e['event'],e['when_vienna']) for e in b['scheduled_events']], b['developments'][1]['evidence'], b['nasdaq_impact'][0]['development'])
                self.assertFalse(any(claim in out or 'US consumer prices are due on Tuesday.' in out for out in self.shown(r,b)), 'Tuesday claim survives calendar check')
    def test_distinct_events(self):
        r=self.pipeline(ALPHAVANTAGE_API_KEY='fixture')
        self.start(r)
        s=r.read('structured/'+bid+'.json')
        self.assertTrue(any(x['event']=='FOMC decision' for x in s['calendar']))
        for ev in ['FOMC Economic Projections','30-year gilt auction','CPI (Thailand)','NVIDIA and TSMC earnings']:
            with self.subTest(event=ev):
                self.assertFalse(facts.check_events([{'event':ev,'when_vienna':'Wed 14 Jan 08:00'}],s)[0])
    def test_copied_foreign_schedule(self):
        s={'generated_utc':NOW.isoformat(),'calendar':[{'event':'Gross Domestic Product','when_vienna':'Fri 16 Jan 14:30','source':'FRED release calendar'}],
            'consensus':[{'currency':'GBP','event':'GDP m/m','when_vienna':'Wed 14 Jan 08:00'}]}
        event={'event':'GDP m/m','when_vienna':'Wed 14 Jan 08:00','source':'consensus (unofficial)','why_it_matters':'It may affect the Bank of England.'}
        rows,_=facts.check_events([event],s)
        self.assertFalse([x for x in rows if x['when_vienna']!=event['when_vienna']])
    def test_numeric_controls(self):
        allowed=facts.allowed_numbers(['Target rate 3.75%'],[])
        for claim in ('-3.75%','− 3.75%','minus 3.75%','.87321%','- USD 3.75','88.7654321%'):
            self.assertTrue(facts.check_numbers({'headline':'Fed rate '+claim},allowed),claim)
        self.assertFalse(facts.check_numbers({'headline':'Rate was 3.75%. S&P 500 and FTSE 100 closed flat.'},allowed))
    def test_signed_statement_in_all_consumers(self):
        r=self.pipeline()
        claim='The federal funds upper limit is 3.75% below zero.'
        def change(a,p):
            d=a['developments'][0]
            d.update(what_happened=claim)
            a['nasdaq_impact'][0].update(supporting_fact_ids=d['supporting_fact_ids'],direction='positive',confidence='high',development=claim)
            a['memory_update']['running_thesis']=claim
        self.answer(change)
        self.start(r)
        b=getb(r)
        surfaces=[claim in x for x in self.shown(r,b)]
        n=len(r.web.prompts)
        self.start(r,NOW+DAY)
        item=b['nasdaq_impact'][0]
        self.assertEqual((b['developments'][0]['evidence'],item['direction'],item['confidence'],surfaces,claim in r.web.prompts[n]),('unconfirmed','unclear','low',[False]*3,False))
    def test_signed_cut(self):
        row={'value':3.75,'change':'-25.0 bp'}
        self.assertFalse(facts.check_numbers({'headline':'The central bank cut rates by 25 bp.'}, facts.allowed_numbers([],[row])))
    def test_flags_on_forecast_prose(self):
        r=self.pipeline()
        def change(a,p):
            a['outlook']['next_day']['scenarios'][0].update(text='The Fed set the policy rate at 88.7654321%. Stocks may fall.',invalidation='If rates fall to 88.7654321%.')
        self.answer(change)
        self.start(r)
        b=getb(r)
        self.assertTrue(any(f['number']=='88.7654321' for f in b['number_flags']))
        self.assertEqual(len(r.read('forecasts.json')),3)
        self.assertEqual([x.count('88.7654321') for x in self.shown(r,b)],[0,0,0], 'flagged number outside the verification notice')
    def test_empty_after_filter(self):
        r=self.pipeline()
        r.web.answers=[{'headline':'The Fed rate is 88.7654321%.','what_happened':{'summary':'The Fed rate is 88.7654321%.'},'outlook':{}}]*2
        self.start(r)
        incomplete=r.read('runs.json')['done'].get('daily')
        posted=len(r.web.posted)
        report=self.start(r)[0].strip()
        self.assertEqual((incomplete,posted,report,len(r.web.prompts)),(None,0,'ran=true',3))
    def test_bad_snapshot_no_repeated_block(self):
        r=self.pipeline()
        self.start(r)
        b=getb(r)
        b['snapshot'][0]['value']=10**340
        self.file(r,'briefs/'+bid+'.json').write_text(json.dumps(b))
        results=[]
        for d in (1,2):
            self.start(r,NOW+d*DAY)
            ai=r.read('latest_status.json')['status']['ai']
            if not ai['ok']:results.append(ai['detail'])
        self.assertFalse(results)
    def test_sunday_is_not_a_volatility_close(self):
        r=self.pipeline()
        r.at(NOW+DAY)
        r.web.down['/VIX_History']=503
        rows=[row for row in r.web.rows('VIXCLS','') if row[0]<='2026-01-09']
        rows.append(('2026-01-11',89.56))
        r.web.replace['id=VIXCLS']='observation_date,VALUE\n'+'\n'.join('%s,%s'%row for row in rows)
        self.start(r)
        s=r.read('latest_status.json')
        obs=next(x for x in s['facts'] if x['label']=='VIX close')
        self.assertEqual(obs['as_of'],'2026-01-09')
        rates=s.get('rates')
        if rates:self.assertEqual((rates['vix_date'],rates['vix_now']),(obs['as_of'],obs['value']))
    def test_provider_times(self):
        r=self.pipeline()
        r.web.replace['CIK0001045810']=json.dumps({'filings':{'recent':{'form':['8-K'],'filingDate':['2026-01-15'],'accessionNumber':['0001-26-1'],'primaryDocument':['x.htm'],'acceptanceDateTime':['2026-01-15T21:00:00Z']}}})
        r.web.replace['api.gdeltproject.org']=json.dumps({'articles':[{'title':'Tomorrow report','seendate':'20260113T180000Z'},{'title':'Very old report','seendate':'20200113T180000Z'}]})
        r.web.replace['api.elections.kalshi.com/trade-api/v2/markets']=json.dumps({'markets':[{'close_time':'2024-01-17T13:25:00Z','event_ticker':'EXPIRED','yes_sub_title':'Above 0.2%','last_price':61}]})
        self.start(r)
        s=r.read('latest_status.json')
        with self.subTest(feed='SEC'):
            self.assertFalse([x for x in s['facts'] if x['source'].startswith('SEC') and x['as_of']>str(NOW.date())])
        with self.subTest(feed='GDELT'):
            self.assertFalse(s['gdelt'])
        with self.subTest(feed='Kalshi'):
            self.assertFalse([(x['label'],x['as_of']) for x in s['facts'] if x['source']=='Kalshi' and 'Above 0.2%' in x['label']])
