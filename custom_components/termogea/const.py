"""Constants for the Termogea integration."""

from __future__ import annotations

from homeassistant.const import Platform

DOMAIN = "termogea"
PLATFORMS: list[Platform] = [
    Platform.CLIMATE,
    Platform.BINARY_SENSOR,
    Platform.SENSOR,
    Platform.SELECT,
    Platform.SWITCH,
]

CONF_SCAN_INTERVAL = "scan_interval"
CONF_ZONE_MAP_PATH = "zone_map_path"
CONF_REQUEST_TIMEOUT = "request_timeout"

DEFAULT_SCAN_INTERVAL = 30
DEFAULT_REQUEST_TIMEOUT = 10
DEFAULT_ZONE_MAP_PATH = "termogea_zones.yaml"

MIN_SCAN_INTERVAL = 10
MAX_SCAN_INTERVAL = 300

DATA_CLIENT = "client"
DATA_COORDINATOR = "coordinator"
DATA_ZONE_MAP = "zone_map"
DATA_STORAGE = "storage"
# Modo che le fasce orarie davano a ogni zona all'ultimo controllo: serve a
# riapplicare la policy solo quando una fascia cambia (vedi __init__.py).
DATA_SCHEDULE_MODES = "schedule_modes"

SERVICE_IMPORT_LEGACY_YAML = "import_legacy_yaml"
SERVICE_IMPORT_CONTROLLER_CONFIG = "import_controller_config"
SERVICE_FORCE_RELOGIN = "force_relogin"
SERVICE_APPLY_ZONE_POLICY = "apply_zone_policy"
SERVICE_APPLY_ALL_ZONE_POLICIES = "apply_all_zone_policies"
SERVICE_SET_ZONE_ENABLED = "set_zone_enabled"
SERVICE_READ_REGISTERS = "read_registers"

# --- Velocita' ventola dei fancoil ---------------------------------------
#
# Valori grezzi misurati sull'impianto il 2026-12-02: la ventola della zona
# HOBBY e' stata portata a 1, 2, 3 e poi su automatico dal pannello della
# centralina, rileggendo 131 registri a ogni passo. Il registro e' passato per
# 10 -> 20 -> 30 -> 0 ed e' stato l'unico registro non fisico a muoversi; gli
# altri cinque fancoil sono rimasti fermi, quindi e' per zona e non globale.
# Le decine sono la convenzione della centralina (divisore 10), la stessa del
# registro stagione.
#
# Le chiavi sono i quattro modi ventola di Home Assistant, cioe' i valori delle
# sue costanti FAN_AUTO/FAN_LOW/FAN_MEDIUM/FAN_HIGH, verificati sul sorgente di
# HA 2026.11.3. Qui sono scritti come stringhe invece di importare le costanti
# apposta: importarle significherebbe tirare dentro il pacchetto climate di
# Home Assistant a ogni import di questo modulo, che invece lo leggono anche il
# flusso di configurazione e il coordinator.
#
# Il confronto con le costanti vere non e' pero' lasciato alla buona volonta':
# climate.py, che il pacchetto climate ce l'ha gia' importato, lo fa davvero
# all'avvio e scrive un errore a log se un giorno non corrispondessero piu'.
FAN_SPEED_RAW_BY_MODE = {"auto": 0, "low": 10, "medium": 20, "high": 30}

# La centralina scrive 65535 sul registro ventola delle zone che la ventola non
# ce l'hanno: e' il suo modo di dire "non pertinente". Verificato su tutte e sei
# le zone radianti. E' un discriminante migliore delle capacita' della zona,
# perche' viene dalla centralina invece che da un'euristica nostra.
FAN_SPEED_NOT_APPLICABLE = 65535

# Scarto dal registro OnOff della zona a quello della ventola. Ogni zona occupa
# dieci registri consecutivi su mod 5: OnOff a +1 del blocco e ventola a +8,
# quindi +7 dall'OnOff.
#
# Non e' un suggerimento: e' l'unico modo che l'integrazione ha di trovare
# questo registro, perche' non ha un nome nella configurazione della centralina.
# _backfill_fan_speed_registers lo applica da solo a ogni avvio, e dove la
# lettura e' uno dei valori di FAN_SPEED_RAW_BY_MODE salva il registro come
# ventola, scrivibile. Il controllo e' quella lettura, e non e' una prova:
# anche 0 e' un valore ammesso, e 0 lo legge mezzo impianto. Su una centralina
# con un altro layout va corretto a mano dal flusso opzioni (campi fan_mod e
# fan_reg del mapping tecnico), tenendo presente che svuotarli non e'
# definitivo: al riavvio il sondaggio ripassa su ogni zona senza ventola
# mappata, e se la lettura e' ammessa la rimappa.
FAN_SPEED_OFFSET_FROM_HVAC = 7

# Quanto dura un comando manuale di ventola prima di tornare automatico. Un'ora,
# la stessa durata dell'override di setpoint, per non avere due regole diverse
# che l'utente deve tenere a mente.
FAN_OVERRIDE_MINUTES = 60

# Quando il rientro su automatico fallisce (centralina irraggiungibile, sessione
# scaduta, riavvio della centralina) si riprova fra cinque minuti invece di
# rinunciare: perdere il rientro in silenzio significa lasciare il fancoil alla
# velocita' forzata finche' qualcuno non se ne accorge. Dopo
# FAN_OVERRIDE_RETRY_MAX tentativi falliti si smette e si scrive un warning:
# ritentare all'infinito su un registro che non accetta scritture terrebbe
# occupata la centralina per sempre senza mai riuscire.
FAN_OVERRIDE_RETRY_MINUTES = 5
FAN_OVERRIDE_RETRY_MAX = 2

