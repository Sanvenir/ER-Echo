"""No game or launcher is started. A Windows smoke test watches a Python child."""
import asyncio
import ctypes as ct
from ctypes import wintypes as w
import os
import sys
import time
import unittest
from unittest.mock import Mock, call, patch

from tools import voice_game as game


START = 1725000000000000000
EXE = "D:\\Steam 库\\" + "SteamLibrary\\" * 22 + "Game\\eldenring.exe"


class Monitor(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.api = api = object.__new__(game._Windows)
        api.session = 4
        api.kernel = self.kernel = Mock()
        api.wts = Mock()
        api.user = Mock()
        api.user.FindWindowW.return_value = None
        self.enterContext(patch.object(game, "_Windows", return_value=api))
        self.images = {}
        self.created = {}
        self.snapshot()
        self.kernel.OpenProcess.side_effect = lambda access, inherit, pid: pid
        self.kernel.WaitForSingleObject.return_value = 0

        def times(handle, created, *_):
            ticks = game._EPOCH_TICKS + self.created.get(handle, START) // 100
            stamp = ct.cast(created, w.LPFILETIME).contents
            stamp.dwHighDateTime, stamp.dwLowDateTime = divmod(ticks, 1 << 32)
            return True

        def image(handle, _flags, buffer, _size):
            path = self.images.get(handle, EXE)
            if not path:
                return False
            buffer.value = path
            return True

        self.kernel.GetProcessTimes.side_effect = times
        self.kernel.QueryFullProcessImageNameW.side_effect = image

    def snapshot(self, *entries):
        rows = (game._Process * len(entries))(*(game._Process(*row) for row in entries))

        def enumerate_local(_server, _reserved, _version, out, count):
            ct.cast(out, ct.POINTER(ct.POINTER(game._Process)))[0] = rows
            ct.cast(count, w.LPDWORD)[0] = len(rows)
            return True
        self.api.wts.WTSEnumerateProcessesW.side_effect = enumerate_local

    async def test_current_session_new_launch_and_exact_installation_only(self):
        self.snapshot((4, 1, "me3.exe"), (4, 2, "modengine2_launcher.exe"), (4, 3, "steam.exe"),
                      (3, 4, "eldenring.exe"), *((4, pid, "ELDENRING.EXE") for pid in range(5, 10)))
        self.created[5] = START - 100
        self.images = {6: "C:\\Other\\eldenring.exe", 7: None, 8: "D:\\me3.exe",
                       9: "\\\\?\\" + EXE.upper()}
        await game.wait_game_exit(START, EXE, timeout=0)
        self.kernel.WaitForSingleObject.assert_called_once_with(9, 0)
        self.assertEqual(self.kernel.CloseHandle.call_args_list, [call(i) for i in range(5, 10)])
        self.api.wts.WTSFreeMemory.assert_called_once()

    async def test_timeout_never_attaches_to_preexisting_game(self):
        self.snapshot((4, 1, "eldenring.exe"))
        self.created[1] = START - 100
        started = asyncio.Event()
        with self.assertRaises(TimeoutError):
            await game.wait_game_exit(START, None, timeout=0, started=started)
        self.assertFalse(started.is_set())
        self.kernel.WaitForSingleObject.assert_not_called()
        self.kernel.CloseHandle.assert_called_once_with(1)

    async def test_window_hint_only_with_expected_game_and_same_session(self):
        def write(value):
            def store(_arg, ptr):
                ct.cast(ptr, w.LPDWORD)[0] = value
                return 1
            return store

        user = self.api.user
        user.FindWindowW.return_value = 2026
        user.GetWindowThreadProcessId.side_effect = write(31)
        self.kernel.ProcessIdToSessionId.side_effect = write(3)
        with self.assertRaises(TimeoutError):
            await game.wait_game_exit(START, None, timeout=0)
        user.FindWindowW.assert_not_called()
        with self.assertRaises(TimeoutError):
            await game.wait_game_exit(START, EXE, timeout=0)
        user.FindWindowW.assert_called_once_with("ELDEN RING™", None)
        self.kernel.OpenProcess.assert_not_called()
        self.kernel.ProcessIdToSessionId.side_effect = write(4)
        for when, path in ((START - 100, EXE), (START, r"C:\Other\eldenring.exe")):
            self.created[31], self.images[31] = when, path
            with self.assertRaises(TimeoutError):
                await game.wait_game_exit(START, EXE, timeout=0)
        self.kernel.WaitForSingleObject.assert_not_called()
        self.images[31] = EXE
        self.kernel.WaitForSingleObject.side_effect = [258, 0]
        started = asyncio.Event()
        await game.wait_game_exit(START, EXE, timeout=0, poll=.001, started=started)
        self.assertTrue(started.is_set())
        self.assertEqual(self.kernel.CloseHandle.call_args_list, [call(31)] * 3)

    async def test_late_game_without_known_path_and_uac_limited_access(self):
        asyncio.get_running_loop().call_soon(self.snapshot, (4, 7, "eldenring.exe"))
        self.kernel.OpenProcess.side_effect = [None, 7]

        def finished(handle, code):
            ct.cast(code, w.LPDWORD)[0] = 0
            return True
        self.kernel.GetExitCodeProcess.side_effect = finished
        await game.wait_game_exit(START, None, timeout=2, poll=.001)
        self.kernel.OpenProcess.assert_called_with(game._QUERY_LIMITED, False, 7)
        self.kernel.WaitForSingleObject.assert_not_called()
        self.kernel.CloseHandle.assert_called_once_with(7)

    async def test_track_same_handle_beyond_start_timeout_without_rebinding(self):
        self.snapshot((4, 2, "eldenring.exe"))
        self.kernel.WaitForSingleObject.side_effect = [258, 258, 0]
        await game.wait_game_exit(START, EXE, timeout=0, poll=.001)
        self.assertEqual(self.kernel.WaitForSingleObject.call_args_list, [call(2, 0)] * 3)
        self.kernel.OpenProcess.assert_called_once()
        self.kernel.CloseHandle.assert_called_once_with(2)

    async def test_cancel_closes_handle_without_terminating_game(self):
        self.snapshot((4, 2, "eldenring.exe"))
        self.kernel.WaitForSingleObject.return_value = 258
        started = asyncio.Event()
        task = asyncio.create_task(game.wait_game_exit(START, EXE, started=started))
        await asyncio.sleep(0)
        self.assertTrue(started.is_set())
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.kernel.CloseHandle.assert_called_once_with(2)
        self.kernel.TerminateProcess.assert_not_called()

    async def test_already_exited_game_does_not_authorize_startup(self):
        self.snapshot((4, 2, "eldenring.exe"))
        started = asyncio.Event()
        await game.wait_game_exit(START, EXE, started=started)
        self.assertFalse(started.is_set())

    def test_only_fixed_failure_reasons_cross_the_console_boundary(self):
        for code, name in game.SESSION_REASONS.items():
            self.assertEqual(game.session_exit(name), code)
        self.assertEqual(game.session_exit("disconnected: unknown_result"), 15)
        self.assertEqual(game.session_exit("unexpected private detail"), 1)


@unittest.skipUnless(os.name == "nt", "real Windows process handles")
class NativeSmoke(unittest.IsolatedAsyncioTestCase):
    async def test_new_python_child_exits_without_any_bridge_or_save(self):
        api = game._Windows()
        started = time.time_ns()
        child = await asyncio.create_subprocess_exec(
            sys.executable, "-I", "-B", "-S", "-c", "import sys; sys.stdin.read(1)",
            stdin=asyncio.subprocess.PIPE)
        try:
            with patch.object(game, "_GAME", os.path.basename(sys.executable).lower()):
                self.assertIn(child.pid, api.game_pids())
                with patch.object(game, "_Windows", return_value=api), \
                        patch.object(api, "game_pids", return_value=[child.pid]), \
                        patch.object(api, "exited", wraps=api.exited) as check:
                    watch = asyncio.create_task(game.wait_game_exit(
                        started, sys.executable, timeout=1, poll=.01))
                    await asyncio.sleep(0)
                    self.assertTrue(check.called)
                    self.assertFalse(watch.done())
                    child.stdin.close()
                    await asyncio.wait_for(watch, timeout=5)
        finally:
            child.stdin.close()
            await asyncio.wait_for(child.wait(), timeout=5)
