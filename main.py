import argparse
import asyncio
import sys

from app.core.app import StreamTailApp
from app.utils.logger import logger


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
        if not web_server.server_instance.started:
            raise RuntimeError("Веб-сервер завершился до завершения запуска.")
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


def _reset_access_tokens() -> None:
    import secrets

    from app.utils.config import load_config, save_config

    config = load_config()
    app_config = config.setdefault("app", {})
    app_config["overlay_token"] = secrets.token_urlsafe(32)
    app_config["admin_token"] = secrets.token_urlsafe(32)
    save_config(config)
    print("Ключ оверлея:", app_config["overlay_token"])
    print("Администраторский ключ:", app_config["admin_token"])


def main() -> None:
    parser = argparse.ArgumentParser(description="StreamTail — управление трансляциями и чатами.")
    run_mode = parser.add_mutually_exclusive_group()
    run_mode.add_argument(
        "--desktop",
        "-d",
        action="store_true",
        help="LEGACY: запустить устаревающий настольный интерфейс Tkinter (скоро удален).",
    )
    run_mode.add_argument(
        "--reset-access-tokens",
        action="store_true",
        help="Перегенерировать ключи доступа и завершить работу.",
    )
    args = parser.parse_args()
    if args.reset_access_tokens:
        _reset_access_tokens()
        return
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
