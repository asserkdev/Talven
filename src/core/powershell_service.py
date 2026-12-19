"""Managed Windows PowerShell sessions, bounded commands and background jobs (Section 20.8).

Capabilities:
* A persistent PowerShell session per name (variables, functions, cwd persist).
* Bounded one-off commands and background jobs with streamed stdout/stderr.
* Truthful records: exit code, timestamps, duration, cwd, cancellation status.
* Retained-output cap + a redacted full log file for download / open.
* Process-tree ownership: cancellation only terminates processes created by
  that Talven command/job (never unrelated processes, never system PIDs).
* Risk classification: ordinary development/diagnostic commands run in Build,
  while destructive / privileged / credential / network / system changes need
  explicit user confirmation.  UAC is never bypassed or silently elevated.
"""
from __future__ import annotations

import base64
import codecs
import ctypes
import datetime as _dt
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple


DEFAULT_TIMEOUT_SECONDS = 120
DEFAULT_BACKGROUND_TIMEOUT_SECONDS = 3600
DEFAULT_OUTPUT_CAP = 65_536
MAX_OUTPUT_CAP = 2_000_000
MAX_RETAINED_JOBS = 60

_SECRET_ENV_HINTS = (
    "password", "passwd", "pwd", "secret", "token", "api_key", "apikey",
    "access_key", "private_key", "credential", "auth",
)

_SECRET_PATTERNS: Tuple[Tuple[re.Pattern, str], ...] = (
    (re.compile(r"(?i)(-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----).*?(-----END [A-Z0-9 ]*PRIVATE KEY-----)", re.S),
     r"\1 [REDACTED PRIVATE KEY] \2"),
    (re.compile(r"(?i)\b(authorization\s*[:=]\s*bearer)\s+[A-Za-z0-9._~+/=-]+"), r"\1 [REDACTED]"),
    (re.compile(r"(?i)\b(bearer)\s+[A-Za-z0-9._~+/=-]{12,}"), r"\1 [REDACTED]"),
    (re.compile(
        r"(?i)\b(password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key|client[_-]?secret)\b"
        r"(\s*[:=]\s*)(\"[^\"]*\"|'[^']*'|[^\s,;]+)"),
     r"\1\2[REDACTED]"),
    (re.compile(r"(?i)\b(gh[pousr]_[A-Za-z0-9]{20,}|sk-[A-Za-z0-9_-]{16,}|eyJ[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+)"),
     "[REDACTED TOKEN]"),
)


def _now_dt() -> _dt.datetime:
    return _dt.datetime.now().astimezone()


def _now_iso() -> str:
    return _now_dt().isoformat(timespec="seconds")


def _no_window_flags() -> int:
    return int(getattr(subprocess, "CREATE_NO_WINDOW", 0) or 0)


def is_admin() -> bool:
    """True only when the current Windows process token is elevated."""
    if sys.platform != "win32":
        return False
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def powershell_executable() -> str:
    return shutil.which("powershell") or shutil.which("pwsh") or "powershell.exe"


def redact_secrets(text: Any, env: Optional[Dict[str, str]] = None) -> str:
    """Redact password/token-like values and secret environment values."""
    value = str(text or "")
    if not value:
        return value
    for pattern, replacement in _SECRET_PATTERNS:
        value = pattern.sub(replacement, value)
    env_map = env if isinstance(env, dict) else os.environ
    for key, raw in env_map.items():
        key_low = str(key).casefold()
        if not any(hint in key_low for hint in _SECRET_ENV_HINTS):
            continue
        secret = str(raw or "")
        if len(secret) >= 6:
            value = value.replace(secret, "[REDACTED]")
    return value


# ---------------------------------------------------------------------------
# Command risk classification
# ---------------------------------------------------------------------------

def _ps_literal(value: str) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def _target_tokens(command: str) -> List[str]:
    """Extract plausible path targets from a delete command (best effort)."""
    tokens = re.findall(r'(?:"([^"]+)"|\'([^\']+)\'|([^\s;|&]+))', command)
    flat = [next((part for part in group if part), "") for group in tokens]
    targets: List[str] = []
    skip_next = False
    cmdlets = {"remove-item", "ri", "rm", "del", "erase", "rd", "rmdir", "remove-itemproperty"}
    for index, token in enumerate(flat):
        if skip_next:
            skip_next = False
            continue
        low = token.casefold()
        if low in cmdlets:
            continue
        if low in {"-path", "-literalpath", "-lp", "-pspath"}:
            skip_next = False
            if index + 1 < len(flat):
                targets.append(flat[index + 1])
            continue
        if token.startswith("-"):
            continue
        if any(op in token for op in ("=", "(", ")", "$", "{", "}")):
            continue
        if index > 0 and flat[index - 1].casefold() in {"-include", "-exclude", "-filter", "-credential"}:
            continue
        if re.match(r"^[A-Za-z]?:?[\\/]", token) or token.startswith((".", "~")) or "/" in token or "\\" in token:
            targets.append(token)
    return targets


def _normalise_target(target: str, cwd: Optional[str], home: Optional[Path]) -> Optional[Path]:
    try:
        raw = os.path.expandvars(os.path.expanduser(str(target).strip().strip('"\'')))
        path = Path(raw)
        if not path.is_absolute():
            path = Path(cwd or os.getcwd()) / path
        return path.resolve()
    except Exception:
        return None


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except Exception:
        return False


