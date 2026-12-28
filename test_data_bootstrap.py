"""Regression tests for reproducible historical-data bootstrapping."""

import csv
import tempfile
import unittest
from pathlib import Path
from unittest.mock import call, patch

import requests

from download_history_data import download_file
from fpl_pipeline_config import historical_source_paths, missing_historical_seasons


def _write_csv(path: Path, columns: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as handle:
        csv.writer(handle).writerow(columns)


class HistoricalSourceTests(unittest.TestCase):
    def test_nested_vaastav_layout_is_detected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _write_csv(root / "2025-26" / "vaastav" / "players_raw.csv", ["id"])
            _write_csv(root / "2025-26" / "vaastav" / "merged_gw.csv", ["element"])
            self.assertIsNotNone(historical_source_paths(root, "2025-26"))
            self.assertEqual(missing_historical_seasons(root, ["2025-26"]), [])

    def test_legacy_vaastav_layout_requires_position_column(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _write_csv(root / "2024-25" / "players_raw.csv", ["id"])
            _write_csv(root / "2024-25" / "merged_gw.csv", ["element", "position"])
            self.assertIsNotNone(historical_source_paths(root, "2024-25"))

    def test_legacy_official_snapshot_is_not_historical(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _write_csv(root / "2025-26" / "players_raw.csv", ["id"])
            _write_csv(root / "2025-26" / "merged_gw.csv", ["element", "gameweek"])
            self.assertIsNone(historical_source_paths(root, "2025-26"))
            self.assertEqual(missing_historical_seasons(root, ["2025-26"]), ["2025-26"])


class HistoricalDownloadTests(unittest.TestCase):
    def test_retries_429_and_503_and_reuses_valid_file(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "players_raw.csv"
            with patch("download_history_data.requests.get") as get, patch("download_history_data.time.sleep") as sleep:
                get.side_effect = [
                    _response(429, retry_after="7"), _response(503), _response(200, b"id\n12\n"),
                ]
                self.assertTrue(download_file("https://example.com/players.csv", path, {"id"}))
                self.assertEqual(sleep.call_args_list, [call(7), call(4)])
                self.assertEqual(path.read_bytes(), b"id\n12\n")
                self.assertTrue(download_file("https://example.com/players.csv", path, {"id"}, skip_existing=True))
                self.assertEqual(get.call_count, 3)

    def test_stops_after_retry_limit_and_does_not_retry_404(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "players_raw.csv"
            for status, attempts in [(503, 4), (404, 1)]:
                with self.subTest(status=status), patch("download_history_data.requests.get", side_effect=[_response(status) for _ in range(attempts)]) as get, patch("download_history_data.time.sleep") as sleep:
                    self.assertFalse(download_file("https://example.com/players.csv", path, {"id"}))
                    self.assertEqual(get.call_count, attempts)
                    self.assertEqual(sleep.call_count, attempts - 1)
                    self.assertFalse(path.exists())


def _response(status, content=b"", retry_after=None):
    response = requests.Response()
    response.status_code = status
    response._content = content
    response._content_consumed = True
    if retry_after:
        response.headers["Retry-After"] = retry_after
    return response


if __name__ == "__main__":
    unittest.main()
