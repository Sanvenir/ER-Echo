# Install & portability (ER Echo)

## Setup and upgrades

Back up your save, close the game and quit any earlier Setup from the tray. Extract the entire Setup ZIP to a writable folder, keeping `_internal` beside `ER-Echo-Setup.exe`. Select `ELDEN RING\Game` or `Convergence3\ConvergenceER`. Click **Set up ER Echo**, then **Launch game**. Play offline only.

### Optional Chinese voice commands

The full voice ZIP includes Python 3.11 x64 and a local SenseVoice model. In **Voice Assistant**, choose **Check environment**, then **Mic test** or **Try a character**. Both tests work without the game. Hold F3, say “一号回来” (“Slot one, come back”), then release. Press F2 to mute or unmute and enter `/quit` to exit.

After installing ER Echo, check **Enable voice** on either **Setup** or **Voice Assistant**, then click **Launch game**. Use the offline single-player profile. New installations default to slot 1. Select a companion and an optional nickname in Voice Assistant. This does not rename the saved character. Open perception lets the model see unengaged enemies within 35 m of you, including hidden ones. You can also choose **Set up voice** in advance while the game is closed. Both tabs share one setting, off by default and saved separately for each game folder.

Next time, just click **Launch game**. The microphone activates only after your selected companion joins your party. Exiting the game closes the voice session and Bridge it started, even if you quit from the title screen. Enter `/quit` to stop voice early for the rest of this session. Uncheck **Enable voice** to skip automatic startup while keeping access. To restore legacy tools, close the game, uncheck **Enable voice** and choose **Disable access**.

