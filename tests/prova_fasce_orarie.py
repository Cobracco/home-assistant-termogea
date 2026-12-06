"""Prova le fasce orarie: quando vale una fascia, cosa fa la Notte, il pannello.

    python3 -I tests/prova_fasce_orarie.py

Niente pytest e niente dipendenze: basta Python (e node, se c'e', per il
confronto con il pannello). Esce 0 se tutto passa. Stessa tecnica delle altre
prove: stub minimi per gli import di Home Assistant e voluptuous, moduli
caricati sotto un pacchetto sintetico.

I DATI. Le fasce dell'impianto di casa il 06/12/2026: Giorno 07:00-23:00 Eco
e Notte 23:00-07:00 Notte, tutti i giorni, uguali in inverno e in estate; le
zone hanno Comfort 21, Eco 20, Notte 18. La notte del 05/12 nessuna stanza era
scesa a 18 gradi: la Notte era solo un'etichetta.

COSA PROVA E COSA NO. Prova la regola delle fasce (fine esclusa, mezzanotte,
inizio uguale alla fine), il modo che ne esce, la decisione per una zona
abitata con e senza presenza, la preparazione delle fasce ricevute dal
pannello, il salvataggio (risponde prima di scrivere sulla centralina, la
zona fallita si ritenta) e, con node, che il grafico del pannello usi la
stessa regola di Python minuto per minuto. Non prova il controllo al minuto
dentro Home Assistant (async_track_time_change) ne' la scrittura sulla
centralina: quelli sono stati provati sul campo il 06/12/2026 con una fascia
Notte di due minuti (le 9 zone abitate a 18 gradi e ritorno da solo a 20).
"""

import datetime as dt
import json
import random
import shutil
import subprocess
import sys
import types
import typing
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
PKG = REPO / "custom_components" / "termogea"
if not (PKG / "policy.py").exists():
    raise SystemExit(f"repo non trovato in {REPO}")


def _stub(nome, **attrs):
    m = types.ModuleType(nome)
    m.__path__ = []
    for k, v in attrs.items():
        setattr(m, k, v)
    sys.modules[nome] = m
    return m


class _V:
    """Sostituto generico di voluptuous: accetta tutto, non valida niente."""

    def __init__(self, *a, **k):
        pass

    def __call__(self, value):
        return value


class _Invalid(Exception):
    pass


class _Platform:
    CLIMATE = "climate"
    SENSOR = "sensor"
    SWITCH = "switch"
    BINARY_SENSOR = "binary_sensor"
    SELECT = "select"


ORA = [dt.datetime(2026, 12, 7, 12, 0)]  # lunedi'

_stub("homeassistant")
_stub("homeassistant.core", HomeAssistant=object, callback=lambda f: f)
_stub("homeassistant.const", Platform=_Platform, UnitOfTemperature=object, PERCENTAGE="%")
_dt = _stub(
    "homeassistant.util.dt",
    now=lambda: ORA[0],
    utcnow=lambda: ORA[0].replace(tzinfo=dt.timezone.utc),
    parse_datetime=lambda s: dt.datetime.fromisoformat(s) if s else None,
    as_utc=lambda d: d.astimezone(dt.timezone.utc),
    UTC=dt.timezone.utc,
)
_stub("homeassistant.util", dt=_dt)
_identita = lambda *a, **k: (lambda f: f)  # noqa: E731
_ws = _stub(
    "homeassistant.components.websocket_api",
    websocket_command=_identita,
    require_admin=lambda f: f,
    async_response=lambda f: f,
    async_register_command=lambda *a: None,
)
_stub("homeassistant.components", websocket_api=_ws)
_stub("homeassistant.helpers")
_stub("homeassistant.helpers.storage", Store=object)
_stub("voluptuous", Schema=_V, Required=_V, Optional=_V, All=_V, Any=_V, Length=_V,
      Coerce=_V, Range=_V, In=_V, Invalid=_Invalid)

import importlib  # noqa: E402

_pkg = types.ModuleType("termog")
_pkg.__path__ = [str(PKG)]
sys.modules["termog"] = _pkg

policy = importlib.import_module("termog.policy")
models = importlib.import_module("termog.models")
ws = importlib.import_module("termog.websocket_api")

