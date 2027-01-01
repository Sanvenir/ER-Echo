"""Independent companion archives used by Setup and loaded directly by the DLL."""
from __future__ import annotations

from contextlib import contextmanager
import ctypes
from dataclasses import dataclass
from functools import lru_cache
import json
import os
from pathlib import Path
import re
import shutil
import time
from uuid import UUID, uuid4

import er_echo_setup as setup
import export_profile_from_save as save_core


STATS = ("vigor", "mind", "endurance", "strength", "dexterity",
         "intelligence", "faith", "arcane")
# The extra slots (16 and 21) are engine placeholders, not player equipment.
EQUIPMENT = ("weapon",) * 6 + ("arrow", "bolt", "arrow", "bolt", "arrow", "bolt") + (
    "head", "chest", "arms", "legs", None, "talisman", "talisman", "talisman",
    "talisman", None)


def edition(target: setup.Target) -> str:
    return target.edition


@lru_cache(maxsize=1)
def _local_low_appdata() -> Path | None:
    if os.name != "nt":
        return None
    folder_id = UUID("a520a1a4-1780-4ff6-bd18-167343c5af16")  # FOLDERID_LocalAppDataLow
    guid = (ctypes.c_ubyte * 16).from_buffer_copy(folder_id.bytes_le)
    value = ctypes.c_wchar_p()
    try:
        result = ctypes.windll.shell32.SHGetKnownFolderPath(
            ctypes.byref(guid), 0, None, ctypes.byref(value))
        return Path(value.value) if result == 0 and value.value else None
    finally:
        if value:
            ctypes.windll.ole32.CoTaskMemFree(value)


def archive_roots(target: setup.Target) -> list[Path]:
    bases = [Path(value) for key in ("LOCALAPPDATA", "APPDATA") if (value := os.environ.get(key))]
    if low := _local_low_appdata():
        bases.append(low)
    data_dirs = [base / "ER-Echo" for base in bases or [Path.home()]]
    data_dirs.append(target.root / "ER-Echo-data")
    # Match the paths written by write_ini even when AppData uses an 8.3 alias.
    roots = []
    for base in data_dirs:
        try:
            roots.append((base / "archives" / edition(target)).resolve())
        except OSError:
            continue
    return list(dict.fromkeys(roots))


@contextmanager
def archive_staging(target: setup.Target, log):
    errors = []
    for index, root in enumerate(archive_roots(target)):
        staging = root / f".import-{uuid4().hex}"
        try:
            root.mkdir(parents=True, exist_ok=True)
            # tempfile retries permission errors on Windows when os.access reports
            # a writable parent. Its check misses ACLs that deny creating children.
            staging.mkdir()
        except OSError as exc:
            errors.append(str(exc))
            continue
        try:
            if index:
                log(setup.tr(f"将队友档案保存到 {root}", f"Saving companion archives to {root}"))
            yield root, staging
        finally:
            if staging.is_dir():
                shutil.rmtree(staging)
        return
    raise OSError(setup.tr("无法创建队友档案目录。", "Could not create the companion archive folder.")
                  + "\n" + "\n".join(errors))


def atomic_write(path: Path, value: str) -> None:
    temporary = path.with_name(f".write-{uuid4().hex}.tmp")
    stream = temporary.open("x", encoding="utf-8", newline="\n")
    try:
        with stream:
            stream.write(value)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def write_json(path: Path, value: dict) -> None:
    atomic_write(path, json.dumps(value, ensure_ascii=False, indent=2) + "\n")


def read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8-sig"))


