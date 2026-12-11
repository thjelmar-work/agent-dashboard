"""Optional Pokémon sprites: number checks, off-by-default, caching, and refusing anything that isn't a GIF."""
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import agents
import sprites

GIF = b"GIF89a" + b"\x00" * 20


class Sprites(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        for p in (mock.patch.object(agents, "STATE_DIR", self.dir), mock.patch.object(agents, "CONFIG_PATH", self.dir / "config.json")):
            p.start()
            self.addCleanup(p.stop)
        sprites._failed.clear()

    def _resp(self, data):
        r = mock.MagicMock()
        r.__enter__.return_value = io.BytesIO(data)
        return r

    def test_numbers(self):
        self.assertEqual(sprites.parse_number("25"), 25)
        for bad in ("0", "650", "-1", "abc", "", "1/../2", None):
            self.assertIsNone(sprites.parse_number(bad))

    def test_off_by_default_and_never_downloads(self):
        self.assertFalse(sprites.enabled())
        with mock.patch("urllib.request.urlopen") as op:
            self.assertIsNone(sprites.get(25))
            op.assert_not_called()

    def test_downloads_once_then_serves_from_disk(self):
        sprites.set_enabled(True)
        with mock.patch("urllib.request.urlopen", return_value=self._resp(GIF)) as op:
            self.assertEqual(sprites.get(25), GIF)
            self.assertEqual(sprites.get(25), GIF)
            self.assertEqual(op.call_count, 1)
        self.assertTrue((self.dir / "sprites" / "25.gif").exists())

    def test_rejects_non_gif_and_backs_off(self):
        sprites.set_enabled(True)
        with mock.patch("urllib.request.urlopen", return_value=self._resp(b"<html>")) as op:
            self.assertIsNone(sprites.get(25))
            self.assertIsNone(sprites.get(25))
            self.assertEqual(op.call_count, 1)
        self.assertFalse((self.dir / "sprites" / "25.gif").exists())

    def test_users_own_gif_works_even_when_off(self):
        (self.dir / "sprites").mkdir()
        (self.dir / "sprites" / "7.gif").write_bytes(GIF)
        self.assertEqual(sprites.get(7), GIF)

    def test_toggle_keeps_other_settings(self):
        (self.dir / "config.json").write_text(json.dumps({"names": {"a": "b"}}))
        sprites.set_enabled(True)
        self.assertEqual(json.loads((self.dir / "config.json").read_text()), {"names": {"a": "b"}, "sprites": {"enabled": True}})
        sprites.set_enabled(False)
        self.assertEqual(json.loads((self.dir / "config.json").read_text()), {"names": {"a": "b"}})


if __name__ == "__main__":
    unittest.main()
