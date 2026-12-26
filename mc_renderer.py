"""Real-texture Z-buffered 3D Minecraft structure renderer (NumPy + PIL).

Features:
- Crisp nearest-neighbor 16x16/32x32 Minecraft pixel textures (supports animated strip PNGs)
- True per-pixel Z-buffer (zero sorting artifacts on slopes, stairs, beams, fences)
- Alpha cutout (doors, leaves, iron bars, glass panes) + translucent alpha blending (stained glass)
- Grass/foliage biome tinting
- Directional sunlight + simple Voxel Ambient Occlusion + emissive glow (lamps/lanterns/campfires)
- Multi-view inspection sheet generator: 4-angle exterior + floor cutaways + front hero view
"""
from __future__ import annotations

import hashlib
import io
import math
from typing import Dict, List, Optional, Set, Tuple

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from asset_fetcher import AssetStore
from mc_model_resolver import FACE_NORMALS, ModelResolver, ResolvedQuad

EMISSIVE_HINTS = (
    "lantern", "glowstone", "sea_lantern", "shroomlight", "redstone_lamp",
    "halogen_light", "campfire", "torch", "magma", "ochre_froglight",
    "pearlescent_froglight", "verdant_froglight", "radiator", "blaze", "fire",
)

TRANSLUCENT_HINTS = ("stained_glass", "tinted_glass", "ice", "water", "slime_block", "honey_block")

# Biome tint RGB (plains/taiga lush green)
GRASS_TINT = np.array([0.56, 0.78, 0.36], dtype=np.float32)
FOLIAGE_TINT = np.array([0.46, 0.72, 0.30], dtype=np.float32)


def _deterministic_color(key: str) -> Tuple[int, int, int]:
    low = key.lower()
    if "asphalt" in low or "tar" in low:
        return (52, 54, 58)
    if "concrete" in low or "stone" in low or "vault" in low:
        return (138, 140, 142)
    if "wood" in low or "plank" in low or "crate" in low:
        return (150, 112, 74)
    if "glass" in low:
        return (165, 210, 225)
    if "iron" in low or "steel" in low or "metal" in low or "metro" in low:
        return (110, 118, 126)
    if "light" in low or "lamp" in low or "halogen" in low:
        return (245, 232, 168)
    if "red" in low or "brick" in low or "drum" in low:
        return (156, 76, 66)
    h = hashlib.md5(key.encode("utf-8")).digest()
    return (90 + h[0] % 110, 90 + h[1] % 110, 90 + h[2] % 110)


class TextureBank:
    """Loads & caches RGBA numpy textures (cropped to first frame if animated strip)."""

    def __init__(self, store: AssetStore) -> None:
        self.store = store
        self._cache: Dict[str, np.ndarray] = {}
        self.real_loaded = 0
        self.fallback_used: Set[str] = set()

    def get(self, tex_id: str) -> np.ndarray:
        if tex_id in self._cache:
            return self._cache[tex_id]

        arr: Optional[np.ndarray] = None
        if not tex_id.startswith("__color__:"):
            raw = self.store.get_texture_bytes(tex_id)
            if raw:
                try:
                    im = Image.open(io.BytesIO(raw)).convert("RGBA")
                    w, h = im.size
                    # Animated vertical strip textures (e.g. 16x512): crop top square frame
                    if h > w and h % w == 0:
                        im = im.crop((0, 0, w, w))
                    arr = np.asarray(im, dtype=np.uint8)
                    self.real_loaded += 1
                except Exception:
                    arr = None

        if arr is None:
            self.fallback_used.add(tex_id)
            r, g, b = _deterministic_color(tex_id)
            arr = np.zeros((16, 16, 4), dtype=np.uint8)
            arr[:, :, 0] = r
            arr[:, :, 1] = g
            arr[:, :, 2] = b
            arr[:, :, 3] = 255
            # Subtle pixel border so fallback blocks still read as MC blocks
            arr[0, :, :3] = np.clip(arr[0, :, :3].astype(int) - 18, 0, 255)
            arr[-1, :, :3] = np.clip(arr[-1, :, :3].astype(int) - 18, 0, 255)
            arr[:, 0, :3] = np.clip(arr[:, 0, :3].astype(int) - 18, 0, 255)
            arr[:, -1, :3] = np.clip(arr[:, -1, :3].astype(int) - 18, 0, 255)

        self._cache[tex_id] = arr
        return arr


