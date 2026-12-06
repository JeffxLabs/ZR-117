#!/usr/bin/env python3
"""Publish bridge capture_server_rosters JSON into ZR-117 data/rosters/ and optionally push."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
RANK_LABELS = {105: "R5", 104: "R4", 103: "R3", 102: "R2", 101: "R1"}


def normalize_capture(raw: dict) -> dict:
    cap_ms = int(raw.get("capturedAtMs") or 0)
    if cap_ms > 0:
        dt_utc = datetime.fromtimestamp(cap_ms / 1000.0, tz=timezone.utc)
    else:
        dt_utc = datetime.now(timezone.utc)
    dt_et = dt_utc.astimezone(ET)

    servers = [str(s) for s in (raw.get("servers") or [])]
    alliances_out = []
    total_members = 0
    for a in raw.get("alliances") or []:
        members_out = []
        for m in a.get("members") or []:
            rk = int(m.get("rank") or 0)
            members_out.append({
                "player_id": str(m.get("playerId") or ""),
                "name": str(m.get("name") or ""),
                "server_id": str(m.get("serverId") or a.get("serverId") or ""),
                "rank": rk,
                "rank_label": RANK_LABELS.get(rk, f"R{rk}" if 1 <= rk <= 5 else ""),
                "level": int(m.get("level") or 0),
                "castle_level": int(m.get("castleLevel") or 0),
                "battle_power": int(m.get("battlePower") or 0),
                "power_without_soldier": int(m.get("powerWithoutSoldier") or 0),
                "kill_count": int(m.get("killCount") or 0),
                "join_time_ms": int(m.get("joinTime") or 0),
                "logout_time_ms": int(m.get("logoutTime") or 0),
            })
        members_out.sort(key=lambda x: (-x["battle_power"], -x["rank"], x["name"].casefold()))
        total_members += len(members_out)
        alliances_out.append({
            "union_id": str(a.get("unionId") or ""),
            "server_id": str(a.get("serverId") or ""),
            "tag": str(a.get("tag") or ""),
            "name": str(a.get("name") or ""),
            "leader_id": str(a.get("leaderId") or ""),
            "leader_name": str(a.get("leaderName") or ""),
            "level": int(a.get("level") or 0),
            "battle_power": int(a.get("battlePower") or 0),
            "power_rank": int(a.get("powerRank") or 0),
            "max_member_count": int(a.get("maxMemberCount") or 0),
            "member_count": len(members_out),
            "members": members_out,
        })

    alliances_out.sort(key=lambda x: (x["server_id"], x["power_rank"] or 9999, -x["battle_power"]))
    return {
        "schema_version": 1,
        "snapshot_date": dt_et.strftime("%Y-%m-%d"),
        "captured_at_utc": dt_utc.isoformat(timespec="seconds"),
        "captured_at_et": dt_et.strftime("%Y-%m-%d %I:%M %p %Z"),
        "servers": servers,
        "total_alliances": len(alliances_out),
        "total_members": total_members,
        "failed_alliance_ids": [str(x) for x in (raw.get("failedAllianceIds") or [])],
        "alliances": alliances_out,
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--input", required=True, help="Path to raw capture_server_rosters JSON")
    ap.add_argument("--repo", default=str(Path(__file__).resolve().parents[1]))
    ap.add_argument("--push", action="store_true")
    ap.add_argument("--allow-empty", action="store_true")
    args = ap.parse_args()

    repo = Path(args.repo).resolve()
    raw = json.loads(Path(args.input).read_text(encoding="utf-8"))
    doc = normalize_capture(raw)

    if doc["total_alliances"] == 0 and not args.allow_empty:
        raise SystemExit(
            f"Refusing to publish empty roster capture (0 alliances for servers={doc['servers']}). "
            "Check that ApparatchikBridge rank listener is up to date."
        )

    rosters_dir = repo / "data/rosters"
    hist_dir = rosters_dir / "history"
    hist_dir.mkdir(parents=True, exist_ok=True)

    snap_date = doc["snapshot_date"]
    payload_str = json.dumps(doc, indent=2, ensure_ascii=False)
    (rosters_dir / "latest.json").write_text(payload_str + "\n", encoding="utf-8")
    (rosters_dir / "latest.js").write_text(
        f"window.ZR_ROSTERS_LATEST = {json.dumps(doc, ensure_ascii=False)};\n",
        encoding="utf-8",
    )
    (hist_dir / f"{snap_date}.json").write_text(payload_str + "\n", encoding="utf-8")

    history_dates = sorted((p.stem for p in hist_dir.glob("*.json")), reverse=True)
    index_doc = {
        "latest_date": snap_date,
        "captured_at_et": doc["captured_at_et"],
        "servers": doc["servers"],
        "total_alliances": doc["total_alliances"],
        "total_members": doc["total_members"],
        "history": history_dates,
    }
    (rosters_dir / "index.json").write_text(json.dumps(index_doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    if args.push:
        subprocess.run(["git", "-C", str(repo), "add", "data/rosters"], check=True)
        diff = subprocess.run(["git", "-C", str(repo), "diff", "--cached", "--quiet"])
        if diff.returncode != 0:
            subprocess.run(
                ["git", "-C", str(repo), "commit", "-m", f"Update server rosters ({snap_date})"],
                check=True,
            )
            subprocess.run(["git", "-C", str(repo), "pull", "--rebase", "--autostash", "origin", "main"], check=True)
            subprocess.run(["git", "-C", str(repo), "push", "origin", "main"], check=True)

    print(json.dumps({
        "ok": True,
        "snapshot_date": snap_date,
        "servers": doc["servers"],
        "total_alliances": doc["total_alliances"],
        "total_members": doc["total_members"],
    }))


if __name__ == "__main__":
    main()
