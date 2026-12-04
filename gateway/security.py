import hashlib
import hmac
import secrets
from cryptography.fernet import Fernet


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def new_secret(prefix="pg_live_"):
    return prefix + secrets.token_urlsafe(32)


def password_hash(password: str, salt: str | None = None):
    salt = salt or secrets.token_hex(16)
    value = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=16384, r=8, p=1).hex()
    return salt + ":" + value


def password_valid(password, stored):
    return hmac.compare_digest(password_hash(password, stored.split(":")[0]), stored)


class Vault:
    def __init__(self, key):
        self.fernet = Fernet(key.encode() if key else Fernet.generate_key())

    def encrypt(self, value):
        return self.fernet.encrypt(value.encode()).decode()

    def decrypt(self, value):
        return self.fernet.decrypt(value.encode()).decode()
