"""Data models for the Termogea integration."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass(slots=True)
class RegisterDefinition:
    """Definition of a Termogea register."""

    mod: int
    reg: int
    scale: float = 1.0
    precision: int = 1
    min_value: float | None = None
    max_value: float | None = None
    step: float | None = None
    off_value: int | None = None
    heat_value: int | None = None
    # Valori raw per il registro stagione per-zona (season register).
    # winter_value/summer_value sono i raw da scrivere per selezionare la
    # stagione (es. WINTER=0 / SUMMER=10 sulla centralina reale).
    winter_value: int | None = None
    summer_value: int | None = None

    def as_dict(self) -> dict[str, Any]:
        """Serialize the register definition."""
        return asdict(self)


@dataclass(slots=True)
class ScheduleRule:
    """Weekly schedule rule."""

    rule_id: str
    name: str
    days: list[str]
    start: str
    end: str
    mode: str

    def as_dict(self) -> dict[str, Any]:
        """Serialize the rule."""
        return asdict(self)


@dataclass(slots=True)
class GlobalConfig:
    """Persistent global configuration."""

    global_enabled: bool = True
    automations_enabled: bool = True
    allow_common_without_people: bool = False
    season_mode: str = "auto"
    global_mode: str = "auto"
    auto_fallback_mode: str = "eco"
    comfort_temp: float = 21.0
    eco_temp: float = 18.5
    away_temp: float = 16.0
    night_temp: float = 18.0
    inactive_temp: float = 16.0
    winter_comfort_temp: float = 21.0
    winter_eco_temp: float = 18.5
    winter_away_temp: float = 16.0
    winter_night_temp: float = 18.0
    winter_inactive_temp: float = 16.0
    # Default estivi con semantica raffrescamento (freddo): comfort = piu' freddo,
    # inactive = piu' caldo (zona a riposo). Coerenti con la direzione della domanda
    # in estate (temp > target).
    summer_comfort_temp: float = 25.0
    summer_eco_temp: float = 27.0
    summer_away_temp: float = 29.0
    summer_night_temp: float = 26.0
    summer_inactive_temp: float = 30.0
    # Protezione anticondensa in raffrescamento: in estate il setpoint effettivo
    # non scende sotto dew_point + dewpoint_margin.
    dewpoint_protection_enabled: bool = True
    dewpoint_margin: float = 1.5
    schedule_enabled: bool = True
    schedule_rules: list[ScheduleRule] = field(default_factory=list)
    schedule_rules_winter: list[ScheduleRule] = field(default_factory=list)
    schedule_rules_summer: list[ScheduleRule] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        """Serialize the global config."""
        data = asdict(self)
        data["schedule_rules"] = [rule.as_dict() for rule in self.schedule_rules]
        data["schedule_rules_winter"] = [
            rule.as_dict() for rule in self.schedule_rules_winter
        ]
        data["schedule_rules_summer"] = [
            rule.as_dict() for rule in self.schedule_rules_summer
        ]
        return data


@dataclass(slots=True)
class ZoneDefinition:
    """Persistent Termogea zone configuration."""

    zone_id: str
    name: str
    current_temperature: RegisterDefinition | None = None
    current_humidity: RegisterDefinition | None = None
    target_temperature: RegisterDefinition | None = None
    hvac_mode: RegisterDefinition | None = None
    status_register: RegisterDefinition | None = None
    # Registro stagione per-zona (RW): HA scrive winter_value/summer_value per
    # comandare la stagione della zona. None se la zona non lo espone.
    season_register: RegisterDefinition | None = None
    # Registro setpoint umidita' per-zona (RW), usato per la deumidificazione.
    humidity_setpoint: RegisterDefinition | None = None
    # Registro velocita' ventola per-zona, solo sui fancoil. Misurato sulla
    # centralina reale il 2026-12-02: raw 0 = automatico, 10/20/30 = velocita'
    # 1/2/3. Le zone senza ventola (radianti) leggono 65535 su questo registro:
    # e' la centralina stessa a dire che il parametro non le riguarda, quindi
    # non serve nessuna euristica sulle capacita' della zona per saperlo.
    fan_speed: RegisterDefinition | None = None
    people: list[str] = field(default_factory=list)
    presence_sensor: str | None = None
    # Sensore porta (binary_sensor, on = aperta). Se la porta resta aperta
    # almeno DOOR_OPEN_DELAY_SECONDS la zona si spegne, e alla chiusura torna come
    # prima. Chiesto dall'utente il 09/12/2026 per salone e pranzo con il
    # contatto porta dello Shelly; i BTHome di casa non trasmettono e non vanno
    # usati qui (vedi README, "Porta aperta").
    door_sensor: str | None = None
    is_common_area: bool = False
    enabled: bool = True
    manual_override_allowed: bool = True
    manual_override_temp: float | None = None
    manual_override_until: str | None = None
    # Scadenza del comando manuale di ventola, ISO 8601. Separata da
    # manual_override_until: le due cose scadono indipendentemente, e un
    # cambio di setpoint non deve prolungare o azzerare la ventola.
    fan_override_until: str | None = None
    custom_setpoints: bool = False
    custom_schedule: bool = False
    schedule_enabled: bool = True
    schedule_rules: list[ScheduleRule] = field(default_factory=list)
    schedule_rules_winter: list[ScheduleRule] = field(default_factory=list)
    schedule_rules_summer: list[ScheduleRule] = field(default_factory=list)
    comfort_temp: float = 21.0
    eco_temp: float = 18.5
    away_temp: float = 16.0
    night_temp: float = 18.0
    inactive_temp: float = 16.0
    # Capacita' della zona (da .thermoregulation.json della centralina).
    # supports_cooling=False -> in estate la zona va a riposo (nessun raffrescamento).
    supports_cooling: bool = True
    supports_dehumidification: bool = False
    # Setpoint estivi per-zona con semantica raffrescamento (freddo).
    summer_comfort_temp: float = 25.0
    summer_eco_temp: float = 27.0
    summer_away_temp: float = 29.0
    summer_night_temp: float = 26.0
    summer_inactive_temp: float = 30.0

    @property
    def mapping_complete(self) -> bool:
        """Return True when the zone has enough technical mapping for climate control."""
        return self.target_temperature is not None

    def as_dict(self) -> dict[str, Any]:
        """Serialize the zone definition."""
        return {
            "zone_id": self.zone_id,
            "name": self.name,
            "current_temperature": (
                self.current_temperature.as_dict()
                if self.current_temperature is not None
                else None
            ),
            "current_humidity": (
                self.current_humidity.as_dict()
                if self.current_humidity is not None
                else None
            ),
            "target_temperature": (
                self.target_temperature.as_dict()
                if self.target_temperature is not None
                else None
            ),
            "hvac_mode": (
                self.hvac_mode.as_dict() if self.hvac_mode is not None else None
            ),
            "status_register": (
                self.status_register.as_dict()
                if self.status_register is not None
                else None
            ),
            "season_register": (
                self.season_register.as_dict()
                if self.season_register is not None
                else None
            ),
            "humidity_setpoint": (
                self.humidity_setpoint.as_dict()
                if self.humidity_setpoint is not None
                else None
            ),
            "fan_speed": (
                self.fan_speed.as_dict() if self.fan_speed is not None else None
            ),
            "people": list(self.people),
            "presence_sensor": self.presence_sensor,
            "door_sensor": self.door_sensor,
            "is_common_area": self.is_common_area,
            "enabled": self.enabled,
            "manual_override_allowed": self.manual_override_allowed,
            "manual_override_temp": self.manual_override_temp,
            "manual_override_until": self.manual_override_until,
            "fan_override_until": self.fan_override_until,
            "custom_setpoints": self.custom_setpoints,
            "custom_schedule": self.custom_schedule,
            "schedule_enabled": self.schedule_enabled,
            "schedule_rules": [rule.as_dict() for rule in self.schedule_rules],
            "schedule_rules_winter": [rule.as_dict() for rule in self.schedule_rules_winter],
            "schedule_rules_summer": [rule.as_dict() for rule in self.schedule_rules_summer],
            "comfort_temp": self.comfort_temp,
            "eco_temp": self.eco_temp,
            "away_temp": self.away_temp,
            "night_temp": self.night_temp,
            "inactive_temp": self.inactive_temp,
            "supports_cooling": self.supports_cooling,
            "supports_dehumidification": self.supports_dehumidification,
            "summer_comfort_temp": self.summer_comfort_temp,
            "summer_eco_temp": self.summer_eco_temp,
            "summer_away_temp": self.summer_away_temp,
            "summer_night_temp": self.summer_night_temp,
            "summer_inactive_temp": self.summer_inactive_temp,
        }


@dataclass(slots=True)
class EnergyCounter:
    """Contatore di energia elettrica a impulsi configurato sulla centralina.

    Non si salva nella configurazione persistente: si rilegge a ogni avvio dai
    file della centralina, che restano la fonte di verita' (vedi
    TermogeaClient.async_fetch_energy_counters).
    """

    # Identificativo stabile: "counter_1", "counter_2", ... dal numero del
    # contatore in .info.json. Entra nello unique_id del sensore.
    counter_id: str
    # Nome dato dalla centralina, es. "Contatore di energia elettrica 1".
    name: str
    # Registro del totale; scale e' il divisore che porta il grezzo in kWh.
    register: RegisterDefinition


@dataclass(slots=True)
class ControllerTemperature:
    """Sonda di temperatura collegata alla centralina, fuori dalle zone.

    Come i contatori di energia, si rilegge a ogni avvio dai file della
    centralina e non si salva nella configurazione persistente.
    """

    # Identificativo stabile, entra nello unique_id: "outdoor_temperature".
    sensor_id: str
    # Nome dato dalla centralina, es. "Sonda Esterna".
    name: str
    register: RegisterDefinition
    # Le temperature sono S16 nel catalogo: d'inverno la sonda esterna va
    # sotto zero, e un grezzo senza segno farebbe -0,1 °C = 6553,5 °C.
    signed: bool = True


@dataclass(slots=True)
class ControllerExtras:
    """Quel che si ricava dall'archivio della centralina oltre alle zone."""

    energy_counters: list[EnergyCounter] = field(default_factory=list)
    outdoor_temperature: ControllerTemperature | None = None


