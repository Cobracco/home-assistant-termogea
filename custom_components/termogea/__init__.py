"""The Termogea integration."""

from __future__ import annotations

import logging
import re
from ipaddress import ip_address

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
    callback,
)
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady, HomeAssistantError
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import (
    async_track_state_change_event,
    async_track_time_change,
)

from .api import (
    READ_BATCH_SIZE,
    TermogeaApiError,
    TermogeaAuthError,
    TermogeaClient,
    normalize_humidity_reading,
)
from .const import (
    ATTR_ENABLED,
    ATTR_ZONE_ID,
    CONF_REQUEST_TIMEOUT,
    CONF_SCAN_INTERVAL,
    CONF_ZONE_MAP_PATH,
    DATA_CLIENT,
    DATA_COORDINATOR,
    DATA_SCHEDULE_MODES,
    DATA_STORAGE,
    DEFAULT_REQUEST_TIMEOUT,
    DEFAULT_SCAN_INTERVAL,
    DEFAULT_ZONE_MAP_PATH,
    DOMAIN,
    FAN_SPEED_NOT_APPLICABLE,
    FAN_SPEED_OFFSET_FROM_HVAC,
    FAN_SPEED_RAW_BY_MODE,
    MAX_REGISTER_SCAN,
    PLATFORMS,
    SEASON_MODE_SUMMER,
    SEASON_MODE_WINTER,
    SERVICE_APPLY_ALL_ZONE_POLICIES,
    SERVICE_APPLY_ZONE_POLICY,
    SERVICE_FORCE_RELOGIN,
    SERVICE_IMPORT_CONTROLLER_CONFIG,
    SERVICE_IMPORT_LEGACY_YAML,
    SERVICE_READ_REGISTERS,
    SERVICE_SET_ZONE_ENABLED,
)
from .coordinator import TermogeaDataUpdateCoordinator
from .door_pause import DoorPauseManager
from .models import ControllerExtras, RegisterDefinition, ZoneDefinition
from .policy import (
    conditioning_is_cooling,
    evaluate_zone_policy,
    resolve_active_season,
    schedule_modes,
)
from .schedule_runner import async_apply_schedule_change
from .storage_manager import TermogeaStorageManager
from .zone_map import ZoneMapError

# panel e websocket_api NON si importano qui: sono gli unici moduli che toccano
# API del frontend di Home Assistant, quelle che cambiano piu' spesso. Un
# ImportError a livello di modulo impedirebbe il caricamento dell'INTERA
# integrazione, lasciando la casa senza controllo del riscaldamento per un
# pannello di configurazione. Si importano dentro async_setup_entry, dove
# l'errore viene intercettato e l'impianto continua a funzionare.

_LOGGER = logging.getLogger(__name__)
ENTRY_POLICY_LISTENER_UNSUB = "policy_listener_unsub"
ENTRY_SCHEDULE_LISTENER_UNSUB = "schedule_listener_unsub"
ENTRY_DOOR_LISTENER_UNSUB = "door_listener_unsub"


def _zone_identifiers(entry_id: str, zone_id: str) -> tuple[str, ...]:
    return (
        f"{entry_id}_zone_{zone_id}",
        f"{entry_id}_{zone_id}_device",
        f"termogea_{zone_id}_device",
        f"Termogea_{zone_id}_device",
        f"{zone_id}_device",
    )


def _global_power_unique_id(entry_id: str) -> str:
    return f"{entry_id}_global_power"


def _looks_like_legacy_name(name: str) -> bool:
    lowered = name.strip().lower()
    return lowered.startswith("termogea_") or lowered.endswith("_device")


def _looks_like_default_controller_title(title: str, host: str) -> bool:
    normalized = title.strip().lower()
    host_norm = host.strip().lower()
    if not normalized:
        return True
    if normalized in {host_norm, f"termogea {host_norm}"}:
        return True
    if normalized.startswith("termogea "):
        suffix = normalized.removeprefix("termogea ").strip()
        if suffix == host_norm or _is_ipv4_or_ipv6(suffix):
            return True
    return _is_ipv4_or_ipv6(normalized)


def _zone_index(zone_id: str) -> int | None:
    for pattern in (r"(?:zone|zona)\D*(\d+)", r"(\d+)"):
        match = re.search(pattern, zone_id, re.IGNORECASE)
        if match:
            return int(match.group(1))
    return None


def _is_ipv4_or_ipv6(value: str) -> bool:
    try:
        ip_address(value)
    except ValueError:
        return False
    return True


def _resolve_entry_host(entry: ConfigEntry) -> tuple[str | None, bool]:
    """Return best host candidate and whether entry data should be updated."""
    current_host = str(entry.data.get(CONF_HOST, "")).strip()
    if current_host and current_host != entry.data.get(CONF_HOST):
        return current_host, True

    if current_host and entry.title and current_host.lower() == entry.title.strip().lower():
        unique_id = (entry.unique_id or "").strip()
        if unique_id and unique_id != current_host and _is_ipv4_or_ipv6(unique_id):
            return unique_id, True

    if current_host:
        return current_host, False

    unique_id = (entry.unique_id or "").strip()
    if unique_id:
        return unique_id, True

    return None, False


def _looks_like_default_zone_name(name: str, zone_id: str) -> bool:
    lowered = name.strip().lower()
    if not lowered:
        return True
    if lowered == zone_id.strip().lower():
        return True
    return (
        lowered.startswith("termogea_")
        or lowered.startswith("zona ")
        or lowered.startswith("zone ")
        or lowered.endswith("_device")
    )


async def _sync_zone_names_from_controller(
    storage: TermogeaStorageManager,
    client: TermogeaClient,
) -> None:
    """Import human-friendly zone names from the Termogea setup page."""
    try:
        remote_names = await client.async_fetch_zone_names()
    except TermogeaApiError:
        return
    if not remote_names:
        return

    changed = False
    for zone in storage.config.zones:
        idx = _zone_index(zone.zone_id)
        if idx is None:
            continue
        remote_name = remote_names.get(idx)
        if not remote_name:
            continue
        if _looks_like_default_zone_name(zone.name, zone.zone_id) and zone.name != remote_name:
            zone.name = remote_name
            changed = True

    if changed:
        await storage.async_save()


async def _bootstrap_storage_from_controller(
    storage: TermogeaStorageManager,
    client: TermogeaClient,
) -> bool:
    """Initialize persistent config from Termogea controller files."""
    try:
        global_config, zones = await client.async_fetch_controller_bootstrap()
    except TermogeaApiError:
        return False
    if not zones:
        return False
    storage.config.global_config = global_config
    storage.config.zones = zones
    await storage.async_save()
    return True


