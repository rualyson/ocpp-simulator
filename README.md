# ⚡ ocpp-simulator

Simulador de carregador de veículo elétrico **OCPP 1.6J** para testar CSMS (sistemas de gestão de eletropostos) sem precisar de um carregador físico.

> EV charger simulator (OCPP 1.6J over WebSocket) to test any CSMS from the command line or from Python tests.

- Sessões completas: `Authorize` → `StartTransaction` → `MeterValues` → `StopTransaction`, com `StatusNotification` em cada etapa
- Relógio acelerado: uma recarga de 1 hora roda em 1 minuto, e os timestamps enviados ao CSMS seguem o tempo simulado
- Cenários prontos: recarga normal, **ociosidade** (carro carregado e ainda plugado), **falha** no meio da sessão e **início remoto** pelo app
- Responde aos comandos do CSMS: `RemoteStart/StopTransaction`, `Reset`, `ChangeAvailability`, `Get/ChangeConfiguration`, `TriggerMessage`, `UnlockConnector`, `ClearCache`
- Basic Auth (Security Profile 1), vários conectores
- CSMS de teste embutido, para rodar e testar tudo localmente
- Uma dependência só (`websockets`)

## Instalação

```bash
pip install git+https://github.com/rualyson/ocpp-simulator
```

Requer Python 3.10+.

## Uso rápido

Em um terminal, suba o CSMS de teste:

```bash
ocpp-sim-csms --port 9000
```

Em outro, rode uma recarga de 10 kWh a 7,4 kW (cerca de 81 minutos simulados, em pouco mais de 1 minuto real):

```bash
ocpp-sim ws://localhost:9000/ocpp --id SIM-0001 --energy 10
```

Contra o seu CSMS, com senha:

```bash
OCPP_PASSWORD=segredo ocpp-sim wss://csms.exemplo.com.br/ocpp --id MEU-CHARGEBOX-ID --scenario idle --idle 45
```

O Charge Box ID é anexado ao final da URL (`wss://csms.exemplo.com.br/ocpp/MEU-CHARGEBOX-ID`), como na maioria dos CSMS.

### Cenários

| Cenário | O que acontece |
|---|---|
| `charge` | Autoriza, recarrega a energia pedida e encerra (`reason: Local`) |
| `idle` | Recarrega e fica em `SuspendedEV`, sem consumo, por `--idle` minutos — útil para testar cobrança de ociosidade |
| `fault` | Na metade da energia, envia `Faulted` com `GroundFailure` e encerra (`reason: Other`) |
| `remote` | Fica `Available` aguardando `RemoteStartTransaction`; encerra no fim da energia ou com `RemoteStopTransaction` |

### Opções principais

| Opção | Padrão | Descrição |
|---|---|---|
| `--id` | `SIM-0001` | Charge Box ID |
| `--password` | `$OCPP_PASSWORD` | Senha Basic Auth |
| `--energy` | `10` | kWh por sessão |
| `--power` | `7.4` | Potência em kW |
| `--speed` | `60` | Aceleração do relógio (1 = tempo real) |
| `--meter-interval` | `60` | Segundos simulados entre `MeterValues` |
| `--connectors` | `1` | Número de conectores |
| `--stay` | | Continua conectado depois do cenário |

`ocpp-sim --help` mostra todas.

## Uso em testes automatizados

```python
from ocpp_sim import ChargePoint, MockCSMS

async def test_recarga():
    csms = await MockCSMS(port=0).start()
    cp = ChargePoint("CP-1", csms.url, speed=100_000, power_kw=22)
    await cp.connect()
    await cp.boot()

    kwh = await cp.charge(1, "TAG-1", energy_kwh=11, idle_minutes=15)

    assert kwh == 11
    assert "StopTransaction" in csms.actions()
    await cp.close()
    await csms.stop()
```

Troque `csms.url` pelo endereço do seu CSMS de homologação para testar o servidor de verdade.

## Desenvolvimento

```bash
pip install -e ".[dev]"
pytest
```

## Roadmap

- OCPP 2.0.1
- Perfis de recarga (`SetChargingProfile`) e curva de potência por SoC
- Reconexão automática e fila offline de transações
- Vários carregadores a partir de um arquivo de configuração

## Licença

MIT — feito por [Rualyson Cavalcante](https://github.com/rualyson) na [Mobility Tech](https://github.com/Mobility-Tec).
