"""Codex's exact residual numeric-letter case; tests isolate each model reply."""
import copy
import unittest

from engine_case import EngineCase, engine, horizon


class UnicodeCompletion(EngineCase):
    def test_all_unicode_numeric_codepoints_are_not_narrative(self):
        numeric = [chr(i) for i in range(0x110000) if chr(i).isnumeric()]
        self.assertIn("一", numeric)
        self.assertTrue("一".isalpha())
        accepted = [f"U+{ord(ch):04X}" for ch in numeric if engine.has_words(ch)]
        self.assertEqual(accepted, [], "Numeric codepoints accepted as narrative")

    def test_numeric_letter_only_briefs_rejected_in_both_slots(self):
        for slot in ("daily", "manual"):
            for text in ("一二三", "壹貳參", "一、二、三", "一 ② Ⅹ"):
                for odds in ({}, {"next_day": horizon()}):
                    with self.subTest(slot=slot, text=text, odds=bool(odds)):
                        reply = {"headline": text, "outlook": odds}
                        mock = self.answers(reply, copy.deepcopy(reply))
                        try:
                            with self.assertRaises(RuntimeError):
                                self.brief(slot)
                            self.assertEqual(mock.call_count, 2)
                            self.assertEqual(self.ledger.items, [])
                            self.assertFalse(engine.LEDGER_FILE.exists())
                            self.assertEqual(list(engine.BRIEFS_DIR.iterdir()), [])
                        finally:
                            # Isolate all subtests, including red runs which wrongly saved a brief.
                            for path in engine.BRIEFS_DIR.glob("*.json"):
                                path.unlink()
                            for path in (engine.LEDGER_FILE, engine.MEMORY_FILE):
                                path.unlink(missing_ok=True)

    def test_multilingual_text_with_a_nonnumeric_letter_remains_usable(self):
        for text in ("世界", "市場", "一月经济增长", "Économie", "Ευρώπη", "الاقتصاد", "Rates 12"):
            with self.subTest(text=text):
                self.assertTrue(engine.has_words(text))
                self.assertTrue(engine.is_usable({"headline": text}, "daily"))
        self.answers({"headline": "市場"})
        self.assertEqual(self.brief()["headline"], "市場")


if __name__ == "__main__":
    unittest.main()
