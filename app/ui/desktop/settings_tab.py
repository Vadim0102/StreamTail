import tkinter as tk
from tkinter import ttk, messagebox, simpledialog
import asyncio
import copy
import json
import re
import secrets
import webbrowser
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from app.auth import twitch_auth, youtube_auth, vk_auth, goodgame_auth, kick_auth
from app.auth.token_store import is_token_valid
from app.utils import db, theme_manager, profile_manager
from app.utils.logger import logger
from app.ui.desktop.settings.instructions_dialog import InstructionsWindow


TTS_PROVIDER_LABELS = {"edge": "Edge TTS", "google": "Google TTS"}
TTS_VOICE_OPTIONS = {
    "edge": [
        "ru-RU-DmitryNeural (Русский, Мужской)",
        "ru-RU-SvetlanaNeural (Русский, Женский)",
        "ru-RU-ElnaraNeural (Русский, Женский)",
        "en-US-GuyNeural (English, Male)",
        "en-US-AriaNeural (English, Female)",
        "en-US-JennyNeural (English, Female)",
    ],
    "google": ["ru", "en", "uk", "de", "fr", "es", "it", "pl", "tr", "ja", "zh-CN"],
}
PROXY_MODE_LABELS = {
    "system": "Системный / по умолчанию",
    "direct": "Без прокси",
    "custom": "Свой прокси",
}


def _proxy_mode(value):
    raw = str(value or "").strip().strip("\"'").strip()
    if not raw:
        return "system"
    if raw.casefold() in {"none", "-", "disabled", "откл", "0"}:
        return "direct"
    return "custom"


def _proxy_config_value(mode, value):
    if mode == "direct":
        return "disabled"
    if mode == "custom":
        return value.strip()
    return ""


