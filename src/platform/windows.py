"""Windows platform adapter built on pygetwindow and ctypes."""
from __future__ import annotations

import ctypes
import ctypes.wintypes
import logging
import os
import sys
from pathlib import Path
from typing import Any, Optional

from .base import PlatformAdapter, PlatformCapabilities, WindowInfo

logger = logging.getLogger(__name__)

try:
    import pygetwindow as gw
except (ImportError, NotImplementedError):
    gw = None
    logger.warning("pygetwindow not available. Window enumeration disabled.")

_WS_EX_APPWINDOW = 0x00040000
_GWL_EXSTYLE = -20
_ABM_GETSTATE = 0x00000004
_ABS_AUTOHIDE = 0x00000001
_CREATE_NO_WINDOW = 0x08000000
_DETACHED_PROCESS = 0x00000008

_MONITOR_DEFAULTTONEAREST = 0x00000002
_MONITORINFOF_PRIMARY = 0x00000001

_SWP_NOSIZE = 0x0001
_SWP_NOMOVE = 0x0002
_SWP_NOZORDER = 0x0004
_SWP_NOACTIVATE = 0x0010
_SWP_FRAMECHANGED = 0x0020
_SWP_TASKBAR_REFRESH = (
    _SWP_NOSIZE
    | _SWP_NOMOVE
    | _SWP_NOZORDER
    | _SWP_NOACTIVATE
    | _SWP_FRAMECHANGED
)


class _RECT(ctypes.Structure):
    _fields_ = [
        ("left", ctypes.c_long),
        ("top", ctypes.c_long),
        ("right", ctypes.c_long),
        ("bottom", ctypes.c_long),
    ]


class _MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", ctypes.wintypes.DWORD),
        ("rcMonitor", _RECT),
        ("rcWork", _RECT),
        ("dwFlags", ctypes.wintypes.DWORD),
    ]


class _LASTINPUTINFO(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.wintypes.UINT), ("dwTime", ctypes.wintypes.DWORD)]