# Porta aperta: dopo quanto la zona si spegne. Scelta dell'utente il 09/12/2026:
# un minuto. Nei dieci giorni prima la porta d'ingresso si era aperta 297
# volte, 213 per meno di 30 secondi (si passa e si richiude): spegnere e
# riaccendere il pavimento radiante a ogni passaggio non serve a nulla e
# terrebbe occupata la centralina.
DOOR_OPEN_DELAY_SECONDS = 60
POLICY_REASON_DOOR_OPEN = "door_open"

# Tetto alla scansione di read_registers. Ogni richiesta HTTP copre
# READ_BATCH_SIZE registri, quindi 256 sono 16 richieste alla centralina: tante
# per un comando a mano, poche abbastanza da non tenerla occupata a lungo.
MAX_REGISTER_SCAN = 256

ATTR_ZONE_ID = "zone_id"
ATTR_ASSIGNED_PEOPLE = "assigned_people"
ATTR_PRESENCE_SENSOR = "presence_sensor"
# Porta della zona: il sensore, se e' aperta adesso (per il simbolo sulla
# card, subito) e da quando (la zona si spegne dopo DOOR_OPEN_DELAY).
ATTR_DOOR_SENSOR = "door_sensor"
ATTR_DOOR_OPEN = "door_open"
ATTR_DOOR_OPEN_SINCE = "door_open_since"
ATTR_IS_COMMON_AREA = "is_common_area"
ATTR_POLICY_REASON = "policy_reason"
ATTR_EFFECTIVE_TARGET = "effective_target"
ATTR_ASSIGNED_PEOPLE_PRESENT = "assigned_people_present"
ATTR_PRESENCE_DETECTED = "presence_detected"
ATTR_ZONE_ENABLED = "zone_enabled"
ATTR_HEATING_ACTIVE = "heating_active"
ATTR_ZONE_STATUS_VALUE = "zone_status_value"
ATTR_ACTIVE_MODE = "active_mode"
ATTR_MAPPING_COMPLETE = "mapping_complete"
ATTR_ENABLED = "enabled"
ATTR_MANUAL_OVERRIDE_ALLOWED = "manual_override_allowed"
ATTR_CUSTOM_SETPOINTS = "custom_setpoints"
# Attributi nuovi per il raffrescamento estivo
ATTR_CONDITIONING_ACTIVE = "conditioning_active"
ATTR_SEASON = "season"
ATTR_DEW_POINT = "dew_point"
ATTR_SUPPORTS_COOLING = "supports_cooling"
ATTR_SUPPORTS_DEHUMIDIFICATION = "supports_dehumidification"
# Quando la ventola forzata a mano torna automatica (ISO 8601), None se non e'
# forzata. E' l'unico modo per l'utente di sapere quanto manca: fan_mode dice
# la velocita' ma non che e' a tempo, e una scadenza invisibile sembrerebbe un
# comando che si annulla da solo senza motivo.
ATTR_FAN_OVERRIDE_UNTIL = "fan_override_until"

# Registro globale Season (sola lettura): stagione operativa della centralina.
# Verificato live: mod=10, reg=99, 0=inverno, 1=estate. NON scrivibile.
GLOBAL_SEASON_REGISTER_MOD = 10
GLOBAL_SEASON_REGISTER_REG = 99
GLOBAL_SEASON_VALUE_WINTER = 0
GLOBAL_SEASON_VALUE_SUMMER = 1

# Valori raw del registro per-zona "ZoneN season" (RW, scale 10).
# WINTER=0 / SUMMER=10 come da telegea.conf (THC_SEASON_REG_VAL_*).
ZONE_SEASON_VALUE_WINTER = 0
ZONE_SEASON_VALUE_SUMMER = 10

# Stringhe stagione operativa usate internamente dalla policy/coordinator.
SEASON_WINTER = "winter"
SEASON_SUMMER = "summer"

# Motivi di policy specifici del raffrescamento estivo.
POLICY_REASON_COOLING_NOT_SUPPORTED = "cooling_not_supported"

# Protezione anticondensa: margine di default sopra il punto di rugiada (°C).
DEFAULT_DEWPOINT_MARGIN = 1.5

# Umidita' relativa minima plausibile per un ambiente indoor (%). Letture sotto
# questa soglia (tipicamente un registro mappato male che restituisce un flag
# 0/1) vengono scartate: una RH implausibile produrrebbe un dew point assurdo
# (es. RH=1% -> -33 °C) che disattiva di fatto la protezione anticondensa.
MIN_VALID_HUMIDITY_PCT = 5.0

GLOBAL_MODE_AUTO = "auto"
GLOBAL_MODE_COMFORT = "comfort"
GLOBAL_MODE_ECO = "eco"
GLOBAL_MODE_AWAY = "away"
GLOBAL_MODE_NIGHT = "night"
GLOBAL_MODE_OFF = "off"

GLOBAL_MODES = [
    GLOBAL_MODE_AUTO,
    GLOBAL_MODE_COMFORT,
    GLOBAL_MODE_ECO,
    GLOBAL_MODE_AWAY,
    GLOBAL_MODE_NIGHT,
    GLOBAL_MODE_OFF,
]

SEASON_MODE_AUTO = "auto"
SEASON_MODE_WINTER = "winter"
SEASON_MODE_SUMMER = "summer"

SEASON_MODES = [
    SEASON_MODE_AUTO,
    SEASON_MODE_WINTER,
    SEASON_MODE_SUMMER,
]

WEEKDAY_OPTIONS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
STORAGE_VERSION = 1
