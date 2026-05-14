# capcut-mcp

MCP server for editing CapCut `draft_info.json` directly. Wraps the recipes from
the [news-broll-pipeline](https://github.com/Morfeu333/news-broll-pipeline) repo
as typed tools.

## Why

`pyJianYingDraft.Script_file.load_template + dump()` silently drops sticker /
text / effect tracks
([upstream issue](https://github.com/sun-guannan/VectCutAPI/issues/71)). Anything
beyond plain video segments needs direct JSON editing — which is what this
server exposes.

## Tools

| Tool | Purpose |
|---|---|
| `capcut_open_draft(draft_path)` | Load a draft into memory; returns track summary |
| `capcut_list_tracks()` | List all tracks (name, type, segment count) |
| `capcut_list_segments(track_name?)` | List segments with start/duration/render_index |
| `capcut_add_video(file_path, start_s, track_name, duration_s?)` | Add MP4/MOV segment |
| `capcut_add_sticker(resource_id, start_s, duration_s, track_name?, position_x?, position_y?, scale?)` | Add a CapCut Store sticker by resource_id |
| `capcut_add_keyframe(segment_id, property, time_offset_s, value)` | Add a keyframe (`KFTypePositionX/Y`, `KFTypeScale`, `KFTypeRotation`, `KFTypeAlpha`) |
| `capcut_remove_track(track_name)` | Drop a track + orphan its materials |
| `capcut_remove_segment(segment_id)` | Drop one segment + its material |
| `capcut_kill_app()` | `killall CapCut` (required before save) |
| `capcut_backup(reason?)` | Force-take a `.bak_<reason>_<ts>` copy |
| `capcut_save()` | Write back to disk; refuses if CapCut.app is running; auto-backs-up |
| `capcut_status()` | Diagnostic: draft path, backup state, CapCut.app pids |

## Safety

- Refuses to save while CapCut.app is running (returns an actionable error).
- Takes one automatic backup per session on first save (`.bak_auto_save_<ts>`).
- All edits are in-memory until `capcut_save` is called.
- Coordinate system: position normalized [-1, +1]; **Y inverted** (+1 = top).
- Keyframe `time_offset_s` is relative to the segment start; outside-range raises.

## Install

```bash
cd ~/Projects/tools/capcut-mcp
uv venv
uv pip install "mcp[cli]>=1.2"
```

## Register with mcporter / Claude Code

In `~/.claude/mcp.json` under `mcpServers`:

```json
"capcut": {
  "command": "/Users/lucasautomatrix/Projects/tools/capcut-mcp/.venv/bin/python",
  "args": ["server.py"],
  "cwd": "/Users/lucasautomatrix/Projects/tools/capcut-mcp"
}
```

Then `mcporter verify` should show it healthy.

## Typical session

```
mcporter call capcut.capcut_open_draft --param draft_path=".../draft_info.json"
mcporter call capcut.capcut_list_tracks
mcporter call capcut.capcut_kill_app
mcporter call capcut.capcut_add_video --param file_path=".../broll.mp4" --param start_s=23.5 --param track_name="news_overlay_v8_16"
mcporter call capcut.capcut_save
```
