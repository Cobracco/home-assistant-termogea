"""Registrazione del pannello di configurazione Termogea.

Il pannello e' una pagina intera nella barra laterale di Home Assistant: e'
l'unico modo per avere una vera interfaccia grafica (griglia delle zone,
selezione multipla, modifica in blocco). I form del config flow restano per la
connessione alla centralina e per il mapping tecnico dei registri.

Si serve un singolo file JavaScript statico, senza build system, come fa la
card Lovelace gia' in uso.
"""

from __future__ import annotations

import hashlib
import logging
import re
from pathlib import Path

from homeassistant.components import frontend, panel_custom
from homeassistant.components.http import StaticPathConfig
from homeassistant.core import HomeAssistant, callback
from homeassistant.loader import async_get_integration

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

# Radice del nome del custom element. Il nome vero ha in coda l'etichetta del
# file (versione + impronta, vedi panel_component_name) e il JS lo ricava
# dallo stesso ?v= del proprio indirizzo: i due devono coincidere, altrimenti
# Home Assistant mostra una pagina bianca senza errori evidenti.
PANEL_COMPONENT_NAME = "termogea-config-panel"
PANEL_URL_PATH = "termogea"
PANEL_TITLE = "Termogea"
PANEL_ICON = "mdi:home-thermometer"

PANEL_FILENAME = "termogea-panel.js"
# MAI sotto /static/: il service worker del frontend di Home Assistant serve
# tutto cio' che sta sotto /static/, /frontend_latest/ e /frontend_es5/ con
# CacheFirst e ignoreSearch, cioe' dalla propria cache, per sempre e
# ignorando il ?v=. Lo usa per i file del frontend, che hanno l'impronta nel
# nome. Il 06/12/2026 il telefono ha continuato a eseguire il pannello della
# 0.2.11 anche dopo due aggiornamenti: con la 0.2.14 il file vecchio
# definiva il nome vecchio e il pannello restava bianco. Fuori da quei
# percorsi il service worker non interviene e il ?v= funziona.
PANEL_STATIC_URL = f"/{DOMAIN}_panel/{PANEL_FILENAME}"

# Chiavi in hass.data: il pannello e' uno solo anche con piu' impianti.
# Il percorso statico ha un flag proprio perche' va registrato una volta sola
# anche se la registrazione del pannello fallisce: aiohttp solleva se la
# stessa rotta viene aggiunta due volte.
DATA_PANEL_REGISTERED = f"{DOMAIN}_panel_registered"
DATA_STATIC_REGISTERED = f"{DOMAIN}_panel_static_registered"


def panel_tag(version: str, content: bytes | None) -> str:
    """Etichetta del file del pannello: versione dell'integrazione + impronta.

    L'impronta del contenuto copre anche gli aggiornamenti HACS senza cambio
    di versione (HACS segue i commit, non le release).
    """
    if not content:
        return version
    return f"{version}-{hashlib.sha256(content).hexdigest()[:8]}"


def panel_component_name(tag: str) -> str:
    """Nome del custom element per una certa etichetta del file.

    Un nome che cambia con il file serve alle app sul telefono: dopo un
    riavvio di Home Assistant si ricollegano SENZA ricaricare la pagina e
    caricano il pannello nuovo, ma un browser non accetta di registrare due
    volte lo stesso nome ("has already been used with this registry", visto
    il 06/12/2026 da Chrome su Android) e restava il pannello vecchio finche'
    non si chiudeva l'app. Con un nome nuovo a ogni versione il pannello
    nuovo si registra accanto al vecchio e Home Assistant usa quello.

    Stessa regola di panelElementName() nel JS: minuscole, tutto cio' che
    non e' lettera o cifra diventa un trattino.
    """
    slug = re.sub(r"[^a-z0-9]+", "-", tag.lower()).strip("-")
    return f"{PANEL_COMPONENT_NAME}-{slug}" if slug else PANEL_COMPONENT_NAME


