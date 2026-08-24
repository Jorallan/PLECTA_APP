"""Loopback HTTP API plus static hosting for the web UI.

Local-first and deliberately boring: threaded `http.server` bound to 127.0.0.1,
no framework, no build step, no writes outside the folder the user names. Runs
are synchronous -- the whole pipeline is fast enough that a job queue would be
more machinery than the work it manages.
"""
from __future__ import annotations

import io
import json
import threading
import traceback
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict
from urllib.parse import parse_qs, urlparse

from . import presets
from . import render_sem
from . import scene as scene_io
from . import tubes
from .pipeline import Engine, tube_inputs
from .settings import CATALOG, Settings, coerce

APP_VERSION = "1.0.0"
ROOT = Path(__file__).resolve().parent.parent
WEB_ROOT = ROOT / "web"
CONTENT_TYPES = {".html": "text/html; charset=utf-8",
                 ".js": "text/javascript; charset=utf-8",
                 ".css": "text/css; charset=utf-8",
                 ".json": "application/json; charset=utf-8",
                 ".png": "image/png",
                 ".svg": "image/svg+xml"}

_engine = Engine()
_lock = threading.Lock()
_image_cache: Dict[str, bytes] = {}


def _background_png(path: Path, max_side: int = 1600) -> bytes:
    """8-bit PNG of the registered grayscale, downscaled for the 2-D view."""
    key = f"{path}|{path.stat().st_mtime_ns}|{max_side}"
    cached = _image_cache.get(key)
    if cached is not None:
        return cached
    import numpy as np
    from PIL import Image

    array = scene_io.read_gray(path)
    image = Image.fromarray((np.clip(array, 0.0, 1.0) * 255.0).astype("uint8"), "L")
    if max(image.size) > max_side:
        scale = max_side / max(image.size)
        image = image.resize((max(1, int(image.width * scale)),
                              max(1, int(image.height * scale))),
                             Image.BILINEAR)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG", optimize=False)
    payload = buffer.getvalue()
    _image_cache.clear()            # one background at a time is enough
    _image_cache[key] = payload
    return payload


_PICKERS = {
    "scene": ("Choose a scene file",
              [("All supported", "*_centerlines.json *.npz *.tif *.tiff *.png"),
               ("Centrelines JSON", "*_centerlines.json"),
               ("Multilabel NPZ", "*.npz"),
               ("Label / mask / stack image", "*.tif *.tiff *.png *.bmp"),
               ("All files", "*.*")]),
    "image": ("Choose the registered grayscale",
              [("Images", "*.tif *.tiff *.png *.jpg *.jpeg *.bmp"),
               ("All files", "*.*")]),
    "config": ("Choose a tuned grouping configuration",
               [("PLECTA tuned config", "*.yaml *.yml"),
                ("All files", "*.*")]),
    "mask": ("Choose the binary mask",
             [("Mask image", "*.png *.tif *.tiff *.bmp"),
              ("All files", "*.*")]),
    "gt": ("Choose the ground-truth instances",
           [("Overlap-aware multilabel", "*.npz"),
            ("Label image", "*.tif *.tiff *.png"),
            ("All files", "*.*")]),
}


def _presets(payload: Dict[str, Any]) -> dict:
    """The parameter sets on offer, and where they were looked for.

    The folders are derived from the scene rather than remembered by the
    server: a set belongs to a dataset, so what is on offer follows whatever
    is loaded. `extra` carries folders the user browsed to in this session,
    which the page owns because the server keeps no session.
    """
    folders = presets.search_folders(payload.get("scene") or "",
                                     payload.get("image") or "")
    for extra in payload.get("extra") or []:
        folder = presets.folder_of(extra)
        if folder is not None and folder not in folders:
            folders.append(folder)
    return {"folders": [str(f) for f in folders],
            "presets": presets.listing(folders)}


def _save_preset(payload: Dict[str, Any]) -> dict:
    """Write a named set. The folder is the one the user named, or the scene's."""
    folder = payload.get("dir") or presets.folder_of(payload.get("scene") or "")
    if not folder:
        raise ValueError("no folder to save the parameter set in")
    return {"preset": presets.save(
        folder,
        name=str(payload.get("name") or ""),
        settings=coerce(payload.get("settings")).to_dict(),
        config_path=payload.get("config_path") or None,
        tuning=payload.get("tuning") or None)}


def _pick(kind: str, start: str = "") -> dict:
    """A native Windows dialog, opened by the local process that serves the UI.

    The app is local-first and the browser cannot hand back a real path, so the
    picker has to live on this side. Tk is created and destroyed per call so a
    cancelled dialog leaves nothing behind.
    """
    import tkinter as tk
    from tkinter import filedialog

    initial = ""
    if start:
        candidate = Path(start).expanduser()
        initial = str(candidate if candidate.is_dir() else candidate.parent)

    root = tk.Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    try:
        if kind in ("folder", "preset_dir"):
            chosen = filedialog.askdirectory(
                parent=root, initialdir=initial or None,
                title=("Choose a folder to look for parameter sets in"
                       if kind == "preset_dir" else "Choose a scene folder"))
        else:
            title, filetypes = _PICKERS.get(kind, _PICKERS["scene"])
            chosen = filedialog.askopenfilename(parent=root, initialdir=initial or None,
                                                title=title, filetypes=filetypes)
    finally:
        root.destroy()
    return {"path": str(Path(chosen)) if chosen else None}


