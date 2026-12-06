"""Riapplica la policy alle zone che hanno appena cambiato fascia oraria.

Lo usano sia il controllo al minuto (__init__._setup_schedule_listener) sia il
salvataggio delle fasce dal pannello (websocket_api.ws_set_schedule), che
gira in sottofondo: la centralina e' un server PHP lento e il 06/12/2026 ha
impiegato circa un minuto per ricevere 12 zone, troppo per far aspettare il
pannello.
"""

from __future__ import annotations

import logging

from homeassistant.core import HomeAssistant

from .const import ATTR_ZONE_ID, DATA_SCHEDULE_MODES, DOMAIN, SERVICE_APPLY_ZONE_POLICY

_LOGGER = logging.getLogger(__name__)


async def async_apply_schedule_change(
    hass: HomeAssistant, entry_data: dict, zone_ids: list[str]
) -> list[str]:
    """Riapplica la policy alle zone indicate, una alla volta.

    Una zona che fallisce esce dalla fotografia dei modi (DATA_SCHEDULE_MODES):
    al controllo del minuto dopo risulta di nuovo "cambiata" e si ritenta.
    Ritorna le zone fallite.
    """
    failed: list[str] = []
    for zone_id in zone_ids:
        try:
            await hass.services.async_call(
                DOMAIN,
                SERVICE_APPLY_ZONE_POLICY,
                {ATTR_ZONE_ID: zone_id},
                blocking=True,
            )
        except Exception as err:  # noqa: BLE001 - nessuna zona deve bloccare le altre
            failed.append(zone_id)
            entry_data.get(DATA_SCHEDULE_MODES, {}).pop(zone_id, None)
            _LOGGER.warning(
                "Termogea: cambio di fascia non applicato alla zona %s, ritento fra un minuto: %s",
                zone_id,
                err,
            )
    return failed
