"""Loads, compiles and runs the site strategy script — safely.

The script is a plain Python module living on the EMS host
(``EMS/data/strategy.<site>.py``). It may contain anything a module can:
helper functions, classes, constants. Two entry points are recognised:

``setup(ems)``   optional, called once each time the file is (re)loaded.
``step(ems)``    required, called once per EMS cycle.

Safety ladder — the EMS must never be taken down by a strategy:

1. **Compile before install.** A new script is ``compile()``d first; a syntax
   error is reported (file, line, column, offending text) and the previous
   script keeps running.
2. **Isolated namespace.** The module is executed in a fresh namespace; only
   ``ems`` crosses the boundary, and ``ems`` performs no I/O (see api.py).
3. **Time budget.** ``step()`` runs in a worker thread with a deadline
   (``strategy.timeout_s``, default 5 s). Past the deadline the cycle is
   abandoned: its requests are discarded and the previous ones are held.
4. **Error ladder.** A failing cycle holds the previous requests. After
   ``strategy.max_errors`` consecutive failures the strategy is **suspended**:
   every ``auto`` control is released (the EMS base logic takes over) and an
   alert is raised. Saving the script again, or a ``script_reload`` command,
   resumes it.
5. **Master switch.** ``strategy.enabled: false`` in ``config/config.yaml``
   disables all of the above; the EMS is then byte-for-byte the pre-strategy
   EMS.

The runtime keeps a ring buffer of the last log lines (``ems.log``) and the
last traceback so the web editor can show them without any extra plumbing.
"""

from __future__ import annotations

import hashlib
import logging
import threading
import time
import traceback
import types
from collections import deque
from datetime import datetime
from pathlib import Path
from typing import Any

from smartcampus_ems.strategy.api import StrategyContext
from smartcampus_ems.strategy.model import Request

log = logging.getLogger(__name__)

STATUS_OK = "ok"
STATUS_ERROR = "error"
STATUS_SUSPENDED = "suspended"
STATUS_MISSING = "missing"
STATUS_DISABLED = "disabled"

# A script bigger than this is refused (protects the MQTT/queue path and is far
# beyond anything readable — the whole point is a short, reviewable file).
MAX_SCRIPT_BYTES = 200_000


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def format_syntax_error(exc: SyntaxError, source: str = "") -> str:
    """Human-readable one-liner + the offending source line.

    ``source`` is the text that was compiled. Pass it whenever the compiled
    string is NOT what sits at ``exc.filename``: CPython fills ``exc.text``
    from the file on disk when that filename exists, so validating a *new*
    script against the path of the *old* one quotes the old file's line — the
    line number is right, the quoted code is not.
    """
    where = f"ligne {exc.lineno or '?'}"
    if exc.offset:
        where += f", colonne {exc.offset}"
    text = ""
    if source and exc.lineno:
        lines = source.splitlines()
        if 1 <= exc.lineno <= len(lines):
            text = lines[exc.lineno - 1]
    if not text:
        text = exc.text or ""
    text = text.rstrip()
    detail = f"{exc.msg} ({where})"
    if text:
        detail += f"\n    {text}"
        if exc.offset and exc.offset >= 1:
            detail += "\n    " + " " * (exc.offset - 1) + "^"
    return detail


class RunResult:
    """Outcome of one ``step()`` call."""

    def __init__(
        self,
        requests: dict[tuple[str, str], Request],
        *,
        ok: bool,
        error: str = "",
        duration_ms: float = 0.0,
        interval_request: float | None = None,
        logs: list[tuple[str, str]] | None = None,
    ) -> None:
        self.requests = requests
        self.ok = ok
        self.error = error
        self.duration_ms = duration_ms
        self.interval_request = interval_request
        self.logs = logs or []


