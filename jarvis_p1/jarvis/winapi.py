"""Низкоуровневые функции Windows 11 через ctypes (без pywin32).

Модуль безопасно импортируется и на других ОС (для тестов) — там любые вызовы
поднимают NotWindows.
"""
from __future__ import annotations

import ctypes
import os
import struct
import subprocess
import sys
import time

IS_WIN = sys.platform == "win32"


class NotWindows(RuntimeError):
    pass


def _need_win():
    if not IS_WIN:
        raise NotWindows("Это действие работает только в Windows.")


# ─────────────────────────────────────────────────────────────────────────────
#  Объявление функций и структур
# ─────────────────────────────────────────────────────────────────────────────
if IS_WIN:
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    dwmapi = ctypes.WinDLL("dwmapi")

    HWND = wintypes.HWND
    WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    class RECT(ctypes.Structure):
        _fields_ = [("left", wintypes.LONG), ("top", wintypes.LONG),
                    ("right", wintypes.LONG), ("bottom", wintypes.LONG)]

    class MONITORINFO(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", RECT), ("rcWork", RECT),
                    ("dwFlags", wintypes.DWORD)]

    class MOUSEINPUT(ctypes.Structure):
        _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                    ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD),
                    ("dwExtraInfo", ctypes.c_size_t)]

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                    ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]

    class HARDWAREINPUT(ctypes.Structure):
        _fields_ = [("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD), ("wParamH", wintypes.WORD)]

    class _INPUTUNION(ctypes.Union):
        _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]

    class INPUT(ctypes.Structure):
        _anonymous_ = ("u",)
        _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]

    user32.GetForegroundWindow.restype = HWND
    user32.SetForegroundWindow.argtypes = [HWND]
    user32.BringWindowToTop.argtypes = [HWND]
    user32.IsWindow.argtypes = [HWND]
    user32.IsWindowVisible.argtypes = [HWND]
    user32.IsIconic.argtypes = [HWND]
    user32.ShowWindow.argtypes = [HWND, ctypes.c_int]
    user32.GetWindowTextLengthW.argtypes = [HWND]
    user32.GetWindowTextW.argtypes = [HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetClassNameW.argtypes = [HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetWindowThreadProcessId.argtypes = [HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.PostMessageW.argtypes = [HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.SetWindowPos.argtypes = [HWND, HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                    ctypes.c_int, wintypes.UINT]
    user32.GetWindowRect.argtypes = [HWND, ctypes.POINTER(RECT)]
    user32.MonitorFromWindow.argtypes = [HWND, wintypes.DWORD]
    user32.MonitorFromWindow.restype = wintypes.HANDLE
    user32.GetMonitorInfoW.argtypes = [wintypes.HANDLE, ctypes.POINTER(MONITORINFO)]
    user32.EnumWindows.argtypes = [WNDENUMPROC, wintypes.LPARAM]
    user32.GetWindowLongW.argtypes = [HWND, ctypes.c_int]
    user32.GetWindowLongW.restype = ctypes.c_long
    user32.OpenClipboard.argtypes = [HWND]
    user32.GetClipboardData.argtypes = [wintypes.UINT]
    user32.GetClipboardData.restype = ctypes.c_void_p
    user32.SetClipboardData.argtypes = [wintypes.UINT, ctypes.c_void_p]
    user32.SetClipboardData.restype = ctypes.c_void_p
    user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
    user32.keybd_event.argtypes = [wintypes.BYTE, wintypes.BYTE, wintypes.DWORD, ctypes.c_size_t]
    kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = ctypes.c_void_p
    kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD,
                                                    wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    dwmapi.DwmGetWindowAttribute.argtypes = [HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]

SW_MINIMIZE, SW_MAXIMIZE, SW_RESTORE = 6, 3, 9
WM_CLOSE = 0x0010
SWP_NOZORDER, SWP_NOACTIVATE, SWP_SHOWWINDOW = 0x0004, 0x0010, 0x0040
GWL_EXSTYLE = -20
WS_EX_TOOLWINDOW, WS_EX_APPWINDOW = 0x80, 0x40000
KEYEVENTF_KEYUP, KEYEVENTF_UNICODE, KEYEVENTF_EXTENDED = 0x0002, 0x0004, 0x0001
CF_UNICODETEXT = 13
PROTECTED_CLASSES = {"Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"}


# ─────────────────────────────────────────────────────────────────────────────
#  Окна
# ─────────────────────────────────────────────────────────────────────────────
def foreground() -> int:
    _need_win()
    return user32.GetForegroundWindow() or 0


def is_window(hwnd) -> bool:
    _need_win()
    return bool(hwnd) and bool(user32.IsWindow(hwnd))


def window_title(hwnd) -> str:
    _need_win()
    n = user32.GetWindowTextLengthW(hwnd)
    if n <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(hwnd, buf, n + 1)
    return buf.value


def window_class(hwnd) -> str:
    _need_win()
    buf = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, buf, 256)
    return buf.value


def window_pid(hwnd) -> int:
    _need_win()
    pid = wintypes.DWORD(0)
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


def window_exe(hwnd) -> str:
    """Имя exe процесса окна, например 'chrome.exe'."""
    _need_win()
    h = kernel32.OpenProcess(0x1000, False, window_pid(hwnd))   # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = wintypes.DWORD(1024)
        if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            return os.path.basename(buf.value)
        return ""
    finally:
        kernel32.CloseHandle(h)


def list_windows() -> list[tuple[int, str]]:
    """Видимые окна верхнего уровня (как в Alt+Tab), без окон самого ассистента."""
    _need_win()
    out: list[tuple[int, str]] = []
    me = os.getpid()

    @WNDENUMPROC
    def cb(hwnd, _lp):
        if not user32.IsWindowVisible(hwnd):
            return True
        title = window_title(hwnd)
        if not title:
            return True
        ex = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        if ex & WS_EX_TOOLWINDOW and not ex & WS_EX_APPWINDOW:
            return True
        cloaked = wintypes.DWORD(0)
        dwmapi.DwmGetWindowAttribute(hwnd, 14, ctypes.byref(cloaked), 4)   # DWMWA_CLOAKED
        if cloaked.value:
            return True
        if window_class(hwnd) in PROTECTED_CLASSES or window_pid(hwnd) == me:
            return True
        out.append((int(hwnd), title))
        return True

    user32.EnumWindows(cb, 0)
    return out


def activate(hwnd) -> bool:
    """Выводит окно на передний план (обходит ограничение Windows через нажатие Alt)."""
    _need_win()
    if not is_window(hwnd):
        return False
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, SW_RESTORE)
    user32.keybd_event(0x12, 0, 0, 0)
    user32.keybd_event(0x12, 0, KEYEVENTF_KEYUP, 0)
    user32.BringWindowToTop(hwnd)
    return bool(user32.SetForegroundWindow(hwnd))


def show_window(hwnd, cmd: int):
    _need_win()
    user32.ShowWindow(hwnd, cmd)


def close_window(hwnd):
    _need_win()
    user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)


def work_area(hwnd) -> tuple[int, int, int, int]:
    """Рабочая область (без панели задач) монитора, на котором окно → (x, y, w, h)."""
    _need_win()
    mon = user32.MonitorFromWindow(hwnd, 2)
    info = MONITORINFO()
    info.cbSize = ctypes.sizeof(MONITORINFO)
    user32.GetMonitorInfoW(mon, ctypes.byref(info))
    r = info.rcWork
    return r.left, r.top, r.right - r.left, r.bottom - r.top


def snap(hwnd, where: str):
    """where: left/right/top/bottom/topleft/topright/bottomleft/bottomright."""
    _need_win()
    user32.ShowWindow(hwnd, SW_RESTORE)
    x, y, w, h = work_area(hwnd)
    hw, hh = w // 2, h // 2
    rects = {
        "left": (x, y, hw, h), "right": (x + hw, y, w - hw, h),
        "top": (x, y, w, hh), "bottom": (x, y + hh, w, h - hh),
        "topleft": (x, y, hw, hh), "topright": (x + hw, y, w - hw, hh),
        "bottomleft": (x, y + hh, hw, h - hh), "bottomright": (x + hw, y + hh, w - hw, h - hh),
    }
    tx, ty, tw, th = rects[where]
    # у окон Windows 10/11 есть невидимая рамка — компенсируем её
    rect, frame = RECT(), RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(rect))
    dwmapi.DwmGetWindowAttribute(hwnd, 9, ctypes.byref(frame), ctypes.sizeof(frame))   # EXTENDED_FRAME_BOUNDS
    dl, dt = frame.left - rect.left, frame.top - rect.top
    dr, db = rect.right - frame.right, rect.bottom - frame.bottom
    if abs(dl) > 30 or abs(dr) > 30 or abs(dt) > 30 or abs(db) > 30:
        dl = dt = dr = db = 0
    user32.SetWindowPos(hwnd, None, tx - dl, ty - dt, tw + dl + dr, th + dt + db,
                        SWP_NOZORDER | SWP_SHOWWINDOW)


