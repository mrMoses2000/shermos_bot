"""The subscription of the model has a limit for five hours and one for a week. When it is spent, nobody gets an answer.

`OutOfQuota` is not a RuntimeError on purpose: helpers that try again after a failure must let it through.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from src.config import settings
from src.db import postgres

UNKNOWN_SECONDS = 15 * 60  # The program did not say when the limit returns.
LOW_PERCENT = 15
_SPENT = re.compile(r"RESOURCE_EXHAUSTED|quota (?:reached|exceeded)|exhausted your (?:capacity|quota)", re.I)
_RESETS = re.compile(r"resets? (?:in|after) ((?:\d+[dhms]\s*)+)", re.I)
_LEFT = re.compile(r"^(?P<group>[^\t]+)\t(?P<name>[^\t]+) Limit Remaining\t(?P<left>\d+)%\t(?P<resets>\S+)$", re.M)
_NAMES = {"Five Hour": ("пятичасового", "Пятичасовой"), "Weekly": ("недельного", "Недельный")}


class OutOfQuota(Exception):
    """``only_voices``: words get an answer all the same, from the second model, which has no ears."""

    def __init__(self, seconds: float, only_voices: bool = False):
        super().__init__(f"The limit of the model is spent for {round(seconds)} s")
        self.seconds, self.only_voices = max(60.0, float(seconds)), only_voices


def spent(words: str) -> OutOfQuota | None:
    """What the program says when the limit is over."""
    if not _SPENT.search(words):
        return None
    found = _RESETS.search(words)
    if not found:
        return OutOfQuota(UNKNOWN_SECONDS)
    units = {"d": 86400, "h": 3600, "m": 60, "s": 1}
    return OutOfQuota(sum(int(n) * units[unit] for n, unit in re.findall(r"(\d+)([dhms])", found[1].lower())))


def limits(words: str) -> list[dict]:
    """The table of `agy usage`: name, percent left, when it starts anew."""
    return [{"name": m["name"], "left": int(m["left"]), "resets": m["resets"]} for m in _LEFT.finditer(words)]


def until(seconds: float) -> datetime:
    """A time that is safe to promise: a little later than the limit returns, rounded up to five minutes."""
    at = datetime.now(ZoneInfo(settings.timezone)) + timedelta(seconds=seconds + 120 + 299)
    return at - timedelta(minutes=at.minute % 5, seconds=at.second, microseconds=at.microsecond)


def clock(at: datetime) -> str:
    today = datetime.now(ZoneInfo(settings.timezone)).date()
    return f"{at:%H:%M}" if at.date() == today else f"{at:%d.%m %H:%M}"


# There is no model to translate with, so these are ready-made.
_LATER = {
    "ru": "Сообщение вижу, отвечу около {at}, раньше не получится. Повторять ничего не нужно. Если срочно, позвоните или "
          "напишите мастеру: {phones}",
    "ky": "Билдирүүңүздү көрдүм, {at} чамасында жооп берем. Кайра жазуунун кереги жок. Шашылыш болсо, устага чалыңыз же "
          "жазыңыз: {phones}",
    "kk": "Хабарламаңызды көрдім, {at} шамасында жауап беремін. Қайта жазудың қажеті жоқ. Шұғыл болса, шеберге қоңырау "
          "шалыңыз немесе жазыңыз: {phones}",
    "en": "I see your message and will answer around {at}. No need to repeat it. If it is urgent, call or write to our "
          "master: {phones}",
}


def later(at: datetime, language: str = "ru") -> str:
    from src.engine.handover import contacts

    return _LATER.get(language, _LATER["ru"]).format(at=clock(at), phones=contacts())


async def tell_owners_of_client(pool, chat_id: int, said: str, at: datetime) -> None:
    """Once per client and outage: the owner may answer himself meanwhile."""
    words = " ".join(said.split())[:200]
    for phone in settings.manager_whatsapp_numbers_list:
        await postgres.insert_outbound_event(
            pool, int(phone), f"У помощника закончился лимит, он вернётся около {clock(at)}. Клиент +{chat_id} ждёт ответа"
            + (f": «{words}». " if words else ". ") + f"Я ему сказал, что отвечу позже, и отвечу сам. Если срочно: https://wa.me/{chat_id}",
            channel="whatsapp", bot_type="manager", external_chat_id=str(phone),
            idempotency_key=f"quota:{chat_id}:{at:%Y%m%d%H}:{phone}")


def _resets(row: dict) -> datetime:
    return datetime.fromisoformat(row["resets"].replace("Z", "+00:00")).astimezone(ZoneInfo(settings.timezone))


def _left(rows: list[dict]) -> str:
    """«69 % недельного и 90 % пятичасового лимита»"""
    return " и ".join(f"{row['left']} % {_NAMES.get(row['name'], ('', ''))[0]}" for row in rows) + " лимита"


async def warn_owners(pool, state: dict) -> None:
    """Say it once per window: when the second model takes over, and in advance when clients may have to wait."""
    ours, others = state["limits"], state["codex"]
    if state.get("codex_out"):
        today = datetime.now(ZoneInfo(settings.timezone))
        await _tell_owners(pool, f"codex_out:{today:%Y%m%d}", (
            "Запасная модель, Codex, не отвечает. Когда у основной кончится лимит, клиентам придётся ждать. Скорее всего, на сервере "
            "нужно войти заново: codex login"))
    if state["engine"] == "codex" and not others:
        return  # Codex answers and did not tell how long. The next look will know.
    spare = bool(others) and all(row["left"] > LOW_PERCENT for row in others)
    if spare and state["engine"] != "codex":
        return
    low = [row for row in ours if row["left"] <= LOW_PERCENT]
    if not low:
        return
    row = max(low, key=lambda one: (one["left"] <= 1, one["resets"]))  # The one that lasts longest among the spent ones.
    of, full = _NAMES.get(row["name"], ("", "Весь"))
    if spare:
        text = (f"{full} лимит основной модели закончился, он обновится {clock(_resets(row))}. Пока отвечает запасная, Codex: у неё "
                f"осталось {_left(others)}. На основную вернусь сам.")
    else:
        text = f"Осталось {row['left']} % {of} лимита помощника" if row["left"] > 1 else f"{full} лимит помощника закончился"
        text += f", он обновится {clock(_resets(row))}. "
        if others:
            text += f"У запасной модели, Codex, тоже мало: {_left(others)}. "
        text += "Когда лимит кончается, клиентам я пишу, что отвечу позже, и отвечаю сам, как только он вернётся."
    await _tell_owners(pool, f"quota_{'codex' if spare else 'low'}:{row['name']}:{row['resets'][:16]}", text)


async def _tell_owners(pool, once: str, text: str) -> None:
    for phone in settings.manager_whatsapp_numbers_list:
        await postgres.insert_outbound_event(
            pool, int(phone), text, channel="whatsapp", bot_type="manager", external_chat_id=str(phone), idempotency_key=f"{once}:{phone}")