async def _sync_zone_humidity_mapping_from_controller(
    storage: TermogeaStorageManager,
    client: TermogeaClient,
) -> None:
    """Backfill humidity register mapping for already configured zones."""
    try:
        _global, imported_zones = await client.async_fetch_controller_bootstrap()
    except TermogeaApiError:
        return
    if not imported_zones:
        return

    imported_humidity: dict[int, object] = {}
    for imported in imported_zones:
        idx = _zone_index(imported.zone_id)
        if idx is None or imported.current_humidity is None:
            continue
        imported_humidity[idx] = imported.current_humidity

    if not imported_humidity:
        return

    changed = False
    for zone in storage.config.zones:
        if zone.current_humidity is not None:
            continue
        idx = _zone_index(zone.zone_id)
        if idx is None:
            continue
        humidity_register = imported_humidity.get(idx)
        if humidity_register is not None:
            zone.current_humidity = humidity_register
            changed = True

    if changed:
        await storage.async_save()


async def _sync_zone_hvac_mapping_from_controller(
    storage: TermogeaStorageManager,
    client: TermogeaClient,
) -> None:
    """Backfill HVAC on/off register mapping for already configured zones."""
    try:
        _global, imported_zones = await client.async_fetch_controller_bootstrap()
    except TermogeaApiError:
        return
    if not imported_zones:
        return

    imported_hvac: dict[int, RegisterDefinition] = {}
    for imported in imported_zones:
        idx = _zone_index(imported.zone_id)
        if idx is None or imported.hvac_mode is None:
            continue
        imported_hvac[idx] = imported.hvac_mode

    if not imported_hvac:
        return

    changed = False
    for zone in storage.config.zones:
        idx = _zone_index(zone.zone_id)
        if idx is None:
            continue
        hvac_register = imported_hvac.get(idx)
        if hvac_register is None:
            continue
        if zone.hvac_mode is None:
            zone.hvac_mode = hvac_register
            changed = True
            continue
        if zone.hvac_mode.off_value is None and hvac_register.off_value is not None:
            zone.hvac_mode.off_value = hvac_register.off_value
            changed = True
        if zone.hvac_mode.heat_value is None and hvac_register.heat_value is not None:
            zone.hvac_mode.heat_value = hvac_register.heat_value
            changed = True

    if changed:
        await storage.async_save()


async def _normalize_zone_hvac_values(
    storage: TermogeaStorageManager,
) -> None:
    """Normalize HVAC on/off raw values for scaled registers."""
    changed = False
    for zone in storage.config.zones:
        hvac = zone.hvac_mode
        if hvac is None or hvac.scale <= 1:
            continue
        if hvac.heat_value is not None:
            normalized_heat = int(round(hvac.heat_value / hvac.scale))
            if normalized_heat > 0 and normalized_heat != hvac.heat_value:
                hvac.heat_value = normalized_heat
                changed = True
        if hvac.off_value is not None and hvac.off_value != 0:
            normalized_off = int(round(hvac.off_value / hvac.scale))
            if normalized_off >= 0 and normalized_off != hvac.off_value:
                hvac.off_value = normalized_off
                changed = True
    if changed:
        await storage.async_save()


async def _sync_zone_status_mapping_from_controller(
    storage: TermogeaStorageManager,
    client: TermogeaClient,
) -> None:
    """Backfill server-side status register mapping for already configured zones."""
    try:
        _global, imported_zones = await client.async_fetch_controller_bootstrap()
    except TermogeaApiError:
        return
    if not imported_zones:
        return

    imported_status: dict[int, RegisterDefinition] = {}
    for imported in imported_zones:
        idx = _zone_index(imported.zone_id)
        if idx is None or imported.status_register is None:
            continue
        imported_status[idx] = imported.status_register

    if not imported_status:
        return

    changed = False
    for zone in storage.config.zones:
        if zone.status_register is not None:
            continue
        idx = _zone_index(zone.zone_id)
        if idx is None:
            continue
        status_register = imported_status.get(idx)
        if status_register is not None:
            zone.status_register = status_register
            changed = True

    if changed:
        await storage.async_save()


async def _sync_zone_capabilities_from_controller(
    storage: TermogeaStorageManager,
    client: TermogeaClient,
) -> None:
    """Backfill non distruttivo delle capacita' zona dalla centralina.

    Legge .thermoregulation.json (via bootstrap) e allinea supports_cooling,
    supports_dehumidification e mappa season_register/humidity_setpoint quando
    mancanti. Non sovrascrive setpoint o mapping gia' presenti: aggiorna solo
    le capacita' (sicure da rileggere) e riempie i registri stagione/umidita'
    ancora non mappati.
    """
    try:
        _global, imported_zones = await client.async_fetch_controller_bootstrap()
    except TermogeaApiError:
        return
    if not imported_zones:
        return

    imported_by_idx: dict[int, ZoneDefinition] = {}
    for imported in imported_zones:
        idx = _zone_index(imported.zone_id)
        if idx is not None:
            imported_by_idx[idx] = imported

    if not imported_by_idx:
        return

    changed = False
    for zone in storage.config.zones:
        idx = _zone_index(zone.zone_id)
        if idx is None:
            continue
        imported = imported_by_idx.get(idx)
        if imported is None:
            continue

        # Capacita': rilette dalla centralina, sono la fonte di verita'.
        if zone.supports_cooling != imported.supports_cooling:
            zone.supports_cooling = imported.supports_cooling
            changed = True
        if zone.supports_dehumidification != imported.supports_dehumidification:
            zone.supports_dehumidification = imported.supports_dehumidification
            changed = True

        # Mapping registri: riempi solo se mancante (non distruttivo).
        if zone.season_register is None and imported.season_register is not None:
            zone.season_register = imported.season_register
            changed = True
        if zone.humidity_setpoint is None and imported.humidity_setpoint is not None:
            zone.humidity_setpoint = imported.humidity_setpoint
            changed = True

    if changed:
        await storage.async_save()


