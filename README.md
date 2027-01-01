<p align="center"><img src="static/icon.svg" alt="OpenNesting" width="96"></p>

# OpenNesting

[繁體中文](README.zh-TW.md) | [简体中文](README.zh-CN.md) | **English** | [日本語](README.ja.md)

2D nesting for flat parts on round plates and rectangular sheets. Give it DXF outlines and quantities, and it returns the layout of every plate and how many of each part went where.

It was built for loading graphite parts into a purification furnace, and suits any job that packs flat parts onto a round plate, with or without a centre hole, or cuts them from a rectangular sheet.

## Features

- **Round plates and rectangular sheets.** Switch under Conditions; each keeps its own spacing and edge distance.
- **Nesting engine.** A raster proposes where a part can go; exact geometry then settles it against its neighbours, so the gap you set is the gap you get.
- **Search per plate.** Every plate is laid out with many strategies (part order, placement rule, which parts may rotate freely) and the best one is kept.
- **Three solutions per run**, compared side by side: `algo_search` (search), `ai_guided` (the same search, following your instruction) and `algo_quick` (one greedy pass).
- **Parts inside holes.** Small parts can be placed in the holes of large ones.
- **Mirrored pieces and extra clearance.** Set how many of a part's pieces are nested mirrored (turned over), and a larger distance between that part and all others.
- **Zones.** Counts per part for the centre zone and the three outer zones A, B and C of a round plate.
- **Export.** DXF and SVG layouts, a CSV list, and a PDF report with every plate.
- **Web page and Windows desktop app**, in Traditional and Simplified Chinese, English and Japanese.
- **Local by default.** Drawings stay on your machine. The optional AI step is sent part numbers, sizes, quantities and a word for each shape, never a drawing.

## Quick start