class WindowsAdapter(PlatformAdapter):
    """Windows implementation using pygetwindow and Win32 ctypes.

    Every method swallows errors and returns the degraded value documented
    in :class:`src.platform.base.PlatformAdapter`.
    """

    def __init__(self) -> None:
        self._idle_warning_logged = False

    @property
    def _has_pywindow(self) -> bool:
        """Whether pygetwindow was imported successfully."""
        return gw is not None

    @property
    def capabilities(self) -> PlatformCapabilities:
        """Windows feature flags; window_enumeration depends on pygetwindow."""
        return PlatformCapabilities(
            platform="windows",
            window_enumeration=self._has_pywindow,
            idle_time=True,
            taskbar_detection=True,
            taskbar_entry=True,
            open_path=True,
            screen_geometry=True,
        )

    @staticmethod
    def _hwnd(win: Any) -> Optional[int]:
        """Native window handle, usable to identify our own overlay."""
        handle = getattr(win, "_hWnd", None)
        if handle is None:
            return None
        try:
            return int(getattr(handle, "value", handle))
        except (TypeError, ValueError):
            return None

    @classmethod
    def _to_window_info(cls, win: Any) -> Optional[WindowInfo]:
        """Normaliza una ventana de pygetwindow a WindowInfo validado.

        Devuelve ``None`` para ventanas invalidas o sin geometria usable.
        """
        try:
            if not win or not win._rect or win.width <= 0 or win.height <= 0:
                return None
            return WindowInfo(
                title=win.title,
                bbox=(win.left, win.top, win.width, win.height),
                hwnd=cls._hwnd(win),
                maximized=bool(getattr(win, "isMaximized", False)),
                minimized=bool(getattr(win, "isMinimized", False)),
            )
        except Exception as e:
            logger.debug(f"_to_window_info failed: {e}")
            return None

    def get_active_window(self) -> Optional[WindowInfo]:
        """Active window snapshot; degraded value: None."""
        if not self._has_pywindow:
            return None
        try:
            return self._to_window_info(gw.getActiveWindow())
        except Exception as e:
            logger.debug(f"get_active_window failed: {e}")
        return None

    def _get_cursor_pos(self) -> tuple[int, int]:
        """Cursor coordinates via GetCursorPos."""
        pt = ctypes.wintypes.POINT()
        ctypes.windll.user32.GetCursorPos(ctypes.byref(pt))
        return pt.x, pt.y

    def get_window_under_cursor(
        self, exclude_hwnd: int | None = None
    ) -> Optional[WindowInfo]:
        """Window under cursor skipping exclude_hwnd; degraded value: None."""
        if not self._has_pywindow:
            return None
        try:
            x, y = self._get_cursor_pos()
            for win in gw.getWindowsAt(x, y):
                result = self._to_window_info(win)
                if not result:
                    continue
                if exclude_hwnd is not None and result.hwnd == exclude_hwnd:
                    continue
                return result
        except Exception as e:
            logger.debug(f"get_window_under_cursor failed: {e}")
        return None

    def get_all_windows(self) -> list[WindowInfo]:
        """All enumerable windows; degraded value: []."""
        if not self._has_pywindow:
            return []
        try:
            return [
                d
                for d in (
                    self._to_window_info(w) for w in gw.getWindowsWithTitle("")
                )
                if d
            ]
        except Exception as e:
            logger.debug(f"get_all_windows failed: {e}")
            return []

    def get_idle_time_ms(self) -> int:
        """User idle time in ms via GetLastInputInfo; degraded value: 0."""
        try:
            lii = _LASTINPUTINFO()
            lii.cbSize = ctypes.sizeof(_LASTINPUTINFO)
            if ctypes.windll.user32.GetLastInputInfo(ctypes.byref(lii)):
                now = int(ctypes.windll.kernel32.GetTickCount()) & 0xFFFFFFFF
                last = int(lii.dwTime) & 0xFFFFFFFF
                return (now - last) & 0xFFFFFFFF
        except Exception:
            if not self._idle_warning_logged:
                logger.warning("Failed to get idle time, falling back to 0")
                self._idle_warning_logged = True
        return 0

    def taskbar_is_autohide(self) -> Optional[bool]:
        """Taskbar autohide state via SHAppBarMessage; degraded value: None."""
        try:
            state = ctypes.windll.shell32.SHAppBarMessage(_ABM_GETSTATE, None)
            return bool(state & _ABS_AUTOHIDE)
        except Exception:
            logger.debug("taskbar_is_autohide failed", exc_info=True)
            return None

    def force_taskbar_entry(self, hwnd: int) -> bool:
        """Refresh the shell taskbar button for hwnd; degraded value: False."""
        if sys.platform != "win32":
            return False
        if not isinstance(hwnd, int) or hwnd <= 0:
            return False
        try:
            user32 = ctypes.windll.user32
            kernel32 = ctypes.windll.kernel32
            current = user32.GetWindowLongW(hwnd, _GWL_EXSTYLE)
            if not (current & _WS_EX_APPWINDOW):
                kernel32.SetLastError(0)
                result = user32.SetWindowLongW(
                    hwnd, _GWL_EXSTYLE, current | _WS_EX_APPWINDOW
                )
                if result == 0 and kernel32.GetLastError() != 0:
                    return False
            if not user32.SetWindowPos(
                hwnd, 0, 0, 0, 0, 0, _SWP_TASKBAR_REFRESH
            ):
                return False
            return True
        except Exception:
            logger.debug("force_taskbar_entry failed", exc_info=True)
            return False

    def open_path(self, path: str | Path) -> bool:
        """Open path via os.startfile; degraded value: False."""
        try:
            os.startfile(str(path))  # type: ignore[attr-defined]
            return True
        except Exception:
            logger.debug(f"open_path failed for {path}", exc_info=True)
            return False

    def popen_creationflags(self) -> int:
        """CREATE_NO_WINDOW | DETACHED_PROCESS on win32; degraded value: 0."""
        if sys.platform == "win32":
            return _CREATE_NO_WINDOW | _DETACHED_PROCESS
        return 0

    # ── Taskbar geometry ───────────────────────────────────────────────

    @staticmethod
    def _configure_taskbar_api(user32) -> None:
        """Declare 64-bit-safe prototypes for the taskbar Win32 calls."""
        user32.FindWindowExW.restype = ctypes.c_void_p
        user32.FindWindowExW.argtypes = [
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_wchar_p,
            ctypes.c_wchar_p,
        ]
        user32.MonitorFromWindow.restype = ctypes.c_void_p
        user32.MonitorFromWindow.argtypes = [
            ctypes.c_void_p,
            ctypes.wintypes.DWORD,
        ]
        user32.GetWindowRect.restype = ctypes.wintypes.BOOL
        user32.GetWindowRect.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(_RECT),
        ]

    @staticmethod
    def _find_taskbar_windows(user32) -> list[int]:
        """Return the primary and secondary taskbar HWNDs, in that order."""
        taskbars: list[int] = []
        primary = user32.FindWindowExW(None, None, "Shell_TrayWnd", None)
        if primary:
            taskbars.append(primary)
        previous = None
        for _ in range(32):
            secondary = user32.FindWindowExW(
                None, previous, "Shell_SecondaryTrayWnd", None
            )
            if not secondary:
                break
            taskbars.append(secondary)
            previous = secondary
        return taskbars

    def get_taskbar_geometry(
        self, hwnd: int | None = None
    ) -> Optional[tuple[int, int, int, int]]:
        """Taskbar rect (x, y, w, h) on hwnd's monitor; degraded value: None.

        Finds the primary taskbar (``Shell_TrayWnd``) and secondary taskbars
        (``Shell_SecondaryTrayWnd``), picks the one sharing ``hwnd``'s monitor
        (falling back to the primary taskbar), and reads its window rect.
        """
        try:
            user32 = ctypes.windll.user32
            self._configure_taskbar_api(user32)
            taskbars = self._find_taskbar_windows(user32)
            if not taskbars:
                logger.debug("get_taskbar_geometry: no taskbar window found")
                return None
            target = taskbars[0]
            if hwnd is not None:
                target_monitor = user32.MonitorFromWindow(
                    hwnd, _MONITOR_DEFAULTTONEAREST
                )
                for taskbar in taskbars:
                    monitor = user32.MonitorFromWindow(
                        taskbar, _MONITOR_DEFAULTTONEAREST
                    )
                    if monitor == target_monitor:
                        target = taskbar
                        break
            rect = _RECT()
            if not user32.GetWindowRect(target, ctypes.byref(rect)):
                logger.debug("get_taskbar_geometry: GetWindowRect failed")
                return None
            left = int(rect.left)
            top = int(rect.top)
            width = int(rect.right) - left
            height = int(rect.bottom) - top
            if width <= 0 or height <= 0:
                logger.debug("get_taskbar_geometry: empty taskbar rect")
                return None
            return (left, top, width, height)
        except Exception:
            logger.debug("get_taskbar_geometry failed", exc_info=True)
            return None

    # ── Screen geometry ────────────────────────────────────────────────

    def _monitor_geometry(self, hmonitor) -> Optional[tuple[int, int, int, int]]:
        """Read (x, y, w, h) from a monitor handle; None on failure."""
        if not hmonitor:
            return None
        info = _MONITORINFO()
        info.cbSize = ctypes.sizeof(_MONITORINFO)
        if not ctypes.windll.user32.GetMonitorInfoW(hmonitor, ctypes.byref(info)):
            return None
        rect = info.rcMonitor
        return (
            int(rect.left),
            int(rect.top),
            int(rect.right - rect.left),
            int(rect.bottom - rect.top),
        )

    def primary_screen_geometry(self) -> Optional[tuple[int, int, int, int]]:
        """Geometry of the primary monitor via GetMonitorInfoW.

        Enumerates the monitors and keeps the one flagged PRIMARY; degraded
        value: None.
        """
        try:
            found: list[Optional[tuple[int, int, int, int]]] = []

            @ctypes.WINFUNCTYPE(
                ctypes.wintypes.BOOL,
                ctypes.wintypes.HMONITOR,
                ctypes.wintypes.HDC,
                ctypes.POINTER(_RECT),
                ctypes.wintypes.LPARAM,
            )
            def _callback(hmonitor, _hdc, _rect, _data):
                info = _MONITORINFO()
                info.cbSize = ctypes.sizeof(_MONITORINFO)
                if ctypes.windll.user32.GetMonitorInfoW(
                    hmonitor, ctypes.byref(info)
                ) and (info.dwFlags & _MONITORINFOF_PRIMARY):
                    found.append(self._monitor_geometry(hmonitor))
                return True

            ctypes.windll.user32.EnumDisplayMonitors(
                None, None, _callback, 0
            )
            return found[0] if found else None
        except Exception:
            logger.debug("primary_screen_geometry failed", exc_info=True)
            return None

    def screen_geometry_for_point(
        self, x: int, y: int
    ) -> Optional[tuple[int, int, int, int]]:
        """Geometry of the monitor containing (x, y) via MonitorFromPoint.

        Degraded value: None. Used to resolve the screen of a window on
        offset multi-monitor layouts.
        """
        try:
            point = ctypes.wintypes.POINT(int(x), int(y))
            hmonitor = ctypes.windll.user32.MonitorFromPoint(
                point, _MONITOR_DEFAULTTONEAREST
            )
            return self._monitor_geometry(hmonitor)
        except Exception:
            logger.debug("screen_geometry_for_point failed", exc_info=True)
            return None
