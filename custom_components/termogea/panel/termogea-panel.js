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

  async _loadConfig() {
    try {
      this._data = await this._hass.callWS({ type: "termogea/get_config" });
      this._error = null;
      // Una zona senza mapping tecnico non ha setpoint da modificare.
      this._selected = new Set();
      this._draft = {};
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
      : "Nessuna modifica";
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
        : "Nessuna modifica";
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

customElements.define("termogea-config-panel", TermogeaConfigPanel);
