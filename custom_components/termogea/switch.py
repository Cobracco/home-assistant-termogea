"""Switch entities for Termogea global controls."""

from __future__ import annotations

import logging

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import (
    ATTR_ZONE_ID,
    DATA_COORDINATOR,
    DATA_STORAGE,
    DOMAIN,
    SERVICE_APPLY_ALL_ZONE_POLICIES,
    SERVICE_APPLY_ZONE_POLICY,
)
from .entity import controller_device_info

_LOGGER = logging.getLogger(__name__)

# Riaccendendo l'impianto la centralina completa la propria sequenza di avvio e
# azzera gli OnOff di zona. Misurato sull'impianto reale il 2026-12-02: la policy
# riaccende correttamente tutte e 12 le zone, e 12 secondi dopo la centralina le
# rimette tutte a riposo. Le zone restano cosi' ferme a impianto acceso, con i
# setpoint giusti e nessun errore nel log.
#
# Il rimedio e' ripassare quando la centralina si e' assestata. Due giri: il primo
# copre il caso misurato con margine, il secondo una centralina piu' lenta o un
# avvio sotto carico. _apply_policy e' idempotente -- riscrive gli stessi valori
# se sono gia' a posto -- quindi un ripasso di troppo non fa danno.
#
# I due ritardi non possono stare troppo vicini: un giro completo sono 12 zone per
# due scritture l'una, circa 24 secondi misurati, e due ripassi sovrapposti
# scriverebbero sugli stessi registri. 20 e 60 lasciano il margine.
#
# I ritardi decorrono da quando il giro iniziale e' finito, non da quando l'utente
# ha premuto: _async_set_power lo attende. In pratica i ripassi cadono una
# ventina e una sessantina di secondi dopo la fine di quel giro.
#
# Limiti noti, accettati perche' le finestre sono strette e il rimedio costerebbe
# piu' del problema:
#  - un reload dell'integrazione entro i 60 secondi annulla i ripassi senza che
#    nessuno li riprogrammi (si rientra nel guasto, va rifatto lo spegnimento);
#  - un ripasso gia' in esecuzione non si ferma se l'utente spegne: la zona che
#    sta scrivendo in quell'istante puo' restare accesa a impianto spento, finche'
#    la policy non viene richiamata;
#  - una zona spenta a mano nei secondi successivi alla riaccensione viene
#    riaccesa dal ripasso (gli override di setpoint salvati, invece, reggono).
ZONE_REASSERT_DELAYS = (20, 60)


async def async_setup_entry(
    hass,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Termogea switch entities."""
    coordinator = hass.data[DOMAIN][entry.entry_id][DATA_COORDINATOR]
    storage = hass.data[DOMAIN][entry.entry_id][DATA_STORAGE]

    async_add_entities(
        [
            TermogeaGlobalPowerSwitch(
                coordinator,
                storage,
            )
        ]
    )


class TermogeaGlobalPowerSwitch(CoordinatorEntity, SwitchEntity):
    """Master switch to enable/disable all Termogea automations and zones."""

    _attr_icon = "mdi:power"

    def __init__(self, coordinator, storage) -> None:
        super().__init__(coordinator)
        self._storage = storage
        self._attr_name = "Termogea Power"
        self._attr_unique_id = f"{coordinator.config_entry.entry_id}_global_power"
        self._reassert_cancels: list = []

    @property
    def device_info(self) -> DeviceInfo:
        return controller_device_info(self.coordinator.config_entry)

    @property
    def is_on(self) -> bool:
        return bool(self._storage.config.global_config.global_enabled)

    @callback
    def _cancel_zone_reasserts(self) -> None:
        """Annulla i ripassi ancora in attesa."""
        for cancel in self._reassert_cancels:
            cancel()
        self._reassert_cancels = []

    async def _async_reassert_zones(self, _now) -> None:
        """Riapplica la policy a tutte le zone, se l'impianto e' ancora acceso."""
        if not self._storage.config.global_config.global_enabled:
            # Rispento nel frattempo: le zone devono restare a riposo, e
            # riapplicare ora le riaccenderebbe contro la volonta' dell'utente.
            return
        if not self.hass.services.has_service(DOMAIN, SERVICE_APPLY_ZONE_POLICY):
            return

        # Zona per zona, non con apply_all_zone_policies: quel servizio itera
        # senza protezione, quindi un errore sulla zona 5 lascerebbe ferme anche
        # la 6 e tutte le successive -- cioe' lo stesso guasto che si sta
        # rimediando, e di nuovo senza nulla di evidente nel log.
        fallite = []
        for zone in list(self._storage.config.zones):
            try:
                await self.hass.services.async_call(
                    DOMAIN,
                    SERVICE_APPLY_ZONE_POLICY,
                    {ATTR_ZONE_ID: zone.zone_id},
                    blocking=True,
                )
            except Exception:  # noqa: BLE001
                fallite.append(zone.zone_id)

        if fallite:
            # Un ripasso fallito non si propaga: e' una rifinitura, mentre il
            # comando dell'utente e' gia' andato a buon fine. Va pero' detto,
            # perche' una zona ferma a impianto acceso altrimenti non si vede.
            _LOGGER.warning(
                "Termogea: ripasso non riuscito per %s dopo la riaccensione; "
                "quelle zone possono essere rimaste a riposo a impianto acceso",
                ", ".join(fallite),
            )

    @callback
    def _schedule_zone_reasserts(self) -> None:
        """Programma i ripassi delle zone dopo la riaccensione dell'impianto."""
        self._cancel_zone_reasserts()
        for delay in ZONE_REASSERT_DELAYS:
            self._reassert_cancels.append(
                async_call_later(self.hass, delay, self._async_reassert_zones)
            )

    async def async_will_remove_from_hass(self) -> None:
        self._cancel_zone_reasserts()
        await super().async_will_remove_from_hass()

    async def _async_set_power(self, enabled: bool) -> bool:
        """Applica il comando globale. Restituisce True se qualcosa e' cambiato."""
        config = self._storage.config.global_config
        if config.global_enabled == enabled:
            return False

        config.global_enabled = enabled
        await self._storage.async_update_global_config(config)

        if self.hass.services.has_service(DOMAIN, SERVICE_APPLY_ALL_ZONE_POLICIES):
            await self.hass.services.async_call(
                DOMAIN,
                SERVICE_APPLY_ALL_ZONE_POLICIES,
                {},
                blocking=True,
            )
        await self.coordinator.async_request_refresh()
        self.async_write_ha_state()
        return True

    async def async_turn_on(self, **kwargs) -> None:
        """Turn on all zones according to current policy."""
        try:
            acceso_adesso = await self._async_set_power(True)
        except Exception:
            # Il giro iniziale si e' fermato a meta'. global_enabled e' gia'
            # salvato, quindi per Home Assistant l'impianto risulta acceso e un
            # secondo comando ON non farebbe nulla: senza i ripassi le zone non
            # ancora scritte resterebbero a riposo per sempre. Si programmano
            # comunque, poi l'errore prosegue verso l'utente.
            self._schedule_zone_reasserts()
            raise

        if acceso_adesso:
            # Le zone sono state accese adesso, ma la centralina le azzerera' fra
            # poco: si ripassa quando ha finito di avviarsi.
            self._schedule_zone_reasserts()

    async def async_turn_off(self, **kwargs) -> None:
        """Turn off all zones."""
        # Un ripasso in attesa da una riaccensione precedente riaccenderebbe le
        # zone subito dopo questo comando.
        self._cancel_zone_reasserts()
        await self._async_set_power(False)
