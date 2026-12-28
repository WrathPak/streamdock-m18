"""Bits of Windows integration for the packaged app: its window, start with Windows, the vendor app."""
from __future__ import annotations

import re
import subprocess
import sys
import webbrowser
import winreg

import psutil

from . import paths

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_NAME = "M18 Deck"
VENDOR = re.compile(r"^stream ?dock.*\.exe$", re.I)


def open_editor(url: str):
    """Show the editor in its own window (Edge or Chrome app mode), else in a browser tab."""
    for exe in ("msedge.exe", "chrome.exe"):
        for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            try:
                p = winreg.QueryValue(hive, rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{exe}")
                subprocess.Popen([p.strip('"'), f"--app={url}", "--window-size=1380,900"])
                return
            except OSError:
                continue
    webbrowser.open(url)


def autostart() -> bool | None:
    """Whether the packaged app starts with Windows. None when running from source."""
    if not paths.FROZEN:
        return None
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            return bool(winreg.QueryValueEx(k, RUN_NAME)[0])
    except OSError:
        return False


def set_autostart(on: bool):
    if not paths.FROZEN:
        return
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
        if on:
            winreg.SetValueEx(k, RUN_NAME, 0, winreg.REG_SZ, f'"{sys.executable}" --background')
        else:
            try:
                winreg.DeleteValue(k, RUN_NAME)
            except OSError:
                pass


def _vendor() -> list[psutil.Process]:
    return [p for p in psutil.process_iter(["name"]) if VENDOR.match(p.info["name"] or "")]


def vendor_running() -> bool:
    return bool(_vendor())


def close_vendor():
    for p in _vendor():
        try:
            p.terminate()
        except psutil.Error:
            pass
