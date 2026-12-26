"""Encrypted backup files of one organization (ONE-176, ADR-0008 D8).

The server holds only ONE_BACKUP_PUBLIC_KEY: it can write a backup, never read one. The private key stays with the
Founder, off the server. This file depends only on PyNaCl and the standard library, so it can be copied to the
Founder's own computer to open a backup there:

    pip install pynacl
    python backup.py keygen <key-file>                     # once; then put the public key in the server .env
    python backup.py open <key-file> <file.onebk> <out.jsonl>

File layout ("ONEBK1"): magic line, a sealed header (libsodium sealed box to the public key) holding a fresh random
32-byte key and the organization / backup ids, then chunks: 4-byte length + SecretBox(key) of
(8-byte index, 1-byte last flag, gzip bytes). The index and the last flag are inside the encryption, so a reordered,
dropped or truncated chunk is refused. The plaintext is gzip of JSON Lines: a header line, one line per row
({"t": table, "r": row}), and an end line with the row count of every table.
"""
import base64
import hashlib
import json
import os
import struct
import sys
import zlib

from nacl.exceptions import CryptoError
from nacl.public import PrivateKey, PublicKey, SealedBox
from nacl.secret import SecretBox
from nacl.utils import random as random_bytes

MAGIC = b"ONEBK1\n"
FORMAT = "one-backup/1"
CHUNK = 1 << 20
MAX_HEADER = 1024
MAX_FRAME = CHUNK + 4096 + SecretBox.NONCE_SIZE + SecretBox.MACBYTES + 9


class BackupError(ValueError):
    """Missing or wrong key, damaged or truncated file. Never carries content."""


def _key(value, name):
    try:
        raw = base64.b64decode((value or "").strip(), validate=True)
    except (ValueError, TypeError) as exc:
        raise BackupError(f"{name} is not valid base64") from exc
    if len(raw) != 32:
        raise BackupError(f"{name} must be 32 bytes")
    return raw


def key_id(public_b64):
    return hashlib.sha256(_key(public_b64, "public key")).hexdigest()[:16]


def public_key_from_env(name="ONE_BACKUP_PUBLIC_KEY"):
    value = os.environ.get(name, "")
    if not value:
        raise BackupError(f"{name} is not set")
    _key(value, "public key")
    return value


def dumps(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), default=str)


class Writer:
    """Streams JSON lines into an encrypted backup file object (opened in binary mode by the caller)."""

    def __init__(self, out, public_b64, organization_id, backup_id):
        self.out = out
        self.box = SecretBox(random_bytes(SecretBox.KEY_SIZE))
        header = json.dumps({"k": base64.b64encode(bytes(self.box)).decode(), "o": str(organization_id),
                             "b": str(backup_id), "f": FORMAT}).encode()
        sealed = SealedBox(PublicKey(_key(public_b64, "public key"))).encrypt(header)
        out.write(MAGIC + struct.pack(">H", len(sealed)) + sealed)
        self.zip = zlib.compressobj(6, zlib.DEFLATED, 31)
        self.buffer = bytearray()
        self.index = 0
        self.closed = False

    def _frame(self, data, last):
        body = self.box.encrypt(struct.pack(">QB", self.index, 1 if last else 0) + bytes(data))
        self.out.write(struct.pack(">I", len(body)) + body)
        self.index += 1

    def line(self, obj):
        self.buffer += self.zip.compress(dumps(obj).encode() + b"\n")
        while len(self.buffer) >= CHUNK:
            self._frame(self.buffer[:CHUNK], False)
            del self.buffer[:CHUNK]

    def close(self):
        if self.closed:
            return
        self.buffer += self.zip.flush()
        while len(self.buffer) > CHUNK:
            self._frame(self.buffer[:CHUNK], False)
            del self.buffer[:CHUNK]
        self._frame(self.buffer, True)
        self.closed = True


def _read(f, n):
    data = f.read(n)
    if len(data) != n:
        raise BackupError("file is truncated")
    return data


def _sealed(f):
    """The sealed header of an encrypted backup, leaving the file at its first chunk."""
    if _read(f, len(MAGIC)) != MAGIC:
        raise BackupError("not a ONE backup file")
    (size,) = struct.unpack(">H", _read(f, 2))
    if not 48 < size <= MAX_HEADER:
        raise BackupError("damaged header")
    return _read(f, size)


def unlock_code(private_b64, f):
    """A code that opens this one backup file and no other (ONE-233): the private key itself stays where it is."""
    try:
        header = SealedBox(PrivateKey(_key(private_b64, "private key"))).decrypt(_sealed(f))
    except CryptoError as exc:
        raise BackupError("wrong key or damaged header") from exc
    return base64.urlsafe_b64encode(header).decode()


