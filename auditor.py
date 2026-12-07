import base64
import json
import logging
import os
import time
import sys
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv
from openai import OpenAI
from pydantic import BaseModel, Field

load_dotenv()

BASE_DIR = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent

HISTORY_FILE = BASE_DIR / "history.json"
LOG_FILE = BASE_DIR / "app.log"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        logging.FileHandler(LOG_FILE, encoding="utf-8", mode="a"),
        logging.StreamHandler(),
    ],
)
logger = logging.getLogger(__name__)


class SingleSlideAudit(BaseModel):
    is_relevant_to_target_niche: bool = Field(
        description="True, если товар относится к уходовой/аптечной косметике для кожи (увлажнение, восстановление, пантенол, борьба с сухостью, зудом, раздражением, ожогами); False только для совсем посторонних товаров (одежда, рыбалка, электроника)."
    )
    detected_category: str = Field(
        description="Точная рыночная категория товара и его позиционирование (например: 'Аптечный восстанавливающий крем с декспантенолом')."
    )
    brand_or_title: str = Field(
        description="Бренд и полное наименование продукта со слайда."
    )
    visual_score: int = Field(
        description="Оценка визуальной привлекательности, иерархии шрифтов, контраста и продающей силы инфографики от 0 до 10."
    )
    extracted_claims: list[str] = Field(
        description="Все ключевые УТП, обещания, цифры и триггеры, считанные с обложки слайда."
    )
    moderation_risks: list[str] = Field(
        description="Детальный разбор рисков модерации маркетплейса и слабых мест офферов: медицинские обещания (лечение экземы, псориаза, дерматита), нечитаемый мелкий текст, перегруженность или отсутствие УТП."
    )
    safe_alternatives: list[str] = Field(
        description="Конкретные рекомендации по улучшению слайда и безопасные продающие формулировки для обхода блокировок и роста кликабельности (CTR)."
    )
    inci_verdict: str = Field(
        description="Разбор состава INCI (если передан) или комментарий об активах на упаковке."
    )
    market_context_comparison: str = Field(
        description="Развёрнутый сравнительный вывод в контексте изученного рынка: какие боли закрывает конкурент, в чём его сильные и слабые стороны по сравнению с прошлыми карточками из истории и как нашему продукту отстроиться от него."
    )


def _get_client() -> OpenAI:
    api_key = os.getenv("OPENAI_API_KEY")
    base_url = os.getenv("OPENAI_BASE_URL") or None
    return OpenAI(api_key=api_key, base_url=base_url)


def read_history(limit: int = 15) -> list[dict]:
    if not HISTORY_FILE.exists():
        return list()
    try:
        data = json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
        return data[-limit:] if isinstance(data, list) else list()
    except Exception:
        logger.warning("Не удалось прочитать history.json, начинаем с пустой истории.")
        return list()


def append_history(entry: dict) -> None:
    history = read_history(limit=50)
    history.append(entry)
    HISTORY_FILE.write_text(
        json.dumps(history, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def _build_prompt(inci: str, history_context: list[dict]) -> str:
    context_lines = list()
    for item in history_context[-8:]:
        context_lines.append(
            f"- {item.get('brand_or_title', 'Товар')} ({item.get('detected_category', '')}, дизайн {item.get('visual_score', '-')}/10): офферы {item.get('extracted_claims', list())}"
        )
    context_block = (
        "\n".join(context_lines)
        if context_lines
        else "История проверок пока пуста — это первый товар в выборке, задай по нему базовый ориентир ниши."
    )
    inci_block = inci.strip() if inci and inci.strip() else "Не передан."

    return (
        "Ты ведущий маркетолог-аналитик маркетплейсов (Ozon, Wildberries, Amazon) и эксперт по визуальной инфографике и модерации косметики.\n"
        "Проведи глубокий, критический и развёрнутый аудит обложки карточки товара на русском языке.\n\n"
        f"Состав INCI (если есть):\n{inci_block}\n\n"
        f"Контекст ранее проанализированных конкурентов на рынке:\n{context_block}\n\n"
        "Правила анализа:\n"
        "1. Строго оцени дизайн, читаемость с мобильного экрана, наличие УТП и иконок выгоды (visual_score от 0 до 10).\n"
        "2. В поле moderation_risks напиши не только юридические риски (медицинские термины, обещание лечения болезней), но и маркетинговые провалы слайда (например: 'скучная аптечная упаковка без инфографики, теряется в выдаче').\n"
        "3. В поле safe_alternatives дай 2–3 конкретных, сильных совета, какие плашки, цифры и безопасные офферы добавить на слайд для роста CTR.\n"
        "4. В поле market_context_comparison дай развёрнутый аналитический абзац (3–4 предложения), сравнивая этот товар с конкурентами из контекста выше и предлагая стратегию отстройки для нашего продукта."
    )


def analyze_slide(image_bytes: bytes, mime: str = "image/jpeg", inci: str = "") -> dict:
    logger.info("Начало глубокого анализа слайда. MIME=%s, INCI=%s", mime, bool(inci and inci.strip()))
    start_time = time.time()
    base64_str = base64.b64encode(image_bytes).decode("utf-8")
    history_context = read_history(limit=8)
    prompt = _build_prompt(inci, history_context)

    client = _get_client()
    try:
        response = client.beta.chat.completions.parse(
            model="gpt-4o",
            messages=[
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt},
                        {
                            "type": "image_url",
                            "image_url": {"url": f"data:{mime};base64,{base64_str}"},
                        },
                    ],
                }
            ],
            response_format=SingleSlideAudit,
        )
    except Exception:
        logger.exception("Ошибка при вызове OpenAI API (MIME=%s)", mime)
        raise

    elapsed = round(time.time() - start_time, 2)
    usage = getattr(response, "usage", None)
    if usage:
        logger.info(
            "Аудит завершён за %.2f сек. Токены: prompt=%s, completion=%s, total=%s",
            elapsed,
            usage.prompt_tokens,
            usage.completion_tokens,
            usage.total_tokens,
        )

    parsed: SingleSlideAudit = response.choices[0].message.parsed
    result = parsed.model_dump()

    append_history(
        {
            "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M"),
            "brand_or_title": result["brand_or_title"],
            "detected_category": result["detected_category"],
            "visual_score": result["visual_score"],
            "extracted_claims": result["extracted_claims"][:5],
            "moderation_risks": result["moderation_risks"],
        }
    )
    return result