def classify_command(
    command: str,
    *,
    cwd: Optional[str] = None,
    workspace: Optional[str] = None,
) -> Dict[str, Any]:
    """Classify a PowerShell command's practical risk.

    Returns a dict with ``risk`` (category), ``requires_confirmation``,
    ``requires_admin``, ``reason`` and ``matches``.  The rules are deliberately
    conservative for irreversible, security, credential, network, driver and
    system-service changes while leaving ordinary development/diagnostic
    commands unrestricted.
    """
    text = str(command or "")
    low = text.casefold()
    matches: List[str] = []
    categories: List[str] = []

    def hit(category: str, pattern: str, flags: int = re.IGNORECASE) -> None:
        if re.search(pattern, text, flags):
            categories.append(category)
            if pattern not in matches:
                matches.append(pattern)

    # Credential / secret access.
    hit("credential", r"\bcmdkey\b")
    hit("credential", r"\bvaultcmd\b")
    hit("credential", r"\bget-storedcredential\b")
    hit("credential", r"\bmimikatz\b")
    hit("credential", r"\bsecretsdump\b")
    hit("credential", r"\bconvertfrom-securestring\b")
    hit("credential", r"\bkey\s*=\s*clear\b")
    hit("credential", r"\bnetsh\s+wlan\s+show\s+profile\b[^\n]*\bkey\b")
    hit("credential", r"\breg\s+query\b[^\n]*\b(winlogon|lsa|secrets)\b")
    hit("credential", r"\bget-credential\b")

    # Destructive disk / partition / boot / backup destruction.
    hit("destructive", r"\bformat-volume\b")
    hit("destructive", r"\bformat(\.com)?\s+[a-z]:")
    hit("destructive", r"\bclear-disk\b")
    hit("destructive", r"\binitialize-disk\b")
    hit("destructive", r"\bremove-partition\b")
    hit("destructive", r"\bdiskpart\b")
    hit("destructive", r"\bbcdedit\b")
    hit("destructive", r"\bvssadmin\s+delete\b")
    hit("destructive", r"\bwbadmin\s+delete\b")
    hit("destructive", r"\bcipher\s+/w\b")

    # Recursive / forced deletes: destructive when outside the workspace or
    # when targets cannot be established; ordinary inside the project tree.
    delete_match = re.search(
        r"(?i)\b(remove-item|ri|rm|del|erase|rd|rmdir)\b([^\n;|]*)", text)
    recursive_flag = bool(re.search(r"(?i)(\s-recurse\b|\s-r\b|\s/recursive\b|\s-[a-z]*r[a-z]*\b)", text))
    if delete_match:
        segment = delete_match.group(0)
        positional = segment
        targets = _target_tokens(positional)
        workspace_path = Path(workspace or cwd or os.getcwd()).resolve()
        home = Path.home()
        destructive = False
        unknown = False
        for target in targets:
            resolved = _normalise_target(target, cwd, home)
            if resolved is None:
                unknown = True
                continue
            if resolved == workspace_path or resolved == home or resolved == resolved.anchor:
                destructive = True
            elif resolved == resolved.parent:
                destructive = True
            elif not _is_within(resolved, workspace_path):
                destructive = True
        if not targets:
            unknown = True
        if recursive_flag:
            if destructive or unknown:
                hit("destructive", r"(?i)\b(remove-item|ri|rm|del|erase|rd|rmdir)\b")
            elif delete_match:
                if "workspace recursive delete" not in matches:
                    matches.append("workspace recursive delete")
        elif destructive:
            hit("destructive", r"(?i)\b(remove-item|ri|rm|del|erase|rd|rmdir)\b")

    # Windows security / account / system service changes.
    hit("security_system", r"\bset-mppreference\b")
    hit("security_system", r"\badd-mppreference\b")
    hit("security_system", r"\bdisable-[\w-]*defender\b")
    hit("security_system", r"\bset-executionpolicy\b")
    hit("security_system", r"\bnetsh\s+advfirewall\b")
    hit("security_system", r"\b(new|set|remove|disable|enable)-netfirewall(rule|profile)\b")
    hit("security_system", r"\b(new|set|remove|add|disable|enable)-localuser\b")
    hit("security_system", r"\b(add|remove)-localgroupmember\b")
    hit("security_system", r"\bnet\s+user\b[^\n]*\/(add|delete|active|password)"
        r"|\bnet\s+localgroup\b[^\n]*\/(add|delete)")
    hit("security_system", r"\b(sc(\.exe)?|set-service|stop-service|start-service|restart-service|new-service|suspend-service|remove-service)\b")
    hit("security_system", r"\bschtasks(\.exe)?\s+\/(create|change|delete|run)\b")
    hit("security_system", r"\breg(\.exe)?\s+(add|delete|import|load)\b[^\n]*\bhklm\b")
    hit("security_system", r"\bset-itemproperty\b[^\n]*\bhklm\b")
    hit("security_system", r"\btakeown\b")
    hit("security_system", r"\bicacls\b[^\n]*\/(grant|deny|reset|setowner|remove)\b")
    hit("security_system", r"\bpnputil\b[^\n]*\/(add-driver|delete-driver|remove-device|restart-device)\b")
    hit("security_system", r"\b(dism(\.exe)?)\b[^\n]*\/(add-driver|remove-driver|add-provisioningpackage|disable-feature|remove-package)\b")
    hit("security_system", r"\binstalldriver\b|\binstall-module\b.*\b-allusers\b|\badd-windowscapability\b")
    hit("security_system", r"\b(restart-computer|stop-computer|shutdown(\.exe)?)\b")
    hit("security_system", r"\bchkdsk\b[^\n]*\/f\b")
    hit("security_system", r"\b(unregister|register)-scheduledtask\b")
    # Downloading and immediately executing remote script content.
    hit("security_system", r"\b(iwr|irm|invoke-webrequest|invoke-restmethod|downloadstring|curl|wget)\b[^\n|]*\|\s*(iex|invoke-expression)\b")
    hit("security_system", r"\b(iex|invoke-expression)\b[^\n]*\b(downloadstring|invoke-webrequest|iwr|irm|invoke-restmethod)\b")

    # Network configuration changes.
    hit("network_change", r"\b(enable|disable|set|restart)-netadapter\b")
    hit("network_change", r"\bset-dnsclientserveraddress\b")
    hit("network_change", r"\bnetsh\s+(interface|wlan\s+(connect|disconnect|set)|winhttp)\b")
    hit("network_change", r"\bipconfig\s+\/(release|renew|flushdns|registerdns)\b")
    hit("network_change", r"\b(new|remove|set)-netroute\b")
    hit("network_change", r"\broute(\.exe)?\s+(add|delete|change)\b")
    hit("network_change", r"\bset-netipinterface\b|\bset-netipaddress\b|\bnew-netipaddress\b")
    hit("network_change", r"\bset-netconnectionprofile\b")
    hit("network_change", r"\bset-itemproperty\b[^\n]*internet settings\b")
    hit("network_change", r"\bnetsh\s+wlan\s+set\b")

    # Software installs: project-scoped package managers are ordinary in a
    # trusted Build workflow; system package managers need confirmation.
    project_install = bool(re.search(
        r"(?i)\b(pip|pip3|python\s+-m\s+pip|uv\s+pip|npm|pnpm|yarn|cargo|dotnet)\b"
        r"[^\n;|]*\b(install|add|ci|restore|build|fetch)\b", text))
    hit("install_system", r"\bwinget(\.exe)?\s+(install|uninstall|upgrade|import)\b")
    hit("install_system", r"\bchoco(\.exe)?\s+(install|uninstall|upgrade)\b")
    hit("install_system", r"\bscoop(\.exe)?\s+(install|uninstall|update)\b")
    hit("install_system", r"\bmsiexec(\.exe)?\b")
    hit("install_system", r"\b(install-package|install-module|add-appxpackage)\b")
    if project_install and not any(cat == "install_system" for cat in categories):
        if "project-scoped package manager" not in matches:
            matches.append("project-scoped package manager")
    if re.search(r"\bwinget\b[^\n]*--scope\s+machine\b", text, re.IGNORECASE):
        if "install_system" not in categories:
            categories.append("install_system")

    # Privilege requirements (never auto-elevated).
    requires_admin = bool(re.search(
        r"(?i)(\bpnputil\b|\bdism(\.exe)?\b|\bsc(\.exe)?\s+(config|delete|create|stop|start)\b"
        r"|\b(set|new|remove|stop|restart)-service\b|\bset-mppreference\b|\badd-mppreference\b"
        r"|\bdisable-[\w-]*defender\b|\bnetsh\s+advfirewall\b|\bset-executionpolicy\b[^\n]*-scope\s+localmachine\b"
        r"|\b(new|set|remove|disable|enable)-netfirewall(rule|profile)\b|\b(enable|disable|set)-netadapter\b"
        r"|\bset-dnsclientserveraddress\b|\b(new|set|remove)-localuser\b|\b(add|remove)-localgroupmember\b"
        r"|\btakeown\b|\bbcdedit\b|\bdiskpart\b|\bformat-volume\b|\bclear-disk\b|\binitialize-disk\b"
        r"|\bremove-partition\b|\bchkdsk\b[^\n]*\/f\b|\breg(\.exe)?\s+(add|delete|import|load)\b[^\n]*\bhklm\b"
        r"|\bset-itemproperty\b[^\n]*\bhklm\b|\bschtasks(\.exe)?\s+\/create\b.*\b\/ru\s+system\b"
        r"|\bshutdown(\.exe)?\b[^\n]*\/(s|r)\b|\b(restart-computer|stop-computer)\b"
        r"|\bwinget\b[^\n]*--scope\s+machine\b|\bmsiexec(\.exe)?\b|\bicacls\b[^\n]*\bhklm\b)", text))

    priority = ("credential", "destructive", "security_system", "network_change", "install_system")
    risk = next((cat for cat in priority if cat in categories), "ordinary")
    requires_confirmation = risk != "ordinary"
    reasons = {
        "credential": "This command accesses credentials or secrets; Talven requires explicit confirmation.",
        "destructive": "This command may delete data or alter disks/boot records irreversibly; explicit confirmation is required.",
        "security_system": "This command changes Windows security, accounts, services, drivers or system settings; explicit confirmation is required.",
        "network_change": "This command changes network configuration; explicit confirmation is required.",
        "install_system": "This command installs, upgrades or removes system software; explicit confirmation is required.",
        "ordinary": "Ordinary development or diagnostic command.",
    }
    if risk == "ordinary" and project_install:
        reasons["ordinary"] = "Project-scoped package operation by a known package manager; allowed within authorized Build work."
    if risk == "ordinary" and "workspace recursive delete" in matches:
        reasons["ordinary"] = "Recursive delete inside the authorized project workspace."
    return {
        "risk": risk,
        "categories": sorted(set(categories)),
        "requires_confirmation": requires_confirmation,
        "requires_admin": requires_admin,
        "reason": reasons[risk],
        "matches": matches,
    }


