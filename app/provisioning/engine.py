"""ProvisioningEngine: runs one application's provisioning across many devices with controlled concurrency.

  * per-device state machine (statemachine.DeviceRun) - state is never advanced just because a command did not raise,
  * a worker pool: at most `concurrency` devices at once (default 4, clamped 1-8), plus an engine-wide cap, entirely
    separate from the remote-command concurrency,
  * pause / resume / cancel / retry-failed,
  * devices that need a person are PARKED (REQUIRES_USER_ACTION) and release their worker slot; an operator checkpoint
    resumes them through the same pool,
  * persistent status (provisioning_status) holds state words and timestamps only.

The engine knows nothing about Netflix, Apple TV or Android TV: provisioners and strategies do.
"""
from __future__ import annotations

import asyncio
import itertools
import logging
import time
from collections import deque
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Deque, Dict, List, Optional, Tuple

from app.services.redaction import redact

from .base import AppInfo, ApplicationProvisioner, Outcome, RunCancelled, RunContext
from .handle import DeviceHandle, Executor, ObservationUnavailable, PrimitiveFailed
from .model import TERMINAL, InvalidTransition, ProvState, RunStatus
from .statemachine import DeviceRun

log = logging.getLogger("atvfc.provisioning")

MIN_CONCURRENCY, MAX_CONCURRENCY, DEFAULT_CONCURRENCY = 1, 8, 4
GLOBAL_CAP = 8
MAX_ATTEMPTS = 5
KEEP_OPERATIONS = 20
CODE_TTL = timedelta(hours=24)


def clamp_concurrency(n: Optional[int]) -> int:
    try:
        n = int(n) if n is not None else DEFAULT_CONCURRENCY
    except (TypeError, ValueError):
        n = DEFAULT_CONCURRENCY
    return max(MIN_CONCURRENCY, min(MAX_CONCURRENCY, n))


class Operation:
    def __init__(self, op_id: int, app: AppInfo, concurrency: int, runs: List[DeviceRun]) -> None:
        self.id, self.app, self.concurrency = op_id, app, concurrency
        self.runs: Dict[int, DeviceRun] = {r.device_id: r for r in runs}
        self.queue: Deque[Tuple[int, str, Any]] = deque((r.device_id, "run", None) for r in runs)
        self.tasks: Dict[int, "asyncio.Task[None]"] = {}
        self.pump: Optional["asyncio.Task[None]"] = None
        self.paused = False
        self.cancelled = False
        self._go = asyncio.Event()
        self._go.set()
        self.created = datetime.now(timezone.utc).isoformat(timespec="seconds")
        self.peak_running = 0                       # for the concurrency tests / diagnostics
        self.prior: Dict[int, Optional[str]] = {}

    async def wait_unpaused(self) -> None:
        await self._go.wait()

    @property
    def state(self) -> str:
        if self.cancelled:
            return "cancelled"
        if self.paused:
            return "paused"
        busy = any(not r.terminal and not r.parked for r in self.runs.values())
        if busy:
            return "running"
        return "needs_attention" if any(r.parked for r in self.runs.values()) else "completed"

    def snapshot(self) -> Dict[str, Any]:
        rs = list(self.runs.values())
        n = lambda f: sum(1 for r in rs if f(r))  # noqa: E731
        summary = {"successful": n(lambda r: r.state == ProvState.SUCCESS),
                   "in_progress": n(lambda r: not r.terminal and not r.parked),
                   "requires_attention": n(lambda r: r.parked),
                   "failed": n(lambda r: r.state == ProvState.FAILED),
                   "cancelled": n(lambda r: r.state == ProvState.CANCELLED)}
        return {"id": self.id, "app_id": self.app.app_id, "app_name": self.app.name, "state": self.state,
                "concurrency": self.concurrency, "created": self.created, "total": len(rs),
                "complete": n(lambda r: r.terminal), "summary": summary,
                "devices": [r.to_dict() for r in sorted(rs, key=lambda r: r.name.lower())]}


