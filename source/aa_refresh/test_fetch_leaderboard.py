import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import fetch_leaderboard as fl


def page(rows):
    payload = json.dumps('x{"initialModels":' + json.dumps(rows) + '}')[1:-1]
    return f'<script>self.__next_f.push([1,"{payload}"])</script>'


class FetchLeaderboardTest(unittest.TestCase):
    def test_slugs_per_effort_and_best_row_fallback(self):
        rows = [{"release": {"slug": "gpt-6-2-sol"}, "suffix": "High", "scores": {"frontiercode-2-0": 0.402}},
                {"release": {"slug": "gpt-6-2-sol"}, "suffix": "Max", "scores": {"terminalbench-4-1": 0.601}},
                {"release": {"slug": "claude-opus-5-5"}, "suffix": "Xhigh, Default Fallback",
                 "scores": {"automationbench-aa": 0.604}},
                {"release": {"slug": "muse-glimmer-1-5"}, "suffix": "Xhigh", "scores": {"frontiercode-2-0": 0.262}},
                {"release": {"slug": "none"}, "suffix": "High", "scores": {"other": 1}}]
        s = fl.scores(fl.models(page(rows)))
        self.assertEqual(s["gpt-6-2-sol-high"], {"FrontierCode-AA 2.0": "40.2%"})
        self.assertEqual(s["gpt-6-2-sol"], {"Terminal-Bench 4.1": "60.1%"})
        self.assertEqual(s["claude-opus-5-5-xhigh"], {"AutomationBench-AA": "60.4%"})
        self.assertEqual(s["muse-glimmer-1-5"], {"측정 effort": "Xhigh", "FrontierCode-AA 2.0": "26.2%"})
        self.assertNotIn("none-high", s)

    def test_refresh_preserves_other_evaluations_for_same_slug(self):
        rows = [{"release": {"slug": "demo"}, "suffix": "Medium", "scores": {"frontiercode-2-0": 0.42}}]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "aa-extra.json"
            path.write_text(json.dumps({"scores": {"demo-medium": {"HLE-Diamond": "12%",
                                                                    "FrontierCode-AA 2.0": "21%"}}}))
            with patch.object(fl.urllib.request, "urlopen", return_value=io.BytesIO(page(rows).encode())):
                fl.main(path)
            saved = json.loads(path.read_text())
        self.assertEqual(saved["scores"]["demo-medium"], {"HLE-Diamond": "12%", "FrontierCode-AA 2.0": "42.0%"})

    def test_default_path_uses_hermes_home(self):
        rows = [{"release": {"slug": "demo"}, "scores": {"frontiercode-2-0": 0.42}}]
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "decision-router"
            dest.mkdir()
            with patch.dict(os.environ, {"HERMES_HOME": tmp}), \
                    patch.object(fl.urllib.request, "urlopen", return_value=io.BytesIO(page(rows).encode())):
                fl.main()
            self.assertTrue((dest / "aa-extra.json").is_file())

    def test_layout_change_raises(self):
        with self.assertRaises(ValueError):
            fl.models("<html></html>")


if __name__ == "__main__":
    unittest.main()
