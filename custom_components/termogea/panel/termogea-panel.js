/**
 * Pannello di configurazione Termogea.
 *
 * Pagina intera nella barra laterale di Home Assistant: griglia delle zone,
 * selezione multipla, modifica dei setpoint su piu' zone insieme.
 *
 * Scelte di fondo:
 * - solo HTML e CSS normali, nessun componente interno di Home Assistant
 *   (ha-form, ha-selector...): sono API non garantite e in migrazione.
 * - il DOM NON viene ricostruito mentre si digita: la card Lovelace riscrive
 *   innerHTML a ogni aggiornamento, e in un editor questo cancellerebbe il
 *   testo sotto le dita. Qui il render completo avviene solo quando cambiano
 *   i dati, la stagione o la selezione.
 * - "campo vuoto" significa "non toccare": e' cio' che rende sensata la
 *   modifica di zone che hanno valori diversi fra loro.
 */

const SETPOINTS = [
  { key: "comfort", label: "Comfort", icon: "☀" },
  { key: "eco", label: "Eco", icon: "🌙" },
  { key: "away", label: "Assenza", icon: "🚪" },
  { key: "night", label: "Notte", icon: "🛏" },
  { key: "inactive", label: "Riposo", icon: "⏸" },
];

const SEASONS = {
  winter: { label: "Inverno", icon: "❄", accent: "#f15a24", accent2: "#f4a000" },
  summer: { label: "Estate", icon: "☀", accent: "#2b7fc0", accent2: "#5bb8e8" },
};

// Modi che una fascia oraria può avere. "setpoint" è la chiave della
// temperatura da mostrare accanto al nome (Spento non ne ha).
const MODES = [
  { key: "eco", label: "Eco", icon: "🌙", color: "#43a047", setpoint: "eco" },
  { key: "comfort", label: "Comfort", icon: "☀", color: "#fb8c00", setpoint: "comfort" },
  { key: "night", label: "Notte", icon: "🛏", color: "#3949ab", setpoint: "night" },
  // In Assenza la policy spegne le zone (scrive il setpoint Assenza ma con la
  // zona spenta): mostrare "18°" farebbe pensare a una stanza tenuta a 18.
  { key: "away", label: "Assenza (zone spente)", icon: "🚪", color: "#8d6e63", setpoint: null },
  { key: "off", label: "Spento", icon: "⏻", color: "#607d8b", setpoint: null },
];

const DAYS = [
  { key: "mon", short: "Lu", long: "lunedì" },
  { key: "tue", short: "Ma", long: "martedì" },
  { key: "wed", short: "Me", long: "mercoledì" },
  { key: "thu", short: "Gi", long: "giovedì" },
  { key: "fri", short: "Ve", long: "venerdì" },
  { key: "sat", short: "Sa", long: "sabato" },
  { key: "sun", short: "Do", long: "domenica" },
];

const MINUTES_PER_DAY = 1440;

/** "07:30" -> 450; null se l'ora non è valida. */
function toMinutes(value) {
  const m = /^([01]\d|2[0-3]):([0-5]\d)$/.exec(String(value || ""));
  return m ? Number(m[1]) * 60 + Number(m[2]) : null;
}

/** 450 -> "07:30"; 1440 -> "24:00". */
function fromMinutes(value) {
  const h = Math.floor(value / 60);
  const m = value % 60;
  return `${String(h).padStart(2, "0")}:${String(m).padStart(2, "0")}`;
}

/**
 * Stessa regola di policy.schedule_rule_matches, lato Python: fine esclusa,
 * una fascia che passa la mezzanotte appartiene al giorno in cui inizia,
 * inizio uguale alla fine vuol dire tutto il giorno. Se le due versioni
 * divergono, il grafico mostra una settimana diversa da quella applicata.
 */
function ruleMatches(compiled, dayIndex, minute) {
  if (!compiled) return false;
  const { start, end, days } = compiled;
  const today = days[dayIndex];
  if (start === end) return today;
  if (start < end) return today && minute >= start && minute < end;
  if (minute >= start) return today;
  return minute < end && days[(dayIndex + 6) % 7];
}

/** Prepara una fascia per ruleMatches: orari in minuti, giorni per indice. */
function compileRule(rule) {
  const start = toMinutes(rule.start);
  const end = toMinutes(rule.end);
  if (start === null || end === null) return null;
  const set = new Set(rule.days || []);
  return { start, end, days: DAYS.map((d) => set.has(d.key)) };
}

