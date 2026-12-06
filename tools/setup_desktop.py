"""Windows tray controls and single-instance activation for the Setup GUI."""
import ctypes
from ctypes import wintypes
from hashlib import sha256
import os
from pathlib import Path
from time import monotonic, sleep

from PySide6.QtCore import QObject, Signal
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QMenu, QSystemTrayIcon

import er_echo_setup as setup

ERROR_ALREADY_EXISTS = 183
SYNCHRONIZE = 0x00100000
SHOW_WINDOW = b"\x01"

kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
kernel32.CreateMutexExW.argtypes = (ctypes.c_void_p, wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD)
kernel32.CreateMutexExW.restype = wintypes.HANDLE
kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
kernel32.CloseHandle.restype = wintypes.BOOL
kernel32.ProcessIdToSessionId.argtypes = (wintypes.DWORD, ctypes.POINTER(wintypes.DWORD))
kernel32.ProcessIdToSessionId.restype = wintypes.BOOL
kernel32.GetNamedPipeServerProcessId.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.ULONG))
kernel32.GetNamedPipeServerProcessId.restype = wintypes.BOOL


class SetupInstance(QObject):
    """Keep one GUI in each Windows session and relay launches over a local pipe."""
    show_requested = Signal()

    def __init__(self):
        super().__init__()
        user = str(Path.home().resolve()).casefold().encode("utf-8")
        session = wintypes.DWORD()
        if not kernel32.ProcessIdToSessionId(os.getpid(), ctypes.byref(session)):
            raise ctypes.WinError(ctypes.get_last_error())
        self.name = f"er-echo-setup-{session.value}-{sha256(user).hexdigest()[:20]}"
        self.mutex = None
        self.server = QLocalServer(self)
        self.server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
        self.server.newConnection.connect(self._receive)

    def claim(self) -> bool:
        deadline = monotonic() + 2.5
        while True:
            # Holding the named handle reserves the name. Windows releases it on exit.
            ctypes.set_last_error(0)
            handle = kernel32.CreateMutexExW(None, f"Local\\{self.name}", 0, SYNCHRONIZE)
            error = ctypes.get_last_error()
            if not handle:
                raise ctypes.WinError(error)
            if error != ERROR_ALREADY_EXISTS:
                self.mutex = handle
                if self.server.listen(self.name):
                    return True
                detail = self.server.errorString()
                self.release()
                raise OSError(detail)
            kernel32.CloseHandle(handle)
            if self._notify_running():
                return False
            if monotonic() >= deadline:
                raise OSError(setup.tr("安装器正在运行，但窗口暂时无法唤回。",
                                       "Setup is running, but its window could not be activated."))
            sleep(0.05)

    def _notify_running(self) -> bool:
        socket = QLocalSocket()
        socket.connectToServer(self.name, QLocalSocket.OpenModeFlag.WriteOnly)
        if (socket.state() != QLocalSocket.LocalSocketState.ConnectedState
                and not socket.waitForConnected(150)):
            return False
        # Explorer may give the second launch permission to bring Setup to the foreground.
        pid = wintypes.ULONG()
        if kernel32.GetNamedPipeServerProcessId(socket.socketDescriptor(), ctypes.byref(pid)):
            ctypes.windll.user32.AllowSetForegroundWindow(pid.value)
        if socket.write(SHOW_WINDOW) != len(SHOW_WINDOW):
            return False
        socket.flush()
        return socket.bytesToWrite() == 0 or socket.waitForBytesWritten(150)

    def _receive(self):
        while socket := self.server.nextPendingConnection():
            socket.readyRead.connect(lambda client=socket: self._read_activation(client))
            socket.disconnected.connect(socket.deleteLater)
            if socket.bytesAvailable():
                self._read_activation(socket)

    def _read_activation(self, socket):
        if socket.read(1) == SHOW_WINDOW:
            self.show_requested.emit()
        socket.disconnectFromServer()

    def release(self):
        self.server.close()
        if self.mutex:
            kernel32.CloseHandle(self.mutex)
            self.mutex = None


class SetupTray(QSystemTrayIcon):
    def __init__(self, window, show_window, quit_app):
        super().__init__(window.windowIcon(), window)
        self.menu = QMenu(window)
        self.open_action = self.menu.addAction("")
        self.open_action.triggered.connect(show_window)
        self.menu.addSeparator()
        self.quit_action = self.menu.addAction("")
        self.quit_action.triggered.connect(quit_app)
        self.setContextMenu(self.menu)
        self.activated.connect(lambda reason: self._activate(reason, show_window))
        self.show()

    def retranslate(self):
        self.setToolTip(setup.mod_name())
        self.open_action.setText(setup.tr("显示主窗口", "Show Setup"))
        self.quit_action.setText(setup.tr("退出", "Quit"))

    def can_hide(self) -> bool:
        return self.isVisible() and self.isSystemTrayAvailable()

    @staticmethod
    def _activate(reason, show_window):
        if reason in (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick):
            show_window()