# ---------------------------------------------------------------------------
# Job / session helpers
# ---------------------------------------------------------------------------

def _terminate_process_tree(proc: subprocess.Popen, tracked: Optional[Iterable[int]] = None,
                            grace: float = 0.6) -> List[int]:
    """Terminate only ``proc`` and its descendants (plus tracked child PIDs)."""
    pids = set()
    own_pid = proc.pid
    pids.add(own_pid)
    try:
        import psutil
        parent = psutil.Process(own_pid)
        for child in parent.children(recursive=True):
            pids.add(child.pid)
    except Exception:
        pass
    for pid in tracked or []:
        try:
            if int(pid) > 0:
                pids.add(int(pid))
        except (TypeError, ValueError):
            continue
    pids.discard(os.getpid())
    # Never try to kill the Windows idle/system PIDs.
    pids -= {0, 4}
    terminated: List[int] = []
    for pid in sorted(pids):
        try:
            import psutil
            candidate = psutil.Process(pid)
            candidate.terminate()
            terminated.append(pid)
        except Exception:
            try:
                subprocess.run(
                    ["taskkill", "/PID", str(pid), "/T", "/F"],
                    capture_output=True, timeout=5, creationflags=_no_window_flags(),
                )
                terminated.append(pid)
            except Exception:
                continue
    deadline = time.time() + grace
    while time.time() < deadline:
        alive = False
        for pid in terminated:
            try:
                import psutil
                if psutil.pid_exists(pid) and psutil.Process(pid).status() != psutil.STATUS_ZOMBIE:
                    alive = True
                    break
            except Exception:
                continue
        if not alive:
            break
        time.sleep(0.05)
    for pid in terminated:
        try:
            import psutil
            candidate = psutil.Process(pid)
            if candidate.is_running():
                candidate.kill()
        except Exception:
            pass
    try:
        if proc.poll() is None:
            proc.kill()
    except Exception:
        pass
    return terminated


