"""Read localized item names and descriptions from the installed game."""
from functools import lru_cache
from html import unescape
from pathlib import Path
import re
import struct

import extract_game_file as game


ITEM_BUNDLES = ("item.msgbnd.dcx", "item_dlc01.msgbnd.dcx", "item_dlc02.msgbnd.dcx")
ITEM_KINDS = {"weapon": "Weapon", "armor": "Protector", "talisman": "Accessory",
              "goods": "Goods", "spell": "Magic"}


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


def binder_entries(data: bytes):
    """Yield (name, offset, size) for Elden Ring's PC BND4/BHF4 files."""
    if (data[:4] not in (b"BND4", b"BHF4") or data[10] != 1
            or struct.unpack_from("<Q", data, 32)[0] != 36):
        raise ValueError("Unsupported Elden Ring binder")
    unicode = bool(data[48])
    count = struct.unpack_from("<I", data, 12)[0]
    for index in range(count):
        size, offset, _id, name_at = struct.unpack_from("<QIII", data, 64 + index * 36 + 16)
        name = (utf16_at(data, name_at) if unicode
                else data[name_at:data.index(b"\0", name_at)].decode("cp932"))
        yield name.replace("\\", "/").rsplit("/", 1)[-1], offset, size


def merge_bundle(tables: dict, data: bytes, game_dir: Path) -> None:
    data = game.decompress_dcx(data, game_dir)
    valid = {prefix + part for prefix in ITEM_KINDS.values() for part in ("Name", "Info", "Caption")}
    for name, offset, size in binder_entries(data):
        match = re.fullmatch(r"([A-Za-z]+)(?:_dlc0[12])?\.fmg", name, re.IGNORECASE)
        if match and match[1] in valid:
            tables.setdefault(match[1], {}).update(fmg_names(data[offset:offset + size]))


@lru_cache(maxsize=4)
def data0_index(game_dir: Path) -> dict:
    _, buckets = game.read_bhd(game_dir / "Data0.bhd")
    return {entry.hash: entry for bucket in buckets for entry in bucket}


@lru_cache(maxsize=4)
def read_text(game_dir: Path, mod_dir: Path | None, language: str) -> dict:
    locale = "zhocn" if language == "zh" else "engus"
    tables = {}
    sources = [(None, lang) for lang in dict.fromkeys(("engus", locale))]
    if mod_dir:
        sources += [(mod_dir, lang) for lang in dict.fromkeys(("engus", locale))]
    entries = data0_index(game_dir) if (game_dir / "Data0.bhd").is_file() else {}
    for root, lang in sources:
        for name in ITEM_BUNDLES:
            if root:
                path = root / "msg" / lang / name
                if path.is_file():
                    merge_bundle(tables, path.read_bytes(), game_dir)
            else:
                entry = entries.get(game.hash_path(f"/msg/{lang}/{name}"))
                if entry:
                    merge_bundle(tables, game.read_entry("Data0", entry, game_dir), game_dir)
    return tables


def item_kind(kind: str) -> str:
    if kind in ("weapon", "arrow", "bolt"):
        return "weapon"
    if kind in ("head", "chest", "arms", "legs"):
        return "armor"
    return kind


def display_name(tables: dict, kind: str, item: int) -> str | None:
    kind = item_kind(kind)
    table = tables.get(ITEM_KINDS[kind] + "Name", {})
    if kind == "weapon" and item not in table and item % 100:
        if base := table.get(item // 100 * 100):
            return f"{base} +{item % 100}"
    return table.get(item) or (tables.get("GoodsName", {}).get(item) if kind == "spell" else None)


def description(tables: dict, kind: str, item: int) -> str | None:
    kind = item_kind(kind)
    prefix = ITEM_KINDS[kind]
    ids = (item, item // 100 * 100) if kind == "weapon" and item % 100 else (item,)
    prefixes = (prefix, "Goods") if kind == "spell" else (prefix,)
    for current in prefixes:
        for suffix in ("Caption", "Info"):
            values = tables.get(current + suffix, {})
            for item_id in ids:
                if desc := values.get(item_id):
                    desc = re.sub(r"<br\s*/?>", "\n", desc, flags=re.I)
                    return unescape(re.sub(r"</?(?:font|u|b|i|textformat)\b[^>]*>", "", desc, flags=re.I))
    return None
