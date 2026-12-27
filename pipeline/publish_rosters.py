#!/usr/bin/env python3
"""Publish bridge capture_server_rosters JSON into ZR-117 per-server archives, trends, avatars, and catalog."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
import hashlib
import io
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unicodedata
import urllib.request
from zoneinfo import ZoneInfo

try:
    from PIL import Image
    HAS_PIL = True
except ImportError:
    HAS_PIL = False

ET = ZoneInfo("America/New_York")
RANK_LABELS = {105: "R5", 104: "R4", 103: "R3", 102: "R2", 101: "R1"}
GAME_CDN_HOST = "k3plus-storage.hwrescdn.com"
AVATAR_TOKEN_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_./-]{0,255}$")
AVATAR_THUMB_PX = 180
VALID_BUILTIN_AVATARS = {90001, 90002, 90007, 90008, 90017, 100000}
VALID_BANNERS = {101, 102, 103, 104, 105, 106}
MAX_AVATAR_DOWNLOAD_BYTES = 524_288
MAX_RAW_FALLBACK_BYTES = 131_072
HAS_SIPS = shutil.which("sips") is not None
POWER_TIER_SPEC = (
    ("100m_plus", 100_000_000, None),
    ("70_100m", 70_000_000, 100_000_000),
    ("50_70m", 50_000_000, 70_000_000),
    ("35_50m", 35_000_000, 50_000_000),
    ("20_35m", 20_000_000, 35_000_000),
    ("under_20m", 0, 20_000_000),
)
RANK_CURVE_POINTS = (10, 25, 50, 100, 200, 300, 500, 800, 1000)


def valid_avatar_token(token: str) -> str:
    t = str(token or "").strip()
    if not t or ".." in t or "//" in t or not AVATAR_TOKEN_RE.match(t):
        return ""
    return t


def _detect_image_ext(data: bytes) -> str | None:
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "gif"
    return None


def _encode_avatar(raw_bytes: bytes, dest_stem: Path) -> str | None:
    """Convert raw CDN image into a compact 180px thumbnail under dest_stem.<ext>. Return ext or None."""
    ext = _detect_image_ext(raw_bytes)
    if ext is None:
        return None

    if HAS_PIL:
        try:
            with Image.open(io.BytesIO(raw_bytes)) as im:
                if im.mode not in ("RGB", "RGBA"):
                    im = im.convert("RGBA" if "A" in im.getbands() else "RGB")
                im.thumbnail((AVATAR_THUMB_PX, AVATAR_THUMB_PX), Image.Resampling.LANCZOS)
                out_path = dest_stem.with_suffix(".webp")
                out_path.parent.mkdir(parents=True, exist_ok=True)
                im.save(out_path, "WEBP", quality=82, method=6)
                return "webp"
        except Exception:
            return None

    if HAS_SIPS:
        try:
            with tempfile.TemporaryDirectory() as td:
                src = Path(td) / f"src.{ext}"
                dst = Path(td) / "out.jpg"
                src.write_bytes(raw_bytes)
                res = subprocess.run(
                    ["sips", "-Z", str(AVATAR_THUMB_PX), "-s", "format", "jpeg", "-s", "formatOptions", "82", str(src), "--out", str(dst)],
                    capture_output=True,
                    timeout=10,
                )
                if res.returncode == 0 and dst.exists() and dst.stat().st_size > 0:
                    out_path = dest_stem.with_suffix(".jpg")
                    out_path.parent.mkdir(parents=True, exist_ok=True)
                    out_path.write_bytes(dst.read_bytes())
                    return "jpg"
        except Exception:
            pass

    if len(raw_bytes) <= MAX_RAW_FALLBACK_BYTES:
        out_path = dest_stem.with_suffix(f".{ext}")
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(raw_bytes)
        return ext
    return None


def _fetch_one_avatar(token: str, avatars_dir: Path) -> tuple[str, str | None]:
    url = f"https://{GAME_CDN_HOST}/{token.lstrip('/')}"
    req = urllib.request.Request(url, headers={"User-Agent": "ZR117-RosterPublisher/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            if getattr(resp, "status", 200) != 200:
                return token, None
            raw = resp.read(MAX_AVATAR_DOWNLOAD_BYTES + 1)
        if not raw or len(raw) > MAX_AVATAR_DOWNLOAD_BYTES:
            return token, None
        digest = hashlib.sha1(token.encode("utf-8")).hexdigest()[:12]
        rel_stem = Path("custom") / digest
        ext = _encode_avatar(raw, avatars_dir / rel_stem)
        if not ext:
            return token, None
        return token, f"custom/{digest}.{ext}"
    except Exception:
        return token, None


def resolve_avatars(
    per_server: dict[str, dict],
    rosters_dir: Path,
    snap_date: str,
    skip_fetch: bool = False,
) -> dict[str, int]:
    """Resolve and cache custom avatars, reusing cached files whenever unchanged across updates."""
    avatars_dir = rosters_dir / "avatars"
    avatars_dir.mkdir(parents=True, exist_ok=True)
    index_path = avatars_dir / "index.json"
    if index_path.exists():
        try:
            index = json.loads(index_path.read_text(encoding="utf-8"))
        except Exception:
            index = {}
    else:
        index = {}

    tokens_map: dict[str, str] = dict(index.get("tokens") or {})
    players_map: dict[str, dict] = dict(index.get("players") or {})

    # Prune stale token mappings whose files are missing on disk
    for tok in list(tokens_map.keys()):
        rel = tokens_map[tok]
        if not rel or not (avatars_dir / rel).is_file():
            tokens_map.pop(tok, None)

    reused_tokens: set[str] = set()
    to_fetch: list[str] = []
    seen_missing: set[str] = set()

    for srv_doc in per_server.values():
        for al in srv_doc.get("alliances") or []:
            for m in al.get("members") or []:
                tok = m.get("_avatar_token") or ""
                if not tok:
                    continue
                if tok in tokens_map:
                    reused_tokens.add(tok)
                elif tok not in seen_missing:
                    seen_missing.add(tok)
                    to_fetch.append(tok)

    fetched_count = 0
    failed_count = 0
    if to_fetch and not skip_fetch:
        with ThreadPoolExecutor(max_workers=12) as pool:
            futures = [pool.submit(_fetch_one_avatar, tok, avatars_dir) for tok in to_fetch]
            for fut in as_completed(futures):
                tok, rel = fut.result()
                if rel:
                    tokens_map[tok] = rel
                    fetched_count += 1
                else:
                    failed_count += 1
    elif to_fetch:
        failed_count = len(to_fetch)

    reused_player_count = 0
    for srv_doc in per_server.values():
        for al in srv_doc.get("alliances") or []:
            for m in al.get("members") or []:
                pid = str(m.get("player_id") or "")
                tok = m.pop("_avatar_token", "")
                icon_id = int(m.get("avatar_icon") or 0)
                frame_id = int(m.get("avatar_frame") or 0)

                avatar_file = ""
                if tok:
                    rel = tokens_map.get(tok, "")
                    if rel and (avatars_dir / rel).is_file():
                        avatar_file = rel
                        if pid:
                            players_map[pid] = {
                                "icon_id": icon_id,
                                "frame_id": frame_id,
                                "token": tok,
                                "file": avatar_file,
                                "updated_date": snap_date,
                            }
                    elif pid and isinstance(players_map.get(pid), dict):
                        prev = players_map[pid]
                        prev_file = str(prev.get("file") or "")
                        if prev_file and (avatars_dir / prev_file).is_file() and prev.get("token") == tok:
                            avatar_file = prev_file
                            reused_player_count += 1
                elif icon_id > 0:
                    if pid:
                        players_map[pid] = {
                            "icon_id": icon_id,
                            "frame_id": frame_id,
                            "token": "",
                            "file": "",
                            "updated_date": snap_date,
                        }
                elif pid and isinstance(players_map.get(pid), dict):
                    # Preserve prior player avatar across updates when a capture omits profilePicture fields
                    prev = players_map[pid]
                    prev_file = str(prev.get("file") or "")
                    if prev_file and (avatars_dir / prev_file).is_file():
                        avatar_file = prev_file
                    prev_icon = int(prev.get("icon_id") or 0)
                    if prev_icon > 0:
                        m["avatar_icon"] = prev_icon
                    prev_frame = int(prev.get("frame_id") or 0)
                    if prev_frame > 0 and frame_id == 0:
                        m["avatar_frame"] = prev_frame
                    if avatar_file or prev_icon > 0:
                        reused_player_count += 1

                m["avatar_file"] = avatar_file

    new_index = {
        "schema_version": 1,
        "tokens": dict(sorted(tokens_map.items())),
        "players": dict(sorted(players_map.items())),
    }
    index_path.write_text(json.dumps(new_index, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    return {
        "avatars_cached": len(tokens_map),
        "avatars_reused": len(reused_tokens) + reused_player_count,
        "avatars_fetched": fetched_count,
        "avatars_failed": failed_count,
    }


def _alliance_stats(members: list[dict]) -> dict:
    total_power = sum(int(m.get("battle_power") or 0) for m in members)
    total_kills = sum(int(m.get("kill_count") or 0) for m in members)
    hq30 = sum(1 for m in members if int(m.get("castle_level") or m.get("level") or 0) >= 30)
    avg_hq = round(sum(int(m.get("castle_level") or m.get("level") or 0) for m in members) / len(members), 2) if members else 0.0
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
    hq30 = sum(1 for m in all_members if int(m.get("castle_level") or m.get("level") or 0) >= 30)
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


ALLIANCE_SCOPE_SIZES = (1, 3, 5, 10, 20)


def _alliance_scope_stats(sorted_alliances: list[dict]) -> dict:
    """Per-server aggregates restricted to the top N alliances by power (comparison matrix scope)."""
    scopes: dict[str, dict] = {}
    for n in ALLIANCE_SCOPE_SIZES:
        top = sorted_alliances[:n]
        members = [m for a in top for m in (a.get("members") or [])]
        pwrs = sorted((int(m.get("battle_power") or 0) for m in members), reverse=True)
        hqs = [int(m.get("castle_level") or m.get("level") or 0) for m in members]
        cnt = len(pwrs)
        msum = sum(pwrs)
        if cnt == 0:
            median = 0
        elif cnt % 2 == 1:
            median = pwrs[cnt // 2]
        else:
            median = round((pwrs[cnt // 2 - 1] + pwrs[cnt // 2]) / 2)
        p90 = pwrs[int(0.10 * (cnt - 1))] if cnt else 0
        high70_count = sum(1 for p in pwrs if p >= 70_000_000)
        high70_power = sum(p for p in pwrs if p >= 70_000_000)
        scopes[str(n)] = {
            "alliances": len(top),
            "total_power": sum(int(a.get("battle_power") or 0) for a in top),
            "total_members": cnt,
            "member_power_sum": msum,
            "avg_power": round(msum / cnt) if cnt else 0,
            "median_power": median,
            "p90_power": p90,
            "top10_power": sum(pwrs[:10]),
            "high70_count": high70_count,
            "high70_power": high70_power,
            "high70_share_pct": round(high70_power / msum * 100.0, 1) if msum else 0.0,
            "hq30_count": sum(1 for h in hqs if h >= 30),
            "total_kills": sum(int(m.get("kill_count") or 0) for m in members),
        }
    return scopes


def _server_distribution_stats(alliances: list[dict]) -> dict:
    """Compute per-server distribution, tier breakdown, and rank-depth curves for catalog analytics."""
    alliances = alliances or []
    members = [m for a in alliances for m in (a.get("members") or [])]
    pwrs = sorted((int(m.get("battle_power") or 0) for m in members), reverse=True)
    hqs = [int(m.get("castle_level") or m.get("level") or 0) for m in members]
    n = len(pwrs)
    member_power_sum = sum(pwrs)
    avg_power = round(member_power_sum / n) if n else 0
    if n == 0:
        median_power = 0
    elif n % 2 == 1:
        median_power = pwrs[n // 2]
    else:
        median_power = round((pwrs[n // 2 - 1] + pwrs[n // 2]) / 2)
    p75_power = pwrs[int(0.25 * (n - 1))] if n else 0
    p90_power = pwrs[int(0.10 * (n - 1))] if n else 0
    max_power = pwrs[0] if n else 0
    total_kills = sum(int(m.get("kill_count") or 0) for m in members)
    kills_per_member = round(total_kills / n) if n else 0
    avg_hq = round(sum(hqs) / n, 2) if n else 0.0
    hq30_count = sum(1 for h in hqs if h >= 30)
    hq30_pct = round(hq30_count / n * 100.0, 1) if n else 0.0

    top10_power = sum(pwrs[:10])
    top25_power = sum(pwrs[:25])
    top50_power = sum(pwrs[:50])
    top100_power = sum(pwrs[:100])
    top200_power = sum(pwrs[:200])
    top300_power = sum(pwrs[:300])

    top10_share_pct = round(top10_power / member_power_sum * 100.0, 1) if member_power_sum else 0.0
    top50_share_pct = round(top50_power / member_power_sum * 100.0, 1) if member_power_sum else 0.0
    top100_share_pct = round(top100_power / member_power_sum * 100.0, 1) if member_power_sum else 0.0

    sorted_alliances = sorted(alliances, key=lambda a: int(a.get("battle_power") or 0), reverse=True)
    top1_alliance_power = int(sorted_alliances[0].get("battle_power") or 0) if sorted_alliances else 0
    top3_alliance_power = sum(int(a.get("battle_power") or 0) for a in sorted_alliances[:3])
    top5_alliance_power = sum(int(a.get("battle_power") or 0) for a in sorted_alliances[:5])
    top1_alliance_tag = str(sorted_alliances[0].get("tag") or "") if sorted_alliances else ""
    alliance_scopes = _alliance_scope_stats(sorted_alliances)

    power_tiers = []
    for key, lo, hi in POWER_TIER_SPEC:
        tier_pwrs = [p for p in pwrs if (p >= lo if hi is None else lo <= p < hi)]
        power_tiers.append({
            "key": key,
            "count": len(tier_pwrs),
            "power": sum(tier_pwrs),
        })

    rank_curve = []
    for r in RANK_CURVE_POINTS:
        if r <= n:
            rank_curve.append({
                "rank": r,
                "cum_power": sum(pwrs[:r]),
                "nth_power": pwrs[r - 1],
            })
    if n > 0 and (not rank_curve or rank_curve[-1]["rank"] != n):
        rank_curve.append({
            "rank": n,
            "cum_power": member_power_sum,
            "nth_power": pwrs[-1],
        })

    return {
        "member_power_sum": member_power_sum,
        "avg_power": avg_power,
        "median_power": median_power,
        "p75_power": p75_power,
        "p90_power": p90_power,
        "max_power": max_power,
        "kills_per_member": kills_per_member,
        "avg_hq": avg_hq,
        "hq30_pct": hq30_pct,
        "top10_power": top10_power,
        "top25_power": top25_power,
        "top50_power": top50_power,
        "top100_power": top100_power,
        "top200_power": top200_power,
        "top300_power": top300_power,
        "top10_share_pct": top10_share_pct,
        "top50_share_pct": top50_share_pct,
        "top100_share_pct": top100_share_pct,
        "top1_alliance_power": top1_alliance_power,
        "top3_alliance_power": top3_alliance_power,
        "top5_alliance_power": top5_alliance_power,
        "top1_alliance_tag": top1_alliance_tag,
        "alliance_scopes": alliance_scopes,
        "power_tiers": power_tiers,
        "rank_curve": rank_curve,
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
            members = []
            for m in a.get("members") or []:
                mc = dict(m)
                mc["avatar_icon"] = int(m.get("avatar_icon") or m.get("avatarIconId") or 0)
                mc["avatar_frame"] = int(m.get("avatar_frame") or m.get("avatarFrameId") or 0)
                mc["avatar_file"] = str(m.get("avatar_file") or "")
                mc["_avatar_token"] = valid_avatar_token(m.get("avatar_token") or m.get("avatarImage") or "")
                members.append(mc)
            st = _alliance_stats(members)
            badge_id = int(a.get("badge_id") or a.get("badgeId") or 0)
            a_norm = {**a, "badge_id": badge_id, **st, "member_count": len(members), "members": members}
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
                "avatar_icon": int(m.get("avatarIconId") or m.get("avatar_icon") or 0),
                "avatar_frame": int(m.get("avatarFrameId") or m.get("avatar_frame") or 0),
                "avatar_file": "",
                "_avatar_token": valid_avatar_token(m.get("avatarImage") or m.get("avatar_token") or ""),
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
            "badge_id": int(a.get("badgeId") or a.get("badge_id") or 0),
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
                "badge_id": int(a.get("badge_id") or 0),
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


def _norm_avatar_name(name: str) -> str:
    return "".join(ch for ch in unicodedata.normalize("NFKC", str(name or "")).casefold() if ch.isalnum())


def _avatar_ref(avatar_file: str, icon_id: int, avatars_dir: Path) -> str:
    rel = str(avatar_file or "").strip().lstrip("/")
    if rel:
        if not rel.startswith("custom/"):
            rel_check = avatars_dir / rel
            basename = rel
        else:
            rel_check = avatars_dir / rel
            basename = rel[len("custom/"):]
        if basename and "/" not in basename and ".." not in basename and rel_check.is_file():
            return f"c:{basename}"
    if int(icon_id or 0) in VALID_BUILTIN_AVATARS:
        return f"b:{int(icon_id)}"
    return ""


def write_shared_avatar_index(rosters_dir: Path, snap_date: str = "") -> Path:
    """Build compact cross-site avatars/shared.json from ZR-117 avatar cache & server snapshots."""
    avatars_dir = rosters_dir / "avatars"
    avatars_dir.mkdir(parents=True, exist_ok=True)
    index_path = avatars_dir / "index.json"
    index = json.loads(index_path.read_text(encoding="utf-8")) if index_path.exists() else {}
    players_meta = index.get("players") or {}

    by_id: dict[str, str] = {}
    by_key: dict[str, str] = {}
    banners: dict[str, int] = {}
    latest_date = str(snap_date or "")

    def set_pref(mapping: dict[str, str], k: str, ref: str) -> None:
        if not k or not ref:
            return
        cur = mapping.get(k, "")
        if not cur or (cur.startswith("b:") and ref.startswith("c:")):
            mapping[k] = ref

    for pid, meta in players_meta.items():
        if not isinstance(meta, dict):
            continue
        ref = _avatar_ref(str(meta.get("file") or ""), int(meta.get("icon_id") or 0), avatars_dir)
        set_pref(by_id, str(pid).strip(), ref)
        if not snap_date:
            d = str(meta.get("updated_date") or "")
            if d > latest_date:
                latest_date = d

    servers_root = rosters_dir / "servers"
    if servers_root.exists():
        for srv_dir in sorted(servers_root.iterdir()):
            latest_path = srv_dir / "latest.json"
            if not srv_dir.is_dir() or not latest_path.is_file():
                continue
            snap = json.loads(latest_path.read_text(encoding="utf-8"))
            if not snap_date:
                d = str(snap.get("snapshot_date") or "")
                if d > latest_date:
                    latest_date = d
            srv_id = str(snap.get("server_id") or srv_dir.name).strip()
            for al in snap.get("alliances") or []:
                tag_l = str(al.get("tag") or "").strip().casefold()
                badge_id = int(al.get("badge_id") or al.get("badgeId") or 0)
                if tag_l and badge_id in VALID_BANNERS:
                    if srv_id:
                        banners[f"{srv_id}|{tag_l}"] = badge_id
                    banners.setdefault(tag_l, badge_id)
                for m in al.get("members") or []:
                    pid = str(m.get("player_id") or "").strip()
                    ref = _avatar_ref(str(m.get("avatar_file") or ""), int(m.get("avatar_icon") or 0), avatars_dir)
                    if not ref and pid:
                        ref = by_id.get(pid, "")
                    set_pref(by_id, pid, ref)
                    nk = _norm_avatar_name(str(m.get("name") or ""))
                    if tag_l and nk:
                        set_pref(by_key, f"{tag_l}|{nk}", ref)

    shared = {
        "v": 1,
        "updated": latest_date or datetime.now(ET).strftime("%Y-%m-%d"),
        "base_custom": "data/rosters/avatars/custom/",
        "base_builtin": "assets/avatars/builtin/",
        "base_banner": "assets/banners/",
        "banners": dict(sorted(banners.items())),
        "by_id": dict(sorted(by_id.items())),
        "by_key": dict(sorted(by_key.items())),
    }
    out_path = avatars_dir / "shared.json"
    out_path.write_text(json.dumps(shared, separators=(",", ":"), ensure_ascii=False) + "\n", encoding="utf-8")
    return out_path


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
        dist = _server_distribution_stats(snap.get("alliances") or [])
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
            **dist,
            "top10_power": max(int(snap.get("top10_power") or 0), dist["top10_power"]),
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


# Files that --rebuild-catalog writes again from the server snapshots.
REBUILT_FILES = {"data/rosters/catalog.json", "data/rosters/latest.json", "data/rosters/latest.js"}


def pull_and_push(repo: Path) -> None:
    """Put the new commit on top of origin/main and push it.

    If the site changed during a capture, both sides may have written the catalog. It is then built
    again with the updated script. Any other conflict is undone, so that it cannot block later runs."""
    def git(*args: str, **more) -> subprocess.CompletedProcess:
        return subprocess.run(["git", "-C", str(repo), *args], **more)

    for attempt in (1, 2):
        if git("pull", "--rebase", "--autostash", "origin", "main").returncode:
            conflicts = set(git("diff", "--name-only", "--diff-filter=U", capture_output=True, text=True).stdout.split())
            solved = bool(conflicts) and conflicts <= REBUILT_FILES
            if solved:
                script = repo / "pipeline/publish_rosters.py"
                solved = (subprocess.run([sys.executable, str(script), "--repo", str(repo), "--rebuild-catalog"],
                                         stdout=subprocess.DEVNULL).returncode == 0
                          and git("add", "data/rosters").returncode == 0
                          and git("-c", "core.editor=true", "rebase", "--continue").returncode == 0)
            if not solved:
                git("rebase", "--abort", stderr=subprocess.DEVNULL)
                raise SystemExit("Could not combine the rosters with newer site changes. They are saved in a local commit, "
                                 "not online yet. Files: " + (", ".join(sorted(conflicts)) or "none (pull failed)"))
        if git("push", "origin", "main", check=attempt == 2).returncode == 0:
            return


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--input", help="Path to raw capture_server_rosters JSON (or existing latest.json)")
    ap.add_argument("--repo", default=str(Path(__file__).resolve().parents[1]))
    ap.add_argument("--push", action="store_true")
    ap.add_argument("--allow-empty", action="store_true")
    ap.add_argument("--skip-avatar-fetch", action="store_true")
    ap.add_argument("--rebuild-shared-avatars", action="store_true", help="Only rebuild data/rosters/avatars/shared.json from existing cache/snapshots")
    ap.add_argument("--rebuild-catalog", action="store_true", help="Rebuild catalog.json and latest.json/js from existing server latest.json snapshots")
    args = ap.parse_args()

    repo = Path(args.repo).resolve()
    rosters_dir = repo / "data/rosters"
    if args.rebuild_catalog:
        servers_root = rosters_dir / "servers"
        newest_utc = ""
        newest_et = ""
        newest_date = ""
        if servers_root.exists():
            for srv_dir in servers_root.iterdir():
                lp = srv_dir / "latest.json"
                if srv_dir.is_dir() and lp.is_file():
                    s = json.loads(lp.read_text(encoding="utf-8"))
                    u = str(s.get("captured_at_utc") or "")
                    if u >= newest_utc:
                        newest_utc = u
                        newest_et = str(s.get("captured_at_et") or "")
                        newest_date = str(s.get("snapshot_date") or "")
        catalog = rebuild_catalog_and_merged(
            rosters_dir,
            latest_dt_et=newest_et or datetime.now(ET).strftime("%Y-%m-%d %I:%M %p %Z"),
            latest_dt_utc=newest_utc or datetime.now(timezone.utc).isoformat(timespec="seconds"),
            latest_date=newest_date or datetime.now(ET).strftime("%Y-%m-%d"),
        )
        print(json.dumps({"ok": True, "servers": [s["server_id"] for s in catalog.get("servers") or []]}))
        return

    if args.rebuild_shared_avatars:
        shared_path = write_shared_avatar_index(rosters_dir)
        shared_doc = json.loads(shared_path.read_text(encoding="utf-8"))
        print(json.dumps({
            "ok": True,
            "shared_path": str(shared_path),
            "bytes": shared_path.stat().st_size,
            "by_id": len(shared_doc.get("by_id") or {}),
            "by_key": len(shared_doc.get("by_key") or {}),
        }))
        return

    if not args.input:
        ap.error("--input is required unless --rebuild-shared-avatars is specified")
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

    avatar_stats = resolve_avatars(
        per_server,
        rosters_dir,
        snap_date=snap_date,
        skip_fetch=args.skip_avatar_fetch,
    )

    for sid, srv_doc in per_server.items():
        srv_dir = rosters_dir / "servers" / sid
        srv_hist = srv_dir / "history"
        srv_hist.mkdir(parents=True, exist_ok=True)
        srv_str = json.dumps(srv_doc, indent=2, ensure_ascii=False) + "\n"
        (srv_dir / "latest.json").write_text(srv_str, encoding="utf-8")
        (srv_hist / f"{srv_doc['snapshot_date']}.json").write_text(srv_str, encoding="utf-8")
        rebuild_server_trends(srv_dir)

    # Rebuild doc.alliances without private _avatar_token before writing merged archive
    merged_input_doc = {
        **doc,
        "alliances": [al for sid in sorted(per_server.keys()) for al in per_server[sid]["alliances"]],
    }
    (hist_dir / f"{snap_date}.json").write_text(json.dumps(merged_input_doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    catalog = rebuild_catalog_and_merged(
        rosters_dir,
        latest_dt_et=doc["captured_at_et"],
        latest_dt_utc=doc["captured_at_utc"],
        latest_date=snap_date,
    )
    write_shared_avatar_index(rosters_dir, snap_date=snap_date)

    if args.push:
        subprocess.run(["git", "-C", str(repo), "add", "data/rosters"], check=True)
        diff = subprocess.run(["git", "-C", str(repo), "diff", "--cached", "--quiet"])
        if diff.returncode != 0:
            srv_list = ",".join(f"S{s}" for s in sorted(per_server.keys()))
            subprocess.run(
                ["git", "-C", str(repo), "commit", "-m", f"Update server rosters ({srv_list} · {snap_date})"],
                check=True,
            )
            pull_and_push(repo)

    print(json.dumps({
        "ok": True,
        "snapshot_date": snap_date,
        "servers": sorted(per_server.keys()),
        "catalog_servers": [s["server_id"] for s in catalog["servers"]],
        "total_alliances": total_alliances,
        "total_members": total_members,
        **avatar_stats,
    }))


if __name__ == "__main__":
    main()
