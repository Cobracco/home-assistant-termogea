"""Prova la porta aperta: zona spenta dopo un minuto, riaccesa alla chiusura.

    python3 -I tests/prova_porta_aperta.py

Niente pytest e niente dipendenze: stub minimi per gli import di Home
Assistant, come le altre prove. Esce 0 se tutto passa.

I DATI. Chiesto dall'utente il 09/12/2026: salone e pranzo spenti quando il
contatto porta dello Shelly (binary_sensor.porta_stato_reale, on = aperta)
segnala la porta aperta, con il simbolo sulla card. Scelta dell'utente: dopo un
minuto. Nei dieci giorni prima la porta si era aperta 297 volte, 213 per meno
di 30 secondi.

COSA PROVA. La decisione della policy (prima del minuto, dopo, con presenza,
fascia, comando manuale, casa vuota, sensore non disponibile); il gestore dei
timer (passaggio breve senza scritture, spegnimento allo scadere, riaccensione
alla chiusura, ritentativo, riavvio con porta aperta o con zona rimasta
spenta); il salvataggio del campo; con node, il simbolo sulla card.
Con la _apply_policy vera presa da __init__.py: a porta aperta si scrive solo lo
spegnimento, nessun setpoint, presenza o no (richiesta dell'utente dell'11/12).
COSA NON PROVA. La centralina vera e i timer veri di Home Assistant: quelli si
provano sul campo aprendo la porta.
"""

import asyncio
import datetime as dt
import shutil
import subprocess
import sys
import types
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
PKG = REPO / "custom_components" / "termogea"
CARD = REPO.parent / "home-assistant-termogea-card" / "termogea-zone-grid-card.js"


def _stub(nome, **attrs):
    m = types.ModuleType(nome)
    m.__path__ = []
    for k, v in attrs.items():
        setattr(m, k, v)
    sys.modules[nome] = m
    return m


class _Platform:
    CLIMATE = "climate"
    SENSOR = "sensor"
    SWITCH = "switch"
    BINARY_SENSOR = "binary_sensor"
    SELECT = "select"


UTC = dt.timezone.utc
ORA = [dt.datetime(2026, 12, 9, 15, 0, tzinfo=UTC)]  # mercoledi' 16:00 a Roma, fascia Giorno


class Timer:
    def __init__(self, ritardo, azione):
        self.scade = ORA[0] + dt.timedelta(seconds=ritardo)
        self.ritardo = ritardo
        self.azione = azione
        self.annullato = False

    def annulla(self):
        self.annullato = True


TIMER: list[Timer] = []
ASCOLTI = []


def _call_later(_hass, ritardo, azione):
    t = Timer(ritardo, azione)
    TIMER.append(t)
    return t.annulla


def _track(_hass, entita, azione):
    ASCOLTI.append((list(entita), azione))
    return lambda: None


_stub("homeassistant")
_stub(
    "homeassistant.core",
    HomeAssistant=object,
    callback=lambda f: f,
    CALLBACK_TYPE=object,
    Event=object,
    State=object,
)
_stub("homeassistant.const", Platform=_Platform, UnitOfTemperature=object, PERCENTAGE="%")
_dt = _stub(
    "homeassistant.util.dt",
    now=lambda: ORA[0],
    utcnow=lambda: ORA[0],
    parse_datetime=lambda s: dt.datetime.fromisoformat(s) if s else None,
    as_utc=lambda d: d.astimezone(UTC),
    as_local=lambda d: d,
    UTC=UTC,
)
_stub("homeassistant.util", dt=_dt)
_stub("homeassistant.helpers")
_stub(
    "homeassistant.helpers.event",
    async_call_later=_call_later,
    async_track_state_change_event=_track,
)
_stub("yaml", safe_load=lambda *_a, **_k: {})

import importlib  # noqa: E402

_pkg = types.ModuleType("termog")
_pkg.__path__ = [str(PKG)]
sys.modules["termog"] = _pkg

policy = importlib.import_module("termog.policy")
models = importlib.import_module("termog.models")
zone_map = importlib.import_module("termog.zone_map")
door_pause = importlib.import_module("termog.door_pause")

