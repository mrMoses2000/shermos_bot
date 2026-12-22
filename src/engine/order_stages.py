"""One order timeline for the staff cabinet and the client's page."""

ORDER_STATUSES = ("new", "confirmed", "in_progress", "completed", "cancelled")
STAGES = ("Расчёт", "Замер", "Согласован", "В работе", "Готово")
_LABELS = {"confirmed": "согласован", "in_progress": "в работе", "completed": "готов",
           "cancelled": "отменён", "rejected": "отменён"}
_VISIT_LABELS = {"scheduled": "назначен замер", "confirmed": "назначен замер", "completed": "замер выполнен"}
_POSITION = {"confirmed": 2, "in_progress": 3, "completed": 4}


def progress(status: str | None, visit_status: str | None = None) -> float | None:
    """Position on STAGES. A booked visit stands halfway to its mark. None means closed."""
    if status in ("cancelled", "rejected"):
        return None
    if status in _POSITION:
        return _POSITION[status]
    if visit_status == "completed":
        return 1
    return 0.5 if visit_status in ("scheduled", "confirmed") else 0


def label(status: str | None, visit_status: str | None = None) -> str:
    """The stage in plain Russian for chat messages."""
    return _LABELS.get(status) or _VISIT_LABELS.get(visit_status) or "расчёт"
