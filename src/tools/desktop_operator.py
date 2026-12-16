"""Full Windows desktop automation for installed applications.

Capabilities:
- Discover every installed app (Start Menu, App Paths registry, PATH)
- Launch any app by name or path
- Window management: focus, maximize, minimize, close, move, resize
- Input: click, double-click, drag, scroll, Unicode typing, any key, hotkeys
- Screenshots: full screen or a single window (PrintWindow)
- Clipboard read/write, wait actions
- Blender: run Python scripts inside Blender (background or foreground)
- Browsers: Chrome/Edge control over the DevTools protocol (CDP) —
  navigate, title, evaluate JS, click, type, screenshot, tabs, history

The tool stays window-targeted: it never sends hidden background input and
rejects terminals, credential prompts, and security surfaces.
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import glob
import json
import os
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import requests

# Browser sessions Talven launched itself (unique temp profiles).  Every one
# is registered with the lifecycle manager so full exit closes the exact
# owned browser process tree and removes its temporary profile.
_ACTIVE_BROWSER_SESSIONS: List[Dict[str, Any]] = []


def _forget_browser_session(record: Dict[str, Any]) -> None:
    try:
        _ACTIVE_BROWSER_SESSIONS.remove(record)
    except ValueError:
        pass


def close_all_browsers(lifecycle: Any = None) -> List[Dict[str, Any]]:
    """Close every browser automation session Talven launched."""
    results: List[Dict[str, Any]] = []
    for record in list(_ACTIVE_BROWSER_SESSIONS):
        pid = int(record.get("pid") or 0)
        if pid <= 0:
            _forget_browser_session(record)
            continue
        outcome: Dict[str, Any] = {"ok": True, "pid": pid, "status": "closed"}
        if lifecycle is not None:
            outcome = lifecycle.stop_process(record, grace=1.0)
        else:
            try:
                from src.core.lifecycle import get_lifecycle
                outcome = get_lifecycle().stop_process(record, grace=1.0)
            except Exception as exc:
                outcome = {"ok": False, "pid": pid, "error": str(exc)}
        _forget_browser_session(record)
        profile = str(record.get("metadata", {}).get("profile_dir") or "")
        if profile:
            try:
                import shutil as _shutil
                if "talven_cdp_" in Path(profile).name:
                    _shutil.rmtree(profile, ignore_errors=True)
            except Exception:
                pass
        results.append(outcome)
    return results


class DesktopOperatorTool:
    BLOCKED_WORDS = ("powershell", "command prompt", "windows terminal", "cmd.exe",
                     "credential", "password", "security", "defender", "antivirus")
    VALID_ACTIONS = {
        # discovery & launch
        "list_windows", "list_apps", "window_info", "launch",
        # window management
        "focus", "maximize", "minimize", "restore", "close_window", "move_window", "resize_window",
        # input
        "screenshot", "click", "double_click", "drag", "scroll", "type_text", "press_key", "hotkey",
        # utilities
        "clipboard_get", "clipboard_set", "wait",
        # Blender
        "run_blender_script", "find_blender",
        # Browsers (Chrome DevTools Protocol)
        "browser_launch", "browser_navigate", "browser_title", "browser_evaluate",
        "browser_click", "browser_type", "browser_screenshot", "browser_back",
        "browser_forward", "browser_reload", "browser_tabs", "browser_close_tab",
        "browser_close",
    }
    KEY_CODES = {
        "enter": 0x0D, "tab": 0x09, "escape": 0x1B, "esc": 0x1B, "space": 0x20,
        "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27,
        "delete": 0x2E, "del": 0x2E, "backspace": 0x08, "back": 0x08,
        "home": 0x24, "end": 0x23, "pageup": 0x21, "pgup": 0x21,
        "pagedown": 0x22, "pgdn": 0x22, "insert": 0x2D, "ins": 0x2D,
        "f1": 0x70, "f2": 0x71, "f3": 0x72, "f4": 0x73, "f5": 0x74,
        "f6": 0x75, "f7": 0x76, "f8": 0x77, "f9": 0x78, "f10": 0x79,
        "f11": 0x7A, "f12": 0x7B,
    }
    # Letters and digits share virtual-key codes with their ASCII values.
    for _i, _ch in enumerate("abcdefghijklmnopqrstuvwxyz"):
        KEY_CODES[_ch] = 0x41 + _i
    for _i, _ch in enumerate("0123456789"):
        KEY_CODES[_ch] = 0x30 + _i
    SW_NORMAL, SW_MAXIMIZE, SW_MINIMIZE, SW_RESTORE = 1, 3, 6, 9

    def __init__(self, enabled: bool = True):
        self.enabled = enabled
        self.user32 = getattr(ctypes, "windll", None).user32 if os.name == "nt" else None
        self._browser: Dict[str, Any] = {}

    # ── Availability & safety ────────────────────────────────────────

    def validate(self, inputs: Dict[str, Any]) -> bool:
        return str(inputs.get("action", "")) in self.VALID_ACTIONS

    def _available(self) -> Optional[str]:
        if os.name != "nt" or self.user32 is None:
            return "Desktop operator is available only on Windows."
        if not self.enabled:
            return "Desktop operator is off. Enable 'Allow desktop app control' in Settings → Tools first."
        return None

    def _blocked(self, title: str) -> bool:
        lower = title.lower()
        return any(word in lower for word in self.BLOCKED_WORDS)

    # ── Window discovery ─────────────────────────────────────────────

    def _windows(self) -> List[Dict[str, Any]]:
        rows: List[Dict[str, Any]] = []
        EnumWindowsProc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

        def callback(hwnd, _):
            if not self.user32.IsWindowVisible(hwnd):
                return True
            length = self.user32.GetWindowTextLengthW(hwnd)
            if not length:
                return True
            title = ctypes.create_unicode_buffer(length + 1)
            self.user32.GetWindowTextW(hwnd, title, length + 1)
            text = title.value.strip()
            if not text:
                return True
            rect = wt.RECT()
            self.user32.GetWindowRect(hwnd, ctypes.byref(rect))
            rows.append({
                "handle": int(hwnd),
                "title": text,
                "process": self._process_name(hwnd),
                "bounds": {"left": rect.left, "top": rect.top,
                           "right": rect.right, "bottom": rect.bottom},
            })
            return True

        self.user32.EnumWindows(EnumWindowsProc(callback), 0)
        return rows

    def _process_name(self, hwnd: int) -> str:
        try:
            pid = wt.DWORD()
            self.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            handle = ctypes.windll.kernel32.OpenProcess(0x0400 | 0x0010, False, pid)
            if not handle:
                return ""
            try:
                buf = ctypes.create_unicode_buffer(260)
                size = wt.DWORD(260)
                if ctypes.windll.kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                    return Path(buf.value).name.lower()
            finally:
                ctypes.windll.kernel32.CloseHandle(handle)
        except Exception:
            pass
        return ""

    def _foreground(self) -> Optional[Dict[str, Any]]:
        """The currently focused window as a target dict (for screenshots)."""
        try:
            hwnd = self.user32.GetForegroundWindow()
            if not hwnd:
                return None
            length = self.user32.GetWindowTextLengthW(hwnd)
            title = ""
            if length:
                buf = ctypes.create_unicode_buffer(length + 1)
                self.user32.GetWindowTextW(hwnd, buf, length + 1)
                title = (buf.value or "").strip()
            rect = wt.RECT()
            self.user32.GetWindowRect(hwnd, ctypes.byref(rect))
            return {"handle": int(hwnd), "title": title or "(foreground window)",
                    "process": self._process_name(int(hwnd)),
                    "bounds": {"left": rect.left, "top": rect.top,
                               "right": rect.right, "bottom": rect.bottom}}
        except Exception:
            return None

    def _target(self, title: str) -> Optional[Dict[str, Any]]:
        wanted = title.strip().lower()
        if not wanted:
            return None
        candidates = [item for item in self._windows() if wanted in item["title"].lower()]
        return candidates[0] if len(candidates) == 1 else None

    def _require_target(self, title: str) -> tuple:
        target = self._target(title)
        if not target:
            return None, {"success": False, "error": "Choose exactly one visible window title from list_windows first."}
        if self._blocked(target["title"]):
            return None, {"success": False, "error": "Talven will not automate terminal, credential, or security windows."}
        return target, None

    def _activate(self, window: Dict[str, Any]) -> bool:
        hwnd = window["handle"]
        self.user32.ShowWindow(hwnd, self.SW_RESTORE)
        return bool(self.user32.SetForegroundWindow(hwnd))

    # ── App discovery & launch ───────────────────────────────────────

    @staticmethod
    def _installed_apps(query: str = "") -> List[Dict[str, str]]:
        """Discover launchable apps: Start Menu entries, App Paths, PATH."""
        term = query.strip().lower()
        found: List[Dict[str, str]] = []
        seen: set = set()

        def add(name: str, path: str) -> None:
            key = str(path).lower()
            if key in seen:
                return
            seen.add(key)
            if term and term not in name.lower():
                return
            found.append({"name": name, "path": str(path)})

        roots = [
            Path(os.environ.get("PROGRAMDATA", "")) / "Microsoft/Windows/Start Menu/Programs",
            Path(os.environ.get("APPDATA", "")) / "Microsoft/Windows/Start Menu/Programs",
        ]
        for root in roots:
            if not root.is_dir():
                continue
            try:
                for item in root.rglob("*.lnk"):
                    add(item.stem, item)
            except OSError:
                continue

        # App Paths registry — the canonical way to find installed .exe's
        try:
            import winreg
            for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
                try:
                    with winreg.OpenKey(
                        hive,
                        r"Software\Microsoft\Windows\CurrentVersion\App Paths",
                    ) as key:
                        index = 0
                        while True:
                            try:
                                subkey_name = winreg.EnumKey(key, index)
                                index += 1
                            except OSError:
                                break
                            try:
                                with winreg.OpenKey(key, subkey_name) as subkey:
                                    value, _ = winreg.QueryValueEx(subkey, None)
                            except (OSError, FileNotFoundError):
                                continue
                            if value and Path(value).is_file():
                                add(subkey_name, value)
                except OSError:
                    continue
        except ImportError:
            pass

        # Executables on PATH
        for folder in os.environ.get("PATH", "").split(os.pathsep):
            if not folder or not Path(folder).is_dir():
                continue
            try:
                for item in Path(folder).glob("*.exe"):
                    add(item.stem, item)
            except OSError:
                continue

        found.sort(key=lambda item: item["name"].lower())
        return found[:500]

    def _find_app(self, name: str) -> Optional[Dict[str, str]]:
        term = name.strip().lower()
        if not term:
            return None
        apps = self._installed_apps(term)
        if not apps:
            return None
        # Exact or startswith match wins; otherwise the first hit.
        for app in apps:
            if app["name"].lower() == term:
                return app
        for app in apps:
            if app["name"].lower().startswith(term):
                return app
        return apps[0]

    # ── Input primitives ─────────────────────────────────────────────

    def _click(self, x: int, y: int, double: bool = False) -> None:
        self.user32.SetCursorPos(int(x), int(y))
        clicks = 2 if double else 1
        for _ in range(clicks):
            self.user32.mouse_event(0x0002, 0, 0, 0, 0)
            self.user32.mouse_event(0x0004, 0, 0, 0, 0)

    def _unicode_type(self, text: str) -> None:
        """Use Unicode keyboard events so normal text, not only ASCII, works."""
        class KEYBDINPUT(ctypes.Structure):
            _fields_ = [("wVk", ctypes.c_ushort), ("wScan", ctypes.c_ushort), ("dwFlags", ctypes.c_ulong), ("time", ctypes.c_ulong), ("dwExtraInfo", ctypes.c_void_p)]
        class _INPUTUNION(ctypes.Union):
            _fields_ = [("ki", KEYBDINPUT)]
        class INPUT(ctypes.Structure):
            _fields_ = [("type", ctypes.c_ulong), ("union", _INPUTUNION)]
        for char in text:
            down = INPUT(1, _INPUTUNION(ki=KEYBDINPUT(0, ord(char), 0x0004, 0, None)))
            up = INPUT(1, _INPUTUNION(ki=KEYBDINPUT(0, ord(char), 0x0006, 0, None)))
            self.user32.SendInput(1, ctypes.byref(down), ctypes.sizeof(INPUT))
            self.user32.SendInput(1, ctypes.byref(up), ctypes.sizeof(INPUT))

    def _press_vk(self, code: int) -> None:
        self.user32.keybd_event(code, 0, 0, 0)
        self.user32.keybd_event(code, 0, 2, 0)

    # ── Clipboard ────────────────────────────────────────────────────

    def _clipboard_get(self) -> str:
        try:
            import win32clipboard
            win32clipboard.OpenClipboard()
            try:
                return str(win32clipboard.GetClipboardData(
                    win32clipboard.CF_UNICODETEXT
                ) or "")
            finally:
                win32clipboard.CloseClipboard()
        except Exception:
            pass
        # Fallback without pywin32
        if not self.user32.OpenClipboard(None):
            return ""
        try:
            if not self.user32.IsClipboardFormatAvailable(13):  # CF_UNICODETEXT
                return ""
            handle = self.user32.GetClipboardData(13)
            if not handle:
                return ""
            # GMEM_MOVEABLE handles are not direct pointers — lock first.
            kernel32 = ctypes.windll.kernel32
            kernel32.GlobalLock.restype = ctypes.c_void_p
            kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
            kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
            locked = kernel32.GlobalLock(handle)
            if not locked:
                return ""
            try:
                return ctypes.wstring_at(locked) or ""
            finally:
                kernel32.GlobalUnlock(handle)
        finally:
            self.user32.CloseClipboard()

    def _clipboard_set(self, text: str) -> bool:
        try:
            import win32clipboard
            win32clipboard.OpenClipboard()
            try:
                win32clipboard.EmptyClipboard()
                win32clipboard.SetClipboardText(
                    text, win32clipboard.CF_UNICODETEXT
                )
                return True
            finally:
                win32clipboard.CloseClipboard()
        except Exception:
            pass
        # Fallback without pywin32 (64-bit-safe handle types)
        if not self.user32.OpenClipboard(None):
            return False
        try:
            self.user32.EmptyClipboard()
            kernel32 = ctypes.windll.kernel32
            kernel32.GlobalAlloc.restype = ctypes.c_void_p
            kernel32.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
            kernel32.GlobalLock.restype = ctypes.c_void_p
            kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
            kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
            buffer = ctypes.create_unicode_buffer(text)
            handle = kernel32.GlobalAlloc(0x0042, ctypes.sizeof(buffer))
            if not handle:
                return False
            dest = kernel32.GlobalLock(handle)
            if not dest:
                return False
            try:
                ctypes.memmove(dest, buffer, ctypes.sizeof(buffer))
            finally:
                kernel32.GlobalUnlock(handle)
            self.user32.SetClipboardData(13, handle)
            return True
        finally:
            self.user32.CloseClipboard()

    # ── Window capture ───────────────────────────────────────────────

    def _capture_window(self, hwnd: int):
        """PrintWindow capture — works even for partially occluded windows."""
        try:
            from PIL import Image
        except ImportError:
            return None
        rect = wt.RECT()
        self.user32.GetWindowRect(hwnd, ctypes.byref(rect))
        width = rect.right - rect.left
        height = rect.bottom - rect.top
        if width <= 0 or height <= 0:
            return None
        hwnd_dc = self.user32.GetWindowDC(hwnd)
        if not hwnd_dc:
            return None
        try:
            compat_dc = ctypes.windll.gdi32.CreateCompatibleDC(hwnd_dc)
            if not compat_dc:
                return None
            try:
                bitmap = ctypes.windll.gdi32.CreateCompatibleBitmap(hwnd_dc, width, height)
                if not bitmap:
                    return None
                try:
                    ctypes.windll.gdi32.SelectObject(compat_dc, bitmap)
                    self.user32.PrintWindow(hwnd, compat_dc, 0)

                    class BMPINFO(ctypes.Structure):
                        _fields_ = [
                            ("biSize", wt.DWORD), ("biWidth", wt.LONG), ("biHeight", wt.LONG),
                            ("biPlanes", wt.WORD), ("biBitCount", wt.WORD),
                            ("biCompression", wt.DWORD), ("biSizeImage", wt.DWORD),
                            ("biXPelsPerMeter", wt.LONG), ("biYPelsPerMeter", wt.LONG),
                            ("biClrUsed", wt.DWORD), ("biClrImportant", wt.DWORD),
                        ]
                    info = BMPINFO()
                    info.biSize = ctypes.sizeof(BMPINFO)
                    info.biWidth = width
                    info.biHeight = -height  # top-down rows
                    info.biPlanes = 1
                    info.biBitCount = 32
                    info.biCompression = 0
                    buf = ctypes.create_string_buffer(width * height * 4)
                    ctypes.windll.gdi32.GetDIBits(compat_dc, bitmap, 0, height, buf, ctypes.byref(info), 0)
                    return Image.frombuffer("RGBA", (width, height), buf, "raw", "BGRA", 0, 1).convert("RGB")
                finally:
                    ctypes.windll.gdi32.DeleteObject(bitmap)
            finally:
                ctypes.windll.gdi32.DeleteDC(compat_dc)
        finally:
            self.user32.ReleaseDC(hwnd, hwnd_dc)

    # ── Blender ──────────────────────────────────────────────────────

    def _find_blender(self) -> Optional[str]:
        for folder in os.environ.get("PATH", "").split(os.pathsep):
            if folder and Path(folder, "blender.exe").is_file():
                return str(Path(folder, "blender.exe"))
        matches = sorted(glob.glob(r"C:\Program Files\Blender Foundation\Blender*\blender.exe"))
        if matches:
            return matches[-1]  # newest version
        return None

    def _run_blender_script(self, inputs: Dict[str, Any]) -> Dict:
        blender = self._find_blender()
        if not blender:
            return {"success": False, "error": "blender.exe not found on PATH or in C:\\Program Files\\Blender Foundation\\."}
        code = str(inputs.get("code", ""))
        script_path = str(inputs.get("script_path", "")).strip()
        if code and not script_path:
            tmp = Path(tempfile.mkdtemp(prefix="talven_blender_")) / "talven_script.py"
            tmp.write_text(code, encoding="utf-8")
            script_path = str(tmp)
        if not script_path or not Path(script_path).is_file():
            return {"success": False, "error": "Provide script_path (a .py file) or code (Python source text)."}
        background = bool(inputs.get("background", True))
        timeout = int(inputs.get("timeout", 900))
        command = [blender]
        if background:
            command.append("--background")
        command += ["--python", script_path]
        try:
            proc = subprocess.run(
                command,
                capture_output=True,
                text=True,
                timeout=timeout,
                creationflags=subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0,
            )
            return {
                "success": proc.returncode == 0,
                "returncode": proc.returncode,
                "stdout": proc.stdout[-4000:],
                "stderr": proc.stderr[-4000:],
                "script": script_path,
                "mode": "background" if background else "foreground",
            }
        except subprocess.TimeoutExpired:
            return {"success": False, "error": f"Blender script timed out after {timeout}s."}
        except OSError as exc:
            return {"success": False, "error": str(exc)}

    # ── Browser (Chrome DevTools Protocol) ───────────────────────────

    @staticmethod
    def _find_browser(browser: str) -> Optional[str]:
        names = {
            "chrome": ("chrome.exe", [r"C:\Program Files\Google\Chrome\Application\chrome.exe",
                                      r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"]),
            "edge": ("msedge.exe", [r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
                                    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"]),
            "chromium": ("chromium.exe", [r"C:\Program Files\Chromium\Application\chrome.exe"]),
        }
        key = browser.strip().lower()
        if key not in names:
            key = "chrome"
        exe_name, paths = names[key]
        for path in paths:
            if Path(path).is_file():
                return path
        try:
            import winreg
            with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE,
                rf"Software\Microsoft\Windows\CurrentVersion\App Paths\{exe_name}",
            ) as reg_key:
                value, _ = winreg.QueryValueEx(reg_key, None)
                if value and Path(value).is_file():
                    return value
        except Exception:
            pass
        return None

    def _cdp_launch(self, browser: str, url: str, port: int) -> Dict:
        exe = self._find_browser(browser)
        if not exe:
            return {"success": False, "error": f"{browser} executable not found. Install it or pass a browser the operator can locate."}
        user_data = tempfile.mkdtemp(prefix="talven_cdp_")
        command = [
            exe,
            f"--remote-debugging-port={port}",
            "--no-first-run",
            "--no-default-browser-check",
            f"--user-data-dir={user_data}",
            "about:blank",
        ]
        if url:
            command.append(url)
        try:
            proc = subprocess.Popen(
                command,
                creationflags=subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0,
            )
        except OSError as exc:
            return {"success": False, "error": str(exc)}
        base = f"http://127.0.0.1:{port}"
        deadline = time.time() + 20
        while time.time() < deadline:
            try:
                response = requests.get(f"{base}/json/version", timeout=2)
                if response.ok:
                    record = {
                        "pid": proc.pid,
                        "kind": "browser",
                        "name": os.path.basename(exe),
                        "executable": exe,
                        "metadata": {"profile_dir": user_data},
                    }
                    try:
                        from src.core.lifecycle import get_lifecycle
                        get_lifecycle().register_process(
                            proc.pid, kind="browser", executable=exe,
                            name=os.path.basename(exe), popen=proc,
                            metadata={"profile_dir": user_data},
                        )
                    except Exception:
                        pass
                    _ACTIVE_BROWSER_SESSIONS.append(record)
                    self._browser = {"port": port, "cdp": _CDP(port), "user_data_dir": user_data,
                                     "process": proc, "pid": proc.pid,
                                     "executable": exe, "name": os.path.basename(exe)}
                    self._prune_stale_profiles()
                    return {"success": True, "port": port, "message": f"{browser} launched with DevTools on port {port}."}
            except requests.RequestException:
                time.sleep(0.4)
        # Launch failed: do not leak the profile dir (or a stray browser).
        try:
            if proc.poll() is None:
                proc.kill()
        except Exception:
            pass
        try:
            import shutil as _shutil
            _shutil.rmtree(user_data, ignore_errors=True)
        except Exception:
            pass
        return {"success": False, "error": f"{browser} did not open a DevTools port on {port}."}

    def close_browser(self) -> Dict[str, Any]:
        """Close the browser session this operator launched (exact PID)."""
        info = self._browser or {}
        self._browser = {}
        pid = int(info.get("pid") or 0)
        if pid <= 0:
            return {"success": True, "closed": False}
        try:
            from src.core.lifecycle import get_lifecycle
            from src.core.lifecycle import LifecycleManager
            record = {
                "pid": pid, "kind": "browser", "name": info.get("name", "browser"),
                "executable": info.get("executable", ""),
                "metadata": {"profile_dir": info.get("user_data_dir", "")},
            }
            outcome = get_lifecycle().stop_process(record, grace=1.0)
            for active in list(_ACTIVE_BROWSER_SESSIONS):
                if int(active.get("pid") or 0) == pid:
                    _forget_browser_session(active)
            profile = str(info.get("user_data_dir") or "")
            if profile:
                import shutil as _shutil
                if "talven_cdp_" in Path(profile).name:
                    _shutil.rmtree(profile, ignore_errors=True)
            return {"success": bool(outcome.get("ok")), "result": outcome}
        except Exception as exc:
            return {"success": False, "error": str(exc)}

    @staticmethod
    def _prune_stale_profiles() -> None:
        """Remove talven_cdp_* profile dirs older than 24h so repeated
        launches do not accumulate temp profiles forever."""
        try:
            import shutil as _shutil
            tmp = Path(tempfile.gettempdir())
            cutoff = time.time() - 24 * 3600
            for entry in tmp.glob("talven_cdp_*"):
                try:
                    if entry.is_dir() and entry.stat().st_mtime < cutoff:
                        _shutil.rmtree(entry, ignore_errors=True)
                except Exception:
                    pass
        except Exception:
            pass

    def _cdp(self) -> Optional["_CDP"]:
        state = self._browser.get("cdp")
        if state is None:
            return None
        if not state.connected:
            try:
                state.connect()
            except Exception:
                return None
        return state

    # ── Execution dispatch ───────────────────────────────────────────

    def execute(self, project_id, inputs: Dict[str, Any], project_path=None) -> Dict:
        issue = self._available()
        if issue:
            return {"success": False, "error": issue}
        action = str(inputs.get("action", ""))
        if action not in self.VALID_ACTIONS:
            return {"success": False, "error": f"Unknown desktop action: {action}"}

        # ── Discovery & launch ──
        if action == "list_windows":
            windows = self._windows()  # single enumeration
            return {"success": True, "windows": windows, "count": len(windows)}
        if action == "list_apps":
            apps = self._installed_apps(str(inputs.get("query", "")))
            return {"success": True, "apps": apps, "count": len(apps)}
        if action == "window_info":
            target, error = self._require_target(str(inputs.get("window_title", "")))
            if error:
                return error
            return {"success": True, "window": target}
        if action == "launch":
            raw = str(inputs.get("app_path", "")).strip()
            name = str(inputs.get("app_name", "")).strip()
            if raw:
                path = Path(raw)
                if path.suffix.lower() not in {".exe", ".lnk", ".bat", ".cmd", ".url"} or not path.is_file():
                    return {"success": False, "error": "Launch requires an existing .exe/.lnk/.bat path."}
                if self._blocked(path.name):
                    return {"success": False, "error": "Talven will not automate terminal or security applications."}
                try:
                    os.startfile(str(path))
                    return {"success": True, "message": f"Launched {path.name}."}
                except OSError as exc:
                    return {"success": False, "error": str(exc)}
            if name:
                app = self._find_app(name)
                if not app:
                    return {"success": False, "error": f"No installed app matches '{name}'. Call list_apps with a query first."}
                if self._blocked(app["name"]):
                    return {"success": False, "error": "Talven will not automate terminal or security applications."}
                try:
                    os.startfile(app["path"])
                    return {"success": True, "message": f"Launched {app['name']}.", "app": app}
                except OSError as exc:
                    return {"success": False, "error": str(exc)}
            return {"success": False, "error": "Launch needs app_name (search installed apps) or app_path (exact file)."}

        # ── Blender ──
        if action == "find_blender":
            blender = self._find_blender()
            return {"success": bool(blender), "path": blender or ""}
        if action == "run_blender_script":
            return self._run_blender_script(inputs)

        # ── Browser (CDP) ──
        if action == "browser_launch":
            return self._cdp_launch(
                str(inputs.get("browser", "chrome")),
                str(inputs.get("url", "")),
                int(inputs.get("port", 9222)),
            )
        if action == "browser_close":
            return self.close_browser()
        if action.startswith("browser_"):
            cdp = self._cdp()
            if cdp is None:
                return {"success": False, "error": "No controlled browser session. Call browser_launch first."}
            if action == "browser_navigate":
                return {"success": True, "result": cdp.navigate(str(inputs.get("url", "")))}
            if action == "browser_title":
                return {"success": True, "title": cdp.evaluate("document.title")}
            if action == "browser_evaluate":
                try:
                    return {"success": True, "result": cdp.evaluate(str(inputs.get("expression", "")))}
                except Exception as exc:
                    return {"success": False, "error": str(exc)}
            if action == "browser_click":
                selector = str(inputs.get("selector", ""))
                if not selector:
                    return {"success": False, "error": "browser_click needs a CSS selector."}
                return {"success": True, "result": cdp.click(selector)}
            if action == "browser_type":
                selector = str(inputs.get("selector", ""))
                if not selector:
                    return {"success": False, "error": "browser_type needs a CSS selector."}
                return {"success": True, "result": cdp.type_text(selector, str(inputs.get("text", "")))}
            if action == "browser_screenshot":
                return {"success": True, "image": cdp.screenshot()}
            if action == "browser_back":
                return {"success": True, "result": cdp.send("Page.goBack")}
            if action == "browser_forward":
                return {"success": True, "result": cdp.send("Page.goForward")}
            if action == "browser_reload":
                return {"success": True, "result": cdp.send("Page.reload")}
            if action == "browser_tabs":
                return {"success": True, "tabs": cdp.tabs()}
            if action == "browser_close_tab":
                return {"success": True, "result": cdp.close_tab(str(inputs.get("target_id", "")))}
            return {"success": False, "error": f"Unknown browser action: {action}"}

        # ── Utilities that need no window target ──
        if action == "clipboard_get":
            return {"success": True, "text": self._clipboard_get()}
        if action == "clipboard_set":
            ok = self._clipboard_set(str(inputs.get("text", "")))
            return {"success": ok, "error": "" if ok else "Could not open the clipboard."}
        if action == "wait":
            seconds = float(inputs.get("seconds", 0))
            wait_title = str(inputs.get("window_title", ""))
            if wait_title:
                target, error = self._require_target(wait_title)
                if error:
                    # Waiting for a window that does not exist yet is
                    # normal — poll for it instead of failing.
                    deadline = time.time() + min(seconds or 30, 120)
                    while time.time() < deadline:
                        if self._target(wait_title):
                            return {"success": True, "appeared": True}
                        time.sleep(0.5)
                    return {"success": False, "error": f"Window matching '{wait_title}' did not appear."}
                return {"success": True, "appeared": True, "window": target}
            time.sleep(min(max(seconds, 0), 120))
            return {"success": True, "waited": seconds}

        # ── Window-targeted actions below need a foreground window ──
        title = str(inputs.get("window_title", ""))
        if not title.strip() and action == "screenshot":
            # No title given: capture whatever the user is looking at.
            target = self._foreground()
            if target is None:
                return {"success": False, "error": "No foreground window found."}
            if self._blocked(target["title"]):
                return {"success": False, "error": "Talven will not capture terminal, credential, or security windows."}
            error = None
        else:
            target, error = self._require_target(title)
        if error:
            return error
        if action == "focus":
            return {"success": self._activate(target), "window": target}
        if action == "maximize":
            self.user32.ShowWindow(target["handle"], self.SW_MAXIMIZE)
            return {"success": True, "window": target}
        if action == "minimize":
            self.user32.ShowWindow(target["handle"], self.SW_MINIMIZE)
            return {"success": True, "window": target}
        if action == "restore":
            self.user32.ShowWindow(target["handle"], self.SW_RESTORE)
            return {"success": True, "window": target}
        if action == "close_window":
            self.user32.PostMessage(target["handle"], 0x0010, 0, 0)  # WM_CLOSE
            return {"success": True, "window": target}
        if action == "move_window":
            x, y = int(inputs.get("x", 0)), int(inputs.get("y", 0))
            self.user32.MoveWindow(target["handle"], x, y,
                                   target["bounds"]["right"] - target["bounds"]["left"],
                                   target["bounds"]["bottom"] - target["bounds"]["top"], True)
            return {"success": True, "window": target}
        if action == "resize_window":
            w, h = int(inputs.get("width", 800)), int(inputs.get("height", 600))
            self.user32.MoveWindow(target["handle"], target["bounds"]["left"], target["bounds"]["top"], w, h, True)
            return {"success": True, "window": target}
        if not self._activate(target):
            return {"success": False, "error": "Could not bring the selected window to the foreground."}
        if action in {"click", "double_click"}:
            x, y = int(inputs.get("x", -1)), int(inputs.get("y", -1))
            if x < 0 or y < 0:
                return {"success": False, "error": "Click needs non-negative screen x and y coordinates."}
            self._click(x, y, action == "double_click")
            return {"success": True, "window": target, "message": f"{'Double-clicked' if action == 'double_click' else 'Clicked'} ({x}, {y})."}
        if action == "drag":
            start_x, start_y = int(inputs.get("start_x", -1)), int(inputs.get("start_y", -1))
            end_x, end_y = int(inputs.get("end_x", -1)), int(inputs.get("end_y", -1))
            if min(start_x, start_y, end_x, end_y) < 0:
                return {"success": False, "error": "Drag needs non-negative start_x, start_y, end_x, and end_y coordinates."}
            self.user32.SetCursorPos(start_x, start_y)
            self.user32.mouse_event(0x0002, 0, 0, 0, 0)
            time.sleep(min(max(float(inputs.get("duration", 0.25)), 0.05), 2.0))
            self.user32.SetCursorPos(end_x, end_y)
            self.user32.mouse_event(0x0004, 0, 0, 0, 0)
            return {"success": True, "window": target, "message": f"Dragged from ({start_x}, {start_y}) to ({end_x}, {end_y})."}
        if action == "scroll":
            amount = int(inputs.get("amount", 0))
            if not amount or abs(amount) > 20:
                return {"success": False, "error": "Scroll needs a non-zero amount from -20 to 20."}
            self.user32.mouse_event(0x0800, 0, 0, amount * 120, 0)
            return {"success": True, "window": target, "message": f"Scrolled {amount} step(s)."}
        if action == "type_text":
            text = str(inputs.get("text", ""))
            if not text or len(text) > 10_000:
                return {"success": False, "error": "Type a non-empty text value up to 10,000 characters."}
            self._unicode_type(text)
            return {"success": True, "window": target, "characters": len(text)}
        if action == "press_key":
            key = str(inputs.get("key", "")).lower()
            code = self.KEY_CODES.get(key)
            if code is None:
                return {"success": False, "error": "Unknown key. Use a letter, digit, F1-F12, enter, tab, escape, space, arrows, delete, backspace, home, end, pageup, pagedown, insert."}
            self._press_vk(code)
            return {"success": True, "window": target, "key": key}
        if action == "hotkey":
            keys = [part.strip().lower() for part in str(inputs.get("keys", "")).split("+") if part.strip()]
            modifiers = {"ctrl": 0x11, "shift": 0x10, "alt": 0x12, "win": 0x5B}
            key_names = [key for key in keys if key not in modifiers]
            if not keys or len(key_names) != 1 or any(key not in modifiers and key not in self.KEY_CODES for key in keys):
                return {"success": False, "error": "Hotkey must use ctrl, shift, alt, win and one allowed key (for example ctrl+s, alt+f4, ctrl+shift+t)."}
            pressed = [modifiers[key] for key in keys if key in modifiers]
            code = self.KEY_CODES[key_names[0]]
            for item in pressed:
                self.user32.keybd_event(item, 0, 0, 0)
            self.user32.keybd_event(code, 0, 0, 0)
            self.user32.keybd_event(code, 0, 2, 0)
            for item in reversed(pressed):
                self.user32.keybd_event(item, 0, 2, 0)
            return {"success": True, "window": target, "keys": "+".join(keys)}
        # screenshot (last: default action)
        try:
            image = self._capture_window(target["handle"])
            data_dir = Path(__file__).resolve().parents[2] / "data" / "desktop_captures"
            data_dir.mkdir(parents=True, exist_ok=True)
            fallback_fullscreen = False
            if image is None:
                from PIL import ImageGrab
                image = ImageGrab.grab()
                fallback_fullscreen = True
            path = data_dir / f"capture_{int(time.time() * 1000)}.png"
            image.save(path)
            result: Dict[str, Any] = {"success": True, "window": target, "path": str(path)}
            if fallback_fullscreen:
                result["note"] = ("Per-window capture failed; this is a "
                                  "fullscreen fallback, not the window.")
            return result
        except Exception as exc:
            return {"success": False, "error": f"Screenshot failed: {exc}"}


class _CDP:
    """Minimal Chrome DevTools Protocol client over WebSocket."""

    def __init__(self, port: int):
        self.port = int(port)
        self.base = f"http://127.0.0.1:{self.port}"
        self.ws = None
        self._id = 0

    @property
    def connected(self) -> bool:
        return self.ws is not None

    def _http(self, path: str) -> Any:
        response = requests.get(f"{self.base}{path}", timeout=5)
        response.raise_for_status()
        return response.json()

    def connect(self) -> None:
        import websocket
        targets = self._http("/json/list")
        page = next((t for t in targets if t.get("type") == "page"), None)
        if page is None:
            raise RuntimeError("No browser page target found")
        self.ws = websocket.create_connection(page["webSocketDebuggerUrl"], timeout=15)

    def send(self, method: str, params: Optional[Dict] = None) -> Any:
        if self.ws is None:
            self.connect()
        self._id += 1
        self.ws.send(json.dumps({"id": self._id, "method": method, "params": params or {}}))
        while True:
            event = json.loads(self.ws.recv())
            if event.get("id") == self._id:
                if "error" in event:
                    raise RuntimeError(str(event["error"].get("message", "CDP error")))
                return event.get("result", {})

    def tabs(self) -> List[Dict]:
        return self._http("/json/list")

    def navigate(self, url: str) -> Any:
        self.send("Page.enable")
        return self.send("Page.navigate", {"url": url})

    def evaluate(self, expression: str) -> Any:
        result = self.send(
            "Runtime.evaluate",
            {"expression": expression, "returnByValue": True},
        )
        if result.get("exceptionDetails"):
            raise RuntimeError(str(result["exceptionDetails"])[:500])
        return result.get("result", {}).get("value")

    def click(self, selector: str) -> str:
        js = (
            "(() => { const el = document.querySelector(" + json.dumps(selector) + ");"
            " if (!el) return 'NOT_FOUND'; el.scrollIntoView({block:'center'});"
            " el.click(); return 'OK'; })()"
        )
        return str(self.evaluate(js))

    def type_text(self, selector: str, text: str) -> str:
        js = (
            "(() => { const el = document.querySelector(" + json.dumps(selector) + ");"
            " if (!el) return 'NOT_FOUND'; el.focus();"
            " if (el.tagName === 'INPUT' || el.tagName === 'TEXTAREA') {"
            "   el.value = " + json.dumps(text) + ";"
            " } else { el.textContent = " + json.dumps(text) + "; }"
            " el.dispatchEvent(new Event('input', {bubbles: true}));"
            " el.dispatchEvent(new Event('change', {bubbles: true}));"
            " return 'OK'; })()"
        )
        return str(self.evaluate(js))

    def screenshot(self) -> str:
        result = self.send("Page.captureScreenshot", {"format": "png"})
        return result.get("data", "")

    def close_tab(self, target_id: str) -> Any:
        if target_id:
            return self.send("Target.closeTarget", {"targetId": target_id})
        return self.send("Page.close")
