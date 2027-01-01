import os
import struct
from copy import deepcopy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import er_echo_setup as setup
import profile_archives as archives


def character(name):
    stats = dict.fromkeys(archives.STATS, 10)
    equipment = [-1] * 22
    equipment[1] = 2000000
    return {"name": name, "stats": stats, "level": 1, "runes": 3000,
            "archetype": 7, "face_off": 0, "equip": equipment, "complete": True,
            "magic": [4000]}


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.vanilla = setup.Target(setup.KIND_ME2, self.root / "game")
        self.conv = setup.Target(setup.KIND_ME3, self.root / "convergence")
        local = self.root / "local"
        saves = self.root / "roaming" / "EldenRing"
        env = patch.dict(os.environ, LOCALAPPDATA=str(local), APPDATA=str(saves.parent))
        env.start()
        self.addCleanup(env.stop)
        low_appdata = patch("profile_archives._local_low_appdata", return_value=None)
        low_appdata.start()
        self.addCleanup(low_appdata.stop)
        # Keep the original AppData aliases as inputs. find_saves returns resolved paths.
        saves = saves.resolve()
        self.sl2 = saves / "first" / "ER0000.sl2"
        self.second = saves / "second" / "ER0000.sl2"
        self.cnv = saves / "first" / "ER0000.cnv"
        for save in (self.sl2, self.second, self.cnv):
            save.parent.mkdir(parents=True, exist_ok=True)
            save.touch()
        payload = self.root / "payload"
        payload.mkdir()
        payload_patch = patch("er_echo_setup.payload_dir", return_value=payload)
        payload_patch.start()
        self.addCleanup(payload_patch.stop)

    def create(self, target, label, **kwargs):
        with patch("profile_export_gui.scan_save") as scan:
            scan.side_effect = lambda save: [{"slot": 0, "ch": character(save.parent.name),
                                               "payload": bytes(303)}]
            path = archives.create_archive(target, label, log=lambda _: None, **kwargs)
        return path

    def scan_imports(self, archive, slots=None, extra=None):
        def scan(save):
            rows = (slots or {}).get(save, [(0, save.parent.name)])
            return [{"slot": slot, "ch": character(name), "payload": bytes(303)}
                    for slot, name in rows]

        with patch("profile_export_gui.scan_save", side_effect=scan):
            return archives.scan_imports(self.vanilla, archive, extra, log=lambda _: None)

    def test_import_selected_slots_skips_renamed_and_unchecked_companions(self):
        archive = self.create(self.vanilla, "Campaign")
        unchecked, renamed = archives.activate(self.vanilla, archive)
        archives.update_candidates(self.vanilla, archive, [unchecked], False)
        archives.write_json(renamed, dict(archives.read_json(renamed), name="Custom", runes=8181))
        before = [path.read_bytes() for path in (unchecked, renamed)]
        revision = archives.read_json(archive)["roster_revision"]
        extra = (self.root / "extra" / "ER0000.sl2").resolve()
        extra.parent.mkdir()
        extra.touch()
        slots = {self.sl2: [(0, "first"), (1, "first"), (2, "first")], extra: [(1, "first")]}
        options = self.scan_imports(archive, slots, extra)
        self.assertCountEqual([(o.save, o.slot) for o in options],
                              [(self.sl2, 1), (self.sl2, 2), (extra, 1)])
        selected = [o for o in options if o.slot == 1]
        added = archives.import_characters(self.vanilla, archive, selected)
        self.assertEqual(len(set(added)), 2)
        self.assertEqual(archives.profile_candidates(self.vanilla, archive),
                         {unchecked: False, renamed: True, added[0]: True, added[1]: True})
        self.assertNotEqual(archives.read_json(archive)["roster_revision"], revision)
        self.assertEqual([path.read_bytes() for path in (unchecked, renamed)], before)
        self.assertEqual(archives.import_characters(self.vanilla, archive, selected), [])
        remaining, = self.scan_imports(archive, slots, extra)
        self.assertEqual((remaining.save, remaining.slot), (self.sl2, 2))
        replacement, = self.scan_imports(archive, {self.sl2: [(0, "New hero")]})
        self.assertEqual(replacement.character, "New hero")

    def test_restore_without_source_preserves_progress_and_roster_assignments(self):
        archive = self.create(self.vanilla, "Campaign")
        first, second = archives.activate(self.vanilla, archive)
        old = dict(archives.read_json(first), name="Custom", runes=8181)
        archives.level_up(old, "vigor")
        archives.write_json(first, old)
        archives.update_candidates(self.vanilla, archive, [first], None)
        Path(archives.read_json(archive)["profiles"][0]["save"]).unlink()
        roster = archive.with_name("roster.json")
        archives.write_json(roster, {"count": 1, "slots": [0, -1, -1],
                                     "loadout_sources": [str(second), None, None]})
        option, = self.scan_imports(archive)
        self.assertIsNone(option.profile)
        self.assertEqual(option.previous, old)
        self.assertTrue(option.restore)
        self.assertEqual(archives.import_characters(self.vanilla, archive, [option]), [first])
        self.assertEqual(archives.read_json(first), old)
        self.assertEqual(archives.read_json(roster)["slots"], [1, -1, -1])
        self.assertEqual(archives.read_json(roster)["loadout_sources"][0], str(second))
        self.assertIn(f"profiles={first},{second}", self.vanilla.ini_path.read_text(encoding="utf-8"))
        self.assertEqual(self.scan_imports(archive), [])

    def test_reimport_deleted_from_save_does_not_activate_inactive_archive(self):
        active = self.create(self.vanilla, "Active")
        archives.activate(self.vanilla, active)
        before = self.vanilla.ini_path.read_bytes()
        archive = self.create(self.vanilla, "Inactive")
        first, second = archives.profile_paths(self.vanilla, archive)
        original = archives.read_json(first)
        archives.write_json(first, dict(original, name="Custom", runes=8181))
        archives.update_candidates(self.vanilla, archive, [first], None)
        option, = self.scan_imports(archive)
        self.assertEqual(option.deleted_file, first.name)
        self.assertEqual(option.character, original["name"])
        self.assertTrue(option.restore)
        option.restore = False
        imported, = archives.import_characters(self.vanilla, archive, [option])
        self.assertEqual(archives.read_json(imported), original)
        self.assertCountEqual(archives.profile_paths(self.vanilla, archive), [imported, second])
        self.assertEqual(self.scan_imports(archive), [])
        self.assertEqual(self.vanilla.ini_path.read_bytes(), before)

    def test_failed_import_rolls_back_replacement_and_new_profiles(self):
        archive = self.create(self.vanilla, "Campaign")
        first, _ = archives.activate(self.vanilla, archive)
        archives.write_json(first, dict(archives.read_json(first), runes=8181))
        archives.update_candidates(self.vanilla, archive, [first], None)
        roster = archive.with_name("roster.json")
        archives.write_json(roster, {"count": 1, "slots": [0, -1, -1]})
        archives.write_json(archive.with_name("003.json"), {"name": "Unlisted profile"})
        options = self.scan_imports(archive, {self.sl2: [(0, "first"), (1, "new")]})
        self.assertEqual(len(options), 2)
        for option in options:
            option.restore = False

        def snapshot():
            paths = [self.vanilla.ini_path, *archive.parent.glob("*.json")]
            return {path: path.read_bytes() for path in paths}

        before = snapshot()
        with patch("er_echo_setup.write_ini", side_effect=PermissionError("Access denied")):
            with self.assertRaises(PermissionError):
                archives.import_characters(self.vanilla, archive, options)
        self.assertEqual(snapshot(), before)

    def test_empty_archive_can_recover_without_the_deleted_file_or_extra_save(self):
        archive = self.create(self.vanilla, "Campaign")
        first, second = archives.activate(self.vanilla, archive)
        archives.update_candidates(self.vanilla, archive, [second], False)
        archives.update_candidates(self.vanilla, archive, [first, second], None)
        first.unlink()
        self.assertEqual(archives.profile_paths(self.vanilla, archive), [])
        options = self.scan_imports(archive, extra=self.root / "missing")
        self.assertEqual(len(options), 2)
        self.assertEqual({opt.deleted_file: opt.restore for opt in options},
                         {first.name: False, second.name: True})
        archives.import_characters(self.vanilla, archive, options)
        restored, fresh = archives.profile_paths(self.vanilla, archive)
        self.assertEqual(restored, second)
        self.assertEqual(archives.profile_candidates(self.vanilla, archive), {second: False, fresh: True})
        self.assertEqual(archives.read_json(fresh)["owned"], {"weapon": [2000000], "spell": [4000]})
        self.assertIn(f"profiles={fresh}", self.vanilla.ini_path.read_text(encoding="utf-8").splitlines())
        self.assertEqual(self.scan_imports(archive), [])

    def test_stale_import_cannot_write_to_a_different_archive_or_edition(self):
        archive = self.create(self.vanilla, "First")
        other = self.create(self.vanilla, "Second")
        options = self.scan_imports(archive, {self.sl2: [(1, "New")]})
        before = [archive.read_bytes(), other.read_bytes()]
        with self.assertRaises(ValueError):
            archives.import_characters(self.vanilla, other, options)
        with self.assertRaises(ValueError):
            archives.import_characters(self.conv, archive, options)
        self.assertEqual([archive.read_bytes(), other.read_bytes()], before)

    def test_imports_both_accounts_and_switches_whole_archives(self):
        first = self.create(self.vanilla, "Original")
        second = self.create(self.vanilla, "New expedition")
        conv = self.create(self.conv, "Convergence")
        profiles = archives.profile_paths(self.vanilla, first)
        self.assertEqual(len(profiles), 2)
        self.assertNotEqual(profiles[0], profiles[1])
        self.assertEqual({archives.read_json(path)["name"] for path in profiles}, {"first", "second"})
        self.assertEqual(len(archives.profile_paths(self.conv, conv)), 1)
        archives.activate(self.vanilla, first)
        self.assertEqual(archives.active_archive(self.vanilla), first)
        archives.activate(self.vanilla, second)
        self.assertEqual(archives.active_archive(self.vanilla), second)
        self.assertNotIn(str(first.parent), self.vanilla.ini_path.read_text(encoding="utf-8"))
        with self.assertRaises(ValueError):
            archives.activate(self.vanilla, conv)

    def test_aliased_appdata_round_trips_through_the_active_archive(self):
        # Exercise two spellings of one directory even on volumes without 8.3 names.
        alias = self.root / "roaming" / ".."
        with patch.dict(os.environ, LOCALAPPDATA=str(alias / "local"),
                        APPDATA=str(alias / "roaming")):
            self.assertCountEqual(archives.discover_saves(self.vanilla, self.sl2),
                                  [self.sl2, self.second])
            archive = self.create(self.vanilla, "Campaign")
            archives.activate(self.vanilla, archive)
            self.assertEqual(archive, archive.resolve())
            self.assertEqual(archives.archive_list(self.vanilla), [archive])
            self.assertEqual(archives.active_archive(self.vanilla), archive)

    def test_candidate_edit_through_an_alias_updates_the_active_ini(self):
        archive = self.create(self.vanilla, "Campaign")
        _, second = archives.activate(self.vanilla, archive)
        alias = archive.parent / ".." / archive.parent.name / archive.name
        first, _ = archives.profile_paths(self.vanilla, alias)
        archives.update_candidates(self.vanilla, alias, [first], False)
        ini = self.vanilla.ini_path.read_text(encoding="utf-8")
        self.assertIn(f"profiles={second}", ini.splitlines())

    def test_archive_rename_changes_only_the_manifest_name(self):
        archive = self.create(self.vanilla, "Original")
        profiles = archives.activate(self.vanilla, archive)
        roster = archive.with_name("roster.json")
        archives.write_json(roster, {"v": 1, "count": 1, "slots": [1, 0, -1]})
        before = archives.read_json(archive)
        files = [self.vanilla.ini_path, roster, *profiles]
        contents = [path.read_bytes() for path in files]

        with self.assertRaises(ValueError):
            archives.rename_archive(self.vanilla, archive, "   ")
        self.assertEqual(archives.read_json(archive), before)
        archives.rename_archive(self.vanilla, archive, "  新旅程  ")
        self.assertEqual(archives.read_json(archive), dict(before, name="新旅程"))
        self.assertEqual(archives.active_archive(self.vanilla), archive)
        self.assertEqual([path.read_bytes() for path in files], contents)

    def test_blank_archive_names_are_localized_and_skip_taken_numbers(self):
        self.addCleanup(setup.set_ui_lang, setup.ui_lang())
        setup.set_ui_lang("zh")
        first = self.create(self.vanilla, "")
        self.assertEqual(archives.read_json(first)["name"], "档案#1")

        setup.set_ui_lang("en")
        second = self.create(self.vanilla, "   ")
        self.assertEqual(archives.read_json(second)["name"], "Archive #2")

        setup.set_ui_lang("zh")
        third = self.create(self.vanilla, "")
        self.assertEqual(archives.read_json(third)["name"], "档案#3")
        other_edition = self.create(self.conv, "")
        self.assertEqual(archives.read_json(other_edition)["name"], "档案#1")

    def test_save_selection_filters_a_mixed_folder_and_explicit_files(self):
        extra = (self.root / "extra").resolve()
        extra.mkdir()
        vanilla, seamless, other, backup = (
            extra / name for name in
            ("ER0000.SL2", "ER0000.cnv.co2", "ER0000.mod", "ER0000.cnv.bak"))
        for path in (vanilla, seamless, other, backup):
            path.touch()
        self.assertCountEqual(archives.discover_saves(self.vanilla, extra),
                              [self.sl2, self.second, vanilla])
        self.assertCountEqual(archives.discover_saves(self.conv, extra), [self.cnv, seamless])
        self.assertIn(backup, archives.discover_saves(self.conv, backup))
        for target, wrong_save in ((self.vanilla, self.cnv), (self.conv, self.sl2),
                                   (self.conv, other)):
            with self.subTest(edition=target.edition, save=wrong_save.name):
                with self.assertRaises(ValueError):
                    archives.discover_saves(target, wrong_save)
                with self.assertRaises(ValueError):
                    setup.pick_save(target, str(wrong_save))
        self.cnv.unlink()
        self.assertEqual(archives.discover_saves(self.conv), [])
        self.assertIsNone(setup.pick_save(self.conv)[0])

    def test_only_the_current_editions_launch_profiles_can_name_custom_saves(self):
        profiles = self.conv.root / "me3"
        profiles.mkdir(parents=True)
        normal = profiles / "convergence.me3"
        custom = self.cnv.with_name("Campaign.sl2")
        custom.touch()
        normal.write_text("savefile = 'Campaign.sl2'\n", encoding="utf-8-sig")
        (profiles / "unrelated.me3").write_text('savefile = "ER0000.sl2"\n', encoding="utf-8")
        self.assertEqual(archives.discover_saves(self.conv), [custom])
        self.assertEqual(setup.pick_save(self.conv)[0], custom)
        self.assertCountEqual(archives.discover_saves(self.vanilla), [self.sl2, self.second])
        normal.write_text('savefile = "ER0000.sl2"\n', encoding="utf-8")
        with self.assertRaises(ValueError):
            archives.discover_saves(self.conv)

    def test_another_mod_can_share_the_loader_with_its_own_save_and_archive_rules(self):
        other = setup.Target(setup.KIND_ME3, self.root / "other-mod", edition_id="other-mod")
        save = self.cnv.with_name("ER0000.mod")
        save.touch()
        with patch.dict(setup.SAVE_FILES, {"other-mod": {"er0000.mod": None}}):
            self.assertEqual(archives.discover_saves(other), [save])
            self.assertEqual(archives.discover_saves(self.conv), [self.cnv])
            self.assertEqual(archives.archive_roots(other)[0].name, "other-mod")

    @patch("er_echo_setup.find_installed_targets", return_value=[])
    def test_delete_inactive_archive_leaves_active_archive_and_save_files_intact(self, _installed):
        active = self.create(self.vanilla, "First")
        deleted = self.create(self.vanilla, "Second")
        conv = self.create(self.conv, "Convergence")
        archives.activate(self.vanilla, active)
        ini = self.vanilla.ini_path.read_bytes()

        archives.delete_archive(self.vanilla, deleted)

        self.assertFalse(deleted.parent.exists())
        self.assertEqual(archives.archive_list(self.vanilla), [active])
        self.assertEqual(archives.archive_list(self.conv), [conv])
        self.assertEqual(self.vanilla.ini_path.read_bytes(), ini)
        self.assertTrue(self.sl2.is_file())
        self.assertTrue(self.second.is_file())

    @patch("er_echo_setup.find_installed_targets", return_value=[])
    def test_delete_active_archive_clears_config_and_can_activate_another(self, _installed):
        active = self.create(self.vanilla, "First")
        replacement = self.create(self.vanilla, "Second")
        archives.activate(self.vanilla, active)
        archives.write_json(active.with_name("roster.json"), {"count": 1, "slots": [0, -1, -1]})
        setup.apply_ini_language(self.vanilla.ini_path, "ja", log=lambda _: None)

        archives.delete_archive(self.vanilla, active)

        self.assertFalse(active.parent.exists())
        self.assertIsNone(archives.active_archive(self.vanilla))
        ini = self.vanilla.ini_path.read_text(encoding="utf-8")
        self.assertIn("profiles=\n", ini)
        self.assertNotIn("archive_roster", ini)
        self.assertEqual(setup.ini_language(self.vanilla.ini_path), "ja")
        archives.activate(self.vanilla, replacement)
        self.assertEqual(archives.active_archive(self.vanilla), replacement)

    @patch("er_echo_setup.find_installed_targets", return_value=[])
    def test_delete_rolls_back_when_clearing_the_config_fails(self, _installed):
        active = self.create(self.vanilla, "First")
        archives.activate(self.vanilla, active)
        ini = self.vanilla.ini_path.read_bytes()
        with patch("er_echo_setup.write_ini", side_effect=PermissionError("Access denied")):
            with self.assertRaises(PermissionError):
                archives.delete_archive(self.vanilla, active)
        self.assertEqual(archives.archive_list(self.vanilla), [active])
        self.assertEqual(archives.active_archive(self.vanilla), active)
        self.assertEqual(self.vanilla.ini_path.read_bytes(), ini)

    def test_delete_protects_an_archive_in_use_at_another_installation(self):
        other = setup.Target(setup.KIND_ME2, self.root / "other-install")
        archive = self.create(self.vanilla, "Shared")
        archives.activate(other, archive)
        with patch("er_echo_setup.find_installed_targets", return_value=[other]):
            with self.assertRaises(ValueError):
                archives.delete_archive(self.vanilla, archive)
        self.assertTrue(archive.is_file())
        self.assertEqual(archives.active_archive(other), archive)

    def test_setup_falls_back_when_local_appdata_is_not_writable(self):
        local, roaming, beside_game = archives.archive_roots(self.vanilla)
        original_mkdir = Path.mkdir

        def denied(path, *args, **kwargs):
            if path == local:
                raise PermissionError("Access denied")
            return original_mkdir(path, *args, **kwargs)

        with patch.object(Path, "mkdir", denied):
            archive = self.create(self.vanilla, "Roaming")
        self.assertEqual(archive.parent.parent, roaming)
        self.assertEqual(archives.archive_list(self.vanilla), [archive])
        archives.activate(self.vanilla, archive)
        self.assertEqual(archives.active_archive(self.vanilla), archive)
        default = self.create(self.vanilla, "Local")
        self.assertEqual(default.parent.parent, local)
        self.assertCountEqual(archives.archive_list(self.vanilla), [archive, default])

        def deny_appdata(path, *args, **kwargs):
            if path in (local, roaming):
                raise PermissionError("Access denied")
            return original_mkdir(path, *args, **kwargs)

        with patch.object(Path, "mkdir", deny_appdata):
            fallback = self.create(self.vanilla, "Game folder")
        self.assertEqual(fallback.parent.parent, beside_game)
        archives.activate(self.vanilla, fallback)
        self.assertEqual(archives.active_archive(self.vanilla), fallback)

    def test_existing_archive_root_denies_staging_directory(self):
        local, roaming, _ = archives.archive_roots(self.vanilla)
        local.mkdir(parents=True)
        original_mkdir = Path.mkdir
        denied = []
        progress = []

        def deny_child(path, *args, **kwargs):
            if path.parent == local and path.name.startswith(".import-"):
                denied.append(path)
                raise PermissionError("Cannot create directories inside the archive root")
            return original_mkdir(path, *args, **kwargs)

        with patch.object(Path, "mkdir", deny_child):
            archive = self.create(self.vanilla, "Fallback",
                                  on_scan=lambda *step: progress.append(step))
        self.assertEqual(len(denied), 1)
        self.assertEqual(archive.parent.parent, roaming)
        self.assertEqual(progress, [(1, 2, self.sl2.name), (2, 2, self.second.name)])
        self.assertEqual(list(roaming.iterdir()), [archive.parent])

    def test_convergence_archive_can_be_created_and_reopened_in_local_low(self):
        low = self.root / "low"
        original_mkdir = Path.mkdir

        with patch("profile_archives._local_low_appdata", return_value=low):
            local, roaming, fallback, _ = archives.archive_roots(self.conv)

            def deny_normal_appdata(path, *args, **kwargs):
                if path in (local, roaming):
                    raise PermissionError("Low integrity process cannot write here")
                return original_mkdir(path, *args, **kwargs)

            with patch.object(Path, "mkdir", deny_normal_appdata):
                path = self.create(self.conv, "Restricted process")
            self.assertEqual(path.parent.parent, fallback)
            self.assertEqual(archives.archive_list(self.conv), [path])
            self.assertEqual(len(archives.profile_paths(self.conv, path)), 1)
    def test_saving_profile_merges_rewards_recorded_while_editor_was_open(self):
        archive = self.create(self.vanilla, "Concurrent edit")
        path = archives.profile_paths(self.vanilla, archive)[0]
        before = archives.read_json(path)
        changed = deepcopy(before)
        archives.level_up(changed, "vigor")
        latest = deepcopy(before)
        latest["runes"] += 1234
        latest["owned"]["head"] = [100000]
        archives.write_json(path, latest)

        archives.update_profile(path, before, changed)

        saved = archives.read_json(path)
        self.assertEqual(saved["runes"], changed["runes"] + 1234)
        self.assertEqual(saved["owned"]["head"], [100000])
        self.assertEqual(saved["stats"]["vigor"], changed["stats"]["vigor"])
        manifest = archives.read_json(archive)
        self.assertIn("setup_revision", manifest)
        self.assertNotIn("roster_revision", manifest)

    def test_export_voice_from_player_data(self):
        data = bytearray(0x500)
        struct.pack_into("<8I", data, 0x34, *([10] * 8))
        struct.pack_into("<I", data, 0x60, 1)
        data[0x94:0x98] = "Sv".encode("utf-16le")
        data[0xB6:0xBC] = bytes([1, 7, 0, 0, 4, 2])
        char = archives.save_core.char_from_slot(bytes(data))
        profile = archives.save_core.build_profile(0, char, data, "test")
        self.assertEqual((profile["body_type"], profile["voice_type"]), (1, 4))

    def test_refresh_only_updates_appearance_of_original_character(self):
        archive = self.create(self.vanilla, "Campaign")
        paths = archives.profile_paths(self.vanilla, archive)
        existing = {archives.read_json(path)["name"]: path for path in paths}
        old = archives.read_json(existing["first"])
        old["runes"] = 8234
        archives.level_up(old, "vigor")
        old["equipment_param_ids"][1] = 2200000
        old["magic"] = [4010]
        archives.write_json(existing["first"], old)
        with (patch("export_profile_from_save.parse_bnd4", return_value=[
                ("USER_DATA000", bytes(16) + bytes([85]) * 303)]),
              patch("export_profile_from_save.find_pgd",
                    side_effect=[{"name": "first", "body_type": 1, "voice_type": 3}, {"name": "replaced"}]
                    if paths[0] == existing["first"] else
                    [{"name": "replaced"}, {"name": "first", "body_type": 1, "voice_type": 3}]),
              patch("export_profile_from_save.find_face", return_value=0)):
            self.assertEqual(archives.refresh_faces(self.vanilla, archive, lambda _: None), 1)
        self.assertEqual(archives.read_json(existing["first"]),
                         dict(old, face_hex="55" * 303, body_type=1, voice_type=3))

    def test_offline_level_spends_runes_and_checks_limits(self):
        profile = character("Companion")
        cost = archives.level_cost(1)
        self.assertEqual(cost, 673)
        archives.level_up(profile, "vigor")
        self.assertEqual((profile["level"], profile["stats"]["vigor"], profile["runes"]),
                         (2, 11, 3000 - cost))
        self.assertEqual(profile["pool_stats"], [10, 10, 10])
        profile["runes"] = 0
        with self.assertRaises(ValueError):
            archives.level_up(profile, "mind")
        self.assertEqual(profile["stats"]["mind"], 10)

    def test_offline_downgrade_refunds_previous_cost_and_preserves_pool_baseline(self):
        profile = character("Companion")
        profile.update(level=20, runes=0, pools={"hp": 414, "fp": 78, "stamina": 92})
        refund = archives.level_cost(19)
        archives.level_down(profile, "vigor")
        self.assertEqual((profile["level"], profile["stats"]["vigor"], profile["runes"]),
                         (19, 9, refund))
        self.assertEqual(profile["pool_stats"], [10, 10, 10])
        self.assertEqual(profile["pools"], {"hp": 414, "fp": 78, "stamina": 92})
        archives.level_up(profile, "vigor")
        self.assertEqual((profile["level"], profile["stats"]["vigor"], profile["runes"]),
                         (20, 10, 0))
        self.assertEqual(profile["pool_stats"], [10, 10, 10])

    def test_offline_downgrade_checks_attribute_and_level_floors(self):
        profile = character("Companion")
        with self.assertRaises(ValueError):
            archives.level_down(profile, "vigor")
        self.assertEqual(profile, character("Companion"))

        profile["level"] = 2
        profile["stats"]["mind"] = 1
        with self.assertRaises(ValueError):
            archives.level_down(profile, "mind")
        self.assertEqual((profile["level"], profile["stats"]["mind"], profile["runes"]),
                         (2, 1, 3000))

    def test_candidate_toggle_and_delete_keep_remaining_roster_assignment(self):
        archive = self.create(self.vanilla, "Campaign")
        first, second = archives.activate(self.vanilla, archive)
        roster_path = archive.with_name("roster.json")
        loadout = {"equipment": [2000000] + [None] * 21, "magic": None}
        archives.write_json(roster_path, {"count": 2, "slots": [1, 0, -1],
                                          "loadouts": [loadout, loadout, loadout],
                                          "loadout_sources": [str(second), str(first), None]})
        archives.update_candidates(self.vanilla, archive, [first], False)
        self.assertEqual(archives.profile_candidates(self.vanilla, archive), {first: False, second: True})
        self.assertIn(f"profiles={second}", self.vanilla.ini_path.read_text(encoding="utf-8"))
        edited = archives.read_json(roster_path)
        self.assertEqual(edited["slots"], [0, -1, -1])
        self.assertEqual(edited["loadouts"][0], loadout)
        self.assertEqual(edited["loadout_sources"], [str(second), None, None])
        self.assertTrue(all(item is None for item in edited["loadouts"][1]["equipment"]))

        archives.update_candidates(self.vanilla, archive, [first], True)
        self.assertEqual(archives.read_json(roster_path)["slots"][0], 1)
        archives.update_candidates(self.vanilla, archive, [first, second], None)
        self.assertEqual(archives.profile_paths(self.vanilla, archive), [])
        self.assertEqual(archives.refresh_faces(self.vanilla, archive), 0)
        self.assertIn("profiles=\n", self.vanilla.ini_path.read_text(encoding="utf-8"))

    def test_inactive_candidates_are_applied_when_switching_archives(self):
        old = self.create(self.vanilla, "First")
        new = self.create(self.vanilla, "Second")
        archives.activate(self.vanilla, old)
        before = self.vanilla.ini_path.read_bytes()
        first, second = archives.profile_paths(self.vanilla, new)
        archives.update_candidates(self.vanilla, new, [first], False)
        self.assertEqual(self.vanilla.ini_path.read_bytes(), before)
        self.assertEqual(archives.activate(self.vanilla, new), [second])
        self.assertNotIn(str(first), self.vanilla.ini_path.read_text(encoding="utf-8"))

    def test_bulk_candidate_toggle_updates_active_archive(self):
        archive = self.create(self.vanilla, "Campaign")
        profiles = archives.activate(self.vanilla, archive)
        archives.update_candidates(self.vanilla, archive, profiles, False)
        self.assertEqual(archives.profile_candidates(self.vanilla, archive), dict.fromkeys(profiles, False))
        self.assertEqual(archives.profile_paths(self.vanilla, archive), profiles)
        self.assertIn("profiles=\n", self.vanilla.ini_path.read_text(encoding="utf-8"))

        archives.update_candidates(self.vanilla, archive, profiles, True)
        self.assertEqual(archives.profile_paths(self.vanilla, archive, candidates_only=True), profiles)
        self.assertIn("profiles=" + ",".join(map(str, profiles)),
                      self.vanilla.ini_path.read_text(encoding="utf-8"))

    def test_candidate_edit_rolls_back_when_activating_fails(self):
        archive = self.create(self.vanilla, "Campaign")
        first, _ = archives.activate(self.vanilla, archive)
        roster = archive.with_name("roster.json")
        archives.write_json(roster, {"count": 2, "slots": [1, 0, -1]})
        before = [path.read_bytes() for path in (archive, roster)]
        with patch("er_echo_setup.write_ini", side_effect=PermissionError("Access denied")):
            with self.assertRaises(PermissionError):
                archives.update_candidates(self.vanilla, archive, [first], False)
        self.assertEqual([path.read_bytes() for path in (archive, roster)], before)
