"""Read item illustrations from the selected game's local PC menu data."""
from functools import lru_cache
from io import BytesIO
from pathlib import Path
import re
import struct
from threading import Lock
from xml.etree import ElementTree

from PIL import Image

import extract_game_file as game
from item_names import binder_entries, data0_index, item_kind, utf16_at


# PC regulation AES key and field layouts documented by SoulsFormats and Paramdex.
REGULATION_KEY = bytes.fromhex("99bffc366a6bc8c6f5827d093602d676c42892a01c207fb024d3af4e493fef99")
ICON_FIELDS = {
    "EquipParamWeapon.param": ("weapon", (190,)),
    "EquipParamProtector.param": ("armor", (166, 168)),
    "EquipParamAccessory.param": ("talisman", (38,)),
    "EquipParamGoods.param": ("goods", (48,)),
    "Magic.param": ("spell", (20,)),
}
MENU_DIR = "menu/hi"
SOLO = "00_solo.tpfbhd"
ART_ERRORS = (OSError, ValueError, AttributeError, AssertionError, struct.error,
              ImportError, RuntimeError, ElementTree.ParseError)
_atlas_lock = Lock()


def param_icons(data: bytes, fields: tuple[int, ...], *, goods=False) -> dict:
    if data[44:46] != b"\0\x85":
        raise ValueError("Unsupported Elden Ring PARAM layout")
    count = struct.unpack_from("<H", data, 10)[0]
    rows = [struct.unpack_from("<i4xQ", data, 64 + index * 24) for index in range(count)]
    end = struct.unpack_from("<Q", data, 16)[0]
    result = {}
    for (row, offset), next_offset in zip(rows, [offset for _, offset in rows[1:]] + [end]):
        size = 63 if goods else max(fields) + 2
        if offset + size > min(next_offset, len(data)):
            continue
        ids = (struct.unpack_from("<H", data, offset + at)[0] for at in fields)
        icons = tuple(dict.fromkeys(value for value in ids if 0 < value < 65535))
        # Learnable sorceries and incantations share the Magic row's ID. Use
        # the inventory illustration, not the Magic row's HUD icon.
        if not goods or data[offset + 62] in (5, 16, 17, 18):
            result[row] = icons
    return result


@lru_cache(maxsize=4)
def read_icons(path: Path, game_dir: Path) -> dict:
    data = path.read_bytes()
    if data[:4] not in (b"BND4", b"DCX\0"):
        data = game.aes_decrypt(data[16:], REGULATION_KEY, data[:16])
    binder = game.decompress_dcx(data, game_dir)
    icons = {}
    for name, offset, size in binder_entries(binder):
        if name in ICON_FIELDS:
            kind, fields = ICON_FIELDS[name]
            param = game.decompress_dcx(binder[offset:offset + size], game_dir)
            icons[kind] = param_icons(param, fields, goods=kind == "goods")
    return icons


def menu_asset(root: Path, name: str, packed: bool) -> bytes | None:
    path = root / MENU_DIR / name
    if path.is_file():
        return path.read_bytes()
    if packed:
        entry = data0_index(root).get(game.hash_path(f"/{MENU_DIR}/{name}"))
        if entry:
            return game.read_entry("Data0", entry, root)
    return None


@lru_cache(maxsize=4)
def solo_index(root: Path, packed: bool):
    header = menu_asset(root, SOLO, packed)
    if header is None:
        return None
    data_file = root / MENU_DIR / "00_solo.tpfbdt"
    base, bound = 0, data_file.stat().st_size if data_file.is_file() else 0
    if not bound and packed:
        entry = data0_index(root).get(game.hash_path(f"/{MENU_DIR}/00_solo.tpfbdt"))
        if entry and not entry.aes_key:
            data_file, base, bound = root / "Data0.bdt", entry.offset, entry.size
    if not bound:
        return None
    entries = {}
    for name, offset, size in binder_entries(header):
        match = re.fullmatch(r"MENU_Knowledge_(\d+)\.tpf\.dcx", name, re.I)
        if match and 0 <= offset <= bound - size:
            entries[int(match[1])] = (base + offset, size)
    return data_file, entries


