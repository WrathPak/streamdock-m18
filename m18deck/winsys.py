"""Windows helpers: keyboard input, foreground app, audio, window focus."""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import logging
import os
import threading

log = logging.getLogger("m18.winsys")
user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
for _fn in ("GetForegroundWindow", "GetTopWindow", "GetWindow"):
    getattr(user32, _fn).restype = wt.HWND
user32.GetTopWindow.argtypes = [wt.HWND]
user32.GetWindow.argtypes = [wt.HWND, wt.UINT]
for _fn in ("IsWindowVisible", "IsIconic", "BringWindowToTop", "SetForegroundWindow", "GetWindowTextLengthW"):
    getattr(user32, _fn).argtypes = [wt.HWND]
user32.ShowWindow.argtypes = [wt.HWND, ctypes.c_int]
user32.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
user32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]

# ---------------- keyboard ----------------
INPUT_KEYBOARD = 1
KEYEVENTF_EXTENDEDKEY, KEYEVENTF_KEYUP, KEYEVENTF_UNICODE = 0x1, 0x2, 0x4
ULONG_PTR = ctypes.c_size_t


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wt.WORD), ("wScan", wt.WORD), ("dwFlags", wt.DWORD),
                ("time", wt.DWORD), ("dwExtraInfo", ULONG_PTR)]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wt.LONG), ("dy", wt.LONG), ("mouseData", wt.DWORD), ("dwFlags", wt.DWORD),
                ("time", wt.DWORD), ("dwExtraInfo", ULONG_PTR)]


class _U(ctypes.Union):
    _fields_ = [("ki", KEYBDINPUT), ("mi", MOUSEINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wt.DWORD), ("u", _U)]


VK = {
    "ctrl": 0x11, "control": 0x11, "shift": 0x10, "alt": 0x12, "win": 0x5B, "lwin": 0x5B,
    "enter": 0x0D, "return": 0x0D, "esc": 0x1B, "escape": 0x1B, "tab": 0x09, "space": 0x20,
    "backspace": 0x08, "delete": 0x2E, "del": 0x2E, "insert": 0x2D, "home": 0x24, "end": 0x23,
    "pageup": 0x21, "pagedown": 0x22, "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27,
    "printscreen": 0x2C, "prtsc": 0x2C, "pause": 0x13, "capslock": 0x14, "numlock": 0x90,
    "scrolllock": 0x91, "apps": 0x5D, "menu": 0x5D,
    "volume_mute": 0xAD, "volume_down": 0xAE, "volume_up": 0xAF,
    "media_next": 0xB0, "media_prev": 0xB1, "media_stop": 0xB2, "media_play_pause": 0xB3,
    "plus": 0xBB, "minus": 0xBD, "comma": 0xBC, "period": 0xBE, "semicolon": 0xBA,
    "slash": 0xBF, "backslash": 0xDC, "grave": 0xC0, "backtick": 0xC0, "quote": 0xDE,
    "lbracket": 0xDB, "rbracket": 0xDD, "equals": 0xBB,
}
VK.update({f"f{i}": 0x6F + i for i in range(1, 25)})
VK.update({f"num{i}": 0x60 + i for i in range(10)})
EXTENDED = {0x2E, 0x2D, 0x24, 0x23, 0x21, 0x22, 0x26, 0x28, 0x25, 0x27, 0x5B, 0x5D, 0x2C, 0x90,
            0xAD, 0xAE, 0xAF, 0xB0, 0xB1, 0xB2, 0xB3}


def _vk(name: str) -> int:
    n = name.strip().lower()
    if n in VK:
        return VK[n]
    if len(n) == 1:
        r = user32.VkKeyScanW(ord(n))
        if r == -1:
            raise ValueError(f"unknown key {name!r}")
        return r & 0xFF
    raise ValueError(f"unknown key {name!r}")


def _send(inputs: list[INPUT]):
    arr = (INPUT * len(inputs))(*inputs)
    user32.SendInput(len(inputs), arr, ctypes.sizeof(INPUT))


def _key(vk: int, up: bool) -> INPUT:
    flags = (KEYEVENTF_KEYUP if up else 0) | (KEYEVENTF_EXTENDEDKEY if vk in EXTENDED else 0)
    return INPUT(type=INPUT_KEYBOARD, u=_U(ki=KEYBDINPUT(wVk=vk, dwFlags=flags)))


