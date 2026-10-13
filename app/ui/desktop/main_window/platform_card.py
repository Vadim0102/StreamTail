import tkinter as tk
from tkinter import ttk, messagebox, filedialog
import asyncio
from app.utils.logger import logger
from app.ui.desktop.main_window.theme import BRAND_COLORS
from app.ui.desktop.main_window.stream_dialogs import (
    select_broadcast_dialog,
    edit_stream_dialog,
    create_stream_dialog
)


class PlatformCard(tk.Frame):
    """Карточка отдельной платформы на Дашборде."""

    def __init__(self, parent, platform: str, app_core, *args, **kwargs):
        self.platform = platform
        self.platform_type = platform.lower().split("__", 1)[0]
        self.app_core = app_core

        from app.utils import theme_manager
        theme_name = theme_manager.get_current_theme_name()
        theme_type = "light" if "Светлая" in theme_name else "dark"
        colors = theme_manager.get_theme_colors()

        self.brand = BRAND_COLORS[theme_type].get(self.platform_type, BRAND_COLORS[theme_type]["twitch"])

        super().__init__(
            parent,
            bg=self.brand["bg"],
            highlightbackground=self.brand["accent"],
            highlightcolor=self.brand["accent"],
            highlightthickness=1,
            bd=0,
            padx=14,
            pady=12,
            *args, **kwargs
        )

        # Растягиваемый фрейм шапки во всю ширину карточки
        self.header_frame = tk.Frame(self, bg=self.brand["bg"])
        self.header_frame.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 10))

        plugin = self.app_core.plugin_manager.get(platform)
        p_photo = plugin.get_icon_photo() if (plugin and hasattr(plugin, "get_icon_photo")) else None
        platform_config = plugin.config if plugin else {}
        target = (
            platform_config.get("channel")
            or platform_config.get("owner_id")
            or platform_config.get("channel_id")
            or platform_config.get("broadcast_id")
            or ""
        )
        title = self.platform_type.upper()
        if target:
            title = f"{title} — {str(target)[:28]}"
        elif "__" in platform:
            title = f"{title} — ПОДКЛЮЧЕНИЕ {platform.split('__', 1)[1]}"

        if p_photo:
            self.lbl_icon = tk.Label(self.header_frame, image=p_photo, bg=self.brand["bg"])
            self.lbl_icon.image = p_photo
            self.lbl_icon.pack(side="left", padx=(0, 6))

        self.lbl_title = tk.Label(
            self.header_frame,
            text=title,
            font=("Segoe UI", 11, "bold"),
            bg=self.brand["bg"],
            fg=self.brand["accent"]
        )
        self.lbl_title.pack(side="left")

        if self.platform_type in ("youtube", "rutube", "livevk"):
            btn_cover = ttk.Button(self.header_frame, text="🖼 Обложка", command=self.on_upload_cover)
            btn_cover.pack(side="right")

        self.lbl_status = tk.Label(
            self,
            text="Ожидание...",
            font=("Segoe UI", 11, "bold"),
            bg=self.brand["bg"],
            fg=colors["fg"]
        )
        self.lbl_status.grid(row=1, column=0, columnspan=2, sticky="w", pady=(0, 4))

        self.lbl_viewers = tk.Label(
            self,
            text="👁 Зрители: —",
            font=("Segoe UI", 10),
            bg=self.brand["bg"],
            fg=colors["fg"]
        )
        self.lbl_viewers.grid(row=2, column=0, columnspan=2, sticky="w", pady=(0, 12))

        tk.Label(
            self,
            text="Название:",
            font=("Segoe UI", 9),
            bg=self.brand["bg"],
            fg=colors["fg"]
        ).grid(row=3, column=0, sticky="w")

        self.title_var = tk.StringVar()
        self.entry_title = ttk.Entry(self, textvariable=self.title_var, width=28)
        self.entry_title.grid(row=3, column=1, sticky="ew", padx=5, pady=2)

        tk.Label(
            self,
            text="Категория:",
            font=("Segoe UI", 9),
            bg=self.brand["bg"],
            fg=colors["fg"]
        ).grid(row=4, column=0, sticky="w")

        self.game_var = tk.StringVar()
        self.combo_game = ttk.Combobox(
            self,
            textvariable=self.game_var,
            values=self.app_core.game_service.get_favorites(),
            width=26,
        )
        self.combo_game.grid(row=4, column=1, sticky="ew", padx=5, pady=2)

        self.apply_frame = tk.Frame(self, bg=self.brand["bg"])
        self.apply_frame.grid(row=5, column=0, columnspan=2, pady=(14, 0), sticky="ew")

        self.btn_publish = ttk.Button(
            self.apply_frame, text="📢 Опубликовать", command=self.on_publish
        )
        self.btn_stop = ttk.Button(
            self.apply_frame, text="🛑 Завершить", command=self.on_stop
        )

        if self.platform_type in ("youtube", "rutube"):
            self.btn_arrow = ttk.Button(
                self.apply_frame, text="▼", command=lambda: select_broadcast_dialog(self, self.platform, self.app_core), width=4
            )
            self.btn_arrow.grid(row=0, column=0, sticky="w", padx=(0, 5))

            self.btn_apply = ttk.Button(
                self.apply_frame, text="Обновить платформу", command=self.on_apply
            )
            self.btn_apply.grid(row=0, column=1, sticky="ew")

            self.apply_frame.columnconfigure(0, weight=0)
            self.apply_frame.columnconfigure(1, weight=1)
        else:
            self.btn_apply = ttk.Button(
                self.apply_frame, text="Обновить платформу", command=self.on_apply
            )
            self.btn_apply.grid(row=0, column=0, columnspan=2, sticky="ew")
            self.apply_frame.columnconfigure(0, weight=1)

        self.columnconfigure(1, weight=1)

    def on_upload_cover(self):
        img_path = filedialog.askopenfilename(
            title=f"Выберите обложку для {self.platform.upper()}",
            filetypes=[("Изображения", "*.jpg *.jpeg *.png")]
        )
        if img_path:
            async def do_upload():
                res = await self.app_core.stream_service.upload_thumbnail(self.platform, img_path)
                messagebox.showinfo(f"{self.platform} — Обложка", res)

            asyncio.create_task(do_upload())

    def update_data(self, data: dict):
        is_live = data.get("is_live", False)

        status_text = data.get("custom_status")
        if not status_text:
            status_text = "🟢 В ЭФИРЕ" if is_live else "🔴 ОФФЛАЙН"

        from app.utils import theme_manager
        colors = theme_manager.get_theme_colors()

        if "В ЭФИРЕ" in status_text or "🟢" in status_text:
            color = colors["text_green"]
        elif "ПОДГОТОВКЕ" in status_text or "🟡" in status_text:
            color = colors["text_sec"]
        else:
            color = colors["text_red"]

        self.lbl_status.config(text=status_text, foreground=color)

        if is_live:
            viewers_text = f"👁 Зрители: {data.get('viewers', 0)}"
            if "likes" in data:
                likes = data.get("likes", 0)
                viewers_text += f"  |  👍 {likes}"
                if "dislikes" in data:
                    dislikes = data.get("dislikes", 0)
                    viewers_text += f"  |  👎 {dislikes}"
        else:
            viewers_text = "👁 Зрители: —"

        self.lbl_viewers.config(text=viewers_text)

        if self.platform_type in ("youtube", "rutube", "livevk"):
            needs_publish = data.get("needs_publish", False)
            can_stop = data.get("can_stop", False)

            self.btn_publish.grid_forget()
            self.btn_stop.grid_forget()

            start_col = 1 if self.platform_type in ("youtube", "rutube") else 0
            col_index = start_col

            if needs_publish:
                self.btn_publish.grid(row=0, column=col_index, sticky="ew", padx=(0, 5))
                col_index += 1
            elif can_stop:
                self.btn_stop.grid(row=0, column=col_index, sticky="ew", padx=(0, 5))
                col_index += 1

            self.btn_apply.grid(row=0, column=col_index, sticky="ew")

            if start_col == 1:
                self.apply_frame.columnconfigure(0, weight=0)
            for i in range(start_col, col_index):
                self.apply_frame.columnconfigure(i, weight=0)
            self.apply_frame.columnconfigure(col_index, weight=1)

        focused = None
        try:
            focused = self.focus_get()
        except Exception:
            pass

        if focused not in (self.entry_title, self.combo_game):
            new_title = data.get("title")
            if new_title and str(new_title).strip():
                self.title_var.set(new_title)

            new_game = data.get("game")
            if new_game and str(new_game).strip():
                self.game_var.set(new_game)

    def on_apply(self):
        self.btn_apply.config(state="disabled")
        asyncio.create_task(self._apply_async())

    async def _apply_async(self):
        try:
            title = self.title_var.get().strip()
            game = self.game_var.get().strip()
            results = []
            if title:
                results.append(
                    await self.app_core.stream_service.update_title(self.platform, title)
                )
            if game:
                results.append(
                    await self.app_core.stream_service.update_game(self.platform, game)
                )
            msg = "\n".join(results) if results else "Нет данных для обновления"
            messagebox.showinfo(f"{self.platform} — Результат", msg)
        except Exception as e:
            logger.error(f"UI: ошибка обновления {self.platform}: {e}")
            messagebox.showerror("Ошибка", str(e))
        finally:
            self.btn_apply.config(state="normal")

    def on_publish(self):
        self.btn_publish.config(state="disabled")
        asyncio.create_task(self._publish_async())

    async def _publish_async(self):
        try:
            res = await self.app_core.stream_service.publish_stream(self.platform)
            messagebox.showinfo(f"{self.platform} — Публикация", res)

            plugin = self.app_core.plugin_manager.get(self.platform)
            if plugin:
                status = await plugin.get_status()
                status["platform"] = self.platform
                self.app_core.event_bus.emit("stream.status_checked", status)
        except Exception as e:
            logger.error(f"UI: ошибка публикации {self.platform}: {e}")
            messagebox.showerror("Ошибка", str(e))
        finally:
            self.btn_publish.config(state="normal")

    def on_stop(self):
        if messagebox.askyesno("Подтверждение", f"Вы уверены, что хотите завершить трансляцию на {self.platform}?"):
            self.btn_stop.config(state="disabled")
            asyncio.create_task(self._stop_async())

    async def _stop_async(self):
        try:
            res = await self.app_core.stream_service.stop_stream(self.platform)
            messagebox.showinfo(f"{self.platform} — Завершение", res)

            plugin = self.app_core.plugin_manager.get(self.platform)
            if plugin:
                status = await plugin.get_status()
                status["platform"] = self.platform
                self.app_core.event_bus.emit("stream.status_checked", status)
        except Exception as e:
            logger.error(f"UI: ошибка завершения трансляции {self.platform}: {e}")
            messagebox.showerror("Ошибка", str(e))
        finally:
            self.btn_stop.config(state="normal")
