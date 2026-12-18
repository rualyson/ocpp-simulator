"""CSMS mínimo para testar o simulador sem depender de um servidor real."""

from __future__ import annotations

import asyncio
import itertools
import logging
from datetime import datetime, timezone

import websockets

from . import protocol

log = logging.getLogger("ocpp_sim.csms")


class MockCSMS:
    def __init__(self, host: str = "127.0.0.1", port: int = 9000, blocked_tags: set[str] | None = None):
        self.host, self.port = host, port
        self.blocked_tags = blocked_tags or set()
        self.received: list[tuple[str, str, dict]] = []  # (charge_point_id, action, payload)
        self.connections: dict[str, object] = {}
        self._tx = itertools.count(1)
        self._pending: dict[str, asyncio.Future] = {}
        self._server = None

    async def start(self) -> "MockCSMS":
        self._server = await websockets.serve(
            self._handle, self.host, self.port, subprotocols=["ocpp1.6"]
        )
        self.port = self._server.sockets[0].getsockname()[1]
        return self

    async def stop(self) -> None:
        self._server.close()
        await self._server.wait_closed()

    @property
    def url(self) -> str:
        return f"ws://{self.host}:{self.port}/ocpp"

    def actions(self, cp_id: str | None = None) -> list[str]:
        return [a for c, a, _ in self.received if cp_id in (None, c)]

    async def send_call(self, cp_id: str, action: str, payload: dict, timeout: float = 10) -> dict:
        uid = protocol.new_id()
        fut = asyncio.get_running_loop().create_future()
        self._pending[uid] = fut
        await self.connections[cp_id].send(protocol.call(action, payload, uid))
        return await asyncio.wait_for(fut, timeout)

    def _reply(self, action: str, p: dict) -> dict:
        now = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
        if action == "BootNotification":
            return {"status": "Accepted", "currentTime": now, "interval": 300}
        if action == "Heartbeat":
            return {"currentTime": now}
        if action == "Authorize":
            ok = p.get("idTag") not in self.blocked_tags
            return {"idTagInfo": {"status": "Accepted" if ok else "Blocked"}}
        if action == "StartTransaction":
            ok = p.get("idTag") not in self.blocked_tags
            return {"transactionId": next(self._tx), "idTagInfo": {"status": "Accepted" if ok else "Blocked"}}
        if action == "StopTransaction":
            return {"idTagInfo": {"status": "Accepted"}}
        return {}  # StatusNotification, MeterValues, etc.

    async def _handle(self, ws) -> None:
        cp_id = ws.request.path.rstrip("/").rsplit("/", 1)[-1]
        self.connections[cp_id] = ws
        log.info("carregador %s conectado", cp_id)
        async for raw in ws:
            msg = protocol.parse(raw)
            if msg.type == protocol.CALL:
                self.received.append((cp_id, msg.action, msg.payload))
                await ws.send(protocol.call_result(msg.unique_id, self._reply(msg.action, msg.payload)))
            else:
                fut = self._pending.pop(msg.unique_id, None)
                if fut and not fut.done():
                    fut.set_result(msg.payload if msg.type == protocol.CALLRESULT else {"error": msg.error_code})


async def serve_forever(host: str, port: int) -> None:
    csms = await MockCSMS(host, port).start()
    print(f"CSMS de teste ouvindo em {csms.url}/<charge_point_id>")
    await asyncio.Future()