ScheduleRule = models.ScheduleRule
GlobalConfig = models.GlobalConfig
ZoneDefinition = models.ZoneDefinition
ZoneSnapshot = models.ZoneSnapshot

fallite = 0


def verifica(cond, messaggio):
    global fallite
    if cond:
        print(f"  ok   {messaggio}")
    else:
        fallite += 1
        print(f"  FAIL {messaggio}")


PORTA = "binary_sensor.porta_stato_reale"
TUTTI = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
GIORNO = ScheduleRule("global_day", "Day", list(TUTTI), "07:00", "23:00", "eco")
NOTTE = ScheduleRule("global_night", "Night", list(TUTTI), "23:00", "07:00", "night")


def config_casa():
    return GlobalConfig(
        season_mode="winter",
        schedule_rules=[GIORNO, NOTTE],
        schedule_rules_winter=[GIORNO, NOTTE],
        schedule_rules_summer=[GIORNO, NOTTE],
        winter_comfort_temp=21.0,
        winter_eco_temp=20.0,
        winter_night_temp=18.0,
        winter_inactive_temp=16.0,
    )


def zona(zone_id, nome, porta=PORTA):
    return ZoneDefinition(
        zone_id, nome, people=["person.costantino"],
        presence_sensor="binary_sensor.presenza_salone", is_common_area=True,
        door_sensor=porta,
    )


class Stato:
    def __init__(self, s, last_changed):
        self.state = s
        self.last_changed = last_changed


class FintoHass:
    def __init__(self, stati):
        # entity_id -> (stato, last_changed)
        self.stati = dict(stati)
        self.compiti = []

    class _States:
        def __init__(self, s):
            self._s = s

        def get(self, entity_id):
            v = self._s.get(entity_id)
            return None if v is None else Stato(*v)

    @property
    def states(self):
        return FintoHass._States(self.stati)

    def async_create_task(self, coro):
        self.compiti.append(coro)


def casa(porta="off", aperta_da=None, presenza="off", persona="home"):
    since = ORA[0] - dt.timedelta(seconds=aperta_da or 0)
    return FintoHass({
        "person.costantino": (persona, ORA[0] - dt.timedelta(hours=3)),
        "binary_sensor.presenza_salone": (presenza, ORA[0] - dt.timedelta(hours=1)),
        PORTA: (porta, since),
    })


def decidi(hass, z=None, cfg=None):
    z = z or zona("zona_4", "salone")
    return policy.evaluate_zone_policy(hass, z, [z], cfg or config_casa(), "winter")


print("decisione della policy")
d = decidi(casa())
verifica((d.zone_enabled, d.policy_reason) == (True, "assigned_people_eco"), f"porta chiusa: normale ({d.policy_reason})")
d = decidi(casa("on", 30))
verifica((d.zone_enabled, d.policy_reason) == (True, "assigned_people_eco"), f"aperta da 30 s: ancora normale ({d.policy_reason})")
verifica(policy.door_open_since(casa("on", 30), zona("zona_4", "salone")) is not None, "aperta da 30 s: risulta gia' aperta (per il simbolo)")
d = decidi(casa("on", 59.9))
verifica(d.zone_enabled, "aperta da 59,9 s: ancora accesa")
d = decidi(casa("on", 60))
verifica((d.zone_enabled, d.policy_reason, d.effective_target) == (False, "door_open", None),
         f"aperta da 60 s: spenta, motivo door_open, nessun setpoint da scrivere ({d.policy_reason} {d.effective_target})")
d = decidi(casa("on", 600, presenza="on"))
verifica((d.zone_enabled, d.policy_reason) == (False, "door_open"), "con qualcuno nella stanza: spenta lo stesso")
verifica(d.effective_target is None, f"con qualcuno nella stanza: nessun setpoint, la presenza non comanda ({d.effective_target})")
uguali = {
    (x.zone_enabled, x.policy_reason, x.effective_target)
    for x in (decidi(casa("on", 600, presenza=p)) for p in ("on", "off", "on", "off"))
}
verifica(uguali == {(False, "door_open", None)},
         f"presenza che va e viene a porta aperta: decisione sempre uguale ({uguali})")
