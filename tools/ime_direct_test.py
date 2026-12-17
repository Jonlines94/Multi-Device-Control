#!/usr/bin/env python3
"""
Google TV IME engineering test - androidtvremote2 USED DIRECTLY, bypassing the Fleet Controller keyboard abstraction.

Purpose: decide whether a text-input failure is OUR CODE or androidtvremote2 / device behaviour.
It uses the controller's existing pairing credential (read-only), constructs AndroidTVRemote itself with enable_ime=True,
connects, listens for the TV's IME messages while you open the native Google TV Search, then calls the library's send_text().

    python tools/ime_direct_test.py 10.48.52.40
    python tools/ime_direct_test.py 10.48.52.40 --listen 20
    python tools/ime_direct_test.py 10.48.52.40 --no-send                   (listen only)
    python tools/ime_direct_test.py 10.48.52.40 --seed-field-counter        (EXPERIMENT, see below)

Steps: connect -> wait for IME state (you open Google TV Search on the television) -> send_text("GOOGLE TV TEST") -> look at the TV.
send_text() is called only once the TV has supplied IME counters (a RemoteImeBatchEdit); otherwise the tool prints IME SESSION NOT READY and sends nothing,
unless you pass --force-send (to prove whether the TV ignores a send made with uninitialised counters).
While it runs, also watch the television for "Use keyboard on mobile device screen" and for the normal on-TV keyboard.
--delete N   after the text, send N real Delete key presses (KEYCODE_DEL) so you can see whether one character is removed per press.

Safety: it prints message TYPES, counters and lengths only. It does not enable the library's own debug log (that log prints the
text field's contents and the text we send). Google Cast is not used. No ADB.

--seed-field-counter  EXPERIMENT. androidtvremote2 0.3.2 fills the field counter that send_text() uses ONLY from a RemoteImeBatchEdit, and
                      ignores the counter_field of a RemoteImeShowRequest. If the TV sent a show request but no batch edit, this copies that
                      counter into the library before sending. It is a hypothesis to test, not product behaviour: the controller itself does not do it.
"""
from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path
from typing import Any, Callable, Dict, Optional

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

TEXT = "GOOGLE TV TEST"


def _ready_block(remote, st, out) -> bool:
    from app.providers import android_ime
    ok, why = android_ime.ready(remote)
    lib = android_ime.library_counters(remote)
    out("")
    out(f"IME READY: {'YES' if ok else 'NO'}")
    out(f"IME COUNTER: {lib['ime_counter'] if st and st.batch_edits else 'unavailable (library value ' + str(lib['ime_counter']) + ', never set by the TV)'}")
    out(f"FIELD COUNTER: {lib['field_counter'] if st and st.batch_edits else 'unavailable (library value ' + str(lib['field_counter']) + ', never set by the TV)'}")
    out(f"TEXT FIELD SIGNAL: {'RECEIVED' if st and st.field_status_received else 'NOT RECEIVED'}")
    if not ok:
        out(f"IME SESSION NOT READY - {android_ime.READY_TEXT.get(why, why)}")
    return ok


def _print_new(tl, seen: int, out: Callable[[str], None]) -> int:
    for e in tl.since(seen):
        out(f"  {e['time']}  {e['kind']}  {e['detail']}")
        seen = e["seq"]
    return seen


