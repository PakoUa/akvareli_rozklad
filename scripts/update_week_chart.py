"""Тижнева діаграма «Світло за тиждень» у Telegram-каналі.

Раз на тиждень (перший запуск після 01:30 понеділка за Києвом, NEW_WEEK_AT) публікує нове повідомлення з картинкою
поточного тижня БЕЗ ЗВУКУ і закріплює його, а решту запусків (кожні 15 хв) редагує це ж повідомлення, щоб картинка
була актуальною. До 01:30 понеділка ще редагується повідомлення завершеного тижня.
Коли починається новий тиждень, попереднє повідомлення востаннє оновлюється готовою картинкою завершеного
тижня і відкріплюється.

Боту потрібні права: публікація, редагування, закріплення повідомлень (і, за бажанням, видалення: щоб
прибрати службовий рядок «закріплено…»).

Картинка — скріншот сторінки /week воркера (headless Chromium). Стан (тиждень і message_id) лежить у
state/week_chart.json: його комітить workflow.

Змінні середовища:
  BOT_TOKEN, CHANNEL_ID   токен бота і канал (секрети)
  WORKER_URL              адреса воркера (за замовчуванням akvasvitlo-warn.pakoua.workers.dev)
  TELEGRAM_API            лише для тестів (за замовчуванням https://api.telegram.org)
  NEW_WEEK_AT             о котрій годині в понеділок за Києвом починається новий тиждень (HH:MM, за замовчуванням 01:30)
  NOW                     лише для тестів: київський час YYYY-MM-DDTHH:MM замість поточного
  TODAY                   лише для тестів: дата YYYY-MM-DD замість поточної (тоді час — 12:00)
"""
import datetime as dt
import json
import os
import sys
import time
from pathlib import Path
from zoneinfo import ZoneInfo

import requests
from playwright.sync_api import sync_playwright

DEFAULT_URL = "https://akvasvitlo-warn.pakoua.workers.dev"
MONTHS = ["січня", "лютого", "березня", "квітня", "травня", "червня",
          "липня", "серпня", "вересня", "жовтня", "листопада", "грудня"]
STATE = Path("state/week_chart.json")

BASE = (os.environ.get("WORKER_URL") or DEFAULT_URL).rstrip("/")
API = (os.environ.get("TELEGRAM_API") or "https://api.telegram.org").rstrip("/")
TOKEN = os.environ["BOT_TOKEN"]
CHAT = os.environ["CHANNEL_ID"]
NEW_WEEK_AT = os.environ.get("NEW_WEEK_AT") or "01:30"  # коли в понеділок публікуємо нове повідомлення (Київ)
CITY_TOKEN = os.environ.get("CITY_TOKEN", "")  # секрет для POST /city-push на воркері (дані міста для діаграми)


def week_day(now: dt.datetime) -> dt.date:
    """Дата, за якою визначаємо тиждень: з понеділка 00:00 до NEW_WEEK_AT ще діє попередній тиждень."""
    h, m = (int(x) for x in NEW_WEEK_AT.split(":"))
    return (now - dt.timedelta(hours=h, minutes=m)).date()


def monday_of(d: dt.date) -> dt.date:
    return d - dt.timedelta(days=d.weekday())


def span(start: dt.date) -> str:
    end = start + dt.timedelta(days=6)
    if start.month == end.month:
        return f"{start.day}–{end.day} {MONTHS[end.month - 1]}"
    return f"{start.day} {MONTHS[start.month - 1]} – {end.day} {MONTHS[end.month - 1]}"


def caption(start: dt.date, live: bool = True) -> str:
    text = f"📊 Світло за тиждень · {span(start)}"
    if live:  # для завершеного тижня цього рядка немає: повідомлення вже не оновлюється
        text += "\nЦе повідомлення автоматично оновлюється системою кожні 15 хвилин."
    return text


def render(browser, week: dt.date, path: str) -> bool:
    """Зберігає скріншот сторінки /week за тиждень week. False — даних немає."""
    page = browser.new_page(viewport={"width": 900, "height": 800}, device_scale_factor=2,
                            locale="uk-UA", timezone_id="Europe/Kyiv")
    try:
        page.goto(f"{BASE}/week?week={week.isoformat()}", wait_until="networkidle")
        page.wait_for_selector(".cards", timeout=30000)
        if "Даних за цей тиждень немає" in page.locator(".foot").inner_text():
            return False
        page.add_style_tag(content=".nav{display:none}")  # кнопки навігації на картинці зайві
        page.locator("#app").screenshot(path=path)
        return True
    finally:
        page.close()


def tg(method: str, data: dict, png: str) -> dict:
    with open(png, "rb") as f:
        r = requests.post(f"{API}/bot{TOKEN}/{method}", data=data, files={"photo": f}, timeout=60)
    try:
        return r.json()
    except ValueError:
        return {"ok": False, "description": f"HTTP {r.status_code}"}


def call(method: str, payload: dict) -> dict:
    try:
        return requests.post(f"{API}/bot{TOKEN}/{method}", json=payload, timeout=30).json()
    except Exception as e:  # мережа / не JSON
        return {"ok": False, "description": str(e)}


def same_chat(chat: dict) -> bool:
    if CHAT.startswith("@"):
        return (chat.get("username") or "").lower() == CHAT[1:].lower()
    return str(chat.get("id")) == CHAT


