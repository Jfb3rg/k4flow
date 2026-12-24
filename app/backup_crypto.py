"""Authenticated streaming encryption. Decrypted files stay private until finalize succeeds."""

from pathlib import Path
import os
import unicodedata

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

SECRET = Path("/run/secrets/k4flow_backup")
MAGIC = b"K4Flow-v1\x00"
BLOCK = 1024 * 1024
ERROR = "Kopian kan inte öppnas. Kontrollera lösenfrasen och att filen är hel."


def enabled(path):
    try:
        (path.parent / ".encrypt-backups").lstat()
    except FileNotFoundError:
        return False
    return True


def password(value):
    value = unicodedata.normalize("NFC", value)
    if not 16 <= len(value.strip()) <= 512 or "\n" in value or "\r" in value:
        raise ValueError("Använd en separat lösenfras på 16–512 tecken på en rad.")
    return value.encode("utf-8")


def mounted():
    try:
        if SECRET.is_file() and SECRET.stat().st_size <= 2050:
            return password(SECRET.read_text(encoding="utf-8").rstrip("\r\n"))
    except (OSError, UnicodeError):
        pass
    raise ValueError("Kontrollera den monterade lösenfrasen i /run/secrets/k4flow_backup.")


def configure(path, choice):
    marker = path.parent / ".encrypt-backups"
    if choice == "on":
        mounted()
        marker.touch(mode=0o600)
    elif choice == "off":
        marker.unlink(missing_ok=True)
    else:
        raise ValueError("Välj krypteringsläge.")


def algorithm(secret, salt):
    return algorithms.AES(Scrypt(salt=salt, length=32, n=2**17, r=8, p=1).derive(secret))


def encrypt(source, dest, secret):
    salt, nonce = os.urandom(16), os.urandom(12)
    header = MAGIC + salt + nonce
    cipher = Cipher(algorithm(secret, salt), modes.GCM(nonce)).encryptor()
    cipher.authenticate_additional_data(header)
    with source.open("rb") as src, dest.open("xb") as out:
        out.write(header)
        while chunk := src.read(BLOCK):
            out.write(cipher.update(chunk))
        out.write(cipher.finalize())
        out.write(cipher.tag)


def decrypt(source, dest, secret):
    with source.open("rb") as src, dest.open("xb") as out:
        header = src.read(len(MAGIC) + 28)
        size = os.fstat(src.fileno()).st_size - len(header) - 16
        if size <= 0 or not header.startswith(MAGIC):
            raise ValueError(ERROR)
        src.seek(-16, 2)
        tag = src.read(16)
        src.seek(len(header))
        cipher = Cipher(algorithm(secret, header[-28:-12]), modes.GCM(header[-12:], tag)).decryptor()
        cipher.authenticate_additional_data(header)
        while size:
            chunk = src.read(min(BLOCK, size))
            if not chunk:
                raise ValueError(ERROR)
            out.write(cipher.update(chunk))
            size -= len(chunk)
        try:
            out.write(cipher.finalize())
        except InvalidTag:
            raise ValueError(ERROR) from None
