"""Prova la lettura dei contatori di energia elettrica della centralina.

    python3 -I tests/prova_contatori_energia.py

Niente pytest e niente dipendenze: basta Python. Esce 0 se tutto passa.

Stessa tecnica di prova_riapplica_spinte.py: stub minimi in sys.modules per gli
import di Home Assistant, e api.py / coordinator.py caricati sotto un pacchetto
sintetico per evitare __init__.py. I metodi sotto prova sono quelli veri.

I DATI. Il primo scenario usa i frammenti veri dei file della centralina di
casa (telegea.tar, 04/12/2026): la voce Counter1 di .info.json, la riga
"Counter 1" di reg_list.txt e i "counters" di friendly_names.json. Sul campo il
registro mod 2 reg 1 valeva 54228, cioe' 5422,8 kWh con il divisore 10.

COSA PROVA E COSA NO. Prova il riconoscimento dei contatori dai file e il
passaggio dei valori letti ai totali. NON prova la lettura HTTP del registro,
che e' la stessa async_read_registers delle zone, ne' l'entita' sensore.
"""

import json
import sys
import types
import typing
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
if not (REPO / "custom_components" / "termogea" / "api.py").exists():
    raise SystemExit(f"repo non trovato in {REPO}")


def _stub(nome, **attrs):
    m = types.ModuleType(nome)
    m.__path__ = []
    for k, v in attrs.items():
        setattr(m, k, v)
    sys.modules[nome] = m
    return m


class _Coordinatore(typing.Generic[typing.TypeVar("T")]):
    def __init__(self, *a, **k):
        pass


_stub("homeassistant")
_stub("homeassistant.core", HomeAssistant=object, callback=lambda f: f)
_stub("homeassistant.helpers")
_stub(
    "homeassistant.helpers.update_coordinator",
    DataUpdateCoordinator=_Coordinatore,
    UpdateFailed=Exception,
)
class _Platform:
    CLIMATE = "climate"
    SENSOR = "sensor"
    SWITCH = "switch"
    BINARY_SENSOR = "binary_sensor"
    SELECT = "select"


_stub("homeassistant.const", Platform=_Platform, UnitOfTemperature=object, PERCENTAGE="%")
_stub("aiohttp", ClientError=Exception, ClientSession=object, ClientTimeout=object)
# policy.py, importato da coordinator.py, vuole dt_util e voluptuous: qui non
# servono, bastano i nomi.
_stub("homeassistant.util")
_stub("homeassistant.util.dt")
_stub("voluptuous", Schema=object, Required=object, Optional=object, All=object,
      Coerce=object, Range=object, In=object, Invalid=Exception)

import importlib  # noqa: E402

_pkg = types.ModuleType("termog")
_pkg.__path__ = [str(REPO / "custom_components" / "termogea")]
sys.modules["termog"] = _pkg

TermogeaClient = importlib.import_module("termog.api").TermogeaClient
coordinator_mod = importlib.import_module("termog.coordinator")
TermogeaDataUpdateCoordinator = coordinator_mod.TermogeaDataUpdateCoordinator
CHIAVE = coordinator_mod._ENERGY_COUNTERS_KEY

INFO_VERO = json.dumps(
    {
        "card2": {"address": 22, "type": "Compact I/O", "relay2": "Generatore Primario 1"},
        "Counter1": {
            "type": "Contatore di energia elettrica 1",
            "divisor": 10,
            "address": 12,
            "pin_name": "IO1",
            "cop_energy": "NO",
        },
        "zone1": {"modbussensoraddress": 41},
    }
)
REG_LIST_VERO = (
    "Selected\tSlave address\tAddress\tName\tDivisor\tRegister type\tSigned\tSize\n"
    "SI\t10\t99\tSeason\t1\tR\tU\t16\n"
    "SI\t2\t1\tCounter 1\t1\tR\tU\t32\n"
    "SI\t5\t2\tZone1 SP temp\t10\tRW\tS\t16\n"
)
FRIENDLY_VERO = json.dumps(
    {"counters": [{"name": "counter_1", "header": "Contatore di energia elettrica 1"}]}
)

fallite = 0


def verifica(cond, messaggio):
    global fallite
    if cond:
        print(f"  ok   {messaggio}")
    else:
        fallite += 1
        print(f"  FAIL {messaggio}")


