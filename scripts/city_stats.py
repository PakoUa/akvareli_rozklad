"""Дані міста зі Світломапи (power.area.pp.ua) для кругової діаграми й графіка за добу.

Автор Світломапи дозволив використовувати дані свого сайту. Публічного API там немає, тому скрипт відкриває сторінку в
headless-браузері (як звичайний відвідувач) і робить із неї ті самі два запити аналітики, що й сам сайт для вибраного міста:
  1) за останні ~15 хв — стан кожної адреси «зараз» (світло є / немає / невідомо) і її група;
  2) за останню добу — погодинний тренд для графіка.
Воркеру надсилається лише невелике зведення (десятки чисел); викликається з update_week_chart.py перед знімком діаграми,
тому місто й решта діаграми завжди однаково свіжі.

Змінні: CITY_NAME (за замовчуванням «Вишневе»), CITY_SRC (лише для тестів).
"""
import json
import os
import re
from statistics import median

import requests

SRC = (os.environ.get("CITY_SRC") or "https://power.area.pp.ua").rstrip("/")
CITY = os.environ.get("CITY_NAME") or "Вишневе"
NOW_WINDOWS_MIN = (15, 30, 60)  # якщо адреси довго не звітували, розширюємо вікно «зараз»
SERIES_HOURS = 24

_JS = """async ([url, body]) => {
  const r = await fetch(url, body ? {method: 'POST', headers: {'Content-Type': 'application/json'}, body} : {});
  return {status: r.status, text: await r.text()};
}"""


def api(page, path, body=None):
    res = page.evaluate(_JS, [SRC + path, json.dumps(body) if body is not None else None])
    if res["status"] != 200:
        raise RuntimeError(f"{path.split('?')[0]}: HTTP {res['status']} {res['text'][:120]}")
    return json.loads(res["text"])


def analytics(page, start, end):
    return api(page, "/api/channels/analytics?source=both", {
        "startMs": start, "endMs": end, "allowedIds": None, "useRecent": False, "recentHours": 144, "allAvailable": False, "city": CITY})


def classify(rows):
    """Стан кожної адреси за вікном: більшість хвилин зі світлом → «є», без світла → «немає», немає даних → «невідомо»."""
    n = len(rows.get("ids") or [])
    groups_col = rows.get("groups") or [None] * n
    on = off = unk = 0
    groups = {}
    for i in range(n):
        o, f = rows["onMin"][i], rows["offMin"][i]
        if o + f <= 0:
            unk += 1
            continue
        state = "on" if o >= f else "off"
        on, off = on + (state == "on"), off + (state == "off")
        g = groups_col[i]
        if isinstance(g, str) and re.fullmatch(r"\d{1,2}\.\d{1,2}", g):
            d = groups.setdefault(g, {"g": g, "on": 0, "off": 0})
            d[state] += 1
    order = sorted(groups.values(), key=lambda d: [int(x) for x in d["g"].split(".")])
    return on, off, unk, order


def group_pct(rows):
    """Частка часу зі світлом за період для кожної групи (серед хвилин із відомим станом)."""
    n = len(rows.get("ids") or [])
    col = rows.get("groups") or [None] * n
    acc = {}
    for i in range(n):
        g = col[i]
        if isinstance(g, str) and re.fullmatch(r"\d{1,2}\.\d{1,2}", g):
            a = acc.setdefault(g, [0, 0])
            a[0] += rows["onMin"][i]
            a[1] += rows["offMin"][i]
    return {g: round(100 * o / (o + f), 1) for g, (o, f) in acc.items() if o + f > 0}


def series_from_trend(trend, end):
    """Погодинні (або дрібніші) точки: [час центру інтервалу, % адрес зі світлом серед тих, що мають дані]."""
    if not trend or not trend.get("starts"):
        return []
    starts, on, off = trend["starts"], trend.get("onMs") or [], trend.get("offMs") or []
    if len(starts) < 6 or len(on) != len(starts) or len(off) != len(starts):
        return []
    step = median(b - a for a, b in zip(starts, starts[1:]))
    if not 300_000 <= step <= 4_200_000:  # лише від 5 хв до ~1 год (не добові точки)
        return []
    out = []
    for s, o, f in zip(starts, on, off):
        if o + f > 0:
            out.append([min(end, int(s + step // 2)), round(100 * o / (o + f), 1)])
    return out


def collect(browser):
    ctx = browser.new_context(locale="uk-UA", timezone_id="Europe/Kyiv")
    page = ctx.new_page()
    try:
        page.goto(SRC + "/api/channels/latest-ts?source=both", wait_until="domcontentloaded", timeout=60000)
        end = int(api(page, "/api/channels/latest-ts?source=both")["tsMs"])
        now = None
        for minutes in NOW_WINDOWS_MIN:
            now = analytics(page, end - minutes * 60_000, end)
            rows = now.get("rows") or {}
            on, off, unk, groups = classify(rows) if rows.get("ids") else (0, 0, 0, [])
            if on + off >= max(1, (on + off + unk) // 2):  # відомий стан має більшість адрес
                break
        day = analytics(page, end - SERIES_HOURS * 3_600_000, end)
    finally:
        ctx.close()
    if on + off + unk == 0:
        raise RuntimeError(f"для «{CITY}» немає адрес у відповіді")
    series = series_from_trend(day.get("trend"), end)
    pcts = group_pct(day.get("rows") or {})
    for g in groups:
        if g["g"] in pcts:
            g["pct"] = pcts[g["g"]]
    avail = day.get("availPct")
    payload = {"name": CITY, "t": end, "on": on, "off": off, "unk": unk, "groups": groups, "series": series,
               "avail24": round(avail, 1) if isinstance(avail, (int, float)) else None}
    tr = day.get("trend") or {}
    print(f"місто «{CITY}»: зі світлом {on}, без {off}, невідомо {unk} (вікно {minutes} хв); групи {[(g['g'], g['on'], g['off'], g.get('pct')) for g in groups]}; "
          f"тренд: unit={tr.get('unit')}, точок {len(tr.get('starts') or [])} → у графіку {len(series)}; доступність за добу {payload['avail24']}")
    return payload


def push(payload, base, token):
    r = requests.post(base.rstrip("/") + "/city-push", json=payload, headers={"Authorization": f"Bearer {token}"}, timeout=30)
    if r.status_code != 200:
        raise RuntimeError(f"/city-push: HTTP {r.status_code} {r.text[:150]}")
    return r.json()
