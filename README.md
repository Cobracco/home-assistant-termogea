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
- switch globale `Termogea Power` per accendere/spegnere tutto, con ripasso delle zone dopo la riaccensione (vedi sotto)
- a impianto spento le zone non si accendono: comandi rifiutati prima di scrivere, accensioni esterne rimesse a riposo (vedi sotto)
- supporto umidita zona (se registro disponibile)
- **velocita ventola dei fancoil** (`fan_mode`), con rientro automatico su `auto` dopo un'ora (vedi sotto)
- import legacy da YAML
- servizio `termogea.read_registers` per la diagnostica (vedi sotto)
- **contatori di energia elettrica** della centralina come sensori in kWh, pronti per la scheda energia (vedi sotto)
- **temperatura esterna** letta dalla sonda della centralina (vedi sotto)

### Trovare un registro che non e ancora mappato

`/api/command.php` della centralina risponde `401` senza sessione PHP, quindi dall'esterno non si
leggono registri: l'unica che ce l'ha e l'integrazione. Il servizio **`termogea.read_registers`**
espone quella capacita in sola lettura, e restituisce il risultato (`SupportsResponse.ONLY`):

- **senza argomenti** elenca la mappatura gia nota (zona, campo, `mod`/`reg`, scala): dice quali
  registri sono gia presi e intorno a quali conviene cercare;
- con **`mod`**, **`start`** e **`count`** (max 256) legge i valori grezzi di un intervallo.

Serve a scoprire su quale registro vive una grandezza che l'integrazione non mappa ancora: si
fotografa un intervallo, si cambia la grandezza dal pannello della centralina, si rifotografa e si
guarda cosa e cambiato. I valori sono **grezzi**, senza scala applicata: di un registro sconosciuto
la scala non si sa, e inventarne una nasconderebbe proprio il dato che si cerca.

Se un blocco fallisce (capita quando un registro dell'intervallo non esiste) il servizio ripiega
sulle letture singole, cosi una lacuna non nasconde i quindici registri che le stanno intorno. Il
servizio non scrive mai nessun registro.

### Il ripasso dopo la riaccensione

Riaccendendo `switch.termogea_power` l'integrazione riapplica subito la policy a tutte le zone, ma
la centralina, completando la propria sequenza di avvio, rimette gli OnOff di zona a riposo circa
dodici secondi dopo: le zone resterebbero ferme a impianto acceso, con i setpoint giusti e nessun
errore nel log.

Per questo dopo ogni riaccensione la policy viene **riapplicata altre due volte**, a 20 e 60 secondi
(`ZONE_REASSERT_DELAYS` in `switch.py`), quando la centralina si e' assestata. I ripassi si annullano
se l'impianto viene rispento, e non fanno nulla se nel frattempo e' tornato spento per altra via.

Se la tua centralina impiega piu' tempo ad avviarsi, i due ritardi vanno allungati: tienili distanti
fra loro almeno quanto dura un giro completo, circa due secondi per zona.

### Le zone non si accendono a impianto spento

Con `switch.termogea_power` spento, accendere una zona faceva scrivere davvero il registro OnOff: la
centralina cominciava a chiedere caldo a impianto spento, e ci restava finche' qualcuno non
richiamava la policy — che non gira a ogni ciclo di lettura, ma solo quando viene invocata.

Il blocco e' in due pezzi, perche' una zona si puo' accendere per due strade diverse:

- **dai comandi di Home Assistant** (card, `climate.set_hvac_mode`, `climate.turn_on`, comandi
  vocali): `async_set_hvac_mode` li rifiuta **prima** di scrivere, con un errore che spiega il
  motivo. Spegnere una zona resta sempre permesso, a impianto acceso come a impianto spento;
- **da fuori Home Assistant** (pannello della centralina, app del costruttore, altro client Modbus):
  il coordinator se ne accorge rileggendo i registri. Quando vede una zona passare da spenta ad
  accesa mentre l'impianto e' spento, la rimette a riposo e lo scrive nel log.

Il secondo pezzo e' un rimedio **best-effort**: guarda la transizione, non lo stato, e se la
scrittura fallisce non ritenta (ritentare vorrebbe dire riscrivere a ogni ciclo finche' la centralina
non obbedisce). Nel log resta un `warning` con la zona che e' rimasta accesa. Una zona gia' accesa
quando Home Assistant parte non viene toccata: non c'e' uno stato precedente con cui confrontarla.

### Porta aperta

Una zona puo' avere un **sensore porta** (opzioni dell'integrazione, scheda della zona, campo
"Sensore porta"; solo `binary_sensor` di tipo porta/finestra/apertura, `on` = aperta). Se la porta
resta aperta **almeno un minuto** la zona si spegne (`policy_reason: door_open`); quando si chiude,
torna subito a quello che decide il resto della policy, compreso un comando manuale ancora in corso.