ORA[0] = dt.datetime(2026, 12, 9, 23, 30, tzinfo=UTC)  # nella prova l'ora locale e' questa
d = decidi(casa())
verifica(d.policy_reason == "schedule_night", f"di notte a porta chiusa: Notte ({d.policy_reason})")
d = decidi(casa("on", 600))
verifica(d.policy_reason == "door_open", f"di notte a porta aperta: spenta ({d.policy_reason})")
verifica(d.effective_target is None, f"di notte a porta aperta: nessun setpoint ({d.effective_target})")
ORA[0] = dt.datetime(2026, 12, 9, 15, 0, tzinfo=UTC)
forzata = zona("zona_4", "salone")
forzata.manual_override_temp = 23.0
forzata.manual_override_until = "2026-12-09T16:00:00+00:00"
d = decidi(casa("on", 120), forzata)
verifica(d.policy_reason == "door_open", "vince anche su una temperatura forzata a mano")
verifica(d.effective_target is None, f"con temperatura forzata: nessun setpoint scritto ({d.effective_target})")
d = decidi(casa("off"), forzata)
verifica(d.policy_reason == "manual_override", "alla chiusura il comando manuale ancora in corso torna a valere")
d = decidi(casa("on", 600, persona="not_home"))
verifica(d.policy_reason == "door_open", "casa vuota e porta aperta: spenta, motivo la porta")
spento = config_casa()
spento.global_enabled = False
d = decidi(casa("on", 600), cfg=spento)
verifica(d.policy_reason == "global_disabled", "impianto spento: il motivo resta l'impianto")
d = decidi(casa("unavailable", 600))
verifica(d.zone_enabled, "sensore non disponibile: conta come chiusa, la stanza non resta al freddo")
d = decidi(casa("on", 600), zona("zona_6", "cucina", porta=None))
verifica(d.zone_enabled, "zona senza sensore porta (cucina): non la tocca")

print("salvataggio del campo")
z = zona("zona_4", "salone")
letta = zone_map._parse_zone(z.as_dict())
verifica(letta.door_sensor == PORTA, "as_dict e rilettura conservano il sensore porta")
vecchio = z.as_dict()
del vecchio["door_sensor"]
verifica(zone_map._parse_zone(vecchio).door_sensor is None, "configurazione salvata prima della 0.2.16: nessuna porta")
vuoto = z.as_dict()
vuoto["door_sensor"] = ""
verifica(zone_map._parse_zone(vuoto).door_sensor is None, "campo vuoto: nessuna porta")
flusso = (PKG / "config_flow.py").read_text()
verifica(flusso.count("door_sensor=") == 2,
         "le due schede delle opzioni che ricostruiscono la zona riportano il sensore porta (non lo perdono al salvataggio)")


print("gestore della porta")


class FintoCoordinator:
    def __init__(self, accese=True):
        self.data = {
            zid: ZoneSnapshot(current_temperature=20.0, current_humidity=None,
                              target_temperature=20.0, hvac_mode="heat" if accese else "off")
            for zid in ("zona_4", "zona_5", "zona_6")
        }
        self.observed_season = "winter"
        self.aggiornamenti = 0

    def async_update_listeners(self):
        self.aggiornamenti += 1


class FintoStorage:
    def __init__(self):
        self.config = types.SimpleNamespace(
            zones=[zona("zona_4", "salone"), zona("zona_5", "pranzo"), zona("zona_6", "cucina", porta=None)],
            global_config=config_casa(),
        )

    def get_zone(self, zone_id):
        return next((z for z in self.config.zones if z.zone_id == zone_id), None)


def prepara(porta="off", aperta_da=None, accese=True, guasti=()):
    TIMER.clear()
    ASCOLTI.clear()
    hass = casa(porta, aperta_da)
    coord = FintoCoordinator(accese)
    scritte = []
    guasti = set(guasti)

    async def applica(zone_id):
        if zone_id in guasti:
            guasti.discard(zone_id)
            raise RuntimeError("centralina occupata")
        scritte.append(zone_id)
        coord.data[zone_id].hvac_mode = (
            "off" if not decidi(hass, storage.get_zone(zone_id)).zone_enabled else "heat"
        )

    storage = FintoStorage()
    mgr = door_pause.DoorPauseManager(hass, storage, coord, applica)
    stop = mgr.async_start()
    esegui(hass)
    return hass, coord, mgr, scritte, stop


