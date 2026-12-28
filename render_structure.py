#!/usr/bin/env python3
"""CLI entry point for FIB Real-Texture Minecraft 1.20.1 Structure Renderer 2.0.

Usage:
    python3 render_structure.py path/to/building.nbt \
        --out preview_sheet.png \
        --floor-plans-out floor_plans.png \
        --sections-out vertical_sections.png \
        --audit-json audit.json \
        --local-assets path/to/FIB-mod/src/main/resources \
        --cache-dir .asset_cache
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from asset_fetcher import AssetStore
from mc_renderer import StructureRenderer
from nbt_reader import load_structure_nbt, parse_structure_blocks
from structure_auditor import audit_structure, render_floor_plans, render_vertical_sections


def main() -> int:
    parser = argparse.ArgumentParser(description="Render & audit a Minecraft 1.20.1 .nbt structure (Renderer 2.0).")
    parser.add_argument("nbt", help="Path to .nbt structure file")
    parser.add_argument("--out", required=True, help="Output PNG path for inspection sheet")
    parser.add_argument("--hero-out", default=None, help="Optional extra high-res front hero view PNG path")
    parser.add_argument("--floor-plans-out", default=None, help="Output PNG path for Per-Floor Orthographic Blueprints + BFS overlay")
    parser.add_argument("--sections-out", default=None, help="Output PNG path for Vertical Shaft Cross-Sections")
    parser.add_argument("--audit-json", default=None, help="Optional JSON output path for automated engineering audit")
    parser.add_argument("--cache-dir", default=".mc_asset_cache", help="Local cache dir for fetched textures/models/JARs")
    parser.add_argument("--local-assets", action="append", default=[], help="Local resource root (can repeat)")
    parser.add_argument("--offline", action="store_true", help="Disable network fetching (use only local assets & cache)")
    parser.add_argument("--floor-ys", default=None, help="Comma-separated Y levels for interior cutaways, e.g. '7,11'")
    parser.add_argument("--title", default=None, help="Custom title for inspection sheet header")
    args = parser.parse_args()

    t0 = time.time()
    nbt_path = Path(args.nbt)
    if not nbt_path.is_file():
        print(f"ERROR: NBT file not found: {nbt_path}", file=sys.stderr)
        return 1

    nbt = load_structure_nbt(nbt_path)
    size, blocks = parse_structure_blocks(nbt)
    title = args.title or nbt_path.stem

    # Always run Renderer 2.0 automated static + BFS audit
    audit = audit_structure(size, blocks)

    floor_ys = None
    if args.floor_ys:
        floor_ys = [int(x.strip()) for x in args.floor_ys.split(",") if x.strip()]
    elif audit["floor_ys"]:
        # Auto-pick ground + upper detected walkable floor (+2 for room headroom)
        fy_list = audit["floor_ys"]
        if len(fy_list) >= 2:
            floor_ys = [fy_list[0] + 2, fy_list[len(fy_list) // 2] + 2]
        else:
            floor_ys = [fy_list[0] + 2, min(size[1] - 1, fy_list[0] + 6)]

    store = AssetStore(
        cache_dir=args.cache_dir,
        local_asset_roots=args.local_assets,
        allow_network=not args.offline,
    )
    try:
        nss = sorted(store.collect_namespaces(blocks))
        renderer = StructureRenderer(store)

        sheet = renderer.render_inspection_sheet(title=title, size=size, blocks=blocks, floor_ys=floor_ys)
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        sheet.save(out_path)

        if args.hero_out:
            hero = renderer.render_view(
                size, blocks, yaw_deg=35, pitch_deg=22, width=1024, height=768,
                label=f"{title} - Hero Close-Up",
            )
            hero_path = Path(args.hero_out)
            hero_path.parent.mkdir(parents=True, exist_ok=True)
            hero.save(hero_path)

        if args.floor_plans_out:
            fp_img = render_floor_plans(title, size, blocks, audit)
            fp_path = Path(args.floor_plans_out)
            fp_path.parent.mkdir(parents=True, exist_ok=True)
            fp_img.save(fp_path)

        if args.sections_out:
            sec_img = render_vertical_sections(title, size, blocks, audit)
            sec_path = Path(args.sections_out)
            sec_path.parent.mkdir(parents=True, exist_ok=True)
            sec_img.save(sec_path)

        # Build JSON-safe audit summary
        audit_clean = {
            "size": audit["size"],
            "floor_ys": audit["floor_ys"],
            "connectables": {
                "total": audit["connectables"]["total"],
                "broken_count": audit["connectables"]["broken_count"],
                "broken_by_type": audit["connectables"]["broken_by_type"],
            },
            "vault_gates": {
                "total": audit["vault_gates"]["total"],
                "isolated_count": audit["vault_gates"]["isolated_count"],
            },
            "ladders": audit["ladders"],
            "reachability": {
                "standable_total": audit["reachability"]["standable_total"],
                "reachable_total": audit["reachability"]["reachable_total"],
                "unreachable_interior_count": audit["reachability"]["unreachable_interior_count"],
                "loot_total": audit["reachability"]["loot_total"],
                "unreachable_loot_count": audit["reachability"]["unreachable_loot_count"],
                "interior_dark_ratio": audit["reachability"]["interior_dark_ratio"],
            },
            "vetoes": audit["vetoes"],
        }

        if args.audit_json:
            aj_path = Path(args.audit_json)
            aj_path.parent.mkdir(parents=True, exist_ok=True)
            aj_path.write_text(json.dumps(audit_clean, ensure_ascii=False, indent=2), encoding="utf-8")

        elapsed = time.time() - t0
        summary = {
            "structure": str(nbt_path),
            "size": list(size),
            "non_air_blocks": len(blocks),
            "namespaces": nss,
            "real_textures_loaded": renderer.texbank.real_loaded,
            "fallback_textures_count": len(renderer.texbank.fallback_used),
            "elapsed_sec": round(elapsed, 2),
            "out_sheet": str(out_path),
            "out_floor_plans": args.floor_plans_out,
            "out_sections": args.sections_out,
            "audit": audit_clean,
        }
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0
    finally:
        store.close()


if __name__ == "__main__":
    raise SystemExit(main())
