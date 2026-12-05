"""Sensors for Termogea policy details."""

from __future__ import annotations

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import PERCENTAGE, UnitOfEnergy, UnitOfTemperature
from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DATA_COORDINATOR, DATA_STORAGE, DOMAIN
from .entity import controller_device_info, zone_device_info
from .models import ControllerTemperature, EnergyCounter
from .policy import evaluate_zone_policy, resolve_active_mode, resolve_active_season


async def async_setup_entry(
    hass,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Termogea policy sensors."""
    coordinator = hass.data[DOMAIN][entry.entry_id][DATA_COORDINATOR]
    storage = hass.data[DOMAIN][entry.entry_id][DATA_STORAGE]

    entities: list[SensorEntity] = [
        TermogeaGlobalSensor(
            coordinator,
            storage,
            key="active_mode",
            name="Termogea Active Mode",
            unique_suffix="active_mode",
        ),
        TermogeaGlobalSensor(
            coordinator,
            storage,
            key="configured_zones",
            name="Termogea Configured Zones",
            unique_suffix="configured_zones",
        ),
        TermogeaGlobalSensor(
            coordinator,
            storage,
            key="active_season",
            name="Termogea Active Season",
            unique_suffix="active_season",
        ),
    ]
    # Contatori di energia elettrica della centralina: un sensore per ciascuno,
    # pronto per la scheda energia (kWh, total_increasing).
    for counter in getattr(coordinator, "energy_counters", []):
        entities.append(TermogeaEnergyCounterSensor(coordinator, counter))
    # Sonda esterna della centralina, se configurata.
    outdoor = getattr(coordinator, "outdoor_temperature", None)
    if outdoor is not None:
        entities.append(TermogeaOutdoorTemperatureSensor(coordinator, outdoor))
    entity_registry = er.async_get(hass)
    for zone in storage.config.zones:
        humidity_unique_id = f"{coordinator.config_entry.entry_id}_{zone.zone_id}_humidity"
        dew_point_unique_id = f"{coordinator.config_entry.entry_id}_{zone.zone_id}_dew_point"
        status_unique_id = f"{coordinator.config_entry.entry_id}_{zone.zone_id}_status_value"
        if zone.current_humidity is not None:
            entities.append(
                TermogeaHumiditySensor(
                    coordinator,
                    storage,
                    zone.zone_id,
                )
            )
            # Sensore punto di rugiada per zona: esiste solo quando la zona ha
            # l'umidità mappata (serve per calcolare il dew point).
            entities.append(
                TermogeaDewPointSensor(
                    coordinator,
                    storage,
                    zone.zone_id,
                )
            )
        else:
            stale_entity_id = entity_registry.async_get_entity_id(
                "sensor",
                DOMAIN,
                humidity_unique_id,
            )
            if stale_entity_id:
                entity_registry.async_remove(stale_entity_id)
            stale_dew_point_id = entity_registry.async_get_entity_id(
                "sensor",
                DOMAIN,
                dew_point_unique_id,
            )
            if stale_dew_point_id:
                entity_registry.async_remove(stale_dew_point_id)
        if zone.status_register is not None:
            entities.append(
                TermogeaZoneStatusValueSensor(
                    coordinator,
                    storage,
                    zone.zone_id,
                )
            )
        else:
            stale_entity_id = entity_registry.async_get_entity_id(
                "sensor",
                DOMAIN,
                status_unique_id,
            )
            if stale_entity_id:
                entity_registry.async_remove(stale_entity_id)
        entities.append(
            TermogeaPolicyTextSensor(
                coordinator,
                storage,
                zone.zone_id,
                sensor_key="policy_reason",
                name_suffix="Policy Reason",
                unique_suffix="policy_reason",
            )
        )
        entities.append(
            TermogeaPolicyNumericSensor(
                coordinator,
                storage,
                zone.zone_id,
                name_suffix="Effective Target",
                unique_suffix="effective_target",
            )
        )

    async_add_entities(entities)


class _PolicyBaseEntity(CoordinatorEntity):
    def __init__(self, coordinator, storage, zone_id: str) -> None:
        super().__init__(coordinator)
        self._storage = storage
        self._zone_id = zone_id

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        zone = self._storage.get_zone(self._zone_id)
        tracked = list(zone.people)
        if zone.presence_sensor:
            tracked.append(zone.presence_sensor)
        self.async_on_remove(
            async_track_state_change_event(
                self.hass,
                tracked,
                self._async_handle_state_change,
            )
        )

    @callback
    def _async_handle_state_change(self, _event) -> None:
        self.async_write_ha_state()

    @property
    def device_info(self) -> DeviceInfo:
        zone = self._storage.get_zone(self._zone_id)
        return zone_device_info(self.coordinator.config_entry, zone)


class TermogeaPolicyTextSensor(_PolicyBaseEntity, SensorEntity):
    """Text sensor for the current zone policy reason."""

    def __init__(
        self,
        coordinator,
        storage,
        zone_id: str,
        *,
        sensor_key: str,
        name_suffix: str,
        unique_suffix: str,
    ) -> None:
        super().__init__(coordinator, storage, zone_id)
        zone = storage.get_zone(zone_id)
        self._sensor_key = sensor_key
        self._attr_name = f"{zone.name} {name_suffix}"
        self._attr_unique_id = (
            f"{coordinator.config_entry.entry_id}_{zone_id}_{unique_suffix}"
        )

    @property
    def native_value(self) -> str:
        zone = self._storage.get_zone(self._zone_id)
        snapshot = self.coordinator.data.get(self._zone_id)
        decision = evaluate_zone_policy(
            self.hass,
            zone,
            self._storage.config.zones,
            self._storage.config.global_config,
            getattr(self.coordinator, "observed_season", None),
            dew_point=None if snapshot is None else snapshot.dew_point,
        )
        return str(getattr(decision, self._sensor_key))


class TermogeaPolicyNumericSensor(_PolicyBaseEntity, SensorEntity):
    """Numeric sensor for the effective target."""

    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS

    def __init__(
        self,
        coordinator,
        storage,
        zone_id: str,
        *,
        name_suffix: str,
        unique_suffix: str,
    ) -> None:
        super().__init__(coordinator, storage, zone_id)
        zone = storage.get_zone(zone_id)
        self._attr_name = f"{zone.name} {name_suffix}"
        self._attr_unique_id = (
            f"{coordinator.config_entry.entry_id}_{zone_id}_{unique_suffix}"
        )

    @property
    def native_value(self) -> float | None:
        zone = self._storage.get_zone(self._zone_id)
        snapshot = self.coordinator.data.get(self._zone_id)
        decision = evaluate_zone_policy(
            self.hass,
            zone,
            self._storage.config.zones,
            self._storage.config.global_config,
            getattr(self.coordinator, "observed_season", None),
            dew_point=None if snapshot is None else snapshot.dew_point,
        )
        return decision.effective_target


class TermogeaGlobalSensor(CoordinatorEntity, SensorEntity):
    """Global sensor for persistent config state."""

    def __init__(self, coordinator, storage, *, key: str, name: str, unique_suffix: str) -> None:
        super().__init__(coordinator)
        self._storage = storage
        self._key = key
        self._attr_name = name
        self._attr_unique_id = f"{coordinator.config_entry.entry_id}_{unique_suffix}"

    @property
    def native_value(self):
        observed_season = getattr(self.coordinator, "observed_season", None)
        if self._key == "active_mode":
            return resolve_active_mode(
                self._storage.config.global_config, None, observed_season
            )
        if self._key == "active_season":
            # Riflette la stagione osservata dal registro globale (con override).
            return resolve_active_season(
                self._storage.config.global_config, observed_season
            )
        if self._key == "configured_zones":
            return len(self._storage.config.zones)
        return None

    @property
    def device_info(self) -> DeviceInfo:
        return controller_device_info(self.coordinator.config_entry)


class TermogeaHumiditySensor(CoordinatorEntity, SensorEntity):
    """Sensor exposing zone current humidity."""

    _attr_device_class = SensorDeviceClass.HUMIDITY
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_icon = "mdi:water-percent"

    def __init__(self, coordinator, storage, zone_id: str) -> None:
        super().__init__(coordinator)
        self._storage = storage
        self._zone_id = zone_id
        zone = storage.get_zone(zone_id)
        self._attr_name = f"{zone.name} Humidity"
        self._attr_unique_id = f"{coordinator.config_entry.entry_id}_{zone_id}_humidity"

    @property
    def native_value(self) -> float | None:
        snapshot = self.coordinator.data.get(self._zone_id)
        return None if snapshot is None else snapshot.current_humidity

    @property
    def available(self) -> bool:
        snapshot = self.coordinator.data.get(self._zone_id)
        return super().available and snapshot is not None

    @property
    def device_info(self) -> DeviceInfo:
        zone = self._storage.get_zone(self._zone_id)
        return zone_device_info(self.coordinator.config_entry, zone)

    @property
    def extra_state_attributes(self) -> dict[str, object]:
        zone = self._storage.get_zone(self._zone_id)
        attrs: dict[str, object] = {
            "zone_id": zone.zone_id,
            "humidity_mapping_configured": zone.current_humidity is not None,
        }
        if zone.current_humidity is not None:
            attrs["humidity_register_mod"] = zone.current_humidity.mod
            attrs["humidity_register_reg"] = zone.current_humidity.reg
            attrs["humidity_register_scale"] = zone.current_humidity.scale
            attrs["humidity_register_precision"] = zone.current_humidity.precision
        return attrs


class TermogeaDewPointSensor(CoordinatorEntity, SensorEntity):
    """Sensore che espone il punto di rugiada calcolato per la zona."""

    _attr_device_class = SensorDeviceClass.TEMPERATURE
    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
    _attr_icon = "mdi:water-thermometer"

    def __init__(self, coordinator, storage, zone_id: str) -> None:
        super().__init__(coordinator)
        self._storage = storage
        self._zone_id = zone_id
        zone = storage.get_zone(zone_id)
        self._attr_name = f"{zone.name} Dew Point"
        self._attr_unique_id = f"{coordinator.config_entry.entry_id}_{zone_id}_dew_point"

    @property
    def native_value(self) -> float | None:
        snapshot = self.coordinator.data.get(self._zone_id)
        return None if snapshot is None else snapshot.dew_point

    @property
    def available(self) -> bool:
        # Disponibile solo quando c'è uno snapshot con dew point calcolato
        # (temperatura + umidità valide).
        snapshot = self.coordinator.data.get(self._zone_id)
        return (
            super().available
            and snapshot is not None
            and snapshot.dew_point is not None
        )

    @property
    def device_info(self) -> DeviceInfo:
        zone = self._storage.get_zone(self._zone_id)
        return zone_device_info(self.coordinator.config_entry, zone)


class TermogeaZoneStatusValueSensor(CoordinatorEntity, SensorEntity):
    """Sensor exposing server-side zone status bits value."""

    _attr_icon = "mdi:chip"

    def __init__(self, coordinator, storage, zone_id: str) -> None:
        super().__init__(coordinator)
        self._storage = storage
        self._zone_id = zone_id
        zone = storage.get_zone(zone_id)
        self._attr_name = f"{zone.name} Status Value"
        self._attr_unique_id = f"{coordinator.config_entry.entry_id}_{zone_id}_status_value"

    @property
    def native_value(self) -> int | None:
        snapshot = self.coordinator.data.get(self._zone_id)
        return None if snapshot is None else snapshot.status_value

    @property
    def available(self) -> bool:
        snapshot = self.coordinator.data.get(self._zone_id)
        return super().available and snapshot is not None

    @property
    def device_info(self) -> DeviceInfo:
        zone = self._storage.get_zone(self._zone_id)
        return zone_device_info(self.coordinator.config_entry, zone)


class TermogeaEnergyCounterSensor(CoordinatorEntity, SensorEntity):
    """Totale di un contatore di energia elettrica a impulsi della centralina.

    Il contatore e' cumulativo e la centralina lo aggiorna ogni due minuti
    circa (REGSCAN_PERIOD di pulsecountd), a passi di un decimo di kWh con il
    divisore 10: va bene per i consumi orari della scheda energia, non per
    ricavarne una potenza istantanea.

    total_increasing: se il registro riparte da zero (centralina sostituita, o
    contatore a 16 bit che si riavvolge) Home Assistant lo tratta come un nuovo
    ciclo e non perde i consumi. Il nome resta quello della centralina; per
    chiamarlo "Pompa di calore" lo si rinomina in Home Assistant.
    """

    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
    _attr_icon = "mdi:meter-electric"

    def __init__(self, coordinator, counter: EnergyCounter) -> None:
        super().__init__(coordinator)
        self._counter_id = counter.counter_id
        self._attr_name = f"Termogea {counter.name}"
        self._attr_unique_id = (
            f"{coordinator.config_entry.entry_id}_{counter.counter_id}_energy"
        )
        self._attr_suggested_display_precision = counter.register.precision
        self._attr_extra_state_attributes = {
            "mod": counter.register.mod,
            "reg": counter.register.reg,
            "divisor": counter.register.scale,
        }

    @property
    def device_info(self) -> DeviceInfo:
        return controller_device_info(self.coordinator.config_entry)

    @property
    def available(self) -> bool:
        return (
            super().available
            and self._counter_id in self.coordinator.energy_values
        )

    @property
    def native_value(self) -> float | None:
        return self.coordinator.energy_values.get(self._counter_id)


class TermogeaOutdoorTemperatureSensor(CoordinatorEntity, SensorEntity):
    """Temperatura esterna letta dalla sonda della centralina.

    E' la stessa che la centralina usa per la termoregolazione
    (THC_TOUTD_REG_NAME). Il registro si aggiorna con la frequenza delle sonde
    a filo della centralina, non piu' spesso del ciclo dell'integrazione.
    """

    _attr_device_class = SensorDeviceClass.TEMPERATURE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
    _attr_icon = "mdi:thermometer"

    def __init__(self, coordinator, sensor: ControllerTemperature) -> None:
        super().__init__(coordinator)
        self._attr_name = "Termogea Temperatura esterna"
        self._attr_unique_id = (
            f"{coordinator.config_entry.entry_id}_{sensor.sensor_id}"
        )
        self._attr_suggested_display_precision = sensor.register.precision
        self._attr_extra_state_attributes = {
            "sonda": sensor.name,
            "mod": sensor.register.mod,
            "reg": sensor.register.reg,
        }

    @property
    def device_info(self) -> DeviceInfo:
        return controller_device_info(self.coordinator.config_entry)

    @property
    def available(self) -> bool:
        return (
            super().available
            and self.coordinator.outdoor_temperature_value is not None
        )

    @property
    def native_value(self) -> float | None:
        return self.coordinator.outdoor_temperature_value
