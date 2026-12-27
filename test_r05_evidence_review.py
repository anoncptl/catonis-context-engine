"""Cross-module tests of the evidence readers see and the journal the workflow resumes."""
import http.client
import json
import tempfile
import unittest

import context_engine as engine
import discord
import facts
import minimal
import sitegen
from pipeline_case import Pipeline
from test_r00_auto_claude import FACTS, impact
from test_r00_auto_codex import brief as legacy_brief
from test_r05_brief import development


class EvidenceReview(unittest.TestCase):
    def test_storylines_distinguish_countries_direction_negation_and_topics(self):
        for changes in ({"title": "UK central bank raises policy rates"},
                        {"title": "US central bank cuts policy rates"},
                        {"title": "US central bank will not raise policy rates"},
                        {"region": "United Kingdom"}, {"topic": "inflation"}):
            first = development(title="US central bank raises policy rates", topic="policy", region="US")
            second = {**first, **changes}
            with self.subTest(changes=changes):
                engine.link_storylines([second], [{"id": "a", "made_utc": "2026-01-08", "developments": [first]}], "b", "2026-01-12")
                self.assertEqual(second["status"], "new")
                answer = {"developments": [first, second]}
                engine.clean_developments(answer, {"F2"})
                self.assertEqual(len(answer["developments"]), 2)
        self.assertFalse(facts.similar("The Fed will not cut rates in January", "The Fed will cut rates in January"))

    def test_history_ignores_damaged_and_future_dates(self):
        today = [development()]
        old = [{"made_utc": day, "developments": [development(first_seen=["bad"])]}
               for day in ("2026-99-99", "2026-01-17", "2026-01-07", "2026-01-08")]
        engine.link_storylines(today, old, "b", "2026-01-12")
        self.assertEqual(today[0]["first_seen"], "2026-01-07")

    def test_official_status_needs_a_specific_current_document(self):
        table = {"F1": FACTS[0], "F2": dict(FACTS[1], kind="official")}
        # F1 is a figure of an official source: it supports a "verified" observation, but it is no document.
        for claimed, refs, expected in (("official", [], "unconfirmed"), ("official", ["F1"], "verified"),
                                        ("official", ["F2"], "official"), ("verified", ["F2"], "official"),
                                        ("verified", ["F1"], "verified"), ("official", ["F1", "F2"], "official"),
                                        ("verified", ["F1", "F2"], "verified")):
            answer = {"developments": [development(evidence=claimed, supporting_fact_ids=refs)]}
            engine.clean_developments(answer, table)
            self.assertEqual(answer["developments"][0]["evidence"], expected)

    def test_stale_saved_or_expectation_only_never_makes_a_verified_observation_or_direction(self):
        for change, expected in (({"stale": True}, "older"), ({"saved_utc": "2026-01-09"}, "older"), ({"kind": "expectation"}, "unconfirmed"),
                                 ({"kind": "estimate"}, "unconfirmed"), ({"kind": "unofficial"}, "unconfirmed")):
            reply = {"nasdaq_impact": [impact(confidence="high")],
                     "developments": [development(supporting_fact_ids=["F1"])]}
            table = {"F1": dict(FACTS[0], **change)}
            engine.clean_developments(reply, table)
            engine.clean_impact(reply, table)
            self.assertEqual(reply["developments"][0]["evidence"], expected)
            entry = reply["nasdaq_impact"][0]
            self.assertEqual([entry[k] for k in ("direction", "confidence")], ["unclear", "low"])
        reply = {"nasdaq_impact": [impact(direction="positive", confidence="high")]}
        engine.clean_impact(reply, {"F1": dict(FACTS[0], kind="scheduled")})
        self.assertEqual(reply["nasdaq_impact"][0]["direction"], "mixed")

    def test_archived_evidence_cannot_be_filled_from_another_run(self):
        brief = legacy_brief()
        rows = brief.pop("facts")
        for damaged in ([*rows, rows[1]], [rows[0], {"id": "F2"}], [rows[0], dict(rows[1], source=None)]):
            b = dict(brief, snapshot=damaged)
            for view in (minimal.render(b, {"facts": rows}), sitegen.render_brief(b), "".join(discord.messages(b)), str(discord.card(b))):
                self.assertNotIn("Synthetic freight disruption", view)
        self.assertIn("table unavailable", minimal.render(brief, {"brief_id": "other", "facts": rows}))

    def test_an_outage_does_not_relabel_old_board_values_as_current(self):
        b = dict(legacy_brief(), snapshot=[dict(FACTS[0], source="FRED DFII10")])
        self.assertIn("10-year real yield", minimal.render(b))
        page = minimal.render(b, {"facts": [], "brief_id": None, "utc": "2026-01-13T14:00:00+00:00"})
        self.assertNotIn("10-year real yield", page)
        self.assertIn("could not produce", page)

    def test_unpaired_surrogates_only_affect_the_damaged_text(self):
        brief = dict(legacy_brief(), headline="Prices \ud800 rise 📈 <today>")
        status = {"status": {"fed": {"name": "Fed\udfff", "ok": False}}, "facts": []}
        for output in (minimal.render(brief), sitegen.render_status(status)[0], sitegen.quality_html(status)):
            self.assertIn("\ufffd", output.encode().decode())
        self.assertIn("📈 &lt;today&gt;", minimal.render(brief))
        self.assertIn("\ud800", brief["headline"])

    def test_unrelated_feed_links_are_not_post_sources(self):
        entries = engine.parse_rss("<rss><item><link>https://example.invalid/anything</link></item></rss>")
        self.assertEqual(entries, [])


