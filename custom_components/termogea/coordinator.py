"""Coordinator for Termogea."""

from __future__ import annotations

from datetime import timedelta
import logging
from typing import TYPE_CHECKING

from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

if TYPE_CHECKING:
    from .storage_manager import TermogeaStorageManager

from .api import TermogeaApiError, TermogeaClient, normalize_humidity_reading
from .const import (
    SEASON_SUMMER,
    SEASON_WINTER,
)
from .models import (
    ControllerTemperature,
    EnergyCounter,
    RegisterDefinition,
    ZoneDefinition,
    ZoneSnapshot,
)
from .policy import compute_dew_point

_LOGGER = logging.getLogger(__name__)

# Chiavi dei campi registro letti per ogni zona in un ciclo di aggiornamento.
_FIELD_SEASON = "season"
_FIELD_CURRENT_TEMPERATURE = "current_temperature"
_FIELD_CURRENT_HUMIDITY = "current_humidity"
_FIELD_TARGET_TEMPERATURE = "target_temperature"
_FIELD_HVAC_MODE = "hvac_mode"
_FIELD_ZONE_STATUS = "zone_status"
_FIELD_FAN_SPEED = "fan_speed"

# Chiave "di zona" sotto cui viaggiano nel batch le letture dei contatori di
# energia. Non e' una zona: il ciclo sulle zone non la vede mai, e i valori si
# raccolgono a parte in energy_values.
_ENERGY_COUNTERS_KEY = "_contatori_energia"
# Stessa idea per le sonde della centralina che non appartengono a una zona.
_CONTROLLER_KEY = "_centralina"
_FIELD_OUTDOOR_TEMPERATURE = "outdoor_temperature"
# Grezzi che la centralina usa per "sonda assente o non letta": la sua pagina
# di controllo mostra "--" per 65535. -1 e' lo stesso valore se command.php lo
# restituisse gia' con segno. Il prezzo e' che -0,1 °C esatti risultano non
# disponibili per un ciclo.
_TEMPERATURE_INVALID_RAW = (65535, -1)


