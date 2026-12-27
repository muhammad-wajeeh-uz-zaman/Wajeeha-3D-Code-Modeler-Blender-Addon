# -*- coding: utf-8 -*-
# Wajeeha 3D Code Modeler Addon for Blender
#
# Text or image  ->  Sandflow "Dust" (running in LM Studio) writes a Sand3D Python program
#                ->  an external Python 3.13 (bpy + sand3d) builds it
#                ->  the result is imported into THIS Blender session, parented under one scaled Empty.
#
# Written to run on Blender 2.7x (Python 3.5) up to current releases:
#   * no f-strings, no variable annotations, no Python>=3.6-only stdlib arguments
#   * UI region / property registration / object linking differ between 2.7x and 2.8+ and are handled below
#
# Dust model weights are licensed CC BY-NC 4.0 (non-commercial).

bl_info = {
    "name": "Wajeeha 3D Code Modeler",
    "author": "Wajeeha",
    "version": (1, 0, 2),
    "blender": (2, 70, 0),
    "location": "3D View > Sidebar (N) > Wajeeha tab (Blender 2.8+)  |  Tool Shelf (T) > Wajeeha tab (Blender 2.7x)",
    "description": "Text or image to editable 3D model: Dust (LM Studio) writes Sand3D code, external Python builds it, "
                   "result is imported here",
    "warning": "Needs LM Studio and an external Python 3.13 with bpy + sand3d (the add-on can install it)",
    "category": "3D View",
}

import ast
import base64
import json
import os
import queue
import re
import shutil
import subprocess
import tempfile
import textwrap
import threading
import time
import urllib.error
import urllib.request

import bpy
from bpy.props import (BoolProperty, CollectionProperty, EnumProperty, FloatProperty, IntProperty,
                       PointerProperty, StringProperty)

BV = bpy.app.version
IS28 = BV >= (2, 80, 0)

if IS28:
    # Blender 2.80+ silently refuses to enable an add-on that still declares
    # pre-2.80 support (addon_utils.enable(): "Fail when add-on is too old"),
    # returning None before register() is ever called - so the add-on looks
    # enabled in the Preferences but no panel ever shows up.  Raising the
    # declared minimum here, at run time, fixes that for 2.8x / 3.x.
    #
    # It must NOT be changed in the literal dict above: Blender's add-on list
    # parses bl_info with ast.literal_eval, so the literal has to stay a
    # literal.  Blender 2.7x never takes this branch (IS28 is False), so its
    # bl_info["blender"] stays (2, 70, 0) exactly as before.
    bl_info["blender"] = (2, 80, 0)

BPY_SPEC = "bpy==5.2.5"
SAND3D_ZIP = "sand3d @ https://github.com/Sandflow-ai/sand3d/archive/refs/tags/v1.7.0.zip"
SAND3D_GIT = "sand3d @ git+https://github.com/Sandflow-ai/sand3d@v1.7.0"
REQUIRED_PY = (3, 13)
SYSTEM_PROMPT = "You are a Sandflow 3D model."
TAG = "@@WJ@@ "
NOWIN = 0x08000000 if os.name == "nt" else 0

RUNNER_SOURCE = '# Wajeeha 3D Code Modeler - external runner.  Executed by Python 3.13 that has bpy + sand3d.\n# Progress is reported as lines starting with  @@WJ@@ <json>\nimport argparse\nimport ast\nimport json\nimport os\nimport sys\nimport time\nimport traceback\n\nTAG = "@@WJ@@ "\n\n\ndef emit(event, **data):\n    data["event"] = event\n    sys.stdout.write(TAG + json.dumps(data) + "\\n")\n    sys.stdout.flush()\n\n\ndef do_check():\n    info = {"python": sys.version.split()[0], "bpy": None, "sand3d": None, "error": None}\n    try:\n        import bpy\n        info["bpy"] = bpy.app.version_string\n    except Exception as exc:\n        info["error"] = "bpy: %s" % exc\n    try:\n        import sand3d\n        try:\n            from importlib.metadata import version\n            info["sand3d"] = version("sand3d")\n        except Exception:\n            info["sand3d"] = getattr(sand3d, "__version__", "installed")\n    except Exception as exc:\n        info["error"] = ((info["error"] + "; ") if info["error"] else "") + "sand3d: %s" % exc\n    emit("check", **info)\n    return 0 if (info["bpy"] and info["sand3d"]) else 2\n\n\ndef prepare_program(program):\n    """Logic from the Dust model card: in \'parts\' form, call the first function."""\n    tree = ast.parse(program)\n    defs = [n.name for n in tree.body if isinstance(n, ast.FunctionDef)]\n    builds = any(\n        isinstance(x, ast.Call)\n        for n in tree.body\n        if not isinstance(n, (ast.FunctionDef, ast.Import, ast.ImportFrom))\n        for x in ast.walk(n)\n    )\n    if defs and not builds:\n        program += "\\n\\n%s()\\n" % defs[0]\n    return program\n\n\ndef meshes(bpy):\n    return [o for o in bpy.data.objects if o.type == "MESH"]\n\n\ndef bounds(bpy):\n    from mathutils import Vector\n    bpy.context.view_layer.update()\n    lo, hi, n = Vector((1e18,) * 3), Vector((-1e18,) * 3), 0\n    for o in meshes(bpy):\n        for c in o.bound_box:\n            w = o.matrix_world @ Vector(c)\n            for i in range(3):\n                lo[i] = min(lo[i], w[i])\n                hi[i] = max(hi[i], w[i])\n            n += 1\n    return (lo, hi) if n else None\n\n\ndef main():\n    ap = argparse.ArgumentParser()\n    ap.add_argument("--check", action="store_true")\n    ap.add_argument("--program")\n    ap.add_argument("--outdir")\n    ap.add_argument("--stem", default="asset")\n    args = ap.parse_args()\n    if args.check:\n        return do_check()\n\n    os.makedirs(args.outdir, exist_ok=True)\n    emit("progress", message="Loading Blender engine...", fraction=0.55)\n    import bpy\n\n    program = open(args.program, "r", encoding="utf-8").read()\n    try:\n        program = prepare_program(program)\n    except SyntaxError as exc:\n        emit("error", message="The generated program has a syntax error: %s (line %s)" % (exc.msg, exc.lineno))\n        return 3\n\n    bpy.ops.wm.read_factory_settings(use_empty=True)\n    emit("progress", message="Running the Sand3D program...", fraction=0.65)\n    t0 = time.time()\n    try:\n        exec(compile(program, "<dust-program>", "exec"), {})\n    except BaseException:\n        emit("error", message="The program crashed while building the model.", traceback=traceback.format_exc(limit=8))\n        return 4\n    emit("log", message="Program executed in %.2fs" % (time.time() - t0))\n\n    b = bounds(bpy)\n    if b is None:\n        emit("error", message="The program ran but produced no 3D geometry.")\n        return 5\n    lo, hi = b\n    dims = [round(hi[i] - lo[i], 3) for i in range(3)]\n    verts = sum(len(o.data.vertices) for o in meshes(bpy))\n    faces = sum(len(o.data.polygons) for o in meshes(bpy))\n\n    emit("progress", message="Exporting GLB, OBJ and STL...", fraction=0.8)\n    files = {}\n    try:\n        p = os.path.join(args.outdir, args.stem + ".glb")\n        bpy.ops.export_scene.gltf(filepath=p)\n        files["glb"] = p\n        p = os.path.join(args.outdir, args.stem + ".obj")\n        bpy.ops.wm.obj_export(filepath=p)\n        files["obj"] = p\n        p = os.path.join(args.outdir, args.stem + ".stl")\n        bpy.ops.wm.stl_export(filepath=p)\n        files["stl"] = p\n    except BaseException:\n        emit("error", message="Export failed.", traceback=traceback.format_exc(limit=6))\n        return 6\n    emit("done", files=files, dims=dims, vertices=verts, faces=faces, objects=len(meshes(bpy)))\n    return 0\n\n\nif __name__ == "__main__":\n    try:\n        sys.exit(main())\n    except SystemExit:\n        raise\n    except BaseException:\n        emit("error", message="Unexpected runner failure.", traceback=traceback.format_exc(limit=8))\n        sys.exit(1)\n'

IMAGE_TYPES = {
    "photo": ("One photo", 1, 1, "One object, whole in frame, clean background."),
    "photos": ("Photos around the object (1-4)", 1, 4,
               "Shots from different sides like on a turntable. Any lighting; no need to say the angles."),
    "sheet": ("Reference sheet / concept art", 1, 1,
              "A turnaround or orthographic sheet with several views on ONE image (longest side about 768 px)."),
    "views": ("Four views of a mesh (A-D)", 1, 4,
              "Square 512x512 views on a plain light background, IN ORDER A-D: A 45/+35.26, B 225/+35.26, "
              "C 135/-35.26, D 315/-35.26 (azimuth from +x toward +y, z up). Four views work best."),
    "cad": ("CAD part - four views", 4, 4,
            "Exactly four views in order A-D. Output style becomes Flat (one CAD-style solid)."),
}

