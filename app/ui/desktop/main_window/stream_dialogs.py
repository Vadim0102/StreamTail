import tkinter as tk
from tkinter import ttk, messagebox
import asyncio
import copy
import sys
from app.utils.logger import logger
from app.utils import theme_manager
from app.utils.capture_protection import protect_window_if_enabled
from app.utils.paths import get_asset_path


def _platform_type(platform: str) -> str:
    return platform.lower().split("__", 1)[0]


def _save_instance_broadcast_id(app_core, instance_id: str, broadcast_id: str) -> None:
    new_config = copy.deepcopy(app_core.config)
    platform_cfg = new_config.setdefault("platforms", {}).setdefault(instance_id, {})
    platform_cfg["broadcast_id"] = broadcast_id
    app_core.update_app_config(new_config)


def _setup_dialog(window):
    colors = theme_manager.get_theme_colors()
    window.configure(bg=colors["bg"])

    icon_path = get_asset_path("icon.ico")
    if icon_path.exists():
        try:
            if sys.platform == "win32":
                window.iconbitmap(str(icon_path))
            else:
                from PIL import ImageTk, Image
                img = Image.open(icon_path)
                photo = ImageTk.PhotoImage(img)
                window.iconphoto(True, photo)
                window._icon_ref = photo
        except Exception as e:
            logger.debug(f"Ошибка установки иконки диалога: {e}")

    protect_window_if_enabled(window)


