"""Research: YouTube clipping tutorials and the niche's viral Shorts → a rulebook in every AI prompt. No network.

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

    def test_watches_tutorials_and_shorts_once_and_builds_the_rulebook(self):
        from clipfactory import campaigns, llm, research
        calls = []

        def ai(task, prompt, validate, video=None):
            calls.append((task, video))
            if task == "research":
                return validate({"rules": [{"area": "hook", "rule": "Put the payoff in the first 2 seconds",
                                            "why": "people swipe"}], "summary": "s"}), "gemini"
            return validate({"rules": [{"area": "hook", "rule": "Start on the payoff, no intro", "backed_by": "2"},
                                       {"area": "weird", "rule": "Keep captions to 3 words", "backed_by": 1}],
                             "summary": "Fast hooks win."}), "free-llm"
        with mock.patch.object(research, "search", return_value=RESULTS), \
                mock.patch.object(llm, "complete_json", side_effect=ai):
            msg = research.run(send=False)
            watched = [v["url"] for t, v in calls if t == "research"]
            self.assertIn("https://www.youtube.com/watch?v=tut1", watched)       # a tutorial
            self.assertIn("https://www.youtube.com/watch?v=short1", watched)     # a viral Short of the niche
            self.assertNotIn("https://www.youtube.com/watch?v=long1", watched)   # a 3 h stream isn't a lesson
            self.assertEqual(len(watched), len(set(watched)))                    # each video once
            n = len(calls)
            research.run(send=False)
            self.assertEqual(len([c for c in calls[n:] if c[0] == "research"]), 0)   # already watched: kept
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


if __name__ == "__main__":
    unittest.main()
