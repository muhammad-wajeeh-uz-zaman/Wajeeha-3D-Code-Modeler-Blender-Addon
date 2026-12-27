# Wajeeha 3D Code Modeler — Blender Add-on

**Version:** 1.0.2 · **Author:** Wajeeh · **Category:** 3D View

Turn plain **text** or **one-to-four photos** into an editable 3D model, without leaving Blender.

---

## How it works

```
   text description  ─┐
                      ├─►  Dust model (Sandflow) running in LM Studio
   1-4 reference      │     writes a Sand3D Python program
   photos            ─┘
                             │
                             ▼
                 external Python 3.13 (bpy + sand3d)
                 runs the program and builds the mesh
                             │
                             ▼
                 imported into THIS Blender session,
                 parented under one scaled Empty
```

Three pieces take part:

| Piece | Role |
|---|---|
| **This add-on** | UI, prompting, importing the result into Blender |
| **LM Studio** | Hosts the *Dust* model (`dust-research-v1-2b/4b/9b`) and streams the generated code |
| **External Python 3.13** | Has `bpy` + `sand3d` installed; actually builds the geometry. The add-on can install this for you |

> **Licensing note:** the Dust model weights are licensed **CC BY-NC 4.0 (non-commercial)**.

---

## Compatibility

| Blender | Status |
|---|---|
| **3.6.x** | ✅ tested (3.6.9) — panel under **N → "Wajeeha"** tab |
| **2.79** | ✅ tested (Python 3.5) — panel under **T (Tool Shelf) → "Wajeeha"** tab |

The same single `.py` file serves both. It detects `bpy.app.version` at load time and switches region type, property registration, object linking and selection handling accordingly. No separate builds are needed.

---

## Installation

1. In Blender: **Edit → Preferences → Add-ons → Install…** (Blender 2.7x: **File → User Preferences → Add-ons → Install from File…**)
2. Select `wajeeha_3d_code_modeler.py`
3. Tick the box next to **Wajeeha 3D Code Modeler** to enable it
4. Press **N** in the 3D viewport and open the **Wajeeha** tab

---

## Quick start

### 1. Set up the connection (one time)

Open **Connection & Python** in the panel (or *Edit → Preferences → Add-ons → Wajeeha 3D Code Modeler*):

**a) LM Studio**
- Start LM Studio → **Developer** tab → **Start Server**
- URL defaults to `http://localhost:1234/v1` (change it if needed)
- API key defaults to `lm-studio` — only matters if LM Studio auth is on
- Press **Refresh models** to fill in the 2B / 4B / 9B model names automatically

**b) Python runtime**
- Press **Detect** to search PATH, the `py` launcher and the usual install folders for Python **3.13**
- Press **Check runtime** to verify it has `bpy` and `sand3d`
- Missing? Press **Install runtime** — it creates a private virtual environment and pip-installs everything (**~400 MB** download)

### 2. Describe what you want

Switch **Input** to **Text** and fill in:
- **What is it?** — e.g. *"A desk lamp for lighting a workspace."*
- **Looks like** — shapes, parts, proportions, materials
- Press **Example** to autofill one of six built-in examples

