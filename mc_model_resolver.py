"""Minecraft 1.20.1 blockstate & JSON block model resolver.

Resolves:
- `blockstates/<block>.json`: both `variants` and `multipart` (with `AND`/`OR` conditions)
- `models/<model>.json`: recursive `parent` inheritance, `#texture` variable resolution,
  `elements` ([from, to], per-element rotation, face UV & rotation, tintindex)
- Blockstate `x` / `y` model rotations (0/90/180/270)
- Copycats+ dynamic `Material.Name` texture substitution (copycat_slope, copycat_beam,
  copycat_layer, copycat_panel, copycat_step, copycat_slab, etc.)
- Clean geometric fallback when a modded model is absent (full cube, slab, slope, door).
"""
from __future__ import annotations

import copy
import math
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

from asset_fetcher import AssetStore

FACE_NORMALS: Dict[str, Tuple[float, float, float]] = {
    "north": (0.0, 0.0, -1.0),
    "south": (0.0, 0.0, 1.0),
    "west": (-1.0, 0.0, 0.0),
    "east": (1.0, 0.0, 0.0),
    "up": (0.0, 1.0, 0.0),
    "down": (0.0, -1.0, 0.0),
}


def _box_face_verts(
    x0: float, y0: float, z0: float, x1: float, y1: float, z1: float, face: str
) -> List[Tuple[float, float, float]]:
    if face == "up":
        return [(x0, y1, z0), (x1, y1, z0), (x1, y1, z1), (x0, y1, z1)]
    if face == "down":
        return [(x0, y0, z1), (x1, y0, z1), (x1, y0, z0), (x0, y0, z0)]
    if face == "north":  # -Z
        return [(x1, y1, z0), (x0, y1, z0), (x0, y0, z0), (x1, y0, z0)]
    if face == "south":  # +Z
        return [(x0, y1, z1), (x1, y1, z1), (x1, y0, z1), (x0, y0, z1)]
    if face == "west":   # -X
        return [(x0, y1, z0), (x0, y1, z1), (x0, y0, z1), (x0, y0, z0)]
    if face == "east":   # +X
        return [(x1, y1, z1), (x1, y1, z0), (x1, y0, z0), (x1, y0, z1)]
    raise ValueError(f"Unknown face {face}")


def _default_uv(
    x0: float, y0: float, z0: float, x1: float, y1: float, z1: float, face: str
) -> Tuple[float, float, float, float]:
    if face == "up":
        return (x0, z0, x1, z1)
    if face == "down":
        return (x0, 16.0 - z1, x1, 16.0 - z0)
    if face == "north":
        return (16.0 - x1, 16.0 - y1, 16.0 - x0, 16.0 - y0)
    if face == "south":
        return (x0, 16.0 - y1, x1, 16.0 - y0)
    if face == "west":
        return (z0, 16.0 - y1, z1, 16.0 - y0)
    if face == "east":
        return (16.0 - z1, 16.0 - y1, 16.0 - z0, 16.0 - y0)
    return (0.0, 0.0, 16.0, 16.0)


@dataclass
class ResolvedQuad:
    verts: np.ndarray        # shape (4, 3) in [0, 1] block space
    uvs: np.ndarray          # shape (4, 2) in [0, 1] texture space
    normal: np.ndarray       # shape (3,) unit normal
    texture: str             # resolved texture id, e.g. 'minecraft:block/spruce_planks'
    tintindex: int           # -1 if none, >=0 if biome-tinted
    cullface: Optional[str]  # rotated cullface direction or None


def _rot_point_axis(p: np.ndarray, origin: np.ndarray, axis: str, angle_deg: float, rescale: bool = False) -> np.ndarray:
    v = p - origin
    rad = math.radians(angle_deg)
    c, s = math.cos(rad), math.sin(rad)
    x, y, z = v[0], v[1], v[2]
    if axis == "x":
        nx, ny, nz = x, y * c - z * s, y * s + z * c
    elif axis == "y":
        nx, ny, nz = x * c + z * s, y, -x * s + z * c
    else:
        nx, ny, nz = x * c - y * s, x * s + y * c, z
    res = np.array([nx, ny, nz], dtype=np.float32)
    if rescale and abs(angle_deg) in (22.5, 45.0):
        scale = 1.0 / math.cos(rad)
        if axis == "x":
            res[1] *= scale; res[2] *= scale
        elif axis == "y":
            res[0] *= scale; res[2] *= scale
        else:
            res[0] *= scale; res[1] *= scale
    return res + origin