async def _backfill_fan_speed_registers(
    storage: TermogeaStorageManager,
    client: TermogeaClient,
) -> None:
    """Mappa il registro velocita' ventola sulle zone che la ventola ce l'hanno.

    A differenza di stagione e setpoint umidita', questo registro non compare
    in nessuna chiave della configurazione che la centralina espone: non si
    puo' risolvere per nome. Si ricava dalla posizione, perche' ogni zona
    occupa dieci registri consecutivi su mod 5 e la ventola sta a +7 dal
    registro OnOff (FAN_SPEED_OFFSET_FROM_HVAC).

    Dedurre un registro dalla posizione e' un'inferenza, e scriverci sopra
    alla cieca sarebbe il modo migliore per muovere il registro sbagliato di
    un impianto vero. Per questo si LEGGE prima e si mappa solo quando il
    valore letto e' uno dei quattro ammessi: 0/10/20/30. Dove la centralina
    risponde 65535 la zona non ha la ventola (tutte le zone radianti) e il
    registro resta non mappato, cosi' l'entita' climate non espone il comando.
    Dove risponde qualcos'altro il blocco non e' come ce lo aspettiamo e si
    lascia stare, con un warning invece che in silenzio.

    Non distruttivo verso una mappatura diversa: tocca solo le zone dove
    fan_speed e' ancora None, quindi un registro corretto a mano dal flusso
    opzioni resta dov'e' stato messo. Attenzione pero' a cosa questo NON
    significa: svuotare fan_mod/fan_reg dal form non e' una scelta che dura,
    perche' riporta fan_speed a None e al riavvio dopo il sondaggio ripassa
    proprio di li'. Per spostare il registro lo si imposta, non lo si cancella.
    """
    candidati: list[tuple[ZoneDefinition, RegisterDefinition]] = []
    for zone in storage.config.zones:
        if zone.fan_speed is not None or zone.hvac_mode is None:
            continue
        candidati.append(
            (
                zone,
                RegisterDefinition(
                    mod=zone.hvac_mode.mod,
                    reg=zone.hvac_mode.reg + FAN_SPEED_OFFSET_FROM_HVAC,
                    # scale e precision non li usa nessuno: la ventola si legge
                    # e si scrive sul grezzo. Sono gli stessi che produce
                    # _build_register dal form, che per questi due campi non
                    # chiede niente e usa i suoi default; tenerli uguali evita
                    # che un salvataggio del mapping tecnico cambi il registro
                    # senza cambiare niente di vero.
                    scale=1.0,
                    precision=1,
                ),
            )
        )

    if not candidati:
        return

    try:
        letture = await client.async_read_registers([reg for _, reg in candidati])
    except (TermogeaApiError, TimeoutError, OSError) as err:
        # Il sondaggio non e' indispensabile all'avvio: se la centralina non
        # risponde si riparte senza ventola invece di impedire il setup, e si
        # riprova al riavvio successivo.
        _LOGGER.warning(
            "Termogea: non sono riuscito a sondare i registri ventola (%s); "
            "la velocita' ventola restera' non disponibile fino al prossimo avvio",
            err,
        )
        return

    ammessi = set(FAN_SPEED_RAW_BY_MODE.values())
    mappate: list[str] = []
    for (zone, registro), (grezzo, _scalato) in zip(candidati, letture):
        if grezzo in ammessi:
            zone.fan_speed = registro
            mappate.append(zone.name)
        elif grezzo is not None and grezzo != FAN_SPEED_NOT_APPLICABLE:
            _LOGGER.warning(
                "Zona %s: il registro mod=%s reg=%s legge %s, che non e' ne' una "
                "velocita' ventola (0/10/20/30) ne' 65535. Non lo mappo: il blocco "
                "di registri di questa zona non e' disposto come ci aspettiamo",
                zone.zone_id,
                registro.mod,
                registro.reg,
                grezzo,
            )

    if mappate:
        await storage.async_save()
        _LOGGER.info(
            "Termogea: velocita' ventola disponibile per %s", ", ".join(mappate)
        )


async def _discover_controller_extras(client: TermogeaClient) -> ControllerExtras:
    """Trova contatori di energia e sonda esterna configurati sulla centralina.

    Si rileggono a ogni avvio invece di salvarli: la centralina e' la fonte di
    verita', e un contatore o una sonda aggiunti o tolti dal suo configuratore
    compaiono o spariscono al riavvio successivo senza passare dal flusso
    opzioni. Un solo download di telegea.tar per entrambi.

    Un errore qui non ferma l'integrazione: si parte senza questi sensori,
    con un warning. Il costo e' che, in quel caso, risultano non piu' forniti
    fino al riavvio successivo; il loro storico resta.
    """
    try:
        extras = await client.async_fetch_controller_extras()
    except TermogeaAuthError:
        raise
    except TermogeaApiError as err:
        _LOGGER.warning(
            "Termogea: contatori di energia e sonda esterna non letti dalla "
            "centralina (%s); si parte senza questi sensori",
            err,
        )
        return ControllerExtras()
    for counter in extras.energy_counters:
        _LOGGER.info(
            "Termogea: contatore di energia %s (%s) su mod %s reg %s, divisore %s",
            counter.counter_id,
            counter.name,
            counter.register.mod,
            counter.register.reg,
            counter.register.scale,
        )
    if extras.outdoor_temperature is not None:
        sensor = extras.outdoor_temperature
        _LOGGER.info(
            "Termogea: sonda esterna (%s) su mod %s reg %s, divisore %s, con segno %s",
            sensor.name,
            sensor.register.mod,
            sensor.register.reg,
            sensor.register.scale,
            sensor.signed,
        )
    return extras


def _same_mod_reg(a: RegisterDefinition | None, b: RegisterDefinition | None) -> bool:
    if a is None or b is None:
        return False
    return a.mod == b.mod and a.reg == b.reg


async def _is_humidity_register_readable(
    client: TermogeaClient,
    register: RegisterDefinition,
) -> bool:
    try:
        raw, value = await client.async_read_register(register)
    except TermogeaApiError:
        return False
    # Stessa normalizzazione del coordinator: sentinelle (0/65535) e valori
    # implausibili (< MIN_VALID_HUMIDITY_PCT, es. flag 0/1 da registro mappato
    # male) NON contano come mapping valido.
    return normalize_humidity_reading(raw, value) is not None


async def _is_temperature_register_readable(
    client: TermogeaClient,
    register: RegisterDefinition,
) -> bool:
    try:
        _raw, value = await client.async_read_register(register)
    except TermogeaApiError:
        return False
    if value is None:
        return False
    # Defensive physical range for room temperature.
    return -20.0 <= value <= 60.0