class StructureRenderer:
    """Z-buffered real-texture orthographic 3D renderer for Minecraft structures."""

    def __init__(self, store: AssetStore) -> None:
        self.store = store
        self.resolver = ModelResolver(store)
        self.texbank = TextureBank(store)

    def _build_scene_quads(
        self,
        blocks: Dict[Tuple[int, int, int], Dict],
        y_max: Optional[int] = None,
    ) -> Tuple[List[Tuple[np.ndarray, np.ndarray, np.ndarray, str, float, Optional[np.ndarray], bool]], List[Tuple]]:
        """Collect visible (opaque/cutout, translucent) quads with hidden-face culling and AO."""
        opaque_set: Set[Tuple[int, int, int]] = set()
        for pos, info in blocks.items():
            if y_max is not None and pos[1] > y_max:
                continue
            if self.resolver.is_full_opaque_cube(info["name"], info["props"], info.get("nbt")):
                opaque_set.add(pos)

        neighbor_offsets = {
            "north": (0, 0, -1),
            "south": (0, 0, 1),
            "west": (-1, 0, 0),
            "east": (1, 0, 0),
            "up": (0, 1, 0),
            "down": (0, -1, 0),
        }

        opaque_quads = []
        trans_quads = []

        # Sun direction (normalized): warm afternoon light from front-top-right
        sun = np.array([0.48, 0.78, 0.40], dtype=np.float32)
        sun /= np.linalg.norm(sun)

        for pos, info in blocks.items():
            bx, by, bz = pos
            if y_max is not None and by > y_max:
                continue
            name = info["name"]
            low_name = name.lower()
            is_emissive = any(h in low_name for h in EMISSIVE_HINTS)
            if is_emissive and info["props"].get("lit") == "false":
                is_emissive = False
            is_translucent = any(h in low_name for h in TRANSLUCENT_HINTS)

            quads = self.resolver.resolve_block(name, info["props"], info.get("nbt"))
            if not quads:
                continue

            # Simple 6-neighbor AO factor for crevices
            occ = 0
            for dx, dy, dz in ((1, 0, 0), (-1, 0, 0), (0, 0, 1), (0, 0, -1), (0, 1, 0)):
                if (bx + dx, by + dy, bz + dz) in opaque_set:
                    occ += 1
            base_ao = 1.0 - 0.045 * occ

            offset = np.array([bx, by, bz], dtype=np.float32)

            for q in quads:
                if q.cullface is not None:
                    dx, dy, dz = neighbor_offsets[q.cullface]
                    if (bx + dx, by + dy, bz + dz) in opaque_set:
                        continue

                w_verts = q.verts + offset
                # Shading: directional sunlight + ambient + subtle Voxel AO
                ndotl = max(0.0, float(np.dot(q.normal, sun)))
                if is_emissive:
                    shade = 1.15
                else:
                    # Extra subtle axis bias so East/West/North/South walls always read distinctly
                    axis_shade = 0.56 + 0.44 * ndotl
                    if q.normal[1] < -0.5:
                        axis_shade *= 0.72
                    elif abs(q.normal[0]) > 0.5:
                        axis_shade *= 0.92
                    shade = max(0.32, min(1.08, axis_shade * base_ao))

                tint = None
                if q.tintindex >= 0:
                    tint = FOLIAGE_TINT if ("leaves" in low_name or "vine" in low_name) else GRASS_TINT

                item = (w_verts, q.uvs, q.normal, q.texture, shade, tint, is_translucent)
                if is_translucent:
                    trans_quads.append(item)
                else:
                    opaque_quads.append(item)

        return opaque_quads, trans_quads

    def render_view(
        self,
        size: Tuple[int, int, int],
        blocks: Dict[Tuple[int, int, int], Dict],
        yaw_deg: float = 45.0,
        pitch_deg: float = 30.0,
        width: int = 720,
        height: int = 560,
        y_max: Optional[int] = None,
        bg_top: Tuple[int, int, int] = (205, 224, 242),
        bg_bot: Tuple[int, int, int] = (236, 242, 248),
        label: str = "",
    ) -> Image.Image:
        """Render a single real-texture orthographic 3D view with per-pixel Z-buffer."""
        opaque_quads, trans_quads = self._build_scene_quads(blocks, y_max=y_max)

        # Camera basis (orthographic looking at structure center)
        cx, cy, cz = size[0] * 0.5, (y_max if y_max is not None else size[1]) * 0.5, size[2] * 0.5
        center = np.array([cx, cy, cz], dtype=np.float32)

        yaw = math.radians(yaw_deg)
        pitch = math.radians(pitch_deg)

        # Forward (camera -> target), Right, Up
        fwd = np.array([
            -math.sin(yaw) * math.cos(pitch),
            -math.sin(pitch),
            -math.cos(yaw) * math.cos(pitch),
        ], dtype=np.float32)
        world_up = np.array([0.0, 1.0, 0.0], dtype=np.float32)
        right = np.cross(fwd, world_up)
        right /= np.linalg.norm(right)
        up = np.cross(right, fwd)
        up /= np.linalg.norm(up)

        # Compute bounding box in camera space for tight auto-framing
        corners = np.array([
            [x, y, z]
            for x in (0.0, float(size[0]))
            for y in (0.0, float(y_max + 1 if y_max is not None else size[1]))
            for z in (0.0, float(size[2]))
        ], dtype=np.float32) - center

        cam_x = corners @ right
        cam_y = corners @ up
        span_x = float(cam_x.max() - cam_x.min()) + 0.5
        span_y = float(cam_y.max() - cam_y.min()) + 0.5
        scale = min((width * 0.94) / span_x, (height * 0.92) / span_y)
        off_x = width * 0.5 - ((cam_x.min() + cam_x.max()) * 0.5) * scale
        off_y = height * 0.52 + ((cam_y.min() + cam_y.max()) * 0.5) * scale

        # Background sky gradient
        fb = np.zeros((height, width, 3), dtype=np.float32)
        grad = np.linspace(0.0, 1.0, height, dtype=np.float32)[:, None]
        for c in range(3):
            fb[:, :, c] = bg_top[c] * (1.0 - grad) + bg_bot[c] * grad
        zbuf = np.full((height, width), np.inf, dtype=np.float32)

        def _rasterize_tri(
            p0: np.ndarray, p1: np.ndarray, p2: np.ndarray,
            uv0: np.ndarray, uv1: np.ndarray, uv2: np.ndarray,
            tex: np.ndarray, shade: float, tint: Optional[np.ndarray],
            translucent: bool,
        ) -> None:
            # 2D screen bounding box
            min_x = max(0, int(math.floor(min(p0[0], p1[0], p2[0]))))
            max_x = min(width - 1, int(math.ceil(max(p0[0], p1[0], p2[0]))))
            min_y = max(0, int(math.floor(min(p0[1], p1[1], p2[1]))))
            max_y = min(height - 1, int(math.ceil(max(p0[1], p1[1], p2[1]))))
            if min_x > max_x or min_y > max_y:
                return

            denom = (p1[1] - p2[1]) * (p0[0] - p2[0]) + (p2[0] - p1[0]) * (p0[1] - p2[1])
            if abs(denom) < 1e-4:
                return
            inv_d = 1.0 / denom

            xs = np.arange(min_x, max_x + 1, dtype=np.float32) + 0.5
            ys = np.arange(min_y, max_y + 1, dtype=np.float32) + 0.5
            gx, gy = np.meshgrid(xs, ys)

            w0 = ((p1[1] - p2[1]) * (gx - p2[0]) + (p2[0] - p1[0]) * (gy - p2[1])) * inv_d
            w1 = ((p2[1] - p0[1]) * (gx - p2[0]) + (p0[0] - p2[0]) * (gy - p2[1])) * inv_d
            w2 = 1.0 - w0 - w1

            inside = (w0 >= -1e-4) & (w1 >= -1e-4) & (w2 >= -1e-4)
            if not np.any(inside):
                return

            z = w0 * p0[2] + w1 * p1[2] + w2 * p2[2]
            z_slice = zbuf[min_y:max_y + 1, min_x:max_x + 1]
            mask = inside & (z < z_slice)
            if not np.any(mask):
                return

            th, tw = tex.shape[0], tex.shape[1]
            u = w0[mask] * uv0[0] + w1[mask] * uv1[0] + w2[mask] * uv2[0]
            v = w0[mask] * uv0[1] + w1[mask] * uv1[1] + w2[mask] * uv2[1]
            tx = np.clip((u * tw).astype(np.int32), 0, tw - 1)
            ty = np.clip((v * th).astype(np.int32), 0, th - 1)
            rgba = tex[ty, tx]

            alpha = rgba[:, 3]
            vis = alpha > 20
            if not np.any(vis):
                return

            ys_idx, xs_idx = np.nonzero(mask)
            ys_idx = ys_idx[vis] + min_y
            xs_idx = xs_idx[vis] + min_x
            rgb = rgba[vis, :3].astype(np.float32)
            if tint is not None:
                rgb *= tint
            rgb = np.clip(rgb * shade, 0.0, 255.0)

            if translucent:
                a = (alpha[vis].astype(np.float32) / 255.0)[:, None]
                fb[ys_idx, xs_idx] = fb[ys_idx, xs_idx] * (1.0 - a) + rgb * a
            else:
                fb[ys_idx, xs_idx] = rgb
                zbuf[ys_idx, xs_idx] = z[mask][vis]

        def _draw_quad_list(qlist: List[Tuple], sort_back_to_front: bool = False) -> None:
            projected = []
            for w_verts, uvs, normal, tex_id, shade, tint, is_trans in qlist:
                # Backface cull against camera forward (skip for thin/double-sided cutout faces)
                cam_dot = float(np.dot(normal, fwd))
                if cam_dot > 0.05 and not is_trans:
                    # Keep leaves/panes/bars/doors visible from both sides
                    low_t = tex_id.lower()
                    if not any(k in low_t for k in ("glass", "pane", "bar", "door", "leaf", "leaves", "grass", "fern", "rail", "vine", "chain", "ladder")):
                        continue

                rel = w_verts - center
                sx = (rel @ right) * scale + off_x
                sy = -(rel @ up) * scale + off_y
                sz = rel @ fwd  # larger = deeper along view ray
                pts = np.stack([sx, sy, sz], axis=1)
                projected.append((float(sz.mean()), pts, uvs, tex_id, shade, tint, is_trans))

            if sort_back_to_front:
                projected.sort(key=lambda it: -it[0])

            for _, pts, uvs, tex_id, shade, tint, is_trans in projected:
                tex = self.texbank.get(tex_id)
                _rasterize_tri(pts[0], pts[1], pts[2], uvs[0], uvs[1], uvs[2], tex, shade, tint, is_trans)
                _rasterize_tri(pts[0], pts[2], pts[3], uvs[0], uvs[2], uvs[3], tex, shade, tint, is_trans)

        _draw_quad_list(opaque_quads, sort_back_to_front=False)
        if trans_quads:
            _draw_quad_list(trans_quads, sort_back_to_front=True)

        img = Image.fromarray(np.clip(fb, 0, 255).astype(np.uint8), mode="RGB")
        if label:
            draw = ImageDraw.Draw(img)
            draw.rectangle([8, 8, 8 + len(label) * 7 + 16, 30], fill=(20, 26, 36))
            draw.text((16, 13), label, fill=(240, 245, 252))
        return img

    def render_inspection_sheet(
        self,
        title: str,
        size: Tuple[int, int, int],
        blocks: Dict[Tuple[int, int, int], Dict],
        floor_ys: Optional[List[int]] = None,
    ) -> Image.Image:
        """Render the 3-piece Visual Inspection Suite:
        Row 1-2: 4-angle exterior views (SW, SE, NE, NW)
        Row 3:   2 key floor cutaway views (interior inspection)
        """
        vw, vh = 640, 480
        v_sw = self.render_view(size, blocks, yaw_deg=42, pitch_deg=28, width=vw, height=vh, label="1. SW Exterior (Front-Left)")
        v_se = self.render_view(size, blocks, yaw_deg=132, pitch_deg=28, width=vw, height=vh, label="2. SE Exterior (Front-Right)")
        v_ne = self.render_view(size, blocks, yaw_deg=222, pitch_deg=28, width=vw, height=vh, label="3. NE Exterior (Back-Right)")
        v_nw = self.render_view(size, blocks, yaw_deg=312, pitch_deg=28, width=vw, height=vh, label="4. NW Exterior (Back-Left)")

        sy = size[1]
        if not floor_ys:
            # Auto-pick 2 interior cutaway heights (ground floor + upper floor)
            y1 = max(4, min(sy - 3, 7))
            y2 = max(y1 + 2, min(sy - 2, int(sy * 0.72)))
            floor_ys = [y1, y2]

        c1 = self.render_view(size, blocks, yaw_deg=45, pitch_deg=48, width=vw, height=vh, y_max=floor_ys[0], label=f"5. Interior Cutaway (Y <= {floor_ys[0]})")
        c2 = self.render_view(size, blocks, yaw_deg=135, pitch_deg=48, width=vw, height=vh, y_max=floor_ys[1], label=f"6. Upper Cutaway (Y <= {floor_ys[1]})")

        header_h = 44
        sheet = Image.new("RGB", (vw * 2, vh * 3 + header_h), (24, 28, 36))
        draw = ImageDraw.Draw(sheet)
        stats = f"{title}  |  Size: {size[0]}x{size[1]}x{size[2]}  |  Blocks: {len(blocks)}  |  Real Textures: {self.texbank.real_loaded}  |  Fallbacks: {len(self.texbank.fallback_used)}"
        draw.text((16, 14), stats, fill=(235, 242, 250))

        sheet.paste(v_sw, (0, header_h))
        sheet.paste(v_se, (vw, header_h))
        sheet.paste(v_ne, (0, header_h + vh))
        sheet.paste(v_nw, (vw, header_h + vh))
        sheet.paste(c1, (0, header_h + vh * 2))
        sheet.paste(c2, (vw, header_h + vh * 2))
        return sheet