- La zona viene solo spenta (registro OnOff) e il setpoint non viene toccato: resta quello che c'era
  quando la porta si e' aperta. Finche' la porta resta aperta presenza, fasce e comando manuale non
  scrivono niente; alla chiusura la policy riscrive setpoint e accensione. (La 0.2.16 portava il
  setpoint a 18 gradi; la 0.2.17 lo faceva seguire alla presenza, che lo spostava fra 20 e 21 con la
  porta aperta.)
- La porta aperta vince su presenza, fasce e comando manuale; non su "zona esclusa" e "impianto
  spento", che spengono gia' per conto loro e restano il motivo mostrato.
- Il minuto evita di comandare la centralina a ogni passaggio: nei dieci giorni prima del 09/12/2026
  la porta d'ingresso si era aperta 297 volte, 213 per meno di 30 secondi. Una porta che si richiude
  prima del minuto non provoca nessuna scrittura.
- `unavailable` e `unknown` contano come porta chiusa: un sensore che non risponde non lascia la
  stanza al freddo.
- A porta aperta da un minuto, riaccendere la zona a mano (`climate.set_hvac_mode`) e' rifiutato con
  un messaggio; spegnerla resta permesso.
- Le entita' `climate` espongono `door_sensor`, `door_open` (vale subito, prima del minuto: la card
  lo usa per il simbolo della porta) e `door_open_since`.
- Dopo un riavvio di Home Assistant a porta aperta il minuto riparte da capo; a porta chiusa, una
  zona rimasta spenta che la policy vuole accesa viene riaccesa all'avvio.

A casa: salone e pranzo usano `binary_sensor.porta_stato_reale` (il contatto porta dello Shelly
della serratura). I sensori BTHome di porte e finestre **non** vanno usati qui: quasi tutti non
trasmettono e mostrano lo stato ripristinato all'avvio, non una lettura.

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

### Fasce orarie

Sotto la griglia c'e' la scheda **Fasce orarie** della stagione scelta: un grafico della settimana
(un colore per modo, a righe dove non c'e' nessuna fascia) e l'elenco delle fasce, ognuna con nome,
giorni, ora di inizio e di fine e modo (Eco, Comfort, Notte, Assenza, Spento). Le fasce valgono per
tutte le zone che non hanno fasce proprie (quelle si gestiscono ancora dalle opzioni).

Regole, uguali nel grafico e nella policy (una prova le confronta minuto per minuto):

- la **fine e' esclusa**: con Giorno 07-23 e Notte 23-07, alle 23:00 in punto e' gia' notte;
- una fascia che **passa la mezzanotte** conta nel giorno in cui inizia: "venerdi' 23:00-07:00" va
  da venerdi' sera a sabato mattina;
- inizio uguale alla fine vuol dire **tutto il giorno**;
- dove due fasce si **sovrappongono** vale quella piu' in alto nell'elenco (una fascia nuova si aggiunge
  in cima); dove non ce n'e' nessuna vale il modo di ripiego (`auto_fallback_mode`, di solito Eco).

Il pannello segnala le fasce che non valgono mai perche' coperte da quelle sopra, le sovrapposizioni e
i buchi. Al salvataggio la policy si riapplica alle zone che cambiano fascia in quel momento, in
sottofondo: il pannello risponde subito e la centralina riceve i valori in circa un minuto (12 zone).