# ─────────────────────────────────────────────────────────────────────────────
#  Клавиатура
# ─────────────────────────────────────────────────────────────────────────────
VK = {"ctrl": 0x11, "alt": 0x12, "shift": 0x10, "win": 0x5B, "enter": 0x0D, "esc": 0x1B,
      "tab": 0x09, "space": 0x20, "backspace": 0x08, "delete": 0x2E, "home": 0x24, "end": 0x23,
      "pageup": 0x21, "pagedown": 0x22, "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28,
      "prtsc": 0x2C, "playpause": 0xB3, "next": 0xB0, "prev": 0xB1, "stop": 0xB2,
      "volup": 0xAF, "voldown": 0xAE, "mute": 0xAD}
VK.update({f"f{i}": 0x6F + i for i in range(1, 13)})
EXTENDED = {0x25, 0x26, 0x27, 0x28, 0x24, 0x23, 0x21, 0x22, 0x2E, 0x5B}


def _vk(name: str) -> int:
    name = name.lower()
    if name in VK:
        return VK[name]
    if len(name) == 1 and name.isalnum():
        return ord(name.upper())
    raise ValueError(f"Неизвестная клавиша: {name}")


def press_keys(spec: str):
    """press_keys('ctrl+shift+esc') — нажать сочетание."""
    _need_win()
    vks = [_vk(p) for p in spec.split("+") if p]
    for v in vks:
        user32.keybd_event(v, 0, KEYEVENTF_EXTENDED if v in EXTENDED else 0, 0)
    for v in reversed(vks):
        flags = KEYEVENTF_KEYUP | (KEYEVENTF_EXTENDED if v in EXTENDED else 0)
        user32.keybd_event(v, 0, flags, 0)
    time.sleep(0.03)


