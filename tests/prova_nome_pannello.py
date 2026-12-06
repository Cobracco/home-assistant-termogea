"""Prova il nome del pannello, che cambia a ogni versione del file.

    python3 -I tests/prova_nome_pannello.py

Niente pytest: basta Python, e node per la parte JS (senza node quella parte
si salta). Esce 0 se tutto passa.

IL PROBLEMA. Il 06/12/2026, dopo l'aggiornamento e il riavvio di Home
Assistant, l'app sul telefono (Chrome su Android 10) continuava a mostrare il
pannello vecchio, con l'errore "the name termogea-config-panel has already
been used with this registry". Due cause: il nome fisso del custom element
(non si puo' ridefinire nella stessa pagina) e, soprattutto, il percorso
/static/: il service worker di Home Assistant lo serve dalla propria cache
ignorando il ?v=, e il telefono eseguiva ancora il file della 0.2.11 (l'errore
indicava la riga 640, dove stava la definizione nella 0.2.11). Con il solo
nome per versione (0.2.14) il file vecchio definiva il nome vecchio e il
pannello restava bianco.

COSA PROVA. Che panel.py registri il pannello fuori da /static/, con un
indirizzo ?v=<etichetta> e un nome che contiene la stessa etichetta; che il JS, caricato come modulo ES
da quell'indirizzo come fa Home Assistant, definisca esattamente quel nome;
che due versioni diverse si registrino una accanto all'altra senza errori e
che la stessa versione caricata due volte non dia errore. Non prova il
frontend vero di Home Assistant.
"""

import asyncio
import json
import shutil
import subprocess
import sys
import types
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
PKG = REPO / "custom_components" / "termogea"
JS = PKG / "panel" / "termogea-panel.js"
if not JS.exists():
    raise SystemExit(f"repo non trovato in {REPO}")


def _stub(nome, **attrs):
    m = types.ModuleType(nome)
    m.__path__ = []
    for k, v in attrs.items():
        setattr(m, k, v)
    sys.modules[nome] = m
    return m


registrati = []


async def _registra(hass, **kwargs):
    registrati.append(kwargs)


class _StaticPathConfig:
    def __init__(self, url, path, cache_headers=True):
        self.url, self.path, self.cache_headers = url, path, cache_headers


async def _integrazione(hass, dominio):
    return types.SimpleNamespace(version="9.9.9")


_stub("homeassistant")
_stub("homeassistant.core", HomeAssistant=object, callback=lambda f: f)
_frontend = _stub("homeassistant.components.frontend", async_remove_panel=lambda *a, **k: None)
_panel_custom = _stub("homeassistant.components.panel_custom", async_register_panel=_registra)
_stub("homeassistant.components", frontend=_frontend, panel_custom=_panel_custom)
_stub("homeassistant.components.http", StaticPathConfig=_StaticPathConfig)
_stub("homeassistant.loader", async_get_integration=_integrazione)

import importlib  # noqa: E402

_pkg = types.ModuleType("termog")
_pkg.__path__ = [str(PKG)]
sys.modules["termog"] = _pkg
_stub("termog.const", DOMAIN="termogea")
panel = importlib.import_module("termog.panel")

fallite = 0


def verifica(cond, messaggio):
    global fallite
    if cond:
        print(f"  ok   {messaggio}")
    else:
        fallite += 1
        print(f"  FAIL {messaggio}")


print("etichetta e nome in Python")
contenuto = JS.read_bytes()
tag = panel.panel_tag("0.2.14", contenuto)
verifica(tag.startswith("0.2.14-") and len(tag) == len("0.2.14-") + 8, f"versione + impronta di 8 cifre ({tag})")
verifica(panel.panel_tag("0.2.14", contenuto + b" ") != tag, "un file diverso con la stessa versione cambia etichetta")
verifica(panel.panel_tag("0.2.14", None) == "0.2.14", "file illeggibile: solo la versione")
nome = panel.panel_component_name(tag)
verifica(nome == f"termogea-config-panel-{tag.replace('.', '-')}", f"nome dal tag ({nome})")
verifica(panel.panel_component_name("") == "termogea-config-panel", "senza etichetta: il nome di sempre")
verifica(panel.panel_component_name("1.0 Beta_2") == "termogea-config-panel-1-0-beta-2", "solo minuscole, cifre e trattini")

