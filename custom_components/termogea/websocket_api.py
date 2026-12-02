"""Websocket API usata dal pannello di configurazione Termogea.

Il config flow resta la via per la connessione alla centralina e per il mapping
tecnico dei registri. Questi comandi servono al pannello grafico: leggere la
configurazione in un colpo solo e applicare una modifica a PIU' zone insieme,
con un unico salvataggio su disco.

Tutti i comandi richiedono un utente amministratore: cambiare i setpoint
significa comandare l'impianto di casa.
"""

from __future__ import annotations

import logging
from copy import deepcopy
from typing import Any

import voluptuous as vol

from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant

from .const import (
    ATTR_ZONE_ID,
    DATA_STORAGE,
    DOMAIN,
    SEASON_MODE_SUMMER,
    SEASON_MODE_WINTER,
    SERVICE_APPLY_ZONE_POLICY,
)
from .models import GlobalConfig, ZoneDefinition
from .storage_manager import TermogeaStorageManager

_LOGGER = logging.getLogger(__name__)

# Limiti di buon senso per un setpoint ambiente. Non sono i limiti tecnici della
# centralina (quelli stanno nel registro), ma una rete di sicurezza contro un
# valore digitato per sbaglio nel pannello.
MIN_SETPOINT = 5.0
MAX_SETPOINT = 35.0

# Nome del campo di ZoneDefinition per ogni setpoint, diviso per stagione.
# In inverno la zona usa i campi senza prefisso, in estate quelli summer_*.
SETPOINT_FIELDS: dict[str, dict[str, str]] = {
    SEASON_MODE_WINTER: {
        "comfort": "comfort_temp",
        "eco": "eco_temp",
        "away": "away_temp",
        "night": "night_temp",
        "inactive": "inactive_temp",
    },
    SEASON_MODE_SUMMER: {
        "comfort": "summer_comfort_temp",
        "eco": "summer_eco_temp",
        "away": "summer_away_temp",
        "night": "summer_night_temp",
        "inactive": "summer_inactive_temp",
    },
}

# Flag per-zona modificabili dal pannello. Esclude di proposito i registri
# tecnici, che restano nel config flow.
ZONE_FLAGS = (
    "enabled",
    "is_common_area",
    "manual_override_allowed",
    "schedule_enabled",
    "custom_schedule",
)

_SETPOINT_SCHEMA = vol.All(
    vol.Coerce(float), vol.Range(min=MIN_SETPOINT, max=MAX_SETPOINT)
)


# Campo di GlobalConfig corrispondente a ogni setpoint, per stagione. Sono i
# valori che policy._seasonal_zone_target usa per le zone NON personalizzate.
GLOBAL_SETPOINT_FIELDS: dict[str, dict[str, str]] = {
    SEASON_MODE_WINTER: {
        "comfort": "winter_comfort_temp",
        "eco": "winter_eco_temp",
        "away": "winter_away_temp",
        "night": "winter_night_temp",
        "inactive": "winter_inactive_temp",
    },
    SEASON_MODE_SUMMER: {
        "comfort": "summer_comfort_temp",
        "eco": "summer_eco_temp",
        "away": "summer_away_temp",
        "night": "summer_night_temp",
        "inactive": "summer_inactive_temp",
    },
}


def _global_setpoints(global_config: GlobalConfig, season: str) -> dict[str, float]:
    """Return the global setpoints for one season."""
    return {
        key: getattr(global_config, field)
        for key, field in GLOBAL_SETPOINT_FIELDS[season].items()
    }


def _effective_setpoints(
    zone: ZoneDefinition, global_config: GlobalConfig, season: str
) -> dict[str, float]:
    """Return the setpoints the plant is really using for one zone.

    policy._seasonal_zone_target ignora i campi della zona finche'
    custom_setpoints e' False: in quel caso valgono i globali. I campi
    memorizzati nella zona possono essere valori vecchi, ereditati
    dall'importazione iniziale dalla centralina, e mostrarli nel pannello
    significherebbe far vedere temperature che non sono quelle in vigore.
    """
    if zone.custom_setpoints:
        return {
            key: getattr(zone, field)
            for key, field in SETPOINT_FIELDS[season].items()
        }
    return _global_setpoints(global_config, season)


