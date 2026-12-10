"""Prova: i servizi reggono una ricarica dell'integrazione a meta' giro.

Il 09/12/2026 termogea.apply_all_zone_policies e' morto cinque volte con
"dictionary changed size during iteration": scorreva hass.data[DOMAIN] dal vivo,
ogni zona aspetta la centralina, e intanto il salvataggio delle opzioni
ricaricava l'integrazione (la voce sparisce e ricompare).

Qui si prende il servizio vero da __init__.py (solo quella funzione, con ast),
lo si esegue con una _apply_policy finta che a meta' giro simula la ricarica, e
si controlla che non esploda e che non usi piu' la voce vecchia. In piu' un
controllo sul testo: nessun ciclo sul dizionario vivo in tutto __init__.py.

Si lancia con: python3 tests/prova_servizi_ricarica.py
"""

from __future__ import annotations

import ast
import asyncio
import textwrap
from pathlib import Path

SORGENTE = Path(__file__).resolve().parents[1] / "custom_components" / "termogea" / "__init__.py"
testo = SORGENTE.read_text()
albero = ast.parse(testo)

fallite = 0


def verifica(cond, messaggio):
    global fallite
    if cond:
        print(f"  ok   {messaggio}")
    else:
        fallite += 1
        print(f"  FAIL {messaggio}")


def funzione(nome):
    for nodo in ast.walk(albero):
        if isinstance(nodo, ast.AsyncFunctionDef) and nodo.name == nome:
            return textwrap.dedent(ast.get_source_segment(testo, nodo))
    raise SystemExit(f"funzione {nome} non trovata in {SORGENTE}")


print("nessun ciclo sul dizionario vivo")
vivi = []
for nodo in ast.walk(albero):
    if isinstance(nodo, (ast.For, ast.AsyncFor)):
        it = nodo.iter
        # hass.data[DOMAIN].values() / .items() / .keys() usato direttamente
        if (
            isinstance(it, ast.Call)
            and isinstance(it.func, ast.Attribute)
            and it.func.attr in {"values", "items", "keys"}
            and "hass.data[DOMAIN]" in ast.unparse(it.func.value)
        ):
            vivi.append(nodo.lineno)
verifica(not vivi, f"ogni ciclo su hass.data[DOMAIN] scorre una copia (righe vive: {vivi})")


class Zona:
    def __init__(self, zone_id):
        self.zone_id = zone_id


class Config:
    def __init__(self, zone):
        self.zones = zone


class Storage:
    def __init__(self, zone):
        self.config = Config(zone)


class Hass:
    def __init__(self):
        self.data = {}


DOMAIN = "termogea"
DATA_STORAGE = "storage"


def prepara(ricarica_dopo):
    """Servizio vero + _apply_policy finta che ricarica dopo N zone."""
    hass = Hass()
    vecchia = {DATA_STORAGE: Storage([Zona(f"zona_{i}") for i in range(1, 7)])}
    hass.data[DOMAIN] = {"voce": vecchia}
    applicate = []

    async def _apply_policy(zone, entry_data):
        await asyncio.sleep(0)
        applicate.append((zone.zone_id, entry_data is vecchia))
        if len(applicate) == ricarica_dopo:
            # Ricarica: la voce sparisce e ne arriva una nuova, con lo stesso id.
            hass.data[DOMAIN].pop("voce")
            hass.data[DOMAIN]["voce"] = {DATA_STORAGE: Storage([Zona("zona_1")])}
            hass.data[DOMAIN]["altra"] = {DATA_STORAGE: Storage([])}

    spazio = {
        "hass": hass,
        "DOMAIN": DOMAIN,
        "DATA_STORAGE": DATA_STORAGE,
        "ServiceCall": object,
        "TermogeaStorageManager": object,
        "_apply_policy": _apply_policy,
    }
    exec(funzione("_apply_all_zone_policies_service"), spazio)
    return spazio["_apply_all_zone_policies_service"], applicate


print("apply_all_zone_policies con ricarica a meta' giro")
servizio, applicate = prepara(ricarica_dopo=2)
try:
    asyncio.run(servizio(None))
    errore = None
except RuntimeError as err:
    errore = err
verifica(errore is None, f"nessun errore ({errore})")
verifica(
    [z for z, _ in applicate] == ["zona_1", "zona_2"],
    f"si ferma appena la voce e' stata sostituita ({[z for z, _ in applicate]})",
)
verifica(all(vecchia for _, vecchia in applicate), "nessuna scrittura con la voce vecchia dopo la ricarica")

servizio, applicate = prepara(ricarica_dopo=0)
asyncio.run(servizio(None))
verifica(len(applicate) == 6, f"senza ricarica ripassa tutte e sei le zone ({len(applicate)})")

print()
if fallite:
    print(f"{fallite} verifiche fallite")
    raise SystemExit(1)
print("tutte le verifiche passate")
