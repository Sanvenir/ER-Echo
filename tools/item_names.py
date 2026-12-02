"""Read localized item names from the user's game or Convergence installation."""
from functools import lru_cache
from pathlib import Path
import re
import struct

import extract_game_file as game


ITEM_BUNDLES = ("item.msgbnd.dcx", "item_dlc01.msgbnd.dcx", "item_dlc02.msgbnd.dcx")
NAME_TABLES = {"WeaponName": "weapon", "ProtectorName": "armor", "AccessoryName": "talisman",
               "GoodsName": "goods", "MagicName": "spell"}


def utf16_at(data: bytes, offset: int) -> str:
    end = offset
    while end + 1 < len(data) and data[end:end + 2] != b"\0\0":
        end += 2
    return data[offset:end].decode("utf-16le", errors="replace")


def fmg_names(data: bytes) -> dict[int, str]:
    if data[:4] != b"\0\0\x02\0" or data[8] != 1:
        raise ValueError("Unsupported FMG")
    count, _string_count, strings = struct.unpack_from("<II4xQ", data, 12)
    result = {}
    for group in range(count):
        index, first, last = struct.unpack_from("<Iii", data, 40 + group * 16)
        positions = data[strings + index * 8:strings + (index + last - first + 1) * 8]
        for item, (offset,) in enumerate(struct.iter_unpack("<Q", positions), first):
            if offset:
                label = utf16_at(data, offset).strip()
                if label and label != "[ERROR]":
                    result[item] = label
    return result


def merge_bundle(names: dict, data: bytes, game_dir: Path) -> None:
    data = game.decompress_dcx(data, game_dir)
    if not data.startswith(b"BND4") or struct.unpack_from("<Q", data, 32)[0] != 36:
        raise ValueError("Unsupported message binder")
    count = struct.unpack_from("<I", data, 12)[0]
    for entry in range(count):
        size, offset, _id, name_at = struct.unpack_from("<QIII", data, 64 + entry * 36 + 16)
        name = utf16_at(data, name_at).replace("\\", "/").rsplit("/", 1)[-1]
        match = re.fullmatch(r"([A-Za-z]+)(?:_dlc0[12])?\.fmg", name, re.IGNORECASE)
        if match and match[1] in NAME_TABLES:
            kind = NAME_TABLES[match[1]]
            names.setdefault(kind, {}).update(fmg_names(data[offset:offset + size]))


@lru_cache(maxsize=8)
def read_names(game_dir: Path, mod_dir: Path | None, language: str) -> dict:
    locale = "zhocn" if language == "zh" else "engus"
    names = {}
    if mod_dir:
        for folder in dict.fromkeys((mod_dir / "msg" / "engus", mod_dir / "msg" / locale)):
            for name in ITEM_BUNDLES:
                path = folder / name
                if path.is_file():
                    merge_bundle(names, path.read_bytes(), game_dir)
        if names:
            return names
    _, buckets = game.read_bhd(game_dir / "Data0.bhd")
    entries = {entry.hash: entry for bucket in buckets for entry in bucket}
    for name in ITEM_BUNDLES:
        entry = entries.get(game.hash_path(f"/msg/{locale}/{name}"))
        if entry:
            merge_bundle(names, game.read_entry("Data0", entry, game_dir), game_dir)
    return names


def display_name(names: dict, kind: str, item: int) -> str | None:
    if kind in ("weapon", "arrow", "bolt"):
        table = names.get("weapon", {})
        if item not in table and item % 100 and (base := table.get(item // 100 * 100)):
            return f"{base} +{item % 100}"
    elif kind in ("head", "chest", "arms", "legs"):
        table = names.get("armor", {})
    else:
        table = names.get(kind, {})
    return table.get(item) or (names.get("goods", {}).get(item) if kind == "spell" else None)
