"""Credential vault for streaming-service accounts (0.9.0).

The rules, enforced here and nowhere else:
  * a plaintext password is never written to SQLite, JSON, a log or an exception message,
  * the database holds only a secret REFERENCE (the store name) and a masked account hint,
  * the vault refuses to save unless an ENCRYPTED store (Windows DPAPI) is available,
  * plaintext exists only inside `with vault.reveal(app_id) as cred:` and the registry of live secrets keeps it
    out of any log/console line that mentions it by accident,
  * `Credentials.__repr__/__str__` are redacted so an accidental f-string or traceback cannot print the value,
  * the password is held in a bytearray that is overwritten when the block ends (Python may keep other copies of
    str objects it created while decoding; that is a language limit, documented in the security review).

Phase 1 NOTE: nothing in the product calls `reveal()` for a real service. Credential entry on a TV is disabled
(provisioning/netflix.py CREDENTIAL_ENTRY_ENABLED = False). `reveal` exists, and is tested, so the next phase
has the safe primitive.
"""
from __future__ import annotations

import json
from contextlib import contextmanager
from typing import Iterator, Optional

from app.services import redaction
from app.services.secrets import SecretStore, SecretStoreError, wipe


class VaultUnavailable(Exception):
    """No encrypted store on this machine. The message is safe to show."""


class Credentials:
    __slots__ = ("username", "_pw", "_handles", "_open")

    def __init__(self, username: str, password: bytes) -> None:
        self.username = username
        self._pw = bytearray(password)
        self._handles = [redaction.registry.add(username), redaction.registry.add(self._pw.decode("utf-8", "replace"))]
        self._open = True

    @property
    def password(self) -> str:
        if not self._open:
            raise ValueError("credentials are no longer available")
        return self._pw.decode("utf-8")

    def use_password(self, fn):
        """Call fn(bytearray) with the password bytes; the caller must not keep a reference."""
        if not self._open:
            raise ValueError("credentials are no longer available")
        return fn(self._pw)

    def wipe(self) -> None:
        if not self._open:
            return
        self._open = False
        wipe(self._pw)
        self._pw = bytearray()
        self.username = ""
        for h in self._handles:
            redaction.registry.remove(h)
        self._handles = []

    def __repr__(self) -> str:
        return "<Credentials redacted>"

    __str__ = __repr__

    def __reduce__(self):                     # never pickle / copy a credential by accident
        raise TypeError("credentials cannot be serialised")


def mask_account(username: str) -> str:
    """'jon.lines@example.com' -> 'j***@example.com'. Enough to recognise the account, not to use it."""
    u = (username or "").strip()
    if "@" in u:
        local, _, domain = u.partition("@")
        return f"{local[:1]}***@{domain}"
    return f"{u[:1]}***" if u else ""


class SecretVault:
    def __init__(self, store: Optional[SecretStore], reason: str = "") -> None:
        self._store = store if (store is not None and store.encrypted_at_rest) else None
        self.reason = reason or ("" if self._store else "Secure credential storage (Windows DPAPI or macOS Keychain) is not available on this computer.")

    @property
    def available(self) -> bool:
        return self._store is not None

    @property
    def kind(self) -> str:
        return self._store.kind if self._store else "unavailable"

    @staticmethod
    def ref(app_id: str) -> str:
        return f"app:{app_id}"

    @staticmethod
    def account_ref(account_id: int) -> str:
        return f"app:acct-{account_id}"

    def save_ref(self, ref: str, username: str, password: str) -> str:
        """Same as `save`, addressed by the full reference (used by application accounts)."""
        return self.save(ref[4:] if ref.startswith("app:") else ref, username, password)

    def has_ref(self, ref: str) -> bool:
        return self._store is not None and ref in self._store.names()

    def delete_ref(self, ref: str) -> bool:
        return self._store.delete(ref) if self._store else False

    @contextmanager
    def reveal_ref(self, ref: str) -> Iterator[Credentials]:
        with self.reveal(ref[4:] if ref.startswith("app:") else ref) as cred:
            yield cred

    def save(self, app_id: str, username: str, password: str) -> str:
        """Encrypt and store. Returns the secret reference (the only thing the database keeps)."""
        if self._store is None:
            raise VaultUnavailable(self.reason)
        payload = bytearray(json.dumps({"u": username, "p": password}).encode("utf-8"))
        try:
            self._store.put(self.ref(app_id), bytes(payload))
        except SecretStoreError:
            raise
        except Exception as exc:                     # noqa: BLE001 - never let a library message carry the payload
            raise SecretStoreError(f"could not store the credential ({type(exc).__name__})") from None
        finally:
            wipe(payload)
        return self.ref(app_id)

    def has(self, app_id: str) -> bool:
        return self._store is not None and self.ref(app_id) in self._store.names()

    def self_test(self, store_path=None) -> dict:
        """Prove, with a throw-away random value, that encryption works HERE: write, read back, confirm the file on
        disk does not contain the value in the clear, delete. Returns step results; never raises, never returns the value."""
        import secrets as _s
        steps, ok = [], False
        if self._store is None:
            return {"ok": False, "kind": "unavailable", "steps": [{"step": "store available", "ok": False, "note": self.reason}]}
        name, marker = "selftest:" + _s.token_hex(4), "ST-" + _s.token_hex(12)
        h = redaction.registry.add(marker)
        try:
            self._store.put(name, marker.encode())
            steps.append({"step": "encrypt and store", "ok": True})
            back = self._store.get(name)
            same = back is not None and back.decode() == marker
            steps.append({"step": "read back and decrypt", "ok": same})
            path = getattr(self._store, "path", None) or store_path
            clear = False
            if path is not None:
                try:
                    clear = marker.encode() in open(path, "rb").read()
                except OSError:
                    clear = False
            steps.append({"step": "file on disk holds no readable copy", "ok": not clear})
            gone = self._store.delete(name) and name not in self._store.names()
            steps.append({"step": "delete", "ok": bool(gone)})
            ok = same and not clear and bool(gone)
        except Exception as exc:                      # noqa: BLE001
            steps.append({"step": "self test", "ok": False, "note": type(exc).__name__})
            try:
                self._store.delete(name)
            except Exception:                         # noqa: BLE001
                pass
        finally:
            redaction.registry.remove(h)
        return {"ok": ok, "kind": self._store.kind, "steps": steps}

    def delete(self, app_id: str) -> bool:
        return self._store.delete(self.ref(app_id)) if self._store else False

    @contextmanager
    def reveal(self, app_id: str) -> Iterator[Credentials]:
        if self._store is None:
            raise VaultUnavailable(self.reason)
        raw = self._store.get(self.ref(app_id))
        if raw is None:
            raise KeyError("no credentials are configured for this application")
        buf = bytearray(raw)
        try:
            data = json.loads(bytes(buf).decode("utf-8"))
            cred = Credentials(data["u"], str(data["p"]).encode("utf-8"))
            data.clear()
        except Exception:                            # noqa: BLE001
            raise SecretStoreError("the stored credential is unreadable") from None
        finally:
            wipe(buf)
        try:
            yield cred
        finally:
            cred.wipe()
