"""A stand-in for Windows DPAPI so the real file layer, vault and API run in tests on any OS. It is reversible and
user-keyed in spirit only: it is NOT encryption. The real CryptProtectData call is untested here (see the docs)."""
import hashlib


class FakeDpapi:
    def __init__(self, user: str = "tester") -> None:
        self.user = user
        self.calls = []

    def _key(self, entropy: bytes) -> bytes:
        return hashlib.sha256(self.user.encode() + entropy).digest()

    def protect(self, data: bytes, entropy: bytes) -> bytes:
        self.calls.append("protect")
        k = self._key(entropy)
        return b"FAKEDPAPI" + bytes(b ^ k[i % 32] for i, b in enumerate(data))

    def unprotect(self, blob: bytes, entropy: bytes) -> bytes:
        self.calls.append("unprotect")
        from app.services.secrets import SecretStoreError
        if not blob.startswith(b"FAKEDPAPI"):
            raise SecretStoreError("Windows data protection failed (error 13)")
        k = self._key(entropy)
        return bytes(b ^ k[i % 32] for i, b in enumerate(blob[9:]))
