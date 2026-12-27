"""Final focused regressions against the two residual independent review findings."""
import copy
import json
import unittest
from datetime import datetime, timedelta, timezone

from engine_case import DAY, NOW, REF, EngineCase, engine, horizon
from test_c01_final_review import open_row, reduced_row, book
from test_c01_recovery import AFTER_OPEN
import scoring
import sitegen


class AcceptanceBoundary(EngineCase):
    def reply(self, **outlook):
        return {"headline": "Markets await data", "outlook": outlook}

    def test_malformed_horizon_arrays_and_objects_do_not_block_other_forecasts(self):
        for bad in ([], {"bad": "horizon"}):
            with self.subTest(bad=bad):
                row = dict(open_row(), horizon=bad)
                engine.LEDGER_FILE.write_text(json.dumps([row]))
                self.answers(self.reply(next_day=horizon(), next_week=horizon()))
                made = self.brief()
                self.assertEqual(set(made["outlook"]), {"next_week"})
                self.assertIn("invalid archived record", made["outlook_problems"]["next_day"])
                saved = self.read(engine.LEDGER_FILE)
                self.assertEqual(saved[0], row)
                self.assertEqual(saved[1]["horizon"], "next_week")

    def test_manual_comparison_cannot_display_invalid_conflicting_archive(self):
        for bad in ([], {"bad": "horizon"}, None):
            with self.subTest(bad=bad):
                row = dict(open_row(), horizon=bad)
                engine.LEDGER_FILE.write_text(json.dumps([row]))
                self.answers(self.reply(next_day=horizon()))
                made = self.brief("manual", AFTER_OPEN)
                self.assertEqual(made["outlook"], {})
                self.assertIn("invalid archived record", made["outlook_problems"]["next_day"])
                self.assertEqual(self.read(engine.LEDGER_FILE), [row])

    def test_unicode_numeric_only_headline_is_rejected_all_slots(self):
        for slot in ("daily", "manual"):
            for number in ("²", "Ⅷ", "½", "⑩", "١٢", "12"):
                for odds in ({}, {"next_day": horizon()}):
                    with self.subTest(slot=slot, text=number, odds=bool(odds)):
                        reply = {"headline": number, "outlook": odds}
                        mock = self.answers(reply, copy.deepcopy(reply))
                        with self.assertRaises(RuntimeError):
                            self.brief(slot)
                        self.assertEqual(mock.call_count, 2)
                        self.assertEqual(self.ledger.items, [])
                        self.assertFalse(engine.LEDGER_FILE.exists())
                        self.assertEqual(list(engine.BRIEFS_DIR.iterdir()), [])

    def test_real_unicode_letters_are_usable_and_null_fields_are_optional(self):
        for text in ("Économie", "世界", "Ευρώπη"):
            with self.subTest(text=text):
                self.assertTrue(engine.has_words(text))
        o = horizon()
        o["confidence_reason"] = None
        o["scenarios"][0]["text"] = None
        mock = self.answers(dict(self.reply(next_day=o), fan_reason=None, record_comment=None,
                                 what_happened={"macro": None, "summary": "Rates held."}))
        made = self.brief()
        self.assertEqual(mock.call_count, 1)
        self.assertNotIn("field_problems", made)
        self.assertEqual(made["what_happened"], {"summary": "Rates held."})
        self.assertNotIn("confidence_reason", made["outlook"]["next_day"])

    def test_preopen_manual_then_daily_keeps_manual_forecast_owner(self):
        self.answers(self.reply(next_day=horizon()), self.reply(next_day=horizon(-2, 2), next_week=horizon()))
        first = self.brief("manual")
        raw = (engine.BRIEFS_DIR / (first["id"] + ".json")).read_bytes()
        rows = self.read(engine.LEDGER_FILE)
        later = self.brief("daily", NOW + timedelta(minutes=5))
        self.assertEqual(set(later["outlook"]), {"next_week"})
        self.assertIn("earlier forecast", later["outlook_problems"]["next_day"])
        self.assertEqual(self.read(engine.LEDGER_FILE)[0], rows[0])
        self.assertEqual((engine.BRIEFS_DIR / (first["id"] + ".json")).read_bytes(), raw)

    def test_weekend_brief_and_next_session_keep_original_forecast_owner(self):
        saturday = datetime(2026, 1, 10, 15, tzinfo=timezone.utc)
        self.answers(self.reply(next_day=horizon()), self.reply(next_day=horizon(-2, 2), next_week=horizon()))
        ledger = scoring.Ledger(engine.LEDGER_FILE)
        engine.datetime.now.return_value = saturday
        first = engine.make_brief(saturday, "manual", "2026-01-10", [], {"status": {}}, ledger, [], None, None, {}, {})
        ledger.save()
        self.assertEqual(first["ref_date"], REF)
        engine.datetime.now.return_value = NOW
        later = self.brief("daily")
        self.assertEqual(later["ref_date"], REF)
        self.assertEqual(set(later["outlook"]), {"next_week"})
        self.assertEqual(self.read(engine.LEDGER_FILE)[0]["brief"], first["id"])


class LedgerAcceptanceBoundary(unittest.TestCase):
    def test_archive_rendering_preserves_malformed_horizons_and_valid_sibling(self):
        rows = [dict(open_row(), horizon=[]), dict(open_row(), horizon={"key": "value"}),
                dict(open_row(), horizon=None), open_row(h="next_week"), None, []]
        before = copy.deepcopy(rows)
        page = sitegen.render_record(rows)
        self.assertEqual(page.count("invalid horizon value"), 5)
        self.assertIn("invalid horizon", page)
        self.assertIn("invalid record object", page)
        self.assertIn("Next 5 sessions", page)
        self.assertEqual(rows, before)

    def test_full_resolved_missing_or_wrong_sessions_remain_visible_not_graded(self):
        full = dict(open_row(), status="resolved", outcome="base", change_pct=0.0,
                    brier=.38, brier_equal=.6667, brier_history=.375)
        missing = dict(full)
        missing.pop("sessions")
        wrong = dict(full, sessions=5)
        reduced = reduced_row("2026-01-08")
        rows = [missing, wrong, reduced]
        b = book(rows)
        self.assertEqual(b.summary()["not_gradable"], 2)
        self.assertEqual(b.summary()["resolved"], 1)
        self.assertEqual(scoring.scoreboard(rows)["next_day"]["n"], 1)
        self.assertIn("invalid session count", sitegen.render_record(rows))
        self.assertIn("Legacy recorded scores", sitegen.render_record(rows))
        self.assertEqual(b.items, rows)


if __name__ == "__main__":
    unittest.main()