async def run_direct(ip: str, store, *, listen: float = 15.0, text: str = TEXT, send: bool = True, seed: bool = False,
                     force: bool = False, delete: int = 0, method: str = "A", profile: str = "default",
                     remote_factory: Optional[Callable[..., Any]] = None, out: Callable[[str], None] = print,
                     poll: float = 0.25) -> Dict[str, Any]:
    from app.providers import android_ime
    hit = store.lookup_ip(ip)
    if not hit:
        out(f"No pairing credential is stored for {ip}. Pair it in the Fleet Controller first.")
        return {"ok": False, "reason": "NO_CREDENTIAL"}
    ref = hit[0]
    paths = store.paths_ref(ref)
    ok, why = store.validate(ref)
    if not paths or not ok:
        out(f"The stored credential for {ip} cannot be used ({why}).")
        return {"ok": False, "reason": "CREDENTIAL_INVALID"}
    if remote_factory is None:
        from androidtvremote2 import AndroidTVRemote
        remote_factory = AndroidTVRemote
    android_ime.install_observer()
    tl = android_ime.Timeline()
    android_ime.SINKS[ip] = tl
    out(f"androidtvremote2 {android_ime.library_version()}  credential ref {ref}")
    remote = remote_factory("Streaming Device Fleet Controller (direct IME test)", paths[0], paths[1], ip, enable_ime=True, enable_voice=(profile == "reference"))
    result: Dict[str, Any] = {"ok": False}
    try:
        await asyncio.wait_for(remote.async_connect(), 15)
    except Exception as exc:  # noqa: BLE001 - the exact class is the finding
        out(f"CONNECT FAILED: {type(exc).__name__} - {exc}")
        return {"ok": False, "reason": "CONNECT_FAILED", "exception": type(exc).__name__}
    try:
        out("REMOTE V2 CONNECTED (authenticated)")
        proto = getattr(remote, "_remote_message_protocol", None)
        out(f"enable_ime passed to AndroidTVRemote: True")
        out(f"features requested / TV supports / active: see timeline; active now = {android_ime.features_text(getattr(proto, '_active_features', 0))}")
        out(f"IME negotiated: {android_ime.negotiated(remote)}   (library _active_features bit 4)")
        out(f"send_text available: {'YES' if hasattr(remote, 'send_text') else 'NO'}")
        out(f"WAITING FOR TEXT FIELD for {listen:.0f} s - open the native Google TV Search on the television now")
        seen = _print_new(tl, 0, out)
        end = asyncio.get_running_loop().time() + listen
        while asyncio.get_running_loop().time() < end:
            await asyncio.sleep(poll)
            seen = _print_new(tl, seen, out)
        st = android_ime.state_of(remote)
        lib = android_ime.library_counters(remote)
        out(f"IME show request received: {'YES' if st and st.show_requests else 'NO'}   "
            f"text field status received: {'YES' if st and st.field_status_received else 'NO'}   "
            f"key inject: {'YES' if st and st.key_injects else 'NO'}   batch edit: {'YES' if st and st.batch_edits else 'NO'}")
        out(f"counters from the TV: field={st.field_counter if st else None}  ime={st.ime_counter if st else None}")
        out(f"counters the library will use: ime={lib['ime_counter']} field={lib['field_counter']}")
        result.update(show_request=bool(st and st.show_requests), field_status=bool(st and st.field_status_received),
                      batch_edit=bool(st and st.batch_edits), library_counters=lib)
        if seed and st and st.field_counter is not None and not st.batch_edits:
            remote._remote_message_protocol.ime_field_counter = st.field_counter
            out(f"EXPERIMENT: library field counter set to {st.field_counter} from the show request")
            result["seeded"] = True
        ready = _ready_block(remote, st, out)
        result["ime_ready"] = ready
        if send and not ready and not force and not (seed and st and st.show_requests):
            out("Nothing was sent. (--force-send sends anyway to test a TV that ignores uninitialised counters; "
                "--seed-field-counter uses the show request's counter.)")
            send = False
            result["sent"] = False
        if send:
            mark = tl.seq
            lib = android_ime.library_counters(remote)
            out(f"IME counter used: {lib['ime_counter']}   Field counter used: {lib['field_counter']}   Text length: {len(text)}")
            try:
                if method == "A":
                    remote.send_text(text)
                    out(f"send_text() returned normally ({len(text)} characters). It only queues the message; the protocol has no acknowledgement.")
                else:
                    from app.providers import android_transport as tr
                    if text not in tr.ALLOWED_TEXTS:
                        raise tr.TransportRefused("TEXT_NOT_ALLOWED", "only the engineering test texts can be used with --method " + method)
                    if method == "C":
                        steps = tr.key_steps(text)
                        for code, direction in steps:
                            remote.send_key_command(code, direction)
                            await asyncio.sleep(0.08)
                        out(f"Test C: {len(steps)} key events sent for {len(text)} characters (no IME batch edit).")
                    else:
                        p = tr.plan(method, text, android_ime.snapshot(remote, True))
                        proto = remote._remote_message_protocol
                        proto._reset_idle_disconnect_task()
                        proto._send_message(tr.build(p, text))
                        out(f"Test {method}: IME batch edit sent: ime={p['ime_counter']} field={p['field_counter']} start={p['start']} end={p['end']} chars={len(text)}")
                result["sent"] = True
            except Exception as exc:  # noqa: BLE001
                out(f"send RAISED {type(exc).__name__}: {exc}")
                result.update(sent=False, exception=type(exc).__name__)
            else:
                await asyncio.sleep(3)
                seen = _print_new(tl, seen, out)
                after = [e for e in tl.since(mark) if e["kind"].startswith("RemoteIme") or e["kind"] in ("RemoteError", "CONNECTION CLOSED")]
                out(f"After the send the TV produced: {', '.join(e['kind'] for e in after) or 'nothing'}")
                lib2 = android_ime.library_counters(remote)
                out(f"Counters afterwards: ime={lib2['ime_counter']} field={lib2['field_counter']}"
                    + ("   (changed)" if lib2 != lib else "   (unchanged)"))
                result["tv_responded"] = bool(after)
                result["errors"] = [e["kind"] for e in after if e["kind"] == "RemoteError"]
                out("NOW LOOK AT THE TELEVISION: is 'GOOGLE TV TEST' in the search field?  (Hardware display is the only pass condition.)")
                if delete:
                    out(f"Sending {delete} Delete key press(es) (KEYCODE_DEL) - count the characters that disappear.")
                    for _ in range(delete):
                        remote.send_key_command("DEL", "SHORT")
                        await asyncio.sleep(0.4)
                    result["deleted"] = delete
        result["ok"] = True
    finally:
        remote.disconnect()
        android_ime.SINKS.pop(ip, None)
    return result


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("ip")
    ap.add_argument("--listen", type=float, default=15.0, help="seconds to wait for IME messages before sending (default 15)")
    ap.add_argument("--text", default=TEXT, help="text to send (default GOOGLE TV TEST)")
    ap.add_argument("--no-send", action="store_true", help="listen only")
    ap.add_argument("--seed-field-counter", action="store_true", help="EXPERIMENT, see --help header")
    ap.add_argument("--force-send", action="store_true", help="send even if the TV has supplied no IME counters")
    ap.add_argument("--method", default="A", help="A (library send_text, default), B1 B2 B3 B4 B5 (explicit IME batch edit variants), C (key events); see docs/ANDROID_IME.md")
    ap.add_argument("--profile", default="default", choices=["default", "reference"], help="Remote v2 feature profile offered to the TV (reference adds VOICE like the reference libraries)")
    ap.add_argument("--print-paths", action="store_true", help="print the stored certificate/key FILE PATHS for this IP (for tools/reference_remote_test) and exit")
    ap.add_argument("--delete", type=int, default=0, help="afterwards send N Delete key presses")
    a = ap.parse_args(argv)
    from app import config
    from app.providers.android import CredentialStore
    store = CredentialStore(config.ANDROID_CREDENTIALS_DIR)
    if a.print_paths:
        hit = store.lookup_ip(a.ip)
        paths = store.paths_ref(hit[0]) if hit else None
        if not paths:
            print(f"No pairing credential is stored for {a.ip}.")
            return 1
        print(f"--cert {paths[0]} --key {paths[1]}")
        return 0
    res = asyncio.run(run_direct(a.ip, store, listen=a.listen, text=a.text, send=not a.no_send, seed=a.seed_field_counter, force=a.force_send, delete=a.delete, method=a.method.upper(), profile=a.profile))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