# Games using DirectInput/raw input (Star Citizen etc.) read hardware scan codes, not VKs, and
# poll once per frame, so keys are sent as scan codes with a short key-down time.
KEYEVENTF_SCANCODE = 0x8
SIDED = {  # name -> (vk, extended)
    "lctrl": (0xA2, False), "rctrl": (0xA3, True), "lshift": (0xA0, False), "rshift": (0xA1, False),
    "lalt": (0xA4, False), "ralt": (0xA5, True),
    "num/": (0x6F, True), "numdivide": (0x6F, True), "num*": (0x6A, False), "nummultiply": (0x6A, False),
    "num-": (0x6D, False), "numminus": (0x6D, False), "num+": (0x6B, False), "numplus": (0x6B, False),
    "num.": (0x6E, False), "numdel": (0x6E, False),
}
NUMPAD_ENTER = (0x1C, True)  # no distinct VK; scan code only
NUM_SCANS = {0x60: 0x52, 0x61: 0x4F, 0x62: 0x50, 0x63: 0x51, 0x64: 0x4B, 0x65: 0x4C,
             0x66: 0x4D, 0x67: 0x47, 0x68: 0x48, 0x69: 0x49, 0x6E: 0x53}
VK_ONLY = {0xAD, 0xAE, 0xAF, 0xB0, 0xB1, 0xB2, 0xB3}  # media keys have no usable scan code


def _resolve(name: str):
    """-> ('vk', vk) or ('sc', scan, extended)."""
    n = name.strip().lower()
    if n in ("numenter", "num_enter"):
        return ("sc", *NUMPAD_ENTER)
    if n in SIDED:
        vk, ext = SIDED[n]
    else:
        vk = _vk(n)
        ext = vk in EXTENDED
    if vk in VK_ONLY:
        return ("vk", vk)
    sc = NUM_SCANS.get(vk) or user32.MapVirtualKeyW(vk, 0)  # MAPVK_VK_TO_VSC
    return ("sc", sc, ext) if sc else ("vk", vk)


def _key2(k, up: bool) -> INPUT:
    if k[0] == "vk":
        return _key(k[1], up)
    flags = KEYEVENTF_SCANCODE | (KEYEVENTF_KEYUP if up else 0) | (KEYEVENTF_EXTENDEDKEY if k[2] else 0)
    return INPUT(type=INPUT_KEYBOARD, u=_U(ki=KEYBDINPUT(wScan=k[1], dwFlags=flags)))


def send_hotkey(combo: str, hold_ms: int = 0):
    """'ctrl+shift+m', 'win+d', 'media_play_pause', 'f13', 'lalt+n', 'ralt+backspace', 'numenter'.
    Multiple combos: 'ctrl+c, ctrl+v'. hold_ms keeps the keys down that long (game hold actions)."""
    import time
    for i, part in enumerate([p for p in combo.split(",") if p.strip()]):
        if i:
            time.sleep(0.05)
        ks = [_resolve(k) for k in part.split("+")]
        for k in ks:  # one at a time so games see modifier before key
            _send([_key2(k, False)])
            time.sleep(0.015)
        time.sleep(max(int(hold_ms or 0), 40) / 1000)
        for k in reversed(ks):
            _send([_key2(k, True)])
            time.sleep(0.01)


def type_text(text: str):
    ins = []
    for ch in text:
        if ch == "\n":
            ins += [_key(0x0D, False), _key(0x0D, True)]
            continue
        code = ord(ch)
        if code > 0xFFFF:  # surrogate pair
            code -= 0x10000
            units = [0xD800 + (code >> 10), 0xDC00 + (code & 0x3FF)]
        else:
            units = [code]
        for u in units:
            for up in (False, True):
                ins.append(INPUT(type=INPUT_KEYBOARD, u=_U(ki=KEYBDINPUT(
                    wScan=u, dwFlags=KEYEVENTF_UNICODE | (KEYEVENTF_KEYUP if up else 0)))))
    _send(ins)


# ---------------- foreground app ----------------
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000


def foreground_app() -> tuple[str, str, str]:
    """(exe_name_lower, full_path, window_title) of the foreground window."""
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return "", "", ""
    pid = wt.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    title = ctypes.create_unicode_buffer(512)
    user32.GetWindowTextW(hwnd, title, 512)
    h = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
    path = ""
    if h:
        buf = ctypes.create_unicode_buffer(1024)
        size = wt.DWORD(1024)
        if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            path = buf.value
        kernel32.CloseHandle(h)
    # Anti-cheat can refuse to say where a game's exe is; its name is still public.
    return (os.path.basename(path) or _process_name(pid.value)).lower(), path, title.value


