"""Independent companion archives used by Setup and loaded directly by the DLL."""
from __future__ import annotations

from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import tempfile
from uuid import uuid4

import er_echo_setup as setup
import export_profile_from_save as save_core


STATS = ("vigor", "mind", "endurance", "strength", "dexterity",
         "intelligence", "faith", "arcane")
# The extra slots (16 and 21) are engine placeholders, not player equipment.
EQUIPMENT = ("weapon",) * 6 + ("arrow", "bolt", "arrow", "bolt", "arrow", "bolt") + (
    "head", "chest", "arms", "legs", None, "talisman", "talisman", "talisman",
    "talisman", None)


def edition(target: setup.Target) -> str:
    return {setup.KIND_ME2: "vanilla", setup.KIND_ME3: "convergence"}[target.kind]


def archive_roots(target: setup.Target) -> list[Path]:
    bases = [Path(value) for key in ("LOCALAPPDATA", "APPDATA") if (value := os.environ.get(key))]
    data_dirs = [base / "ER-Echo" for base in bases or [Path.home()]]
    data_dirs.append(target.root / "ER-Echo-data")
    return list(dict.fromkeys(root / "archives" / edition(target) for root in data_dirs))


@contextmanager
def archive_staging(target: setup.Target, log):
    errors = []
    for index, root in enumerate(archive_roots(target)):
        try:
            root.mkdir(parents=True, exist_ok=True)
            staging = tempfile.TemporaryDirectory(prefix=".import-", dir=root)
        except OSError as exc:
            errors.append(str(exc))
            continue
        with staging as directory:
            if index:
                log(setup.tr(f"将队友档案保存到 {root}", f"Saving companion archives to {root}"))
            yield root, Path(directory)
        return
    raise OSError(setup.tr("无法创建队友档案目录。", "Could not create the companion archive folder.")
                  + "\n" + "\n".join(errors))


def atomic_write(path: Path, value: str) -> None:
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n",
                                     dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(value)
            stream.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def write_json(path: Path, value: dict) -> None:
    atomic_write(path, json.dumps(value, ensure_ascii=False, indent=2) + "\n")


def read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def archive_list(target: setup.Target) -> list[Path]:
    found = {}
    for root in archive_roots(target):
        try:
            for path in root.glob("*/archive.json"):
                try:
                    found[path] = path.stat().st_ctime_ns
                except OSError:
                    continue
        except OSError:
            continue
    return sorted(found, key=lambda path: (found[path], path.parent.name))


def active_archive(target: setup.Target) -> Path | None:
    if not target.ini_path.is_file():
        return None
    text = target.ini_path.read_text(encoding="utf-8-sig", errors="replace")
    match = re.search(r"(?m)^\s*archive_roster\s*=\s*(.+)$", text)
    if match:
        return Path(match[1].strip()).with_name("archive.json")
    return None


def _read_archive(target: setup.Target, archive: Path) -> dict:
    roots = []
    for root in archive_roots(target):
        try:
            roots.append(root.resolve())
        except OSError:
            continue
    if archive.name != "archive.json" or archive.resolve().parent.parent not in roots:
        raise ValueError(setup.tr("档案属于其他游戏版本。", "Archive is for another edition."))
    data = read_json(archive)
    if data.get("v") != 1 or data.get("edition") != edition(target):
        raise ValueError(setup.tr("档案格式或版本不匹配。", "Archive format or edition does not match."))
    for entry in data["profiles"]:
        name = entry["file"]
        if Path(name).name != name or not name.endswith(".json"):
            raise ValueError(f"Invalid profile filename: {name}")
    return data


def _visible_entries(data: dict):
    return (entry for entry in data["profiles"] if not entry.get("deleted", False))


def profile_candidates(target: setup.Target, archive: Path) -> dict[Path, bool]:
    return {archive.parent / entry["file"]: entry.get("candidate", True)
            for entry in _visible_entries(_read_archive(target, archive))}


def profile_paths(target: setup.Target, archive: Path, *,
                  candidates_only: bool = False) -> list[Path]:
    return [path for path, candidate in profile_candidates(target, archive).items()
            if candidate or not candidates_only]


