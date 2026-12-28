"""
All Pydantic models for the system.
"""

from datetime import UTC, datetime
from typing import Literal, Optional, Union

from pydantic import BaseModel, Field, field_validator, model_validator


class Job(BaseModel):
    channel: Literal["telegram", "whatsapp"] = "telegram"
    update_id: int
    chat_id: int
    user_id: int
    text: str = ""
    msg_type: str = "text"
    callback_data: str = ""
    external_chat_id: Optional[str] = None
    external_message_id: Optional[str] = None
    phone_e164: Optional[str] = None
    media_path: Optional[str] = None
    media_mime: Optional[str] = None
    raw_update: dict = Field(default_factory=dict)
    attempt: int = 0
    held: bool = False  # It waited for the limit of the model.
    received_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    bot_type: str = "client"
    bridge_role: Optional[str] = None


def counted(services) -> dict[str, int]:
    """The model writes one service as a name, several as a list, as objects, or with a number of pieces. 0 means: not wanted."""
    if isinstance(services, str) or isinstance(services, dict) and "id" in services:
        services = [services]
    if isinstance(services, (list, tuple)):
        services = dict((str(item.get("id")), item.get("count", 1)) if isinstance(item, dict) else (item, 1)
                        for item in services if isinstance(item, (str, dict)))
    if not isinstance(services, dict):
        return {}
    counts = {str(key): str(int(count) if isinstance(count, bool) else count) for key, count in services.items()}
    return {key: min(100, int(count)) for key, count in counts.items() if count.isdecimal() and int(count) > 0}


class RenderPartitionAction(BaseModel):
    place: Literal["room", "office", "bathroom"] = "room"
    system: Optional[Literal["framed", "frameless"]] = None
    shape: Literal["Прямая", "Г-образная", "П-образная", "Пятиугольная"]
    shape_side: Optional[str] = None
    height: float
    width_a: float
    width_b: Optional[float] = None
    width_c: Optional[float] = None
    glass_type: Union[str, int] = "1"
    frame_color: Union[str, int] = "1"
    partition_type: str = "sliding_2"
    matting: str = "none"
    matting_style: Optional[Literal["fade", "band", "lines"]] = None
    on_bath: bool = False
    corner_entry: bool = False
    door_width: Optional[float] = None
    pane_width: Optional[float] = None
    door_leaves: Optional[Union[int, str]] = None
    door_full_height: Optional[Union[bool, str]] = True
    more_doors: Optional[list[str]] = None
    slide_on_wall: Optional[Union[bool, str]] = False
    ceiling_gap_mm: Optional[Union[int, float, str]] = None
    complex_pattern: bool = False
    kind: Optional[str] = None  # Price row of a kind that the client has named.
    rows: int = 1
    cols: int = 2
    frame_thickness: float = 0.04
    add_handle: bool = False
    handle_style: str = "Современный"
    handle_position: Literal["Лево", "Центр", "Право"] = "Право"
    swing_handle: Optional[Literal["Лево", "Право"]] = None  # At which edge of a single hinged leaf, seen from outside.
    handle_side: Optional[Literal["inside", "outside", "both"]] = None
    handle_wall: Optional[str] = None
    handle_sections: Optional[list[int]] = None
    door_wall: Optional[str] = None
    door_at: Optional[str] = None
    door_sections: Optional[list[int]] = None
    door_section: Optional[int] = None
    rows_front: Optional[int] = None
    cols_front: Optional[int] = None
    rows_side: Optional[int] = None
    cols_side: Optional[int] = None
    rows_left: Optional[int] = None
    cols_left: Optional[int] = None
    rows_right: Optional[int] = None
    cols_right: Optional[int] = None
    mullion_positions: Optional[dict] = None
    services: Optional[dict[str, int]] = None

    @model_validator(mode="before")
    @classmethod
    def _empty_is_not_told(cls, data):
        """The model writes null for what it leaves open, also where a number is needed."""
        if not isinstance(data, dict):
            return data
        return {key: value for key, value in data.items()
                if value is not None or key not in cls.model_fields or cls.model_fields[key].default is None or cls.model_fields[key].is_required()}

    @field_validator("services", mode="before")
    @classmethod
    def _asked_services(cls, value):
        return {key: count for key, count in counted(value).items() if key.startswith("service_")} or None


class ScheduleMeasurementAction(BaseModel):
    date: str
    time: str
    client_name: str
    phone: str
    address: str = Field(min_length=1)


class UpdateMeasurementAction(BaseModel):
    """Update an existing measurement's contact / time fields without re-scheduling.

    Used when client wants to change address, time, name or phone after
    schedule_measurement already created a row. All fields optional; provide
    only what's changing. measurement_id is auto-resolved from
    conversation_state._measurement_id when absent.
    """
    measurement_id: Optional[int] = None
    date: Optional[str] = None
    time: Optional[str] = None
    client_name: Optional[str] = None
    phone: Optional[str] = None
    address: Optional[str] = None


class UpdateClientProfileAction(BaseModel):
    name: Optional[str] = None
    phone: Optional[str] = None
    address: Optional[str] = None


class StatePatch(BaseModel):
    mode: Optional[str] = None
    step: Optional[str] = None
    collected_params: Optional[dict] = None


class ActionsJson(BaseModel):
    reply_text: str = Field(min_length=1, max_length=4000)
    actions: Optional[dict] = None


class OrderStatusUpdate(BaseModel):
    order_id: str
    new_status: str
    note: str = ""
