"""Cross-provider decisions and damaged cache recovery. Synthetic data only."""
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

import av_probe
import facts
import minimal
import sources
from pipeline_case import NOW, Pipeline


def series(day, value, **extra):
    return {"description": "Test series", "unit": "%", "observations": [{"date": day, "value": value}], **extra}


def values(data):
    return {f["source"]: f["value"] for f in facts.build_facts(data)}


class ProviderChoice(unittest.TestCase):
    def test_newest_rate_wins_per_pair(self):
        data = {"ecb": {"EURUSD": series("2026-01-07", 1.05), "USDJPY": series("2026-01-09", 151)},
                "world": {"DEXUSEU": series("2026-01-09", 1.18), "DEXJPUS": series("2026-01-09", 146)}}
        self.assertEqual(values(data), {"FRED DEXUSEU": 1.18, "ECB USDJPY": 151})

    def test_tenors_do_not_move_together(self):
        data = {"treasury": [{"date": "2026-01-08", "10 Yr": 4.12, "30 Yr": 4.56}],
                "fred": {"DGS2": series("2026-01-09", 3.8), "DGS10": series("2026-01-09", 4.22)}}
        self.assertEqual(values(data), {"US Treasury": 4.56, "FRED DGS2": 3.8, "FRED DGS10": 4.22})
        data["treasury"][0]["date"] = "2026-01-09"
        self.assertEqual([x["value"] for x in facts.build_facts(data)], [4.12, 4.56, 3.8])

    def test_spreads_use_selected_closes_and_require_coincident_dates(self):
        data = {"cboe_idx": {"VIX": series("2026-01-07", 18), "VXN": series("2026-01-07", 26)},
                "fred": {"VIXCLS": series("2026-01-09", 15), "VXNCLS": series("2026-01-09", 20)},
                "world": {"DFEDTARU": series("2026-01-09", 3.75), "ECBDFR": series("2026-01-08", 2)}}
        self.assertEqual(values(data)["computed from Cboe/FRED"], 5)
        self.assertNotIn("computed from FRED", values(data))
        del data["fred"]["VIXCLS"]
        self.assertNotIn("computed from Cboe/FRED", values(data))

    def test_missing_cftc_positions_never_become_zero(self):
        row = dict(market_and_exchange_names="NASDAQ-100 Consolidated", report_date_as_yyyy_mm_dd="2026-01-06",
                   lev_money_positions_long=0, lev_money_positions_short=200, dealer_positions_short=90)
        with patch.object(sources, "_get", return_value=json.dumps([row])):
            result = sources.cot()
        self.assertEqual(result["groups"], {"Leveraged funds": {"net_contracts": -200, "change": None}})
        self.assertIn("-200 contracts", minimal.nasdaq_html(minimal.brief_view({}), facts=facts.build_facts({"cot": result})))
        with patch.object(sources, "_get", return_value=json.dumps([dict(row, market_and_exchange_names="Nasdaq Other")])):
            with self.assertRaises(RuntimeError):
                sources.cot()

    def test_market_prices_follow_the_units_of_the_field(self):
        for row, expected in (({"last_price": 1}, 1), ({"last_price_dollars": "0.01"}, 1),
                              ({"last_price_dollars": 1}, 100), ({"last_price": 0}, 0),
                              ({"last_price": -1}, None), ({"yes_bid": 89, "yes_ask": 91}, 90)):
            self.assertEqual(sources._kalshi_percent(row), expected)
        response = {"markets": [{"event_ticker": "TEST", "close_time": "2026-01-13", "last_price": 1, "subtitle": "Above"}]}
        with patch.object(sources, "_get", return_value=json.dumps(response)):
            rows = sources.kalshi_macro()
        self.assertEqual(rows[0]["outcomes"][0]["yes_pct"], 1)

    def test_history_can_fill_a_failed_quote_without_hiding_the_failure(self):
        data = {"status": {"fred": {"detail": "timeout", "ok": False}}, "fred": {"VIXCLS": series("2026-01-08", 25)}}
        sources.use_history(data, "VIXCLS", {"2026-01-08": 25, "2026-01-09": 20})
        sources.use_history(data, "VIXCLS", {"2026-01-07": 22})
        self.assertEqual(values(data), {"FRED VIXCLS": 20})
        self.assertFalse(data["status"]["fred"]["ok"])
        self.assertIn("timeout", data["status"]["fred"]["detail"])

    def test_calendar_keeps_simultaneous_countries_but_drops_old_and_duplicate_rows(self):
        next_day = NOW + timedelta(days=1)
        rows = [dict(country=ccy, title="CPI", impact="High", date=dt.isoformat())
                for ccy, dt in (("USD", next_day), ("EUR", next_day), ("JPY", NOW - timedelta(seconds=1)))]
        with patch.object(sources, "_get", return_value=json.dumps(rows)):
            self.assertEqual([x["currency"] for x in sources.consensus_calendar(NOW)], ["USD", "EUR"])

    def test_central_bank_maintenance_is_not_a_healthy_empty_feed(self):
        with patch.object(sources, "_get", return_value="<html><title>Maintenance</title></html>"):
            with self.assertRaisesRegex(RuntimeError, "no dated feed entries"):
                sources.central_banks(NOW)

    def test_gap_in_monthly_observations_is_not_a_one_month_change(self):
        months = [{"year": "2025", "period": p, "value": n} for p, n in (("M10", 123), ("M12", 127))]
        resp = {"status": "REQUEST_SUCCEEDED", "Results": {"series": [{"seriesID": "CUSR0000SA0", "data": months}]}}
        with patch.object(sources, "_get", return_value=json.dumps(resp)):
            with self.assertRaisesRegex(RuntimeError, "no usable"):
                sources.bls(NOW.date())

    def test_probe_names_partial_series_without_printing_provider_text(self):
        out = io.StringIO()
        with redirect_stdout(out):
            av_probe.show("world", lambda: ({"X": "body"}, ["private info"]), ("X", "Y"))
            av_probe.show("world", lambda: 1 / 0)
        self.assertIn("missing Y", out.getvalue())
        self.assertIn("FAILED", out.getvalue())
        self.assertNotIn("private", out.getvalue())
        self.assertNotIn("body", out.getvalue())