catalogo = TermogeaClient._parse_reg_list(REG_LIST_VERO)

print("impianto di casa: un contatore di energia elettrica")
contatori = TermogeaClient._parse_energy_counters(INFO_VERO, catalogo, FRIENDLY_VERO)
verifica(len(contatori) == 1, "un solo contatore trovato")
c = contatori[0]
verifica(c.counter_id == "counter_1", f"id counter_1 (trovato {c.counter_id})")
verifica(c.name == "Contatore di energia elettrica 1", f"nome dalla centralina ({c.name})")
verifica((c.register.mod, c.register.reg) == (2, 1), "registro mod 2 reg 1")
verifica(c.register.scale == 10.0, "divisore 10 da .info.json, non l'1 del catalogo")
verifica(c.register.precision == 1, "un decimale")
# Stessa formula di async_read_registers.
valore = round(float(54228) / c.register.scale, c.register.precision)
verifica(valore == 5422.8, f"54228 grezzo -> 5422,8 kWh (ottenuto {valore})")

print("secondo contatore, gas e contatore senza divisore")
info = json.loads(INFO_VERO)
info["Counter2"] = {"type": "Contatore di energia elettrica 2", "divisor": 100}
info["Counter3"] = {"type": "Contatore gas 1", "divisor": 1}
info["Counter4"] = {"type": "Contatore di energia elettrica 4"}
friendly = {
    "counters": [
        {"name": "counter_1", "header": "Contatore di energia elettrica 1"},
        {"name": "counter_3", "header": "Pompa di calore"},
    ]
}
contatori = TermogeaClient._parse_energy_counters(
    json.dumps(info), catalogo, json.dumps(friendly)
)
ids = [x.counter_id for x in contatori]
verifica(ids == ["counter_1", "counter_3"], f"solo i due elettrici con divisore ({ids})")
secondo = contatori[1]
verifica(
    (secondo.register.mod, secondo.register.reg) == (2, 3),
    "il secondo contatore e' Counter 3 (32 bit, due indirizzi)",
)
verifica(secondo.register.scale == 100.0 and secondo.register.precision == 2, "divisore 100, due decimali")
verifica(secondo.name == "Pompa di calore", "nome dato dall'utente in friendly_names.json")

print("file assenti o rovinati")
verifica(TermogeaClient._parse_energy_counters(None, catalogo) == [], ".info.json assente")
verifica(TermogeaClient._parse_energy_counters("{rotto", catalogo) == [], ".info.json non JSON")
verifica(TermogeaClient._parse_energy_counters("[]", catalogo) == [], ".info.json non oggetto")
verifica(
    len(TermogeaClient._parse_energy_counters(INFO_VERO, catalogo, "{rotto")) == 1,
    "friendly_names.json rovinato non toglie il contatore",
)


class Finto:
    """Oggetto minimo con i soli attributi che i metodi sotto prova toccano."""

    def __init__(self, contatori):
        self.zones = []
        self.energy_counters = contatori
        self.energy_values = {}
        self.outdoor_temperature = None

    collect = TermogeaDataUpdateCoordinator._collect_reads
    aggiorna = TermogeaDataUpdateCoordinator._update_energy_values


print("coordinator: lettura nel batch e totali")
contatori = TermogeaClient._parse_energy_counters(INFO_VERO, catalogo, FRIENDLY_VERO)
f = Finto(contatori)
letture = f.collect()
verifica(
    letture == [(CHIAVE, "counter_1", contatori[0].register)],
    "il contatore entra nelle letture del ciclo",
)
f.aggiorna({(CHIAVE, "counter_1"): (54228, 5422.8)})
verifica(f.energy_values == {"counter_1": 5422.8}, "totale aggiornato dalla lettura")
f.aggiorna({})
verifica(f.energy_values == {"counter_1": 5422.8}, "lettura mancante: resta l'ultimo totale")
f.aggiorna({(CHIAVE, "counter_1"): (None, None)})
verifica(f.energy_values == {"counter_1": 5422.8}, "lettura nulla: resta l'ultimo totale")
f.aggiorna({(CHIAVE, "counter_1"): (54231, 5423.1)})
verifica(f.energy_values == {"counter_1": 5423.1}, "il totale avanza")

if fallite:
    print(f"\n{fallite} verifiche fallite")
    raise SystemExit(1)
print("\ntutto ok")