@contextmanager
def archive_lock(directory: Path):
    """Share an exclusive, crash-safe Windows file handle with the game."""
    path = directory / ".archive.lock"
    if os.name != "nt":
        import fcntl
        with path.open("ab") as stream:
            fcntl.flock(stream, fcntl.LOCK_EX)
            yield
        return
    from ctypes import wintypes
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    open_file = kernel.CreateFileW
    open_file.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                          wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
    open_file.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    deadline = time.monotonic() + 2
    while True:
        handle = open_file(str(path), 0xC0000000, 0, None, 4, 0x80, None)
        if handle != ctypes.c_void_p(-1).value:
            break
        error = ctypes.get_last_error()
        if error != 32 or time.monotonic() >= deadline:
            raise ctypes.WinError(error)
        time.sleep(0.02)
    try:
        yield
    finally:
        kernel.CloseHandle(handle)


def archive_list(target: setup.Target) -> list[Path]:
    found = {}
    for root in archive_roots(target):
        try:
            for path in root.glob("*/archive.json"):
                if path.parent.name.startswith("."):
                    continue
                try:
                    found[path] = path.stat().st_ctime_ns
                except OSError:
                    continue
        except OSError:
            continue
    return sorted(found, key=lambda path: (found[path], path.parent.name))


def _next_archive_name(target: setup.Target) -> str:
    taken = set()
    for archive in archive_list(target):
        try:
            name = read_json(archive)["name"]
        except (OSError, ValueError, KeyError, TypeError):
            continue
        if isinstance(name, str):
            taken.add(name.casefold())
    patterns = ("档案#{}", "Archive #{}")
    number = 1
    while any(pattern.format(number).casefold() in taken for pattern in patterns):
        number += 1
    return setup.tr(*patterns).format(number)


def active_archive(target: setup.Target) -> Path | None:
    if not target.ini_path.is_file():
        return None
    text = target.ini_path.read_text(encoding="utf-8-sig", errors="replace")
    match = re.search(r"(?m)^[ \t]*archive_roster[ \t]*=([^\r\n]*)", text)
    if match and (value := match[1].strip()):
        path = Path(value).with_name("archive.json")
        if path.is_file():
            return path
    return None


def _read_archive(target: setup.Target, archive: Path) -> dict:
    if archive.name != "archive.json" or archive.resolve().parent.parent not in archive_roots(target):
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
    with archive_lock(archive.parent):
        profiles = profile_paths(target, archive, candidates_only=True)
        for path in profiles:
            read_json(path)
        setup.write_ini(target.ini_path, profiles, lambda _: None,
                        archive_roster=archive.with_name("roster.json"))
    return profiles


def rename_archive(target: setup.Target, archive: Path, name: str) -> None:
    name = name.strip()
    if not name:
        raise ValueError(setup.tr("请输入档案名称。", "Enter an archive name."))
    data = _read_archive(target, archive)
    if data["name"] != name:
        data["name"] = name
        write_json(archive, data)


def delete_archive(target: setup.Target, archive: Path) -> None:
    _read_archive(target, archive)
    directory = archive.parent
    resolved = archive.resolve()
    if (directory.name.startswith(".")
            or resolved != directory.parent.resolve() / directory.name / archive.name):
        raise ValueError(setup.tr("只能删除实际的队友档案目录。", "Select the original archive folder."))

    active = active_archive(target)
    used_here = active is not None and active.resolve() == resolved
    ini = target.ini_path.resolve()
    for other in setup.find_installed_targets():
        if other.ini_path.resolve() == ini:
            continue
        other_active = active_archive(other)
        if other_active is not None and other_active.resolve() == resolved:
            raise ValueError(setup.tr(
                f"此档案也在 {other.root} 使用。请先到该游戏目录切换档案。",
                f"This archive is in use at {other.root}. Switch archives for that installation first."))

    pending = directory.with_name(f".delete-{uuid4().hex}")
    directory.rename(pending)
    try:
        if used_here:
            setup.write_ini(target.ini_path, [], lambda _: None, clear_archive=True)
    except (OSError, ValueError):
        pending.rename(directory)
        raise
    try:
        shutil.rmtree(pending)
    except OSError as exc:
        raise OSError(setup.tr(f"已移除档案，但无法清理目录 {pending}（{exc}）",
                               f"The archive was removed, but {pending} could not be cleaned up ({exc}).")) from exc


