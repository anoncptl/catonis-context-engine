"""Synthetic regressions for the second independent acceptance review."""
import copy
import json
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from engine_case import DAY, NOW, REF, EngineCase, engine, horizon
from test_c01_recovery import AFTER_OPEN, AFTER_CLOSE, CLOSES
import discord
import minimal
import scoring
import sitegen


def open_row(ref=REF, h="next_day"):
    return {"id": ref + "|" + h, "brief": "earlier", "made_utc": NOW.isoformat(),
            "ref_date": ref, "horizon": h, "sessions": scoring.HORIZONS[h], "status": "open",
            "lower_pct": -1, "upper_pct": 1, "probs": {"bear": 20, "base": 50, "bull": 30}}


def reduced_row(ref=REF):
    return {"ref_date": ref, "horizon": "next_day", "status": "resolved",
            "brier": .5, "brier_equal": .6667, "brier_history": .5}


def book(rows):
    with patch.object(scoring.Path, "exists", return_value=False):
        result = scoring.Ledger("synthetic-unused")
    result.items = copy.deepcopy(rows)
    return result


class BriefReviewRegression(EngineCase):
    def reply(self, **outlook):
        return {"headline": "Markets await data", "outlook": outlook}

    def test_partial_preopen_daily_rerun_retains_owners_and_adds_only_new_horizon(self):
        self.answers(self.reply(next_day=horizon(), next_week=horizon()),
                     self.reply(next_day=horizon(-3, 3), next_month=horizon()))
        first = self.brief()
        path = engine.BRIEFS_DIR / (first["id"] + ".json")
        before, rows = path.read_bytes(), self.read(engine.LEDGER_FILE)
        second = self.brief(now=NOW + timedelta(minutes=3))
        self.assertNotEqual(first["id"], second["id"])
        self.assertEqual(second["outlook"].keys(), {"next_month"})
        self.assertIn("earlier forecast", second["outlook_problems"]["next_day"])
        self.assertEqual(path.read_bytes(), before)
        saved = self.read(engine.LEDGER_FILE)
        self.assertEqual(saved[:2], rows)
        self.assertEqual(saved[2]["brief"], second["id"])
        self.assertEqual(saved[2]["sessions"], 21)
        self.assertEqual(saved[2]["made_utc"], second["made_utc"])

    def test_preopen_manual_run_cannot_take_over_saved_daily_forecast(self):
        self.answers(self.reply(next_day=horizon()), self.reply(next_day=horizon(-2, 2), next_week=horizon()))
        first = self.brief()
        path = engine.BRIEFS_DIR / (first["id"] + ".json")
        before, row = path.read_bytes(), self.read(engine.LEDGER_FILE)[0]
        second = self.brief("manual", NOW + timedelta(minutes=2))
        self.assertEqual(second["outlook"].keys(), {"next_week"})
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(self.read(engine.LEDGER_FILE)[0], row)
        self.assertNotIn("next_day", engine.recent_briefs(1)[0]["outlook"])

    def test_third_preopen_full_daily_rerun_is_latest_by_issuance_time(self):
        self.answers(self.reply(next_day=horizon()), {"headline": "Middle narrative"},
                     {"headline": "Latest narrative", "outlook": {"next_day": horizon(-2, 2)}})
        first = self.brief()
        second = self.brief(now=NOW + timedelta(minutes=1))
        third = self.brief(now=NOW + timedelta(minutes=2))
        self.assertEqual(third["id"], first["id"])
        self.assertNotEqual(second["id"], third["id"])
        self.assertEqual(self.read(engine.LEDGER_FILE)[0]["lower_pct"], -2)
        self.assertEqual(engine.recent_briefs(1)[0]["id"], third["id"])
        dest = self.root / "render"
        self.assertEqual(sitegen.build(engine.DATA, dest), 2)
        self.assertIn("Latest narrative", (dest / "index.html").read_text())

    def test_manual_digit_only_rejected_with_or_without_odds(self):
        for outlook in ({}, {"next_day": horizon()}):
            with self.subTest(outlook=outlook):
                reply = {"headline": "1", "outlook": outlook}
                mock = self.answers(reply, copy.deepcopy(reply))
                with self.assertRaises(RuntimeError):
                    self.brief("manual")
                self.assertEqual(mock.call_count, 2)
                self.assertEqual(self.ledger.items, [])
                self.assertFalse(engine.LEDGER_FILE.exists())
                self.assertEqual(list(engine.BRIEFS_DIR.iterdir()), [])

    def test_optional_blank_text_does_not_consume_a_repair_call(self):
        o = horizon()
        o["confidence_reason"] = " "
        o["scenarios"][0]["invalidation"] = ""
        o["scenarios"][0]["text"] = ""
        mock = self.answers(dict(self.reply(next_day=o), fan_reason="", record_comment=" ",
                                 what_happened={"macro": "", "summary": "Rates held."}))
        made = self.brief()
        self.assertEqual(mock.call_count, 1)
        self.assertNotIn("field_problems", made)
        self.assertEqual(made["what_happened"], {"summary": "Rates held."})
        self.assertNotIn("confidence_reason", made["outlook"]["next_day"])

    def test_unknown_horizon_warning_describes_initial_omission(self):
        mock = self.answers(self.reply(next_weeek=horizon()), self.reply(next_week=horizon()))
        made = self.brief()
        self.assertEqual(mock.call_count, 2)
        self.assertEqual(made["outlook"].keys(), {"next_week"})
        self.assertIn("initial answer", made["outlook_problems"]["next_weeek"])

    def test_reduced_resolved_row_cannot_supply_manual_forecast_details(self):
        row = reduced_row()
        engine.LEDGER_FILE.write_text(json.dumps([row]))
        self.answers(self.reply(next_day=horizon()))
        made = self.brief("manual", AFTER_OPEN)
        self.assertEqual(made["outlook"], {})
        self.assertEqual(self.read(engine.LEDGER_FILE), [row])
        self.assertIn("earlier forecast", made["outlook_problems"]["next_day"])
        self.assertNotIn("Outlook fan", minimal.render(made, {"ndx_recent": CLOSES}))
        self.assertNotIn("historical comparison only", sitegen.render_brief(made))

    def test_invalid_archive_with_matching_horizon_explains_withholding(self):
        row = dict(open_row(), sessions=7)
        engine.LEDGER_FILE.write_text(json.dumps([row]))
        self.answers(self.reply(next_day=horizon(), next_week=horizon()))
        made = self.brief()
        self.assertEqual(made["outlook"].keys(), {"next_week"})
        self.assertIn("invalid archived record", made["outlook_problems"]["next_day"])
        self.assertEqual(self.read(engine.LEDGER_FILE)[0], row)

    def test_manual_reference_is_suppressed_by_all_forecast_consumers(self):
        self.answers(self.reply(next_day=horizon()), self.reply(next_day=horizon(-3, 3)))
        first = self.brief()
        manual = self.brief("manual", AFTER_OPEN)
        self.assertTrue(manual["outlook"]["next_day"]["reference_only"])
        self.assertEqual(manual["outlook"]["next_day"]["source_brief"], first["id"])
        for page in (minimal.render(manual, {"ndx_recent": CLOSES}), sitegen.render_brief(manual)):
            self.assertIn("historical comparison only", page)
            self.assertNotIn("Outlook fan", page)
            self.assertNotIn('class="strip"', page)
        self.assertEqual(engine.recent_briefs(1)[0]["outlook"], {})
        payload = json.dumps(discord.messages(manual)) + json.dumps(discord.card(manual))
        self.assertNotIn("20%", payload)
        self.assertNotIn("50%", payload)


