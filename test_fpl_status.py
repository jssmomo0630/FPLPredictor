"""Tests for the read-only FPL status monitor and decision gate."""

import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from check_fpl_status import build_status, fetch_persistent_picks, infer_free_transfers


NOW = datetime(2026, 9, 5, 12, 0, tzinfo=timezone.utc)


class PersistentPicksTests(unittest.TestCase):
    @patch("check_fpl_status.fetch_json")
    def test_uses_permanent_picks_after_free_hit(self, fetch):
        restored = {"active_chip": None, "picks": [{"element": 1}]}
        fetch.side_effect = [{"active_chip": "freehit", "picks": [{"element": 2}]}, restored]
        self.assertEqual(fetch_persistent_picks(123, 18), (17, restored))
        self.assertEqual(fetch.call_args.args, ("entry/123/event/17/picks/",))


def bootstrap(deadline_hours: float | None, flagged: bool = True) -> dict:
    events = [{
        "id": 2,
        "name": "Gameweek 2",
        "deadline_time": (NOW - timedelta(days=7)).isoformat(),
        "finished": True,
        "data_checked": True,
        "is_current": True,
        "is_next": False,
        "average_entry_score": 52,
        "highest_score": 121,
    }]
    if deadline_hours is not None:
        events.append({
            "id": 3,
            "name": "Gameweek 3",
            "deadline_time": (NOW + timedelta(hours=deadline_hours)).isoformat(),
            "finished": False,
            "data_checked": False,
            "is_current": False,
            "is_next": True,
        })
    return {
        "events": events,
        "teams": [{"id": 1, "name": "Example FC"}],
        "elements": [{
            "id": 10,
            "web_name": "Available",
            "team": 1,
            "element_type": 3,
            "status": "a",
            "chance_of_playing_next_round": None,
            "news": "",
        }, {
            "id": 11,
            "web_name": "Flagged",
            "team": 1,
            "element_type": 2,
            "status": "d" if flagged else "a",
            "chance_of_playing_next_round": 50 if flagged else 100,
            "news": "Late fitness test" if flagged else "",
        }],
    }


PICKS = {"entry_history": {"bank": 7, "value": 1008}, "picks": [
    {"element": 10, "position": 1, "is_captain": True, "is_vice_captain": False},
    {"element": 11, "position": 2, "is_captain": False, "is_vice_captain": True},
]}


class FplStatusTests(unittest.TestCase):
    def report(self, deadline_hours: float | None, flagged: bool = True) -> dict:
        return build_status(
            bootstrap(deadline_hours, flagged), PICKS, 123, 2, NOW, "America/Los_Angeles"
        )

    def test_inside_48_hour_window_runs_recommendation(self):
        report = self.report(5)
        self.assertTrue(report["read_only"])
        self.assertEqual(report["decision"]["action"], "run_recommendation")
        self.assertEqual(report["decision"]["trigger_key"], "gw3:deadline_48h")
        self.assertEqual(report["squad"]["availability_counts"]["doubtful"], 1)
        self.assertEqual(report["squad"]["financial"]["bank_units"], 7)
        self.assertEqual(report["squad"]["financial"]["bank_millions"], 0.7)
        self.assertIsNone(report["squad"]["financial"]["free_transfers"])

    def test_infers_rolled_free_transfers_from_public_history(self):
        history = {
            "current": [
                {"event": 1, "event_transfers": 0},
                {"event": 2, "event_transfers": 1},
                {"event": 3, "event_transfers": 0},
            ],
            "chips": [],
        }
        self.assertEqual(infer_free_transfers(history), 2)

    def test_wildcard_preserves_the_existing_balance(self):
        history = {
            "current": [
                {"event": 1, "event_transfers": 0},
                {"event": 2, "event_transfers": 0},
                {"event": 3, "event_transfers": 8},
            ],
            "chips": [{"event": 3, "name": "wildcard"}],
        }
        self.assertEqual(infer_free_transfers(history), 2)

    def test_twenty_four_hour_window_uses_same_deduplicated_trigger(self):
        report = self.report(20, flagged=False)
        self.assertEqual(report["decision"]["trigger_key"], "gw3:deadline_48h")
        self.assertEqual(report["gameweek"]["deadline_time_local"], "2026-09-06T01:00:00-07:00")

    def test_far_deadline_reports_availability_only_when_flagged(self):
        self.assertEqual(self.report(49, flagged=True)["decision"]["action"], "send_status_update")
        self.assertEqual(self.report(49, flagged=False)["decision"]["action"], "no_action")

    def test_no_future_deadline_marks_season_complete(self):
        report = self.report(None)
        self.assertEqual(report["decision"]["action"], "season_complete")
        self.assertIsNone(report["gameweek"]["deadline_time_utc"])


if __name__ == "__main__":
    unittest.main()