ScheduleRule = models.ScheduleRule
GlobalConfig = models.GlobalConfig
ZoneDefinition = models.ZoneDefinition

fallite = 0


def verifica(cond, messaggio):
    global fallite
    if cond:
        print(f"  ok   {messaggio}")
    else:
        fallite += 1
        print(f"  FAIL {messaggio}")


TUTTI = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
GIORNO = ScheduleRule("global_day", "Day", list(TUTTI), "07:00", "23:00", "eco")
NOTTE = ScheduleRule("global_night", "Night", list(TUTTI), "23:00", "07:00", "night")


def config_casa():
    return GlobalConfig(
        season_mode="winter",
        schedule_rules=[GIORNO, NOTTE],
        schedule_rules_winter=[GIORNO, NOTTE],
        schedule_rules_summer=[GIORNO, NOTTE],
    )


def alle(giorno, ora):
    """giorno: 0 = lunedi' 07/12/2026."""
    h, m = map(int, ora.split(":"))
    return dt.datetime(2026, 12, 7 + giorno, h, m)


print("regola di una fascia")
m = policy.schedule_rule_matches
verifica(m(NOTTE, "mon", "sun", dt.time(23, 0)), "alle 23:00 in punto e' gia' notte")
verifica(not m(GIORNO, "mon", "sun", dt.time(23, 0)), "alle 23:00 il giorno e' finito (fine esclusa)")
verifica(m(GIORNO, "mon", "sun", dt.time(7, 0)), "alle 07:00 in punto e' gia' giorno")
verifica(not m(NOTTE, "mon", "sun", dt.time(7, 0)), "alle 07:00 la notte e' finita")
verifica(m(NOTTE, "tue", "mon", dt.time(3, 0)), "le 3 di notte sono notte")
ven = ScheduleRule("x", "Venerdi' sera", ["fri"], "23:00", "07:00", "night")
verifica(m(ven, "sat", "fri", dt.time(3, 0)), "notte di venerdi': vale sabato alle 3")
verifica(not m(ven, "fri", "thu", dt.time(3, 0)), "notte di venerdi': non vale venerdi' alle 3")
verifica(m(ven, "fri", "thu", dt.time(23, 30)), "notte di venerdi': vale venerdi' alle 23:30")
intera = ScheduleRule("y", "Tutto il giorno", ["sun"], "00:00", "00:00", "comfort")
verifica(m(intera, "sun", "sat", dt.time(0, 0)) and m(intera, "sun", "sat", dt.time(23, 59)),
         "inizio uguale alla fine: tutto il giorno")
verifica(not m(intera, "mon", "sun", dt.time(0, 30)), "... solo nei suoi giorni")

print("modo attivo con le fasce di casa")
cfg = config_casa()
ram = policy.resolve_active_mode
verifica(ram(cfg, None, "winter", alle(0, "12:00")) == "eco", "lunedi' a mezzogiorno: eco")
verifica(ram(cfg, None, "winter", alle(0, "22:59")) == "eco", "22:59: ancora eco")
verifica(ram(cfg, None, "winter", alle(0, "23:00")) == "night", "23:00: notte")
verifica(ram(cfg, None, "winter", alle(1, "06:59")) == "night", "06:59: ancora notte")
verifica(ram(cfg, None, "winter", alle(1, "07:00")) == "eco", "07:00: eco")
vuota = GlobalConfig(season_mode="winter")
verifica(ram(vuota, None, "winter", alle(0, "23:30")) == "eco", "nessuna fascia: auto_fallback_mode (eco)")
fissa = config_casa()
fissa.global_mode = "away"
verifica(ram(fissa, None, "winter", alle(0, "23:30")) == "away", "modo globale fisso: le fasce non contano")

print("fotografia per zona")
z1 = ZoneDefinition("z1", "camera")
z2 = ZoneDefinition("z2", "studio", custom_schedule=True,
                    schedule_rules_winter=[ScheduleRule("s", "Studio", list(TUTTI), "00:00", "00:00", "comfort")])
foto = policy.schedule_modes(cfg, [z1, z2], "winter", alle(0, "23:30"))
verifica(foto == {"z1": "night", "z2": "comfort"}, f"globale per chi le segue, proprie per chi le ha ({foto})")


