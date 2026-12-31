"""QUC login crypto primitives (pure Python, no HA imports).

Protocol (same family as 360 QUC / Botslab accounts):
  - password field = MD5(password)
  - sig            = MD5("".join("k=v" for k,v in sorted(params) if k != "sig") + msigkey)
  - parad          = base64(DES/CBC/PKCS5(urlencode(params))), key=iv=last 8 chars of a117
  - key            = base64(RSA/ECB/PKCS1(a117)), a117 = random 117 chars
  - ret            = DES/CBC/PKCS5 encrypted JSON response with the same a117
"""

from __future__ import annotations

import base64
import hashlib
import secrets
import string
import urllib.parse
from typing import Final

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import padding

try:  # cryptography >= 43 moved TripleDES to the "decrepit" namespace
    from cryptography.hazmat.decrepit.ciphers.algorithms import TripleDES
except ImportError:  # pragma: no cover - older cryptography
    from cryptography.hazmat.primitives.ciphers.algorithms import TripleDES

from cryptography.hazmat.primitives.ciphers import Cipher, modes

_ALPHANUM: Final = string.ascii_letters + string.digits


def md5_hex(text: str) -> str:
    """Lowercase hex MD5 of a UTF-8 string."""
    return hashlib.md5(text.encode("utf-8")).hexdigest()  # noqa: S324 - protocol requires MD5


def rand_str(n: int, alphabet: str = _ALPHANUM) -> str:
    """Cryptographically-random string of length n."""
    return "".join(secrets.choice(alphabet) for _ in range(n))


def gen_key_material() -> str:
    """Random 117-char string; its last 8 chars become the DES key/iv."""
    return rand_str(117)


def _pkcs5_pad(data: bytes) -> bytes:
    pad = 8 - (len(data) % 8)
    return data + bytes([pad]) * pad


def _pkcs5_unpad(data: bytes) -> bytes:
    if not data:
        raise ValueError("empty decrypted payload")
    pad = data[-1]
    if pad < 1 or pad > 8 or data[-pad:] != bytes([pad]) * pad:
        raise ValueError("invalid PKCS#5 padding")
    return data[:-pad]


def compute_sig(params: dict[str, str], msigkey: str) -> str:
    """QUC signature over decoded params, excluding an existing 'sig'."""
    concat = "".join(f"{k}={params[k]}" for k in sorted(params) if k != "sig")
    return md5_hex(concat + msigkey)


def _des_key(a117: str) -> bytes:
    key = a117[-8:].encode("utf-8")
    if len(key) != 8:
        raise ValueError("key material must end with 8 ASCII characters")
    return key


def encrypt_params(params: dict[str, str], a117: str) -> str:
    """DES/CBC/PKCS5-encrypt urlencoded params -> base64 (`parad`)."""
    key = _des_key(a117)
    plaintext = urllib.parse.urlencode(params).encode("utf-8")
    cipher = Cipher(TripleDES(key * 3), modes.CBC(key))
    enc = cipher.encryptor()
    ct = enc.update(_pkcs5_pad(plaintext)) + enc.finalize()
    return base64.b64encode(ct).decode("ascii")


def encrypt_key_material(a117: str, rsa_pub_b64: str) -> str:
    """RSA/ECB/PKCS1-encrypt the 117-char key material -> base64 (`key`)."""
    public_key = serialization.load_der_public_key(base64.b64decode(rsa_pub_b64))
    ct = public_key.encrypt(a117.encode("utf-8"), padding.PKCS1v15())
    return base64.b64encode(ct).decode("ascii")


def decrypt_response(ret_b64: str, a117: str) -> bytes:
    """DES/CBC/PKCS5-decrypt the response `ret` using the same a117."""
    key = _des_key(a117)
    raw = base64.b64decode(ret_b64)
    if len(raw) % 8:
        raise ValueError("encrypted response is not a multiple of 8 bytes")
    cipher = Cipher(TripleDES(key * 3), modes.CBC(key))
    dec = cipher.decryptor()
    pt = dec.update(raw) + dec.finalize()
    return _pkcs5_unpad(pt)
