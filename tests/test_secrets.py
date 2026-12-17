"""Secret storage layers: the file format, the DPAPI abstraction (through a fake backend), the vault, redaction."""
import json
import os

import pytest

from app.services import redaction
from app.services.secrets import PlainFileStore, SecretStoreError, WindowsDpapiStore, get_store, wipe
from app.services.vault import SecretVault, VaultUnavailable, mask_account
from fake_secrets import FakeDpapi


def _roundtrip(store):
    assert store.names() == []
    store.put("android:AA-BB", b"\x00key material\xff")
    assert store.get("android:AA-BB") == b"\x00key material\xff"
    assert store.names() == ["android:AA-BB"]
    assert store.delete("android:AA-BB") and not store.delete("android:AA-BB")
    assert store.get("android:AA-BB") is None


def test_plain_store_roundtrip_and_name_rules(tmp_path):
    s = PlainFileStore(tmp_path / "s.json")
    assert s.encrypted_at_rest is False
    _roundtrip(s)
    with pytest.raises(SecretStoreError):
        s.put("../evil", b"x")


def test_dpapi_store_through_fake_backend(tmp_path):
    be = FakeDpapi()
    s = WindowsDpapiStore(tmp_path / "d.json", be)
    assert s.encrypted_at_rest and s.kind == "dpapi"
    _roundtrip(s)
    s.put("app:netflix", b"hunter2-hunter2")
    assert b"hunter2" not in (tmp_path / "d.json").read_bytes()          # the file holds only the protected blob
    assert be.calls.count("protect") >= 2 and "unprotect" in be.calls
    env = json.loads((tmp_path / "d.json").read_text())["app:netflix"]
    assert env["v"] == 1 and env["alg"] == "dpapi"


def test_a_secret_stored_by_another_method_is_refused(tmp_path):
    p = tmp_path / "x.json"
    PlainFileStore(p).put("k", b"v")
    with pytest.raises(SecretStoreError):
        WindowsDpapiStore(p, FakeDpapi()).get("k")


def test_default_store_selection(tmp_path, monkeypatch):
    monkeypatch.delenv("ATVFC_SECRET_STORE", raising=False)
    s = get_store(tmp_path / "a.json")
    assert s.kind == ("dpapi" if os.name == "nt" else "plain")
    if os.name != "nt":
        assert get_store(tmp_path / "a.json", require_encrypted=True) is None      # no encrypted store off Windows
        monkeypatch.setenv("ATVFC_SECRET_STORE", "dpapi")
        assert get_store(tmp_path / "b.json", require_encrypted=True) is None


@pytest.mark.skipif(os.name != "nt", reason="Windows DPAPI")
def test_real_dpapi_roundtrip_windows_only(tmp_path):
    s = WindowsDpapiStore(tmp_path / "d.json")
    _roundtrip(s)
    s.put("x", b"secret")
    assert b"secret" not in (tmp_path / "d.json").read_bytes()


def test_wipe_overwrites_in_place():
    b = bytearray(b"password")
    wipe(b)
    assert bytes(b) == b"\x00" * 8


# ------------------------------------------------------------------ vault
def vault(tmp_path):
    return SecretVault(WindowsDpapiStore(tmp_path / "v.json", FakeDpapi()))


def test_vault_refuses_without_encrypted_store(tmp_path):
    v = SecretVault(PlainFileStore(tmp_path / "p.json"))
    assert v.available is False and v.kind == "unavailable"
    with pytest.raises(VaultUnavailable):
        v.save("netflix", "a@b.c", "pw-pw-pw")
    assert not (tmp_path / "p.json").exists()                           # nothing was written, not even encrypted
    assert SecretVault(None).available is False


def test_vault_save_reveal_and_wipe(tmp_path):
    v = vault(tmp_path)
    ref = v.save("netflix", "jon@example.com", "S3cretPassw0rd")
    assert ref == "app:netflix" and v.has("netflix")
    raw = (tmp_path / "v.json").read_text()
    assert "S3cretPassw0rd" not in raw and "jon@example.com" not in raw
    with v.reveal("netflix") as c:
        assert c.username == "jon@example.com" and c.password == "S3cretPassw0rd"
        assert "S3cretPassw0rd" not in repr(c) and "S3cretPassw0rd" not in str(c) and "S3cretPassw0rd" not in f"{c}"
        assert redaction.redact("login S3cretPassw0rd failed") == "login <redacted> failed"        # live-literal registry
        with pytest.raises(TypeError):
            import pickle
            pickle.dumps(c)
    with pytest.raises(ValueError):
        c.password
    assert redaction.redact("S3cretPassw0rd") == "S3cretPassw0rd"           # registry entry removed again
    assert v.delete("netflix") and not v.has("netflix")
    with pytest.raises(KeyError):
        with v.reveal("netflix"):
            pass


def test_vault_error_never_carries_the_secret(tmp_path):
    class Boom(FakeDpapi):
        def protect(self, data, entropy):
            raise RuntimeError("boom " + data.decode())
    v = SecretVault(WindowsDpapiStore(tmp_path / "v.json", Boom()))
    with pytest.raises(SecretStoreError) as e:
        v.save("netflix", "u@e.com", "TopSecretValue9")
    assert "TopSecretValue9" not in str(e.value) and "TopSecretValue9" not in repr(e.value.__cause__ or "")


def test_mask_account():
    assert mask_account("jon.lines@example.com") == "j***@example.com"
    assert mask_account("plainuser") == "p***" and mask_account("") == ""


# ------------------------------------------------------------------ redaction policy
@pytest.mark.parametrize("text", [
    "password=Hunter2xyz", '{"password": "Hunter2xyz"}', "Authorization: Bearer abcdef123456", "Cookie: session=abc123def",
    "jon@example.com:Hunter2xyz", "activation_code=ABCD-1234", "token=abcdef0123456789",
])
def test_redaction_policy_scrubs(text):
    out = redaction.redact(text)
    assert "Hunter2xyz" not in out and "abcdef123456" not in out and "abc123def" not in out
    assert "ABCD-1234" not in out and "abcdef0123456789" not in out


def test_redaction_leaves_ordinary_text():
    t = "AUTH_FAILED connection=reused session re-established"
    assert redaction.redact(t) == t


def test_redact_obj_drops_and_masks():
    o = {"a": {"password": "x1y2z3w4", "note": "token=abcdef0123456789", "username": "bob"}, "l": ["password=zzzz1111"]}
    r = redaction.redact_obj(o, drop_keys=["username"])
    s = json.dumps(r)
    assert "x1y2z3w4" not in s and "abcdef0123456789" not in s and "bob" not in s and "zzzz1111" not in s


def test_logging_filter_scrubs_message_and_exception(caplog):
    import logging
    f = redaction.RedactingFilter()
    rec = logging.LogRecord("t", logging.ERROR, __file__, 1, "login password=Hunter2xyz for %s", ("jon@example.com:Hunter2xyz",), None)
    try:
        raise ValueError("password=Hunter2xyz")
    except ValueError:
        import sys
        rec.exc_info = sys.exc_info()
    assert f.filter(rec) is True
    assert "Hunter2xyz" not in rec.getMessage() and "Hunter2xyz" not in (rec.exc_text or "")
