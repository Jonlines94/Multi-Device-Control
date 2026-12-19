"""Secret storage (0.9.0): Windows DPAPI (and, since 0.16.0, the macOS Keychain) for streaming-service credentials.

Scope: secrets THIS product creates and must keep: application-account credentials (e.g. a Netflix e-mail and
password the operator saves). Apple TV pairing credentials (pyatv FileStorage) and Google TV certificates are NOT
moved by this module; see docs/SECURITY_REVIEW.md for why and for the plan.

Layers:
  SecretStore    put / get / delete / names on named byte blobs.
  PlainFileStore  owner-only file, NOT encrypted. Never used for application credentials: the vault refuses it.
  MacKeychainStore  (0.16.0) AES-256-GCM with a random key kept in the macOS login Keychain.
  WindowsDpapiStore  CryptProtectData / CryptUnprotectData, scoped to the current Windows USER, with an
                 application-specific entropy value, UI forbidden, buffers wiped after use. ctypes only.
  (the vault, services/vault.py, sits on top and is what the rest of the product uses)

Honest status: the DPAPI backend has been exercised only through the injectable `_DpapiBackend` seam (the file
format, versioning, wiping and error handling are unit tested). The real CryptProtectData call has NOT run on
Windows in this build; tests/test_secrets.py contains a Windows-only round trip, and the first bench run is
listed in docs/APPLICATION_PROVISIONING.md.
"""
from __future__ import annotations

import base64
import json
import os
import re
from pathlib import Path
from typing import Dict, List, Optional, Protocol

from app import config

_NAME = re.compile(r"^[A-Za-z0-9._:-]{1,120}$")
ENTROPY = b"LinesDev.StreamingDeviceFleetController.secrets.v1"
ENVELOPE_VERSION = 1


class SecretStoreError(RuntimeError):
    """Never carries a secret value."""


def _check(name: str) -> str:
    if not _NAME.match(name or ""):
        raise SecretStoreError("secret names may only contain letters, digits and . _ : -")
    return name


def wipe(buf: "bytearray | memoryview | None") -> None:
    """Overwrite a mutable buffer in place (best effort: Python may have made other copies)."""
    if buf is None:
        return
    try:
        for i in range(len(buf)):
            buf[i] = 0
    except TypeError:
        pass


class SecretStore(Protocol):
    kind: str
    encrypted_at_rest: bool

    def put(self, name: str, value: bytes) -> None: ...
    def get(self, name: str) -> Optional[bytes]: ...
    def delete(self, name: str) -> bool: ...
    def names(self) -> List[str]: ...


# --------------------------------------------------------------------------- #
# file layer
# --------------------------------------------------------------------------- #
class _FileBacked:
    """One JSON file {name: {"v": 1, "alg": kind, "blob": base64}}."""
    kind = "base"
    encrypted_at_rest = False

    def __init__(self, path: Path) -> None:
        self.path = Path(path)

    def _wrap(self, value: bytes) -> bytes:
        return value

    def _unwrap(self, blob: bytes) -> bytes:
        return blob

    def _load(self) -> Dict[str, dict]:
        try:
            data = json.loads(self.path.read_text("utf-8"))
        except FileNotFoundError:
            return {}
        except ValueError as exc:
            raise SecretStoreError(f"{self.path.name} is not readable") from exc
        return {k: (v if isinstance(v, dict) else {"v": 0, "alg": self.kind, "blob": v}) for k, v in data.items()}

    def _save(self, data: Dict[str, dict]) -> None:
        from app.services.apple_tv import protect_file
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_text(json.dumps(data), "utf-8")
        protect_file(tmp)
        os.replace(tmp, self.path)

    def put(self, name: str, value: bytes) -> None:
        data = self._load()
        blob = self._wrap(bytes(value))
        data[_check(name)] = {"v": ENVELOPE_VERSION, "alg": self.kind, "blob": base64.b64encode(blob).decode("ascii")}
        self._save(data)

    def get(self, name: str) -> Optional[bytes]:
        entry = self._load().get(_check(name))
        if entry is None:
            return None
        if entry.get("alg") != self.kind:
            raise SecretStoreError("this secret was stored with a different protection method")
        return self._unwrap(base64.b64decode(entry["blob"]))

    def delete(self, name: str) -> bool:
        data = self._load()
        if _check(name) not in data:
            return False
        del data[name]
        self._save(data)
        return True

    def names(self) -> List[str]:
        return sorted(self._load())