class TermogeaDataUpdateCoordinator(DataUpdateCoordinator[dict[str, ZoneSnapshot]]):
    """Coordinate data fetching from Termogea."""

    def __init__(
        self,
        hass: HomeAssistant,
        client: TermogeaClient,
        zones: list[ZoneDefinition],
        scan_interval: int,
        storage: TermogeaStorageManager,
        energy_counters: list[EnergyCounter] | None = None,
        outdoor_temperature: ControllerTemperature | None = None,
    ) -> None:
        super().__init__(
            hass,
            logger=_LOGGER,
            name="termogea",
            update_interval=timedelta(seconds=scan_interval),
        )
        self.client = client
        self.zones = zones
        self._storage = storage
        # Contatori di energia elettrica della centralina (vedi
        # TermogeaClient.async_fetch_energy_counters) e ultimo totale letto per
        # ciascuno, in kWh: counter_id -> valore. Un contatore non ancora letto
        # non compare, e il suo sensore resta non disponibile.
        self.energy_counters: list[EnergyCounter] = list(energy_counters or [])
        self.energy_values: dict[str, float] = {}
        # Sonda esterna della centralina e ultimo valore letto (°C).
        self.outdoor_temperature: ControllerTemperature | None = outdoor_temperature
        self.outdoor_temperature_value: float | None = None
        # Stagione operativa osservata dai registri season per-zona (caldo/freddo).
        # None finche' non e' stata letta almeno una volta.
        self.observed_season: str | None = None
        # Zone gia' segnalate per letture umidita' implausibili (warn-once).
        self._implausible_humidity_warned: set[str] = set()
        # Zone viste accendersi a impianto spento e non ancora rimesse a riposo.
        # Il rilevamento riempie sempre questo insieme, anche mentre il task sta
        # gia' scrivendo: altrimenti una zona accesa durante la scrittura andrebbe
        # persa, perche' al ciclo dopo non sarebbe piu' una transizione.
        self._da_rimettere_a_riposo: set[str] = set()
        # Vero mentre il task di rimessa a riposo e' in corso: serve solo a non
        # farne partire due insieme, non a saltare il rilevamento.
        self._rimessa_a_riposo_in_corso = False
        # Valori scritti e spinti subito allo stato, in attesa che una lettura
        # li confermi: (zone_id, campo) -> (valore, numero di sequenza).
        # Servono perche' una lettura gia' in corso al momento della scrittura
        # li sovrascriverebbe; vedi _riapplica_spinte.
        self._spinte_in_attesa: dict[tuple[str, str], tuple[object, int]] = {}
        # Cresce di uno a ogni spinta. Una lettura segna il valore che trova
        # all'inizio e cosi' sa quali spinte sono arrivate mentre leggeva.
        self._sequenza_spinte = 0

    def _collect_reads(self) -> list[tuple[str, str, RegisterDefinition]]:
        """Elenca tutte le letture registro del ciclo come (zone_id, campo, registro)."""
        reads: list[tuple[str, str, RegisterDefinition]] = []
        for zone in self.zones:
            season_register = zone.season_register
            if (
                zone.supports_cooling
                and season_register is not None
                and season_register.summer_value is not None
                and season_register.winter_value is not None
            ):
                reads.append((zone.zone_id, _FIELD_SEASON, season_register))
            if zone.current_temperature is not None:
                reads.append(
                    (zone.zone_id, _FIELD_CURRENT_TEMPERATURE, zone.current_temperature)
                )
            if zone.current_humidity is not None:
                reads.append(
                    (zone.zone_id, _FIELD_CURRENT_HUMIDITY, zone.current_humidity)
                )
            if zone.target_temperature is not None:
                reads.append(
                    (zone.zone_id, _FIELD_TARGET_TEMPERATURE, zone.target_temperature)
                )
            if zone.hvac_mode is not None:
                reads.append((zone.zone_id, _FIELD_HVAC_MODE, zone.hvac_mode))
            if zone.status_register is not None:
                reads.append((zone.zone_id, _FIELD_ZONE_STATUS, zone.status_register))
            if zone.fan_speed is not None:
                # Mappato solo dove il sondaggio all'avvio ha trovato una
                # ventola, quindi qui si legge un registro per fancoil e niente
                # sulle zone radianti. Il batch dev_cmd ne porta 16 per
                # richiesta, e le letture di tutte le zone si impacchettano
                # insieme: a seconda di quanti registri sono mappati in totale,
                # sei letture in piu' costano al massimo una richiesta HTTP in
                # piu' per ciclo, spesso nessuna.
                reads.append((zone.zone_id, _FIELD_FAN_SPEED, zone.fan_speed))
        for counter in self.energy_counters:
            # Un registro per contatore nello stesso batch delle zone: di
            # solito nessuna richiesta HTTP in piu'.
            reads.append((_ENERGY_COUNTERS_KEY, counter.counter_id, counter.register))
        if self.outdoor_temperature is not None:
            reads.append(
                (
                    _CONTROLLER_KEY,
                    _FIELD_OUTDOOR_TEMPERATURE,
                    self.outdoor_temperature.register,
                )
            )
        return reads

    @staticmethod
    def _controller_temperature_value(
        sensor: ControllerTemperature, raw: int | None
    ) -> float | None:
        """Porta il grezzo di una sonda della centralina in °C.

        Il valore scalato di async_read_registers non basta: e' calcolato sul
        grezzo senza segno, quindi -2,5 °C (65511) diventerebbe 6551,1 °C. Qui
        si rifa' il conto dal grezzo, col complemento a due sui registri S16.
        Funziona anche se command.php restituisse gia' numeri negativi.
        """
        if raw is None or raw in _TEMPERATURE_INVALID_RAW:
            return None
        if sensor.signed and raw > 32767:
            raw -= 65536
        register = sensor.register
        return round(raw / register.scale, register.precision)

    def _update_outdoor_temperature(
        self,
        values: dict[tuple[str, str], tuple[int | None, float | None]],
    ) -> None:
        """Aggiorna la temperatura esterna dai valori letti.

        Lettura non arrivata (richiesta fallita) -> resta l'ultimo valore, come
        per le zone. Lettura arrivata ma nulla o "--" -> la centralina dice che
        la sonda non risponde, e il sensore diventa non disponibile.
        """
        sensor = self.outdoor_temperature
        if sensor is None:
            return
        result = values.get((_CONTROLLER_KEY, _FIELD_OUTDOOR_TEMPERATURE))
        if result is None:
            return
        raw, _value = result
        self.outdoor_temperature_value = self._controller_temperature_value(sensor, raw)

    def _update_energy_values(
        self,
        values: dict[tuple[str, str], tuple[int | None, float | None]],
    ) -> None:
        """Aggiorna i totali dei contatori di energia dai valori letti.

        Una lettura fallita o nulla lascia l'ultimo totale noto: il contatore
        e' cumulativo, quindi il valore precedente resta vero (solo vecchio),
        e un buco non deve sembrare un azzeramento a chi ne calcola i consumi.
        """
        for counter in self.energy_counters:
            result = values.get((_ENERGY_COUNTERS_KEY, counter.counter_id))
            if result is None:
                continue
            raw, value = result
            if raw is None or value is None:
                continue
            self.energy_values[counter.counter_id] = value

    async def _async_read_all(
        self,
        reads: list[tuple[str, str, RegisterDefinition]],
    ) -> dict[tuple[str, str], tuple[int | None, float | None]]:
        """Legge tutti i registri del ciclo, in batch quando possibile.

        Ritorna {(zone_id, campo): (raw, valore)}. Le letture fallite non
        compaiono nel risultato: il chiamante mantiene il valore precedente.
        Se il batch fallisce si degrada alle letture singole per-registro.
        """
        values: dict[tuple[str, str], tuple[int | None, float | None]] = {}
        if not reads:
            return values

        try:
            results = await self.client.async_read_registers(
                [register for _, _, register in reads]
            )
        except TermogeaApiError as err:
            _LOGGER.warning(
                "Batch register read failed (%s), falling back to per-register reads",
                err,
            )
        else:
            for (zone_id, field_name, _), result in zip(reads, results):
                values[(zone_id, field_name)] = result
            return values

        failures = 0
        for zone_id, field_name, register in reads:
            try:
                values[(zone_id, field_name)] = await self.client.async_read_register(
                    register
                )
            except TermogeaApiError as err:
                failures += 1
                _LOGGER.warning(
                    "Zone %s %s read failed: %s", zone_id, field_name, err
                )
                if not values and failures >= 3:
                    # Controller irraggiungibile: ogni altro tentativo pagherebbe
                    # l'intero timeout HTTP senza speranza di successo.
                    _LOGGER.warning(
                        "First %s register reads failed with no success, "
                        "aborting update cycle",
                        failures,
                    )
                    break
        return values

    def _update_observed_season(
        self,
        values: dict[tuple[str, str], tuple[int | None, float | None]],
    ) -> None:
        """Determina la stagione osservata dai registri ZoneN season affidabili.

        Il registro globale 10/99 e' un "Dummy" di scratch che la centralina
        riscrive di continuo (valore instabile 0/1): NON e' un indicatore di
        stagione affidabile. Si leggono invece i registri season per-zona
        (base+6) delle zone che supportano il raffrescamento -- le uniche
        coerenti caldo/freddo -- e si prende la maggioranza.
        Fail-safe: su errore o assenza di dati affidabili si mantiene l'ultimo
        valore noto, senza far fallire il ciclo di aggiornamento.
        """
        summer_votes = 0
        winter_votes = 0
        for zone in self.zones:
            register = zone.season_register
            if register is None:
                continue
            result = values.get((zone.zone_id, _FIELD_SEASON))
            if result is None:
                continue
            raw, _value = result
            if raw is None:
                continue
            if raw == register.summer_value:
                summer_votes += 1
            elif raw == register.winter_value:
                winter_votes += 1
        if summer_votes == 0 and winter_votes == 0:
            # Nessun dato affidabile: mantieni l'ultimo valore noto.
            return
        self.observed_season = (
            SEASON_SUMMER if summer_votes >= winter_votes else SEASON_WINTER
        )

    def _normalized_humidity(
        self,
        zone: ZoneDefinition,
        raw: int | None,
        value: float | None,
    ) -> float | None:
        """Normalizza la RH di zona segnalando (una volta) i valori implausibili."""
        normalized = normalize_humidity_reading(raw, value)
        if normalized is None and raw not in (None, 0, 65535):
            if zone.zone_id not in self._implausible_humidity_warned:
                self._implausible_humidity_warned.add(zone.zone_id)
                register = zone.current_humidity
                _LOGGER.warning(
                    "Zone %s humidity register mod=%s reg=%s returned implausible "
                    "value (raw=%s): reading discarded, check the humidity register "
                    "mapping for this zone",
                    zone.zone_id,
                    register.mod if register is not None else None,
                    register.reg if register is not None else None,
                    raw,
                )
        elif normalized is not None:
            self._implausible_humidity_warned.discard(zone.zone_id)
        return normalized

    def _zone_accese_a_impianto_spento(
        self,
        snapshots: dict[str, ZoneSnapshot],
    ) -> set[str]:
        """Zone appena passate da off ad accese mentre l'impianto e' spento.

        Il gate in climate.async_set_hvac_mode rifiuta l'accensione prima di
        scrivere, ma copre solo i comandi che passano da Home Assistant. Una zona
        accesa dal pannello della centralina, dall'app del costruttore o da un
        altro client Modbus non passa di li': la si vede solo rileggendo i
        registri, ed e' quello che fa questo controllo.

        Si guarda la TRANSIZIONE off -> acceso, non lo stato: e' lo stesso
        criterio dell'automazione che questo codice sostituisce. Cosi' una
        scrittura che la centralina ignorasse non verrebbe ritentata a ogni
        ciclo all'infinito, e una zona gia' accesa all'avvio di Home Assistant
        (nessuno stato precedente con cui confrontarla) non viene toccata.
        """
        if self._storage.config.global_config.global_enabled:
            return set()
        if not isinstance(self.data, dict):
            return set()

        accese: set[str] = set()
        for zone in self.zones:
            precedente = self.data.get(zone.zone_id)
            attuale = snapshots.get(zone.zone_id)
            if precedente is None or attuale is None:
                continue
            if precedente.hvac_mode == "off" and attuale.hvac_mode == "heat":
                accese.add(zone.zone_id)
        return accese

    async def _async_rimetti_a_riposo(self) -> None:
        """Riscrive OnOff off sulle zone viste accendersi a impianto spento.

        Svuota _da_rimettere_a_riposo man mano, cosi' prende anche le zone che il
        rilevamento ci aggiunge mentre questo task sta gia' scrivendo.

        E' un rimedio best-effort, non una garanzia: una zona la cui scrittura
        fallisce esce comunque dall'insieme e non viene ritentata. Ritentarla
        significherebbe riscrivere a ogni ciclo di lettura finche' la centralina
        non obbedisce, cioe' potenzialmente per sempre. Resta il warning a log,
        ed e' lo stesso limite che aveva l'automazione sostituita.
        """
        try:
            while self._da_rimettere_a_riposo:
                if self._storage.config.global_config.global_enabled:
                    # Impianto riacceso mentre scrivevamo: adesso le zone accese
                    # ci stanno, e spegnerle sarebbe il contrario di quel che
                    # serve. La policy pensera' lei a metterle a posto.
                    self._da_rimettere_a_riposo.clear()
                    return

                zone_id = self._da_rimettere_a_riposo.pop()
                zone = next(
                    (z for z in self.zones if z.zone_id == zone_id),
                    None,
                )
                if (
                    zone is None
                    or zone.hvac_mode is None
                    or zone.hvac_mode.off_value is None
                ):
                    continue

                try:
                    await self.client.async_write_register_value(
                        zone.hvac_mode,
                        zone.hvac_mode.off_value,
                    )
                except (TermogeaApiError, TimeoutError, OSError) as err:
                    # Non si rilancia: le zone successive vanno comunque rimesse
                    # a riposo, e un'eccezione qui le lascerebbe tutte ferme.
                    #
                    # TimeoutError e OSError sono ridondanti da quando api.py
                    # traduce anche i timeout in TermogeaApiError, e si tengono
                    # apposta: qui nessuno attende il task, quindi un'eccezione
                    # che sfugga a questo punto non costa un errore ma zone
                    # lasciate accese a impianto spento, in silenzio.
                    _LOGGER.warning(
                        "Zona %s accesa a impianto spento: non sono riuscito a "
                        "rimetterla a riposo (%s). Resta accesa finche' non la "
                        "spegne qualcuno o non riparte la policy",
                        zone_id,
                        err,
                    )
                else:
                    _LOGGER.warning(
                        "Zona %s accesa a impianto spento da un comando esterno "
                        "a Home Assistant: rimessa a riposo",
                        zone_id,
                    )
        except Exception:  # noqa: BLE001
            # Nessuno attende questo task: un'eccezione non catturata finirebbe
            # come "Task exception was never retrieved", senza dire quale zona
            # e' rimasta accesa a impianto spento.
            _LOGGER.exception(
                "Termogea: errore rimettendo a riposo le zone accese a impianto "
                "spento; possono essere rimaste accese"
            )
        finally:
            self._rimessa_a_riposo_in_corso = False

    def async_spingi_valore(self, zone_id: str, campo: str, valore: object) -> None:
        """Allinea subito lo stato pubblicato a un valore appena scritto.

        Aggiorna il campo sullo snapshot in memoria e ripubblica, senza
        aspettare che la lettura successiva confermi: altrimenti chi ha appena
        dato il comando vede ancora il valore vecchio, e lo ridarebbe.

        La spinta viene anche registrata, perche' da sola non basta: vedi
        _riapplica_spinte.
        """
        data = self.data
        if not isinstance(data, dict):
            return
        istantanea = data.get(zone_id)
        if istantanea is None:
            return

        setattr(istantanea, campo, valore)
        self._sequenza_spinte += 1
        self._spinte_in_attesa[(zone_id, campo)] = (valore, self._sequenza_spinte)
        self.async_set_updated_data(dict(data))

    def _riapplica_spinte(
        self,
        snapshots: dict[str, ZoneSnapshot],
        sequenza_vista: int,
    ) -> None:
        """Rimette i valori spinti che questa lettura non poteva vedere.

        DataUpdateCoordinator assegna i dati DOPO l'attesa, in una riga sola
        (helpers/update_coordinator.py: `self.data = await
        self._async_update_data()`), e non ha ne' lock ne' annullamento. Una
        lettura partita prima di una scrittura la sovrascrive quindi comunque
        quando termina, riportando a schermo il valore di prima: ne' la spinta
        ne' async_set_updated_data possono fermarla.

        Il numero di sequenza distingue i due casi. Una lettura segna all'inizio
        la sequenza corrente; le spinte arrivate dopo quel segno non possono
        essere nei valori che ha letto, e vanno rimesse.
        """
        for chiave, (valore, sequenza) in list(self._spinte_in_attesa.items()):
            zone_id, campo = chiave
            if sequenza <= sequenza_vista:
                # Questa lettura e' partita dopo la spinta, cioe' ha interrogato
                # la centralina a scrittura gia' avvenuta. Quel che riporta e'
                # piu' fresco della spinta anche quando non coincide: nel
                # frattempo qualcuno puo' aver cambiato la zona dal pannello, e
                # insistere con il valore spinto nasconderebbe il suo comando.
                del self._spinte_in_attesa[chiave]
                continue

            istantanea = snapshots.get(zone_id)
            if istantanea is not None:
                setattr(istantanea, campo, valore)

    async def _async_update_data(self) -> dict[str, ZoneSnapshot]:
        # Da segnare prima di qualunque attesa: da qui in avanti una scrittura
        # puo' arrivare mentre leggiamo, e i suoi valori non saranno in quel che
        # stiamo per leggere.
        sequenza_vista = self._sequenza_spinte
        try:
            try:
                await self.client.async_check_thcontrol_status()
            except TermogeaApiError as err:
                # Do not fail the whole update cycle when status endpoint is flaky.
                _LOGGER.warning(
                    "Termogea status check failed, continuing with cached session: %s",
                    err,
                )

            reads = self._collect_reads()
            values = await self._async_read_all(reads)
            if reads and not values:
                # Nessuna lettura riuscita: il controller e' irraggiungibile.
                # Meglio marcare le entita' non disponibili che congelare
                # indefinitamente gli ultimi valori noti.
                raise UpdateFailed("No Termogea register could be read")

            self._update_observed_season(values)
            self._update_energy_values(values)
            self._update_outdoor_temperature(values)

            snapshots: dict[str, ZoneSnapshot] = {}
            for zone in self.zones:
                previous = self.data.get(zone.zone_id) if isinstance(self.data, dict) else None
                raw_values: dict[str, int | None] = (
                    dict(previous.raw_values) if previous is not None else {}
                )
                current_value = previous.current_temperature if previous is not None else None
                humidity_value = previous.current_humidity if previous is not None else None
                target_value = previous.target_temperature if previous is not None else None
                hvac_mode = previous.hvac_mode if previous is not None else None
                status_value = previous.status_value if previous is not None else None
                fan_speed_raw = previous.fan_speed_raw if previous is not None else None

                result = values.get((zone.zone_id, _FIELD_CURRENT_TEMPERATURE))
                if result is not None:
                    current_raw, current_value = result
                    raw_values["current_temperature"] = current_raw

                result = values.get((zone.zone_id, _FIELD_CURRENT_HUMIDITY))
                if result is not None:
                    humidity_raw, humidity_scaled = result
                    raw_values["current_humidity"] = humidity_raw
                    humidity_value = self._normalized_humidity(
                        zone, humidity_raw, humidity_scaled
                    )

                result = values.get((zone.zone_id, _FIELD_TARGET_TEMPERATURE))
                if result is not None:
                    target_raw, target_value = result
                    raw_values["target_temperature"] = target_raw

                result = values.get((zone.zone_id, _FIELD_HVAC_MODE))
                if result is not None and zone.hvac_mode is not None:
                    hvac_raw, _ = result
                    raw_values["hvac_mode"] = hvac_raw
                    if hvac_raw == zone.hvac_mode.off_value:
                        hvac_mode = "off"
                    elif hvac_raw == zone.hvac_mode.heat_value:
                        hvac_mode = "heat"

                result = values.get((zone.zone_id, _FIELD_ZONE_STATUS))
                if result is not None:
                    status_raw, _ = result
                    raw_values["zone_status"] = status_raw
                    status_value = status_raw

                result = values.get((zone.zone_id, _FIELD_FAN_SPEED))
                if result is not None:
                    fan_raw, _ = result
                    raw_values[_FIELD_FAN_SPEED] = fan_raw
                    # Grezzo e non scalato: 65535 significa "zona senza
                    # ventola", e con il divisore 10 diventerebbe 6553.5.
                    fan_speed_raw = fan_raw

                # Punto di rugiada per zona: calcolato solo quando temperatura e
                # umidita' sono valide. humidity_value e' gia' None quando il
                # raw era una sentinella o una lettura implausibile.
                dew_point = compute_dew_point(current_value, humidity_value)

                snapshots[zone.zone_id] = ZoneSnapshot(
                    current_temperature=current_value,
                    current_humidity=humidity_value,
                    target_temperature=target_value,
                    hvac_mode=hvac_mode,
                    status_value=status_value,
                    fan_speed_raw=fan_speed_raw,
                    raw_values=raw_values,
                    season=self.observed_season,
                    dew_point=dew_point,
                )

            self._riapplica_spinte(snapshots, sequenza_vista)

            if not snapshots and isinstance(self.data, dict):
                return self.data

            # Il rilevamento gira sempre, anche con un task gia' in corso: una
            # zona accesa proprio mentre si scrive sarebbe altrimenti persa, dato
            # che al ciclo seguente non sarebbe piu' una transizione off -> heat.
            self._da_rimettere_a_riposo |= self._zone_accese_a_impianto_spento(
                snapshots
            )
            # Le scritture vanno fuori dal ciclo di lettura: un errore li' non
            # deve far fallire l'aggiornamento, e il ciclo non deve aspettare i
            # ~2 secondi per zona che costa una scrittura sulla centralina.
            if self._da_rimettere_a_riposo and not self._rimessa_a_riposo_in_corso:
                self._rimessa_a_riposo_in_corso = True
                self.hass.async_create_task(self._async_rimetti_a_riposo())

            return snapshots
        except TermogeaApiError as err:
            raise UpdateFailed(str(err)) from err
