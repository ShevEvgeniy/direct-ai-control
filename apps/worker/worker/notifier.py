import requests
from .settings import settings


def send_telegram(message: str) -> None:
    if not settings.telegram_bot_token:
        print(f"[telegram:dry-run] {message}")
        return

    if not settings.telegram_chat_id:
        print("[telegram:error] TELEGRAM_CHAT_ID is missing")
        return

    url = f"https://api.telegram.org/bot{settings.telegram_bot_token}/sendMessage"
    payload = {"chat_id": settings.telegram_chat_id, "text": message}
    try:
        requests.post(url, json=payload, timeout=10)
    except Exception as exc:
        print(f"[telegram:error] {exc}")