def update_candidates(target: setup.Target, archive: Path, paths: list[Path],
                      candidate: bool | None) -> None:
    """Change availability, or remove the selected profiles from the archive."""
    with archive_lock(archive.parent):
        _update_candidates(target, archive, paths, candidate)


def _update_candidates(target: setup.Target, archive: Path, paths: list[Path],
                       candidate: bool | None) -> None:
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
    _commit_candidates(target, archive, data, previous)


def _commit_candidates(target: setup.Target, archive: Path, data: dict, previous: list[Path]) -> None:
    """Commit the manifest and keep each squad slot attached to the same profile."""
    manifest_before = archive.read_text(encoding="utf-8")
    current = [archive.parent / entry["file"] for entry in _visible_entries(data)
               if entry.get("candidate", True)]
    if previous != current:
        data["setup_revision"] = uuid4().hex
        data["roster_revision"] = data["setup_revision"]

    roster_path = archive.with_name("roster.json")
    roster_before = None
    roster = None
    # Appending candidates leaves every existing roster index intact.
    if current[:len(previous)] != previous and roster_path.is_file():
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

    active = active_archive(target) if previous != current else None
    used_here = active is not None and active.resolve() == archive.resolve()
    write_json(archive, data)
    roster_written = False
    try:
        if roster is not None:
            write_json(roster_path, roster)
            roster_written = True
        if used_here:
            setup.write_ini(target.ini_path, current, lambda _: None, archive_roster=roster_path)
    except Exception:
        atomic_write(archive, manifest_before)
        if roster_written:
            atomic_write(roster_path, roster_before)
        raise


def discover_saves(target: setup.Target, extra: Path | None = None) -> list[Path]:
    return setup.find_saves(target, extra)


def add_profile(archive_dir: Path, entries: list[dict], profile: dict,
                source: Path | None = None, slot: int | None = None) -> Path:
    number = len(entries) + 1
    name = f"{number:03}.json"
    while (archive_dir / name).exists() or any(entry["file"] == name for entry in entries):
        number += 1
        name = f"{number:03}.json"
    entry = {"file": name}
    if source is not None:
        entry.update(save=str(source), slot=slot, character=profile["name"])
    include_loadout(profile)
    write_json(archive_dir / name, profile)
    entries.append(entry)
    return archive_dir / name


def include_loadout(profile: dict) -> None:
    owned = profile.setdefault("owned", {})
    for kind, item in zip(EQUIPMENT, profile["equipment_param_ids"]):
        if kind and item >= 0:
            owned[kind] = sorted(set(owned.get(kind, ())) | {item})
    spells = {item for item in profile.get("magic", ()) if item >= 0}
    if spells:
        owned["spell"] = sorted(set(owned.get("spell", ())) | spells)


def update_profile(path: Path, before: dict, profile: dict) -> None:
    with archive_lock(path.parent):
        _update_profile(path, before, profile)


def _update_profile(path: Path, before: dict, profile: dict) -> None:
    latest = read_json(path)
    edited = dict(profile)
    changed = {key for key in before.keys() | latest.keys() if before.get(key) != latest.get(key)}
    if changed - {"runes", "owned"}:
        raise ValueError(setup.tr("角色文件已更新，请重新打开编辑器。", "The profile changed. Reopen the editor."))
    if edited == before:
        return
    runes = latest.get("runes", 0) + edited.get("runes", 0) - before.get("runes", 0)
    if runes < 0:
        raise ValueError(setup.tr("队友的卢恩已变化，请重新打开编辑器。",
                                  "The companion's runes changed. Reopen the editor."))
    edited["runes"] = runes
    current_owned = latest.get("owned", {})
    edited_owned = edited.get("owned", {})
    edited["owned"] = {kind: sorted(set(current_owned.get(kind, ())) | set(edited_owned.get(kind, ())))
                       for kind in current_owned.keys() | edited_owned.keys()}
    manifest_path = path.with_name("archive.json")
    manifest = read_json(manifest_path)
    manifest["setup_revision"] = uuid4().hex
    if any(before.get(key) != edited.get(key) for key in ("equipment_param_ids", "magic")):
        manifest["roster_revision"] = manifest["setup_revision"]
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
    profile_written = False
    try:
        write_json(path, edited)
        profile_written = True
        write_json(manifest_path, manifest)
    except OSError:
        if profile_written:
            write_json(path, latest)
        if rollback is not None:
            atomic_write(roster_path, rollback)
        raise