def esegui(hass):
    while hass.compiti:
        asyncio.run(hass.compiti.pop(0))


def cambia(hass, mgr, nuovo):
    vecchio = hass.stati[PORTA]
    hass.stati[PORTA] = (nuovo, ORA[0])
    evento = types.SimpleNamespace(data={
        "entity_id": PORTA,
        "old_state": Stato(*vecchio),
        "new_state": Stato(nuovo, ORA[0]),
    })
    mgr._async_door_changed(evento)
    esegui(hass)


def avanza(hass, secondi):
    ORA[0] = ORA[0] + dt.timedelta(seconds=secondi)
    for t in list(TIMER):
        if not t.annullato and t.scade <= ORA[0]:
            t.annullato = True
            t.azione(ORA[0])
    esegui(hass)


def attivi():
    return [t for t in TIMER if not t.annullato]


ORA[0] = dt.datetime(2026, 12, 9, 15, 0, tzinfo=UTC)
hass, coord, mgr, scritte, stop = prepara()
verifica(stop is not None and ASCOLTI and ASCOLTI[0][0] == [PORTA], "ascolta solo il sensore porta dello Shelly")
verifica(mgr.door_zones() == {PORTA: ["zona_4", "zona_5"]}, "porta collegata a salone e pranzo, non alla cucina")
verifica(scritte == [] and attivi() == [], "avvio a porta chiusa e zone accese: nessuna scrittura")

cambia(hass, mgr, "on")
verifica(coord.aggiornamenti == 1, "porta aperta: la card si aggiorna subito (simbolo)")
verifica(len(attivi()) == 1 and abs(attivi()[0].ritardo - 61) < 0.01, "timer a un minuto (piu' un secondo di margine)")
avanza(hass, 5)
cambia(hass, mgr, "off")
verifica(scritte == [] and attivi() == [], "passaggio di 5 secondi: nessuna scrittura sulla centralina, timer tolto")

cambia(hass, mgr, "on")
avanza(hass, 30)
verifica(scritte == [], "aperta da 30 s: ancora niente")
avanza(hass, 31)
verifica(scritte == ["zona_4", "zona_5"], f"scaduto il minuto: spente salone e pranzo ({scritte})")
verifica(coord.data["zona_4"].hvac_mode == "off" and coord.data["zona_6"].hvac_mode == "heat", "cucina non toccata")
avanza(hass, 600)
verifica(scritte == ["zona_4", "zona_5"], "porta aperta a lungo: nessuna scrittura ripetuta")
scritte.clear()
cambia(hass, mgr, "off")
verifica(scritte == ["zona_4", "zona_5"], f"porta chiusa: riaccese subito ({scritte})")
verifica(coord.data["zona_4"].hvac_mode == "heat", "salone di nuovo acceso")

print("ritentativi e riavvii")
hass, coord, mgr, scritte, stop = prepara(guasti={"zona_5"})
cambia(hass, mgr, "on")
avanza(hass, 61)
verifica(scritte == ["zona_4"], "pranzo fallisce alla prima scrittura, salone spento")
verifica(len(attivi()) == 1 and abs(attivi()[0].ritardo - 60) < 0.01, "ritentativo fra un minuto")
avanza(hass, 60)
verifica(scritte == ["zona_4", "zona_5"], f"al ritentativo spento pranzo, salone non riscritto ({scritte})")

hass, coord, mgr, scritte, stop = prepara(guasti={"zona_4"})
cambia(hass, mgr, "on")
avanza(hass, 61)
verifica(scritte == ["zona_5"] and len(attivi()) == 1, "salone fallisce: pranzo spento, ritentativo in coda")
scritte.clear()
avanza(hass, 20)
cambia(hass, mgr, "off")
verifica(scritte == ["zona_5"] and attivi() == [],
         "chiusa prima del ritentativo: il ritentativo si toglie, si riaccende solo pranzo (salone non era mai stato spento)")

