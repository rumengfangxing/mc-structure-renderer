"""On-demand Minecraft 1.20.1 vanilla + modded blockstate/model/texture fetcher.

Fetches ONLY the assets needed by a given structure, caching locally on disk:
1. Local asset directories (e.g., FIB-mod repo or user-supplied `local_assets/`)
2. Vanilla 1.20.1 via InventivetalentDev/minecraft-assets (raw GitHub)
3. Modrinth API Forge 1.20.1 JARs (cached once per mod, read via zipfile on demand)
"""
from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Set, Tuple

USER_AGENT = "Mozilla/5.0 (compatible; Google-Agent; +https://developers.google.com/crawling/docs/crawlers-fetchers/google-agent)"
VANILLA_BASE = "https://raw.githubusercontent.com/InventivetalentDev/minecraft-assets/1.20.1/assets/minecraft"

# Mod namespace -> Modrinth slug (for automatic Forge 1.20.1 JAR download)
MODRINTH_SLUGS: Dict[str, str] = {
    "create": "create",
    "copycats": "copycats",
    "farmersdelight": "farmers-delight",
    "bellsandwhistles": "bellsandwhistles",
    "railways": "create-steam-n-rails",
    "createdieselgenerators": "create-diesel-generators",
    "lightmanscurrency": "lightmans-currency",
    "tacz": "timeless-and-classics-zero",
    "legendarysurvivaloverhaul": "legendary-survival-overhaul",
    "createaddition": "createaddition",
    "create_connected": "create-connected",
    "goety": "goety",
    "biomancy": "biomancy",
    "spore": "fungal-infection-spore",
}


def _http_get(url: str, timeout: int = 15) -> Optional[bytes]:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status == 200:
                return resp.read()
    except Exception:
        return None
    return None


class AssetStore:
    """Unified, on-demand asset loader across local dirs, vanilla GitHub, and Modrinth JARs."""

    def __init__(
        self,
        cache_dir: str | Path,
        local_asset_roots: Optional[List[str | Path]] = None,
        allow_network: bool = True,
    ) -> None:
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.assets_cache = self.cache_dir / "assets"
        self.jars_cache = self.cache_dir / "jars"
        self.assets_cache.mkdir(parents=True, exist_ok=True)
        self.jars_cache.mkdir(parents=True, exist_ok=True)
        self.local_roots: List[Path] = [Path(p) for p in (local_asset_roots or []) if Path(p).exists()]
        self.allow_network = allow_network

        self._jar_handles: Dict[str, Optional[zipfile.ZipFile]] = {}
        self._jar_namelists: Dict[str, Set[str]] = {}
        self._missing: Set[str] = set()
        self.fetched_count = 0
        self.failed_assets: Set[str] = set()

    def close(self) -> None:
        for zf in self._jar_handles.values():
            if zf is not None:
                try:
                    zf.close()
                except Exception:
                    pass
        self._jar_handles.clear()

    def _split_id(self, res_id: str) -> Tuple[str, str]:
        if ":" in res_id:
            ns, path = res_id.split(":", 1)
            return ns.strip(), path.strip()
        return "minecraft", res_id.strip()

    def _local_candidates(self, ns: str, rel_path: str) -> List[Path]:
        cands = []
        for root in self.local_roots:
            # Support both `<root>/assets/<ns>/...` and `<root>/<ns>/...`
            p1 = root / "assets" / ns / rel_path
            p2 = root / ns / rel_path
            cands.extend([p1, p2])
        cands.append(self.assets_cache / ns / rel_path)
        return cands

    def _ensure_mod_jar(self, ns: str) -> Optional[zipfile.ZipFile]:
        if ns in self._jar_handles:
            return self._jar_handles[ns]
        jar_path = self.jars_cache / f"{ns}_1.20.1.jar"
        if not jar_path.exists():
            if not self.allow_network or ns not in MODRINTH_SLUGS:
                self._jar_handles[ns] = None
                return None
            slug = MODRINTH_SLUGS[ns]
            q = urllib.parse.urlencode({
                "loaders": json.dumps(["forge"]),
                "game_versions": json.dumps(["1.20.1"]),
            })
            url = f"https://api.modrinth.com/v2/project/{slug}/version?{q}"
            raw = _http_get(url, timeout=15)
            if not raw:
                self._jar_handles[ns] = None
                return None
            try:
                versions = json.loads(raw.decode("utf-8"))
                dl_url = None
                for v in versions:
                    for f in v.get("files", []):
                        if f.get("primary") or f.get("filename", "").endswith(".jar"):
                            dl_url = f.get("url")
                            break
                    if dl_url:
                        break
                if dl_url:
                    jar_bytes = _http_get(dl_url, timeout=60)
                    if jar_bytes and jar_bytes[:2] == b"PK":
                        jar_path.write_bytes(jar_bytes)
            except Exception:
                self._jar_handles[ns] = None
                return None

        if jar_path.exists():
            try:
                zf = zipfile.ZipFile(jar_path, "r")
                self._jar_handles[ns] = zf
                self._jar_namelists[ns] = set(zf.namelist())
                return zf
            except Exception:
                self._jar_handles[ns] = None
                return None
        self._jar_handles[ns] = None
        return None

    def get_bytes(self, ns: str, rel_path: str) -> Optional[bytes]:
        key = f"{ns}:{rel_path}"
        if key in self._missing:
            return None

        # 1. Local directories & disk cache
        for cand in self._local_candidates(ns, rel_path):
            if cand.is_file():
                return cand.read_bytes()

        # 2. Vanilla GitHub fetch
        if ns == "minecraft" and self.allow_network:
            url = f"{VANILLA_BASE}/{rel_path}"
            data = _http_get(url, timeout=12)
            if data is not None:
                out = self.assets_cache / ns / rel_path
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_bytes(data)
                self.fetched_count += 1
                return data

        # 3. Modrinth JAR fetch (extract only requested file into cache)
        if ns != "minecraft":
            zf = self._ensure_mod_jar(ns)
            if zf is not None:
                arc = f"assets/{ns}/{rel_path}"
                if arc in self._jar_namelists.get(ns, set()):
                    data = zf.read(arc)
                    out = self.assets_cache / ns / rel_path
                    out.parent.mkdir(parents=True, exist_ok=True)
                    out.write_bytes(data)
                    self.fetched_count += 1
                    return data

        self._missing.add(key)
        self.failed_assets.add(key)
        return None

    def get_json(self, ns: str, rel_path: str) -> Optional[dict]:
        raw = self.get_bytes(ns, rel_path)
        if raw is None:
            return None
        try:
            return json.loads(raw.decode("utf-8"))
        except Exception:
            return None

    def get_blockstate(self, block_id: str) -> Optional[dict]:
        ns, path = self._split_id(block_id)
        return self.get_json(ns, f"blockstates/{path}.json")

    def get_model(self, model_id: str) -> Optional[dict]:
        ns, path = self._split_id(model_id)
        return self.get_json(ns, f"models/{path}.json")

    def get_texture_bytes(self, tex_id: str) -> Optional[bytes]:
        ns, path = self._split_id(tex_id)
        return self.get_bytes(ns, f"textures/{path}.png")

    def collect_namespaces(self, blocks: Dict[Tuple[int, int, int], Dict]) -> Set[str]:
        nss: Set[str] = set()
        for info in blocks.values():
            ns, _ = self._split_id(info["name"])
            nss.add(ns)
            be = info.get("nbt")
            if isinstance(be, dict):
                mat = be.get("Material")
                if isinstance(mat, dict) and "Name" in mat:
                    mns, _ = self._split_id(mat["Name"])
                    nss.add(mns)
        return nss
