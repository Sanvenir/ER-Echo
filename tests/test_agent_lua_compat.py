"""Game script syntax that the Lua 5.1 test runner would otherwise accept."""
import re
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "ai" / "096720_logic.lua"


class LuaCompatibility(unittest.TestCase):
    def test_no_lua_51_only_operators(self):
        # This file uses simple strings and line comments. Mask both so that
        # examples in comments and formatting characters are not operators.
        source = SCRIPT.read_text(encoding="utf-8")
        lexemes = re.compile(r"""--[^\n]*|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'""")
        for number, line in enumerate(source.splitlines(), 1):
            self.assertNotRegex(lexemes.sub(" ", line), r"[%#]", f"{SCRIPT.name}:{number} requires Lua 5.0")