def _scan_profiles(target: setup.Target, saves: list[Path], log, on_scan):
    import profile_export_gui as exporter

    if not saves:
        log(setup.tr("未找到当前游戏版本的存档。", "No saves found for the selected edition."))
        return
    exporter.lookup_tables(setup.payload_dir() / "tables" / edition(target))
    for index, path in enumerate(saves, 1):
        if on_scan is not None:
            on_scan(index, len(saves), path.name)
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
            yield path, row["slot"], profile


@dataclass
class ImportOption:
    archive: Path
    save: Path | None
    slot: int | None
    character: str
    profile: dict | None
    deleted_file: str | None = None
    previous: dict | None = None
    restore: bool = False


def _import_index(data: dict):
    registered = set()
    deleted = {}
    for entry in data["profiles"]:
        # Use the original name even if a companion was renamed in Setup.
        key = ((Path(entry["save"]).resolve(), entry["slot"], entry["character"])
               if entry.get("save") else entry["file"])
        if entry.get("deleted"):
            # A fresh import can leave older copies. Offer only the latest one.
            deleted[key] = entry
        else:
            registered.add(key)
    return registered, deleted


def scan_imports(target: setup.Target, archive: Path, extra: Path | None = None,
                 log=print, *, on_scan=None) -> list[ImportOption]:
    registered, deleted = _import_index(_read_archive(target, archive))
    options = {}
    if extra is not None and not extra.exists():
        log(setup.tr(f"找不到额外存档位置，已跳过 {extra}", f"Additional save location missing, skipped {extra}"))
        extra = None
    saves = discover_saves(target, extra)
    for save, slot, profile in _scan_profiles(target, saves, log, on_scan):
        key = save, slot, profile["name"]
        if key not in registered:
            options[key] = ImportOption(archive, *key, profile)

    for key, entry in deleted.items():
        if key in registered:
            continue
        try:
            previous = read_json(archive.parent / entry["file"])
            if not isinstance(previous, dict) or not {"name", "level"} <= previous.keys():
                raise ValueError(entry["file"])
        except (OSError, ValueError) as exc:
            log(setup.tr(f"无法恢复已删除的队友（{exc}）。", f"Cannot restore deleted companion ({exc})."))
            previous = None
        if key not in options:
            if previous is None:
                continue
            source = key if entry.get("save") else (None, None, previous["name"])
            options[key] = ImportOption(archive, *source, None)
        option = options[key]
        option.deleted_file = entry["file"]
        option.previous = previous
        option.restore = previous is not None
    return list(options.values())


