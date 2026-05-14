"""capcut-mcp — MCP server for editing CapCut draft_info.json safely.

Why this exists: pyJianYingDraft.Script_file.dump() silently drops sticker, text,
and effect tracks (https://github.com/sun-guannan/VectCutAPI/issues/71). For any
non-trivial edit we have to hit the JSON directly. This server wraps the same
helpers used by the news-broll-pipeline repo and exposes them as typed MCP tools.

Stateful: open_draft loads a draft into memory; subsequent edits mutate it;
save_draft writes it back. Refuses to write if CapCut.app is running.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from mcp.server.fastmcp import FastMCP

FFMPEG = "/Users/lucasautomatrix/.local/bin/ffmpeg"

mcp = FastMCP("capcut")

# In-memory state — single open draft per server lifetime.
_STATE: dict[str, Any] = {
    "draft_path": None,
    "draft": None,
    "backup_taken": False,
}


# ---------- helpers ----------


def _mk_id() -> str:
    return str(uuid.uuid4()).upper()


def _probe_duration_us(path: str) -> int:
    out = subprocess.run([FFMPEG, "-i", path], capture_output=True, text=True).stderr
    m = re.search(r"Duration: (\d+):(\d+):([\d.]+)", out)
    if not m:
        return 3_000_000
    h, mm, ss = int(m.group(1)), int(m.group(2)), float(m.group(3))
    return int((h * 3600 + mm * 60 + ss) * 1_000_000)


def _require_draft() -> dict:
    if _STATE["draft"] is None:
        raise RuntimeError("No draft open. Call capcut_open_draft first.")
    return _STATE["draft"]


def _capcut_running() -> list[str]:
    out = subprocess.run(
        ["pgrep", "-f", "CapCut"], capture_output=True, text=True
    ).stdout.strip()
    return out.split() if out else []


def _ensure_backup(reason: str = "mcp_edit") -> str | None:
    """Take a one-time backup per session. No-op if already backed up."""
    if _STATE["backup_taken"]:
        return None
    path = _STATE["draft_path"]
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    bak = f"{path}.bak_{reason}_{ts}"
    shutil.copy2(path, bak)
    _STATE["backup_taken"] = True
    return bak


def _ensure_track(d: dict, name: str, track_type: str = "video") -> dict:
    for t in d["tracks"]:
        if t.get("name") == name:
            return t
    new_track = {
        "id": _mk_id(),
        "type": track_type,
        "name": name,
        "attribute": 0,
        "flag": 0,
        "is_default_name": False,
        "segments": [],
    }
    d["tracks"].append(new_track)
    return new_track


def _add_support_materials(d: dict) -> dict:
    ids = {}
    for key, defaults in [
        ("speeds", {"type": "speed", "mode": 0, "speed": 1.0, "curve_speed": None}),
        (
            "placeholder_infos",
            {
                "type": "placeholder_info",
                "error_path": "",
                "error_text": "",
                "meta_type": "none",
                "res_path": "",
                "res_text": "",
            },
        ),
        (
            "sound_channel_mappings",
            {"type": "none", "audio_channel_mapping": 0, "is_config_open": False},
        ),
        (
            "vocal_separations",
            {
                "type": "vocal_separation",
                "choice": 0,
                "production_path": "",
                "removed_sounds": [],
                "time_range": None,
            },
        ),
        ("material_colors", {"type": "material_color"}),
    ]:
        mid = _mk_id()
        d["materials"].setdefault(key, []).append({"id": mid, **defaults})
        ids[key] = mid
    return ids


# ---------- tools ----------


@mcp.tool()
def capcut_open_draft(draft_path: str) -> dict:
    """Open a CapCut draft_info.json into memory.

    Returns a summary of tracks, segments, and total materials.
    """
    if not os.path.exists(draft_path):
        raise FileNotFoundError(draft_path)
    d = json.load(open(draft_path))
    _STATE["draft_path"] = draft_path
    _STATE["draft"] = d
    _STATE["backup_taken"] = False
    return {
        "ok": True,
        "path": draft_path,
        "tracks": [
            {"name": t.get("name"), "type": t.get("type"), "segments": len(t.get("segments", []))}
            for t in d["tracks"]
        ],
        "materials": {k: len(v) for k, v in d["materials"].items() if isinstance(v, list)},
    }


@mcp.tool()
def capcut_list_tracks() -> list[dict]:
    """List all tracks in the open draft."""
    d = _require_draft()
    return [
        {
            "id": t["id"],
            "name": t.get("name", ""),
            "type": t.get("type", ""),
            "segments": len(t.get("segments", [])),
        }
        for t in d["tracks"]
    ]


@mcp.tool()
def capcut_list_segments(track_name: str | None = None) -> list[dict]:
    """List segments — optionally filtered by track name. Times in seconds."""
    d = _require_draft()
    out = []
    for t in d["tracks"]:
        if track_name and t.get("name") != track_name:
            continue
        for s in t.get("segments", []):
            tt = s.get("target_timerange", {})
            mat = next(
                (m for m in d["materials"].get("videos", []) if m["id"] == s["material_id"]),
                None,
            )
            out.append(
                {
                    "track": t.get("name"),
                    "segment_id": s["id"],
                    "material_id": s["material_id"],
                    "material_path": mat.get("path") if mat else None,
                    "start_s": tt.get("start", 0) / 1_000_000,
                    "duration_s": tt.get("duration", 0) / 1_000_000,
                    "render_index": s.get("render_index", 0),
                }
            )
    return out


@mcp.tool()
def capcut_backup(reason: str = "manual") -> dict:
    """Force a backup of the currently open draft. Returns the .bak file path."""
    _require_draft()
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    bak = f"{_STATE['draft_path']}.bak_{reason}_{ts}"
    shutil.copy2(_STATE["draft_path"], bak)
    _STATE["backup_taken"] = True
    return {"ok": True, "backup_path": bak}


@mcp.tool()
def capcut_kill_app() -> dict:
    """Force-quit CapCut.app (no confirmation). Required before any save."""
    pids = _capcut_running()
    if not pids:
        return {"ok": True, "killed": False, "message": "CapCut not running"}
    subprocess.run(["killall", "CapCut"], capture_output=True)
    return {"ok": True, "killed": True, "pids": pids}


@mcp.tool()
def capcut_save() -> dict:
    """Save the in-memory draft back to disk. Refuses if CapCut is running.

    Auto-backups on first save if not already done.
    """
    d = _require_draft()
    pids = _capcut_running()
    if pids:
        raise RuntimeError(
            f"CapCut is running (pids {pids}). Call capcut_kill_app first."
        )
    bak = _ensure_backup("auto_save")
    with open(_STATE["draft_path"], "w") as f:
        json.dump(d, f, ensure_ascii=False, indent=4)
    return {
        "ok": True,
        "path": _STATE["draft_path"],
        "backup_path": bak,
        "tracks": len(d["tracks"]),
        "videos": len(d["materials"].get("videos", [])),
    }


@mcp.tool()
def capcut_add_video(
    file_path: str,
    start_s: float,
    track_name: str,
    duration_s: float | None = None,
    width: int = 1920,
    height: int = 1080,
) -> dict:
    """Add a video segment (MP4 / MOV) to the named track.

    duration_s defaults to the file's full duration. Creates the track if it
    does not yet exist. Returns the new segment id.
    """
    d = _require_draft()
    if not os.path.exists(file_path):
        raise FileNotFoundError(file_path)

    mat_dur_us = _probe_duration_us(file_path)
    use_dur = int((duration_s or mat_dur_us / 1_000_000) * 1_000_000)
    use_dur = min(use_dur, mat_dur_us)
    start_us = int(start_s * 1_000_000)

    mat_id, canvas_id, seg_id = _mk_id(), _mk_id(), _mk_id()
    support = _add_support_materials(d)

    d["materials"].setdefault("videos", []).append(
        {
            "id": mat_id,
            "local_id": "",
            "local_material_id": "",
            "type": "video",
            "path": file_path,
            "material_name": os.path.basename(file_path),
            "width": width,
            "height": height,
            "duration": mat_dur_us,
            "create_time": 0,
            "import_time": 0,
            "import_time_ms": 0,
            "video_algorithm": {
                "algorithms": [],
                "complement_frame_config": None,
                "deflicker": None,
                "gameplay_configs": [],
                "motion_blur_config": None,
                "noise_reduction": None,
                "path": "",
                "quality_enhance": None,
                "time_range": None,
            },
            "extra_type_option": 0,
            "stable": {
                "matrix_path": "",
                "stable_level": 0,
                "time_range": {"start": 0, "duration": 0},
            },
            "audio_fade": None,
            "category_id": "",
            "category_name": "local",
            "check_flag": 63487,
            "crop": {
                "lower_left_x": 0.0,
                "lower_left_y": 1.0,
                "lower_right_x": 1.0,
                "lower_right_y": 1.0,
                "upper_left_x": 0.0,
                "upper_left_y": 0.0,
                "upper_right_x": 1.0,
                "upper_right_y": 0.0,
            },
            "crop_ratio": "free",
            "crop_scale": 1.0,
            "formula_id": "",
            "gameplay": None,
            "has_audio": False,
            "matting": {
                "flag": 0,
                "has_use_quick_brush": False,
                "has_use_quick_eraser": False,
                "interactiveTime": [],
                "path": "",
                "strokes": [],
            },
            "media_path": "",
            "object_locked": None,
            "origin_material_id": "",
            "picture_from": "none",
            "picture_set_category_id": "",
            "picture_set_category_name": "",
            "request_id": "",
            "reverse_intensifies_path": "",
            "reverse_path": "",
            "smart_motion": None,
            "source": 0,
            "source_platform": 0,
            "team_id": "",
            "video_algorithm_v2": None,
            "intensifies_audio_path": "",
            "intensifies_path": "",
            "is_ai_generate_content": False,
            "is_copyright": True,
            "is_text_edit_overdub": False,
            "is_unified_beauty_mode": False,
            "live_photo_cover_path": "",
            "live_photo_timestamp": -1,
            "aigc_type": "none",
        }
    )
    d["materials"].setdefault("canvases", []).append(
        {
            "id": canvas_id,
            "type": "canvas_color",
            "color": "",
            "image": "",
            "album_image": "",
            "blur": 0.0,
            "image_id": "",
            "image_name": "",
            "source_platform": 0,
            "team_id": "",
        }
    )

    track = _ensure_track(d, track_name)
    max_render = max((s.get("render_index", 0) for s in track["segments"]), default=0)
    seg = {
        "id": seg_id,
        "material_id": mat_id,
        "source_timerange": {"start": 0, "duration": use_dur},
        "target_timerange": {"start": start_us, "duration": use_dur},
        "render_timerange": {"start": 0, "duration": 0},
        "extra_material_refs": [
            support["speeds"],
            canvas_id,
            support["sound_channel_mappings"],
            support["placeholder_infos"],
            support["vocal_separations"],
            support["material_colors"],
        ],
        "render_index": max_render + 1,
        "desc": "",
        "state": 0,
        "speed": 1.0,
        "is_loop": False,
        "is_tone_modify": False,
        "reverse": False,
        "intensifies_audio": False,
        "cartoon": False,
        "volume": 1.0,
        "last_nonzero_volume": 1.0,
        "clip": {
            "scale": {"x": 1.0, "y": 1.0},
            "rotation": 0.0,
            "transform": {"x": 0.0, "y": 0.0},
            "flip": {"vertical": False, "horizontal": False},
            "alpha": 1.0,
        },
        "uniform_scale": {"on": True, "value": 1.0},
        "keyframe_refs": [],
        "common_keyframes": [],
        "enable_lut": True,
        "enable_adjust": True,
        "enable_hsl": False,
        "visible": True,
        "group_id": "",
        "enable_color_curves": True,
        "enable_hsl_curves": False,
        "track_render_index": 0,
        "hdr_settings": {"intensity": 1.0, "mode": 1, "nits": 1000},
        "enable_color_wheels": True,
    }
    track["segments"].append(seg)
    return {
        "ok": True,
        "segment_id": seg_id,
        "material_id": mat_id,
        "track": track_name,
        "start_s": start_s,
        "duration_s": use_dur / 1_000_000,
        "render_index": seg["render_index"],
    }


@mcp.tool()
def capcut_add_sticker(
    resource_id: str,
    start_s: float,
    duration_s: float,
    track_name: str = "stickers",
    position_x: float = 0.0,
    position_y: float = 0.0,
    scale: float = 1.0,
) -> dict:
    """Add a CapCut Store sticker by resource_id. The sticker must be cached
    locally (`~/Library/Containers/com.lemon.lvoverseas/.../artistEffect/<id>/`).
    """
    d = _require_draft()
    mat_id, seg_id = _mk_id(), _mk_id()
    support = _add_support_materials(d)
    d["materials"].setdefault("stickers", []).append(
        {
            "id": mat_id,
            "type": "sticker",
            "resource_id": resource_id,
            "category_id": "",
            "category_name": "",
            "name": "",
            "path": "",
            "platform": "",
            "preview_cover_url": "",
            "request_id": "",
            "source_platform": 0,
            "sticker_id": "",
            "unicode": "",
        }
    )

    track = _ensure_track(d, track_name, track_type="sticker")
    start_us = int(start_s * 1_000_000)
    dur_us = int(duration_s * 1_000_000)
    max_render = max((s.get("render_index", 0) for s in track["segments"]), default=0)
    seg = {
        "id": seg_id,
        "material_id": mat_id,
        "source_timerange": {"start": 0, "duration": dur_us},
        "target_timerange": {"start": start_us, "duration": dur_us},
        "render_timerange": {"start": 0, "duration": 0},
        "extra_material_refs": [
            support["speeds"],
            support["sound_channel_mappings"],
            support["placeholder_infos"],
            support["vocal_separations"],
            support["material_colors"],
        ],
        "render_index": max_render + 1,
        "speed": 1.0,
        "volume": 1.0,
        "last_nonzero_volume": 1.0,
        "visible": True,
        "clip": {
            "scale": {"x": scale, "y": scale},
            "rotation": 0.0,
            "transform": {"x": position_x, "y": position_y},
            "flip": {"vertical": False, "horizontal": False},
            "alpha": 1.0,
        },
        "uniform_scale": {"on": True, "value": scale},
        "keyframe_refs": [],
        "common_keyframes": [],
        "enable_lut": True,
        "enable_adjust": True,
        "enable_hsl": False,
        "group_id": "",
        "enable_color_curves": True,
        "enable_hsl_curves": False,
        "track_render_index": 0,
        "hdr_settings": {"intensity": 1.0, "mode": 1, "nits": 1000},
        "enable_color_wheels": True,
    }
    track["segments"].append(seg)
    return {"ok": True, "segment_id": seg_id, "material_id": mat_id, "track": track_name}


@mcp.tool()
def capcut_add_keyframe(
    segment_id: str,
    property: str,
    time_offset_s: float,
    value: float | list[float],
) -> dict:
    """Add a keyframe to a segment.

    property: KFTypePositionX | KFTypePositionY | KFTypeScale | KFTypeRotation |
              KFTypeAlpha
    time_offset_s: seconds relative to segment start (must be 0..duration)
    value: scalar or [x, y] depending on property
    """
    d = _require_draft()
    seg = None
    for t in d["tracks"]:
        for s in t.get("segments", []):
            if s["id"] == segment_id:
                seg = s
                break
        if seg:
            break
    if not seg:
        raise ValueError(f"segment {segment_id} not found")

    dur_us = seg["target_timerange"]["duration"]
    t_us = int(time_offset_s * 1_000_000)
    if t_us < 0 or t_us > dur_us:
        raise ValueError(
            f"time_offset {time_offset_s}s outside segment duration "
            f"({dur_us/1_000_000}s) — CapCut will silently ignore it"
        )

    values = value if isinstance(value, list) else [value]
    kf_id = _mk_id()
    group_id = _mk_id()

    # Find or create the keyframe group for this property
    group = next(
        (g for g in seg.setdefault("common_keyframes", []) if g["property_type"] == property),
        None,
    )
    if group is None:
        group = {
            "id": group_id,
            "property_type": property,
            "keyframe_list": [],
            "material_id": "",
        }
        seg["common_keyframes"].append(group)

    group["keyframe_list"].append({"id": kf_id, "time_offset": t_us, "values": values})
    return {
        "ok": True,
        "keyframe_id": kf_id,
        "property": property,
        "time_offset_s": time_offset_s,
        "values": values,
    }


@mcp.tool()
def capcut_remove_track(track_name: str) -> dict:
    """Remove a track by name + all its segments + orphan materials."""
    d = _require_draft()
    mat_ids = set()
    kept = []
    for t in d["tracks"]:
        if t.get("name") == track_name:
            for s in t.get("segments", []):
                mat_ids.add(s["material_id"])
        else:
            kept.append(t)
    d["tracks"] = kept
    for k, lst in d["materials"].items():
        if isinstance(lst, list):
            d["materials"][k] = [m for m in lst if m.get("id") not in mat_ids]
    return {"ok": True, "removed_materials": len(mat_ids)}


@mcp.tool()
def capcut_remove_segment(segment_id: str) -> dict:
    """Remove a specific segment by id; also orphan its material."""
    d = _require_draft()
    mat_id = None
    for t in d["tracks"]:
        before = len(t.get("segments", []))
        kept = []
        for s in t.get("segments", []):
            if s["id"] == segment_id:
                mat_id = s["material_id"]
            else:
                kept.append(s)
        t["segments"] = kept
        if before != len(t["segments"]) and mat_id:
            for k, lst in d["materials"].items():
                if isinstance(lst, list):
                    d["materials"][k] = [m for m in lst if m.get("id") != mat_id]
            return {"ok": True, "removed_segment": segment_id, "removed_material": mat_id}
    raise ValueError(f"segment {segment_id} not found")


@mcp.tool()
def capcut_status() -> dict:
    """Diagnostic: open-draft path, CapCut.app running?, backup state."""
    return {
        "draft_open": _STATE["draft_path"],
        "backup_taken": _STATE["backup_taken"],
        "capcut_pids": _capcut_running(),
    }


if __name__ == "__main__":
    mcp.run()