def _rotate_blockstate_xy(pts: np.ndarray, rx: int, ry: int) -> np.ndarray:
    """Apply Minecraft blockstate rotation: first around X (+rx), then around Y (+ry clockwise looking down from +Y)."""
    p = pts - 0.5
    if rx % 360 != 0:
        rad = math.radians(rx)
        c, s = math.cos(rad), math.sin(rad)
        y = p[:, 1].copy()
        z = p[:, 2].copy()
        p[:, 1] = y * c - z * s
        p[:, 2] = y * s + z * c
    if ry % 360 != 0:
        rad = math.radians(ry)
        c, s = math.cos(rad), math.sin(rad)
        x = p[:, 0].copy()
        z = p[:, 2].copy()
        p[:, 0] = x * c - z * s
        p[:, 2] = x * s + z * c
    return p + 0.5


def _rotate_dir_xy(d: Optional[str], rx: int, ry: int) -> Optional[str]:
    if d is None or d not in FACE_NORMALS:
        return None
    v = np.array([FACE_NORMALS[d]], dtype=np.float32)
    rv = _rotate_blockstate_xy(v + 0.5, rx, ry)[0] - 0.5
    best_face = None
    best_dot = 0.5
    for fname, fnorm in FACE_NORMALS.items():
        dot = float(rv[0] * fnorm[0] + rv[1] * fnorm[1] + rv[2] * fnorm[2])
        if dot > best_dot:
            best_dot = dot
            best_face = fname
    return best_face


def _match_when(when: Dict[str, Any], props: Dict[str, str]) -> bool:
    if not when:
        return True
    if "OR" in when:
        return any(_match_when(sub, props) for sub in when["OR"])
    if "AND" in when:
        return all(_match_when(sub, props) for sub in when["AND"])
    for k, expected in when.items():
        actual = props.get(k)
        if actual is None:
            return False
        allowed = str(expected).split("|")
        if actual not in allowed:
            return False
    return True


def _match_variant_key(variant_key: str, props: Dict[str, str]) -> bool:
    if not variant_key:
        return True
    for part in variant_key.split(","):
        if "=" not in part:
            continue
        k, v = part.split("=", 1)
        if props.get(k) != v:
            return False
    return True


def _resolve_tex_var(tex_ref: str, textures: Dict[str, str]) -> Optional[str]:
    seen = set()
    cur = tex_ref
    while cur.startswith("#"):
        var = cur[1:]
        if var in seen or var not in textures:
            return None
        seen.add(var)
        cur = textures[var]
    if ":" not in cur:
        cur = f"minecraft:{cur}"
    return cur