def _kb(vk=0, scan=0, flags=0):
    i = INPUT()
    i.type = 1
    i.ki = KEYBDINPUT(vk, scan, flags, 0, 0)
    return i


def type_text(text: str):
    """Печатает текст в активное окно (любые символы, включая кириллицу и эмодзи)."""
    _need_win()
    events = []
    data = text.replace("\r\n", "\n").encode("utf-16-le")
    for (unit,) in struct.iter_unpack("<H", data):
        if unit == 10:
            events += [_kb(0x0D), _kb(0x0D, 0, KEYEVENTF_KEYUP)]
        else:
            events += [_kb(0, unit, KEYEVENTF_UNICODE), _kb(0, unit, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP)]
    for i in range(0, len(events), 60):
        chunk = events[i:i + 60]
        arr = (INPUT * len(chunk))(*chunk)
        user32.SendInput(len(chunk), arr, ctypes.sizeof(INPUT))
        time.sleep(0.004)


# ─────────────────────────────────────────────────────────────────────────────
#  Буфер обмена
# ─────────────────────────────────────────────────────────────────────────────
def get_clipboard() -> str:
    _need_win()
    if not user32.OpenClipboard(None):
        return ""
    try:
        h = user32.GetClipboardData(CF_UNICODETEXT)
        if not h:
            return ""
        p = kernel32.GlobalLock(h)
        try:
            return ctypes.wstring_at(p)
        finally:
            kernel32.GlobalUnlock(h)
    finally:
        user32.CloseClipboard()


def set_clipboard(text: str):
    _need_win()
    data = text.encode("utf-16-le") + b"\x00\x00"
    h = kernel32.GlobalAlloc(0x0002, len(data))          # GMEM_MOVEABLE
    p = kernel32.GlobalLock(h)
    ctypes.memmove(p, data, len(data))
    kernel32.GlobalUnlock(h)
    if user32.OpenClipboard(None):
        try:
            user32.EmptyClipboard()
            user32.SetClipboardData(CF_UNICODETEXT, h)
        finally:
            user32.CloseClipboard()


# ─────────────────────────────────────────────────────────────────────────────
#  Система
# ─────────────────────────────────────────────────────────────────────────────
def run_hidden(cmd, timeout=15) -> subprocess.CompletedProcess:
    flags = 0x08000000 if IS_WIN else 0           # CREATE_NO_WINDOW
    return subprocess.run(cmd, capture_output=True, timeout=timeout, creationflags=flags)


