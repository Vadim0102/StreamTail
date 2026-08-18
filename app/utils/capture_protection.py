import sys
import ctypes
import tkinter as tk
from app.utils import db
from app.utils.logger import logger

# Константы Windows Display Affinity
WDA_NONE = 0x00000000                # Захват разрешен
WDA_MONITOR = 0x00000001             # Резерв для старых сборок Windows 10 (черный экран)
WDA_EXCLUDEFROMCAPTURE = 0x00000011  # Полное исключение из захвата (Windows 10 2004+ / Win 11)


def get_window_hwnd(window) -> int | None:
    """Извлекает нативный дескриптор окна (HWND) в среде Windows."""
    if sys.platform != "win32":
        return None

    try:
        window.update_idletasks()
        frame_hex = window.wm_frame()
        if frame_hex:
            return int(frame_hex, 16)
    except Exception:
        pass

    try:
        w_id = window.winfo_id()
        if w_id:
            user32 = ctypes.windll.user32
            # GA_ROOT = 2 (поиск корневого верхнеуровневого окна)
            hwnd = user32.GetAncestor(w_id, 2)
            return hwnd if hwnd else (user32.GetParent(w_id) or w_id)
    except Exception:
        pass

    return None


def set_window_capture_protection(window, enable: bool = True) -> bool:
    """
    Включает или выключает защиту конкретного окна от захвата
    в OBS Studio, Discord, XSplit, видеокартах и утилитах скриншотов.
    """
    if sys.platform != "win32":
        return False

    hwnd = get_window_hwnd(window)
    if not hwnd:
        return False

    try:
        user32 = ctypes.windll.user32
        affinity = WDA_EXCLUDEFROMCAPTURE if enable else WDA_NONE
        res = user32.SetWindowDisplayAffinity(ctypes.c_void_p(hwnd), ctypes.c_uint32(affinity))

        # Фолбэк для Windows 10 ранних версий (< 2004)
        if not res and enable:
            res = user32.SetWindowDisplayAffinity(ctypes.c_void_p(hwnd), ctypes.c_uint32(WDA_MONITOR))

        return bool(res)
    except Exception as e:
        logger.debug(f"CaptureProtection: ошибка установки display affinity: {e!r}")
        return False


def apply_capture_protection_to_app(root_window, enable: bool):
    """Применяет защиту от захвата ко всем открытым окнам приложения."""
    if not root_window or not root_window.winfo_exists():
        return

    set_window_capture_protection(root_window, enable)

    # Применяем ко всем дочерним Toplevel окнам (OBS Dock, настройки, диалоги)
    for child in root_window.winfo_children():
        if isinstance(child, tk.Toplevel) and child.winfo_exists():
            set_window_capture_protection(child, enable)


def protect_window_if_enabled(window):
    """Защищает новое окно, если опция включена в настройках."""
    is_enabled = db.get_setting("hide_from_capture", False)
    if is_enabled:
        window.after(50, lambda: set_window_capture_protection(window, True))
