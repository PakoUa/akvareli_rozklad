"""Одноразова «розвідка»: які запити робить Світломапа (power.area.pp.ua) і що вони віддають.

Скрипт відкриває сторінку в headless-браузері (як звичайний відвідувач), записує всі запити даних (JSON/CSV/XHR/fetch),
шукає в скриптах сайту адреси /api/…, пробує відкрити «Аналітику», вибрати місто й завантажити CSV. Нічого нікуди
не надсилає. Результат: discovery/summary.md (його ж виводить у журнал і в підсумок запуску), discovery/network.json,
скріншот і CSV, якщо вдалося. Запускайте вручну, не частіше, ніж потрібно: це навантаження на чужий сайт.

Змінні: MAP_URL (за замовчуванням сторінка Вишневого), CITY (за замовчуванням «Вишневе»).
"""
import json
import os
import re
import sys
from pathlib import Path
from urllib.parse import urlparse

from playwright.sync_api import sync_playwright

URL = os.environ.get("MAP_URL") or "https://power.area.pp.ua/?lat=50.3615&lng=30.376&z=13&mode=none&source=both&span=1h"
CITY = os.environ.get("CITY") or "Вишневе"
OUT = Path("discovery")
OUT.mkdir(exist_ok=True)
HOST = urlparse(URL).netloc

SKIP = re.compile(r"\.(png|jpe?g|webp|gif|svg|woff2?|ttf|ico|mp4|pbf)(\?|$)|/tiles?/|tile\.|openstreetmap|cartocdn|basemaps|rainviewer|googleapis|gstatic", re.I)
API_RE = re.compile(r"""["'`]((?:https?://[^"'`\s]+)?/(?:api|data|stats|analytics|export)[A-Za-z0-9_\-/.?=&%{}$:,]{0,140})["'`]""")

calls, scripts, notes = [], {}, []


def note(msg):
    print(msg)
    notes.append(msg)


def on_response(resp):
    try:
        req, url = resp.request, resp.url
        if SKIP.search(url):
            return
        ctype = resp.headers.get("content-type", "")
        entry = {"method": req.method, "url": url, "status": resp.status, "type": req.resource_type, "ctype": ctype}
        if req.resource_type == "script" and HOST in url:
            scripts[url] = resp.text()
        if req.resource_type in ("xhr", "fetch") or "json" in ctype or "csv" in ctype:
            body = resp.body()
            entry["size"] = len(body)
            entry["head"] = body[:700].decode("utf-8", "replace")
            if len(body) <= 4_000_000:
                name = re.sub(r"[^A-Za-z0-9._-]+", "_", urlparse(url).path.strip("/") or "root")[:60] or "root"
                (OUT / f"resp_{len(calls):03d}_{name}.txt").write_bytes(body)
        calls.append(entry)
    except Exception as e:  # перенаправлення, скасовані запити тощо
        calls.append({"error": str(e)[:120]})


def try_step(title, fn):
    try:
        fn()
        note(f"✅ {title}")
        return True
    except Exception as e:
        note(f"⚠️ {title}: {str(e).splitlines()[0][:140]}")
        return False


with sync_playwright() as p:
    browser = p.chromium.launch()
    ctx = browser.new_context(viewport={"width": 1280, "height": 900}, locale="uk-UA", timezone_id="Europe/Kyiv", accept_downloads=True)
    page = ctx.new_page()
    page.on("response", on_response)
    try_step("Відкрито сторінку", lambda: page.goto(URL, wait_until="networkidle", timeout=90000))
    page.wait_for_timeout(4000)

    # 1) спроба відкрити «Аналітику»
    opened = False
    for label in ("Аналітика", "Аналитика", "Статистика"):
        loc = page.get_by_text(re.compile(label, re.I)).first
        if loc.count() and try_step(f"Натиснуто «{label}»", lambda l=loc: l.click(timeout=5000)):
            opened = True
            break
    if not opened:
        note("ℹ️ Кнопку «Аналітика» не знайдено автоматично (її шлях у меню відомий вам: додайте його у відповідь)")
    page.wait_for_timeout(3000)

    # 2) вибір міста у списках
    for i in range(page.locator("select").count()):
        sel = page.locator("select").nth(i)
        try:
            opts = [o.strip() for o in sel.locator("option").all_inner_texts()]
        except Exception:
            continue
        note(f"ℹ️ select #{i}: {opts[:12]}")
        match = next((o for o in opts if CITY.lower() in o.lower()), None)
        if match:
            try_step(f"Обрано «{match}»", lambda s=sel, m=match: s.select_option(label=m, timeout=5000))
            page.wait_for_timeout(3000)

    # 3) CSV
    csv_btn = page.get_by_text(re.compile(r"^\s*CSV\s*$")).first
    if csv_btn.count():
        def grab():
            with page.expect_download(timeout=20000) as d:
                csv_btn.click(timeout=5000)
            d.value.save_as(OUT / "analytics.csv")
        try_step("Завантажено CSV", grab)
    else:
        note("ℹ️ Кнопку CSV не знайдено")
    page.wait_for_timeout(2000)
    try_step("Скріншот", lambda: page.screenshot(path=str(OUT / "page.png"), full_page=False))
    browser.close()

# 4) адреси /api/… у скриптах сайту
found = {}
for src, text in scripts.items():
    for m in API_RE.finditer(text):
        found.setdefault(m.group(1), set()).add(Path(urlparse(src).path).name)

data_calls = [c for c in calls if c.get("type") in ("xhr", "fetch") or "json" in c.get("ctype", "") or "csv" in c.get("ctype", "")]
(OUT / "network.json").write_text(json.dumps(calls, ensure_ascii=False, indent=1), encoding="utf-8")

L = ["# Розвідка Світломапи", "", f"Сторінка: `{URL}`", "", "## Кроки", *[f"- {n}" for n in notes], "", f"## Запити даних ({len(data_calls)})"]
for c in data_calls:
    L += ["", f"**{c['method']} {c['status']}** `{c['url'][:220]}`  ({c.get('ctype','')}, {c.get('size','?')} байт)", "```", (c.get("head") or "")[:400].replace("```", "'''"), "```"]
L += ["", f"## Адреси /api… у скриптах сайту ({len(found)})"] + [f"- `{u[:200]}` ← {', '.join(sorted(f))}" for u, f in sorted(found.items())[:60]]
if (OUT / "analytics.csv").exists():
    head = (OUT / "analytics.csv").read_text(encoding="utf-8", errors="replace").splitlines()[:15]
    L += ["", "## analytics.csv (перші рядки)", "```", *head, "```"]
summary = "\n".join(L)
(OUT / "summary.md").write_text(summary, encoding="utf-8")
print("\n" + summary)
sys.exit(0)