def _render_png(payload: Dict[str, Any]) -> tuple:
    """Re-render a finished reconstruction as an SEM-like image.

    Returns (png bytes, difference metrics). The render never touches the
    reconstruction -- it reads the result the same way an export does.
    """
    import numpy as np
    from PIL import Image

    settings = coerce(payload.get("settings"))
    params = render_sem.RenderParams(**_render_fields(payload))
    with _lock:
        result = _engine.run(settings)
        scene = _engine.load_scene(settings.scene_path, settings.image_path,
                                   settings.grouping_config_path)
    reference = (scene_io.read_gray(scene.image_path)
                 if scene.image_path is not None else None)
    image = render_sem.render(result, params, reference=reference)
    metrics = render_sem.difference(image, reference) if reference is not None else {}
    buffer = io.BytesIO()
    Image.fromarray((np.clip(image, 0, 1) * 255).astype("uint8"), "L").save(
        buffer, format="PNG")
    return buffer.getvalue(), metrics


def _tune(payload: Dict[str, Any]) -> dict:
    """Fit the render to the input SEM and report both scores.

    The untuned score is kept and returned alongside, because after tuning the
    correlation is an in-sample fit of the appearance model and no longer an
    independent check on the reconstruction.
    """
    settings = coerce(payload.get("settings"))
    with _lock:
        result = _engine.run(settings)
        scene = _engine.load_scene(settings.scene_path, settings.image_path,
                                   settings.grouping_config_path)
    if scene.image_path is None:
        raise ValueError("tuning needs a registered grayscale to fit against")
    reference = scene_io.read_gray(scene.image_path)
    before = render_sem.RenderParams(**_render_fields(payload))
    tuned, info = render_sem.tune(result, reference, before)
    return {"params": {k: getattr(tuned, k) for k in render_sem.RenderParams.__dataclass_fields__},
            "before": render_sem.difference(
                render_sem.render(result, before, reference=reference), reference),
            "after": render_sem.difference(
                render_sem.render(result, tuned, reference=reference), reference),
            "info": info}


def _render_fields(payload: Dict[str, Any]) -> Dict[str, Any]:
    given = payload.get("render")
    if not isinstance(given, dict):
        return {}
    return {name: given[name]
            for name in render_sem.RenderParams.__dataclass_fields__ if name in given}


def _export(payload: Dict[str, Any]) -> dict:
    settings = coerce(payload.get("settings"))
    formats = [str(f) for f in payload.get("formats") or ["json"]]
    out_dir = Path(payload.get("out_dir") or (ROOT / "exports")).expanduser()
    out_dir.mkdir(parents=True, exist_ok=True)
    n_theta = max(3, min(32, int(payload.get("tube_sides") or 12)))
    with _lock:
        result = _engine.run(settings)
    stem = result["scene"]["name"] or "scene"
    written = []
    meshes = None
    if {"ply", "obj"} & set(formats):
        centrelines, z, radii = tube_inputs(result)
        meshes = tubes.scene_tubes(centrelines, z, radii, n_theta=n_theta)
    for fmt in formats:
        if fmt == "json":
            written.append(tubes.export_result_json(out_dir / f"{stem}_depth.json", result))
        elif fmt == "csv":
            written.append(tubes.export_centerlines_csv(out_dir / f"{stem}_centerlines3d.csv", result))
        elif fmt == "ply" and meshes is not None:
            written.append(tubes.export_ply(out_dir / f"{stem}_tubes.ply", meshes))
        elif fmt == "obj" and meshes is not None:
            written.append(tubes.export_obj(out_dir / f"{stem}_tubes.obj", meshes))
        elif fmt == "sem":
            png, metrics = _render_png(payload)
            target = out_dir / f"{stem}_resem.png"
            target.write_bytes(png)
            written.append(target)
            result["report"]["resem_vs_input"] = metrics
    return {"out_dir": str(out_dir), "files": [str(p) for p in written],
            "report": result["report"]}


