import pathlib
import sys
import tempfile
import tomllib
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "tools"))
import er_echo_setup as setup
import profile_export_gui as exporter


class ProfileExportTests(unittest.TestCase):
    def test_write_profiles_preserves_builtin_windows_path_literally(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = pathlib.Path(tmp)
            ini = folder / "er_echo.ini"
            builtin = r"D:\Games\new\test\1\profiles\builtin_sanvenir.json"
            original = f"[clone]\nprofiles=old.json,{builtin}\n[ui]\nnested_menu=true\n"
            ini.write_text(original, encoding="utf-8")
            before = ini.read_bytes()
            profile = folder / "slot0.json"

            value, backup = exporter.write_profiles(ini, [profile])

            self.assertEqual(value, f"{profile.resolve().as_posix()},{builtin}")
            self.assertEqual(ini.read_text(encoding="utf-8"),
                             original.replace("old.json", profile.resolve().as_posix()))
            self.assertEqual(backup.read_bytes(), before)


class LoaderConfigTests(unittest.TestCase):
    def test_me2_appends_to_commented_arrays_with_trailing_commas(self):
        original = ('[modengine]\nexternal_dlls = ["other.dll", # first DLL\n]\n'
                    '[extension.mod_loader]\nmods = [{path="other"},]\n')
        new, changes = setup._patch_config_eldenring(original)
        self.assertEqual(len(changes), 2)
        cfg = tomllib.loads(new)
        self.assertIn("other.dll", cfg["modengine"]["external_dlls"])
        self.assertIn({"path": "other"}, cfg["extension"]["mod_loader"]["mods"])
        self.assertEqual(setup._patch_config_eldenring(new), (new, []))

    def test_convergence_dll_only_upgrade_then_uninstall(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            (root / "mod").mkdir()
            (root / "me3/Windows").mkdir(parents=True)
            (root / "me3/Windows/me3.exe").touch()
            plugin = root / "er-echo"
            plugin.mkdir()
            profile = root / "me3/convergence.me3"
            original = ('profileVersion = "v1"\nsavefile = "ER0000.cnv"\n'
                        '[[package]]\nid = "convergence-er"\npath = "./../mod"\n')
            old_install = original + "\n# --- ER Echo (added by installer) ---\n[[natives]]\npath = './../er-echo/er_echo.dll'\n"
            upgraded = old_install + setup._conv_profile_additions(profile, old_install, plugin)
            self.assertEqual(setup._conv_profile_additions(profile, upgraded, plugin), "")
            cfg = tomllib.loads(upgraded)
            self.assertEqual(len(cfg["natives"]), 1)
            self.assertEqual(cfg["package"][1]["path"], "./../er-echo/command-ai")
            other = '\n[[natives]]\npath = "./../other.dll"\n'
            profile.write_text(upgraded + other, encoding="utf-8")
            setup.uninstall(str(root), log=lambda _: None)
            self.assertEqual(tomllib.loads(profile.read_text(encoding="utf-8")),
                             tomllib.loads(original + other))