class LedgerReviewRegression(unittest.TestCase):
    def test_bad_open_horizons_ref_dates_and_session_counts_are_preserved(self):
        rows = [dict(open_row(h="next_week"), sessions=1),
                dict(open_row(), sessions=0), dict(open_row(), sessions=-1),
                dict(open_row(), sessions=True), dict(open_row(), sessions=1.0),
                dict(open_row(), horizon="unknown"), dict(open_row(), ref_date="invalid"),
                dict(open_row(), ref_date="2026-01-11"), dict(open_row(), made_utc="invalid")]
        missing = open_row()
        missing.pop("sessions")
        rows.append(missing)
        ledger = book(rows)
        history = {REF: 100, DAY: 110, "2026-01-20": 120}
        self.assertEqual(ledger.resolve(history), [])
        self.assertEqual(ledger.missing_closes(history), [])
        self.assertEqual(ledger.items, rows)
        self.assertEqual(ledger.summary()["not_gradable"], len(rows))
        self.assertIn("invalid session count", sitegen.render_record(rows))
        self.assertEqual(ledger.record("replacement", NOW.isoformat(), REF, {"next_day": horizon()}, None, {}, {}), [])

    def test_new_write_rejects_bad_timestamp_before_touching_old_rows(self):
        original = open_row()
        ledger = book([original])
        for stamp in ("invalid", None, "2026-01-12T10:00:00", AFTER_CLOSE.isoformat()):
            with self.subTest(stamp=stamp):
                self.assertEqual(ledger.record("new", stamp, REF, {"next_day": horizon()}, None, {}, {}), [])
                self.assertEqual(ledger.items, [original])
        self.assertEqual(ledger.record("new", NOW.isoformat(), "bad", {"next_day": horizon()}, None, {}, {}), [])
        self.assertEqual(ledger.record("new", NOW.isoformat(), "2026-01-11", {"next_day": horizon()}, None, {}, {}), [])
        self.assertEqual(ledger.items, [original])

    def test_unrelated_idless_legacy_row_cannot_interrupt_new_issuance(self):
        row = reduced_row("2026-01-08")
        ledger = book([row])
        added = ledger.record("new", NOW.isoformat(), REF, {"next_day": horizon()}, None, {}, {})
        self.assertEqual(len(added), 1)
        self.assertEqual(ledger.items[0], row)
        self.assertEqual(added[0]["id"], REF + "|next_day")

    def test_idless_matching_resolved_row_blocks_duplicate(self):
        row = reduced_row()
        ledger = book([row])
        self.assertEqual(ledger.record("new", NOW.isoformat(), REF, {"next_day": horizon()}, None, {}, {}), [])
        self.assertEqual(ledger.items, [row])

    def test_score_eligibility_and_accuracy_denominators_are_distinct(self):
        full = dict(open_row(), status="resolved", outcome="base", change_pct=0.0,
                    brier=.38, brier_equal=.6667, brier_history=.375)
        unknown = dict(full, ref_date="2026-01-08", id="2026-01-08|next_day", made_utc="2026-01-09T14:00:00+00:00", outcome="unknown")
        reduced = reduced_row("2026-01-07")
        rows = [full, unknown, reduced]
        b = book(rows)
        result = scoring.scoreboard(rows)["next_day"]
        self.assertEqual((result["n"], result["n_top_pick"], result["top_pick_right"]), (3, 1, 1))
        self.assertIn("Top pick right 1/1", b.prompt_block())
        page = sitegen.render_record(rows)
        self.assertIn('<td class="n">3</td>', page)
        self.assertIn('<td class="n">1/1</td>', page)
        self.assertIn("Top pick right n/a", book([reduced]).prompt_block())
        self.assertIn('<td class="n">1</td><td class="n"><b>0.500</b>', sitegen.render_record([reduced]))
        self.assertEqual(b.items, rows)

    def test_detailed_idless_resolved_row_renders_exclusion_reason(self):
        row = dict(open_row(), status="resolved", ref_date="2026-01-11", outcome="base",
                   change_pct=0., brier=.38, brier_equal=.6667, brier_history=None)
        row.pop("id")
        page = sitegen.render_record([row])
        self.assertIn("reference date was not a trading day", page)
        self.assertIn("not counted", page)


if __name__ == "__main__":
    unittest.main()