class PlainFileStore(_FileBacked):
    """Not encrypted. Protected only by file permissions. The vault refuses to keep credentials in it."""
    kind = "plain"
    encrypted_at_rest = False


# --------------------------------------------------------------------------- #
# Windows DPAPI
# --------------------------------------------------------------------------- #
class _DpapiBackend(Protocol):
    def protect(self, data: bytes, entropy: bytes) -> bytes: ...
    def unprotect(self, blob: bytes, entropy: bytes) -> bytes: ...


class _CtypesDpapi:
    """The real thing. Declares argtypes/restype explicitly (without them 64-bit Python can truncate the
    pointers), forbids any UI prompt, and frees the buffer Windows allocated."""
    CRYPTPROTECT_UI_FORBIDDEN = 0x1

    def __init__(self) -> None:
        if os.name != "nt":
            raise SecretStoreError("The Windows credential store is only available on Windows")
        import ctypes
        from ctypes import wintypes
        self.ct = ctypes

        class DATA_BLOB(ctypes.Structure):
            _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

        self.BLOB = DATA_BLOB
        self.crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
        self.kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        args = [ctypes.POINTER(DATA_BLOB), wintypes.LPCWSTR, ctypes.POINTER(DATA_BLOB), ctypes.c_void_p,
                ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(DATA_BLOB)]
        self.crypt32.CryptProtectData.argtypes = args
        self.crypt32.CryptProtectData.restype = wintypes.BOOL
        uargs = [ctypes.POINTER(DATA_BLOB), ctypes.POINTER(wintypes.LPWSTR), ctypes.POINTER(DATA_BLOB),
                 ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(DATA_BLOB)]
        self.crypt32.CryptUnprotectData.argtypes = uargs
        self.crypt32.CryptUnprotectData.restype = wintypes.BOOL
        self.kernel32.LocalFree.argtypes = [ctypes.c_void_p]
        self.kernel32.LocalFree.restype = ctypes.c_void_p

    def _blob(self, data: bytes):
        buf = self.ct.create_string_buffer(data, len(data))
        return buf, self.BLOB(len(data), self.ct.cast(buf, self.ct.POINTER(self.ct.c_char)))

    def _run(self, data: bytes, entropy: bytes, protect: bool) -> bytes:
        ct = self.ct
        in_buf, in_blob = self._blob(data)
        ent_buf, ent_blob = self._blob(entropy)
        out = self.BLOB()
        try:
            if protect:
                ok = self.crypt32.CryptProtectData(ct.byref(in_blob), "LinesDev secret", ct.byref(ent_blob), None, None,
                                                   self.CRYPTPROTECT_UI_FORBIDDEN, ct.byref(out))
            else:
                ok = self.crypt32.CryptUnprotectData(ct.byref(in_blob), None, ct.byref(ent_blob), None, None,
                                                     self.CRYPTPROTECT_UI_FORBIDDEN, ct.byref(out))
            if not ok:
                raise SecretStoreError(f"Windows data protection failed (error {ct.get_last_error()})")
            try:
                return ct.string_at(out.pbData, out.cbData)
            finally:
                ct.memset(out.pbData, 0, out.cbData)          # wipe Windows' copy before freeing it
                self.kernel32.LocalFree(out.pbData)
        finally:
            ct.memset(in_buf, 0, len(in_buf))                 # wipe our input copy

    def protect(self, data: bytes, entropy: bytes) -> bytes:
        return self._run(data, entropy, True)

    def unprotect(self, blob: bytes, entropy: bytes) -> bytes:
        return self._run(blob, entropy, False)


class WindowsDpapiStore(_FileBacked):
    """Encrypted with the Windows Data Protection API, bound to the current Windows user (and this app's entropy).
    Another Windows user, or another machine, cannot decrypt the file."""
    kind = "dpapi"
    encrypted_at_rest = True

    def __init__(self, path: Path, backend: Optional[_DpapiBackend] = None) -> None:
        super().__init__(path)
        self._backend = backend if backend is not None else _CtypesDpapi()

    def _wrap(self, value: bytes) -> bytes:
        return self._backend.protect(value, ENTROPY)

    def _unwrap(self, blob: bytes) -> bytes:
        return self._backend.unprotect(blob, ENTROPY)


# --------------------------------------------------------------------------- #
# macOS Keychain (0.16.0)
# --------------------------------------------------------------------------- #
KEYCHAIN_SERVICE = "uk.co.linesdevltd.fleetcontroller.vault"
KEYCHAIN_ACCOUNT = "vault-key-v1"


