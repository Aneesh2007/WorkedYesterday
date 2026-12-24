"""Encryption for the store: AES-256-GCM from OpenSSL.

We do not write our own cipher. Python already depends on OpenSSL's libcrypto,
so we call it directly, and wy stays free of packages to install.

GCM does two jobs. It hides the contents, and it adds a tag that shows whether
they were altered. The label (the object's name) is covered by the tag too, so
one encrypted object cannot be passed off as another.
"""

import ctypes
import ctypes.util
import hashlib
import hmac
import os
import pwd

MAGIC, NONCE, TAG = b"WY1", 12, 16
GET_TAG, SET_TAG = 0x10, 0x11


class CryptoError(Exception):
    pass


def _load():
    for name in ("libcrypto.so.3", ctypes.util.find_library("crypto")):
        try:
            lib = ctypes.CDLL(name) if name else None
            if lib:
                break
        except OSError:
            continue
    else:
        raise CryptoError("wy needs OpenSSL (libcrypto) to encrypt what it stores")
    pointer, integer, data = ctypes.c_void_p, ctypes.c_int, ctypes.c_char_p
    lib.EVP_CIPHER_CTX_new.restype = pointer
    lib.EVP_CIPHER_CTX_free.argtypes = [pointer]
    lib.EVP_CIPHER_CTX_free.restype = None
    lib.EVP_aes_256_gcm.restype = pointer
    lib.EVP_CIPHER_CTX_ctrl.argtypes = [pointer, integer, integer, pointer]
    for kind in ("Encrypt", "Decrypt"):
        getattr(lib, f"EVP_{kind}Init_ex").argtypes = [pointer, pointer, pointer, data, data]
        getattr(lib, f"EVP_{kind}Update").argtypes = [
            pointer, pointer, ctypes.POINTER(integer), data, integer]
        getattr(lib, f"EVP_{kind}Final_ex").argtypes = [
            pointer, pointer, ctypes.POINTER(integer)]
    return lib


_lib = None


def aes_gcm(kind, key, nonce, data, label, tag=None):
    """Encrypt: returns (ciphertext, tag). Decrypt: returns the data, or raises."""
    global _lib
    _lib = _lib or _load()
    init, update, final = (getattr(_lib, f"EVP_{kind}{part}")
                           for part in ("Init_ex", "Update", "Final_ex"))

    def check(result, message="OpenSSL reported an error"):
        if result <= 0:
            raise CryptoError(message)

    context = _lib.EVP_CIPHER_CTX_new()
    try:
        length = ctypes.c_int()
        out = ctypes.create_string_buffer(len(data) + TAG)
        check(init(context, _lib.EVP_aes_256_gcm(), None, key, nonce))
        check(update(context, None, ctypes.byref(length), label, len(label)))
        if data:
            check(update(context, out, ctypes.byref(length), data, len(data)))
        if kind == "Decrypt":
            check(_lib.EVP_CIPHER_CTX_ctrl(context, SET_TAG, TAG,
                                           ctypes.create_string_buffer(tag, TAG)))
        check(final(context, ctypes.create_string_buffer(TAG), ctypes.byref(length)),
              "stored data is damaged, or was made with another key")
        if kind == "Decrypt":
            return out.raw[:len(data)]
        tag = ctypes.create_string_buffer(TAG)
        check(_lib.EVP_CIPHER_CTX_ctrl(context, GET_TAG, TAG, tag))
        return out.raw[:len(data)], tag.raw
    finally:
        _lib.EVP_CIPHER_CTX_free(context)


class Box:
    """Everything we do with the user's key. Each job gets its own derived key."""

    def __init__(self, master):
        self.master = master
        self._data = self.hash("derive", b"contents", raw=True)

    def hash(self, purpose, data, raw=False):
        """A keyed hash (HMAC). Without the key, nobody can test a guess."""
        digest = hmac.new(self.master, purpose.encode() + b"\0" + data, hashlib.sha256)
        return digest.digest() if raw else digest.hexdigest()

    def seal(self, data, label):
        nonce = os.urandom(NONCE)  # must never repeat for the same key
        sealed, tag = aes_gcm("Encrypt", self._data, nonce, data, label.encode())
        return MAGIC + nonce + tag + sealed

    def open(self, blob, label):
        start = len(MAGIC)
        if blob[:start] != MAGIC or len(blob) < start + NONCE + TAG:
            raise CryptoError("stored data is not in the expected format")
        nonce, tag = blob[start:start + NONCE], blob[start + NONCE:start + NONCE + TAG]
        return aes_gcm("Decrypt", self._data, nonce, blob[start + NONCE + TAG:],
                       label.encode(), tag)


def key_path():
    # A relative path would put the key in whatever folder we happen to be in.
    base = os.environ.get("XDG_DATA_HOME", "")
    if not os.path.isabs(base):
        home = os.environ.get("HOME", "")
        if not os.path.isabs(home):
            home = pwd.getpwuid(os.getuid()).pw_dir
        base = os.path.join(home, ".local/share")
    return os.path.join(base, "wy", "key")


def load_box():
    """The user's key. It lives outside every project, so that a copied, synced
    or accidentally published .wy folder cannot be read."""
    path = key_path()
    if not os.path.exists(path):
        try:
            os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
        except OSError as error:
            raise CryptoError(f"cannot create a key in {path}: {error.strerror}")
        draft = f"{path}.{os.getpid()}.{os.urandom(4).hex()}"
        with os.fdopen(os.open(draft, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
            f.write(os.urandom(32))
        try:
            os.link(draft, path)  # fails if another wy got there first
        except FileExistsError:
            pass
        finally:
            os.unlink(draft)
    with open(path, "rb") as f:
        master = f.read()
    if len(master) != 32:
        raise CryptoError(f"{path} is damaged")
    return Box(master)
