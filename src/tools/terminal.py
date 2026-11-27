"""Project-scoped developer terminal with structured, safe command execution."""
from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, List


class TerminalTool:
    """Run familiar development tooling without granting an unrestricted shell.

    Sequential commands are supported with ``commands: [...]``. Shell syntax is
    deliberately rejected: it hides intent, makes output ambiguous, and turns a
    coding tool into a machine-wide command executor.
    """

    ALLOWED = {
        "python", "python3", "py", "pytest", "git", "gh", "pip", "pip3",
        "npm", "npx", "node", "pnpm", "yarn", "bun", "deno", "ruff", "mypy", "uv",
        "go", "cargo", "rustc", "dotnet", "java", "javac", "mvn", "gradle", "gradlew",
        "ruby", "bundle", "rails", "php", "composer", "make", "cmake", "c", "cl",
        "docker", "kubectl", "terraform",
    }
    SHELL_TOKENS = {"&", "&&", "|", "||", ";", ">", ">>", "<", "2>", "2>&1", "$()", "`"}
    DANGEROUS_SEQUENCES = (
        ("git", "reset", "--hard"), ("git", "clean", "-f"), ("git", "push", "--force"),
        ("git", "push", "-f"), ("npm", "publish"), ("cargo", "publish"),
        ("docker", "rm"), ("docker", "rmi"), ("docker", "prune"),
        ("docker", "volume", "rm"), ("docker", "system", "prune"),
        ("kubectl", "delete"), ("terraform", "destroy"),
    )
    MAX_OUTPUT = 30_000
    MAX_BATCH = 8
    # Background jobs: class-level so every tool instance (and every agent
    # turn) sees the same jobs. {job_id: {process, command, started, chunks,
    # done, returncode}}.
    _JOBS: Dict[str, Dict[str, Any]] = {}
    _JOBS_LOCK = None
    MAX_JOBS = 5
    MAX_JOB_OUTPUT = 100_000

    @classmethod
    def _jobs_lock(cls):
        if cls._JOBS_LOCK is None:
            import threading as _threading
            cls._JOBS_LOCK = _threading.Lock()
        return cls._JOBS_LOCK

    @classmethod
    def _argv(cls, command: str) -> List[str]:
        args = shlex.split(command, posix=False)
        # shlex with posix=False preserves quote characters, which would be
        # passed literally to the program (breaking `python -c "..."` and
        # `-k "test foo"`). With shell=False each list element is already
        # one argument, so one surrounding quote layer is always removable.
        cleaned = []
        for token in args:
            if len(token) >= 2 and token[0] == token[-1] and token[0] in ("'", '"'):
                token = token[1:-1]
            cleaned.append(token)
        return cleaned

    @classmethod
    def _error(cls, command: str) -> str | None:
        try:
            args = cls._argv(command)
        except ValueError:
            return "Could not parse command arguments."
        if not args:
            return "A command is required."
        executable = Path(args[0]).name.lower().removesuffix(".exe")
        # The -c payload of a Python invocation is code, not shell: with
        # shell=False no shell ever parses it, so ; and newlines inside it
        # are legitimate Python (one-liners), not command chaining.
        scan_tokens = args
        if executable in ("python", "python3", "py") and "-c" in args:
            c_idx = args.index("-c")
            scan_tokens = args[:c_idx] + args[c_idx + 2:]
        if any(token in cls.SHELL_TOKENS or any(marker in token for marker in ("&&", "||", ";", "\n")) for token in scan_tokens):
            return "Shell chaining, redirection, and embedded shell syntax are not supported. Run each command as a separate step."
        if executable not in cls.ALLOWED:
            return f"Command is not allowed: '{executable}' is not an approved development tool."
        normalized = [part.lower() for part in args]
        for sequence in cls.DANGEROUS_SEQUENCES:
            if all(item in normalized for item in sequence):
                return "This destructive or publish command is blocked by ForgeAI's developer terminal."
        return None

    def validate(self, inputs: Dict[str, Any]) -> bool:
        if inputs.get("background"):
            return not self._error(str(inputs.get("background", "")).strip())
        for key in ("poll", "output", "stop_job"):
            if inputs.get(key):
                return isinstance(inputs.get(key), str)
        if inputs.get("shell") is not None or inputs.get("close_shell"):
            return True
        commands = inputs.get("commands")
        if commands is not None:
            return isinstance(commands, list) and 0 < len(commands) <= self.MAX_BATCH and all(
                isinstance(command, str) and not self._error(command) for command in commands
            )
        return not self._error(str(inputs.get("command", "")).strip())

    def execute(self, project_id, inputs, project_path=None):
        if inputs.get("background"):
            return self._start_job(str(inputs.get("background", "")).strip(), project_path)
        if inputs.get("poll"):
            return self._poll_job(str(inputs.get("poll")))
        if inputs.get("output"):
            return self._job_output(str(inputs.get("output")))
        if inputs.get("stop_job"):
            return self._stop_job(str(inputs.get("stop_job")))
        if inputs.get("shell") is not None:
            return self._shell_exec(str(inputs.get("shell", "default")),
                                    str(inputs.get("command", "")), project_path,
                                    int(inputs.get("timeout", 60) or 60))
        if inputs.get("close_shell"):
            return self._close_shell(str(inputs.get("close_shell")))
        if inputs.get("shells"):
            return self._list_shells()
        commands = inputs.get("commands")
        if commands is None:
            commands = [str(inputs.get("command", "")).strip()]
        if not isinstance(commands, list) or not commands:
            return {"success": False, "error": "Provide a command or a short commands list."}
        if len(commands) > self.MAX_BATCH:
            return {"success": False, "error": f"Run at most {self.MAX_BATCH} sequential commands at once."}
        root = Path(project_path or os.getcwd()).resolve()
        if not root.is_dir():
            return {"success": False, "error": "The active project directory is unavailable."}
        timeout = min(max(int(inputs.get("timeout", 90)), 1), 600)
        stop_on_error = bool(inputs.get("stop_on_error", True))
        results = []
        for command in commands:
            issue = self._error(str(command))
            if issue:
                results.append({"success": False, "command": command, "error": issue, "returncode": None})
                if stop_on_error:
                    break
                continue
            result = self._run(str(command), root, timeout)
            results.append(result)
            if not result["success"] and stop_on_error:
                break
        final = results[-1] if results else {"success": False, "error": "No command ran."}
        return {
            "success": all(item["success"] for item in results), "results": results,
            "output": final.get("output", ""), "error": final.get("error", ""),
            "returncode": final.get("returncode"), "command": final.get("command"),
            "cwd": str(root), "ran": len(results),
        }

    def inspect(self, project_path=None) -> Dict[str, Any]:
        root = Path(project_path or os.getcwd()).resolve()
        installed = sorted(tool for tool in self.ALLOWED if shutil.which(tool))
        markers = [name for name in ("package.json", "pyproject.toml", "requirements.txt", "Cargo.toml", "go.mod", "pom.xml", "build.gradle") if (root / name).exists()]
        try:
            if next(root.glob("*.sln"), None) is not None:
                markers.append("*.sln")
        except Exception:
            pass
        return {"success": True, "cwd": str(root), "installed_tools": installed, "project_markers": markers}

    # ── Background jobs ─────────────────────────────────────────────
    # Long commands (servers, watchers, test suites) run detached: start
    # one, poll it across turns, read its output, stop it when done.

    def _start_job(self, command: str, project_path=None) -> Dict[str, Any]:
        issue = self._error(command)
        if issue:
            return {"success": False, "error": issue}
        root = Path(project_path or os.getcwd()).resolve()
        if not root.is_dir():
            return {"success": False, "error": "The active project directory is unavailable."}
        with self._jobs_lock():
            running = [jid for jid, job in self._JOBS.items() if not job.get("done")]
            if len(running) >= self.MAX_JOBS:
                return {"success": False, "error": f"At most {self.MAX_JOBS} background jobs. Stop one first.",
                        "running": running}
            import threading as _threading
            import uuid as _uuid
            job_id = _uuid.uuid4().hex[:8]
            try:
                process = subprocess.Popen(
                    self._argv(command), cwd=root, stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT, text=True, shell=False)
            except (OSError, ValueError) as exc:
                return {"success": False, "error": str(exc)}
            job = {"process": process, "command": command,
                   "started": time.monotonic(), "chunks": [],
                   "done": False, "returncode": None}
            self._JOBS[job_id] = job

            def _drain():
                try:
                    for line in process.stdout:
                        with self._jobs_lock():
                            job["chunks"].append(line)
                            overflow = len("".join(job["chunks"])) - self.MAX_JOB_OUTPUT
                            if overflow > 0:
                                job["chunks"][0] = job["chunks"][0][overflow:]
                except Exception:
                    pass
                finally:
                    try:
                        job["returncode"] = process.wait(timeout=5)
                    except Exception:
                        pass
                    job["done"] = True

            worker = _threading.Thread(target=_drain, daemon=True)
            worker.start()
            return {"success": True, "job_id": job_id, "command": command,
                    "message": f"Background job {job_id} started. Poll it with {{poll: {job_id}}}."}

    def _get_job(self, job_id: str):
        with self._jobs_lock():
            return self._JOBS.get(job_id)

    def _poll_job(self, job_id: str) -> Dict[str, Any]:
        job = self._get_job(job_id)
        if job is None:
            return {"success": False, "error": f"Unknown job {job_id!r}."}
        with self._jobs_lock():
            out_len = len("".join(job["chunks"]))
        return {"success": True, "job_id": job_id, "command": job["command"],
                "running": not job["done"], "returncode": job["returncode"],
                "elapsed_seconds": round(time.monotonic() - job["started"], 1),
                "output_chars": out_len}

    def _job_output(self, job_id: str) -> Dict[str, Any]:
        job = self._get_job(job_id)
        if job is None:
            return {"success": False, "error": f"Unknown job {job_id!r}."}
        with self._jobs_lock():
            text = "".join(job["chunks"])[-self.MAX_OUTPUT:]
            done = job["done"]
        return {"success": True, "job_id": job_id, "running": not done,
                "output": text}

    def _stop_job(self, job_id: str) -> Dict[str, Any]:
        job = self._get_job(job_id)
        if job is None:
            return {"success": False, "error": f"Unknown job {job_id!r}."}
        try:
            job["process"].terminate()
            try:
                job["process"].wait(timeout=5)
            except Exception:
                try:
                    job["process"].kill()
                except Exception:
                    pass
            job["done"] = True
            return {"success": True, "job_id": job_id, "message": f"Job {job_id} stopped."}
        except Exception as exc:
            return {"success": False, "error": str(exc)}

    # ── Persistent shell sessions ────────────────────────────────
    # Named cmd.exe sessions where cwd/env persist between calls, so the
    # agent can `cd` around and keep venvs activated like a human would.
    _SHELLS: Dict[str, Dict[str, Any]] = {}
    _SENTINEL = "FORGEAI_CMD_DONE_7f3a"

    def _get_shell(self, name: str, project_path=None):
        with self._jobs_lock():
            session = self._SHELLS.get(name)
        if session is not None and session["process"].poll() is None:
            return session, None
        root = Path(project_path or os.getcwd()).resolve()
        if not root.is_dir():
            return None, "The active project directory is unavailable."
        try:
            import threading as _threading
            import queue as _queue
            process = subprocess.Popen(
                ["cmd.exe", "/Q", "/K"], cwd=root, stdin=subprocess.PIPE,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, shell=False, bufsize=1,
                encoding="utf-8", errors="replace")
            out_queue: _queue.Queue = _queue.Queue()
            stop = _threading.Event()

            def _pump():
                try:
                    for line in process.stdout:
                        out_queue.put(line)
                        if stop.is_set():
                            break
                except Exception:
                    pass
                finally:
                    stop.set()

            pump = _threading.Thread(target=_pump, daemon=True)
            pump.start()
            session = {"process": process, "queue": out_queue,
                       "stop": stop, "cwd": str(root), "lock": _threading.Lock()}
            with self._jobs_lock():
                self._SHELLS[name] = session
            # UTF-8 output + drain the startup banner.
            self._shell_exec(name, "chcp 65001 >nul", project_path, 10)
            return session, None
        except (OSError, ValueError) as exc:
            return None, str(exc)

    def _shell_exec(self, name: str, command: str, project_path=None, timeout: int = 60) -> Dict[str, Any]:
        name = name.strip() or "default"
        if not command.strip():
            return {"success": False, "error": "A command is required."}
        lowered = command.strip().lower()
        # `cd` only changes the session's own directory: always safe here.
        if lowered == "cd" or lowered.startswith("cd ") or lowered.startswith("cd/"):
            issue = None
        else:
            issue = self._error(command)
        if issue:
            return {"success": False, "error": issue}
        session, error = self._get_shell(name, project_path)
        if session is None:
            return {"success": False, "error": error or "Could not start shell session."}
        timeout = min(max(int(timeout), 1), 600)
        with session["lock"]:
            # Drain stale output first so this call reads only its own.
            try:
                while True:
                    session["queue"].get_nowait()
            except Exception:
                pass
            try:
                session["process"].stdin.write(
                    f"{command} & echo {self._SENTINEL} %ERRORLEVEL%\n")
                session["process"].stdin.flush()
            except Exception as exc:
                return {"success": False, "error": f"Shell session is dead: {exc}"}
            chunks = []
            deadline = time.monotonic() + timeout
            code = None
            import queue as _queue
            while time.monotonic() < deadline:
                remaining = max(deadline - time.monotonic(), 0.05)
                try:
                    line = session["queue"].get(timeout=remaining)
                except _queue.Empty:
                    break
                if self._SENTINEL in line:
                    try:
                        code = int(line.strip().split()[-1])
                    except Exception:
                        code = None
                    break
                chunks.append(line)
            text = "".join(chunks)[-self.MAX_OUTPUT:]
            if code is None and time.monotonic() >= deadline:
                return {"success": False, "shell": name, "output": text,
                        "error": f"Timed out after {timeout}s (session kept)."}
            try:
                session["cwd"] = str(Path(project_path or session["cwd"]).resolve())
            except Exception:
                pass
            return {"success": code == 0, "shell": name, "output": text,
                    "returncode": code}

    def _close_shell(self, name: str) -> Dict[str, Any]:
        with self._jobs_lock():
            session = self._SHELLS.pop(name.strip() or "default", None)
        if session is None:
            return {"success": False, "error": f"No shell session {name!r}."}
        try:
            session["stop"].set()
            try:
                session["process"].stdin.write("exit\n")
                session["process"].stdin.flush()
            except Exception:
                pass
            try:
                session["process"].wait(timeout=5)
            except Exception:
                try:
                    session["process"].kill()
                except Exception:
                    pass
            return {"success": True, "message": f"Shell session {name!r} closed."}
        except Exception as exc:
            return {"success": False, "error": str(exc)}

    def _list_shells(self) -> Dict[str, Any]:
        with self._jobs_lock():
            return {"success": True,
                    "shells": sorted(self._SHELLS),
                    "count": len(self._SHELLS)}

    def _run(self, command: str, root: Path, timeout: int) -> Dict[str, Any]:
        args = self._argv(command)
        started = time.monotonic()
        try:
            result = subprocess.run(args, cwd=root, capture_output=True, text=True, timeout=timeout, shell=False)
            return {
                "success": result.returncode == 0, "output": (result.stdout or "")[-self.MAX_OUTPUT:],
                "error": (result.stderr or "")[-self.MAX_OUTPUT:], "returncode": result.returncode,
                "command": args, "duration_seconds": round(time.monotonic() - started, 2),
            }
        except subprocess.TimeoutExpired:
            return {"success": False, "error": f"Command timed out after {timeout} seconds.", "returncode": None, "command": args, "duration_seconds": round(time.monotonic() - started, 2)}
        except (OSError, ValueError) as exc:
            return {"success": False, "error": str(exc), "returncode": None, "command": args, "duration_seconds": round(time.monotonic() - started, 2)}
