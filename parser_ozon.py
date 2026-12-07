import logging
import re
import time
import sys
import urllib.parse
import os
from pathlib import Path
from playwright.sync_api import sync_playwright


os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(Path.home() / "AppData" / "Local" / "ms-playwright"))
logger = logging.getLogger(__name__)
BASE_DIR = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent
PROFILE_DIR = str(BASE_DIR / "ozon_browser_profile")



def _clean_price(raw_price: str | None) -> str | None:
    if not raw_price:
        return None
    match = re.search(r"(\d[\d\s\u00a0]*₽)", raw_price)
    return match.group(1).replace("\u00a0", " ").strip() if match else raw_price.strip()


def parse_ozon_cards(query: str, limit: int = 3, progress_callback=None) -> list[dict]:
    search_url = urllib.parse.urljoin(
        "https://ozon.ru",
        "/search/?" + urllib.parse.urlencode({"text": query}),
    )
    logger.info("Открываю поиск Ozon: %s", search_url)
    if progress_callback:
        progress_callback(15, f"Открываю поиск Ozon по запросу «{query}»...")

    cards: list[dict] = []
    with sync_playwright() as p:
        context = p.chromium.launch_persistent_context(
            user_data_dir=PROFILE_DIR,
            headless=False,
            args=["--disable-blink-features=AutomationControlled"],
        )
        try:
            page = context.pages[0] if context.pages else context.new_page()
            page.set_default_timeout(30000)
            page.goto(search_url, wait_until="domcontentloaded")
            logger.info("Загрузка страницы Ozon завершена (domcontentloaded)")

            try:
                page.wait_for_selector("a[href*='/product/']", state="attached", timeout=15000)
            except Exception:
                logger.warning("Карточки не появились сразу, даю дополнительную паузу 5 сек...")
                time.sleep(5)

            if progress_callback:
                progress_callback(30, "Прокручиваю витрину и собираю карточки...")

            page.mouse.wheel(0, 1500)
            time.sleep(2)

            raw_cards = page.evaluate(
                """(maxItems) => {
                    const results = [];
                    const seen = new Set();
                    const links = Array.from(document.querySelectorAll("a[href*='/product/']"));
                    for (const link of links) {
                        if (results.length >= maxItems) break;
                        const href = link.getAttribute("href");
                        if (!href) continue;
                        const cleanUrl = "https://ozon.ru" + href.split("?")[0];
                        if (seen.has(cleanUrl)) continue;

                        let card = link;
                        for (let i = 0; i < 6; i++) {
                            if (card.parentElement) card = card.parentElement;
                            if (card.querySelector("img") && card.innerText.includes("₽")) break;
                        }

                        const img = card.querySelector("img");
                        const imgUrl = img ? (img.getAttribute("src") || img.getAttribute("data-src")) : null;
                        if (!imgUrl) continue;

                        const lines = card.innerText.split("\\n").map(s => s.trim()).filter(Boolean);
                        const priceLine = lines.find(s => s.includes("₽")) || null;
                        const titleLines = lines.filter(s => !s.includes("₽") && !s.startsWith("−") && s.length > 10);
                        const title = titleLines.sort((a, b) => b.length - a.length)[0] || "Без названия";

                        seen.add(cleanUrl);
                        results.push({
                            title: title,
                            price: priceLine,
                            url: cleanUrl,
                            image_url: imgUrl
                        });
                    }
                    return results;
                }""",
                limit,
            )

            logger.info("Собрано карточек с витрины: %d", len(raw_cards))

            for idx, item in enumerate(raw_cards, start=1):
                item["price"] = _clean_price(item.get("price"))
                if progress_callback:
                    progress_callback(30 + int(15 * idx / max(len(raw_cards), 1)), f"Скачиваю фото {idx}/{len(raw_cards)}...")
                try:
                    resp = context.request.get(item["image_url"], timeout=10000)
                    if resp.ok:
                        item["image_bytes"] = resp.body()
                        ctype = resp.headers.get("content-type", "image/jpeg")
                        item["mime_type"] = ctype.split(";")[0].strip()
                        logger.info("Картинка %d/%d скачана (%d байт)", idx, len(raw_cards), len(item["image_bytes"]))
                        cards.append(item)
                except Exception as exc:
                    logger.warning("Не удалось скачать фото %d: %s", idx, exc)
        finally:
            context.close()

    return cards


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    found = parse_ozon_cards("крем от раздражения кожи", limit=2)
    print(f"Тест завершён! Скачано карточек с картинками: {len(found)}")
    for c in found:
        print("-", c["title"], "|", c["price"], "| байт:", len(c["image_bytes"]))