async def _repair_zone_temperature_mapping_from_controller(
    storage: TermogeaStorageManager,
    client: TermogeaClient,
) -> None:
    """Repair stale temperature mapping by validating current vs controller mapping."""
    try:
        _global, imported_zones = await client.async_fetch_controller_bootstrap()
    except TermogeaApiError:
        return
    if not imported_zones:
        return

    imported_temperature: dict[int, RegisterDefinition] = {}
    for imported in imported_zones:
        idx = _zone_index(imported.zone_id)
        if idx is None or imported.current_temperature is None:
            continue
        imported_temperature[idx] = imported.current_temperature

    if not imported_temperature:
        return

    changed = False
    for zone in storage.config.zones:
        idx = _zone_index(zone.zone_id)
        if idx is None:
            continue
        imported_register = imported_temperature.get(idx)
        if imported_register is None:
            continue

        current_register = zone.current_temperature
        if current_register is None:
            zone.current_temperature = imported_register
            changed = True
            continue

        if _same_mod_reg(current_register, imported_register):
            if (
                current_register.scale != imported_register.scale
                or current_register.precision != imported_register.precision
            ):
                zone.current_temperature = imported_register
                changed = True
            continue

        current_ok = await _is_temperature_register_readable(client, current_register)
        if current_ok:
            continue

        imported_ok = await _is_temperature_register_readable(client, imported_register)
        if imported_ok:
            zone.current_temperature = imported_register
            changed = True

    if changed:
        await storage.async_save()


async def _repair_zone_humidity_mapping_from_controller(
    storage: TermogeaStorageManager,
    client: TermogeaClient,
) -> None:
    """Repair stale humidity mapping by validating current vs controller mapping."""
    try:
        _global, imported_zones = await client.async_fetch_controller_bootstrap()
    except TermogeaApiError:
        return
    if not imported_zones:
        return

    imported_humidity: dict[int, RegisterDefinition | None] = {}
    for imported in imported_zones:
        idx = _zone_index(imported.zone_id)
        if idx is None:
            continue
        imported_humidity[idx] = imported.current_humidity

    if not imported_humidity:
        return

    changed = False
    for zone in storage.config.zones:
        idx = _zone_index(zone.zone_id)
        if idx is None:
            continue
        imported_register = imported_humidity.get(idx)
        if imported_register is None:
            if zone.current_humidity is not None:
                zone.current_humidity = None
                changed = True
            continue

        current_register = zone.current_humidity
        if current_register is None:
            zone.current_humidity = imported_register
            changed = True
            continue

        if _same_mod_reg(current_register, imported_register):
            if (
                current_register.scale != imported_register.scale
                or current_register.precision != imported_register.precision
            ):
                zone.current_humidity = imported_register
                changed = True
            continue

        current_ok = await _is_humidity_register_readable(client, current_register)
        if current_ok:
            continue

        imported_ok = await _is_humidity_register_readable(client, imported_register)
        if imported_ok:
            zone.current_humidity = imported_register
            changed = True

    if changed:
        await storage.async_save()


def _sync_zone_device_names(hass: HomeAssistant, entry: ConfigEntry, zones: list[ZoneDefinition]) -> None:
    """Align legacy zone device names with configured zone names."""
    registry = dr.async_get(hass)
    for zone in zones:
        desired = (zone.name or zone.zone_id).strip() or zone.zone_id
        device = None
        for identifier in _zone_identifiers(entry.entry_id, zone.zone_id):
            device = registry.async_get_device(identifiers={(DOMAIN, identifier)})
            if device is not None:
                break
        if device is None:
            continue
        current_name = device.name or ""
        update_kwargs: dict[str, str] = {}

        if device.name_by_user is None:
            if _looks_like_legacy_name(current_name) and current_name != desired:
                update_kwargs["name"] = desired
        elif _looks_like_legacy_name(device.name_by_user) and device.name_by_user != desired:
            update_kwargs["name_by_user"] = desired
            if current_name != desired:
                update_kwargs["name"] = desired

        if update_kwargs:
            registry.async_update_device(device.id, **update_kwargs)


