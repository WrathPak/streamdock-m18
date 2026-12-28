"""Install, update and uninstall the packaged app. For one user, so Windows never asks for admin.

The program goes to %LOCALAPPDATA%\\Programs\\M18 Deck. Screens and settings live in
%LOCALAPPDATA%\\M18 Deck, which an update never touches.
"""
from __future__ import annotations

import ctypes
import os
import shutil
import subprocess
import sys
import time
import winreg
from pathlib import Path

NAME = "M18 Deck"
EXE = NAME + ".exe"
LOCAL = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData/Local")
TARGET = LOCAL / "Programs" / NAME
UNINSTALL_KEY = rf"Software\Microsoft\Windows\CurrentVersion\Uninstall\{NAME}"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def _stop_running(target: Path):
    import psutil
    procs = []
    for p in psutil.process_iter(["name", "exe"]):
        if (p.info["name"] or "").lower() == EXE.lower() and p.pid != os.getpid() \
                and p.info["exe"] and Path(p.info["exe"]).parent == target:
            procs.append(p)
    for _ in range(2):  # the supervisor may start a new child between the two passes
        for p in procs:
            try:
                p.kill()
            except psutil.Error:
                pass
        psutil.wait_procs(procs, timeout=5)
        procs = [p for p in psutil.process_iter(["name", "exe"]) if p.info["exe"] and p.pid != os.getpid()
                 and p.info["exe"].lower() == str(target / EXE).lower()]


def _shortcut_paths() -> list[Path]:
    from comtypes.client import CreateObject
    sh = CreateObject("WScript.Shell", dynamic=True)
    return [Path(sh.SpecialFolders(w)) / f"{NAME}.lnk" for w in ("Programs", "Desktop")]


def make_shortcut(lnk: Path, target: Path):
    from comtypes.client import CreateObject
    s = CreateObject("WScript.Shell", dynamic=True).CreateShortcut(str(lnk))
    s.TargetPath, s.WorkingDirectory, s.Description = str(target), str(target.parent), "Set up your M18 stream dock"
    s.Save()


def copy_files(src: Path, target: Path):
    """Swap in the new version; if that fails, the old one is put back."""
    new, old = target.with_name(target.name + ".new"), target.with_name(target.name + ".old")
    for d in (new, old):
        shutil.rmtree(d, ignore_errors=True)
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(src, new)
    if target.exists():
        for i in range(20):  # antivirus can hold a file for a moment
            try:
                target.rename(old)
                break
            except OSError:
                if i == 19:
                    raise
                time.sleep(0.5)
    try:
        new.rename(target)
    except OSError:
        if old.exists():
            old.rename(target)
        raise
    shutil.rmtree(old, ignore_errors=True)


def install(src: Path):
    first = not TARGET.exists()
    _stop_running(TARGET)
    copy_files(src, TARGET)
    exe = TARGET / EXE
    for lnk in _shortcut_paths():
        try:
            make_shortcut(lnk, exe)
        except Exception:  # e.g. a locked-down desktop; the app still works without it
            pass
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, UNINSTALL_KEY) as k:
        for n, v in (("DisplayName", NAME), ("DisplayIcon", str(exe)), ("InstallLocation", str(TARGET)),
                     ("UninstallString", f'"{exe}" --uninstall')):
            winreg.SetValueEx(k, n, 0, winreg.REG_SZ, v)
        for n in ("NoModify", "NoRepair"):
            winreg.SetValueEx(k, n, 0, winreg.REG_DWORD, 1)
    if first:  # an update keeps whatever was chosen in Settings
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            winreg.SetValueEx(k, NAME, 0, winreg.REG_SZ, f'"{exe}" --background')
    os.startfile(exe)


def uninstall():
    box = ctypes.windll.user32.MessageBoxW
    if box(None, "Remove M18 Deck from this PC?", NAME, 0x24) != 6:  # yes/no, question
        return
    wipe = box(None, "Also delete your screens and settings?", NAME, 0x124) == 6  # "No" is the default
    home = Path(sys.executable).parent
    _stop_running(home)
    for lnk in _shortcut_paths():
        lnk.unlink(missing_ok=True)
    try:
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, UNINSTALL_KEY)
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
            winreg.DeleteValue(k, NAME)
    except OSError:
        pass
    if wipe:
        shutil.rmtree(LOCAL / NAME, ignore_errors=True)
    if home == TARGET:  # a program can't delete itself while it runs, so leave that to a short-lived cmd
        subprocess.Popen(f'cmd /c ping -n 4 127.0.0.1 >nul & rmdir /s /q "{TARGET}"', cwd=str(LOCAL),
                         creationflags=subprocess.CREATE_NO_WINDOW)