def _zone_payload(zone: ZoneDefinition, global_config: GlobalConfig) -> dict[str, Any]:
    """Serialize one zone for the panel.

    Si espone solo cio' che il pannello usa: niente registri tecnici, che
    appesantirebbero il payload senza servire e che restano gestiti dal
    config flow.
    """
    return {
        "zone_id": zone.zone_id,
        "name": zone.name,
        "enabled": zone.enabled,
        "is_common_area": zone.is_common_area,
        "manual_override_allowed": zone.manual_override_allowed,
        "custom_setpoints": zone.custom_setpoints,
        "custom_schedule": zone.custom_schedule,
        "schedule_enabled": zone.schedule_enabled,
        "supports_cooling": zone.supports_cooling,
        "supports_dehumidification": zone.supports_dehumidification,
        "mapping_complete": zone.mapping_complete,
        "people": list(zone.people),
        "presence_sensor": zone.presence_sensor,
        "winter": _effective_setpoints(zone, global_config, SEASON_MODE_WINTER),
        "summer": _effective_setpoints(zone, global_config, SEASON_MODE_SUMMER),
        "schedule_counts": {
            "generic": len(zone.schedule_rules),
            "winter": len(zone.schedule_rules_winter),
            "summer": len(zone.schedule_rules_summer),
        },
    }


def _global_payload(storage: TermogeaStorageManager) -> dict[str, Any]:
    """Serialize the global config fields the panel shows."""
    config = storage.config.global_config
    return {
        "global_enabled": config.global_enabled,
        "season_mode": config.season_mode,
        "global_mode": config.global_mode,
        "dewpoint_protection_enabled": config.dewpoint_protection_enabled,
        "dewpoint_margin": config.dewpoint_margin,
        "schedule_enabled": config.schedule_enabled,
        "winter": {
            "comfort": config.winter_comfort_temp,
            "eco": config.winter_eco_temp,
            "away": config.winter_away_temp,
            "night": config.winter_night_temp,
            "inactive": config.winter_inactive_temp,
        },
        "summer": {
            "comfort": config.summer_comfort_temp,
            "eco": config.summer_eco_temp,
            "away": config.summer_away_temp,
            "night": config.summer_night_temp,
            "inactive": config.summer_inactive_temp,
        },
    }


def _entries(hass: HomeAssistant) -> dict[str, dict]:
    """Return the loaded Termogea entries, or an empty mapping."""
    return hass.data.get(DOMAIN, {})


def _storage_for(
    hass: HomeAssistant, entry_id: str | None
) -> tuple[str, TermogeaStorageManager] | None:
    """Resolve the storage manager for one entry.

    Con un solo impianto configurato (il caso normale) il pannello puo' non
    passare entry_id: si usa l'unica entry caricata.
    """
    entries = _entries(hass)
    if not entries:
        return None
    if entry_id is None:
        if len(entries) != 1:
            return None
        entry_id = next(iter(entries))
    entry_data = entries.get(entry_id)
    if entry_data is None:
        return None
    storage = entry_data.get(DATA_STORAGE)
    if storage is None:
        return None
    return entry_id, storage


async def _async_apply_zones(hass: HomeAssistant, zone_ids: list[str]) -> list[str]:
    """Re-apply the policy to the zones that actually changed.

    Si passa dal servizio gia' esistente invece di duplicare la logica di
    _apply_policy. Le zone si applicano una alla volta e un errore su una non
    deve impedire le altre: la centralina e' un server PHP lento e un timeout
    su una zona e' plausibile.

    Ritorna le zone su cui l'applicazione e' fallita. Il salvataggio e'
    comunque riuscito, ma la centralina non ha ricevuto il comando: senza
    questo elenco il pannello direbbe "salvato" mentre l'impianto non e'
    cambiato.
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
            _LOGGER.warning(
                "Termogea: applicazione della policy fallita per la zona %s: %s",
                zone_id,
                err,
            )
    return failed


@websocket_api.websocket_command(
    {
        vol.Required("type"): "termogea/get_config",
        vol.Optional("entry_id"): str,
    }
)
@websocket_api.require_admin
@websocket_api.async_response
async def ws_get_config(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Return the full panel configuration in one round trip."""
    resolved = _storage_for(hass, msg.get("entry_id"))
    if resolved is None:
        connection.send_error(
            msg["id"],
            "not_found",
            "Nessun impianto Termogea caricato, o entry_id non valido.",
        )
        return
    entry_id, storage = resolved
    connection.send_result(
        msg["id"],
        {
            "entry_id": entry_id,
            "global": _global_payload(storage),
            "zones": [
                _zone_payload(zone, storage.config.global_config)
                for zone in storage.config.zones
            ],
            "limits": {"min_setpoint": MIN_SETPOINT, "max_setpoint": MAX_SETPOINT},
        },
    )


