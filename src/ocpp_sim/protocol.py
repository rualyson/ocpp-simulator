"""Enquadramento OCPP-J (JSON sobre WebSocket): CALL, CALLRESULT e CALLERROR."""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from typing import Any

CALL = 2
CALLRESULT = 3
CALLERROR = 4


@dataclass
class Message:
    type: int
    unique_id: str
    action: str | None = None
    payload: dict[str, Any] | None = None
    error_code: str | None = None
    error_description: str = ""


def new_id() -> str:
    return str(uuid.uuid4())


def call(action: str, payload: dict[str, Any], unique_id: str | None = None) -> str:
    return json.dumps([CALL, unique_id or new_id(), action, payload])


def call_result(unique_id: str, payload: dict[str, Any]) -> str:
    return json.dumps([CALLRESULT, unique_id, payload])


def call_error(unique_id: str, code: str, description: str = "") -> str:
    return json.dumps([CALLERROR, unique_id, code, description, {}])


def parse(raw: str | bytes) -> Message:
    data = json.loads(raw)
    if not isinstance(data, list) or len(data) < 3:
        raise ValueError(f"mensagem OCPP inválida: {raw!r}")
    kind, uid = data[0], data[1]
    if kind == CALL:
        return Message(CALL, uid, action=data[2], payload=data[3] if len(data) > 3 else {})
    if kind == CALLRESULT:
        return Message(CALLRESULT, uid, payload=data[2])
    if kind == CALLERROR:
        return Message(
            CALLERROR,
            uid,
            error_code=data[2],
            error_description=data[3] if len(data) > 3 else "",
            payload=data[4] if len(data) > 4 else {},
        )
    raise ValueError(f"tipo de mensagem desconhecido: {kind}")
