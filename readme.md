# Blender Krita Link Plugin

Live bridge between **Krita** and **Blender** over Python shared memory, with direct `.kra` loading and pixel-art-friendly UV tools.

Forked from [heisenshark/blender-krita-link-plugin](https://github.com/heisenshark/blender-krita-link-plugin) and adapted for Windows + Blender 5.3+ + Krita 5.3+.

## Features

- **Live Krita → Blender pixel streaming:** One frame in flight with latest-frame-wins coalescing (`crc32` change detection), fast stroke/undo/redo/transform sync (`doc.waitForDone()`), and a 1s safety-net poll for filters and fills.
- **Direct `.kra` workflow:**
  - Open `.kra` files directly in Blender via **Open Krita (.kra)** (extracts `mergedimage.png` into a packed datablock, with portable `kra_relpath` fallback).
  - Auto-links an open Krita document when its file path and dimensions match a `.kra` image in Blender.
  - Auto-reloads `.kra` images when saved on disk while unlinked, and automatically repacks dirty live-edited images when saving the `.blend` (`save_pre`).
- **Pure-Python UV tools (no C++ build required):**
  - Transfers UV layouts from Blender (all faces in Object Mode, selected or all faces in Edit Mode) via compact NumPy binary payloads and renders per-document cached `QPainterPath` overlays in Krita (supports canvas mirroring and optional **Crisp UVs** pixel-art mode).
  - **Select** converts selected UV faces in Blender Edit Mode directly into a Krita pixel selection in pure Python.
  - **Save UV** bakes the UV overlay into a new Krita paint layer.
- **Multi-editor Blender panel & persistent prefs:** **Krita Link** panel in the Image Editor, 3D Viewport, and Shader Editor, with `AddonPreferences` for port, sync interval, and log level.
- **Krita conveniences:** Auto-connect with retry, single-layer/group linking (`[Doc]` / `[Layer: ...]` badges), non-blocking socket requests, and keyboard shortcuts (`UV visibility toggle`, `Send Image to blender`, `UVs refresh`).

![panel](panel.png)

## Installation

### Windows (Recommended)

Close Blender and Krita, clone this repository, and run the installer from PowerShell:

```powershell
.\install.ps1
```

- Creates Windows directory junctions from Blender's `scripts\addons\BlenderKritaLink` and Krita's `pykrita\KritaBlenderLink` into your cloned repo (backing up any existing non-junction folders first).
- Copies `KritaBlenderLink.desktop` and `KritaBlenderLink.action` into Krita's AppData folders.
- Enables both plugins automatically (`-BlenderVersion <X.Y>` targets a specific Blender version; `-SkipEnable` skips auto-enabling).

### Manual Installation (Other Platforms)

1. **Blender:** Copy `BlenderKritaLink/` into your Blender user `scripts/addons/` directory, then enable **Blender Krita link** in `Edit > Preferences > Add-ons`.
2. **Krita:** Copy `KritaBlenderLink/` and `KritaBlenderLink.desktop` into Krita's `pykrita/` resource directory and `KritaBlenderLink/actions/KritaBlenderLink.action` into `actions/`. Enable **KritaBlenderLink** under `Settings > Configure Krita > Python Plugin Manager`, restart Krita, and enable `Settings > Dockers > Blender Krita Link`.

## Usage

### `.kra` Live Painting Workflow

1. In Blender's **Krita Link** panel (Image Editor, 3D Viewport, or Shader Editor) or `Image > Open Krita (.kra)...`, open your `.kra` texture and assign it to your material.
2. Open the same `.kra` file in Krita. With **Auto-connect** enabled, Krita connects automatically and auto-links the matching `.kra` document (or right-click any image in the list to link a specific document or layer/group).
3. Ensure **Sending on Draw** is checked in Krita — strokes, fills, layer toggles, and undo/redo stream live into Blender's viewport.
4. Save the `.blend` anytime (unsaved live edits are repacked automatically), and export your final PNG/TGA from Krita when ready for your engine.

### UV Overlay & Selection

- **Refresh:** Pulls the UV map from the active/selected mesh in Blender (Object Mode shows all faces; Edit Mode tracks selected faces).
- **Select:** Converts currently selected UV faces in Blender Edit Mode into a Krita selection.
- **Show / Crisp UVs / Color / Stroke / Save UV:** Toggle overlay visibility, switch between crisp pixel-art lines and antialiased lines, adjust color (click to pick, scroll wheel for brightness) and stroke width, or bake UVs to a `UV_layer`.

## Credits

- Upstream plugin: [heisenshark/blender-krita-link-plugin](https://github.com/heisenshark/blender-krita-link-plugin)
- Canvas overlay reference: [AkiR on Krita Artists](https://krita-artists.org/t/canvas-render-how-to/31540)
- Inspiration: Pribambase, Blender, and Krita