def open_file(private_b64, f):
    """(header dict, iterator of plaintext gzip chunks) of an encrypted backup; BackupError if anything is off."""
    private = PrivateKey(_key(private_b64, "private key"))
    try:
        plain = SealedBox(private).decrypt(_sealed(f))
    except CryptoError as exc:
        raise BackupError("wrong key or damaged header") from exc
    return _open(plain, f)


def _open(plain, f):
    try:
        header = json.loads(plain)
        box = SecretBox(base64.b64decode(header["k"]))
    except (CryptoError, ValueError, KeyError, TypeError) as exc:
        raise BackupError("wrong key or damaged header") from exc
    if not isinstance(header, dict) or header.get("f") != FORMAT:
        raise BackupError("unknown backup format")

    def chunks():
        index = 0
        while True:
            raw = f.read(4)
            if not raw:
                raise BackupError("file is truncated (no last chunk)")
            if len(raw) != 4:
                raise BackupError("file is truncated")
            (length,) = struct.unpack(">I", raw)
            if not 0 < length <= MAX_FRAME:
                raise BackupError("damaged chunk")
            try:
                plain = box.decrypt(_read(f, length))
            except CryptoError as exc:
                raise BackupError("damaged chunk") from exc
            seq, last = struct.unpack(">QB", plain[:9])
            if seq != index:
                raise BackupError("chunks out of order")
            yield plain[9:]
            index += 1
            if last:
                if f.read(1):
                    raise BackupError("data after the last chunk")
                return

    return {k: header.get(k) for k in ("o", "b", "f")}, chunks()


def open_lines(private_b64, f):
    """(header, list-free iterator of decoded JSON lines) of a backup file object opened in binary mode."""
    header, chunks = open_file(private_b64, f)
    return header, _lines(chunks)


def open_with_code(code, f):
    """Iterator of decoded JSON lines of the one backup file that `code` (unlock_code) belongs to."""
    try:
        plain = base64.urlsafe_b64decode("".join(code.split()).encode("ascii"))
    except ValueError as exc:
        raise BackupError("damaged code") from exc
    _sealed(f)
    return _lines(_open(plain, f)[1])


def _lines(chunks):
    unzip = zlib.decompressobj(31)
    rest = b""
    for chunk in chunks:
        rest += unzip.decompress(chunk)
        *full, rest = rest.split(b"\n")
        for line in full:
            yield json.loads(line)
    rest += unzip.flush()
    if rest.strip():
        yield json.loads(rest)


def generate_keypair():
    private = PrivateKey.generate()
    return base64.b64encode(bytes(private.public_key)).decode(), base64.b64encode(bytes(private)).decode()


def read_private(path):
    with open(path, encoding="utf-8") as f:
        for line in f:
            name, _, value = line.strip().partition("=")
            if name == "ONE_BACKUP_PRIVATE_KEY":
                return value
    raise BackupError("no ONE_BACKUP_PRIVATE_KEY line in the key file")


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) == 2 and argv[0] == "keygen":
        public, private = generate_keypair()
        fd = os.open(argv[1], os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(f"ONE_BACKUP_PUBLIC_KEY={public}\nONE_BACKUP_PRIVATE_KEY={private}\n")
        print(f"Key pair written to {argv[1]} (key id {key_id(public)}).\n"
              f"Server .env: ONE_BACKUP_PUBLIC_KEY={public}\n"
              "Keep the file (private key) off the server: your own computer plus a USB copy.")
        return 0
    if len(argv) == 3 and argv[0] == "unlock":
        try:
            private = read_private(argv[1])
            with open(argv[2], "rb") as f:
                code = unlock_code(private, f)
        except (BackupError, OSError) as exc:
            print(f"Refused: {exc}", file=sys.stderr)
            return 2
        print(f"Code for this file only (paste it in the admin page, then forget it):\n{code}")
        return 0
    if len(argv) == 4 and argv[0] == "open":
        created = False
        try:
            private = read_private(argv[1])
            with open(argv[2], "rb") as f:
                header, lines = open_lines(private, f)
                with open(argv[3], "x", encoding="utf-8") as out:
                    created = True
                    count = 0
                    for obj in lines:
                        out.write(json.dumps(obj, ensure_ascii=False) + "\n")
                        count += 1
        except (BackupError, OSError, ValueError, zlib.error) as exc:
            if created:
                os.remove(argv[3])  # never leave a partial, unverified copy behind
            print(f"Refused: {exc}", file=sys.stderr)
            return 2
        print(f"Opened backup {header['b']} of organization {header['o']}: {count} lines written to {argv[3]}.")
        return 0
    print("usage: python backup.py keygen <key-file> | open <key-file> <file.onebk> <out.jsonl> | "
          "unlock <key-file> <file.onebk>", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