class _PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [("dwSize", wt.DWORD), ("cntUsage", wt.DWORD), ("th32ProcessID", wt.DWORD),
                ("th32DefaultHeapID", ULONG_PTR), ("th32ModuleID", wt.DWORD), ("cntThreads", wt.DWORD),
                ("th32ParentProcessID", wt.DWORD), ("pcPriClassBase", wt.LONG), ("dwFlags", wt.DWORD),
                ("szExeFile", wt.WCHAR * 260)]


kernel32.CreateToolhelp32Snapshot.restype = wt.HANDLE
for _fn in ("Process32FirstW", "Process32NextW"):
    getattr(kernel32, _fn).argtypes = [wt.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]


def _process_name(pid: int) -> str:
    """Exe name from the system process list, which works even for protected processes."""
    snap = kernel32.CreateToolhelp32Snapshot(0x2, 0)
    if not snap or snap == wt.HANDLE(-1).value:
        return ""
    try:
        e = _PROCESSENTRY32W(dwSize=ctypes.sizeof(_PROCESSENTRY32W))
        ok = kernel32.Process32FirstW(snap, ctypes.byref(e))
        while ok:
            if e.th32ProcessID == pid:
                return e.szExeFile
            ok = kernel32.Process32NextW(snap, ctypes.byref(e))
    finally:
        kernel32.CloseHandle(wt.HANDLE(snap))
    return ""


def focus_process(exe: str) -> bool:
    """Bring the first visible top-level window of `exe` to the front."""
    import psutil
    exe = exe.lower()
    pids = {p.pid for p in psutil.process_iter(["name"]) if (p.info["name"] or "").lower() == exe}
    if not pids:
        return False
    found = []

    @ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    def cb(hwnd, _):
        if user32.IsWindowVisible(hwnd) and user32.GetWindowTextLengthW(hwnd) > 0:
            pid = wt.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if pid.value in pids:
                found.append(hwnd)
                return False
        return True

    user32.EnumWindows(cb, 0)
    if not found:
        return False
    hwnd = found[0]
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
    # Alt tap lets SetForegroundWindow succeed from a background process
    _send([_key(0x12, False), _key(0x12, True)])
    user32.SetForegroundWindow(hwnd)
    return True


def top_windows() -> set[int]:
    """Handles of visible, titled top-level windows."""
    out: set[int] = set()

    @ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    def cb(hwnd, _):
        if user32.IsWindowVisible(hwnd) and user32.GetWindowTextLengthW(hwnd) > 0 \
                and not user32.GetWindow(hwnd, 4):  # GW_OWNER: skip owned popups
            out.add(hwnd)
        return True

    user32.EnumWindows(cb, 0)
    return out


def force_foreground(hwnd: int) -> bool:
    """Bring hwnd to the front despite Windows' focus-stealing lock (we're a background process)."""
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
    fg = user32.GetForegroundWindow()
    fg_tid = user32.GetWindowThreadProcessId(fg, None) if fg else 0
    my_tid = kernel32.GetCurrentThreadId()
    attached = bool(fg_tid and fg_tid != my_tid and user32.AttachThreadInput(my_tid, fg_tid, True))
    try:
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
    finally:
        if attached:
            user32.AttachThreadInput(my_tid, fg_tid, False)
    if user32.GetForegroundWindow() != hwnd:
        _send([_key(0x12, False), _key(0x12, True)])  # Alt tap grants foreground rights
        user32.SetForegroundWindow(hwnd)
    return user32.GetForegroundWindow() == hwnd


def find_window(exe: str | None = None, title: str | None = None) -> int | None:
    """First (topmost) visible window owned by `exe` or with exactly `title`."""
    exe = (exe or "").lower()
    for hwnd in _windows_in_z_order():
        if title:
            buf = ctypes.create_unicode_buffer(256)
            user32.GetWindowTextW(hwnd, buf, 256)
            if buf.value == title:
                return hwnd
        if exe and _window_exe(hwnd) == exe:
            return hwnd
    return None


def _windows_in_z_order() -> list[int]:
    out = []
    hwnd = user32.GetTopWindow(None)
    while hwnd:
        if user32.IsWindowVisible(hwnd) and user32.GetWindowTextLengthW(hwnd) > 0 and not user32.GetWindow(hwnd, 4):
            out.append(hwnd)
        hwnd = user32.GetWindow(hwnd, 2)  # GW_HWNDNEXT
    return out


def window_title(hwnd: int) -> str:
    buf = ctypes.create_unicode_buffer(256)
    user32.GetWindowTextW(hwnd, buf, 256)
    return buf.value


