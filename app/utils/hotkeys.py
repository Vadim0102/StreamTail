import sys
import tkinter as tk
from tkinter import ttk


def setup_global_hotkeys(root: tk.Tk):
    """
    Универсальный фикс горячих клавиш (Ctrl+C, Ctrl+V, Ctrl+X, Ctrl+A, Ctrl+Z)
    для любых раскладок клавиатуры (включая русскую/кириллицу) во всех
    полях ввода приложения (Entry, ttk.Entry, Text, Combobox).
    """

    def _handle_paste(event):
        widget = event.widget
        try:
            text = widget.clipboard_get()
            if not text:
                return "break"
        except Exception:
            return "break"

        if isinstance(widget, (tk.Entry, ttk.Entry)):
            try:
                if widget.selection_present():
                    first = widget.index(tk.SEL_FIRST)
                    last = widget.index(tk.SEL_LAST)
                    widget.delete(first, last)
                widget.insert(tk.INSERT, text)
                return "break"
            except Exception:
                pass
        elif isinstance(widget, tk.Text):
            try:
                if widget.tag_ranges(tk.SEL):
                    widget.delete(tk.SEL_FIRST, tk.SEL_LAST)
                widget.insert(tk.INSERT, text)
                return "break"
            except Exception:
                pass

        widget.event_generate("<<Paste>>")
        return "break"

    def _handle_copy(event):
        widget = event.widget
        try:
            if isinstance(widget, (tk.Entry, ttk.Entry)):
                if widget.selection_present():
                    text = widget.selection_get()
                    widget.clipboard_clear()
                    widget.clipboard_append(text)
                    return "break"
            elif isinstance(widget, tk.Text):
                if widget.tag_ranges(tk.SEL):
                    text = widget.get(tk.SEL_FIRST, tk.SEL_LAST)
                    widget.clipboard_clear()
                    widget.clipboard_append(text)
                    return "break"
        except Exception:
            pass
        widget.event_generate("<<Copy>>")
        return "break"

    def _handle_cut(event):
        widget = event.widget
        try:
            if isinstance(widget, (tk.Entry, ttk.Entry)):
                if widget.selection_present():
                    text = widget.selection_get()
                    widget.clipboard_clear()
                    widget.clipboard_append(text)
                    first = widget.index(tk.SEL_FIRST)
                    last = widget.index(tk.SEL_LAST)
                    widget.delete(first, last)
                    return "break"
            elif isinstance(widget, tk.Text):
                if widget.tag_ranges(tk.SEL):
                    text = widget.get(tk.SEL_FIRST, tk.SEL_LAST)
                    widget.clipboard_clear()
                    widget.clipboard_append(text)
                    widget.delete(tk.SEL_FIRST, tk.SEL_LAST)
                    return "break"
        except Exception:
            pass
        widget.event_generate("<<Cut>>")
        return "break"

    def _handle_select_all(event):
        widget = event.widget
        try:
            if isinstance(widget, (tk.Entry, ttk.Entry)):
                widget.select_range(0, tk.END)
                widget.icursor(tk.END)
                return "break"
            elif isinstance(widget, tk.Text):
                widget.tag_add(tk.SEL, "1.0", "end-1c")
                widget.mark_set(tk.INSERT, "end-1c")
                widget.see(tk.INSERT)
                return "break"
        except Exception:
            pass
        return "break"

    def _on_key_press(event):
        # Проверяем зажатие Control (или Command на macOS)
        ctrl_down = bool(event.state & 4) or bool(event.state & 0x0004)
        if sys.platform == "darwin":
            ctrl_down = ctrl_down or bool(event.state & 8)

        if not ctrl_down:
            return

        # Проверка по аппаратному keycode и символьным keysym
        kc = getattr(event, "keycode", 0)
        ks = getattr(event, "keysym", "").lower()

        # Ctrl+V (Вставить): keycode 86 / keysym 'v', 'м'
        if kc == 86 or ks in ("v", "cyrillic_em", "cyrillic_m"):
            return _handle_paste(event)

        # Ctrl+C (Копировать): keycode 67 / keysym 'c', 'с'
        elif kc == 67 or ks in ("c", "cyrillic_es", "cyrillic_s"):
            return _handle_copy(event)

        # Ctrl+X (Вырезать): keycode 88 / keysym 'x', 'ч'
        elif kc == 88 or ks in ("x", "cyrillic_che", "cyrillic_ch"):
            return _handle_cut(event)

        # Ctrl+A (Выделить всё): keycode 65 / keysym 'a', 'ф'
        elif kc == 65 or ks in ("a", "cyrillic_ef", "cyrillic_f"):
            return _handle_select_all(event)

        # Ctrl+Z (Отменить): keycode 90 / keysym 'z', 'я'
        elif kc == 90 or ks in ("z", "cyrillic_ya"):
            try:
                event.widget.event_generate("<<Undo>>")
            except Exception:
                pass
            return "break"

    # Применяем обработчик на уровне всех классов текстовых виджетов
    for widget_class in ("Entry", "Text", "TEntry", "TCombobox"):
        root.bind_class(widget_class, "<Key>", _on_key_press, add="+")
