"""Porta aperta: spegne le zone collegate dopo un minuto, le riaccende alla chiusura.

La decisione sta in policy.door_pause_active, che guarda da quanto la porta e'
aperta. Qui c'e' solo chi la fa scattare al momento giusto, perche' nessun
altro lo farebbe: la policy si riapplica quando cambia la presenza, la fascia
o l'impianto, e un minuto che passa a porta aperta non e' un evento.

- Porta che si apre: si aggiorna subito la card (il simbolo della porta) e si
  mette un timer al minuto; se scade a porta ancora aperta si riapplica la
  policy alle zone di quella porta, che le spegne.
- Porta che si chiude prima del minuto: si toglie il timer e basta. Nessuna
  scrittura sulla centralina: la porta d'ingresso si apre decine di volte al
  giorno per pochi secondi.
- Porta che si chiude dopo: si riapplica la policy, che riaccende le zone.

Chiesto dall'utente il 09/12/2026 per salone e pranzo con il contatto porta
dello Shelly (binary_sensor.porta_stato_reale).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
import logging

from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant, State, callback
from homeassistant.helpers.event import async_call_later, async_track_state_change_event
from homeassistant.util import dt as dt_util

from .const import DOOR_OPEN_DELAY_SECONDS
from .policy import door_pause_active, evaluate_zone_policy

_LOGGER = logging.getLogger(__name__)

# Il timer scatta un secondo dopo il minuto: door_pause_active confronta con
# ">=" e un timer puntuale al millisecondo potrebbe arrivare un soffio prima.
_MARGIN_SECONDS = 1.0
# Una scrittura fallita (centralina occupata, rete) si ritenta dopo un minuto,
# finche' la porta resta nello stesso stato.
RETRY_SECONDS = 60.0


def _is_open(state: State | None) -> bool:
    return state is not None and (state.state or "").lower() == "on"


class DoorPauseManager:
    """Timer e riapplicazioni per le zone che hanno un sensore porta."""

    def __init__(
        self,
        hass: HomeAssistant,
        storage,
        coordinator,
        apply_zone: Callable[[str], Awaitable[None]],
    ) -> None:
        self._hass = hass
        self._storage = storage
        self._coordinator = coordinator
        self._apply_zone = apply_zone
        self._timers: dict[str, CALLBACK_TYPE] = {}
        # Zone spente per la porta da questo processo: alla chiusura vanno
        # riaccese anche se la lettura della centralina non le mostra ancora
        # spente (la rilettura dopo una scrittura arriva qualche secondo dopo).
        self._paused: set[str] = set()

    def door_zones(self) -> dict[str, list[str]]:
        """Sensore porta -> zone che lo usano."""
        doors: dict[str, list[str]] = {}
        for zone in self._storage.config.zones:
            if zone.door_sensor:
                doors.setdefault(zone.door_sensor, []).append(zone.zone_id)
        return doors

    @callback
    def async_start(self) -> CALLBACK_TYPE | None:
        """Ascolta le porte configurate; None se nessuna zona ne ha una."""
        doors = self.door_zones()
        if not doors:
            return None
        unsub = async_track_state_change_event(
            self._hass, list(doors), self._async_door_changed
        )
        # Porta gia' aperta all'avvio di Home Assistant: last_changed e'
        # l'istante del ripristino, quindi le zone si rispengono dopo un minuto.
        # Porta chiusa all'avvio ma zona rimasta spenta da prima del riavvio:
        # la si riaccende adesso.
        for entity_id in doors:
            if _is_open(self._hass.states.get(entity_id)):
                self._schedule_open(entity_id)
            else:
                self._hass.async_create_task(self._async_door_closed(entity_id))
        _LOGGER.debug("Termogea: porte controllate %s", doors)

        @callback
        def _stop() -> None:
            unsub()
            for cancel in self._timers.values():
                cancel()
            self._timers.clear()

        return _stop

    def _cancel(self, entity_id: str) -> None:
        cancel = self._timers.pop(entity_id, None)
        if cancel is not None:
            cancel()

    @callback
    def _async_door_changed(self, event: Event) -> None:
        entity_id = event.data["entity_id"]
        was_open = _is_open(event.data.get("old_state"))
        is_open = _is_open(event.data.get("new_state"))
        if was_open == is_open:
            return
        # Il simbolo sulla card deve comparire subito, non al prossimo giro di
        # lettura della centralina: gli attributi delle climate si ricalcolano
        # a ogni aggiornamento del coordinator, e questo non legge nulla.
        self._coordinator.async_update_listeners()
        self._cancel(entity_id)
        if is_open:
            self._schedule_open(entity_id)
        else:
            self._hass.async_create_task(self._async_door_closed(entity_id))

    def _schedule_open(self, entity_id: str) -> None:
        state = self._hass.states.get(entity_id)
        if not _is_open(state):
            return
        elapsed = (dt_util.utcnow() - state.last_changed).total_seconds()
        delay = max(0.0, DOOR_OPEN_DELAY_SECONDS - elapsed) + _MARGIN_SECONDS
        self._later(entity_id, delay, self._async_open_expired)

    def _later(
        self,
        entity_id: str,
        delay: float,
        job: Callable[[str], Awaitable[None]],
    ) -> None:
        self._cancel(entity_id)

        @callback
        def _fire(_now) -> None:
            self._timers.pop(entity_id, None)
            self._hass.async_create_task(job(entity_id))

        self._timers[entity_id] = async_call_later(self._hass, delay, _fire)

    async def _async_open_expired(self, entity_id: str) -> None:
        """Scaduto il minuto a porta aperta: si spengono le sue zone."""
        if not _is_open(self._hass.states.get(entity_id)):
            return
        failed = False
        for zone_id in self.door_zones().get(entity_id, []):
            zone = self._storage.get_zone(zone_id)
            # Gia' spenta (si arriva qui anche dal ritentativo di una zona
            # sorella fallita): non si riscrive.
            if zone_id in self._paused:
                continue
            if zone is None or not door_pause_active(self._hass, zone):
                continue
            _LOGGER.info(
                "Termogea: %s aperta da un minuto, spengo la zona %s", entity_id, zone_id
            )
            if await self._async_apply(zone_id):
                self._paused.add(zone_id)
            else:
                failed = True
        if failed:
            self._later(entity_id, RETRY_SECONDS, self._async_open_expired)

    async def _async_door_closed(self, entity_id: str) -> None:
        """Porta chiusa: si riaccendono le zone che erano state spente per lei."""
        if _is_open(self._hass.states.get(entity_id)):
            return
        failed = False
        for zone_id in self.door_zones().get(entity_id, []):
            if zone_id not in self._paused and not self._left_off_by_door(zone_id):
                continue
            _LOGGER.info("Termogea: %s chiusa, riapplico la zona %s", entity_id, zone_id)
            if await self._async_apply(zone_id):
                self._paused.discard(zone_id)
            else:
                failed = True
        if failed:
            self._later(entity_id, RETRY_SECONDS, self._async_door_closed)

    def _left_off_by_door(self, zone_id: str) -> bool:
        """Zona spenta sulla centralina che invece la policy vuole accesa.

        Serve per le zone spente dalla porta prima di un riavvio di Home
        Assistant, che _paused non ricorda. Quelle spente per un altro motivo
        (casa vuota, nessuno assegnato in casa) non si toccano: la policy le
        vuole spente comunque.
        """
        data = self._coordinator.data or {}
        snapshot = data.get(zone_id)
        zone = self._storage.get_zone(zone_id)
        if snapshot is None or zone is None or snapshot.hvac_mode != "off":
            return False
        decision = evaluate_zone_policy(
            self._hass,
            zone,
            self._storage.config.zones,
            self._storage.config.global_config,
            getattr(self._coordinator, "observed_season", None),
            dew_point=snapshot.dew_point,
        )
        return decision.zone_enabled

    async def _async_apply(self, zone_id: str) -> bool:
        try:
            await self._apply_zone(zone_id)
        except Exception as err:  # noqa: BLE001 - nessuna zona deve bloccare le altre
            _LOGGER.warning(
                "Termogea: zona %s non aggiornata per la porta, ritento fra un minuto: %s",
                zone_id,
                err,
            )
            return False
        return True