print("registrazione in Home Assistant")


class FintoHass:
    def __init__(self):
        self.data = {}
        self.statici = []
        self.http = types.SimpleNamespace(async_register_static_paths=self._statici)

    async def _statici(self, configs):
        self.statici.extend(configs)

    async def async_add_executor_job(self, fn, *args):
        return fn(*args)


hass = FintoHass()
asyncio.run(panel.async_register_panel(hass))
verifica(len(registrati) == 1, "pannello registrato una volta")
reg = registrati[0]
atteso_tag = panel.panel_tag("9.9.9", contenuto)
verifica(reg["module_url"] == f"/termogea_panel/termogea-panel.js?v={atteso_tag}", f"indirizzo con l'etichetta ({reg['module_url']})")
# Il service worker di Home Assistant (sw-modern.js, 2026.12) serve questi
# percorsi dalla cache per sempre, ignorando il ?v=: il pannello non deve
# stare li' sotto, o il telefono esegue la versione vecchia (06/12/2026).
CACHE_PER_SEMPRE = ("/static/", "/frontend_latest/", "/frontend_es5/")
verifica(not reg["module_url"].startswith(CACHE_PER_SEMPRE),
         "fuori dai percorsi che il service worker tiene in cache ignorando il ?v=")
verifica([c.url for c in hass.statici] == ["/termogea_panel/termogea-panel.js"] and hass.statici[0].path == str(JS),
         "il file servito e' proprio quello del pannello")
verifica(reg["webcomponent_name"] == panel.panel_component_name(atteso_tag), f"nome con la stessa etichetta ({reg['webcomponent_name']})")
asyncio.run(panel.async_register_panel(hass))
verifica(len(registrati) == 1, "una seconda entry non lo registra di nuovo")

print("il JS sceglie lo stesso nome")
node = shutil.which("node")
if node is None:
    print("  --   node non c'e': parte JS saltata")
else:
    programma = """
const { pathToFileURL } = await import('node:url');
const definiti = [];
globalThis.HTMLElement = class {};
globalThis.customElements = {
  get: (n) => (definiti.includes(n) ? {} : undefined),
  define: (n) => {
    if (definiti.includes(n)) throw new Error('already been used: ' + n);
    definiti.push(n);
  },
};
const base = pathToFileURL(process.argv[1]).href;
const errori = [];
for (const tag of JSON.parse(process.argv[2])) {
  try { await import(base + '?v=' + encodeURIComponent(tag)); }
  catch (e) { errori.push(String(e)); }
}
process.stdout.write(JSON.stringify({ definiti, errori }));
"""
    tags = [atteso_tag, atteso_tag, "0.2.15-abcdef12"]
    res = subprocess.run(
        [node, "--input-type=module", "-e", programma, str(JS), json.dumps(tags)],
        capture_output=True, text=True, timeout=60,
    )
    if res.returncode != 0:
        verifica(False, f"node e' fallito: {res.stderr.strip()[:300]}")
    else:
        out = json.loads(res.stdout)
        verifica(out["errori"] == [], f"nessun errore ({out['errori']})")
        verifica(out["definiti"][:1] == [reg["webcomponent_name"]],
                 f"caricato da module_url definisce il nome registrato ({out['definiti'][:1]})")
        verifica(len(out["definiti"]) == 2, "stessa versione due volte: un solo elemento, nessun errore")
        verifica(out["definiti"][1:] == [panel.panel_component_name("0.2.15-abcdef12")],
                 "versione nuova nella stessa pagina: si registra accanto alla vecchia")

if fallite:
    print(f"\n{fallite} verifiche fallite")
    raise SystemExit(1)
print("\ntutto ok")