class _PersistentSession:
    """One long-lived PowerShell process speaking a sentinel-framed protocol."""

    NONCE = "9f3c2a7b"

    def __init__(self, name: str, process: subprocess.Popen, cwd: str,
                 output_cb: Optional[Callable[[str, str], None]] = None) -> None:
        self.name = name
        self.process = process
        self.cwd = cwd
        self.created_at = _now_iso()
        self._output_cb = output_cb
        self.cond = threading.Condition()
        self.active: Optional[Dict[str, Any]] = None
        self.closed = False
        self.last_used = time.time()
        self._pending_lines: List[str] = []
        threading.Thread(target=self._read_stdout, daemon=True,
                         name=f"talven-ps-out-{name}").start()
        threading.Thread(target=self._read_stderr, daemon=True,
                         name=f"talven-ps-err-{name}").start()

    def _emit(self, stream: str, text: str) -> None:
        if self._output_cb and text:
            try:
                self._output_cb(stream, text)
            except Exception:
                pass

    def _read_stdout(self) -> None:
        stream = self.process.stdout
        prefix = f"__TALVEN_END_{self.NONCE}__"
        try:
            while True:
                raw = stream.readline()
                if not raw:
                    break
                line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
                if line.startswith(prefix):
                    body = line[len(prefix):]
                    parts = body.split("|", 3)
                    with self.cond:
                        active = self.active
                        if active is not None:
                            active["ok"] = str(parts[1]).strip().lower() == "true" if len(parts) > 1 else False
                            try:
                                active["exit_code"] = int(parts[2]) if len(parts) > 2 and parts[2] != "" else None
                            except ValueError:
                                active["exit_code"] = None
                            cwd = ""
                            if len(parts) > 3 and parts[3]:
                                try:
                                    cwd = base64.b64decode(parts[3]).decode("utf-8", errors="replace")
                                except Exception:
                                    cwd = ""
                            active["reported_cwd"] = cwd
                            active["done"] = True
                        self.cond.notify_all()
                    continue
                self._append("stdout", line + "\n")
        except Exception:
            pass
        finally:
            with self.cond:
                self.closed = True
                active = self.active
                if active is not None and not active.get("done"):
                    active["ended"] = True
                    active["ok"] = False
                self.cond.notify_all()

    def _read_stderr(self) -> None:
        stream = self.process.stderr
        try:
            while True:
                raw = stream.readline()
                if not raw:
                    break
                line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
                self._append("stderr", line + "\n")
        except Exception:
            pass

    def _append(self, stream: str, text: str) -> None:
        with self.cond:
            active = self.active
            if active is not None:
                active[stream].append(text)
            else:
                self._pending_lines.append(text)
                self._pending_lines = self._pending_lines[-200:]
        self._emit(stream, text)

    @staticmethod
    def bootstrap_script() -> str:
        return (
            "$ErrorActionPreference = 'Continue'\n"
            "$ProgressPreference = 'SilentlyContinue'\n"
            "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8\n"
            "$OutputEncoding = [System.Text.Encoding]::UTF8\n"
            "while ($true) {\n"
            "    $line = [Console]::In.ReadLine()\n"
            "    if ($null -eq $line) { break }\n"
            "    if ($line.Trim() -eq '') { continue }\n"
            "    $id = ''\n"
            "    try {\n"
            "        $payload = $line | ConvertFrom-Json\n"
            "        $id = [string]$payload.id\n"
            "        $code = [System.Text.Encoding]::UTF8.GetString([Convert]::FromBase64String([string]$payload.code))\n"
            "        $global:LASTEXITCODE = 0\n"
            "        $ok = $true\n"
            "        try { Invoke-Expression $code } catch { $ok = $false; [Console]::Error.WriteLine($_.Exception.Message) }\n"
            "        $exitCode = if ($null -eq $LASTEXITCODE) { 0 } else { [int]$LASTEXITCODE }\n"
            "        if (-not $ok -and $exitCode -eq 0) { $exitCode = 1 }\n"
            "        $cwdB64 = [Convert]::ToBase64String([System.Text.Encoding]::UTF8.GetBytes((Get-Location).Path))\n"
            f"        [Console]::Out.WriteLine('__TALVEN_END_{_PersistentSession.NONCE}__' + $id + '|' + $ok + '|' + $exitCode + '|' + $cwdB64)\n"
            "        [Console]::Out.Flush()\n"
            "    } catch {\n"
            f"        [Console]::Out.WriteLine('__TALVEN_END_{_PersistentSession.NONCE}__' + $id + '|False|1|')\n"
            "        [Console]::Out.Flush()\n"
            "    }\n"
            "}\n"
        )

    def execute(self, command_id: str, command: str, timeout: float,
                cancel_event: Optional[threading.Event]) -> Dict[str, Any]:
        with self.cond:
            if self.closed or self.process.poll() is not None:
                return {"ok": False, "exit_code": None, "stdout": "", "stderr": "",
                        "cwd": self.cwd, "error": "PowerShell session is closed.",
                        "status": "failed", "ended": True}
            record: Dict[str, Any] = {
                "id": command_id, "stdout": [], "stderr": [], "ok": False,
                "exit_code": None, "done": False, "ended": False, "reported_cwd": "",
            }
            self.active = record
            self._pending_lines = []
        payload = json.dumps({"id": command_id, "code": base64.b64encode(command.encode("utf-8")).decode("ascii")})
        try:
            assert self.process.stdin is not None
            self.process.stdin.write((payload + "\n").encode("utf-8"))
            self.process.stdin.flush()
        except Exception as exc:
            with self.cond:
                self.active = None
            return {"ok": False, "exit_code": None, "stdout": "", "stderr": "",
                    "cwd": self.cwd, "error": f"Could not write to PowerShell session: {exc}",
                    "status": "failed", "ended": True}
        deadline = time.time() + max(0.5, float(timeout))
        cancelled = False
        timed_out = False
        with self.cond:
            while not record["done"] and not record["ended"] and not self.closed:
                if cancel_event is not None and cancel_event.is_set():
                    cancelled = True
                    break
                remaining = deadline - time.time()
                if remaining <= 0:
                    timed_out = True
                    break
                self.cond.wait(timeout=min(0.1, remaining))
            stdout = "".join(record["stdout"])
            stderr = "".join(record["stderr"])
            done = bool(record["done"])
            ended = bool(record["ended"] or self.closed)
            result = {
                "ok": bool(record["ok"]) if done else False,
                "exit_code": record["exit_code"],
                "stdout": stdout,
                "stderr": stderr,
                "cwd": record["reported_cwd"] or self.cwd,
                "reported_cwd": record["reported_cwd"],
                "error": "",
            }
            if not done and not cancelled and not timed_out:
                result["error"] = "PowerShell session ended unexpectedly."
            self.active = None
            self.last_used = time.time()
        if cancelled:
            result.update({"status": "cancelled", "error": "Cancelled by user.", "ok": False})
        elif timed_out:
            result.update({"status": "timed_out", "error": f"Command timed out after {timeout:g}s.", "ok": False})
        elif not done:
            result.update({"status": "failed",
                           "error": result.get("error") or "PowerShell session ended unexpectedly."})
        else:
            result["status"] = "completed" if result["ok"] else "failed"
        return result


# ---------------------------------------------------------------------------
# PowerShellService
# ---------------------------------------------------------------------------