Requires Python 3.10 or later and [uv](https://docs.astral.sh/uv/).

```sh
git clone https://github.com/zhichen-v/OpenNesting
cd OpenNesting
uv venv
uv pip install -r requirements.txt
uv run python app.py
```

Open http://localhost:8000. Only this machine can reach it.

To share it on your local network:

```sh
uv run python app.py --host 0.0.0.0
```

There is no login: each browser is its own user, told apart by an anonymous cookie. Do not expose the server to the internet.

### Desktop app (Windows)

Download `OpenNesting-<version>-setup.exe` from the [latest release](https://github.com/zhichen-v/OpenNesting/releases/latest) and run it. It asks for a folder, can add a desktop shortcut, and needs no administrator. To use it without installing, take `OpenNesting-<version>-win64.zip` instead, unzip it and run `OpenNesting.exe`. New versions are published there; to update, run the new installer or replace the folder (your data is kept elsewhere, see below).

To run it from source instead:

```sh
uv pip install -r requirements-desktop.txt
uv run python desktop.py
```

To build a standalone folder with `OpenNesting.exe` in `dist/OpenNesting/`, the zip, and (with [Inno Setup 6](https://jrsoftware.org/isinfo.php) installed) the installer:

```sh
uv run pyinstaller OpenNesting.spec --noconfirm
```

It needs WebView2, which ships with Windows 11. Data is kept in `%LOCALAPPDATA%\OpenNesting`; uninstalling leaves it there.

### Instructions in plain words (optional)

Write what you want under Conditions, for example "A-102 first, the rings not in the centre, the long bars must not be rotated, A-102 and A-103 together". Pop out moves the instruction next to the part list, where clicking a part writes its number. `ai_guided` has the TypeSafe Jev decision model, through OpenRouter, turn it into rules that every strategy of the search keeps to: which parts go first or last, how they may rotate, which zone of the plate they go in (centre, rim, sector A/B/C, a half), which parts are kept together or on different plates, how many go at the centre or on one plate at most, whether other parts may go inside a part's holes, how many pieces are mirrored, how far a part stays from the others. The Data page lists each rule, whether it was kept, and how many plates it cost. What is unclear or cannot be done is left out and the job is nested all the same. The model sees part numbers, sizes and a word for each shape, never a drawing. Put your key in a `.env` file in the project root:

```
OPENROUTER_API_KEY=sk-or-...
```

In the desktop app, enter the key under Conditions instead; Check asks Jev one tiny question to see that it works. Without a key the two built-in solutions still run.

## Usage

1. Upload a DXF file, or a whole folder, which becomes a group.
2. Click a part in the group to set its quantity, how many go at the centre, how many are mirrored, and its clearance. A field is saved when you leave it.
3. Set the plate (round or rectangular), the gaps and the solutions under Conditions. These are the default for every group; the same button on a group's row gives that group conditions and an instruction of its own.
4. Run the group.
5. Read the result: the layout of each plate (scroll to zoom, drag to move), and the data page that compares the solutions.
6. Download DXF, SVG, CSV or PDF of the solution you have selected. The PDF of `ai_guided` includes your instruction and what became of it.

Parts can be dragged between groups, or copied with Ctrl+C and Ctrl+V.

## DXF rules

- Layer `1` holds the cutting outline. Nesting looks only at this layer.
- Layer `2` holds detail lines, used for display and export.
- Small breaks in an outline are closed automatically, with a notice. An outline that cannot be closed is replaced by its convex hull.
- In an exported layout every mirrored piece carries the text `MIRROR`, on layer `Mirror`.

## Default conditions

| Setting | Default | Meaning |
|---|---|---|
| Plate diameter | 1308 mm | |
| Centre hole | 52 mm | |
| Part gap | 14 mm | Least distance between two parts; a part's own clearance counts where it is larger |
| Edge gap | 14 mm | Least distance from a part to the rim or the centre hole |
| Centre zone radius | 250 mm | Parts marked Core go here first |
| Parts inside holes | On | |
| Resolution | 2 mm/px | The raster only proposes positions |

A rectangular sheet starts from 2440 × 1220 mm with a part gap of 5 mm and an edge gap of 10 mm. It has no centre hole and no centre zone.

Utilization is part area divided by the square of the plate diameter, or by the area of a rectangular sheet.

## How it works

1. **Place.** Each part, grown by the gap, is turned into a raster. One image correlation per angle gives its overlap with what is already on the plate at every position: zero means it fits, and the values nearby tell how much of its outline would touch a neighbour or the rim.
2. **Settle.** The part is then released as a rigid body with its exact outline. It sinks, slides along whatever it meets and stops when contact holds it. Parts marked as free also turn.
3. **Search.** A greedy layout depends heavily on part order, so each plate is laid out with many strategies in parallel, and the one that leaves the least behind is kept.
4. **Verify.** Every result is checked again with exact geometry for gaps and plate bounds.

Solutions are ranked by parts left unplaced, then number of plates, then free room on the last plate.

## Limitations

- The plate is a disc, with or without a centre hole, or a rectangle. A plate of any other shape cannot be used yet.
- Arc segments of an LWPOLYLINE are treated as straight chords.
- A search over a large job takes minutes, not seconds.

## Project layout

| Path | What it is |
|---|---|
| `app.py` | Web server and API |
| `desktop.py`, `OpenNesting.spec`, `installer/` | Windows desktop app, its packaging and its installer |
| `opennesting/` | The engine (`nesting`), DXF reading and writing (`dxf`), groups (`jobs`), AI decisions (`ai`), PDF report (`pdf`) |
| `static/` | The single-page front end |
| `test_nesting.py` | Self-check on a generated job; run it after changing the engine |

## License

OpenNesting is dual-licensed:

- **[AGPL-3.0](LICENSE)**: free to use, change and share, also inside a company. If you distribute it, or offer a changed version as a network service, you must publish the complete source code under the same license.
- **Commercial license**: for putting it into a closed-source product or service without publishing your source code. [Open an issue](https://github.com/zhichen-v/OpenNesting/issues) to ask for one.

Copyright © 2026 zhichen-v