class Stato:
    def __init__(self, s):
        self.state = s


class FintoHass:
    def __init__(self, stati):
        self._s = stati

    class _States:
        def __init__(self, s):
            self._s = s

        def get(self, entity_id):
            v = self._s.get(entity_id)
            return None if v is None else Stato(v)

    @property
    def states(self):
        return FintoHass._States(self._s)


def zona_camera():
    return ZoneDefinition(
        "zona_9", "Rad Camera", people=["person.costantino"],
        presence_sensor="binary_sensor.presenza_camera", custom_setpoints=True,
        comfort_temp=21.0, eco_temp=20.0, night_temp=18.0, away_temp=18.0, inactive_temp=18.0,
    )


def decidi(ora, presenza, cfg=None, zona=None):
    ORA[0] = ora
    zona = zona or zona_camera()
    hass = FintoHass({
        "person.costantino": "home",
        "binary_sensor.presenza_camera": "on" if presenza else "off",
    })
    return policy._evaluate_zone_policy_core(hass, zona, [zona], cfg or config_casa(), "winter")


print("decisione per una camera abitata")
d = decidi(alle(0, "15:00"), False)
verifica((d.policy_reason, d.effective_target) == ("assigned_people_eco", 20.0), f"giorno, nessuno in stanza: Eco 20 ({d.policy_reason} {d.effective_target})")
d = decidi(alle(0, "15:00"), True)
verifica((d.policy_reason, d.effective_target) == ("presence_comfort", 21.0), f"giorno, presenza: Comfort 21 ({d.policy_reason} {d.effective_target})")
d = decidi(alle(0, "23:30"), False)
verifica((d.policy_reason, d.effective_target) == ("schedule_night", 18.0), f"notte: Notte 18 ({d.policy_reason} {d.effective_target})")
d = decidi(alle(1, "03:00"), True)
verifica((d.policy_reason, d.effective_target) == ("schedule_night", 18.0),
         f"notte con il sensore che vede chi dorme: resta Notte 18 ({d.policy_reason} {d.effective_target})")
comfort = config_casa()
comfort.schedule_rules_winter = [ScheduleRule("c", "Sera", list(TUTTI), "18:00", "22:00", "comfort"), GIORNO, NOTTE]
d = decidi(alle(0, "19:00"), False, comfort)
verifica((d.policy_reason, d.effective_target) == ("schedule_comfort", 21.0), f"fascia Comfort: Comfort anche senza presenza ({d.policy_reason})")
assenza = config_casa()
assenza.schedule_rules_winter = [ScheduleRule("a", "Lavoro", list(TUTTI), "09:00", "17:00", "away"), GIORNO, NOTTE]
d = decidi(alle(0, "10:00"), True, assenza)
verifica(d.policy_reason == "global_away" and d.effective_target == 18.0, f"fascia Assenza: invariata ({d.policy_reason} {d.effective_target})")
forzata = zona_camera()
forzata.manual_override_temp = 22.5
forzata.manual_override_until = "2026-12-08T09:00:00+00:00"
d = decidi(alle(0, "23:30"), False, zona=forzata)
verifica((d.policy_reason, d.effective_target) == ("manual_override", 22.5), "una temperatura forzata a mano vince sulla Notte")
ORA[0] = alle(0, "23:30")
vuota_casa = policy._evaluate_zone_policy_core(
    FintoHass({"person.costantino": "not_home"}), zona_camera(), [zona_camera()], config_casa(), "winter")
verifica(vuota_casa.policy_reason == "home_empty_conservation", "casa vuota: invariata, la notte non c'entra")

