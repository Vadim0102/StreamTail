import tkinter as tk
from tkinter import ttk, messagebox
from datetime import datetime
import asyncio
import time
import re
import io
import hashlib
import webbrowser
from pathlib import Path
from PIL import Image, ImageTk
from collections import OrderedDict

from app.utils.logger import logger
from app.utils.text_utils import clean_redirect_links
from app.utils.icon_manager import get_badge_icon_photo
from app.utils.paths import get_app_data_dir


class EmoteCache:
    """Ограниченный LRU-кэш картинок эмодзи с поддержкой словаря."""

    def __init__(self, max_size: int = 500) -> None:
        self._cache: OrderedDict[str, ImageTk.PhotoImage | None] = OrderedDict()
        self.max_size = max_size

    def __contains__(self, url: object) -> bool:
        return url in self._cache

    def __getitem__(self, url: str) -> ImageTk.PhotoImage | None:
        if url in self._cache:
            self._cache.move_to_end(url)
            return self._cache[url]
        return None

    def __setitem__(self, url: str, photo: ImageTk.PhotoImage | None) -> None:
        if url in self._cache:
            self._cache.move_to_end(url)
        self._cache[url] = photo
        if len(self._cache) > self.max_size:
            self._cache.popitem(last=False)

    def get(self, url: str, default: ImageTk.PhotoImage | None = None) -> ImageTk.PhotoImage | None:
        return self[url] if url in self._cache else default


_emote_cache = EmoteCache(max_size=500)
_tenor_gif_cache: OrderedDict[str, list[ImageTk.PhotoImage] | None] = OrderedDict()
_TENOR_GIF_CACHE_SIZE = 50


def _platform_type(platform: str) -> str:
    return platform.lower().split("__", 1)[0]


def _channel_label(plugin) -> str:
    if not plugin:
        return ""
    config = getattr(plugin, "config", {})
    target = (
        getattr(plugin, "channel_slug", "")
        or getattr(plugin, "owner_id", "")
        or config.get("channel_id", "")
        or config.get("channel", "")
        or config.get("broadcast_id", "")
    )
    if target:
        target = str(target).strip().rstrip("/")
        if "://" in target:
            target = target.split("://", 1)[1].split("/", 1)[-1]
        parts = [part for part in target.split("/") if part]
        if parts and parts[-1].lower() in {"live", "videos", "streams"} and len(parts) > 1:
            target = parts[-2]
        elif parts:
            target = parts[-1]
        return target.lstrip("@")

    suffix = str(getattr(plugin, "instance_id", "")).partition("__")[2]
    return f"канал {suffix}" if suffix else "канал"


def _get_emote_disk_path(url: str) -> Path:
    """Возвращает путь к постоянному дисковому кэшу эмодзи в AppData."""
    cache_dir = get_app_data_dir() / "cache" / "emotes"
    cache_dir.mkdir(parents=True, exist_ok=True)
    url_hash = hashlib.md5(url.encode('utf-8')).hexdigest()
    return cache_dir / f"{url_hash}.bin"


