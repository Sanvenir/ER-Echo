import os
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

    def create(self, target, label):
        with patch("profile_export_gui.scan_save") as scan:
            scan.side_effect = lambda save: [{"slot": 0, "ch": character(save.parent.name),
                                               "payload": bytes(303)}]
            path = archives.create_archive(target, label, log=lambda _: None)
        return path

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
                    side_effect=[{"name": "first", "body_type": 1}, {"name": "replaced"}]
                    if paths[0] == existing["first"] else
                    [{"name": "replaced"}, {"name": "first", "body_type": 1}]),
              patch("export_profile_from_save.find_face", return_value=0)):
            self.assertEqual(archives.refresh_faces(self.vanilla, archive, lambda _: None), 1)
        self.assertEqual(archives.read_json(existing["first"]),
                         dict(old, face_hex="55" * 303, body_type=1))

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