**Cosa fa ogni modo su una zona abitata** (una sua persona assegnata e' in casa; per una zona comune basta qualcuno in casa):

| Fascia | Zona senza presenza | Zona con il sensore di presenza attivo |
|---|---|---|
| Eco (o nessuna fascia) | Eco | Comfort |
| Comfort | Comfort | Comfort |
| **Notte** | **Notte** | **Notte** |
| Assenza | spenta (setpoint Assenza) | spenta (setpoint Assenza) |
| Spento | spenta | spenta |

Nella **Notte** il sensore di presenza non porta piu' la stanza in Comfort: di notte lo fa scattare chi
dorme. Fino alla 0.2.11 la Notte era solo un'etichetta (le zone abitate restavano in Eco e la presenza
le portava in Comfort, anche alle 3 di notte). Una temperatura forzata a mano vince sulle fasce Eco,
Comfort e Notte (non su Assenza e Spento, come prima); a casa vuota valgono le regole di conservazione di sempre.

Il **cambio di fascia** arriva sulla centralina all'ora giusta: ogni minuto l'integrazione confronta il
modo di ogni zona con quello del minuto prima e riapplica la policy solo alle zone cambiate. Prima il
passaggio arrivava solo al primo cambio di stato di una persona o di un sensore di presenza.

Il pannello usa quattro comandi websocket (`termogea/get_config`, `termogea/set_zone_setpoints`, `termogea/set_zone_options`, `termogea/set_schedule`), tutti riservati agli amministratori.

Dopo un aggiornamento il pannello nuovo compare anche nelle **app sul telefono** senza doverle chiudere:

- il file e' servito da `/termogea_panel/termogea-panel.js`, **fuori da `/static/`**: il service worker di
  Home Assistant tiene in cache per sempre tutto cio' che sta sotto `/static/`, `/frontend_latest/` e
  `/frontend_es5/`, ignorando il `?v=`. Fino alla 0.2.14 il pannello stava li' e i telefoni continuavano a
  eseguire la versione che avevano in cache;
- l'indirizzo ha un'etichetta (versione + impronta del contenuto) e il custom element ha un nome che contiene
  la stessa etichetta: l'app, che dopo il riavvio di Home Assistant si ricollega senza ricaricare la pagina,
  non puo' ridefinire un nome gia' usato, ma puo' definirne uno nuovo.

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

### Velocita ventola dei fancoil

Le zone servite da fancoil espongono sull'entita `climate` le quattro velocita della centralina: `auto`, `low`, `medium`, `high` (cioe automatico e le velocita 1, 2, 3). Le zone radianti non le espongono affatto.

**Il comando torna automatico da solo dopo un'ora.** Una velocita fissa e quasi sempre una scelta per il momento — c'e troppo rumore, o si vuole scaldare in fretta — e dimenticarla accesa significa tenere il fancoil al massimo per giorni. Allo scadere l'integrazione riscrive `auto` senza chiedere niente. Scegliere `auto` a mano annulla la scadenza.

La scadenza e persistente: e salvata come data e ora nella configurazione della zona, non come un conto alla rovescia in memoria, quindi un riavvio di Home Assistant nel frattempo non la perde e il timer riparte da solo. L'attributo `fan_override_until` dell'entita dice quando scade, ed e assente sulle zone senza ventola.

La durata e un'ora, la stessa dell'override di setpoint (`FAN_OVERRIDE_MINUTES` in `const.py`).

Se la scrittura di rientro fallisce — centralina irraggiungibile, sessione scaduta, centralina in riavvio — la scadenza **non** viene cancellata: si riprova dopo cinque minuti, fino a due volte, e solo allora si rinuncia con un warning. Cancellarla al primo errore vorrebbe dire perdere il rientro in silenzio e lasciare il fancoil alla velocita forzata a tempo indeterminato, perche nient'altro nell'integrazione riscrive la ventola: il ciclo di lettura la legge soltanto. Il momento piu probabile per un errore e anche il peggiore, cioe subito dopo un riavvio con la centralina che si sta ancora svegliando.

Un'eccezione da conoscere: il servizio `termogea.import_controller_config` (e l'import da YAML) **rimpiazzano in blocco** le zone con quelle rilette dalla centralina, e in quel passaggio `fan_override_until` si perde, come si perde l'override di setpoint. Il registro `fan_speed` si rimappa da solo al riavvio successivo, la scadenza no: se c'era una ventola forzata, resta forzata finche non la si rimette su `auto`.