def select_broadcast_dialog(parent_card, platform: str, app_core):
    """Диалог привязки существующей трансляции (YouTube / RUTUBE)."""
    dialog = tk.Toplevel(parent_card)
    dialog.title(f"Управление трансляциями — {platform.upper()}")
    dialog.geometry("560x450")
    dialog.transient(parent_card.winfo_toplevel())
    dialog.grab_set()

    _setup_dialog(dialog)

    lbl_loading = ttk.Label(dialog, text="⏳ Загрузка списка трансляций, пожалуйста подождите...",
                            font=("Segoe UI", 10))
    lbl_loading.pack(pady=10)

    plugin = app_core.plugin_manager.get(platform)
    youtube_search_var = None
    if _platform_type(platform) == "youtube":
        search_frame = ttk.Frame(dialog, padding=(15, 0))
        search_frame.pack(fill="x")
        youtube_search_var = tk.StringVar(
            master=dialog,
            value=str(getattr(plugin, "config", {}).get("channel", "") or ""),
        )
        ttk.Entry(
            search_frame,
            textvariable=youtube_search_var,
            width=42,
        ).pack(side="left", fill="x", expand=True)
        ttk.Button(
            search_frame,
            text="Найти эфиры канала",
            command=lambda: asyncio.create_task(fetch_and_fill(youtube_search_var.get().strip())),
        ).pack(side="left", padx=(6, 0))

    colors = theme_manager.get_theme_colors()

    listbox = tk.Listbox(
        dialog,
        font=("Consolas", 10),
        background=colors["field_bg"],
        foreground=colors["fg"],
        selectbackground=colors["select_bg"],
        selectforeground=colors["fg"],
        relief=tk.FLAT,
        borderwidth=1,
        highlightthickness=0
    )
    listbox.pack(fill="both", expand=True, padx=15, pady=5)

    broadcasts = []

    async def fetch_and_fill(channel_name: str = ""):
        nonlocal broadcasts
        plugin = app_core.plugin_manager.get(platform)
        if not plugin:
            try:
                if lbl_loading.winfo_exists():
                    lbl_loading.config(text="❌ Ошибка: Плагин платформы не найден")
            except tk.TclError:
                pass
            return

        if not plugin.token:
            try:
                if lbl_loading.winfo_exists():
                    lbl_loading.config(text="❌ Нет токена авторизации/кук. Настройте платформу!")
            except tk.TclError:
                pass
            return

        if hasattr(plugin, "get_broadcasts"):
            if _platform_type(platform) == "youtube":
                broadcasts = await plugin.get_broadcasts(channel_name=channel_name)
            else:
                broadcasts = await plugin.get_broadcasts()
            try:
                if not (lbl_loading.winfo_exists() and listbox.winfo_exists()):
                    return
                lbl_loading.config(text="Выберите нужную трансляцию:")
                listbox.delete(0, tk.END)
                if not broadcasts:
                    listbox.insert(tk.END, "Трансляции не найдены.")
                for item in broadcasts:
                    # protect against widget being destroyed while iterating
                    if not listbox.winfo_exists():
                        break
                    try:
                        channel_title = f"{item['channel_title']} · " if item.get("channel_title") else ""
                        external_label = " · внешний эфир" if item.get("managed") is False else ""
                        listbox.insert(
                            tk.END,
                            f"[{item['status'].upper()}] {channel_title}{item['title']}{external_label} (ID: {item['id']})",
                        )
                    except tk.TclError:
                        break
            except tk.TclError:
                # UI no longer exists
                return
        else:
            try:
                if lbl_loading.winfo_exists():
                    lbl_loading.config(text="❌ Платформа не поддерживает выбор стримов")
            except tk.TclError:
                pass

    asyncio.create_task(fetch_and_fill(youtube_search_var.get().strip() if youtube_search_var else ""))

    def save_selection():
        sel = listbox.curselection()
        if sel and broadcasts:
            idx = sel[0]
            if idx < len(broadcasts):
                selected = broadcasts[idx]

                if _platform_type(platform) == "youtube":
                    plugin = app_core.plugin_manager.get(platform)
                    if plugin:
                        plugin.select_broadcast(selected["id"])
                    _save_instance_broadcast_id(app_core, platform, selected["id"])
                elif _platform_type(platform) == "rutube":
                    _save_instance_broadcast_id(app_core, platform, selected["id"])

                messagebox.showinfo("Успех", f"Успешно привязана трансляция:\n{selected['title']}", parent=dialog)
                dialog.destroy()

                async def trigger_single_update():
                    plugin = app_core.plugin_manager.get(platform)
                    if plugin and plugin.enabled:
                        try:
                            status = await plugin.get_status()
                            status["platform"] = platform
                            app_core.event_bus.emit("stream.status_checked", status)
                        except Exception as ex:
                            logger.debug(f"Ошибка ручного обновления {platform}: {ex!r}")

                asyncio.create_task(trigger_single_update())

    def edit_selected():
        sel = listbox.curselection()
        if sel and broadcasts:
            idx = sel[0]
            if idx < len(broadcasts):
                selected = broadcasts[idx]
                if selected.get("managed") is False:
                    messagebox.showinfo(
                        "Внешняя трансляция",
                        "Внешние трансляции доступны только для привязки и просмотра.",
                        parent=dialog,
                    )
                    return
                edit_stream_dialog(dialog, platform, app_core, selected)

    btn_frame = ttk.Frame(dialog)
    btn_frame.pack(fill="x", padx=15, pady=10)

    btn_select = ttk.Button(btn_frame, text="✅ Привязать", command=save_selection)
    btn_select.pack(side="left", fill="x", expand=True, padx=(0, 4))

    btn_edit = ttk.Button(btn_frame, text="✏️ Редактировать", command=edit_selected)
    btn_edit.pack(side="left", fill="x", expand=True, padx=2)

    if _platform_type(platform) in ("rutube", "youtube"):
        btn_create = ttk.Button(
            btn_frame,
            text="➕ Создать стрим",
            command=lambda: create_stream_dialog(dialog, platform, app_core, parent_card.title_var.get(), parent_card.game_var.get())
        )
        btn_create.pack(side="right", fill="x", expand=True, padx=(4, 0))


