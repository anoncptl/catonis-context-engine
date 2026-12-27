import unittest
from datetime import date, timedelta
from unittest.mock import patch

import facts
from engine_case import DAY, NOW, REF, EngineCase, engine, horizon


class CleanTextTests(unittest.TestCase):
    def check(self, before, after):
        self.assertEqual(engine.undash(before), after)

    def test_ranges_and_minus_signs_keep_their_meaning(self):
        self.check('Rates stay at 3.50%–3.75%.', 'Rates stay at 3.50% to 3.75%.')
        self.check('The index moved –0.5% today.', 'The index moved -0.5% today.')
        self.check('Oil rose — then fell.', 'Oil rose, then fell.')

    def test_credits_are_removed_without_eating_the_sentence(self):
        self.check('According to Cboe, stocks rose. Per FRED data, spreads fell.', 'Stocks rose. Spreads fell.')
        self.check('Volatility fell, according to Cboe.', 'Volatility fell.')
        self.check('Spreads widened, according to FRED data that also show a 3.10% gap.',
                   'Spreads widened, according to FRED data that also show a 3.10% gap.')

    def test_ordinary_words_are_left_alone(self):
        self.check('U.S. imports fell, e.g. steel.', 'U.S. imports fell, e.g. steel.')
        self.check('Cboe reports earnings on Friday.', 'Cboe reports earnings on Friday.')


class NumberCheckTests(unittest.TestCase):
    INPUTS = ['VIX closed at 15.32. The index ended at 6,120.5.\n{"chg_pct": -0.82, "value": 415236.0, "date": "2026-01-09"}']

    def flags(self, text):
        return [f['number'] for f in facts.check_numbers({'headline': text}, facts.allowed_numbers(self.INPUTS, []))]

    def test_sourced_figures_pass(self):
        self.assertEqual(self.flags('VIX closed at 15.32, about 15.3. The index ended at 6,120.5 after a 0.82% drop (-0.82%).'), [])

    def test_scaled_figures_pass(self):
        self.assertEqual(self.flags('Stocks stand at 415.2 thousand.'), [])

    def test_a_changed_digit_is_flagged(self):
        self.assertEqual(self.flags('VIX closed at 15.42. The index ended at 6,121.5.'), ['15.42', '6,121.5'])

    def test_a_flipped_sign_is_flagged(self):
        self.assertEqual(self.flags('The index moved +0.82%.'), ['+0.82'])

    def test_wrong_rounding_is_flagged(self):
        self.assertEqual(self.flags('VIX closed near 15.4.'), ['15.4'])

    def test_dates_times_and_horizons_are_not_figures(self):
        self.assertEqual(self.flags('On 14 January at 14:30 CET, 21 sessions from now, in 2026.'), [])

    def test_memory_is_checked_too(self):
        brief = {'headline': 'Quiet', 'memory_update': {'running_thesis': 'Brent near 91.7.'}}
        self.assertEqual([f['number'] for f in facts.check_numbers(brief, facts.allowed_numbers(self.INPUTS, []))], ['91.7'])


class OutlookTests(EngineCase):
    def reply(self, headline='Quiet session', **outlook):
        return {'headline': headline, 'outlook': outlook}

    def recorded(self):
        return [x['horizon'] for x in self.read(engine.LEDGER_FILE)]

    def test_a_valid_outlook_needs_one_call(self):
        ai = self.answers(self.reply(next_day=horizon()))
        self.brief()
        self.assertEqual(ai.call_count, 1)
        self.assertEqual(self.recorded(), ['next_day'])

    def test_schema_example_numbers_do_not_count_as_inputs(self):
        ai = self.answers(self.reply('A move of 0.8% is likely'), self.reply('Quiet session'))
        self.assertEqual(self.brief()['number_flags'], [])
        self.assertEqual(ai.call_count, 2)

    def test_malformed_horizons_are_corrected_once(self):
        for bad in (horizon(1, -1), horizon(probs=(20, 50, 10)), horizon('low', 1), {'lower_pct': -1, 'upper_pct': 1, 'scenarios': []}, 'n/a'):
            with self.subTest(bad=bad):
                engine.LEDGER_FILE.unlink(missing_ok=True)
                ai = self.answers(self.reply(next_day=bad, next_week=horizon()), self.reply(next_day=horizon(), next_week=horizon()))
                made = self.brief()
                self.assertEqual(ai.call_count, 2)
                self.assertIn('next_day', ai.call_args.args[0][-1]['content'])
                self.assertNotIn('outlook_problems', made)
                self.assertEqual(self.recorded(), ['next_day', 'next_week'])

    def test_a_horizon_that_stays_malformed_is_left_out_and_named(self):
        bad = self.reply(next_day=horizon(1, -1), next_week=horizon())
        self.answers(bad, bad)
        made = self.brief()
        self.assertEqual(list(made['outlook']), ['next_week'])
        self.assertEqual(list(made['outlook_problems']), ['next_day'])
        self.assertEqual(self.recorded(), ['next_week'])

    def test_a_correction_may_not_lose_a_valid_horizon(self):
        self.answers(self.reply('VIX at 99.9', next_day=horizon(), next_week=horizon()), self.reply(next_day=horizon()))
        made = self.brief()
        self.assertEqual(sorted(made['outlook']), ['next_day', 'next_week'])
        self.assertEqual([f['number'] for f in made['number_flags']], ['99.9'])

    def test_history_odds_are_shown_when_an_earlier_forecast_stands(self):
        days = [(date(2025, 10, 1) + timedelta(days=i)).isoformat() for i in range(80)]
        ndx, vix = {d: 100.0 + i % 3 for i, d in enumerate(days)}, {d: 16.0 for d in days}
        self.answers(self.reply(next_day=horizon()), self.reply(next_day=horizon(-2, 2)))
        self.brief(ndx=ndx, vix=vix, vix_now=16.0)
        made = self.brief('manual', NOW + timedelta(hours=1), ndx, vix, 16.0)  # 10:00 in New York
        self.assertIn('n', made['outlook']['next_day'].get('history_probs') or {})
        self.assertEqual([(x['brief'], x['lower_pct']) for x in self.read(engine.LEDGER_FILE)], [(DAY + '-daily', -1.0)])

    def test_repeated_manual_runs_keep_every_brief(self):
        self.answers(*[self.reply(label) for label in ('First', 'Second', 'Third')])
        self.assertEqual([self.brief('manual')['id'] for _ in range(3)], [DAY + '-manual', DAY + '-manual-2', DAY + '-manual-3'])
        self.assertEqual(sorted(self.read(f)['headline'] for f in engine.BRIEFS_DIR.iterdir()), ['First', 'Second', 'Third'])