hass, coord, mgr, scritte, stop = prepara(porta="on", aperta_da=10)
verifica(len(attivi()) == 1 and abs(attivi()[0].ritardo - 51) < 0.01, "avvio con porta aperta da 10 s: spegne fra 51 s")
avanza(hass, 51)
verifica(scritte == ["zona_4", "zona_5"], "e le spegne")

hass, coord, mgr, scritte, stop = prepara(accese=False)
verifica(scritte == ["zona_4", "zona_5"],
         "avvio a porta chiusa con salone e pranzo rimasti spenti (riavvio a porta aperta): le riaccende")
ORA[0] = ORA[0] + dt.timedelta(seconds=1)
hass2 = casa(persona="not_home")
coord2 = FintoCoordinator(accese=False)
scritte2 = []


async def _applica2(zone_id):
    scritte2.append(zone_id)

TIMER.clear()
mgr2 = door_pause.DoorPauseManager(hass2, FintoStorage(), coord2, _applica2)
mgr2.async_start()
esegui(hass2)
verifica(scritte2 == [], "avvio con casa vuota e zone spente: non le riaccende (la policy le vuole spente)")


print("scritture sulla centralina (la _apply_policy vera, da __init__.py)")
import ast  # noqa: E402
import textwrap  # noqa: E402

_init = (PKG / "__init__.py").read_text()
_albero = ast.parse(_init)
_src = next(
    textwrap.dedent(ast.get_source_segment(_init, n))
    for n in ast.walk(_albero)
    if isinstance(n, ast.AsyncFunctionDef) and n.name == "_apply_policy"
)


class _Reg:
    def __init__(self, nome, heat=None, off=None):
        self.nome, self.heat_value, self.off_value = nome, heat, off


class _Client:
    def __init__(self):
        self.scritte = []

    async def async_write_scaled_register(self, reg, valore):
        self.scritte.append((reg.nome, valore))

    async def async_write_register_value(self, reg, valore):
        self.scritte.append((reg.nome, valore))


class _Coord:
    observed_season = "winter"
    data = {}

    async def async_request_refresh(self):
        pass


class _Storage:
    def __init__(self, z):
        self.config = types.SimpleNamespace(global_config=config_casa(), zones=[z])


async def _nessuna_stagione(*_a, **_k):
    pass


def scritture(hass_finto, z):
    z.target_temperature = _Reg("setpoint")
    z.hvac_mode = _Reg("onoff", heat=1, off=0)
    client = _Client()
    spazio = {
        "hass": hass_finto, "ZoneDefinition": object,
        "DATA_COORDINATOR": "c", "DATA_CLIENT": "k", "DATA_STORAGE": "s",
        "evaluate_zone_policy": policy.evaluate_zone_policy,
        "resolve_active_season": policy.resolve_active_season,
        "conditioning_is_cooling": policy.conditioning_is_cooling,
        "SEASON_MODE_WINTER": "winter", "SEASON_MODE_SUMMER": "summer",
        "_sync_zone_season_register": _nessuna_stagione,
    }
    exec(_src, spazio)
    asyncio.run(spazio["_apply_policy"](z, {"c": _Coord(), "k": client, "s": _Storage(z)}))
    return client.scritte


w = scritture(casa("on", 600, presenza="on"), zona("zona_4", "salone"))
verifica(w == [("onoff", 0)], f"porta aperta con qualcuno nella stanza: solo spegnimento, nessun setpoint ({w})")
w = scritture(casa("on", 600, presenza="off"), zona("zona_4", "salone"))
verifica(w == [("onoff", 0)], f"porta aperta, stanza vuota: stessa scrittura ({w})")
w = scritture(casa("off", presenza="on"), zona("zona_4", "salone"))
verifica(w == [("setpoint", 21.0), ("onoff", 1)], f"porta chiusa con qualcuno: comfort e accesa ({w})")
w = scritture(casa("on", 30, presenza="on"), zona("zona_4", "salone"))
verifica(w == [("setpoint", 21.0), ("onoff", 1)], f"porta aperta da 30 s: ancora normale, la presenza conta ({w})")


print("simbolo sulla card")
if shutil.which("node") is None or not CARD.exists():
    print("  --   node o la card non ci sono: salto")
