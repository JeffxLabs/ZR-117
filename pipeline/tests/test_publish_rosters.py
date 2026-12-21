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

    def test_server_distribution_stats_and_rebuild_catalog(self):
        with tempfile.TemporaryDirectory() as td:
            rosters_dir = Path(td) / "data" / "rosters"
            srv_dir = rosters_dir / "servers" / "117"
            (srv_dir / "history").mkdir(parents=True, exist_ok=True)
            powers = [
                120_000_000, 105_000_000,  # >=100M (2)
                80_000_000, 72_000_000,    # 70-100M (2)
                60_000_000, 52_000_000,    # 50-70M (2)
                45_000_000, 38_000_000,    # 35-50M (2)
                25_000_000, 22_000_000,    # 20-35M (2)
                15_000_000, 10_000_000,    # <20M (2)
            ]
            members = [
                {
                    "player_id": str(1000 + idx),
                    "name": f"P{idx}",
                    "castle_level": 30 if idx < 3 else 28,
                    "battle_power": p,
                    "kill_count": (idx + 1) * 1000,
                }
                for idx, p in enumerate(powers)
            ]
            snap = {
                "schema_version": 2,
                "server_id": "117",
                "snapshot_date": "2026-12-06",
                "captured_at_utc": "2026-12-06T12:00:00+00:00",
                "captured_at_et": "2026-12-06 07:00 AM EST",
                "total_alliances": 2,
                "total_members": len(members),
                "total_power": sum(powers),
                "total_kills": sum(m["kill_count"] for m in members),
                "hq30_count": 3,
                "top10_power": sum(powers[:10]),
                "alliances": [
                    {
                        "union_id": "1",
                        "tag": "TOP",
                        "name": "Top",
                        "battle_power": sum(powers[:8]),
                        "members": members[:8],
                    },
                    {
                        "union_id": "2",
                        "tag": "SUB",
                        "name": "Sub",
                        "battle_power": sum(powers[8:]),
                        "members": members[8:],
                    },
                ],
            }
            (srv_dir / "latest.json").write_text(json.dumps(snap), encoding="utf-8")
            (srv_dir / "history" / "2026-12-06.json").write_text(json.dumps(snap), encoding="utf-8")

            cat = publish_rosters.rebuild_catalog_and_merged(
                rosters_dir,
                latest_dt_et="2026-12-06 07:00 AM EST",
                latest_dt_utc="2026-12-06T12:00:00+00:00",
                latest_date="2026-12-06",
            )
            entry = cat["servers"][0]
            self.assertEqual(entry["max_power"], 120_000_000)
            self.assertEqual(entry["median_power"], round((52_000_000 + 45_000_000) / 2))
            self.assertEqual(entry["avg_power"], round(sum(powers) / 12))
            self.assertEqual(entry["top10_power"], sum(powers[:10]))
            self.assertEqual(entry["top1_alliance_tag"], "TOP")
            self.assertEqual(entry["top5_alliance_power"], sum(powers))
            self.assertEqual(entry["alliance_scopes"]["1"]["alliances"], 1)
            self.assertEqual(entry["alliance_scopes"]["1"]["total_power"], sum(powers[:8]))
            self.assertEqual(entry["alliance_scopes"]["1"]["total_members"], 8)
            self.assertEqual(entry["alliance_scopes"]["1"]["high70_count"], 4)
            self.assertEqual(entry["alliance_scopes"]["1"]["hq30_count"], 3)
            self.assertEqual(entry["alliance_scopes"]["3"]["total_power"], sum(powers))
            self.assertEqual(entry["alliance_scopes"]["3"]["total_members"], 12)
            self.assertEqual(entry["alliance_scopes"]["5"]["alliances"], 2)
            self.assertEqual(entry["alliance_scopes"]["5"]["avg_power"], round(sum(powers) / 12))
            self.assertEqual(entry["alliance_scopes"]["20"]["median_power"], round((52_000_000 + 45_000_000) / 2))
            self.assertEqual([t["count"] for t in entry["power_tiers"]], [2, 2, 2, 2, 2, 2])
            self.assertEqual(sum(t["power"] for t in entry["power_tiers"]), sum(powers))
            self.assertEqual(entry["rank_curve"][0], {"rank": 10, "cum_power": sum(powers[:10]), "nth_power": powers[9]})
            self.assertEqual(entry["rank_curve"][-1], {"rank": 12, "cum_power": sum(powers), "nth_power": powers[-1]})


if __name__ == "__main__":
    unittest.main()