def powershell(script: str, timeout=20) -> str:
    _need_win()
    r = run_hidden(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                    "[Console]::OutputEncoding=[Text.Encoding]::UTF8;" + script], timeout)
    return r.stdout.decode("utf-8", errors="replace").strip()


def start_detached(args):
    flags = 0x00000008 | 0x00000200 if IS_WIN else 0   # DETACHED_PROCESS | NEW_PROCESS_GROUP
    subprocess.Popen(args, creationflags=flags, close_fds=True)


def open_path(target: str):
    _need_win()
    os.startfile(target)  # type: ignore[attr-defined]


def run_as_admin(target: str, params: str = "") -> bool:
    """Запускает программу с повышением прав (аналог «Запуск от имени администратора»).
    Windows сама покажет диалог UAC — это не обходит его, а открывает тот же диалог,
    что был бы при ручном запуске."""
    _need_win()
    ret = ctypes.windll.shell32.ShellExecuteW(None, "runas", target, params, None, 1)
    return int(ret) > 32                                      # >32 = успех, по документации Win32


def lock_screen():
    _need_win()
    user32.LockWorkStation()


def sleep_pc():
    _need_win()
    start_detached(["rundll32.exe", "powrprof.dll,SetSuspendState", "0,1,0"])


def set_dark_mode(dark: bool):
    _need_win()
    import winreg
    key = winreg.CreateKey(winreg.HKEY_CURRENT_USER,
                           r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize")
    for name in ("AppsUseLightTheme", "SystemUsesLightTheme"):
        winreg.SetValueEx(key, name, 0, winreg.REG_DWORD, 0 if dark else 1)
    winreg.CloseKey(key)


def set_autostart(enable: bool, command: str):
    _need_win()
    import winreg
    key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run",
                         0, winreg.KEY_SET_VALUE | winreg.KEY_QUERY_VALUE)
    try:
        if enable:
            winreg.SetValueEx(key, "Jarvis", 0, winreg.REG_SZ, command)
        else:
            try:
                winreg.DeleteValue(key, "Jarvis")
            except FileNotFoundError:
                pass
    finally:
        winreg.CloseKey(key)


def is_autostart() -> bool:
    if not IS_WIN:
        return False
    import winreg
    try:
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run")
        winreg.QueryValueEx(key, "Jarvis")
        return True
    except OSError:
        return False


_mutex = None


def single_instance() -> bool:
    """False, если Джарвис уже запущен."""
    global _mutex
    if not IS_WIN:
        return True
    _mutex = kernel32.CreateMutexW(None, False, "Global\\JarvisAssistantMutex")
    return ctypes.get_last_error() != 183          # ERROR_ALREADY_EXISTS


# ─────────────────────────────────────────────────────────────────────────────
#  Громкость (pycaw) и яркость
# ─────────────────────────────────────────────────────────────────────────────
def _endpoint():
    _need_win()
    import comtypes
    try:
        comtypes.CoInitialize()
    except OSError:
        pass
    from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume
    dev = AudioUtilities.GetSpeakers()
    ev = getattr(dev, "EndpointVolume", None)
    if ev is not None:
        return ev
    iface = dev.Activate(IAudioEndpointVolume._iid_, comtypes.CLSCTX_ALL, None)
    return ctypes.cast(iface, ctypes.POINTER(IAudioEndpointVolume))


def get_volume() -> int:
    return int(round(_endpoint().GetMasterVolumeLevelScalar() * 100))


def set_volume(percent: int):
    ev = _endpoint()
    ev.SetMasterVolumeLevelScalar(max(0, min(100, percent)) / 100.0, None)
    if percent > 0:
        ev.SetMute(0, None)


def set_mute(mute: bool):
    _endpoint().SetMute(1 if mute else 0, None)


def get_mute() -> bool:
    return bool(_endpoint().GetMute())


def get_brightness() -> int:
    _need_win()
    try:
        import screen_brightness_control as sbc
        return int(sbc.get_brightness()[0])
    except Exception:
        out = powershell("(Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightness)"
                         ".CurrentBrightness")
        return int(out.split()[0])


def set_brightness(percent: int):
    _need_win()
    percent = max(0, min(100, percent))
    try:
        import screen_brightness_control as sbc
        sbc.set_brightness(percent)
    except Exception:
        powershell("Invoke-CimMethod -InputObject (Get-CimInstance -Namespace root/WMI "
                   "-ClassName WmiMonitorBrightnessMethods) -MethodName WmiSetBrightness "
                   f"-Arguments @{{Timeout=1;Brightness={percent}}}")
