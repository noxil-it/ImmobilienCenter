"""Verschlüsselung von Kennwörtern und Schlüsseln, die in der Datenbank liegen.

Der Schlüssel steht als SETTINGS_KEY in .env und nie in der Datenbank. Wer nur die Datenbank (oder eine
Sicherung davon) hat, kann die Zugangsdaten nicht lesen. Geht der Schlüssel verloren, müssen die Kennwörter in
der Verwaltung neu eingegeben werden; alles andere bleibt erhalten.
"""

import base64
import hashlib

from cryptography.fernet import Fernet, InvalidToken

MIN_KEY_LENGTH = 32


class SecretError(Exception):
    """Wert lässt sich nicht ver- oder entschlüsseln (kein oder ein anderer Schlüssel)."""


class SecretBox:
    def __init__(self, key: str):
        key = (key or "").strip()
        self.problem = ""
        if not key:
            self.problem = "In .env ist kein SETTINGS_KEY eingetragen."
        elif len(key) < MIN_KEY_LENGTH:
            self.problem = f"SETTINGS_KEY in .env ist kürzer als {MIN_KEY_LENGTH} Zeichen."
        # Aus dem Text wird ein Fernet-Schlüssel (AES-128-CBC mit HMAC-SHA256): beliebige Zeichen sind erlaubt
        self._fernet = None if self.problem else Fernet(base64.urlsafe_b64encode(hashlib.sha256(key.encode()).digest()))

    @property
    def enabled(self) -> bool:
        return self._fernet is not None

    def encrypt(self, value: str) -> str:
        if self._fernet is None:
            raise SecretError(self.problem)
        return self._fernet.encrypt(value.encode()).decode()

    def decrypt(self, token: str) -> str:
        if self._fernet is None:
            raise SecretError(self.problem)
        try:
            return self._fernet.decrypt(token.encode()).decode()
        except (InvalidToken, ValueError):
            raise SecretError("Gespeicherter Wert passt nicht zu SETTINGS_KEY (Schlüssel geändert?).") from None