class StrategyRuntime:
    """Owns the script module, its state and its health."""

    def __init__(
        self,
        path: Path,
        *,
        timeout_s: float = 5.0,
        max_errors: int = 3,
        log_lines: int = 120,
        sample_path: Path | None = None,
    ) -> None:
        self._path = Path(path)
        self._timeout = float(timeout_s)
        self._max_errors = max(1, int(max_errors))
        self._sample_path = sample_path
        self._module: types.ModuleType | None = None
        self._sha = ""
        self._source_stamp: tuple[float, int] | None = None
        self._load_error = ""
        self._errors = 0
        self._suspended = False
        self._last_error = ""
        self._last_ok: datetime | None = None
        self._last_run: datetime | None = None
        self._last_duration_ms = 0.0
        self._logs: deque[dict[str, str]] = deque(maxlen=max(10, int(log_lines)))
        self._logs_lock = threading.Lock()
        # Persisted across reloads so an edit does not wipe the strategy's own
        # bookkeeping (counters, timers, last decision…).
        self._state: dict[str, Any] = {}
        self._last_requests: dict[tuple[str, str], Request] = {}
        self._worker: threading.Thread | None = None
        self._cycles = 0

    # --------------------------------------------------------------- status

    @property
    def path(self) -> Path:
        return self._path

    @property
    def sha(self) -> str:
        return self._sha

    @property
    def suspended(self) -> bool:
        return self._suspended

    def state(self) -> str:
        if self._load_error:
            return STATUS_ERROR
        if self._suspended:
            return STATUS_SUSPENDED
        if self._module is None:
            return STATUS_MISSING
        if self._errors:
            return STATUS_ERROR
        return STATUS_OK

    def core(self) -> tuple[Any, ...]:
        """The few fields whose change must republish the mirror immediately.

        Cheap on purpose: the collector calls this on every reconciliation tick
        (as often as every 2 s while a hold is active), whereas :meth:`status`
        copies the log ring and is only built when actually publishing.
        """
        return (self.state(), self._sha, self._errors, self._last_error)

    def status(self, *, log_limit: int | None = None) -> dict[str, Any]:
        """Snapshot for the setpoint mirror / web editor."""
        state = self.state()
        return {
            "state": state,
            "sha": self._sha,
            "path": str(self._path),
            "errors": self._errors,
            "cycles": self._cycles,
            "last_error": self._last_error or self._load_error,
            "last_ok": self._last_ok.strftime("%Y-%m-%dT%H:%M:%S") if self._last_ok else "",
            "last_run": self._last_run.strftime("%Y-%m-%dT%H:%M:%S") if self._last_run else "",
            "duration_ms": round(self._last_duration_ms, 1),
            "logs": self.logs(limit=log_limit),
        }

    def logs(self, *, limit: int | None = None) -> list[dict[str, str]]:
        with self._logs_lock:
            rows = list(self._logs)
        return rows if limit is None else rows[-limit:]

    def _push_log(self, level: str, message: str) -> None:
        with self._logs_lock:
            self._logs.append(
                {
                    "ts": datetime.now().strftime("%H:%M:%S"),
                    "level": level,
                    "msg": message,
                }
            )

    # ---------------------------------------------------------------- loading

    def source(self) -> str:
        """Current script text ('' when the file is missing/unreadable)."""
        try:
            return self._path.read_text(encoding="utf-8")
        except OSError:
            return ""

    def install(self, text: str) -> tuple[bool, str]:
        """Validate + write a new script, then load it.

        Returns ``(ok, message)``. On a syntax error nothing is written and the
        currently loaded script keeps running — the whole point of validating
        before installing.
        """
        if len(text.encode("utf-8")) > MAX_SCRIPT_BYTES:
            return False, f"script trop volumineux (> {MAX_SCRIPT_BYTES} octets)"
        try:
            compile(text, str(self._path), "exec")
        except SyntaxError as exc:
            return False, "Erreur de syntaxe — " + format_syntax_error(exc, text)
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._path.with_suffix(self._path.suffix + ".tmp")
            tmp.write_text(text, encoding="utf-8")
            tmp.replace(self._path)
        except OSError as exc:
            return False, f"écriture impossible ({exc})"
        ok, message = self.reload(force=True)
        return ok, message

    def ensure_file(self) -> None:
        """Install the shipped sample script when no script exists yet."""
        if self._path.is_file() or self._sample_path is None:
            return
        try:
            text = Path(self._sample_path).read_text(encoding="utf-8")
        except OSError as exc:
            log.warning("Strategy sample %s unreadable: %s", self._sample_path, exc)
            return
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._path.write_text(text, encoding="utf-8")
        log.info("Strategy script created from sample: %s", self._path)

    def reload(self, *, force: bool = False) -> tuple[bool, str]:
        """(Re)load the script if the file changed. Clears the error ladder."""
        try:
            st = self._path.stat()
            stamp = (st.st_mtime, st.st_size)
        except OSError:
            if self._module is not None or force:
                log.warning("Strategy script %s disappeared", self._path)
            self._module = None
            self._sha = ""
            self._source_stamp = None
            self._load_error = f"script introuvable ({self._path})"
            return False, self._load_error
        if not force and stamp == self._source_stamp and self._module is not None:
            return True, ""
        text = self.source()
        self._source_stamp = stamp
        self._sha = sha256(text)
        try:
            code = compile(text, str(self._path), "exec")
        except SyntaxError as exc:
            self._load_error = "Erreur de syntaxe — " + format_syntax_error(exc, text)
            self._module = None
            self._push_log("error", self._load_error.splitlines()[0])
            log.error("Strategy syntax error: %s", self._load_error)
            return False, self._load_error
        module = types.ModuleType("smartcampus_site_strategy")
        module.__file__ = str(self._path)
        try:
            exec(code, module.__dict__)  # noqa: S102 — operator-authored site script
        except Exception:
            self._load_error = "Erreur au chargement —\n" + traceback.format_exc(limit=6)
            self._module = None
            self._push_log("error", "erreur au chargement du script")
            log.exception("Strategy module failed to load")
            return False, self._load_error
        if not callable(getattr(module, "step", None)):
            self._load_error = "le script doit définir une fonction step(ems)"
            self._module = None
            self._push_log("error", self._load_error)
            return False, self._load_error
        self._module = module
        self._load_error = ""
        self._errors = 0
        self._suspended = False
        self._last_error = ""
        self._last_requests = {}
        self._push_log("info", f"script chargé ({self._sha[:8]})")
        log.info("Strategy loaded: %s (sha %s)", self._path, self._sha[:12])
        setup = getattr(module, "setup", None)
        if callable(setup):
            try:
                setup(_SetupProxy(self))
            except Exception:
                detail = traceback.format_exc(limit=6)
                self._push_log("error", "setup() a échoué")
                log.exception("Strategy setup() failed")
                return False, "setup() a échoué —\n" + detail
        return True, f"script chargé ({self._sha[:8]})"

    def resume(self) -> tuple[bool, str]:
        """Clear a suspension without touching the file (web « Relancer »)."""
        self._errors = 0
        self._suspended = False
        self._last_error = ""
        return self.reload(force=True)

    # ----------------------------------------------------------------- running

    def run(self, ctx: StrategyContext) -> RunResult:
        """Execute one ``step(ems)`` under the time budget."""
        self.reload()
        self._cycles += 1
        self._last_run = datetime.now()
        if self._module is None:
            return RunResult({}, ok=False, error=self._load_error or "aucun script chargé")
        if self._suspended:
            return RunResult({}, ok=False, error=self._last_error or "stratégie suspendue")
        if self._worker is not None and self._worker.is_alive():
            # A previous cycle is still stuck; do not pile threads up.
            return self._fail("le cycle précédent n'est pas terminé (script bloqué ?)", {})

        ctx.state = self._state
        box: dict[str, Any] = {}
        started = time.monotonic()

        def target() -> None:
            try:
                self._module.step(ctx)  # type: ignore[union-attr]
            except BaseException as exc:  # noqa: BLE001 — report anything
                box["error"] = exc
                box["traceback"] = traceback.format_exc(limit=8)

        worker = threading.Thread(target=target, name="ems-strategy", daemon=True)
        self._worker = worker
        worker.start()
        worker.join(self._timeout)
        duration_ms = (time.monotonic() - started) * 1000.0
        self._last_duration_ms = duration_ms

        for level, message in ctx.logs:
            self._push_log(level, message)

        if worker.is_alive():
            return self._fail(
                f"step() a dépassé {self._timeout:g} s — cycle abandonné", ctx.requests,
                duration_ms=duration_ms,
            )
        self._worker = None
        if "error" in box:
            detail = f"{type(box['error']).__name__}: {box['error']}"
            self._push_log("error", detail)
            log.error("Strategy step() failed: %s\n%s", detail, box.get("traceback", ""))
            return self._fail(detail + "\n" + str(box.get("traceback", "")), ctx.requests,
                              duration_ms=duration_ms)

        self._errors = 0
        self._last_error = ""
        self._last_ok = datetime.now()
        self._last_requests = dict(ctx.requests)
        return RunResult(
            dict(ctx.requests),
            ok=True,
            duration_ms=duration_ms,
            interval_request=ctx.interval_request,
            logs=list(ctx.logs),
        )

    def _fail(
        self,
        error: str,
        requests: dict[tuple[str, str], Request],
        *,
        duration_ms: float = 0.0,
    ) -> RunResult:
        """Apply the error ladder: hold, then suspend."""
        self._errors += 1
        self._last_error = error
        if self._errors >= self._max_errors:
            if not self._suspended:
                log.error(
                    "Strategy suspended after %d consecutive failures — every "
                    "auto control is released", self._errors,
                )
                self._push_log("error", f"stratégie suspendue après {self._errors} échecs")
            self._suspended = True
            self._last_requests = {}
            return RunResult({}, ok=False, error=error, duration_ms=duration_ms)
        # Fail-safe hold: keep the last good request set for one more cycle.
        self._push_log("warning", f"échec {self._errors}/{self._max_errors} — consignes maintenues")
        return RunResult(dict(self._last_requests), ok=False, error=error, duration_ms=duration_ms)


class _SetupProxy:
    """Tiny object handed to ``setup(ems)``: logging + persistent state only.

    ``setup`` runs at load time, outside a cycle, so there is no telemetry to
    read and no setpoint to request yet.
    """

    def __init__(self, runtime: StrategyRuntime) -> None:
        self._runtime = runtime
        self.state = runtime._state

    def log(self, message: str, level: str = "info") -> None:
        self._runtime._push_log(str(level), str(message)[:500])
        log.info("[strategy setup] %s", message)
