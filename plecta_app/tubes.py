"""Swept circular tubes and the file formats the app writes.

    S(s, theta) = [x(s), y(s), z] + r * (cos(theta) n(s) + sin(theta) e_z)

with n(s) the in-plane unit normal of the planar centreline -- the same sweep
PLECTA's depth stage exports, and the only place 3-D geometry is constructed.
The section is behind `section_fn` so a circle can later become an ellipse
without touching the callers.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Dict, Tuple

import numpy as np

from .depth import densify

PALETTE = [(31, 111, 178), (224, 122, 31), (46, 158, 107), (176, 58, 106),
           (124, 92, 196), (138, 106, 58), (212, 80, 135), (76, 163, 199),
           (154, 159, 31), (192, 57, 43), (59, 122, 87), (142, 68, 173)]


def _circular_section(theta: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
    return np.cos(theta), np.sin(theta)


def tube_mesh(centreline_xy: np.ndarray, z: float, radius: float,
              n_theta: int = 12, step: float = 2.0,
              section_fn=_circular_section):
    """(vertices (N, 3) float32, quad faces (M, 4) int32) for one instance."""
    points = densify(np.asarray(centreline_xy, dtype=np.float64), step=step)
    if len(points) < 2:
        return np.zeros((0, 3), np.float32), np.zeros((0, 4), np.int32)
    r = np.broadcast_to(np.asarray(radius, dtype=np.float64), (len(points),))
    tangent = np.gradient(points, axis=0)
    norm = np.hypot(tangent[:, 0], tangent[:, 1])
    norm[norm < 1e-9] = 1.0
    tangent = tangent / norm[:, None]
    normal = np.stack([-tangent[:, 1], tangent[:, 0]], axis=1)
    theta = np.linspace(0.0, 2.0 * np.pi, n_theta, endpoint=False)
    cu, sv = section_fn(theta)
    verts = np.empty((len(points), n_theta, 3), dtype=np.float64)
    verts[:, :, 0] = points[:, 0, None] + r[:, None] * cu[None, :] * normal[:, 0, None]
    verts[:, :, 1] = points[:, 1, None] + r[:, None] * cu[None, :] * normal[:, 1, None]
    verts[:, :, 2] = z + r[:, None] * sv[None, :]
    base0 = (np.arange(len(points) - 1) * n_theta)[:, None]
    base1 = base0 + n_theta
    t = np.arange(n_theta)[None, :]
    t2 = (t + 1) % n_theta
    faces = np.stack([base0 + t, base0 + t2, base1 + t2, base1 + t], axis=-1)
    return (verts.reshape(-1, 3).astype(np.float32),
            faces.reshape(-1, 4).astype(np.int32))


def scene_tubes(centrelines: Dict[int, np.ndarray], z: Dict[int, float],
                radii: Dict[int, float], n_theta: int = 12,
                step: float = 2.0) -> Dict[int, tuple]:
    return {i: tube_mesh(points, z.get(i, 0.0), radii.get(i, 5.0),
                         n_theta=n_theta, step=step)
            for i, points in centrelines.items()}


def export_ply(path: Path, meshes: Dict[int, tuple]) -> Path:
    """ASCII PLY of every tube, vertex-coloured by instance."""
    chunks_v, chunks_c, chunks_f = [], [], []
    offset = 0
    for slot, key in enumerate(sorted(meshes)):
        verts, faces = meshes[key]
        if not len(verts):
            continue
        chunks_v.append(verts)
        chunks_c.append(np.tile(np.asarray(PALETTE[slot % len(PALETTE)], np.uint8),
                                (len(verts), 1)))
        chunks_f.append(faces + offset)
        offset += len(verts)
    verts = np.concatenate(chunks_v) if chunks_v else np.zeros((0, 3))
    cols = np.concatenate(chunks_c) if chunks_c else np.zeros((0, 3), np.uint8)
    faces = np.concatenate(chunks_f) if chunks_f else np.zeros((0, 4), int)
    with open(path, "w", encoding="ascii", newline="\n") as handle:
        handle.write("ply\nformat ascii 1.0\n")
        handle.write(f"element vertex {len(verts)}\n")
        handle.write("property float x\nproperty float y\nproperty float z\n")
        handle.write("property uchar red\nproperty uchar green\nproperty uchar blue\n")
        handle.write(f"element face {len(faces)}\n")
        handle.write("property list uchar int vertex_indices\nend_header\n")
        for v, c in zip(verts, cols):
            handle.write(f"{v[0]:.3f} {v[1]:.3f} {v[2]:.3f} {c[0]} {c[1]} {c[2]}\n")
        for f in faces:
            handle.write(f"4 {f[0]} {f[1]} {f[2]} {f[3]}\n")
    return path


def export_obj(path: Path, meshes: Dict[int, tuple]) -> Path:
    """Wavefront OBJ, one named object per instance."""
    with open(path, "w", encoding="ascii", newline="\n") as handle:
        offset = 1
        for key in sorted(meshes):
            verts, faces = meshes[key]
            if not len(verts):
                continue
            handle.write(f"o instance_{key}\n")
            for v in verts:
                handle.write(f"v {v[0]:.3f} {v[1]:.3f} {v[2]:.3f}\n")
            for f in faces:
                handle.write(f"f {f[0] + offset} {f[1] + offset} "
                             f"{f[2] + offset} {f[3] + offset}\n")
            offset += len(verts)
    return path


def export_centerlines_csv(path: Path, result: dict) -> Path:
    """3-D centrelines, one row per point: the geometry without the mesh.

    Pixel columns are always written, because pixels are what was solved. When
    a pixel size is known the physical columns are added ALONGSIDE them rather
    than replacing them, so a wrong scale can never destroy the measurement.
    """
    from . import units

    scale = result.get("scale") or {}
    nm_per_px = float(scale.get("nm_per_px") or 0.0)
    unit = scale.get("unit") or "px"
    physical = bool(nm_per_px) and unit != "px"
    columns = "instance_id,layer,level,radius_px,point_index,x_px,y_px,z_px"
    if physical:
        columns += f",radius_{unit},x_{unit},y_{unit},z_{unit}"
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        if physical:
            handle.write(f"# pixel size {nm_per_px} nm ({scale.get('source')}); "
                         f"physical columns in {units.label(unit)}\n")
        handle.write(columns + "\n")
        for record in result["instances"]:
            iid, layer, radius, z = (record["id"], record["layer"],
                                     record["radius"], record["z"])
            level = record.get("level", layer)
            for index, (x, y) in enumerate(record["xy"]):
                row = f"{iid},{layer},{level},{radius},{index},{x},{y},{z}"
                if physical:
                    row += "".join(
                        f",{round(units.convert(value, nm_per_px, unit), 6)}"
                        for value in (radius, x, y, z))
                handle.write(row + "\n")
    return path


def export_result_json(path: Path, result: dict) -> Path:
    """The full result, minus nothing: instances, crossings and the report."""
    path.write_text(json.dumps(result, indent=1), encoding="utf-8")
    return path