class _KeyBackend(Protocol):
    def get(self) -> Optional[bytes]: ...
    def put(self, key: bytes) -> None: ...


class _SecurityCliKeychain:
    """Keeps ONE random 256-bit vault key in the user's login Keychain, using Apple's /usr/bin/security tool.
    Only this macOS user (and this Keychain) can read it, like DPAPI's per-user binding on Windows."""

    TOOL = "/usr/bin/security"

    def __init__(self) -> None:
        import sys as _sys
        if _sys.platform != "darwin" or not Path(self.TOOL).exists():
            raise SecretStoreError("The macOS Keychain is only available on a Mac")

    def _run(self, *args: str) -> "subprocess.CompletedProcess[str]":
        import subprocess
        return subprocess.run([self.TOOL, *args], capture_output=True, text=True, timeout=20, check=False)

    def get(self) -> Optional[bytes]:
        p = self._run("find-generic-password", "-a", KEYCHAIN_ACCOUNT, "-s", KEYCHAIN_SERVICE, "-w")
        if p.returncode != 0:
            return None
        try:
            key = bytes.fromhex(p.stdout.strip())
        except ValueError as exc:
            raise SecretStoreError("The vault key in the Keychain is damaged") from exc
        if len(key) != 32:
            raise SecretStoreError("The vault key in the Keychain is damaged")
        return key

    def put(self, key: bytes) -> None:
        p = self._run("add-generic-password", "-U", "-a", KEYCHAIN_ACCOUNT, "-s", KEYCHAIN_SERVICE,
                      "-l", "Streaming Device Fleet Controller vault key", "-w", key.hex())
        if p.returncode != 0:
            raise SecretStoreError(f"The Keychain refused to store the vault key ({p.returncode})")


class MacKeychainStore(_FileBacked):
    """Encrypted with AES-256-GCM. The key is random, created once and kept in the macOS login Keychain, so the
    file can only be read by the same Mac user with the same Keychain (machine-bound, like Windows DPAPI)."""
    kind = "keychain"
    encrypted_at_rest = True

    def __init__(self, path: Path, backend: Optional[_KeyBackend] = None) -> None:
        super().__init__(path)
        self._keys = backend if backend is not None else _SecurityCliKeychain()
        self._key: Optional[bytes] = None

    def _get_key(self, create: bool) -> bytes:
        if self._key is None:
            key = self._keys.get()
            if key is None:
                if not create:
                    raise SecretStoreError("The vault key is not in this Mac's Keychain (different Mac or user?)")
                key = os.urandom(32)
                self._keys.put(key)
            self._key = key
        return self._key

    def _wrap(self, value: bytes) -> bytes:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        nonce = os.urandom(12)
        return nonce + AESGCM(self._get_key(create=True)).encrypt(nonce, value, ENTROPY)

    def _unwrap(self, blob: bytes) -> bytes:
        from cryptography.exceptions import InvalidTag
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        if len(blob) < 13:
            raise SecretStoreError("A vault entry is damaged")
        try:
            return AESGCM(self._get_key(create=False)).decrypt(blob[:12], blob[12:], ENTROPY)
        except InvalidTag as exc:
            raise SecretStoreError("A vault entry could not be decrypted on this Mac") from exc


def get_store(path: Optional[Path] = None, *, require_encrypted: bool = False) -> Optional[SecretStore]:
    """The store for this machine. `ATVFC_SECRET_STORE=plain|dpapi|keychain` (default: dpapi on Windows, keychain
    on macOS, else plain).
    With require_encrypted=True a non-encrypted result is None: callers that must not keep a secret in
    plaintext (the vault) then know that secure storage is unavailable."""
    path = path or (config.DATA_DIR / "secrets.dpapi.json")
    import sys as _sys
    default = "dpapi" if os.name == "nt" else ("keychain" if _sys.platform == "darwin" else "plain")
    choice = os.environ.get("ATVFC_SECRET_STORE", default).strip().lower()
    store: Optional[SecretStore]
    if choice == "keychain":
        try:
            store = MacKeychainStore(path)
        except SecretStoreError:
            store = None if require_encrypted else PlainFileStore(path.with_name("secrets.plain.json"))
    elif choice == "dpapi":
        try:
            store = WindowsDpapiStore(path)
        except SecretStoreError:
            store = None if require_encrypted else PlainFileStore(path.with_name("secrets.plain.json"))
    else:
        store = PlainFileStore(path.with_name("secrets.plain.json"))
    if require_encrypted and (store is None or not store.encrypted_at_rest):
        return None
    return store
