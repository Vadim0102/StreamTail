from PIL import Image, ImageDraw, ImageTk
from app.utils.logger import logger

_badge_icons_cache = {}


def get_badge_icon_photo(badge_name: str) -> ImageTk.PhotoImage | None:
    """Возвращает кэшированную 14x14 иконку роли (owner, moderator, subscriber)."""
    if badge_name in _badge_icons_cache:
        return _badge_icons_cache[badge_name]

    try:
        img = Image.new("RGBA", (14, 14), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)

        if badge_name == "owner":
            # Crown

            draw.polygon([
                (1, 11),
                (2, 4),
                (5, 7),
                (7, 2),
                (9, 7),
                (12, 4),
                (13, 11)
            ], fill="#FFD54A")

            draw.rectangle([1, 10, 13, 12], fill="#E6A700")

            # Jewel
            draw.ellipse([6, 8, 8, 10], fill="#FF5A5A")


        elif badge_name == "moderator":
            # Shield

            draw.polygon([
                (7, 1),
                (11, 3),
                (11, 8),
                (7, 12),
                (3, 8),
                (3, 3)

            ], fill="#2ECC71")

            draw.polygon([
                (7, 3),
                (9, 5),
                (7, 9),
                (5, 7)
            ], fill="#FFFFFF")


        elif badge_name == "subscriber":
            # Star

            draw.polygon([
                (7, 1),
                (8, 5),
                (12, 5),
                (9, 7),
                (10, 11),
                (7, 9),
                (4, 11),
                (5, 7),
                (2, 5),
                (6, 5)
            ], fill="#F5B041")

        else:
            return None

        photo = ImageTk.PhotoImage(img)
        _badge_icons_cache[badge_name] = photo
        return photo
    except Exception as e:
        logger.debug(f"IconManager: ошибка генерации бейджа {badge_name}: {e!r}")
        return None