def activate(target: setup.Target, archive: Path) -> list[Path]:
    profiles = profile_paths(target, archive, candidates_only=True)
    for path in profiles:
        read_json(path)
    setup.write_ini(target.ini_path, profiles, lambda _: None,
                    archive_roster=archive.with_name("roster.json"))
    return profiles


def update_candidates(target: setup.Target, archive: Path, paths: list[Path],
                      candidate: bool | None) -> None:
    """Change availability, or remove the selected profiles from the archive."""
    manifest_before = archive.read_text(encoding="utf-8")
    data = _read_archive(target, archive)
    entries = {archive.parent / entry["file"]: entry for entry in _visible_entries(data)}
    if any(path not in entries for path in paths):
        raise ValueError(setup.tr("队友档案已更新，请重新选择。", "The archive changed. Select the companions again."))
    previous = [path for path, entry in entries.items() if entry.get("candidate", True)]
    for path in paths:
        if candidate is None:
            entries[path]["deleted"] = True
        else:
            entries[path]["candidate"] = candidate
    current = [archive.parent / entry["file"] for entry in _visible_entries(data)
               if entry.get("candidate", True)]

    roster_path = archive.with_name("roster.json")
    roster_before = None
    roster = None
    if previous != current and roster_path.is_file():
        roster_before = roster_path.read_text(encoding="utf-8")
        roster = json.loads(roster_before)
        new_indices = {path: index for index, path in enumerate(current)}
        for slot, index in enumerate(roster["slots"]):
            if 0 <= index < len(previous) and previous[index] in new_indices:
                roster["slots"][slot] = new_indices[previous[index]]
            else:
                roster["slots"][slot] = -1
                if "loadouts" in roster:
                    roster["loadouts"][slot] = {"equipment": [None] * 22, "magic": None}
                if "loadout_sources" in roster:
                    roster["loadout_sources"][slot] = None

    active = previous != current and active_archive(target) == archive
    write_json(archive, data)
    roster_written = False
    try:
        if roster is not None:
            write_json(roster_path, roster)
            roster_written = True
        if active:
            setup.write_ini(target.ini_path, current, lambda _: None, archive_roster=roster_path)
    except (OSError, ValueError):
        atomic_write(archive, manifest_before)
        if roster_written:
            atomic_write(roster_path, roster_before)
        raise


def discover_saves(target: setup.Target, extra: Path | None = None) -> list[Path]:
    vanilla = edition(target) == "vanilla"
    endings = (".sl2",) if vanilla else (".cnv", ".cnv.co2")
    names = set()
    configs = [target.root / setup.ME3_VANILLA_PROFILE] if vanilla else setup.me3_profiles(target.root)
    for path in configs:
        if path.is_file():
            config = path.read_text(encoding="utf-8-sig", errors="replace")
            names.update(name.lower() for name in re.findall(
                r'(?m)^\s*savefile\s*=\s*["\']([^"\']+)["\']', config))
    base = Path(os.environ.get("APPDATA") or Path.home()) / "EldenRing"
    found = []
    for folder in (base, extra) if extra and extra.is_dir() else (base,):
        for path in folder.rglob("*"):
            if path.is_file() and (path.name.lower().endswith(endings) or path.name.lower() in names):
                found.append(path.resolve())
    if extra and extra.is_file():
        other_endings = (".cnv", ".cnv.co2") if vanilla else (".sl2",)
        if extra.name.lower().endswith(other_endings) and extra.name.lower() not in names:
            raise ValueError(setup.tr("存档扩展名和当前版本不匹配。",
                                      "The save extension does not match this edition."))
        found.append(extra.resolve())
    elif extra and not extra.is_dir():
        raise FileNotFoundError(extra)
    return sorted(set(found), key=lambda path: (-path.stat().st_mtime_ns, str(path).lower()))


def add_profile(archive_dir: Path, entries: list[dict], profile: dict,
                source: Path | None = None, slot: int | None = None) -> None:
    name = f"{len(entries) + 1:03}.json"
    entry = {"file": name}
    if source is not None:
        entry.update(save=str(source), slot=slot, character=profile["name"])
    include_loadout(profile)
    write_json(archive_dir / name, profile)
    entries.append(entry)


