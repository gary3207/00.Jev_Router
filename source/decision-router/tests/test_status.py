import importlib.util
import json
import sys
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
KEY = {"value": None}

# Stub the two Hermes modules _aa_status touches so the test runs without a Hermes install.
sys.modules["hermes_constants"] = types.SimpleNamespace(get_hermes_home=lambda: Path("/hh"))
sys.modules.setdefault("hermes_cli", types.ModuleType("hermes_cli"))
sys.modules["hermes_cli.config"] = types.SimpleNamespace(
    get_env_value_prefer_dotenv=lambda k: KEY["value"] if k == "AA_API_KEY" else None)

_spec = importlib.util.spec_from_file_location("router_pkg", ROOT / "__init__.py", submodule_search_locations=[str(ROOT)])
plugin = importlib.util.module_from_spec(_spec)
sys.modules["router_pkg"] = plugin
_spec.loader.exec_module(plugin)


class StatusTest(unittest.TestCase):
    def test_missing_key(self):
        KEY["value"] = None
        st = plugin._aa_status({})
        self.assertFalse(st["aa_key_set"])
        self.assertIn("artificialanalysis.ai", st["help"])
        self.assertIn(str(Path("/hh") / ".env"), st["help"])

    def test_key_ok_and_secret_not_leaked(self):
        KEY["value"] = "secret-123"
        st = plugin._aa_status({"slug": {}})
        self.assertEqual((st["aa_key_set"], st["aa_data"], st["help"]), (True, True, ""))
        self.assertNotIn("secret-123", repr(st))

    def test_key_set_but_fetch_failed(self):
        KEY["value"] = "secret-123"
        st = plugin._aa_status({})
        self.assertIn("조회에 실패", st["help"])
        self.assertNotIn("secret-123", repr(st))

    def test_widget_reopens_after_save(self):
        # Saved list must not block the picker; it is passed on so the saved models render preselected.
        import tempfile
        saved = [{"provider": "p", "model": "m"}]
        names = ("_available", "_effort", "_aa", "_usage", "_extra", "_aa_status", "_home")
        orig = {n: getattr(plugin, n) for n in names}
        orig_load = plugin.router.load
        tmp = Path(tempfile.mkdtemp())
        plugin._available = lambda: {"p": ["m"]}
        plugin._effort = lambda: "medium"
        plugin._aa = lambda: {}
        plugin._usage = lambda _avail: {}
        plugin._extra = lambda: {}
        plugin._aa_status = lambda _aa: {"help": ""}
        plugin._home = lambda: tmp
        plugin.router.load = lambda _p: saved
        try:
            out = json.loads(plugin._models({"action": "widget"}))
            html = (tmp / "setup.html").read_text(encoding="utf-8")
        finally:
            for n, f in orig.items():
                setattr(plugin, n, f)
            plugin.router.load = orig_load
        self.assertNotIn("error", out)
        self.assertIn("show", out)
        self.assertIn('"saved": [{"provider": "p", "model": "m"}]', html)

    def test_widget_path_inside_session_workspace(self):
        # Desktop renders ::preview inline only for files inside the session cwd; outside it shows a card.
        import tempfile
        orig_rec, orig_home = plugin._session_record, plugin._home
        cwd, home = Path(tempfile.mkdtemp()), Path(tempfile.mkdtemp())
        plugin._home = lambda: home
        try:
            plugin._session_record = lambda _sid="": types.SimpleNamespace(cwd=str(cwd))
            self.assertEqual(plugin._widget_path("setup.html", "s1"), cwd / ".decision-router" / "setup.html")
            self.assertEqual((cwd / ".decision-router" / ".gitignore").read_text(), "*\n")
            plugin._session_record = lambda _sid="": None
            self.assertEqual(plugin._widget_path("setup.html"), home / "setup.html")
            plugin._session_record = lambda _sid="": types.SimpleNamespace(cwd=str(cwd / "gone"))
            self.assertEqual(plugin._widget_path("pins.html"), home / "pins.html")
        finally:
            plugin._session_record, plugin._home = orig_rec, orig_home


if __name__ == "__main__":
    unittest.main()