class SettingsTab(ttk.Frame):
    def __init__(self, parent, app_core, *args, **kwargs):
        super().__init__(parent, padding=10, *args, **kwargs)
        self.app_core = app_core
        self.instructions_win = None
        self.auth_status_labels = {}
        self.sub_canvases = []
        self.platform_entries = {}
        self.auth_vars = {}
        self.is_tokens_visible = False
        self.is_ds_visible = False
        self.is_tg_visible = False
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

        if hasattr(self, "announcement_template_text") and self.announcement_template_text.winfo_exists():
            self.announcement_template_text.configure(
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

        self.sub_credentials, self.canvas_credentials = self._create_scrollable_subtab(
            self.sub_notebook, " 🔐 Credentials "
        )
        self._build_credentials_settings(self.sub_credentials)

        self.sub_platforms, self.canvas_platforms = self._create_scrollable_subtab(self.sub_notebook, " 🌐 Платформы ")
        self._build_platforms_settings(self.sub_platforms)

        self.sub_hooks, self.canvas_hooks = self._create_scrollable_subtab(self.sub_notebook, " 📣 Вебхуки / Анонсы ")
        self._build_webhooks_settings(self.sub_hooks)

        self.sub_tts, self.canvas_tts = self._create_scrollable_subtab(self.sub_notebook, " 🔊 Озвучка (TTS) ")
        self._build_tts_settings(self.sub_tts)

        self.sub_chat, self.canvas_chat = self._create_scrollable_subtab(self.sub_notebook, " 💬 Чат ")
        self._build_chat_settings(self.sub_chat)

    def _on_toggle_capture_protection(self):
        enabled = self.hide_from_capture_var.get()
        db.set_setting("hide_from_capture", enabled)
        from app.utils.capture_protection import apply_capture_protection_to_app
        apply_capture_protection_to_app(self.app_core.gui.root, enabled)

    def _build_main_settings(self, parent):
        app_frame = ttk.LabelFrame(parent, text=" Параметры приложения ", padding=15)
        app_frame.pack(fill="x", pady=5)

        self.hide_to_tray_var = tk.BooleanVar(master=self, value=db.get_setting("hide_to_tray", True))
        self.cb_tray = ttk.Checkbutton(
            app_frame,
            text="Сворачивать в трей при закрытии приложения (крестик)",
            variable=self.hide_to_tray_var
        )
        self.cb_tray.pack(anchor="w", pady=3)

        # Чекбокс защиты от захвата экрана
        self.hide_from_capture_var = tk.BooleanVar(
            master=self,
            value=db.get_setting("hide_from_capture", False)
        )
        self.cb_capture = ttk.Checkbutton(
            app_frame,
            text="🛡️ Скрывать окна StreamTail от захвата экрана (OBS, Discord, стрим)",
            variable=self.hide_from_capture_var,
            command=self._on_toggle_capture_protection
        )
        self.cb_capture.pack(anchor="w", pady=3)

        ttk.Label(
            app_frame,
            text="   └ Окна программы будут видны вам, но скрыты на стриме и видеозаписи (Windows 10/11).",
            font=("Segoe UI", 8, "italic"),
            foreground="#6c7086"
        ).pack(anchor="w", pady=(0, 6))

        check_frame = ttk.Frame(app_frame)
        check_frame.pack(fill="x", pady=5)
        ttk.Label(check_frame, text="Интервал проверки статуса (сек):").pack(side="left")
        self.interval_var = tk.StringVar(master=self, value=str(self.app_core.config["app"].get("check_interval", 15)))
        self.entry_interval = ttk.Entry(check_frame, textvariable=self.interval_var, width=10)
        self.entry_interval.pack(side="left", padx=10)

        proxy_frame = ttk.Frame(app_frame)
        proxy_frame.pack(fill="x", pady=5)
        ttk.Label(proxy_frame, text="Глобальный прокси:").pack(side="left")
        global_proxy = self.app_core.config["app"].get("proxy_url", "")
        self.proxy_mode_var = tk.StringVar(master=self, value=PROXY_MODE_LABELS[_proxy_mode(global_proxy)])
        self.combo_proxy_mode = ttk.Combobox(
            proxy_frame,
            textvariable=self.proxy_mode_var,
            values=list(PROXY_MODE_LABELS.values()),
            state="readonly",
            width=28,
        )
        self.combo_proxy_mode.pack(side="left", padx=(10, 4))
        self.proxy_var = tk.StringVar(master=self, value=str(global_proxy) if _proxy_mode(global_proxy) == "custom" else "")
        self.entry_proxy = ttk.Entry(proxy_frame, textvariable=self.proxy_var, width=35)
        self.entry_proxy.pack(side="left", padx=4)
        self.combo_proxy_mode.bind("<<ComboboxSelected>>", lambda _event: self._update_global_proxy_entry())
        self._update_global_proxy_entry()
        ttk.Label(
            app_frame,
            text="Системный режим использует прокси Windows; «Без прокси» подключается напрямую. "
                 "Настройки подключения по умолчанию наследуют этот режим.",
            wraplength=760,
            foreground="#6c7086",
        ).pack(anchor="w", padx=2, pady=(0, 5))

        theme_frame = ttk.Frame(app_frame)
        theme_frame.pack(fill="x", pady=5)
        ttk.Label(theme_frame, text="Тема оформления интерфейса:").pack(side="left")

        self.theme_var = tk.StringVar(master=self, value=theme_manager.get_current_theme_name())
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
                cid_var = tk.StringVar(master=self, value=str(p_cfg.get("client_id", "")))
                csec_var = tk.StringVar(master=self, value=str(p_cfg.get("client_secret", "")))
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
                ttk.Label(inputs_frame, text="Токен / Cookies:").grid(row=row, column=0, sticky="nw", pady=2)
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

        self.combo_profiles_var = tk.StringVar(master=self, value=active_prof)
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

    def _load_form_from_config(self, config: dict):
        """Полная синхронизация полей ввода интерфейса при смене профиля конфигурации."""
        app_cfg = config.get("app", {})
        self.interval_var.set(str(app_cfg.get("check_interval", 15)))
        proxy_value = app_cfg.get("proxy_url", "")
        proxy_mode = _proxy_mode(proxy_value)
        self.proxy_mode_var.set(PROXY_MODE_LABELS[proxy_mode])
        self.proxy_var.set(str(proxy_value) if proxy_mode == "custom" else "")
        self._update_global_proxy_entry()
        self.hide_to_tray_var.set(db.get_setting("hide_to_tray", True))

        theme_name = db.get_setting("theme_name", theme_manager.get_current_theme_name())
        self.theme_var.set(theme_name)

        if hasattr(self, "overlay_token_var"):
            self.overlay_token_var.set(str(app_cfg.get("overlay_token", "")))
        if hasattr(self, "overlay_hide_commands_var"):
            overlay_cfg = config.get("overlay", {})
            tts_cfg = config.get("tts", {})
            self.overlay_hide_commands_var.set(overlay_cfg.get("hide_commands", False))
            self.overlay_command_prefixes_var.set(
                overlay_cfg.get("command_prefixes", tts_cfg.get("command_prefixes", "!./?$#"))
            )
        if hasattr(self, "foxviewer_gifs_var"):
            self.foxviewer_gifs_var.set(
                (config.get("chat_features", {}) or {}).get("foxviewer_gifs", True)
            )
        if hasattr(self, "remote_overlay_url_var"):
            default_remote = "https://vadim0102.github.io/StreamTail/overlay.html"
            self.remote_overlay_url_var.set(str(app_cfg.get("remote_overlay_url") or default_remote))
        self._update_overlay_links()

        hooks_cfg = config.get("announcements", {})
        if hasattr(self, "ds_webhook_var"):
            self.ds_webhook_var.set(hooks_cfg.get("discord_webhook_url", ""))
            self.tg_token_var.set(hooks_cfg.get("telegram_bot_token", ""))
            self.tg_chat_var.set(hooks_cfg.get("telegram_chat_id", ""))
            if hasattr(self, "announcement_template_text") and self.announcement_template_text.winfo_exists():
                self.announcement_template_text.delete("1.0", tk.END)
                default_tmpl = (
                    "🔴 НАЧИНАЕМ СТРИМ: {title}\n"
                    "🎮 Категория: {game}\n\n"
                    "Присоединяйтесь к эфиру, трансляция идет на площадках:\n"
                    "{twitch_start}🟣 [Twitch]({twitch_link})\n{twitch_end}"
                    "{youtube_start}🔴 [YouTube]({youtube_link})\n{youtube_end}"
                    "{kick_start}🟢 [Kick]({kick_link})\n{kick_end}"
                    "{livevk_start}🔵 [VK Видео Live]({livevk_link})\n{livevk_end}"
                    "{goodgame_start}🟠 [GoodGame]({goodgame_link})\n{goodgame_end}"
                    "{rutube_start}⚪ [RUTUBE]({rutube_link})\n{rutube_end}\n"
                    "#stream #стрим #live"
                )
                self.announcement_template_text.insert("1.0", hooks_cfg.get("template") or default_tmpl)

        platforms_cfg = config.get("platforms", {})
        self.platform_draft = copy.deepcopy(platforms_cfg)
        self.credential_draft = copy.deepcopy(config.get("credentials", []))
        self._refresh_credentials_tree()
        self._render_platform_instances()
        for p_name, vars_dict in self.platform_entries.items():
            p_cfg = platforms_cfg.get(p_name, {})
            if p_cfg:
                vars_dict["enabled"].set(p_cfg.get("enabled", True))
                for k, v in vars_dict.items():
                    if k in ("credential_id", "chat_credential_id"):
                        option_ids = self.credential_option_ids.get((p_name, k), {})
                        selected_id = str(p_cfg.get(k, "") or "")
                        v.set(next(
                            (label for label, credential_id in option_ids.items() if credential_id == selected_id),
                            "По умолчанию (первый подходящий)",
                        ))
                        continue
                    if k != "enabled":
                        if k == "proxy_mode":
                            v.set(PROXY_MODE_LABELS[_proxy_mode(p_cfg.get("proxy_url", ""))])
                            continue
                        if k == "proxy_url":
                            proxy_value = p_cfg.get("proxy_url", "")
                            v.set(str(proxy_value) if _proxy_mode(proxy_value) == "custom" else "")
                            continue
                        if isinstance(v, tk.Text):
                            v.delete("1.0", tk.END)
                            custom_config = {key: value for key, value in p_cfg.items() if key != "enabled"}
                            v.insert("1.0", json.dumps(custom_config, ensure_ascii=False, indent=2))
                        else:
                            v.set(str(p_cfg.get(k, "")))

        for pid, vars_dict in self.auth_vars.items():
            p_cfg = platforms_cfg.get(pid, {})
            for k, widget_or_var in vars_dict.items():
                val = str(p_cfg.get(k, ""))
                if isinstance(widget_or_var, tk.Text) and widget_or_var.winfo_exists():
                    widget_or_var.delete("1.0", tk.END)
                    widget_or_var.insert("1.0", val)
                elif isinstance(widget_or_var, tk.StringVar):
                    widget_or_var.set(val)

        tts_cfg = config.get("tts", {})
        if hasattr(self, "tts_enabled_var"):
            self.tts_enabled_var.set(tts_cfg.get("enabled", False))
            provider = tts_cfg.get("provider", "edge")
            self.tts_provider_var.set(TTS_PROVIDER_LABELS.get(provider, TTS_PROVIDER_LABELS["edge"]))
            self._update_tts_voice_options()
            voice_name = tts_cfg.get("voice", "ru-RU-DmitryNeural")
            selected_voice = self._match_tts_voice(voice_name, provider)
            self.tts_voice_var.set(selected_voice)
            self.tts_device_var.set(tts_cfg.get("audio_device", "По умолчанию"))
            self.tts_proxy_var.set(tts_cfg.get("proxy_url", ""))
            self.tts_rate_var.set(tts_cfg.get("rate", "+0%"))
            self.tts_vol_var.set(tts_cfg.get("volume", "+0%"))
            self.tts_read_author_var.set(tts_cfg.get("read_author", True))
            self.tts_template_var.set(tts_cfg.get("template", "{author} пишет: {text}"))
            self.tts_max_len_var.set(str(tts_cfg.get("max_length", 150)))
            self.tts_max_q_var.set(str(tts_cfg.get("max_queue", 10)))
            self.tts_skip_bots_var.set(tts_cfg.get("skip_bots", True))
            self.tts_skip_commands_var.set(tts_cfg.get("skip_commands", True))
            self.tts_command_prefixes_var.set(tts_cfg.get("command_prefixes", "!./?$#"))
            self.tts_skip_dups_var.set(tts_cfg.get("skip_duplicates", True))
            self.tts_dup_cd_var.set(str(tts_cfg.get("duplicate_cooldown", 15)))
            self.tts_blacklist_var.set(tts_cfg.get("blacklisted_users", "Nightbot, StreamElements, Moobot"))
            self.tts_regex_var.set(tts_cfg.get("regex_filter", ""))

            self._build_tts_platform_controls(self.tts_platform_frame, tts_cfg)

        self.update_auth_statuses()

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
        new_name = simpledialog.askstring("Клонирование профиля", f"Введите название клона для '{active}':", initialvalue=f"{active} (Копия)")
        if new_name and new_name.strip():
            success = profile_manager.clone_profile(active, new_name.strip())
            if success:
                if messagebox.askyesno("Клонирование", f"Профиль '{new_name.strip()}' создан. Переключиться на него?"):
                    self.combo_profiles_var.set(new_name.strip())
                    self.on_switch_profile()
                else:
                    self._refresh_profiles_combo()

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

    def on_rename_profile(self):
        active = profile_manager.get_active_profile_name()
        new_name = simpledialog.askstring("Переименование профиля", f"Новое имя для '{active}':", initialvalue=active)
        if new_name and new_name.strip() and new_name.strip() != active:
            success = profile_manager.rename_profile(active, new_name.strip())
            if success:
                self._refresh_profiles_combo()
                messagebox.showinfo("Переименование", f"Профиль переименован в '{new_name.strip()}'.")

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

    def _build_platforms_settings(self, parent):
        self._build_profile_management_ui(parent)

        self.platform_entries = {}
        self.platform_draft = copy.deepcopy(self.app_core.config.get("platforms", {}))
        self.credential_draft = copy.deepcopy(self.app_core.config.get("credentials", []))
        ttk.Label(
            parent,
            text="Наборы cookies/API credentials управляются во вкладке «Credentials».",
            foreground="#6c7086",
        ).pack(anchor="w", pady=(4, 6))
        ttk.Label(
            parent,
            text="Для подключения выберите системный/глобальный режим, прямое подключение или свой прокси.",
            wraplength=760,
            foreground="#6c7086",
        ).pack(anchor="w", pady=(4, 6))
        add_row = ttk.Frame(parent)
        add_row.pack(fill="x", pady=(8, 4))
        ttk.Label(
            add_row,
            text="Добавить подключение (авторизация общая для платформы):",
        ).pack(side="left")
        self.add_platform_var = tk.StringVar(master=self, value="twitch")
        self.add_platform_combo = ttk.Combobox(
            add_row,
            textvariable=self.add_platform_var,
            values=["twitch", "youtube", "livevk", "kick", "rutube", "goodgame", "custom"],
            state="readonly",
            width=14,
        )
        self.add_platform_combo.pack(side="left", padx=6)
        ttk.Button(add_row, text="➕ Добавить", command=self._add_platform_instance).pack(side="left")
        self.platform_instances_frame = ttk.Frame(parent)
        self.platform_instances_frame.pack(fill="x", pady=4)
        self._render_platform_instances()

    def _build_credentials_settings(self, parent):
        self.credential_draft = copy.deepcopy(self.app_core.config.get("credentials", []))
        credentials_frame = ttk.LabelFrame(parent, text=" Cookies и API credentials ", padding=8)
        credentials_frame.pack(fill="x", pady=(6, 8))
        ttk.Label(
            credentials_frame,
            text="В записи можно хранить API access token/cookies и OAuth Client ID/Secret. Выберите её для API во вкладке «Платформы»; для чата можно выбрать отдельную. Секреты хранятся локально в зашифрованном профиле.",
        ).pack(anchor="w")
        self.credentials_tree = ttk.Treeview(
            credentials_frame,
            columns=("platform", "name"),
            show="headings",
            height=3,
        )
        self.credentials_tree.heading("platform", text="Платформа")
        self.credentials_tree.heading("name", text="Название")
        self.credentials_tree.column("platform", width=120, stretch=False)
        self.credentials_tree.column("name", width=280)
        self.credentials_tree.pack(fill="x", pady=4)
        credential_buttons = ttk.Frame(credentials_frame)
        credential_buttons.pack(anchor="e")
        ttk.Button(
            credential_buttons,
            text="Добавить",
            command=self._edit_credential,
        ).pack(side="left", padx=2)
        ttk.Button(
            credential_buttons,
            text="Изменить",
            command=lambda: self._edit_credential(edit=True),
        ).pack(side="left", padx=2)
        ttk.Button(
            credential_buttons,
            text="Удалить",
            command=self._delete_credential,
        ).pack(side="left", padx=2)
        self._refresh_credentials_tree()

    def _refresh_credentials_tree(self):
        if not hasattr(self, "credentials_tree"):
            return
        children = self.credentials_tree.get_children()
        if children:
            self.credentials_tree.delete(*children)
        for item in self.credential_draft:
            if isinstance(item, dict):
                self.credentials_tree.insert(
                    "",
                    "end",
                    iid=str(item.get("id", "")),
                    values=(str(item.get("platform", "")).upper(), item.get("name", "")),
                )

    def _edit_credential(self, edit=False):
        if not self._capture_platform_entries():
            return
        selected_id = ""
        if edit:
            selection = self.credentials_tree.selection()
            if not selection:
                messagebox.showinfo("Credentials", "Выберите набор для изменения.")
                return
            selected_id = selection[0]
        existing = next(
            (item for item in self.credential_draft if str(item.get("id", "")) == selected_id),
            {},
        )
        dialog = tk.Toplevel(self)
        dialog.title("Изменить credentials" if edit else "Добавить credentials")
        dialog.transient(self.winfo_toplevel())
        dialog.grab_set()
        dialog.resizable(False, False)

        name_var = tk.StringVar(master=dialog, value=str(existing.get("name", "")))
        platform_var = tk.StringVar(master=dialog, value=str(existing.get("platform", "twitch")))
        secret_var = tk.StringVar(master=dialog, value=str(existing.get("secret", "")))
        client_id_var = tk.StringVar(master=dialog, value=str(existing.get("client_id", "")))
        client_secret_var = tk.StringVar(master=dialog, value=str(existing.get("client_secret", "")))
        ttk.Label(dialog, text="Название:").grid(row=0, column=0, sticky="w", padx=10, pady=5)
        ttk.Entry(dialog, textvariable=name_var, width=48).grid(row=0, column=1, padx=10, pady=5)
        ttk.Label(dialog, text="Платформа:").grid(row=1, column=0, sticky="w", padx=10, pady=5)
        ttk.Combobox(
            dialog,
            textvariable=platform_var,
            values=("twitch", "youtube", "kick", "livevk", "goodgame", "rutube"),
            state="readonly",
            width=45,
        ).grid(row=1, column=1, padx=10, pady=5)
        ttk.Label(dialog, text="API access token / cookies:").grid(
            row=2, column=0, sticky="w", padx=10, pady=5
        )
        secret_entry = ttk.Entry(dialog, textvariable=secret_var, width=48, show="•")
        secret_entry.grid(row=2, column=1, padx=10, pady=5)
        reveal_var = tk.BooleanVar(master=dialog, value=False)
        ttk.Checkbutton(
            dialog,
            text="Показать",
            variable=reveal_var,
            command=lambda: secret_entry.configure(show="" if reveal_var.get() else "•"),
        ).grid(row=3, column=1, sticky="w", padx=10)
        ttk.Label(dialog, text="OAuth Client ID:").grid(row=4, column=0, sticky="w", padx=10, pady=5)
        ttk.Entry(dialog, textvariable=client_id_var, width=48).grid(row=4, column=1, padx=10, pady=5)
        ttk.Label(dialog, text="OAuth Client Secret:").grid(row=5, column=0, sticky="w", padx=10, pady=5)
        client_secret_entry = ttk.Entry(dialog, textvariable=client_secret_var, width=48, show="•")
        client_secret_entry.grid(row=5, column=1, padx=10, pady=5)
        ttk.Checkbutton(
            dialog,
            text="Показать OAuth secret",
            command=lambda: client_secret_entry.configure(
                show="" if client_secret_entry.cget("show") else "•"
            ),
        ).grid(row=6, column=1, sticky="w", padx=10)

        def save_credential():
            name = name_var.get().strip()
            platform = platform_var.get().strip().lower()
            secret = secret_var.get().strip()
            client_id = client_id_var.get().strip()
            client_secret = client_secret_var.get().strip()
            if (
                not name
                or not (secret or client_id)
                or bool(client_id) != bool(client_secret)
                or platform not in ("twitch", "youtube", "kick", "livevk", "goodgame", "rutube")
            ):
                messagebox.showerror(
                    "Credentials",
                    "Укажите название и платформу, а также API-токен/cookies или заполните оба поля OAuth.",
                    parent=dialog,
                )
                return
            credential_id = selected_id or secrets.token_hex(8)
            updated = {
                "id": credential_id,
                "name": name,
                "platform": platform,
                "secret": secret,
                "client_id": client_id,
                "client_secret": client_secret,
            }
            if selected_id:
                self.credential_draft = [
                    updated if str(item.get("id", "")) == selected_id else item
                    for item in self.credential_draft
                ]
            else:
                self.credential_draft.append(updated)
            self._refresh_credentials_tree()
            self._render_platform_instances()
            dialog.destroy()

        buttons = ttk.Frame(dialog)
        buttons.grid(row=7, column=0, columnspan=2, sticky="e", padx=10, pady=10)
        ttk.Button(buttons, text="Сохранить", command=save_credential).pack(side="left", padx=3)
        ttk.Button(buttons, text="Отмена", command=dialog.destroy).pack(side="left", padx=3)

    def _delete_credential(self):
        if not self._capture_platform_entries():
            return
        selection = self.credentials_tree.selection()
        if not selection:
            messagebox.showinfo("Credentials", "Выберите набор для удаления.")
            return
        credential_id = selection[0]
        if not messagebox.askyesno("Удалить credentials", "Удалить выбранный набор?"):
            return
        self.credential_draft = [
            item for item in self.credential_draft
            if str(item.get("id", "")) != credential_id
        ]
        self._refresh_credentials_tree()
        self._render_platform_instances()

    def _remove_platform_instance(self, instance_id: str) -> None:
        if not messagebox.askyesno("Удалить подключение", f"Удалить подключение «{instance_id}»?"):
            return
        if not self._capture_platform_entries():
            return
        platform_type = self._platform_type(instance_id)
        remaining = [
            name for name in self.platform_draft
            if name != instance_id and self._platform_type(name) == platform_type
        ]
        if instance_id == platform_type and remaining:
            shared_keys = ("client_id", "client_secret", "token")
            target = self.platform_draft[remaining[0]]
            for key in shared_keys:
                if self.platform_draft[instance_id].get(key) and not target.get(key):
                    target[key] = self.platform_draft[instance_id][key]
        del self.platform_draft[instance_id]
        self._render_platform_instances()

    @staticmethod
    def _platform_type(instance_id):
        return str(instance_id).lower().split("__", 1)[0]

    def _add_platform_instance(self):
        if not self._capture_platform_entries():
            return
        platform_type = self.add_platform_var.get()
        if platform_type == "custom":
            display_name = simpledialog.askstring("Своя платформа", "Название подключения:")
            if not display_name or not display_name.strip():
                return
            slug = re.sub(r"[^a-z0-9]+", "-", display_name.strip().lower()).strip("-") or "platform"
            instance_id = f"custom__{slug}"
            suffix = 2
            while instance_id in self.platform_draft:
                instance_id = f"custom__{slug}-{suffix}"
                suffix += 1
            self.platform_draft[instance_id] = {
                "enabled": True,
                "name": display_name.strip(),
                "color": "#89b4fa",
                "channel": "",
                "status_url": "",
                "status_method": "GET",
                "status_headers": {},
                "status_live_path": "is_live",
                "status_title_path": "title",
                "status_game_path": "game",
                "status_viewers_path": "viewers",
                "chat_mode": "none",
                "chat_url": "",
                "chat_method": "GET",
                "chat_headers": {},
                "chat_subscribe": {},
                "chat_messages_path": "",
                "chat_id_path": "id",
                "chat_author_path": "author",
                "chat_text_path": "text",
                "chat_timestamp_path": "timestamp",
                "poll_interval": 5,
                "send_url": "",
                "send_method": "POST",
                "send_headers": {},
                "send_body": {"text": "{text}"},
            }
            self._render_platform_instances()
            return
        existing = [
            key for key in self.platform_draft
            if self._platform_type(key) == platform_type
        ]
        instance_id = platform_type
        suffix = 2
        while instance_id in self.platform_draft:
            instance_id = f"{platform_type}__{suffix}"
            suffix += 1

        new_config = {"enabled": True}
        if platform_type in ("twitch", "goodgame", "kick"):
            new_config["channel"] = ""
        elif platform_type == "youtube":
            new_config.update({"channel": "", "broadcast_id": ""})
        elif platform_type == "livevk":
            new_config["owner_id"] = ""
        elif platform_type == "rutube":
            new_config.update({"channel_id": "", "broadcast_id": ""})
        self.platform_draft[instance_id] = new_config
        self._render_platform_instances()

    def _capture_platform_entries(self) -> bool:
        for instance_id, vars_dict in self.platform_entries.items():
            platform_cfg = self.platform_draft.setdefault(instance_id, {})
            for key, var in vars_dict.items():
                if key in ("credential_id", "chat_credential_id"):
                    option_ids = self.credential_option_ids.get((instance_id, key), {})
                    platform_cfg[key] = option_ids.get(var.get(), "")
                    continue
                if key == "proxy_mode":
                    continue
                if key == "proxy_url":
                    mode = next(
                        (mode for mode, label in PROXY_MODE_LABELS.items() if vars_dict["proxy_mode"].get() == label),
                        "system",
                    )
                    if mode == "custom" and not var.get().strip():
                        messagebox.showerror("Прокси", f"Укажите адрес прокси для подключения {instance_id}.")
                        return False
                    platform_cfg[key] = _proxy_config_value(mode, var.get())
                    continue
                if isinstance(var, tk.Text):
                    try:
                        custom_config = json.loads(var.get("1.0", tk.END))
                    except json.JSONDecodeError as exc:
                        messagebox.showerror("Своя платформа", f"Некорректный JSON в {instance_id}: {exc}")
                        return False
                    if not isinstance(custom_config, dict):
                        messagebox.showerror(
                            "Своя платформа",
                            f"Настройки {instance_id} должны быть JSON-объектом.",
                        )
                        return False
                    enabled = platform_cfg.get("enabled", True)
                    platform_cfg.clear()
                    platform_cfg.update(custom_config)
                    platform_cfg["enabled"] = enabled
                else:
                    platform_cfg[key] = var.get()
        return True

    def _render_platform_instances(self):
        if not hasattr(self, "platform_instances_frame"):
            return
        for child in self.platform_instances_frame.winfo_children():
            child.destroy()
        self.platform_entries = {}
        self.credential_option_ids = {}

        field_labels = {
            "twitch": [("channel", "Имя канала:")],
            "youtube": [
                ("channel", "Имя YouTube-канала или @handle:"),
                ("broadcast_id", "ID выбранного видео/стрима (если нужно):"),
            ],
            "goodgame": [("channel", "Имя канала:")],
            "kick": [("channel", "Имя канала:")],
            "livevk": [("owner_id", "Имя канала или Owner ID:")],
            "rutube": [
                ("channel_id", "Имя канала или ID:"),
                ("broadcast_id", "ID трансляции (если нужно):"),
            ],
        }

        counts = {}
        for instance_id, plat_cfg in self.platform_draft.items():
            platform_type = self._platform_type(instance_id)
            if platform_type == "custom":
                label = str(plat_cfg.get("name") or instance_id)
                p_frame = ttk.LabelFrame(
                    self.platform_instances_frame,
                    text=f" {label} (Custom API) ",
                    padding=10,
                )
                p_frame.pack(fill="x", pady=5)
                enabled_var = tk.BooleanVar(master=self, value=plat_cfg.get("enabled", True))
                ttk.Checkbutton(
                    p_frame,
                    text="Подключение включено",
                    variable=enabled_var,
                ).pack(anchor="w")
                ttk.Button(
                    p_frame,
                    text="Удалить подключение",
                    command=lambda name=instance_id: self._remove_platform_instance(name),
                ).pack(anchor="e")
                ttk.Label(
                    p_frame,
                    text="JSON: status_url/status_headers, chat_mode (none, polling, websocket), send_url/send_body. "
                         "Пути к данным задаются через точку, например data.messages.",
                    wraplength=700,
                ).pack(anchor="w", pady=(3, 5))
                colors = theme_manager.get_theme_colors()
                config_text = tk.Text(
                    p_frame,
                    height=16,
                    wrap="none",
                    font=("Consolas", 9),
                    background=colors["field_bg"],
                    foreground=colors["fg"],
                    selectbackground=colors["select_bg"],
                )
                custom_config = {key: value for key, value in plat_cfg.items() if key != "enabled"}
                config_text.insert("1.0", json.dumps(custom_config, ensure_ascii=False, indent=2))
                config_text.pack(fill="x", expand=True, pady=(0, 4))
                self.platform_entries[instance_id] = {
                    "enabled": enabled_var,
                    "custom_config_json": config_text,
                }
                continue
            if platform_type not in field_labels:
                continue
            counts[platform_type] = counts.get(platform_type, 0) + 1
            label = platform_type.upper()
            if counts[platform_type] > 1:
                label += f" — подключение {counts[platform_type]}"

            p_frame = ttk.LabelFrame(self.platform_instances_frame, text=f" {label} ", padding=10)
            p_frame.pack(fill="x", pady=5)
            enabled_var = tk.BooleanVar(master=self, value=plat_cfg.get("enabled", True))
            ttk.Checkbutton(p_frame, text="Подключение включено", variable=enabled_var).grid(
                row=0, column=0, columnspan=2, sticky="w", pady=(0, 5)
            )
            ttk.Button(
                p_frame,
                text="Удалить подключение",
                command=lambda name=instance_id: self._remove_platform_instance(name),
            ).grid(row=0, column=2, sticky="e", padx=5, pady=(0, 5))
            self.platform_entries[instance_id] = {"enabled": enabled_var}
            row = 1
            for key, label_text in field_labels[platform_type] + [
                ("display_name", "Короткое имя подключения (необязательно):"),
                ("brand_color", "Цвет подключения (#RRGGBB):"),
                ("proxy_url", "Прокси подключения:"),
            ]:
                ttk.Label(p_frame, text=label_text).grid(row=row, column=0, sticky="w", pady=2)
                if key == "proxy_url":
                    mode = _proxy_mode(plat_cfg.get(key, ""))
                    mode_var = tk.StringVar(master=self, value=PROXY_MODE_LABELS[mode])
                    combo = ttk.Combobox(
                        p_frame,
                        textvariable=mode_var,
                        values=list(PROXY_MODE_LABELS.values()),
                        state="readonly",
                        width=26,
                    )
                    combo.grid(row=row, column=1, sticky="ew", padx=5, pady=2)
                    proxy_var = tk.StringVar(
                        master=self,
                        value=str(plat_cfg.get(key, "")) if mode == "custom" else "",
                    )
                    proxy_entry = ttk.Entry(p_frame, textvariable=proxy_var, width=35)
                    proxy_entry.grid(row=row, column=2, sticky="ew", padx=5, pady=2)
                    proxy_entry.configure(state="normal" if mode == "custom" else "disabled")
                    combo.bind(
                        "<<ComboboxSelected>>",
                        lambda _event, mode_var=mode_var, entry=proxy_entry:
                            entry.configure(state="normal" if mode_var.get() == PROXY_MODE_LABELS["custom"] else "disabled"),
                    )
                    self.platform_entries[instance_id]["proxy_mode"] = mode_var
                    self.platform_entries[instance_id][key] = proxy_var
                    row += 1
                    continue
                var = tk.StringVar(master=self, value=str(plat_cfg.get(key, "")))
                ttk.Entry(p_frame, textvariable=var, width=45).grid(
                    row=row, column=1, sticky="ew", padx=5, pady=2
                )
                self.platform_entries[instance_id][key] = var
                row += 1
            if platform_type in ("twitch", "youtube", "kick", "livevk", "goodgame", "rutube"):
                matching_credentials = [
                    item for item in self.credential_draft
                    if isinstance(item, dict)
                    and str(item.get("platform", "")).lower() == platform_type
                ]
                default_label = "По умолчанию (первый подходящий)"
                labels = [default_label]
                option_ids = {default_label: ""}
                selected_labels = {}
                for item in matching_credentials:
                    credential_id = str(item.get("id", ""))
                    option_label = f"{item.get('name') or credential_id} ({credential_id})"
                    labels.append(option_label)
                    option_ids[option_label] = credential_id
                    selected_labels[credential_id] = option_label
                self.credential_option_ids[(instance_id, "credential_id")] = option_ids
                self.credential_option_ids[(instance_id, "chat_credential_id")] = option_ids
                for key, label_text in (
                    ("credential_id", "Credentials платформы:"),
                    ("chat_credential_id", "Credentials чата:"),
                ):
                    ttk.Label(p_frame, text=label_text).grid(
                        row=row, column=0, sticky="w", pady=2
                    )
                    selected_id = str(plat_cfg.get(key, "") or "")
                    selected_label = selected_labels.get(selected_id, default_label)
                    var = tk.StringVar(master=self, value=selected_label)
                    ttk.Combobox(
                        p_frame,
                        textvariable=var,
                        values=labels,
                        state="readonly",
                        width=42,
                    ).grid(row=row, column=1, columnspan=2, sticky="ew", padx=5, pady=2)
                    self.platform_entries[instance_id][key] = var
                    row += 1
            p_frame.columnconfigure(1, weight=1)
            p_frame.columnconfigure(2, weight=2)

    def _toggle_ds_visibility(self):
        """Переключает скрытие/показ Discord Webhook URL."""
        self.is_ds_visible = not self.is_ds_visible
        show_char = "" if self.is_ds_visible else "•"
        if hasattr(self, "btn_toggle_ds") and self.btn_toggle_ds.winfo_exists():
            self.btn_toggle_ds.config(text="🙈 Скрыть" if self.is_ds_visible else "👁️ Показать")
        if hasattr(self, "entry_ds_webhook") and self.entry_ds_webhook.winfo_exists():
            self.entry_ds_webhook.config(show=show_char)

    def _toggle_tg_visibility(self):
        """Переключает скрытие/показ Telegram Bot Token."""
        self.is_tg_visible = not self.is_tg_visible
        show_char = "" if self.is_tg_visible else "•"
        if hasattr(self, "btn_toggle_tg") and self.btn_toggle_tg.winfo_exists():
            self.btn_toggle_tg.config(text="🙈 Скрыть" if self.is_tg_visible else "👁️ Показать")
        if hasattr(self, "entry_tg_token") and self.entry_tg_token.winfo_exists():
            self.entry_tg_token.config(show=show_char)

    def _build_webhooks_settings(self, parent):
        hooks_cfg = self.app_core.config.get("announcements", {})
        colors = theme_manager.get_theme_colors()

        p_frame = ttk.LabelFrame(parent, text=" Настройки анонсов и Вебхуков ", padding=12)
        p_frame.pack(fill="x", pady=5)

        # ── Discord Webhook ──
        ds_header = ttk.Frame(p_frame)
        ds_header.pack(fill="x", pady=(0, 2))
        ttk.Label(ds_header, text="Discord Webhook URL:").pack(side="left")
        self.btn_toggle_ds = ttk.Button(
            ds_header,
            text="👁️ Показать",
            command=self._toggle_ds_visibility,
            width=11
        )
        self.btn_toggle_ds.pack(side="right")

        self.ds_webhook_var = tk.StringVar(master=self, value=hooks_cfg.get("discord_webhook_url", ""))
        self.entry_ds_webhook = ttk.Entry(
            p_frame,
            textvariable=self.ds_webhook_var,
            width=50,
            show="•"
        )
        self.entry_ds_webhook.pack(fill="x", pady=(0, 10))

        # ── Telegram Bot Token ──
        tg_header = ttk.Frame(p_frame)
        tg_header.pack(fill="x", pady=(0, 2))
        ttk.Label(tg_header, text="Telegram Bot Token:").pack(side="left")
        self.btn_toggle_tg = ttk.Button(
            tg_header,
            text="👁️ Показать",
            command=self._toggle_tg_visibility,
            width=11
        )
        self.btn_toggle_tg.pack(side="right")

        self.tg_token_var = tk.StringVar(master=self, value=hooks_cfg.get("telegram_bot_token", ""))
        self.entry_tg_token = ttk.Entry(
            p_frame,
            textvariable=self.tg_token_var,
            width=50,
            show="•"
        )
        self.entry_tg_token.pack(fill="x", pady=(0, 10))

        # ── Telegram Chat ID ──
        ttk.Label(p_frame, text="Telegram Chat ID / Channel (@channelname или -100xxx):").pack(anchor="w", pady=(0, 2))
        self.tg_chat_var = tk.StringVar(master=self, value=hooks_cfg.get("telegram_chat_id", ""))
        ttk.Entry(p_frame, textvariable=self.tg_chat_var, width=50).pack(fill="x", pady=(0, 10))

        # ── Блок шаблона анонса ──
        tmpl_header = ttk.Frame(p_frame)
        tmpl_header.pack(fill="x", pady=(5, 4))

        ttk.Label(
            tmpl_header,
            text="Шаблон текста анонса:",
            font=("Segoe UI", 9, "bold")
        ).pack(side="left")

        presets = {
            "Markdown (ссылки в тексте)": (
                "🔴 НАЧИНАЕМ СТРИМ: {title}\n"
                "🎮 Категория: {game}\n\n"
                "Смотрите эфир на удобной площадке:\n"
                "{twitch_start}🟣 [Twitch]({twitch_link})\n{twitch_end}"
                "{youtube_start}🔴 [YouTube]({youtube_link})\n{youtube_end}"
                "{kick_start}🟢 [Kick]({kick_link})\n{kick_end}"
                "{livevk_start}🔵 [VK Видео Live]({livevk_link})\n{livevk_end}"
                "{goodgame_start}🟠 [GoodGame]({goodgame_link})\n{goodgame_end}"
                "{rutube_start}⚪ [RUTUBE]({rutube_link})\n{rutube_end}\n"
                "#stream #стрим #live"
            ),
            "Эмодзи-список (прямые URL)": (
                "🔴 СТРИМ ОНЛАЙН: {title}\n"
                "🎮 Игра: {game}\n\n"
                "Трансляция доступна по ссылкам:\n"
                "{twitch_start}• Twitch: {twitch_link}\n{twitch_end}"
                "{youtube_start}• YouTube: {youtube_link}\n{youtube_end}"
                "{kick_start}• Kick: {kick_link}\n{kick_end}"
                "{livevk_start}• VK Live: {livevk_link}\n{livevk_end}"
                "{goodgame_start}• GoodGame: {goodgame_link}\n{goodgame_end}"
                "{rutube_start}• RUTUBE: {rutube_link}\n{rutube_end}\n"
                "#stream #live"
            ),
            "Классический (авто-список {links})": (
                "🔴 НАЧИНАЕМ СТРИМ: {title}\n"
                "🎮 Категория: {game}\n\n"
                "Присоединяйтесь к эфиру:\n"
                "{links}\n\n"
                "#stream #стрим #live"
            )
        }

        preset_var = tk.StringVar(master=self, value="Выбрать готовый шаблон...")
        preset_combo = ttk.Combobox(
            tmpl_header,
            textvariable=preset_var,
            values=list(presets.keys()),
            state="readonly",
            width=28
        )
        preset_combo.pack(side="right")

        def apply_preset(event=None):
            selected = preset_var.get()
            if selected in presets:
                self.announcement_template_text.delete("1.0", tk.END)
                self.announcement_template_text.insert("1.0", presets[selected])

        preset_combo.bind("<<ComboboxSelected>>", apply_preset)

        tags_bar = ttk.Frame(p_frame)
        tags_bar.pack(fill="x", pady=(0, 4))

        def insert_tag(tag_str):
            self.announcement_template_text.insert(tk.INSERT, tag_str)
            self.announcement_template_text.focus_set()

        ttk.Button(tags_bar, text="+ {title}", command=lambda: insert_tag("{title}")).pack(side="left", padx=1)
        ttk.Button(tags_bar, text="+ {game}", command=lambda: insert_tag("{game}")).pack(side="left", padx=1)
        ttk.Button(tags_bar, text="+ {links}", command=lambda: insert_tag("{links}")).pack(side="left", padx=1)

        ttk.Label(tags_bar, text="| Блоки:").pack(side="left", padx=(6, 2))
        ttk.Button(tags_bar, text="YouTube", command=lambda: insert_tag("{youtube_start}🔴 [YouTube]({youtube_link})\n{youtube_end}")).pack(side="left", padx=1)
        ttk.Button(tags_bar, text="Twitch", command=lambda: insert_tag("{twitch_start}🟣 [Twitch]({twitch_link})\n{twitch_end}")).pack(side="left", padx=1)
        ttk.Button(tags_bar, text="Kick", command=lambda: insert_tag("{kick_start}🟢 [Kick]({kick_link})\n{kick_end}")).pack(side="left", padx=1)
        ttk.Button(tags_bar, text="VK", command=lambda: insert_tag("{livevk_start}🔵 [VK Live]({livevk_link})\n{livevk_end}")).pack(side="left", padx=1)
        ttk.Button(tags_bar, text="GoodGame", command=lambda: insert_tag("{goodgame_start}🟠 [GoodGame]({goodgame_link})\n{goodgame_end}")).pack(side="left", padx=1)
        ttk.Button(tags_bar, text="RUTUBE", command=lambda: insert_tag("{rutube_start}⚪ [RUTUBE]({rutube_link})\n{rutube_end}")).pack(side="left", padx=1)

        default_template = presets["Markdown (ссылки в тексте)"]
        template_val = hooks_cfg.get("template") or default_template

        self.announcement_template_text = tk.Text(
            p_frame,
            height=7,
            wrap="word",
            font=("Consolas", 9),
            background=colors["field_bg"],
            foreground=colors["fg"],
            selectbackground=colors["select_bg"],
            relief=tk.SOLID,
            borderwidth=1
        )
        self.announcement_template_text.insert("1.0", template_val)
        self.announcement_template_text.pack(fill="x", pady=(0, 5))

        ttk.Label(
            p_frame,
            text="💡 Подсказка: Блоки {платформа_start}...{платформа_end} отображаются, только если платформа включена.",
            font=("Segoe UI", 8, "italic"),
            foreground="#6c7086"
        ).pack(anchor="w")

    def _build_tts_settings(self, parent):
        tts_cfg = self.app_core.config.get("tts", {})

        frame = ttk.LabelFrame(parent, text=" Настройки озвучки сообщений ", padding=15)
        frame.pack(fill="x", pady=5)

        self.tts_enabled_var = tk.BooleanVar(master=self, value=tts_cfg.get("enabled", False))
        ttk.Checkbutton(
            frame,
            text="Включить голосовую озвучку чата (TTS)",
            variable=self.tts_enabled_var
        ).pack(anchor="w", pady=(0, 10))

        voice_frame = ttk.Frame(frame)
        voice_frame.pack(fill="x", pady=4)

        ttk.Label(voice_frame, text="Движок озвучки:").grid(row=0, column=0, sticky="w", pady=2)
        self.tts_provider_var = tk.StringVar(
            master=self,
            value=TTS_PROVIDER_LABELS.get(tts_cfg.get("provider", "edge"), TTS_PROVIDER_LABELS["edge"]),
        )
        self.combo_tts_provider = ttk.Combobox(
            voice_frame,
            textvariable=self.tts_provider_var,
            values=list(TTS_PROVIDER_LABELS.values()),
            state="readonly",
            width=38,
        )
        self.combo_tts_provider.grid(row=0, column=1, sticky="ew", padx=(10, 2), pady=2)
        self.combo_tts_provider.bind("<<ComboboxSelected>>", lambda _event: self._update_tts_voice_options())

        ttk.Label(voice_frame, text="Устройство вывода звука:").grid(row=1, column=0, sticky="w", pady=2)

        from app.services.tts_service import get_output_audio_devices
        dev_objects = get_output_audio_devices()
        dev_names = ["По умолчанию"] + [d["name"] for d in dev_objects]

        saved_dev = tts_cfg.get("audio_device", "По умолчанию")
        if not saved_dev or saved_dev not in dev_names:
            saved_dev = "По умолчанию"

        self.tts_device_var = tk.StringVar(master=self, value=saved_dev)
        self.combo_tts_device = ttk.Combobox(
            voice_frame,
            textvariable=self.tts_device_var,
            values=dev_names,
            state="readonly",
            width=38
        )
        self.combo_tts_device.grid(row=1, column=1, sticky="ew", padx=(10, 2), pady=2)

        def refresh_devs():
            d_objs = get_output_audio_devices()
            d_names = ["По умолчанию"] + [d["name"] for d in d_objs]
            self.combo_tts_device['values'] = d_names

        ttk.Button(voice_frame, text="🔄", command=refresh_devs, width=3).grid(row=1, column=2, padx=(2, 0))

        ttk.Label(voice_frame, text="HTTP(S)-прокси для TTS:").grid(row=5, column=0, sticky="w", pady=2)
        self.tts_proxy_var = tk.StringVar(master=self, value=tts_cfg.get("proxy_url", ""))
        ttk.Entry(voice_frame, textvariable=self.tts_proxy_var).grid(
            row=5, column=1, columnspan=2, sticky="ew", padx=(10, 2), pady=2
        )
        ttk.Label(
            voice_frame,
            text="Google TTS использует язык и системный прокси; скорость и громкость доступны в Edge TTS. SOCKS5 для Edge не поддерживается.",
            foreground="#888888",
        ).grid(row=6, column=1, columnspan=2, sticky="w", padx=(10, 2))

        ttk.Label(voice_frame, text="Голос / язык:").grid(row=2, column=0, sticky="w", pady=2)

        current_provider = tts_cfg.get("provider", "edge")
        voices_list = TTS_VOICE_OPTIONS.get(current_provider, TTS_VOICE_OPTIONS["edge"])
        current_voice = tts_cfg.get(
            "voice",
            "ru-RU-DmitryNeural" if current_provider == "edge" else "ru",
        )
        matched_voice = self._match_tts_voice(current_voice, current_provider)

        self.tts_voice_var = tk.StringVar(master=self, value=matched_voice)
        self.tts_voice_options = voices_list
        self.combo_tts_voice = ttk.Combobox(
            voice_frame,
            textvariable=self.tts_voice_var,
            values=voices_list,
            width=38
        )
        self.combo_tts_voice.grid(row=2, column=1, sticky="ew", padx=(10, 2), pady=2)

        ttk.Label(voice_frame, text="Скорость речи:").grid(row=3, column=0, sticky="w", pady=2)
        self.tts_rate_var = tk.StringVar(master=self, value=tts_cfg.get("rate", "+0%"))
        combo_rate = ttk.Combobox(
            voice_frame,
            textvariable=self.tts_rate_var,
            values=["-50%", "-25%", "+0%", "+25%", "+50%", "+75%", "+100%"],
            state="readonly",
            width=15
        )
        combo_rate.grid(row=3, column=1, sticky="w", padx=(10, 2), pady=2)

        ttk.Label(voice_frame, text="Громкость:").grid(row=4, column=0, sticky="w", pady=2)
        self.tts_vol_var = tk.StringVar(master=self, value=tts_cfg.get("volume", "+0%"))
        combo_vol = ttk.Combobox(
            voice_frame,
            textvariable=self.tts_vol_var,
            values=["-50%", "-25%", "+0%", "+25%", "+50%"],
            state="readonly",
            width=15
        )
        combo_vol.grid(row=4, column=1, sticky="w", padx=(10, 2), pady=2)

        voice_frame.columnconfigure(1, weight=1)

        format_frame = ttk.LabelFrame(parent, text=" Формат озвучки ", padding=15)
        format_frame.pack(fill="x", pady=10)

        self.tts_read_author_var = tk.BooleanVar(master=self, value=tts_cfg.get("read_author", True))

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
        self.tts_template_var = tk.StringVar(master=self, value=tts_cfg.get("template", "{author} пишет: {text}"))
        self.entry_tts_template = ttk.Entry(template_row, textvariable=self.tts_template_var, width=35)
        self.entry_tts_template.pack(side="left", padx=10)
        toggle_template_state()

        filters_frame = ttk.LabelFrame(parent, text=" 🛡️ Фильтры и пропуск сообщений ", padding=15)
        filters_frame.pack(fill="x", pady=5)

        self.tts_skip_bots_var = tk.BooleanVar(master=self, value=tts_cfg.get("skip_bots", True))
        ttk.Checkbutton(
            filters_frame,
            text="Автоматически пропускать ботов (Nightbot, *bot, бейджи ботов)",
            variable=self.tts_skip_bots_var
        ).pack(anchor="w", pady=2)

        self.tts_skip_commands_var = tk.BooleanVar(master=self, value=tts_cfg.get("skip_commands", True))
        ttk.Checkbutton(
            filters_frame,
            text="Пропускать команды чата (начинаются с ! и /)",
            variable=self.tts_skip_commands_var
        ).pack(anchor="w", pady=2)
        command_prefix_row = ttk.Frame(filters_frame)
        command_prefix_row.pack(fill="x", pady=3)
        ttk.Label(command_prefix_row, text="Префиксы команд (например, !./?$#):").pack(side="left")
        self.tts_command_prefixes_var = tk.StringVar(
            master=self,
            value=tts_cfg.get("command_prefixes", "!./?$#"),
        )
        ttk.Entry(command_prefix_row, textvariable=self.tts_command_prefixes_var, width=24).pack(side="left", padx=8)

        self.tts_skip_dups_var = tk.BooleanVar(master=self, value=tts_cfg.get("skip_duplicates", True))
        dup_row = ttk.Frame(filters_frame)
        dup_row.pack(fill="x", pady=2)
        ttk.Checkbutton(
            dup_row,
            text="Пропускать повторы фраз в чате (флуд/спам одинаковым текстом)",
            variable=self.tts_skip_dups_var
        ).pack(side="left")

        ttk.Label(dup_row, text="Таймаут повтора (сек):").pack(side="left", padx=(15, 5))
        self.tts_dup_cd_var = tk.StringVar(master=self, value=str(tts_cfg.get("duplicate_cooldown", 15)))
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
            master=self,
            value=tts_cfg.get("blacklisted_users", "Nightbot, StreamElements, Moobot")
        )
        ttk.Entry(bl_row, textvariable=self.tts_blacklist_var, width=35).pack(side="left", padx=10)

        rx_row = ttk.Frame(filters_frame)
        rx_row.pack(fill="x", pady=4)
        ttk.Label(rx_row, text="Пропускать по Regex (регулярное выражение):").pack(side="left")
        self.tts_regex_var = tk.StringVar(master=self, value=tts_cfg.get("regex_filter", ""))
        ttk.Entry(rx_row, textvariable=self.tts_regex_var, width=35).pack(side="left", padx=10)

        limits_frame = ttk.LabelFrame(parent, text=" Ограничения и защита от спама ", padding=15)
        limits_frame.pack(fill="x", pady=5)

        lim_row = ttk.Frame(limits_frame)
        lim_row.pack(fill="x", pady=2)

        ttk.Label(lim_row, text="Макс. длина сообщения (символов):").grid(row=0, column=0, sticky="w", pady=2)
        self.tts_max_len_var = tk.StringVar(master=self, value=str(tts_cfg.get("max_length", 150)))
        combo_maxlen = ttk.Combobox(
            lim_row,
            textvariable=self.tts_max_len_var,
            values=["75", "100", "150", "200", "300"],
            width=10
        )
        combo_maxlen.grid(row=0, column=1, sticky="w", padx=10, pady=2)

        ttk.Label(lim_row, text="Лимит очереди сообщений:").grid(row=1, column=0, sticky="w", pady=2)
        self.tts_max_q_var = tk.StringVar(master=self, value=str(tts_cfg.get("max_queue", 10)))
        combo_maxq = ttk.Combobox(
            lim_row,
            textvariable=self.tts_max_q_var,
            values=["3", "5", "10", "15", "20"],
            width=10
        )
        combo_maxq.grid(row=1, column=1, sticky="w", padx=10, pady=2)

        filter_frame = ttk.LabelFrame(parent, text=" Фильтр платформ для озвучки ", padding=15)
        filter_frame.pack(fill="x", pady=5)
        self.tts_platform_frame = filter_frame
        self._build_tts_platform_controls(filter_frame, tts_cfg)

        btn_row = ttk.Frame(parent)
        btn_row.pack(fill="x", pady=15)

        btn_test = ttk.Button(btn_row, text="🔊 Проверить озвучку (Тест)", command=self.on_test_tts)
        btn_test.pack(side="left", fill="x", expand=True, padx=(0, 5))

        btn_clear_q = ttk.Button(btn_row, text="⏹ Очистить очередь", command=self.on_clear_tts_queue)
        btn_clear_q.pack(side="right", fill="x", expand=True, padx=(5, 0))

    def _build_tts_platform_controls(self, parent, tts_cfg):
        for child in parent.winfo_children():
            child.destroy()

        self.tts_plat_vars = {}
        self.tts_platform_provider_vars = {}
        self.tts_platform_voice_vars = {}
        enabled_cfg = tts_cfg.get("platforms", {})
        provider_cfg = tts_cfg.get("platform_providers", {})
        voice_cfg = tts_cfg.get("platform_voices", {})
        default_voice = tts_cfg.get("voice", "ru-RU-DmitryNeural")
        default_provider = tts_cfg.get("provider", "edge")
        plugins = self.app_core.plugin_manager.all()
        if not plugins:
            ttk.Label(parent, text="Нет добавленных подключений.").pack(anchor="w", pady=2)
            return

        for name, plugin in plugins.items():
            platform_type = name.lower().split("__", 1)[0]
            enabled = enabled_cfg.get(name, enabled_cfg.get(platform_type, True))
            provider = provider_cfg.get(name, provider_cfg.get(platform_type, default_provider))
            voice = voice_cfg.get(name, voice_cfg.get(platform_type, default_voice))
            if provider == "google" and voice == default_voice:
                voice = "ru"
            channel = (
                getattr(plugin, "channel_slug", "")
                or getattr(plugin, "owner_id", "")
                or ""
            )
            label = getattr(plugin, "display_name", name)
            if channel:
                label = f"{label} — {channel}"

            row = ttk.Frame(parent)
            row.pack(fill="x", pady=2)
            enabled_var = tk.BooleanVar(master=self, value=enabled)
            self.tts_plat_vars[name] = enabled_var
            ttk.Checkbutton(row, text=label, variable=enabled_var).pack(side="left", anchor="w")

            provider_var = tk.StringVar(
                master=self,
                value=TTS_PROVIDER_LABELS.get(provider, TTS_PROVIDER_LABELS["edge"]),
            )
            self.tts_platform_provider_vars[name] = provider_var
            voice_var = tk.StringVar(master=self, value=voice)
            self.tts_platform_voice_vars[name] = voice_var
            voice_combo = ttk.Combobox(
                row,
                textvariable=voice_var,
                values=TTS_VOICE_OPTIONS.get(provider, TTS_VOICE_OPTIONS["edge"]),
                width=26,
            )
            provider_combo = ttk.Combobox(
                row,
                textvariable=provider_var,
                values=list(TTS_PROVIDER_LABELS.values()),
                state="readonly",
                width=12,
            )

            def update_platform_voice_options(_event=None, provider_var=provider_var, voice_var=voice_var, voice_combo=voice_combo):
                selected_provider = self._tts_provider_id(provider_var.get())
                choices = TTS_VOICE_OPTIONS[selected_provider]
                current_voice = voice_var.get()
                if current_voice not in choices:
                    voice_var.set("ru" if selected_provider == "google" else choices[0])
                voice_combo.configure(values=choices)

            provider_combo.bind("<<ComboboxSelected>>", update_platform_voice_options)
            provider_combo.pack(side="right")
            voice_combo.pack(side="right", fill="x", expand=True, padx=(10, 6))

    @staticmethod
    def _tts_provider_id(label):
        return next((provider for provider, name in TTS_PROVIDER_LABELS.items() if name == label), "edge")

    @staticmethod
    def _match_tts_voice(voice, provider):
        options = TTS_VOICE_OPTIONS.get(provider, TTS_VOICE_OPTIONS["edge"])
        if provider == "google":
            return voice if voice in options else "ru"
        return next((option for option in options if option.startswith(voice)), voice)

    def _update_tts_voice_options(self):
        provider = self._tts_provider_id(self.tts_provider_var.get())
        voices = TTS_VOICE_OPTIONS[provider]
        current_voice = self.tts_voice_var.get()
        if not any(option.startswith(current_voice) for option in voices):
            self.tts_voice_var.set("ru" if provider == "google" else voices[0])
        self.combo_tts_voice.configure(values=voices)

    def on_test_tts(self):
        try:
            max_len = int(self.tts_max_len_var.get().strip())
            dup_cd = int(self.tts_dup_cd_var.get().strip())
        except Exception:
            max_len, dup_cd = 150, 15

        test_cfg = {
            "enabled": True,
            "provider": self._tts_provider_id(self.tts_provider_var.get()),
            "voice": self.tts_voice_var.get().split(" ")[0],
            "rate": self.tts_rate_var.get(),
            "volume": self.tts_vol_var.get(),
            "audio_device": self.tts_device_var.get(),
            "proxy_url": self.tts_proxy_var.get().strip(),
            "read_author": self.tts_read_author_var.get(),
            "template": self.tts_template_var.get(),
            "max_length": max_len,
            "skip_bots": self.tts_skip_bots_var.get(),
            "skip_commands": self.tts_skip_commands_var.get(),
            "command_prefixes": self.tts_command_prefixes_var.get().strip() or "!./?$#",
            "skip_duplicates": self.tts_skip_dups_var.get(),
            "duplicate_cooldown": dup_cd,
            "blacklisted_users": self.tts_blacklist_var.get().strip(),
            "ignored_users": self.app_core.config.get("tts", {}).get("ignored_users", []),
            "regex_filter": self.tts_regex_var.get().strip()
        }
        asyncio.create_task(self.app_core.tts_service.speak_test(custom_settings=test_cfg))

    def on_clear_tts_queue(self):
        self.app_core.tts_service.clear_queue()
        messagebox.showinfo("Озвучка", "Очередь озвучки очищена и воспроизведение остановлено.")

    def _get_clean_remote_url(self) -> str:
        """Возвращает нормализованный адрес удаленного оверлея."""
        raw = self.remote_overlay_url_var.get().strip() if hasattr(self, "remote_overlay_url_var") else ""
        if not raw:
            raw = "https://vadim0102.github.io/StreamTail/overlay.html"
        if not raw.startswith("http://") and not raw.startswith("https://"):
            raw = "https://" + raw
        return raw

    def _update_overlay_links(self, *args):
        """Динамически пересчитывает и обновляет готовые ссылки для OBS."""
        if not hasattr(self, "local_link_var") or not hasattr(self, "remote_link_var"):
            return

        token = self.overlay_token_var.get().strip() if hasattr(self, "overlay_token_var") else ""
        remote_base = self._get_clean_remote_url()

        # 1. Локальная ссылка (встроенный FastAPI сервер)
        if token:
            local_url = f"http://127.0.0.1:8000/chat?token={token}"
        else:
            local_url = "http://127.0.0.1:8000/chat"

        # 2. Публичная страница (статический HTML хост)
        ws_url = "ws://127.0.0.1:8000/api/chat/ws"
        def with_connection_params(page_url: str) -> str:
            parts = urlsplit(page_url)
            query = dict(parse_qsl(parts.query, keep_blank_values=True))
            query["ws"] = ws_url
            if token:
                query["token"] = token
            else:
                query.pop("token", None)
            return urlunsplit(parts._replace(query=urlencode(query)))

        remote_url = with_connection_params(remote_base)
        remote_parts = urlsplit(remote_base)
        dashboard_path = remote_parts.path.rsplit("/", 1)[0] + "/dashboard.html"
        dashboard_url = with_connection_params(urlunsplit(remote_parts._replace(path=dashboard_path)))
        dock_path = remote_parts.path.rsplit("/", 1)[0] + "/dock.html"
        dock_url = with_connection_params(urlunsplit(remote_parts._replace(path=dock_path)))

        self.local_link_var.set(local_url)
        self.remote_link_var.set(remote_url)
        if hasattr(self, "dashboard_link_var"):
            self.dashboard_link_var.set(dashboard_url)
        if hasattr(self, "dock_link_var"):
            self.dock_link_var.set(dock_url)

    def _generate_overlay_token(self):
        """Генерирует длинный криптографически стойкий 64-символьный токен."""
        new_token = secrets.token_hex(32)  # 64 hex-символа
        self.overlay_token_var.set(new_token)
        self._update_overlay_links()

    def _toggle_token_visibility(self):
        """Переключает видимость токена и ссылок (маскирование)."""
        self.is_tokens_visible = not self.is_tokens_visible
        show_char = "" if self.is_tokens_visible else "•"
        if hasattr(self, "btn_toggle_token") and self.btn_toggle_token.winfo_exists():
            self.btn_toggle_token.config(text="🙈 Скрыть" if self.is_tokens_visible else "👁️ Показать")
        if hasattr(self, "entry_overlay_token") and self.entry_overlay_token.winfo_exists():
            self.entry_overlay_token.config(show=show_char)
        if hasattr(self, "entry_local_link") and self.entry_local_link.winfo_exists():
            self.entry_local_link.config(show=show_char)
        if hasattr(self, "entry_remote_link") and self.entry_remote_link.winfo_exists():
            self.entry_remote_link.config(show=show_char)
        if hasattr(self, "entry_dock_link") and self.entry_dock_link.winfo_exists():
            self.entry_dock_link.config(show=show_char)
        if hasattr(self, "entry_dashboard_link") and self.entry_dashboard_link.winfo_exists():
            self.entry_dashboard_link.config(show=show_char)

    def _copy_to_clipboard(self, text: str, label_name: str = "Ссылка"):
        if not text:
            return
        self.clipboard_clear()
        self.clipboard_append(text)
        messagebox.showinfo("Буфер обмена", f"{label_name} скопирована в буфер обмена!")

    def _copy_tts_filter_to_overlay(self):
        self.overlay_command_prefixes_var.set(self.tts_command_prefixes_var.get())
        self.overlay_hide_commands_var.set(self.tts_skip_commands_var.get())

    def _copy_overlay_filter_to_tts(self):
        self.tts_command_prefixes_var.set(self.overlay_command_prefixes_var.get())
        self.tts_skip_commands_var.set(self.overlay_hide_commands_var.get())

    def _build_chat_settings(self, parent):
        app_cfg = self.app_core.config.get("app", {})
        default_remote = "https://vadim0102.github.io/StreamTail/overlay.html"

        # ── Блок готовых ссылок оверлея для OBS ──
        overlay_frame = ttk.LabelFrame(parent, text=" 🎨 Веб-оверлей чата для OBS Studio ", padding=15)
        overlay_frame.pack(fill="x", pady=5)

        ttk.Label(
            overlay_frame,
            text="Публичные страницы OBS. Для размещения на pub.cmdev.pw скопируйте файлы из app/ui/web/static/public. Локальные страницы /chat и /dock всегда используют актуальные файлы приложения. Для подключения к чату StreamTail должен быть запущен:",
            font=("Segoe UI", 9, "bold")
        ).pack(anchor="w", pady=(0, 8))

        # Строка настройки токена безопасности
        token_row = ttk.Frame(overlay_frame)
        token_row.pack(fill="x", pady=4)

        ttk.Label(token_row, text="Секретный токен (Overlay Token):").pack(side="left")
        self.overlay_token_var = tk.StringVar(master=self, value=str(app_cfg.get("overlay_token", "")))
        self.entry_overlay_token = ttk.Entry(
            token_row,
            textvariable=self.overlay_token_var,
            width=28,
            show="•"
        )
        self.entry_overlay_token.pack(side="left", padx=(10, 5))

        btn_gen_tok = ttk.Button(token_row, text="🎲 Сгенерировать", command=self._generate_overlay_token)
        btn_gen_tok.pack(side="left", padx=2)

        self.btn_toggle_token = ttk.Button(
            token_row,
            text="👁️ Показать",
            command=self._toggle_token_visibility,
            width=11
        )
        self.btn_toggle_token.pack(side="left", padx=2)

        # Строка настройки удаленного URL
        remote_row = ttk.Frame(overlay_frame)
        remote_row.pack(fill="x", pady=4)

        ttk.Label(remote_row, text="Удаленный хост (Remote URL):").pack(side="left")
        saved_remote = app_cfg.get("remote_overlay_url") or default_remote
        self.remote_overlay_url_var = tk.StringVar(master=self, value=str(saved_remote))
        self.entry_remote_url = ttk.Entry(remote_row, textvariable=self.remote_overlay_url_var, width=42)
        self.entry_remote_url.pack(side="left", padx=(18, 5))

        btn_reset_remote = ttk.Button(
            remote_row,
            text="🔄 Сброс",
            command=lambda: self.remote_overlay_url_var.set(default_remote)
        )
        btn_reset_remote.pack(side="left")

        # Подфрейм готовых ссылок для копирования
        links_box = ttk.LabelFrame(overlay_frame, text=" Готовые ссылки для Источника 'Браузер' в OBS ", padding=12)
        links_box.pack(fill="x", pady=(10, 5))

        # 1. Локальный домен
        loc_row = ttk.Frame(links_box)
        loc_row.pack(fill="x", pady=4)

        ttk.Label(loc_row, text="🌐 Локальный домен (127.0.0.1):", width=34, anchor="w").pack(side="left")
        self.local_link_var = tk.StringVar(master=self)
        self.entry_local_link = ttk.Entry(
            loc_row,
            textvariable=self.local_link_var,
            state="readonly",
            width=38,
            show="•"
        )
        self.entry_local_link.pack(side="left", fill="x", expand=True, padx=6)

        ttk.Button(
            loc_row,
            text="📋 Копировать",
            command=lambda: self._copy_to_clipboard(self.local_link_var.get(), "Локальная ссылка оверлея")
        ).pack(side="left", padx=2)

        ttk.Button(
            loc_row,
            text="🔗 Открыть",
            command=lambda: webbrowser.open(self.local_link_var.get())
        ).pack(side="left", padx=2)

        # 2. Удаленный URL
        rem_row = ttk.Frame(links_box)
        rem_row.pack(fill="x", pady=4)

        ttk.Label(rem_row, text="☁️ Удаленный хост (Облако / Веб):", width=34, anchor="w").pack(side="left")
        self.remote_link_var = tk.StringVar(master=self)
        self.entry_remote_link = ttk.Entry(
            rem_row,
            textvariable=self.remote_link_var,
            state="readonly",
            width=38,
            show="•"
        )
        self.entry_remote_link.pack(side="left", fill="x", expand=True, padx=6)

        ttk.Button(
            rem_row,
            text="📋 Копировать",
            command=lambda: self._copy_to_clipboard(self.remote_link_var.get(), "Удаленная ссылка оверлея")
        ).pack(side="left", padx=2)

        ttk.Button(
            rem_row,
            text="🔗 Открыть",
            command=lambda: webbrowser.open(self.remote_link_var.get())
        ).pack(side="left", padx=2)

        dashboard_row = ttk.Frame(links_box)
        dashboard_row.pack(fill="x", pady=4)
        ttk.Label(dashboard_row, text="📊 Публичный дашборд:", width=34, anchor="w").pack(side="left")
        self.dashboard_link_var = tk.StringVar(master=self)
        self.entry_dashboard_link = ttk.Entry(
            dashboard_row,
            textvariable=self.dashboard_link_var,
            state="readonly",
            width=38,
            show="•"
        )
        self.entry_dashboard_link.pack(side="left", fill="x", expand=True, padx=6)
        ttk.Button(
            dashboard_row,
            text="📋 Копировать",
            command=lambda: self._copy_to_clipboard(self.dashboard_link_var.get(), "Публичная ссылка дашборда")
        ).pack(side="left", padx=2)
        ttk.Button(
            dashboard_row,
            text="🔗 Открыть",
            command=lambda: webbrowser.open(self.dashboard_link_var.get())
        ).pack(side="left", padx=2)

        dock_row = ttk.Frame(links_box)
        dock_row.pack(fill="x", pady=4)
        ttk.Label(dock_row, text="🧩 Публичный OBS Dock:", width=34, anchor="w").pack(side="left")
        self.dock_link_var = tk.StringVar(master=self)
        self.entry_dock_link = ttk.Entry(
            dock_row,
            textvariable=self.dock_link_var,
            state="readonly",
            width=38,
            show="•"
        )
        self.entry_dock_link.pack(side="left", fill="x", expand=True, padx=6)
        ttk.Button(
            dock_row,
            text="📋 Копировать",
            command=lambda: self._copy_to_clipboard(self.dock_link_var.get(), "Публичная ссылка OBS Dock")
        ).pack(side="left", padx=2)
        ttk.Button(
            dock_row,
            text="🔗 Открыть",
            command=lambda: webbrowser.open(self.dock_link_var.get())
        ).pack(side="left", padx=2)

        # Слушатели для динамического обновления ссылок
        self.overlay_token_var.trace_add("write", self._update_overlay_links)
        self.remote_overlay_url_var.trace_add("write", self._update_overlay_links)
        self._update_overlay_links()

        overlay_filter_frame = ttk.LabelFrame(
            parent,
            text=" Фильтр команд в оверлее ",
            padding=12,
        )
        overlay_filter_frame.pack(fill="x", pady=5)
        overlay_cfg = self.app_core.config.get("overlay", {})
        self.overlay_hide_commands_var = tk.BooleanVar(
            master=self,
            value=overlay_cfg.get("hide_commands", False),
        )
        ttk.Checkbutton(
            overlay_filter_frame,
            text="Скрывать команды чата в оверлее",
            variable=self.overlay_hide_commands_var,
        ).pack(anchor="w", pady=2)
        overlay_prefix_row = ttk.Frame(overlay_filter_frame)
        overlay_prefix_row.pack(fill="x", pady=3)
        ttk.Label(overlay_prefix_row, text="Префиксы:").pack(side="left")
        self.overlay_command_prefixes_var = tk.StringVar(
            master=self,
            value=overlay_cfg.get(
                "command_prefixes",
                self.app_core.config.get("tts", {}).get("command_prefixes", "!./?$#"),
            ),
        )
        ttk.Entry(overlay_prefix_row, textvariable=self.overlay_command_prefixes_var, width=24).pack(
            side="left", padx=8
        )
        copy_row = ttk.Frame(overlay_filter_frame)
        copy_row.pack(fill="x", pady=3)
        ttk.Button(
            copy_row,
            text="Скопировать фильтр из TTS",
            command=self._copy_tts_filter_to_overlay,
        ).pack(side="left")
        ttk.Button(
            copy_row,
            text="Скопировать фильтр в TTS",
            command=self._copy_overlay_filter_to_tts,
        ).pack(side="left", padx=6)

        features_frame = ttk.LabelFrame(parent, text=" Функции чата ", padding=12)
        features_frame.pack(fill="x", pady=5)
        chat_features = self.app_core.config.get("chat_features", {}) or {}
        self.foxviewer_gifs_var = tk.BooleanVar(
            master=self,
            value=chat_features.get("foxviewer_gifs", True),
        )
        ttk.Checkbutton(
            features_frame,
            text="GIF и стикеры Tenor через /tenor <ID>",
            variable=self.foxviewer_gifs_var,
        ).pack(anchor="w", pady=2)
        ttk.Label(
            features_frame,
            text="StreamTail показывает GIF в мультичате, OBS Dock и оверлее без расширений.",
            font=("Segoe UI", 9),
        ).pack(anchor="w", pady=(2, 0))

        # ── Информационный блок о возможностях чата ──
        frame = ttk.LabelFrame(parent, text=" Возможности Мультичата ", padding=15)
        frame.pack(fill="x", pady=5)

        ttk.Label(
            frame,
            text="💬 В мультичате StreamTail активны следующие функции:",
            font=("Segoe UI", 10, "bold")
        ).pack(anchor="w", pady=(0, 10))

        options = [
            "• Автоматическое преобразование ссылок-редиректов в оригинальные URL",
            "• Асинхронная предзагрузка и кэширование эмодзи (7TV, BTTV, FFZ, Twitch, Kick)",
            "• Индивидуальное отключение и скрытие пользователей через ПКМ меню",
            "• Поддержка прозрачных OBS веб-оверлеев через локальный WebSocket"
        ]

        for opt in options:
            ttk.Label(frame, text=opt, font=("Segoe UI", 9)).pack(anchor="w", pady=2)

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

    def _update_global_proxy_entry(self):
        if not hasattr(self, "entry_proxy"):
            return
        custom_label = PROXY_MODE_LABELS["custom"]
        self.entry_proxy.configure(
            state="normal" if self.proxy_mode_var.get() == custom_label else "disabled"
        )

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
            new_config["platforms"] = copy.deepcopy(old_config.get("platforms", {}))
            new_config["credentials"] = copy.deepcopy(self.credential_draft)
            new_config["app"]["check_interval"] = check_interval
            selected_proxy_mode = next(
                (mode for mode, label in PROXY_MODE_LABELS.items() if self.proxy_mode_var.get() == label),
                "system",
            )
            if selected_proxy_mode == "custom" and not self.proxy_var.get().strip():
                messagebox.showerror("Прокси", "Укажите адрес глобального прокси или выберите другой режим.")
                return
            new_config["app"]["proxy_url"] = _proxy_config_value(
                selected_proxy_mode, self.proxy_var.get()
            )

            if hasattr(self, "overlay_token_var"):
                new_config["app"]["overlay_token"] = self.overlay_token_var.get().strip()

            if hasattr(self, "remote_overlay_url_var"):
                raw_remote = self.remote_overlay_url_var.get().strip()
                default_remote = "https://vadim0102.github.io/StreamTail/overlay.html"
                new_config["app"]["remote_overlay_url"] = raw_remote if raw_remote else default_remote
            if hasattr(self, "overlay_hide_commands_var"):
                new_config["overlay"] = {
                    **old_config.get("overlay", {}),
                    "hide_commands": self.overlay_hide_commands_var.get(),
                    "command_prefixes": self.overlay_command_prefixes_var.get().strip() or "!./?$#",
                }
            if hasattr(self, "foxviewer_gifs_var"):
                new_config["chat_features"] = {
                    **old_config.get("chat_features", {}),
                    "foxviewer_gifs": self.foxviewer_gifs_var.get(),
                }

            if hasattr(self, "ds_webhook_var"):
                template_str = (
                    self.announcement_template_text.get("1.0", tk.END).strip()
                    if hasattr(self, "announcement_template_text") and self.announcement_template_text.winfo_exists()
                    else ""
                )
                new_config["announcements"] = {
                    "discord_webhook_url": self.ds_webhook_var.get().strip(),
                    "telegram_bot_token": self.tg_token_var.get().strip(),
                    "telegram_chat_id": self.tg_chat_var.get().strip(),
                    "template": template_str
                }

            selected_theme = self.theme_var.get()
            db.set_setting("theme_name", selected_theme)

            for pid, vars_dict in self.auth_vars.items():
                auth_target = pid
                if pid not in self.platform_draft:
                    auth_target = next(
                        (
                            name for name in self.platform_draft
                            if self._platform_type(name) == self._platform_type(pid)
                        ),
                        "",
                    )
                if not auth_target:
                    continue
                plat_cfg = new_config["platforms"].setdefault(auth_target, {})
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
                        if key in ("credential_id", "chat_credential_id"):
                            option_ids = self.credential_option_ids.get((plat_name, key), {})
                            plat_cfg[key] = option_ids.get(var.get(), "")
                            continue
                        if key == "proxy_mode":
                            continue
                        if key == "proxy_url":
                            mode = next(
                                (mode for mode, label in PROXY_MODE_LABELS.items() if vars_dict["proxy_mode"].get() == label),
                                "system",
                            )
                            if mode == "custom" and not var.get().strip():
                                messagebox.showerror("Прокси", f"Укажите адрес прокси для подключения {plat_name}.")
                                return
                            plat_cfg[key] = _proxy_config_value(mode, var.get())
                            continue
                        if isinstance(var, tk.Text):
                            try:
                                custom_config = json.loads(var.get("1.0", tk.END))
                            except json.JSONDecodeError as exc:
                                messagebox.showerror(
                                    "Своя платформа",
                                    f"Некорректный JSON в {plat_name}: {exc}",
                                )
                                return
                            if not isinstance(custom_config, dict):
                                messagebox.showerror(
                                    "Своя платформа",
                                    f"Настройки {plat_name} должны быть JSON-объектом.",
                                )
                                return
                            enabled = plat_cfg["enabled"]
                            plat_cfg.clear()
                            plat_cfg.update(custom_config)
                            plat_cfg["enabled"] = enabled
                        else:
                            plat_cfg[key] = var.get().strip()

            for removed_name in set(new_config["platforms"]) - set(self.platform_draft):
                new_config["platforms"].pop(removed_name, None)

            if hasattr(self, "tts_enabled_var"):
                try:
                    max_len = int(self.tts_max_len_var.get().strip())
                    max_q = int(self.tts_max_q_var.get().strip())
                    dup_cd = int(self.tts_dup_cd_var.get().strip())
                except Exception:
                    max_len, max_q, dup_cd = 150, 10, 15

                existing_ignored = old_config.get("tts", {}).get("ignored_users", [])

                new_config["tts"] = {
                    "enabled": self.tts_enabled_var.get(),
                    "provider": self._tts_provider_id(self.tts_provider_var.get()),
                    "voice": self.tts_voice_var.get().split(" ")[0],
                    "rate": self.tts_rate_var.get(),
                    "volume": self.tts_vol_var.get(),
                    "audio_device": self.tts_device_var.get(),
                    "proxy_url": self.tts_proxy_var.get().strip(),
                    "read_author": self.tts_read_author_var.get(),
                    "template": self.tts_template_var.get(),
                    "max_length": max_len,
                    "max_queue": max_q,
                    "skip_bots": self.tts_skip_bots_var.get(),
                    "skip_commands": self.tts_skip_commands_var.get(),
                    "command_prefixes": self.tts_command_prefixes_var.get().strip() or "!./?$#",
                    "skip_duplicates": self.tts_skip_dups_var.get(),
                    "duplicate_cooldown": dup_cd,
                    "blacklisted_users": self.tts_blacklist_var.get().strip(),
                    "ignored_users": existing_ignored,
                    "regex_filter": self.tts_regex_var.get().strip(),
                    "platforms": {p: var.get() for p, var in getattr(self, "tts_plat_vars", {}).items()},
                    "platform_providers": {
                        p: self._tts_provider_id(var.get())
                        for p, var in getattr(self, "tts_platform_provider_vars", {}).items()
                    },
                    "platform_voices": {
                        p: var.get().split(" ")[0]
                        for p, var in getattr(self, "tts_platform_voice_vars", {}).items()
                    }
                }

            changed_platforms = set()
            all_enabled_platforms = set()
            changed_platforms.update(set(old_config.get("platforms", {})) - set(new_config["platforms"]))

            link_keys = {
                "twitch": ["channel", "proxy_url"],
                "youtube": ["broadcast_id", "channel", "proxy_url"],
                "kick": ["channel", "token", "proxy_url", "credential_id", "chat_credential_id"],
                "goodgame": ["channel", "proxy_url"],
                "livevk": ["owner_id", "token", "proxy_url", "credential_id", "chat_credential_id"],
                "rutube": ["channel_id", "broadcast_id", "token", "proxy_url", "credential_id", "chat_credential_id"],
                "custom": [],
            }

            for p_name, vars_dict in self.platform_entries.items():
                platform_type = self._platform_type(p_name)
                old_p_cfg = old_config.get("platforms", {}).get(p_name, {})
                new_p_cfg = new_config.get("platforms", {}).get(p_name, {})

                if new_p_cfg.get("enabled"):
                    all_enabled_platforms.add(p_name)

                keys_to_check = link_keys.get(platform_type, [])
                if platform_type == "custom":
                    old_custom = {key: value for key, value in old_p_cfg.items() if key != "enabled"}
                    new_custom = {key: value for key, value in new_p_cfg.items() if key != "enabled"}
                    if old_custom != new_custom:
                        changed_platforms.add(p_name)
                        continue
                for k in keys_to_check:
                    if str(old_p_cfg.get(k, "")).strip() != str(new_p_cfg.get(k, "")).strip():
                        changed_platforms.add(p_name)
                        break

            if old_config.get("credentials", []) != new_config["credentials"]:
                changed_platforms.update(
                    p_name for p_name, p_cfg in new_config["platforms"].items()
                    if self._platform_type(p_name) in ("twitch", "youtube", "kick", "livevk", "goodgame", "rutube")
                    and p_cfg.get("enabled", True)
                )

            profile_manager.save_current_profile_config(new_config)
            self.app_core.update_app_config(new_config)
            self._build_tts_platform_controls(self.tts_platform_frame, new_config.get("tts", {}))

            theme_manager.apply_theme(self.app_core.gui.root)
            self.app_core.gui.apply_theme_to_custom_widgets()

            if changed_platforms:
                if changed_platforms >= all_enabled_platforms and len(all_enabled_platforms) > 0:
                    self.app_core.gui.clear_all_chat()
                    asyncio.create_task(self.app_core.restart_all_chats())
                else:
                    for p in changed_platforms:
                        self.app_core.gui.clear_platform_chat(self._platform_type(p))
                        asyncio.create_task(self.app_core.restart_platform_chat(p))

            messagebox.showinfo("Успех", "Все настройки и профиль успешно сохранены!")
            self.app_core.event_bus.emit("plugins.loaded", {})
            self.update_auth_statuses()

        except Exception as e:
            messagebox.showerror("Ошибка", f"Не удалось сохранить настройки: {e}")
        finally:
            self.btn_save.config(state="normal")
