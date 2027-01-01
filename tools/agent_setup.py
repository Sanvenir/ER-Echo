"""Switch the installed ER Echo DLL between legacy IPC and the local Agent Bridge."""
import argparse
from pathlib import Path
import re
import subprocess
import sys
from uuid import uuid4


ROOT = Path(__file__).resolve().parents[1]
AGENT_KEYS = {"enabled", "slots", "name", "perception", "port", "directory"}


def read_settings(text):
    """Return only the [agent] section. The caller decides which keys it supports."""
    found = inside = False
    entries = {}
    for raw in text.lstrip("\ufeff").splitlines():
        line = raw.strip()
        if line.startswith("["):
            inside = line.lower() == "[agent]"
            if inside and found:
                raise ValueError("Duplicate [agent] sections")
            found |= inside
        elif inside and not line.startswith((";", "#")) and "=" in line:
            key, value = line.split("=", 1)
            entries[key.strip().lower()] = value.strip()
    return entries


def parse_slots(value):
    parts = re.split(r", *| +", value)
    if len(set(parts)) != len(parts) or not all(re.fullmatch(r"10|[1-9]", s) for s in parts):
        raise ValueError("Expected distinct slots from 1 to 10")
    return tuple(map(int, parts))


def configure(text, settings):
    """Edit only managed [agent] keys, retaining BOM, comments and other sections."""
    bom = "\ufeff" if text.startswith("\ufeff") else ""
    lines = text[len(bom):].splitlines(keepends=True)
    newline = "\r\n" if "\r\n" in text else "\n"
    headers = [i for i, line in enumerate(lines) if line.lstrip().startswith("[")]
    agents = [i for i in headers if lines[i].strip().lower() == "[agent]"]
    if len(agents) > 1:
        raise ValueError("Duplicate [agent] sections. Keep just one before switching.")
    if agents:
        start = agents[0]
        end = next((i for i in headers if i > start), len(lines))
        rest = [line for line in lines[start + 1:end]
                if line.partition("=")[0].strip().lower() not in AGENT_KEYS]
    else:
        if not settings:
            return text
        start = end = len(lines)
        if lines and not lines[-1].endswith("\n"):
            lines[-1] += newline
        rest = []
    entries = {"enabled": "true" if settings else "false", **settings}
    lines[start:end] = ["[agent]" + newline, *(f"{k}={v}{newline}" for k, v in entries.items()), *rest]
    return bom + "".join(lines)


def private_directory():
    from bridge.agent_local import directory

    folder = directory()
    if not folder.is_absolute() or folder.drive.startswith("\\\\"):
        raise ValueError("ER_ECHO_AGENT_DIR must be an absolute local path.")
    folder = folder.resolve()
    if folder.drive.startswith("\\\\") or str(folder).splitlines() != [str(folder)]:
        raise ValueError("Invalid local directory.")
    if folder.is_relative_to(ROOT):
        raise ValueError("Keep ER_ECHO_AGENT_DIR outside the plugin folder.")
    return folder


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    enable = commands.add_parser("enable", help="initialize local credentials and select v2")
    enable.add_argument("--slots", nargs="+", type=int, choices=range(1, 11),
                        help="explicit slots, defaults to the current grant or slot 1")
    enable.add_argument("--perception", choices=("party", "open"), default="open",
                        type=lambda value: "open" if value == "shared" else value)
    enable.add_argument("--port", type=int, default=7811)
    commands.add_parser("disable", help="restore v1 without deleting local credentials")
    args = parser.parse_args()
    ini = ROOT / "er_echo.ini"
    if not (ROOT / "er_echo.dll").is_file() or not ini.is_file():
        parser.error("Run Setup first. er_echo.dll and er_echo.ini must be in the plugin folder.")
    try:
        text = ini.read_bytes().decode("utf-8")
        settings = {}
        if args.command == "enable":
            previous = read_settings(text)
            active = previous.get("enabled") in ("true", "1")
            if args.slots is None:
                args.slots = parse_slots(previous.get("slots", "")) if active else (1,)
            if not 1 <= args.port <= 65535 or len(set(args.slots)) != len(args.slots):
                parser.error("Use port 1..65535 and distinct slots.")
            folder = private_directory()
            settings = dict(slots=",".join(map(str, args.slots)), perception=args.perception,
                            port=args.port, directory=folder)
            if active and previous.get("name") and len(args.slots) == 1:
                settings["name"] = previous["name"]
        updated = configure(text, settings)
        if settings:
            from bridge.agent_local import initialize

            if not folder.exists():
                initialize(folder)
            key = folder / "game.key"
            if (key.is_symlink() or not key.is_file() or key.stat().st_size != 64
                    or not re.fullmatch(rb"[0-9a-fA-F]{64}", key.read_bytes())):
                parser.error("Invalid private installation. Set ER_ECHO_AGENT_DIR to a new private folder.")
        if updated != text:
            temporary = ROOT / f".agent-{uuid4().hex}.tmp"
            try:
                with temporary.open("xb") as tmp:
                    tmp.write(updated.encode("utf-8"))
                temporary.replace(ini)
            finally:
                temporary.unlink(missing_ok=True)
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        parser.error(str(exc))
    if settings:
        print("Stop Director and any legacy IPC tools before starting Agent Bridge. "
              "Restart the game for Agent v2.")
    else:
        print("Stop the role host and Agent Bridge. Restart the game for legacy IPC v1. "
              "Run Setup table export or one legacy listener at a time.")


if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))
    main()
