"""Розвідка (2-й прохід): що саме запитує Світломапа (power.area.pp.ua) для міста й що віддає у відповідь.

Відкриває сторінку в headless-браузері, як звичайний відвідувач, відкриває «Аналітику», чекає, поки заповниться список міст,
обирає місто й записує: адреси запитів, ТІЛО POST-запитів, СХЕМУ JSON-відповідей (ключі, типи, довжини, приклади),
видимий текст панелі аналітики та CSV. Нічого нікуди не надсилає. Запускайте вручну й нечасто: це навантаження на чужий сайт.

Змінні: MAP_URL, CITY (за замовчуванням «Вишневе»).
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

SKIP = re.compile(r"\.(png|jpe?g|webp|gif|svg|woff2?|ttf|ico|mp4|pbf)(\?|$)|/tiles?/|tile\.|openstreetmap|cartocdn|basemaps|rainviewer|googleapis|gstatic|geojson|cdn-cgi", re.I)
API_RE = re.compile(r"""["'`]((?:https?://[^"'`\s]+)?/(?:api|data|stats|analytics|export)[A-Za-z0-9_\-/.?=&%{}$:,]{0,140})["'`]""")

calls, scripts, notes = [], {}, []


def note(msg):
    print(msg)
    notes.append(msg)


def describe(o, depth=0, key="", out=None):
    """Схема JSON: ключі, типи, довжини масивів і приклади значень (для розуміння формату)."""
    pad = "  " * depth
    if isinstance(o, dict):
        out.append(f"{pad}{key}: {{{len(o)}}}")
        if depth < 4:
            for k, v in list(o.items())[:40]:
                describe(v, depth + 1, k, out)
    elif isinstance(o, list):
        out.append(f"{pad}{key}: [{len(o)}]")
        if o and depth < 4:
            describe(o[0], depth + 1, "[0]", out)
    else:
        out.append(f"{pad}{key}: {json.dumps(o, ensure_ascii=False)[:48]}")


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
            entry["head"] = body[:500].decode("utf-8", "replace")
            if req.method == "POST":
                try:
                    pd = req.post_data or ""
                except Exception:
                    pd = "(бінарне тіло)"
                entry["post_len"] = len(pd)
                entry["post"] = pd[:2500]
            if "json" in ctype and len(body) <= 4_000_000:
                try:
                    lines = []
                    describe(json.loads(body), 0, "корінь", lines)
                    entry["schema"] = lines[:90]
                except Exception:
                    pass
            if len(body) <= 4_000_000:
                name = re.sub(r"[^A-Za-z0-9._-]+", "_", urlparse(url).path.strip("/") or "root")[:60] or "root"
                (OUT / f"resp_{len(calls):03d}_{name}.txt").write_bytes(body)
        calls.append(entry)
    except Exception as e:
        calls.append({"error": str(e)[:120]})


def try_step(title, fn):
    try:
        fn()
        note(f"✅ {title}")
        return True
    except Exception as e:
        note(f"⚠️ {title}: {str(e).splitlines()[0][:140]}")
        return False


dialog_text = ""
with sync_playwright() as p:
    browser = p.chromium.launch()
    ctx = browser.new_context(viewport={"width": 1280, "height": 1000}, locale="uk-UA", timezone_id="Europe/Kyiv", accept_downloads=True)
    page = ctx.new_page()
    page.on("response", on_response)
    try_step("Відкрито сторінку", lambda: page.goto(URL, wait_until="networkidle", timeout=90000))
    page.wait_for_timeout(4000)

    opened = False
    for label in ("Аналітика", "Аналитика"):
        loc = page.get_by_text(re.compile(label, re.I)).first
        if loc.count() and try_step(f"Натиснуто «{label}»", lambda l=loc: l.click(timeout=5000)):
            opened = True
            break
    if not opened:
        note("ℹ️ Кнопку «Аналітика» не знайдено автоматично")

    # список міст заповнюється не одразу (після обробки історії): чекаємо до 45 с
    chosen = None
    for sec in range(45):
        for i in range(page.locator("select").count()):
            sel = page.locator("select").nth(i)
            try:
                opts = [o.strip() for o in sel.locator("option").all_inner_texts()]
            except Exception:
                continue
            match = next((o for o in opts if CITY.lower() in o.lower()), None)
            if match:
                chosen = (i, match, sel)
                break
        if chosen:
            break
        page.wait_for_timeout(1000)
    if chosen:
        i, match, sel = chosen
        note(f"ℹ️ місто знайдено у select #{i} за {sec} с: «{match}»")
        try_step(f"Обрано «{match}»", lambda: sel.select_option(label=match, timeout=5000))
        page.wait_for_timeout(5000)
    else:
        note(f"⚠️ у жодному select немає «{CITY}» навіть через 45 с. Усі списки:")
        for i in range(page.locator("select").count()):
            try:
                note(f"   select #{i}: {[o.strip() for o in page.locator('select').nth(i).locator('option').all_inner_texts()][:14]}")
            except Exception:
                pass

    # видимий текст панелі аналітики
    for sel_css in ("[role=dialog]", "dialog", "[class*=analytics]", "[class*=Analytics]", "body"):
        try:
            loc = page.locator(sel_css).first
            if loc.count():
                dialog_text = loc.inner_text(timeout=4000)
                note(f"ℹ️ видимий текст взято з «{sel_css}»")
                break
        except Exception:
            continue

    csv_btn = page.get_by_text(re.compile(r"^\s*CSV\s*$")).first
    if csv_btn.count():
        def grab():
            with page.expect_download(timeout=20000) as d:
                csv_btn.click(timeout=5000)
            d.value.save_as(OUT / "analytics.csv")
        try_step("Завантажено CSV", grab)
    page.wait_for_timeout(1500)
    try_step("Скріншот", lambda: page.screenshot(path=str(OUT / "page.png"), full_page=False))
    browser.close()

found = {}
for src, text in scripts.items():
    for m in API_RE.finditer(text):
        found.setdefault(m.group(1), set()).add(Path(urlparse(src).path).name)

data_calls = [c for c in calls if c.get("type") in ("xhr", "fetch") or "json" in c.get("ctype", "") or "csv" in c.get("ctype", "")]
(OUT / "network.json").write_text(json.dumps(calls, ensure_ascii=False, indent=1), encoding="utf-8")

L = ["# Розвідка Світломапи (2-й прохід)", "", f"Сторінка: `{URL}`", f"Місто: {CITY}", "", "## Кроки", *[f"- {n}" for n in notes], "", f"## Запити даних ({len(data_calls)})"]
seen = set()
for c in data_calls:
    key = (c["method"], c["url"], c.get("post", ""))
    if key in seen or "latest-ts" in c["url"] or "rum" in c["url"]:
        continue
    seen.add(key)
    L += ["", f"### {c['method']} {c['status']} `{c['url'][:260]}`", f"({c.get('ctype','')}, {c.get('size','?')} байт)"]
    if c["method"] == "POST":
        L += [f"**Тіло запиту** ({c.get('post_len', 0)} символів):", "```json", c.get("post", ""), "```"]
    if c.get("schema"):
        L += ["**Схема відповіді:**", "```", *c["schema"], "```"]
    elif c.get("head"):
        L += ["```", c["head"][:300].replace("```", "'''"), "```"]
if dialog_text:
    L += ["", "## Видимий текст панелі (перші 3000 символів)", "```", dialog_text[:3000], "```"]
if (OUT / "analytics.csv").exists():
    head = (OUT / "analytics.csv").read_text(encoding="utf-8", errors="replace").splitlines()[:12]
    L += ["", "## analytics.csv (перші рядки)", "```", *head, "```"]
summary = "\n".join(L)
(OUT / "summary.md").write_text(summary, encoding="utf-8")
print("\n" + summary)
sys.exit(0)
