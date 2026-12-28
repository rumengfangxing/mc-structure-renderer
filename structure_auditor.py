#!/usr/bin/env python3
"""Structure Auditor & Interior Blueprint / Vertical Section Renderer (Renderer 2.0).

Provides:
1. Automated NBT engineering audit:
   - Disconnected connectable thin blocks (panes, bars, fences, walls)
   - Unbridged ladder-shaft floor entries & tall unbroken ladder shafts
   - Isolated 1x1x1 fib_mod:vault_gate placements
   - 3D 1x2 player-capsule BFS reachability from entrances to floors & loot containers
   - Static Block Light = 0 dark interior floor estimation
2. Per-Floor Orthographic Top-Down Blueprint Sheet (with BFS + defect overlay)
3. Vertical Cross-Section Sheet sliced through ladder/stair shafts (X & Z axes)
"""
from __future__ import annotations

import math
from collections import Counter, defaultdict, deque
from typing import Any, Dict, List, Optional, Set, Tuple

from PIL import Image, ImageDraw

DIRS_H = [
    ("north", (0, 0, -1)),
    ("south", (0, 0, 1)),
    ("east", (1, 0, 0)),
    ("west", (-1, 0, 0)),
]

REAL_CONNECTABLE_SUFFIXES = (
    "minecraft:iron_bars",
    "_glass_pane",
    "_window_pane",
    "_fence",
    "_bars",
    "_wall",
)
CONNECTABLE_EXCLUDES = (
    "fence_gate",
    "vault_wall",
    "office_cubicle_wall",
    "wall_sign",
    "wall_torch",
    "wall_banner",
    "wall_skull",
    "wall_head",
    "wall_fan",
    "wall_hanging",
    "wall_coral",
)

NON_CONNECT_NEIGHBORS = (
    "ladder", "torch", "button", "carpet", "vine", "grass", "flower", "fern",
    "spore:growths", "spore:wall_growths", "spore:biomass_bulb",
    "biomancy:flesh_veins", "sign", "lever", "pressure_plate", "rail",
    "trapdoor", "door", "lantern", "chain", "slab", "stairs", "snow",
    "wire", "redstone", "repeater", "comparator", "tripwire", "banner",
    "skull", "head", "candle", "flower_pot", "corpse",
)

PASSABLE_HINTS = (
    "air", "ladder", "torch", "lantern", "button", "lever", "pressure_plate",
    "carpet", "snow", "rail", "sign", "vine", "grass", "fern", "flower",
    "door", "trapdoor", "fence_gate", "banner", "tripwire", "redstone_wire",
    "spore:growths", "spore:wall_growths", "biomancy:flesh_veins",
    "candle", "chain", "cobweb", "hanging", "barbed_wire",
)

EMISSIVE_HINTS = (
    "torch", "lantern", "glowstone", "sea_lantern", "shroomlight", "froglight",
    "redstone_lamp", "halogen_light_on", "bio_lantern", "primal_permeable",
    "campfire", "fire", "lava", "end_rod", "jack_o_lantern", "beacon",
    "light_bulb", "nixie_tube", "display_board", "fluorescent", "lamp",
)

LOOT_HINTS = (
    "chest", "barrel", "crate", "ammo_storage", "shulker_box", "corpse",
    "supply", "locker", "cabinet", "safe",
)


def is_air_like(name: str) -> bool:
    return name in (
        "minecraft:air",
        "minecraft:cave_air",
        "minecraft:void_air",
        "minecraft:structure_void",
    )


def is_real_connectable(name: str) -> bool:
    if any(ex in name for ex in CONNECTABLE_EXCLUDES):
        return False
    return any(name == s or name.endswith(s) for s in REAL_CONNECTABLE_SUFFIXES)


def is_passable(name: str) -> bool:
    if is_air_like(name):
        return True
    low = name.lower()
    if "vault_gate" in low or "trapdoor_frame" in low:
        return False
    return any(h in low for h in PASSABLE_HINTS)


