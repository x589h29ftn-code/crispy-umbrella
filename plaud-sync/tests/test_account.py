import base64
import io
import json

import pytest

from plaud_sync import account as a
from plaud_sync.protocol import PlaudError


def token(**claims):
    body = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
    return f"x.{body}.y"


class Server:
    def __init__(self, keys, redirect="https://api-euc1.plaud.ai"):
        self.keys, self.redirect, self.urls, self.bodies = keys, redirect, [], []

    def __call__(self, request, timeout):
        self.urls.append(request.full_url)
        self.bodies.append(request.data)
        wrap = False
        if "//api.plaud.ai" in request.full_url:
            reply = {"status": -302, "data": {"domains": {"api": self.redirect}}}
        elif request.full_url.endswith("/list"):
            wrap, reply = True, {"status": 0, "data_devices": [{"sn": "8810b50319526726"}]}
        elif request.full_url.endswith("/sn-sign"):
            reply = {"status": 0, "data": {"signature": {"8810B50319526726": "c2ln"}}}
        else:
            private, public = (base64.b64encode(k.encode()).decode() for k in self.keys)
            reply = {"status": 0, "data": {"private_key_base64": private, "public_key_base64": public}}
        raw = json.dumps(reply).encode()
        response = io.BytesIO(a._ENVELOPE.encrypt(raw) if wrap else raw)
        response.headers = {"x-encrypt-response": "1"} if wrap else {}
        return response


def test_fetches_keys_via_region(keys):
    server = Server(keys)
    account = a.Account(token(sub="user123"), server)
    serials = account.serials()
    assert serials == ["8810B50319526726"]
    result = account.keys_for(serials)
    assert result["token"] == "user123" and result["private_key"] == keys[0]
    assert sum("//api.plaud.ai" in u for u in server.urls) == 1


def test_token_only_goes_to_plaud(keys):
    for evil in ("https://api.evil.com", "http://api.plaud.ai", "https://api.plaud.ai.evil.com", "https://api@evil.com"):
        server = Server(keys, evil)
        with pytest.raises(PlaudError, match="onbekend adres"):
            a.Account(token(sub="u"), server).serials()
        assert len(server.urls) == 1


def test_bad_token():
    for bad in ("", "onzin", token(x=1)):
        with pytest.raises(PlaudError):
            a.Account(bad)