For input problems, [allow desktop microphone access and test the selected device](https://support.microsoft.com/en-us/windows/hardware/drivers/fix-microphone-problems). Spoken replies require a compatible [Simplified Chinese desktop voice](https://support.microsoft.com/en-us/accessibility/windows/narrator/appendix-a-supported-languages-and-voices). Captions work without one. See the [voice setup guide in Chinese](voice/setup.md) for details.

### Add characters or restore deleted companions

Open **Companion archives**, select the archive to update and click **Import characters…**. Setup scans saves for the selected game edition, including any location under **Advanced settings → Additional saves**. Check one or more characters and confirm. Importing keeps the same archive active in the game. If you have no archive yet, choose **Scan into new archive**.

- Setup checks **In-game candidate** for new characters. It skips characters already in the archive, including those with the box unchecked.
- By default, deleted companions return with their previous progress, gear and candidate setting. If the character still exists in the original save, choose **Import from save** to use the level and gear from that save instead.

### Party size and health bars

Both vanilla and The Convergence support **up to 10 companions**, excluding the player. New parties default to 3, or fewer if fewer profiles are available. Upgrades keep your saved size and lineup. When updating manually, replace both `er_echo.dll` and `script\096720_logic.luabnd.dcx` from the same build so recall and follow distances stay in sync.

1. At a Site of Grace, open **Comrades → Party size**. Each click adds one companion. After 10 it wraps to 0, which disables summons.
2. Open **Party lineup** and click a slot from 1 to 10 to cycle through profiles. Extra slots reuse profiles in order when there are fewer candidates than companions.
3. Return to **Comrades** and select **Resummon now**. Parties of 1–3 keep the native health bars and spawn positions. Larger parties spawn in one ring for 4–6 or two rings for 7–10, where terrain permits.

For 4–10 companions, a separate window displays party health on the left. **Borderless Windowed** is recommended. If the bars are missing, leave the Site of Grace, close the inventory and bring the game to the foreground.

### Comrades shows 0/10

The 10 is the party limit. Open **Comrades** and check the first entry.

- **Party size: 0/10** means the profiles loaded. Set the size to 1–10 and choose **Resummon now**.
- **Select companions in Setup archives** means the current archive has no available candidates. Open **Companion archives** and check **In-game candidate** for at least one companion. If the archive is empty, click **Import characters…**. If you have no archive, choose **Scan into new archive**. To switch archives, select **Use this archive**. Resummon at a Site of Grace.
- **Open Manual import in Setup** means the manual installation needs profiles. Open Setup, select your game folder and go straight to **Manual import**. Pick and scan a save, select the characters, click **Export selected** and confirm the `er_echo.ini` beside the DLL you load. Restart the game. No reinstall or Python required. This replaces the personal candidate list, keeps listed built-ins, backs up the ini and saves new files alongside older exports.

### Other DLLs and startup audio

With the game closed, keep the other mod and its dependencies outside the ER Echo plugin folder. After setup, use **Advanced settings → Add mod DLL…** and select a trusted DLL. Check the file in the confirmation dialog. Setup backs up and edits the current launch profile. Vanilla ME2 uses `Game\config-er-echo.toml`, vanilla me3 uses `Game\er-echo.me3` and Convergence uses the selected `me3\convergence*.me3`. Recheck after switching profiles. This registers a DLL path only. Mods replacing the same AI, grace menu or Spirit Ash can still conflict.

If audio is missing, focus the game after loading and check the Windows volume mixer and output device for `eldenring.exe`. Quit the old Setup from the tray before trying the new build. If the issue persists, compare with the same loader profile launched directly.

## 0. Compatibility at a glance

| Requirement | Value | If not met |
|---|---|---|
| Game version | **1.17.2** — `eldenring.exe` product version `2.7.2.0` (worldwide) or `2.7.2.1` (JP) | DLL idles or the game crashes (RVA/AOB mismatch) |
| OS | Windows 10/11 x64 | cannot load (x64 PE) |
| Runtimes | The game DLL uses Windows libraries. The full voice ZIP includes Python. | Only if voice reports missing VC++ libraries, [install or repair the x64 runtime](https://learn.microsoft.com/en-us/cpp/windows/latest-supported-vc-redist). |
| Loader | ME2 or me3 for vanilla, bundled me3 for Convergence | Missing DLL, menu or AI |
| Network | Offline single player via Setup or the manual offline launcher | Online play risks a ban |
| Saves | `.sl2` is never written; injection happens in memory | back it up anyway |

Why these are hard limits:

* `mod/vendor/fromsoftware-rs-main/crates/eldenring/src/rva.rs` registers only
  `(EN, "2.7.2.0")` and `(JP, "2.7.2.1")`; anything else panics in `rva::get()`.
* `mod/src/ui.rs` / `ezstate.rs` hook by **byte-exact AOB**, matched against 1.17.2.
* `er_echo.dll` uses Windows system libraries, including `user32` and `gdi32` for the party
  health overlay. No additional redistributable is needed.
* The grace menu comes from a **version-bound ESD**
  (`mod/script/talk/m00_00_00_00.talkesdbnd.dcx`).

---

## 0.5 Loaders (Mod Engine 2 / me3)

The installer supports all three setups as one-click install + launch:

| Setup | Loader | How to get it |
|---|---|---|
| vanilla | **Mod Engine 2** 2.1.0 | [ME2 releases](https://github.com/soulsmods/ModEngine2/releases), extract into the game root |
| vanilla | **me3** (standalone) | [me3 releases](https://github.com/garyttierney/me3/releases); pick "me3 (standalone)" in the installer, it writes `<Game>\er-echo.me3` |
| Convergence 3.x | **me3** (bundled) | [The Convergence](https://www.nexusmods.com/eldenring/mods/3419); the installer patches `me3\convergence*.me3` |

Standalone me3 is found via `ME3_PATH`, PATH, the me3 uninstall registry entry, common folders, or
the Browse button. Loader files are **not** bundled or redistributed; download them from the
official pages and follow their licences.

---

## 1. Fresh install (an untested machine)

Run from the game root (next to `eldenring.exe`).

0. **Confirm vanilla works first.** Launch `eldenring.exe` directly (no ME2) and let it sit at
   the title screen for a minute. If that crashes, the problem is the game install or EAC, not
   this mod — verify files / repair EAC / reinstall (see §3), and do not install mods on top.
   Then **back up** `%APPDATA%\EldenRing\<SteamID>\ER0000.sl2` and turn off Steam auto-updates
   (or use offline mode). A game update to 1.17.3+ breaks this build.
1. Install **ModEngine2** release into the game root:
   `modengine2_launcher.exe`, `modengine2\bin\modengine2.dll`,
   `config_eldenring.toml`. Then copy the package's launchers over the stock one:
   `launchmod_eldenring.bat` (adds `-p ".\eldenring.exe"`, which avoids a ME2 2.1.0 launcher
   crash — `0xC0000409` in `ucrtbase.dll`) and `launchmod_eldenring_admin.bat` (self-elevating,
   for the 10-second Steam-overlay crash).

> **Path convention (since 2026-11-21):** the source tree lives at `D:\Projects\ER-Echo\`,
> **not** inside the game folder. In the commands below, `er-echo\tools\...` means the repo
> root (`D:\Projects\ER-Echo\tools\...`). Scripts locate the game automatically
> (`-GameDir` / `$env:ER_ECHO_GAME_DIR` / Steam registry); you no longer put the sources in `Game\`.
>
> **Already installed with the one-click installer?** The game-side `mods\ER-Echo\` takes the
> place of `er-echo\` here. Replace `er-echo\...` with `mods\ER-Echo\...`
> (e.g. `er-echo\tools\doctor.ps1` → `mods\ER-Echo\tools\doctor.ps1`). With the manual
> archive (extracted into the game root) the paths stay `er-echo\...`.
2. Copy the release package over `...\ELDEN RING\Game`. Minimum set:
   `er_echo.dll`, `er_echo.ini`, `profiles\`, `er-echo\tools\`, `er-echo\bridge\`,
   `er-echo\docs\`, `mod\script\096720_logic.luabnd.dcx` for companion AI
   and **`mod\script\talk\m00_00_00_00.talkesdbnd.dcx`** — the grace-menu
   patch requires that ESD to be mounted (without it the log says
   `cannot find grace root list start state` and no "Comrades" entry appears).
3. In the ME2 config used by your launcher, add the DLL and mount the mod folder.
   Keep other entries in both arrays. Mount each folder only once.
   ```toml
   [modengine]
   external_dlls = ["er_echo.dll"]

   [extension.mod_loader]
   enabled = true
   loose_params = false
   mods = [ { enabled = true, name = "er-echo", path = "mod" } ]
   ```
4. Use **Manual import** in Setup as described above, or export via Python.
   ```powershell
   python er-echo\tools\export_profile_from_save.py --list
   python er-echo\tools\export_profile_from_save.py --slot 2 -o profiles\me.slot2.json
   ```
   then set `profiles=profiles/me.slot2.json` under `[clone]` in `er_echo.ini`.
   A built-in companion, **Sanvenir** (`profiles\builtin_sanvenir.json`, Lv1), is already
   pinned at the end of the default list, so the mod works before you export anything. Export
   tools only write/delete `slot<N>_*.json` and keep the `builtin_*` entry, so your exports
   never replace it (a re-install restores the shipped version).
5. Launch with `.\launchmod_eldenring.bat` — **not** via Steam's Play button (that starts
   EAC).
6. Verify:
   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File er-echo\tools\doctor.ps1
   ```
   and check `er_echo.log` for `er_echo attached`, `i18n: language=...`,
   `ui: message hook installed`. Sit at a Site of Grace: the first entry is
   "Comrades (n/10)" / "战友（n/10）". Summon with a Spirit Ash or press **F8**.
7. Optional LLM director (stdlib only, no `pip install`):
   ```powershell
   python er-echo\bridge\director.py --llm mock
   ```

---

## 2. What to change when moving machines

| Item | Copy as-is? | Change |
|---|---|---|
| `er_echo.dll`, `mod\...\*.dcx`, `config_eldenring.toml` | yes | must match game version |
| `er_echo.ini` | mostly | `profiles=` → your own export; `[i18n] language` if needed |
| Profiles exported from the author's save | **no** | export your own |
| `er-echo\tools\*.ps1` | yes | they locate the game via `tools\gamedir.ps1` (`-GameDir` / `ER_ECHO_GAME_DIR` / Steam registry) |
| ModEngine2 | **no** | install on the target machine |

---

## 3. Symptom → cause

| Symptom | Cause | Fix |
|---|---|---|
| Nothing happens, no `er_echo.log` | DLL not injected | check `external_dlls`; launch via the bat; read `modengine2\logs\*.log` |
| Log exists but no `attached` | wrong game version | run 1.17.2 |
| Crash on startup | version mismatch / other DLL mods | keep only `er_echo.dll`; check `crashdumps\` |
| Core-dump ~10 s after launch; WER shows `eldenring.exe` / `0xc0000005` / offset `0x1EBCEF9` | Steam's in-game overlay (`gameoverlayrenderer64.dll`) collides with ModEngine2's hooks in the input manager (dump panic: `DLUserInputManagerImpl_win32.cpp(98)`) | run `launchmod_eldenring_admin.bat` (elevated ⇒ Steam cannot inject the overlay), or untick "Enable the Steam Overlay" in Steam > Settings > In Game |
| The .bat window flashes and closes; WER shows `modengine2_launcher.exe` / `0xC0000409` | ME2's `-t er` runs Steam install-path auto-detection, which throws on some machines | make sure the command has `-p ".\eldenring.exe"` (both bats do); it skips the detection |
| No "Comrades" entry at a grace | `mods = []` or ESD missing/overwritten | fix `mods`; restore the ESD; remove conflicting mods |
| Menu shows blanks/boxes | message hook failed (AOB) or font lacks glyphs | check `message hook installed`; set `language` to match the game text language |
| Clone looks like the player | `profiles` empty/wrong | export and point `profiles=` |
| No logs/JSON in the game folder | no write permission (Program Files) | grant permission or move the game out of Program Files |

---

## 4. Localization

`er_echo.ini` → `[i18n] language=game|auto|zh-CN|zh-TW|ja`. New installs default to `game`
(follow the game's own text language); `auto` follows the Windows display language; any other
language code (e.g. `ko`, `de`) can be supplied through `er_echo_i18n.ini`
(copy `er_echo_i18n.example.ini`). See `docs/i18n.md`.

`game` asks the game's own `steam_api64.dll` (`ISteamApps::GetCurrentGameLanguage`), then falls
back to `steamapps\appmanifest_1245620.acf`, Goldberg/SteamEmu settings, and finally the Windows
display language. Elden Ring has no in-game language switch: the text language is the Steam
per-game language (Library → ELDEN RING → Properties → General → Language).

The installer's Setup tab has a separate **"In-game menu language"** dropdown (default: follow
game text). Changing it rewrites `er_echo.ini` immediately (with a backup); restart the game to
apply. The **"Installer language"** dropdown at the top only localizes the installer UI.

Keep the menu language consistent with the game's text language: the game only loads
the font atlas of its current language, so mismatches can render as boxes.