def is_walkable_support(name: str) -> bool:
    if is_air_like(name):
        return False
    low = name.lower()
    if any(h in low for h in ("torch", "button", "lever", "sign", "vine", "grass", "fern", "flower", "rail", "carpet", "redstone_wire", "water", "lava")):
        return False
    return True


def is_emissive(name: str, props: Dict[str, str]) -> bool:
    low = name.lower()
    if "broken" in low or "unlit" in low or props.get("lit") == "false":
        return False
    return any(h in low for h in EMISSIVE_HINTS)


def is_loot_block(name: str, be_nbt: Optional[dict]) -> bool:
    if be_nbt and ("LootTable" in be_nbt or "Items" in be_nbt):
        return True
    low = name.lower()
    return any(h in low for h in LOOT_HINTS)


def should_connect_neighbor(my_name: str, nb_name: str) -> bool:
    if is_air_like(nb_name):
        return False
    low = nb_name.lower()
    if any(k in low for k in NON_CONNECT_NEIGHBORS):
        return False
    # Fences don't connect to iron bars / glass panes / walls in vanilla, and vice versa
    my_is_fence = my_name.endswith("_fence")
    nb_is_fence = nb_name.endswith("_fence")
    nb_is_pane_bar = nb_name.endswith("_pane") or nb_name.endswith("_bars") or nb_name == "minecraft:iron_bars"
    nb_is_wall = nb_name.endswith("_wall") and not any(ex in nb_name for ex in CONNECTABLE_EXCLUDES)
    if my_is_fence and (nb_is_pane_bar or nb_is_wall):
        return False
    if (not my_is_fence) and nb_is_fence:
        return False
    return True


