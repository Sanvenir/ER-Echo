"""Local, click-through Windows captions. Never inject into or activate the game."""
import ctypes as c
from ctypes import wintypes as w
import os
import threading

from voice_contract import now_ms


class Overlay:
    """Latest caption only. The audio and role loops never wait for Windows UI."""

    def __init__(self, notify):
        self.notify = notify
        self.available = True
        self.pending = None
        self.closed = False
        self.changed = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True, name="echo-caption")
        self.thread.start()

    def show(self, text, turn, part, duration_ms):
        if not self.closed and self.available:
            self.pending = (text, turn, part, now_ms() + duration_ms)
            self.changed.set()

    def clear(self):
        self.pending = None
        self.changed.set()

    def close(self):
        self.closed = True
        self.clear()
        self.thread.join(.25)

    def _run(self):
        try:
            with _Window() as ui:
                showing = None
                while not self.closed:
                    self.changed.clear()
                    ui.pump()
                    item = self.pending
                    if item and now_ms() >= item[3]:
                        item = None
                    rect = ui.game() if item else None
                    if showing and (not rect or item is not showing[0]):
                        ui.hide()
                        self.notify(dict(state="hidden", turn=showing[0][1], part=showing[0][2]))
                        showing = None
                    if rect and showing != (item, rect):
                        ui.draw(item[0], rect)
                        if item is self.pending and ui.user.GetForegroundWindow() == rect[0]:
                            ui.show()
                            if not showing:
                                self.notify(dict(state="visible", turn=item[1], part=item[2]))
                            showing = item, rect
                        else:
                            ui.hide()
                            showing = None
                    self.changed.wait(.04 if item else .2)
        except (AttributeError, OSError, ValueError, c.ArgumentError):
            self.available = False
            self.pending = None
            if not self.closed:
                self.notify(dict(state="failed"))


def _bind(dll, name, result, *args):
    fn = getattr(dll, name)
    fn.restype = result
    fn.argtypes = args
    return fn