@websocket_api.websocket_command(
    {
        vol.Required("type"): "termogea/set_zone_setpoints",
        vol.Optional("entry_id"): str,
        vol.Required("zone_ids"): [str],
        vol.Required("season"): vol.In([SEASON_MODE_WINTER, SEASON_MODE_SUMMER]),
        vol.Optional("comfort"): _SETPOINT_SCHEMA,
        vol.Optional("eco"): _SETPOINT_SCHEMA,
        vol.Optional("away"): _SETPOINT_SCHEMA,
        vol.Optional("night"): _SETPOINT_SCHEMA,
        vol.Optional("inactive"): _SETPOINT_SCHEMA,
        vol.Optional("dry_run", default=False): bool,
    }
)
@websocket_api.require_admin
@websocket_api.async_response
async def ws_set_zone_setpoints(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Apply setpoints to several zones at once.

    Solo i campi presenti nel messaggio vengono scritti: un campo assente
    significa "non toccare", che e' cio' che rende sensata la modifica di piu'
    zone con valori diversi fra loro.
    """
    resolved = _storage_for(hass, msg.get("entry_id"))
    if resolved is None:
        connection.send_error(
            msg["id"],
            "not_found",
            "Nessun impianto Termogea caricato, o entry_id non valido.",
        )
        return
    _entry_id, storage = resolved

    season = msg["season"]
    fields = SETPOINT_FIELDS[season]
    wanted = {key: msg[key] for key in fields if key in msg}
    if not wanted:
        connection.send_error(
            msg["id"], "invalid_format", "Nessun setpoint da applicare."
        )
        return

    unknown = [
        zone_id for zone_id in msg["zone_ids"] if storage.get_zone(zone_id) is None
    ]
    if unknown:
        connection.send_error(
            msg["id"],
            "not_found",
            f"Zone sconosciute: {', '.join(unknown)}",
        )
        return

    global_config = storage.config.global_config
    changed: list[ZoneDefinition] = []
    diff: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []

    # Zone ripetute darebbero un'anteprima con il doppio delle modifiche e una
    # sola scrittura reale: si deduplica mantenendo l'ordine ricevuto.
    zone_ids = list(dict.fromkeys(msg["zone_ids"]))

    for zone_id in zone_ids:
        zone = storage.get_zone(zone_id)
        if zone is None:
            continue
        # In estate le zone senza raffrescamento restano a riposo: scrivere i
        # loro setpoint estivi non avrebbe effetto sull'impianto e darebbe
        # l'impressione sbagliata di aver impostato qualcosa.
        if season == SEASON_MODE_SUMMER and not zone.supports_cooling:
            skipped.append({"zone_id": zone_id, "reason": "no_cooling"})
            continue

        # Il confronto e' con il valore DAVVERO in uso: per una zona non
        # personalizzata e' quello globale, non il campo memorizzato nella
        # zona, che puo' contenere un valore vecchio mai applicato.
        effective = _effective_setpoints(zone, global_config, season)
        zone_changes: dict[str, dict[str, float]] = {}
        for key, value in wanted.items():
            before = effective[key]
            if before == value:
                continue
            zone_changes[key] = {"from": before, "to": value}

        if not zone_changes:
            continue

        # Una zona che segue i valori globali verrebbe riallineata al primo
        # cambio dei globali, cancellando quanto appena impostato: se si tocca
        # un suo setpoint va marcata come personalizzata.
        becomes_custom = not zone.custom_setpoints

        if not msg["dry_run"]:
            if becomes_custom:
                # Passando a personalizzata la policy smette di leggere i
                # globali e inizia a leggere i campi della zona. Se quei campi
                # contenessero valori vecchi, cambierebbero di colpo anche i
                # setpoint che l'utente non ha toccato, estate compresa. Si
                # fotografano quindi prima i globali in uso su entrambe le
                # stagioni, cosi' l'unica cosa che cambia e' quella richiesta.
                for snapshot_season in (SEASON_MODE_WINTER, SEASON_MODE_SUMMER):
                    snapshot = _global_setpoints(global_config, snapshot_season)
                    for key, field in SETPOINT_FIELDS[snapshot_season].items():
                        setattr(zone, field, snapshot[key])
                zone.custom_setpoints = True
            for key, value in wanted.items():
                setattr(zone, fields[key], value)

        diff.append(
            {
                "zone_id": zone_id,
                "name": zone.name,
                "changes": zone_changes,
                "becomes_custom": becomes_custom,
            }
        )
        changed.append(zone)

    apply_failed: list[str] = []
    if changed and not msg["dry_run"]:
        await storage.async_upsert_zones(changed)
        apply_failed = await _async_apply_zones(
            hass, [zone.zone_id for zone in changed]
        )

    connection.send_result(
        msg["id"],
        {
            "dry_run": msg["dry_run"],
            "changed": len(diff),
            "diff": diff,
            "skipped": skipped,
            "apply_failed": apply_failed,
        },
    )


@websocket_api.websocket_command(
    {
        vol.Required("type"): "termogea/set_zone_options",
        vol.Optional("entry_id"): str,
        vol.Required("zone_ids"): [str],
        vol.Optional("enabled"): bool,
        vol.Optional("is_common_area"): bool,
        vol.Optional("manual_override_allowed"): bool,
        vol.Optional("schedule_enabled"): bool,
        vol.Optional("custom_schedule"): bool,
        vol.Optional("dry_run", default=False): bool,
    }
)
@websocket_api.require_admin
@websocket_api.async_response
async def ws_set_zone_options(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Apply boolean options to several zones at once."""
    resolved = _storage_for(hass, msg.get("entry_id"))
    if resolved is None:
        connection.send_error(
            msg["id"],
            "not_found",
            "Nessun impianto Termogea caricato, o entry_id non valido.",
        )
        return
    _entry_id, storage = resolved

    wanted = {flag: msg[flag] for flag in ZONE_FLAGS if flag in msg}
    if not wanted:
        connection.send_error(
            msg["id"], "invalid_format", "Nessuna opzione da applicare."
        )
        return

    unknown = [
        zone_id for zone_id in msg["zone_ids"] if storage.get_zone(zone_id) is None
    ]
    if unknown:
        connection.send_error(
            msg["id"], "not_found", f"Zone sconosciute: {', '.join(unknown)}"
        )
        return

    changed: list[ZoneDefinition] = []
    diff: list[dict[str, Any]] = []

    for zone_id in list(dict.fromkeys(msg["zone_ids"])):
        zone = storage.get_zone(zone_id)
        if zone is None:
            continue
        zone_changes: dict[str, dict[str, bool]] = {}
        for flag, value in wanted.items():
            before = getattr(zone, flag)
            if before == value:
                continue
            zone_changes[flag] = {"from": before, "to": value}
            if not msg["dry_run"]:
                # Attivare le fasce proprie di una zona che finora seguiva
                # quelle globali: si parte da una copia delle globali, cosi'
                # la zona non resta senza alcuna fascia.
                if (
                    flag == "custom_schedule"
                    and value
                    and not zone.schedule_rules
                    and not zone.schedule_rules_winter
                    and not zone.schedule_rules_summer
                ):
                    # deepcopy e non list(): le ScheduleRule sono mutabili e
                    # una copia superficiale le lascerebbe condivise fra zona
                    # e configurazione globale, cosi' modificare la fascia
                    # della zona cambierebbe anche quella globale.
                    global_config = storage.config.global_config
                    zone.schedule_rules = deepcopy(global_config.schedule_rules)
                    zone.schedule_rules_winter = deepcopy(
                        global_config.schedule_rules_winter
                    )
                    zone.schedule_rules_summer = deepcopy(
                        global_config.schedule_rules_summer
                    )
                setattr(zone, flag, value)
        if zone_changes:
            diff.append(
                {"zone_id": zone_id, "name": zone.name, "changes": zone_changes}
            )
            changed.append(zone)

    apply_failed: list[str] = []
    if changed and not msg["dry_run"]:
        await storage.async_upsert_zones(changed)
        apply_failed = await _async_apply_zones(
            hass, [zone.zone_id for zone in changed]
        )

    connection.send_result(
        msg["id"],
        {
            "dry_run": msg["dry_run"],
            "changed": len(diff),
            "diff": diff,
            "apply_failed": apply_failed,
        },
    )


def async_register_websocket_api(hass: HomeAssistant) -> None:
    """Register the panel websocket commands once."""
    websocket_api.async_register_command(hass, ws_get_config)
    websocket_api.async_register_command(hass, ws_set_zone_setpoints)
    websocket_api.async_register_command(hass, ws_set_zone_options)