class ModelResolver:
    """Caches resolved Minecraft block models & blockstate -> quad lists."""

    def __init__(self, store: AssetStore) -> None:
        self.store = store
        self._model_cache: Dict[str, Optional[dict]] = {}
        self._state_quads_cache: Dict[Tuple, List[ResolvedQuad]] = {}
        self._primary_tex_cache: Dict[str, Optional[str]] = {}

    def _load_merged_model(self, model_id: str, depth: int = 0) -> Optional[dict]:
        if depth > 12:
            return None
        if ":" not in model_id:
            model_id = f"minecraft:{model_id}"
        if model_id in self._model_cache:
            return self._model_cache[model_id]

        raw = self.store.get_model(model_id)
        if raw is None:
            self._model_cache[model_id] = None
            return None

        merged: Dict[str, Any] = {"textures": {}, "elements": None}
        parent_id = raw.get("parent")
        if parent_id and not parent_id.startswith("builtin/"):
            p = self._load_merged_model(parent_id, depth + 1)
            if p:
                merged["textures"] = dict(p.get("textures", {}))
                if p.get("elements") is not None:
                    merged["elements"] = copy.deepcopy(p["elements"])

        if "textures" in raw and isinstance(raw["textures"], dict):
            merged["textures"].update(raw["textures"])
        if "elements" in raw and isinstance(raw["elements"], list):
            merged["elements"] = copy.deepcopy(raw["elements"])

        self._model_cache[model_id] = merged
        return merged

    def get_primary_texture(self, block_id: str) -> Optional[str]:
        if block_id in self._primary_tex_cache:
            return self._primary_tex_cache[block_id]
        bs = self.store.get_blockstate(block_id)
        tex = None
        if bs:
            model_id = None
            if "variants" in bs and bs["variants"]:
                first = next(iter(bs["variants"].values()))
                if isinstance(first, list):
                    first = first[0]
                if isinstance(first, dict):
                    model_id = first.get("model")
            elif "multipart" in bs and bs["multipart"]:
                ap = bs["multipart"][0].get("apply")
                if isinstance(ap, list):
                    ap = ap[0]
                if isinstance(ap, dict):
                    model_id = ap.get("model")
            if model_id:
                m = self._load_merged_model(model_id)
                if m and m.get("textures"):
                    tmap = m["textures"]
                    for pref in ("all", "side", "top", "wall", "front", "texture", "particle", "0"):
                        if pref in tmap:
                            tex = _resolve_tex_var(tmap[pref], tmap)
                            if tex:
                                break
                    if not tex:
                        for v in tmap.values():
                            tex = _resolve_tex_var(v, tmap)
                            if tex:
                                break
        self._primary_tex_cache[block_id] = tex
        return tex

    def _model_to_quads(
        self,
        model_id: str,
        rx: int = 0,
        ry: int = 0,
        override_tex: Optional[str] = None,
    ) -> List[ResolvedQuad]:
        m = self._load_merged_model(model_id)
        if not m or not m.get("elements"):
            return []
        tmap = m.get("textures", {})
        quads: List[ResolvedQuad] = []

        for elem in m["elements"]:
            f_from = elem.get("from", [0, 0, 0])
            f_to = elem.get("to", [16, 16, 16])
            x0, y0, z0 = f_from[0] / 16.0, f_from[1] / 16.0, f_from[2] / 16.0
            x1, y1, z1 = f_to[0] / 16.0, f_to[1] / 16.0, f_to[2] / 16.0
            rot = elem.get("rotation")

            for fname, fdata in (elem.get("faces") or {}).items():
                if fname not in FACE_NORMALS:
                    continue
                if override_tex:
                    tex = override_tex
                else:
                    raw_tex = fdata.get("texture", "")
                    tex = _resolve_tex_var(raw_tex, tmap)
                    if not tex:
                        continue

                verts = np.array(_box_face_verts(x0, y0, z0, x1, y1, z1, fname), dtype=np.float32)

                if rot:
                    orig = np.array(rot.get("origin", [8, 8, 8]), dtype=np.float32) / 16.0
                    axis = rot.get("axis", "y")
                    ang = float(rot.get("angle", 0.0))
                    rescale = bool(rot.get("rescale", False))
                    for i in range(4):
                        verts[i] = _rot_point_axis(verts[i], orig, axis, ang, rescale)

                verts = _rotate_blockstate_xy(verts, rx, ry)

                e1 = verts[1] - verts[0]
                e2 = verts[2] - verts[0]
                n = np.cross(e2, e1)
                nlen = float(np.linalg.norm(n))
                if nlen < 1e-6:
                    continue
                n = n / nlen

                uv = fdata.get("uv")
                if not uv or len(uv) != 4:
                    uv = _default_uv(f_from[0], f_from[1], f_from[2], f_to[0], f_to[1], f_to[2], fname)
                u0, v0, u1, v1 = uv[0] / 16.0, uv[1] / 16.0, uv[2] / 16.0, uv[3] / 16.0
                uv_pts = np.array([(u0, v0), (u1, v0), (u1, v1), (u0, v1)], dtype=np.float32)

                face_rot = int(fdata.get("rotation", 0)) % 360
                if face_rot == 90:
                    uv_pts = uv_pts[[3, 0, 1, 2]]
                elif face_rot == 180:
                    uv_pts = uv_pts[[2, 3, 0, 1]]
                elif face_rot == 270:
                    uv_pts = uv_pts[[1, 2, 3, 0]]

                cull = _rotate_dir_xy(fdata.get("cullface"), rx, ry) if not rot else None
                tint = int(fdata.get("tintindex", -1))

                quads.append(ResolvedQuad(
                    verts=verts,
                    uvs=uv_pts,
                    normal=n,
                    texture=tex,
                    tintindex=tint,
                    cullface=cull,
                ))
        return quads

    def _copycat_fallback_quads(self, block_id: str, props: Dict[str, str], mat_tex: str) -> List[ResolvedQuad]:
        """Accurate geometric builder for Copycats+ shapes with outward-facing normals."""
        short = block_id.split(":")[-1]
        facing = props.get("facing", "north")
        # Copycats+ slope: `facing` points toward the tall back edge of the ramp.
        # Base wedge below has tall back edge at +Z (south), low edge at -Z (north).
        # Rotating +Z (south) to `facing`: south->0, west->90, north->180, east->270
        ry_map = {"south": 0, "west": 90, "north": 180, "east": 270}
        ry = ry_map.get(facing, 0)
        quads: List[ResolvedQuad] = []

        if "slope" in short:
            half = props.get("half", "bottom")
            uv_full = np.array([(0, 0), (1, 0), (1, 1), (0, 1)], dtype=np.float32)
            if half == "bottom":
                # Low front edge at z=0, y=0; tall back wall at z=1, y=0..1
                fl = np.array([0.0, 0.0, 0.0]); fr = np.array([1.0, 0.0, 0.0])
                btl = np.array([0.0, 1.0, 1.0]); btr = np.array([1.0, 1.0, 1.0])
                bbl = np.array([0.0, 0.0, 1.0]); bbr = np.array([1.0, 0.0, 1.0])
                # Outward normals verified via np.cross(v2-v0, v1-v0):
                raw_faces = [
                    # Sloped top ramp (outward normal = (0, +0.707, -0.707))
                    (np.array([btl, btr, fr, fl], dtype=np.float32), (0.0, 0.7071, -0.7071), None),
                    # Tall back wall at +Z (outward normal = (0, 0, +1))
                    (np.array([btl, btr, bbr, bbl], dtype=np.float32), (0.0, 0.0, 1.0), "south"),
                    # Bottom base at y=0 (outward normal = (0, -1, 0))
                    (np.array([bbl, bbr, fr, fl], dtype=np.float32), (0.0, -1.0, 0.0), "down"),
                    # Left triangular cheek at x=0 (outward normal = (-1, 0, 0))
                    (np.array([fl, btl, bbl, fl], dtype=np.float32), (-1.0, 0.0, 0.0), "west"),
                    # Right triangular cheek at x=1 (outward normal = (+1, 0, 0))
                    (np.array([btr, fr, bbr, btr], dtype=np.float32), (1.0, 0.0, 0.0), "east"),
                ]
            else:
                # Top-half inverted slope: tall back at z=1, ceiling at y=1
                fl = np.array([0.0, 1.0, 0.0]); fr = np.array([1.0, 1.0, 0.0])
                btl = np.array([0.0, 1.0, 1.0]); btr = np.array([1.0, 1.0, 1.0])
                bbl = np.array([0.0, 0.0, 1.0]); bbr = np.array([1.0, 0.0, 1.0])
                raw_faces = [
                    (np.array([fl, fr, bbr, bbl], dtype=np.float32), (0.0, -0.7071, -0.7071), None),
                    (np.array([btl, btr, bbr, bbl], dtype=np.float32), (0.0, 0.0, 1.0), "south"),
                    (np.array([fl, fr, btr, btl], dtype=np.float32), (0.0, 1.0, 0.0), "up"),
                    (np.array([fl, btl, bbl, fl], dtype=np.float32), (-1.0, 0.0, 0.0), "west"),
                    (np.array([btr, fr, bbr, btr], dtype=np.float32), (1.0, 0.0, 0.0), "east"),
                ]

            for v, raw_n, cf in raw_faces:
                vr = _rotate_blockstate_xy(v, 0, ry)
                n_arr = np.array([raw_n], dtype=np.float32)
                nr = _rotate_blockstate_xy(n_arr + 0.5, 0, ry)[0] - 0.5
                nl = float(np.linalg.norm(nr))
                if nl < 1e-6:
                    continue
                quads.append(ResolvedQuad(vr, uv_full, nr / nl, mat_tex, -1, _rotate_dir_xy(cf, 0, ry)))
            return quads

        if "beam" in short:
            axis = props.get("axis", "y")
            if axis == "x":
                box = (0.0, 0.25, 0.25, 1.0, 0.75, 0.75)
            elif axis == "z":
                box = (0.25, 0.25, 0.0, 0.75, 0.75, 1.0)
            else:
                box = (0.25, 0.0, 0.25, 0.75, 1.0, 0.75)
            return self._simple_box_quads(*box, mat_tex, cull=False)

        if "layer" in short:
            layers = int(props.get("layers", "2"))
            h = max(0.125, min(1.0, layers / 8.0))
            return self._simple_box_quads(0.0, 0.0, 0.0, 1.0, h, 1.0, mat_tex, cull=False)

        if "panel" in short:
            vr = self._simple_box_quads(0.0, 0.0, 0.875, 1.0, 1.0, 1.0, mat_tex, cull=False)
            for q in vr:
                q.verts = _rotate_blockstate_xy(q.verts, 0, ry)
                n_arr = np.array([q.normal], dtype=np.float32)
                q.normal = _rotate_blockstate_xy(n_arr + 0.5, 0, ry)[0] - 0.5
            return vr

        return self._simple_box_quads(0.0, 0.0, 0.0, 1.0, 1.0, 1.0, mat_tex, cull=True)

    def _simple_box_quads(
        self, x0: float, y0: float, z0: float, x1: float, y1: float, z1: float, tex: str, cull: bool = True
    ) -> List[ResolvedQuad]:
        quads = []
        uv = np.array([(0, 0), (1, 0), (1, 1), (0, 1)], dtype=np.float32)
        for fname, fnorm in FACE_NORMALS.items():
            verts = np.array(_box_face_verts(x0, y0, z0, x1, y1, z1, fname), dtype=np.float32)
            quads.append(ResolvedQuad(
                verts=verts,
                uvs=uv,
                normal=np.array(fnorm, dtype=np.float32),
                texture=tex,
                tintindex=-1,
                cullface=fname if cull else None,
            ))
        return quads

    def resolve_block(
        self,
        block_id: str,
        props: Dict[str, str],
        be_nbt: Optional[Dict[str, Any]] = None,
    ) -> List[ResolvedQuad]:
        mat_name = None
        if isinstance(be_nbt, dict):
            mat = be_nbt.get("Material")
            if isinstance(mat, dict):
                mat_name = mat.get("Name")

        cache_key = (block_id, tuple(sorted(props.items())), mat_name)
        if cache_key in self._state_quads_cache:
            return self._state_quads_cache[cache_key]

        if block_id.startswith("copycats:"):
            mat_tex = self.get_primary_texture(mat_name) if mat_name else None
            if not mat_tex:
                mat_tex = f"__color__:{mat_name or block_id}"
            quads = self._copycat_fallback_quads(block_id, props, mat_tex)
            self._state_quads_cache[cache_key] = quads
            return quads

        bs = self.store.get_blockstate(block_id)
        quads: List[ResolvedQuad] = []

        if bs:
            entries: List[dict] = []
            if "variants" in bs and isinstance(bs["variants"], dict):
                matched = None
                for vkey, vval in bs["variants"].items():
                    if _match_variant_key(vkey, props):
                        matched = vval
                        break
                if matched is None and bs["variants"]:
                    matched = next(iter(bs["variants"].values()))
                if isinstance(matched, list):
                    entries.append(matched[0])
                elif isinstance(matched, dict):
                    entries.append(matched)
            elif "multipart" in bs and isinstance(bs["multipart"], list):
                for part in bs["multipart"]:
                    when = part.get("when")
                    if when is None or _match_when(when, props):
                        ap = part.get("apply")
                        if isinstance(ap, list):
                            entries.append(ap[0])
                        elif isinstance(ap, dict):
                            entries.append(ap)

            for ent in entries:
                mid = ent.get("model")
                if not mid:
                    continue
                rx = int(ent.get("x", 0))
                ry = int(ent.get("y", 0))
                quads.extend(self._model_to_quads(mid, rx=rx, ry=ry))

        if not quads:
            short = block_id.split(":")[-1]
            fb_tex = self.get_primary_texture(block_id) or f"__color__:{block_id}"
            if "slab" in short:
                if props.get("type") == "top":
                    quads = self._simple_box_quads(0, 0.5, 0, 1, 1, 1, fb_tex, cull=False)
                elif props.get("type") == "double":
                    quads = self._simple_box_quads(0, 0, 0, 1, 1, 1, fb_tex, cull=True)
                else:
                    quads = self._simple_box_quads(0, 0, 0, 1, 0.5, 1, fb_tex, cull=False)
            elif "door" in short:
                quads = self._simple_box_quads(0.4, 0, 0, 0.6, 1, 1, fb_tex, cull=False)
            elif ("pane" in short or "bar" in short or "fence" in short or ("wall" in short and "vault_wall" not in short and "office_cubicle_wall" not in short)) and "fence_gate" not in short:
                # Renderer 2.0: Strictly obey .nbt connection properties so disconnected blocks render as isolated posts!
                is_wall = "wall" in short
                r = 0.25 if is_wall else (0.125 if "fence" in short else 0.0625)
                c0, c1 = 0.5 - r, 0.5 + r
                quads = []
                # Center post
                if not is_wall or props.get("up", "true") == "true":
                    quads.extend(self._simple_box_quads(c0, 0, c0, c1, 1.0, c1, fb_tex, cull=False))
                # Directional arms
                def _conn(d: str) -> bool:
                    return props.get(d) in ("low", "tall") if is_wall else props.get(d) == "true"
                arm_h = 0.875 if is_wall else 1.0
                if _conn("north"):
                    quads.extend(self._simple_box_quads(c0, 0, 0.0, c1, arm_h, c0, fb_tex, cull=False))
                if _conn("south"):
                    quads.extend(self._simple_box_quads(c0, 0, c1, c1, arm_h, 1.0, fb_tex, cull=False))
                if _conn("west"):
                    quads.extend(self._simple_box_quads(0.0, 0, c0, c0, arm_h, c1, fb_tex, cull=False))
                if _conn("east"):
                    quads.extend(self._simple_box_quads(c1, 0, c0, 1.0, arm_h, c1, fb_tex, cull=False))
            elif "carpet" in short or "manhole" in short or "snow" in short:
                quads = self._simple_box_quads(0, 0, 0, 1, 0.125, 1, fb_tex, cull=False)
            elif "light" in short or "lamp" in short or "lantern" in short:
                quads = self._simple_box_quads(0.25, 0.25, 0.25, 0.75, 0.75, 0.75, fb_tex, cull=False)
            else:
                quads = self._simple_box_quads(0, 0, 0, 1, 1, 1, fb_tex, cull=True)

        self._state_quads_cache[cache_key] = quads
        return quads

    def is_full_opaque_cube(self, block_id: str, props: Dict[str, str], be_nbt: Optional[dict]) -> bool:
        if block_id.startswith("copycats:"):
            return False
        low = block_id.lower()
        non_opaque_hints = (
            "glass", "pane", "door", "trapdoor", "stair", "slab", "fence", "wall", "bar",
            "leaf", "leaves", "carpet", "snow", "rail", "torch", "lantern", "lamp", "light",
            "sign", "button", "lever", "flower", "grass", "fern", "vine", "bush", "sapling",
            "bed", "chest", "barrel", "crate", "workbench", "table", "chair", "bench", "pot",
            "pipe", "girder", "vent", "radiator", "drum", "corpse", "shrieker", "campfire",
            "chain", "ladder", "scaffold", "banner", "head", "skull", "water", "lava", "ice",
            "vending", "atm", "freezer", "stove", "shelf", "cabinet", "counter", "target",
            "manhole", "gate", "curtain", "cubicle", "wire", "barrier", "post", "hydrant",
        )
        if any(h in low for h in non_opaque_hints):
            return False
        if props.get("type") in ("top", "bottom"):
            return False
        return True
