"""Build the ER Echo AI binder using the installed game's BND4 layout."""
from pathlib import Path
import struct

import extract_game_file as game
from pack_talk_esd import GAME, oodle_compress

ROOT = Path(__file__).resolve().parents[1]
LOGIC_ID = 96720
NAME = f"{LOGIC_ID:06}_logic"


def name_hash(path):
    value = 0
    for c in "/" + path.lower().replace("\\", "/"):
        value = (37 * value + ord(c)) & 0xffffffff
    return value


def build():
    game.GAME_DIR = GAME
    template = game.hash_path("/script/010000_logic.luabnd.dcx")
    archive, entry = next((a, e) for a, e in game.all_entries() if e.hash == template)
    dcx = game.read_entry(archive, entry)
    raw = game.decompress_dcx(dcx)
    assert raw[:4] == b"BND4" and struct.unpack_from("<I", raw, 12)[0] == 3
    header_end = struct.unpack_from("<Q", raw, 40)[0]
    header = bytearray(raw[:header_end])
    payload = bytearray()
    hashes = []
    for i in range(3):
        rec = 64 + 36 * i
        size, _, offset, file_id, path_offset = struct.unpack_from("<QQIII", raw, rec + 8)
        path = raw[path_offset:header_end].decode("utf-16-le").split("\0")[0]
        path = path.replace("010000_logic", NAME)
        encoded = path.encode("utf-16-le")
        header[path_offset:path_offset + len(encoded)] = encoded
        hashes.append((name_hash(path), i))
        data = raw[offset:offset+size]
        if file_id == 1000:
            data = (ROOT / "ai" / (NAME + ".lua")).read_bytes()
        elif file_id in (1000000, 1000001):
            data = data.replace("common10000".encode("utf-16-le"), "erEcho96720".encode("utf-16-le"))
            if file_id == 1000001:
                assert data[:4] == b"LUAI" and struct.unpack_from("<I", data, 16)[0] == 10000
                data = data[:16] + struct.pack("<I", LOGIC_ID) + data[20:]
        else:
            raise ValueError(f"unexpected binder entry {file_id}")
        payload.extend(bytes(-len(payload) % 16))
        struct.pack_into("<QQI", header, rec + 8, len(data), len(data), header_end + len(payload))
        payload.extend(data)
    table = struct.unpack_from("<Q", header, 56)[0]
    entries, groups = struct.unpack_from("<QI", header, table)
    index = 0
    for bucket in range(groups):
        items = sorted(item for item in hashes if item[0] % groups == bucket)
        struct.pack_into("<II", header, table + 16 + 8 * bucket, len(items), index)
        for h, i in items:
            struct.pack_into("<II", header, entries + 8 * index, h, i)
            index += 1
    bnd = bytes(header + payload)
    compressed = oodle_compress(bnd)
    result = dcx[:28] + struct.pack(">II", len(bnd), len(compressed)) + dcx[36:76] + compressed
    assert game.decompress_dcx(result) == bnd
    return result


if __name__ == "__main__":
    out = ROOT / "ai" / (NAME + ".luabnd.dcx")
    out.write_bytes(build())
    print(out)
