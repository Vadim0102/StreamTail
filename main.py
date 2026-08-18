import sys
import asyncio
import tkinter as tk

# Защита от бага сборщика мусора Tkinter (Variable/PhotoImage.__del__) в Python 3.12-3.14
try:
    _orig_var_del = tk.Variable.__del__
    def _safe_var_del(self):
        try:
            _orig_var_del(self)
        except (RuntimeError, Exception):
            pass
    tk.Variable.__del__ = _safe_var_del
except Exception:
    pass

try:
    _orig_photo_del = tk.PhotoImage.__del__
    def _safe_photo_del(self):
        try:
            _orig_photo_del(self)
        except (RuntimeError, Exception):
            pass
    tk.PhotoImage.__del__ = _safe_photo_del
except Exception:
    pass

from app.core.app import StreamTailApp
from app.utils.logger import logger
from async_tkinter_loop import async_mainloop


def main():
    logger.info("Запуск StreamTail...")

    if sys.platform == "win32" and sys.version_info < (3, 12):
        try:
            asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
        except Exception:
            pass

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

    app = StreamTailApp()

    # Планируем фоновую задачу загрузки плагинов
    loop.create_task(app.start_background())

    try:
        async_mainloop(app.gui.root, event_loop=loop)
    except KeyboardInterrupt:
        logger.warning("Приложение завершено пользователем (Ctrl+C).")
    except Exception as e:
        logger.exception(f"Критическая ошибка: {e}")
    finally:
        app.shutdown()


if __name__ == "__main__":
    main()