class ChatView(ttk.Frame):
    """Полнофункциональный переиспользуемый виджет Мультичата."""

    def __init__(self, parent, app_core, main_gui_ref=None, compact_mode=False, *args, **kwargs):
        super().__init__(parent, *args, **kwargs)
        self.app_core = app_core
        self.main_gui_ref = main_gui_ref
        self.compact_mode = compact_mode

        self.visible_messages = []
        self.max_display_messages = 300
        self._sort_timer_id = None
        self._emote_redraw_timer = None
        self._tenor_image_instances: dict[str, str] = {}
        self._tenor_image_serial = 0
        self._tenor_animation_timer = None
        self._reaction_updates = {}

        self._build_ui()
        self._refresh_chat_targets()
        self._subscribe_events()

    def _subscribe_events(self):
        self.app_core.event_bus.subscribe("chat.message_received", self._on_chat_message_received)
        self.app_core.event_bus.subscribe("chat.message_deleted", self._on_chat_message_deleted)
        self.app_core.event_bus.subscribe("chat.user_banned", self._on_chat_user_banned)
        self.app_core.event_bus.subscribe("chat.message_id_updated", self._on_chat_message_id_updated)
        self.app_core.event_bus.subscribe("chat.reactions_updated", self._on_reactions_updated)
        self.app_core.event_bus.subscribe("plugins.loaded", self._on_plugins_loaded)

    def unsubscribe_events(self):
        self.app_core.event_bus.unsubscribe("chat.message_received", self._on_chat_message_received)
        self.app_core.event_bus.unsubscribe("chat.message_deleted", self._on_chat_message_deleted)
        self.app_core.event_bus.unsubscribe("chat.user_banned", self._on_chat_user_banned)
        self.app_core.event_bus.unsubscribe("chat.message_id_updated", self._on_chat_message_id_updated)
        self.app_core.event_bus.unsubscribe("chat.reactions_updated", self._on_reactions_updated)
        self.app_core.event_bus.unsubscribe("plugins.loaded", self._on_plugins_loaded)

    def _on_plugins_loaded(self, data):
        self._refresh_chat_targets()

    def _refresh_chat_targets(self):
        options = ["Все активные"]
        self.chat_target_map = {"Все активные": None}
        for instance_id, plugin in self.app_core.plugin_manager.all().items():
            if not plugin.enabled:
                continue
            platform = _platform_type(instance_id)
            platform_label = {
                "twitch": "Twitch", "youtube": "YouTube", "kick": "Kick",
                "livevk": "VK Live", "goodgame": "GoodGame", "rutube": "RUTUBE",
            }.get(platform, platform.capitalize())
            label = f"{platform_label} · {_channel_label(plugin)}"
            if label in self.chat_target_map:
                label = f"{label} ({instance_id.partition('__')[2] or '1'})"
                suffix = 2
                base_label = label
                while label in self.chat_target_map:
                    label = f"{base_label} #{suffix}"
                    suffix += 1
            options.append(label)
            self.chat_target_map[label] = instance_id
        self.chat_target_combo.configure(values=options)
        if self.chat_target_var.get() not in self.chat_target_map:
            self.chat_target_var.set("Все активные")

    def sync_history_from(self, other_chat_view):
        """Синхронизирует уже полученные сообщения из другого виджета чата."""
        if not other_chat_view or not hasattr(other_chat_view, "visible_messages"):
            return
        for msg in other_chat_view.visible_messages:
            self._process_and_render_message(
                msg["platform"],
                msg["author"],
                msg["text"],
                msg["msg_id"],
                msg["author_id"],
                msg["timestamp"],
                msg.get("badges", [])
            )

    def clear_platform_chat(self, platform: str):
        platform = platform.lower()
        self.visible_messages = [
            m for m in self.visible_messages
            if m.get("platform", "").lower() != platform
            and _platform_type(m.get("platform", "")) != platform
        ]
        self._redraw_all_messages()

    def clear_all_chat(self):
        self.visible_messages.clear()
        if hasattr(self, "chat_text") and self.chat_text.winfo_exists():
            self.chat_text.config(state=tk.NORMAL)
            self.chat_text.delete("1.0", tk.END)
            self.chat_text.config(state=tk.DISABLED)

    def _build_ui(self):
        chat_frame = ttk.Frame(self)
        chat_frame.pack(fill=tk.BOTH, expand=True)

        font_size = 8 if self.compact_mode else 10
        padding = 4 if self.compact_mode else 8

        from app.utils import theme_manager
        colors = theme_manager.get_theme_colors()

        self.chat_text = tk.Text(
            chat_frame,
            wrap=tk.WORD,
            font=("Segoe UI", font_size),
            state=tk.DISABLED,
            background=colors["field_bg"],
            foreground=colors["fg"],
            insertbackground=colors["fg"],
            selectbackground=colors["select_bg"],
            relief=tk.FLAT,
            padx=padding,
            pady=padding
        )
        scrollbar = ttk.Scrollbar(chat_frame, command=self.chat_text.yview)
        self.chat_text.configure(yscrollcommand=scrollbar.set)

        self.reactions_label = ttk.Label(chat_frame, text="", anchor=tk.W)
        self.reactions_label.pack(fill=tk.X, side=tk.TOP)
        self.reactions_label.pack_forget()
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
        self.chat_text.pack(fill=tk.BOTH, expand=True)

        # Теги стилей чата
        self.chat_text.tag_configure("time", foreground="#6c7086")
        self.chat_text.tag_configure("msg_text", foreground="#cdd6f4")
        self.chat_text.tag_configure("link", foreground="#89b4fa", underline=True)
        self.chat_text.tag_configure("system", foreground="#fab387", font=("Segoe UI", font_size, "italic"))

        # Платформенные цвета имён
        self.chat_text.tag_configure("twitch_name", foreground="#cba6f7", font=("Segoe UI", font_size, "bold"))
        self.chat_text.tag_configure("youtube_name", foreground="#f28c8c", font=("Segoe UI", font_size, "bold"))
        self.chat_text.tag_configure("kick_name", foreground="#8cf290", font=("Segoe UI", font_size, "bold"))
        self.chat_text.tag_configure("livevk_name", foreground="#8caef2", font=("Segoe UI", font_size, "bold"))
        self.chat_text.tag_configure("goodgame_name", foreground="#f2b58c", font=("Segoe UI", font_size, "bold"))
        self.chat_text.tag_configure("rutube_name", foreground="#8ce2f2", font=("Segoe UI", font_size, "bold"))
        self.chat_text.tag_configure("other_name", foreground="#89b4fa", font=("Segoe UI", font_size, "bold"))

        self.chat_text.tag_configure("twitch_tag", foreground="#a28cf2", font=("Segoe UI", font_size, "bold"))
        self.chat_text.tag_configure("youtube_tag", foreground="#f28c8c", font=("Segoe UI", font_size, "bold"))
        self.chat_text.tag_configure("kick_tag", foreground="#8cf290", font=("Segoe UI", font_size, "bold"))
        self.chat_text.tag_configure("livevk_tag", foreground="#8caef2", font=("Segoe UI", font_size, "bold"))
        self.chat_text.tag_configure("goodgame_tag", foreground="#f2b58c", font=("Segoe UI", font_size, "bold"))
        self.chat_text.tag_configure("rutube_tag", foreground="#8ce2f2", font=("Segoe UI", font_size, "bold"))
        self.chat_text.tag_configure("other_tag", foreground="#89b4fa", font=("Segoe UI", font_size, "bold"))

        self.chat_text.bind("<Button-3>", self.show_chat_context_menu)
        self.chat_text.bind("<Button-2>", self.show_chat_context_menu)

        bottom_container = ttk.Frame(self, padding=(0, 4, 0, 0))
        bottom_container.pack(fill=tk.X, side=tk.BOTTOM)

        self.reply_indicator_frame = ttk.Frame(bottom_container, padding=(4, 2, 4, 2))
        self.reply_label = ttk.Label(self.reply_indicator_frame, text="", font=("Segoe UI", 8, "italic"), foreground="#a6e3a1")
        self.reply_label.pack(side=tk.LEFT)
        ttk.Button(self.reply_indicator_frame, text="✕", command=self.cancel_reply, width=3).pack(side=tk.RIGHT)

        input_frame = ttk.Frame(bottom_container)
        input_frame.pack(fill=tk.X, side=tk.BOTTOM, pady=(2, 0))

        self.chat_target_var = tk.StringVar(value="Все активные")
        self.chat_target_combo = ttk.Combobox(
            input_frame,
            textvariable=self.chat_target_var,
            values=["Все активные", "Twitch", "YouTube", "Kick", "LiveVK", "GoodGame", "Rutube"],
            state="readonly",
            width=12 if self.compact_mode else 15
        )
        self.chat_target_combo.pack(side=tk.LEFT, padx=(0, 4))

        if not self.compact_mode:
            self.chat_pin_var = tk.BooleanVar(value=False)
            self.cb_pin = ttk.Checkbutton(input_frame, text="📌", variable=self.chat_pin_var)
            self.cb_pin.pack(side=tk.LEFT, padx=(0, 4))

        self.chat_input_var = tk.StringVar()
        self.chat_entry = ttk.Entry(input_frame, textvariable=self.chat_input_var)
        self.chat_entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 4))
        self.chat_entry.bind("<Return>", lambda e: self.send_chat_message_gui())

        btn_text = "➤" if self.compact_mode else "Отправить"
        self.btn_send_chat = ttk.Button(input_frame, text=btn_text, command=self.send_chat_message_gui, width=3 if self.compact_mode else None)
        self.btn_send_chat.pack(side=tk.RIGHT)

        self.reply_parent_id = None
        self.reply_parent_author = None
        self.reply_platform = None

    def _on_reactions_updated(self, data: dict):
        platform = str(data.get("platform") or "").lower()
        reactions = data.get("reactions") or []
        if not platform:
            return
        if reactions:
            self._reaction_updates[platform] = reactions
        else:
            self._reaction_updates.pop(platform, None)

        def update_label():
            if not self.winfo_exists():
                return
            text = "   ".join(
                f"{name}: " + "  ".join(
                    f"{item.get('emoji', '')} {item.get('count', 0)}" for item in values
                )
                for name, values in self._reaction_updates.items()
            )
            if text:
                self.reactions_label.configure(text=text)
                self.reactions_label.pack(fill=tk.X, side=tk.TOP, before=self.chat_text)
            else:
                self.reactions_label.pack_forget()
        self.winfo_toplevel().after(0, update_label)

    def start_reply(self, platform, author_name, msg_id):
        for label, instance_id in self.chat_target_map.items():
            if instance_id and instance_id.lower() == platform.lower():
                self.chat_target_var.set(label)
                break

        self.reply_parent_id = msg_id
        self.reply_parent_author = author_name
        self.reply_platform = platform

        self.reply_label.config(text=f"↳ Отвечаете @{author_name}...")
        self.reply_indicator_frame.pack(fill=tk.X, side=tk.TOP, before=self.chat_entry.master, pady=(0, 2))

    def cancel_reply(self):
        self.reply_parent_id = None
        self.reply_parent_author = None
        self.reply_platform = None
        self.reply_indicator_frame.pack_forget()

    def send_chat_message_gui(self):
        text = self.chat_input_var.get().strip()
        if not text:
            return

        target = self.chat_target_var.get()
        self.chat_input_var.set("")

        reply_id = self.reply_parent_id
        self.cancel_reply()

        if reply_id:
            self.chat_target_var.set("Все активные")

        if getattr(self, "chat_pin_var", None) and self.chat_pin_var.get():
            self._pin_next_sent_message = True
            # флаг «живёт» 30 с: платформы без события message_id_updated (Kick, VK Live)
            # раньше оставляли его взведённым и закрепляли следующее случайное сообщение
            self._pin_deadline = time.monotonic() + 30
            self.chat_pin_var.set(False)

        async def do_send():
            chat_service = self.app_core.chat_service
            if target == "Все активные":
                await chat_service.send_global_message(text)
            else:
                target_instance = self.chat_target_map.get(target)
                if target_instance:
                    await chat_service.send_message(target_instance, text, reply_parent_id=reply_id)

        asyncio.create_task(do_send())

    def _on_chat_message_received(self, data: dict):
        if not hasattr(self, "chat_text") or not self.chat_text.winfo_exists():
            return

        platform = data.get("platform", "sys").lower()
        author_name = data.get("author", {}).get("name", "User")
        author_id = data.get("author", {}).get("id", "")
        badges = data.get("author", {}).get("badges", [])
        text = clean_redirect_links(data.get("text", ""))
        msg_id = data.get("id", "")

        raw_ts = data.get("timestamp")
        if raw_ts:
            try:
                val = int(raw_ts)
                timestamp = (val * 1000) if val < 10000000000 else ((val // 1000) if val > 10000000000000 else val)
            except Exception:
                timestamp = int(time.time() * 1000)
        else:
            timestamp = int(time.time() * 1000)

        root_win = self.winfo_toplevel()
        root_win.after(0, self._process_and_render_message, platform, author_name, text, msg_id, author_id, timestamp, badges)

    def _process_and_render_message(self, platform, author, text, msg_id, author_id, timestamp, badges=None):
        if msg_id:
            for m in self.visible_messages:
                if m["msg_id"] == msg_id and m["platform"] == platform:
                    if "<img" in text and "<img" not in m.get("text", ""):
                        m["text"] = text
                        self._schedule_redraw()
                    return

        msg_obj = {
            "platform": platform,
            "author": author,
            "text": text,
            "msg_id": msg_id,
            "author_id": author_id,
            "timestamp": timestamp,
            "badges": badges or [],
            "tag": None,
        }

        is_out_of_order = False
        if self.visible_messages and timestamp < self.visible_messages[-1]["timestamp"]:
            is_out_of_order = True

        self.visible_messages.append(msg_obj)
        msg_obj["tag"] = self._append_chat_message_gui(platform, author, text, msg_id, author_id, timestamp, badges)
        if self.app_core.chat_service.tenor_service.command_id(text):
            asyncio.create_task(self._resolve_tenor_message(msg_obj))

        if len(self.visible_messages) > self.max_display_messages:
            old_msg = self.visible_messages.pop(0)
            self.chat_text.config(state=tk.NORMAL)
            old_tag = old_msg.get("tag")
            old_ranges = ()
            if old_tag:
                try:
                    old_ranges = self.chat_text.tag_ranges(old_tag)
                except Exception:
                    old_ranges = ()
            if old_ranges:
                # сообщение может занимать несколько строк — режем по диапазону тега, а не "1.0"-"2.0"
                self.chat_text.delete(old_ranges[0], old_ranges[1])
            else:
                self.chat_text.delete("1.0", "2.0")
            if old_tag:
                try:
                    self.chat_text.tag_delete(old_tag)
                except Exception:
                    pass
            # теги ссылок удалённых сообщений (и их tag_bind) иначе копятся до полной перерисовки
            for _t in list(self.chat_text.tag_names()):
                if _t.startswith("url_") and not self.chat_text.tag_ranges(_t):
                    try:
                        self.chat_text.tag_delete(_t)
                    except Exception:
                        pass
            self.chat_text.config(state=tk.DISABLED)

        if is_out_of_order:
            self._schedule_deferred_sort()

    def _schedule_deferred_sort(self):
        if self._sort_timer_id:
            try:
                self.after_cancel(self._sort_timer_id)
            except Exception:
                pass

        self._sort_timer_id = self.after(1500, self._deferred_sort_and_redraw)

    def _deferred_sort_and_redraw(self):
        self._sort_timer_id = None
        self.visible_messages.sort(key=lambda x: x["timestamp"])

        if len(self.visible_messages) > self.max_display_messages:
            self.visible_messages = self.visible_messages[-self.max_display_messages:]

        self._redraw_all_messages()

    def _redraw_all_messages(self):
        self._tenor_image_instances.clear()
        self.chat_text.config(state=tk.NORMAL)
        self.chat_text.delete("1.0", tk.END)

        for tag in list(self.chat_text.tag_names()):
            if tag.startswith("meta|") or tag.startswith("url_"):
                self.chat_text.tag_delete(tag)

        self.chat_text.config(state=tk.DISABLED)

        for msg in self.visible_messages:
            msg["tag"] = self._append_chat_message_gui(
                msg["platform"],
                msg["author"],
                msg["text"],
                msg["msg_id"],
                msg["author_id"],
                msg["timestamp"],
                msg.get("badges", [])
            )

        self.chat_text.see(tk.END)

    async def _resolve_tenor_message(self, message: dict):
        try:
            media = await self.app_core.chat_service.resolve_tenor_message(message["text"])
            gif_url = (media or {}).get("gif")
            if not gif_url:
                return
            from app.utils.emotes import build_emote_img
            rendered_text = build_emote_img(gif_url, media.get("alt") or "GIF")
            self.winfo_toplevel().after(0, self._apply_tenor_message, message, rendered_text)
        except Exception as exc:
            logger.warning(f"ChatView: не удалось загрузить GIF Tenor: {exc!r}")

    def _apply_tenor_message(self, message: dict, rendered_text: str):
        if message not in self.visible_messages:
            return
        message["text"] = rendered_text
        self._schedule_redraw()

    @staticmethod
    def _process_tenor_gif(img_bytes: bytes) -> list[Image.Image] | None:
        try:
            Image.MAX_IMAGE_PIXELS = 4_000_000
            image = Image.open(io.BytesIO(img_bytes))
            if image.format not in {"GIF", "WEBP"}:
                return None
            frame_count = min(getattr(image, "n_frames", 1), 24)
            step = max(1, getattr(image, "n_frames", 1) // frame_count)
            frames = []
            for frame_index in range(0, getattr(image, "n_frames", 1), step):
                image.seek(frame_index)
                frame = image.convert("RGBA")
                frame.thumbnail((220, 160), Image.Resampling.LANCZOS)
                frames.append(frame.copy())
                if len(frames) >= 24:
                    break
            return frames or None
        except Exception:
            return None

    def _async_load_tenor_gif(self, url: str):
        if url in _tenor_gif_cache:
            return

        from app.utils.emotes import is_allowed_emote_url
        if not is_allowed_emote_url(url):
            _tenor_gif_cache[url] = None
            return

        _tenor_gif_cache[url] = None
        disk_path = _get_emote_disk_path(url)

        async def _download():
            try:
                img_bytes = disk_path.read_bytes() if disk_path.exists() else None
                if img_bytes is None:
                    from app.utils import http_client
                    async with http_client.create_client(timeout=10.0) as client:
                        response = await client.get(url)
                    if (
                        response.status_code != 200
                        or not is_allowed_emote_url(str(response.url))
                        or len(response.content) > 8 * 1024 * 1024
                    ):
                        raise ValueError(f"Некорректный ответ Tenor для GIF (HTTP {response.status_code}).")
                    img_bytes = response.content
                    try:
                        disk_path.write_bytes(img_bytes)
                    except OSError:
                        pass

                loop = asyncio.get_running_loop()
                frames = await loop.run_in_executor(None, self._process_tenor_gif, img_bytes)
                if frames:
                    self.winfo_toplevel().after(0, self._store_tenor_gif_frames, url, frames)
                else:
                    raise ValueError("Tenor вернул неподдерживаемый формат GIF.")
            except Exception as exc:
                _tenor_gif_cache[url] = None
                logger.debug(f"ChatView: не удалось загрузить GIF Tenor: {exc!r}")

        asyncio.create_task(_download())

    def _store_tenor_gif_frames(self, url: str, frames: list[Image.Image]):
        try:
            photos = [ImageTk.PhotoImage(frame) for frame in frames]
            _tenor_gif_cache[url] = photos
            _tenor_gif_cache.move_to_end(url)
            while len(_tenor_gif_cache) > _TENOR_GIF_CACHE_SIZE:
                _tenor_gif_cache.popitem(last=False)
            self._schedule_redraw()
            self._schedule_tenor_animation()
        except Exception as exc:
            logger.debug(f"ChatView: ошибка создания GIF Tenor: {exc!r}")

    def _schedule_tenor_animation(self):
        if self._tenor_image_instances and self._tenor_animation_timer is None:
            self._tenor_animation_timer = self.after(100, self._animate_tenor_gifs)

    def _animate_tenor_gifs(self):
        self._tenor_animation_timer = None
        if not self._tenor_image_instances:
            return
        try:
            active_names = set(self.chat_text.image_names())
            for image_name, url in list(self._tenor_image_instances.items()):
                if image_name not in active_names:
                    self._tenor_image_instances.pop(image_name, None)
                    continue
                frames = _tenor_gif_cache.get(url)
                if frames:
                    frame = frames[int(time.monotonic() * 10) % len(frames)]
                    self.chat_text.image_configure(image_name, image=frame)
            if self._tenor_image_instances:
                self._tenor_animation_timer = self.after(100, self._animate_tenor_gifs)
        except tk.TclError:
            self._tenor_image_instances.clear()

    def _schedule_redraw(self):
        if getattr(self, "_emote_redraw_timer", None) is not None:
            return
        self._emote_redraw_timer = self.after(150, self._do_emote_redraw)

    def _do_emote_redraw(self):
        self._emote_redraw_timer = None
        self._redraw_all_messages()

    def _async_load_emote(self, url: str):
        if url in _emote_cache and _emote_cache[url] is not None:
            return

        # Текст чата приходит от зрителей: качаем только с белого списка CDN смайлов,
        # иначе <img src="http://evil/..."> раскрывает IP стримера или бьёт по локальной сети.
        from app.utils.emotes import is_allowed_emote_url
        if not is_allowed_emote_url(url):
            _emote_cache[url] = None
            logger.debug("ChatView: URL смайла не из белого списка, загрузка пропущена.")
            return

        disk_path = _get_emote_disk_path(url)
        if disk_path.exists():
            try:
                img_bytes = disk_path.read_bytes()
                pil_img = self._process_emote_pil(img_bytes)
                if pil_img:
                    self._store_and_redraw_emote(url, pil_img)
                    return
            except Exception as e:
                logger.debug(f"ChatView: ошибка чтения дискового кэша эмодзи: {e!r}")

        _emote_cache[url] = None

        async def _download():
            try:
                from app.utils import http_client
                async with http_client.create_client(timeout=10.0) as client:
                    resp = await client.get(url)

                    if resp.status_code != 200 and url.endswith(".png"):
                        fallback_url = url[:-4] + ".gif"
                        resp = await client.get(fallback_url)

                    max_bytes = 2 * 1024 * 1024
                    final_ok = is_allowed_emote_url(str(resp.url))  # редирект не должен уводить с белого списка
                    if resp.status_code == 200 and final_ok and len(resp.content) <= max_bytes:
                        img_bytes = resp.content

                        loop = asyncio.get_running_loop()
                        pil_img = await loop.run_in_executor(None, self._process_emote_pil, img_bytes)
                        if pil_img:
                            # на диск — только после успешной проверки, что это картинка
                            try:
                                disk_path.write_bytes(img_bytes)
                            except Exception:
                                pass
                            root_win = self.winfo_toplevel()
                            root_win.after(0, self._store_and_redraw_emote, url, pil_img)
            except Exception as e:
                logger.debug(f"ChatView: не удалось загрузить эмодзи {url}: {e!r}")

        asyncio.create_task(_download())

    def _process_emote_pil(self, img_bytes: bytes) -> Image.Image | None:
        try:
            Image.MAX_IMAGE_PIXELS = 4_000_000  # защита от decompression bomb
            img = Image.open(io.BytesIO(img_bytes))
            img.load()
            img = img.resize((22, 22), Image.Resampling.LANCZOS)
            return img
        except Exception:
            return None

    def _store_and_redraw_emote(self, url: str, pil_img: Image.Image):
        try:
            photo = ImageTk.PhotoImage(pil_img)
            _emote_cache[url] = photo
            self._schedule_redraw()
        except Exception as e:
            logger.debug(f"ChatView: ошибка создания PhotoImage на главном потоке: {e!r}")

    def _insert_text_with_links(self, text_segment, colors):
        url_pattern = re.compile(r'https?://[^\s<>"]+', re.IGNORECASE)
        last_pos = 0

        for match in url_pattern.finditer(text_segment):
            start, end = match.span()
            if start > last_pos:
                self.chat_text.insert(tk.END, text_segment[last_pos:start], "msg_text")

            raw_url = match.group(0)
            url = raw_url
            trailing_punct = ""
            while url and url[-1] in ".,;)]!?":
                trailing_punct = url[-1] + trailing_punct
                url = url[:-1]

            url_tag = f"url_{id(match)}_{int(time.time() * 1000)}"
            self.chat_text.tag_configure(url_tag, foreground=colors.get("text_blue", "#89b4fa"), underline=True)
            self.chat_text.tag_bind(url_tag, "<Button-1>", lambda e, u=url: webbrowser.open(u))
            self.chat_text.tag_bind(url_tag, "<Enter>", lambda e: self.chat_text.config(cursor="hand2"))
            self.chat_text.tag_bind(url_tag, "<Leave>", lambda e: self.chat_text.config(cursor=""))

            self.chat_text.insert(tk.END, url, ("msg_text", "link", url_tag))
            if trailing_punct:
                self.chat_text.insert(tk.END, trailing_punct, "msg_text")

            last_pos = end

        if last_pos < len(text_segment):
            self.chat_text.insert(tk.END, text_segment[last_pos:], "msg_text")

    def _append_chat_message_gui(self, platform, author, text, msg_id, author_id, timestamp, badges=None):
        platform = platform.lower()
        platform_type = _platform_type(platform)

        if author.startswith("@"):
            author = author[1:]

        self.chat_text.config(state=tk.NORMAL)

        try:
            dt = datetime.fromtimestamp(timestamp / 1000.0)
        except Exception:
            dt = datetime.now()
        ts = dt.strftime("%H:%M:%S") if not self.compact_mode else dt.strftime("%H:%M")

        start_index = self.chat_text.index("end-1c")

        self.chat_text.insert(tk.END, f"[{ts}] ", "time")

        plugin = self.app_core.plugin_manager.get(platform)
        p_photo = None
        if plugin and hasattr(plugin, "get_icon_photo"):
            try:
                p_photo = plugin.get_icon_photo()
            except Exception as ex:
                logger.debug(f"ChatView: ошибка загрузки иконки для {platform}: {ex!r}")

        if p_photo:
            self.chat_text.image_create(tk.END, image=p_photo, align="center")
            self.chat_text.insert(tk.END, " ")

        if plugin:
            from app.ui.desktop.main_window.theme import BRAND_COLORS
            from app.utils import theme_manager
            theme_name = theme_manager.get_current_theme_name()
            theme_type = "light" if "Светлая" in theme_name else "dark"
            accent = getattr(plugin, "brand_color", None) or BRAND_COLORS[theme_type].get(platform_type, BRAND_COLORS[theme_type]["twitch"])["accent"]
            platform_tag = f"chat_platform_{platform}"
            self.chat_text.tag_configure(platform_tag, foreground=accent, font=("Segoe UI", 8, "bold"))
            self.chat_text.insert(tk.END, _channel_label(plugin), platform_tag)
            self.chat_text.insert(tk.END, " ")
        elif not p_photo and platform != "sys":
            tag_name = f"{platform_type}_tag" if f"{platform_type}_tag" in self.chat_text.tag_names() else "other_tag"
            self.chat_text.insert(tk.END, "● ", tag_name)

        if badges:
            for b_key in badges:
                try:
                    b_photo = get_badge_icon_photo(b_key)
                    if b_photo:
                        self.chat_text.image_create(tk.END, image=b_photo, align="center")
                        self.chat_text.insert(tk.END, " ")
                except Exception:
                    pass

        name_tag = f"{platform_type}_name" if f"{platform_type}_name" in self.chat_text.tag_names() else "other_name"
        if plugin:
            self.chat_text.tag_configure(name_tag, foreground=accent, font=("Segoe UI", 10, "bold"))
        self.chat_text.insert(tk.END, f"{author}: ", name_tag)

        from app.utils import theme_manager
        colors = theme_manager.get_theme_colors()

        # Разбор и асинхронная подстановка эмодзи <img ...>
        img_pattern = re.compile(r'<img\s+([^>]+)>', re.IGNORECASE)

        last_pos = 0
        for match in img_pattern.finditer(text):
            start, end = match.span()
            if start > last_pos:
                self._insert_text_with_links(text[last_pos:start], colors)

            attrs_str = match.group(1)
            src_match = re.search(r'src="([^"]+)"', attrs_str, re.IGNORECASE)
            alt_match = re.search(r'alt="([^"]+)"', attrs_str, re.IGNORECASE)

            if src_match:
                img_url = src_match.group(1)
                alt_text = alt_match.group(1) if alt_match else ":emote:"

                if "media.tenor.com/" in img_url:
                    tenor_frames = _tenor_gif_cache.get(img_url)
                    if tenor_frames:
                        self._tenor_image_serial += 1
                        image_name = f"tenor_gif_{id(self)}_{self._tenor_image_serial}"
                        frame = tenor_frames[int(time.monotonic() * 10) % len(tenor_frames)]
                        self.chat_text.image_create(tk.END, image=frame, name=image_name, align="center")
                        self._tenor_image_instances[image_name] = img_url
                        self._schedule_tenor_animation()
                    else:
                        self.chat_text.insert(tk.END, f" {alt_text} ", "msg_text")
                        self._async_load_tenor_gif(img_url)
                elif img_url in _emote_cache and _emote_cache[img_url]:
                    self.chat_text.image_create(tk.END, image=_emote_cache[img_url], align="center")
                    self.chat_text.insert(tk.END, " ", "msg_text")
                else:
                    self.chat_text.insert(tk.END, f" {alt_text} ", "msg_text")
                    self._async_load_emote(img_url)
            else:
                self.chat_text.insert(tk.END, match.group(0), "msg_text")

            last_pos = end

        if last_pos < len(text):
            self._insert_text_with_links(text[last_pos:], colors)

        self.chat_text.insert(tk.END, "\n", "msg_text")

        end_index = self.chat_text.index("end-1c")

        safe_author = str(author).replace("|", "%7C")
        safe_msg_id = str(msg_id).replace("|", "%7C")
        safe_author_id = str(author_id).replace("|", "%7C")
        meta_tag = f"meta|{platform}|{safe_msg_id}|{safe_author}|{safe_author_id}"

        self.chat_text.tag_add(meta_tag, start_index, end_index)

        self.chat_text.see(tk.END)
        self.chat_text.config(state=tk.DISABLED)

        return meta_tag

    def _on_chat_message_id_updated(self, data: dict):
        if not hasattr(self, "chat_text") or not self.chat_text.winfo_exists():
            return
        platform = data.get("platform", "").lower()
        old_id = data.get("old_id")
        new_id = data.get("new_id")

        root_win = self.winfo_toplevel()
        root_win.after(150, self._update_message_id_gui, platform, old_id, new_id)

        if getattr(self, "_pin_next_sent_message", False):
            self._pin_next_sent_message = False
            if time.monotonic() <= getattr(self, "_pin_deadline", 0):
                async def _pin_sent():
                    ok = await self.app_core.chat_service.pin_message(platform, new_id)
                    text = "Сообщение отправлено и закреплено!" if ok else "Сообщение отправлено, но закрепить не удалось."
                    self._append_chat_message_gui("sys", "Система", text, "", "", int(time.time() * 1000))
                asyncio.create_task(_pin_sent())

    def _update_message_id_gui(self, platform, old_id, new_id):
        target_msg = None
        for msg in self.visible_messages:
            if msg["platform"] == platform and msg["msg_id"] == old_id:
                msg["msg_id"] = new_id
                target_msg = msg
                break

        self.chat_text.config(state=tk.NORMAL)
        safe_old_id = str(old_id).replace("|", "%7C")
        old_prefix = f"meta|{platform}|{safe_old_id}|"

        for tag in list(self.chat_text.tag_names()):
            if tag.startswith(old_prefix):
                parts = tag.split("|")
                author = parts[3]
                author_id = parts[4]

                safe_author = author.replace("|", "%7C")
                safe_new_id = str(new_id).replace("|", "%7C")
                safe_author_id = author_id.replace("|", "%7C")
                new_tag = f"meta|{platform}|{safe_new_id}|{safe_author}|{safe_author_id}"

                ranges = self.chat_text.tag_ranges(tag)
                if ranges:
                    self.chat_text.tag_delete(tag)
                    for i in range(0, len(ranges), 2):
                        self.chat_text.tag_add(new_tag, ranges[i], ranges[i + 1])

                    if target_msg is not None:
                        target_msg["tag"] = new_tag
                break
        self.chat_text.config(state=tk.DISABLED)

    def _on_chat_user_banned(self, data: dict):
        if not hasattr(self, "chat_text") or not self.chat_text.winfo_exists():
            return
        platform = data.get("platform", "").lower()
        username = data.get("username")

        root_win = self.winfo_toplevel()
        root_win.after(0, self._ban_chat_user_gui, platform, username)

    def _ban_chat_user_gui(self, platform, username):
        for msg in self.visible_messages:
            if msg["platform"] == platform and msg["author"].lower() == username.lower():
                msg["text"] = "<сообщение удалено модератором>"

        self.chat_text.config(state=tk.NORMAL)
        ts = datetime.now().strftime("%H:%M:%S")

        target_prefix = f"meta|{platform}|"
        # Все сообщения забаненного, а не только первое (раньше стоял break)
        for tag in list(self.chat_text.tag_names()):
            if tag.startswith(target_prefix):
                parts = tag.split("|")
                if len(parts) < 4:
                    continue
                author = parts[3].replace("%7C", "|")

                if author.lower() == username.lower():
                    ranges = self.chat_text.tag_ranges(tag)
                    if ranges:
                        start, end = ranges[0], ranges[1]
                        self.chat_text.delete(start, end)
                        self.chat_text.insert(start,
                                              f"[{ts}] [{platform.upper()}] {author}: <сообщение удалено модератором>\n",
                                              "system")
        self.chat_text.see(tk.END)
        self.chat_text.config(state=tk.DISABLED)

    def _toggle_tts_ignore(self, author_name: str):
        """Добавляет или удаляет пользователя из списка игнорирования TTS."""
        tts_cfg = self.app_core.config.setdefault("tts", {})
        ignored_users = tts_cfg.get("ignored_users", [])
        if not isinstance(ignored_users, list):
            ignored_users = []

        clean_name = author_name.strip().lstrip("@")
        lower_name = clean_name.lower()

        new_ignored = [u for u in ignored_users if u.lower() != lower_name]

        if len(new_ignored) == len(ignored_users):
            new_ignored.append(clean_name)
            msg = f"Пользователь @{clean_name} добавлен в список игнорирования TTS."
        else:
            msg = f"Пользователь @{clean_name} удалён из списка игнорирования TTS."

        tts_cfg["ignored_users"] = new_ignored

        from app.utils.config import save_config
        save_config(self.app_core.config)

        messagebox.showinfo("TTS Игнорирование", msg)

    def show_chat_context_menu(self, event):
        click_index = self.chat_text.index(f"@{event.x},{event.y}")
        tags = self.chat_text.tag_names(click_index)

        meta_tag = None
        clicked_url = None

        for tag in tags:
            if tag.startswith("meta|"):
                meta_tag = tag
            elif tag.startswith("url_"):
                ranges = self.chat_text.tag_ranges(tag)
                if ranges:
                    clicked_url = self.chat_text.get(ranges[0], ranges[1]).strip()

        if not meta_tag:
            return

        parts = meta_tag.split("|")
        if len(parts) < 5:
            return

        _, platform, msg_id, author_name, author_id = parts
        platform = platform.strip()
        msg_id = msg_id.replace("%7C", "|").strip()
        author_name = author_name.replace("%7C", "|").strip()
        author_id = author_id.replace("%7C", "|").strip()

        if author_name.startswith("@"):
            author_name = author_name[1:]

        if platform == "sys" or not msg_id:
            return

        ranges = self.chat_text.tag_ranges(meta_tag)
        text_content = ""
        if ranges:
            whole_line = self.chat_text.get(ranges[0], ranges[1])
            if ": " in whole_line:
                text_content = whole_line.split(": ", 1)[1].strip()
            else:
                text_content = whole_line.strip()

        root_win = self.winfo_toplevel()
        menu = tk.Menu(root_win, tearoff=0)

        if clicked_url:
            menu.add_command(
                label=f"🔗 Открыть ссылку ({clicked_url[:30]}...)",
                command=lambda u=clicked_url: webbrowser.open(u)
            )
            menu.add_command(
                label="📋 Копировать ссылку",
                command=lambda u=clicked_url: root_win.clipboard_clear() or root_win.clipboard_append(u)
            )
            menu.add_separator()

        is_self = author_name.lower() in ("вы", "broadcaster")
        for p_name, plugin in self.app_core.plugin_manager.all().items():
            if plugin.enabled:
                t_data = getattr(plugin, "token_data", {}) or {}
                b_name = t_data.get("broadcaster_login") or t_data.get("broadcaster_name")

                if not b_name and hasattr(plugin, "config"):
                    b_name = (
                            plugin.config.get("channel") or
                            plugin.config.get("channel_id") or
                            plugin.config.get("owner_id")
                    )

                if b_name:
                    clean_b_name = str(b_name).strip().lower()
                    if clean_b_name.startswith("@"):
                        clean_b_name = clean_b_name[1:]
                    if author_name.lower() == clean_b_name:
                        is_self = True
                        break

        if is_self:
            menu.add_command(
                label="📋 Копировать никнейм",
                command=lambda: root_win.clipboard_clear() or root_win.clipboard_append(author_name)
            )
        else:
            menu.add_command(
                label=f"💬 Ответить @{author_name} (в тред)",
                command=lambda: self.start_reply(platform, author_name, msg_id)
            )
            menu.add_separator()

            # Быстрое включение / отключение пользователя в списках TTS
            tts_cfg = self.app_core.config.get("tts", {})
            ignored_users = tts_cfg.get("ignored_users", [])
            if not isinstance(ignored_users, list):
                ignored_users = []

            is_tts_ignored = author_name.lower() in [u.lower() for u in ignored_users]
            if is_tts_ignored:
                menu.add_command(
                    label=f"🔊 Включить в TTS (@{author_name})",
                    command=lambda: self._toggle_tts_ignore(author_name)
                )
            else:
                menu.add_command(
                    label=f"🔇 Игнорировать в TTS (@{author_name})",
                    command=lambda: self._toggle_tts_ignore(author_name)
                )

            menu.add_command(
                label="📋 Копировать никнейм",
                command=lambda: root_win.clipboard_clear() or root_win.clipboard_append(author_name)
            )

        if text_content:
            menu.add_command(
                label="📋 Копировать текст сообщения",
                command=lambda: root_win.clipboard_clear() or root_win.clipboard_append(text_content)
            )

        can_moderate_msg = not msg_id.startswith("echo_")

        if can_moderate_msg:
            menu.add_separator()
            menu.add_command(
                label="🗑 Удалить сообщение",
                command=lambda: asyncio.create_task(self._moderate_delete(platform, msg_id))
            )
            menu.add_command(
                label="📌 Закрепить сообщение",
                command=lambda: asyncio.create_task(self._moderate_pin(platform, msg_id))
            )

        if not is_self and not msg_id.startswith("echo_"):
            menu.add_command(
                label=f"⏳ Таймаут {author_name} (10 мин)",
                command=lambda: asyncio.create_task(self._moderate_timeout(platform, author_name, author_id, 600))
            )
            menu.add_command(
                label=f"🚫 Забанить {author_name}",
                command=lambda: asyncio.create_task(self._moderate_ban(platform, author_name, author_id))
            )

        menu.post(event.x_root, event.y_root)

    async def _moderate_pin(self, platform, msg_id):
        res = await self.app_core.chat_service.pin_message(platform, msg_id)
        if res:
            self._append_chat_message_gui("sys", "Система", f"Сообщение успешно закреплено ({platform}).", "", "",
                                          int(time.time() * 1000))
        else:
            self._append_chat_message_gui("sys", "Система", "Не удалось закрепить сообщение.", "", "",
                                          int(time.time() * 1000))

    async def _moderate_delete(self, platform, msg_id):
        res = await self.app_core.chat_service.delete_message(platform, msg_id)
        if not res:
            self._append_chat_message_gui("sys", "Система", f"Не удалось отправить запрос удаления на {platform}.", "",
                                          "", int(time.time() * 1000))

    async def _moderate_timeout(self, platform, username, author_id, duration):
        res = await self.app_core.chat_service.ban_user(platform, author_id, reason="Нарушение правил",
                                                        duration=duration)
        if res:
            self._append_chat_message_gui("sys", "Система", f"Пользователю {username} выдан таймаут на {duration} сек.",
                                          "", "", int(time.time() * 1000))
        else:
            self._append_chat_message_gui("sys", "Система", f"Не удалось выдать таймаут на {platform}.", "", "",
                                          int(time.time() * 1000))

    async def _moderate_ban(self, platform, username, author_id):
        if messagebox.askyesno("Подтверждение бана",
                               f"Вы уверены, что хотите навсегда забанить {username} на {platform.upper()}?"):
            res = await self.app_core.chat_service.ban_user(platform, author_id, reason="Нарушение правил")
            if res:
                self._append_chat_message_gui("sys", "Система",
                                              f"Пользователь {username} навсегда заблокирован на {platform}.", "", "",
                                              int(time.time() * 1000))
            else:
                self._append_chat_message_gui("sys", "Система", f"Не удалось забанить пользователя на {platform}.", "",
                                              "", int(time.time() * 1000))

    def _on_chat_message_deleted(self, data: dict):
        if not hasattr(self, "chat_text") or not self.chat_text.winfo_exists():
            return
        platform = data.get("platform")
        msg_id = data.get("msg_id")

        root_win = self.winfo_toplevel()
        root_win.after(0, self._delete_chat_message_gui, platform, msg_id)

    def _delete_chat_message_gui(self, platform, msg_id):
        for msg in self.visible_messages:
            if msg["platform"] == platform and msg["msg_id"] == msg_id:
                msg["text"] = "<сообщение удалено модератором>"
                break

        self.chat_text.config(state=tk.NORMAL)
        ts = datetime.now().strftime("%H:%M:%S")

        safe_msg_id = str(msg_id).replace("|", "%7C")
        target_prefix = f"meta|{platform}|{safe_msg_id}|"
        for tag in self.chat_text.tag_names():
            if tag.startswith(target_prefix):
                parts = tag.split("|")
                author = parts[3].replace("%7C", "|")

                ranges = self.chat_text.tag_ranges(tag)
                if ranges:
                    start, end = ranges[0], ranges[1]
                    self.chat_text.delete(start, end)
                    self.chat_text.insert(start,
                                          f"[{ts}] [{platform.upper()}] {author}: <сообщение удалено модератором>\n",
                                          "system")
                break
        self.chat_text.see(tk.END)
        self.chat_text.config(state=tk.DISABLED)
