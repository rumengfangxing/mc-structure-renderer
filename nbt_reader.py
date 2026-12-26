"""Minimal, dependency-free Minecraft gzipped NBT reader for .nbt structures."""
from __future__ import annotations

import gzip
import struct
from pathlib import Path
from typing import Any, BinaryIO, Dict, List, Tuple


def _read_exact(f: BinaryIO, n: int) -> bytes:
    data = f.read(n)
    if len(data) != n:
        raise EOFError(f"Expected {n} bytes, got {len(data)}")
    return data


def _read_string(f: BinaryIO) -> str:
    (length,) = struct.unpack(">H", _read_exact(f, 2))
    return _read_exact(f, length).decode("utf-8", errors="replace")


def _read_payload(f: BinaryIO, tag_type: int) -> Any:
    if tag_type == 1:  # Byte
        return struct.unpack(">b", _read_exact(f, 1))[0]
    if tag_type == 2:  # Short
        return struct.unpack(">h", _read_exact(f, 2))[0]
    if tag_type == 3:  # Int
        return struct.unpack(">i", _read_exact(f, 4))[0]
    if tag_type == 4:  # Long
        return struct.unpack(">q", _read_exact(f, 8))[0]
    if tag_type == 5:  # Float
        return struct.unpack(">f", _read_exact(f, 4))[0]
    if tag_type == 6:  # Double
        return struct.unpack(">d", _read_exact(f, 8))[0]
    if tag_type == 7:  # Byte_Array
        (n,) = struct.unpack(">i", _read_exact(f, 4))
        return list(struct.unpack(f">{n}b", _read_exact(f, n)))
    if tag_type == 8:  # String
        return _read_string(f)
    if tag_type == 9:  # List
        (elem_type, n) = struct.unpack(">bi", _read_exact(f, 5))
        return [_read_payload(f, elem_type) for _ in range(max(0, n))]
    if tag_type == 10:  # Compound
        out: Dict[str, Any] = {}
        while True:
            (sub_type,) = struct.unpack(">b", _read_exact(f, 1))
            if sub_type == 0:
                break
            name = _read_string(f)
            out[name] = _read_payload(f, sub_type)
        return out
    if tag_type == 11:  # Int_Array
        (n,) = struct.unpack(">i", _read_exact(f, 4))
        return list(struct.unpack(f">{n}i", _read_exact(f, n * 4)))
    if tag_type == 12:  # Long_Array
        (n,) = struct.unpack(">i", _read_exact(f, 4))
        return list(struct.unpack(f">{n}q", _read_exact(f, n * 8)))
    raise ValueError(f"Unknown NBT tag type: {tag_type}")


def load_structure_nbt(path: str | Path) -> Dict[str, Any]:
    """Load a Minecraft .nbt structure file (gzipped or uncompressed)."""
    p = Path(path)
    raw = p.read_bytes()
    if raw[:2] == b"\x1f\x8b":
        raw = gzip.decompress(raw)
    import io
    buf = io.BytesIO(raw)
    (root_type,) = struct.unpack(">b", _read_exact(buf, 1))
    if root_type != 10:
        raise ValueError(f"Expected root Compound (10), got {root_type}")
    _ = _read_string(buf)
    return _read_payload(buf, 10)


def parse_structure_blocks(nbt: Dict[str, Any]) -> Tuple[Tuple[int, int, int], Dict[Tuple[int, int, int], Dict[str, Any]]]:
    """Return ((sx, sy, sz), {(x, y, z): {'name': str, 'props': dict, 'nbt': dict|None}})."""
    size = tuple(int(v) for v in nbt.get("size", [0, 0, 0]))
    palette = nbt.get("palette", [])
    blocks: Dict[Tuple[int, int, int], Dict[str, Any]] = {}
    for b in nbt.get("blocks", []):
        pos = tuple(int(v) for v in b["pos"])
        state_idx = int(b["state"])
        if state_idx < 0 or state_idx >= len(palette):
            continue
        pal = palette[state_idx]
        name = pal.get("Name", "minecraft:air")
        if name in ("minecraft:air", "minecraft:cave_air", "minecraft:void_air", "minecraft:structure_void"):
            continue
        props = {str(k): str(v) for k, v in (pal.get("Properties") or {}).items()}
        be_nbt = b.get("nbt")
        blocks[pos] = {"name": name, "props": props, "nbt": be_nbt}
    return size, blocks
