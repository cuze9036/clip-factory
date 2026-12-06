"""Removing a campaign: it stops, its card leaves Discord and nothing of it posts again, whatever re-queues posts.

Run:  python -m unittest tests.test_remove
"""
import datetime as dt
import os
import tempfile
import unittest
from unittest import mock


class RemoveTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        os.environ["CLIPFACTORY_DATA"] = self.tmp.name
        from clipfactory import db
        db._local.__dict__.clear()

    def tearDown(self):
        self.tmp.cleanup()

    def _lane(self, name="GTA VI Lucia"):
        from clipfactory import campaigns, db
        from clipfactory.util import iso, utcnow
        cid = campaigns.suggest({"name": name, "platforms": ["instagram"], "rate_per_1k": 2}, "pasted")
        campaigns.activate(cid)
        clip = db.x("INSERT INTO clips(campaign_id, status, created_at) VALUES(?,?,?)", cid, "scheduled", iso(utcnow()))
        post = db.x("""INSERT INTO posts(clip_id, campaign_id, platform, account, scheduled_at, status, mode)
                       VALUES(?,?,?,?,?,'queued','auto')""", clip, cid, "instagram", "main",
                    iso(utcnow() + dt.timedelta(hours=2)))
        return cid, clip, post

    def test_remove_button_stops_the_lane_and_cancels_its_posts_for_good(self):
        from clipfactory import autofix, board, campaigns, commands, db, publish
        cid, clip, post = self._lane()
        card = [r for r in board.plan(max_ai=0)["running"] if r["key"] == f"running:c:{cid}"][0]
        self.assertIn(["🗑 Remove", f"rm:{cid}", "red"], card["buttons"])
        reply = commands.button(f"rm:{cid}")
        self.assertIn("1 waiting post(s) cancelled", reply)
        self.assertIn(f"!activate {cid}", reply)
        self.assertEqual(campaigns.lane_state(campaigns.get(cid)), "ignored")
        self.assertEqual(campaigns.active(), [])
        self.assertEqual(db.one("SELECT status FROM posts WHERE id=?", post)["status"], "cancelled")
        self.assertEqual(db.one("SELECT status FROM clips WHERE id=?", clip)["status"], "rejected")
        self.assertEqual([r["key"] for r in board.plan(max_ai=0)["running"]], ["running:summary"])   # card gone
        # auto-fix (Instagram keys refused or not) never brings a cancelled post back
        for ok in (False, True):
            with mock.patch.object(autofix, "_meta_ok_cached", return_value=ok):
                autofix.fix()
            self.assertEqual(db.one("SELECT status FROM posts WHERE id=?", post)["status"], "cancelled")
        self.assertEqual(publish.due_posts(), [])

    def test_a_post_put_back_in_the_queue_for_a_removed_campaign_never_goes_out(self):
        from clipfactory import campaigns, db, publish
        from clipfactory.util import iso, utcnow
        cid, clip, post = self._lane()
        campaigns.ignore(cid)
        db.x("UPDATE posts SET status='queued', error=NULL, scheduled_at=? WHERE id=?",
             iso(utcnow() - dt.timedelta(minutes=5)), post)                    # something re-queued it
        up = mock.Mock()
        with mock.patch.dict(publish.UPLOADERS, {"instagram": up}), mock.patch.object(publish, "deliver") as tg:
            publish.run_due()
        up.assert_not_called()
        tg.assert_not_called()
        self.assertEqual(db.one("SELECT status FROM posts WHERE id=?", post)["status"], "cancelled")

    def test_remove_all_and_the_live_card_button(self):
        from clipfactory import campaigns, commands, db, joinflow
        a, _, _ = self._lane("One")
        b, _, _ = self._lane("Two")
        c = campaigns.suggest({"name": "Three", "platforms": ["youtube"], "rate_per_1k": 1}, "pasted")
        self.assertEqual(joinflow.buttons(campaigns.get(c))[-1], ["🗑 Remove", f"ign:{c}", "red"])
        self.assertIn("Removed **Three**", commands.button(f"ign:{c}"))
        reply = commands.handle("!remove all")
        self.assertIn("Removed 2 campaign(s), cancelled 2 waiting post(s)", reply)
        self.assertEqual({x["stage"] for x in campaigns.all_campaigns()}, {"ignored"})
        self.assertEqual(db.one("SELECT COUNT(*) n FROM posts WHERE status='queued'")["n"], 0)
        self.assertEqual(commands.handle("!remove all"), "No campaigns left to remove.")
        self.assertIn("Which one?", commands.handle("!remove"))

    def test_cancelling_a_clip_is_not_undone_by_autofix(self):
        from clipfactory import autofix, db, review
        cid, clip, post = self._lane()
        review.cancel(clip)
        with mock.patch.object(autofix, "_meta_ok_cached", return_value=True):
            autofix.fix()
        self.assertEqual(db.one("SELECT status FROM posts WHERE id=?", post)["status"], "cancelled")

    def test_finder_switched_off_makes_no_cards_until_it_is_on_again(self):
        from clipfactory import campaigns, commands, discovery, joinflow
        post = ("NEW CAMPAIGN: Big Streamer clips - $1.50 per 1K views, $20,000 budget. "
                "Join here https://whop.com/big-streamer/clips/")
        data = {"name": "Big Streamer clips", "rate_per_1k": 1.5, "budget_left": 20000, "platforms": ["youtube"]}
        self.assertIn("is **off**", commands.handle("!finder off"))
        with mock.patch.object(discovery, "refresh_from_listings") as listings,                 mock.patch.object(campaigns, "extract_from_brief", return_value=(dict(data), "fake")) as ai:
            self.assertEqual(discovery.run(), 0)                      # the 6-hourly look does nothing
            self.assertIsNone(joinflow.from_feed(post, 7))            # #campaign-feed makes no card
            listings.assert_not_called()
            ai.assert_not_called()
            self.assertEqual(campaigns.all_campaigns(), [])
            self.assertIn("is **on**", commands.handle("!finder on"))
            self.assertIsNotNone(joinflow.from_feed(post, 7))          # read once it's on again
        self.assertIn("is **on**", commands.handle("!finder"))


if __name__ == "__main__":
    unittest.main()