else:
    harness = r"""
const fs = require("fs");
const src = fs.readFileSync(process.argv[1], "utf8");
class HTMLElement { attachShadow() { this.shadowRoot = { innerHTML: "", querySelectorAll: () => [], querySelector: () => null, addEventListener() {} }; return this.shadowRoot; } addEventListener() {} }
const defined = {};
globalThis.HTMLElement = HTMLElement;
globalThis.customElements = { define: (n, c) => { defined[n] = c; }, get: (n) => defined[n] };
globalThis.window = { customCards: [], setInterval: () => 0, clearInterval() {}, setTimeout: () => 0, clearTimeout() {}, addEventListener() {}, removeEventListener() {} };
globalThis.CustomEvent = class { constructor(t, o) { this.type = t; Object.assign(this, o); } };
new Function(src)();
const Card = defined["termogea-zone-grid-card"] || Object.values(defined)[0];
const out = {};
for (const [k, [stato, attrs]] of Object.entries({
  chiusa: ["heat", { door_open: false, policy_reason: "assigned_people_eco" }],
  aperta: ["heat", { door_open: true, policy_reason: "assigned_people_eco" }],
  spenta: ["off", { door_open: true, policy_reason: "door_open", temperature: 18 }],
  vecchia: ["heat", { policy_reason: "assigned_people_eco" }],
  nessuno: ["off", { door_open: false, policy_reason: "no_people_assigned_home", temperature: 18 }],
})) {
  const card = new Card();
  card.setConfig({ entities: ["climate.salone"] });
  card.hass = { states: { "climate.salone": { entity_id: "climate.salone", state: stato, attributes: Object.assign({ zone_id: "zona_4", friendly_name: "salone", current_temperature: 20, temperature: 20, enabled: true, zone_enabled: true }, attrs) } }, callService() {} };
  const html = card.shadowRoot.innerHTML;
  const m = html.match(/<span class="zone-badge door[^"]*"[^>]*>/);
  const zona = html.match(/<div class="(zone [^"]*)"/);
  const target = html.match(/<div class="zone-target">([^<]*)<\/div>/);
  out[k] = { porta: m ? m[0] : null, classi: zona ? zona[1].split(/\s+/) : [], target: target ? target[1] : null };
}
console.log(JSON.stringify(out));
"""
    r = subprocess.run(["node", "-e", harness, str(CARD)], capture_output=True, text=True)
    if r.returncode != 0:
        verifica(False, f"la card non si carica in node: {r.stderr.strip()[:400]}")
    else:
        import json
        out = json.loads(r.stdout.strip().splitlines()[-1])
        porta = {k: v["porta"] for k, v in out.items()}
        verifica(porta["chiusa"] is None, "porta chiusa: nessun simbolo")
        verifica(porta["vecchia"] is None, "integrazione vecchia senza l'attributo: nessun simbolo, nessun errore")
        verifica(porta["aperta"] is not None and "paused" not in porta["aperta"] and "un minuto" in porta["aperta"],
                 "porta appena aperta: simbolo chiaro, avvisa del minuto")
        verifica(porta["spenta"] is not None and "paused" in porta["spenta"] and "spenta" in porta["spenta"],
                 "zona spenta per la porta: simbolo pieno, dice che e' spenta")
        verifica("door-paused" not in out["chiusa"]["classi"] and out["chiusa"]["target"].startswith("Target 20"),
                 f"zona accesa: colore normale e target ({out['chiusa']['target']})")
        verifica("door-paused" not in out["aperta"]["classi"],
                 "porta appena aperta, zona ancora accesa: non e' grigia")
        verifica("door-paused" in out["spenta"]["classi"] and out["spenta"]["target"] == "Esclusa · porta aperta",
                 f"zona ferma per la porta: grigia come esclusa, niente 18 gradi ({out['spenta']['target']})")
        verifica("door-paused" not in out["nessuno"]["classi"] and "zone-disabled" not in out["nessuno"]["classi"]
                 and out["nessuno"]["target"].startswith("Target 18"),
                 f"zona spenta per altri motivi: resta come prima, non grigia ({out['nessuno']['target']})")

print()
if fallite:
    print(f"{fallite} verifiche FALLITE")
    sys.exit(1)
print("tutte le verifiche passano")