class ProvisioningEngine:
    def __init__(self, *, db: Any, provisioners: Dict[str, ApplicationProvisioner], executor: Executor,
                 app_info: Callable[[str], AppInfo], device_info: Callable[[int], Optional[Dict[str, Any]]],
                 vault: Any = None, default_concurrency: int = DEFAULT_CONCURRENCY,
                 sleep: Callable[[float], Any] = asyncio.sleep,
                 account_for: Optional[Callable[[int, str], Optional[Dict[str, Any]]]] = None,
                 recorder: Any = None,
                 credential_gate: Optional[Callable[[str, Optional[Dict[str, Any]]], Tuple[bool, str]]] = None) -> None:
        self.db, self.provisioners, self._executor = db, provisioners, executor
        self._app_info, self._device_info, self.vault = app_info, device_info, vault
        self.default_concurrency = clamp_concurrency(default_concurrency)
        self._sleep = sleep
        self._account_for, self._rec, self._credential_gate = account_for, recorder, credential_gate
        self._ids = itertools.count(1)
        self.ops: Dict[int, Operation] = {}
        self._global = asyncio.Semaphore(GLOBAL_CAP)
        self._running_now = 0

    # ------------------------------------------------------------------ lifecycle
    def start(self, app_id: str, device_ids: List[int], concurrency: Optional[int] = None) -> Operation:
        prov = self.provisioners.get(app_id)
        if prov is None:
            raise KeyError(app_id)
        app = self._app_info(app_id)
        runs: List[DeviceRun] = []
        for did in dict.fromkeys(device_ids):
            d = self._device_info(did)
            if d is None:
                continue
            runs.append(DeviceRun(did, d["room_name"], d["provider"], app_id))
        op = Operation(next(self._ids), app, clamp_concurrency(concurrency if concurrency else self.default_concurrency), runs)
        self.ops[op.id] = op
        for old in sorted(self.ops)[:-KEEP_OPERATIONS]:
            self.ops.pop(old, None)
        self._ensure_pump(op)
        return op

    def live_state(self, device_id: int, app_id: str) -> Optional[str]:
        """What an operation is doing with this device and application right now: PROVISIONING, VERIFYING, PARKED or None."""
        for oid in sorted(self.ops, reverse=True):
            op = self.ops[oid]
            if op.app.app_id != app_id or op.cancelled:
                continue
            r = op.runs.get(device_id)
            if r is None or r.terminal:
                continue
            if r.parked:
                return "PARKED"
            return "VERIFYING" if r.state == ProvState.VERIFYING else "PROVISIONING"
        return None

    def get(self, op_id: int) -> Optional[Operation]:
        return self.ops.get(op_id)

    def latest(self, app_id: Optional[str] = None) -> Optional[Operation]:
        for oid in sorted(self.ops, reverse=True):
            if app_id is None or self.ops[oid].app.app_id == app_id:
                return self.ops[oid]
        return None

    def pause(self, op: Operation) -> None:
        if not op.cancelled:
            op.paused = True
            op._go.clear()

    def resume(self, op: Operation) -> None:
        op.paused = False
        op._go.set()
        self._ensure_pump(op)

    async def cancel(self, op: Operation) -> None:
        op.cancelled, op.paused = True, False
        op._go.set()
        op.queue.clear()
        for t in list(op.tasks.values()):
            t.cancel()
        if op.tasks:
            await asyncio.gather(*op.tasks.values(), return_exceptions=True)
        for r in op.runs.values():
            if not r.terminal:
                r.transition(ProvState.CANCELLED, "Cancelled by the operator")
                self._persist_cancel(op, r)

    def retry_failed(self, op: Operation) -> int:
        """Re-queue FAILED devices (never successful, parked or cancelled ones). Bounded by MAX_ATTEMPTS."""
        n = 0
        for r in op.runs.values():
            if r.state == ProvState.FAILED and r.attempts < MAX_ATTEMPTS:
                r.transition(ProvState.QUEUED, "Retry")
                op.queue.append((r.device_id, "run", None))
                n += 1
        if n:
            op.cancelled = False
            self._ensure_pump(op)
        return n

    def answer(self, op: Operation, device_id: int, answer: str, data: Optional[Dict[str, Any]] = None) -> DeviceRun:
        """The operator's answer to a checkpoint. Resumes the parked device through the worker pool."""
        run = op.runs.get(device_id)
        if run is None:
            raise KeyError(device_id)
        if not run.parked:
            raise InvalidTransition("this device is not waiting for an answer")
        op.queue.append((device_id, "resume", (answer, data or {})))
        run.detail = "Answer received"
        self._ensure_pump(op)
        return run

    # ------------------------------------------------------------------ pump
    def _ensure_pump(self, op: Operation) -> None:
        if op.pump is None or op.pump.done():
            op.pump = asyncio.create_task(self._pump(op))

    async def _pump(self, op: Operation) -> None:
        pending: set = set()
        try:
            while not op.cancelled:
                await op.wait_unpaused()
                while op.queue and len(pending) < op.concurrency and not op.paused and not op.cancelled:
                    did, mode, payload = op.queue.popleft()
                    t = asyncio.create_task(self._device_task(op, op.runs[did], mode, payload))
                    op.tasks[did] = t
                    pending.add(t)
                    op.peak_running = max(op.peak_running, len(pending))
                if not pending:
                    if not op.queue:
                        break
                    continue
                done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED, timeout=0.2)
                for t in done:
                    for k, v in list(op.tasks.items()):
                        if v is t:
                            op.tasks.pop(k, None)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            log.exception("provisioning pump failed")

    async def _device_task(self, op: Operation, run: DeviceRun, mode: str, payload: Any) -> None:
        async with self._global:
            await self._run_device(op, run, mode, payload)

    # ------------------------------------------------------------------ one device
    def _context(self, op: Operation, run: DeviceRun) -> RunContext:
        handle = DeviceHandle(run.device_id, run.provider, self._executor, sleep=self._sleep)
        run._handle = handle                                    # type: ignore[attr-defined]  (kept for the report)

        async def gate() -> None:
            if op.cancelled:
                raise RunCancelled()
            await op.wait_unpaused()
            if op.cancelled:
                raise RunCancelled()

        def observe(kind: str, value: str, source: str = "automatic") -> None:
            self.db.add_observation(run.device_id, op.app.app_id, kind, value, source)

        def record_code(**kw: Any) -> None:
            mins = kw.get("expires_minutes")
            exp = (datetime.now(timezone.utc) + timedelta(minutes=int(mins))).isoformat(timespec="seconds") if mins else kw.get("expires_at")
            self.db.add_device_code(run.device_id, op.app.app_id, kw.get("user_code"), verification_uri=kw.get("verification_uri"),
                                    verification_uri_complete=kw.get("verification_uri_complete"), expires_at=exp,
                                    retrieval_method=kw.get("retrieval_method", "UNKNOWN"))
            if self._rec:
                self._rec.code_recorded(run, mins)

        acct = run.account
        ref = (acct or {}).get("secret_ref")
        reveal = (lambda: self.vault.reveal_ref(ref)) if (ref and self.vault is not None and self.vault.available) else None
        gate_fn = (lambda: self._credential_gate(run.provider, acct)) if self._credential_gate is not None else None
        return RunContext(run, op.app, handle, credentials_configured=bool(ref), gate=gate, observe=observe,
                          record_code=record_code, reveal=reveal, account=acct, credential_gate=gate_fn)

    async def _run_device(self, op: Operation, run: DeviceRun, mode: str, payload: Any) -> None:
        prov = self.provisioners[op.app.app_id]
        strategy = prov.strategy_for(run.provider)
        ctx = self._context(op, run)
        if mode == "run":
            run.attempts += 1
            run.account = self._account_for(run.device_id, op.app.app_id) if self._account_for else None
            run.credentials_sent = False
            if self._rec:
                self._rec.begin(run, run.account, op.id)
            prior = self.db.get_prov_status(run.device_id, op.app.app_id)
            op.prior[run.device_id] = prior["state"] if prior else None
            self._persist(op, run, RunStatus.PROVISIONING, attempt=True)
        try:
            await ctx.gate()
            if strategy is None:
                if run.state == ProvState.QUEUED:
                    run.transition(ProvState.FAILED, f"{prov.display_name} cannot be provisioned on this platform yet", error_code="UNSUPPORTED_PLATFORM")
                outcome = Outcome.failed("UNSUPPORTED_PLATFORM", run.detail)
                self._persist(op, run, RunStatus.FAILED, error_code="UNSUPPORTED_PLATFORM")
                return
            if mode == "resume":
                answer, data = payload
                outcome = await strategy.resume(ctx, answer, data)
            else:
                outcome = await strategy.run(ctx)
            self._apply(op, run, outcome)
        except (RunCancelled, asyncio.CancelledError):
            if not run.terminal:
                with _quiet():
                    run.transition(ProvState.CANCELLED, "Cancelled by the operator")
                self._persist_cancel(op, run)
            if op.cancelled:
                return
            raise
        except ObservationUnavailable as exc:
            self._apply(op, run, Outcome.action(
                "This device cannot report what the application is showing. Look at the television and confirm what is displayed.",
                message=redact(str(exc))))
        except PrimitiveFailed as exc:
            self._fail(op, run, exc.code, exc.message)
        except InvalidTransition as exc:                       # a strategy tried to skip a step: a bug, never a success
            log.error("provisioning state error on %s: %s", run.name, exc)
            self._fail(op, run, "INTERNAL_STATE_ERROR", "The provisioning workflow tried an invalid step")
        except Exception as exc:  # noqa: BLE001 - one device never stops the others; the message is redacted, type only
            log.warning("provisioning of %s failed unexpectedly: %s", run.name, redact(f"{type(exc).__name__}: {exc}"))
            self._fail(op, run, "UNEXPECTED", f"Unexpected error ({type(exc).__name__})")

    def _fail(self, op: Operation, run: DeviceRun, code: str, message: str) -> None:
        if self._rec:
            self._rec.failed(run, code, redact(message))
        if not run.terminal:
            with _quiet():
                run.transition(ProvState.FAILED, redact(message), error_code=code)
        self._persist(op, run, RunStatus.FAILED, error_code=code)

    def _apply(self, op: Operation, run: DeviceRun, outcome: Outcome) -> None:
        if outcome.kind == "success":
            run.verified_by = outcome.verified_by
            run.transition(ProvState.SUCCESS, redact(outcome.message))
            self._persist(op, run, RunStatus.PROVISIONED, success=True, confirmed_by=outcome.verified_by)
            if self._rec:
                self._rec.success(run)
        elif outcome.kind == "requires_action":
            run.transition(ProvState.REQUIRES_USER_ACTION, redact(outcome.message))
            run.checkpoint = outcome.checkpoint
            if self._rec:
                self._rec.parked(run, outcome)
            hint = outcome.status if outcome.status in RunStatus.__members__ else "REQUIRES_ACTION"
            self._persist(op, run, RunStatus(hint), note=redact(outcome.message))
        else:
            self._fail(op, run, outcome.code or "FAILED", outcome.message)

    # ------------------------------------------------------------------ persistence (state words only)
    def _persist(self, op: Operation, run: DeviceRun, status: RunStatus, *, attempt: bool = False, success: bool = False,
                 error_code: Optional[str] = None, confirmed_by: Optional[str] = None, note: str = "") -> None:
        try:
            self.db.set_prov_status(run.device_id, op.app.app_id, status.value, attempt=attempt, success=success,
                                    error_code=error_code, confirmed_by=confirmed_by, note=note)
        except Exception:  # noqa: BLE001 - bookkeeping must never break a run
            log.exception("could not store provisioning status")

    def _persist_cancel(self, op: Operation, run: DeviceRun) -> None:
        if self._rec:
            self._rec.cancelled(run)
        prior = op.prior.get(run.device_id)
        self._persist(op, run, RunStatus(prior) if prior in RunStatus.__members__ else RunStatus.UNKNOWN, note="Cancelled")

    def set_status_from_answer(self, op: Operation, run: DeviceRun, status: RunStatus, *, confirmed_by: str = "operator",
                               success: bool = False, error_code: Optional[str] = None, note: str = "") -> None:
        self._persist(op, run, status, success=success, confirmed_by=confirmed_by, error_code=error_code, note=note)

    def purge_codes(self) -> int:
        return self.db.purge_device_codes((datetime.now(timezone.utc) - CODE_TTL).isoformat(timespec="seconds"))


class _quiet:
    def __enter__(self) -> None:
        return None

    def __exit__(self, et, ev, tb) -> bool:
        return et is InvalidTransition