def _ensure_global_power_switch_enabled(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Ensure the master global power switch is visible in entity registry."""
    registry = er.async_get(hass)
    entity_id = registry.async_get_entity_id(
        "switch",
        DOMAIN,
        _global_power_unique_id(entry.entry_id),
    )
    if not entity_id:
        return
    entity_entry = registry.async_get(entity_id)
    if entity_entry is None:
        return
    if entity_entry.disabled_by is not None:
        registry.async_update_entity(entity_id, disabled_by=None)


def _sync_controller_device_name(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Align controller device display name with config entry title."""
    registry = dr.async_get(hass)
    device = registry.async_get_device(identifiers={(DOMAIN, entry.entry_id)})
    if device is None:
        return
    desired = entry.title.strip()
    if not desired:
        return
    update_kwargs: dict[str, str] = {}
    current_name = (device.name or "").strip()

    if device.name_by_user is None:
        if current_name != desired:
            update_kwargs["name"] = desired
    elif _looks_like_default_controller_title(device.name_by_user, str(entry.data.get(CONF_HOST, ""))):
        if device.name_by_user != desired:
            update_kwargs["name_by_user"] = desired
        if current_name != desired:
            update_kwargs["name"] = desired

    if update_kwargs:
        registry.async_update_device(device.id, **update_kwargs)


async def async_migrate_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Migrate old config entries to the latest version."""
    if entry.version > 3:
        _LOGGER.error(
            "Cannot migrate Termogea entry %s: unsupported future version %s",
            entry.entry_id,
            entry.version,
        )
        return False

    if entry.version == 1:
        migrated_data = dict(entry.data)
        migrated_data.setdefault(CONF_ZONE_MAP_PATH, DEFAULT_ZONE_MAP_PATH)
        migrated_data.setdefault(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
        migrated_data.setdefault(CONF_REQUEST_TIMEOUT, DEFAULT_REQUEST_TIMEOUT)
        hass.config_entries.async_update_entry(
            entry,
            data=migrated_data,
            version=2,
        )
        _LOGGER.info("Migrated Termogea config entry %s from version 1 to 2", entry.entry_id)
        entry = hass.config_entries.async_get_entry(entry.entry_id) or entry

    if entry.version == 2:
        migrated_data = dict(entry.data)
        migrated_options = dict(entry.options)
        connection_keys = (
            CONF_HOST,
            CONF_USERNAME,
            CONF_PASSWORD,
            CONF_SCAN_INTERVAL,
            CONF_REQUEST_TIMEOUT,
            CONF_ZONE_MAP_PATH,
        )

        for key in connection_keys:
            if key not in migrated_data and key in migrated_options:
                migrated_data[key] = migrated_options[key]
            migrated_options.pop(key, None)

        migrated_data.setdefault(CONF_ZONE_MAP_PATH, DEFAULT_ZONE_MAP_PATH)
        migrated_data.setdefault(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
        migrated_data.setdefault(CONF_REQUEST_TIMEOUT, DEFAULT_REQUEST_TIMEOUT)

        hass.config_entries.async_update_entry(
            entry,
            data=migrated_data,
            options=migrated_options,
            version=3,
        )
        _LOGGER.info("Migrated Termogea config entry %s from version 2 to 3", entry.entry_id)

    return True


async def async_setup(hass: HomeAssistant, _config: dict) -> bool:
    """Set up services for the integration."""
    hass.data.setdefault(DOMAIN, {})

    async def _import_legacy_yaml_service(call: ServiceCall) -> None:
        path = call.data[CONF_ZONE_MAP_PATH]
        for entry_id, entry_data in list(hass.data[DOMAIN].items()):
            storage: TermogeaStorageManager = entry_data[DATA_STORAGE]
            await storage.async_import_yaml(path)
            await hass.config_entries.async_reload(entry_id)

    async def _force_relogin_service(_call: ServiceCall) -> None:
        for entry_data in list(hass.data[DOMAIN].values()):
            client: TermogeaClient = entry_data[DATA_CLIENT]
            await client.async_force_relogin()
            await entry_data[DATA_COORDINATOR].async_request_refresh()

    async def _import_controller_config_service(_call: ServiceCall) -> None:
        for entry_id, entry_data in list(hass.data[DOMAIN].items()):
            client: TermogeaClient = entry_data[DATA_CLIENT]
            storage: TermogeaStorageManager = entry_data[DATA_STORAGE]
            imported = await _bootstrap_storage_from_controller(storage, client)
            if imported:
                await hass.config_entries.async_reload(entry_id)

    async def _sync_zone_season_register(
        client: TermogeaClient,
        zone: ZoneDefinition,
        cooling: bool,
    ) -> None:
        """Allinea il registro stagione per-zona alla stagione operativa.

        Sulla centralina il comando stagione e' il registro per-zona
        'ZoneN season' (RW, raw 0 = inverno / 10 = estate). Il registro globale
        'Season' (10/99) e' dichiarato in sola lettura nel catalogo Modbus e
        non viene mai scritto.

        La scrittura avviene solo se il valore desiderato e' diverso da quello
        letto, per non floodare la centralina. Se la lettura fallisce si salta
        la scrittura (fail-safe: meglio nessun comando che un comando al buio).

        Anche l'errore in scrittura e' assorbito: questa chiamata precede le
        scritture di sicurezza di _apply_policy (setpoint e OnOff off), e una
        eccezione qui le salterebbe, lasciando la zona commutata ma non messa
        in sicurezza. In _apply_all_zone_policies il ciclo non e' protetto, per
        cui l'eccezione fermerebbe anche tutte le zone successive.
        """
        season_register = zone.season_register
        if season_register is None:
            return
        desired = (
            season_register.summer_value
            if cooling
            else season_register.winter_value
        )
        if desired is None:
            return
        try:
            current_raw, _value = await client.async_read_register(season_register)
        except TermogeaApiError as err:
            _LOGGER.warning(
                "Zone %s season register read failed, skipping season write: %s",
                zone.zone_id,
                err,
            )
            return
        if current_raw == desired:
            return
        try:
            await client.async_write_register_value(season_register, desired)
        except TermogeaApiError as err:
            _LOGGER.warning(
                "Zone %s season register write failed: %s",
                zone.zone_id,
                err,
            )

    async def _apply_policy(zone: ZoneDefinition, entry_data: dict) -> None:
        coordinator: TermogeaDataUpdateCoordinator = entry_data[DATA_COORDINATOR]
        client: TermogeaClient = entry_data[DATA_CLIENT]
        storage: TermogeaStorageManager = entry_data[DATA_STORAGE]

        observed_season = coordinator.observed_season
        settings = storage.config.global_config
        # Stagione operativa: override manuale (season_mode) > registro osservato.
        active_season = resolve_active_season(settings, observed_season)
        cooling = conditioning_is_cooling(active_season)

        snapshot = coordinator.data.get(zone.zone_id) if coordinator.data else None
        dew_point = snapshot.dew_point if snapshot is not None else None

        decision = evaluate_zone_policy(
            hass,
            zone,
            storage.config.zones,
            settings,
            observed_season,
            dew_point=dew_point,
        )

        # In estate le zone senza raffrescamento vanno a riposo: OnOff off e
        # nessun setpoint di raffrescamento (mai comandare freddo su radianti
        # non controllati). La decision ha gia' reason 'cooling_not_supported'.
        cooling_not_supported = cooling and not zone.supports_cooling

        # HA comanda la stagione dell'impianto, ma SOLO con override manuale
        # (season_mode winter/summer). In 'auto' HA segue la centralina e non la
        # forza: li' una scrittura sarebbe nel migliore dei casi inutile (si
        # riscriverebbe la stagione appena letta) e nel peggiore dannosa, perche'
        # quando la stagione osservata non e' ancora nota resolve_active_season
        # ricade sul mese di calendario e si commuterebbe l'impianto in base alla
        # data, contro la stagione reale della centralina.
        season_forced = (settings.season_mode or "").lower() in {
            SEASON_MODE_WINTER,
            SEASON_MODE_SUMMER,
        }

        # Ordine delle scritture: le zone che in estate non raffrescano vanno
        # spente PRIMA di commutare la stagione. Scrivendo prima la stagione
        # resterebbe una finestra -- o uno stato permanente, se una scrittura
        # successiva fallisce -- con la zona in estate, ancora accesa e con il
        # setpoint invernale: per la centralina e' una domanda di freddo sul
        # pavimento radiante, cioe' proprio il rischio condensa da evitare.
        turned_off_early = False
        if season_forced and cooling_not_supported:
            if zone.hvac_mode and zone.hvac_mode.off_value is not None:
                await client.async_write_register_value(
                    zone.hvac_mode,
                    zone.hvac_mode.off_value,
                )
                turned_off_early = True

        # Sulle zone che raffrescano la stagione precede invece il setpoint,
        # perche' la centralina interpreti il nuovo target nella stagione giusta.
        if season_forced:
            await _sync_zone_season_register(client, zone, cooling)

        if zone.target_temperature is None:
            return

        # Il setpoint viene SEMPRE allineato all'effective_target della policy,
        # anche per le zone senza raffrescamento in estate (cooling_not_supported):
        # in quel caso effective_target e' il valore estivo neutro/di riposo (alto),
        # non un comando di freddo. Aggiornarlo comunque evita che sul registro
        # resti un setpoint invernale residuo (target "confusi" estate/inverno).
        # La protezione anti-raffrescamento e' garantita dall'OnOff off qui sotto.
        if decision.effective_target is not None:
            await client.async_write_scaled_register(
                zone.target_temperature,
                decision.effective_target,
            )

        if decision.zone_enabled and not cooling_not_supported:
            if zone.hvac_mode and zone.hvac_mode.heat_value is not None:
                await client.async_write_register_value(
                    zone.hvac_mode,
                    zone.hvac_mode.heat_value,
                )
        elif not turned_off_early:
            # Se la zona e' gia' stata spenta prima della commutazione di
            # stagione, non si riscrive lo stesso valore una seconda volta.
            if zone.hvac_mode and zone.hvac_mode.off_value is not None:
                await client.async_write_register_value(
                    zone.hvac_mode,
                    zone.hvac_mode.off_value,
                )

        await coordinator.async_request_refresh()

    async def _apply_zone_policy_service(call: ServiceCall) -> None:
        zone_id = call.data[ATTR_ZONE_ID]
        for entry_data in list(hass.data[DOMAIN].values()):
            storage: TermogeaStorageManager = entry_data[DATA_STORAGE]
            zone = storage.get_zone(zone_id)
            if zone is not None:
                await _apply_policy(zone, entry_data)
                return
        raise HomeAssistantError(f"Unknown Termogea zone_id: {zone_id}")

    async def _apply_all_zone_policies_service(_call: ServiceCall) -> None:
        # Si scorre una copia: ogni zona attende la centralina, e intanto la
        # voce puo' sparire o ricomparire (salvataggio delle opzioni, che
        # ricarica l'integrazione). Scorrendo il dizionario vivo il servizio
        # moriva con "dictionary changed size during iteration".
        for entry_id, entry_data in list(hass.data[DOMAIN].items()):
            storage: TermogeaStorageManager = entry_data[DATA_STORAGE]
            for zone in list(storage.config.zones):
                # Voce scaricata o sostituita a meta' giro: si smette. Il
                # client di quella voce non va piu' usato, e la voce nuova
                # ripassa la policy da se' quando parte.
                if hass.data[DOMAIN].get(entry_id) is not entry_data:
                    break
                await _apply_policy(zone, entry_data)

    async def _set_zone_enabled_service(call: ServiceCall) -> None:
        zone_id = call.data[ATTR_ZONE_ID]
        enabled = bool(call.data[ATTR_ENABLED])
        for entry_data in list(hass.data[DOMAIN].values()):
            storage: TermogeaStorageManager = entry_data[DATA_STORAGE]
            zone = storage.get_zone(zone_id)
            if zone is None:
                continue
            if zone.enabled != enabled:
                zone.enabled = enabled
                await storage.async_upsert_zone(zone)
                coordinator: TermogeaDataUpdateCoordinator = entry_data[DATA_COORDINATOR]
                coordinator.async_set_updated_data(dict(coordinator.data))
            await _apply_policy(zone, entry_data)
            return
        raise HomeAssistantError(f"Unknown Termogea zone_id: {zone_id}")

    async def _read_registers_service(call: ServiceCall) -> ServiceResponse:
        """Legge registri grezzi dalla centralina. Diagnostica, sola lettura.

        Serve a scoprire su quale registro vive una grandezza che l'integrazione
        non mappa ancora: si fotografa un intervallo, si cambia la grandezza sul
        pannello della centralina, si rifotografa e si guarda cosa e' cambiato.
        Senza questo l'unica strada sarebbe autenticarsi a mano sulla centralina,
        perche' /api/command.php risponde 401 senza sessione PHP.

        Chiamato senza argomenti restituisce solo la mappatura gia' nota: e' il
        punto di partenza per sapere quali mod/reg sono gia' presi e dove
        cercare quelli liberi.

        Non scrive nessun registro, mai.
        """
        mod = call.data.get("mod")
        start = call.data.get("start")
        count = call.data.get("count", READ_BATCH_SIZE)

        campi_registro = (
            "current_temperature",
            "current_humidity",
            "target_temperature",
            "hvac_mode",
            "status_register",
            "season_register",
            "humidity_setpoint",
        )

        risposta: ServiceResponse = {"mapping": [], "registers": []}

        for entry_data in list(hass.data[DOMAIN].values()):
            client: TermogeaClient = entry_data[DATA_CLIENT]
            storage: TermogeaStorageManager = entry_data[DATA_STORAGE]

            for zone in storage.config.zones:
                for campo in campi_registro:
                    definizione = getattr(zone, campo, None)
                    if definizione is None:
                        continue
                    risposta["mapping"].append(
                        {
                            "zone_id": zone.zone_id,
                            "name": zone.name,
                            "field": campo,
                            "mod": definizione.mod,
                            "reg": definizione.reg,
                            "scale": definizione.scale,
                        }
                    )

            if mod is None or start is None:
                continue

            fine = start + min(count, MAX_REGISTER_SCAN)
            for inizio_blocco in range(start, fine, READ_BATCH_SIZE):
                blocco = [
                    # scale=1.0 di proposito: qui si vuole il valore grezzo, non
                    # una grandezza interpretata. Di un registro sconosciuto non
                    # si sa la scala, e applicarne una inventata nasconderebbe
                    # proprio il dato che si sta cercando.
                    RegisterDefinition(mod=mod, reg=reg, scale=1.0, precision=0)
                    for reg in range(
                        inizio_blocco, min(inizio_blocco + READ_BATCH_SIZE, fine)
                    )
                ]
                try:
                    valori = await client.async_read_registers(blocco)
                except (TermogeaApiError, TimeoutError, OSError) as err:
                    # Un solo registro inesistente puo' far fallire tutto il
                    # blocco: si ripiega sulle letture singole, altrimenti una
                    # lacuna nasconderebbe i quindici registri che le stanno
                    # intorno -- proprio quelli che stiamo cercando.
                    _LOGGER.debug(
                        "Termogea: blocco mod=%s reg=%s fallito (%s), "
                        "ripiego sulle letture singole",
                        mod,
                        inizio_blocco,
                        err,
                    )
                    for definizione in blocco:
                        try:
                            grezzo, _ = await client.async_read_register(definizione)
                        except (TermogeaApiError, TimeoutError, OSError):
                            risposta["registers"].append(
                                {"mod": mod, "reg": definizione.reg, "raw": None,
                                 "error": True}
                            )
                        else:
                            risposta["registers"].append(
                                {"mod": mod, "reg": definizione.reg, "raw": grezzo}
                            )
                    continue

                for definizione, (grezzo, _) in zip(blocco, valori):
                    risposta["registers"].append(
                        {"mod": mod, "reg": definizione.reg, "raw": grezzo}
                    )

        return risposta

    if not hass.services.has_service(DOMAIN, SERVICE_IMPORT_LEGACY_YAML):
        hass.services.async_register(
            DOMAIN,
            SERVICE_IMPORT_LEGACY_YAML,
            _import_legacy_yaml_service,
            schema=vol.Schema({vol.Required(CONF_ZONE_MAP_PATH): str}),
        )
        hass.services.async_register(
            DOMAIN,
            SERVICE_IMPORT_CONTROLLER_CONFIG,
            _import_controller_config_service,
        )
        hass.services.async_register(DOMAIN, SERVICE_FORCE_RELOGIN, _force_relogin_service)
        hass.services.async_register(
            DOMAIN,
            SERVICE_APPLY_ZONE_POLICY,
            _apply_zone_policy_service,
            schema=vol.Schema({vol.Required(ATTR_ZONE_ID): str}),
        )
        hass.services.async_register(
            DOMAIN,
            SERVICE_APPLY_ALL_ZONE_POLICIES,
            _apply_all_zone_policies_service,
        )
        hass.services.async_register(
            DOMAIN,
            SERVICE_SET_ZONE_ENABLED,
            _set_zone_enabled_service,
            schema=vol.Schema(
                {
                    vol.Required(ATTR_ZONE_ID): str,
                    vol.Required(ATTR_ENABLED): bool,
                }
            ),
        )
        hass.services.async_register(
            DOMAIN,
            SERVICE_READ_REGISTERS,
            _read_registers_service,
            schema=vol.Schema(
                {
                    vol.Optional("mod"): vol.All(vol.Coerce(int), vol.Range(min=0)),
                    vol.Optional("start"): vol.All(vol.Coerce(int), vol.Range(min=0)),
                    vol.Optional("count", default=READ_BATCH_SIZE): vol.All(
                        vol.Coerce(int), vol.Range(min=1, max=MAX_REGISTER_SCAN)
                    ),
                }
            ),
            # ONLY e non OPTIONAL: questo servizio esiste per il valore che
            # restituisce, e non ha nessun effetto collaterale da invocare
            # senza raccoglierlo.
            supports_response=SupportsResponse.ONLY,
        )

    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Termogea from a config entry."""
    connection_keys = (
        CONF_HOST,
        CONF_USERNAME,
        CONF_PASSWORD,
        CONF_SCAN_INTERVAL,
        CONF_REQUEST_TIMEOUT,
        CONF_ZONE_MAP_PATH,
    )
    if any(key in entry.options for key in connection_keys):
        migrated_data = dict(entry.data)
        migrated_options = dict(entry.options)
        changed = False
        for key in connection_keys:
            if key in migrated_options:
                migrated_data.setdefault(key, migrated_options[key])
                migrated_options.pop(key, None)
                changed = True
        if changed:
            hass.config_entries.async_update_entry(
                entry,
                data=migrated_data,
                options=migrated_options,
            )

    host, should_update_host = _resolve_entry_host(entry)
    username = entry.data.get(CONF_USERNAME)
    password = entry.data.get(CONF_PASSWORD)
    if not host or not username or not password:
        raise ConfigEntryNotReady(
            "Missing required Termogea connection settings (host/username/password). "
            "Open the integration and run Reconfigure."
        )
    if should_update_host:
        hass.config_entries.async_update_entry(
            entry,
            data={**entry.data, CONF_HOST: host},
        )

    zone_map_path = entry.data.get(CONF_ZONE_MAP_PATH, DEFAULT_ZONE_MAP_PATH)
    scan_interval = int(entry.data.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL))
    timeout = int(entry.data.get(CONF_REQUEST_TIMEOUT, DEFAULT_REQUEST_TIMEOUT))

    storage = TermogeaStorageManager(hass, entry.entry_id)
    try:
        await storage.async_load()
        if not storage.config.zones:
            try:
                await storage.async_initialize_from_yaml(zone_map_path)
            except ZoneMapError as err:
                # In v1 persistent mode the legacy YAML is optional: startup must continue.
                if "Zone map file not found:" in str(err):
                    _LOGGER.info(
                        "Termogea legacy YAML not found at %s; starting with empty persistent config",
                        zone_map_path,
                    )
                else:
                    raise
    except ZoneMapError as err:
        raise ConfigEntryNotReady(str(err)) from err

    client = TermogeaClient(
        async_get_clientsession(hass),
        host,
        username,
        password,
        timeout,
    )

    try:
        await client.async_login()
        await client.async_check_thcontrol_status()
        try:
            controller_name = await client.async_fetch_controller_name()
        except TermogeaApiError:
            controller_name = None
        if controller_name and controller_name != entry.title:
            if _looks_like_default_controller_title(entry.title, host):
                hass.config_entries.async_update_entry(entry, title=controller_name)
                entry = hass.config_entries.async_get_entry(entry.entry_id) or entry
        if not storage.config.zones:
            imported = await _bootstrap_storage_from_controller(storage, client)
            if imported:
                _LOGGER.info(
                    "Initialized Termogea config from controller (%s zones imported)",
                    len(storage.config.zones),
                )
        if storage.config.zones:
            await _sync_zone_names_from_controller(storage, client)
            await _repair_zone_temperature_mapping_from_controller(storage, client)
            if any(zone.hvac_mode is None for zone in storage.config.zones):
                await _sync_zone_hvac_mapping_from_controller(storage, client)
            await _normalize_zone_hvac_values(storage)
            if any(zone.current_humidity is None for zone in storage.config.zones):
                await _sync_zone_humidity_mapping_from_controller(storage, client)
            await _repair_zone_humidity_mapping_from_controller(storage, client)
            if any(zone.status_register is None for zone in storage.config.zones):
                await _sync_zone_status_mapping_from_controller(storage, client)
            # Allinea capacita' (raffrescamento/deumidificazione) e riempi i
            # registri stagione/umidita' mancanti. Non distruttivo.
            await _sync_zone_capabilities_from_controller(storage, client)
            # Dopo il mapping hvac_mode, da cui ricava la posizione: va in
            # fondo perche' senza il registro OnOff non ha un riferimento.
            await _backfill_fan_speed_registers(storage, client)
        extras = await _discover_controller_extras(client)
    except TermogeaAuthError as err:
        raise ConfigEntryAuthFailed(str(err)) from err
    except TermogeaApiError as err:
        raise ConfigEntryNotReady(str(err)) from err

    coordinator = TermogeaDataUpdateCoordinator(
        hass,
        client,
        storage.config.zones,
        scan_interval,
        storage,
        extras.energy_counters,
        extras.outdoor_temperature,
    )
    coordinator.config_entry = entry
    await coordinator.async_config_entry_first_refresh()

    hass.data[DOMAIN][entry.entry_id] = {
        DATA_CLIENT: client,
        DATA_COORDINATOR: coordinator,
        DATA_STORAGE: storage,
    }

    tracked_policy_entities = sorted(
        {
            entity_id
            for zone in storage.config.zones
            for entity_id in [*zone.people, zone.presence_sensor]
            if entity_id
        }
    )

    if tracked_policy_entities:

        @callback
        def _async_handle_policy_relevant_state(_event) -> None:
            if hass.services.has_service(DOMAIN, SERVICE_APPLY_ALL_ZONE_POLICIES):
                hass.async_create_task(
                    hass.services.async_call(
                        DOMAIN,
                        SERVICE_APPLY_ALL_ZONE_POLICIES,
                        {},
                        blocking=False,
                    )
                )

        hass.data[DOMAIN][entry.entry_id][ENTRY_POLICY_LISTENER_UNSUB] = (
            async_track_state_change_event(
                hass,
                tracked_policy_entities,
                _async_handle_policy_relevant_state,
            )
        )
        _LOGGER.debug(
            "Registered Termogea policy state listener for %s tracked entities",
            len(tracked_policy_entities),
        )

    _setup_schedule_listener(hass, entry, storage, coordinator)
    _setup_door_listener(hass, entry, storage, coordinator)

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    _sync_zone_device_names(hass, entry, storage.config.zones)
    _sync_controller_device_name(hass, entry)
    _ensure_global_power_switch_enabled(hass, entry)

    # Pannello grafico: comandi websocket e voce nella barra laterale. Si
    # registrano qui, cosi' il pannello compare solo quando c'e' un impianto
    # configurato; entrambe le funzioni sono idempotenti fra piu' entry.
    # Un errore qui non deve impedire il funzionamento dell'integrazione: le
    # entita' e i servizi restano validi anche senza pannello.
    try:
        from .panel import async_register_panel
        from .websocket_api import async_register_websocket_api

        async_register_websocket_api(hass)
        await async_register_panel(hass)
    except Exception:  # noqa: BLE001
        _LOGGER.exception(
            "Termogea: registrazione del pannello di configurazione fallita; "
            "l'integrazione resta utilizzabile dalle opzioni"
        )

    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        entry_data = hass.data[DOMAIN].get(entry.entry_id, {})
        for key in (
            ENTRY_POLICY_LISTENER_UNSUB,
            ENTRY_SCHEDULE_LISTENER_UNSUB,
            ENTRY_DOOR_LISTENER_UNSUB,
        ):
            unsub = entry_data.get(key)
            if unsub:
                unsub()
        hass.data[DOMAIN].pop(entry.entry_id, None)
    return unload_ok


