import tkinter as tk
from tkinter import ttk
import webbrowser
import re
import sys
from PIL import Image

from app.utils import theme_manager
from app.utils.paths import get_asset_path
from app.utils.logger import logger


class InstructionsWindow(tk.Toplevel):
    """Окно подробных инструкций по авторизации платформ."""

    def __init__(self, parent, *args, **kwargs):
        super().__init__(parent, *args, **kwargs)
        self.title("❓ Инструкция: Настройка платформ и OAuth2")
        self.geometry("700x600")
        self.transient(parent)

        self.colors = theme_manager.get_theme_colors()
        self.configure(bg=self.colors["bg"])

        self._set_window_icon()
        self._build_ui()

        from app.utils.capture_protection import protect_window_if_enabled
        protect_window_if_enabled(self)

    def _set_window_icon(self):
        icon_path = get_asset_path("icon.ico")
        if icon_path.exists():
            try:
                if sys.platform == "win32":
                    self.iconbitmap(str(icon_path))
                else:
                    from PIL import ImageTk
                    img = Image.open(icon_path)
                    photo = ImageTk.PhotoImage(img)
                    self.iconphoto(True, photo)
                    self._icon_ref = photo
            except Exception as e:
                logger.debug(f"Ошибка установки иконки окна инструкций: {e}")

    def _build_ui(self):
        header_frame = ttk.Frame(self, padding=15)
        header_frame.pack(fill=tk.X)

        ttk.Label(
            header_frame,
            text="📖 Как получить ID и секреты платформ",
            font=("Segoe UI", 12, "bold")
        ).pack(anchor="w")

        text_frame = ttk.Frame(self, padding=(15, 0, 15, 10))
        text_frame.pack(fill=tk.BOTH, expand=True)

        self.text_widget = tk.Text(
            text_frame,
            wrap="word",
            font=("Segoe UI", 9, "normal"),
            background=self.colors["field_bg"],
            foreground=self.colors["fg"],
            selectbackground=self.colors["select_bg"],
            selectforeground=self.colors["fg"],
            relief=tk.FLAT,
            padx=12,
            pady=12,
            borderwidth=1
        )
        scrollbar = ttk.Scrollbar(text_frame, command=self.text_widget.yview)
        self.text_widget.configure(yscrollcommand=scrollbar.set)

        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
        self.text_widget.pack(fill=tk.BOTH, expand=True)

        self.text_widget.tag_configure(
            "hyperlink",
            foreground=self.colors.get("text_blue", "#89b4fa"),
            underline=True
        )

        content = self._load_instructions()
        self._insert_content_with_links(content)

        btn_frame = ttk.Frame(self, padding=10)
        btn_frame.pack(fill=tk.X, side=tk.BOTTOM)
        ttk.Button(btn_frame, text="Закрыть", command=self.destroy, width=12).pack(side=tk.RIGHT, padx=5)

    def _load_instructions(self) -> str:
        try:
            path = get_asset_path("instructions.txt")
            if path.exists():
                with open(path, "r", encoding="utf-8") as f:
                    return f.read()
        except Exception as e:
            logger.debug(f"Не удалось загрузить инструкции: {e!r}")

        return "Ошибка: Файл инструкций 'assets/instructions.txt' не найден."

    def _insert_content_with_links(self, content: str):
        self.text_widget.config(state=tk.NORMAL)
        self.text_widget.delete("1.0", tk.END)

        url_pattern = re.compile(r'(https?://[^\s\)\>\]]+)')

        last_idx = 0
        for match in url_pattern.finditer(content):
            start, end = match.span()
            url = match.group(1)

            if start > last_idx:
                self.text_widget.insert(tk.END, content[last_idx:start])

            tag_name = f"link_{start}"
            self.text_widget.insert(tk.END, url, ("hyperlink", tag_name))

            self.text_widget.tag_bind(tag_name, "<Button-1>", lambda e, u=url: webbrowser.open(u))
            self.text_widget.tag_bind(tag_name, "<Enter>", lambda e: self.text_widget.config(cursor="hand2"))
            self.text_widget.tag_bind(tag_name, "<Leave>", lambda e: self.text_widget.config(cursor=""))

            last_idx = end

        if last_idx < len(content):
            self.text_widget.insert(tk.END, content[last_idx:])

        self.text_widget.config(state=tk.DISABLED)
