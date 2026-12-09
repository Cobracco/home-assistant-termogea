"""Climate entities for Termogea."""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta

from homeassistant.components.climate import ClimateEntity
from homeassistant.components.climate.const import (
    FAN_AUTO,
    FAN_HIGH,
    FAN_LOW,
    FAN_MEDIUM,
    ClimateEntityFeature,
    HVACAction,
    HVACMode,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import UnitOfTemperature
from homeassistant.core import callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.event import async_track_point_in_utc_time
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from .const import (
    ATTR_ACTIVE_MODE,
    ATTR_ASSIGNED_PEOPLE,
    ATTR_ASSIGNED_PEOPLE_PRESENT,
    ATTR_CONDITIONING_ACTIVE,
    ATTR_CUSTOM_SETPOINTS,
    ATTR_DEW_POINT,
    ATTR_DOOR_OPEN,
    ATTR_DOOR_OPEN_SINCE,
    ATTR_DOOR_SENSOR,
    ATTR_EFFECTIVE_TARGET,
    ATTR_ENABLED,
    ATTR_FAN_OVERRIDE_UNTIL,
    ATTR_HEATING_ACTIVE,
    ATTR_IS_COMMON_AREA,
    ATTR_MANUAL_OVERRIDE_ALLOWED,
    ATTR_MAPPING_COMPLETE,
    ATTR_POLICY_REASON,
    ATTR_PRESENCE_DETECTED,
    ATTR_PRESENCE_SENSOR,
    ATTR_SEASON,
    ATTR_SUPPORTS_COOLING,
    ATTR_SUPPORTS_DEHUMIDIFICATION,
    ATTR_ZONE_ENABLED,
    ATTR_ZONE_STATUS_VALUE,
    ATTR_ZONE_ID,
    DATA_COORDINATOR,
    DATA_STORAGE,
    DOMAIN,
    FAN_OVERRIDE_MINUTES,
    FAN_OVERRIDE_RETRY_MAX,
    FAN_OVERRIDE_RETRY_MINUTES,
    FAN_SPEED_NOT_APPLICABLE,
    FAN_SPEED_RAW_BY_MODE,
    SEASON_SUMMER,
    SEASON_WINTER,
    SERVICE_APPLY_ZONE_POLICY,
)
from .entity import zone_device_info
from .models import ZoneDefinition
from .policy import (
    conditioning_is_cooling,
    door_open_since,
    door_pause_active,
    evaluate_zone_policy,
    is_zone_conditioning_active,
    resolve_active_season,
)

_LOGGER = logging.getLogger(__name__)

# const.py scrive i quattro modi ventola come stringhe, per non dover importare
# il pacchetto climate di Home Assistant in un modulo che leggono anche il
# flusso di configurazione e il coordinator. Qui il pacchetto c'e' gia', quindi
# qui si verifica: se una versione futura di Home Assistant rinominasse uno di
# quei modi, l'elenco pubblicato dall'entita' non corrisponderebbe piu' a quello
# che il frontend si aspetta, e il comando smetterebbe di funzionare senza un
# errore. Meglio una riga a log che un comando muto.
_FAN_MODES_HA = {FAN_AUTO, FAN_LOW, FAN_MEDIUM, FAN_HIGH}
if _FAN_MODES_HA != set(FAN_SPEED_RAW_BY_MODE):
    _LOGGER.error(
        "I modi ventola di Termogea (%s) non corrispondono piu' a quelli di "
        "Home Assistant (%s): il comando della velocita' ventola non "
        "funzionera' finche' FAN_SPEED_RAW_BY_MODE in const.py non viene "
        "allineato",
        sorted(FAN_SPEED_RAW_BY_MODE),
        sorted(_FAN_MODES_HA),
    )


async def async_setup_entry(
    hass,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up climate entities."""
    coordinator = hass.data[DOMAIN][entry.entry_id][DATA_COORDINATOR]
    storage = hass.data[DOMAIN][entry.entry_id][DATA_STORAGE]
    zones = [zone for zone in storage.config.zones if zone.mapping_complete]
    async_add_entities(TermogeaClimateEntity(coordinator, storage, zone) for zone in zones)


class TermogeaClimateEntity(CoordinatorEntity, ClimateEntity):
    """Representation of a Termogea zone."""

    _attr_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_supported_features = ClimateEntityFeature.TARGET_TEMPERATURE

    def __init__(self, coordinator, storage, zone: ZoneDefinition) -> None:
        super().__init__(coordinator)
        self._storage = storage
        self._zone_id = zone.zone_id
        self._manual_override_unsub = None
        self._fan_override_unsub = None
        # Il rientro a scadenza e il comando dell'utente scrivono sullo stesso
        # registro e sulla stessa scadenza: senza lock possono incrociarsi.
        self._fan_lock = asyncio.Lock()
        # Ritentativi del rientro, non persistiti: un riavvio li azzera, e va
        # bene cosi', perche' al riavvio si riparte comunque dalla scadenza
        # salvata e un nuovo tentativo e' quel che si vuole.
        self._fan_return_attempts = 0
        self._attr_name = zone.name
        self._attr_unique_id = f"{coordinator.config_entry.entry_id}_{zone.zone_id}"
        # Le zone senza registro OnOff non possono essere spente: espongono solo
        # il modo attivo (HEAT o COOL). Le altre supportano anche accensione e
        # spegnimento (TURN_ON/TURN_OFF).
        self._has_onoff = zone.hvac_mode is not None
        if self._has_onoff:
            self._attr_supported_features |= ClimateEntityFeature.TURN_ON
            self._attr_supported_features |= ClimateEntityFeature.TURN_OFF
        # Il registro ventola viene mappato solo sulle zone che la ventola ce
        # l'hanno davvero: il backfill in __init__.py lo scrive in
        # configurazione solo dopo aver letto un valore ammesso (0/10/20/30), e
        # lo lascia a None dove la centralina risponde 65535. Quindi qui basta
        # guardare se e' mappato: niente euristiche sulle capacita' della zona.
        self._has_fan = zone.fan_speed is not None
        if self._has_fan:
            self._attr_supported_features |= ClimateEntityFeature.FAN_MODE

    def _is_cooling_season(self) -> bool:
        """Return True quando la stagione operativa e' l'estate."""
        season = resolve_active_season(
            self._storage.config.global_config,
            getattr(self.coordinator, "observed_season", None),
        )
        return conditioning_is_cooling(season)

    @property
    def hvac_modes(self) -> list[HVACMode]:
        """Modi disponibili dinamici: estate COOL, inverno HEAT (+ OFF).

        In estate le zone che non supportano il raffrescamento non espongono
        COOL: comandarlo equivarrebbe ad accendere il raffrescamento su una
        zona radiante non controllata. Restano a riposo (solo OFF, se mappato).
        """
        cooling_season = self._is_cooling_season()
        if cooling_season and not self._zone.supports_cooling:
            return [HVACMode.OFF] if self._has_onoff else []
        active = HVACMode.COOL if cooling_season else HVACMode.HEAT
        if self._has_onoff:
            return [active, HVACMode.OFF]
        return [active]

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        await self._async_restore_manual_override_timer()
        await self._async_restore_fan_override_timer()

    async def async_will_remove_from_hass(self) -> None:
        self._cancel_manual_override_timer()
        self._cancel_fan_override_timer()
        await super().async_will_remove_from_hass()

    @property
    def fan_modes(self) -> list[str]:
        """Modi ventola: automatico e le tre velocita'.

        L'ordine e' quello di FAN_SPEED_RAW_BY_MODE, che va dal valore grezzo
        piu' basso al piu' alto: automatico, poi 1, 2, 3.
        """
        return list(FAN_SPEED_RAW_BY_MODE)

    @property
    def fan_mode(self) -> str | None:
        """Velocita' ventola letta dalla centralina.

        None quando il registro non e' ancora stato letto o riporta un valore
        che non conosciamo: meglio non mostrare niente che mostrare una
        velocita' inventata. Home Assistant accetta None.
        """
        snapshot = self.coordinator.data.get(self._zone_id)
        if snapshot is None:
            return None
        for modo, grezzo in FAN_SPEED_RAW_BY_MODE.items():
            if grezzo == snapshot.fan_speed_raw:
                return modo
        return None

    @property
    def _zone(self) -> ZoneDefinition:
        return self._storage.get_zone(self._zone_id)

    @property
    def current_temperature(self) -> float | None:
        snapshot = self.coordinator.data.get(self._zone_id)
        return None if snapshot is None else snapshot.current_temperature

    @property
    def current_humidity(self) -> float | None:
        snapshot = self.coordinator.data.get(self._zone_id)
        return None if snapshot is None else snapshot.current_humidity

    @property
    def target_temperature(self) -> float | None:
        snapshot = self.coordinator.data.get(self._zone_id)
        return None if snapshot is None else snapshot.target_temperature

    @property
    def min_temp(self) -> float:
        zone = self._zone
        assert zone.target_temperature is not None
        return zone.target_temperature.min_value or 10.0

    @property
    def max_temp(self) -> float:
        zone = self._zone
        assert zone.target_temperature is not None
        return zone.target_temperature.max_value or 30.0

    @property
    def target_temperature_step(self) -> float:
        zone = self._zone
        assert zone.target_temperature is not None
        return zone.target_temperature.step or 0.5

    @property
    def hvac_mode(self) -> HVACMode:
        snapshot = self.coordinator.data.get(self._zone_id)
        zone = self._zone
        active = HVACMode.COOL if self._is_cooling_season() else HVACMode.HEAT
        if snapshot is None:
            return HVACMode.OFF if zone.hvac_mode else active
        if snapshot.hvac_mode == "off":
            return HVACMode.OFF
        return active

    @property
    def hvac_action(self) -> HVACAction:
        """Azione corrente: cooling/heating quando c'e' domanda, idle o off."""
        snapshot = self.coordinator.data.get(self._zone_id)
        zone = self._zone
        if snapshot is not None and snapshot.hvac_mode == "off":
            return HVACAction.OFF
        cooling = self._is_cooling_season()
        decision = evaluate_zone_policy(
            self.hass,
            zone,
            self._storage.config.zones,
            self._storage.config.global_config,
            getattr(self.coordinator, "observed_season", None),
            dew_point=None if snapshot is None else snapshot.dew_point,
        )
        if not decision.zone_enabled:
            return HVACAction.OFF
        if is_zone_conditioning_active(snapshot, decision, cooling=cooling):
            return HVACAction.COOLING if cooling else HVACAction.HEATING
        return HVACAction.IDLE

    @property
    def available(self) -> bool:
        return super().available and self._zone_id in self.coordinator.data

    @property
    def extra_state_attributes(self) -> dict[str, object]:
        zone = self._zone
        snapshot = self.coordinator.data.get(self._zone_id)
        cooling = self._is_cooling_season()
        decision = evaluate_zone_policy(
            self.hass,
            zone,
            self._storage.config.zones,
            self._storage.config.global_config,
            getattr(self.coordinator, "observed_season", None),
            dew_point=None if snapshot is None else snapshot.dew_point,
        )
        conditioning_active = is_zone_conditioning_active(
            snapshot,
            decision,
            cooling=cooling,
        )
        door_since = door_open_since(self.hass, zone)
        return {
            ATTR_ZONE_ID: zone.zone_id,
            ATTR_ASSIGNED_PEOPLE: zone.people,
            ATTR_PRESENCE_SENSOR: zone.presence_sensor,
            # Porta: door_open vale subito, per il simbolo sulla card; la zona
            # si spegne solo dopo un minuto (policy_reason door_open).
            ATTR_DOOR_SENSOR: zone.door_sensor,
            ATTR_DOOR_OPEN: door_since is not None,
            ATTR_DOOR_OPEN_SINCE: None if door_since is None else door_since.isoformat(),
            ATTR_IS_COMMON_AREA: zone.is_common_area,
            ATTR_POLICY_REASON: decision.policy_reason,
            ATTR_EFFECTIVE_TARGET: decision.effective_target,
            ATTR_ASSIGNED_PEOPLE_PRESENT: decision.assigned_people_present,
            ATTR_PRESENCE_DETECTED: decision.presence_detected,
            ATTR_ZONE_ENABLED: decision.zone_enabled,
            # Manteniamo la chiave storica heating_active per retrocompat degli
            # attributi ed esponiamo il concetto neutro conditioning_active.
            ATTR_HEATING_ACTIVE: conditioning_active,
            ATTR_CONDITIONING_ACTIVE: conditioning_active,
            ATTR_SEASON: SEASON_SUMMER if cooling else SEASON_WINTER,
            ATTR_DEW_POINT: None if snapshot is None else snapshot.dew_point,
            ATTR_ZONE_STATUS_VALUE: None if snapshot is None else snapshot.status_value,
            ATTR_ACTIVE_MODE: decision.active_mode,
            ATTR_MAPPING_COMPLETE: zone.mapping_complete,
            ATTR_ENABLED: zone.enabled,
            ATTR_MANUAL_OVERRIDE_ALLOWED: zone.manual_override_allowed,
            ATTR_CUSTOM_SETPOINTS: zone.custom_setpoints,
            ATTR_SUPPORTS_COOLING: zone.supports_cooling,
            ATTR_SUPPORTS_DEHUMIDIFICATION: zone.supports_dehumidification,
            # Solo sui fancoil: sulle altre zone sarebbe sempre None e darebbe
            # l'impressione che la ventola ci sia ma non sia forzata.
            **(
                {ATTR_FAN_OVERRIDE_UNTIL: zone.fan_override_until}
                if self._has_fan
                else {}
            ),
        }

    @property
    def device_info(self) -> DeviceInfo:
        return zone_device_info(self.coordinator.config_entry, self._zone)

    @staticmethod
    def _manual_override_until_from_zone(zone: ZoneDefinition):
        if not zone.manual_override_until:
            return None
        until = dt_util.parse_datetime(zone.manual_override_until)
        if until is None:
            return None
        if until.tzinfo is None:
            until = until.replace(tzinfo=dt_util.UTC)
        return dt_util.as_utc(until)

    def _cancel_manual_override_timer(self) -> None:
        if self._manual_override_unsub is not None:
            self._manual_override_unsub()
            self._manual_override_unsub = None

    @callback
    def _async_manual_override_expired(self, _when) -> None:
        self._manual_override_unsub = None
        self.hass.async_create_task(self._async_clear_manual_override_and_reapply())

    def _schedule_manual_override_timer(self) -> None:
        self._cancel_manual_override_timer()
        zone = self._zone
        if zone.manual_override_temp is None:
            return
        until = self._manual_override_until_from_zone(zone)
        if until is None:
            return
        self._manual_override_unsub = async_track_point_in_utc_time(
            self.hass,
            self._async_manual_override_expired,
            until,
        )

    async def _async_restore_manual_override_timer(self) -> None:
        zone = self._zone
        if zone.manual_override_temp is None:
            return
        until = self._manual_override_until_from_zone(zone)
        if until is None or dt_util.utcnow() >= until:
            await self._async_clear_manual_override_and_reapply()
            return
        self._schedule_manual_override_timer()

    async def _async_clear_manual_override_and_reapply(self) -> None:
        zone = self._zone
        changed = False
        if zone.manual_override_temp is not None:
            zone.manual_override_temp = None
            changed = True
        if zone.manual_override_until is not None:
            zone.manual_override_until = None
            changed = True
        if not changed:
            return

        await self._storage.async_upsert_zone(zone)

        if self.hass.services.has_service(DOMAIN, SERVICE_APPLY_ZONE_POLICY):
            await self.hass.services.async_call(
                DOMAIN,
                SERVICE_APPLY_ZONE_POLICY,
                {ATTR_ZONE_ID: zone.zone_id},
                blocking=False,
            )
        else:
            await self.coordinator.async_request_refresh()

    # --- Ventola: comando manuale che torna automatico da solo ---------------
    #
    # Stesso schema dell'override di setpoint qui sopra, e per la stessa
    # ragione: la policy non gira nel ciclo di lettura del coordinator, quindi
    # senza un timer nessuno riporterebbe mai la ventola ad automatico.
    #
    # La scadenza sta in zone.fan_override_until, persistita, cosi' il rientro
    # sopravvive a un riavvio: altrimenti un riavvio nella finestra lascerebbe
    # la ventola alla velocita' impostata per sempre. E' un campo separato da
    # manual_override_until perche' le due cose devono scadere per conto loro:
    # cambiare il setpoint non deve prolungare la ventola, ne' viceversa.

    def _push_fan_speed_to_state(self, raw: int) -> None:
        """Allinea subito lo stato pubblicato al valore appena scritto.

        Stesso espediente di async_set_temperature: si aggiorna lo snapshot in
        memoria e lo si ripubblica, invece di aspettare che la prossima lettura
        confermi. E' ottimistico per definizione, ma se la scrittura non fosse
        andata a buon fine non saremmo arrivati fin qui, e la lettura
        successiva correggerebbe comunque.

        Il coordinator se ne occupa per intero, numero di sequenza compreso:
        una lettura gia' in corso finirebbe altrimenti per rimettere il valore
        di prima. Vedi TermogeaCoordinator._riapplica_spinte.
        """
        self.coordinator.async_spingi_valore(self._zone_id, "fan_speed_raw", raw)

    @staticmethod
    def _fan_override_until_from_zone(zone: ZoneDefinition):
        if not zone.fan_override_until:
            return None
        until = dt_util.parse_datetime(zone.fan_override_until)
        if until is None:
            return None
        if until.tzinfo is None:
            until = until.replace(tzinfo=dt_util.UTC)
        return dt_util.as_utc(until)

    def _cancel_fan_override_timer(self) -> None:
        if self._fan_override_unsub is not None:
            self._fan_override_unsub()
            self._fan_override_unsub = None

    @callback
    def _async_fan_override_expired(self, _when) -> None:
        self._fan_override_unsub = None
        self.hass.async_create_task(self._async_return_fan_to_auto())

    def _schedule_fan_override_timer(self) -> None:
        self._cancel_fan_override_timer()
        until = self._fan_override_until_from_zone(self._zone)
        if until is None:
            return
        self._fan_override_unsub = async_track_point_in_utc_time(
            self.hass,
            self._async_fan_override_expired,
            until,
        )

    async def _async_restore_fan_override_timer(self) -> None:
        """Riprende il rientro dopo un riavvio, o lo esegue se e' gia' scaduto.

        Se la scadenza e' gia' passata il rientro NON si aspetta qui: si lancia
        e si lascia correre. Questo metodo gira dentro async_added_to_hass, e li'
        Home Assistant aggiunge le entita' una alla volta con un tetto di tempo
        complessivo; una scrittura di rete attesa per ognuno dei sei fancoil,
        con una centralina lenta, mangerebbe quel tetto e lascerebbe fuori le
        entita' ancora in coda. E' la stessa ragione per cui il gemello del
        setpoint, qui sopra, chiama il suo servizio con blocking=False.
        """
        if not self._has_fan:
            return
        until = self._fan_override_until_from_zone(self._zone)
        if until is None:
            return
        if dt_util.utcnow() >= until:
            self.hass.async_create_task(self._async_return_fan_to_auto())
            return
        self._schedule_fan_override_timer()

    async def _async_return_fan_to_auto(self) -> None:
        """Riporta la ventola su automatico, ritentando se la scrittura fallisce.

        L'ordine conta: si scrive PRIMA e si cancella la scadenza solo a
        successo. Cancellarla prima vorrebbe dire che una scrittura fallita si
        porta via anche il timer e l'attributo, e il fancoil resterebbe alla
        velocita' forzata per sempre senza che nessuno se ne accorga: il
        coordinator la ventola la legge soltanto, e nessuna policy la riscrive.
        Non e' il caso del setpoint, dove la policy ripassa comunque.

        Il momento piu' probabile per un fallimento e' proprio il peggiore:
        subito dopo un riavvio, con la centralina ancora che si sveglia.
        """
        async with self._fan_lock:
            await self._async_return_fan_to_auto_locked()

    async def _async_return_fan_to_auto_locked(self) -> None:
        zone = self._zone
        if zone.fan_speed is None:
            # Registro smappato nel frattempo dal flusso opzioni: non c'e' piu'
            # dove scrivere, e la scadenza va tolta o resta li' a puntare niente.
            if zone.fan_override_until is not None:
                zone.fan_override_until = None
                await self._storage.async_upsert_zone(zone)
            return

        try:
            await self.coordinator.client.async_write_register_value(
                zone.fan_speed,
                FAN_SPEED_RAW_BY_MODE[FAN_AUTO],
            )
        except Exception as err:  # noqa: BLE001
            self._fan_return_attempts += 1
            if self._fan_return_attempts <= FAN_OVERRIDE_RETRY_MAX:
                ritento = dt_util.utcnow() + timedelta(
                    minutes=FAN_OVERRIDE_RETRY_MINUTES
                )
                zone.fan_override_until = ritento.isoformat()
                await self._storage.async_upsert_zone(zone)
                self._schedule_fan_override_timer()
                _LOGGER.warning(
                    "Zona %s: non sono riuscito a riportare la ventola su "
                    "automatico (%s). Riprovo fra %s minuti (tentativo %s di %s)",
                    zone.zone_id,
                    err,
                    FAN_OVERRIDE_RETRY_MINUTES,
                    self._fan_return_attempts,
                    FAN_OVERRIDE_RETRY_MAX,
                )
            else:
                zone.fan_override_until = None
                await self._storage.async_upsert_zone(zone)
                self._fan_return_attempts = 0
                _LOGGER.warning(
                    "Zona %s: la ventola non torna su automatico dopo %s "
                    "tentativi (%s). Smetto di riprovare: resta alla velocita' "
                    "impostata finche' non la cambia qualcuno",
                    zone.zone_id,
                    FAN_OVERRIDE_RETRY_MAX,
                    err,
                )
            return

        self._fan_return_attempts = 0
        if zone.fan_override_until is not None:
            zone.fan_override_until = None
            await self._storage.async_upsert_zone(zone)
        # Anche qui lo stato si allinea subito: altrimenti chi sta guardando il
        # cruscotto allo scadere dell'ora vedrebbe ancora la velocita' vecchia
        # per un pezzo, e penserebbe che il rientro non sia avvenuto.
        self._push_fan_speed_to_state(FAN_SPEED_RAW_BY_MODE[FAN_AUTO])
        _LOGGER.debug(
            "Zona %s: ventola riportata su automatico alla scadenza",
            zone.zone_id,
        )
        await self.coordinator.async_request_refresh()

    async def async_set_fan_mode(self, fan_mode: str) -> None:
        """Comanda la velocita' ventola, che dopo un'ora torna automatica.

        Non si rifiuta a impianto spento, a differenza dell'accensione di una
        zona: scegliere una velocita' non crea domanda e non fa partire niente,
        e' una preferenza che la centralina usera' quando il fancoil servira'.

        Prende lo stesso lock del rientro: senza, un comando che arriva mentre
        il rientro e' a meta' si incrocia con lui, e la ventola puo' finire su
        automatico con una scadenza appena impostata, cioe' nello stato
        opposto a quello chiesto.
        """
        async with self._fan_lock:
            await self._async_set_fan_mode_locked(fan_mode)

    async def _async_set_fan_mode_locked(self, fan_mode: str) -> None:
        zone = self._zone
        if zone.fan_speed is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="fan_not_available",
                translation_placeholders={"zone": zone.name},
            )

        grezzo = FAN_SPEED_RAW_BY_MODE.get(fan_mode)
        if grezzo is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="fan_mode_unknown",
                translation_placeholders={
                    "mode": str(fan_mode),
                    "modes": ", ".join(FAN_SPEED_RAW_BY_MODE),
                },
            )

        # Non si scrive su un registro che non si e' ancora capito. Il backfill
        # lo mappa solo dopo aver letto un valore ammesso, ma la configurazione
        # e' anche modificabile a mano dal flusso opzioni: se il registro
        # puntasse altrove, scriverci 10 o 30 comanderebbe chissa' cosa.
        snapshot = self.coordinator.data.get(self._zone_id)
        letto = None if snapshot is None else snapshot.fan_speed_raw
        if letto is not None and letto not in FAN_SPEED_RAW_BY_MODE.values():
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key=(
                    "fan_zone_has_none"
                    if letto == FAN_SPEED_NOT_APPLICABLE
                    else "fan_register_unexpected"
                ),
                translation_placeholders={"zone": zone.name, "value": str(letto)},
            )

        await self.coordinator.client.async_write_register_value(zone.fan_speed, grezzo)

        # Un comando dell'utente chiude la partita dei ritentativi: qualunque
        # rientro fallito prima riguardava una velocita' che non c'e' piu'.
        self._fan_return_attempts = 0

        if fan_mode == FAN_AUTO:
            # Automatico e' gia' lo stato di riposo: non c'e' niente da cui
            # rientrare, e un timer lasciato in piedi riscriverebbe automatico
            # su una velocita' scelta dopo.
            self._cancel_fan_override_timer()
            da_salvare = zone.fan_override_until is not None
            zone.fan_override_until = None
        else:
            scadenza = dt_util.utcnow() + timedelta(minutes=FAN_OVERRIDE_MINUTES)
            zone.fan_override_until = scadenza.isoformat()
            da_salvare = True

        # Spinta immediata allo stato, come fa async_set_temperature qui sotto.
        # Senza, l'entita' resta sul valore vecchio fino alla prossima lettura:
        # async_request_refresh passa dal debouncer del coordinator, che ha un
        # cooldown di dieci secondi, e due comandi ravvicinati cadono dentro
        # quella finestra. Per il setpoint si noterebbe e basta; per la ventola
        # no, perche' il modo d'uso e' proprio toccare piu' volte di fila per
        # salire di velocita', e un'interfaccia che mostra ancora il valore
        # precedente fa ripetere all'utente il comando che ha appena dato.
        #
        # Va fatta dopo aver aggiornato zone.fan_override_until, non prima:
        # extra_state_attributes rilegge quel campo nel momento in cui lo stato
        # viene serializzato, quindi spingere a meta' strada pubblica uno stato
        # che si contraddice -- "auto" con ancora addosso la scadenza di prima,
        # oppure una velocita' senza scadenza -- e ci resta finche' non arriva
        # la lettura successiva, cioe' fino a dieci secondi di debouncer. La
        # scheda non se ne accorge, perche' decide dal fan_mode; se ne accorge
        # chiunque legga fan_override_until, automazioni e template compresi.
        self._push_fan_speed_to_state(grezzo)

        if fan_mode != FAN_AUTO:
            self._schedule_fan_override_timer()

        # Il salvataggio su disco viene per ultimo. E' il timer qui sopra a
        # riportare la ventola su automatico entro l'ora; il file serve solo a
        # non perdere la scadenza se Home Assistant si riavvia nel frattempo.
        # Tenendolo prima, un errore di scrittura lascerebbe il fancoil alla
        # velocita' scelta a tempo indeterminato, che e' proprio la cosa da cui
        # il rientro automatico dovrebbe proteggere.
        if da_salvare:
            await self._storage.async_upsert_zone(zone)

        await self.coordinator.async_request_refresh()

    async def async_set_temperature(self, **kwargs) -> None:
        temperature = kwargs.get("temperature")
        zone = self._zone
        if temperature is None or zone.target_temperature is None:
            return
        requested = float(temperature)

        # Clamp anticondensa: in raffrescamento estivo il setpoint richiesto
        # dall'utente non deve mai scendere sotto dew_point + margine, altrimenti
        # rischio condensa sul fancoil. Stesso vincolo applicato dalla policy in
        # policy._apply_seasonal_adjustments, replicato qui perche' la card
        # climate scrive direttamente senza passare dalla policy.
        settings = self._storage.config.global_config
        snapshot = self.coordinator.data.get(self._zone_id)
        dew_point = None if snapshot is None else snapshot.dew_point
        if (
            self._is_cooling_season()
            and settings.dewpoint_protection_enabled
            and dew_point is not None
        ):
            # Margine mai negativo: il floor non scende sotto il dew point puro.
            floor = round(dew_point + max(0.0, settings.dewpoint_margin), 1)
            if requested < floor:
                requested = floor

        await self.coordinator.client.async_write_scaled_register(
            zone.target_temperature,
            requested,
        )

        if zone.manual_override_allowed:
            until = dt_util.utcnow() + timedelta(hours=1)
            zone.manual_override_temp = requested
            zone.manual_override_until = until.isoformat()
            await self._storage.async_upsert_zone(zone)
            self._schedule_manual_override_timer()

        # Aggiornamento immediato dell'interfaccia, invece di aspettare il
        # prossimo giro di lettura. Passa dal coordinator perche' una lettura
        # gia' in corso rimetterebbe il setpoint di prima: vedi
        # TermogeaCoordinator._riapplica_spinte.
        self.coordinator.async_spingi_valore(
            self._zone_id, "target_temperature", requested
        )

        await self.coordinator.async_request_refresh()

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        zone = self._zone
        if zone.hvac_mode is None:
            return

        # In estate una zona senza raffrescamento non deve mai essere accesa in
        # COOL: comandarlo attiverebbe il raffrescamento su una zona radiante
        # non controllata. Ignora la richiesta (resta a riposo).
        if (
            hvac_mode == HVACMode.COOL
            and self._is_cooling_season()
            and not zone.supports_cooling
        ):
            return

        # Impianto spento: accendere una zona scriverebbe davvero il registro
        # OnOff, e la centralina comincerebbe a chiedere caldo a impianto spento
        # finche' qualcuno non richiama la policy -- che non gira a ogni ciclo di
        # lettura, ma solo quando viene invocata. Si rifiuta PRIMA di scrivere.
        #
        # Si legge global_enabled, lo stesso valore che mostra
        # switch.termogea_power, e non il policy_reason della zona: in policy.py
        # 'zone_disabled' e' valutato prima di 'global_disabled', quindi una zona
        # esclusa in configurazione avrebbe reason 'zone_disabled' anche a
        # impianto spento e sfuggirebbe al controllo.
        #
        # Vale solo per l'accensione: spegnere una zona resta sempre permesso, a
        # impianto acceso come a impianto spento. Sta dopo il gate
        # cooling_not_supported di proposito: una zona che non raffresca non
        # raffreddera' comunque, e dirlo subito evita all'utente di accendere
        # l'impianto per poi scoprire che quel comando non si poteva dare.
        #
        # Un'eccezione e non un return silenzioso: cosi' chi tocca il termostato
        # vede il motivo, invece di un comando che non fa nulla.
        # ServiceValidationError (e non HomeAssistantError) perche' e' uno stato
        # non valido per quel comando, non un guasto: non lascia traceback a log.
        if (
            hvac_mode in (HVACMode.HEAT, HVACMode.COOL)
            and not self._storage.config.global_config.global_enabled
        ):
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="plant_off_zone_on",
            )

        # Porta aperta da almeno un minuto: la zona e' spenta apposta, e
        # riaccenderla a mano la lascerebbe accesa finche' la policy non gira
        # di nuovo, cioe' alla chiusura della porta. Come sopra: solo
        # l'accensione, spegnere resta sempre permesso.
        if hvac_mode in (HVACMode.HEAT, HVACMode.COOL) and door_pause_active(
            self.hass, zone
        ):
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="door_open_zone_on",
            )

        # Il registro OnOff e' unico per caldo e freddo: sia HEAT che COOL
        # accendono la zona (heat_value), OFF la spegne (off_value). La stagione
        # operativa e' comandata a parte via registro season nella policy.
        if hvac_mode == HVACMode.OFF and zone.hvac_mode.off_value is not None:
            await self.coordinator.client.async_write_register_value(
                zone.hvac_mode,
                zone.hvac_mode.off_value,
            )
        elif hvac_mode in (HVACMode.HEAT, HVACMode.COOL) and zone.hvac_mode.heat_value is not None:
            await self.coordinator.client.async_write_register_value(
                zone.hvac_mode,
                zone.hvac_mode.heat_value,
            )

        await self.coordinator.async_request_refresh()