def pc_textures(data: bytes):
    if data[:4] != b"TPF\0" or data[12] != 0:
        raise ValueError("Unsupported PC TPF")
    count = struct.unpack_from("<I", data, 8)[0]
    for index in range(count):
        offset, size, name = struct.unpack_from("<II4xI", data, 16 + index * 20)
        yield name, offset, size


def solo_texture(root: Path, game_dir: Path, icon: int) -> bytes | None:
    source = solo_index(root, root == game_dir)
    if source is None or icon not in source[1]:
        return None
    data_file, entries = source
    offset, size = entries[icon]
    with data_file.open("rb") as data:
        data.seek(offset)
        tpf = game.decompress_dcx(data.read(size), game_dir)
    for _, start, length in pc_textures(tpf):
        return tpf[start:start + length]
    return None


@lru_cache(maxsize=4)
def atlas_index(root: Path, game_dir: Path) -> dict:
    data = menu_asset(root, "01_common.sblytbnd.dcx", root == game_dir)
    if data is None:
        return {}
    bundle = game.decompress_dcx(data, game_dir)
    icons = {}
    for name, offset, size in binder_entries(bundle):
        if not name.endswith(".layout"):
            continue
        layout = ElementTree.fromstring(bundle[offset:offset + size])
        name = Path(layout.attrib["imagePath"]).stem.casefold()
        for node in layout.findall("SubTexture"):
            match = re.fullmatch(r"MENU_ItemIcon_(\d+)\.png", node.attrib["name"], re.I)
            if match:
                x, y, w, h = (int(node.attrib[key]) for key in ("x", "y", "width", "height"))
                icons[int(match[1])] = name, (x, y, x + w, y + h)
    return icons


@lru_cache(maxsize=1)
def common_textures(root: Path, game_dir: Path):
    data = menu_asset(root, "01_common.tpf.dcx", root == game_dir)
    if data is None:
        return b"", {}
    tpf = game.decompress_dcx(data, game_dir)
    return tpf, {utf16_at(tpf, name).casefold(): (offset, size)
                 for name, offset, size in pc_textures(tpf)}


def atlas_texture(root: Path, game_dir: Path, icon: int):
    entry = atlas_index(root, game_dir).get(icon)
    if entry:
        name, box = entry
        tpf, entries = common_textures(root, game_dir)
        if name in entries:
            offset, size = entries[name]
            return tpf[offset:offset + size], box
    return None


def png_texture(dds: bytes, crop=None) -> bytes:
    with Image.open(BytesIO(dds)) as texture:
        icon = (texture.crop(crop) if crop else texture).convert("RGBA")
        if bounds := icon.getbbox():
            icon = icon.crop(bounds)
        icon.thumbnail((300, 300), Image.Resampling.LANCZOS)
        with BytesIO() as output:
            icon.save(output, format="PNG")
            return output.getvalue()


@lru_cache(maxsize=96)
def read_artwork(root: Path, game_dir: Path, icon: int, *, atlas=False) -> bytes | None:
    if atlas:
        entry = atlas_texture(root, game_dir, icon)
        return png_texture(*entry) if entry else None
    dds = solo_texture(root, game_dir, icon)
    return png_texture(dds) if dds else None


class ItemArt:
    def __init__(self, game_dir: Path, mod_dir: Path | None):
        self.game_dir = game_dir
        self.roots = (mod_dir, game_dir) if mod_dir else (game_dir,)
        path = next((root / "regulation.bin" for root in self.roots
                     if (root / "regulation.bin").is_file()), None)
        self.icons = read_icons(path, game_dir) if path else {}

    def image(self, kind: str, item: int) -> bytes | None:
        kind = item_kind(kind)
        table = self.icons.get(kind, {})
        ids = table.get(item, ())
        if not ids and kind == "weapon":
            ids = table.get(item // 100 * 100, ())
        if kind == "spell":
            ids = tuple(dict.fromkeys(self.icons.get("goods", {}).get(item, ()) + ids))
        # Check the selected edition's menu first. It may replace a base-game icon.
        for root in self.roots:
            for atlas in (False, True):
                for icon in ids:
                    try:
                        if atlas:
                            with _atlas_lock:
                                image = read_artwork(root, self.game_dir, icon, atlas=True)
                        else:
                            image = read_artwork(root, self.game_dir, icon)
                        if image:
                            return image
                    except ART_ERRORS:
                        continue
        return None
