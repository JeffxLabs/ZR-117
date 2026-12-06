import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import publish_mad_vein


def _sample_capture():
    return {
        "activityId": "530010155",
        "stage": 5,
        "capturedAtMs": 1796414437535,
        "server": "117",
        "groupServers": ["117", "115", "124", "128"],
        "masterServers": ["128", "115"],
        "battleInfo": [
            {"round": 1, "cityDamageScore": 103800, "deadScore": 26823600, "unionRank": 14, "playerRank": 0},
            {"round": 2, "cityDamageScore": 74100, "deadScore": 27030710, "unionRank": 15, "playerRank": 0},
        ],
        "allianceRounds": [
            {
                "round": 1,
                "myRank": 2,
                "myRankScore": 90000,
                "rankSize": 82,
                "rows": [
                    {
                        "rank": 1, "score": 250000, "serverId": "115",
                        "allianceId": "7701", "allianceTag": "zmc", "allianceName": "ZeroMercy", "leaderName": "Johng",
                    },
                    {
                        "rank": 2, "score": 90000, "serverId": "117",
                        "allianceId": "9901", "allianceTag": "P1MP", "allianceName": "Prime One", "leaderName": "AyeGee",
                    },
                ],
            },
            {
                "round": 2,
                "myRank": 1,
                "myRankScore": 150000,
                "rankSize": 84,
                "rows": [
                    {
                        "rank": 1, "score": 150000, "serverId": "117",
                        "allianceId": "9901", "allianceTag": "P1MP", "allianceName": "Prime One", "leaderName": "AyeGee",
                    },
                    {
                        "rank": 3, "score": 110000, "serverId": "115",
                        "allianceId": "7701", "allianceTag": "zmc", "allianceName": "ZeroMercy", "leaderName": "Johng",
                    },
                ],
            },
        ],
        "personalRounds": [
            {
                "round": 1,
                "myRank": 5,
                "myRankScore": 45000,
                "rankSize": 683,
                "rows": [
                    {
                        "rank": 5, "score": 45000, "serverId": "117",
                        "playerId": "157173571701", "playerName": "Jeff", "playerLevel": 30,
                        "totalAbility": 80000000, "killCount": 500, "vipLevel": 12, "likes": 9,
                        "allianceId": "9901", "allianceTag": "P1MP", "allianceName": "Prime One",
                    },
                ],
            },
            {
                "round": 2,
                "myRank": 2,
                "myRankScore": 88000,
                "rankSize": 740,
                "rows": [
                    {
                        "rank": 2, "score": 88000, "serverId": "117",
                        "playerId": "157173571701", "playerName": "Jeff", "playerLevel": 30,
                        "totalAbility": 80000000, "killCount": 600, "vipLevel": 12, "likes": 12,
                        "allianceId": "9901", "allianceTag": "P1MP", "allianceName": "Prime One",
                    },
                ],
            },
        ],
    }


class PublishMadVeinTests(unittest.TestCase):
    def test_publish_rounds_best_merge_and_layout(self):
        sample = _sample_capture()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            payload = publish_mad_vein.publish_capture(sample, event_date="2026-12-05", base_dir=root)
            self.assertEqual(payload["event_id"], "2026-12-05-s117-mad-vein")
            self.assertEqual(payload["alliance_rows"], 4)
            self.assertEqual(payload["personal_rows"], 2)
            self.assertEqual(payload["unique_alliances"], 2)
            self.assertEqual(payload["unique_players"], 1)

            # Min / max scores per round
            self.assertEqual(payload["alliance_rounds"][0]["min_score"], 90000)
            self.assertEqual(payload["alliance_rounds"][0]["max_score"], 250000)
            self.assertEqual(payload["personal_rounds"][1]["min_score"], 88000)

            # Best merge preserves both rounds & computes combined_score / rounds_played
            p1mp = next(a for a in payload["best_alliances"] if a["alliance_id"] == "9901")
            self.assertEqual(p1mp["rank"], 1)
            self.assertEqual(p1mp["best_round"], 2)
            self.assertEqual(p1mp["round1_rank"], 2)
            self.assertEqual(p1mp["round1_score"], 90000)
            self.assertEqual(p1mp["round2_rank"], 1)
            self.assertEqual(p1mp["round2_score"], 150000)
            self.assertEqual(p1mp["combined_score"], 240000)
            self.assertEqual(p1mp["rounds_played"], 2)

            zmc = next(a for a in payload["best_alliances"] if a["alliance_id"] == "7701")
            self.assertEqual(zmc["rank"], 1)
            self.assertEqual(zmc["best_round"], 1)
            self.assertEqual(zmc["round1_rank"], 1)
            self.assertEqual(zmc["round2_rank"], 3)
            self.assertEqual(zmc["combined_score"], 360000)

            jeff = payload["best_personal"][0]
            self.assertEqual(jeff["rank"], 2)
            self.assertEqual(jeff["score"], 88000)
            self.assertEqual(jeff["combined_score"], 133000)
            self.assertEqual(jeff["rounds_played"], 2)

            # Strictly stored under data/mad-vein/, never colliding with root events/
            data_root = root / "data" / "mad-vein"
            ev_dir = data_root / "events" / "2026-12-05-s117-mad-vein"
            self.assertFalse((root / "events").exists())
            self.assertTrue((ev_dir / "event.json").exists())
            self.assertTrue((ev_dir / "event_data.js").exists())
            self.assertTrue((ev_dir / "personal_rankings.csv").exists())
            self.assertTrue((ev_dir / "alliance_rankings.csv").exists())
            self.assertTrue((ev_dir / "alliance_round1.json").exists())
            self.assertTrue((ev_dir / "personal_round2.json").exists())
            self.assertTrue((data_root / "manifest.json").exists())
            self.assertTrue((data_root / "manifest.js").exists())
            latest = json.loads((data_root / "latest.json").read_text(encoding="utf-8"))
            self.assertEqual(latest["event_id"], "2026-12-05-s117-mad-vein")

    def test_incremental_does_not_overwrite_main_manifest(self):
        sample = _sample_capture()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            publish_mad_vein.publish_capture(sample, event_date="2026-12-05", base_dir=root)
            inc_sample = _sample_capture()
            inc_sample["stage"] = 4
            publish_mad_vein.publish_capture(
                inc_sample,
                event_date="2026-12-05",
                base_dir=root,
                incremental=True,
                scan_id="scan-001",
            )
            data_root = root / "data" / "mad-vein"
            ev_dir = data_root / "events" / "2026-12-05-s117-mad-vein"
            self.assertTrue((ev_dir / "incremental" / "scan-001" / "event.json").exists())
            inc_index = json.loads((ev_dir / "incremental" / "index.json").read_text(encoding="utf-8"))
            self.assertEqual(len(inc_index["scans"]), 1)
            self.assertEqual(inc_index["scans"][0]["scan_id"], "scan-001")
            manifest = json.loads((data_root / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["events"][0]["stage"], 5)

    def test_cli_main_wrapped_and_unwrapped(self):
        sample = _sample_capture()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            wrapped_file = root / "wrapped.json"
            wrapped_file.write_text(json.dumps({"ok": True, "data": sample}), encoding="utf-8")
            rc = publish_mad_vein.main(
                ["--from-file", str(wrapped_file), "--date", "2026-12-05", "--repo", str(root), "--no-upload"]
            )
            self.assertEqual(rc, 0)
            self.assertTrue((root / "data" / "mad-vein" / "manifest.json").exists())


if __name__ == "__main__":
    unittest.main()
