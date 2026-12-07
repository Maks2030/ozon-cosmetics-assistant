import os
import sys
import logging
import threading
from flask import Flask, jsonify, render_template, request

from auditor import analyze_slide, read_history
from parser_ozon import parse_ozon_cards

BASE_PATH = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
app = Flask(__name__, template_folder=os.path.join(BASE_PATH, "templates"))
logger = logging.getLogger(__name__)

_resume_event = threading.Event()
_task_state = {
    "percent": 0,
    "message": "Ожидание...",
    "waiting_for_resume": False,
    "done": False,
    "error": None,
    "results": list(),
}


def _update_progress(percent: int, message: str) -> None:
    _task_state["percent"] = percent
    _task_state["message"] = message


def _niche_worker(query: str, limit: int, pause_for_vpn: bool) -> None:
    try:
        cards = parse_ozon_cards(query=query, limit=limit, progress_callback=_update_progress)
        if not cards:
            _task_state["error"] = "Не удалось собрать карточки с Ozon. Проверьте витрину в браузере."
            return

        if pause_for_vpn:
            _resume_event.clear()
            _task_state["percent"] = 50
            _task_state["message"] = "Пауза: включите VPN и нажмите кнопку продолжения"
            _task_state["waiting_for_resume"] = True
            logger.info("Поток поставлен на паузу на 50%: ожидание включения VPN пользователем.")
            _resume_event.wait()
            _task_state["waiting_for_resume"] = False

        results = list()
        total = len(cards)
        for idx, card in enumerate(cards, start=1):
            _update_progress(
                50 + int(45 * idx / total),
                f"Анализирую карточку {idx} из {total} через GPT-4o...",
            )
            audit = analyze_slide(
                image_bytes=card["image_bytes"],
                mime=card.get("mime_type", "image/jpeg"),
                inci="",
            )
            results.append(
                {
                    "title": card["title"],
                    "price": card["price"],
                    "url": card["url"],
                    "image_url": card["image_url"],
                    "audit": audit.model_dump() if hasattr(audit, "model_dump") else audit,
                }
            )

        _task_state["results"] = results
        _task_state["percent"] = 100
        _task_state["message"] = f"Готово! Проанализировано карточек: {len(results)}"
        _task_state["done"] = True
    except Exception as exc:
        logger.exception("Ошибка в фоновой задаче анализа ниши")
        _task_state["waiting_for_resume"] = False
        _task_state["error"] = str(exc)


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/analyze", methods=["POST"])
def analyze():
    file = request.files.get("image")
    if not file:
        return jsonify({"error": "Файл изображения не передан"}), 400
    inci = request.form.get("inci", "")
    try:
        result = analyze_slide(file.read(), mime=file.mimetype or "image/png", inci=inci)
        return jsonify(result.model_dump() if hasattr(result, "model_dump") else result)
    except Exception as exc:
        return jsonify({"error": str(exc)}), 502


@app.route("/api/niche-analysis", methods=["POST"])
def start_niche_analysis():
    data = request.get_json(silent=True) or {}
    query = (data.get("query") or "").strip()
    if not query:
        return jsonify({"error": "Введите поисковый запрос"}), 400
    limit = max(1, min(5, int(data.get("limit", 3))))
    pause_for_vpn = bool(data.get("pause_for_vpn", True))

    _resume_event.set()
    _task_state.update(
        {
            "percent": 5,
            "message": "Запускаю браузер...",
            "waiting_for_resume": False,
            "done": False,
            "error": None,
            "results": list(),
        }
    )
    threading.Thread(target=_niche_worker, args=(query, limit, pause_for_vpn), daemon=True).start()
    return jsonify({"status": "started"})


@app.route("/status")
def status():
    return jsonify(_task_state)


@app.route("/resume", methods=["POST"])
def resume():
    _task_state["waiting_for_resume"] = False
    _resume_event.set()
    return jsonify({"status": "resumed"})


@app.route("/history")
def history():
    return jsonify(read_history(limit=20))


if __name__ == "__main__":
    import webbrowser
    threading.Timer(1.5, lambda: webbrowser.open("http://127.0.0.1:5000")).start()
    app.run(host="127.0.0.1", port=5000, debug=False)