class CacheRecovery(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def save(self, age, **parts):
        made = (NOW - timedelta(days=age)).isoformat()
        path = self.root / ("snapshot%d.json" % age)
        path.write_text(json.dumps({"generated_utc": made, **parts}))
        return made

    def test_partial_outages_mixed_vintages_and_no_recaching(self):
        made1 = self.save(1, fred={"VIXCLS": [1], "DGS10": series("2026-01-09", 4.12), "DGS2": series("2026-01-05", 4)},
                          reused={"fred:DGS2": "earlier"})
        made2 = self.save(2, fred={"DGS2": series("2026-01-08", 3.8), "VIXCLS": series("2026-01-08", 16)})
        current = {"status": {"fred": {"ok": False, "detail": "timeout"}}}
        sources.recover(current, self.root, NOW, validate=sources.validate_sources)
        self.assertEqual(current["reused"], {"fred:DGS10": made1, "fred:DGS2": made2, "fred:VIXCLS": made2})
        self.assertFalse(current["status"]["fred"]["ok"])
        self.assertIn("timeout", current["status"]["fred"]["detail"])
        self.assertEqual({f["saved_utc"] for f in facts.build_facts(current)}, {made1, made2})
        for path in self.root.glob("*.json"):
            path.unlink()
        self.save(1, **current)
        other = {"status": {"fred": {"ok": False}}}
        sources.recover(other, self.root, NOW, validate=sources.validate_sources)
        self.assertEqual(other["reused"], {})

    def test_malformed_snapshots_cannot_break_a_daily_run(self):
        run = Pipeline(self.root)
        self.addCleanup(run.close)
        directory = self.root / "data" / "structured"
        directory.mkdir()
        bad = {"generated_utc": (NOW - timedelta(days=1)).isoformat(), "treasury": [{"date": None}], "fiscal": "old",
               "fred": {"VIXCLS": ["broken"], "NASDAQ100": series("2026-01-09", 0), "DGS2": series("2026-01-09", 4.2)},
               "world": {"DFEDTARU": series("2026-01-09", 1, every=[])}, "cboe_idx": {"VXN": {"observations": []}}}
        path = directory / "2026-01-11-manual.json"
        path.write_text(json.dumps(bad))
        run.web.down.update({"fred": 503, "treasury": 503, "cboe": 503})
        run.web.answers = [{"headline": "Several inputs missing", "what_happened": {"summary": "Only partial coverage."}}]
        run.scheduled()
        self.assertEqual(json.loads(path.read_text()), bad)
        status = run.read("latest_status.json")
        self.assertTrue(status["status"]["ai"]["ok"])
        self.assertFalse(status["status"]["fred"]["ok"])
        self.assertIn("saved copy", run.page())
        self.assertIn("SAVED", run.web.prompts[0])
        self.assertNotIn("broken", run.web.prompts[0])

    def test_bad_rows_do_not_prevent_a_valid_calendar_or_prompt(self):
        next_day = NOW + timedelta(days=1)
        event = sources._cal_item(next_day, "CPI", "Statistics agency")
        event["utc"] = event.pop("sort")
        data = {"calendar": [None, {"event": "Invalid time"}, event], "status": {"calendar": {"ok": True}}}
        sources.validate_sources(data, NOW.date())
        self.assertEqual(data["calendar"], [event])
        self.assertIn("invalid data", data["status"]["calendar"]["detail"])
        self.assertIn("CPI", sources.to_prompt(data))
        self.assertNotIn("Invalid time", sources.to_prompt(data))
        self.assertIsInstance(sources.to_prompt({"calendar": True}), str)

    def test_saved_calendar_loses_finished_releases_in_the_same_hour(self):
        self.save(1, calendar=[{"event": str(m), "utc": (NOW + timedelta(minutes=m)).isoformat()} for m in (-1, 1)])
        s = {"status": {"calendar": {"ok": False}}}
        sources.recover(s, self.root, NOW)
        self.assertEqual([x["event"] for x in s["calendar"]], ["1"])


if __name__ == "__main__":
    unittest.main()
