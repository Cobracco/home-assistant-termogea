"""Prova la sonda esterna della centralina.

    python3 -I tests/prova_temperatura_esterna.py

Niente pytest e niente dipendenze: basta Python. Esce 0 se tutto passa.
Stessa tecnica di prova_contatori_energia.py: stub minimi per gli import di
Home Assistant, api.py e coordinator.py caricati sotto un pacchetto sintetico.

I DATI. Frammenti veri dell'archivio della centralina di casa (05/12/2026):
in telegea.conf THC_TOUTD_REG_NAME='Temperature 21' (con spazi in coda) in otto
zone e vuoto nelle altre, THC_TFLOW_REG_NAME='Temperature 22'; in
friendly_names.json "Temperature 21" e' "Sonda Esterna"; in reg_list.txt
"Temperature 21" sta su mod 1 reg 21, divisore 10, con segno. Sul campo il
registro valeva 79, cioe' 7,9 °C (il meteo di Home Assistant dava 5,6 °C).

COSA PROVA E COSA NO. Prova la scelta del registro, il nome, la conversione
con segno e il passaggio nel coordinator. Non prova la lettura HTTP ne'
l'entita' sensore. Il formato con cui command.php restituisce i negativi non
e' stato osservato (fuori c'erano 7,9 °C): la conversione regge entrambi i
casi, 65511 e -25, ed e' quello che si prova qui.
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


class _Platform:
    CLIMATE = "climate"
    SENSOR = "sensor"
    SWITCH = "switch"
    BINARY_SENSOR = "binary_sensor"
    SELECT = "select"


_stub("homeassistant")
_stub("homeassistant.core", HomeAssistant=object, callback=lambda f: f)
_stub("homeassistant.helpers")
_stub(
    "homeassistant.helpers.update_coordinator",
    DataUpdateCoordinator=_Coordinatore,
    UpdateFailed=Exception,
)
_stub("homeassistant.const", Platform=_Platform, UnitOfTemperature=object, PERCENTAGE="%")
_stub("aiohttp", ClientError=Exception, ClientSession=object, ClientTimeout=object)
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
CHIAVE = coordinator_mod._CONTROLLER_KEY
CAMPO = coordinator_mod._FIELD_OUTDOOR_TEMPERATURE

ZONE_CON_SONDA = (4, 5, 6, 7, 8, 9, 10, 11)
CONF_VERO = "[generic]\nMODBUS_REGISTER_LIST='/etc/telegea_mbreg_list.txt'\n\n[thcontrol]\nTHC_TOUTD_REG_NAME=\n"
for n in range(1, 13):
    conf_zona = f"\n[thcontrol_zone{n}]\nTHC_TFLOW_REG_NAME='Temperature 22'\n"
    if n in ZONE_CON_SONDA:
        conf_zona += "THC_TOUTD_REG_NAME='Temperature 21'     \n"
    else:
        conf_zona += "THC_TOUTD_REG_NAME=\n"
    CONF_VERO += conf_zona
CONF_VERO += "\n[tflowcalc]\nTFC_TEXT_REG_NAME=\n"

FRIENDLY_VERO = json.dumps(
    {
        "sensors": [
            {"name": "tsh_temperature_1", "header": "Temperatura Centralina"},
            {"nameDB": "Temperature 21", "name": "temperature_21", "header": "Sonda Esterna", "type": "TEMP"},
            {"nameDB": "Temperature 22", "name": "temperature_22", "header": "Sonda Mandata 1", "type": "TEMP"},
            {"nameDB": "Temperature 91", "name": "Dew point 1", "header": "Temperatura di rugiada 1", "type": "TEMP"},
        ],
        "counters": [],
    }
)
REG_LIST_VERO = (
    "Selected\tSlave address\tAddress\tName\tDivisor\tRegister type\tSigned\tSize\n"
    "SI\t2\t1\tCounter 1\t1\tR\tU\t32\n"
    "NO\t1\t21\tTemperature 21\t10\tR\tS\t16\n"
    "NO\t1\t22\tTemperature 22\t10\tR\tS\t16\n"
)

fallite = 0


def verifica(cond, messaggio):
    global fallite
    if cond:
        print(f"  ok   {messaggio}")
    else:
        fallite += 1
        print(f"  FAIL {messaggio}")


print("impianto di casa: quale registro e con che nome")
scelta = TermogeaClient._outdoor_temperature_register_name(CONF_VERO, FRIENDLY_VERO)
verifica(scelta == ("Temperature 21", "Sonda Esterna"), f"Temperature 21, 'Sonda Esterna' ({scelta})")
sonda = TermogeaClient._resolve_controller_temperature(
    "outdoor_temperature", scelta[0], scelta[1], [REG_LIST_VERO]
)
verifica(sonda is not None, "registro trovato nel catalogo")
verifica((sonda.register.mod, sonda.register.reg) == (1, 21), "mod 1 reg 21")
verifica(sonda.register.scale == 10.0 and sonda.register.precision == 1, "divisore 10, un decimale")
verifica(sonda.signed is True, "con segno, dalla colonna Signed")

print("ripieghi")
verifica(
    TermogeaClient._outdoor_temperature_register_name(None, FRIENDLY_VERO)
    == ("Temperature 21", "Sonda Esterna"),
    "senza telegea.conf: dall'etichetta 'Sonda Esterna'",
)
verifica(
    TermogeaClient._outdoor_temperature_register_name(CONF_VERO, None)
    == ("Temperature 21", "Temperatura esterna"),
    "senza friendly_names.json: nome generico",
)
verifica(
    TermogeaClient._outdoor_temperature_register_name("non e' un ini [", None) is None,
    "telegea.conf rovinato e niente etichette: nessuna sonda",
)
conf_curva = "[tflowcalc]\nTFC_TEXT_REG_NAME='Temperature 23'\n"
verifica(
    TermogeaClient._outdoor_temperature_register_name(conf_curva, None)
    == ("Temperature 23", "Temperatura esterna"),
    "conta anche la sonda della curva climatica",
)
verifica(
    TermogeaClient._resolve_controller_temperature(
        "outdoor_temperature", "Temperature 99", "x", [REG_LIST_VERO]
    )
    is None,
    "registro assente dal catalogo: nessun sensore",
)
catalogo_mb = (
    "Selected\tSlave address\tAddress\tName\tDivisor\tRegister type\tSigned\tSize\n"
    "NO\t1\t23\tTemperature 23\t10\tR\tS\t16\n"
)
trovata = TermogeaClient._resolve_controller_temperature(
    "outdoor_temperature", "Temperature 23", "x", [REG_LIST_VERO, catalogo_mb]
)
verifica(
    trovata is not None and trovata.register.reg == 23,
    "cerca nei cataloghi successivi",
)

print("conversione in °C")
conv = TermogeaDataUpdateCoordinator._controller_temperature_value
casi = [
    (79, 7.9, "79 -> 7,9 °C (letto il 05/12)"),
    (0, 0.0, "0 -> 0,0 °C"),
    (65511, -2.5, "65511 senza segno -> -2,5 °C"),
    (-25, -2.5, "-25 gia' con segno -> -2,5 °C"),
    (32767, 3276.7, "32767 resta positivo"),
    (65535, None, "65535 -> non disponibile (\"--\" per la centralina)"),
    (-1, None, "-1 -> non disponibile"),
    (None, None, "lettura nulla -> non disponibile"),
]
for raw, atteso, messaggio in casi:
    verifica(conv(sonda, raw) == atteso, f"{messaggio} (ottenuto {conv(sonda, raw)})")


class Finto:
    def __init__(self, sonda):
        self.zones = []
        self.energy_counters = []
        self.outdoor_temperature = sonda
        self.outdoor_temperature_value = None

    collect = TermogeaDataUpdateCoordinator._collect_reads
    aggiorna = TermogeaDataUpdateCoordinator._update_outdoor_temperature
    _controller_temperature_value = staticmethod(conv)


print("coordinator")
f = Finto(sonda)
verifica(f.collect() == [(CHIAVE, CAMPO, sonda.register)], "la sonda entra nelle letture del ciclo")
f.aggiorna({(CHIAVE, CAMPO): (79, 7.9)})
verifica(f.outdoor_temperature_value == 7.9, "valore aggiornato")
f.aggiorna({})
verifica(f.outdoor_temperature_value == 7.9, "richiesta fallita: resta l'ultimo valore")
f.aggiorna({(CHIAVE, CAMPO): (65511, 6551.1)})
verifica(f.outdoor_temperature_value == -2.5, "usa il grezzo, non il valore scalato senza segno")
f.aggiorna({(CHIAVE, CAMPO): (65535, 6553.5)})
verifica(f.outdoor_temperature_value is None, "sonda che non risponde: non disponibile")
verifica(Finto(None).collect() == [], "senza sonda configurata nessuna lettura")

if fallite:
    print(f"\n{fallite} verifiche fallite")
    raise SystemExit(1)
print("\ntutto ok")
