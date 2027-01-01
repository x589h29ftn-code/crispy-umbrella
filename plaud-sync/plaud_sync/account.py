"""Haalt één keer de sleutels van je eigen recorder op bij Plaud.

Dit is de enige code in het programma die met Plaud praat. Er gaan alleen je inlogcode en het
serienummer heen; opnames nooit.
"""

from __future__ import annotations

import base64
import json
import re
import urllib.error
import urllib.request
from urllib.parse import urlparse

from cryptography.fernet import Fernet, InvalidToken

from .protocol import PlaudError, load_private_key

LOGIN_URL = "https://web.plaud.ai/"
LOGIN_COOKIE = "pld_ut"
_REGIONS = {
    "aws:eu-central-1": "https://api-euc1.plaud.ai",
    "aws:us-west-2": "https://api-usw2.plaud.ai",
    "aws:us-east-1": "https://api-use1.plaud.ai",
    "aws:ap-southeast-1": "https://api-apse1.plaud.ai",
}
# Vaste sleutel uit de Plaud-app waarmee Plaud zijn antwoorden verpakt; geen geheim van de gebruiker.
_ENVELOPE = Fernet(b"8rRmMCskL3NaUiGr-UsmEEeI8NKH-ZfeGbpRGqSLpuI=")


def _claims(token: str) -> dict:
    try:
        body = token.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
        if isinstance(claims, dict):
            return claims
    except (IndexError, ValueError):
        pass
    raise PlaudError("De inlogcode van Plaud is niet leesbaar. Log opnieuw in.")


def _safe_host(url: str) -> str:
    """De inlogcode gaat alleen naar een API-adres van Plaud zelf."""
    parsed = urlparse(url if "://" in url else f"https://{url}")
    if parsed.scheme != "https" or not re.fullmatch(r"api[a-z0-9-]*\.plaud\.ai", parsed.netloc):
        raise PlaudError("Plaud verwees door naar een onbekend adres; gestopt voor de veiligheid.")
    return f"https://{parsed.netloc}"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class Account:
    def __init__(self, token: str, opener=None):
        token = token.strip().strip('"')
        if token.lower().startswith("bearer "):
            token = token[7:].strip()
        claims = _claims(token)
        self._token = token
        self.user_id = str(claims.get("sub") or "")
        if not self.user_id:
            raise PlaudError("De inlogcode van Plaud mist je gebruikersnummer. Log opnieuw in.")
        self._host = _REGIONS.get(claims.get("region"), "https://api.plaud.ai")
        self._open = opener or urllib.request.build_opener(_NoRedirect).open

    def _call(self, method: str, path: str, body: dict | None = None) -> dict:
        for _ in range(3):
            request = urllib.request.Request(
                self._host + path,
                method=method,
                data=None if body is None else json.dumps(body).encode(),
                headers={
                    "Authorization": f"Bearer {self._token}",
                    "Content-Type": "application/json",
                    "X-Encrypt-Response": "1",
                    "app-platform": "web",
                    "edit-from": "web",
                },
            )
            try:
                with self._open(request, timeout=30) as response:
                    raw, wrapped = response.read(), response.headers.get("x-encrypt-response") == "1"
                reply = json.loads(_ENVELOPE.decrypt(raw.strip()) if wrapped else raw)
            except urllib.error.HTTPError as e:
                raise PlaudError(f"Plaud weigerde het verzoek (HTTP {e.code}). Log opnieuw in.") from e
            except OSError as e:
                raise PlaudError("Plaud is niet bereikbaar. Heb je internet?") from e
            except (ValueError, InvalidToken) as e:
                raise PlaudError("Plaud gaf een onleesbaar antwoord.") from e
            status = reply.get("status", reply.get("code", 0))
            if status == -302:
                domains = (reply.get("data") or {}).get("domains") or {}
                self._host = _safe_host(str(domains.get("api", "")))
                continue
            if status != 0:
                raise PlaudError(f"Plaud weigerde het verzoek (code {status}).")
            return reply
        raise PlaudError("Plaud bleef doorverwijzen; probeer het later opnieuw.")

    def serials(self) -> list[str]:
        reply = self._call("GET", "/device-app/device/list")
        data = reply.get("data")
        devices = reply.get("data_devices")
        if devices is None and isinstance(data, dict):
            devices = data.get("data_devices") or data.get("list") or data.get("devices")
        elif devices is None:
            devices = data
        found = [d.get("sn") or d.get("serial_number") for d in devices or [] if isinstance(d, dict)]
        return [str(s).upper() for s in found if s]

    def keys_for(self, serials: list[str]) -> dict:
        reply = self._call("POST", "/device-app/device/sn-sign", {"sns": serials})
        signatures = (reply.get("data") or {}).get("signature") or {}
        signatures = {s: signatures[s] for s in serials if signatures.get(s)}
        if not signatures:
            raise PlaudError("Plaud gaf geen sleutel voor deze recorder. Is dit het juiste account?")
        data = self._call("POST", "/device-app/e2ee/gen_key", {}).get("data") or {}
        try:
            private = base64.b64decode(data["private_key_base64"]).decode()
            public = base64.b64decode(data["public_key_base64"]).decode()
            load_private_key(private)
        except (KeyError, TypeError, ValueError) as e:
            raise PlaudError("Plaud gaf geen bruikbare sleutel terug.") from e
        return {
            "token": self.user_id,
            "signatures": signatures,
            "private_key": private,
            "public_key": public,
        }
