"""Carregador virtual OCPP 1.6J."""

from __future__ import annotations

import asyncio
import base64
import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable

import websockets

from . import protocol

log = logging.getLogger("ocpp_sim")


class CallError(Exception):
    def __init__(self, code: str, description: str = ""):
        super().__init__(f"{code}: {description}")
        self.code = code


@dataclass
class Connector:
    id: int
    status: str = "Available"
    transaction_id: int | None = None
    id_tag: str | None = None
    meter_wh: float = 0.0
    stop_requested: asyncio.Event = field(default_factory=asyncio.Event)
    task: asyncio.Task | None = None


class ChargePoint:
    """Um ponto de recarga conectado a um CSMS.

    `speed` acelera o relógio simulado: com speed=60, um minuto simulado dura um
    segundo real, e os timestamps enviados ao CSMS seguem o relógio simulado.
    """

    def __init__(
        self,
        charge_point_id: str,
        url: str,
        *,
        password: str | None = None,
        vendor: str = "Mobility",
        model: str = "OCPP-Sim",
        serial: str | None = None,
        firmware: str = "1.0.0",
        power_kw: float = 7.4,
        connectors: int = 1,
        speed: float = 1.0,
        meter_interval: int = 60,
        default_energy_kwh: float = 10.0,
    ):
        self.id = charge_point_id
        self.url = url.rstrip("/") + "/" + charge_point_id
        self.password = password
        self.vendor = vendor
        self.model = model
        self.serial = serial or charge_point_id
        self.firmware = firmware
        self.power_kw = power_kw
        self.speed = speed
        self.default_energy_kwh = default_energy_kwh
        self.connectors = {i: Connector(i) for i in range(1, connectors + 1)}
        self.config: dict[str, str] = {
            "HeartbeatInterval": "300",
            "MeterValueSampleInterval": str(meter_interval),
            "NumberOfConnectors": str(connectors),
            "AuthorizeRemoteTxRequests": "false",
            "MeterValuesSampledData": "Energy.Active.Import.Register,Power.Active.Import",
        }
        self.readonly = {"NumberOfConnectors"}
        self.clock = datetime.now(timezone.utc)
        self.sent: list[tuple[str, dict]] = []  # histórico de CALLs enviados (útil em testes)
        self._ws = None
        self._pending: dict[str, asyncio.Future] = {}
        self._tasks: list[asyncio.Task] = []
        self._handlers: dict[str, Callable[[dict], Awaitable[tuple[dict, Callable | None]]]] = {
            "RemoteStartTransaction": self._on_remote_start,
            "RemoteStopTransaction": self._on_remote_stop,
            "Reset": self._on_reset,
            "ChangeAvailability": self._on_change_availability,
            "GetConfiguration": self._on_get_configuration,
            "ChangeConfiguration": self._on_change_configuration,
            "TriggerMessage": self._on_trigger_message,
            "UnlockConnector": self._on_unlock,
            "ClearCache": self._on_simple_accept,
            "DataTransfer": self._on_data_transfer,
        }

    # ---------- relógio simulado ----------

    def now(self) -> str:
        return self.clock.isoformat(timespec="seconds").replace("+00:00", "Z")

    async def sleep(self, sim_seconds: float) -> None:
        await asyncio.sleep(sim_seconds / self.speed)
        self.clock += timedelta(seconds=sim_seconds)

    # ---------- conexão ----------

    async def connect(self) -> None:
        headers = {}
        if self.password:
            token = base64.b64encode(f"{self.id}:{self.password}".encode()).decode()
            headers["Authorization"] = f"Basic {token}"
        self._ws = await websockets.connect(
            self.url, subprotocols=["ocpp1.6"], additional_headers=headers, open_timeout=15
        )
        log.info("conectado a %s (subprotocolo %s)", self.url, self._ws.subprotocol)
        self._tasks.append(asyncio.create_task(self._reader()))

    async def close(self) -> None:
        for t in self._tasks:
            t.cancel()
        for c in self.connectors.values():
            if c.task:
                c.task.cancel()
        if self._ws:
            await self._ws.close()

    async def _reader(self) -> None:
        async for raw in self._ws:
            try:
                msg = protocol.parse(raw)
            except ValueError as e:
                log.warning("%s", e)
                continue
            if msg.type == protocol.CALL:
                asyncio.create_task(self._dispatch(msg))
            else:
                fut = self._pending.pop(msg.unique_id, None)
                if fut and not fut.done():
                    if msg.type == protocol.CALLRESULT:
                        fut.set_result(msg.payload)
                    else:
                        fut.set_exception(CallError(msg.error_code, msg.error_description))

    async def call(self, action: str, payload: dict[str, Any], timeout: float = 30) -> dict:
        uid = protocol.new_id()
        fut = asyncio.get_running_loop().create_future()
        self._pending[uid] = fut
        self.sent.append((action, payload))
        log.info("→ %s %s", action, payload)
        await self._ws.send(protocol.call(action, payload, uid))
        result = await asyncio.wait_for(fut, timeout)
        log.info("← %s %s", action, result)
        return result

    async def _dispatch(self, msg: protocol.Message) -> None:
        log.info("⇐ %s %s", msg.action, msg.payload)
        handler = self._handlers.get(msg.action)
        if not handler:
            await self._ws.send(protocol.call_error(msg.unique_id, "NotImplemented", msg.action))
            return
        try:
            payload, after = await handler(msg.payload or {})
        except Exception as e:  # noqa: BLE001 - devolve erro ao CSMS em vez de derrubar o simulador
            await self._ws.send(protocol.call_error(msg.unique_id, "InternalError", str(e)))
            return
        await self._ws.send(protocol.call_result(msg.unique_id, payload))
        log.info("⇒ %s %s", msg.action, payload)
        if after:
            asyncio.create_task(after())

    # ---------- mensagens do carregador ----------

    async def boot(self) -> dict:
        res = await self.call(
            "BootNotification",
            {
                "chargePointVendor": self.vendor,
                "chargePointModel": self.model,
                "chargePointSerialNumber": self.serial,
                "firmwareVersion": self.firmware,
            },
        )
        if res.get("interval"):
            self.config["HeartbeatInterval"] = str(res["interval"])
        if res.get("status") != "Accepted":
            raise CallError("BootRejected", f"status={res.get('status')}")
        self._tasks.append(asyncio.create_task(self._heartbeat_loop()))
        for c in self.connectors.values():
            await self.status(c.id, c.status)
        return res

    async def _heartbeat_loop(self) -> None:
        while True:
            await asyncio.sleep(int(self.config["HeartbeatInterval"]) / self.speed)
            await self.call("Heartbeat", {})

    async def status(self, connector_id: int, status: str, error_code: str = "NoError") -> None:
        if connector_id in self.connectors:
            self.connectors[connector_id].status = status
        await self.call(
            "StatusNotification",
            {"connectorId": connector_id, "errorCode": error_code, "status": status, "timestamp": self.now()},
        )

    async def meter_values(self, c: Connector, power_w: float) -> None:
        payload: dict[str, Any] = {
            "connectorId": c.id,
            "meterValue": [
                {
                    "timestamp": self.now(),
                    "sampledValue": [
                        {"value": f"{c.meter_wh:.0f}", "measurand": "Energy.Active.Import.Register", "unit": "Wh"},
                        {"value": f"{power_w:.0f}", "measurand": "Power.Active.Import", "unit": "W"},
                    ],
                }
            ],
        }
        if c.transaction_id is not None:
            payload["transactionId"] = c.transaction_id
        await self.call("MeterValues", payload)

    # ---------- sessão de recarga ----------

    async def charge(
        self,
        connector_id: int = 1,
        id_tag: str = "SIM-TAG-001",
        *,
        energy_kwh: float | None = None,
        idle_minutes: float = 0,
        fault_after_kwh: float | None = None,
        authorize: bool = True,
    ) -> float:
        """Executa uma sessão completa e devolve a energia entregue em kWh."""
        c = self.connectors[connector_id]
        if c.transaction_id is not None:
            raise RuntimeError(f"conector {connector_id} já tem transação ativa")
        target_wh = (energy_kwh or self.default_energy_kwh) * 1000
        c.stop_requested.clear()

        await self.status(c.id, "Preparing")
        if authorize:
            auth = await self.call("Authorize", {"idTag": id_tag})
            if auth["idTagInfo"]["status"] != "Accepted":
                log.warning("idTag %s recusada: %s", id_tag, auth["idTagInfo"]["status"])
                await self.status(c.id, "Available")
                return 0.0

        start_wh = c.meter_wh
        res = await self.call(
            "StartTransaction",
            {"connectorId": c.id, "idTag": id_tag, "meterStart": round(start_wh), "timestamp": self.now()},
        )
        if res["idTagInfo"]["status"] != "Accepted":
            log.warning("StartTransaction recusada: %s", res["idTagInfo"]["status"])
            await self.status(c.id, "Available")
            return 0.0
        c.transaction_id, c.id_tag = res["transactionId"], id_tag
        await self.status(c.id, "Charging")

        reason = "Local"
        interval = int(self.config["MeterValueSampleInterval"])
        while c.meter_wh - start_wh < target_wh:
            if c.stop_requested.is_set():
                reason = "Remote"
                break
            step = min(interval, (target_wh - (c.meter_wh - start_wh)) / (self.power_kw * 1000) * 3600)
            await self.sleep(step)
            c.meter_wh += self.power_kw * 1000 * step / 3600
            if fault_after_kwh is not None and c.meter_wh - start_wh >= fault_after_kwh * 1000:
                await self.status(c.id, "Faulted", error_code="GroundFailure")
                reason = "Other"
                break
            await self.meter_values(c, self.power_kw * 1000)

        if reason == "Local" and idle_minutes > 0:
            # veículo carregado mas ainda plugado: o tempo que o CSMS usa para ociosidade
            await self.status(c.id, "SuspendedEV")
            remaining = idle_minutes * 60
            while remaining > 0 and not c.stop_requested.is_set():
                step = min(interval, remaining)
                await self.sleep(step)
                remaining -= step
                await self.meter_values(c, 0)
            if c.stop_requested.is_set():
                reason = "Remote"

        await self.call(
            "StopTransaction",
            {
                "transactionId": c.transaction_id,
                "idTag": id_tag,
                "meterStop": round(c.meter_wh),
                "timestamp": self.now(),
                "reason": reason,
            },
        )
        delivered = (c.meter_wh - start_wh) / 1000
        c.transaction_id, c.id_tag = None, None
        if c.status != "Faulted":
            await self.status(c.id, "Finishing")
            await self.status(c.id, "Available")
        log.info("sessão encerrada no conector %s: %.2f kWh (%s)", c.id, delivered, reason)
        return delivered

    # ---------- comandos do CSMS ----------

    async def _on_remote_start(self, p: dict):
        cid = p.get("connectorId") or next(
            (c.id for c in self.connectors.values() if c.status == "Available"), None
        )
        c = self.connectors.get(cid) if cid else None
        if not c or c.status not in ("Available", "Preparing") or c.transaction_id is not None:
            return {"status": "Rejected"}, None

        async def start():
            c.task = asyncio.current_task()
            await self.charge(c.id, p["idTag"], authorize=self.config["AuthorizeRemoteTxRequests"] == "true")

        return {"status": "Accepted"}, start

    async def _on_remote_stop(self, p: dict):
        for c in self.connectors.values():
            if c.transaction_id == p.get("transactionId"):
                c.stop_requested.set()
                return {"status": "Accepted"}, None
        return {"status": "Rejected"}, None

    async def _on_reset(self, p: dict):
        async def reboot():
            for c in self.connectors.values():
                c.stop_requested.set()
            await self.sleep(5)
            await self.boot()

        return {"status": "Accepted"}, reboot

    async def _on_change_availability(self, p: dict):
        cid, kind = p.get("connectorId", 0), p.get("type")
        new = "Available" if kind == "Operative" else "Unavailable"
        targets = list(self.connectors.values()) if cid == 0 else [self.connectors.get(cid)]
        if None in targets:
            return {"status": "Rejected"}, None
        if any(c.transaction_id is not None for c in targets):
            return {"status": "Scheduled"}, None

        async def apply():
            for c in targets:
                await self.status(c.id, new)

        return {"status": "Accepted"}, apply

    async def _on_get_configuration(self, p: dict):
        keys = p.get("key") or list(self.config)
        known = [{"key": k, "readonly": k in self.readonly, "value": self.config[k]} for k in keys if k in self.config]
        unknown = [k for k in keys if k not in self.config]
        res: dict[str, Any] = {"configurationKey": known}
        if unknown:
            res["unknownKey"] = unknown
        return res, None

    async def _on_change_configuration(self, p: dict):
        key = p.get("key")
        if key not in self.config:
            return {"status": "NotSupported"}, None
        if key in self.readonly:
            return {"status": "Rejected"}, None
        self.config[key] = str(p.get("value"))
        return {"status": "Accepted"}, None

    async def _on_trigger_message(self, p: dict):
        req, cid = p.get("requestedMessage"), p.get("connectorId")
        if req == "BootNotification":
            after = self.boot
        elif req == "Heartbeat":
            async def after():
                await self.call("Heartbeat", {})
        elif req == "StatusNotification":
            async def after():
                for c in self.connectors.values():
                    if cid in (None, c.id):
                        await self.status(c.id, c.status)
        elif req == "MeterValues":
            async def after():
                for c in self.connectors.values():
                    if cid in (None, c.id):
                        await self.meter_values(c, self.power_kw * 1000 if c.status == "Charging" else 0)
        else:
            return {"status": "NotImplemented"}, None
        return {"status": "Accepted"}, after

    async def _on_unlock(self, p: dict):
        return {"status": "Unlocked"}, None

    async def _on_simple_accept(self, p: dict):
        return {"status": "Accepted"}, None

    async def _on_data_transfer(self, p: dict):
        return {"status": "UnknownVendorId"}, None
