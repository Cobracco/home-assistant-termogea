"""Prova _riapplica_spinte, il rimedio alla corsa dell'issue #10.

    python3 -I tests/prova_riapplica_spinte.py

Niente pytest e niente dipendenze: basta Python. Esce 0 se tutto passa.

PERCHE' GLI STUB. Il repo non ha un ambiente Home Assistant, e installarlo per
provare quindici righe di decisione sarebbe sproporzionato. Si mettono quindi in
sys.modules dei finti moduli per quel poco di Home Assistant che la catena di
import tocca, e si carica coordinator.py sotto un pacchetto sintetico che punta
alla stessa cartella: cosi' si evita __init__.py, che tira dentro mezza Home
Assistant senza servire a niente qui.

Non si reimplementa nulla: il metodo sotto prova e' quello vero, preso dalla
classe del sorgente. Gli stub non sono Home Assistant e non provano niente SU
Home Assistant; servono solo a far partire l'import.

COSA PROVA E COSA NO. Prova la decisione: quali spinte vanno rimesse dopo una
lettura e quali vanno scartate. NON prova che il numero di sequenza venga
segnato prima delle attese in _async_update_data, che e' l'altra meta' del
rimedio e si verifica leggendo: il segno deve stare sopra il primo `await`.

La corsa, per memoria: DataUpdateCoordinator assegna i dati dopo l'attesa
(`self.data = await self._async_update_data()`), senza lock ne' annullamento.
Una lettura partita prima di una scrittura la sovrascrive comunque quando
termina, e il valore appena comandato torna indietro a schermo.
"""

import sys
import types
import typing
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
if not (REPO / "custom_components" / "termogea" / "coordinator.py").exists():
    raise SystemExit(f"repo non trovato in {REPO}")


def _stub(nome, **attrs):
    m = types.ModuleType(nome)
    m.__path__ = []  # pacchetto, cosi' i sottomoduli stub si agganciano
    for k, v in attrs.items():
        setattr(m, k, v)
    sys.modules[nome] = m
    return m


class _Platform:
    CLIMATE = "climate"
    SENSOR = "sensor"
    SWITCH = "switch"
    BINARY_SENSOR = "binary_sensor"
    BUTTON = "button"
    NUMBER = "number"
    SELECT = "select"
    UPDATE = "update"


class _Coordinatore(typing.Generic[typing.TypeVar("T")]):
    def __init__(self, *a, **k):
        pass


class _UpdateFailed(Exception):
    pass


_stub("homeassistant")
_stub("homeassistant.core", HomeAssistant=object, callback=lambda f: f)
_stub("homeassistant.helpers")
_stub(
    "homeassistant.helpers.update_coordinator",
    DataUpdateCoordinator=_Coordinatore,
    UpdateFailed=_UpdateFailed,
)
_stub("homeassistant.const", Platform=_Platform, UnitOfTemperature=object, PERCENTAGE="%", CONF_HOST="host", CONF_PASSWORD="password", CONF_USERNAME="username", ATTR_ENTITY_ID="entity_id")
import datetime as _dt


def _utcnow():
    return _dt.datetime.now(_dt.timezone.utc)


def _parse_datetime(valore):
    try:
        return _dt.datetime.fromisoformat(valore)
    except Exception:
        return None


def _as_utc(valore):
    return valore.astimezone(_dt.timezone.utc)


_stub("homeassistant.util")
_stub(
    "homeassistant.util.dt",
    utcnow=_utcnow,
    parse_datetime=_parse_datetime,
    as_utc=_as_utc,
    UTC=_dt.timezone.utc,
)
_stub("voluptuous", Schema=object, Required=object, Optional=object, All=object,
      Coerce=object, Range=object, In=object, Invalid=Exception)
_stub("aiohttp", ClientError=Exception, ClientSession=object, ClientTimeout=object)

# Il pacchetto vero esegue __init__.py, che tira dentro mezza Home Assistant.
# Qui serve solo coordinator.py con i suoi import relativi, quindi si monta un
# pacchetto sintetico che punta alla stessa cartella e non ha __init__.
import importlib  # noqa: E402

_pkg = types.ModuleType("termog")
_pkg.__path__ = [str(REPO / "custom_components" / "termogea")]
sys.modules["termog"] = _pkg