const STYLES = `
  :host {
    display: block;
    min-height: 100vh;
    background: var(--primary-background-color, #f5f5f5);
    color: var(--primary-text-color, #212121);
    font-family: var(--paper-font-body1_-_font-family, Roboto, sans-serif);
    --tg-accent: #f15a24;
    --tg-accent-soft: rgba(241, 90, 36, 0.12);
    --tg-card: var(--card-background-color, #fff);
    --tg-border: var(--divider-color, rgba(0, 0, 0, 0.12));
    --tg-muted: var(--secondary-text-color, #727272);
  }
  :host([data-season="summer"]) {
    --tg-accent: #2b7fc0;
    --tg-accent-soft: rgba(43, 127, 192, 0.12);
  }

  header.top {
    display: flex;
    align-items: center;
    gap: 16px;
    height: 56px;
    padding: 0 16px;
    background: var(--app-header-background-color, var(--tg-accent));
    color: var(--app-header-text-color, #fff);
    position: sticky;
    top: 0;
    z-index: 4;
  }
  header.top h1 { font-size: 20px; font-weight: 400; margin: 0; flex: 1; }
  .menu-btn {
    display: none; background: none; border: 0; color: inherit;
    font-size: 24px; cursor: pointer; padding: 4px 8px; line-height: 1;
  }
  :host([data-narrow]) .menu-btn { display: block; }

  .wrap { padding: 16px; padding-bottom: 120px; max-width: 1100px; margin: 0 auto; }

  .seasonbar { display: flex; gap: 8px; margin-bottom: 16px; flex-wrap: wrap; align-items: center; }
  .seg { display: inline-flex; border: 1px solid var(--tg-border); border-radius: 999px; overflow: hidden; background: var(--tg-card); }
  .seg button {
    border: 0; background: none; color: var(--primary-text-color, #212121);
    padding: 8px 18px; cursor: pointer; font-size: 14px; display: flex; align-items: center; gap: 6px;
  }
  .seg button[aria-pressed="true"] { background: var(--tg-accent); color: #fff; }
  .spacer { flex: 1; }
  .linkbtn {
    background: none; border: 1px solid var(--tg-border); border-radius: 8px;
    padding: 7px 12px; cursor: pointer; font-size: 13px; color: var(--primary-text-color, #212121);
  }
  .linkbtn:hover { border-color: var(--tg-accent); color: var(--tg-accent); }

  .grid {
    display: grid; gap: 12px; margin-bottom: 20px;
    grid-template-columns: repeat(auto-fill, minmax(190px, 1fr));
  }
  .zone {
    background: var(--tg-card); border: 2px solid var(--tg-border);
    border-radius: 14px; padding: 12px 14px; cursor: pointer; position: relative;
    transition: border-color .15s, box-shadow .15s, transform .08s;
    user-select: none;
  }
  .zone:active { transform: scale(0.985); }
  .zone[aria-pressed="true"] { border-color: var(--tg-accent); box-shadow: 0 0 0 3px var(--tg-accent-soft); }
  .zone.off { opacity: .55; }
  .zone.unavailable { cursor: not-allowed; opacity: .45; }
  .zone .nm { font-weight: 600; font-size: 15px; margin-bottom: 2px; display: flex; align-items: center; gap: 6px; }
  .zone .tag { font-size: 11px; color: var(--tg-muted); margin-bottom: 8px; min-height: 14px; }
  .zone .sp { display: flex; flex-wrap: wrap; gap: 4px 10px; font-size: 12px; color: var(--tg-muted); }
  .zone .sp b { color: var(--primary-text-color, #212121); font-weight: 600; }
  .zone .check {
    position: absolute; top: 10px; right: 10px; width: 20px; height: 20px;
    border-radius: 50%; border: 2px solid var(--tg-border); display: grid; place-items: center;
    font-size: 12px; color: transparent;
  }
  .zone[aria-pressed="true"] .check { background: var(--tg-accent); border-color: var(--tg-accent); color: #fff; }

  .panel { background: var(--tg-card); border: 1px solid var(--tg-border); border-radius: 14px; padding: 16px; }
  .panel h2 { margin: 0 0 4px; font-size: 16px; font-weight: 600; }
  .panel .hint { margin: 0 0 16px; font-size: 13px; color: var(--tg-muted); }
  .fields { display: grid; gap: 14px; grid-template-columns: repeat(auto-fill, minmax(190px, 1fr)); }
  .field label { display: block; font-size: 12px; color: var(--tg-muted); margin-bottom: 5px; }
  .field input {
    width: 100%; box-sizing: border-box; padding: 10px 12px; font-size: 15px;
    border: 1px solid var(--tg-border); border-radius: 10px;
    background: var(--primary-background-color, #fafafa); color: inherit;
  }
  .field input:focus { outline: none; border-color: var(--tg-accent); box-shadow: 0 0 0 3px var(--tg-accent-soft); }
  .field input.mixed::placeholder { color: var(--tg-accent); font-style: italic; opacity: 1; }
  .field .cur { font-size: 11px; color: var(--tg-muted); margin-top: 4px; min-height: 13px; }

  .empty { text-align: center; padding: 40px 16px; color: var(--tg-muted); }

  .savebar {
    position: fixed; left: 0; right: 0; bottom: 0; z-index: 5;
    background: var(--tg-card); border-top: 1px solid var(--tg-border);
    padding: 12px 16px calc(12px + env(safe-area-inset-bottom, 0px));
    display: flex; align-items: center; gap: 12px; flex-wrap: wrap;
    box-shadow: 0 -2px 12px rgba(0,0,0,.08);
  }
  .savebar .msg { flex: 1; font-size: 14px; min-width: 160px; }
  .btn { border: 0; border-radius: 10px; padding: 11px 20px; font-size: 14px; cursor: pointer; font-weight: 500; }
  .btn.primary { background: var(--tg-accent); color: #fff; }
  .btn.primary[disabled] { opacity: .4; cursor: not-allowed; }
  .btn.ghost { background: none; border: 1px solid var(--tg-border); color: inherit; }

  .overlay {
    position: fixed; inset: 0; background: rgba(0,0,0,.45); z-index: 10;
    display: grid; place-items: center; padding: 16px;
  }
  .dialog {
    background: var(--tg-card); border-radius: 16px; padding: 20px;
    max-width: 520px; width: 100%; max-height: 80vh; overflow: auto;
  }
  .dialog h3 { margin: 0 0 12px; font-size: 17px; }
  .dialog ul { margin: 0 0 16px; padding-left: 18px; font-size: 14px; line-height: 1.6; }
  .dialog .warn { color: var(--tg-accent); font-size: 13px; margin-bottom: 12px; }
  .dialog .actions { display: flex; gap: 10px; justify-content: flex-end; }

  .toast {
    position: fixed; bottom: 90px; left: 50%; transform: translateX(-50%);
    background: #323232; color: #fff; padding: 12px 20px; border-radius: 10px;
    font-size: 14px; z-index: 20; max-width: 90vw;
  }
  .toast.err { background: #b3261e; }

  .panel + .panel { margin-top: 20px; }
  .sched-head { display: flex; align-items: baseline; gap: 12px; flex-wrap: wrap; margin-bottom: 4px; }
  .sched-head h2 { flex: 1; }
  .now { font-size: 13px; color: var(--tg-muted); }
  .now b { color: var(--primary-text-color, #212121); }

  .week { margin: 6px 0 4px; }
  .week .row { display: grid; grid-template-columns: 26px 1fr; align-items: center; gap: 8px; margin-bottom: 5px; }
  .week .dl { font-size: 12px; color: var(--tg-muted); text-align: right; }
  .week .dl.today { color: var(--tg-accent); font-weight: 600; }
  .bar { position: relative; height: 20px; border-radius: 6px; overflow: hidden; background: var(--tg-border); }
  .seg-t { position: absolute; top: 0; bottom: 0; }
  .seg-t.gap { opacity: .35; background-image: repeating-linear-gradient(45deg, rgba(255,255,255,.55) 0 4px, transparent 4px 8px); }
  .nowline { position: absolute; top: -2px; bottom: -2px; width: 2px; background: var(--primary-text-color, #212121); }
  .axis { display: grid; grid-template-columns: 26px 1fr; gap: 8px; font-size: 11px; color: var(--tg-muted); }
  .axis .ticks { position: relative; height: 14px; }
  .axis .ticks span { position: absolute; transform: translateX(-50%); }
  .axis .ticks span:first-child { transform: none; }
  .axis .ticks span:last-child { transform: translateX(-100%); }
  .legend { display: flex; flex-wrap: wrap; gap: 6px 14px; font-size: 12px; color: var(--tg-muted); margin: 8px 0 14px; }
  .legend i { display: inline-block; width: 10px; height: 10px; border-radius: 3px; margin-right: 5px; vertical-align: -1px; }

  .notes { margin: 0 0 14px; padding: 0; list-style: none; font-size: 13px; }
  .notes li { padding: 6px 10px; border-radius: 8px; margin-bottom: 6px; background: var(--tg-accent-soft); }
  .notes li.err { background: rgba(179, 38, 30, .12); color: #b3261e; }
  .notes li.info { background: var(--secondary-background-color, rgba(0,0,0,.04)); color: var(--tg-muted); }

  .rules { display: grid; grid-template-columns: minmax(0, 1fr); gap: 10px; margin-bottom: 14px; }
  .rule { border: 1px solid var(--tg-border); border-radius: 12px; padding: 10px 12px; display: grid; grid-template-columns: minmax(0, 1fr); gap: 10px; min-width: 0; }
  .rule-top { display: flex; align-items: center; gap: 8px; }
  .swatch { width: 12px; height: 12px; border-radius: 4px; flex: none; }
  .rule input, .rule select {
    box-sizing: border-box; padding: 8px 10px; font-size: 14px;
    border: 1px solid var(--tg-border); border-radius: 8px;
    background: var(--primary-background-color, #fafafa); color: inherit; font-family: inherit;
  }
  .rule input:focus, .rule select:focus { outline: none; border-color: var(--tg-accent); box-shadow: 0 0 0 3px var(--tg-accent-soft); }
  .rule .r-name { flex: 1; min-width: 0; font-weight: 600; }
  .icon {
    border: 1px solid var(--tg-border); background: none; color: inherit; border-radius: 8px;
    width: 34px; height: 34px; cursor: pointer; font-size: 15px; flex: none;
  }
  .icon:hover:not([disabled]) { border-color: var(--tg-accent); color: var(--tg-accent); }
  .icon[disabled] { opacity: .3; cursor: default; }
  .days { display: flex; gap: 4px; flex-wrap: wrap; }
  .day {
    border: 1px solid var(--tg-border); background: none; color: inherit; border-radius: 999px;
    min-width: 38px; padding: 6px 8px; cursor: pointer; font-size: 13px;
  }
  .day[aria-pressed="true"] { background: var(--tg-accent); border-color: var(--tg-accent); color: #fff; }
  .rule-fields { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1fr) minmax(0, 1.4fr); gap: 10px; }
  .rule-fields label { display: grid; gap: 4px; font-size: 12px; color: var(--tg-muted); min-width: 0; }
  /* Senza min-width 0 gli input orari tengono la loro larghezza naturale e
     su un telefono spingono la scheda oltre il bordo dello schermo. */
  .rule-fields input, .rule-fields select { width: 100%; min-width: 0; }
  .sched-actions { display: flex; gap: 10px; flex-wrap: wrap; align-items: center; }
  .sched-actions .msg { flex: 1; font-size: 13px; color: var(--tg-muted); min-width: 160px; }

  @media (max-width: 600px) {
    .rule-fields { grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); }
    .rule-fields label:last-child { grid-column: 1 / -1; }
  }

  @media (max-width: 600px) {
    .wrap { padding: 12px; padding-bottom: 150px; }
    .grid { grid-template-columns: repeat(auto-fill, minmax(150px, 1fr)); gap: 10px; }
    .fields { grid-template-columns: 1fr 1fr; }
  }
`;

