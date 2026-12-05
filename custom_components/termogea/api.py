"""HTTP client for Termogea."""

from __future__ import annotations

import asyncio
import configparser
import io
import html
import json
import logging
import re
import tarfile
from collections import Counter
from collections.abc import Mapping
from http import HTTPStatus
from typing import Any
from urllib.parse import quote

from aiohttp import ClientError, ClientSession

from .const import (
    DEFAULT_DEWPOINT_MARGIN,
    MIN_VALID_HUMIDITY_PCT,
    ZONE_SEASON_VALUE_SUMMER,
    ZONE_SEASON_VALUE_WINTER,
)
from .models import (
    ControllerExtras,
    ControllerTemperature,
    EnergyCounter,
    GlobalConfig,
    RegisterDefinition,
    ScheduleRule,
    ZoneDefinition,
)

_LOGGER = logging.getLogger(__name__)

# Dimensione massima di un batch dev_cmd: tiene l'URL entro i limiti tipici
# dei web server embedded mantenendo comunque pochi round-trip per ciclo.
READ_BATCH_SIZE = 16


class TermogeaApiError(Exception):
    """Base API error."""


class TermogeaAuthError(TermogeaApiError):
    """Raised when authentication fails."""


def normalize_humidity_reading(
    raw: int | None, value: float | None
) -> float | None:
    """Normalizza una lettura di umidita' relativa di zona (%).

    - 0 e 65535 sono sentinelle di sonda assente/non valida.
    - Valori scalati fuori 0-100 con raw fino a 1000 sono interpretati come
      decimi (es. 552 -> 55.2%), per centraline con scale metadata mancante.
    - Sotto MIN_VALID_HUMIDITY_PCT la lettura e' implausibile per un ambiente
      indoor (tipicamente un registro mappato male che restituisce un flag
      0/1) e viene scartata per non avvelenare il calcolo del dew point.
    """
    if raw in (None, 0, 65535):
        return None
    if value is None:
        return None
    if not 0.0 < value <= 100.0:
        if 0 < raw <= 1000:
            value = round(float(raw) / 10.0, 1)
        else:
            return None
    if value < MIN_VALID_HUMIDITY_PCT:
        return None
    return value


WEEKDAY_MAP: Mapping[str, str] = {
    "monday": "mon",
    "tuesday": "tue",
    "wednesday": "wed",
    "thursday": "thu",
    "friday": "fri",
    "saturday": "sat",
    "sunday": "sun",
}