def article(words, date_meta=''):
    return '<html><head><title>%s</title>%s</head><body><article><p>%s</p></article></body></html>' % (words, date_meta, (words + ' text. ') * 120)


class PostTests(EngineCase):
    BASE = 'https://www.cboe.com/insights/posts/'

    def refresh(self, pages, takes=('new-take', 'old-take'), rss=''):
        """Serve synthetic Cboe pages; a slug that is not in pages fails to load."""
        listing = {'todaysmarkettake': takes, 'macro_volatility_digest': ('week-digest',), 'all': ()}
        served = {engine.CATEGORY_PAGES[c]: ''.join('<a href="/insights/posts/%s">' % s for s in slugs) for c, slugs in listing.items()}
        served[engine.RSS_URL] = '<rss>%s</rss>' % rss
        served.update({self.BASE + slug: html for slug, html in pages.items()})
        with patch.object(engine, 'http_get', side_effect=lambda url: served[url]):
            return engine.refresh_posts(REF)

    @staticmethod
    def on(day):
        return '<meta property="article:published_time" content="%sT21:00:00+00:00">' % day

    def test_an_older_article_is_not_presented_as_the_newest(self):
        new, status = self.refresh({'old-take': article('Old', self.on('2026-01-08')), 'week-digest': article('Digest', self.on(REF))})
        self.assertFalse(status['ok'])
        self.assertIn('newest Daily Take: NOT READ', status['detail'])
        tags = {p['slug']: p['_tag'] for p in engine.posts_for_prompt(new, status['latest'])}
        self.assertEqual(tags, {'old-take': 'previous Daily Take', 'week-digest': 'newest Macro Volatility Digest'})

    def test_the_age_of_a_stale_article_is_stated(self):
        pages = {'new-take': article('Stale', self.on('2026-01-06')), 'old-take': article('Old', self.on('2026-01-05')),
                 'week-digest': article('Digest', self.on(REF))}
        new, status = self.refresh(pages)
        self.assertIn('newest Daily Take: Stale (2026-01-06, 3 sessions before the last completed one)', status['detail'])
        self.assertIn('newest Digest: Digest (2026-01-09)', status['detail'])
        prompt = engine.build_prompt({'now': NOW, 'slot': 'daily', 'ref_date': REF, 'memory': {}, 'briefs': [], 'ledger_text': '', 'facts': [],
                                      'rates': None, 'structured': {}, 'posts': engine.posts_for_prompt(new, status['latest'])})
        self.assertIn('published 2026-01-06, 3 sessions before the last completed one', prompt)

    def test_the_date_source_says_where_the_date_came_from(self):
        rss = ''.join('<item><link>%s%s</link><title>T</title><pubDate>Fri, 09 Jan 2026 21:00:00 GMT</pubDate></item>' % (self.BASE, slug)
                      for slug in ('new-take', 'old-take'))
        self.refresh({'new-take': article('No date'), 'old-take': article('Old', self.on('2026-01-08')), 'week-digest': article('Undated')}, rss=rss)
        saved = {s: self.read(engine.POSTS_DIR / (s + '.json')) for s in ('new-take', 'old-take', 'week-digest')}
        self.assertEqual({s: (p['published'][:10], p['date_source']) for s, p in saved.items()},
                         {'new-take': (REF, 'RSS'), 'old-take': ('2026-01-08', 'article page'), 'week-digest': ('', 'unknown')})

    def test_the_newest_posts_survive_the_prompt_limit(self):
        posts = [{'slug': 'p%02d' % n, 'category': 'other', 'published': '2026-01-%02d' % n} for n in range(1, 21)]
        chosen = [p['slug'] for p in engine.posts_for_prompt(posts, {})]
        self.assertEqual(chosen, ['p%02d' % n for n in range(20, 8, -1)])


if __name__ == '__main__':
    unittest.main()