TermogeaDataUpdateCoordinator = importlib.import_module(
    "termog.coordinator"
).TermogeaDataUpdateCoordinator
ZoneSnapshot = importlib.import_module("termog.models").ZoneSnapshot


def istantanea(fan, target=20.0):
    return ZoneSnapshot(
        current_temperature=19.0,
        current_humidity=50.0,
        target_temperature=target,
        hvac_mode="heat",
        fan_speed_raw=fan,
    )


class Finto:
    """Oggetto minimo con i soli attributi che _riapplica_spinte tocca."""

    def __init__(self):
        self._spinte_in_attesa = {}
        self._sequenza_spinte = 0

    riapplica = TermogeaDataUpdateCoordinator._riapplica_spinte


esiti = []


def verifica(titolo, ok, dettaglio):
    esiti.append(ok)
    print(f"  [{'OK ' if ok else 'NO '}] {titolo}")
    print(f"         {dettaglio}")


print("=== 1. spinta ARRIVATA MENTRE si leggeva: va rimessa ===")
c = Finto()
sequenza_vista = c._sequenza_spinte          # la lettura segna l'inizio
c._sequenza_spinte += 1                       # poi arriva il comando
c._spinte_in_attesa[("zona_1", "fan_speed_raw")] = (10, c._sequenza_spinte)
letti = {"zona_1": istantanea(fan=0)}         # la lettura torna il valore VECCHIO
c.riapplica(letti, sequenza_vista)
verifica(
    "la velocita' spinta sopravvive alla lettura in corso",
    letti["zona_1"].fan_speed_raw == 10,
    f"fan_speed_raw={letti['zona_1'].fan_speed_raw} (atteso 10, letto dalla centralina 0)",
)
verifica(
    "la spinta resta in attesa di conferma",
    ("zona_1", "fan_speed_raw") in c._spinte_in_attesa,
    f"in attesa: {list(c._spinte_in_attesa)}",
)

print("=== 2. lettura partita DOPO la spinta: comanda la lettura ===")
c = Finto()
c._sequenza_spinte += 1
c._spinte_in_attesa[("zona_1", "fan_speed_raw")] = (10, c._sequenza_spinte)
sequenza_vista = c._sequenza_spinte           # la lettura parte adesso
letti = {"zona_1": istantanea(fan=30)}        # qualcuno ha girato la manopola
c.riapplica(letti, sequenza_vista)
verifica(
    "il valore della centralina vince, la spinta non lo nasconde",
    letti["zona_1"].fan_speed_raw == 30,
    f"fan_speed_raw={letti['zona_1'].fan_speed_raw} (atteso 30)",
)
verifica(
    "la spinta viene scartata, non resta appiccicata",
    not c._spinte_in_attesa,
    f"in attesa: {list(c._spinte_in_attesa)}",
)

print("=== 3. stesso meccanismo per il setpoint ===")
c = Finto()
sequenza_vista = c._sequenza_spinte
c._sequenza_spinte += 1
c._spinte_in_attesa[("zona_1", "target_temperature")] = (23.5, c._sequenza_spinte)
letti = {"zona_1": istantanea(fan=0, target=20.0)}
c.riapplica(letti, sequenza_vista)
verifica(
    "il setpoint spinto sopravvive",
    letti["zona_1"].target_temperature == 23.5,
    f"target_temperature={letti['zona_1'].target_temperature} (atteso 23.5)",
)

print("=== 4. zona sparita dalla lettura: niente eccezioni ===")
c = Finto()
sequenza_vista = c._sequenza_spinte
c._sequenza_spinte += 1
c._spinte_in_attesa[("zona_99", "fan_speed_raw")] = (10, c._sequenza_spinte)
try:
    c.riapplica({}, sequenza_vista)
    verifica("non solleva e tiene la spinta per il giro dopo",
             ("zona_99", "fan_speed_raw") in c._spinte_in_attesa,
             f"in attesa: {list(c._spinte_in_attesa)}")
except Exception as err:  # noqa: BLE001
    verifica("non solleva", False, f"ha sollevato {err!r}")

print()
print("ESITO:", "tutto verde" if all(esiti) else "QUALCOSA NON VA")
sys.exit(0 if all(esiti) else 1)
