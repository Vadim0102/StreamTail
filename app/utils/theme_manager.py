from tkinter import ttk
from app.utils import db

# Две основные, пиксельно-выверенные темы оформления с поддержкой контрастных текстов
THEMES = {
    "Темная (Catppuccin)": {
        "bg": "#1c1c1c",
        "fg": "#f9f9f9",
        "field_bg": "#2d2d2d",
        "select_bg": "#414141",
        "text_sec": "#89b4fa",
        "text_green": "#a6e3a1",  # Мягкий зеленый для темного фона
        "text_red": "#f38ba8",  # Мягкий красный для темного фона
        "text_blue": "#89b4fa"  # Мягкий синий для темного фона
    },
    "Светлая (Sun Valley)": {
        "bg": "#fafafa",
        "fg": "#1c1c1c",
        "field_bg": "#ffffff",
        "select_bg": "#e5e5e5",
        "text_sec": "#005fb8",
        "text_green": "#1a7f37",  # Глубокий лесной зеленый (высокий контраст на белом)
        "text_red": "#cf222e",  # Насыщенный темно-красный (высокий контраст на белом)
        "text_blue": "#0969da"  # Темно-синий королевский (высокий контраст на белом)
    }
}


def get_current_theme_name() -> str:
    val = db.get_setting("theme_name", "Темная (Catppuccin)")
    if val is None or val not in THEMES:
        return "Темная (Catppuccin)"
    return val


def get_theme_colors() -> dict:
    name = get_current_theme_name()
    return THEMES[name]


def apply_theme(root) -> dict:
    """Применяет тему через нативную конфигурацию ttk.Style на базе темы 'clam'.

    Раньше здесь использовался sv_ttk (Sun Valley) — он рисует виджеты через
    PNG-спрайты под капотом, что на некоторых сочетаниях версий Python/Tcl-Tk
    (в частности, на свежих сборках) делает перерисовку виджетов при каждом
    взаимодействии (клик, переключение вкладки) ощутимо тяжёлой — вплоть до
    секунды и больше на кадр. 'clam' — встроенная, полностью нативная тема без
    внешних ассетов, поэтому такой стоимости не создаёт.
    """
    colors = get_theme_colors()

    root.configure(background=colors["bg"])

    style = ttk.Style()
    style.theme_use("clam")

    # Базовые стили для всех ttk-виджетов сразу (наследуется, если не переопределено ниже)
    style.configure(
        ".",
        background=colors["bg"],
        foreground=colors["fg"],
        fieldbackground=colors["field_bg"],
        bordercolor=colors["select_bg"],
        lightcolor=colors["field_bg"],
        darkcolor=colors["field_bg"],
        troughcolor=colors["bg"],
    )

    style.configure("TFrame", background=colors["bg"])
    style.configure("TLabel", background=colors["bg"], foreground=colors["fg"])
    style.configure("TLabelframe", background=colors["bg"], foreground=colors["fg"])
    style.configure("TLabelframe.Label", background=colors["bg"], foreground=colors["fg"])

    style.configure("TNotebook", background=colors["bg"], borderwidth=0)
    style.configure(
        "TNotebook.Tab",
        background=colors["field_bg"],
        foreground=colors["fg"],
        padding=(12, 6),
        borderwidth=0,
    )
    style.map(
        "TNotebook.Tab",
        background=[("selected", colors["select_bg"])],
        foreground=[("selected", colors["fg"])],
    )

    style.configure(
        "TButton",
        background=colors["field_bg"],
        foreground=colors["fg"],
        borderwidth=1,
        focuscolor=colors["select_bg"],
    )
    # Ensure button text color remains readable in all states (clam can override foreground in some states)
    style.map(
        "TButton",
        background=[("active", colors["select_bg"]), ("disabled", colors["bg"])],
        foreground=[("active", colors["fg"]), ("!active", colors["fg"]), ("disabled", colors["bg"])],
    )

    style.configure(
        "TEntry",
        fieldbackground=colors["field_bg"],
        foreground=colors["fg"],
        insertcolor=colors["fg"],
        bordercolor=colors["select_bg"],
    )
    style.map("TEntry", fieldbackground=[("disabled", colors["bg"])])

    style.configure(
        "TCombobox",
        fieldbackground=colors["field_bg"],
        background=colors["field_bg"],
        foreground=colors["fg"],
        arrowcolor=colors["fg"],
        bordercolor=colors["select_bg"],
    )
    style.map(
        "TCombobox",
        fieldbackground=[("readonly", colors["field_bg"]), ("disabled", colors["bg"])],
        foreground=[("readonly", colors["fg"])],
    )

    style.configure("TCheckbutton", background=colors["bg"], foreground=colors["fg"])
    style.map("TCheckbutton", background=[("active", colors["bg"])])

    style.configure(
        "TScrollbar",
        background=colors["field_bg"],
        troughcolor=colors["bg"],
        arrowcolor=colors["fg"],
        bordercolor=colors["bg"],
    )
    style.map("TScrollbar", background=[("active", colors["select_bg"])])

    return colors
