import os
import time

import pytest

from intraday import dhan_auth
from intraday.dhan import DhanError


def test_totp_matches_rfc6238_vector():
    # RFC 6238 SHA1 test secret "12345678901234567890", T=59 -> 94287082 (8 digits)
    secret = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"
    assert dhan_auth.totp_now(secret, digits=8, at=59) == "94287082"


def test_extract_token_variants():
    assert dhan_auth.extract_token({"accessToken": "a"}) == "a"
    assert dhan_auth.extract_token({"token": "b"}) == "b"
    assert dhan_auth.extract_token({"data": {"access_token": "c"}}) == "c"
    assert dhan_auth.extract_token({"status": "x"}) is None


def test_refresh_flow(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for k in ("DHAN_CLIENT_ID", "DHAN_ACCESS_TOKEN", "DHAN_TOKEN_ISSUED", "DHAN_PIN", "DHAN_TOTP_SECRET"):
        monkeypatch.delenv(k, raising=False)
    open(".env", "w").write("# keep me\nDHAN_CLIENT_ID=111\nDHAN_ACCESS_TOKEN=old\nSMTP_USER=x\n")
    monkeypatch.setattr(dhan_auth, "renew", lambda cid, tok: "new1")
    assert "renewed" in dhan_auth.refresh()
    env = open(".env").read()
    assert "DHAN_ACCESS_TOKEN=new1" in env and "# keep me" in env and "SMTP_USER=x" in env and "DHAN_TOKEN_ISSUED=" in env
    assert "no refresh needed" in dhan_auth.refresh()                 # fresh token: leave it alone
    assert oct(os.stat(".env").st_mode)[-3:] == "600"

    def boom(*a):
        raise DhanError("expired")
    monkeypatch.setattr(dhan_auth, "renew", boom)
    with pytest.raises(DhanError, match="TOTP not set up"):
        dhan_auth.refresh(force=True)
    monkeypatch.setenv("DHAN_PIN", "123456"); monkeypatch.setenv("DHAN_TOTP_SECRET", "GEZDGNBVGY3TQOJQ")
    monkeypatch.setattr(dhan_auth, "generate_with_totp", lambda c, p, s: "new2")
    assert "TOTP" in dhan_auth.refresh(force=True)
    assert "DHAN_ACCESS_TOKEN=new2" in open(".env").read()
