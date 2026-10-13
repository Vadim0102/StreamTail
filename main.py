import argparse
import asyncio
import sys
import time

from app.core.app import StreamTailApp
from app.utils.logger import logger


WEB_URL = "http://127.0.0.1:8000"


def _configure_event_loop_policy() -> None:
    if sys.platform == "win32" and sys.version_info < (3, 12):
        try:
            asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
        except (AttributeError, RuntimeError):
            logger.debug("Не удалось установить WindowsSelectorEventLoopPolicy.")


async def _run_web() -> None:
    app = StreamTailApp()
    try:
        await app.start_background(start_web=True)
        from app.ui.web import server as web_server

        if not web_server.server_instance or not web_server.server_task:
            raise RuntimeError("Веб-сервер не создал задачу запуска.")

        deadline = time.monotonic() + 30
        while not web_server.server_instance.started:
            if web_server.server_task.done():
                await web_server.server_task
                raise RuntimeError("Веб-сервер завершился до завершения запуска.")
            if time.monotonic() >= deadline:
                raise TimeoutError("Веб-сервер не запустился за отведенное время.")
            await asyncio.sleep(0.05)

        logger.info(f"Веб-интерфейс StreamTail доступен по адресу {WEB_URL}")
        # webbrowser.open(WEB_URL)
        await web_server.server_task
    finally:
        await app.shutdown_async()


def _install_tkinter_cleanup_guards() -> None:
    import tkinter as tk

    original_variable_del = tk.Variable.__del__

    def safe_variable_del(self):
        try:
            original_variable_del(self)
        except Exception:
            pass

    tk.Variable.__del__ = safe_variable_del

    original_photoimage_del = tk.PhotoImage.__del__

    def safe_photoimage_del(self):
        try:
            original_photoimage_del(self)
        except Exception:
            pass

    tk.PhotoImage.__del__ = safe_photoimage_del


def _run_desktop() -> None:
    _install_tkinter_cleanup_guards()
    from async_tkinter_loop import async_mainloop
    from app.ui.desktop.main_window import StreamTailGUI

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    app = StreamTailApp()
    try:
        gui = StreamTailGUI(app)
        app.gui = gui
        loop.create_task(app.start_background(start_web=False))
        async_mainloop(gui.root, event_loop=loop)
    except KeyboardInterrupt:
        logger.warning("Приложение завершено пользователем (Ctrl+C).")
    except Exception as error:
        logger.exception(f"Критическая ошибка desktop-режима: {error}")
    finally:
        if not loop.is_closed():
            try:
                loop.run_until_complete(app.shutdown_async())
            finally:
                loop.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="StreamTail — управление трансляциями и чатами.")
    parser.add_argument(
        "--desktop",
        "-d",
        action="store_true",
        help="Запустить настольный интерфейс Tkinter вместо веб-интерфейса.",
    )
    args = parser.parse_args()
    logger.info("Запуск StreamTail в desktop-режиме..." if args.desktop else "Запуск StreamTail в web-режиме...")
    _configure_event_loop_policy()

    if args.desktop:
        _run_desktop()
        return

    try:
        asyncio.run(_run_web())
    except KeyboardInterrupt:
        logger.warning("Приложение завершено пользователем (Ctrl+C).")


if __name__ == "__main__":
    main()