def product_name(path: str) -> str:
    """What a program calls itself ("Google Chrome"), or "" if its file doesn't say."""
    v = ctypes.WinDLL("version")
    n = v.GetFileVersionInfoSizeW(path, None)
    if not n:
        return ""
    buf, p, size = ctypes.create_string_buffer(n), ctypes.c_void_p(), wt.UINT()
    if not v.GetFileVersionInfoW(path, 0, n, buf):
        return ""
    lang = "040904b0"
    if v.VerQueryValueW(buf, "\\VarFileInfo\\Translation", ctypes.byref(p), ctypes.byref(size)) and size.value >= 4:
        a = ctypes.cast(p, ctypes.POINTER(ctypes.c_ushort))
        lang = f"{a[0]:04x}{a[1]:04x}"
    if not v.VerQueryValueW(buf, f"\\StringFileInfo\\{lang}\\FileDescription", ctypes.byref(p), ctypes.byref(size)) or not size.value:
        return ""
    return ctypes.wstring_at(p.value).strip()


def _window_exe(hwnd: int) -> str:
    return os.path.basename(window_path(hwnd)).lower()


def window_path(hwnd: int) -> str:
    """Full path of the program that owns a window; only its exe name if Windows hides the path."""
    pid = wt.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    h = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
    if not h:
        return _process_name(pid.value)
    buf = ctypes.create_unicode_buffer(1024)
    size = wt.DWORD(1024)
    ok = kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size))
    kernel32.CloseHandle(h)
    return buf.value if ok else ""


def default_browser_exe() -> str:
    try:
        import winreg
        k = winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                           r"Software\Microsoft\Windows\Shell\Associations\UrlAssociations\https\UserChoice")
        prog = winreg.QueryValueEx(k, "ProgId")[0].lower()
    except OSError:
        return "msedge.exe"
    for key, exe in (("chrome", "chrome.exe"), ("msedge", "msedge.exe"), ("firefox", "firefox.exe"),
                     ("brave", "brave.exe"), ("opera", "opera.exe")):
        if key in prog:
            return exe
    return "msedge.exe"


def focus_new_window_after(before: set[int], hint: dict | None = None, start_fg: int | None = None,
                           timeout: float = 8.0):
    """After launching something, bring the result forward.
    A new top-level window wins. If none appears within ~1.2s, fall back to `hint`
    ({"exe": ..} or {"title": ..}) for apps that reuse an existing window (browsers, Settings).
    Gives up as soon as focus changes by itself (app took it, or the user moved on)."""
    import time
    if start_fg is None:
        start_fg = user32.GetForegroundWindow()
    t0 = time.time()
    while time.time() - t0 < timeout:
        time.sleep(0.15)
        if user32.GetForegroundWindow() != start_fg:
            log.info("focus: foreground changed on its own (%s)", _window_exe(user32.GetForegroundWindow()))
            return
        new = top_windows() - before
        if new:
            time.sleep(0.1)
            hwnd = next((h for h in _windows_in_z_order() if h in new), max(new))
            ok = force_foreground(hwnd)
            log.info("focus: new window %s (%s) -> %s", hwnd, _window_exe(hwnd), ok)
            return
        if hint and time.time() - t0 > 1.2:
            hwnd = find_window(hint.get("exe"), hint.get("title"))
            if hwnd and hwnd != start_fg:
                ok = force_foreground(hwnd)
                log.info("focus: existing window via %s -> %s", hint, ok)
                return
    log.info("focus: nothing to raise (hint=%s)", hint)


def lock_workstation():
    user32.LockWorkStation()


def monitor_off():
    user32.PostMessageW(0xFFFF, 0x0112, 0xF170, 2)  # HWND_BROADCAST, WM_SYSCOMMAND, SC_MONITORPOWER


# ---------------- media session (what's playing) ----------------
_media = {"playing": False, "app": "", "started": False}


def _media_poll():
    import asyncio
    import time
    try:
        from winrt.windows.media.control import GlobalSystemMediaTransportControlsSessionManager as M
    except ImportError:
        log.warning("winrt media bindings missing; play/pause state unavailable")
        return

    async def loop():
        mgr = await M.request_async()
        while True:
            try:
                s = mgr.get_current_session()
                _media["playing"] = bool(s) and int(s.get_playback_info().playback_status) == 4  # 4 = Playing
                _media["app"] = s.source_app_user_model_id if s else ""
            except Exception:
                _media["playing"] = False
            await asyncio.sleep(0.5)
    while True:
        try:
            asyncio.run(loop())
        except Exception as e:
            log.warning("media poll restarted: %s", e)
            time.sleep(2)