EXAMPLES = [
    ("A wooden treasure chest.",
     "A rectangular chest with a rounded arched lid, iron corner brackets, two horizontal iron bands and a brass lock plate on the front.", "parts"),
    ("A desk lamp for lighting a workspace.",
     "A round weighted base, a thin two-segment arm and a cone-shaped shade at the end.", "parts"),
    ("A potted houseplant.",
     "A terracotta pot on a saucer with soil and five broad, oval green leaves on thin stems.", "parts"),
    ("A spur gear for transmitting rotation between shafts.",
     "A flat round gear with 24 teeth, a central bore with a keyway and four round lightening holes.", "flat"),
    ("A red street fire hydrant.",
     "A short cylindrical barrel on a wide base, a domed cap with a bolt on top and two side outlet nozzles with caps.", "parts"),
    ("A medieval stone watchtower.",
     "A tall round tower with a crenellated top, a pointed wooden door, narrow arrow-slit windows and a conical roof.", "parts"),
]


# =====================================================================================================
#  Version-compat helpers
# =====================================================================================================
def with_props(**props):
    """Attach bpy.props to a class: annotations on 2.8+, plain class attributes on 2.7x."""
    def deco(cls):
        if IS28:
            ann = dict(getattr(cls, "__dict__", {}).get("__annotations__", {}))
            ann.update(props)
            cls.__annotations__ = ann
        else:
            for k, v in props.items():
                setattr(cls, k, v)
        return cls
    return deco


def icon(*names):
    """First icon name that exists in this Blender version (icon names changed between 2.7x and 2.8+)."""
    try:
        have = bpy.types.UILayout.bl_rna.functions["label"].parameters["icon"].enum_items.keys()
    except Exception:
        have = ()
    for n in names:
        if n in have:
            return n
    return "NONE"


def get_prefs():
    ctx = bpy.context
    root = ctx.preferences if hasattr(ctx, "preferences") else ctx.user_preferences
    return root.addons[__name__].preferences


def get_cursor(scene):
    c = getattr(scene, "cursor", None)
    return c.location.copy() if c is not None else scene.cursor_location.copy()


def link_object(context, ob):
    if IS28:
        col = getattr(context, "collection", None) or context.scene.collection
        col.objects.link(ob)
    else:
        context.scene.objects.link(ob)


def select_only(context, ob):
    try:
        bpy.ops.object.select_all(action='DESELECT')
    except Exception:
        pass
    if IS28:
        ob.select_set(True)
        context.view_layer.objects.active = ob
    else:
        ob.select = True
        context.scene.objects.active = ob


def redraw_all(context):
    try:
        for win in context.window_manager.windows:
            for area in win.screen.areas:
                area.tag_redraw()
    except Exception:
        pass


def clean_env():
    env = dict(os.environ)
    for k in list(env):
        if k in ("PYTHONHOME", "PYTHONPATH", "PYTHONSTARTUP") or k.startswith("_MEI") or k.startswith("_PYI"):
            env.pop(k, None)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    env["PIP_DISABLE_PIP_VERSION_CHECK"] = "1"
    return env


# =====================================================================================================
#  Shared state between the UI thread and the worker thread
# =====================================================================================================
class _State(object):
    def __init__(self):
        self.busy = False
        self.title = ""
        self.status = "Ready."
        self.fraction = 0.0
        self.log = []
        self.q = queue.Queue()
        self.cancel = threading.Event()
        self.proc = None
        self.models = []
        self.py_status = "Not checked yet - press 'Check runtime'."
        self.py_ok = None
        self.code_buf = []
        self.text_name = ""
        self.tokens = 0
        self.t0 = 0.0
        self.last_flush = 0.0

    def reset(self, title):
        self.busy = True
        self.title = title
        self.status = "Starting..."
        self.fraction = 0.0
        self.q = queue.Queue()
        self.cancel = threading.Event()
        self.proc = None
        self.code_buf = []
        self.tokens = 0
        self.t0 = time.time()
        self.last_flush = 0.0


STATE = _State()


def post(kind, *args):
    STATE.q.put((kind,) + args)


def log(line):
    post("log", line)


class WJError(Exception):
    def __init__(self, message, detail=""):
        Exception.__init__(self, message)
        self.detail = detail


# =====================================================================================================
#  Prompt building (exactly as on the Dust model card)
# =====================================================================================================
def _num(v):
    v = float(v)
    return "%d" % v if v == int(v) else ("%.3f" % v).rstrip("0").rstrip(".")


def build_header(form, joints, version, bbox=None, largest=None):
    """One-line JSON header: keys in this exact order, no spaces, integers without a decimal point."""
    parts = ['"task":"generate"', '"lang":"sand3d"', '"version":%s' % json.dumps(version),
             '"form":%s' % json.dumps(form), '"joints":%s' % ("true" if joints else "false")]
    if bbox:
        parts.append('"bbox":{"min":[%s],"max":[%s]}' % (",".join(_num(x) for x in bbox[0]),
                                                           ",".join(_num(x) for x in bbox[1])))
    elif largest:
        parts.append('"largest_dimension":%s' % _num(largest))
    return "{" + ",".join(parts) + "}"


def build_text(what, look):
    return "\n\n".join(p.strip() for p in (what, look) if p and p.strip())


def clean_program(text):
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S)
    if "</think>" in text:
        text = text.split("</think>", 1)[1]
    text = text.replace("<|im_end|>", "").replace("<|endoftext|>", "")
    m = re.search(r"```(?:python|py)?[ \t]*\n(.*?)(?:```|\Z)", text, flags=re.S)
    if m:
        text = m.group(1)
    return text.strip() + "\n"


def slugify(text, n=32):
    s = re.sub(r"[^A-Za-z0-9]+", "-", (text or "").strip().lower()).strip("-")
    return s[:n].strip("-") or "model"


# =====================================================================================================
#  LM Studio client (urllib only - Blender's Python has no 'requests')
# =====================================================================================================
def lm_base(url):
    url = (url or "").strip().rstrip("/") or "http://localhost:1234"
    if not re.match(r"^https?://", url):
        url = "http://" + url
    if not url.endswith("/v1"):
        url += "/v1"
    return url


def _headers(key):
    h = {"Content-Type": "application/json"}
    if key:
        h["Authorization"] = "Bearer " + key
    return h


def _offline(base):
    return ("Can't reach LM Studio at %s.\nOpen LM Studio > Developer tab > Start Server, and check the URL." % base)


def lm_get_json(url, key, timeout=6):
    req = urllib.request.Request(url, headers=_headers(key))
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def lm_list_models(base_url, key):
    base = lm_base(base_url)
    try:
        data = lm_get_json(base + "/models", key)
    except urllib.error.URLError:
        raise WJError(_offline(base))
    ids = [m.get("id", "") for m in data.get("data", [])]
    return [i for i in ids if i and "embed" not in i.lower()]


def lm_model_types(base_url, key):
    try:
        data = lm_get_json(lm_base(base_url)[:-3] + "/api/v0/models", key)
        return dict((m.get("id"), m.get("type")) for m in data.get("data", []))
    except Exception:
        return {}


def _explain_http(code, body, model, had_images):
    try:
        obj = json.loads(body)
        err = obj.get("error", obj)
        msg = err.get("message") if isinstance(err, dict) else str(err)
    except Exception:
        msg = body[:300]
    low = (msg or "").lower()
    if had_images and any(k in low for k in ("image", "vision", "mmproj", "multimodal", "multi-modal")):
        return ("LM Studio says this model cannot take images.\nPut the mmproj file (mmproj-Q8_0.gguf) in the SAME "
                "folder as the model's .gguf and reload it until it shows the vision badge.\n\nServer said: %s" % msg)
    if code in (400, 404) and "model" in low and ("not" in low or "found" in low or "load" in low):
        return ("LM Studio could not find / load the model '%s'.\nCheck the exact name (Refresh models) or enable "
                "Just-in-Time loading in LM Studio.\n\nServer said: %s" % (model, msg))
    return "LM Studio returned HTTP %d: %s" % (code, msg)


