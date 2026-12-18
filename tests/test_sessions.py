import asyncio

import pytest

from ocpp_sim import ChargePoint, MockCSMS


@pytest.fixture
async def csms():
    server = await MockCSMS(port=0, blocked_tags={"BLOQUEADA"}).start()
    yield server
    await server.stop()


async def make_cp(csms, cp_id="CP-1", **kw):
    cp = ChargePoint(cp_id, csms.url, speed=100_000, meter_interval=60, power_kw=22, **kw)
    await cp.connect()
    await cp.boot()
    return cp


def payloads(csms, action):
    return [p for _, a, p in csms.received if a == action]


async def test_sessao_normal_entrega_energia_pedida(csms):
    cp = await make_cp(csms)
    delivered = await cp.charge(1, "TAG-1", energy_kwh=10)
    await cp.close()

    assert delivered == pytest.approx(10, abs=0.001)
    seq = [a for a in csms.actions() if a not in ("MeterValues", "Heartbeat")]
    assert seq == [
        "BootNotification",
        "StatusNotification",
        "StatusNotification",  # Preparing
        "Authorize",
        "StartTransaction",
        "StatusNotification",  # Charging
        "StopTransaction",
        "StatusNotification",  # Finishing
        "StatusNotification",  # Available
    ]
    stop = payloads(csms, "StopTransaction")[0]
    start = payloads(csms, "StartTransaction")[0]
    assert stop["meterStop"] - start["meterStart"] == 10_000
    assert stop["reason"] == "Local"
    statuses = [p["status"] for p in payloads(csms, "StatusNotification")]
    assert statuses == ["Available", "Preparing", "Charging", "Finishing", "Available"]


async def test_medidor_e_relogio_simulado_sao_coerentes(csms):
    cp = await make_cp(csms)
    await cp.charge(1, "TAG-1", energy_kwh=11)  # 22 kW -> 30 min simulados
    await cp.close()

    start = payloads(csms, "StartTransaction")[0]["timestamp"]
    stop = payloads(csms, "StopTransaction")[0]["timestamp"]
    from datetime import datetime

    minutes = (datetime.fromisoformat(stop.replace("Z", "+00:00")) - datetime.fromisoformat(start.replace("Z", "+00:00"))).total_seconds() / 60
    assert minutes == pytest.approx(30, abs=1)
    readings = [int(p["meterValue"][0]["sampledValue"][0]["value"]) for p in payloads(csms, "MeterValues")]
    assert readings == sorted(readings)


async def test_ociosidade_mantem_suspendedev_sem_consumo(csms):
    cp = await make_cp(csms)
    delivered = await cp.charge(1, "TAG-1", energy_kwh=5, idle_minutes=20)
    await cp.close()

    assert delivered == pytest.approx(5, abs=0.001)
    statuses = [p["status"] for p in payloads(csms, "StatusNotification")]
    assert "SuspendedEV" in statuses
    idle_power = [
        p["meterValue"][0]["sampledValue"][1]["value"] for p in payloads(csms, "MeterValues")
    ][-20:]
    assert set(idle_power) == {"0"}


async def test_falha_encerra_com_faulted(csms):
    cp = await make_cp(csms)
    delivered = await cp.charge(1, "TAG-1", energy_kwh=10, fault_after_kwh=4)
    await cp.close()

    assert 4 <= delivered < 10
    faulted = [p for p in payloads(csms, "StatusNotification") if p["status"] == "Faulted"]
    assert faulted and faulted[0]["errorCode"] == "GroundFailure"
    assert payloads(csms, "StopTransaction")[0]["reason"] == "Other"


async def test_tag_bloqueada_nao_inicia_transacao(csms):
    cp = await make_cp(csms)
    delivered = await cp.charge(1, "BLOQUEADA")
    await cp.close()

    assert delivered == 0
    assert "StartTransaction" not in csms.actions()


async def test_remote_start_e_remote_stop(csms):
    cp = ChargePoint("CP-R", csms.url, speed=200, meter_interval=60, power_kw=7.4, default_energy_kwh=50)
    await cp.connect()
    await cp.boot()

    res = await csms.send_call("CP-R", "RemoteStartTransaction", {"idTag": "APP-1", "connectorId": 1})
    assert res == {"status": "Accepted"}
    for _ in range(100):
        if cp.connectors[1].transaction_id:
            break
        await asyncio.sleep(0.02)
    tx = cp.connectors[1].transaction_id
    assert tx is not None

    res = await csms.send_call("CP-R", "RemoteStopTransaction", {"transactionId": tx})
    assert res == {"status": "Accepted"}
    for _ in range(200):
        if payloads(csms, "StopTransaction"):
            break
        await asyncio.sleep(0.02)
    await cp.close()

    stop = payloads(csms, "StopTransaction")[0]
    assert stop["transactionId"] == tx and stop["reason"] == "Remote"
    assert "Authorize" not in csms.actions()  # AuthorizeRemoteTxRequests=false


async def test_configuracao_e_comando_desconhecido(csms):
    cp = await make_cp(csms)

    res = await csms.send_call("CP-1", "GetConfiguration", {"key": ["HeartbeatInterval", "Inexistente"]})
    assert res["configurationKey"][0]["value"] == "300"
    assert res["unknownKey"] == ["Inexistente"]
    assert (await csms.send_call("CP-1", "ChangeConfiguration", {"key": "MeterValueSampleInterval", "value": "30"}))["status"] == "Accepted"
    assert cp.config["MeterValueSampleInterval"] == "30"
    assert (await csms.send_call("CP-1", "ChangeConfiguration", {"key": "NumberOfConnectors", "value": "9"}))["status"] == "Rejected"
    assert (await csms.send_call("CP-1", "GetDiagnostics", {"location": "ftp://x"})) == {"error": "NotImplemented"}
    await cp.close()


async def test_trigger_status_notification(csms):
    cp = await make_cp(csms)
    before = len(payloads(csms, "StatusNotification"))
    res = await csms.send_call("CP-1", "TriggerMessage", {"requestedMessage": "StatusNotification"})
    assert res == {"status": "Accepted"}
    for _ in range(50):
        if len(payloads(csms, "StatusNotification")) > before:
            break
        await asyncio.sleep(0.02)
    await cp.close()
    assert len(payloads(csms, "StatusNotification")) == before + 1
