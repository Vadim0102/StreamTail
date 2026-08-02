import sys
import subprocess
import uuid
import os
import base64
from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

_cached_hw_id: str | None = None
_cached_fernet: Fernet | None = None


def get_hardware_id() -> str:
    """Возвращает уникальный идентификатор оборудования (Hardware ID), кэшируя его в памяти."""
    global _cached_hw_id
    if _cached_hw_id:
        return _cached_hw_id

    hw_id = ""
    try:
        if sys.platform == "win32":
            try:
                import winreg
                registry_key = winreg.OpenKey(
                    winreg.HKEY_LOCAL_MACHINE,
                    r"SOFTWARE\Microsoft\Cryptography",
                    0,
                    winreg.KEY_READ | winreg.KEY_WOW64_64KEY
                )
                value, _ = winreg.QueryValueEx(registry_key, "MachineGuid")
                winreg.CloseKey(registry_key)
                if value:
                    hw_id = str(value).strip()
            except Exception:
                pass

            if not hw_id:
                kwargs = {
                    "stdin": subprocess.DEVNULL,
                    "stdout": subprocess.PIPE,
                    "stderr": subprocess.DEVNULL,
                    "shell": True
                }
                if hasattr(subprocess, "STARTUPINFO"):
                    startupinfo = subprocess.STARTUPINFO()
                    startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                    startupinfo.wShowWindow = subprocess.SW_HIDE
                    kwargs["startupinfo"] = startupinfo
                if hasattr(subprocess, "CREATE_NO_WINDOW"):
                    kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW

                try:
                    out = subprocess.check_output("wmic csproduct get uuid", **kwargs)
                    lines = [line.strip() for line in out.decode().split("\n") if line.strip()]
                    if len(lines) > 1:
                        hw_id = lines[1]
                except Exception:
                    pass
        elif sys.platform == "darwin":
            try:
                out = subprocess.check_output("system_profiler SPHardwareDataType | grep 'Hardware UUID'", shell=True)
                hw_id = out.decode().split(":")[1].strip()
            except Exception:
                pass
        else:  # Linux
            for path in ["/sys/class/dmi/id/product_uuid", "/etc/machine-id", "/var/lib/dbus/machine-id"]:
                try:
                    with open(path, "r", encoding="utf-8") as f:
                        hw_id = f.read().strip()
                        if hw_id:
                            break
                except Exception:
                    pass
    except Exception:
        pass

    invalid_ids = ("FFFFFFFF-FFFF-FFFF-FFFF-FFFFFFFFFFFF", "00000000-0000-0000-0000-000000000000")
    if not hw_id or hw_id.upper() in invalid_ids:
        from app.utils.paths import get_app_data_dir
        key_path = get_app_data_dir() / ".device_id"
        if key_path.exists():
            try:
                hw_id = key_path.read_text(encoding="utf-8").strip()
            except Exception:
                pass
        if not hw_id:
            hw_id = str(uuid.uuid4())
            try:
                key_path.write_text(hw_id, encoding="utf-8")
                if sys.platform != "win32":
                    os.chmod(key_path, 0o600)
            except Exception:
                pass

    _cached_hw_id = hw_id
    return hw_id


def _get_fernet_cipher() -> Fernet:
    """Кэширует и возвращает Fernet-ключ (произведенный через PBKDF2HMAC)."""
    global _cached_fernet
    if _cached_fernet is not None:
        return _cached_fernet

    salt = b"StreamTail_HWID_Salt_v2_2026"
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=32,
        salt=salt,
        iterations=100000,
    )
    key = base64.urlsafe_b64encode(kdf.derive(get_hardware_id().encode("utf-8")))
    _cached_fernet = Fernet(key)
    return _cached_fernet


def encrypt_text(plain_text: str) -> str:
    """Шифрует открытый текст с помощью Fernet (AES-128-CBC + HMAC)."""
    if not plain_text:
        return ""
    try:
        cipher = _get_fernet_cipher()
        return cipher.encrypt(plain_text.encode("utf-8")).decode("utf-8")
    except Exception:
        return ""


def decrypt_text(cipher_text: str) -> str:
    """Расшифровывает зашифрованный текст."""
    if not cipher_text:
        return ""
    try:
        cipher = _get_fernet_cipher()
        return cipher.decrypt(cipher_text.encode("utf-8")).decode("utf-8")
    except (InvalidToken, Exception):
        return ""
