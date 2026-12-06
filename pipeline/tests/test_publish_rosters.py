import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import publish_rosters


class PublishRostersSharedTests(unittest.TestCase):
    def test_shared_index_includes_banners_and_avatars(self):
        with tempfile.TemporaryDirectory() as td:
            rosters_dir = Path(td) / "data" / "rosters"
            custom_dir = rosters_dir / "avatars" / "custom"
            custom_dir.mkdir(parents=True, exist_ok=True)
            (custom_dir / "abc123.webp").write_bytes(b"RIFF....WEBP")

            srv_dir = rosters_dir / "servers" / "117"
            srv_dir.mkdir(parents=True, exist_ok=True)
            snap = {
                "server_id": "117",
                "snapshot_date": "2026-12-05",
                "alliances": [
                    {
                        "union_id": "31658",
                        "tag": "P1MP",
                        "badge_id": 104,
                        "members": [
                            {
                                "player_id": "127036448885",
                                "name": "Jeff",
                                "avatar_file": "custom/abc123.webp",
                                "avatar_icon": 90001,
                            },
                            {
                                "player_id": "999000111",
                                "name": "Rookie",
                                "avatar_file": "",
                                "avatar_icon": 90002,
                            },
                        ],
                    },
                    {
                        "union_id": "31999",
                        "tag": "BAD",
                        "badge_id": 999,
                        "members": [],
                    },
                ],
            }
            (srv_dir / "latest.json").write_text(json.dumps(snap), encoding="utf-8")

            out_path = publish_rosters.write_shared_avatar_index(rosters_dir, snap_date="2026-12-05")
            shared = json.loads(out_path.read_text(encoding="utf-8"))

            self.assertEqual(shared["base_banner"], "assets/banners/")
            self.assertEqual(shared["banners"]["117|p1mp"], 104)
            self.assertEqual(shared["banners"]["p1mp"], 104)
            self.assertNotIn("bad", shared["banners"])
            self.assertNotIn("117|bad", shared["banners"])
            self.assertEqual(shared["by_id"]["127036448885"], "c:abc123.webp")
            self.assertEqual(shared["by_id"]["999000111"], "b:90002")
            self.assertEqual(shared["by_key"]["p1mp|jeff"], "c:abc123.webp")


if __name__ == "__main__":
    unittest.main()