def import_characters(target: setup.Target, archive: Path, options: list[ImportOption]) -> list[Path]:
    """Apply only checked rows. Recheck registration under the game's archive lock."""
    with archive_lock(archive.parent):
        data = _read_archive(target, archive)
        previous = [archive.parent / entry["file"] for entry in _visible_entries(data)
                    if entry.get("candidate", True)]
        registered, deleted = _import_index(data)
        imported = []
        created = []
        try:
            for option in options:
                if option.archive.resolve() != archive.resolve():
                    raise ValueError(setup.tr("目标档案已更改，请重新扫描。", "Archive changed. Scan again."))
                key = (option.save, option.slot, option.character) if option.save else option.deleted_file
                if key in registered:
                    continue
                entry = deleted.get(key)
                if (entry["file"] if entry else None) != option.deleted_file:
                    raise ValueError(setup.tr("队友档案已更新，请重新扫描。", "The archive changed. Scan again."))
                if option.restore and entry:
                    path = archive.parent / entry["file"]
                    if read_json(path) != option.previous:
                        raise ValueError(setup.tr("角色文件已更新，请重新扫描。", "The profile changed. Scan again."))
                    del entry["deleted"]
                elif not option.restore and option.profile is not None:
                    path = add_profile(archive.parent, data["profiles"], option.profile,
                                       option.save, option.slot)
                    created.append(path)
                else:
                    raise ValueError(setup.tr("找不到所选的角色数据，请重新扫描。",
                                              "Selected character data unavailable. Scan again."))
                registered.add(key)
                imported.append(path)
            if imported:
                _commit_candidates(target, archive, data, previous)
        except Exception:
            for path in created:
                path.unlink(missing_ok=True)
            raise
        return imported


def create_archive(target: setup.Target, label: str, extra: Path | None = None,
                   log=print, migrate: bool = False, *, on_scan=None) -> Path:
    saves = discover_saves(target, extra)
    payload = setup.payload_dir()
    entries = []
    with archive_staging(target, log) as (root, staging):
        final = root / uuid4().hex
        if migrate:
            migrate_profiles(target, staging, final, entries, saves, log)
        if not entries:
            for path, slot, profile in _scan_profiles(target, saves, log, on_scan):
                add_profile(staging, entries, profile, path, slot)
        if not entries:
            for path in sorted((payload / "shared" / "profiles").glob("builtin_*.json")):
                profile = read_json(path)
                if edition(target) != "vanilla":
                    profile["equipment_param_ids"] = [-1] * 22
                    profile["magic"] = []
                    profile["unlocked_magic_slots"] = 0
                add_profile(staging, entries, profile)
            if not entries:
                raise ValueError(setup.tr("没有可用角色或内置角色。", "No importable or built-in companions."))
            log(setup.tr("未找到可导入角色，已加入内置队友。", "Added a built-in companion."))
        name = label.strip() or _next_archive_name(target)
        write_json(staging / "archive.json", {"v": 1, "edition": edition(target),
                                             "name": name, "profiles": entries})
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
        if "voice_type" in char:
            profile["voice_type"] = char["voice_type"]
        write_json(path, profile)
        count += 1
    return count


def level_cost(level: int) -> int:
    return (5 + max(0, level - 11)) * (level + 81) ** 2 // 50 + 1


def _remember_pool_stats(profile: dict, attribute: str) -> None:
    if attribute in STATS[:3] and profile.get("pool_stats") is None:
        profile["pool_stats"] = [profile["stats"][key] for key in STATS[:3]]


def level_up(profile: dict, attribute: str) -> None:
    stats = profile["stats"]
    level = profile["level"]
    cost = level_cost(level)
    if attribute not in STATS or stats[attribute] >= 99 or level >= 713:
        raise ValueError(setup.tr("该属性或等级已达上限。", "This attribute or level is capped."))
    if profile.get("runes", 0) < cost:
        raise ValueError(setup.tr("卢恩不足。", "Not enough runes."))
    _remember_pool_stats(profile, attribute)
    stats[attribute] += 1
    profile.update(level=level + 1, runes=profile["runes"] - cost)


def can_level_down(profile: dict, attribute: str) -> bool:
    return attribute in STATS and profile["level"] > 1 and profile["stats"][attribute] > 1


def level_down(profile: dict, attribute: str) -> None:
    if not can_level_down(profile, attribute):
        raise ValueError(setup.tr("该属性或等级已达下限。", "This attribute or level is at its minimum."))
    level = profile["level"] - 1
    refund = level_cost(level)
    _remember_pool_stats(profile, attribute)
    profile["stats"][attribute] -= 1
    profile.update(level=level, runes=min(profile.get("runes", 0) + refund, 2**64 - 1))