@dataclass(slots=True)
class RuntimeConfig:
    """Full persistent runtime configuration."""

    global_config: GlobalConfig
    zones: list[ZoneDefinition] = field(default_factory=list)


@dataclass(slots=True)
class ZoneSnapshot:
    """Latest state for a zone."""

    current_temperature: float | None
    current_humidity: float | None
    target_temperature: float | None
    hvac_mode: str | None
    status_value: int | None = None
    # Valore grezzo del registro ventola: 0 automatico, 10/20/30 le velocita',
    # 65535 quando la zona non ha ventola, None se non mappata o non letta.
    # Resta grezzo di proposito: il confronto con i valori ammessi e la
    # decisione di esporre o no il comando si fanno su questo numero, e una
    # scala applicata qui renderebbe 65535 un 6553.5 senza senso.
    fan_speed_raw: int | None = None
    raw_values: dict[str, int | None] = field(default_factory=dict)
    # Stagione operativa osservata per la zona ("winter"/"summer"), se nota.
    season: str | None = None
    # Punto di rugiada calcolato (°C) da temperatura + umidita', se disponibili.
    dew_point: float | None = None


@dataclass(slots=True)
class PolicyDecision:
    """Policy decision for a zone."""

    assigned_people_present: bool
    presence_detected: bool
    zone_enabled: bool
    policy_reason: str
    effective_target: float | None
    active_mode: str