def lm_generate(job, on_token):
    """Streams a completion. Returns (text, stats). Raises WJError."""
    base = lm_base(job["url"])
    images = job.get("images")
    user_text = job["header"] + "\n\n" + job["text"].strip()
    if images:
        endpoint = base + "/chat/completions"
        content = [{"type": "text", "text": job["header"] + "\n\n"}]
        for i, u in enumerate(images):
            if i:
                content.append({"type": "text", "text": "\n"})
            content.append({"type": "image_url", "image_url": {"url": u}})
        payload = {"messages": [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": content}]}
    elif job["mode"] == "raw":
        endpoint = base + "/completions"
        payload = {"prompt": "<|im_start|>system\n%s<|im_end|>\n<|im_start|>user\n%s<|im_end|>\n<|im_start|>assistant\n"
                             % (SYSTEM_PROMPT, user_text), "stop": ["<|im_end|>"]}
    else:
        endpoint = base + "/chat/completions"
        payload = {"messages": [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": user_text}]}
    payload.update({"model": job["model"], "stream": True, "temperature": job["temperature"],
                    "max_tokens": job["max_tokens"]})
    use_chat = "chat" in endpoint

    req = urllib.request.Request(endpoint, data=json.dumps(payload).encode("utf-8"), headers=_headers(job["key"]))
    try:
        resp = urllib.request.urlopen(req, timeout=job["timeout"])
    except urllib.error.HTTPError as e:
        raise WJError(_explain_http(e.code, e.read().decode("utf-8", "replace"), job["model"], bool(images)))
    except (urllib.error.URLError, OSError):
        raise WJError(_offline(base))

    done = threading.Event()
    cancel = STATE.cancel

    def watchdog():
        while not done.is_set():
            if cancel.is_set():
                try:
                    resp.close()
                except Exception:
                    pass
                return
            time.sleep(0.15)

    threading.Thread(target=watchdog, daemon=True).start()
    parts, finish, n = [], None, 0
    t0 = time.time()
    try:
        for raw in resp:
            if cancel.is_set():
                break
            line = raw.decode("utf-8", "replace").strip()
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                break
            try:
                obj = json.loads(data)
            except ValueError:
                continue
            if "error" in obj:
                err = obj["error"]
                raise WJError(err.get("message", str(err)) if isinstance(err, dict) else str(err))
            ch = (obj.get("choices") or [{}])[0]
            piece = (ch.get("delta") or {}).get("content") if use_chat else ch.get("text")
            if piece:
                parts.append(piece)
                n += 1
                on_token(piece)
            if ch.get("finish_reason"):
                finish = ch["finish_reason"]
    except (OSError, ValueError, AttributeError) as exc:
        if not cancel.is_set():
            raise WJError("Connection to LM Studio was interrupted: %s" % exc)
    finally:
        done.set()
        try:
            resp.close()
        except Exception:
            pass
    return "".join(parts), {"tokens": n, "seconds": time.time() - t0, "finish": finish}


# =====================================================================================================
#  Images: prepared exactly as the model card says, using Blender's own image tools (no Pillow needed)
# =====================================================================================================
def target_size(w, h):
    size = (max(32, int(round(w / 32.0)) * 32), max(32, int(round(h / 32.0)) * 32))
    if size[0] * size[1] > 512 * 512:
        beta = (w * h / float(512 * 512)) ** 0.5
        size = (max(32, int(w / beta / 32) * 32), max(32, int(h / beta / 32) * 32))
    return size


def prepare_image(path, out_path):
    """white background, area <= 512*512, sides multiples of 32 -> PNG at out_path. Returns (w, h)."""
    img = bpy.data.images.load(path, check_existing=False)
    try:
        w, h = img.size
        if w < 1 or h < 1:
            raise WJError("Could not read the image: %s" % path)
        tw, th = target_size(w, h)
        cw, ch = w, h
        while cw > tw * 2 or ch > th * 2:           # halve step by step for a cleaner downscale
            cw, ch = max(tw, cw // 2), max(th, ch // 2)
            img.scale(cw, ch)
        img.scale(tw, th)
        px = list(img.pixels)
        n = tw * th
        r, g, b, a = px[0::4], px[1::4], px[2::4], px[3::4]
        out = [1.0] * (n * 4)
        out[0::4] = [x * al + (1.0 - al) for x, al in zip(r, a)]
        out[1::4] = [x * al + (1.0 - al) for x, al in zip(g, a)]
        out[2::4] = [x * al + (1.0 - al) for x, al in zip(b, a)]
        img.pixels[:] = out
        img.filepath_raw = out_path
        img.file_format = 'PNG'
        img.save()
        return tw, th
    finally:
        bpy.data.images.remove(img)


def data_url(path):
    with open(path, "rb") as fh:
        return "data:image/png;base64," + base64.b64encode(fh.read()).decode("ascii")


# =====================================================================================================
#  Python discovery + runtime
# =====================================================================================================
def _popen(cmd, **kw):
    return subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                            env=clean_env(), creationflags=NOWIN, **kw)


def probe_python(path):
    """-> (major, minor, micro, bits) or None"""
    try:
        p = _popen([path, "-c", "import sys,struct;print(sys.version_info[0],sys.version_info[1],"
                                "sys.version_info[2],struct.calcsize('P')*8)"])
        out, _ = p.communicate(timeout=25)
        nums = out.decode("utf-8", "replace").strip().splitlines()[-1].split()
        return tuple(int(x) for x in nums[:4])
    except Exception:
        return None


def find_pythons(custom=""):
    found, seen = [], set()

    def add(path, source):
        if not path or not os.path.isfile(path):
            return
        key = os.path.normcase(os.path.realpath(path))
        if key in seen:
            return
        seen.add(key)
        info = probe_python(path)
        if info:
            found.append((path, info, source))

    if custom:
        c = os.path.expandvars(os.path.expanduser(bpy.path.abspath(custom).strip('"')))
        if os.path.isdir(c):
            for rel in ("python.exe", "Scripts/python.exe", "bin/python3", "bin/python"):
                if os.path.isfile(os.path.join(c, rel)):
                    c = os.path.join(c, rel)
                    break
        add(c, "custom path")
    names = ["python.exe", "python3.exe", "python3.13.exe"] if os.name == "nt" else ["python3.13", "python3", "python"]
    for d in os.environ.get("PATH", "").split(os.pathsep):
        d = d.strip().strip('"')
        for n in names:
            add(os.path.join(d, n), "PATH")
    if os.name == "nt" and shutil.which("py"):
        try:
            p = _popen(["py", "-0p"])
            out, _ = p.communicate(timeout=15)
            for ln in out.decode("utf-8", "replace").splitlines():
                m = re.search(r"[A-Za-z]:\\.*?\.exe", ln)
                if m:
                    add(m.group(0), "py launcher")
        except Exception:
            pass
        import glob
        for root in (os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs", "Python"),
                     os.environ.get("ProgramFiles", r"C:\Program Files"), "C:\\"):
            for d in sorted(glob.glob(os.path.join(root, "Python3*")), reverse=True):
                add(os.path.join(d, "python.exe"), "install folder")
    else:
        for p in ("/usr/bin/python3.13", "/usr/local/bin/python3.13", "/opt/homebrew/bin/python3.13"):
            add(p, "install folder")
    return found


def ensure_runner(root):
    d = os.path.join(root, "runtime")
    os.makedirs(d, exist_ok=True)
    p = os.path.join(d, "wajeeha_runner.py")
    try:
        same = os.path.exists(p) and open(p, "r", encoding="utf-8").read() == RUNNER_SOURCE
    except Exception:
        same = False
    if not same:
        with open(p, "w", encoding="utf-8") as fh:
            fh.write(RUNNER_SOURCE)
    return p


def check_runtime(py, root):
    """-> dict(python,bpy,sand3d,error)"""
    try:
        p = _popen([py, ensure_runner(root), "--check"])
        out, _ = p.communicate(timeout=120)
        for ln in out.decode("utf-8", "replace").splitlines():
            if ln.startswith(TAG):
                d = json.loads(ln[len(TAG):])
                if d.get("event") == "check":
                    return d
        return {"error": out.decode("utf-8", "replace").strip()[-300:] or "no output"}
    except Exception as exc:
        return {"error": str(exc)}


def stream_cmd(cmd):
    log("$ " + " ".join(cmd))
    p = _popen(cmd)
    STATE.proc = p
    for raw in p.stdout:
        line = raw.decode("utf-8", "replace").rstrip()
        if line:
            log(line)
        if STATE.cancel.is_set():
            p.kill()
            return 130
    return p.wait()


def run_external(job, program_path):
    """Runs the generated program in the external Python. Returns the runner's 'done' event."""
    cmd = [job["python"], ensure_runner(job["root"]), "--program", program_path, "--outdir", job["dir"],
           "--stem", "model"]
    p = _popen(cmd)
    STATE.proc = p
    finished = threading.Event()
    state = {"timeout": False}
    deadline = time.time() + job["build_timeout"]

    def watchdog():
        while not finished.is_set():
            if STATE.cancel.is_set() or time.time() > deadline:
                state["timeout"] = time.time() > deadline
                try:
                    p.kill()
                except Exception:
                    pass
                return
            time.sleep(0.2)

    threading.Thread(target=watchdog, daemon=True).start()
    result = error = None
    tail = []
    try:
        for raw in p.stdout:
            line = raw.decode("utf-8", "replace").rstrip()
            if line.startswith(TAG):
                try:
                    ev = json.loads(line[len(TAG):])
                except ValueError:
                    continue
                k = ev.get("event")
                if k == "progress":
                    post("status", ev.get("message", ""), ev.get("fraction", 0.6))
                elif k == "log":
                    log(ev.get("message", ""))
                elif k == "done":
                    result = ev
                elif k == "error":
                    error = ev
            elif line and "Draco" not in line and "MeshOptimizer" not in line:
                tail.append(line)
                tail = tail[-25:]
    finally:
        rc = p.wait()
        finished.set()
    if STATE.cancel.is_set():
        raise WJError("Stopped.")
    if state["timeout"]:
        raise WJError("Building took longer than %d s and was stopped (raise 'Build timeout')." % job["build_timeout"])
    if error:
        raise WJError(error.get("message", "Build failed."), error.get("traceback", "\n".join(tail)))
    if result is None:
        raise WJError("The external Python exited unexpectedly (code %s)." % rc, "\n".join(tail))
    return result


# =====================================================================================================
#  Worker threads (NO bpy data access in here)
# =====================================================================================================
def gen_worker(job):
    try:
        os.makedirs(job["dir"])
    except OSError:
        pass
    try:
        program = job.get("program")
        if program is None:
            post("status", "Contacting LM Studio (model %s)..." % job["model"], 0.03)
            if job.get("images"):
                kind = lm_model_types(job["url"], job["key"]).get(job["model"])
                if kind == "llm":
                    log("WARNING: LM Studio lists '%s' as text-only. If this fails, add the mmproj file." % job["model"])

            def on_token(t):
                post("token", t)

            text, stats = lm_generate(job, on_token)
            if STATE.cancel.is_set():
                raise WJError("Stopped.")
            program = clean_program(text)
            post("program", program)
            log("LLM: %d tokens in %.1fs, finish=%s" % (stats["tokens"], stats["seconds"], stats["finish"]))
            if stats["finish"] == "length":
                log("WARNING: hit the max-token limit - the program may be cut off. Raise 'Max tokens' and LM Studio's context.")
            if not program.strip():
                raise WJError("The model returned an empty program.", "Is the loaded LM Studio model a Dust model?")
        try:
            ast.parse(program)
        except SyntaxError as exc:
            with open(os.path.join(job["dir"], "program.py"), "w", encoding="utf-8") as fh:
                fh.write(program)
            raise WJError("The generated code has a syntax error (line %s): %s" % (exc.lineno, exc.msg),
                          "Fix it in the Text editor and press 'Build from Text' - or generate again.")
        pp = os.path.join(job["dir"], "program.py")
        with open(pp, "w", encoding="utf-8") as fh:
            fh.write(program)
        if not job["python"]:
            raise WJError("No Python selected.", "Open 'Connection & Python', press Detect (or enter the path of a "
                                                  "Python 3.13 that has bpy + sand3d), then Check runtime.")
        post("status", "Building the model with external Python...", 0.5)
        result = run_external(job, pp)
        public = dict((k, v) for k, v in job.items() if k not in ("images", "key"))
        post("finish", True, "", {"kind": "asset", "result": result, "job": public, "program": program})
    except WJError as exc:
        post("finish", False, str(exc), {"detail": exc.detail})
    except Exception as exc:
        import traceback
        post("finish", False, "Unexpected error: %s" % exc, {"detail": traceback.format_exc()})


def check_worker(job):
    post("status", "Checking Python runtime...", 0.3)
    info = check_runtime(job["python"], job["root"])
    post("finish", True, "", {"kind": "check", "info": info})


def detect_worker(job):
    post("status", "Looking for Python...", 0.3)
    found = find_pythons(job["custom"])
    post("finish", True, "", {"kind": "detect", "found": found})


def install_worker(job):
    try:
        base = job["python"]
        info = probe_python(base) if base else None
        if not info or tuple(info[:2]) != REQUIRED_PY:
            raise WJError("A Python %d.%d (64-bit) is needed to install bpy." % REQUIRED_PY,
                          "Install it from python.org (tick 'Add python.exe to PATH'), press Detect, then retry.")
        vdir = os.path.join(job["root"], "runtime", "venv")
        vpy = os.path.join(vdir, "Scripts", "python.exe") if os.name == "nt" else os.path.join(vdir, "bin", "python")
        if not os.path.exists(vpy):
            post("status", "Creating private environment...", 0.1)
            os.makedirs(os.path.dirname(vdir), exist_ok=True)
            if stream_cmd([base, "-m", "venv", vdir]) != 0:
                raise WJError("Could not create the virtual environment.")
        post("status", "Installing bpy + Sand3D (300-400 MB download)...", 0.3)
        stream_cmd([vpy, "-m", "pip", "install", "--upgrade", "pip", "--progress-bar", "off"])
        rc = stream_cmd([vpy, "-m", "pip", "install", "--progress-bar", "off", BPY_SPEC, SAND3D_ZIP])
        if rc != 0 and shutil.which("git") and not STATE.cancel.is_set():
            log("Retrying Sand3D through git ...")
            rc = stream_cmd([vpy, "-m", "pip", "install", "--progress-bar", "off", BPY_SPEC, SAND3D_GIT])
        if STATE.cancel.is_set():
            raise WJError("Stopped.")
        if rc != 0:
            raise WJError("pip failed (exit code %s) - see the log." % rc)
        chk = check_runtime(vpy, job["root"])
        log("Runtime check: %s" % json.dumps(chk))
        if not (chk.get("bpy") and chk.get("sand3d")):
            raise WJError("Installed, but the runtime check failed: %s" % chk.get("error"))
        post("finish", True, "", {"kind": "installed", "path": vpy, "info": chk})
    except WJError as exc:
        post("finish", False, str(exc), {"detail": exc.detail})
    except Exception as exc:
        import traceback
        post("finish", False, "Unexpected error: %s" % exc, {"detail": traceback.format_exc()})


# =====================================================================================================
#  Importing the built model into this Blender (main thread)
# =====================================================================================================
def _ensure_addon(mod):
    """Enable a bundled importer add-on if this Blender has it (silent if it does not exist)."""
    try:
        import addon_utils
        if not addon_utils.check(mod)[0]:
            addon_utils.enable(mod, default_set=False, persistent=False, handle_error=lambda e: None)
    except Exception:
        pass


def op_exists(module, name):
    """Does bpy.ops.<module>.<name> really exist?  (hasattr() is useless here: it is always True.)"""
    try:
        return name in dir(getattr(bpy.ops, module))
    except Exception:
        return False


def _importers(fmt):
    """[(label, callable)] of the importers this Blender really has for fmt, best first."""
    out = []
    if fmt == "glb":
        _ensure_addon("io_scene_gltf2")
        if op_exists("import_scene", "gltf"):
            out.append(("import_scene.gltf", lambda p: bpy.ops.import_scene.gltf(filepath=p)))
    elif fmt == "obj":
        _ensure_addon("io_scene_obj")
        if op_exists("wm", "obj_import"):                      # Blender 3.2+
            out.append(("wm.obj_import", lambda p: bpy.ops.wm.obj_import(filepath=p)))
        if op_exists("import_scene", "obj"):                   # Blender 2.7x - 3.x (removed in 4.0)
            out.append(("import_scene.obj", lambda p: bpy.ops.import_scene.obj(filepath=p)))
    elif fmt == "stl":
        _ensure_addon("io_mesh_stl")
        if op_exists("wm", "stl_import"):                      # Blender 4.0+
            out.append(("wm.stl_import", lambda p: bpy.ops.wm.stl_import(filepath=p)))
        if op_exists("import_mesh", "stl"):                    # Blender 2.7x - 3.x
            out.append(("import_mesh.stl", lambda p: bpy.ops.import_mesh.stl(filepath=p)))
    return out


def import_order(prefer):
    base = ["glb", "obj", "stl"]
    first = prefer.lower()
    return [first] + [f for f in base if f != first] if first in base else base


def import_model(files, prefer):
    """glTF/GLB if this Blender can import it (keeps materials), otherwise OBJ, as a last resort STL.
    Returns the format that worked."""
    errors = []
    for fmt in import_order(prefer):
        if fmt not in files:
            continue
        cands = _importers(fmt)
        if not cands:
            msg = "this Blender has no %s importer - trying the next format" % fmt.upper()
            STATE.log.append(msg)
            errors.append(msg)
            continue
        for label, fn in cands:
            before = len(bpy.data.objects)
            try:
                fn(files[fmt])
                if len(bpy.data.objects) > before:
                    STATE.log.append("Imported %s with %s" % (fmt.upper(), label))
                    return fmt
                errors.append("%s created no objects" % label)
            except Exception as exc:
                msg = "%s failed: %s" % (label, str(exc).strip().splitlines()[-1] if str(exc).strip() else exc)
                STATE.log.append(msg)
                errors.append(msg)
    raise WJError("Could not import the model into Blender.\n" + "\n".join(errors[-4:]),
                  "The built files are in: %s" % os.path.dirname(list(files.values())[0]))


def _descendants(root):
    out, stack = [], [root]
    while stack:
        cur = stack.pop()
        for o in bpy.data.objects:
            if o.parent == cur:
                out.append(o)
                stack.append(o)
    return out


def apply_asset(context, payload):
    res, job, program = payload["result"], payload["job"], payload["program"]
    wj = context.scene.wajeeha
    scale = job["scale"]
    half_x = res["dims"][0] * scale / 2.0

    # replace a previous build of the same program (keeps its location / rotation)
    old_loc, old_rot = None, None
    text_name = job["text_name"]
    if job.get("replace"):
        for o in list(bpy.data.objects):
            if o.get("wj_text") == text_name:
                if old_loc is None:
                    old_loc, old_rot = o.location.copy(), o.rotation_euler.copy()
                for d in _descendants(o):
                    bpy.data.objects.remove(d, do_unlink=True)
                bpy.data.objects.remove(o, do_unlink=True)

    # where to put it (before importing, so 'other assets' don't include the new one)
    cur = get_cursor(context.scene)
    if old_loc is not None:
        loc = old_loc
    elif job["at_cursor"]:
        loc = cur
        if job["auto_offset"]:
            ext = None
            for o in bpy.data.objects:
                if "wj_half_x" in o:
                    e = o.location.x + float(o["wj_half_x"])
                    ext = e if ext is None else max(ext, e)
            if ext is not None:
                loc.x = max(cur.x, ext + half_x + max(0.05, half_x * 0.15))
    else:
        loc = cur * 0.0

    before = set(o.name for o in bpy.data.objects)
    fmt = import_model(res["files"], job["import_format"])
    new = [o for o in bpy.data.objects if o.name not in before]
    new_names = set(o.name for o in new)

    root = bpy.data.objects.new("WJ_" + slugify(job["title"], 24), None)
    link_object(context, root)
    for attr, val in (("empty_display_type", "PLAIN_AXES"), ("empty_draw_type", "PLAIN_AXES"),
                      ("empty_display_size", 0.15), ("empty_draw_size", 0.15)):
        try:
            setattr(root, attr, val)
        except Exception:
            pass
    root.location = loc
    if old_rot is not None:
        root.rotation_euler = old_rot
    root.scale = (scale, scale, scale)
    for o in new:
        if o.parent is None or o.parent.name not in new_names:
            o.parent = root
    root["wj_text"] = text_name
    root["wj_half_x"] = half_x
    root["wj_title"] = job["title"]
    root["wj_dims_mm"] = "%.1f x %.1f x %.1f" % tuple(res["dims"])
    root["wj_source"] = job["dir"]

    if IS28 and job.get("own_collection"):
        try:
            col = bpy.data.collections.new("WJ " + slugify(job["title"], 24))
            context.scene.collection.children.link(col)
            for o in new + [root]:
                for c in list(o.users_collection):
                    c.objects.unlink(o)
                col.objects.link(o)
        except Exception as exc:
            log("Could not create a collection: %s" % exc)

    select_only(context, root)
    # keep the program as an editable Text block
    t = bpy.data.texts.get(text_name) if text_name else None
    if t is not None:
        t.clear()
        t.write(program)
    wj.program_text = text_name
    return fmt, len(new)


# =====================================================================================================
#  Property groups / preferences
# =====================================================================================================
def _image_paths(wj):
    return [bpy.path.abspath(p) for p in (wj.img1, wj.img2, wj.img3, wj.img4) if p]


def work_root(prefs):
    p = bpy.path.abspath(prefs.work_dir) if prefs.work_dir else os.path.join(os.path.expanduser("~"), "Wajeeha3D_Blender")
    try:
        os.makedirs(p)
    except OSError:
        pass
    return p


def current_model_name(prefs):
    return {"2B": prefs.model_2b, "4B": prefs.model_4b, "9B": prefs.model_9b}[prefs.active_size]


@with_props(
    python_path=StringProperty(name="Python", subtype='FILE_PATH', default="",
                               description="python.exe of a Python 3.13 that has bpy and sand3d installed"),
    lm_url=StringProperty(name="LM Studio URL", default="http://localhost:1234/v1"),
    lm_key=StringProperty(name="API key", default="lm-studio", description="Only needed if LM Studio auth is on"),
    active_size=EnumProperty(name="Dust model", items=[("2B", "2B", "Fastest"), ("4B", "4B", "Balanced"),
                                                        ("9B", "9B", "Best quality, slowest on CPU")], default="2B"),
    model_2b=StringProperty(name="2B", default="dust-research-v1-2b"),
    model_4b=StringProperty(name="4B", default="dust-research-v1-4b"),
    model_9b=StringProperty(name="9B", default="dust-research-v1-9b"),
    prompt_mode=EnumProperty(name="Prompt mode", items=[
        ("chat", "chat", "LM Studio applies the model's own chat template"),
        ("raw", "raw", "Send the exact ChatML text from the model card to /v1/completions (text only)")], default="chat"),
    temperature=FloatProperty(name="Temperature", default=0.0, min=0.0, max=2.0,
                              description="0 = greedy, as benchmarked on the model card"),
    max_tokens=IntProperty(name="Max tokens", default=15000, min=256, max=200000),
    request_timeout=IntProperty(name="LM Studio timeout (s)", default=900, min=10, max=36000),
    build_timeout=IntProperty(name="Build timeout (s)", default=300, min=20, max=7200),
    version_header=StringProperty(name="Header version", default="1.x.x"),
    work_dir=StringProperty(name="Work folder", subtype='DIR_PATH', default="",
                            description="Programs, images and exported models are stored here (default ~/Wajeeha3D_Blender)"),
)
class WJ_Prefs(bpy.types.AddonPreferences):
    bl_idname = __name__

    def draw(self, context):
        draw_connection(self.layout, context, self)


@with_props(
    input_mode=EnumProperty(name="Input", items=[("TEXT", "Text", "Describe the object in words"),
                                                 ("IMAGE", "Image", "Use 1-4 pictures")], default="TEXT"),
    what=StringProperty(name="What is it?", default="", description="e.g. An electric guitar for playing amplified music."),
    look=StringProperty(name="Looks like", default="", description="Shapes, parts, proportions, materials"),
    image_type=EnumProperty(name="Image type", items=[(k, v[0], v[3]) for k, v in sorted(IMAGE_TYPES.items(),
                                                       key=lambda kv: ["photo", "photos", "sheet", "views", "cad"].index(kv[0]))],
                            default="photos"),
    img1=StringProperty(name="1", subtype='FILE_PATH', default=""),
    img2=StringProperty(name="2", subtype='FILE_PATH', default=""),
    img3=StringProperty(name="3", subtype='FILE_PATH', default=""),
    img4=StringProperty(name="4", subtype='FILE_PATH', default=""),
    asset_name=StringProperty(name="Name", default="", description="Optional name for the asset (image mode)"),
    form=EnumProperty(name="Style", items=[("parts", "Parts (objects)", "One function per part"),
                                           ("flat", "Flat (CAD solid)", "One solid built like a CAD feature tree")],
                      default="parts"),
    joints=BoolProperty(name="Declare moving joints", default=False),
    size_mode=EnumProperty(name="Size", items=[("AUTO", "Let the model decide", ""),
                                               ("LARGEST", "Largest side (mm)", ""),
                                               ("BBOX", "Bounding box W x D x H (mm)", "")], default="AUTO"),
    largest=FloatProperty(name="mm", default=500.0, min=1.0, max=100000.0),
    bbox_w=FloatProperty(name="W", default=500.0, min=1.0, max=100000.0),
    bbox_d=FloatProperty(name="D", default=500.0, min=1.0, max=100000.0),
    bbox_h=FloatProperty(name="H", default=500.0, min=1.0, max=100000.0),
    scale=FloatProperty(name="Import scale", default=0.001, min=0.000001, max=1000.0, precision=5,
                        description="Sand3D works in millimetres; 0.001 gives metres"),
    at_cursor=BoolProperty(name="Place at 3D cursor", default=True),
    auto_offset=BoolProperty(name="Offset so assets don't overlap", default=True),
    own_collection=BoolProperty(name="Own collection (2.8+)", default=True),
    replace_previous=BoolProperty(name="Rebuild replaces previous result", default=True,
                                  description="When rebuilding a program, remove the objects it created before"),
    import_format=EnumProperty(name="Import via", items=[
        ("AUTO", "Auto", "GLB if this Blender can import glTF (keeps materials), otherwise OBJ, then STL"),
        ("GLB", "GLB", "glTF binary"), ("OBJ", "OBJ", "Wavefront OBJ"), ("STL", "STL", "STL (one merged mesh)")],
                               default="AUTO"),
    program_text=StringProperty(name="Program", default="", description="Text block holding a Sand3D program"),
    show_import=BoolProperty(name="Import options", default=False),
    show_conn=BoolProperty(name="Connection & Python", default=True),
    show_log=BoolProperty(name="Log", default=False),
)
class WJ_Props(bpy.types.PropertyGroup):
    pass


# =====================================================================================================
#  Building a job description from the UI (main thread)
# =====================================================================================================
def make_job(context, program=None, text_name=None):
    prefs, wj = get_prefs(), context.scene.wajeeha
    root = work_root(prefs)
    image_mode = wj.input_mode == "IMAGE" and program is None
    what = look = ""
    imgs = []
    if program is None:
        if image_mode:
            label, mn, mx, _ = IMAGE_TYPES[wj.image_type]
            imgs = _image_paths(wj)
            if not (mn <= len(imgs) <= mx):
                need = ("exactly %d" % mn) if mn == mx else ("%d to %d" % (mn, mx))
                raise WJError("'%s' needs %s image(s) - you added %d." % (label, need, len(imgs)))
            for p in imgs:
                if not os.path.isfile(p):
                    raise WJError("Image not found: %s" % p)
            title = wj.asset_name.strip() or os.path.splitext(os.path.basename(imgs[0]))[0]
        else:
            what, look = wj.what.strip(), wj.look.strip()
            if not what and not look:
                raise WJError("Describe your object first (What is it? / Looks like).")
            title = what or look
    else:
        title = (text_name or "program")
        if title.endswith(".py"):
            title = title[:-3]

    bbox = largest = None
    if wj.size_mode == "LARGEST":
        largest = wj.largest
    elif wj.size_mode == "BBOX":
        bbox = ([-wj.bbox_w / 2.0, -wj.bbox_d / 2.0, 0], [wj.bbox_w / 2.0, wj.bbox_d / 2.0, wj.bbox_h])
    job_dir = os.path.join(root, time.strftime("%Y%m%d-%H%M%S") + "_" + slugify(title))
    images = None
    if image_mode:                                       # image prep uses bpy -> must run here, not in the thread
        os.makedirs(job_dir)
        images = []
        for i, p in enumerate(imgs, 1):
            out = os.path.join(job_dir, "input_%d.png" % i)
            tw, th = prepare_image(p, out)
            images.append(data_url(out))
    if text_name is None:
        t = bpy.data.texts.new(slugify(title, 30) + ".py")
        t.write("# Dust is writing the Sand3D program ...\n")
        text_name = t.name
    py = bpy.path.abspath(prefs.python_path).strip('"') if prefs.python_path else ""
    return {
        "dir": job_dir, "root": root, "title": title, "text_name": text_name, "program": program,
        "url": prefs.lm_url, "key": prefs.lm_key, "model": current_model_name(prefs), "mode": prefs.prompt_mode,
        "temperature": prefs.temperature, "max_tokens": prefs.max_tokens, "timeout": prefs.request_timeout,
        "header": build_header(wj.form, wj.joints, prefs.version_header, bbox, largest),
        "text": build_text(what, look), "images": images, "python": py, "build_timeout": prefs.build_timeout,
        "scale": wj.scale, "at_cursor": wj.at_cursor, "auto_offset": wj.auto_offset,
        "own_collection": wj.own_collection, "replace": wj.replace_previous and program is not None,
        "import_format": wj.import_format,
    }


# =====================================================================================================
#  Operators
# =====================================================================================================
class _ModalJob(object):
    """Mixin: run a worker thread and poll its queue from a modal timer (works on 2.7x and 2.8+)."""
    _timer = None

    def start(self, context, title, target, job):
        if STATE.busy:
            self.report({'WARNING'}, "Another Wajeeha job is still running.")
            return {'CANCELLED'}
        STATE.reset(title)
        STATE.log = []
        STATE.text_name = job.get("text_name", "") if isinstance(job, dict) else ""
        threading.Thread(target=target, args=(job,), daemon=True).start()
        wm = context.window_manager
        self._timer = wm.event_timer_add(0.1, window=context.window)
        wm.modal_handler_add(self)
        redraw_all(context)
        return {'RUNNING_MODAL'}

    def modal(self, context, event):
        if event.type == 'TIMER':
            finished = self._pump(context)
            redraw_all(context)
            if finished:
                try:
                    context.window_manager.event_timer_remove(self._timer)
                except Exception:
                    pass
                STATE.busy = False
                redraw_all(context)
                return {'FINISHED'}
        return {'PASS_THROUGH'}

    def cancel(self, context):
        STATE.cancel.set()
        try:
            context.window_manager.event_timer_remove(self._timer)
        except Exception:
            pass
        STATE.busy = False

    def _flush_text(self, force=False):
        now = time.time()
        if STATE.code_buf and (force or now - STATE.last_flush > 0.4):
            t = bpy.data.texts.get(STATE.text_name)
            if t is not None:
                t.clear()
                t.write("".join(STATE.code_buf))
            STATE.last_flush = now

    def _pump(self, context):
        done = False
        changed_code = False
        while True:
            try:
                item = STATE.q.get_nowait()
            except queue.Empty:
                break
            kind = item[0]
            if kind == "status":
                STATE.status, STATE.fraction = item[1], item[2]
            elif kind == "log":
                STATE.log.append(item[1])
                STATE.log = STATE.log[-300:]
            elif kind == "token":
                STATE.code_buf.append(item[1])
                STATE.tokens += 1
                changed_code = True
                el = max(time.time() - STATE.t0, 0.1)
                STATE.status = "Dust is writing code...  %d tokens  (%.1f tok/s)" % (STATE.tokens, STATE.tokens / el)
                STATE.fraction = min(0.45, 0.05 + STATE.tokens / 6000.0)
            elif kind == "program":
                STATE.code_buf = [item[1]]
                changed_code = True
            elif kind == "finish":
                done = True
                self._flush_text(True)
                self._finish(context, item[1], item[2], item[3])
        if changed_code and not done:
            self._flush_text()
        return done

    def _finish(self, context, ok, message, payload):
        raise NotImplementedError


class WJ_OT_generate(_ModalJob, bpy.types.Operator):
    bl_idname = "wajeeha.generate"
    bl_label = "Generate 3D model"
    bl_description = "Ask Dust (LM Studio) for a Sand3D program, build it with external Python and import it here"

    @classmethod
    def poll(cls, context):
        return not STATE.busy

    def execute(self, context):
        try:
            job = make_job(context)
        except WJError as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        if not job["model"]:
            self.report({'ERROR'}, "Set the LM Studio model name for the selected Dust size.")
            return {'CANCELLED'}
        return self.start(context, job["title"], gen_worker, job)

    def _finish(self, context, ok, message, payload):
        finish_asset(self, context, ok, message, payload)


class WJ_OT_build_text(_ModalJob, bpy.types.Operator):
    bl_idname = "wajeeha.build_text"
    bl_label = "Build from Text"
    bl_description = "Build the Sand3D program in the chosen Text block (edit numbers, add parts, then rebuild)"

    @classmethod
    def poll(cls, context):
        return not STATE.busy

    def execute(self, context):
        wj = context.scene.wajeeha
        t = bpy.data.texts.get(wj.program_text)
        if t is None:
            self.report({'ERROR'}, "Choose a Text block that contains a Sand3D program.")
            return {'CANCELLED'}
        try:
            job = make_job(context, program=t.as_string(), text_name=t.name)
        except WJError as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        return self.start(context, job["title"], gen_worker, job)

    def _finish(self, context, ok, message, payload):
        finish_asset(self, context, ok, message, payload)


def finish_asset(op, context, ok, message, payload):
    if not ok:
        STATE.status = message.split("\n")[0]
        STATE.fraction = 0.0
        if payload.get("detail"):
            for ln in payload["detail"].splitlines():
                STATE.log.append(ln)
        STATE.log.append(message)
        op.report({'ERROR'} if message != "Stopped." else {'INFO'}, message.split("\n")[0])
        return
    try:
        fmt, n = apply_asset(context, payload)
    except WJError as exc:
        STATE.status = str(exc)
        STATE.log.append(str(exc) + ("\n" + exc.detail if exc.detail else ""))
        op.report({'ERROR'}, str(exc))
        return
    res = payload["result"]
    STATE.fraction = 1.0
    STATE.status = "Done: %d object(s) via %s, %.0f x %.0f x %.0f mm" % (n, fmt.upper(), res["dims"][0],
                                                                      res["dims"][1], res["dims"][2])
    op.report({'INFO'}, STATE.status)


class WJ_OT_stop(bpy.types.Operator):
    bl_idname = "wajeeha.stop"
    bl_label = "Stop"
    bl_description = "Cancel the running job"

    def execute(self, context):
        STATE.cancel.set()
        STATE.status = "Stopping..."
        p = STATE.proc
        if p is not None:
            try:
                p.kill()
            except Exception:
                pass
        return {'FINISHED'}


class WJ_OT_detect_python(_ModalJob, bpy.types.Operator):
    bl_idname = "wajeeha.detect_python"
    bl_label = "Detect"
    bl_description = "Look for Python 3.13 in PATH, the py launcher and the usual install folders"

    @classmethod
    def poll(cls, context):
        return not STATE.busy

    def execute(self, context):
        prefs = get_prefs()
        return self.start(context, "detect", detect_worker, {"custom": prefs.python_path, "root": work_root(prefs)})

    def _finish(self, context, ok, message, payload):
        found = payload.get("found", [])
        prefs = get_prefs()
        best = None
        for path, info, source in found:
            STATE.log.append("Python %d.%d.%d at %s (%s)" % (info[0], info[1], info[2], path, source))
            if tuple(info[:2]) == REQUIRED_PY and info[3] == 64 and best is None:
                best = path
        if best:
            prefs.python_path = best
            STATE.py_status = "Using Python 3.13 at %s - now press 'Check runtime'." % best
            STATE.py_ok = None
        elif found:
            STATE.py_status = ("Found Python %d.%d but bpy needs 3.13. Install Python 3.13 from python.org or type its "
                               "path." % tuple(found[0][1][:2]))
            STATE.py_ok = False
        else:
            STATE.py_status = "No Python found. Install Python 3.13 (tick 'Add to PATH') or type the path to python.exe."
            STATE.py_ok = False
        STATE.status = "Detect finished."


class WJ_OT_check_runtime(_ModalJob, bpy.types.Operator):
    bl_idname = "wajeeha.check_runtime"
    bl_label = "Check runtime"
    bl_description = "Check that the chosen Python has bpy and sand3d"

    @classmethod
    def poll(cls, context):
        return not STATE.busy

    def execute(self, context):
        prefs = get_prefs()
        py = bpy.path.abspath(prefs.python_path).strip('"') if prefs.python_path else ""
        if not py:
            STATE.py_status, STATE.py_ok = "No Python path set - press Detect or type it.", False
            return {'CANCELLED'}
        return self.start(context, "check", check_worker, {"python": py, "root": work_root(prefs)})

    def _finish(self, context, ok, message, payload):
        info = payload["info"]
        if info.get("bpy") and info.get("sand3d"):
            STATE.py_ok = True
            STATE.py_status = "Ready: Python %s, bpy %s, sand3d %s" % (info.get("python"), info.get("bpy"), info.get("sand3d"))
        else:
            STATE.py_ok = False
            STATE.py_status = "Not ready: %s  -> press 'Install runtime'" % (info.get("error") or "bpy / sand3d missing")
        STATE.status = "Check finished."


class WJ_OT_install_runtime(_ModalJob, bpy.types.Operator):
    bl_idname = "wajeeha.install_runtime"
    bl_label = "Install runtime"
    bl_description = "Create a private venv from the chosen Python 3.13 and pip-install bpy + sand3d (~400 MB)"

    @classmethod
    def poll(cls, context):
        return not STATE.busy

    def execute(self, context):
        prefs = get_prefs()
        py = bpy.path.abspath(prefs.python_path).strip('"') if prefs.python_path else ""
        return self.start(context, "install", install_worker, {"python": py, "root": work_root(prefs)})

    def _finish(self, context, ok, message, payload):
        if not ok:
            STATE.py_ok = False
            STATE.py_status = "Install failed: " + message.split("\n")[0]
            STATE.log.append(message + ("\n" + payload.get("detail", "") if payload.get("detail") else ""))
            self.report({'ERROR'}, message.split("\n")[0])
            return
        get_prefs().python_path = payload["path"]
        info = payload["info"]
        STATE.py_ok = True
        STATE.py_status = "Installed: Python %s, bpy %s, sand3d %s" % (info.get("python"), info.get("bpy"), info.get("sand3d"))
        STATE.status = "Runtime installed."
        self.report({'INFO'}, STATE.py_status)


class WJ_OT_refresh_models(bpy.types.Operator):
    bl_idname = "wajeeha.refresh_models"
    bl_label = "Refresh models"
    bl_description = "Ask LM Studio which models it has, and fill in the 2B / 4B / 9B names automatically"

    def execute(self, context):
        prefs = get_prefs()
        try:
            models = lm_list_models(prefs.lm_url, prefs.lm_key)
        except WJError as exc:
            self.report({'ERROR'}, str(exc).split("\n")[0])
            return {'CANCELLED'}
        STATE.models = models
        defaults = {"2B": "dust-research-v1-2b", "4B": "dust-research-v1-4b", "9B": "dust-research-v1-9b"}
        for size in ("2B", "4B", "9B"):
            attr = "model_" + size.lower()
            cur = getattr(prefs, attr)
            if cur in models:
                continue
            guess = next((m for m in models if size.lower() in m.lower() and "dust" in m.lower()), None) \
                or next((m for m in models if size.lower() in m.lower()), None)
            if guess and (not cur or cur == defaults[size]):
                setattr(prefs, attr, guess)
        self.report({'INFO'}, "LM Studio: %d model(s) available" % len(models))
        return {'FINISHED'}


@with_props(
    files=CollectionProperty(type=bpy.types.OperatorFileListElement, options={'HIDDEN', 'SKIP_SAVE'}),
    directory=StringProperty(subtype='DIR_PATH'),
    filter_image=BoolProperty(default=True, options={'HIDDEN', 'SKIP_SAVE'}),
    filter_folder=BoolProperty(default=True, options={'HIDDEN', 'SKIP_SAVE'}),
    filepath=StringProperty(subtype='FILE_PATH'),
)
class WJ_OT_add_images(bpy.types.Operator):
    bl_idname = "wajeeha.add_images"
    bl_label = "Add images"
    bl_description = "Choose up to 4 images (kept in the order you select them)"

    def invoke(self, context, event):
        context.window_manager.fileselect_add(self)
        return {'RUNNING_MODAL'}

    def execute(self, context):
        wj = context.scene.wajeeha
        names = [f.name for f in self.files] or ([os.path.basename(self.filepath)] if self.filepath else [])
        paths = [os.path.join(self.directory, n) for n in names]
        slots = ["img1", "img2", "img3", "img4"]
        free = [s for s in slots if not getattr(wj, s)]
        for s, p in zip(free, paths):
            setattr(wj, s, p)
        return {'FINISHED'}


class WJ_OT_clear_images(bpy.types.Operator):
    bl_idname = "wajeeha.clear_images"
    bl_label = "Clear"
    bl_description = "Remove all images"

    def execute(self, context):
        wj = context.scene.wajeeha
        wj.img1 = wj.img2 = wj.img3 = wj.img4 = ""
        return {'FINISHED'}


class WJ_OT_example(bpy.types.Operator):
    bl_idname = "wajeeha.example"
    bl_label = "Example"
    bl_description = "Fill in an example description"

    def execute(self, context):
        import random
        what, look, form = random.choice(EXAMPLES)
        wj = context.scene.wajeeha
        wj.input_mode, wj.what, wj.look, wj.form = "TEXT", what, look, form
        return {'FINISHED'}


class WJ_OT_dump_log(bpy.types.Operator):
    bl_idname = "wajeeha.dump_log"
    bl_label = "Log to Text editor"
    bl_description = "Copy the full log into a Text block called 'Wajeeha Log'"

    def execute(self, context):
        t = bpy.data.texts.get("Wajeeha Log") or bpy.data.texts.new("Wajeeha Log")
        t.clear()
        t.write("\n".join(STATE.log) + "\n")
        self.report({'INFO'}, "Written to Text block 'Wajeeha Log'")
        return {'FINISHED'}


class WJ_OT_open_work_dir(bpy.types.Operator):
    bl_idname = "wajeeha.open_work_dir"
    bl_label = "Open work folder"

    def execute(self, context):
        p = work_root(get_prefs())
        try:
            if os.name == "nt":
                os.startfile(p)
            else:
                subprocess.Popen(["open" if os.uname()[0] == "Darwin" else "xdg-open", p])
        except Exception as exc:
            self.report({'WARNING'}, "Folder: %s (%s)" % (p, exc))
        return {'FINISHED'}


# =====================================================================================================
#  UI
# =====================================================================================================
_previews = {"coll": None}


def _preview_icon(path):
    """Thumbnail icon id for an image file, or 0."""
    try:
        import bpy.utils.previews as pv
        if _previews["coll"] is None:
            _previews["coll"] = pv.new()
        coll = _previews["coll"]
        if path not in coll:
            coll.load(path, path, 'IMAGE')
        return coll[path].icon_id
    except Exception:
        return 0


def wrap_label(layout, text, context, indent=0):
    width = max(20, int((context.region.width if context.region else 300) / 7.2) - 4 - indent)
    col = layout.column(align=True)
    for part in text.split("\n"):
        for ln in (textwrap.wrap(part, width) or [""]):
            col.label(text=ln)


def draw_connection(layout, context, prefs):
    box = layout.box()
    box.label(text="Python (3.13 with bpy + sand3d)", icon=icon('SCRIPT', 'FILE_SCRIPT', 'TEXT'))
    box.prop(prefs, "python_path", text="")
    row = box.row(align=True)
    row.operator("wajeeha.detect_python", icon=icon('VIEWZOOM', 'ZOOM_ALL'))
    row.operator("wajeeha.check_runtime", icon=icon('FILE_REFRESH'))
    row.operator("wajeeha.install_runtime", icon=icon('IMPORT', 'ADD'))
    wrap_label(box, ("OK - " if STATE.py_ok else ("PROBLEM - " if STATE.py_ok is False else "")) + STATE.py_status, context)

    box = layout.box()
    box.label(text="LM Studio", icon=icon('URL', 'WORLD'))
    box.prop(prefs, "lm_url", text="URL")
    box.prop(prefs, "lm_key", text="Key")
    box.operator("wajeeha.refresh_models", icon=icon('FILE_REFRESH'))
    col = box.column(align=True)
    col.label(text="Model names in LM Studio:")
    for size in ("2b", "4b", "9b"):
        col.prop(prefs, "model_" + size, text=size.upper())
    if STATE.models:
        wrap_label(box, "Available: " + ", ".join(STATE.models[:6]) + (" ..." if len(STATE.models) > 6 else ""), context)
    box.prop(prefs, "prompt_mode", expand=True)

    box = layout.box()
    box.label(text="Generation", icon=icon('SETTINGS', 'PREFERENCES'))
    col = box.column(align=True)
    col.prop(prefs, "temperature")
    col.prop(prefs, "max_tokens")
    col.prop(prefs, "request_timeout")
    col.prop(prefs, "build_timeout")
    col.prop(prefs, "version_header")
    box.prop(prefs, "work_dir", text="Work folder")
    box.operator("wajeeha.open_work_dir", icon=icon('FILE_FOLDER'))


class WJ_PT_main(bpy.types.Panel):
    bl_idname = "WAJEEHA_PT_main"
    bl_label = "Wajeeha 3D Code Modeler"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI' if IS28 else 'TOOLS'
    bl_category = "Wajeeha"

    def draw(self, context):
        layout = self.layout
        if REG_ERRORS:
            box = layout.box()
            box.label(text="Registration problem (full text in Log)", icon=icon('ERROR'))
            for e in REG_ERRORS[:2]:
                for ln in e.strip().splitlines()[-3:]:
                    box.label(text=ln[:60])
            STATE.log = REG_ERRORS[0].splitlines()[-40:]
        try:
            prefs = get_prefs()
        except Exception as exc:
            layout.label(text="Add-on preferences not available:", icon=icon('ERROR'))
            layout.label(text=str(exc)[:60])
            return
        if not hasattr(context.scene, "wajeeha"):
            layout.label(text="Scene properties missing - see console.", icon=icon('ERROR'))
            return
        wj = context.scene.wajeeha

        # ---- run / status
        if STATE.busy:
            row = layout.row()
            row.scale_y = 1.4
            row.operator("wajeeha.stop", icon=icon('CANCEL', 'X'))
            n = int(STATE.fraction * 20)
            layout.label(text="[" + "#" * n + "-" * (20 - n) + "]")
            wrap_label(layout, STATE.status, context)
        else:
            layout.label(text="Create from text or image", icon=icon('SHADERFX', 'MOD_BUILD', 'MESH_CUBE'))
        layout.prop(wj, "input_mode", expand=True)

        box = layout.box()
        if wj.input_mode == "TEXT":
            box.prop(wj, "what", text="")
            box.label(text="What is it?  (above)  /  Looks like (below)")
            box.prop(wj, "look", text="")
            box.operator("wajeeha.example", icon=icon('FILE_REFRESH'))
        else:
            box.prop(wj, "image_type", text="")
            wrap_label(box, IMAGE_TYPES[wj.image_type][3], context)
            row = box.row(align=True)
            paths = [(s, getattr(wj, s)) for s in ("img1", "img2", "img3", "img4")]
            for i, (slot, p) in enumerate(paths):
                col = row.column(align=True)
                ic = _preview_icon(bpy.path.abspath(p)) if p else 0
                if ic:
                    col.template_icon(icon_value=ic, scale=3.2)
                else:
                    col.label(text="", icon=icon('FILE_IMAGE', 'IMAGE_DATA'))
                col.label(text=("ABCD"[i] if wj.image_type in ("views", "cad") else str(i + 1)))
            row = box.row(align=True)
            row.operator("wajeeha.add_images", icon=icon('FILEBROWSER', 'FILE_FOLDER'))
            row.operator("wajeeha.clear_images", icon=icon('X'))
            sub = box.column(align=True)
            for slot in ("img1", "img2", "img3", "img4"):
                sub.prop(wj, slot, text="")
            box.prop(wj, "asset_name", text="Name")

        layout.separator()
        col = layout.column(align=True)
        col.label(text="Dust model:  %s   (%s)" % (prefs.active_size, current_model_name(prefs) or "name not set"))
        col.prop(prefs, "active_size", expand=True)
        col = layout.column(align=True)
        col.prop(wj, "form", expand=True)
        col.prop(wj, "joints")
        col.prop(wj, "size_mode", text="")
        if wj.size_mode == "LARGEST":
            col.prop(wj, "largest")
        elif wj.size_mode == "BBOX":
            r = col.row(align=True)
            r.prop(wj, "bbox_w")
            r.prop(wj, "bbox_d")
            r.prop(wj, "bbox_h")

        row = layout.row()
        row.scale_y = 1.6
        row.operator("wajeeha.generate", icon=icon('PLAY', 'POSE_DATA'))

        # ---- program text block + rebuild
        box = layout.box()
        box.label(text="Program (edit it, then rebuild)", icon=icon('TEXT', 'FILE_TEXT'))
        box.prop_search(wj, "program_text", bpy.data, "texts", text="")
        box.operator("wajeeha.build_text", icon=icon('FILE_REFRESH'))
        box.label(text="Tip: show it in a Text Editor area.")

        # ---- collapsible sections
        for prop, label in (("show_import", "Import options"), ("show_conn", "Connection & Python"),
                            ("show_log", "Log")):
            row = layout.row()
            row.prop(wj, prop, icon=icon('TRIA_DOWN') if getattr(wj, prop) else icon('TRIA_RIGHT'), emboss=False,
                     text=label)
            if not getattr(wj, prop):
                continue
            if prop == "show_import":
                col = layout.column(align=True)
                col.prop(wj, "scale")
                col.prop(wj, "at_cursor")
                col.prop(wj, "auto_offset")
                if IS28:
                    col.prop(wj, "own_collection")
                col.prop(wj, "replace_previous")
                col.prop(wj, "import_format")
            elif prop == "show_conn":
                draw_connection(layout, context, prefs)
            else:
                b = layout.box()
                for ln in STATE.log[-8:]:
                    b.label(text=ln[:70])
                b.operator("wajeeha.dump_log", icon=icon('TEXT', 'FILE_TEXT'))

        if not STATE.busy and STATE.status and STATE.status != "Ready.":
            wrap_label(layout, STATE.status, context)


CLASSES = (WJ_Props, WJ_Prefs, WJ_OT_generate, WJ_OT_build_text, WJ_OT_stop, WJ_OT_detect_python,
           WJ_OT_check_runtime, WJ_OT_install_runtime, WJ_OT_refresh_models, WJ_OT_add_images,
           WJ_OT_clear_images, WJ_OT_example, WJ_OT_dump_log, WJ_OT_open_work_dir, WJ_PT_main)

REG_ERRORS = []


def _report_registration_problems():
    """Print + save the reasons registration failed, so they can be read without hunting for the console."""
    import traceback
    text = "Wajeeha 3D Code Modeler v%s on Blender %s (Python %s)\n\n%s\n" % (
        ".".join(str(x) for x in bl_info["version"]), bpy.app.version_string,
        __import__("sys").version.split()[0], "\n\n".join(REG_ERRORS))
    print("[Wajeeha] REGISTRATION PROBLEMS:\n" + text)
    try:
        folder = os.path.join(os.path.expanduser("~"), "Wajeeha3D_Blender")
        if not os.path.isdir(folder):
            os.makedirs(folder)
        with open(os.path.join(folder, "registration_error.txt"), "w") as fh:
            fh.write(text)
    except Exception:
        pass


def register():
    import traceback
    del REG_ERRORS[:]
    for c in CLASSES:
        try:
            bpy.utils.register_class(c)
        except Exception:
            REG_ERRORS.append("register_class(%s) failed:\n%s" % (c.__name__, traceback.format_exc()))
    try:
        bpy.types.Scene.wajeeha = PointerProperty(type=WJ_Props)
    except Exception:
        REG_ERRORS.append("Scene.wajeeha PointerProperty failed:\n%s" % traceback.format_exc())
    if REG_ERRORS:
        _report_registration_problems()


def unregister():
    STATE.cancel.set()
    try:
        del bpy.types.Scene.wajeeha
    except Exception:
        pass
    for c in reversed(CLASSES):
        try:
            bpy.utils.unregister_class(c)
        except Exception:
            pass
    if _previews["coll"] is not None:
        try:
            import bpy.utils.previews as pv
            pv.remove(_previews["coll"])
        except Exception:
            pass
        _previews["coll"] = None


if __name__ == "__main__":
    register()