class _Window:
    def __enter__(self):
        if os.name != "nt":
            raise OSError("Windows required")
        u = self.user = c.WinDLL("user32", use_last_error=True)
        g = self.gdi = c.WinDLL("gdi32", use_last_error=True)
        k = self.kernel = c.WinDLL("kernel32", use_last_error=True)
        handle, data, num, ptr = w.HANDLE, w.DWORD, c.c_int, c.c_void_p
        _bind(k, "OpenProcess", handle, data, num, data)
        _bind(k, "QueryFullProcessImageNameW", num, handle, data, w.LPWSTR, ptr)
        _bind(k, "CloseHandle", num, handle)
        _bind(u, "GetForegroundWindow", handle)
        _bind(u, "GetWindowThreadProcessId", data, handle, ptr)
        _bind(u, "GetClientRect", num, handle, ptr)
        _bind(u, "ClientToScreen", num, handle, ptr)
        _bind(u, "IsIconic", num, handle)
        _bind(u, "PeekMessageW", num, ptr, handle, data, data, data)
        _bind(u, "DispatchMessageW", c.c_ssize_t, ptr)
        _bind(u, "CreateWindowExW", handle, data, w.LPCWSTR, w.LPCWSTR, data,
              num, num, num, num, handle, handle, handle, ptr)
        _bind(u, "SetWindowPos", num, handle, handle, num, num, num, num, data)
        _bind(u, "SetLayeredWindowAttributes", num, handle, data, w.BYTE, data)
        _bind(u, "ShowWindow", num, handle, num)
        _bind(u, "DestroyWindow", num, handle)
        _bind(u, "SendMessageW", handle, handle, data, w.WPARAM, w.LPARAM)
        _bind(u, "GetDC", handle, handle)
        _bind(u, "ReleaseDC", num, handle, handle)
        _bind(u, "FillRect", num, handle, ptr, handle)
        _bind(u, "DrawTextW", num, handle, w.LPCWSTR, num, ptr, data)
        _bind(g, "CreateCompatibleDC", handle, handle)
        _bind(g, "CreateCompatibleBitmap", handle, handle, num, num)
        _bind(g, "CreateSolidBrush", handle, data)
        _bind(g, "SelectObject", handle, handle, handle)
        _bind(g, "SetTextColor", data, handle, data)
        _bind(g, "SetBkMode", num, handle, num)
        _bind(g, "CreateFontW", handle, *([num]*5), *([data]*8), w.LPCWSTR)
        _bind(g, "DeleteObject", num, handle)
        _bind(g, "DeleteDC", num, handle)
        # WS_EX_NOACTIVATE | LAYERED | TOOLWINDOW | TRANSPARENT | TOPMOST.
        self.hwnd = u.CreateWindowExW(0x080800A8, "STATIC", "", 0x8000000E,
                                      0, 0, 1, 1, None, None, None, None)
        if not self.hwnd:
            raise c.WinError(c.get_last_error())
        if not u.SetLayeredWindowAttributes(self.hwnd, 0, 232, 2):
            u.DestroyWindow(self.hwnd)
            raise c.WinError(c.get_last_error())
        self.pid = None
        return self

    def game(self):
        u, k = self.user, self.kernel
        hwnd = u.GetForegroundWindow()
        pid = w.DWORD()
        if not hwnd or u.IsIconic(hwnd) or not u.GetWindowThreadProcessId(hwnd, c.byref(pid)):
            return None
        if (hwnd, pid.value) != self.pid:
            self.pid = None
            proc = k.OpenProcess(0x1000, False, pid.value)
            if not proc:
                return None
            try:
                path = c.create_unicode_buffer(1024)
                size = w.DWORD(len(path))
                if not k.QueryFullProcessImageNameW(proc, 0, path, c.byref(size)):
                    return None
                if os.path.basename(path.value).casefold() != "eldenring.exe":
                    return None
                self.pid = hwnd, pid.value
            finally:
                k.CloseHandle(proc)
        rect, pt = w.RECT(), w.POINT()
        if u.GetClientRect(hwnd, c.byref(rect)) and u.ClientToScreen(hwnd, c.byref(pt)):
            if rect.right >= 320 and rect.bottom >= 200:
                return hwnd, pt.x, pt.y, rect.right, rect.bottom

    def pump(self):
        msg = w.MSG()
        while self.user.PeekMessageW(c.byref(msg), None, 0, 0, 1):
            self.user.DispatchMessageW(c.byref(msg))

    def draw(self, text, rect):
        _, x, y, width, height = rect
        u, g = self.user, self.gdi
        size = max(15, min(48, height // 34))
        screen = u.GetDC(None)
        dc = g.CreateCompatibleDC(screen)
        font = g.CreateFontW(-size, 0, 0, 0, 500, 0, 0, 0, 1, 0, 0, 4, 0, "Microsoft YaHei UI")
        bitmap = None
        try:
            if not all((dc, font, screen)):
                raise OSError("caption resources")
            g.SelectObject(dc, font)
            flags = 0x811  # DT_NOPREFIX | DT_WORDBREAK | DT_CENTER
            box = w.RECT(size, size//2, int(width * .78) - size, 0)
            if not u.DrawTextW(dc, text, -1, c.byref(box), flags | 0x400):
                raise OSError("caption metrics")
            bw, bh = min(int(width * .8), box.right + size), box.bottom + size//2
            bitmap = g.CreateCompatibleBitmap(screen, bw, bh)
            if not bitmap:
                raise OSError("caption bitmap")
            original = g.SelectObject(dc, bitmap)
            for h, color in ((bh, 0x211D17), (max(2, size//12), 0x8CBAD3)):
                brush = g.CreateSolidBrush(color)
                u.FillRect(dc, c.byref(w.RECT(0, 0, bw, h)), brush)
                g.DeleteObject(brush)
            g.SetBkMode(dc, 1)
            g.SetTextColor(dc, 0xEDF6FD)
            box.right = bw - size
            if not u.DrawTextW(dc, text, -1, c.byref(box), flags):
                raise OSError("caption draw")
            g.SelectObject(dc, original)
            old = u.SendMessageW(self.hwnd, 0x172, 0, bitmap)
            bitmap = None
            if old:
                g.DeleteObject(old)
            self.bounds = (x + (width-bw)//2, y + max(0, int(height*.83)-bh), bw, bh)
        finally:
            g.DeleteDC(dc)
            g.DeleteObject(font)
            if bitmap:
                g.DeleteObject(bitmap)
            u.ReleaseDC(None, screen)

    def show(self):
        if not self.user.SetWindowPos(self.hwnd, -1, *self.bounds, 0x50):
            raise c.WinError(c.get_last_error())

    def hide(self):
        self.user.ShowWindow(self.hwnd, 0)

    def __exit__(self, *args):
        old = self.user.SendMessageW(self.hwnd, 0x172, 0, 0)
        self.user.DestroyWindow(self.hwnd)
        if old:
            self.gdi.DeleteObject(old)