def audit_structure(
    size: Tuple[int, int, int],
    blocks: Dict[Tuple[int, int, int], Dict[str, Any]],
) -> Dict[str, Any]:
    """Run full Renderer 2.0 static engineering + 3D BFS audit."""
    sx, sy, sz = size

    # 1. Connectable block audit
    broken_connectables: Dict[Tuple[int, int, int], List[str]] = {}
    broken_by_type: Counter = Counter()
    total_connectables = 0
    for pos, b in blocks.items():
        name = b["name"]
        if name == "create:metal_girder":
            total_connectables += 1
            props = b.get("props") or {}
            x, y, z = pos
            has_x = any((blocks.get((x + dx, y, z)) or {}).get("name") == "create:metal_girder" for dx in (-1, 1))
            has_z = any((blocks.get((x, y, z + dz)) or {}).get("name") == "create:metal_girder" for dz in (-1, 1))
            miss = []
            if has_x and props.get("x") != "true":
                miss.append("x")
            if has_z and props.get("z") != "true":
                miss.append("z")
            if miss:
                broken_connectables[pos] = miss
                broken_by_type[name] += 1
            continue
        if not is_real_connectable(name):
            continue
        total_connectables += 1
        props = b.get("props") or {}
        x, y, z = pos
        missing = []
        for dname, (dx, dy, dz) in DIRS_H:
            nb = blocks.get((x + dx, y + dy, z + dz))
            if nb and should_connect_neighbor(name, nb["name"]):
                if name.endswith("_wall"):
                    if props.get(dname) not in ("low", "tall"):
                        missing.append(dname)
                else:
                    if props.get(dname) != "true":
                        missing.append(dname)
        if missing:
            broken_connectables[pos] = missing
            broken_by_type[name] += 1

    # 2. Vault gate audit
    vault_gates = [pos for pos, b in blocks.items() if b["name"] == "fib_mod:vault_gate"]
    isolated_vault_gates: List[Tuple[int, int, int]] = []
    for x, y, z in vault_gates:
        adj = sum(
            1 for _, (dx, dy, dz) in DIRS_H
            if (x + dx, y + dy, z + dz) in blocks and not is_air_like(blocks[(x + dx, y + dy, z + dz)]["name"])
        )
        above = blocks.get((x, y + 1, z))
        above_air = (above is None) or is_air_like(above["name"])
        if adj <= 1 and above_air:
            isolated_vault_gates.append((x, y, z))

    # 3. Ladder shaft audit
    ladder_cols: Dict[Tuple[int, int], List[Tuple[int, str]]] = defaultdict(list)
    for (x, y, z), b in blocks.items():
        if "ladder" in b["name"]:
            ladder_cols[(x, z)].append((y, (b.get("props") or {}).get("facing", "south")))

    unbridged_ladder_entries: List[Dict[str, Any]] = []
    tall_unbroken_ladders: List[Dict[str, Any]] = []
    for (x, z), ys in ladder_cols.items():
        ys.sort()
        if len(ys) < 3:
            continue
        facing = ys[0][1]
        fvec = {"north": (0, 0, -1), "south": (0, 0, 1), "east": (1, 0, 0), "west": (-1, 0, 0)}.get(facing, (0, 0, 0))
        min_y, max_y = ys[0][0], ys[-1][0]

        # Check unbroken continuous vertical run
        run_len = 1
        max_run = 1
        for i in range(1, len(ys)):
            if ys[i][0] == ys[i - 1][0] + 1:
                run_len += 1
                max_run = max(max_run, run_len)
            else:
                run_len = 1
        if max_run >= 12:
            tall_unbroken_ladders.append({
                "xz": [x, z], "facing": facing, "y_range": [min_y, max_y], "max_continuous_run": max_run
            })

        # Check floor doorways with open shaft drop directly in front of ladder
        bad_ys = []
        for y, _ in ys:
            if y <= min_y + 1:
                continue
            fx, fz = x + fvec[0], z + fvec[2]
            front_floor_b = blocks.get((fx, y - 1, fz))
            front_has_floor = front_floor_b is not None and is_walkable_support(front_floor_b["name"]) and "ladder" not in front_floor_b["name"]
            if not front_has_floor:
                perp = [(fvec[2], fvec[0]), (-fvec[2], -fvec[0])]
                cands = [(x + 2 * fvec[0], z + 2 * fvec[2])] + [(fx + px, fz + pz) for px, pz in perp] + [(x + px, z + pz) for px, pz in perp]
                for cx, cz in cands:
                    if (cx, cz) == (x - fvec[0], z - fvec[2]):
                        continue
                    cf = blocks.get((cx, y - 1, cz))
                    c0 = blocks.get((cx, y, cz))
                    c1 = blocks.get((cx, y + 1, cz))
                    if (cf and is_walkable_support(cf["name"]) and "ladder" not in cf["name"]
                        and (c0 is None or is_passable(c0["name"]))
                        and (c1 is None or is_passable(c1["name"]))):
                        bad_ys.append(y)
                        break
        if bad_ys:
            unbridged_ladder_entries.append({
                "xz": [x, z], "facing": facing, "y_range": [min_y, max_y], "unbridged_ys": bad_ys
            })

    # 4. 3D 1x2 Player-Capsule BFS Reachability
    def is_cell_passable(x: int, y: int, z: int) -> bool:
        b = blocks.get((x, y, z))
        return True if b is None else is_passable(b["name"])

    def is_standable(x: int, y: int, z: int) -> bool:
        if not (0 <= x < sx and 1 <= y < sy - 1 and 0 <= z < sz):
            return False
        if not (is_cell_passable(x, y, z) and is_cell_passable(x, y + 1, z)):
            return False
        b_cur = blocks.get((x, y, z))
        if b_cur and "ladder" in b_cur["name"]:
            return True
        b_below = blocks.get((x, y - 1, z))
        return b_below is not None and is_walkable_support(b_below["name"])

    all_standable: Set[Tuple[int, int, int]] = set()
    for x in range(sx):
        for y in range(1, sy - 1):
            for z in range(sz):
                if is_standable(x, y, z):
                    all_standable.add((x, y, z))

    # Seed BFS from perimeter standable cells (ground / doors near outer boundary)
    seeds: List[Tuple[int, int, int]] = []
    for (x, y, z) in all_standable:
        if x in (0, 1, sx - 2, sx - 1) or z in (0, 1, sz - 2, sz - 1):
            seeds.append((x, y, z))
    if not seeds and all_standable:
        min_y_s = min(p[1] for p in all_standable)
        seeds = [p for p in all_standable if p[1] == min_y_s][:8]

    reachable: Set[Tuple[int, int, int]] = set(seeds)
    q = deque(seeds)
    while q:
        cx, cy, cz = q.popleft()
        cur_b = blocks.get((cx, cy, cz))
        on_ladder = cur_b is not None and "ladder" in cur_b["name"]

        # Vertical ladder climb up/down
        if on_ladder:
            for dy in (1, -1):
                ny = cy + dy
                if (cx, ny, cz) in all_standable and (cx, ny, cz) not in reachable:
                    reachable.add((cx, ny, cz))
                    q.append((cx, ny, cz))

        # Horizontal moves: same y, step up +1, step down -1 or -2 (safe drop)
        for _, (dx, _, dz) in DIRS_H:
            nx, nz = cx + dx, cz + dz
            for dy in (0, 1, -1, -2):
                ny = cy + dy
                if (nx, ny, nz) not in all_standable or (nx, ny, nz) in reachable:
                    continue
                if dy == 1:
                    # Need head clearance at cy+2 when stepping up
                    if not is_cell_passable(cx, cy + 2, cz):
                        continue
                elif dy in (-1, -2):
                    # Need clearance at target column from cy down to ny
                    if not is_cell_passable(nx, cy, nz):
                        continue
                reachable.add((nx, ny, nz))
                q.append((nx, ny, nz))

    # Check loot container reachability (within 2 blocks horizontally or vertically of a reachable standable cell)
    loot_positions = [pos for pos, b in blocks.items() if is_loot_block(b["name"], b.get("nbt"))]
    unreachable_loot: List[Tuple[int, int, int]] = []
    for lx, ly, lz in loot_positions:
        ok = False
        for dx in range(-2, 3):
            for dy in range(-2, 2):
                for dz in range(-2, 3):
                    if (lx + dx, ly + dy, lz + dz) in reachable:
                        ok = True
                        break
                if ok:
                    break
            if ok:
                break
        if not ok:
            unreachable_loot.append((lx, ly, lz))

    # 5. Detect interior floor Y levels (rows with many walkable standable cells inside building)
    y_counts = Counter(y for (x, y, z) in all_standable if 1 <= x <= sx - 2 and 1 <= z <= sz - 2)
    floor_ys: List[int] = []
    for y, cnt in sorted(y_counts.items()):
        if cnt >= max(16, int(sx * sz * 0.06)):
            # Merge adjacent y within 2 blocks (stairs/slabs) keeping the strongest floor
            if floor_ys and y - floor_ys[-1] <= 2:
                if cnt > y_counts[floor_ys[-1]]:
                    floor_ys[-1] = y
            else:
                floor_ys.append(y)
    if not floor_ys and y_counts:
        floor_ys = [y_counts.most_common(1)[0][0]]

    # 6. Static Block Light = 0 estimation (Manhattan attenuation <= 12 from emissive sources)
    emissives = [pos for pos, b in blocks.items() if is_emissive(b["name"], b.get("props") or {})]
    lit_cells: Set[Tuple[int, int, int]] = set()
    lq = deque()
    for ep in emissives:
        lit_cells.add(ep)
        lq.append((ep[0], ep[1], ep[2], 12))
    while lq:
        lx, ly, lz, lvl = lq.popleft()
        if lvl <= 1:
            continue
        for dx, dy, dz in ((1,0,0),(-1,0,0),(0,1,0),(0,-1,0),(0,0,1),(0,0,-1)):
            nx, ny, nz = lx + dx, ly + dy, lz + dz
            if not (0 <= nx < sx and 0 <= ny < sy and 0 <= nz < sz):
                continue
            if (nx, ny, nz) in lit_cells:
                continue
            nb = blocks.get((nx, ny, nz))
            if nb is None or is_passable(nb["name"]) or "glass" in nb["name"] or "pane" in nb["name"] or "bars" in nb["name"]:
                lit_cells.add((nx, ny, nz))
                lq.append((nx, ny, nz, lvl - 1))

    # Count interior reachable standable cells that have roof above them and are unlit
    interior_reachable = set()
    dark_interior = set()
    for (x, y, z) in reachable:
        if x <= 0 or x >= sx - 1 or z <= 0 or z >= sz - 1:
            continue
        has_roof = any((x, ry, z) in blocks and not is_air_like(blocks[(x, ry, z)]["name"]) for ry in range(y + 2, sy))
        if has_roof:
            interior_reachable.add((x, y, z))
            if (x, y, z) not in lit_cells:
                dark_interior.add((x, y, z))

    unreachable_interior = set()
    for (x, y, z) in all_standable - reachable:
        if x <= 0 or x >= sx - 1 or z <= 0 or z >= sz - 1:
            continue
        has_roof = any((x, ry, z) in blocks and not is_air_like(blocks[(x, ry, z)]["name"]) for ry in range(y + 2, sy))
        if has_roof:
            unreachable_interior.add((x, y, z))

    # 7. Double-door hinge direction audit (MC DoorBlock / Create SlidingDoorBlock)
    inverted_double_doors: List[Dict[str, Any]] = []
    def _is_door(nm: str) -> bool:
        return nm.endswith("_door") and "trapdoor" not in nm

    for (x, y, z), b in sorted(blocks.items()):
        if not _is_door(b["name"]):
            continue
        pr = b.get("props") or {}
        if pr.get("half") != "lower":
            continue
        f = pr.get("facing", "north")
        if f in ("north", "south"):
            b2 = blocks.get((x + 1, y, z))
            if b2 and _is_door(b2["name"]) and (b2.get("props") or {}).get("half") == "lower" and (b2.get("props") or {}).get("facing") == f:
                exp = ("left", "right") if f == "north" else ("right", "left")
                got = (pr.get("hinge", "left"), (b2.get("props") or {}).get("hinge", "left"))
                if got != exp:
                    inverted_double_doors.append({"pos": [x, y, z], "block": b["name"], "facing": f, "got": list(got), "expected": list(exp)})
        elif f in ("east", "west"):
            b2 = blocks.get((x, y, z + 1))
            if b2 and _is_door(b2["name"]) and (b2.get("props") or {}).get("half") == "lower" and (b2.get("props") or {}).get("facing") == f:
                exp = ("left", "right") if f == "east" else ("right", "left")
                got = (pr.get("hinge", "left"), (b2.get("props") or {}).get("hinge", "left"))
                if got != exp:
                    inverted_double_doors.append({"pos": [x, y, z], "block": b["name"], "facing": f, "got": list(got), "expected": list(exp)})

    # 8. Oversized custom model clipping audit (fib_mod:radio_station 2x2 overflow)
    radio_overflow = {"north": (-1, 0), "east": (0, -1), "south": (1, 0), "west": (0, 1)}
    model_clips: List[Dict[str, Any]] = []
    for (x, y, z), b in sorted(blocks.items()):
        if b["name"] == "fib_mod:radio_station":
            f = (b.get("props") or {}).get("facing", "north")
            dx, dz = radio_overflow.get(f, (-1, 0))
            bad = []
            for cx, cy, cz in [(x + dx, y, z + dz), (x, y + 1, z), (x + dx, y + 1, z + dz)]:
                nb = blocks.get((cx, cy, cz))
                if nb and not is_air_like(nb["name"]):
                    bad.append({"pos": [cx, cy, cz], "block": nb["name"]})
            if bad:
                model_clips.append({"pos": [x, y, z], "block": b["name"], "facing": f, "collisions": bad})

    # Determine veto flags
    vetoes: List[str] = []
    if broken_connectables:
        vetoes.append(f"DISCONNECTED_BLOCKS ({len(broken_connectables)})")
    if unbridged_ladder_entries:
        vetoes.append(f"UNBRIDGED_LADDER_SHAFTS ({len(unbridged_ladder_entries)})")
    if isolated_vault_gates:
        vetoes.append(f"ISOLATED_VAULT_GATE ({len(isolated_vault_gates)})")
    if unreachable_loot:
        vetoes.append(f"UNREACHABLE_LOOT ({len(unreachable_loot)})")
    if inverted_double_doors:
        vetoes.append(f"INVERTED_DOUBLE_DOORS ({len(inverted_double_doors)})")
    if model_clips:
        vetoes.append(f"OVERSIZED_MODEL_CLIP ({len(model_clips)})")

    return {
        "size": list(size),
        "floor_ys": floor_ys,
        "connectables": {
            "total": total_connectables,
            "broken_count": len(broken_connectables),
            "broken_by_type": dict(broken_by_type),
            "broken_positions": broken_connectables,
        },
        "vault_gates": {
            "total": len(vault_gates),
            "isolated_count": len(isolated_vault_gates),
            "isolated_positions": isolated_vault_gates,
        },
        "ladders": {
            "columns": len(ladder_cols),
            "unbridged_entries": unbridged_ladder_entries,
            "tall_unbroken_runs": tall_unbroken_ladders,
        },
        "reachability": {
            "standable_total": len(all_standable),
            "reachable_total": len(reachable),
            "unreachable_interior_count": len(unreachable_interior),
            "loot_total": len(loot_positions),
            "unreachable_loot_count": len(unreachable_loot),
            "unreachable_loot_positions": unreachable_loot,
            "interior_dark_ratio": round(len(dark_interior) / max(1, len(interior_reachable)), 3),
        },
        "inverted_double_doors": inverted_double_doors,
        "model_clips": model_clips,
        "vetoes": vetoes,
        # Internal sets for rendering overlays (stripped before JSON export)
        "_sets": {
            "reachable": reachable,
            "unreachable_interior": unreachable_interior,
            "dark_interior": dark_interior,
            "loot": set(loot_positions),
            "ladder_cols": ladder_cols,
        },
    }