class Handler(BaseHTTPRequestHandler):
    server_version = f"PLECTA_APP/{APP_VERSION}"

    def log_message(self, fmt, *args):          # quieter console
        return

    # -- plumbing ----------------------------------------------------------

    def _send(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, payload: Any, status: int = 200) -> None:
        self._send(status, json.dumps(payload).encode("utf-8"),
                   "application/json; charset=utf-8")

    def _read_json(self) -> Dict[str, Any]:
        length = int(self.headers.get("Content-Length") or 0)
        if not length:
            return {}
        return json.loads(self.rfile.read(length).decode("utf-8"))

    def _static(self, path: str) -> None:
        relative = "index.html" if path in ("/", "") else path.lstrip("/")
        target = (WEB_ROOT / relative).resolve()
        if WEB_ROOT.resolve() not in target.parents or not target.is_file():
            self._send(404, b"not found", "text/plain; charset=utf-8")
            return
        self._send(200, target.read_bytes(),
                   CONTENT_TYPES.get(target.suffix, "application/octet-stream"))

    # -- routes ------------------------------------------------------------

    def do_GET(self) -> None:                   # noqa: N802
        parsed = urlparse(self.path)
        query = parse_qs(parsed.query)
        try:
            if parsed.path == "/api/catalog":
                self._json({"version": APP_VERSION,
                            "catalog": CATALOG,
                            "defaults": Settings().to_dict()})
            elif parsed.path == "/api/scene":
                scene = _engine.load_scene((query.get("path") or [""])[0],
                                           (query.get("image") or [""])[0],
                                           (query.get("config") or [""])[0])
                self._json(scene.summary())
            elif parsed.path == "/api/image":
                scene = _engine.load_scene((query.get("path") or [""])[0],
                                           (query.get("image") or [""])[0],
                                           (query.get("config") or [""])[0])
                if scene.image_path is None:
                    self._json({"error": "this scene has no grayscale image"}, 404)
                    return
                self._send(200, _background_png(scene.image_path), "image/png")
            elif parsed.path == "/api/presets":
                self._json(_presets({
                    "scene": (query.get("scene") or [""])[0],
                    "image": (query.get("image") or [""])[0],
                    "extra": query.get("extra") or []}))
            elif parsed.path == "/api/tune-grouping-status":
                from . import grouping_tune

                self._json(grouping_tune.status())
            else:
                self._static(parsed.path)
        except Exception as exc:                # surfaced, never swallowed
            self._json({"error": str(exc),
                        "trace": traceback.format_exc()}, 400)

    def do_POST(self) -> None:                  # noqa: N802
        parsed = urlparse(self.path)
        try:
            payload = self._read_json()
            if parsed.path == "/api/run":
                settings = coerce(payload.get("settings"))
                with _lock:
                    self._json(_engine.run(settings))
            elif parsed.path == "/api/export":
                self._json(_export(payload))
            elif parsed.path == "/api/render":
                png, metrics = _render_png(payload)
                self.send_response(200)
                self.send_header("Content-Type", "image/png")
                self.send_header("Content-Length", str(len(png)))
                self.send_header("X-Resem-Metrics", json.dumps(metrics))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(png)
            elif parsed.path == "/api/tune":
                self._json(_tune(payload))
            elif parsed.path == "/api/tune-grouping":
                # NOT /api/tune: that fits the RENDER to a grayscale image.
                # This adapts PLECTA's grouping parameters to a domain, runs
                # for minutes, and is therefore a job the page polls.
                from . import grouping_tune

                self._json(grouping_tune.start(
                    scenes=list(payload.get("scenes") or []),
                    out_path=str(payload.get("out") or ""),
                    # empty means "discover by convention" -- forcing names
                    # here would make every folder need renaming first
                    mask_name=str(payload.get("mask_name") or ""),
                    gt_name=str(payload.get("gt_name") or ""),
                    budget=int(payload.get("budget") or 300),
                    seed=int(payload.get("seed") or 0),
                    domain=str(payload.get("domain") or "")))
            elif parsed.path == "/api/presets/save":
                self._json(_save_preset(payload))
            elif parsed.path == "/api/presets/delete":
                presets.delete(str(payload.get("path") or ""))
                self._json({"ok": True})
            elif parsed.path == "/api/pick":
                # one dialog at a time: two native modals fighting for focus is
                # a hang waiting to happen
                with _lock:
                    self._json(_pick(str(payload.get("kind") or "scene"),
                                     str(payload.get("start") or "")))
            elif parsed.path == "/api/clear-cache":
                _engine.clear()
                self._json({"ok": True})
            else:
                # a running server that predates a new endpoint is the usual
                # cause here, and the message should say so rather than leave
                # the user checking their own typing
                self._json({"error": f"unknown endpoint {parsed.path} — this "
                                     f"server is PLECTA_APP {APP_VERSION}; if "
                                     "the page expects it, restart the app so "
                                     "it picks up the current code"}, 404)
        except Exception as exc:
            self._json({"error": str(exc),
                        "trace": traceback.format_exc()}, 400)


def serve(host: str = "127.0.0.1", port: int = 8770, open_browser: bool = True) -> None:
    httpd = ThreadingHTTPServer((host, port), Handler)
    url = f"http://{host}:{port}"
    print(f"PLECTA App {APP_VERSION} -> {url}   (Ctrl+C to stop)")
    if open_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nstopping")
    finally:
        httpd.server_close()
