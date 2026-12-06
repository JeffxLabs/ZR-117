#!/usr/bin/env python3
"""Publish bridge capture_server_rosters JSON into ZR-117 per-server archives, trends, and catalog."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
RANK_LABELS = {105: "R5", 104: "R4", 103: "R3", 102: "R2", 101: "R1"}


def _alliance_stats(members: list[dict]) -> dict:
    total_power = sum(int(m.get("battle_power") or 0) for m in members)
    total_kills = sum(int(m.get("kill_count") or 0) for m in members)
    hq30 = sum(1 for m in members if int(m.get("castle_level") or 0) >= 30)
    avg_hq = round(sum(int(m.get("castle_level") or 0) for m in members) / len(members), 2) if members else 0.0
    avg_lv = round(sum(int(m.get("level") or 0) for m in members) / len(members), 2) if members else 0.0
    return {
        "member_power_sum": total_power,
        "total_kills": total_kills,
        "hq30_count": hq30,
        "avg_hq": avg_hq,
        "avg_level": avg_lv,
    }


def _server_summary(server_id: str, alliances: list[dict], dt_utc: datetime, dt_et: datetime) -> dict:
    all_members = [m for a in alliances for m in (a.get("members") or [])]
    total_power = sum(int(a.get("battle_power") or 0) for a in alliances)
    member_power_sum = sum(int(m.get("battle_power") or 0) for m in all_members)
    total_kills = sum(int(m.get("kill_count") or 0) for m in all_members)
    hq30 = sum(1 for m in all_members if int(m.get("castle_level") or 0) >= 30)
    top10_power = sum(sorted((int(m.get("battle_power") or 0) for m in all_members), reverse=True)[:10])
    return {
        "schema_version": 2,
        "server_id": str(server_id),
        "snapshot_date": dt_et.strftime("%Y-%m-%d"),
        "captured_at_utc": dt_utc.isoformat(timespec="seconds"),
        "captured_at_et": dt_et.strftime("%Y-%m-%d %I:%M %p %Z"),
        "total_alliances": len(alliances),
        "total_members": len(all_members),
        "total_power": total_power,
        "member_power_sum": member_power_sum,
        "total_kills": total_kills,
        "hq30_count": hq30,
        "top10_power": top10_power,
        "alliances": alliances,
    }


def normalize_capture(raw: dict) -> tuple[dict, dict[str, dict]]:
    """Accept either raw bridge capture_server_rosters JSON or normalized latest.json."""
    if "captured_at_utc" in raw and raw.get("alliances") and "union_id" in (raw["alliances"][0] or {}):
        dt_utc = datetime.fromisoformat(raw["captured_at_utc"].replace("Z", "+00:00"))
        dt_et = dt_utc.astimezone(ET)
        by_server: dict[str, list[dict]] = {}
        for a in raw.get("alliances") or []:
            sid = str(a.get("server_id") or "")
            if not sid:
                continue
            members = list(a.get("members") or [])
            st = _alliance_stats(members)
            a_norm = {**a, **st, "member_count": len(members)}
            by_server.setdefault(sid, []).append(a_norm)
        for sid, alist in by_server.items():
            alist.sort(key=lambda x: (x.get("power_rank") or 9999, -(x.get("battle_power") or 0)))
        per_server = {sid: _server_summary(sid, alist, dt_utc, dt_et) for sid, alist in sorted(by_server.items())}
        return raw, per_server

    cap_ms = int(raw.get("capturedAtMs") or 0)
    dt_utc = datetime.fromtimestamp(cap_ms / 1000.0, tz=timezone.utc) if cap_ms > 0 else datetime.now(timezone.utc)
    dt_et = dt_utc.astimezone(ET)

    servers = [str(s) for s in (raw.get("servers") or [])]
    alliances_out = []
    by_server: dict[str, list[dict]] = {}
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
        st = _alliance_stats(members_out)
        sid = str(a.get("serverId") or "")
        entry = {
            "union_id": str(a.get("unionId") or ""),
            "server_id": sid,
            "tag": str(a.get("tag") or ""),
            "name": str(a.get("name") or ""),
            "leader_id": str(a.get("leaderId") or ""),
            "leader_name": str(a.get("leaderName") or ""),
            "level": int(a.get("level") or 0),
            "battle_power": int(a.get("battlePower") or 0),
            "power_rank": int(a.get("powerRank") or 0),
            "max_member_count": int(a.get("maxMemberCount") or 0),
            "member_count": len(members_out),
            **st,
            "members": members_out,
        }
        alliances_out.append(entry)
        if sid:
            by_server.setdefault(sid, []).append(entry)

    alliances_out.sort(key=lambda x: (x["server_id"], x["power_rank"] or 9999, -x["battle_power"]))
    for sid, alist in by_server.items():
        alist.sort(key=lambda x: (x["power_rank"] or 9999, -x["battle_power"]))

    combined_doc = {
        "schema_version": 2,
        "snapshot_date": dt_et.strftime("%Y-%m-%d"),
        "captured_at_utc": dt_utc.isoformat(timespec="seconds"),
        "captured_at_et": dt_et.strftime("%Y-%m-%d %I:%M %p %Z"),
        "servers": servers or sorted(by_server.keys()),
        "total_alliances": len(alliances_out),
        "total_members": total_members,
        "failed_alliance_ids": [str(x) for x in (raw.get("failedAllianceIds") or [])],
        "alliances": alliances_out,
    }
    per_server = {sid: _server_summary(sid, alist, dt_utc, dt_et) for sid, alist in sorted(by_server.items())}
    return combined_doc, per_server


def rebuild_server_trends(srv_dir: Path) -> dict:
    hist_dir = srv_dir / "history"
    points = []
    for p in sorted(hist_dir.glob("*.json")):
        try:
            snap = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        alliances_slim = []
        for a in snap.get("alliances") or []:
            alliances_slim.append({
                "union_id": a.get("union_id", ""),
                "tag": a.get("tag", ""),
                "name": a.get("name", ""),
                "power_rank": int(a.get("power_rank") or 0),
                "battle_power": int(a.get("battle_power") or 0),
                "member_count": int(a.get("member_count") or 0),
                "total_kills": int(a.get("total_kills") or 0),
                "hq30_count": int(a.get("hq30_count") or 0),
            })
        points.append({
            "date": snap.get("snapshot_date") or p.stem,
            "captured_at_utc": snap.get("captured_at_utc", ""),
            "captured_at_et": snap.get("captured_at_et", ""),
            "total_alliances": int(snap.get("total_alliances") or 0),
            "total_members": int(snap.get("total_members") or 0),
            "total_power": int(snap.get("total_power") or 0),
            "total_kills": int(snap.get("total_kills") or 0),
            "hq30_count": int(snap.get("hq30_count") or 0),
            "top10_power": int(snap.get("top10_power") or 0),
            "alliances": alliances_slim,
        })
    trends = {"schema_version": 1, "server_id": srv_dir.name, "snapshots": points}
    (srv_dir / "trends.json").write_text(json.dumps(trends, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return trends


def rebuild_catalog_and_merged(rosters_dir: Path, latest_dt_et: str, latest_dt_utc: str, latest_date: str) -> dict:
    servers_root = rosters_dir / "servers"
    servers_root.mkdir(parents=True, exist_ok=True)
    server_entries = []
    merged_alliances = []
    total_members = 0

    for srv_dir in sorted(servers_root.iterdir(), key=lambda p: (int(p.name) if p.name.isdigit() else 999999, p.name)):
        if not srv_dir.is_dir():
            continue
        latest_path = srv_dir / "latest.json"
        if not latest_path.exists():
            continue
        snap = json.loads(latest_path.read_text(encoding="utf-8"))
        hist_dir = srv_dir / "history"
        history_dates = sorted((p.stem for p in hist_dir.glob("*.json")), reverse=True) if hist_dir.exists() else []
        server_entries.append({
            "server_id": srv_dir.name,
            "latest_date": snap.get("snapshot_date", ""),
            "captured_at_utc": snap.get("captured_at_utc", ""),
            "captured_at_et": snap.get("captured_at_et", ""),
            "total_alliances": int(snap.get("total_alliances") or 0),
            "total_members": int(snap.get("total_members") or 0),
            "total_power": int(snap.get("total_power") or 0),
            "total_kills": int(snap.get("total_kills") or 0),
            "hq30_count": int(snap.get("hq30_count") or 0),
            "top10_power": int(snap.get("top10_power") or 0),
            "history": history_dates,
        })
        merged_alliances.extend(snap.get("alliances") or [])
        total_members += int(snap.get("total_members") or 0)

    catalog = {
        "schema_version": 2,
        "updated_at_utc": latest_dt_utc,
        "updated_at_et": latest_dt_et,
        "servers": server_entries,
    }
    (rosters_dir / "catalog.json").write_text(json.dumps(catalog, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    # Also write backward-compatible merged latest.json, latest.js, and index.json
    merged_doc = {
        "schema_version": 2,
        "snapshot_date": latest_date,
        "captured_at_utc": latest_dt_utc,
        "captured_at_et": latest_dt_et,
        "servers": [s["server_id"] for s in server_entries],
        "total_alliances": len(merged_alliances),
        "total_members": total_members,
        "alliances": merged_alliances,
    }
    merged_str = json.dumps(merged_doc, indent=2, ensure_ascii=False)
    (rosters_dir / "latest.json").write_text(merged_str + "\n", encoding="utf-8")
    (rosters_dir / "latest.js").write_text(
        f"window.ZR_ROSTERS_LATEST = {json.dumps(merged_doc, ensure_ascii=False)};\n",
        encoding="utf-8",
    )

    hist_dir = rosters_dir / "history"
    history_dates = sorted((p.stem for p in hist_dir.glob("*.json")), reverse=True) if hist_dir.exists() else []
    index_doc = {
        "latest_date": latest_date,
        "captured_at_et": latest_dt_et,
        "servers": [s["server_id"] for s in server_entries],
        "total_alliances": len(merged_alliances),
        "total_members": total_members,
        "history": history_dates,
    }
    (rosters_dir / "index.json").write_text(json.dumps(index_doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return catalog


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--input", required=True, help="Path to raw capture_server_rosters JSON (or existing latest.json)")
    ap.add_argument("--repo", default=str(Path(__file__).resolve().parents[1]))
    ap.add_argument("--push", action="store_true")
    ap.add_argument("--allow-empty", action="store_true")
    args = ap.parse_args()

    repo = Path(args.repo).resolve()
    raw = json.loads(Path(args.input).read_text(encoding="utf-8"))
    doc, per_server = normalize_capture(raw)

    total_alliances = sum(s["total_alliances"] for s in per_server.values())
    total_members = sum(s["total_members"] for s in per_server.values())
    if total_alliances == 0 and not args.allow_empty:
        raise SystemExit(
            f"Refusing to publish empty roster capture (0 alliances for servers={doc.get('servers')}). "
            "Check that ApparatchikBridge rank listener is up to date."
        )

    rosters_dir = repo / "data/rosters"
    hist_dir = rosters_dir / "history"
    hist_dir.mkdir(parents=True, exist_ok=True)
    snap_date = doc["snapshot_date"]

    # Write per-server latest, history, and trends so every server retains its own snapshot times
    for sid, srv_doc in per_server.items():
        srv_dir = rosters_dir / "servers" / sid
        srv_hist = srv_dir / "history"
        srv_hist.mkdir(parents=True, exist_ok=True)
        srv_str = json.dumps(srv_doc, indent=2, ensure_ascii=False) + "\n"
        (srv_dir / "latest.json").write_text(srv_str, encoding="utf-8")
        (srv_hist / f"{srv_doc['snapshot_date']}.json").write_text(srv_str, encoding="utf-8")
        rebuild_server_trends(srv_dir)

    # Preserve combined daily history snapshot too
    (hist_dir / f"{snap_date}.json").write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    catalog = rebuild_catalog_and_merged(
        rosters_dir,
        latest_dt_et=doc["captured_at_et"],
        latest_dt_utc=doc["captured_at_utc"],
        latest_date=snap_date,
    )

    if args.push:
        subprocess.run(["git", "-C", str(repo), "add", "data/rosters"], check=True)
        diff = subprocess.run(["git", "-C", str(repo), "diff", "--cached", "--quiet"])
        if diff.returncode != 0:
            srv_list = ",".join(f"S{s}" for s in sorted(per_server.keys()))
            subprocess.run(
                ["git", "-C", str(repo), "commit", "-m", f"Update server rosters ({srv_list} · {snap_date})"],
                check=True,
            )
            subprocess.run(["git", "-C", str(repo), "pull", "--rebase", "--autostash", "origin", "main"], check=True)
            subprocess.run(["git", "-C", str(repo), "push", "origin", "main"], check=True)

    print(json.dumps({
        "ok": True,
        "snapshot_date": snap_date,
        "servers": sorted(per_server.keys()),
        "catalog_servers": [s["server_id"] for s in catalog["servers"]],
        "total_alliances": total_alliances,
        "total_members": total_members,
    }))


if __name__ == "__main__":
    main()
