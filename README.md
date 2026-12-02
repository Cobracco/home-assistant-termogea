# Home Assistant Termogea

Custom integration Home Assistant per controllare e configurare impianti **Termogea** con persistenza nativa, policy per presenza persone, sensori locali e schedulazione settimanale.

![Termogea Logo](logo.png)

## Repository

- GitHub owner: `Cobracco`
- Repository target: `home-assistant-termogea`
- Tipo: custom integration Home Assistant

## Funzionalita

- login locale verso il controller Termogea
- entita `climate` per zona
- configurazione persistente via UI Home Assistant
- bootstrap iniziale automatico da configurazione reale della centralina
- CRUD zone dalla UI dell'integrazione
- associazione persone e sensori di presenza per zona
- preset persistenti:
  - comfort
  - eco
  - away
  - night
  - inactive/off
- fasce orarie settimanali persistenti
- configurazioni stagionali separate (estate/inverno) per setpoint globali e fasce orarie
- **raffrescamento estivo**: modalita `climate` heat/cool dinamica per zona in base alla stagione
- direzione della domanda invertita in estate (la zona chiede freddo quando la temperatura supera il setpoint)
- zone senza raffrescamento (radianti non controllati) messe automaticamente a riposo in estate
- **protezione anticondensa**: setpoint mantenuto sopra il punto di rugiada (dew point) calcolato da temperatura e umidita di zona
- sensore `dew point` per zona
- sensori di policy per debug e dashboard
- switch globale `Termogea Power` per accendere/spegnere tutto
- supporto umidita zona (se registro disponibile)
- import legacy da YAML

## Installazione manuale

1. Copia `custom_components/termogea` dentro la directory `custom_components` della tua configurazione Home Assistant.
2. Riavvia Home Assistant.
3. Vai in **Settings > Devices & Services > Add Integration**.
4. Cerca `Termogea`.

## Installazione via HACS

Il repository e strutturato come custom integration standalone con un solo dominio.

1. Apri HACS.
2. Vai su **Integrations**.
3. Aggiungi il repository personalizzato `https://github.com/Cobracco/home-assistant-termogea`.
4. Seleziona categoria `Integration`.
5. Installa `Termogea`.

## Pannello di configurazione

L'integrazione registra un **pannello grafico** nella barra laterale di Home Assistant (voce `Termogea`, riservata agli amministratori).

Il pannello mostra tutte le zone in una griglia: se ne scelgono **una o piu'** con un clic e se ne modificano i setpoint (comfort, eco, assenza, notte, riposo) **in blocco**, scegliendo la stagione da un selettore in alto.

Punti importanti del comportamento:

- **si scrive solo quello che si modifica**: i campi lasciati intatti restano invariati in ogni zona. Quando le zone scelte hanno valori diversi, il campo mostra "Valori diversi" ed elenca sotto il valore di ciascuna zona;
- i valori mostrati sono quelli **davvero in uso**: per una zona che segue i valori globali si mostrano i globali, non i campi memorizzati nella zona (che possono essere residui dell'importazione iniziale);
- modificare un setpoint rende la zona **personalizzata**. Per non cambiare di colpo anche i setpoint non toccati, al momento del passaggio vengono fotografati nella zona i valori globali in uso di entrambe le stagioni;
- in estate le **zone senza raffrescamento** non sono selezionabili e il riepilogo le elenca come escluse;
- prima di scrivere viene mostrata un'**anteprima** con l'elenco puntuale dei cambiamenti;
- se il salvataggio riesce ma la centralina non risponde, il pannello lo dice invece di dichiarare il successo.

Il pannello usa tre comandi websocket (`termogea/get_config`, `termogea/set_zone_setpoints`, `termogea/set_zone_options`), tutti riservati agli amministratori.

Restano nel flusso delle opzioni la connessione alla centralina, l'import e il mapping tecnico dei registri.

## Configurazione

La configurazione primaria avviene dalla UI dell'integrazione:

- connessione controller
- parametri globali
- **gestione stagione** (cambio rapido tra `auto`, `inverno`, `estate`)
- fasce orarie
- zone
- persone assegnate
- sensori presenza
- preset zona
- mapping tecnico registri

### Gestione stagione

Dalla voce **"Gestione stagione"** nel menu principale delle opzioni e possibile impostare la modalita stagionale senza modificare gli altri parametri globali:

| Valore | Comportamento |
|--------|---------------|
| `auto` | Legge la stagione reale dalla centralina (registri di zona affidabili); fallback al mese corrente se non disponibile |
| `winter` | Forza la modalita inverno indipendentemente dalla centralina |
| `summer` | Forza la modalita estate indipendentemente dalla centralina |

La stagione attiva e visibile tramite il sensore `sensor.termogea_active_season`.

### Raffrescamento estivo

Quando la stagione attiva e `summer`, l'integrazione adatta automaticamente la logica di controllo:

- le entita `climate` espongono la modalita `cool` (invece di `heat`) con la relativa `hvac_action`;
- la **direzione della domanda e invertita**: la zona chiede condizionamento quando la temperatura supera il setpoint (in inverno: quando scende sotto);
- i **setpoint estivi** hanno semantica di raffrescamento (comfort = piu fresco, riposo = piu alto) e sono separati da quelli invernali;
- le **zone senza raffrescamento** (radianti non controllati, `supports_cooling = false`) vengono messe a riposo (OnOff off) e allineate al setpoint estivo neutro, senza mai ricevere un comando di freddo;
- e attiva la **protezione anticondensa**: il setpoint effettivo non scende mai sotto il punto di rugiada (dew point, formula di Magnus) piu un margine configurabile, per evitare condensa sui pannelli radianti. Il dew point per zona e esposto come sensore dedicato.

La commutazione stagione dell'impianto resta gestita dalla centralina Termogea: l'integrazione **legge** la stagione e vi si adatta, senza forzarla via Modbus.

## Import legacy

Se hai un file `termogea_zones.yaml`, puoi importarlo:

- dalla UI di configurazione dell'integrazione
- oppure con il servizio `termogea.import_legacy_yaml`
- oppure forzare import completo da controller con `termogea.import_controller_config`

## Dashboard UI stile app

Nel repository e inclusa una dashboard Lovelace in stile Termogea:

- file: `dashboards/termogea_ui_style.yaml`
- docs: `dashboards/README.md`

Prerequisiti HACS frontend:

- `button-card`
- `auto-entities`

## Scheda Lovelace Termogea (repo separata)

La card Lovelace e stata separata dal backend integrazione.

Repository frontend HACS:

- `https://github.com/Cobracco/home-assistant-termogea-card`
- categoria HACS: `Dashboard`
- tipo card: `custom:termogea-zone-grid-card`

Esempio configurazione minima:

```yaml
type: custom:termogea-zone-grid-card
title: Zone Termogea
```

Con lista entita esplicita:

```yaml
type: custom:termogea-zone-grid-card
title: Zone Termogea
entities:
  - climate.termogea_zona_1_climate
  - climate.termogea_zona_2_climate
```

## Problemi Risolti

Risolti nelle ultime iterazioni:

- letture umidita implausibili (es. RH=1% da registro mappato male) scartate: niente piu dew point assurdi (-33 °C) che disattivavano di fatto la protezione anticondensa
- validazione live del registro umidita durante l'import da controller: un registro che legge valori implausibili viene scartato invece di avvelenare il mapping
- ciclo di aggiornamento in batch: tutte le letture registro di un ciclo in poche richieste `dev_cmd` multiple invece di ~1 richiesta HTTP per registro (elimina i warning "Update of climate.X is taking over 10 seconds")
- controller irraggiungibile a integrazione avviata: le entita diventano `unavailable` invece di congelare per sempre gli ultimi valori noti
- raffrescamento estivo con modalita `climate` cool/heat dinamica, direzione domanda invertita e protezione anticondensa (dew point)
- stagione letta dai registri di zona affidabili in modalita `auto` (evita lo sfarfallio del registro globale non stabile)
- allineamento del setpoint alla stagione anche per le zone a riposo (elimina i target invernali residui in estate)
- errore `AttributeError: property 'config_entry' ... has no setter` nel flow opzioni
- migrazione connessione per evitare `KeyError: 'host'` in setup entry
- fallback host quando entry corrotta puntava al titolo (es. `pierini`) invece dell'IP
- avvio integrazione anche senza `termogea_zones.yaml` (YAML legacy ora opzionale)
- bootstrap iniziale da controller Termogea (`telegea.tar`) con import zone/soglie/schedule base
- nomi zona sincronizzati dal controller (no default `Termogea_zona_X_device` quando disponibili)
- salvataggio form policy zona separato dalla form mapping tecnico
- esposizione umidita corrente su climate e sensore dedicato per zona (quando mappata)

## Sviluppo

- validation workflow: `hassfest`
- issue templates GitHub inclusi
- `CODEOWNERS`, `CONTRIBUTING.md`, `SECURITY.md`, `SUPPORT.md` inclusi
- branding assets HACS/GitHub:
  - `icon.png`
  - `logo.png`

## Supporto

- Issues: [GitHub Issues](https://github.com/Cobracco/home-assistant-termogea/issues)
- Security: [SECURITY.md](SECURITY.md)
- Contributing: [CONTRIBUTING.md](CONTRIBUTING.md)
