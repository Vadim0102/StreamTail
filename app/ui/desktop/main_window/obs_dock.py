import tkinter as tk
from tkinter import ttk, messagebox
import asyncio
import sys
import time

from app.utils.logger import logger
from app.utils import db
from app.ui.desktop.main_window.theme import BRAND_COLORS
from app.ui.desktop.main_window.chat_panel import ChatView


class OBSDockWindow(tk.Toplevel):
    """Интегрированное окно OBS Дока с компактными цветными блоками статусов, полноценным чатом и быстрыми настройками."""

    def __init__(self, parent, app_core, gui):
        super().__init__(parent)
        self.app_core = app_core
        self.gui = gui
        self.title("StreamTail OBS Dock")

        # Восстановление сохраненного размера и позиции окна
        saved_geom = db.get_setting("obs_dock_geometry", "380x600")
        try:
            self.geometry(saved_geom)
        except Exception:
            self.geometry("380x600")

        self.attributes("-topmost", True)
        self.resizable(True, True)

        from app.utils import theme_manager
        self.colors = theme_manager.get_theme_colors()
        self.configure(bg=self.colors["bg"])

        self._set_window_icon()

        self.show_settings = False

        self._build_ui()

        # Подписки на события шины
        self.app_core.event_bus.subscribe("stream.status_checked", self.on_status_update)
        self.app_core.event_bus.subscribe("plugins.loaded", self.on_plugins_loaded)

        self.protocol("WM_DELETE_WINDOW", self.on_close)

        from app.utils.capture_protection import protect_window_if_enabled
        protect_window_if_enabled(self)

    def _set_window_icon(self):
        from app.utils.paths import get_asset_path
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
                logger.debug(f"Ошибка установки иконки OBS Дока: {e}")

    def _build_ui(self):
        # 1. Верхняя панель управления
        util_bar = tk.Frame(self, bg=self.colors["bg"], pady=4, padx=6)
        util_bar.pack(fill="x")

        self.topmost_var = tk.BooleanVar(value=True)
        cb_topmost = ttk.Checkbutton(
            util_bar, text="📌 Поверх всех", variable=self.topmost_var, command=self._toggle_topmost
        )
        cb_topmost.pack(side="left")

        tts_cfg = self.app_core.config.get("tts", {})
        self.tts_var = tk.BooleanVar(value=tts_cfg.get("enabled", False))
        cb_tts = ttk.Checkbutton(
            util_bar, text="🔊 TTS", variable=self.tts_var, command=self._toggle_tts
        )
        cb_tts.pack(side="left", padx=(8, 0))

        btn_refresh = ttk.Button(util_bar, text="🔁", width=3, command=lambda: self.gui.on_force_refresh())
        btn_refresh.pack(side="right", padx=2)

        self.btn_settings_toggle = ttk.Button(util_bar, text="⚙️ Настройки", command=self._toggle_settings_panel)
        self.btn_settings_toggle.pack(side="right", padx=2)

        # 2. Компактный горизонтальный блок платформ с цветной рамкой по статусу
        self.status_bar_frame = tk.Frame(self, bg=self.colors["bg"], pady=2, padx=4)
        self.status_bar_frame.pack(fill="x")

        self.platform_widgets = {}
        self._build_status_bar()

        # 3. Скрываемая выносная панель настроек
        self.settings_frame = ttk.LabelFrame(self, text=" ⚡ Быстрые настройки ", padding=8)

        ttk.Label(self.settings_frame, text="Общее название:", font=("Segoe UI", 8, "bold")).pack(anchor="w")
        self.dock_title_var = tk.StringVar(value=self.gui.master_title.get())
        ttk.Entry(self.settings_frame, textvariable=self.dock_title_var).pack(fill="x", pady=(0, 4))

        ttk.Label(self.settings_frame, text="Общая категория:", font=("Segoe UI", 8, "bold")).pack(anchor="w")
        self.dock_game_var = tk.StringVar(value=self.gui.master_game.get())
        ttk.Combobox(
            self.settings_frame, textvariable=self.dock_game_var, values=self.app_core.game_service.get_favorites()
        ).pack(fill="x", pady=(0, 6))

        btn_apply_all = ttk.Button(self.settings_frame, text="⚡ ПРИМЕНИТЬ КО ВСЕМ", command=self._apply_all_quick)
        btn_apply_all.pack(fill="x")

        # 4. Основная зона: Полноценный чат (переиспользуем единый компонент ChatView!)
        chat_container = ttk.Frame(self)
        chat_container.pack(fill="both", expand=True, padx=4, pady=4)

        self.chat_view = ChatView(chat_container, self.app_core, main_gui_ref=self.gui, compact_mode=True)
        self.chat_view.pack(fill="both", expand=True)

        # Синхронизация истории с главным окном при открытии
        if self.gui and hasattr(self.gui, "chat_view") and self.gui.chat_view:
            self.chat_view.sync_history_from(self.gui.chat_view)

    def _toggle_topmost(self):
        self.attributes("-topmost", self.topmost_var.get())

    def _toggle_tts(self):
        enabled = self.tts_var.get()
        self.app_core.config.setdefault("tts", {})["enabled"] = enabled
        from app.utils.config import save_config
        save_config(self.app_core.config)
        if enabled:
            self.app_core.tts_service.start()
        else:
            self.app_core.tts_service.stop()

    def _toggle_settings_panel(self):
        self.show_settings = not self.show_settings
        if self.show_settings:
            self.settings_frame.pack(fill="x", padx=4, pady=4, before=self.chat_view.master)
            self.btn_settings_toggle.config(text="✕ Скрыть")
        else:
            self.settings_frame.pack_forget()
            self.btn_settings_toggle.config(text="⚙️ Настройки")

    def _apply_all_quick(self):
        self.gui.master_title.set(self.dock_title_var.get())
        self.gui.master_game.set(self.dock_game_var.get())
        self.gui.on_apply_all()

    def _build_status_bar(self):
        for w in self.status_bar_frame.winfo_children():
            w.destroy()
        self.platform_widgets.clear()

        offline_border = self.colors.get("select_bg", "#313244")

        for name, plugin in self.app_core.plugin_manager.all().items():
            if plugin.enabled:
                chip = tk.Frame(
                    self.status_bar_frame,
                    bg=self.colors["field_bg"],
                    highlightbackground=offline_border,
                    highlightcolor=offline_border,
                    highlightthickness=2,
                    bd=0,
                    pady=2,
                    padx=5
                )
                chip.pack(side="left", padx=3, pady=2)

                p_photo = plugin.get_icon_photo() if hasattr(plugin, "get_icon_photo") else None
                if p_photo:
                    lbl_icon = tk.Label(chip, image=p_photo, bg=self.colors["field_bg"])
                    lbl_icon.image = p_photo
                    lbl_icon.pack(side="left", padx=(0, 2))

                lbl_viewers = tk.Label(
                    chip,
                    text="",
                    font=("Segoe UI", 8, "bold"),
                    bg=self.colors["field_bg"],
                    fg=self.colors["fg"]
                )
                lbl_viewers.pack(side="left")

                self.platform_widgets[name] = {
                    "chip": chip,
                    "lbl_viewers": lbl_viewers
                }

                if name in self.gui.cards:
                    card = self.gui.cards[name]
                    self._update_chip_ui(name, card.lbl_status.cget("text"), card.lbl_viewers.cget("text"))

    def _update_chip_ui(self, platform, status_text, viewers_text):
        widgets = self.platform_widgets.get(platform)
        if not widgets:
            return

        chip = widgets["chip"]

        if "В ЭФИРЕ" in status_text or "🟢" in status_text:
            border_color = self.colors.get("text_green", "#a6e3a1")
        elif "ПОДГОТОВКЕ" in status_text or "🟡" in status_text:
            border_color = self.colors.get("text_sec", "#fab387")
        else:
            border_color = self.colors.get("select_bg", "#313244")

        chip.config(highlightbackground=border_color, highlightcolor=border_color)

        if "👁 Зрители:" in viewers_text:
            v_val = viewers_text.split("|")[0].replace("👁 Зрители:", "").strip()
            display_str = ""
            if v_val and v_val != "—":
                display_str = f"👁 {v_val}"
                if "👍" in viewers_text:
                    try:
                        likes_str = viewers_text.split("👍")[1].split("|")[0].strip()
                        display_str += f" 👍 {likes_str}"
                    except Exception:
                        pass
            widgets["lbl_viewers"].config(text=display_str)
        else:
            widgets["lbl_viewers"].config(text="")

    def on_status_update(self, data):
        platform = data.get("platform")
        if platform in self.platform_widgets:
            is_live = data.get("is_live", False)
            status_text = data.get("custom_status") or ("🟢 В ЭФИРЕ" if is_live else "🔴 ОФФЛАЙН")
            viewers_text = f"👁 Зрители: {data.get('viewers', 0)}"
            if "likes" in data:
                viewers_text += f" | 👍 {data.get('likes', 0)}"
                if "dislikes" in data:
                    viewers_text += f" | 👎 {data.get('dislikes', 0)}"

            self.after(0, self._update_chip_ui, platform, status_text, viewers_text)

    def on_plugins_loaded(self, data):
        from app.utils import theme_manager
        self.colors = theme_manager.get_theme_colors()
        self.configure(bg=self.colors["bg"])
        self.after(0, self._build_status_bar)

    def on_close(self):
        try:
            db.set_setting("obs_dock_geometry", self.geometry())
        except Exception as e:
            logger.debug(f"Не удалось сохранить геометрию OBS Дока: {e}")

        self.app_core.event_bus.unsubscribe("stream.status_checked", self.on_status_update)
        self.app_core.event_bus.unsubscribe("plugins.loaded", self.on_plugins_loaded)
        if hasattr(self, "chat_view"):
            self.chat_view.unsubscribe_events()
        self.destroy()