def remove_pin_notice(pinned_id: int) -> None:
    """Прибирає службове повідомлення «закріплено…» (потрібне право «Видалення повідомлень»). Помилки не критичні."""
    for _ in range(4):
        time.sleep(1.5)
        r = call("getUpdates", {"offset": -30, "limit": 30, "timeout": 0, "allowed_updates": ["channel_post", "message"]})
        if not r.get("ok"):
            print("getUpdates:", r.get("description"))
            return
        for u in r.get("result") or []:
            m = u.get("channel_post") or u.get("message") or {}
            if (m.get("pinned_message") or {}).get("message_id") == pinned_id and same_chat(m.get("chat") or {}):
                d = call("deleteMessage", {"chat_id": CHAT, "message_id": m["message_id"]})
                if not d.get("ok"):
                    print("deleteMessage (службове):", d.get("description"))
                return
    print("службове повідомлення про закріплення не знайдено")


def pin(message_id: int) -> bool:
    r = call("pinChatMessage", {"chat_id": CHAT, "message_id": message_id, "disable_notification": True})
    if r.get("ok"):
        remove_pin_notice(message_id)
        return True
    print("pinChatMessage:", r.get("description"))
    return False


def unpin(message_id: int) -> None:
    r = call("unpinChatMessage", {"chat_id": CHAT, "message_id": message_id})
    d = r.get("description") or ""
    if not r.get("ok") and "not found" not in d and "not pinned" not in d:
        print("unpinChatMessage:", d)


def send_new(png: str, week: dt.date) -> dict:
    res = tg("sendPhoto", {"chat_id": CHAT, "caption": caption(week), "disable_notification": "true"}, png)  # без звуку
    if not res.get("ok"):
        raise RuntimeError(f"sendPhoto: {res.get('description')}")
    message_id = res["result"]["message_id"]
    return {"week": week.isoformat(), "message_id": message_id, "pinned": pin(message_id)}  # одразу закріплюємо


def edit(message_id: int, png: str, week: dt.date, live: bool = True) -> str:
    """'ok' | 'gone' (повідомлення немає) ; інші помилки — виняток."""
    media = {"type": "photo", "media": "attach://photo", "caption": caption(week, live)}
    res = tg("editMessageMedia", {"chat_id": CHAT, "message_id": message_id, "media": json.dumps(media)}, png)
    if res.get("ok"):
        return "ok"
    desc = res.get("description") or ""
    if "message is not modified" in desc:
        return "ok"
    if "message to edit not found" in desc or "MESSAGE_ID_INVALID" in desc:
        return "gone"
    raise RuntimeError(f"editMessageMedia: {desc}")


def city_step(browser) -> None:
    """Бере свіжі дані міста зі Світломапи й надсилає воркеру ДО знімка діаграми. Збій не заважає діаграмі."""
    if not CITY_TOKEN:
        print("CITY_TOKEN не задано: дані міста не надсилаю")
        return
    try:
        import city_stats
        payload = city_stats.collect(browser)
        print("дані міста надіслано воркеру:", city_stats.push(payload, BASE, CITY_TOKEN))
    except Exception as e:
        print("Дані міста не оновлено:", e)


def load_state() -> dict:
    try:
        return json.loads(STATE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_state(state: dict) -> None:
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def main() -> int:
    if os.environ.get("NOW"):
        now = dt.datetime.fromisoformat(os.environ["NOW"])
    elif os.environ.get("TODAY"):
        now = dt.datetime.combine(dt.date.fromisoformat(os.environ["TODAY"]), dt.time(12, 0))
    else:
        now = dt.datetime.now(ZoneInfo("Europe/Kyiv")).replace(tzinfo=None)
    cur = monday_of(week_day(now))
    state = load_state()
    old_id = None  # повідомлення минулого тижня: відкріпимо, коли опублікуємо нове

    with sync_playwright() as p:
        browser = p.chromium.launch()
        try:
            city_step(browser)  # свіжі дані міста — перед знімком діаграми

            # новий тиждень: востаннє оновлюємо повідомлення минулого тижня готовою картинкою
            if state.get("message_id") and state.get("week") and state["week"] != cur.isoformat():
                old = dt.date.fromisoformat(state["week"])
                if render(browser, old, "old.png"):
                    print("минулий тиждень:", edit(state["message_id"], "old.png", old, live=False))
                old_id = state["message_id"]
                state = {}

            if not render(browser, cur, "week.png"):
                print("Даних за поточний тиждень поки немає")
                save_state(state)
                return 0

            if state.get("message_id") and state.get("week") == cur.isoformat():
                result = edit(state["message_id"], "week.png", cur)
                print("оновлено:", result)
                if result == "gone":  # повідомлення видалили вручну: публікуємо заново
                    state = send_new("week.png", cur)
                    print("опубліковано заново, id", state["message_id"])
                elif not state.get("pinned"):  # старий стан без закріплення або закріпити не вдалося раніше
                    state["pinned"] = pin(state["message_id"])
            else:
                state = send_new("week.png", cur)
                print("опубліковано, id", state["message_id"], "закріплено" if state["pinned"] else "НЕ закріплено")
                if old_id:
                    unpin(old_id)
        finally:
            browser.close()

    save_state(state)
    return 0


if __name__ == "__main__":
    sys.exit(main())
