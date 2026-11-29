"""Research: YouTube clipping tutorials (read from their subtitles) and the niche's viral Shorts (watched by Gemini)
→ a rulebook in every AI prompt. No network.

Run:  python -m unittest tests.test_research
"""
import json
import os
import tempfile
import unittest
from unittest import mock

RESULTS = [{"id": "tut1", "title": "How I get 1M views clipping", "views": 900000, "duration": 600, "channel": "A"},
           {"id": "long1", "title": "3h stream", "views": 2000000, "duration": 10000, "channel": "B"},
           {"id": "short1", "title": "GTA 6 Lucia insane", "views": 5000000, "duration": 25, "channel": "C"}]


class ResearchTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        os.environ["CLIPFACTORY_DATA"] = self.tmp.name
        from clipfactory import db
        db._local.__dict__.clear()

    def tearDown(self):
        self.tmp.cleanup()

    def test_reads_tutorials_watches_shorts_once_and_builds_the_rulebook(self):
        from clipfactory import campaigns, llm, research
        calls, read = [], []

        def ai(task, prompt, validate, video=None):
            calls.append((task, video, prompt))
            if task == "research":
                return validate({"rules": [{"area": "hook", "rule": "Put the payoff in the first 2 seconds",
                                            "why": "people swipe"}], "summary": "s"}), "gemini"
            return validate({"rules": [{"area": "hook", "rule": "Start on the payoff, no intro", "backed_by": "2"},
                                       {"area": "weird", "rule": "Keep captions to 3 words", "backed_by": 1}],
                             "summary": "Fast hooks win."}), "free-llm"

        def subs(vid):
            read.append(vid)
            return "the hook is everything " * 30
        with mock.patch.object(research, "search", return_value=RESULTS), \
                mock.patch.object(research, "transcript", side_effect=subs), \
                mock.patch.object(llm, "complete_json", side_effect=ai), mock.patch("time.sleep"):
            msg = research.run(send=False)
            watched = [v["url"] for t, v, _ in calls if t == "research" and v]
            self.assertEqual(read, ["tut1"])                                       # tutorial: its subtitles, no video
            self.assertTrue(any("the hook is everything" in p for t, v, p in calls if t == "research" and not v))
            self.assertEqual(watched, ["https://www.youtube.com/watch?v=short1"])   # viral Short: Gemini watches it
            n = len(calls)
            research.run(send=False)
            self.assertEqual([c for c in calls[n:] if c[0] == "research"], [])    # studied once, kept
        self.assertIn("Fast hooks win.", msg)
        rules = research.current()["rules"]
        self.assertEqual((rules[0]["backed_by"], rules[1]["area"]), (2, "other"))
        block = llm.rules_block(campaigns.get(campaigns.suggest({"name": "X", "platforms": ["youtube"],
                                                                 "rate_per_1k": 1}, "pasted")))
        self.assertIn("[hook] Start on the payoff, no intro", block)
        md = (research.config.data_dir() / "learning" / "research.md").read_text(encoding="utf-8")
        self.assertIn("## Hook", md)
        self.assertIn("GTA 6 Lucia insane", md)
        self.assertFalse(research.due())
        saved = json.loads((research.folder() / "tut1.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["kind"], "tutorial")

    def test_busy_ai_tries_again_in_hours_not_a_week(self):
        from clipfactory import llm, research
        from clipfactory.util import parse_iso, utcnow
        with mock.patch.object(research, "search", return_value=RESULTS), \
                mock.patch.object(research, "transcript", return_value="says " * 100), \
                mock.patch.object(llm, "complete_json", side_effect=llm.LLMError("gemini: 503 UNAVAILABLE")), \
                mock.patch("time.sleep"):
            self.assertIn("trying again in 3 hours", research.run(send=False))
        self.assertFalse(research.due())
        age = utcnow() - parse_iso(research.db.kv_get("research_last_run"))
        self.assertTrue(research.dt.timedelta(days=6) < age < research.dt.timedelta(days=7))   # due again in ~3 h


if __name__ == "__main__":
    unittest.main()
