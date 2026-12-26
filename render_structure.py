#!/usr/bin/env python3
"""CLI entry point for FIB Real-Texture Minecraft 1.20.1 Structure Renderer.

Usage:
    python3 render_structure.py path/to/building.nbt \
        --out preview_sheet.png \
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


def main() -> int:
    parser = argparse.ArgumentParser(description="Render a Minecraft 1.20.1 .nbt structure with real block models & textures.")
    parser.add_argument("nbt", help="Path to .nbt structure file")
    parser.add_argument("--out", required=True, help="Output PNG path for inspection sheet (or single view)")
    parser.add_argument("--hero-out", default=None, help="Optional extra high-res front hero view PNG path")
    parser.add_argument("--cache-dir", default=".mc_asset_cache", help="Local cache dir for fetched textures/models/JARs")
    parser.add_argument("--local-assets", action="append", default=[], help="Local resource root (can repeat; supports <root>/assets/<modid> or <root>/<modid>)")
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

    floor_ys = None
    if args.floor_ys:
        floor_ys = [int(x.strip()) for x in args.floor_ys.split(",") if x.strip()]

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

        elapsed = time.time() - t0
        summary = {
            "structure": str(nbt_path),
            "size": list(size),
            "non_air_blocks": len(blocks),
            "namespaces": nss,
            "real_textures_loaded": renderer.texbank.real_loaded,
            "fallback_textures_count": len(renderer.texbank.fallback_used),
            "fallback_textures": sorted(renderer.texbank.fallback_used),
            "newly_fetched_files": store.fetched_count,
            "elapsed_sec": round(elapsed, 2),
            "out_sheet": str(out_path),
            "out_hero": args.hero_out,
        }
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0
    finally:
        store.close()


if __name__ == "__main__":
    raise SystemExit(main())