**Come viene trovato il registro.** Questo registro non ha un nome nella configurazione della centralina, quindi non si puo' risolvere per nome come gli altri: si ricava dalla posizione, perche' ogni zona occupa dieci registri consecutivi su `mod 5` e la ventola sta a `+8` dall'inizio del blocco (`+7` dal registro OnOff). Dedurre un registro dalla posizione e un'inferenza, quindi all'avvio l'integrazione **legge prima** e mappa solo dove il valore letto e uno dei quattro ammessi (0, 10, 20, 30). Dove la centralina risponde `65535` la zona non ha la ventola, ed e la centralina stessa a dirlo. Dove risponde altro il registro resta non mappato e a log compare un warning.

Se su un impianto diverso il registro stesse altrove, i campi `fan_mod` / `fan_reg` della scheda di mapping tecnico permettono di correggerlo a mano: un registro impostato li non viene piu toccato dal sondaggio. **Svuotarli invece non e una scelta che dura** — riporta la zona allo stato "non mappata", che e esattamente quello su cui il sondaggio ripassa al riavvio. Per spostare il registro lo si imposta, non lo si cancella.

| velocita | valore grezzo |
|---|---|
| automatico | `0` |
| 1 | `10` |
| 2 | `20` |
| 3 | `30` |
| zona senza ventola | `65535` |

### Contatori di energia elettrica

Se sulla centralina e configurato un contatore di energia elettrica a impulsi (per esempio sulla
linea della pompa di calore), l'integrazione lo espone come sensore `device_class: energy`,
`state_class: total_increasing`, in **kWh**. Si aggiunge cosi com'e alla scheda energia, tra i
dispositivi singoli. L'entity_id porta davanti il nome del dispositivo centralina, per esempio
`sensor.termogea_192_168_0_52_termogea_contatore_di_energia_elettrica_1`; conviene rinominarlo
(nome ed entity_id) prima di metterlo nella scheda energia.

**Da dove arriva.** All'avvio si rilegge `telegea.tar` dalla centralina:

- `.info.json` descrive ogni contatore a impulsi con una voce `CounterK` (`type`, `divisor`,
  ingresso `pin_name`). Si tengono solo i contatori il cui tipo contiene "energia elettrica":
  gas, acqua o calore avrebbero unita diverse;
- il totale sta nel registro `Counter N` del **modulo 2**. Nel catalogo i contatori sono a 32 bit e
  occupano due indirizzi, quindi il K-esimo contatore e `Counter 2K-1` (il primo `Counter 1`, il
  secondo `Counter 3`, come li chiama anche `PVC_COUNTER2_REG_NAME`);
- **la scala viene da due numeri.** `pulsecountd` scrive nel registro impulsi / `COUNTERK_DIV`
  (sezione `[pulsecountd]` di `telegea.conf`): con `COUNTER1_DIV=0.01` ogni impulso vale 100
  grezzi. `divisor` di `.info.json` sono gli impulsi per kWh del contatore: con `10`, un impulso e
  0,1 kWh. Quindi kWh = grezzo × `COUNTERK_DIV` / `divisor`, sull'impianto di riferimento
  **grezzo / 1000**. Un contatore senza `divisor` o senza `COUNTERK_DIV` viene saltato con un
  warning: un totale fuori scala finirebbe dritto nella scheda energia;
- il nome e quello della centralina, o quello dato nella sua pagina dei contatori
  (`friendly_names.json`). Per chiamarlo "Pompa di calore" lo si rinomina in Home Assistant.

