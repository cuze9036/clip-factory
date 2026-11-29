"""Research: YouTube clipping tutorials (read from their subtitles), the niche's viral Shorts (watched by Gemini)
and web articles → Gemini (thinking) analyses all of it → a playbook in every AI prompt. No network.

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
WEB = [{"url": "https://blog.example.com/hooks", "title": "Hook formulas"}]
PAGE = {"title": "Hook formulas", "text": "[Web page]\n" + "start with the payoff " * 100, "links": []}


def merged(d):
    return d({"rules": [{"area": "hook", "rule": "Start on the payoff, no intro", "backed_by": "3"},
                        {"area": "weird", "rule": "Keep captions to 3 words", "backed_by": 1}],
              "hooks": ["You won't believe what X did"], "titles": ["Nobody expected this in GTA 6"],
              "dont": ["slow intros"], "niche": [{"topic": "GTA 6", "tip": "Show the map leak first"}],
              "summary": "Fast hooks win."})


class ResearchTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        os.environ["CLIPFACTORY_DATA"] = self.tmp.name
        from clipfactory import db
        db._local.__dict__.clear()

    def tearDown(self):
        self.tmp.cleanup()

    def _patches(self, research, llm, ai, subs):
        from clipfactory import webpage
        return [mock.patch.object(research, "search", return_value=RESULTS),
                mock.patch.object(research, "web_search", return_value=WEB),
                mock.patch.object(research, "top_comments", return_value=["the ending got me"]),
                mock.patch.object(webpage, "read", return_value=PAGE),
                mock.patch.object(research, "transcript", side_effect=subs),
                mock.patch.object(research, "listen", side_effect=lambda v: "whisper heard: zoom in early " * 20),
                mock.patch.object(llm, "complete_json", side_effect=ai), mock.patch("time.sleep")]

    def test_reads_tutorials_watches_shorts_reads_articles_once_and_builds_the_playbook(self):
        from clipfactory import campaigns, llm, research
        calls, read = [], []

        def ai(task, prompt, validate, video=None):
            calls.append((task, video, prompt))
            if task == "research":
                return validate({"rules": [{"area": "hook", "rule": "Put the payoff in the first 2 seconds",
                                            "why": "people swipe"}], "hooks": ["Wait for it"],
                                 "summary": "s"}), "free-llm"
            return merged(validate), "gemini"

        def subs(vid):
            read.append(vid)
            return "the hook is everything " * 30
        ps = self._patches(research, llm, ai, subs)
        for p in ps:
            p.start()
        try:
            msg = research.run(send=False)
            watched = [v["url"] for t, v, _ in calls if t == "research" and v]
            self.assertEqual(read, ["tut1"])                                       # tutorial: its subtitles, no video
            self.assertTrue(any("the hook is everything" in p for t, v, p in calls if t == "research" and not v))
            self.assertEqual(watched, ["https://www.youtube.com/watch?v=short1"])   # viral Short: Gemini watches it
            self.assertTrue(any("the ending got me" in p for t, v, p in calls if v))   # with its top comments
            self.assertTrue(any("start with the payoff" in p for t, v, p in calls if t == "research" and not v))
            merge = [p for t, v, p in calls if t == "research_merge"]
            self.assertEqual(len(merge), 1)
            self.assertIn("GTA 6 Lucia insane", merge[0])                           # everything studied is analysed
            n = len(calls)
            research.run(send=False)
            self.assertEqual([c for c in calls[n:] if c[0] == "research"], [])    # studied once, kept
        finally:
            for p in ps:
                p.stop()
        self.assertIn("Fast hooks win.", msg)
        self.assertIn("3 sources", msg)
        data = research.current()
        self.assertEqual((data["rules"][0]["backed_by"], data["rules"][1]["area"]), (3, "other"))
        self.assertEqual(data["articles"], 1)
        block = llm.rules_block(campaigns.get(campaigns.suggest({"name": "X", "platforms": ["youtube"],
                                                                 "rate_per_1k": 1}, "pasted")))
        self.assertIn("[hook] Start on the payoff, no intro", block)
        self.assertIn("Title formulas that work: Nobody expected this in GTA 6", block)
        md = (research.config.data_dir() / "learning" / "research.md").read_text(encoding="utf-8")
        for part in ("### Hook", "## Hook formulas", "## Niche notes", "GTA 6 Lucia insane",
                     "https://blog.example.com/hooks"):
            self.assertIn(part, md)
        self.assertFalse(research.due())
        saved = json.loads((research.folder() / "tut1.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["kind"], "tutorial")

    def test_busy_ai_tries_again_in_hours_not_days(self):
        from clipfactory import llm, research
        from clipfactory.util import parse_iso, utcnow
        ps = self._patches(research, llm, mock.Mock(side_effect=llm.LLMError("gemini: 503 UNAVAILABLE")),
                           lambda v: "says " * 100)
        for p in ps:
            p.start()
        try:
            self.assertIn("trying again in 3 hours", research.run(send=False))
        finally:
            for p in ps:
                p.stop()
        self.assertFalse(research.due())
        age = utcnow() - parse_iso(research.db.kv_get("research_last_run"))
        self.assertTrue(research.dt.timedelta(days=2) < age < research.dt.timedelta(days=3))   # due again in ~3 h

    def test_youtube_refusing_subtitles_means_whisper_listens(self):
        from clipfactory import llm, research
        def ai(task, prompt, validate, video=None):
            if task == "research_merge":
                return merged(validate), "gemini"
            return validate({"rules": [{"area": "crop", "rule": "Face cam on top"}]}), "free-llm"
        ps = self._patches(research, llm, ai, mock.Mock(side_effect=research.RateLimited("too many")))
        for p in ps:
            p.start()
        try:
            msg = research.run(send=False)
        finally:
            for p in ps:
                p.stop()
        self.assertIn("3 sources", msg)                                            # tutorial heard by Whisper
        self.assertEqual({s["kind"] for s in research.studied()}, {"tutorial", "example", "article"})

    def test_bing_links_are_decoded_and_social_sites_skipped(self):
        import base64
        from clipfactory import research
        enc = "a1" + base64.urlsafe_b64encode(b"https://blog.example.com/shorts-hooks").decode().rstrip("=")
        html = ('<li class="b_algo"><h2><a href="https://www.bing.com/ck/a?!&amp;p=x&amp;u=' + enc
                + '">Good <b>guide</b></a></h2></li><li class="b_algo"><h2><a href="https://www.tiktok.com/@x">'
                'TikTok</a></h2></li>')
        with mock.patch("requests.get", return_value=mock.Mock(text=html)):
            self.assertEqual(research._bing("q"), [{"url": "https://blog.example.com/shorts-hooks", "title": "Good guide"}])

    def test_duckduckgo_results_without_junk(self):
        from clipfactory import research, whop_page
        links = ["https://duckduckgo.com/l/?uddg=" + u + "&rut=1" for u in [
            "https%3A%2F%2Fvidiq.com%2Fblog%2Fviral-video-hooks-shorts%2F",
            "https%3A%2F%2Fen.wikipedia.org%2Fwiki%2FYouTube",
            "https%3A%2F%2Fxxx-videos.example%2Fviral",
            "https%3A%2F%2Fwww.healthsite.example%2Fflu-symptoms",
        ]]
        page = "text" + chr(10) * 2 + "Links on the page:" + chr(10) + chr(10).join(links)
        with mock.patch.object(whop_page, "render", return_value=page):
            self.assertEqual([x["url"] for x in research.web_search("q")],
                             ["https://vidiq.com/blog/viral-video-hooks-shorts/"])

    def test_gemini_share_used_up_means_free_ai_reads_the_short(self):
        from clipfactory import llm, research
        seen = []

        def ai(task, prompt, validate, video=None):
            seen.append(bool(video))
            if task == "research_merge":
                return merged(validate), "gemini"
            return validate({"rules": [{"area": "titles", "rule": "Ask a question"}]}), "free-llm"
        research.db.kv_set(research._gem_key(), 99)
        ps = self._patches(research, llm, ai, lambda v: "lucia says wait for it " * 20)
        for p in ps:
            p.start()
        try:
            research.run(send=False)
        finally:
            for p in ps:
                p.stop()
        self.assertNotIn(True, seen)                 # nothing sent to Gemini to watch
        self.assertIn("example", {s["kind"] for s in research.studied()})

    def test_analysis_tasks_ask_gemini_first_with_thinking(self):
        from clipfactory import config, llm
        gem = {"name": "gemini", "type": "gemini", "model": "g", "api_key": "k"}
        free = {"name": "free-llm", "type": "openai", "model": "f", "api_key": "k", "base_url": "u"}
        seen = []
        with mock.patch.object(llm, "providers", return_value=[free, gem]), \
                mock.patch.object(llm, "_gemini", side_effect=lambda p, pr, v, think=False: seen.append(
                    ("gemini", think)) or '{"ok": 1}'), \
                mock.patch.object(llm, "_openai", side_effect=lambda p, pr: seen.append(("free", False)) or '{"ok": 1}'):
            llm.complete_json("research_merge", "analyse a", lambda d: d)
            llm.complete_json("titles", "write b", lambda d: d)
        self.assertEqual(seen, [("gemini", True), ("free", False)])
        self.assertIn("research_merge", config.section("llm")["gemini_tasks"])


if __name__ == "__main__":
    unittest.main()
