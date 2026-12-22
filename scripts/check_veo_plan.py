"""Offline check of an episode plan before a Codex Veo submission. No provider calls."""
import argparse
import json
from collections import defaultdict
from decimal import Decimal, InvalidOperation
from pathlib import Path

LIMITS = {"boss": 2, "short": 3, "education": 5, "recipe": 6, "story": 8}
STATES = {"pending", "received", "accepted", "rejected", "failed", "not_submitted"}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def filled(value):
    return isinstance(value, str) and bool(value.strip())


def unique_fields(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, f"Повторяющийся ключ в плане — {key}.")
        result[key] = value
    return result


def price(value):
    require(type(value) in (int, Decimal) and Decimal(value).is_finite() and value >= 0,
            "Нужна известная неотрицательная цена.")
    return Decimal(value)


def check(plan, target=None, quoted=None):
    require(isinstance(plan, dict) and filled(plan.get("episode")), "Укажите выпуск.")
    fmt = plan.get("format")
    require(isinstance(fmt, str) and fmt in LIMITS, "Неизвестный формат выпуска.")
    shots = plan.get("shots")
    require(isinstance(shots, dict) and shots, "Нужен список планов.")
    orders = set()
    for key, shot in shots.items():
        require(filled(key) and isinstance(shot, dict), "Проверьте карточку плана.")
        source = shot.get("source")
        require(source in ("local", "archive", "veo"), f"{key} — проверьте источник.")
        languages = shot.get("languages")
        require(languages in (["ru"], ["en"], ["ru", "en"], ["en", "ru"]),
                f"{key} — укажите языки.")
        if source == "veo":
            orders.add(key)

    attempts = plan.get("attempts")
    require(isinstance(attempts, list), "Нужен журнал заявок.")
    ids = set()
    history = defaultdict(list)
    for row in attempts:
        require(isinstance(row, dict), "Проверьте запись журнала.")
        uid, key, status = row.get("id"), row.get("shot"), row.get("status")
        require(filled(uid) and uid not in ids, "Укажите уникальный ID каждой попытки.")
        ids.add(uid)
        require(filled(key) and isinstance(status, str) and status in STATES,
                f"{uid} — проверьте ключ плана и статус.")
        if status == "not_submitted":
            require(filled(row.get("evidence")), f"{uid} — укажите подтверждение отказа до запуска.")
            continue
        history[key].append(row)

    # Removed shots still count. A shared file appears only once regardless of language.
    total = sum(map(len, history.values()))
    retries = total - len(history)
    planned = len(orders.union(history))
    limit = LIMITS[fmt]
    cap = plan.get("max_requests")
    if cap is not None:
        require(type(cap) is int and cap >= 0, "Проверьте общий лимит заявок.")
        limit = cap
    require(planned <= limit, f"Новых исходников {planned}, ориентир до {limit}. Пересоберите план.")
    require(retries <= 1, "Резерв выпуска превышен.")
    if cap is not None:
        require(planned + retries <= cap, "Дубль не помещается в общий лимит заявок.")
    report = (f"Новых исходников с учётом истории {planned}/{limit}. "
              f"Заявок в журнале {total}. Повторов {retries}/1.")
    if target is None:
        return report

    require(plan.get("veo_allowed") is True, "Для выпуска Veo не разрешён.")
    require(target in orders, "Для этого плана не предусмотрена заявка Veo.")
    require(price(quoted) <= price(plan.get("max_price")), "Цена выше согласованной.")
    rough = plan.get("rough_cut")
    require(isinstance(rough, dict) and all(filled(rough.get(lang)) for lang in ("ru", "en")),
            "Нужен черновой монтаж RU и EN.")
    require(filled(plan.get("review")), "Запишите результат независимого ревью.")
    require(all(filled(s.get("reason")) for s in shots.values()), "Обоснуйте выбор источников.")
    require(filled(shots[target].get("frame_check")), "Запишите результат проверки кадра.")
    if history.get(target):
        last = history[target][-1]
        require(last["status"] in ("failed", "rejected"),
                f"{target} — проверьте прежнюю заявку {last['id']}. Повтор исключён.")
        require(not retries, "Запасной дубль выпуска уже использован.")
        require(cap is None or planned < cap, "На запасной дубль нет места в общем лимите.")
        require(filled(last.get("correction")), "Укажите дефект и конкретную правку для пересъёмки.")
    return f"{report} Проверен план {target}."


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plan", type=Path)
    parser.add_argument("--next", dest="target")
    parser.add_argument("--price")
    args = parser.parse_args()
    if (args.target is None) != (args.price is None):
        parser.error("Укажите --next и --price вместе.")
    try:
        plan = json.loads(args.plan.read_text(encoding="utf-8"), parse_float=Decimal,
                          object_pairs_hook=unique_fields)
        quoted = None if args.price is None else Decimal(args.price)
        print(check(plan, args.target, quoted))
    except InvalidOperation:
        parser.error("Проверьте цену.")
    except (OSError, ValueError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
