"""Save scanning must preserve all six hand slots, including affinity and reinforcement."""
import struct
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import export_profile_from_save as exporter


class WeaponProfileTests(unittest.TestCase):
    def setUp(self):
        tables = {"weapons": {110000, 34030000, 2070000, 3000100, 52030000},
                  "protectors": {1320000}, "accessories": {1032}}
        context = patch.dict(exporter.EQUIP_TABLES, tables, clear=True)
        context.start()
        self.addCleanup(context.stop)
        self.raw = [34030007, 2070002, 110000, 3000125, -1, 110000,
                    -1, 52030000, -1, -1, -1, -1, 0x10000000 | 1320000,
                    -1, -1, -1, -1, 0x20000000 | 1032, -1, -1, -1, -1]

    def test_upgrades_do_not_discard_the_whole_loadout(self):
        data = struct.pack("<22i", *self.raw).ljust(0xA8, b"\x00") + bytes(exporter.FACE_SIZE)
        pgd = dict(base=0, name="Probe", stats={}, level=80, archetype=1, runes=0)
        with (patch.object(exporter, "find_pgd", return_value=pgd),
              patch.object(exporter, "find_face", return_value=0xA8),
              patch.object(exporter, "find_magic", return_value=None)):
            character = exporter.char_from_slot(data)
        self.assertTrue(character["complete"])
        profile = exporter.build_profile(0, character, data, "")
        self.assertEqual(profile["equipment_raw"], self.raw)
        self.assertEqual(profile["equipment_param_ids"][:6], self.raw[:6])
        self.assertEqual(profile["equipment_param_ids"][12], 1320000)
        self.assertEqual(profile["equipment_param_ids"][17], 1032)

    def test_unknown_affinity_and_invalid_rows_still_fail_validation(self):
        for slot, invalid in [(0, 34030026), (1, 2070199), (3, 3000225),
                              (7, 52030001), (12, 1320001), (17, 1033)]:
            with self.subTest(slot=slot, item=invalid):
                ids = self.raw.copy()
                ids[slot] = invalid
                self.assertFalse(exporter.equip_ok(ids))
        self.assertFalse(exporter.equip_ok([-1] * 22))
        self.assertFalse(exporter.equip_ok(self.raw[1:]))

    def test_exact_custom_rows_take_precedence(self):
        exporter.EQUIP_TABLES["weapons"].add(2000044)
        self.raw[1] = 2000044
        self.assertTrue(exporter.equip_ok(self.raw))
