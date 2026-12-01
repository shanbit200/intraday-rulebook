"""Keep the Dhan access token fresh without manual work.

Dhan tokens are valid for 24 hours. Two ways to refresh them automatically:

1. RENEW (default, no extra secrets stored)
   GET https://api.dhan.co/v2/RenewToken   headers: access-token, dhanClientId
   Swaps a still-valid token generated on Dhan Web for a new 24-hour one (the old
   one stops working at once). Run it twice a day and the token never lapses.
   If the Mac is off for more than ~24 hours, the token expires and you paste a
   fresh one into .env once.

2. TOTP (fully hands-off, but stores your login secrets)
   POST https://auth.dhan.co/app/generateAccessToken?dhanClientId=..&pin=..&totp=..
   Needs TOTP enabled on your Dhan account, plus DHAN_PIN and DHAN_TOTP_SECRET in
   .env. Anyone who can read .env could then log in to your account, so only use
   this on a Mac you alone use.

The token and the time it was issued are written back into .env, or, on Heroku
(DATABASE_URL set), into Postgres, because Heroku's disk does not last.
"""
import base64
import hashlib
import hmac
import json
import os
import re
import struct
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Optional

from . import store
from .dhan import DhanError, load_env

RENEW_URL = "https://api.dhan.co/v2/RenewToken"
TOTP_URL = "https://auth.dhan.co/app/generateAccessToken"
ENV_PATH = ".env"


def totp_now(secret: str, step: int = 30, digits: int = 6, at: Optional[float] = None) -> str:
    """RFC 6238 TOTP (the 6-digit code an authenticator app shows)."""
    key = base64.b32decode(secret.replace(" ", "").upper() + "=" * (-len(secret.replace(" ", "")) % 8))
    counter = int((at if at is not None else time.time()) // step)
    h = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    o = h[-1] & 0x0F
    code = (struct.unpack(">I", h[o:o + 4])[0] & 0x7FFFFFFF) % (10 ** digits)
    return str(code).zfill(digits)


def extract_token(resp: dict) -> Optional[str]:
    """Dhan's responses have used several field names; accept any of them."""
    for d in (resp, resp.get("data") if isinstance(resp.get("data"), dict) else {}):
        for k in ("accessToken", "access_token", "token"):
            if d.get(k):
                return str(d[k])
    return None


def write_env(updates: dict, path: str = ENV_PATH) -> None:
    """Set KEY=VALUE lines in .env, keeping every other line as it is."""
    lines = open(path).read().splitlines() if os.path.exists(path) else []
    done = set()
    for i, line in enumerate(lines):
        m = re.match(r"\s*([A-Za-z_][A-Za-z0-9_]*)\s*=", line)
        if m and m.group(1) in updates:
            lines[i] = f"{m.group(1)}={updates[m.group(1)]}"
            done.add(m.group(1))
    lines += [f"{k}={v}" for k, v in updates.items() if k not in done]
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        f.write("\n".join(lines) + "\n")
    os.chmod(tmp, 0o600)                        # readable by you only
    os.replace(tmp, path)
    os.environ.update({k: str(v) for k, v in updates.items()})


def _call(req) -> dict:
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        raise DhanError(f"HTTP {e.code}: {e.read().decode(errors='replace')[:300]}") from None
    except urllib.error.URLError as e:
        raise DhanError(f"could not reach Dhan ({e.reason})") from None


def renew(client_id: str, token: str) -> str:
    req = urllib.request.Request(RENEW_URL, method="GET", headers={
        "access-token": token, "dhanClientId": client_id,
        "Content-Type": "application/json", "Accept": "application/json"})
    new = extract_token(_call(req))
    if not new:
        raise DhanError("RenewToken answered without a token")
    return new


def generate_with_totp(client_id: str, pin: str, totp_secret: str) -> str:
    q = urllib.parse.urlencode({"dhanClientId": client_id, "pin": pin, "totp": totp_now(totp_secret)})
    new = extract_token(_call(urllib.request.Request(f"{TOTP_URL}?{q}", method="POST", data=b"")))
    if not new:
        raise DhanError("generateAccessToken answered without a token")
    return new


def save_token(token: str) -> None:
    now = int(time.time())
    if store.using_db():
        store.put("dhan_token", token)
        store.put("dhan_token_issued", str(now))
        os.environ.update({"DHAN_ACCESS_TOKEN": token, "DHAN_TOKEN_ISSUED": str(now)})
    else:
        write_env({"DHAN_ACCESS_TOKEN": token, "DHAN_TOKEN_ISSUED": now})


def refresh(min_age_hours: float = 11.0, force: bool = False) -> str:
    """Refresh the token if it is older than `min_age_hours` (or unknown age).
    Returns a short status message; raises DhanError on failure."""
    load_env(ENV_PATH)
    e = os.environ
    cid, pin, secret = e.get("DHAN_CLIENT_ID", ""), e.get("DHAN_PIN", ""), e.get("DHAN_TOTP_SECRET", "")
    if not cid:
        raise DhanError("DHAN_CLIENT_ID is missing from .env")
    # The saved (renewed) token first; then the one you pasted, in case you pasted a new one.
    tokens = []
    if store.using_db():
        tokens.append(store.get("dhan_token") or "")
        issued = float(store.get("dhan_token_issued") or 0)
    else:
        issued = float(e.get("DHAN_TOKEN_ISSUED", "0") or 0)
    tokens.append(e.get("DHAN_ACCESS_TOKEN", ""))
    tokens = [t for i, t in enumerate(tokens) if t and t not in tokens[:i]]
    age_h = (time.time() - issued) / 3600 if issued else None
    if not force and age_h is not None and age_h < min_age_hours:
        return f"token is {age_h:.1f} h old; no refresh needed"

    errors = []
    for token in tokens:
        try:
            new = renew(cid, token)
            save_token(new)
            return "token renewed for 24 hours"
        except DhanError as ex:
            errors.append(f"renew failed ({ex})")
    if pin and secret:
        try:
            new = generate_with_totp(cid, pin, secret)
            save_token(new)
            return "new token generated with TOTP"
        except DhanError as ex:
            errors.append(f"TOTP login failed ({ex})")
    else:
        errors.append("TOTP not set up (DHAN_PIN / DHAN_TOTP_SECRET)")
    raise DhanError("; ".join(errors))