class PowerShellService:
    """Owns persistent sessions, bounded one-off commands and background jobs."""

    def __init__(
        self,
        workspace: Optional[str | Path] = None,
        *,
        log_dir: Optional[str | Path] = None,
        output_cap: int = DEFAULT_OUTPUT_CAP,
        timeout: int = DEFAULT_TIMEOUT_SECONDS,
        allow_outside_workspace: bool = False,
        redact_env: bool = True,
        on_event: Optional[Callable[[Dict[str, Any]], None]] = None,
        on_output: Optional[Callable[[str, str, str], None]] = None,
        executable_fn: Optional[Callable[[], str]] = None,
        admin_fn: Optional[Callable[[], bool]] = None,
    ) -> None:
        self.workspace = Path(workspace).resolve() if workspace else Path.cwd().resolve()
        self.log_dir = Path(log_dir) if log_dir else self._default_log_dir()
        self.output_cap = self._clamp_cap(output_cap)
        self.timeout = max(1, int(timeout or DEFAULT_TIMEOUT_SECONDS))
        self.allow_outside_workspace = bool(allow_outside_workspace)
        self.redact_env = bool(redact_env)
        self.on_event = on_event
        self.on_output = on_output
        self._executable_fn = executable_fn or powershell_executable
        self._admin_fn = admin_fn or is_admin
        self._lock = threading.RLock()
        self._sessions: Dict[str, _PersistentSession] = {}
        self._jobs: Dict[str, Dict[str, Any]] = {}
        self._job_order: List[str] = []
        self._cancel_events: Dict[str, threading.Event] = {}
        self._log_files: Dict[str, Any] = {}

    @staticmethod
    def _clamp_cap(value: Any) -> int:
        try:
            cap = int(value or DEFAULT_OUTPUT_CAP)
        except (TypeError, ValueError):
            cap = DEFAULT_OUTPUT_CAP
        return max(1024, min(cap, MAX_OUTPUT_CAP))

    @staticmethod
    def _default_log_dir() -> Path:
        base = os.environ.get("LOCALAPPDATA") or str(Path.home())
        return Path(base) / "Talven" / "logs" / "commands"

    # -- configuration -------------------------------------------------
    def set_workspace(self, workspace: str | Path) -> None:
        self.workspace = Path(workspace).resolve()

    def configure(self, *, output_cap: Optional[int] = None,
                  timeout: Optional[int] = None,
                  allow_outside_workspace: Optional[bool] = None,
                  redact_env: Optional[bool] = None) -> None:
        if output_cap is not None:
            self.output_cap = self._clamp_cap(output_cap)
        if timeout is not None:
            self.timeout = max(1, int(timeout))
        if allow_outside_workspace is not None:
            self.allow_outside_workspace = bool(allow_outside_workspace)
        if redact_env is not None:
            self.redact_env = bool(redact_env)

    def _emit(self, event: Dict[str, Any]) -> None:
        callback = self.on_event
        if callback is None:
            return
        try:
            callback(event)
        except Exception:
            pass

    def _emit_output(self, job_id: str, stream: str, text: str) -> None:
        callback = self.on_output
        if callback is None:
            return
        try:
            callback(job_id, stream, text)
        except Exception:
            pass

    # -- cwd & safety --------------------------------------------------
    def _resolve_cwd(self, cwd: Optional[str], allow_outside: Optional[bool]) -> Tuple[Optional[Path], Optional[Dict[str, Any]]]:
        allowed = self.allow_outside_workspace if allow_outside is None else bool(allow_outside)
        if cwd in (None, ""):
            target = self.workspace
        else:
            raw = Path(str(cwd))
            target = raw if raw.is_absolute() else (self.workspace / raw)
            try:
                target = target.resolve()
            except Exception:
                return None, self._error("invalid_cwd", f"Invalid working directory: {cwd}")
        if not target.exists() or not target.is_dir():
            return None, self._error("invalid_cwd", f"Working directory does not exist: {target}")
        if not allowed:
            try:
                target.relative_to(self.workspace)
            except ValueError:
                return None, self._error(
                    "outside_workspace",
                    "That directory is outside the selected workspace. Enable "
                    "'Allow commands outside the workspace' in Settings to permit it.")
        return target, None

    @staticmethod
    def _error(status: str, message: str, **extra: Any) -> Dict[str, Any]:
        return {"success": False, "ok": False, "status": status, "error": message, **extra}

    def check_policy(self, command: str, cwd: str, confirmed: bool = False,
                     allow_outside: bool = False) -> Optional[Dict[str, Any]]:
        risk = classify_command(command, cwd=cwd, workspace=str(self.workspace))
        if risk["requires_confirmation"] and not confirmed:
            return {
                "success": False, "ok": False, "status": "needs_confirmation",
                "requires_confirmation": True, "risk": risk,
                "preview": {
                    "command": redact_secrets(command),
                    "cwd": cwd,
                    "risk": risk["risk"],
                    "reason": risk["reason"],
                    "requires_admin": risk["requires_admin"],
                },
                "error": risk["reason"] + " Confirm to run it.",
            }
        if risk["requires_admin"] and not self._admin_fn():
            return {
                "success": False, "ok": False, "status": "needs_elevation",
                "requires_admin": True, "risk": risk,
                "error": (
                    "This command needs administrator privileges. Talven will not "
                    "bypass UAC or elevate silently. Restart Talven as administrator "
                    "yourself (or run the command in an elevated terminal) after "
                    "reviewing what it changes."),
                "preview": {"command": redact_secrets(command), "cwd": cwd,
                            "risk": risk["risk"], "reason": risk["reason"]},
            }
        return None

    # -- job records ---------------------------------------------------
    def _new_record(self, job_id: str, kind: str, command: str, cwd: Path,
                    timeout: float, risk: Dict[str, Any], session: str = "") -> Dict[str, Any]:
        started = _now_dt()
        log_path = self.log_dir / f"{job_id}.log"
        record: Dict[str, Any] = {
            "id": job_id,
            "kind": kind,
            "session": session,
            "command": redact_secrets(command) if self.redact_env else command,
            "command_sha256": hashlib.sha256(command.encode("utf-8", errors="replace")).hexdigest(),
            "cwd": str(cwd),
            "pid": None,
            "status": "running",
            "success": False,
            "exit_code": None,
            "started_at": started.isoformat(timespec="seconds"),
            "started_epoch": time.time(),
            "finished_at": "",
            "finished_epoch": None,
            "duration_seconds": None,
            "timeout_seconds": float(timeout),
            "stdout": "",
            "stderr": "",
            "stdout_chars": 0,
            "stderr_chars": 0,
            "retained_chars": 0,
            "output_truncated": False,
            "cancelled": False,
            "timed_out": False,
            "cancellation_requested": False,
            "error": "",
            "risk": risk,
            "owned_pids": [],
            "full_log_path": str(log_path),
            "reading_kind": "live",
        }
        return record

    def _open_log(self, job_id: str, record: Dict[str, Any]) -> Any:
        try:
            self.log_dir.mkdir(parents=True, exist_ok=True)
            handle = open(record["full_log_path"], "w", encoding="utf-8", errors="replace")
            handle.write(
                f"# Talven command log\n# id: {job_id}\n# started: {record['started_at']}\n"
                f"# cwd: {record['cwd']}\n# command: {record['command']}\n\n")
            handle.flush()
            return handle
        except Exception:
            return None

    def _append_output(self, record: Dict[str, Any], stream: str, text: str,
                       env_map: Optional[Dict[str, str]] = None) -> None:
        if not text:
            return
        redacted = redact_secrets(text, env_map) if self.redact_env else str(text)
        with self._lock:
            record[f"{stream}_chars"] = int(record.get(f"{stream}_chars") or 0) + len(text)
            remaining = self.output_cap - int(record.get("retained_chars") or 0)
            if remaining > 0:
                piece = redacted[:remaining]
                record[stream] = str(record.get(stream) or "") + piece
                record["retained_chars"] = int(record.get("retained_chars") or 0) + len(piece)
            if len(redacted) > max(remaining, 0):
                record["output_truncated"] = True
        self._emit_output(str(record["id"]), stream, redacted)

    @staticmethod
    def _pump_binary(stream: Any, stream_name: str, sink: Callable[[str, str], None]) -> None:
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        try:
            while True:
                chunk = stream.read(1024)
                if not chunk:
                    tail = decoder.decode(b"", final=True)
                    if tail:
                        sink(stream_name, tail)
                    break
                text = decoder.decode(chunk)
                if text:
                    sink(stream_name, text)
        except Exception:
            pass
        finally:
            try:
                stream.close()
            except Exception:
                pass

    def _register_job(self, record: Dict[str, Any], cancel_event: threading.Event) -> None:
        with self._lock:
            self._jobs[record["id"]] = record
            self._job_order.append(record["id"])
            self._cancel_events[record["id"]] = cancel_event
            while len(self._job_order) > MAX_RETAINED_JOBS:
                old = self._job_order.pop(0)
                self._jobs.pop(old, None)
                self._cancel_events.pop(old, None)
                self._log_files.pop(old, None)

    def _publish(self, record: Dict[str, Any]) -> Dict[str, Any]:
        with self._lock:
            snapshot = dict(record)
        self._emit({"type": "command", "job": self.public_job(snapshot)})
        return snapshot

    @staticmethod
    def public_job(record: Dict[str, Any], include_output: bool = True) -> Dict[str, Any]:
        snapshot = dict(record)
        snapshot.pop("started_epoch", None)
        snapshot.pop("finished_epoch", None)
        if not include_output:
            snapshot["stdout"] = ""
            snapshot["stderr"] = ""
        return snapshot

    def _finish(self, record: Dict[str, Any], status: str, exit_code: Optional[int],
                cwd: Optional[str] = None, error: str = "") -> Dict[str, Any]:
        finished = _now_dt()
        with self._lock:
            record["status"] = status
            record["success"] = status == "completed"
            record["exit_code"] = exit_code
            record["finished_at"] = finished.isoformat(timespec="seconds")
            record["finished_epoch"] = time.time()
            record["duration_seconds"] = round(
                max(0.0, record["finished_epoch"] - float(record.get("started_epoch") or time.time())), 3)
            if cwd:
                record["cwd"] = cwd
            if error and not record.get("error"):
                record["error"] = error
            if status != "running":
                record["cancelled"] = status == "cancelled"
                record["timed_out"] = status == "timed_out"
            handle = self._log_files.pop(record["id"], None)
            if handle is not None:
                try:
                    handle.write(
                        f"\n# finished: {record['finished_at']} status={status} "
                        f"exit_code={exit_code} duration={record['duration_seconds']}s\n"
                        f"# cwd: {record['cwd']}\n")
                    handle.flush()
                    handle.close()
                except Exception:
                    pass
        return self._publish(record)

    # -- one-off / background execution --------------------------------
    def run_command(
        self,
        command: str,
        *,
        cwd: Optional[str] = None,
        timeout: Optional[float] = None,
        confirmed: bool = False,
        allow_outside: Optional[bool] = None,
        env: Optional[Dict[str, str]] = None,
        job_id: Optional[str] = None,
        background: bool = False,
    ) -> Dict[str, Any]:
        """Run one bounded PowerShell command (or start a background job)."""
        command = str(command or "").strip()
        if not command:
            return self._error("invalid", "A non-empty command is required.")
        target_cwd, cwd_error = self._resolve_cwd(cwd, allow_outside)
        if cwd_error:
            return cwd_error
        assert target_cwd is not None
        risk = classify_command(command, cwd=str(target_cwd), workspace=str(self.workspace))
        policy_error = self.check_policy(command, str(target_cwd), confirmed=confirmed,
                                         allow_outside=bool(allow_outside))
        if policy_error:
            return policy_error
        job_id = job_id or f"cmd-{uuid.uuid4().hex[:10]}"
        limit = float(timeout if timeout is not None else
                      (DEFAULT_BACKGROUND_TIMEOUT_SECONDS if background else self.timeout))
        limit = max(0.5, min(limit, 24 * 3600))
        cancel_event = threading.Event()
        if background:
            record = self._new_record(job_id, "background", command, target_cwd, limit, risk)
            self._register_job(record, cancel_event)
            thread = threading.Thread(
                target=self._execute_record,
                kwargs={"record": record, "command": command, "env": env,
                        "cancel_event": cancel_event},
                daemon=True, name=f"talven-bg-{job_id}",
            )
            self._emit({"type": "command_started", "job": self.public_job(record)})
            thread.start()
            return {"success": True, "ok": True, "status": "running",
                    "id": job_id, "job": self.public_job(record)}
        record = self._new_record(job_id, "one_off", command, target_cwd, limit, risk)
        self._register_job(record, cancel_event)
        self._emit({"type": "command_started", "job": self.public_job(record)})
        self._execute_record(record=record, command=command, env=env,
                             cancel_event=cancel_event)
        return self.get_job(job_id)

    def _execute_record(self, record: Dict[str, Any], command: str,
                        env: Optional[Dict[str, str]], cancel_event: threading.Event) -> None:
        job_id = str(record["id"])
        err = ""
        exit_code: Optional[int] = None
        status = "failed"
        final_cwd = str(record["cwd"])
        proc: Optional[subprocess.Popen] = None
        tracked: set[int] = set()
        handle = self._open_log(job_id, record)
        if handle is not None:
            with self._lock:
                self._log_files[job_id] = handle

        merged_env = os.environ.copy()
        if isinstance(env, dict):
            merged_env.update({str(k): str(v) for k, v in env.items()})

        def sink(stream_name: str, text: str) -> None:
            self._append_output(record, stream_name, text, env_map=merged_env)
            h = self._log_files.get(job_id)
            if h is not None:
                try:
                    h.write(redact_secrets(text, merged_env) if self.redact_env else text)
                    h.flush()
                except Exception:
                    pass

        try:
            executable = self._executable_fn()
            # The wrapper preserves native exit codes and catches terminating
            # errors without suppressing normal output streams.
            wrapped = (
                "$ProgressPreference = 'SilentlyContinue'\n"
                "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8\n"
                "$OutputEncoding = [System.Text.Encoding]::UTF8\n"
                "$global:LASTEXITCODE = 0\n"
                "$__talven_ok = $true\n"
                "try {\n" + command + "\n} catch {\n"
                "    $__talven_ok = $false\n"
                "    [Console]::Error.WriteLine($_.Exception.Message)\n"
                "}\n"
                "$__talven_exit = if ($null -eq $LASTEXITCODE) { 0 } else { [int]$LASTEXITCODE }\n"
                "if (-not $__talven_ok -and $__talven_exit -eq 0) { $__talven_exit = 1 }\n"
                "exit $__talven_exit\n"
            )
            # Pass the wrapper as a UTF-8 base64 payload decoded into a script
            # block.  Unlike -EncodedCommand this keeps stderr as plain text
            # instead of CLIXML serialization, and keeps the command itself
            # off the process command line.
            payload = base64.b64encode(wrapped.encode("utf-8")).decode("ascii")
            command_arg = (
                "& ([ScriptBlock]::Create([Text.Encoding]::UTF8.GetString("
                "[Convert]::FromBase64String('" + payload + "'))))"
            )
            args = [executable, "-NoLogo", "-NoProfile", "-NonInteractive",
                    "-Command", command_arg]
            creation = _no_window_flags() | int(getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) or 0)
            proc = subprocess.Popen(
                args, cwd=str(record["cwd"]), env=merged_env,
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                creationflags=creation,
            )
            with self._lock:
                record["pid"] = proc.pid
            self._emit({"type": "command_pid", "id": job_id, "pid": proc.pid})

            threads = [
                threading.Thread(target=self._pump_binary,
                                 args=(proc.stdout, "stdout", sink), daemon=True),
                threading.Thread(target=self._pump_binary,
                                 args=(proc.stderr, "stderr", sink), daemon=True),
            ]
            for thread in threads:
                thread.start()

            deadline = time.time() + float(record.get("timeout_seconds") or self.timeout)
            timed_out = False
            cancelled = False
            while proc.poll() is None:
                self._track_descendants(proc, tracked)
                if cancel_event.is_set():
                    cancelled = True
                    break
                if time.time() >= deadline:
                    timed_out = True
                    break
                time.sleep(0.05)
            if cancelled or timed_out:
                owned = _terminate_process_tree(proc, tracked)
                with self._lock:
                    record["owned_pids"] = sorted(set(record.get("owned_pids") or []) | set(owned))
                try:
                    proc.wait(timeout=3)
                except Exception:
                    pass
            else:
                # Record any descendants that are still visible as owned.
                self._track_descendants(proc, tracked)
            for thread in threads:
                thread.join(timeout=3.0)
            exit_code = proc.poll() if proc.poll() is not None else proc.returncode
            if cancelled:
                status = "cancelled"
                err = "Cancelled by user."
            elif timed_out:
                status = "timed_out"
                err = f"Command timed out after {int(float(record.get('timeout_seconds') or 0))}s and was stopped."
            elif exit_code == 0:
                status = "completed"
            else:
                status = "failed"
                err = err or f"PowerShell exited with code {exit_code}."
        except Exception as exc:
            err = f"{type(exc).__name__}: {exc}"
            status = "failed"
            if isinstance(proc, subprocess.Popen) and proc.poll() is None:
                _terminate_process_tree(proc, tracked)
        finally:
            finished = self._finish(record, status, exit_code, cwd=final_cwd, error=err)
            self._emit({"type": "command_finished", "job": self.public_job(finished, include_output=False)})
            with self._lock:
                self._cancel_events.pop(job_id, None)

    @staticmethod
    def _track_descendants(proc: subprocess.Popen, tracked: set[int]) -> None:
        try:
            import psutil
            parent = psutil.Process(proc.pid)
            for child in parent.children(recursive=True):
                tracked.add(child.pid)
        except Exception:
            pass

    # -- persistent sessions -------------------------------------------
    def _spawn_session(self, name: str, cwd: str) -> Tuple[Optional[_PersistentSession], Optional[Dict[str, Any]]]:
        executable = self._executable_fn()
        script = _PersistentSession.bootstrap_script()
        encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
        creation = _no_window_flags() | int(getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) or 0)
        try:
            proc = subprocess.Popen(
                [executable, "-NoLogo", "-NoProfile", "-NonInteractive",
                 "-EncodedCommand", encoded],
                cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, creationflags=creation,
            )
        except Exception as exc:
            return None, self._error("failed", f"Could not start PowerShell: {exc}")
        def _session_output(stream: str, text: str) -> None:
            # Persistent output is streamed through the active command record
            # and re-emitted by run_persistent via _emit_output.
            pass
        session = _PersistentSession(name, proc, cwd, output_cb=_session_output)
        return session, None

    def _get_session_locked(self, name: str, cwd: str) -> Tuple[Optional[_PersistentSession], Optional[Dict[str, Any]]]:
        session = self._sessions.get(name)
        if session is not None and (session.closed or session.process.poll() is not None):
            self._sessions.pop(name, None)
            session = None
        if session is None:
            session, error = self._spawn_session(name, cwd)
            if error:
                return None, error
            assert session is not None
            self._sessions[name] = session
            self._emit({"type": "session_started", "session": name, "pid": session.process.pid})
        return session, None

    def run_persistent(
        self,
        name: str,
        command: str,
        *,
        cwd: Optional[str] = None,
        timeout: Optional[float] = None,
        confirmed: bool = False,
        allow_outside: Optional[bool] = None,
    ) -> Dict[str, Any]:
        """Run a command inside a named persistent PowerShell session."""
        name = str(name or "default").strip() or "default"
        command = str(command or "").strip()
        if not command:
            return self._error("invalid", "A non-empty command is required.")
        target_cwd, cwd_error = self._resolve_cwd(cwd, allow_outside)
        if cwd_error:
            return cwd_error
        assert target_cwd is not None
        risk = classify_command(command, cwd=str(target_cwd), workspace=str(self.workspace))
        policy_error = self.check_policy(command, str(target_cwd), confirmed=confirmed,
                                         allow_outside=bool(allow_outside))
        if policy_error:
            return policy_error
        job_id = f"ps-{uuid.uuid4().hex[:10]}"
        limit = float(timeout if timeout is not None else self.timeout)
        limit = max(0.5, min(limit, 24 * 3600))
        record = self._new_record(job_id, "persistent", command, target_cwd, limit, risk, session=name)
        cancel_event = threading.Event()
        self._register_job(record, cancel_event)
        self._emit({"type": "command_started", "job": self.public_job(record)})
        final_cwd = str(target_cwd)
        try:
            with self._lock:
                session, spawn_error = self._get_session_locked(name, str(target_cwd))
            if spawn_error:
                self._finish(record, "failed", None, error=str(spawn_error.get("error") or "session failed"))
                return self.get_job(job_id)
            assert session is not None
            with self._lock:
                record["pid"] = session.process.pid
            # Commands with an explicit cwd switch location for this call.
            if cwd not in (None, ""):
                script = f"Set-Location -LiteralPath {_ps_literal(str(target_cwd))}\n{command}"
            else:
                script = command
            result = session.execute(job_id, script, limit, cancel_event)
            for stream_name in ("stdout", "stderr"):
                self._append_output(record, stream_name, result.get(stream_name) or "")
            final_cwd = str(result.get("cwd") or target_cwd)
            if result.get("reported_cwd"):
                session.cwd = str(result.get("reported_cwd"))
            status = str(result.get("status") or "failed")
            if status in {"cancelled", "timed_out"}:
                self._terminate_session(name, session)
            elif result.get("ended") or session.closed:
                self._terminate_session(name, session)
            self._finish(record, status, result.get("exit_code"), cwd=final_cwd,
                         error=str(result.get("error") or ""))
        except Exception as exc:
            self._finish(record, "failed", None, cwd=final_cwd,
                         error=f"{type(exc).__name__}: {exc}")
        return self.get_job(job_id)

    def _terminate_session(self, name: str, session: Optional[_PersistentSession] = None) -> None:
        with self._lock:
            current = self._sessions.get(name)
            if current is not None and (session is None or current is session):
                self._sessions.pop(name, None)
                session = current
        if session is None:
            return
        try:
            _terminate_process_tree(session.process)
        except Exception:
            pass
        with session.cond:
            session.closed = True
            session.cond.notify_all()
        self._emit({"type": "session_closed", "session": name})

    def close_session(self, name: str) -> Dict[str, Any]:
        name = str(name or "").strip()
        with self._lock:
            existed = name in self._sessions
        self._terminate_session(name)
        closed = existed
        return {"ok": True, "success": True, "status": "closed" if existed else "not_running",
                "closed": closed, "session": name}

    def list_sessions(self) -> List[Dict[str, Any]]:
        with self._lock:
            rows = []
            for name, session in self._sessions.items():
                rows.append({
                    "name": name,
                    "pid": session.process.pid,
                    "cwd": session.cwd,
                    "created_at": session.created_at,
                    "alive": not session.closed and session.process.poll() is None,
                    "busy": session.active is not None,
                })
            return rows

    # -- background job inspection / control ---------------------------
    def get_job(self, job_id: str, include_output: bool = True) -> Dict[str, Any]:
        with self._lock:
            record = self._jobs.get(str(job_id))
            if record is None:
                return self._error("not_found", f"No command job with id {job_id}.")
            snapshot = self.public_job(record, include_output=include_output)
        # Convenience aliases used by UIs and the agent tool.
        snapshot["success"] = snapshot.get("status") == "completed"
        snapshot["ok"] = snapshot.get("success")
        snapshot["output"] = (snapshot.get("stdout") or "") + (snapshot.get("stderr") or "")
        return snapshot

    def job_status(self, job_id: str) -> Dict[str, Any]:
        return self.get_job(job_id, include_output=False)

    def recent_jobs(self, limit: int = 20) -> List[Dict[str, Any]]:
        with self._lock:
            ids = list(reversed(self._job_order))[:max(1, int(limit))]
            return [self.public_job(dict(self._jobs[jid]), include_output=False)
                    for jid in ids if jid in self._jobs]

    def stop_job(self, job_id: str, timeout: float = 3.0) -> Dict[str, Any]:
        job_id = str(job_id)
        with self._lock:
            record = self._jobs.get(job_id)
            event = self._cancel_events.get(job_id)
            if record is None:
                return self._error("not_found", f"No command job with id {job_id}.")
            if record.get("status") != "running":
                snapshot = self.public_job(dict(record))
                snapshot["success"] = False
                snapshot["ok"] = False
                snapshot["output"] = (snapshot.get("stdout") or "") + (snapshot.get("stderr") or "")
                return snapshot
            record["cancellation_requested"] = True
            if event is not None:
                event.set()
        deadline = time.time() + max(0.5, float(timeout))
        while time.time() < deadline:
            with self._lock:
                current = self._jobs.get(job_id)
                if current is None or current.get("status") != "running":
                    return self.get_job(job_id)
            time.sleep(0.05)
        return self.get_job(job_id)

    def stop_all_jobs(self) -> List[str]:
        with self._lock:
            running = [jid for jid, rec in self._jobs.items() if rec.get("status") == "running"]
        for job_id in running:
            self.stop_job(job_id, timeout=1.0)
        return running

    def read_log(self, job_id: str, max_chars: int = 2_000_000) -> str:
        job = self.get_job(job_id)
        if job.get("status") == "not_found" or not job.get("full_log_path"):
            return ""
        try:
            return Path(job["full_log_path"]).read_text(encoding="utf-8", errors="replace")[:max_chars]
        except Exception:
            return ""

    def service_shutdown(self) -> None:
        """Called when Talven exits: stop owned jobs and sessions only."""
        try:
            self.stop_all_jobs()
        except Exception:
            pass
        with self._lock:
            names = list(self._sessions.keys())
        for name in names:
            self._terminate_session(name)