def include_loadout(profile: dict) -> None:
    owned = profile.setdefault("owned", {})
    for kind, item in zip(EQUIPMENT, profile["equipment_param_ids"]):
        if kind and item >= 0:
            owned[kind] = sorted(set(owned.get(kind, ())) | {item})
    spells = {item for item in profile.get("magic", ()) if item >= 0}
    if spells:
        owned["spell"] = sorted(set(owned.get("spell", ())) | spells)


def update_profile(path: Path, before: dict, profile: dict) -> None:
    if read_json(path) != before:
        raise ValueError(setup.tr("角色文件已更新，请重新打开编辑器。", "The profile changed. Reopen the editor."))
    roster_path = path.with_name("roster.json")
    rollback = None
    if roster_path.is_file():
        original_roster = roster_path.read_text(encoding="utf-8-sig")
        roster = json.loads(original_roster)
        touched = False
        for source, loadout in zip(roster.get("loadout_sources", ()), roster.get("loadouts", ())):
            if source is None or Path(source) != path:
                continue
            for index, (old, new) in enumerate(zip(before["equipment_param_ids"],
                                                   profile["equipment_param_ids"])):
                if old != new and loadout["equipment"][index] is not None:
                    loadout["equipment"][index] = None
                    touched = True
            if before.get("magic") != profile.get("magic") and loadout.get("magic") is not None:
                loadout["magic"] = None
                touched = True
        if touched:
            write_json(roster_path, roster)
            rollback = original_roster
    try:
        write_json(path, profile)
    except OSError:
        if rollback is not None:
            atomic_write(roster_path, rollback)
        raise


def create_archive(target: setup.Target, label: str, extra: Path | None = None,
                   log=print, migrate: bool = False) -> Path:
    import profile_export_gui as exporter

    saves = discover_saves(target, extra)
    payload = setup.payload_dir()
    tables = payload / "tables" / edition(target)
    exporter.lookup_tables(tables)
    entries = []
    with archive_staging(target, log) as (root, staging):
        final = root / uuid4().hex
        if migrate:
            migrate_profiles(target, staging, final, entries, saves, log)
        if not entries:
            for path in saves:
                log(setup.tr(f"正在扫描 {path}", f"Scanning {path}"))
                try:
                    rows = exporter.scan_save(path)
                except (OSError, ValueError, IndexError, save_core.struct.error, SystemExit) as exc:
                    log(setup.tr(f"无法读取 {path.name}（{exc}）",
                                 f"Could not read {path.name} ({exc})"))
                    continue
                for row in rows:
                    ch = row["ch"]
                    profile = save_core.build_profile(row["slot"], ch, row["payload"],
                                                      source=path.parent.name)
                    if not profile["face_hex"]:
                        log(setup.tr(f"跳过 {ch['name']}，无法读取外观。",
                                     f"Skipped {ch['name']}: appearance could not be read."))
                        continue
                    if not ch["complete"]:
                        log(setup.tr(f"{ch['name']} 的装备无法读取，可在 Setup 中重新配置。",
                                     f"{ch['name']}'s loadout could not be read and can be set in Setup."))
                    profile["runes"] = ch["runes"]
                    add_profile(staging, entries, profile, path, row["slot"])
        if not entries:
            for path in sorted((payload / "shared" / "profiles").glob("builtin_*.json")):
                profile = read_json(path)
                if edition(target) == "convergence":
                    profile["equipment_param_ids"] = [-1] * 22
                    profile["magic"] = []
                    profile["unlocked_magic_slots"] = 0
                add_profile(staging, entries, profile)
            if not entries:
                raise ValueError(setup.tr("没有可用角色或内置角色。", "No importable or built-in companions."))
            log(setup.tr("未找到可导入角色，已加入内置队友。", "Added a built-in companion."))
        write_json(staging / "archive.json", {"v": 1, "edition": edition(target),
                                             "name": label, "profiles": entries})
        staging.rename(final)
    return final / "archive.json"


