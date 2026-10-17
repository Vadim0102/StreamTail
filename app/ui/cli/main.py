import os

import typer
import httpx
import json

app = typer.Typer()
API_URL = "http://127.0.0.1:8000/api"

# Если в настройках включён overlay_token, API требует ключ: --token или переменная STREAMTAIL_TOKEN
TOKEN_OPTION = typer.Option(None, "--token", envvar="STREAMTAIL_TOKEN", help="Ключ доступа StreamTail (overlay_token)")


def _headers(token: str | None) -> dict:
    return {"X-Api-Token": token} if token else {}


def _fail(resp: httpx.Response) -> None:
    try:
        detail = resp.json().get("detail", resp.text)
    except Exception:
        detail = resp.text
    if resp.status_code == 401:
        detail = f"{detail} (укажите ключ через --token или STREAMTAIL_TOKEN)"
    typer.secho(f"❌ Ошибка HTTP {resp.status_code}: {detail}", fg=typer.colors.RED)
    raise typer.Exit(code=1)


@app.command()
def update(title: str = typer.Option(None, "--title", "-t", help="Новое название стрима"),
           game: str = typer.Option(None, "--game", "-g", help="Новая категория"),
           platform: str = typer.Option(None, "--platform", "-p", help="Конкретная платформа"),
           token: str = TOKEN_OPTION):
    """Обновить информацию о стриме."""
    try:
        resp = httpx.post(f"{API_URL}/update", json={"title": title, "game": game, "platform": platform},
                          headers=_headers(token))
        if resp.status_code != 200:
            _fail(resp)
        typer.secho("✅ Успех:", fg=typer.colors.GREEN)
        typer.echo(json.dumps(resp.json(), indent=2, ensure_ascii=False))
    except httpx.ConnectError:
        typer.secho("❌ Ошибка: StreamTail не запущен (API недоступен).", fg=typer.colors.RED)


@app.command()
def status(token: str = TOKEN_OPTION):
    """Получить статус платформ."""
    try:
        resp = httpx.get(f"{API_URL}/status", headers=_headers(token))
        if resp.status_code != 200:
            _fail(resp)
        data = resp.json()
        for plat, info in data.items():
            status_txt = "В ЭФИРЕ 🟢" if info.get('is_live') else "ОФФЛАЙН 🔴"
            typer.secho(f"\n{plat.upper()} — {status_txt}", fg=typer.colors.CYAN, bold=True)
            typer.echo(f"  Название: {info.get('title', '')}")
            typer.echo(f"  Категория: {info.get('game', '')}")
            typer.echo(f"  Зрители: {info.get('viewers', 0)}")
    except httpx.ConnectError:
        typer.secho("❌ Ошибка: StreamTail не запущен.", fg=typer.colors.RED)

if __name__ == "__main__":
    app()
