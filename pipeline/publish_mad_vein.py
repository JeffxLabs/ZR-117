#!/usr/bin/env python3
"""Publish Mad Vein (Volcano) Round 1 & Round 2 leaderboards into ZR-117 data/mad-vein."""

import argparse
import csv
import datetime as dt
import json
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


BASE_DIR = Path(__file__).resolve().parents[1]


def write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(path)


def write_js(path: Path, assignment: str, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(f"{assignment} = {json.dumps(payload, ensure_ascii=False)};\n", encoding="utf-8")
    tmp.replace(path)


def write_csv(path: Path, fieldnames: List[str], rows: List[Dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        for row in rows:
            writer.writerow({k: row.get(k, "") for k in fieldnames})
    tmp.replace(path)


def _normalize_round_rows(raw_round: Dict[str, Any], round_num: int) -> Dict[str, Any]:
    rows: List[Dict[str, Any]] = []
    for raw in raw_round.get("rows") or []:
        if not isinstance(raw, dict):
            continue
        rows.append(
            {
                "round": round_num,
                "rank": int(raw.get("rank") or 0),
                "score": int(raw.get("score") or 0),
                "rank_lv": int(raw.get("rankLv") or 0),
                "distributed_spoils": int(raw.get("distributedSpoils") or 0),
                "server": str(raw.get("serverId") or ""),
                "player_id": str(raw.get("playerId") or ""),
                "player": str(raw.get("playerName") or ""),
                "level": int(raw.get("playerLevel") or 0),
                "power": int(raw.get("totalAbility") or 0),
                "kills": int(raw.get("killCount") or 0),
                "vip_level": int(raw.get("vipLevel") or 0),
                "kingdom_flag": str(raw.get("kingdomFlag") or ""),
                "likes": int(raw.get("likes") or 0),
                "alliance_id": str(raw.get("allianceId") or ""),
                "tag": str(raw.get("allianceTag") or ""),
                "alliance_name": str(raw.get("allianceName") or ""),
                "leader_name": str(raw.get("leaderName") or ""),
            }
        )
    rows.sort(key=lambda r: (r["rank"] if r["rank"] > 0 else 999999, -r["score"]))
    min_score = min((r["score"] for r in rows), default=0)
    max_score = max((r["score"] for r in rows), default=0)
    return {
        "round": round_num,
        "my_rank": int(raw_round.get("myRank") or -1),
        "my_rank_score": int(raw_round.get("myRankScore") or 0),
        "rank_size": int(raw_round.get("rankSize") or len(rows)),
        "row_count": len(rows),
        "min_score": min_score,
        "max_score": max_score,
        "rows": rows,
    }


def _compute_best_across_rounds(round_maps: List[Dict[str, Any]], key_fields: Tuple[str, ...]) -> List[Dict[str, Any]]:
    best: Dict[str, Dict[str, Any]] = {}
    for rnd in round_maps:
        rnum = int(rnd["round"])
        for row in rnd["rows"]:
            ident = ""
            for kf in key_fields:
                v = str(row.get(kf) or "").strip()
                if v:
                    ident = f"{kf}:{v}"
                    break
            if not ident:
                ident = f"row:{row.get('server')}:{row.get('tag')}:{row.get('player')}:{row.get('alliance_name')}"
            cur = best.get(ident)
            rank = row["rank"] if row["rank"] > 0 else 999999
            entry = dict(row)
            entry["best_round"] = rnum
            entry[f"round{rnum}_rank"] = row["rank"]
            entry[f"round{rnum}_score"] = row["score"]
            if cur is None:
                best[ident] = entry
            else:
                cur_rank = cur["rank"] if cur["rank"] > 0 else 999999
                saved_rounds = {
                    k: v
                    for k, v in cur.items()
                    if k.startswith("round") and (k.endswith("_rank") or k.endswith("_score"))
                }
                saved_rounds[f"round{rnum}_rank"] = row["rank"]
                saved_rounds[f"round{rnum}_score"] = row["score"]
                cur[f"round{rnum}_rank"] = row["rank"]
                cur[f"round{rnum}_score"] = row["score"]
                if (rank < cur_rank) or (rank == cur_rank and row["score"] > cur["score"]):
                    cur.update(entry)
                    cur.update(saved_rounds)

    out = list(best.values())
    for item in out:
        r1_score = int(item.get("round1_score") or 0)
        r2_score = int(item.get("round2_score") or 0)
        item["combined_score"] = r1_score + r2_score
        item["rounds_played"] = (1 if item.get("round1_rank") else 0) + (1 if item.get("round2_rank") else 0)
    out.sort(key=lambda r: (r["rank"] if r["rank"] > 0 else 999999, -r["score"]))
    return out


def publish_capture(
    raw: Dict[str, Any],
    *,
    event_date: str,
    base_dir: Path = BASE_DIR,
    incremental: bool = False,
    scan_id: Optional[str] = None,
) -> Dict[str, Any]:
    home_server = str(raw.get("server") or "117")
    activity_id = str(raw.get("activityId") or "")
    stage = int(raw.get("stage") or 0)
    captured_at_ms = int(raw.get("capturedAtMs") or 0)
    group_servers = [str(s) for s in (raw.get("groupServers") or []) if str(s)]
    master_servers = [str(s) for s in (raw.get("masterServers") or []) if str(s)]

    raw_alliance_rounds = raw.get("allianceRounds") or []
    raw_personal_rounds = raw.get("personalRounds") or []

    alliance_rounds = [
        _normalize_round_rows(r, int(r.get("round") or (idx + 1)))
        for idx, r in enumerate(raw_alliance_rounds)
        if isinstance(r, dict)
    ]
    personal_rounds = [
        _normalize_round_rows(r, int(r.get("round") or (idx + 1)))
        for idx, r in enumerate(raw_personal_rounds)
        if isinstance(r, dict)
    ]

    best_alliances = _compute_best_across_rounds(alliance_rounds, ("alliance_id", "tag", "alliance_name"))
    best_personal = _compute_best_across_rounds(personal_rounds, ("player_id", "player"))

    all_alliance_rows = [row for r in alliance_rounds for row in r["rows"]]
    all_personal_rows = [row for r in personal_rounds for row in r["rows"]]

    event_id = f"{event_date}-s{home_server}-mad-vein"
    data_root = base_dir / "data" / "mad-vein"
    event_dir = data_root / "events" / event_id
    now_iso = dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    target_dir = (
        event_dir / "incremental" / (scan_id or dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ"))
        if incremental
        else event_dir
    )

    event_payload = {
        "event_id": event_id,
        "date": event_date,
        "home_server": home_server,
        "activity_id": activity_id,
        "stage": stage,
        "captured_at_ms": captured_at_ms,
        "updated_at": now_iso,
        "group_servers": group_servers,
        "master_servers": master_servers,
        "battle_info": raw.get("battleInfo") or [],
        "alliance_rounds": alliance_rounds,
        "personal_rounds": personal_rounds,
        "best_alliances": best_alliances,
        "best_personal": best_personal,
        "alliance_rows": len(all_alliance_rows),
        "personal_rows": len(all_personal_rows),
        "unique_alliances": len(best_alliances),
        "unique_players": len(best_personal),
    }

    write_json(target_dir / "raw_capture.json", raw)
    write_json(target_dir / "event.json", event_payload)

    for rnd in alliance_rounds:
        write_json(target_dir / f"alliance_round{rnd['round']}.json", rnd)
    for rnd in personal_rounds:
        write_json(target_dir / f"personal_round{rnd['round']}.json", rnd)

    alliance_csv_cols = [
        "round", "rank", "score", "server", "tag", "alliance_name", "alliance_id", "leader_name", "distributed_spoils",
    ]
    personal_csv_cols = [
        "round", "rank", "score", "server", "tag", "alliance_name", "alliance_id", "player", "player_id",
        "level", "power", "kills", "vip_level", "likes",
    ]
    write_csv(target_dir / "alliance_rankings.csv", alliance_csv_cols, all_alliance_rows)
    write_csv(target_dir / "personal_rankings.csv", personal_csv_cols, all_personal_rows)
    write_js(
        target_dir / "event_data.js",
        f'window.MAD_VEIN_EVENTS = window.MAD_VEIN_EVENTS || {{}}; window.MAD_VEIN_EVENTS["{event_id}"]',
        event_payload,
    )

    if not incremental:
        manifest_path = data_root / "manifest.json"
        if manifest_path.exists():
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            except Exception:
                manifest = {"events": []}
        else:
            manifest = {"events": []}

        summary_entry = {
            "event_id": event_id,
            "date": event_date,
            "home_server": home_server,
            "activity_id": activity_id,
            "stage": stage,
            "group_servers": group_servers,
            "master_servers": master_servers,
            "alliance_rows": len(all_alliance_rows),
            "personal_rows": len(all_personal_rows),
            "unique_alliances": len(best_alliances),
            "unique_players": len(best_personal),
            "updated_at": now_iso,
        }
        events_list = [e for e in (manifest.get("events") or []) if e.get("event_id") != event_id]
        events_list.append(summary_entry)
        events_list.sort(key=lambda e: e.get("date", ""), reverse=True)
        manifest["events"] = events_list
        manifest["updated_at"] = now_iso
        write_json(manifest_path, manifest)
        write_js(data_root / "manifest.js", "window.MAD_VEIN_MANIFEST", manifest)
        write_json(data_root / "latest.json", summary_entry)
    else:
        inc_index_path = event_dir / "incremental" / "index.json"
        if inc_index_path.exists():
            try:
                inc_index = json.loads(inc_index_path.read_text(encoding="utf-8"))
            except Exception:
                inc_index = {"scans": []}
        else:
            inc_index = {"scans": []}
        inc_index["scans"].append(
            {
                "scan_id": target_dir.name,
                "event_id": event_id,
                "stage": stage,
                "personal_rows": len(all_personal_rows),
                "alliance_rows": len(all_alliance_rows),
                "updated_at": now_iso,
            }
        )
        write_json(inc_index_path, inc_index)
        latest_path = data_root / "latest.json"
        if not latest_path.exists():
            write_json(
                latest_path,
                {
                    "event_id": event_id,
                    "date": event_date,
                    "home_server": home_server,
                    "activity_id": activity_id,
                    "stage": stage,
                    "group_servers": group_servers,
                    "master_servers": master_servers,
                    "personal_rows": len(all_personal_rows),
                    "alliance_rows": len(all_alliance_rows),
                    "unique_alliances": len(best_alliances),
                    "unique_players": len(best_personal),
                    "updated_at": now_iso,
                },
            )

    return event_payload


def git_upload(base_dir: Path, event_payload: Dict[str, Any], incremental: bool) -> bool:
    if not (base_dir / ".git").is_dir():
        return False
    mad_vein_rel = "data/mad-vein"
    if not (base_dir / mad_vein_rel).exists():
        return False
    subprocess.run(["git", "add", "--", mad_vein_rel], cwd=str(base_dir), check=True, capture_output=True, text=True)
    diff = subprocess.run(["git", "diff", "--cached", "--quiet"], cwd=str(base_dir))
    if diff.returncode == 0:
        print("GitHub Pages: no new Mad Vein changes to commit.")
        return False
    eid = event_payload["event_id"]
    pcount = event_payload["unique_players"]
    acount = event_payload["unique_alliances"]
    kind = "incremental snapshot" if incremental else "dataset"
    msg = f"feat(mad-vein): publish {eid} {kind} ({pcount} commanders, {acount} alliances)"
    subprocess.run(["git", "commit", "-m", msg], cwd=str(base_dir), check=True, capture_output=True, text=True, timeout=60)
    try:
        subprocess.run(["git", "push", "origin", "main"], cwd=str(base_dir), check=True, capture_output=True, text=True, timeout=60)
    except subprocess.CalledProcessError:
        subprocess.run(["git", "pull", "--rebase", "--autostash", "origin", "main"], cwd=str(base_dir), check=True, capture_output=True, text=True, timeout=60)
        subprocess.run(["git", "push", "origin", "main"], cwd=str(base_dir), check=True, capture_output=True, text=True, timeout=60)
    print(f"Published {eid} ({kind}) to GitHub origin/main.")
    return True


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Publish Mad Vein bridge capture to ZR-117 GitHub Pages")
    parser.add_argument("--from-file", required=True, help="Path to capture_mad_vein raw JSON")
    parser.add_argument("--date", default=None, help="Event date YYYY-MM-DD (defaults to today UTC-02:00)")
    parser.add_argument("--repo", default=str(BASE_DIR), help="Target ZR-117 repository root")
    parser.add_argument("--incremental", action="store_true", help="Store under incremental/ without overwriting main event summary")
    parser.add_argument("--scan-id", default=None, help="Optional scan identifier for incremental mode")
    parser.add_argument("--no-upload", action="store_true", help="Skip git commit/push")
    args = parser.parse_args(argv)

    repo_dir = Path(args.repo).resolve()
    raw_path = Path(args.from_file)
    raw = json.loads(raw_path.read_text(encoding="utf-8"))
    if isinstance(raw, dict) and "data" in raw and isinstance(raw["data"], dict):
        raw = raw["data"]

    if args.date:
        event_date = args.date
    else:
        game_tz = dt.timezone(dt.timedelta(hours=-2))
        event_date = dt.datetime.now(game_tz).strftime("%Y-%m-%d")

    payload = publish_capture(
        raw,
        event_date=event_date,
        base_dir=repo_dir,
        incremental=args.incremental,
        scan_id=args.scan_id,
    )
    print(
        f"Processed {payload['event_id']}: {payload['personal_rows']} personal rows "
        f"({payload['unique_players']} unique), {payload['alliance_rows']} alliance rows "
        f"({payload['unique_alliances']} unique)."
    )
    if not args.no_upload:
        git_upload(repo_dir, payload, args.incremental)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
