import tkinter as tk
from tkinter import ttk, messagebox, simpledialog
import webbrowser
import re
import sys
import asyncio
from PIL import Image

from app.auth import twitch_auth, youtube_auth, vk_auth, goodgame_auth, kick_auth
from app.auth.token_store import is_token_valid
from app.utils import db, theme_manager, profile_manager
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

        self.sub_main, self.canvas_main = self._create_scrollable_subtab(self.sub_notebook, " ⚙️ Основные ")
        self._build_main_settings(self.sub_main)

        self.sub_auth, self.canvas_auth = self._create_scrollable_subtab(self.sub_notebook, " 🔑 Авторизация ")
        self._build_auth_settings(self.sub_auth)

        self.sub_platforms, self.canvas_platforms = self._create_scrollable_subtab(self.sub_notebook, " 🌐 Платформы ")
        self._build_platforms_settings(self.sub_platforms)

        self.sub_tts, self.canvas_tts = self._create_scrollable_subtab(self.sub_notebook, " 🔊 Озвучка (TTS) ")
        self._build_tts_settings(self.sub_tts)

        self.sub_chat, self.canvas_chat = self._create_scrollable_subtab(self.sub_notebook, " 💬 Чат ")
        self._build_chat_settings(self.sub_chat)

        self.sub_integrations, self.canvas_integrations = self._create_scrollable_subtab(self.sub_notebook,
                                                                                         " 🔌 Интеграции ")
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

            frame = ttk.LabelFrame(parent, padding=12)
            frame.pack(fill="x", pady=6)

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
                ttk.Entry(inputs_frame, textvariable=cid_var, width=40).grid(row=row, column=1, sticky="ew", padx=5,
                                                                             pady=2)
                row += 1

                ttk.Label(inputs_frame, text="Client Secret:").grid(row=row, column=0, sticky="w", pady=2)
                entry_sec = ttk.Entry(inputs_frame, textvariable=csec_var, width=40, show="*")
                entry_sec.grid(row=row, column=1, sticky="ew", padx=5, pady=2)
                row += 1

            if data.get("cookie"):
                ttk.Label(inputs_frame, text="Токен / Cookies (браузер / LocalStorage):").grid(row=row, column=0,
                                                                                               sticky="nw", pady=2)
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

    def _build_profile_management_ui(self, parent):
        p_frame = ttk.LabelFrame(parent, text=" 📁 Профили настроек ", padding=12)
        p_frame.pack(fill="x", pady=(0, 10))

        top_row = ttk.Frame(p_frame)
        top_row.pack(fill="x", pady=2)

        ttk.Label(top_row, text="Текущий профиль:", font=("Segoe UI", 10, "bold")).pack(side="left", padx=(0, 8))

        all_profiles = list(profile_manager.get_all_profiles().keys())
        active_prof = profile_manager.get_active_profile_name()

        self.combo_profiles_var = tk.StringVar(value=active_prof)
        self.combo_profiles = ttk.Combobox(
            top_row,
            textvariable=self.combo_profiles_var,
            values=all_profiles,
            state="readonly",
            width=20
        )
        self.combo_profiles.pack(side="left", padx=(0, 8))

        ttk.Button(top_row, text="🔄 Переключить", command=self.on_switch_profile).pack(side="left", padx=2)
        ttk.Button(top_row, text="📋 Клонировать", command=self.on_clone_profile).pack(side="left", padx=2)
        ttk.Button(top_row, text="➕ Новый", command=self.on_create_profile).pack(side="left", padx=2)
        ttk.Button(top_row, text="✏️ Переименовать", command=self.on_rename_profile).pack(side="left", padx=2)
        ttk.Button(top_row, text="🗑 Удалить", command=self.on_delete_profile).pack(side="left", padx=2)

    def _refresh_profiles_combo(self):
        all_profiles = list(profile_manager.get_all_profiles().keys())
        active_prof = profile_manager.get_active_profile_name()
        self.combo_profiles['values'] = all_profiles
        self.combo_profiles_var.set(active_prof)
        self.app_core.gui.update_window_title()

    def on_switch_profile(self):
        selected = self.combo_profiles_var.get().strip()
        if not selected or selected == profile_manager.get_active_profile_name():
            return

        profile_manager.set_active_profile_name(selected)
        new_config = profile_manager.get_current_profile_config()
        self.app_core.update_app_config(new_config)

        self.app_core.gui.clear_all_chat()
        asyncio.create_task(self.app_core.restart_all_chats())

        self._load_form_from_config(new_config)
        self._refresh_profiles_combo()
        self.app_core.event_bus.emit("plugins.loaded", {})
        messagebox.showinfo("Профили", f"Переключено на профиль '{selected}'.")

    def on_clone_profile(self):
        active = profile_manager.get_active_profile_name()
        new_name = simpledialog.askstring("Клонирование профиля", f"Введите название клона для '{active}':",
                                          initialvalue=f"{active} (Копия)")
        if new_name and new_name.strip():
            success = profile_manager.clone_profile(active, new_name.strip())
            if success:
                if messagebox.askyesno("Клонирование",
                                       f"Профиль '{new_name.strip()}' создан. Переключиться на него сейчас?"):
                    self.combo_profiles_var.set(new_name.strip())
                    self.on_switch_profile()
                else:
                    self._refresh_profiles_combo()
            else:
                messagebox.showerror("Ошибка", "Не удалось клонировать профиль (возможно, имя уже существует).")

    def on_create_profile(self):
        new_name = simpledialog.askstring("Новый профиль", "Введите название нового профиля:")
        if new_name and new_name.strip():
            success = profile_manager.create_profile(new_name.strip())
            if success:
                if messagebox.askyesno("Новый профиль", f"Профиль '{new_name.strip()}' создан. Переключиться на него?"):
                    self.combo_profiles_var.set(new_name.strip())
                    self.on_switch_profile()
                else:
                    self._refresh_profiles_combo()
            else:
                messagebox.showerror("Ошибка", "Не удалось создать профиль.")

    def on_rename_profile(self):
        active = profile_manager.get_active_profile_name()
        new_name = simpledialog.askstring("Переименование профиля", f"Новое имя для '{active}':", initialvalue=active)
        if new_name and new_name.strip() and new_name.strip() != active:
            success = profile_manager.rename_profile(active, new_name.strip())
            if success:
                self._refresh_profiles_combo()
                messagebox.showinfo("Переименование", f"Профиль переименован в '{new_name.strip()}'.")
            else:
                messagebox.showerror("Ошибка", "Не удалось переименовать профиль.")

    def on_delete_profile(self):
        active = profile_manager.get_active_profile_name()
        all_profs = profile_manager.get_all_profiles()
        if len(all_profs) <= 1:
            messagebox.showwarning("Внимание", "Нельзя удалить единственный профиль!")
            return

        if messagebox.askyesno("Удаление профиля", f"Вы уверены, что хотите удалить профиль '{active}'?"):
            profile_manager.delete_profile(active)
            new_active = profile_manager.get_active_profile_name()
            new_config = profile_manager.get_current_profile_config()
            self.app_core.update_app_config(new_config)

            self.app_core.gui.clear_all_chat()
            asyncio.create_task(self.app_core.restart_all_chats())

            self._load_form_from_config(new_config)
            self._refresh_profiles_combo()
            self.app_core.event_bus.emit("plugins.loaded", {})
            messagebox.showinfo("Удаление", f"Профиль удален. Активный профиль: '{new_active}'.")

    def _load_form_from_config(self, cfg: dict):
        platforms_config = cfg.get("platforms", {})

        for pid, vars_dict in self.auth_vars.items():
            p_cfg = platforms_config.get(pid, {})
            if "client_id" in vars_dict:
                vars_dict["client_id"].set(str(p_cfg.get("client_id", "")))
            if "client_secret" in vars_dict:
                vars_dict["client_secret"].set(str(p_cfg.get("client_secret", "")))
            if "token" in vars_dict and isinstance(vars_dict["token"], tk.Text):
                vars_dict["token"].delete("1.0", tk.END)
                vars_dict["token"].insert("1.0", str(p_cfg.get("token", "")))

        for plat_name, vars_dict in self.platform_entries.items():
            plat_cfg = platforms_config.get(plat_name, {})
            vars_dict["enabled"].set(plat_cfg.get("enabled", True))
            for key, var in vars_dict.items():
                if key != "enabled" and isinstance(var, tk.StringVar):
                    var.set(str(plat_cfg.get(key, "")))

        tts_cfg = cfg.get("tts", {})
        if hasattr(self, "tts_enabled_var"):
            self.tts_enabled_var.set(tts_cfg.get("enabled", False))
            self.tts_voice_var.set(tts_cfg.get("voice", "ru-RU-DmitryNeural"))
            self.tts_rate_var.set(tts_cfg.get("rate", "+0%"))
            self.tts_vol_var.set(tts_cfg.get("volume", "+0%"))

            saved_dev = tts_cfg.get("audio_device", "По умолчанию")
            self.tts_device_var.set(saved_dev)

            self.tts_read_author_var.set(tts_cfg.get("read_author", True))
            self.tts_template_var.set(tts_cfg.get("template", "{author} пишет: {text}"))
            self.tts_max_len_var.set(str(tts_cfg.get("max_length", 150)))
            self.tts_max_q_var.set(str(tts_cfg.get("max_queue", 10)))

            self.tts_skip_bots_var.set(tts_cfg.get("skip_bots", True))
            self.tts_skip_commands_var.set(tts_cfg.get("skip_commands", True))
            self.tts_skip_dups_var.set(tts_cfg.get("skip_duplicates", True))
            self.tts_dup_cd_var.set(str(tts_cfg.get("duplicate_cooldown", 15)))
            self.tts_blacklist_var.set(tts_cfg.get("blacklisted_users", "Nightbot, StreamElements, Moobot"))
            self.tts_regex_var.set(tts_cfg.get("regex_filter", ""))

            plat_cfg = tts_cfg.get("platforms", {})
            for p_name, var in getattr(self, "tts_plat_vars", {}).items():
                var.set(plat_cfg.get(p_name, True))

        self.update_auth_statuses()

    def _build_platforms_settings(self, parent):
        self._build_profile_management_ui(parent)

        self.platform_entries = {}
        platforms_config = self.app_core.config.get("platforms", {})

        for plat_name in ["twitch", "youtube", "livevk", "kick", "rutube", "goodgame"]:
            plat_cfg = platforms_config.get(plat_name, {})

            p_frame = ttk.LabelFrame(parent, padding=10)
            p_frame.pack(fill="x", pady=5)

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

            if plat_name == "twitch":
                fields.append(("channel", "Имя канала или Ссылка (Username/URL):"))
            elif plat_name == "youtube":
                fields.append(("broadcast_id", "ID или Ссылка на стрим / канал (URL/Handle):"))
            elif plat_name in ["goodgame", "kick"]:
                fields.append(("channel", "Имя канала или Ссылка (Slug/URL):"))
            elif plat_name == "livevk":
                fields.append(("owner_id", "Owner ID или Ссылка на канал (URL/ID):"))
            elif plat_name == "rutube":
                fields.append(("channel_id", "ID Канала или Ссылка на канал/стрим:"))
                fields.append(("broadcast_id", "ID или Ссылка трансляции (опционально):"))

            row = 2
            for key, label_text in fields:
                ttk.Label(p_frame, text=label_text).grid(row=row, column=0, sticky="w", pady=2)

                var = tk.StringVar(value=str(plat_cfg.get(key, "")))
                entry = ttk.Entry(p_frame, textvariable=var, width=45)
                entry.grid(row=row, column=1, sticky="ew", padx=5, pady=2)
                self.platform_entries[plat_name][key] = var

                p_frame.columnconfigure(1, weight=1)
                row += 1

    def _build_tts_settings(self, parent):
        tts_cfg = self.app_core.config.get("tts", {})

        frame = ttk.LabelFrame(parent, text=" Настройки озвучки сообщений (Microsoft Edge TTS) ", padding=15)
        frame.pack(fill="x", pady=5)

        self.tts_enabled_var = tk.BooleanVar(value=tts_cfg.get("enabled", False))
        ttk.Checkbutton(
            frame,
            text="Включить голосовую озвучку чата (TTS)",
            variable=self.tts_enabled_var
        ).pack(anchor="w", pady=(0, 10))

        voice_frame = ttk.Frame(frame)
        voice_frame.pack(fill="x", pady=4)

        ttk.Label(voice_frame, text="Устройство вывода звука:").grid(row=0, column=0, sticky="w", pady=2)

        from app.services.tts_service import get_output_audio_devices
        dev_objects = get_output_audio_devices()
        dev_names = ["По умолчанию"] + [d["name"] for d in dev_objects]

        saved_dev = tts_cfg.get("audio_device", "По умолчанию")
        if not saved_dev or saved_dev not in dev_names:
            saved_dev = "По умолчанию"

        self.tts_device_var = tk.StringVar(value=saved_dev)
        self.combo_tts_device = ttk.Combobox(
            voice_frame,
            textvariable=self.tts_device_var,
            values=dev_names,
            state="readonly",
            width=38
        )
        self.combo_tts_device.grid(row=0, column=1, sticky="ew", padx=(10, 2), pady=2)

        def refresh_devs():
            d_objs = get_output_audio_devices()
            d_names = ["По умолчанию"] + [d["name"] for d in d_objs]
            self.combo_tts_device['values'] = d_names

        ttk.Button(voice_frame, text="🔄", command=refresh_devs, width=3).grid(row=0, column=2, padx=(2, 0))

        ttk.Label(voice_frame, text="Голос диктора:").grid(row=1, column=0, sticky="w", pady=2)

        voices_list = [
            "ru-RU-DmitryNeural (Русский, Мужской)",
            "ru-RU-SvetlanaNeural (Русский, Женский)",
            "ru-RU-ElnaraNeural (Русский, Женский)",
            "en-US-GuyNeural (English, Male)",
            "en-US-AriaNeural (English, Female)",
            "en-US-JennyNeural (English, Female)"
        ]

        current_voice = tts_cfg.get("voice", "ru-RU-DmitryNeural")
        matched_voice = voices_list[0]
        for v in voices_list:
            if v.startswith(current_voice):
                matched_voice = v
                break

        self.tts_voice_var = tk.StringVar(value=matched_voice)
        self.combo_tts_voice = ttk.Combobox(
            voice_frame,
            textvariable=self.tts_voice_var,
            values=voices_list,
            width=38
        )
        self.combo_tts_voice.grid(row=1, column=1, sticky="ew", padx=(10, 2), pady=2)

        ttk.Label(voice_frame, text="Скорость речи:").grid(row=2, column=0, sticky="w", pady=2)
        self.tts_rate_var = tk.StringVar(value=tts_cfg.get("rate", "+0%"))
        combo_rate = ttk.Combobox(
            voice_frame,
            textvariable=self.tts_rate_var,
            values=["-50%", "-25%", "+0%", "+25%", "+50%", "+75%", "+100%"],
            state="readonly",
            width=15
        )
        combo_rate.grid(row=2, column=1, sticky="w", padx=(10, 2), pady=2)

        ttk.Label(voice_frame, text="Громкость:").grid(row=3, column=0, sticky="w", pady=2)
        self.tts_vol_var = tk.StringVar(value=tts_cfg.get("volume", "+0%"))
        combo_vol = ttk.Combobox(
            voice_frame,
            textvariable=self.tts_vol_var,
            values=["-50%", "-25%", "+0%", "+25%", "+50%"],
            state="readonly",
            width=15
        )
        combo_vol.grid(row=3, column=1, sticky="w", padx=(10, 2), pady=2)

        voice_frame.columnconfigure(1, weight=1)

        format_frame = ttk.LabelFrame(parent, text=" Формат озвучки ", padding=15)
        format_frame.pack(fill="x", pady=10)

        self.tts_read_author_var = tk.BooleanVar(value=tts_cfg.get("read_author", True))

        def toggle_template_state():
            if self.tts_read_author_var.get():
                self.entry_tts_template.config(state="normal")
            else:
                self.entry_tts_template.config(state="disabled")

        ttk.Checkbutton(
            format_frame,
            text="Озвучивать имя автора сообщения",
            variable=self.tts_read_author_var,
            command=toggle_template_state
        ).pack(anchor="w", pady=2)

        template_row = ttk.Frame(format_frame)
        template_row.pack(fill="x", pady=5)

        ttk.Label(template_row, text="Шаблон фразы:").pack(side="left")
        self.tts_template_var = tk.StringVar(value=tts_cfg.get("template", "{author} пишет: {text}"))
        self.entry_tts_template = ttk.Entry(template_row, textvariable=self.tts_template_var, width=35)
        self.entry_tts_template.pack(side="left", padx=10)
        toggle_template_state()

        filters_frame = ttk.LabelFrame(parent, text=" 🛡️ Фильтры и пропуск сообщений ", padding=15)
        filters_frame.pack(fill="x", pady=5)

        self.tts_skip_bots_var = tk.BooleanVar(value=tts_cfg.get("skip_bots", True))
        ttk.Checkbutton(
            filters_frame,
            text="Автоматически пропускать ботов (Nightbot, *bot, бейджи ботов)",
            variable=self.tts_skip_bots_var
        ).pack(anchor="w", pady=2)

        self.tts_skip_commands_var = tk.BooleanVar(value=tts_cfg.get("skip_commands", True))
        ttk.Checkbutton(
            filters_frame,
            text="Пропускать команды чата (начинаются с ! и /)",
            variable=self.tts_skip_commands_var
        ).pack(anchor="w", pady=2)

        self.tts_skip_dups_var = tk.BooleanVar(value=tts_cfg.get("skip_duplicates", True))
        dup_row = ttk.Frame(filters_frame)
        dup_row.pack(fill="x", pady=2)
        ttk.Checkbutton(
            dup_row,
            text="Пропускать повторы фраз в чате (флуд/спам одинаковым текстом)",
            variable=self.tts_skip_dups_var
        ).pack(side="left")

        ttk.Label(dup_row, text="Таймаут повтора (сек):").pack(side="left", padx=(15, 5))
        self.tts_dup_cd_var = tk.StringVar(value=str(tts_cfg.get("duplicate_cooldown", 15)))
        combo_dup_cd = ttk.Combobox(
            dup_row,
            textvariable=self.tts_dup_cd_var,
            values=["10", "15", "30", "60"],
            state="readonly",
            width=6
        )
        combo_dup_cd.pack(side="left")

        bl_row = ttk.Frame(filters_frame)
        bl_row.pack(fill="x", pady=4)
        ttk.Label(bl_row, text="Черный список авторов (через запятую):").pack(side="left")
        self.tts_blacklist_var = tk.StringVar(
            value=tts_cfg.get("blacklisted_users", "Nightbot, StreamElements, Moobot"))
        ttk.Entry(bl_row, textvariable=self.tts_blacklist_var, width=35).pack(side="left", padx=10)

        rx_row = ttk.Frame(filters_frame)
        rx_row.pack(fill="x", pady=4)
        ttk.Label(rx_row, text="Пропускать по Regex (регулярное выражение):").pack(side="left")
        self.tts_regex_var = tk.StringVar(value=tts_cfg.get("regex_filter", ""))
        ttk.Entry(rx_row, textvariable=self.tts_regex_var, width=35).pack(side="left", padx=10)

        limits_frame = ttk.LabelFrame(parent, text=" Ограничения и защита от спама ", padding=15)
        limits_frame.pack(fill="x", pady=5)

        lim_row = ttk.Frame(limits_frame)
        lim_row.pack(fill="x", pady=2)

        ttk.Label(lim_row, text="Макс. длина сообщения (символов):").grid(row=0, column=0, sticky="w", pady=2)
        self.tts_max_len_var = tk.StringVar(value=str(tts_cfg.get("max_length", 150)))
        combo_maxlen = ttk.Combobox(
            lim_row,
            textvariable=self.tts_max_len_var,
            values=["75", "100", "150", "200", "300"],
            width=10
        )
        combo_maxlen.grid(row=0, column=1, sticky="w", padx=10, pady=2)

        ttk.Label(lim_row, text="Лимит очереди сообщений:").grid(row=1, column=0, sticky="w", pady=2)
        self.tts_max_q_var = tk.StringVar(value=str(tts_cfg.get("max_queue", 10)))
        combo_maxq = ttk.Combobox(
            lim_row,
            textvariable=self.tts_max_q_var,
            values=["3", "5", "10", "15", "20"],
            width=10
        )
        combo_maxq.grid(row=1, column=1, sticky="w", padx=10, pady=2)

        filter_frame = ttk.LabelFrame(parent, text=" Фильтр платформ для озвучки ", padding=15)
        filter_frame.pack(fill="x", pady=5)

        plat_cfg = tts_cfg.get("platforms", {})
        self.tts_plat_vars = {}

        for p_name, p_label in [
            ("twitch", "Twitch"),
            ("youtube", "YouTube"),
            ("kick", "Kick"),
            ("livevk", "VK Live"),
            ("goodgame", "GoodGame"),
            ("rutube", "RUTUBE")
        ]:
            var = tk.BooleanVar(value=plat_cfg.get(p_name, True))
            self.tts_plat_vars[p_name] = var
            ttk.Checkbutton(filter_frame, text=p_label, variable=var).pack(anchor="w", pady=2)

        btn_row = ttk.Frame(parent)
        btn_row.pack(fill="x", pady=15)

        btn_test = ttk.Button(btn_row, text="🔊 Проверить озвучку (Тест)", command=self.on_test_tts)
        btn_test.pack(side="left", fill="x", expand=True, padx=(0, 5))

        btn_clear_q = ttk.Button(btn_row, text="⏹ Очистить очередь", command=self.on_clear_tts_queue)
        btn_clear_q.pack(side="right", fill="x", expand=True, padx=(5, 0))

    def on_test_tts(self):
        try:
            max_len = int(self.tts_max_len_var.get().strip())
            dup_cd = int(self.tts_dup_cd_var.get().strip())
        except Exception:
            max_len, dup_cd = 150, 15

        test_cfg = {
            "enabled": True,
            "voice": self.tts_voice_var.get().split(" ")[0],
            "rate": self.tts_rate_var.get(),
            "volume": self.tts_vol_var.get(),
            "audio_device": self.tts_device_var.get(),
            "read_author": self.tts_read_author_var.get(),
            "template": self.tts_template_var.get(),
            "max_length": max_len,
            "skip_bots": self.tts_skip_bots_var.get(),
            "skip_commands": self.tts_skip_commands_var.get(),
            "skip_duplicates": self.tts_skip_dups_var.get(),
            "duplicate_cooldown": dup_cd,
            "blacklisted_users": self.tts_blacklist_var.get().strip(),
            "regex_filter": self.tts_regex_var.get().strip()
        }
        asyncio.create_task(self.app_core.tts_service.speak_test(custom_settings=test_cfg))

    def on_clear_tts_queue(self):
        self.app_core.tts_service.clear_queue()
        messagebox.showinfo("Озвучка", "Очередь озвучки очищена и воспроизведение остановлено.")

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
            profile_manager.save_current_profile_config(self.app_core.config)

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

            old_config = self.app_core.config
            new_config = dict(old_config)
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

            if hasattr(self, "tts_enabled_var"):
                try:
                    max_len = int(self.tts_max_len_var.get().strip())
                    max_q = int(self.tts_max_q_var.get().strip())
                    dup_cd = int(self.tts_dup_cd_var.get().strip())
                except Exception:
                    max_len, max_q, dup_cd = 150, 10, 15

                new_config["tts"] = {
                    "enabled": self.tts_enabled_var.get(),
                    "voice": self.tts_voice_var.get().split(" ")[0],
                    "rate": self.tts_rate_var.get(),
                    "volume": self.tts_vol_var.get(),
                    "audio_device": self.tts_device_var.get(),
                    "read_author": self.tts_read_author_var.get(),
                    "template": self.tts_template_var.get(),
                    "max_length": max_len,
                    "max_queue": max_q,
                    "skip_bots": self.tts_skip_bots_var.get(),
                    "skip_commands": self.tts_skip_commands_var.get(),
                    "skip_duplicates": self.tts_skip_dups_var.get(),
                    "duplicate_cooldown": dup_cd,
                    "blacklisted_users": self.tts_blacklist_var.get().strip(),
                    "regex_filter": self.tts_regex_var.get().strip(),
                    "platforms": {p: var.get() for p, var in getattr(self, "tts_plat_vars", {}).items()}
                }

            changed_platforms = set()
            all_enabled_platforms = set()

            link_keys = {
                "twitch": ["channel"],
                "youtube": ["broadcast_id", "channel"],
                "kick": ["channel", "token"],
                "goodgame": ["channel"],
                "livevk": ["owner_id", "token"],
                "rutube": ["channel_id", "broadcast_id", "token"]
            }

            for p_name in ["twitch", "youtube", "livevk", "kick", "rutube", "goodgame"]:
                old_p_cfg = old_config.get("platforms", {}).get(p_name, {})
                new_p_cfg = new_config.get("platforms", {}).get(p_name, {})

                if new_p_cfg.get("enabled"):
                    all_enabled_platforms.add(p_name)

                keys_to_check = link_keys.get(p_name, [])
                for k in keys_to_check:
                    if old_p_cfg.get(k, "").strip() != new_p_cfg.get(k, "").strip():
                        changed_platforms.add(p_name)
                        break

            profile_manager.save_current_profile_config(new_config)
            self.app_core.update_app_config(new_config)

            theme_manager.apply_theme(self.app_core.gui.root)
            self.app_core.gui.apply_theme_to_custom_widgets()

            if changed_platforms:
                if changed_platforms >= all_enabled_platforms and len(all_enabled_platforms) > 0:
                    self.app_core.gui.clear_all_chat()
                    asyncio.create_task(self.app_core.restart_all_chats())
                else:
                    for p in changed_platforms:
                        self.app_core.gui.clear_platform_chat(p)
                        asyncio.create_task(self.app_core.restart_platform_chat(p))

            messagebox.showinfo("Успех", "Все настройки и профиль успешно сохранены!")
            self.app_core.event_bus.emit("plugins.loaded", {})
            self.update_auth_statuses()

        except Exception as e:
            messagebox.showerror("Ошибка", f"Не удалось сохранить настройки: {e}")
        finally:
            self.btn_save.config(state="normal")