def migrate_profiles(target: setup.Target, staging: Path, final: Path,
                     entries: list, saves: list[Path], log) -> None:
    for ini in (target.ini_path, target.root / "er_echo.ini"):
        if ini.is_file():
            break
    else:
        return
    match = re.search(r"(?m)^\s*profiles\s*=\s*(.*)$",
                      ini.read_text(encoding="utf-8-sig", errors="replace"))
    if not match:
        return
    old_profiles = [value.strip() for value in match[1].split(",") if value.strip()]
    migrated = {}
    for index, value in enumerate(old_profiles):
        path = Path(value)
        options = ([path] if path.is_absolute() else
                   [root / path for root in (target.game_dir or target.root, ini.parent)])
        source_path = next((candidate for candidate in options if candidate.is_file()), None)
        if source_path is None:
            log(setup.tr(f"找不到旧版角色文件 {path}", f"Could not find legacy profile {path}"))
            continue
        try:
            profile = read_json(source_path)
        except (OSError, ValueError) as exc:
            log(setup.tr(f"无法迁移 {path}（{exc}）", f"Could not migrate {path} ({exc})"))
            continue
        source = profile.get("source", {})
        matches = [save for save in saves if save.parent.name == source.get("steam_id")]
        linked = matches[0] if len(matches) == 1 and "slot" in source else None
        migrated[index] = len(entries)
        add_profile(staging, entries, profile, linked, source.get("slot"))
    try:
        migrate_roster(target, staging, final, old_profiles, migrated)
    except (OSError, ValueError, KeyError, IndexError, TypeError) as exc:
        log(setup.tr(f"未能迁移旧出战名单（{exc}）", f"Could not migrate the old roster ({exc})"))


def migrate_roster(target: setup.Target, staging: Path, final: Path,
                   old_profiles: list[str], migrated: dict[int, int]) -> None:
    old_roster_path = (target.game_dir or target.root) / "er_echo_roster.json"
    if not old_roster_path.is_file() or not migrated:
        return
    roster = read_json(old_roster_path)
    old_paths = {Path(old_profiles[old]): final / f"{new + 1:03}.json"
                 for old, new in migrated.items()}
    sources = roster.get("loadout_sources", [])
    if not any(source and Path(source) in old_paths for source in sources):
        return
    for index, source in enumerate(sources):
        path = old_paths.get(Path(source)) if source else None
        if path:
            sources[index] = str(path)
        else:
            sources[index] = None
            roster["loadouts"][index] = {"equipment": [None] * 22, "magic": None}
    roster["slots"] = [migrated.get(index, -1) for index in roster["slots"]]
    write_json(staging / "roster.json", roster)


def refresh_faces(target: setup.Target, archive: Path, log=print) -> int:
    cached = {}
    count = 0
    for entry in _visible_entries(_read_archive(target, archive)):
        path = archive.parent / entry["file"]
        save = entry.get("save")
        if not save:
            continue
        if save not in cached:
            try:
                cached[save] = dict(save_core.parse_bnd4(Path(save)))
            except (OSError, ValueError, IndexError, save_core.struct.error, SystemExit) as exc:
                log(setup.tr(f"无法读取 {save}（{exc}）", f"Could not read {save} ({exc})"))
                cached[save] = {}
        data = cached[save].get(f"USER_DATA{entry['slot']:03}", b"")[0x10:]
        char = save_core.find_pgd(data) if data else None
        face = save_core.find_face(data) if char and char["name"] == entry["character"] else None
        if face is None or len(data[face:face + save_core.FACE_SIZE]) != save_core.FACE_SIZE:
            log(setup.tr(f"找不到 {entry['character']} 的原槽位外观。",
                         f"Cannot match {entry['character']}'s appearance in the original slot."))
            continue
        profile = read_json(path)
        profile.update(face_hex=data[face:face + save_core.FACE_SIZE].hex(),
                       body_type=char.get("body_type", 0))
        write_json(path, profile)
        count += 1
    return count


def level_cost(level: int) -> int:
    return (5 + max(0, level - 11)) * (level + 81) ** 2 // 50 + 1


def level_up(profile: dict, attribute: str) -> None:
    stats = profile["stats"]
    level = profile["level"]
    cost = level_cost(level)
    if attribute not in STATS or stats[attribute] >= 99 or level >= 713:
        raise ValueError(setup.tr("该属性或等级已达上限。", "This attribute or level is capped."))
    if profile.get("runes", 0) < cost:
        raise ValueError(setup.tr("卢恩不足。", "Not enough runes."))
    if attribute in STATS[:3]:
        profile.setdefault("pool_stats", [stats[key] for key in STATS[:3]])
    stats[attribute] += 1
    profile.update(level=level + 1, runes=profile["runes"] - cost)