La lettura entra nello stesso batch dei registri di zona, quindi di solito non costa richieste
HTTP in piu. Il registro sale a impulsi (0,1 kWh sull'impianto di riferimento), circa uno al
minuto con la pompa di calore a regime: il dato va bene per i consumi orari e giornalieri, non per
ricavarne una potenza istantanea.

**Verifica della scala, 05/12/2026.** La prima versione usava il solo `divisor` (grezzo / 10) e
contava ogni impulso 10 kWh. Su 20 ore il consumo orario della casa misurato dalla batteria sonnen
segue 0,09 kWh per impulso (R² 0,82, carico di base ~1,2 kWh/h): un impulso e 0,1 kWh, e la pompa
fa circa il 73% dei consumi. Le alternative (0,01 o 1 kWh) darebbero il 7% o il 730%.

**Il registro si riavvolge a 16 bit**, nonostante il catalogo dica 32: il 04/12 e passato da
`65528` a `92`. A questa scala sono 65,5 kWh, circa un giorno d'inverno. Il sensore e
`total_increasing`, quindi Home Assistant tratta il calo come un nuovo ciclo: si perde al massimo
un impulso (0,1 kWh) per giro. Il valore mostrato dal sensore e percio un dente di sega fra 0 e
65,5 kWh; i consumi giusti sono quelli della scheda energia.

Una lettura fallita lascia l'ultimo totale noto. Se all'avvio l'archivio della centralina non si
legge, l'integrazione parte lo stesso,
senza sensori di energia e con un warning: tornano al riavvio successivo, con lo storico intatto.

### Temperatura esterna

Se la centralina ha una sonda esterna, l'integrazione la espone come sensore di temperatura
(`device_class: temperature`, `state_class: measurement`, in °C), sul dispositivo centralina.
E la stessa temperatura che la centralina usa per la termoregolazione.

**Come viene trovata**, dall'archivio `telegea.tar` letto all'avvio insieme ai contatori (un solo
download):

- in `telegea.conf` ogni zona dichiara in `THC_TOUTD_REG_NAME` il registro della temperatura
  esterna; si prende il nome piu frequente (conta anche `TFC_TEXT_REG_NAME` della curva
  climatica). Sull'impianto di riferimento e `Temperature 21`, cioe **mod 1 reg 21**, una sonda a
  filo della centralina;
- se `telegea.conf` non lo dice, si usa la sonda che `friendly_names.json` etichetta come
  "esterna" (`"header": "Sonda Esterna"`), da cui arriva comunque il nome mostrato
  nell'attributo `sonda`;
- il registro si cerca in `reg_list.txt` e, se manca, nel catalogo completo indicato da
  `MODBUS_REGISTER_LIST`.

**Sotto zero.** Il registro e con segno (S16), mentre la lettura generica dei registri e senza
segno: -2,5 °C arriverebbe come 65511, cioe 6551,1 °C. Per questa sonda il valore si ricalcola dal
grezzo col complemento a due, e regge anche il caso in cui `command.php` restituisca gia un numero
negativo. `65535` e il "--" della centralina (sonda assente o non letta) e rende il sensore non
disponibile; il prezzo e che -0,1 °C esatti risultano non disponibili per un ciclo.

### Comando stagione verso la centralina

Quando la stagione e impostata **manualmente** su `winter` o `summer`, l'integrazione **scrive** la stagione sulla centralina, su tutte le zone configurate.

In modalita `auto` la stagione non viene mai scritta: HA legge quella della centralina e vi si adatta. La scrittura e limitata all'override manuale proprio per questo — in `auto`, quando la stagione osservata non e ancora nota, la stagione attiva deriva dal mese di calendario, e scriverla significherebbe commutare l'impianto in base alla data invece che al suo stato reale.

Il comando e il registro per-zona `ZoneN season` (nel catalogo Modbus `mod 5`, `reg 6 + (N-1)*10`, accesso `RW`), con i valori raw presi dalla configurazione della centralina: `THC_SEASON_REG_VAL_WINTER` e `THC_SEASON_REG_VAL_SUMMER` (tipicamente `0` = inverno, `10` = estate).

Il registro globale `Season` (`mod 10`, `reg 99`) **non viene mai scritto**: il catalogo della centralina lo dichiara in sola lettura.

Dettagli di comportamento:

- la stagione viene scritta solo quando il valore desiderato e diverso da quello letto, per non sovraccaricare la centralina;
- se la lettura del registro fallisce, la scrittura viene saltata (fail-safe);
- la stagione viene scritta **prima** del setpoint, cosi la centralina interpreta il nuovo target nella stagione corretta;
- le zone senza raffrescamento ricevono comunque la commutazione, ma restano **spente** in estate (`OnOff off`), quindi non partono mai in freddo.

In modalita `auto` la stagione continua a essere letta dalla centralina e non viene forzata.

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
- centralina che accetta la connessione ma non risponde: il timeout HTTP diventa un errore dell'integrazione come ogni altro problema di raggiungibilita, invece di sfuggire a chi lo gestisce. Una lettura in batch andata in timeout ripiega sulle letture singole, un controllo di stato lento non butta via il ciclo, e un timeout all'avvio fa ritentare il setup (`ConfigEntryNotReady`) invece di farlo fallire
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