print("fasce ricevute dal pannello")
regole = ws._build_rules([
    {"rule_id": "global_day", "name": "Giorno", "days": TUTTI, "start": "07:00", "end": "23:00", "mode": "eco"},
    {"rule_id": None, "name": "Global day", "days": ["sat"], "start": "09:00", "end": "12:00", "mode": "comfort"},
    {"rule_id": "", "name": "Notte!", "days": TUTTI, "start": "23:00", "end": "07:00", "mode": "night"},
    {"rule_id": "global_day", "name": "Doppione", "days": ["sun"], "start": "10:00", "end": "11:00", "mode": "comfort"},
])
ids = [r.rule_id for r in regole]
verifica(ids[0] == "global_day", "l'id esistente resta")
verifica(ids[1] == "global_day_2", f"una nuova non ruba l'id di una esistente ({ids[1]})")
verifica(ids[2] == "notte", f"id dal nome, senza simboli ({ids[2]})")
verifica(len(set(ids)) == 4, f"id tutti diversi anche con un doppione ({ids})")
verifica(ws._hhmm("07:05") == "07:05", "07:05 valida")
for cattiva in ("7:05", "24:00", "07:60", "", "ab:cd"):
    try:
        ws._hhmm(cattiva)
        verifica(False, f"{cattiva!r} doveva essere rifiutata")
    except _Invalid:
        verifica(True, f"{cattiva!r} rifiutata")
verifica(ws._days(["sun", "mon", "mon"]) == ["mon", "sun"], "giorni in ordine e senza doppioni")
try:
    ws._days([])
    verifica(False, "nessun giorno doveva essere rifiutato")
except _Invalid:
    verifica(True, "nessun giorno: rifiutato")
verifica("auto" not in ws.SCHEDULE_MODES, "una fascia non puo' essere 'auto'")

print("salvataggio per stagione")
c = GlobalConfig(schedule_rules=[GIORNO], schedule_rules_winter=[], schedule_rules_summer=[])
verifica([r.rule_id for r in ws._season_rules(c, "winter")] == ["global_day"],
         "inverno vuoto: si mostra la lista generica, come fa la policy")
ws._apply_season_rules(c, "summer", [NOTTE])
verifica(c.schedule_rules_summer == [NOTTE] and c.schedule_rules == [GIORNO], "estate: la generica non cambia")
ws._apply_season_rules(c, "winter", [NOTTE, GIORNO])
verifica(c.schedule_rules == [NOTTE, GIORNO], "inverno: la generica resta allineata (compatibilita')")

print("salvataggio dal pannello: risponde subito, la centralina dopo")
import asyncio  # noqa: E402

const = importlib.import_module("termog.const")


class FintaStorage:
    def __init__(self, cfg, zone):
        self.config = types.SimpleNamespace(global_config=cfg, zones=zone)
        self.salvataggi = 0

    async def async_update_global_config(self, cfg, **_k):
        self.config.global_config = cfg
        self.salvataggi += 1


class FintiServizi:
    def __init__(self, fallisce=()):
        self.chiamate = []
        self.fallisce = set(fallisce)

    async def async_call(self, dominio, servizio, dati, blocking=False):
        await asyncio.sleep(0)
        self.chiamate.append(dati["zone_id"])
        if dati["zone_id"] in self.fallisce:
            raise RuntimeError("centralina muta")


class FintaConnessione:
    def __init__(self):
        self.risultati = []

    def send_result(self, msg_id, payload):
        self.risultati.append(payload)

    def send_error(self, msg_id, codice, testo):
        self.risultati.append({"errore": codice, "testo": testo})


async def salva_dal_pannello():
    ORA[0] = alle(0, "21:30")
    zone = [ZoneDefinition("z1", "camera"), ZoneDefinition("z2", "salone")]
    storage = FintaStorage(config_casa(), zone)
    entry = {
        const.DATA_STORAGE: storage,
        const.DATA_COORDINATOR: types.SimpleNamespace(observed_season="winter"),
        const.DATA_SCHEDULE_MODES: {"z1": "eco", "z2": "eco"},
    }
    compiti = []
    hass = types.SimpleNamespace(
        data={const.DOMAIN: {"e1": entry}},
        services=FintiServizi(fallisce={"z2"}),
        async_create_task=lambda coro: compiti.append(coro),
    )
    conn = FintaConnessione()
    notte_alle_21 = [
        {"rule_id": "global_day", "name": "Day", "days": TUTTI, "start": "07:00", "end": "21:00", "mode": "eco"},
        {"rule_id": "global_night", "name": "Night", "days": TUTTI, "start": "21:00", "end": "07:00", "mode": "night"},
    ]
    await ws.ws_set_schedule(hass, conn, {"id": 1, "season": "winter", "rules": notte_alle_21})
    risposta = conn.risultati[0]
    verifica(storage.salvataggi == 1, "fasce salvate una volta")
    verifica(risposta.get("zones_changed") == ["z1", "z2"], f"zone che cambiano adesso: {risposta.get('zones_changed')}")
    verifica(hass.services.chiamate == [], "la risposta parte prima di scrivere sulla centralina")
    verifica(entry[const.DATA_SCHEDULE_MODES] == {"z1": "night", "z2": "night"}, "fotografia aggiornata prima di applicare")
    for coro in compiti:
        await coro
    verifica(hass.services.chiamate == ["z1", "z2"], "poi la policy si riapplica alle due zone, una alla volta")
    verifica(entry[const.DATA_SCHEDULE_MODES] == {"z1": "night"},
             "la zona fallita esce dalla fotografia: il controllo al minuto la ritenta")
    conn2 = FintaConnessione()
    compiti.clear()
    await ws.ws_set_schedule(hass, conn2, {"id": 2, "season": "winter", "rules": notte_alle_21})
    verifica(conn2.risultati[0]["zones_changed"] == ["z2"] and len(compiti) == 1,
             "risalvando senza cambiare niente si ritenta solo la zona fallita")
    for coro in compiti:
        coro.close()