def media_playing() -> bool:
    if not _media["started"]:
        _media["started"] = True
        threading.Thread(target=_media_poll, name="m18-media", daemon=True).start()
    return _media["playing"]


# ---------------- audio ----------------
_tls = threading.local()


def _com():
    if not getattr(_tls, "com", False):
        import comtypes
        comtypes.CoInitialize()
        _tls.com = True


def _endpoint():
    _com()
    from pycaw.pycaw import AudioUtilities
    return AudioUtilities.GetSpeakers().EndpointVolume


def audio_outputs() -> list[dict]:
    """Active playback devices: [{name, id}]."""
    _com()
    from pycaw.constants import DEVICE_STATE, EDataFlow
    from pycaw.pycaw import AudioUtilities
    return [{"name": d.FriendlyName, "id": d.id}
            for d in AudioUtilities.GetAllDevices(EDataFlow.eRender.value, DEVICE_STATE.ACTIVE.value)]


def default_output() -> str:
    _com()
    from pycaw.pycaw import AudioUtilities
    return AudioUtilities.GetSpeakers().FriendlyName or ""


def set_default_output(match: str) -> str:
    """Make the first active output whose name contains `match` the default (all roles)."""
    _com()
    from pycaw.constants import ERole
    from pycaw.pycaw import AudioUtilities
    m = match.lower()
    dev = next((d for d in audio_outputs() if m in d["name"].lower()), None)
    if not dev:
        raise ValueError(f"no active audio output matching {match!r}")
    AudioUtilities.SetDefaultDevice(dev["id"], [ERole.eConsole, ERole.eMultimedia, ERole.eCommunications])
    return dev["name"]


def get_volume() -> tuple[int, bool]:
    ev = _endpoint()
    return round(ev.GetMasterVolumeLevelScalar() * 100), bool(ev.GetMute())


def set_volume(pct: float):
    _endpoint().SetMasterVolumeLevelScalar(max(0.0, min(1.0, pct / 100)), None)


def set_mute(mute: bool):
    _endpoint().SetMute(int(mute), None)


def _mics() -> list:
    """Volume controls of the default microphone and the default *chat* microphone."""
    _com()
    import comtypes
    from pycaw.constants import CLSID_MMDeviceEnumerator
    from pycaw.pycaw import IAudioEndpointVolume, IMMDeviceEnumerator
    enum = comtypes.CoCreateInstance(CLSID_MMDeviceEnumerator, IMMDeviceEnumerator, comtypes.CLSCTX_INPROC_SERVER)
    out = {}
    for role in (0, 2):  # eConsole, eCommunications
        try:
            d = enum.GetDefaultAudioEndpoint(1, role)  # 1 = eCapture
            out[d.GetId()] = d.Activate(IAudioEndpointVolume._iid_, comtypes.CLSCTX_ALL, None).QueryInterface(
                IAudioEndpointVolume)
        except comtypes.COMError:  # no microphone
            pass
    return list(out.values())


def mic_muted() -> bool | None:
    """None when there is no microphone. Only True when every default mic is muted."""
    ms = _mics()
    return all(m.GetMute() for m in ms) if ms else None


def set_mic_mute(mute: bool | None = None):
    """True/False, or None to toggle."""
    mute = not mic_muted() if mute is None else mute
    for m in _mics():
        m.SetMute(int(mute), None)


def _app_sessions(exe: str):
    _com()
    from pycaw.pycaw import AudioUtilities
    exe = exe.lower()
    return [s for s in AudioUtilities.GetAllSessions()
            if s.Process and s.Process.name().lower() == exe]


def get_app_volume(exe: str) -> tuple[int, bool] | None:
    ss = _app_sessions(exe)
    if not ss:
        return None
    v = ss[0].SimpleAudioVolume
    return round(v.GetMasterVolume() * 100), bool(v.GetMute())


def change_app_volume(exe: str, step: float = 0, set_to: float | None = None, mute: str | None = None):
    for s in _app_sessions(exe):
        v = s.SimpleAudioVolume
        if set_to is not None:
            v.SetMasterVolume(max(0.0, min(1.0, set_to / 100)), None)
        elif step:
            v.SetMasterVolume(max(0.0, min(1.0, v.GetMasterVolume() + step / 100)), None)
        if mute == "toggle":
            v.SetMute(int(not v.GetMute()), None)
        elif mute in ("on", "off"):
            v.SetMute(int(mute == "on"), None)


def audio_apps() -> list[str]:
    _com()
    from pycaw.pycaw import AudioUtilities
    return sorted({s.Process.name().lower() for s in AudioUtilities.GetAllSessions() if s.Process})