def edit_stream_dialog(parent_dialog, platform: str, app_core, broadcast_item: dict):
    """Диалог редактирования существующего стрима на YouTube / RUTUBE."""
    edit_win = tk.Toplevel(parent_dialog)
    edit_win.title(f"Редактирование трансляции [{broadcast_item['id']}] — {platform.upper()}")
    edit_win.geometry("460x520")
    edit_win.transient(parent_dialog)
    edit_win.grab_set()

    _setup_dialog(edit_win)

    ttk.Label(edit_win, text="Название стрима:").pack(anchor="w", padx=15, pady=(15, 2))
    title_var = tk.StringVar(value=broadcast_item.get("title", ""))
    ttk.Entry(edit_win, textvariable=title_var, width=45).pack(fill="x", padx=15, pady=2)

    ttk.Label(edit_win, text="Категория/Игра:").pack(anchor="w", padx=15, pady=(10, 2))
    game_var = tk.StringVar()

    yt_categories = {
        "Игры (Gaming)": "20",
        "Люди и Блоги (People & Blogs)": "22",
        "Развлечения (Entertainment)": "24",
        "Музыка (Music)": "10",
        "Образование (Education)": "27",
        "Наука и Технологии (Science & Tech)": "28"
    }

    if _platform_type(platform) == "youtube":
        combo_game = ttk.Combobox(edit_win, textvariable=game_var, values=list(yt_categories.keys()), state="readonly", width=42)
        combo_game.pack(fill="x", padx=15, pady=2)
        combo_game.current(0)
    else:
        combo_game = ttk.Combobox(edit_win, textvariable=game_var, values=app_core.game_service.get_favorites(), width=42)
        combo_game.pack(fill="x", padx=15, pady=2)
        game_var.set("Видеоигры")

    ttk.Label(edit_win, text="Описание:").pack(anchor="w", padx=15, pady=(10, 2))
    desc_var = tk.StringVar(value=broadcast_item.get("description", ""))
    ttk.Entry(edit_win, textvariable=desc_var, width=45).pack(fill="x", padx=15, pady=2)

    privacy_var = tk.StringVar(value="public")
    adult_var = tk.BooleanVar(value=False)

    if _platform_type(platform) == "youtube":
        ttk.Label(edit_win, text="Доступ:").pack(anchor="w", padx=15, pady=(10, 2))
        ttk.Combobox(edit_win, textvariable=privacy_var, values=["public", "unlisted", "private"], state="readonly", width=42).pack(fill="x", padx=15, pady=2)
    elif _platform_type(platform) == "rutube":
        ttk.Checkbutton(edit_win, text="Возрастное ограничение 18+", variable=adult_var).pack(anchor="w", padx=15, pady=(10, 2))

    ttk.Label(edit_win, text="Загрузить новую обложку (опционально):").pack(anchor="w", padx=15, pady=(10, 2))
    thumb_path_var = tk.StringVar()
    thumb_frame = ttk.Frame(edit_win)
    thumb_frame.pack(fill="x", padx=15, pady=2)
    ttk.Entry(thumb_frame, textvariable=thumb_path_var, width=32).pack(side="left", fill="x", expand=True)

    def choose_thumb():
        from tkinter import filedialog
        p = filedialog.askopenfilename(
            title="Выберите обложку (JPG/PNG)",
            filetypes=[("Изображения", "*.jpg *.jpeg *.png")]
        )
        if p:
            thumb_path_var.set(p)

    ttk.Button(thumb_frame, text="📁 Обзор", command=choose_thumb, width=8).pack(side="right", padx=(5, 0))

    async def do_save_edit():
        t = title_var.get().strip()
        g = game_var.get().strip()
        d = desc_var.get().strip()

        btn_save_edit.config(state="disabled")
        plugin = app_core.plugin_manager.get(platform)
        if plugin:
            if _platform_type(platform) == "youtube":
                cat_id = yt_categories.get(g, "20")
                res = await plugin.edit_stream_details(broadcast_item["id"], title=t, category_id=cat_id, description=d, privacy=privacy_var.get())
            else:
                res = await plugin.edit_stream_details(broadcast_item["id"], title=t, description=d, is_adult=adult_var.get())

            tp = thumb_path_var.get().strip()
            if tp:
                if _platform_type(platform) == "youtube":
                    # обложка — именно редактируемой трансляции, а не «текущей»
                    await plugin.upload_thumbnail(tp, broadcast_id=broadcast_item["id"])
                else:
                    await plugin.upload_thumbnail(tp)

            messagebox.showinfo("Успех", str(res), parent=edit_win)
            edit_win.destroy()
            parent_dialog.destroy()

            try:
                status = await plugin.get_status()
                status["platform"] = platform
                app_core.event_bus.emit("stream.status_checked", status)
            except Exception as ex:
                logger.debug(f"Ошибка обновления статуса: {ex!r}")

    btn_save_edit = ttk.Button(edit_win, text="💾 Сохранить изменения", command=lambda: asyncio.create_task(do_save_edit()))
    btn_save_edit.pack(pady=20, fill="x", padx=15)