asyncio.run(salva_dal_pannello())

print("pannello e Python danno la stessa settimana")
node = shutil.which("node")
if node is None:
    print("  --   node non c'e': confronto saltato")
else:
    random.seed(6122026)
    casi = []
    for _ in range(40):
        def ora_a_caso():
            return f"{random.randrange(24):02d}:{random.choice([0, 0, 15, 30, 45, 59]):02d}"
        casi.append({
            "days": random.sample(TUTTI, random.randint(1, 7)),
            "start": ora_a_caso(),
            "end": random.choice([ora_a_caso(), "00:00", "07:00", "23:00"]),
        })
    casi += [{"days": TUTTI, "start": "07:00", "end": "23:00"},
             {"days": TUTTI, "start": "23:00", "end": "07:00"},
             {"days": ["fri"], "start": "23:00", "end": "07:00"},
             {"days": ["sun"], "start": "00:00", "end": "00:00"}]
    programma = (
        "const fs=require('fs');const vm=require('vm');"
        "const ctx={HTMLElement:class{},customElements:{get(){return undefined},define(){}},URL,console};vm.createContext(ctx);"
        # Il pannello e' un modulo ES (import.meta.url): qui gira come script,
        # quindi l'indirizzo si sostituisce con uno finto.
        "vm.runInContext(fs.readFileSync(process.argv[1],'utf8')"
        ".replace('import.meta.url',JSON.stringify('http://x/termogea-panel.js?v=prova'))+"
        "';globalThis.__t={compileRule,ruleMatches};',ctx);"
        "const casi=JSON.parse(process.argv[2]);"
        "const out=casi.map(c=>{const k=ctx.__t.compileRule(c);let s='';"
        "for(let d=0;d<7;d++)for(let m=0;m<1440;m++)s+=ctx.__t.ruleMatches(k,d,m)?'1':'0';return s;});"
        "process.stdout.write(JSON.stringify(out));"
    )
    res = subprocess.run(
        [node, "-e", programma, str(PKG / "panel" / "termogea-panel.js"), json.dumps(casi)],
        capture_output=True, text=True, timeout=60,
    )
    if res.returncode != 0:
        verifica(False, f"node e' fallito: {res.stderr.strip()[:300]}")
    else:
        da_js = json.loads(res.stdout)
        diversi = 0
        for caso, bit_js in zip(casi, da_js):
            regola = ScheduleRule("r", "r", caso["days"], caso["start"], caso["end"], "eco")
            bit_py = "".join(
                "1" if m(regola, TUTTI[d], TUTTI[(d - 1) % 7], dt.time(mm // 60, mm % 60)) else "0"
                for d in range(7) for mm in range(1440)
            )
            if bit_py != bit_js:
                diversi += 1
                print(f"       diverso: {caso}")
        verifica(diversi == 0, f"{len(casi)} fasce, 10.080 minuti ciascuna: stessa risposta")

if fallite:
    print(f"\n{fallite} verifiche fallite")
    raise SystemExit(1)
print("\ntutto ok")