def _setup_door_listener(
    hass: HomeAssistant,
    entry: ConfigEntry,
    storage: TermogeaStorageManager,
    coordinator: TermogeaDataUpdateCoordinator,
) -> None:
    """Porta aperta da un minuto: zone spente; porta chiusa: zone riaccese.

    Vedi door_pause.py. Le porte si leggono dalla configurazione delle zone
    adesso: cambiarle dalle opzioni ricarica l'entry e passa di nuovo di qui.
    """

    async def _apply_zone(zone_id: str) -> None:
        await hass.services.async_call(
            DOMAIN,
            SERVICE_APPLY_ZONE_POLICY,
            {ATTR_ZONE_ID: zone_id},
            blocking=True,
        )

    stop = DoorPauseManager(hass, storage, coordinator, _apply_zone).async_start()
    if stop is not None:
        hass.data[DOMAIN][entry.entry_id][ENTRY_DOOR_LISTENER_UNSUB] = stop


def _setup_schedule_listener(
    hass: HomeAssistant,
    entry: ConfigEntry,
    storage: TermogeaStorageManager,
    coordinator: TermogeaDataUpdateCoordinator,
) -> None:
    """Riapplica la policy alle zone la cui fascia oraria e' appena cambiata.

    Una fascia cambia il modo senza che cambi alcuno stato di Home Assistant:
    prima il passaggio giorno/notte arrivava sulla centralina solo al primo
    movimento di una persona o di un sensore di presenza, cioe' a caso. Ogni
    minuto (al secondo 0, e la fine delle fasce e' esclusa: alle 23:00 in punto
    e' gia' notte) si confronta il modo di ogni zona con quello del controllo
    precedente e si riapplica la policy solo alle zone cambiate, una alla
    volta: riscrivere ogni minuto tutti i setpoint caricherebbe per niente la
    centralina, che e' un server PHP lento.

    La fotografia sta in hass.data perche' anche il pannello la aggiorna dopo
    aver salvato le fasce, cosi' una zona non viene riapplicata due volte.
    """
    entry_data = hass.data[DOMAIN][entry.entry_id]

    def _modes() -> dict[str, str]:
        return schedule_modes(
            storage.config.global_config,
            storage.config.zones,
            coordinator.observed_season,
        )

    entry_data[DATA_SCHEDULE_MODES] = _modes()

    @callback
    def _async_check(_now) -> None:
        current = _modes()
        previous = entry_data.get(DATA_SCHEDULE_MODES, {})
        changed = [zone_id for zone_id, mode in current.items() if previous.get(zone_id) != mode]
        entry_data[DATA_SCHEDULE_MODES] = current
        if not changed:
            return
        _LOGGER.info(
            "Termogea: cambio di fascia oraria, riapplico la policy a %s zone (%s)",
            len(changed),
            ", ".join(f"{zone_id}={current[zone_id]}" for zone_id in changed),
        )
        hass.async_create_task(async_apply_schedule_change(hass, entry_data, changed))

    entry_data[ENTRY_SCHEDULE_LISTENER_UNSUB] = async_track_time_change(
        hass, _async_check, second=0
    )


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Drop the sidebar panel when the last Termogea entry is removed.

    Si usa questo hook e non async_unload_entry perche' quest'ultimo viene
    chiamato anche a ogni reload: la voce sparirebbe e ricomparirebbe ogni
    volta. async_remove_entry scatta solo alla rimozione definitiva.
    """
    if hass.data.get(DOMAIN):
        # Restano altri impianti configurati: il pannello serve ancora.
        return
    try:
        from .panel import async_unregister_panel

        async_unregister_panel(hass)
    except Exception:  # noqa: BLE001
        _LOGGER.exception("Termogea: rimozione del pannello fallita")