class TermogeaClient:
    """Client for the Termogea local web UI."""

    def __init__(
        self,
        session: ClientSession,
        host: str,
        username: str,
        password: str,
        timeout: int,
    ) -> None:
        self._session = session
        self._host = host.rstrip("/")
        self._username = username
        self._password = password
        self._timeout = timeout
        self._login_lock = asyncio.Lock()
        self._logged_in = False
        self._php_session_id: str | None = None

    @property
    def base_url(self) -> str:
        """Return the HTTP base URL."""
        if self._host.startswith("http://") or self._host.startswith("https://"):
            return self._host
        return f"http://{self._host}"

    async def async_force_relogin(self) -> None:
        """Forget the current login state."""
        self._logged_in = False
        self._php_session_id = None
        self._session.cookie_jar.clear()

    def _request_headers(self) -> dict[str, str] | None:
        if self._php_session_id:
            return {"Cookie": f"PHPSESSID={self._php_session_id}"}
        return None

    def _store_php_session(self, response) -> None:
        cookie = response.cookies.get("PHPSESSID")
        if cookie is not None and cookie.value:
            self._php_session_id = cookie.value

    @staticmethod
    def _strip_quotes(value: str | None) -> str:
        if value is None:
            return ""
        return value.strip().strip("'").strip('"').strip()

    @staticmethod
    def _safe_float(value: Any, default: float) -> float:
        try:
            return float(value)
        except (TypeError, ValueError):
            return default

    @staticmethod
    def _safe_int(value: Any) -> int | None:
        try:
            return int(str(value).strip())
        except (TypeError, ValueError, AttributeError):
            return None

    @staticmethod
    def _precision_from_divisor(divisor: float) -> int:
        if divisor <= 0:
            return 1
        precision = 0
        scaled = divisor
        while scaled >= 10 and abs(scaled - round(scaled)) < 1e-9 and int(round(scaled)) % 10 == 0:
            precision += 1
            scaled /= 10
        if precision == 0 and abs(divisor - 1.0) > 1e-9:
            precision = 1
        return precision

    @staticmethod
    def _mode_from_temp(temp: float, comfort: float, eco: float, away: float) -> str:
        if temp >= comfort - 0.1:
            return "comfort"
        if temp >= eco - 0.1:
            return "eco"
        if temp <= away + 0.1:
            return "away"
        return "night"

    @staticmethod
    def _first_non_empty_option(section: Mapping[str, Any], keys: tuple[str, ...]) -> str:
        for key in keys:
            value = TermogeaClient._strip_quotes(section.get(key))
            if value:
                return value
        return ""

    @staticmethod
    def _find_humidity_reg_name_in_section(section: Mapping[str, Any]) -> str:
        """Extract humidity register name from arbitrary config keys."""
        for key, value in section.items():
            upper_key = str(key).upper()
            if "REG_NAME" not in upper_key:
                continue
            if re.search(r"(HUM|UMID|RH|HNOW|UR)", upper_key):
                register_name = TermogeaClient._strip_quotes(str(value))
                if register_name:
                    return register_name
        return ""

    @staticmethod
    def _find_register_by_mod_reg(
        register_catalog: dict[str, tuple[RegisterDefinition, str]],
        mod: int,
        reg: int,
    ) -> RegisterDefinition | None:
        """Find a register definition by mod/reg pair."""
        for definition, _mode in register_catalog.values():
            if definition.mod == mod and definition.reg == reg:
                return definition
        return None

    @staticmethod
    def _find_humidity_register_by_section_mod_reg(
        section: Mapping[str, Any],
        register_catalog: dict[str, tuple[RegisterDefinition, str]],
    ) -> RegisterDefinition | None:
        """Try to resolve humidity register from mod/reg keys in config section."""
        humidity_tokens = ("HNOW", "RHNOW", "HUM", "UMID", "UR")
        mod_candidates: list[int] = []
        reg_candidates: list[int] = []

        for key, value in section.items():
            key_upper = str(key).upper()
            if not any(token in key_upper for token in humidity_tokens):
                continue
            if "REG_NAME" in key_upper or key_upper.endswith("_VAL_ON") or key_upper.endswith("_VAL_OFF"):
                continue
            parsed = TermogeaClient._safe_int(value)
            if parsed is None:
                continue
            if "MOD" in key_upper:
                mod_candidates.append(parsed)
            if "REG" in key_upper:
                reg_candidates.append(parsed)

        for mod in mod_candidates:
            for reg in reg_candidates:
                definition = TermogeaClient._find_register_by_mod_reg(register_catalog, mod, reg)
                if definition is not None:
                    return definition
        return None

    @staticmethod
    def _find_register_by_names(
        register_catalog: dict[str, tuple[RegisterDefinition, str]],
        names: list[str],
    ) -> RegisterDefinition | None:
        """Return first matching register definition by case-insensitive name."""
        found = TermogeaClient._find_register_entry_by_names(register_catalog, names)
        return None if found is None else found[0]

    @staticmethod
    def _normalize_register_name(value: str) -> str:
        return re.sub(r"[^a-z0-9]", "", value.lower())

    @staticmethod
    def _find_register_entry_by_names(
        register_catalog: dict[str, tuple[RegisterDefinition, str]],
        names: list[str],
    ) -> tuple[RegisterDefinition, str] | None:
        """Return first matching register tuple by case-insensitive/fuzzy name."""
        if not names:
            return None
        lowered_catalog = {
            name.lower(): (definition, mode) for name, (definition, mode) in register_catalog.items()
        }
        normalized_catalog = {
            TermogeaClient._normalize_register_name(name): (definition, mode)
            for name, (definition, mode) in register_catalog.items()
        }
        for candidate in names:
            if not candidate:
                continue
            clean_candidate = TermogeaClient._strip_quotes(str(candidate))
            found = lowered_catalog.get(clean_candidate.lower())
            if found is not None:
                return found
            normalized = TermogeaClient._normalize_register_name(clean_candidate)
            if normalized:
                found = normalized_catalog.get(normalized)
                if found is not None:
                    return found
        return None

    @staticmethod
    def _humidity_name_candidates_from_temperature_name(
        tnow_name: str,
        zone_index: int,
    ) -> list[str]:
        """Generate likely humidity register names from the temperature register name."""
        if not tnow_name:
            return []

        candidates: list[str] = []
        substitutions = (
            ("TNOW", "HNOW"),
            ("TNOW", "RHNOW"),
            ("TNOW", "HUM"),
            ("TNOW", "UMID"),
            ("TEMP", "HUM"),
            ("TEMP", "RH"),
        )
        for source, target in substitutions:
            if source in tnow_name.upper():
                candidate = re.sub(source, target, tnow_name, flags=re.IGNORECASE)
                if candidate and candidate not in candidates:
                    candidates.append(candidate)

        zone_suffixes = (
            f"HNOW_{zone_index}",
            f"RHNOW_{zone_index}",
            f"HUM_{zone_index}",
            f"UMID_{zone_index}",
            f"HNOW{zone_index}",
            f"RHNOW{zone_index}",
            f"HUM{zone_index}",
            f"UMID{zone_index}",
        )
        for suffix in zone_suffixes:
            if suffix not in candidates:
                candidates.append(suffix)
        return candidates

    @staticmethod
    def _temperature_name_candidates_from_zone_index(zone_index: int) -> list[str]:
        return [
            f"Zone{zone_index} temp",
            f"Zone {zone_index} temp",
            f"Zona{zone_index} temp",
            f"Zona {zone_index} temp",
            f"T zona {zone_index}",
            f"T zone {zone_index}",
        ]

    @staticmethod
    def _humidity_name_candidates_from_zone_index(zone_index: int) -> list[str]:
        return [
            f"Zone{zone_index} hum",
            f"Zone {zone_index} hum",
            f"Zona{zone_index} hum",
            f"Zona {zone_index} hum",
            f"Zone{zone_index} humidity",
            f"Zone {zone_index} humidity",
            f"UR zona {zone_index}",
            f"UR zone {zone_index}",
        ]

    @staticmethod
    def _guess_zone_humidity_register(
        register_catalog: dict[str, tuple[RegisterDefinition, str]],
        zone_index: int,
        zone_name: str = "",
    ) -> RegisterDefinition | None:
        """Best-effort lookup for zone humidity register when config key is missing."""
        best_score = -1
        best: RegisterDefinition | None = None
        zone_name_tokens = [
            token for token in re.split(r"[^a-z0-9]+", zone_name.lower()) if len(token) >= 3
        ]

        for name, (definition, mode) in register_catalog.items():
            lower = name.lower()
            humidity_score = 0
            if re.search(r"(humidity|humid|umid|hnow|rhnow)", lower):
                humidity_score += 5
            if re.search(r"\brh\b", lower):
                humidity_score += 4
            if re.search(r"\bur\b|\burh\b", lower):
                humidity_score += 2
            if humidity_score == 0:
                continue

            zone_score = 0
            if re.search(rf"(zone|zona)\s*0*{zone_index}\b", lower):
                zone_score = 4
            elif re.search(rf"\bz\s*0*{zone_index}\b", lower):
                zone_score = 3
            elif re.search(rf"[_\-\s]0*{zone_index}\b", lower):
                zone_score = 1

            if zone_name_tokens and any(token in lower for token in zone_name_tokens):
                zone_score += 2

            mode_score = 2 if "R" in mode else 0
            score = humidity_score + zone_score + mode_score
            if score > best_score:
                best_score = score
                best = definition

        return best if best_score >= 4 else None

    async def async_login(self) -> None:
        """Authenticate against the Termogea login form."""
        async with self._login_lock:
            if self._logged_in:
                return

            try:
                async with self._session.get(
                    f"{self.base_url}/",
                    headers=self._request_headers(),
                    timeout=self._timeout,
                ) as response:
                    self._store_php_session(response)
                    await response.read()

                async with self._session.post(
                    f"{self.base_url}/",
                    data={"username": self._username, "password": self._password},
                    headers=self._request_headers(),
                    allow_redirects=False,
                    timeout=self._timeout,
                ) as response:
                    self._store_php_session(response)
                    location = response.headers.get("Location", "")
                    body = await response.text()
            except ClientError as err:
                raise TermogeaApiError(f"Unable to reach Termogea host: {err}") from err
            except TimeoutError as err:
                # Il timeout totale di aiohttp solleva asyncio.TimeoutError (da
                # Python 3.11 la TimeoutError builtin), che NON discende da
                # ClientError. Senza questa riga uscirebbe come eccezione
                # estranea all'integrazione, e ogni chiamante che filtra
                # TermogeaApiError -- il coordinator, i servizi,
                # async_setup_entry -- se la lascerebbe sfuggire. Una centralina
                # che non risponde e' un problema di raggiungibilita' come gli
                # altri: si traduce qui, una volta sola, invece che a ogni
                # chiamata.
                #
                # Dopo ClientError e non prima: le eccezioni di aiohttp che sono
                # anche TimeoutError (ServerTimeoutError, dal timeout di
                # connessione) portano un messaggio proprio piu' preciso e
                # restano al ramo sopra. Qui arriva solo la TimeoutError nuda,
                # che non ha argomenti: il messaggio deve dire i secondi, o a
                # log resterebbe una riga senza causa.
                raise TermogeaApiError(
                    f"Termogea host did not answer within {self._timeout}s"
                ) from err

            if (
                response.status == HTTPStatus.FOUND
                and "/webgui/tsg/service_mode.php" in location
            ):
                self._logged_in = True
                return

            if "service_mode.php" in body:
                self._logged_in = True
                return

            raise TermogeaAuthError("Invalid Termogea credentials")

    async def _async_request(
        self,
        method: str,
        path: str,
        *,
        data: dict[str, Any] | None = None,
        allow_retry: bool = True,
    ) -> str:
        await self.async_login()

        try:
            async with self._session.request(
                method,
                f"{self.base_url}{path}",
                data=data,
                headers=self._request_headers(),
                timeout=self._timeout,
            ) as response:
                self._store_php_session(response)
                text = await response.text()
        except ClientError as err:
            raise TermogeaApiError(f"HTTP request failed for {path}: {err}") from err
        except TimeoutError as err:
            # Vedi async_login: il timeout totale di aiohttp non e' un
            # ClientError, e senza questa riga sfuggirebbe a ogni chiamante che
            # filtra TermogeaApiError. Sta dopo ClientError perche' le eccezioni
            # di aiohttp che sono anche TimeoutError hanno un messaggio proprio.
            raise TermogeaApiError(
                f"Termogea host did not answer within {self._timeout}s for {path}"
            ) from err

        if (
            response.status in {HTTPStatus.UNAUTHORIZED, HTTPStatus.FORBIDDEN}
            or "<h5 class=\"white-text" in text
        ):
            await self.async_force_relogin()
            if allow_retry:
                return await self._async_request(
                    method,
                    path,
                    data=data,
                    allow_retry=False,
                )
            raise TermogeaAuthError("Termogea session expired")

        if response.status >= HTTPStatus.BAD_REQUEST:
            raise TermogeaApiError(f"Unexpected status {response.status} for {path}")

        return text

    async def _async_request_bytes(
        self,
        method: str,
        path: str,
        *,
        data: dict[str, Any] | None = None,
        allow_retry: bool = True,
    ) -> bytes:
        await self.async_login()

        try:
            async with self._session.request(
                method,
                f"{self.base_url}{path}",
                data=data,
                headers=self._request_headers(),
                timeout=self._timeout,
            ) as response:
                self._store_php_session(response)
                payload = await response.read()
                text = payload.decode(errors="ignore")
        except ClientError as err:
            raise TermogeaApiError(f"HTTP request failed for {path}: {err}") from err
        except TimeoutError as err:
            # Vedi async_login: il timeout totale di aiohttp non e' un
            # ClientError, e senza questa riga sfuggirebbe a ogni chiamante che
            # filtra TermogeaApiError. Sta dopo ClientError perche' le eccezioni
            # di aiohttp che sono anche TimeoutError hanno un messaggio proprio.
            raise TermogeaApiError(
                f"Termogea host did not answer within {self._timeout}s for {path}"
            ) from err

        if (
            response.status in {HTTPStatus.UNAUTHORIZED, HTTPStatus.FORBIDDEN}
            or "<h5 class=\"white-text" in text
        ):
            await self.async_force_relogin()
            if allow_retry:
                return await self._async_request_bytes(
                    method,
                    path,
                    data=data,
                    allow_retry=False,
                )
            raise TermogeaAuthError("Termogea session expired")

        if response.status >= HTTPStatus.BAD_REQUEST:
            raise TermogeaApiError(f"Unexpected status {response.status} for {path}")

        return payload

    async def async_check_thcontrol_status(self) -> int:
        """Read thcontrol service status."""
        text = await self._async_request(
            "GET",
            "/webgui/api.php?cmd=check_status_service&service=thcontrol",
        )
        try:
            return int(text.strip())
        except ValueError as err:
            raise TermogeaApiError(
                f"Unable to parse thcontrol status: {text!r}"
            ) from err

    async def async_fetch_zone_names(self) -> dict[int, str]:
        """Read configured zone names from setup page tabs."""
        text = await self._async_request("GET", "/webgui/tsg/setup.php?lang=it")
        pattern = re.compile(
            r'<li[^>]*id="tab_zone(?P<idx>\d+)"[^>]*>.*?<a[^>]*>(?P<name>.*?)</a>',
            re.IGNORECASE | re.DOTALL,
        )
        names: dict[int, str] = {}
        for match in pattern.finditer(text):
            idx = int(match.group("idx"))
            raw_name = html.unescape(match.group("name"))
            clean_name = " ".join(raw_name.replace("\xa0", " ").split())
            if clean_name:
                names[idx] = clean_name
        return names

    @staticmethod
    def _normalize_controller_name(raw: str) -> str:
        clean = " ".join(html.unescape(raw).replace("\xa0", " ").split())
        if clean.lower().startswith("termogea"):
            return clean
        return f"Termogea {clean}"

    @classmethod
    def _extract_controller_name(cls, text: str) -> str | None:
        patterns = (
            r"(?i)\bImpianto\s*[A-Za-z0-9._\-]+\b",
            r"(?i)\bPlant\s*[A-Za-z0-9._\-]+\b",
            r'(?is)<title[^>]*>(?P<title>.*?)</title>',
        )
        for pattern in patterns:
            match = re.search(pattern, text)
            if not match:
                continue
            raw = match.group("title") if "title" in match.groupdict() else match.group(0)
            candidate = " ".join(html.unescape(raw).replace("\xa0", " ").split())
            if not candidate:
                continue
            if len(candidate) > 80:
                continue
            if candidate.startswith("/"):
                continue
            if re.fullmatch(r"[0-9.\-]+", candidate):
                continue
            if pattern.endswith("title>.*?)</title>") and not re.search(
                r"(?i)(termogea|impianto|plant|site)",
                candidate,
            ):
                continue
            return cls._normalize_controller_name(candidate)
        return None

    async def async_fetch_controller_name(self) -> str | None:
        """Best-effort fetch of the real plant/controller display name."""
        for path in (
            "/webgui/tsg/setup.php?lang=it",
            "/webgui/tsg/service_mode.php?lang=it",
            "/webgui/tsg/service_mode.php",
        ):
            try:
                text = await self._async_request("GET", path)
            except TermogeaApiError:
                continue
            name = self._extract_controller_name(text)
            if name:
                return name
        return None

    async def async_download_controller_file(self, remote_path: str) -> bytes:
        """Download one controller-side file through the web GUI endpoint."""
        encoded = quote(remote_path, safe="")
        return await self._async_request_bytes(
            "GET",
            f"/webgui/tcg/download.php?filename={encoded}",
        )

    @staticmethod
    def _load_ini(raw_text: str) -> configparser.ConfigParser:
        parser = configparser.ConfigParser(interpolation=None)
        parser.optionxform = str
        parser.read_string(raw_text)
        return parser

    @staticmethod
    def _parse_zone_capabilities(raw_text: str | None) -> dict[int, dict[str, bool]]:
        """Estrai capacita' per zona da .thermoregulation.json.

        Ritorna {zone_index: {"supports_cooling": bool,
        "supports_dehumidification": bool}}. Se il file manca o non e'
        parsabile ritorna un dizionario vuoto (retrocompat: le zone restano
        supports_cooling=True di default).
        """
        capabilities: dict[int, dict[str, bool]] = {}
        if not raw_text:
            return capabilities
        try:
            payload = json.loads(raw_text)
        except (TypeError, ValueError, json.JSONDecodeError):
            return capabilities
        if not isinstance(payload, dict):
            return capabilities

        for key, value in payload.items():
            if not isinstance(value, dict):
                continue
            match = re.search(r"(\d+)", str(key))
            if not match:
                continue
            zone_index = int(match.group(1))
            cooling_raw = str(value.get("raffrescamento", "")).strip().upper()
            dehum_raw = str(value.get("deumidificazione", "")).strip().upper()
            # Raffrescamento controllato se diverso da "NON CONTROLLATO".
            supports_cooling = bool(cooling_raw) and cooling_raw != "NON CONTROLLATO"
            # Deumidificazione se il descrittore contiene "DEUMIDIFICATORE".
            supports_dehumidification = "DEUMIDIFICATORE" in dehum_raw
            capabilities[zone_index] = {
                "supports_cooling": supports_cooling,
                "supports_dehumidification": supports_dehumidification,
            }
        return capabilities

    @staticmethod
    def _parse_reg_list(raw_text: str) -> dict[str, tuple[RegisterDefinition, str]]:
        catalog: dict[str, tuple[RegisterDefinition, str]] = {}
        lines = [line.strip() for line in raw_text.splitlines() if line.strip()]
        for line in lines[1:]:
            parts = line.split("\t")
            if len(parts) < 8:
                continue
            _, mod, reg, name, divisor, mode, *_ = parts
            name = name.strip()
            if not name:
                continue
            try:
                mod_int = int(mod)
                reg_int = int(reg)
            except ValueError:
                continue
            scale = TermogeaClient._safe_float(divisor, 1.0) or 1.0
            definition = RegisterDefinition(
                mod=mod_int,
                reg=reg_int,
                scale=scale,
                precision=TermogeaClient._precision_from_divisor(scale),
            )
            catalog[name] = (definition, mode.strip().upper())
        return catalog

    @staticmethod
    def _parse_energy_counters(
        info_raw: str | None,
        register_catalog: dict[str, tuple[RegisterDefinition, str]],
        friendly_raw: str | None = None,
        conf_raw: str | None = None,
    ) -> list[EnergyCounter]:
        """Estrai i contatori di energia elettrica a impulsi da .info.json.

        In .info.json la centralina descrive ogni contatore a impulsi con una
        voce "CounterK":

            "Counter1": {"type": "Contatore di energia elettrica 1",
                         "divisor": 10, "address": 12, "pin_name": "IO1", ...}

        Il totale sta nel registro "Counter N" del modulo 2. Nel catalogo i
        contatori sono a 32 bit e occupano due indirizzi, per cui il K-esimo
        e' "Counter 2K-1": il primo "Counter 1", il secondo "Counter 3" (cosi'
        lo chiama anche PVC_COUNTER2_REG_NAME in telegea.conf, e cosi' li
        legge control.php: counter_1, counter_3, counter_5). Sul campo e'
        verificato solo il primo.

        LA SCALA viene da due numeri, e nessuno dei due da solo basta:

        - pulsecountd scrive nel registro impulsi / COUNTERK_DIV (sezione
          [pulsecountd] di telegea.conf). Con COUNTER1_DIV=0.01 ogni impulso
          vale 100 grezzi: sull'impianto il registro sale a scatti di 100;
        - "divisor" di .info.json sono gli impulsi per kWh del contatore: con
          10, un impulso e' 0,1 kWh.

        Quindi kWh = grezzo * COUNTERK_DIV / divisor; sull'impianto grezzo
        / 1000. Verificato il 05/12/2026 su 20 ore: il consumo orario della
        casa (sonnen) segue 0,09 kWh per impulso (R2 0,82), e con questa
        scala la pompa fa il 73% dei consumi. La prima versione usava il solo
        divisor (grezzo / 10) e contava ogni impulso 10 kWh invece di 0,1.

        IL REGISTRO SI RIAVVOLGE A 16 BIT, nonostante il catalogo dica 32:
        il 04/12 e' passato da 65528 a 92. A questa scala sono 65,5 kWh, circa
        un giorno di inverno. Il sensore e' total_increasing e Home Assistant
        tratta il calo come un nuovo ciclo: si perde al massimo un impulso
        (0,1 kWh) per giro.

        Si tengono solo i contatori di energia elettrica: gas, acqua o calore
        avrebbero unita' diverse, e un sensore in kWh sbagliato finirebbe nella
        scheda energia. Senza divisore o senza COUNTERK_DIV il contatore si
        salta: meglio nessun sensore che un totale fuori scala.
        """
        counters: list[EnergyCounter] = []
        if not info_raw:
            return counters

        # Moltiplicatori di pulsecountd: COUNTERK_DIV per il K-esimo contatore.
        pulse_divs: dict[int, float] = {}
        parser = TermogeaClient._safe_load_ini(conf_raw)
        if parser is not None and parser.has_section("pulsecountd"):
            for key, value in parser["pulsecountd"].items():
                match = re.fullmatch(r"COUNTER(\d+)_DIV", key.strip(), re.IGNORECASE)
                if match is None:
                    continue
                pulse_div = TermogeaClient._safe_float(
                    TermogeaClient._strip_quotes(value), 0.0
                )
                if pulse_div > 0:
                    pulse_divs[int(match.group(1))] = pulse_div
        try:
            payload = json.loads(info_raw)
        except (TypeError, ValueError):
            return counters
        if not isinstance(payload, dict):
            return counters

        # Nome dato dall'utente nella pagina dei contatori, se c'e':
        # friendly_names.json -> "counters": [{"name": "counter_1", "header": ...}]
        headers: dict[str, str] = {}
        if friendly_raw:
            try:
                friendly = json.loads(friendly_raw)
            except (TypeError, ValueError):
                friendly = None
            if isinstance(friendly, dict) and isinstance(friendly.get("counters"), list):
                for item in friendly["counters"]:
                    if not isinstance(item, dict):
                        continue
                    key = str(item.get("name", "")).strip()
                    header = str(item.get("header", "")).strip()
                    if key and header:
                        headers[key] = header

        for key, value in payload.items():
            match = re.fullmatch(r"counter(\d+)", str(key).strip(), re.IGNORECASE)
            if match is None or not isinstance(value, dict):
                continue
            kind = str(value.get("type", "")).strip()
            if "ENERGIA ELETTRICA" not in kind.upper():
                continue
            index = int(match.group(1))
            if index < 1:
                continue
            divisor = TermogeaClient._safe_float(value.get("divisor"), 0.0)
            if divisor <= 0:
                _LOGGER.warning(
                    "Termogea: il contatore %s (%s) non dichiara un divisore valido "
                    "(%r), nessun sensore di energia per lui",
                    key,
                    kind,
                    value.get("divisor"),
                )
                continue

            pulse_div = pulse_divs.get(index)
            if pulse_div is None:
                _LOGGER.warning(
                    "Termogea: per il contatore %s (%s) manca COUNTER%s_DIV in "
                    "[pulsecountd], scala ignota: nessun sensore di energia",
                    key,
                    kind,
                    index,
                )
                continue
            # round: una divisione in virgola mobile puo' lasciare residui (7 / 0.07
            # fa 99.99999999999999) e _precision_from_divisor sbaglierebbe i
            # decimali. Con i valori dell'impianto, 10 / 0.01, e' gia' 1000.0.
            scale = round(divisor / pulse_div, 9)

            register_number = 2 * index - 1
            base = TermogeaClient._find_register_by_names(
                register_catalog, [f"Counter {register_number}"]
            )
            counter_id = f"counter_{register_number}"
            counters.append(
                EnergyCounter(
                    counter_id=counter_id,
                    name=headers.get(counter_id) or kind,
                    register=RegisterDefinition(
                        mod=base.mod if base is not None else 2,
                        reg=base.reg if base is not None else register_number,
                        scale=scale,
                        precision=TermogeaClient._precision_from_divisor(scale),
                    ),
                )
            )
        counters.sort(key=lambda counter: (counter.register.mod, counter.register.reg))
        return counters

    @staticmethod
    def _parse_reg_signedness(raw_text: str) -> dict[str, bool]:
        """Colonna "Signed" del catalogo registri: nome normalizzato -> con segno.

        _parse_reg_list non la conserva, e per le temperature delle zone non
        serve (dentro casa non si va sotto zero). Per la sonda esterna si'.
        """
        signedness: dict[str, bool] = {}
        for line in raw_text.splitlines()[1:]:
            parts = line.strip().split("\t")
            if len(parts) < 8:
                continue
            name = parts[3].strip()
            if name:
                signedness[TermogeaClient._normalize_register_name(name)] = (
                    parts[6].strip().upper() == "S"
                )
        return signedness

    @staticmethod
    def _safe_load_ini(raw_text: str | None) -> configparser.ConfigParser | None:
        if not raw_text:
            return None
        try:
            return TermogeaClient._load_ini(raw_text)
        except configparser.Error:
            return None

    @staticmethod
    def _outdoor_temperature_register_name(
        conf_raw: str | None,
        friendly_raw: str | None,
    ) -> tuple[str, str] | None:
        """Nome di catalogo della sonda esterna e nome da mostrare.

        La fonte principale e' telegea.conf: ogni zona dichiara in
        THC_TOUTD_REG_NAME il registro della temperatura esterna che usa la
        termoregolazione (sull'impianto di casa 'Temperature 21' in otto zone
        su dodici, vuoto nelle altre). Si prende il nome piu' frequente; conta
        anche TFC_TEXT_REG_NAME della curva climatica, se compilato.

        Ripiego: friendly_names.json, dove la pagina sonde della centralina
        etichetta lo stesso registro ("nameDB": "Temperature 21", "header":
        "Sonda Esterna"). Da li' arriva comunque il nome da mostrare.
        """
        sensors: list[dict[str, Any]] = []
        if friendly_raw:
            try:
                friendly = json.loads(friendly_raw)
            except (TypeError, ValueError):
                friendly = None
            if isinstance(friendly, dict) and isinstance(friendly.get("sensors"), list):
                sensors = [item for item in friendly["sensors"] if isinstance(item, dict)]

        votes: Counter[str] = Counter()
        parser = TermogeaClient._safe_load_ini(conf_raw)
        if parser is not None:
            for section_name in parser.sections():
                section = parser[section_name]
                if section_name.lower().startswith("thcontrol"):
                    value = TermogeaClient._strip_quotes(section.get("THC_TOUTD_REG_NAME"))
                elif section_name.lower() == "tflowcalc":
                    value = TermogeaClient._strip_quotes(section.get("TFC_TEXT_REG_NAME"))
                else:
                    continue
                if value:
                    votes[value] += 1

        register_name = votes.most_common(1)[0][0] if votes else ""
        if not register_name:
            for item in sensors:
                header = str(item.get("header", ""))
                name_db = str(item.get("nameDB", "")).strip()
                if name_db and "ESTERN" in header.upper():
                    register_name = name_db
                    break
        if not register_name:
            return None

        display_name = "Temperatura esterna"
        wanted = TermogeaClient._normalize_register_name(register_name)
        for item in sensors:
            name_db = str(item.get("nameDB", "")).strip()
            header = str(item.get("header", "")).strip()
            if header and TermogeaClient._normalize_register_name(name_db) == wanted:
                display_name = header
                break
        return register_name, display_name

    @staticmethod
    def _resolve_controller_temperature(
        sensor_id: str,
        register_name: str,
        display_name: str,
        reg_list_raws: list[str],
    ) -> ControllerTemperature | None:
        """Cerca il registro nei cataloghi, nell'ordine dato."""
        for raw_text in reg_list_raws:
            catalog = TermogeaClient._parse_reg_list(raw_text)
            found = TermogeaClient._find_register_entry_by_names(catalog, [register_name])
            if found is None:
                continue
            definition, _mode = found
            signedness = TermogeaClient._parse_reg_signedness(raw_text)
            return ControllerTemperature(
                sensor_id=sensor_id,
                name=display_name,
                register=RegisterDefinition(
                    mod=definition.mod,
                    reg=definition.reg,
                    scale=definition.scale,
                    precision=definition.precision,
                ),
                signed=signedness.get(
                    TermogeaClient._normalize_register_name(register_name), True
                ),
            )
        return None

    async def _async_read_controller_archive(
        self, *names: str
    ) -> dict[str, str | None]:
        """Scarica telegea.tar e restituisce i file richiesti (None se assenti)."""
        bundle_bytes = await self.async_download_controller_file(
            "/media/data/config/telegea.tar"
        )
        try:
            archive = tarfile.open(fileobj=io.BytesIO(bundle_bytes))
        except (tarfile.TarError, OSError) as err:
            raise TermogeaApiError(
                f"Invalid controller configuration archive: {err}"
            ) from err

        def _read_member(name: str) -> str | None:
            try:
                member = archive.extractfile(name)
            except KeyError:
                return None
            if member is None:
                return None
            return member.read().decode(errors="ignore")

        try:
            return {name: _read_member(name) for name in names}
        finally:
            archive.close()

    async def async_fetch_controller_extras(self) -> ControllerExtras:
        """Contatori di energia e sonda esterna, da un solo download dell'archivio."""
        files = await self._async_read_controller_archive(
            ".info.json", "reg_list.txt", "friendly_names.json", "telegea.conf"
        )
        reg_list_raw = files["reg_list.txt"]
        friendly_raw = files["friendly_names.json"]
        conf_raw = files["telegea.conf"]

        catalog = self._parse_reg_list(reg_list_raw) if reg_list_raw else {}
        counters = self._parse_energy_counters(
            files[".info.json"], catalog, friendly_raw, conf_raw
        )

        outdoor: ControllerTemperature | None = None
        choice = self._outdoor_temperature_register_name(conf_raw, friendly_raw)
        if choice is not None:
            register_name, display_name = choice
            raws = [reg_list_raw] if reg_list_raw else []
            outdoor = self._resolve_controller_temperature(
                "outdoor_temperature", register_name, display_name, raws
            )
            if outdoor is None:
                # Come in async_fetch_controller_bootstrap: reg_list.txt elenca
                # solo una parte dei registri, il catalogo completo sta nel
                # file indicato da MODBUS_REGISTER_LIST.
                parser = self._safe_load_ini(conf_raw)
                generic = (
                    parser["generic"]
                    if parser is not None and parser.has_section("generic")
                    else {}
                )
                mb_path = self._strip_quotes(generic.get("MODBUS_REGISTER_LIST", ""))
                if mb_path:
                    try:
                        mb_raw = (
                            await self.async_download_controller_file(mb_path)
                        ).decode(errors="ignore")
                    except TermogeaApiError:
                        mb_raw = None
                    if mb_raw:
                        outdoor = self._resolve_controller_temperature(
                            "outdoor_temperature", register_name, display_name, [mb_raw]
                        )
            if outdoor is None:
                _LOGGER.warning(
                    "Termogea: la sonda esterna e' %r ma il registro non e' nel "
                    "catalogo, nessun sensore di temperatura esterna",
                    register_name,
                )
        return ControllerExtras(energy_counters=counters, outdoor_temperature=outdoor)

    def _parse_schedule_rules(
        self,
        raw_text: str,
        comfort_temp: float,
        eco_temp: float,
        away_temp: float,
    ) -> list[ScheduleRule]:
        try:
            payload = json.loads(raw_text)
        except json.JSONDecodeError:
            return []

        daily = payload.get("daily_schedule")
        if not isinstance(daily, list):
            return []

        rules: list[ScheduleRule] = []
        rule_num = 1
        for day_info in daily:
            if not isinstance(day_info, dict):
                continue
            weekday_raw = str(day_info.get("weekday", "")).strip().lower()
            day = WEEKDAY_MAP.get(weekday_raw)
            if not day:
                continue
            periods = day_info.get("times_of_operation")
            if not isinstance(periods, list):
                continue
            for block in periods:
                if not isinstance(block, dict):
                    continue
                start = str(block.get("start", "")).strip()
                end = str(block.get("stop", "")).strip()
                if not start or not end:
                    continue
                if end == "24:00":
                    end = "23:59"
                temp = self._safe_float(block.get("temp"), comfort_temp)
                mode = self._mode_from_temp(temp, comfort_temp, eco_temp, away_temp)
                if start == end:
                    continue
                rules.append(
                    ScheduleRule(
                        rule_id=f"import_{day}_{rule_num}",
                        name=f"Import {day.upper()} {rule_num}",
                        days=[day],
                        start=start,
                        end=end,
                        mode=mode,
                    )
                )
                rule_num += 1
        return rules

    async def async_fetch_controller_bootstrap(
        self,
    ) -> tuple[GlobalConfig, list[ZoneDefinition]]:
        """Build initial HA runtime config from Termogea controller files."""
        bundle_bytes = await self.async_download_controller_file("/media/data/config/telegea.tar")
        try:
            archive = tarfile.open(fileobj=io.BytesIO(bundle_bytes))
        except (tarfile.TarError, OSError) as err:
            raise TermogeaApiError(f"Invalid controller configuration archive: {err}") from err

        def _read_member(name: str) -> str | None:
            member = archive.extractfile(name)
            if member is None:
                return None
            return member.read().decode(errors="ignore")

        zone_names_raw = _read_member("zone_names.json")
        reg_list_raw = _read_member("reg_list.txt")
        conf_raw = _read_member("telegea.conf")
        custom_raw = _read_member("telegea_thcontrol_custom.conf")
        # Capacita' per zona (raffrescamento/deumidificazione). File opzionale:
        # se assente si assume la retrocompat (supports_cooling=True).
        thermo_raw = _read_member(".thermoregulation.json")
        if thermo_raw is None:
            thermo_raw = _read_member("thermoregulation.json")
        archive.close()

        if reg_list_raw is None or conf_raw is None:
            raise TermogeaApiError("Controller archive missing mandatory files (reg_list.txt / telegea.conf)")

        parser = self._load_ini(conf_raw)
        custom_parser = self._load_ini(custom_raw) if custom_raw else configparser.ConfigParser(interpolation=None)
        custom_parser.optionxform = str

        generic_section = parser["generic"] if parser.has_section("generic") else {}
        mb_reg_list_raw: str | None = None
        mb_reg_list_path = self._strip_quotes(generic_section.get("MODBUS_REGISTER_LIST", ""))
        if mb_reg_list_path:
            try:
                mb_reg_list_raw = (
                    await self.async_download_controller_file(mb_reg_list_path)
                ).decode(errors="ignore")
            except TermogeaApiError:
                mb_reg_list_raw = None

        names_by_zone: dict[int, str] = {}
        if zone_names_raw:
            try:
                parsed_names = json.loads(zone_names_raw)
                for item in parsed_names.get("names", []):
                    zone_number = self._safe_int(item.get("zone"))
                    zone_name = str(item.get("name", "")).strip()
                    if zone_number and zone_name:
                        names_by_zone[zone_number] = zone_name
            except (TypeError, ValueError, json.JSONDecodeError):
                names_by_zone = {}

        register_catalog = self._parse_reg_list(reg_list_raw)
        if mb_reg_list_raw:
            mb_catalog = self._parse_reg_list(mb_reg_list_raw)
            for name, register in mb_catalog.items():
                register_catalog.setdefault(name, register)

        # Capacita' per zona da .thermoregulation.json: supports_cooling se il
        # raffrescamento e' controllato, supports_dehumidification se presente
        # un deumidificatore. Chiave zonaN -> dict di capacita'.
        zone_capabilities = self._parse_zone_capabilities(thermo_raw)

        base_global = parser["thcontrol"] if parser.has_section("thcontrol") else {}
        custom_global = custom_parser["thcontrol"] if custom_parser.has_section("thcontrol") else {}

        t_min = self._safe_float(
            custom_global.get("THC_T_MIN", base_global.get("THC_T_MIN", 16.0)),
            16.0,
        )
        t_max = self._safe_float(
            custom_global.get("THC_T_MAX", base_global.get("THC_T_MAX", 30.0)),
            30.0,
        )
        comfort = round((t_min + t_max) / 2, 1)
        eco = round((comfort + t_min) / 2, 1)
        away = round(t_min, 1)
        night = round((comfort + eco) / 2, 1)
        inactive = away

        zones: list[ZoneDefinition] = []
        for idx in range(1, 13):
            section_name = f"thcontrol_zone{idx}"
            if not parser.has_section(section_name):
                continue
            section = parser[section_name]
            custom_section = custom_parser[section_name] if custom_parser.has_section(section_name) else {}

            tnow_name = self._strip_quotes(section.get("THC_TNOW_REG_NAME", ""))
            disp_tnow_name = self._strip_quotes(section.get("THC_DISP_TNOW_REG_NAME", ""))
            tset_name = self._strip_quotes(section.get("THC_TSET_REG_NAME", ""))
            onoff_name = self._strip_quotes(section.get("THC_ONOFF_REG_NAME", ""))
            status_name = self._strip_quotes(section.get("THC_OUT_THERMOSTAT_REG_NAME", ""))
            humidity_enabled = str(
                section.get("THC_MOD_HUMIDISTAT_ENABLED", "false")
            ).strip().lower() in {"1", "true", "yes", "on"}
            hnow_name = self._first_non_empty_option(
                section,
                (
                    "THC_DISP_HNOW_REG_NAME",
                    "THC_HNOW_REG_NAME",
                    "THC_HUM_NOW_REG_NAME",
                    "THC_RHNOW_REG_NAME",
                    "THC_HUMIDITY_REG_NAME",
                ),
            )
            if not hnow_name:
                hnow_name = self._find_humidity_reg_name_in_section(section)

            # Registro stagione per-zona: nome + valori raw winter/summer.
            season_enabled = str(
                section.get("THC_MOD_SEASON_ENABLED", "false")
            ).strip().lower() in {"1", "true", "yes", "on"}
            season_name = self._strip_quotes(section.get("THC_SEASON_REG_NAME", ""))
            season_winter_val = self._safe_int(section.get("THC_SEASON_REG_VAL_WINTER"))
            season_summer_val = self._safe_int(section.get("THC_SEASON_REG_VAL_SUMMER"))
            # Registro setpoint umidita' per-zona.
            hset_name = self._strip_quotes(section.get("THC_HSET_REG_NAME", ""))

            # Prefer display temperature register when available: in several
            # controller configs THC_TNOW_REG_NAME points to MB Control raw
            # values (often scaled/mapped differently), while DISP register is
            # the per-zone canonical measured temperature.
            current_def = (
                self._find_register_by_names(register_catalog, [disp_tnow_name])
                if disp_tnow_name
                else None
            )
            if current_def is None and tnow_name:
                current_def = self._find_register_by_names(register_catalog, [tnow_name])
            if current_def is None:
                current_def = self._find_register_by_names(
                    register_catalog,
                    self._temperature_name_candidates_from_zone_index(idx),
                )
            humidity_def = None
            if humidity_enabled or hnow_name:
                humidity_def = (
                    self._find_register_by_names(register_catalog, [hnow_name]) if hnow_name else None
                )
                if humidity_def is None:
                    humidity_def = self._find_humidity_register_by_section_mod_reg(
                        section,
                        register_catalog,
                    )
                if humidity_def is None and tnow_name:
                    humidity_def = self._find_register_by_names(
                        register_catalog,
                        self._humidity_name_candidates_from_temperature_name(tnow_name, idx),
                    )
                if humidity_def is None and disp_tnow_name:
                    humidity_def = self._find_register_by_names(
                        register_catalog,
                        self._humidity_name_candidates_from_temperature_name(disp_tnow_name, idx),
                    )
                if humidity_def is None:
                    humidity_def = self._find_register_by_names(
                        register_catalog,
                        self._humidity_name_candidates_from_zone_index(idx),
                    )
                if humidity_def is None:
                    humidity_def = self._guess_zone_humidity_register(
                        register_catalog,
                        idx,
                        names_by_zone.get(idx, ""),
                    )
                if humidity_def is not None:
                    humidity_def = await self._async_validate_humidity_register(
                        humidity_def,
                        idx,
                    )
            target_tuple = (
                self._find_register_entry_by_names(register_catalog, [tset_name]) if tset_name else None
            )
            target_def = None
            if target_tuple is not None and "W" in target_tuple[1]:
                target_def = target_tuple[0]

            hvac_def = None
            hvac_tuple = (
                self._find_register_entry_by_names(register_catalog, [onoff_name]) if onoff_name else None
            )
            on_val = self._safe_int(section.get("THC_ONOFF_REG_VAL_ON"))
            off_val = self._safe_int(section.get("THC_ONOFF_REG_VAL_OFF"))
            if hvac_tuple is not None and on_val is not None and off_val is not None and "W" in hvac_tuple[1]:
                hvac_def = RegisterDefinition(
                    mod=hvac_tuple[0].mod,
                    reg=hvac_tuple[0].reg,
                    scale=hvac_tuple[0].scale,
                    precision=hvac_tuple[0].precision,
                    off_value=off_val,
                    heat_value=on_val,
                )
            if hvac_def is not None and hvac_def.scale > 1 and hvac_def.heat_value is not None:
                normalized_heat = int(round(hvac_def.heat_value / hvac_def.scale))
                if normalized_heat > 0:
                    hvac_def.heat_value = normalized_heat

            status_def = None
            status_tuple = (
                self._find_register_entry_by_names(register_catalog, [status_name])
                if status_name
                else None
            )
            if status_tuple is not None and "R" in status_tuple[1]:
                status_def = status_tuple[0]
            if status_def is None:
                status_def = self._find_register_by_names(
                    register_catalog,
                    [f"Zone{idx} StatusBits", f"Zona{idx} StatusBits"],
                )

            zone_comfort = self._safe_float(
                custom_section.get("THC_D_SETPOINT1", comfort),
                comfort,
            )
            zone_eco = self._safe_float(
                custom_section.get("THC_D_SETPOINT2", eco),
                eco,
            )
            zone_enabled = str(section.get("THC_ZONE_ENABLED", "true")).strip().lower() in {
                "1",
                "true",
                "yes",
                "on",
            }

            # Registro stagione per-zona: deve essere scrivibile e portare i
            # valori raw winter/summer. Se il nome non e' risolvibile o non e'
            # scrivibile, resta None (fail-safe: nessuna scrittura stagione).
            season_def = None
            season_tuple = (
                self._find_register_entry_by_names(register_catalog, [season_name])
                if season_enabled and season_name
                else None
            )
            if season_tuple is not None and "W" in season_tuple[1]:
                season_def = RegisterDefinition(
                    mod=season_tuple[0].mod,
                    reg=season_tuple[0].reg,
                    scale=season_tuple[0].scale,
                    precision=season_tuple[0].precision,
                    winter_value=(
                        season_winter_val
                        if season_winter_val is not None
                        else ZONE_SEASON_VALUE_WINTER
                    ),
                    summer_value=(
                        season_summer_val
                        if season_summer_val is not None
                        else ZONE_SEASON_VALUE_SUMMER
                    ),
                )

            # Registro setpoint umidita' per-zona (scrivibile).
            humidity_setpoint_def = None
            hset_tuple = (
                self._find_register_entry_by_names(register_catalog, [hset_name])
                if hset_name
                else None
            )
            if hset_tuple is not None and "W" in hset_tuple[1]:
                humidity_setpoint_def = hset_tuple[0]

            # Capacita' zona da .thermoregulation.json (default retrocompat:
            # cooling abilitato, deumidificazione disabilitata).
            zone_caps = zone_capabilities.get(idx, {})
            supports_cooling = bool(zone_caps.get("supports_cooling", True))
            supports_dehumidification = bool(
                zone_caps.get("supports_dehumidification", False)
            )

            # Setpoint estivi con semantica raffrescamento (freddo). I limiti
            # THC_M_TMINS/TMAXS della centralina sono limiti tecnici (es. 13-20)
            # non setpoint di comfort: usarli direttamente darebbe un comfort
            # irrealistico. Si adottano quindi i default freddo sensati e li si
            # clampa entro i limiti tecnici solo quando questi sono in un range
            # di comfort plausibile per il raffrescamento (>= 20 °C).
            s_comfort, s_eco, s_away, s_night, s_inactive = (
                25.0,
                27.0,
                29.0,
                26.0,
                30.0,
            )
            summer_t_min = self._safe_float(section.get("THC_M_TMINS"), 0.0)
            summer_t_max = self._safe_float(section.get("THC_M_TMAXS"), 0.0)
            if 20.0 <= summer_t_min < summer_t_max:
                # In estate il comfort e' piu' freddo (vicino al minimo) e la
                # zona a riposo (inactive) e' piu' calda (vicino al massimo).
                s_comfort = round(summer_t_min, 1)
                s_away = round(summer_t_max, 1)
                s_eco = round((summer_t_min + summer_t_max) / 2, 1)
                s_night = round((summer_t_min + s_eco) / 2, 1)
                s_inactive = round(summer_t_max, 1)

            zones.append(
                ZoneDefinition(
                    zone_id=f"zona_{idx}",
                    name=names_by_zone.get(idx, f"Zona {idx}"),
                    current_temperature=current_def,
                    current_humidity=humidity_def,
                    target_temperature=target_def,
                    hvac_mode=hvac_def,
                    status_register=status_def,
                    season_register=season_def,
                    humidity_setpoint=humidity_setpoint_def,
                    comfort_temp=zone_comfort,
                    eco_temp=zone_eco,
                    away_temp=away,
                    night_temp=night,
                    inactive_temp=inactive,
                    supports_cooling=supports_cooling,
                    supports_dehumidification=supports_dehumidification,
                    summer_comfort_temp=s_comfort,
                    summer_eco_temp=s_eco,
                    summer_away_temp=s_away,
                    summer_night_temp=s_night,
                    summer_inactive_temp=s_inactive,
                    enabled=zone_enabled,
                    custom_setpoints=False,
                )
            )

        rules_winter: list[ScheduleRule] = []
        rules_summer: list[ScheduleRule] = []
        if parser.has_section("thcontrol_zone1"):
            zone1 = parser["thcontrol_zone1"]
            win_path = self._strip_quotes(zone1.get("THC_TPRG_CONF_FILE_WIN", ""))
            sum_path = self._strip_quotes(zone1.get("THC_TPRG_CONF_FILE_SUM", ""))
            if win_path:
                try:
                    win_schedule = await self.async_download_controller_file(win_path)
                    rules_winter = self._parse_schedule_rules(
                        win_schedule.decode(errors="ignore"),
                        comfort_temp=comfort,
                        eco_temp=eco,
                        away_temp=away,
                    )
                except TermogeaApiError:
                    rules_winter = []
            if sum_path:
                try:
                    sum_schedule = await self.async_download_controller_file(sum_path)
                    rules_summer = self._parse_schedule_rules(
                        sum_schedule.decode(errors="ignore"),
                        comfort_temp=comfort,
                        eco_temp=eco,
                        away_temp=away,
                    )
                except TermogeaApiError:
                    rules_summer = []

        global_config = GlobalConfig(
            global_enabled=True,
            automations_enabled=True,
            allow_common_without_people=False,
            season_mode="auto",
            global_mode="auto",
            auto_fallback_mode="eco",
            comfort_temp=comfort,
            eco_temp=eco,
            away_temp=away,
            night_temp=night,
            inactive_temp=inactive,
            winter_comfort_temp=comfort,
            winter_eco_temp=eco,
            winter_away_temp=away,
            winter_night_temp=night,
            winter_inactive_temp=inactive,
            # Default estivi con semantica freddo: NON piu' copiati dagli
            # invernali (comfort = piu' freddo, inactive = piu' caldo).
            summer_comfort_temp=25.0,
            summer_eco_temp=27.0,
            summer_away_temp=29.0,
            summer_night_temp=26.0,
            summer_inactive_temp=30.0,
            dewpoint_protection_enabled=True,
            dewpoint_margin=DEFAULT_DEWPOINT_MARGIN,
            schedule_enabled=bool(rules_winter or rules_summer),
            schedule_rules=rules_winter or rules_summer,
            schedule_rules_winter=rules_winter,
            schedule_rules_summer=rules_summer,
        )
        return global_config, zones

    async def _async_validate_humidity_register(
        self,
        register: RegisterDefinition,
        zone_index: int,
    ) -> RegisterDefinition | None:
        """Scarta un registro umidita' che legge valori implausibili.

        La risoluzione per nome/euristica puo' agganciare un registro che non
        e' una RH (es. un flag 0/1 o il registro base della zona successiva):
        tenerlo avvelenerebbe il dew point e la protezione anticondensa.
        Sentinelle di sonda assente (0/65535) ed errori di lettura non
        invalidano il mapping.
        """
        try:
            raw, value = await self.async_read_register(register)
        except TermogeaApiError as err:
            _LOGGER.debug(
                "Zone %s: humidity register mod=%s reg=%s validation read failed: %s",
                zone_index,
                register.mod,
                register.reg,
                err,
            )
            return register
        if raw in (None, 0, 65535):
            return register
        if normalize_humidity_reading(raw, value) is None:
            _LOGGER.warning(
                "Zone %s: humidity register mod=%s reg=%s reads implausible "
                "value raw=%s, discarding humidity mapping",
                zone_index,
                register.mod,
                register.reg,
                raw,
            )
            return None
        return register

    async def async_read_register(
        self,
        register: RegisterDefinition,
    ) -> tuple[int | None, float | None]:
        """Read a Termogea register."""
        results = await self.async_read_registers([register])
        return results[0]

    async def async_read_registers(
        self,
        registers: list[RegisterDefinition],
    ) -> list[tuple[int | None, float | None]]:
        """Read multiple registers batching dev_cmd requests.

        L'endpoint command.php accetta nativamente una lista di richieste:
        un batch riduce il ciclo di aggiornamento da ~1 richiesta HTTP per
        registro a poche richieste totali. I risultati sono ritornati
        nell'ordine delle definizioni richieste.
        """
        results: list[tuple[int | None, float | None]] = []
        for start in range(0, len(registers), READ_BATCH_SIZE):
            chunk = registers[start : start + READ_BATCH_SIZE]
            payload = json.dumps(
                [{"mod": register.mod, "reg": register.reg} for register in chunk],
                separators=(",", ":"),
            )
            text = await self._async_request(
                "POST",
                f"/api/command.php?dev_cmd={payload}",
            )
            try:
                data = json.loads(text)
                items = data["result"]
            except (KeyError, TypeError, json.JSONDecodeError) as err:
                raise TermogeaApiError(
                    "Unable to parse register batch response "
                    f"({len(chunk)} registers from mod={chunk[0].mod} reg={chunk[0].reg})"
                ) from err
            if not isinstance(items, list) or len(items) != len(chunk):
                raise TermogeaApiError(
                    f"Register batch response mismatch: expected {len(chunk)} items, "
                    f"got {len(items) if isinstance(items, list) else type(items).__name__}"
                )
            for register, item in zip(chunk, items):
                if not isinstance(item, Mapping):
                    raise TermogeaApiError(
                        "Unable to parse register response for "
                        f"mod={register.mod} reg={register.reg}"
                    )
                # Se la risposta echeggia mod/reg, verifica l'allineamento
                # posizionale per non attribuire valori alla zona sbagliata.
                item_mod = self._safe_int(item.get("mod"))
                item_reg = self._safe_int(item.get("reg"))
                if (
                    item_mod is not None
                    and item_reg is not None
                    and (item_mod != register.mod or item_reg != register.reg)
                ):
                    raise TermogeaApiError(
                        "Register batch response out of order: expected "
                        f"mod={register.mod} reg={register.reg}, got mod={item_mod} reg={item_reg}"
                    )
                raw = item.get("val")
                if raw is None:
                    results.append((None, None))
                    continue
                try:
                    value = round(float(raw) / register.scale, register.precision)
                    results.append((int(raw), value))
                except (TypeError, ValueError) as err:
                    raise TermogeaApiError(
                        "Unable to parse register value for "
                        f"mod={register.mod} reg={register.reg}: {raw!r}"
                    ) from err
        return results

    async def async_write_register_value(
        self,
        register: RegisterDefinition,
        raw_value: int,
    ) -> None:
        """Write a raw register value."""
        payload = json.dumps(
            [{"mod": register.mod, "reg": register.reg, "val": int(raw_value)}],
            separators=(",", ":"),
        )
        await self._async_request("POST", f"/api/command.php?dev_cmd={payload}")

    async def async_write_scaled_register(
        self,
        register: RegisterDefinition,
        value: float,
    ) -> None:
        """Write a scaled register value."""
        raw_value = round(value * register.scale)
        await self.async_write_register_value(register, raw_value)