class DeliveryReview(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.run_ = Pipeline(root.name)
        self.addCleanup(self.run_.close)

    def test_calendar_and_filing_evidence_reach_the_archive_and_digest(self):
        self.run_.scheduled()
        b = self.run_.read("briefs/2026-01-12-daily.json")
        self.assertEqual({f.get("kind") for f in b["impact_facts"]}, {"official", "scheduled", None})
        for output in (self.run_.page(), self.run_.page("b/2026-01-12-daily.html"), " ".join(self.run_.web.posted)):
            self.assertIn("SEC EDGAR 0001-26-1", output)
            self.assertIn("BLS release schedule", output)
            self.assertIn("NQ futures", output)
        self.assertIn("-27,000 contracts", self.run_.page())
        self.assertIn("QQQ and NQ returns can differ", self.run_.page())
        self.assertNotIn("Same percentages apply", self.run_.page())
        self.assertIn("data-label=\"Forecast\"", self.run_.page())

    def test_ambiguous_gateway_response_is_visible_after_resume(self):
        self.run_.web.discord_errors = [504]
        self.run_.scheduled()
        record = self.run_.read("delivery/discord.json")
        self.assertEqual((record["unconfirmed"], record["state"]), ([1], "done"))
        self.assertEqual(self.run_.web.posted, record["parts"][1:])
        self.run_.scheduled()
        self.assertEqual(self.run_.web.posted, record["parts"][1:])
        self.assertEqual(len(self.run_.web.prompts), 1)
        status = self.run_.read("latest_status.json")["status"]["discord"]
        self.assertFalse(status["ok"])
        self.assertIn("1 unconfirmed", status["detail"])
        self.assertIn("1 unconfirmed", self.run_.page("sources.html"))

    def test_incomplete_http_response_is_not_a_known_rejection(self):
        self.run_.web.discord_errors = [http.client.BadStatusLine("truncated")]
        self.run_.scheduled()
        self.assertEqual(self.run_.read("delivery/discord.json")["unconfirmed"], [1])
        self.assertNotIn("truncated", self.run_.page("sources.html"))

    def test_a_damaged_status_cannot_lose_new_delivery_progress(self):
        self.run_.web.discord_errors = [None, 400]
        self.run_.scheduled()
        path = self.run_.root / "data" / "latest_status.json"
        path.write_text('{"unfinished"')
        self.run_.scheduled()
        record = self.run_.read("delivery/discord.json")
        self.assertEqual(record["state"], "done")
        self.assertEqual(record["parts"], self.run_.web.posted)
        self.assertEqual(path.read_text(), '{"unfinished"')
        self.run_.scheduled()
        self.assertEqual(len(self.run_.web.prompts), 1)
        self.assertEqual(record["parts"], self.run_.web.posted)

    def test_bad_progress_markers_are_not_an_instruction_to_resume(self):
        self.run_.web.discord_errors = [400]
        self.run_.scheduled()
        path = self.run_.root / "data" / "delivery" / "discord.json"
        record = self.run_.read("delivery/discord.json")
        for changed in ({"unconfirmed": [1]}, {"parts": [""]}, {"parts": ["x" * 2001]}, {"created_utc": "2100-01-01T00:00:00Z"}):
            path.write_text(json.dumps({**record, **changed}))
            self.assertIsNone(discord.resume(path))
        self.assertEqual(self.run_.web.posted, [])


if __name__ == "__main__":
    unittest.main()
