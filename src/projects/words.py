"""Small words of the project mode."""
import re

# The phrase opens the message, on its own or with the task right after it.
STARTS = re.compile(r"\W*(?:включи\w*\s+)?(?:режим\s+)?(?:тест\w*|проверк\w*)\s+визуализаци\w*(?![^\W\d_])[\s,.:;!—-]*(.*)", re.I | re.S)


def plural(number: int, one: str, few: str, many: str) -> str:
    if 11 <= number % 100 <= 14:
        return many
    return one if number % 10 == 1 else few if 2 <= number % 10 <= 4 else many


def pieces(number: int) -> str:
    return f"{number} {plural(number, 'изделие', 'изделия', 'изделий')}"


def sheets(number: int) -> str:
    return f"{number} {plural(number, 'лист', 'листа', 'листов')}"
