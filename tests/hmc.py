"""HMC's sign-in for the suite (hmbi#109): a throwaway Ed25519 key, set as HMBI_HMC_JWKS before
any test module imports the app, and the `hm_access` cookie a test signs in with.

The cookie path, not the header, is the default: spec §3 "Test the cookie path, not only the
header" (hmedia 6.01.0 tested only the header and every browser got 401)."""
from __future__ import annotations

import base64
import json
import os
import secrets
import time

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

AUD = "https://hmc.test"
KID = "test-1"
_KEY = Ed25519PrivateKey.generate()


def _b64u(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


JWKS = {"keys": [{"kty": "OKP", "crv": "Ed25519", "kid": KID,
                  "x": _b64u(_KEY.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw))}]}


def install_env() -> None:
    os.environ["HMBI_HMC_JWKS"] = json.dumps(JWKS)
    os.environ["HMBI_HMC_AUD"] = AUD


def token(sub: str = "test", level: str | None = "admin", **extra) -> str:
    now = int(time.time())
    claims = {"iss": "hmc", "aud": AUD, "sub": sub, "iat": now, "exp": now + 900,
              "jti": secrets.token_hex(8), **extra}
    if level is not None:
        claims["apps"] = {"hmbi": level}
    head = _b64u(json.dumps({"alg": "EdDSA", "typ": "JWT", "kid": KID}).encode())
    body = _b64u(json.dumps(claims).encode())
    sig = _b64u(_KEY.sign(f"{head}.{body}".encode()))
    return f"{head}.{body}.{sig}"


def sign_in(client, sub: str = "test", level: str | None = "admin"):
    """Sign `client` in as HMC person `sub` at `level` (None: a token with no hmbi entry)."""
    client.cookies.clear()
    client.cookies.set("hm_access", token(sub, level))
    return client


def sign_out(client):
    client.cookies.clear()
    return client


class FakeGateway:
    """HMC's AI gateway for the suite (contract 2.19, 2.20): the real client's ladder (`climb`)
    over a `run` that answers from `answer` instead of a network. `answer(input)` returns the
    output text, or an hmai error to raise; `calls` records what the app sent."""

    def __new__(cls, answer, model: str = "ollama/qwen2.5:7b-instruct", nxt: str | None = None):
        from hmbi import hmai

        class Fake(hmai.Gateway):
            def __init__(self):
                super().__init__("http://hmc.test", "key")
                self.calls = []

            def run(self, purpose, input, job, rung="basic"):
                self.calls.append({"purpose": purpose, "job": job, "rung": rung, "input": input})
                out = answer(input) if callable(answer) else answer
                if isinstance(out, Exception):
                    raise out
                return {"output": out, "run": "r", "rung": rung, "model": model,
                        "usage": {"in": 1, "out": 1}, "cost": None, "next": nxt}
        return Fake()


def gateway(answer, **kw):
    """`with patch("hmbi.llm.gateway", return_value=gateway(fn)):` the stand-in for HMC's gateway."""
    return FakeGateway(answer, **kw)