…or switch to **Image** and add 1–4 pictures (see [Image input types](#image-input-types)).

### 3. Tune and generate

- **Dust model:** `2B` (fastest) · `4B` (balanced) · `9B` (best quality, slowest on CPU)
- **Style:** `Parts (objects)` — one function per part, or `Flat (CAD solid)` — built like a CAD feature tree
- **Size:** `AUTO` (model decides), `LARGEST` (largest side in mm), or `BBOX` (W × D × H in mm)
- Press **Generate 3D model**

A progress bar and a live log appear; press **Stop** at any time. The generated program streams into a **Text block**, so you can watch the code being written.

### 4. Edit and rebuild (optional)

- Open the program in a **Text Editor** area
- Change numbers, add parts, fix anything
- Press **Build from Text** to rebuild without contacting the model again

---

## Screenshots

> **Note:** both models below were created with the **2B model, Q4 quantization** (`dust-research-v1-2b`).

### Blender 2.7

**Prompting** — *"A Bed"* → *"A wooden bed with red bedsheets and white pillows."*

![Blender 2.7 – prompting](Screenshots/B27%20Prompting.png)

**Output** — the finished bed, imported as `WJ_a-bed`.

![Blender 2.7 – output](Screenshots/B27%20Output.png)

### Blender 3.6

**Prompting** — *"Wooden Chair and Desk"* → *"A wooden chair and desk."* (mid-generation, 1235 tokens streamed)

![Blender 3.6 – prompting](Screenshots/B%20369%20Prompting.png)

**Output** — the chair and desk, imported as `WJ_woodden-chair-and-desk`.

![Blender 3.6 – output](Screenshots/B%20369%20Output.png)

---

## Panel reference

### Top section
| Control | What it does |
|---|---|
| **Stop** (while running) | Cancels the current job; progress bar and status below |
| **Input: Text / Image** | Switches between the two input modes |
| **What is it? / Looks like** | Prompt fields (Text mode) |
| **Example** | Fills the fields with a random built-in example |
| **Add images / Clear** | File browser for up to 4 images; slots show thumbnails labelled `1-4` or `A-D` |
| **Dust model: 2B / 4B / 9B** | Which model size to use |
| **Style: Parts / Flat** | Output structure of the generated program |
| **Declare moving joints** | Adds `"joints":true` to the header |
| **Size** | `AUTO` / `LARGEST` / `BBOX` and its dimensions |
| **Generate 3D model** | Runs the whole pipeline |
| **Program** | Pick which Text block holds the program, then **Build from Text** |

### Import options
| Control | Default | Notes |
|---|---|---|
| **Import scale** | `0.001` | Sand3D works in millimetres; `0.001` gives metres |
| **Place at 3D cursor** | on | Otherwise the model goes to the world origin |
| **Offset so assets don't overlap** | on | Places new assets to the right of existing ones |
| **Own collection** | on | Puts the result in its own `WJ …` collection (shown in Blender 3.x) |
| **Rebuild replaces previous result** | on | Removes objects created by the previous run of the same program |
| **Import via** | `Auto` | `GLB` if available (keeps materials) → `OBJ` → `STL` |

### Connection & Python
Python path with **Detect / Check runtime / Install runtime**, LM Studio URL and key with **Refresh models**, the three model names, **prompt mode** (`chat` applies the model's own chat template; `raw` sends exact ChatML to `/v1/completions`, text only), and the generation limits: temperature, max tokens, LM Studio timeout, build timeout, header version, work folder + **Open work folder**.

### Log
The last few lines of activity, plus **Log to Text editor**, which copies the full log into a Text block named `Wajeeha Log`.

---

## Image input types

| Type | Images | What to supply |
|---|---|---|
| **One photo** | 1 | One object, whole in frame, clean background |
| **Photos around the object** | 1–4 | Shots from different sides, like a turntable. Any lighting; no need to state the angles |
| **Reference sheet / concept art** | 1 | A turnaround or orthographic sheet with several views on **one** image (longest side ≈ 768 px) |
| **Four views of a mesh (A–D)** | 1–4 | Square 512×512 views on a plain light background, **in order A–D**: A 45/+35.26, B 225/+35.26, C 135/−35.26, D 315/−35.26 (azimuth from +x toward +y, z up) |
| **CAD part — four views** | exactly 4 | Same A–D ordering; output style becomes *Flat* (one CAD-style solid) |

Images are prepared automatically: white background, ≤ 512×512 px, sides rounded to multiples of 32, saved as PNG. No Pillow required — Blender's own image tools are used.

---

## Where files go

Everything is written under the **work folder**, default `~/Wajeeha3D_Blender`:

```
~/Wajeeha3D_Blender/
├── registration_error.txt          ← written only if registration fails
├── runtime/
│   ├── wajeeha_runner.py           ← the worker script run by the external Python
│   └── venv/                       ← created by "Install runtime"
└── 20261227-193000_a-desk-lamp/    ← one folder per job (timestamp_slug)
    ├── input_1.png …               ← prepared images (image mode)
    ├── program.py                  ← the generated Sand3D program
    └── model.glb / .obj / .stl     ← the built result
```

Each imported result is parented under an **Empty** named `WJ_<slug>` carrying custom properties: `wj_text`, `wj_title`, `wj_dims_mm`, `wj_half_x`, `wj_source`.

---

## Operators (for scripting / search)

| `bpy.ops.…` | Label |
|---|---|
| `wajeeha.generate` | Generate 3D model |
| `wajeeha.build_text` | Build from Text |
| `wajeeha.stop` | Stop |
| `wajeeha.detect_python` | Detect |
| `wajeeha.check_runtime` | Check runtime |
| `wajeeha.install_runtime` | Install runtime |
| `wajeeha.refresh_models` | Refresh models |
| `wajeeha.add_images` / `wajeeha.clear_images` | Add images / Clear |
| `wajeeha.example` | Example |
| `wajeeha.dump_log` | Log to Text editor |
| `wajeeha.open_work_dir` | Open work folder |

Scene settings live on `bpy.context.scene.wajeeha`; add-on settings on the add-on's preferences.

---

## Troubleshooting

### The panel doesn't appear after pressing N
1. **Restart Blender** after installing or replacing the file — a stale "enabled" entry from an older copy can leave Preferences ticked while nothing is registered.
2. Check the right tab: **Wajeeha** in the **N**-panel (Blender 3.x) or in the **T** Tool Shelf (Blender 2.7x).
3. Look for registration problems. The add-on writes them to
   `~/Wajeeha3D_Blender/registration_error.txt` **and** prints them to the system console, so you don't have to hunt for the console. The panel itself also shows a short summary if registration partially failed.
4. Make sure you are in a **3D View** editor — the panel only exists there.

> **Root cause of the classic "ticked but invisible" symptom:** recent Blender releases refuse to enable any add-on whose `bl_info["blender"]` is below `(2, 80, 0)`. They return *before* calling `register()`, yet still mark the add-on as enabled. This file handles that automatically — see [Compatibility](#compatibility).

### "Can't reach LM Studio"
Open LM Studio → **Developer** tab → **Start Server**, and check the URL (`http://localhost:1234/v1` by default). Press **Refresh models** once it is up.

### "LM Studio says this model cannot take images"
Put the mmproj file (`mmproj-Q8_0.gguf`) in the **same folder** as the model's `.gguf` and reload it until the vision badge shows.

### "No Python selected" / runtime check fails
Press **Detect**, or type the path to a 64-bit **Python 3.13** manually, then **Check runtime**. If `bpy`/`sand3d` are missing, press **Install runtime** (~400 MB). The build always runs in this *external* Python — it is unrelated to the Python Blender itself is running.

### "Building took longer than …"
Raise **Build timeout** in *Connection & Python*, or try the `2B` model — the `9B` model is considerably slower on CPU.

### Import failed
The generated files always remain in the job folder — the error message names it. Try forcing **Import via** to `OBJ` or `STL` instead of `Auto`.

### Generated code has a syntax error
The program was already saved to a Text block. Fix the reported line and press **Build from Text**.

### Nothing happens, or the log is empty
Press **Log to Text editor** to copy the full log into a Text block named `Wajeeha Log`.

---

## Package contents

```
wajeeha_3d_code_modeler.zip
├── wajeeha_3d_code_modeler.py   ← the add-on (Blender 2.7x / 3.x)
├── Readme.md                    ← this file
└── Screenshots/
    ├── B27 Prompting.png        ← Blender 2.7 – prompting
    ├── B27 Output.png           ← Blender 2.7 – output
    ├── B 369 Prompting.png      ← Blender 3.6 – prompting
    └── B 369 Output.png         ← Blender 3.6 – output
```

Install the `.py` via *Preferences → Add-ons → Install…*.
