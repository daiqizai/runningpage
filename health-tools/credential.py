"""Store the Intervals key using Windows DPAPI, bound to the current Windows user."""
import ctypes
from ctypes import wintypes
import getpass
import os
from pathlib import Path
import sys
import tempfile


class Blob(ctypes.Structure):
    _fields_ = [('size', wintypes.DWORD), ('data', ctypes.POINTER(ctypes.c_ubyte))]


def protect(data, decrypt=False):
    crypt = ctypes.WinDLL('Crypt32', use_last_error=True)
    kernel = ctypes.WinDLL('Kernel32', use_last_error=True)
    buffer = ctypes.create_string_buffer(data)
    source = Blob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte)))
    target = Blob()
    action = crypt.CryptUnprotectData if decrypt else crypt.CryptProtectData
    action.argtypes = [ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.POINTER(Blob),
                       ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(Blob)]
    action.restype = wintypes.BOOL
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    if not action(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(target)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return ctypes.string_at(target.data, target.size)
    finally:
        kernel.LocalFree(target.data)


def key_path():
    return Path(os.environ['LOCALAPPDATA']) / 'PersonalTrainingData' / 'intervals.dpapi'


def read_key():
    if not key_path().is_file():
        raise RuntimeError('Intervals credential is missing. Run credential.py with the current Windows user.')
    return protect(key_path().read_bytes(), decrypt=True).decode('ascii')


if __name__ == '__main__':
    value = (getpass.getpass('Intervals.icu API key: ') if sys.stdin.isatty() else sys.stdin.readline()).strip()
    if not value or not value.isascii() or any(c.isspace() for c in value):
        raise SystemExit('Invalid API key format')
    target = key_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as tmp:
        tmp.write(protect(value.encode('ascii')))
    os.replace(tmp.name, target)
    if read_key() != value:
        raise RuntimeError('DPAPI round trip failed')
    print('Current-user credential saved.')
