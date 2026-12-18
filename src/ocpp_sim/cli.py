"""Linha de comando: ocpp-sim e ocpp-sim-csms."""

from __future__ import annotations

import argparse
import asyncio
import logging
import os

from .charger import ChargePoint
from .mock_csms import serve_forever

SCENARIOS = {
    "charge": "sessão normal: autoriza, recarrega a energia pedida e encerra",
    "idle": "recarga seguida de tempo plugado sem consumir (ociosidade)",
    "fault": "falha (GroundFailure) no meio da recarga",
    "remote": "fica disponível e só recarrega quando o CSMS manda RemoteStartTransaction",
}


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="ocpp-sim",
        description="Simulador de carregador de veículo elétrico OCPP 1.6J.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="cenários:\n" + "\n".join(f"  {k:<8} {v}" for k, v in SCENARIOS.items()),
    )
    p.add_argument("url", help="endpoint OCPP do CSMS, sem o ID (ex.: ws://localhost:9000/ocpp)")
    p.add_argument("--id", default="SIM-0001", help="Charge Box ID (padrão: SIM-0001)")
    p.add_argument("--password", default=os.getenv("OCPP_PASSWORD"), help="senha Basic Auth (ou OCPP_PASSWORD)")
    p.add_argument("--scenario", choices=SCENARIOS, default="charge")
    p.add_argument("--id-tag", default="SIM-TAG-001", help="idTag usada na recarga")
    p.add_argument("--energy", type=float, default=10.0, help="energia por sessão em kWh (padrão: 10)")
    p.add_argument("--power", type=float, default=7.4, help="potência em kW (padrão: 7.4)")
    p.add_argument("--idle", type=float, default=30, help="minutos de ociosidade no cenário idle (padrão: 30)")
    p.add_argument("--connectors", type=int, default=1)
    p.add_argument("--speed", type=float, default=60, help="aceleração do relógio (padrão: 60x)")
    p.add_argument("--meter-interval", type=int, default=60, help="segundos simulados entre MeterValues")
    p.add_argument("--vendor", default="Mobility")
    p.add_argument("--model", default="OCPP-Sim")
    p.add_argument("--stay", action="store_true", help="continua conectado após o cenário")
    p.add_argument("-q", "--quiet", action="store_true")
    return p


async def run(args: argparse.Namespace) -> None:
    cp = ChargePoint(
        args.id,
        args.url,
        password=args.password,
        vendor=args.vendor,
        model=args.model,
        power_kw=args.power,
        connectors=args.connectors,
        speed=args.speed,
        meter_interval=args.meter_interval,
        default_energy_kwh=args.energy,
    )
    await cp.connect()
    try:
        await cp.boot()
        if args.scenario == "charge":
            await cp.charge(1, args.id_tag, energy_kwh=args.energy)
        elif args.scenario == "idle":
            await cp.charge(1, args.id_tag, energy_kwh=args.energy, idle_minutes=args.idle)
        elif args.scenario == "fault":
            await cp.charge(1, args.id_tag, energy_kwh=args.energy, fault_after_kwh=args.energy / 2)
        if args.scenario == "remote" or args.stay:
            print("aguardando comandos do CSMS (Ctrl+C para sair)")
            await asyncio.Future()
    finally:
        await cp.close()


def main() -> None:
    args = build_parser().parse_args()
    logging.basicConfig(
        level=logging.WARNING if args.quiet else logging.INFO,
        format="%(asctime)s %(message)s",
        datefmt="%H:%M:%S",
    )
    try:
        asyncio.run(run(args))
    except KeyboardInterrupt:
        pass


def csms_main() -> None:
    p = argparse.ArgumentParser(prog="ocpp-sim-csms", description="CSMS de teste local (aceita tudo).")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=9000)
    args = p.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S")
    try:
        asyncio.run(serve_forever(args.host, args.port))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