def create_stream_dialog(parent_dialog, platform: str, app_core, initial_title="", initial_game=""):
    """Диалог создания нового прямого эфира."""
    create_win = tk.Toplevel(parent_dialog)
    create_win.title(f"Создание трансляции на {platform.upper()}")
    create_win.geometry("480x590")
    create_win.transient(parent_dialog)
    create_win.grab_set()

    _setup_dialog(create_win)

    top_info_bar = ttk.Frame(create_win)
    top_info_bar.pack(fill="x", padx=15, pady=(12, 0))

    lbl_copy_status = ttk.Label(top_info_bar, text="⏳ Загрузка прошлых настроек...", font=("Segoe UI", 9, "italic"))
    lbl_copy_status.pack(side="left")

    ttk.Label(create_win, text="Название нового стрима:").pack(anchor="w", padx=15, pady=(10, 2))
    title_var = tk.StringVar(value=initial_title)
    ttk.Entry(create_win, textvariable=title_var, width=45).pack(fill="x", padx=15, pady=2)

    ttk.Label(create_win, text="Категория/Игра:").pack(anchor="w", padx=15, pady=(10, 2))
    game_var = tk.StringVar()

    yt_categories = {
        "Игры (Gaming)": "20",
        "Люди и Блоги (People & Blogs)": "22",
        "Развлечения (Entertainment)": "24",
        "Музыка (Music)": "10",
        "Образование (Education)": "27",
        "Наука и Технологии (Science & Tech)": "28"
    }

    if _platform_type(platform) == "youtube":
        combo_game_yt = ttk.Combobox(create_win, textvariable=game_var, values=list(yt_categories.keys()),
                                     state="readonly", width=42)
        combo_game_yt.pack(fill="x", padx=15, pady=2)
        combo_game_yt.current(0)
    else:
        combo_game_other = ttk.Combobox(create_win, textvariable=game_var,
                                        values=app_core.game_service.get_favorites(), width=42)
        combo_game_other.pack(fill="x", padx=15, pady=2)
        game_var.set(initial_game or "Видеоигры")

    ttk.Label(create_win, text="Описание (необязательно):").pack(anchor="w", padx=15, pady=(10, 2))
    desc_var = tk.StringVar(value="Запланированная трансляция создана через StreamTail")
    ttk.Entry(create_win, textvariable=desc_var, width=45).pack(fill="x", padx=15, pady=2)

    ttk.Label(create_win, text="Превью/Обложка (необязательно):").pack(anchor="w", padx=15, pady=(10, 2))
    thumb_path_var = tk.StringVar()
    thumb_frame = ttk.Frame(create_win)
    thumb_frame.pack(fill="x", padx=15, pady=2)

    ttk.Entry(thumb_frame, textvariable=thumb_path_var, width=32).pack(side="left", fill="x", expand=True)

    def choose_thumb():
        from tkinter import filedialog
        p = filedialog.askopenfilename(
            title="Выберите обложку (JPG/PNG)",
            filetypes=[("Изображения", "*.jpg *.jpeg *.png")]
        )
        if p:
            thumb_path_var.set(p)

    ttk.Button(thumb_frame, text="📁 Обзор", command=choose_thumb, width=8).pack(side="right", padx=(5, 0))

    stream_id_var = tk.StringVar()
    latency_var = tk.StringVar(value="ultraLow")
    shorts_var = tk.BooleanVar(value=False)
    adult_var = tk.BooleanVar(value=False)
    streams_list = []

    if _platform_type(platform) == "youtube":
        ttk.Label(create_win, text="Ключ потока (liveStream):").pack(anchor="w", padx=15, pady=(10, 2))
        combo_stream = ttk.Combobox(create_win, textvariable=stream_id_var, state="readonly", width=42)
        combo_stream.pack(fill="x", padx=15, pady=2)
        combo_stream.set("⏳ Загрузка потоков...")

        async def load_streams():
            nonlocal streams_list
            plugin = app_core.plugin_manager.get(platform)
            if plugin:
                streams_list = await plugin.get_live_streams()
                try:
                    if not combo_stream.winfo_exists():
                        return
                    if streams_list:
                        # Do NOT display stream keys in the UI for privacy/security
                        combo_stream['values'] = [s.get('title', 'Без названия') for s in streams_list]
                        try:
                            combo_stream.current(0)
                        except tk.TclError:
                            pass
                    else:
                        try:
                            combo_stream.set("Потоки не найдены (создадим новый)")
                        except tk.TclError:
                            pass
                except tk.TclError:
                    return

        asyncio.create_task(load_streams())

        ttk.Label(create_win, text="Задержка трансляции:").pack(anchor="w", padx=15, pady=(10, 2))
        latency_combo = ttk.Combobox(create_win, textvariable=latency_var, values=["ultraLow", "low", "normal"],
                                     state="readonly", width=42)
        latency_combo.pack(fill="x", padx=15, pady=2)
        latency_combo.current(0)

        ttk.Checkbutton(create_win, text="Включить двойной стрим (Шортс формат)", variable=shorts_var).pack(
            anchor="w", padx=15, pady=(12, 2))
    elif _platform_type(platform) == "rutube":
        ttk.Checkbutton(create_win, text="Возрастное ограничение 18+", variable=adult_var).pack(
            anchor="w", padx=15, pady=(12, 2))

    async def copy_last_stream_settings():
        plugin = app_core.plugin_manager.get(platform)
        if plugin and hasattr(plugin, "get_last_stream_settings"):
            last_cfg = await plugin.get_last_stream_settings()
            try:
                if not create_win.winfo_exists():
                    return
                if last_cfg.get("found"):
                    if last_cfg.get("title"):
                        title_var.set(last_cfg["title"])
                    if last_cfg.get("description"):
                        desc_var.set(last_cfg["description"])

                    if _platform_type(platform) == "youtube":
                        cat_id = str(last_cfg.get("category_id", "20"))
                        for k, v in yt_categories.items():
                            if v == cat_id:
                                game_var.set(k)
                                break
                        if last_cfg.get("latency"):
                            latency_var.set(last_cfg["latency"])
                    elif _platform_type(platform) == "rutube":
                        adult_var.set(last_cfg.get("is_adult", False))

                    try:
                        if lbl_copy_status.winfo_exists():
                            lbl_copy_status.config(text="✅ Прошлый сеттинг успешно скопирован!")
                    except tk.TclError:
                        pass
                else:
                    try:
                        if lbl_copy_status.winfo_exists():
                            lbl_copy_status.config(text="ℹ️ Прошлые трансляции не найдены")
                    except tk.TclError:
                        pass
            except tk.TclError:
                return

    btn_copy = ttk.Button(top_info_bar, text="📋 Скопировать прошлый стрим", command=lambda: asyncio.create_task(copy_last_stream_settings()))
    btn_copy.pack(side="right")

    asyncio.create_task(copy_last_stream_settings())

    async def do_create():
        t = title_var.get().strip()
        g = game_var.get().strip()
        d = desc_var.get().strip()

        if not t:
            messagebox.showwarning("Внимание", "Название не может быть пустым!", parent=create_win)
            return

        btn_submit.config(state="disabled")
        plugin = app_core.plugin_manager.get(platform)
        if plugin:
            selected_stream_id = None
            if _platform_type(platform) == "youtube":
                g = yt_categories.get(g, "20")
                sel_idx = combo_stream.current()
                if sel_idx >= 0 and sel_idx < len(streams_list):
                    selected_stream_id = streams_list[sel_idx]["id"]

            if _platform_type(platform) == "youtube":
                res = await plugin.create_stream(
                    title=t,
                    game=g,
                    description=d,
                    stream_id=selected_stream_id,
                    latency=latency_var.get(),
                    is_shorts=shorts_var.get()
                )
            else:
                res = await plugin.create_stream(title=t, game=g, description=d, is_adult=adult_var.get())

            if res.get("success"):
                if _platform_type(platform) == "youtube":
                    plugin.select_broadcast(res["broadcast_id"])
                    _save_instance_broadcast_id(app_core, platform, res["broadcast_id"])
                elif _platform_type(platform) == "rutube":
                    _save_instance_broadcast_id(app_core, platform, res["broadcast_id"])

                tp = thumb_path_var.get().strip()
                if tp:
                    await plugin.upload_thumbnail(tp)

                msg = f"Трансляция успешно создана!\n\nID: {res['broadcast_id']}"
                if res.get("perm_key"):
                    msg += f"\n\nКлюч потока (Stream Key):\n{res['perm_key']}"

                messagebox.showinfo("Успех", msg, parent=parent_dialog)

                create_win.destroy()
                parent_dialog.destroy()

                try:
                    status = await plugin.get_status()
                    status["platform"] = platform
                    app_core.event_bus.emit("stream.status_checked", status)
                except Exception as ex:
                    logger.debug(f"Ошибка обновления статуса: {ex!r}")
                return
            else:
                messagebox.showerror("Ошибка", res.get("error", "Неизвестная ошибка"), parent=create_win)

        try:
            if create_win.winfo_exists():
                btn_submit.config(state="normal")
        except Exception:
            pass

    btn_submit = ttk.Button(create_win, text="🚀 Создать трансляцию",
                            command=lambda: asyncio.create_task(do_create()))
    btn_submit.pack(pady=20, fill="x", padx=15)