class TermogeaConfigPanel extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._hass = null;
    this._narrow = false;
    this._data = null;
    this._error = null;
    this._season = "winter";
    this._selected = new Set();
    this._draft = {};
    this._saving = false;
    this._loaded = false;
    // Fasce orarie in modifica, per stagione: assente = nessuna modifica.
    this._sched = {};
    this._schedSaving = false;
  }

  set hass(hass) {
    this._hass = hass;
    if (hass && !this._loaded) {
      this._loaded = true;
      this._loadConfig();
    }
  }
  get hass() {
    return this._hass;
  }

  set narrow(value) {
    this._narrow = Boolean(value);
    if (this._narrow) this.setAttribute("data-narrow", "");
    else this.removeAttribute("data-narrow");
  }
  set route(_value) {}
  set panel(_value) {}

  connectedCallback() {
    this.setAttribute("data-season", this._season);
    if (!this.shadowRoot.firstChild) this._render();
  }

  async _loadConfig(options = {}) {
    try {
      this._data = await this._hass.callWS({ type: "termogea/get_config" });
      this._error = null;
      this._sched = {};
      // Dopo il salvataggio delle fasce la scelta delle zone resta com'era:
      // non c'entra niente con le fasce.
      if (!options.keepSelection) {
        this._selected = new Set();
        this._draft = {};
      }
    } catch (err) {
      this._error = (err && (err.message || err.code)) || "Errore sconosciuto";
      this._data = null;
    }
    this._render();
  }

  /** Zone che si possono modificare nella stagione corrente. */
  _editableZones() {
    if (!this._data) return [];
    return this._data.zones.filter(
      (z) => z.mapping_complete && (this._season === "winter" || z.supports_cooling)
    );
  }

  _selectedZones() {
    if (!this._data) return [];
    return this._data.zones.filter((z) => this._selected.has(z.zone_id));
  }

  /**
   * Valore comune di un setpoint fra le zone scelte, oppure null se differiscono.
   * E' il cuore della gestione dei "valori diversi".
   */
  _commonValue(key) {
    const zones = this._selectedZones();
    if (!zones.length) return null;
    const first = zones[0][this._season][key];
    return zones.every((z) => z[this._season][key] === first) ? first : null;
  }

  _pendingCount() {
    return Object.keys(this._draft).filter((k) => this._draft[k] !== "").length;
  }

  // ---------------------------------------------------------------- render

  _render() {
    const root = this.shadowRoot;
    root.innerHTML = `<style>${STYLES}</style>${this._template()}`;
    this._wire();
  }

  _template() {
    if (this._error) {
      return `${this._header()}<div class="wrap"><div class="panel"><h2>Impossibile leggere la configurazione</h2>
        <p class="hint">${this._esc(this._error)}</p>
        <button class="btn ghost" id="retry">Riprova</button></div></div>`;
    }
    if (!this._data) {
      return `${this._header()}<div class="wrap"><div class="empty">Caricamento…</div></div>`;
    }
    return `${this._header()}<div class="wrap">
      ${this._seasonBar()}
      ${this._zoneGrid()}
      ${this._editor()}
      ${this._scheduleSection()}
    </div>${this._saveBar()}`;
  }

  _header() {
    return `<header class="top">
      <button class="menu-btn" id="menu" title="Menu">☰</button>
      <h1>Termogea</h1>
      <button class="linkbtn" id="reload" style="color:inherit;border-color:rgba(255,255,255,.4)">Ricarica</button>
    </header>`;
  }

  _seasonBar() {
    const editable = this._editableZones();
    return `<div class="seasonbar">
      <div class="seg">
        ${Object.entries(SEASONS)
          .map(
            ([key, s]) =>
              `<button data-season="${key}" aria-pressed="${this._season === key}">${s.icon} ${s.label}</button>`
          )
          .join("")}
      </div>
      <button class="linkbtn" id="selall">Seleziona tutte (${editable.length})</button>
      <button class="linkbtn" id="selnone">Nessuna</button>
      <span class="spacer"></span>
      <span class="hint" style="font-size:13px;color:var(--tg-muted)">${
        this._season === "summer"
          ? "In estate si impostano solo le zone che raffrescano"
          : "Stagione impostata: " + this._esc(this._data.global.season_mode)
      }</span>
    </div>`;
  }

  _zoneGrid() {
    const cards = this._data.zones
      .map((z) => {
        const usable =
          z.mapping_complete && (this._season === "winter" || z.supports_cooling);
        const sel = this._selected.has(z.zone_id);
        const sp = z[this._season];
        let tag = "";
        if (!z.mapping_complete) tag = "Mapping incompleto";
        else if (this._season === "summer" && !z.supports_cooling)
          tag = "Solo riscaldamento";
        else if (!z.enabled) tag = "Zona disattivata";
        else if (z.custom_setpoints) tag = "Personalizzata";
        else tag = "Segue i valori globali";

        return `<div class="zone ${usable ? "" : "unavailable"} ${z.enabled ? "" : "off"}"
            role="button" tabindex="${usable ? 0 : -1}" aria-pressed="${sel}"
            data-zone="${this._esc(z.zone_id)}" ${usable ? "" : "aria-disabled=true"}>
          <div class="check">✓</div>
          <div class="nm">${this._esc(z.name)}</div>
          <div class="tag">${tag}</div>
          <div class="sp">
            ${SETPOINTS.slice(0, 3)
              .map(
                (s) =>
                  `<span>${s.label} <b>${this._fmt(sp[s.key])}</b></span>`
              )
              .join("")}
          </div>
        </div>`;
      })
      .join("");
    return `<div class="grid">${cards}</div>`;
  }

  _editor() {
    const zones = this._selectedZones();
    if (!zones.length) {
      return `<div class="panel"><div class="empty">
        Scegli una o più zone dalla griglia per modificarne le temperature.
      </div></div>`;
    }
    const names = zones.map((z) => z.name).join(", ");
    const fields = SETPOINTS.map((s) => {
      const common = this._commonValue(s.key);
      const mixed = common === null;
      const draft = this._draft[s.key];
      const value = draft !== undefined ? draft : mixed ? "" : this._fmtNum(common);
      const detail = mixed
        ? zones
            .map((z) => `${z.name} ${this._fmt(z[this._season][s.key])}`)
            .join(" · ")
        : "Uguale su tutte le zone scelte";
      return `<div class="field">
        <label for="f-${s.key}">${s.icon} ${s.label}</label>
        <input id="f-${s.key}" data-key="${s.key}" type="number" inputmode="decimal"
          step="0.5" min="${this._data.limits.min_setpoint}" max="${this._data.limits.max_setpoint}"
          class="${mixed ? "mixed" : ""}" value="${value}"
          placeholder="${mixed ? "Valori diversi" : ""}">
        <div class="cur">${this._esc(detail)}</div>
      </div>`;
    }).join("");

    return `<div class="panel">
      <h2>${zones.length === 1 ? "1 zona scelta" : zones.length + " zone scelte"} · ${SEASONS[this._season].label}</h2>
      <p class="hint">${this._esc(names)}<br>
        Si scrive solo quello che modifichi: i campi lasciati come sono restano invariati in ogni zona.</p>
      <div class="fields">${fields}</div>
    </div>`;
  }

  _saveBar() {
    const n = this._pendingCount();
    const zones = this._selected.size;
    const msg = n
      ? `${n} ${n === 1 ? "valore" : "valori"} da applicare a ${zones} ${zones === 1 ? "zona" : "zone"}`
      : "Temperature: nessuna modifica";
    return `<div class="savebar">
      <span class="msg" id="barmsg">${msg}</span>
      <button class="btn ghost" id="cancel">Annulla</button>
      <button class="btn primary" id="save" ${n && !this._saving ? "" : "disabled"}>
        ${this._saving ? "Salvataggio…" : "Salva"}</button>
    </div>`;
  }

  // ------------------------------------------------------------- eventi

  _wire() {
    const r = this.shadowRoot;
    const on = (sel, ev, fn) => {
      const el = r.getElementById(sel);
      if (el) el.addEventListener(ev, fn);
    };

    on("menu", "click", () =>
      this.dispatchEvent(
        new CustomEvent("hass-toggle-menu", { bubbles: true, composed: true })
      )
    );
    on("reload", "click", () => this._loadConfig());
    on("retry", "click", () => this._loadConfig());
    on("selall", "click", () => {
      this._editableZones().forEach((z) => this._selected.add(z.zone_id));
      this._draft = {};
      this._render();
    });
    on("selnone", "click", () => {
      this._selected.clear();
      this._draft = {};
      this._render();
    });
    on("cancel", "click", () => {
      this._draft = {};
      this._render();
    });
    on("save", "click", () => this._confirmSave());

    r.querySelectorAll(".seg button").forEach((b) =>
      b.addEventListener("click", () => {
        this._season = b.dataset.season;
        this.setAttribute("data-season", this._season);
        // Le zone non modificabili nella nuova stagione escono dalla scelta.
        const ok = new Set(this._editableZones().map((z) => z.zone_id));
        this._selected = new Set([...this._selected].filter((id) => ok.has(id)));
        this._draft = {};
        this._render();
      })
    );

    r.querySelectorAll(".zone").forEach((card) => {
      if (card.getAttribute("aria-disabled") === "true") return;
      const toggle = () => {
        const id = card.dataset.zone;
        if (this._selected.has(id)) this._selected.delete(id);
        else this._selected.add(id);
        this._draft = {};
        this._render();
      };
      card.addEventListener("click", toggle);
      card.addEventListener("keydown", (e) => {
        if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          toggle();
        }
      });
    });

    // Gli input NON provocano un render: aggiornano lo stato e il solo testo
    // della barra, altrimenti il campo perderebbe il fuoco a ogni tasto.
    r.querySelectorAll(".fields input").forEach((input) => {
      input.addEventListener("input", () => {
        this._draft[input.dataset.key] = input.value;
        this._updateBar();
      });
    });

    this._wireSchedule();
  }

  _updateBar() {
    const r = this.shadowRoot;
    const msg = r.getElementById("barmsg");
    const save = r.getElementById("save");
    const n = this._pendingCount();
    const zones = this._selected.size;
    if (msg)
      msg.textContent = n
        ? `${n} ${n === 1 ? "valore" : "valori"} da applicare a ${zones} ${zones === 1 ? "zona" : "zone"}`
        : "Temperature: nessuna modifica";
    if (save) save.disabled = !n || this._saving;
  }

  // ----------------------------------------------------------- salvataggio

  _payload(dryRun) {
    const payload = {
      type: "termogea/set_zone_setpoints",
      entry_id: this._data.entry_id,
      zone_ids: [...this._selected],
      season: this._season,
      dry_run: dryRun,
    };
    for (const s of SETPOINTS) {
      const raw = this._draft[s.key];
      if (raw === undefined || raw === "") continue;
      const num = Number(raw);
      if (!Number.isFinite(num)) continue;
      payload[s.key] = num;
    }
    return payload;
  }

  async _confirmSave() {
    // Si congela qui il payload che verrà scritto: se fra la conferma e il
    // salvataggio qualcosa cambiasse (un campo modificato con il dialogo
    // aperto), si scriverebbero valori diversi da quelli approvati.
    const payload = this._payload(false);
    let preview;
    try {
      preview = await this._hass.callWS({ ...payload, dry_run: true });
    } catch (err) {
      this._toast((err && (err.message || err.code)) || "Anteprima fallita", true);
      return;
    }
    if (!preview.changed) {
      this._toast("I valori inseriti sono già quelli attuali: niente da salvare");
      return;
    }
    this._showDialog(preview, payload);
  }

  _showDialog(preview, payload) {
    const r = this.shadowRoot;
    const old = r.querySelector(".overlay");
    if (old) old.remove();

    const lines = preview.diff
      .map((d) => {
        const ch = Object.entries(d.changes)
          .map(([k, v]) => {
            const label = (SETPOINTS.find((s) => s.key === k) || {}).label || k;
            return `${label} ${this._fmt(v.from)} → ${this._fmt(v.to)}`;
          })
          .join(", ");
        return `<li><b>${this._esc(d.name)}</b>: ${this._esc(ch)}${
          d.becomes_custom ? " <i>(passa a personalizzata)</i>" : ""
        }</li>`;
      })
      .join("");

    const skipped = preview.skipped && preview.skipped.length
      ? `<div class="warn">${preview.skipped.length} ${
          preview.skipped.length === 1 ? "zona esclusa" : "zone escluse"
        }: non raffrescano, quindi l'estate non le riguarda.</div>`
      : "";

    const wrap = document.createElement("div");
    wrap.className = "overlay";
    wrap.innerHTML = `<div class="dialog" role="dialog" aria-modal="true">
      <h3>Confermi queste modifiche?</h3>
      ${skipped}
      <ul>${lines}</ul>
      <div class="actions">
        <button class="btn ghost" id="dlg-no">Annulla</button>
        <button class="btn primary" id="dlg-yes">Applica</button>
      </div>
    </div>`;
    r.appendChild(wrap);

    // Mentre il dialogo è aperto il resto della pagina non deve essere
    // raggiungibile: senza questo si può cambiare un campo con Tab e poi
    // confermare qualcosa di diverso da quanto mostrato.
    const content = r.querySelector(".wrap");
    const bar = r.querySelector(".savebar");
    if (content) content.inert = true;
    if (bar) bar.inert = true;
    const close = () => {
      if (content) content.inert = false;
      if (bar) bar.inert = false;
      document.removeEventListener("keydown", onKey, true);
      wrap.remove();
    };
    const onKey = (e) => {
      if (e.key === "Escape") {
        e.stopPropagation();
        close();
      }
    };
    document.addEventListener("keydown", onKey, true);

    wrap.querySelector("#dlg-no").addEventListener("click", close);
    wrap.querySelector("#dlg-yes").addEventListener("click", async () => {
      close();
      await this._save(payload);
    });
    wrap.addEventListener("click", (e) => {
      if (e.target === wrap) close();
    });
    const yes = wrap.querySelector("#dlg-yes");
    if (yes) yes.focus();
  }

  async _save(payload) {
    this._saving = true;
    this._updateBar();
    try {
      const res = await this._hass.callWS(payload);
      this._draft = {};
      this._saving = false;
      await this._loadConfig();
      const failed = (res.apply_failed || []).length;
      if (failed) {
        // Il salvataggio è andato, ma la centralina non ha risposto: dirlo,
        // altrimenti l'utente crede che l'impianto sia già cambiato.
        this._toast(
          `Salvato, ma ${failed} ${failed === 1 ? "zona non è stata" : "zone non sono state"} ` +
            `applicate alla centralina. Riprova o controlla la connessione.`,
          true
        );
      } else {
        this._toast(
          `Salvato: ${res.changed} ${res.changed === 1 ? "zona aggiornata" : "zone aggiornate"}`
        );
      }
    } catch (err) {
      this._saving = false;
      this._updateBar();
      this._toast((err && (err.message || err.code)) || "Salvataggio fallito", true);
    }
  }

  // -------------------------------------------------------- fasce orarie

  _savedRules(season) {
    const all = (this._data && this._data.global.schedules) || {};
    return (all[season] || []).map((rule) => ({ ...rule, days: [...(rule.days || [])] }));
  }

  /** Fasce mostrate: la bozza se c'è, altrimenti quelle salvate. */
  _rules() {
    return this._sched[this._season] || this._savedRules(this._season);
  }

  /** Bozza della stagione corrente, creata alla prima modifica. */
  _ruleDraft() {
    if (!this._sched[this._season]) this._sched[this._season] = this._savedRules(this._season);
    return this._sched[this._season];
  }

  _schedDirty() {
    const draft = this._sched[this._season];
    if (!draft) return false;
    const strip = (rules) =>
      JSON.stringify(rules.map((r) => [r.rule_id || "", r.name, r.days, r.start, r.end, r.mode]));
    return strip(draft) !== strip(this._savedRules(this._season));
  }

  _modeInfo(key) {
    return MODES.find((m) => m.key === key) || { key, label: key, icon: "", color: "#9e9e9e", setpoint: null };
  }

  /**
   * Temperatura di un modo nella stagione mostrata. Le zone possono avere
   * valori propri: se coincidono si mostra il valore, altrimenti l'intervallo.
   */
  _modeTemp(key) {
    const info = this._modeInfo(key);
    if (!info.setpoint || !this._data) return "";
    const zones = this._data.zones.filter(
      (z) => z.mapping_complete && (this._season === "winter" || z.supports_cooling)
    );
    const values = zones.map((z) => Number(z[this._season][info.setpoint])).filter(Number.isFinite);
    if (!values.length) return "";
    const min = Math.min(...values);
    const max = Math.max(...values);
    return min === max ? this._fmt(min) : `${this._fmtNum(min)}–${this._fmt(max)}`;
  }

  /**
   * Calcola la settimana minuto per minuto: quale fascia vale, dove due si
   * sovrappongono, dove non ce n'è nessuna. Sono 10.080 minuti per poche
   * fasce: costa niente, e mostra esattamente quello che farà la policy.
   */
  _analyse(rules) {
    const errors = [];
    rules.forEach((r, i) => {
      const name = r.name && r.name.trim() ? r.name.trim() : `Fascia ${i + 1}`;
      if (!r.name || !r.name.trim()) errors.push(`La fascia ${i + 1} non ha un nome.`);
      if (!r.days || !r.days.length) errors.push(`«${name}»: scegli almeno un giorno.`);
      if (toMinutes(r.start) === null || toMinutes(r.end) === null)
        errors.push(`«${name}»: manca l'ora di inizio o di fine.`);
    });

    const compiled = rules.map(compileRule);
    const winners = [];
    const wins = new Array(rules.length).fill(0);
    const overlaps = new Map(); // "i>j" -> {minutes, first: {day, from, to}}
    for (let d = 0; d < 7; d++) {
      const row = new Int16Array(MINUTES_PER_DAY);
      for (let m = 0; m < MINUTES_PER_DAY; m++) {
        let winner = -1;
        for (let i = 0; i < rules.length; i++) {
          if (!ruleMatches(compiled[i], d, m)) continue;
          if (winner === -1) {
            winner = i;
          } else {
            const key = `${winner}>${i}`;
            let o = overlaps.get(key);
            if (!o) {
              o = { winner, loser: i, minutes: 0, first: { day: d, from: m, to: m + 1 } };
              overlaps.set(key, o);
            } else if (o.first.day === d && o.first.to === m) {
              o.first.to = m + 1;
            }
            o.minutes++;
          }
        }
        row[m] = winner;
        if (winner >= 0) wins[winner]++;
      }
      winners.push(row);
    }

    // Tratti senza fascia, raggruppati per giorni con gli stessi orari.
    const gapsByDay = winners.map((row) => {
      const out = [];
      let start = null;
      for (let m = 0; m <= MINUTES_PER_DAY; m++) {
        const empty = m < MINUTES_PER_DAY && row[m] === -1;
        if (empty && start === null) start = m;
        if (!empty && start !== null) {
          out.push(`${fromMinutes(start)}–${fromMinutes(m)}`);
          start = null;
        }
      }
      return out.join(", ");
    });
    const gapGroups = new Map();
    gapsByDay.forEach((text, d) => {
      if (!text) return;
      if (!gapGroups.has(text)) gapGroups.set(text, []);
      gapGroups.get(text).push(d);
    });

    return { errors, winners, wins, overlaps: [...overlaps.values()], gapGroups };
  }

  _daysText(dayIndexes) {
    if (dayIndexes.length === 7) return "tutti i giorni";
    return dayIndexes.map((d) => DAYS[d].long).join(", ");
  }

  _weekHtml(rules, analysis) {
    const fallback = this._modeInfo(this._data.global.auto_fallback_mode || "eco");
    const now = new Date();
    const today = (now.getDay() + 6) % 7; // JS: 0 = domenica
    const nowMin = now.getHours() * 60 + now.getMinutes();
    const rows = analysis.winners
      .map((row, d) => {
        const segs = [];
        let start = 0;
        for (let m = 1; m <= MINUTES_PER_DAY; m++) {
          if (m < MINUTES_PER_DAY && row[m] === row[start]) continue;
          const idx = row[start];
          const left = (start / MINUTES_PER_DAY) * 100;
          const width = ((m - start) / MINUTES_PER_DAY) * 100;
          const span = `${fromMinutes(start)}–${fromMinutes(m)}`;
          if (idx === -1) {
            segs.push(
              `<div class="seg-t gap" style="left:${left}%;width:${width}%;background-color:${fallback.color}"
                title="${this._esc(`${DAYS[d].long} ${span}: nessuna fascia, vale ${fallback.label}`)}"></div>`
            );
          } else {
            const rule = rules[idx];
            const info = this._modeInfo(rule.mode);
            const temp = this._modeTemp(rule.mode);
            segs.push(
              `<div class="seg-t" style="left:${left}%;width:${width}%;background:${info.color}"
                title="${this._esc(`${DAYS[d].long} ${span}: ${rule.name || "fascia"} · ${info.label}${temp ? " " + temp : ""}`)}"></div>`
            );
          }
          start = m;
        }
        const marker =
          d === today && this._season === this._data.active_season
            ? `<div class="nowline" style="left:${(nowMin / MINUTES_PER_DAY) * 100}%" title="Adesso"></div>`
            : "";
        return `<div class="row"><span class="dl ${d === today ? "today" : ""}">${DAYS[d].short}</span>
          <div class="bar">${segs.join("")}${marker}</div></div>`;
      })
      .join("");
    const ticks = [0, 6, 12, 18, 24]
      .map((h) => `<span style="left:${(h / 24) * 100}%">${h}</span>`)
      .join("");
    const used = [...new Set(rules.map((r) => r.mode))];
    const legend = used
      .map((key) => {
        const info = this._modeInfo(key);
        const temp = this._modeTemp(key);
        return `<span><i style="background:${info.color}"></i>${info.label}${temp ? " " + temp : ""}</span>`;
      })
      .join("");
    const gapLegend = analysis.gapGroups.size
      ? `<span><i style="background:${fallback.color};opacity:.35"></i>Nessuna fascia (vale ${fallback.label})</span>`
      : "";
    return `<div class="week">${rows}
      <div class="axis"><span></span><div class="ticks">${ticks}</div></div></div>
      <div class="legend">${legend}${gapLegend}</div>`;
  }

  _notesHtml(rules, analysis) {
    const notes = [];
    analysis.errors.forEach((text) => notes.push(`<li class="err">${this._esc(text)}</li>`));
    const g = this._data.global;
    if (g.global_mode && g.global_mode !== "auto") {
      notes.push(
        `<li>Il modo globale è fisso su «${this._esc(this._modeInfo(g.global_mode).label)}»: finché resta così le fasce non contano.</li>`
      );
    }
    if (g.schedule_enabled === false) {
      notes.push(`<li>Le fasce sono disattivate nei parametri globali: vale sempre ${this._esc(this._modeInfo(g.auto_fallback_mode).label)}.</li>`);
    }
    const own = this._data.zones.filter((z) => z.custom_schedule);
    if (own.length) {
      notes.push(
        `<li>${own.length === 1 ? "Una zona ha" : own.length + " zone hanno"} fasce proprie e non segue queste: ${this._esc(own.map((z) => z.name).join(", "))}.</li>`
      );
    }
    rules.forEach((r, i) => {
      if (analysis.wins[i] || analysis.errors.length) return;
      notes.push(`<li>«${this._esc(r.name)}» non vale mai: è coperta dalle fasce più in alto.</li>`);
    });
    // Una sovrapposizione di solito è voluta (una fascia specifica sopra una
    // generale): è un'informazione, non un errore.
    analysis.overlaps.forEach((o) => {
      const f = o.first;
      notes.push(
        `<li class="info">«${this._esc(rules[o.winner].name)}» e «${this._esc(rules[o.loser].name)}» si sovrappongono ` +
          `(per esempio ${DAYS[f.day].long} ${fromMinutes(f.from)}–${fromMinutes(f.to)}): vale «${this._esc(rules[o.winner].name)}», che sta più in alto.</li>`
      );
    });
    const fallback = this._modeInfo(g.auto_fallback_mode || "eco").label;
    analysis.gapGroups.forEach((days, text) => {
      notes.push(
        `<li class="info">Senza fascia ${this._esc(this._daysText(days))} ${this._esc(text)}: vale ${this._esc(fallback)}.</li>`
      );
    });
    return notes.length ? `<ul class="notes">${notes.join("")}</ul>` : "";
  }

  _ruleHtml(rule, i, count) {
    const info = this._modeInfo(rule.mode);
    const days = DAYS.map(
      (d) =>
        `<button class="day" data-i="${i}" data-day="${d.key}" aria-pressed="${(rule.days || []).includes(d.key)}"
          title="${d.long}">${d.short}</button>`
    ).join("");
    const options = MODES.map((m) => {
      const temp = this._modeTemp(m.key);
      return `<option value="${m.key}" ${m.key === rule.mode ? "selected" : ""}>${m.icon} ${m.label}${temp ? " · " + temp : ""}</option>`;
    }).join("");
    return `<div class="rule" data-i="${i}">
      <div class="rule-top">
        <span class="swatch" style="background:${info.color}"></span>
        <input class="r-name" data-i="${i}" data-f="name" maxlength="40" value="${this._esc(rule.name)}"
          aria-label="Nome della fascia" placeholder="Nome della fascia">
        <button class="icon" data-act="up" data-i="${i}" title="Sposta su (vale prima delle altre)" ${i === 0 ? "disabled" : ""}>↑</button>
        <button class="icon" data-act="down" data-i="${i}" title="Sposta giù" ${i === count - 1 ? "disabled" : ""}>↓</button>
        <button class="icon" data-act="del" data-i="${i}" title="Elimina la fascia">✕</button>
      </div>
      <div class="days" role="group" aria-label="Giorni">${days}</div>
      <div class="rule-fields">
        <label>Dalle<input type="time" step="60" data-i="${i}" data-f="start" value="${this._esc(rule.start)}"></label>
        <label>Alle<input type="time" step="60" data-i="${i}" data-f="end" value="${this._esc(rule.end)}"></label>
        <label>Modo<select data-i="${i}" data-f="mode">${options}</select></label>
      </div>
    </div>`;
  }

  _scheduleSection() {
    if (!this._data.global.schedules) return "";
    const rules = this._rules();
    const analysis = this._analyse(rules);
    const season = SEASONS[this._season];
    const isActive = this._season === this._data.active_season;
    const nowInfo = this._modeInfo(this._data.active_mode);
    const nowTemp = this._modeTemp(this._data.active_mode);
    const now = isActive
      ? `<span class="now">Adesso: <b>${nowInfo.icon} ${this._esc(nowInfo.label)}${nowTemp ? " " + nowTemp : ""}</b></span>`
      : `<span class="now">Stagione non in corso</span>`;
    const list = rules.length
      ? rules.map((r, i) => this._ruleHtml(r, i, rules.length)).join("")
      : `<div class="empty" style="padding:16px">Nessuna fascia: vale sempre ${this._esc(
          this._modeInfo(this._data.global.auto_fallback_mode).label
        )}.</div>`;
    return `<div class="panel" id="sched">
      <div class="sched-head"><h2>Fasce orarie · ${season.label}</h2>${now}</div>
      <p class="hint">Valgono per tutte le zone. Nella fascia Notte le stanze abitate scendono alla
        temperatura Notte anche se il sensore vede qualcuno; in Eco la presenza porta la stanza in Comfort.
        Dove due fasce si sovrappongono vale quella più in alto. Una fascia che passa la mezzanotte
        conta nel giorno in cui inizia.</p>
      <div id="sched-week">${this._weekHtml(rules, analysis)}</div>
      <div id="sched-notes">${this._notesHtml(rules, analysis)}</div>
      <div class="rules">${list}</div>
      <div class="sched-actions">
        <button class="btn ghost" id="sched-add">+ Aggiungi fascia</button>
        ${rules.length ? "" : `<button class="btn ghost" id="sched-preset">Crea Giorno e Notte</button>`}
        <span class="msg" id="sched-msg"></span>
        <button class="btn ghost" id="sched-cancel">Annulla modifiche</button>
        <button class="btn primary" id="sched-save">Salva fasce</button>
      </div>
    </div>`;
  }

  /** Aggiorna grafico, avvisi e pulsanti senza ricostruire gli input. */
  _refreshSchedule() {
    const r = this.shadowRoot;
    if (!r.getElementById("sched")) return;
    const rules = this._rules();
    const analysis = this._analyse(rules);
    const week = r.getElementById("sched-week");
    const notes = r.getElementById("sched-notes");
    if (week) week.innerHTML = this._weekHtml(rules, analysis);
    if (notes) notes.innerHTML = this._notesHtml(rules, analysis);
    const dirty = this._schedDirty();
    const save = r.getElementById("sched-save");
    const cancel = r.getElementById("sched-cancel");
    const msg = r.getElementById("sched-msg");
    if (save) {
      save.disabled = !dirty || analysis.errors.length > 0 || this._schedSaving;
      save.textContent = this._schedSaving ? "Salvataggio…" : "Salva fasce";
    }
    if (cancel) cancel.disabled = !dirty || this._schedSaving;
    if (msg)
      msg.textContent = this._schedSaving
        ? ""
        : analysis.errors.length
          ? "Correggi gli errori per salvare"
          : dirty
            ? "Modifiche non salvate"
            : "";
  }

  _wireSchedule() {
    const r = this.shadowRoot;
    const box = r.getElementById("sched");
    if (!box) return;

    box.querySelectorAll("input[data-f], select[data-f]").forEach((el) => {
      const ev = el.tagName === "SELECT" ? "change" : "input";
      el.addEventListener(ev, () => {
        const rule = this._ruleDraft()[Number(el.dataset.i)];
        if (!rule) return;
        rule[el.dataset.f] = el.value;
        if (el.dataset.f === "mode") {
          const sw = box.querySelector(`.rule[data-i="${el.dataset.i}"] .swatch`);
          if (sw) sw.style.background = this._modeInfo(el.value).color;
        }
        this._refreshSchedule();
      });
    });

    box.querySelectorAll(".day").forEach((b) =>
      b.addEventListener("click", () => {
        const rule = this._ruleDraft()[Number(b.dataset.i)];
        if (!rule) return;
        const set = new Set(rule.days || []);
        if (set.has(b.dataset.day)) set.delete(b.dataset.day);
        else set.add(b.dataset.day);
        rule.days = DAYS.map((d) => d.key).filter((k) => set.has(k));
        b.setAttribute("aria-pressed", String(set.has(b.dataset.day)));
        this._refreshSchedule();
      })
    );

    box.querySelectorAll(".icon[data-act]").forEach((b) =>
      b.addEventListener("click", () => {
        const rules = this._ruleDraft();
        const i = Number(b.dataset.i);
        if (b.dataset.act === "del") rules.splice(i, 1);
        if (b.dataset.act === "up" && i > 0) [rules[i - 1], rules[i]] = [rules[i], rules[i - 1]];
        if (b.dataset.act === "down" && i < rules.length - 1)
          [rules[i + 1], rules[i]] = [rules[i], rules[i + 1]];
        this._render();
      })
    );

    const on = (id, fn) => {
      const el = r.getElementById(id);
      if (el) el.addEventListener("click", fn);
    };
    // La fascia nuova va in cima: di solito è più specifica di quelle che
    // ci sono (un Giorno 07-23 copre tutto) e in fondo non varrebbe mai.
    on("sched-add", () => {
      this._ruleDraft().unshift({
        rule_id: "",
        name: `Fascia ${this._rules().length + 1}`,
        days: DAYS.map((d) => d.key),
        start: "18:00",
        end: "21:00",
        mode: "comfort",
      });
      this._render();
      const first = this.shadowRoot.querySelector('.r-name[data-i="0"]');
      if (first) {
        first.focus();
        first.select();
      }
    });
    on("sched-preset", () => {
      const all = DAYS.map((d) => d.key);
      this._ruleDraft().push(
        { rule_id: "", name: "Giorno", days: [...all], start: "07:00", end: "23:00", mode: "eco" },
        { rule_id: "", name: "Notte", days: [...all], start: "23:00", end: "07:00", mode: "night" }
      );
      this._render();
    });
    on("sched-cancel", () => {
      delete this._sched[this._season];
      this._render();
    });
    on("sched-save", () => this._saveSchedule());

    this._refreshSchedule();
  }

  async _saveSchedule() {
    const rules = this._rules();
    if (this._analyse(rules).errors.length) return;
    const payload = {
      type: "termogea/set_schedule",
      entry_id: this._data.entry_id,
      season: this._season,
      rules: rules.map((r) => ({
        rule_id: r.rule_id || null,
        name: r.name.trim(),
        days: r.days,
        start: r.start,
        end: r.end,
        mode: r.mode,
      })),
    };
    this._schedSaving = true;
    this._refreshSchedule();
    try {
      const res = await this._hass.callWS(payload);
      this._schedSaving = false;
      await this._loadConfig({ keepSelection: true });
      // La centralina si aggiorna in sottofondo (circa un minuto per 12
      // zone): il salvataggio risponde subito e non aspetta la scrittura.
      const changed = (res.zones_changed || []).length;
      this._toast(
        changed
          ? `Fasce salvate: ${changed} ${changed === 1 ? "zona cambia" : "zone cambiano"} fascia adesso, ` +
              "la centralina si aggiorna entro un paio di minuti"
          : "Fasce salvate"
      );
    } catch (err) {
      this._schedSaving = false;
      this._refreshSchedule();
      this._toast((err && (err.message || err.code)) || "Salvataggio delle fasce fallito", true);
    }
  }

  _toast(text, isError) {
    const r = this.shadowRoot;
    const old = r.querySelector(".toast");
    if (old) old.remove();
    const el = document.createElement("div");
    el.className = "toast" + (isError ? " err" : "");
    el.textContent = text;
    r.appendChild(el);
    setTimeout(() => el.remove(), isError ? 6000 : 3500);
  }

  // ------------------------------------------------------------- utilità

  _fmt(value) {
    if (value === null || value === undefined) return "—";
    return `${this._fmtNum(value)}°`;
  }
  _fmtNum(value) {
    const n = Number(value);
    if (!Number.isFinite(n)) return "";
    return String(Math.round(n * 10) / 10);
  }
  _esc(value) {
    return String(value === null || value === undefined ? "" : value).replace(
      /[&<>"']/g,
      (c) =>
        ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c])
    );
  }
}

/**
 * Nome del custom element, ricavato dal ?v= del proprio indirizzo (versione +
 * impronta del file, la mette panel.py). Stessa regola di
 * panel.panel_component_name in Python: se i due nomi non coincidono Home
 * Assistant mostra una pagina bianca.
 *
 * Perché un nome per versione: dopo un riavvio di Home Assistant l'app sul
 * telefono si ricollega senza ricaricare la pagina e carica il file nuovo, ma
 * il browser rifiuta di registrare due volte lo stesso nome e restava il
 * pannello vecchio finché non si chiudeva l'app.
 */
function panelElementName(moduleUrl) {
  let tag = "";
  try {
    tag = new URL(moduleUrl).searchParams.get("v") || "";
  } catch (_err) {
    tag = "";
  }
  const slug = tag.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "");
  return slug ? `termogea-config-panel-${slug}` : "termogea-config-panel";
}

const PANEL_ELEMENT_NAME = panelElementName(import.meta.url);
// Lo stesso file caricato due volte con lo stesso indirizzo non deve dare
// errore: il modulo è lo stesso e l'elemento c'è già.
if (!customElements.get(PANEL_ELEMENT_NAME)) {
  customElements.define(PANEL_ELEMENT_NAME, TermogeaConfigPanel);
}