async def async_register_panel(hass: HomeAssistant) -> None:
    """Serve the panel JS and add the sidebar entry, once per Home Assistant."""
    if hass.data.get(DATA_PANEL_REGISTERED):
        return

    panel_path = Path(__file__).parent / "panel" / PANEL_FILENAME

    # L'etichetta fa da cache buster e da nome del custom element: senza, dopo
    # un aggiornamento il browser continuerebbe a usare il pannello vecchio.
    try:
        integration = await async_get_integration(hass, DOMAIN)
        version = str(integration.version or "0")
    except Exception:  # noqa: BLE001 - il cache buster non deve impedire il pannello
        version = "0"
    try:
        content = await hass.async_add_executor_job(panel_path.read_bytes)
    except OSError:
        content = None
    tag = panel_tag(version, content)
    component_name = panel_component_name(tag)

    if not hass.data.get(DATA_STATIC_REGISTERED):
        await hass.http.async_register_static_paths(
            [
                StaticPathConfig(
                    PANEL_STATIC_URL,
                    str(panel_path),
                    # Il file cambia a ogni aggiornamento dell'integrazione e
                    # l'etichetta e' gia' nel module_url: niente cache headers.
                    cache_headers=False,
                )
            ]
        )
        hass.data[DATA_STATIC_REGISTERED] = True

    module_url = f"{PANEL_STATIC_URL}?v={tag}"

    try:
        await panel_custom.async_register_panel(
            hass,
            webcomponent_name=component_name,
            frontend_url_path=PANEL_URL_PATH,
            module_url=module_url,
            sidebar_title=PANEL_TITLE,
            sidebar_icon=PANEL_ICON,
            # Cambiare i setpoint comanda l'impianto: solo amministratori.
            require_admin=True,
            # Vanilla JS con shadow DOM: non serve isolare in un iframe.
            embed_iframe=False,
            # Mostra "Apri pannello" nella pagina dell'integrazione. Il
            # parametro non esiste su tutte le versioni, quindi se manca si
            # riprova senza: il pannello resta comunque nella barra laterale.
            config_panel_domain=DOMAIN,
        )
    except TypeError:
        _LOGGER.debug(
            "config_panel_domain non supportato da questa versione di Home "
            "Assistant: il pannello resta raggiungibile dalla barra laterale"
        )
        await panel_custom.async_register_panel(
            hass,
            webcomponent_name=component_name,
            frontend_url_path=PANEL_URL_PATH,
            module_url=module_url,
            sidebar_title=PANEL_TITLE,
            sidebar_icon=PANEL_ICON,
            require_admin=True,
            embed_iframe=False,
        )
    except ValueError:
        # Gia' registrato (per esempio dopo un reload dell'entry).
        hass.data[DATA_PANEL_REGISTERED] = True
        return

    hass.data[DATA_PANEL_REGISTERED] = True
    _LOGGER.debug(
        "Pannello Termogea registrato su /%s come <%s>", PANEL_URL_PATH, component_name
    )


@callback
def async_unregister_panel(hass: HomeAssistant) -> None:
    """Remove the sidebar entry when the last Termogea entry is removed.

    Senza questo, dopo aver eliminato l'impianto la voce "Termogea" resterebbe
    nella barra laterale fino al riavvio, aprendo un pannello che non trova
    nulla da configurare.

    Il percorso statico del JS non viene rimosso: aiohttp non sa togliere una
    rotta gia' aggiunta. Per questo DATA_STATIC_REGISTERED resta alzato, cosi'
    una successiva riconfigurazione non prova ad aggiungerla una seconda volta.
    """
    if not hass.data.get(DATA_PANEL_REGISTERED):
        return
    frontend.async_remove_panel(hass, PANEL_URL_PATH, warn_if_unknown=False)
    hass.data[DATA_PANEL_REGISTERED] = False
    _LOGGER.debug("Pannello Termogea rimosso da /%s", PANEL_URL_PATH)