def _block_color_2d(name: str) -> Tuple[int, int, int]:
    low = name.lower()
    if "ladder" in low:
        return (0, 215, 255)
    if "stair" in low:
        return (80, 175, 245)
    if "door" in low or "trapdoor" in low:
        return (245, 195, 65)
    if "vault_gate" in low:
        return (255, 65, 65)
    if "vault_wall" in low or "explosion_proof" in low:
        return (72, 78, 92)
    if "glass" in low or "pane" in low:
        return (135, 210, 235)
    if "bars" in low or "fence" in low:
        return (160, 170, 185)
    if "chest" in low or "barrel" in low or "crate" in low or "ammo" in low or "corpse" in low:
        return (255, 160, 35)
    if "biomancy:" in low or "flesh" in low:
        return (185, 58, 72)
    if "spore:" in low:
        return (138, 78, 128)
    if "metro_casing" in low:
        return (96, 112, 74)
    if "concrete" in low or "stone" in low or "andesite" in low or "deepslate" in low or "brick" in low:
        return (122, 128, 138)
    if "planks" in low or "wood" in low or "spruce" in low or "oak" in low:
        return (156, 114, 72)
    if is_emissive(name, {}):
        return (255, 245, 160)
    return (110, 118, 128)


def render_floor_plans(
    title: str,
    size: Tuple[int, int, int],
    blocks: Dict[Tuple[int, int, int], Dict[str, Any]],
    audit: Dict[str, Any],
) -> Image.Image:
    """Render Per-Floor Orthographic Top-Down Blueprints with BFS & Defect Overlay."""
    sx, sy, sz = size
    floor_ys: List[int] = audit["floor_ys"][:12]  # up to 12 floors
    if not floor_ys:
        floor_ys = [min(4, sy - 2)]

    sets = audit["_sets"]
    reachable = sets["reachable"]
    unreach_int = sets["unreachable_interior"]
    dark_int = sets["dark_interior"]
    broken_pos = audit["connectables"]["broken_positions"]
    iso_vg = set(audit["vault_gates"]["isolated_positions"])
    unbridged_map = {
        (e["xz"][0], y, e["xz"][1])
        for e in audit["ladders"]["unbridged_entries"]
        for y in e["unbridged_ys"]
    }

    cols = min(3, len(floor_ys))
    rows = math.ceil(len(floor_ys) / cols)
    cell_px = max(8, min(18, 320 // max(sx, sz, 1)))
    pad = 16
    panel_w = sx * cell_px + pad * 2
    panel_h = sz * cell_px + pad * 2 + 28
    header_h = 56

    img = Image.new("RGB", (cols * panel_w, rows * panel_h + header_h), (20, 24, 32))
    draw = ImageDraw.Draw(img)
    veto_str = "PASS" if not audit["vetoes"] else "VETO: " + ", ".join(audit["vetoes"])
    draw.text((14, 10), f"{title} — Per-Floor Orthographic Blueprints & 1x2 BFS Overlay ({len(floor_ys)} floors)", fill=(238, 244, 252))
    draw.text((14, 30), f"Legend: [Green]=BFS Reachable  [Purple]=Unreachable  [Magenta]=Broken Connectable  [Cyan]=Ladder/Stair  [Orange]=Loot  [Red X]=Defect | {veto_str}", fill=(185, 200, 220))

    for idx, fy in enumerate(floor_ys):
        r, c = divmod(idx, cols)
        ox = c * panel_w + pad
        oy = header_h + r * panel_h + 28 + pad // 2
        draw.rectangle([c * panel_w + 4, header_h + r * panel_h + 4, (c + 1) * panel_w - 4, header_h + (r + 1) * panel_h - 4], outline=(48, 56, 72))
        draw.text((ox, header_h + r * panel_h + 10), f"Floor #{idx + 1} (Walk Y = {fy})", fill=(225, 235, 248))

        for x in range(sx):
            for z in range(sz):
                px0, py0 = ox + x * cell_px, oy + z * cell_px
                px1, py1 = px0 + cell_px - 1, py0 + cell_px - 1

                b_floor = blocks.get((x, fy - 1, z))
                b_body = blocks.get((x, fy, z))
                b_head = blocks.get((x, fy + 1, z))

                # Base color
                if b_body and not is_passable(b_body["name"]):
                    col = _block_color_2d(b_body["name"])
                elif b_body and ("ladder" in b_body["name"] or "door" in b_body["name"] or "stair" in b_body["name"]):
                    col = _block_color_2d(b_body["name"])
                elif b_floor and not is_air_like(b_floor["name"]):
                    # Walkable floor tinted by BFS reachability
                    if (x, fy, z) in reachable:
                        col = (56, 108, 72) if (x, fy, z) not in dark_int else (46, 82, 68)
                    elif (x, fy, z) in unreach_int:
                        col = (128, 52, 156)
                    else:
                        col = (64, 70, 82)
                else:
                    # Open shaft / void drop
                    col = (14, 16, 22)

                draw.rectangle([px0, py0, px1, py1], fill=col)

                # Loot marker
                if (b_body and is_loot_block(b_body["name"], b_body.get("nbt"))) or (b_head and is_loot_block(b_head["name"], b_head.get("nbt"))):
                    m = max(2, cell_px // 4)
                    draw.rectangle([px0 + m, py0 + m, px1 - m, py1 - m], fill=(255, 165, 30))

                # Broken connectable highlight (magenta)
                if (x, fy, z) in broken_pos or (x, fy + 1, z) in broken_pos or (x, fy - 1, z) in broken_pos:
                    draw.rectangle([px0, py0, px1, py1], outline=(255, 0, 220), width=2)

                # Isolated vault gate or unbridged ladder entry (Red X)
                if (x, fy, z) in iso_vg or (x, fy, z) in unbridged_map:
                    draw.line([px0, py0, px1, py1], fill=(255, 40, 40), width=2)
                    draw.line([px0, py1, px1, py0], fill=(255, 40, 40), width=2)

    return img


def render_vertical_sections(
    title: str,
    size: Tuple[int, int, int],
    blocks: Dict[Tuple[int, int, int], Dict[str, Any]],
    audit: Dict[str, Any],
) -> Image.Image:
    """Render Vertical X-Slice and Z-Slice through the main ladder/stairwell shaft."""
    sx, sy, sz = size
    ladder_cols = audit["_sets"]["ladder_cols"]
    broken_pos = audit["connectables"]["broken_positions"]
    iso_vg = set(audit["vault_gates"]["isolated_positions"])

    # Pick slice coordinates: prioritize tallest ladder column, else stairs, else center
    if ladder_cols:
        best_xz = max(ladder_cols.items(), key=lambda kv: len(kv[1]))[0]
        slice_x, slice_z = best_xz
    else:
        stairs = [pos for pos, b in blocks.items() if "stair" in b["name"]]
        if stairs:
            cx = Counter(p[0] for p in stairs).most_common(1)[0][0]
            cz = Counter(p[2] for p in stairs).most_common(1)[0][0]
            slice_x, slice_z = cx, cz
        else:
            slice_x, slice_z = sx // 2, sz // 2

    cell_px = max(8, min(16, 420 // max(sx, sy, sz, 1)))
    pad = 20
    w1 = sz * cell_px + pad * 2
    w2 = sx * cell_px + pad * 2
    h = sy * cell_px + pad * 2 + 28
    header_h = 48

    img = Image.new("RGB", (w1 + w2, h + header_h), (20, 24, 32))
    draw = ImageDraw.Draw(img)
    draw.text((14, 10), f"{title} — Vertical Cross-Sections (Shaft Focus: X={slice_x}, Z={slice_z})", fill=(238, 244, 252))
    draw.text((14, 28), "Cyan=Ladder | Blue=Stairs | Yellow=Door | Red=VaultGate | Magenta=Disconnected | Bright Green=BFS Reachable Air", fill=(185, 200, 220))

    reachable = audit["_sets"]["reachable"]

    # Panel 1: Constant X = slice_x (horizontal axis = Z, vertical axis = Y)
    ox1, oy1 = pad, header_h + 24
    draw.text((ox1, header_h + 6), f"Section A: X = {slice_x} (Z ->, Y ^)", fill=(225, 235, 248))
    for z in range(sz):
        for y in range(sy):
            px0 = ox1 + z * cell_px
            py0 = oy1 + (sy - 1 - y) * cell_px
            px1, py1 = px0 + cell_px - 1, py0 + cell_px - 1
            b = blocks.get((slice_x, y, z))
            if b and not is_air_like(b["name"]):
                col = _block_color_2d(b["name"])
            elif (slice_x, y, z) in reachable:
                col = (44, 88, 58)
            else:
                col = (14, 16, 22)
            draw.rectangle([px0, py0, px1, py1], fill=col)
            if (slice_x, y, z) in broken_pos:
                draw.rectangle([px0, py0, px1, py1], outline=(255, 0, 220), width=2)
            if (slice_x, y, z) in iso_vg:
                draw.line([px0, py0, px1, py1], fill=(255, 40, 40), width=2)

    # Panel 2: Constant Z = slice_z (horizontal axis = X, vertical axis = Y)
    ox2, oy2 = w1 + pad, header_h + 24
    draw.text((ox2, header_h + 6), f"Section B: Z = {slice_z} (X ->, Y ^)", fill=(225, 235, 248))
    for x in range(sx):
        for y in range(sy):
            px0 = ox2 + x * cell_px
            py0 = oy2 + (sy - 1 - y) * cell_px
            px1, py1 = px0 + cell_px - 1, py0 + cell_px - 1
            b = blocks.get((x, y, slice_z))
            if b and not is_air_like(b["name"]):
                col = _block_color_2d(b["name"])
            elif (x, y, slice_z) in reachable:
                col = (44, 88, 58)
            else:
                col = (14, 16, 22)
            draw.rectangle([px0, py0, px1, py1], fill=col)
            if (x, y, slice_z) in broken_pos:
                draw.rectangle([px0, py0, px1, py1], outline=(255, 0, 220), width=2)
            if (x, y, slice_z) in iso_vg:
                draw.line([px0, py0, px1, py1], fill=(255, 40, 40), width=2)

    return img
