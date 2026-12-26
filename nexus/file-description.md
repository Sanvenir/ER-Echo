## ER Echo 0.5.0 — installer (main file)

One-click installer for **ER Echo**, the companion mod that summons characters from your own save
files as Spirit Ash allies. Requires **ELDEN RING 1.17.2** and a mod loader: **Mod Engine 2**
(tested with 2.1.0) or **me3** (standalone, or bundled with The Convergence 3.x). Offline only.

Version 0.5.0 supports up to ten companions. At a Site of Grace, open **Comrades**,
change **Party size**, choose **Party lineup** and select **Resummon now**.
For parties of four or more, use Borderless Windowed to see the health panel.

When upgrading, quit the previous Setup from the tray, extract this ZIP to a new folder
and select your existing game installation. Update the DLL and AI binder together.

### Install

1. Back up `%APPDATA%\EldenRing\<your SteamID>\ER0000.sl2`.
2. Use Mod Engine 2 or me3 for vanilla, or the me3 bundled with The Convergence. Setup can download official portable me3 when vanilla has no compatible loader.
3. Extract this archive anywhere and run **`ER-Echo-Setup.exe`**.
4. Set the game path — `...\ELDEN RING\Game` for vanilla, or
   `...\Convergence3\ConvergenceER` for Convergence/me3 — pick the loader and click **Set up ER Echo**.

The installer:

- uses `mods\ER-Echo\` and `config-er-echo.toml` for vanilla ME2. If compatible, Setup backs up
  the existing `config_eldenring.toml` before adding entries. With me3 it updates the loader profile.
  Use **Advanced settings → Add mod DLL** to register a trusted DLL in the active configuration.
- scans matching saves to create the initial companion archive and writes the selected in-game companions to `er_echo.ini`;
- backs up the config files it edits (`.bak-er-echo-*`); copied mod files are replaced in place;
  **Uninstall** is in the same window;
- detects whether a loader is installed: if not, it offers to open the official
  [ME2 release page](https://github.com/soulsmods/ModEngine2/releases) (and the
  [me3 release page](https://github.com/garyttierney/me3/releases) / Convergence page) and includes a
  **Loader install steps...** dialog. Loader binaries are **not** bundled or redistributed;
- supports **vanilla + me3**: pick "me3 (standalone)" in the loader selector (me3.exe is found via
  PATH / registry or picked with Browse); it writes `<Game>\er-echo.me3` and the Launch button runs
  `me3 launch --auto-detect -p .\er-echo.me3`. ME2 <-> me3 switching is one re-install.

5. Click **Launch game** in the same window (the install dialog also offers "Launch the game now?").
   Vanilla starts `mods\ER-Echo\launch-er-echo.bat`; Convergence starts
   `me3\Windows\me3.exe launch --auto-detect -p .\me3\convergence*.me3` (Seamless Coop profile
   auto-selected).

### If it does not start

| Symptom | Fix |
|---|---|
| Console flashes, nothing happens; WER: `modengine2_launcher.exe` / `0xC0000409` in `ucrtbase.dll` | Use the bundled `launch-er-echo.bat` (it passes `-p ".\eldenring.exe"`). |
| Game window closes after ~10 s; WER: `eldenring.exe` / `0xc0000005` / offset `0x1EBCEF9` | Tick **Launch as administrator** in the installer (or run `launch-er-echo-admin.bat`), or disable the Steam in-game overlay. |
| Crashes with no mods loaded | Not this mod — verify game files / repair EAC / reinstall, then test vanilla first. |

### Verify

```
powershell -NoProfile -ExecutionPolicy Bypass -File mods\ER-Echo\tools\doctor.ps1 -Target "C:\...\ELDEN RING\Game"
```

Then check `er_echo.log` in the game folder for `er_echo attached` and
`ui: message hook installed`.

### Contents

- `ER-Echo-Setup.exe` — installer / config / profile-export GUI
- `_internal\payload\` — mod files embedded into the installer (not meant to be used directly)
- `_internal\` — bundled Python + Qt runtime; keep the whole folder together

### Manual install alternative

If you prefer not to run an installer, download the optional **ER Echo - Manual Install** archive,
unzip it into `...\ELDEN RING\Game` and follow its `README.txt` (add `external_dlls` and the
`mod_loader` entry to `config_eldenring.toml` yourself). You can use **Manual import** in Setup to add characters without reinstalling.

### Notes

- Do **not** go online with a modded save.
- A game update breaks the mod until it is rebuilt for the new version.
- Other mods that rewrite the same `BuddyParam` / `NpcParam` / `NpcThinkParam` rows, or the same talk
  ESD, may conflict.
- Setup is an unsigned PyInstaller bundle. It can contact GitHub to retrieve official portable me3 when vanilla has no compatible loader. For file status, check the Nexus **Files** tab. [Source code and build instructions](https://github.com/Sanvenir/ER-Echo).
