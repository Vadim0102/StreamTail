import tkinter as tk
from tkinter import ttk, messagebox
import webbrowser
import re
import sys
import asyncio
import time
from PIL import Image

from app.auth import twitch_auth, youtube_auth, vk_auth, goodgame_auth, kick_auth
from app.auth.token_store import is_token_valid
from app.utils import db, theme_manager
from app.utils.config import save_config
from app.utils.paths import get_asset_path
from app.utils.logger import logger


class InstructionsWindow(tk.Toplevel):
    def __init__(self, parent, *args, **kwargs):
        super().__init__(parent, *args, **kwargs)
        self.title("❓ Инструкция: Настройка платформ и OAuth2")
        self.geometry("700x600")
        self.transient(parent)

        self.colors = theme_manager.get_theme_colors()
        self.configure(bg=self.colors["bg"])

        self._set_window_icon()
        self._build_ui()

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


class SettingsTab(ttk.Frame):
    def __init__(self, parent, app_core, *args, **kwargs):
        super().__init__(parent, padding=10, *args, **kwargs)
        self.app_core = app_core
        self.instructions_win = None
        self.auth_status_labels = {}
        self.sub_canvases = []
        self.platform_entries = {}
        self.auth_vars = {}
        self._build_ui()
        self.update_auth_statuses()

    def _create_scrollable_subtab(self, parent_notebook, tab_title):
        tab_frame = ttk.Frame(parent_notebook, padding=10)
        parent_notebook.add(tab_frame, text=tab_title)

        colors = theme_manager.get_theme_colors()

        canvas = tk.Canvas(tab_frame, borderwidth=0, highlightthickness=0, bg=colors["bg"])
        scrollbar = ttk.Scrollbar(tab_frame, orient="vertical", command=canvas.yview)
        scrollable_content = ttk.Frame(canvas, padding=10)

        scrollable_content.bind(
            "<Configure>",
            lambda e: canvas.configure(scrollregion=canvas.bbox("all"))
        )

        canvas_window = canvas.create_window((0, 0), window=scrollable_content, anchor="nw")
        canvas.configure(yscrollcommand=scrollbar.set)

        canvas.bind(
            "<Configure>",
            lambda e: canvas.itemconfig(canvas_window, width=e.width)
        )

        scrollbar.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True)

        self.sub_canvases.append(canvas)
        self._bind_mouse_wheel(tab_frame, canvas)
        return scrollable_content, canvas

    def apply_theme_to_widgets(self):
        colors = theme_manager.get_theme_colors()
        for canvas in self.sub_canvases:
            if canvas.winfo_exists():
                canvas.configure(bg=colors["bg"])

        for auth_dict in self.auth_vars.values():
            for widget in auth_dict.values():
                if isinstance(widget, tk.Text) and widget.winfo_exists():
                    widget.configure(
                        background=colors["field_bg"],
                        foreground=colors["fg"],
                        selectbackground=colors["select_bg"]
                    )

    def _build_ui(self):
        bottom_bar = ttk.Frame(self, padding=(0, 10, 0, 0))
        bottom_bar.pack(side="bottom", fill="x")

        self.btn_save = ttk.Button(bottom_bar, text="💾 Сохранить все настройки", command=self.save_settings)
        self.btn_save.pack(fill="x")

        self.sub_notebook = ttk.Notebook(self)
        self.sub_notebook.pack(fill="both", expand=True)

        # 1. Основные
        self.sub_main, self.canvas_main = self._create_scrollable_subtab(self.sub_notebook, " ⚙️ Основные ")
        self._build_main_settings(self.sub_main)

        # 2. Авторизация
        self.sub_auth, self.canvas_auth = self._create_scrollable_subtab(self.sub_notebook, " 🔑 Авторизация ")
        self._build_auth_settings(self.sub_auth)

        # 3. Платформы
        self.sub_platforms, self.canvas_platforms = self._create_scrollable_subtab(self.sub_notebook, " 🌐 Платформы ")
        self._build_platforms_settings(self.sub_platforms)

        # 4. Чат
        self.sub_chat, self.canvas_chat = self._create_scrollable_subtab(self.sub_notebook, " 💬 Чат ")
        self._build_chat_settings(self.sub_chat)

        # 5. Интеграции
        self.sub_integrations, self.canvas_integrations = self._create_scrollable_subtab(self.sub_notebook, " 🔌 Интеграции ")
        self._build_integrations_settings(self.sub_integrations)

    def _build_main_settings(self, parent):
        app_frame = ttk.LabelFrame(parent, text=" Параметры приложения ", padding=15)
        app_frame.pack(fill="x", pady=5)

        self.hide_to_tray_var = tk.BooleanVar(value=db.get_setting("hide_to_tray", True))
        self.cb_tray = ttk.Checkbutton(
            app_frame,
            text="Сворачивать в трей при закрытии приложения (крестик)",
            variable=self.hide_to_tray_var
        )
        self.cb_tray.pack(anchor="w", pady=5)

        check_frame = ttk.Frame(app_frame)
        check_frame.pack(fill="x", pady=5)
        ttk.Label(check_frame, text="Интервал проверки статуса (сек):").pack(side="left")
        self.interval_var = tk.StringVar(value=str(self.app_core.config["app"].get("check_interval", 15)))
        self.entry_interval = ttk.Entry(check_frame, textvariable=self.interval_var, width=10)
        self.entry_interval.pack(side="left", padx=10)

        proxy_frame = ttk.Frame(app_frame)
        proxy_frame.pack(fill="x", pady=5)
        ttk.Label(proxy_frame, text="Глобальный прокси-сервер (http/socks5):").pack(side="left")
        self.proxy_var = tk.StringVar(value=str(self.app_core.config["app"].get("proxy_url", "")))
        self.entry_proxy = ttk.Entry(proxy_frame, textvariable=self.proxy_var, width=35)
        self.entry_proxy.pack(side="left", padx=10)

        theme_frame = ttk.Frame(app_frame)
        theme_frame.pack(fill="x", pady=5)
        ttk.Label(theme_frame, text="Тема оформления интерфейса:").pack(side="left")

        self.theme_var = tk.StringVar(value=theme_manager.get_current_theme_name())
        self.combo_theme = ttk.Combobox(
            theme_frame,
            textvariable=self.theme_var,
            values=list(theme_manager.THEMES.keys()),
            state="readonly",
            width=25
        )
        self.combo_theme.pack(side="left", padx=10)

    def _build_auth_settings(self, parent):
        top_bar = ttk.Frame(parent)
        top_bar.pack(fill="x", pady=(0, 10))

        ttk.Label(
            top_bar,
            text="🔑 Авторизация аккаунтов (OAuth2 / Cookies)",
            font=("Segoe UI", 12, "bold")
        ).pack(side="left")

        self.btn_instructions = ttk.Button(
            top_bar,
            text="❓ Инструкция по авторизации",
            command=self.open_instructions_window
        )
        self.btn_instructions.pack(side="right")

        self.auth_modules = {
            "twitch": {"name": "Twitch", "module": twitch_auth, "oauth": True},
            "youtube": {"name": "YouTube", "module": youtube_auth, "oauth": True},
            "goodgame": {"name": "GoodGame", "module": goodgame_auth, "oauth": True},
            "kick": {"name": "Kick", "module": kick_auth, "oauth": True, "cookie": True},
            "livevk": {"name": "VK Live", "module": vk_auth, "oauth": True, "cookie": True},
            "rutube": {"name": "RUTUBE", "module": None, "oauth": False, "cookie": True},
        }

        self.auth_vars = {}
        platforms_cfg = self.app_core.config.get("platforms", {})
        colors = theme_manager.get_theme_colors()

        for pid, data in self.auth_modules.items():
            p_cfg = platforms_cfg.get(pid, {})

            # Карточка платформы в подвкладке Авторизация
            frame = ttk.LabelFrame(parent, padding=12)
            frame.pack(fill="x", pady=6)

            # Внутренний заголовок с иконкой
            plugin = self.app_core.plugin_manager.get(pid)
            p_photo = plugin.get_icon_photo() if (plugin and hasattr(plugin, "get_icon_photo")) else None

            header_row = ttk.Frame(frame)
            header_row.pack(fill="x", anchor="w", pady=(0, 8))

            if p_photo:
                lbl_img = ttk.Label(header_row, image=p_photo)
                lbl_img.image = p_photo
                lbl_img.pack(side="left", padx=(0, 6))

            lbl_txt = ttk.Label(header_row, text=data['name'], font=("Segoe UI", 11, "bold"))
            lbl_txt.pack(side="left")

            top_row = ttk.Frame(frame)
            top_row.pack(fill="x", pady=(0, 8))

            status_lbl = ttk.Label(top_row, text="Статус: Проверка...", font=("Segoe UI", 10, "bold"))
            status_lbl.pack(side="left")
            self.auth_status_labels[pid] = status_lbl

            if data["oauth"]:
                btn_auth = ttk.Button(
                    top_row,
                    text="Авторизоваться",
                    command=lambda p=pid, d=data: self.do_platform_auth(p, d)
                )
                btn_auth.pack(side="right")

            inputs_frame = ttk.Frame(frame)
            inputs_frame.pack(fill="x")

            row = 0
            self.auth_vars[pid] = {}

            if data["oauth"]:
                cid_var = tk.StringVar(value=str(p_cfg.get("client_id", "")))
                csec_var = tk.StringVar(value=str(p_cfg.get("client_secret", "")))
                self.auth_vars[pid]["client_id"] = cid_var
                self.auth_vars[pid]["client_secret"] = csec_var

                ttk.Label(inputs_frame, text="Client ID:").grid(row=row, column=0, sticky="w", pady=2)
                ttk.Entry(inputs_frame, textvariable=cid_var, width=40).grid(row=row, column=1, sticky="ew", padx=5, pady=2)
                row += 1

                ttk.Label(inputs_frame, text="Client Secret:").grid(row=row, column=0, sticky="w", pady=2)
                entry_sec = ttk.Entry(inputs_frame, textvariable=csec_var, width=40, show="*")
                entry_sec.grid(row=row, column=1, sticky="ew", padx=5, pady=2)
                row += 1

            if data.get("cookie"):
                ttk.Label(inputs_frame, text="Токен / Cookies (браузер / LocalStorage):").grid(row=row, column=0, sticky="nw", pady=2)
                text_val = str(p_cfg.get("token", ""))
                text_widget = tk.Text(
                    inputs_frame,
                    height=3,
                    wrap="none",
                    font=("Segoe UI", 9),
                    background=colors["field_bg"],
                    foreground=colors["fg"],
                    selectbackground=colors["select_bg"],
                    relief=tk.SOLID,
                    borderwidth=1
                )
                text_widget.insert("1.0", text_val)
                text_widget.grid(row=row, column=1, sticky="ew", padx=5, pady=2)
                self.auth_vars[pid]["token"] = text_widget
                row += 1

            inputs_frame.columnconfigure(1, weight=1)

    def _build_platforms_settings(self, parent):
        self.platform_entries = {}
        platforms_config = self.app_core.config.get("platforms", {})

        for plat_name in ["twitch", "youtube", "livevk", "kick", "rutube", "goodgame"]:
            plat_cfg = platforms_config.get(plat_name, {})

            p_frame = ttk.LabelFrame(parent, padding=10)
            p_frame.pack(fill="x", pady=5)

            # Внутренний заголовок блока с иконкой
            plugin = self.app_core.plugin_manager.get(plat_name)
            p_photo = plugin.get_icon_photo() if (plugin and hasattr(plugin, "get_icon_photo")) else None

            header_row = ttk.Frame(p_frame)
            header_row.grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 6))

            if p_photo:
                lbl_img = ttk.Label(header_row, image=p_photo)
                lbl_img.image = p_photo
                lbl_img.pack(side="left", padx=(0, 6))

            lbl_txt = ttk.Label(header_row, text=plat_name.upper(), font=("Segoe UI", 11, "bold"))
            lbl_txt.pack(side="left")

            enabled_var = tk.BooleanVar(value=plat_cfg.get("enabled", True))
            ttk.Checkbutton(p_frame, text="Платформа включена", variable=enabled_var).grid(
                row=1, column=0, columnspan=2, sticky="w", pady=(0, 5)
            )

            self.platform_entries[plat_name] = {"enabled": enabled_var}

            fields = []

            if plat_name in ["goodgame", "kick"]:
                fields.append(("channel", "Имя канала (Slug/Username):"))

            if plat_name == "livevk":
                fields.append(("owner_id", "Owner ID (ID или имя канала):"))

            if plat_name == "rutube":
                fields.append(("channel_id", "ID Канала или имя:"))

            row = 2
            for key, label_text in fields:
                ttk.Label(p_frame, text=label_text).grid(row=row, column=0, sticky="w", pady=2)

                var = tk.StringVar(value=str(plat_cfg.get(key, "")))
                entry = ttk.Entry(p_frame, textvariable=var, width=45)
                entry.grid(row=row, column=1, sticky="ew", padx=5, pady=2)
                self.platform_entries[plat_name][key] = var

                p_frame.columnconfigure(1, weight=1)
                row += 1

    def _build_chat_settings(self, parent):
        frame = ttk.LabelFrame(parent, text=" Настройки Мультичата ", padding=15)
        frame.pack(fill="x", pady=5)

        ttk.Label(
            frame,
            text="💬 В данном разделе будут доступны расширенные параметры мультичата:",
            font=("Segoe UI", 10, "bold")
        ).pack(anchor="w", pady=(0, 10))

        options = [
            "• Настройка шрифта и размера текста сообщений",
            "• Прозрачность плавающего веб-оверлея OBS",
            "• Автоматическая фильтрация нецензурных слов",
            "• Звуковые уведомления о новых сообщениях в чате",
            "• Настройка собственных чат-команд (например, !ping, !socials)"
        ]

        for opt in options:
            ttk.Label(frame, text=opt, font=("Segoe UI", 9)).pack(anchor="w", pady=2)

    def _build_integrations_settings(self, parent):
        frame = ttk.LabelFrame(parent, text=" Внешние интеграции и сервисы ", padding=15)
        frame.pack(fill="x", pady=5)

        ttk.Label(
            frame,
            text="🔌 Скоро: Подключение сторонних систем и ботов",
            font=("Segoe UI", 10, "bold")
        ).pack(anchor="w", pady=(0, 10))

        integrations = [
            "• Webhooks для оповещения в Discord / Telegram при старте стрима",
            "• Поддержка донатов (DonationAlerts / DonatePay)",
            "• Автоматическое управление сценами OBS Studio через OBS WebSocket",
            "• Интеграция с StreamDeck и внешними контроллерами"
        ]

        for item in integrations:
            ttk.Label(frame, text=item, font=("Segoe UI", 9)).pack(anchor="w", pady=2)

    def update_auth_statuses(self):
        colors = theme_manager.get_theme_colors()

        for pid, data in self.auth_modules.items():
            if pid in self.auth_status_labels:
                lbl = self.auth_status_labels[pid]
                if data["oauth"] and is_token_valid(pid):
                    lbl.config(
                        text="✅ Авторизован (OAuth токен активен)",
                        foreground=colors["text_green"]
                    )
                else:
                    p_cfg = self.app_core.config.get("platforms", {}).get(pid, {})
                    token_val = p_cfg.get("token", "").strip()
                    if token_val:
                        lbl.config(
                            text="✅ Авторизован (задан токен / cookies)",
                            foreground=colors["text_green"]
                        )
                    else:
                        lbl.config(
                            text="❌ Не авторизован",
                            foreground=colors["text_red"]
                        )

    def do_platform_auth(self, pid, data):
        cid = self.auth_vars[pid]["client_id"].get().strip()
        csec = self.auth_vars[pid]["client_secret"].get().strip()

        if not cid:
            messagebox.showwarning("Внимание", f"Укажите Client ID для {data['name']}!")
            return

        if not csec and pid in ("twitch", "youtube", "livevk", "goodgame", "kick"):
            messagebox.showwarning("Внимание", f"Укажите Client Secret для {data['name']}!")
            return

        if pid in self.app_core.config["platforms"]:
            self.app_core.config["platforms"][pid]["client_id"] = cid
            self.app_core.config["platforms"][pid]["client_secret"] = csec
            save_config(self.app_core.config)

        asyncio.create_task(self._run_auth_flow(pid, data, cid, csec))

    async def _run_auth_flow(self, pid, data, cid, csec):
        logger.info(f"Запуск авторизации для {data['name']}...")
        if pid in self.auth_status_labels:
            self.auth_status_labels[pid].config(text="⏳ Ожидание браузера...", foreground="#fab387")

        success = await data["module"].authenticate(cid, csec)

        if success:
            messagebox.showinfo("Успех", f"Авторизация {data['name']} прошла успешно!")
            self.app_core.event_bus.emit("plugins.loaded", {})
        else:
            messagebox.showerror("Ошибка", f"Не удалось авторизовать {data['name']}. Проверьте логи.")

        self.update_auth_statuses()

    def open_instructions_window(self):
        if self.instructions_win is not None and self.instructions_win.winfo_exists():
            self.instructions_win.lift()
            self.instructions_win.focus_force()
        else:
            self.instructions_win = InstructionsWindow(self.winfo_toplevel())

    def _on_mouse_wheel(self, event, canvas):
        if event.num == 5 or event.delta < 0:
            canvas.yview_scroll(1, "units")
        elif event.num == 4 or event.delta > 0:
            canvas.yview_scroll(-1, "units")

    def _bind_mouse_wheel(self, widget, canvas):
        widget.bind("<MouseWheel>", lambda e: self._on_mouse_wheel(e, canvas), add="+")
        widget.bind("<Button-4>", lambda e: self._on_mouse_wheel(e, canvas), add="+")
        widget.bind("<Button-5>", lambda e: self._on_mouse_wheel(e, canvas), add="+")
        for child in widget.winfo_children():
            self._bind_mouse_wheel(child, canvas)

    def save_settings(self):
        self.btn_save.config(state="disabled")
        try:
            try:
                check_interval = int(self.interval_var.get().strip())
                if check_interval < 5:
                    raise ValueError()
            except Exception:
                messagebox.showerror("Ошибка", "Интервал проверки должен быть числом >= 5 сек.")
                return

            db.set_setting("hide_to_tray", self.hide_to_tray_var.get())

            new_config = dict(self.app_core.config)
            new_config["app"]["check_interval"] = check_interval
            new_config["app"]["proxy_url"] = self.proxy_var.get().strip()

            selected_theme = self.theme_var.get()
            db.set_setting("theme_name", selected_theme)

            for pid, vars_dict in self.auth_vars.items():
                plat_cfg = new_config["platforms"].setdefault(pid, {})
                for k, v in vars_dict.items():
                    if isinstance(v, tk.Text):
                        plat_cfg[k] = v.get("1.0", tk.END).strip()
                    elif isinstance(v, tk.StringVar):
                        plat_cfg[k] = v.get().strip()

            for plat_name, vars_dict in self.platform_entries.items():
                plat_cfg = new_config["platforms"].setdefault(plat_name, {})
                plat_cfg["enabled"] = vars_dict["enabled"].get()

                for key, var in vars_dict.items():
                    if key != "enabled":
                        if isinstance(var, tk.Text):
                            plat_cfg[key] = var.get("1.0", tk.END).strip()
                        else:
                            plat_cfg[key] = var.get().strip()

            self.app_core.update_app_config(new_config)

            theme_manager.apply_theme(self.app_core.gui.root)
            self.app_core.gui.apply_theme_to_custom_widgets()

            messagebox.showinfo("Успех", "Все настройки успешно сохранены!")
            self.app_core.event_bus.emit("plugins.loaded", {})
            self.update_auth_statuses()

        except Exception as e:
            messagebox.showerror("Ошибка", f"Не удалось сохранить настройки: {e}")
        finally:
            self.btn_save.config(state="normal")
