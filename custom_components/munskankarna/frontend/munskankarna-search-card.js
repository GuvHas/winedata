/*
 * Munskänkarna — "Sök viner" card.
 *
 * A small Lovelace card that calls `munskankarna.search_wines` with response
 * data and renders what the action returns. It holds no search logic of its
 * own: filtering, matching and ranking all happen in the integration, against
 * the full retained archive, without contacting Munskänkarna.
 *
 * Everything lives in this element instance, in this browser tab: two people
 * searching from two phones never see each other's filters or results.
 *
 * Shipped with the integration and loaded automatically on every Home
 * Assistant page (see README, "Sök viner"). Card config:
 *
 *   type: custom:munskankarna-search-card
 *   config_entry_id: 01J...   # optional; only with several entries
 *   title: Sök viner          # optional
 */

const CARD_TYPE = "munskankarna-search-card";
const DOMAIN = "munskankarna";
const SERVICE = "search_wines";
const DEFAULT_LIMIT = 10;
const MAX_LIMIT = 100;
const MORE_STEP = 20;
const DASH = "—";

const COLORS = [
  ["red", "Rött"],
  ["white", "Vitt"],
  ["rose", "Rosé"],
  ["sparkling", "Mousserande"],
  ["fortified", "Starkvin"],
  ["dessert", "Dessertvin"],
  ["other", "Övrigt"],
];

// As Munskänkarna writes them. The action matches countries exactly
// (ignoring case), so anything else goes in "Andra länder".
const COUNTRIES = [
  "Frankrike", "Italien", "Spanien", "Portugal",
  "Tyskland", "Österrike", "Sydafrika", "USA",
];

const KINDS = [
  ["tillfalligt-sortiment", "Tillfälligt sortiment"],
  ["fast-sortiment", "Fast sortiment"],
  ["hitlistan", "Hitlista"],
  ["lokalt-och-smaskaligt", "Lokalt och småskaligt"],
  ["bestallningssortimentet", "Ordervaror"],
  ["webbviner", "Webbviner"],
  ["temaprovning", "Temaprovning"],
];

const SORTS = [
  ["score", "Bäst först"],
  ["price", "Billigast först"],
  ["price_per_litre", "Billigast per liter"],
  ["newest", "Nyast först"],
];

const VALUE_LABELS = {
  "fynd": "Fynd",
  "mer-an-prisvart": "Mer än prisvärt",
  "prisvart": "Prisvärt",
  "ej-prisvart": "Ej prisvärt",
};

// ---------------------------------------------------------------------------
// Pure helpers (exported on the class for tests)
// ---------------------------------------------------------------------------

const isNum = (v) => typeof v === "number" && Number.isFinite(v);

function fmtNumber(value, digits) {
  return isNum(value)
    ? value.toLocaleString("sv-SE", { maximumFractionDigits: digits })
    : DASH;
}

function fmtScore(value) {
  return isNum(value) ? `${fmtNumber(value, 1)}/20` : DASH;
}

function fmtPrice(value) {
  return isNum(value) ? `${fmtNumber(value, 2)} kr` : DASH;
}

function text(value) {
  if (value === null || value === undefined) return DASH;
  const s = String(value).trim();
  return s ? s : DASH;
}

function fmtTimestamp(iso) {
  if (!iso) return null;
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return null;
  return d.toLocaleString("sv-SE", {
    day: "numeric", month: "short", hour: "2-digit", minute: "2-digit",
  });
}

function safeUrl(value) {
  if (typeof value !== "string" || !value) return null;
  try {
    const url = new URL(value);
    return url.protocol === "https:" || url.protocol === "http:" ? url.href : null;
  } catch (_err) {
    return null;
  }
}

function splitList(value) {
  return String(value || "")
    .split(",")
    .map((s) => s.trim())
    .filter(Boolean);
}

/** Count line for a successful response, e.g. "Visar 10 av 37 träffar." */
function countText(res) {
  if (res.total === 0) return "";
  if (res.truncated) return `Visar ${res.returned} av ${res.total} träffar.`;
  return res.total === 1 ? "1 träff." : `${res.total} träffar.`;
}

/** Message for a successful search with no matches. */
function emptyText(res) {
  return res.searched && res.searched.wines > 0
    ? "Inga viner matchade dina filter."
    : "Det fanns inga viner att söka bland i det valda urvalet. " +
        "Det betyder inte nödvändigtvis att hela arkivet är tomt.";
}

/** The action's payload, out of Home Assistant's `{context, response}` envelope. */
function unwrap(result) {
  const payload =
    result && typeof result === "object" && "response" in result
      ? result.response
      : result;
  if (
    !payload || typeof payload !== "object" ||
    !Array.isArray(payload.wines) || !isNum(payload.total) ||
    !isNum(payload.returned) || typeof payload.truncated !== "boolean"
  ) {
    throw new Error("Oväntat svar från munskankarna.search_wines.");
  }
  return payload;
}

/** A readable Swedish reason for a failed call. */
/** After a failed entry-list load, how long set hass waits before retrying. */
const ENTRY_RETRY_MS = 30000;

const MULTIPLE_ENTRIES_NO_PICKER =
  "Flera Munskänkarna-poster är laddade, men listan över dem kunde inte hämtas. " +
  "Ange config_entry_id i kortets konfiguration, eller försök igen.";

/**
 * The loaded entries as picker options. Every new entry is titled
 * "Munskänkarna", so a title shared by several entries gets the end of its
 * entry id appended; otherwise two options would look identical.
 */
function entryOptions(entries) {
  const loaded = (entries || []).filter((e) => e && e.state === "loaded");
  const titles = loaded.map((e) => e.title || e.entry_id);
  const count = new Map();
  for (const t of titles) count.set(t, (count.get(t) || 0) + 1);
  return loaded.map((e, i) => ({
    entry_id: e.entry_id,
    title: count.get(titles[i]) > 1 ? `${titles[i]} (${String(e.entry_id).slice(-6)})` : titles[i],
  }));
}

function isMultipleEntries(err) {
  const message = (err && (err.message || err.error)) || String(err || "");
  return /more than one munskänkarna entry/i.test(message);
}

function errorText(err) {
  const message = (err && (err.message || err.error)) || String(err || "");
  const code = err && err.code;
  if (isMultipleEntries(err)) {
    return "Flera Munskänkarna-poster är laddade. Välj vilken post som ska sökas.";
  }
  if (/is not loaded/i.test(message) || /no loaded munskänkarna entry/i.test(message)) {
    return "Munskänkarna är inte laddad. Kontrollera integrationen under Inställningar → Enheter och tjänster.";
  }
  if (code === "not_found") {
    return "Åtgärden munskankarna.search_wines hittades inte. Är integrationen installerad och laddad?";
  }
  if (code === "invalid_format") {
    return `Ogiltig sökning: ${message}`;
  }
  if (code === 3 || /connection lost/i.test(message)) {
    return "Anslutningen till Home Assistant bröts. Försök igen.";
  }
  return message || "Okänt fel.";
}

// ---------------------------------------------------------------------------
// Styles
// ---------------------------------------------------------------------------

const STYLE = `
:host { display: block; }
[hidden] { display: none !important; }
ha-card { display: block; container-type: inline-size; overflow: hidden; }
.wrap { padding: 16px; max-width: 1200px; margin: 0 auto; box-sizing: border-box; }
h2 { margin: 0 0 12px; font-size: 1.25rem; font-weight: 500; }
form { display: grid; gap: 12px; }
.searchrow { display: flex; gap: 8px; align-items: stretch; }
.searchrow .field { flex: 1 1 auto; min-width: 0; }
label.field { display: grid; gap: 4px; font-size: 0.85rem; color: var(--secondary-text-color); }
input[type=text], input[type=search], input[type=number], input[type=date], select {
  font: inherit; font-size: 16px; /* 16px stops iOS zooming on focus */
  color: var(--primary-text-color);
  background: var(--card-background-color, #fff);
  border: 1px solid var(--divider-color, #ccc); border-radius: 8px;
  padding: 10px 12px; min-height: 44px; box-sizing: border-box; width: 100%;
}
input:focus, select:focus { outline: 2px solid var(--primary-color); outline-offset: 0; }
button {
  font: inherit; font-weight: 500; min-height: 44px; padding: 0 16px;
  border-radius: 8px; border: 1px solid var(--primary-color); cursor: pointer;
  background: transparent; color: var(--primary-color); white-space: nowrap;
}
button.primary { background: var(--primary-color); color: var(--text-primary-color, #fff); }
button:disabled { opacity: 0.5; cursor: default; }
.searchrow button { align-self: end; }
fieldset { border: 0; margin: 0; padding: 0; min-width: 0; }
legend { font-size: 0.85rem; color: var(--secondary-text-color); padding: 0; margin-bottom: 6px; }
.chips { display: flex; flex-wrap: wrap; gap: 6px; }
.chip { position: relative; }
.chip input { position: absolute; opacity: 0; width: 1px; height: 1px; }
.chip span {
  display: inline-flex; align-items: center; min-height: 36px; padding: 0 12px;
  border-radius: 18px; border: 1px solid var(--divider-color, #ccc);
  font-size: 0.9rem; cursor: pointer; user-select: none;
}
.chip input:checked + span {
  background: var(--primary-color); border-color: var(--primary-color);
  color: var(--text-primary-color, #fff);
}
.chip input:focus-visible + span { outline: 2px solid var(--primary-color); outline-offset: 2px; }
.grid2 { display: grid; grid-template-columns: 1fr 1fr; gap: 8px 12px; }
.toggle { display: flex; align-items: center; gap: 8px; min-height: 44px; font-size: 0.95rem; }
.toggle input { width: 22px; height: 22px; margin: 0; accent-color: var(--primary-color); }
details { border-top: 1px solid var(--divider-color, #ddd); padding-top: 8px; }
summary { cursor: pointer; min-height: 36px; display: flex; align-items: center;
  color: var(--primary-color); font-weight: 500; }
details[open] > .more { display: grid; gap: 12px; padding-top: 8px; }
.entry { display: grid; gap: 4px; }
.filters { display: grid; gap: 12px; }
.status { margin: 16px 0 8px; display: grid; gap: 4px; }
.status p { margin: 0; }
.count { font-weight: 500; }
.muted { color: var(--secondary-text-color); font-size: 0.85rem; }
.notice { padding: 10px 12px; border-radius: 8px; background: var(--secondary-background-color, #f3f3f3); }
.error { border-left: 4px solid var(--error-color, #db4437); }
.warn { color: var(--warning-color, #b26a00); }
ol.results { list-style: none; margin: 0; padding: 0; }
li.wine {
  padding: 12px 0; border-top: 1px solid var(--divider-color, #e0e0e0);
  display: grid; gap: 4px 12px; align-items: baseline;
  grid-template-columns: minmax(0, 1fr) auto;
  grid-template-areas: "name score" "line2 line2" "details details" "note note" "links links";
}
.rank { display: none; grid-area: rank; color: var(--secondary-text-color); font-size: 0.85rem; }
.name { grid-area: name; font-weight: 600; overflow-wrap: anywhere; }
.vintage { font-weight: 400; color: var(--secondary-text-color); margin-left: 2px; }
.score { grid-area: score; font-weight: 600; text-align: right; white-space: nowrap; font-size: 1.05rem; }
.line2 { grid-area: line2; display: flex; flex-wrap: wrap; gap: 4px 10px; align-items: center; }
.price { grid-area: price; white-space: nowrap; font-weight: 500; }
.value { grid-area: value; display: flex; flex-wrap: wrap; gap: 4px; }
.badge { display: inline-block; font-size: 0.8rem; padding: 2px 8px; border-radius: 10px;
  background: var(--secondary-background-color, #eee); }
.badge.fynd { background: var(--success-color, #2e7d32); color: #fff; font-weight: 600; }
.badge.stale { background: transparent; border: 1px solid var(--warning-color, #b26a00);
  color: var(--warning-color, #b26a00); }
.details { grid-area: details; color: var(--secondary-text-color); font-size: 0.85rem;
  overflow-wrap: anywhere; }
.note { grid-area: note; font-size: 0.9rem; margin: 4px 0 0; }
.links { grid-area: links; display: flex; gap: 16px; flex-wrap: wrap; }
.links a { color: var(--primary-color); font-size: 0.9rem; min-height: 32px;
  display: inline-flex; align-items: center; }
.morebar { padding: 12px 0 4px; display: grid; gap: 8px; justify-items: start; }
.loading { opacity: 0.55; }

/* Wider than a phone: filters side by side, rows as table-like columns. */
@container (min-width: 720px) {
  .filters { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px 24px; }
  .grid2 { grid-column: 1 / -1; grid-template-columns: repeat(4, minmax(0, 1fr)); align-items: end; }
  li.wine {
    grid-template-columns: 2.5rem minmax(0, 1fr) 5rem 7rem 10rem 8rem;
    grid-template-areas:
      "rank name score price value links"
      "rank details details details details links"
      "rank note note note note note";
  }
  .rank { display: block; }
  .line2 { display: contents; }
  .links { flex-direction: column; gap: 0; align-items: flex-start; }
  .links a { min-height: 24px; }
}
`;

// ---------------------------------------------------------------------------
// The card
// ---------------------------------------------------------------------------

class MunskankarnaSearchCard extends HTMLElement {
  constructor() {
    super();
    this._config = {};
    this._hass = null;
    this._seq = 0;          // bumped by every search and by Rensa
    this._request = null;   // the last submitted service data, for "Visa fler"
    this._requestEntry = null; // and the entry it searched
    this._state = { status: "idle" };
    this._entries = null;   // [{entry_id, title}] when known
    this._entriesRequested = false;
    this._entriesRetryAt = 0; // after a failed load, when set hass may try again
    this._connection = null;  // the connection whose "ready" event we follow
    this._built = false;
  }

  static getStubConfig() {
    return {};
  }

  setConfig(config) {
    this._config = { ...(config || {}) };
    if (this._built) this._renderEntryPicker();
  }

  set hass(hass) {
    this._hass = hass;
    if (!this._built) this._build();
    this._followReconnects(hass && hass.connection);
    // Until a load succeeds, retried here, but no more often than every
    // ENTRY_RETRY_MS: hass is set on every state change in the house.
    if (!this._entriesRequested && Date.now() >= this._entriesRetryAt) this._loadEntries();
  }

  get hass() {
    return this._hass;
  }

  getCardSize() {
    return 8;
  }

  getGridOptions() {
    return { columns: "full", min_columns: 6 };
  }

  // -- config entries -------------------------------------------------------

  /** Reload the entry list whenever the websocket reconnects. */
  _followReconnects(connection) {
    if (!connection || connection === this._connection) return;
    if (typeof connection.addEventListener !== "function") return;
    this._connection = connection;
    connection.addEventListener("ready", () => {
      if (this._connection === connection) this._loadEntries(true);
    });
  }

  async _loadEntries(force = false) {
    if (!this._hass || (this._entriesRequested && !force)) return;
    this._entriesRequested = true;
    try {
      const entries = await this._hass.callWS({ type: "config_entries/get", domain: DOMAIN });
      this._entries = entryOptions(entries);
    } catch (_err) {
      // Not fatal: with one entry the action needs no id. With several, the
      // picker is needed, so the load is tried again — on reconnect, when a
      // search reports several entries, or on a later hass update.
      this._entriesRequested = false;
      this._entriesRetryAt = Date.now() + ENTRY_RETRY_MS;
    }
    this._renderEntryPicker();
  }

  _pickerShown() {
    const wrap = this._q(".entry");
    return Boolean(wrap && !wrap.hidden);
  }

  _selectedEntry() {
    if (this._config.config_entry_id) return this._config.config_entry_id;
    const select = this._q("#entry");
    if (select && !select.closest(".entry").hidden && select.value) return select.value;
    return null;
  }

  _renderEntryPicker() {
    const wrap = this._q(".entry");
    const select = this._q("#entry");
    if (!wrap || !select) return;
    const entries = this._entries || [];
    const show = !this._config.config_entry_id && entries.length > 1;
    wrap.hidden = !show;
    if (!show) return;
    const previous = select.value;
    select.replaceChildren(
      ...entries.map((e) => {
        const option = document.createElement("option");
        option.value = e.entry_id;
        option.textContent = e.title;
        return option;
      })
    );
    if (entries.some((e) => e.entry_id === previous)) select.value = previous;
  }

  // -- building the form ----------------------------------------------------

  _q(selector) {
    return this.shadowRoot ? this.shadowRoot.querySelector(selector) : null;
  }

  _build() {
    this._built = true;
    const root = this.attachShadow({ mode: "open" });
    const style = document.createElement("style");
    style.textContent = STYLE;
    const card = document.createElement("ha-card");
    const wrap = el("div", "wrap");
    const title = this._config.title === undefined ? "Sök viner" : this._config.title;
    if (title) wrap.append(el("h2", null, title));

    const form = document.createElement("form");
    form.noValidate = true;
    form.setAttribute("role", "search");

    // Text, Sök and Rensa: always on top.
    const searchrow = el("div", "searchrow");
    const q = field("Namn, producent eller druva", input("search", "query", {
      placeholder: "t.ex. Nebbiolo", enterkeyhint: "search", autocomplete: "off",
    }));
    const searchBtn = el("button", "primary", "Sök");
    searchBtn.type = "submit";
    searchBtn.id = "search";
    const clearBtn = el("button", null, "Rensa");
    clearBtn.type = "button";
    clearBtn.id = "clear";
    searchrow.append(q, searchBtn, clearBtn);

    // Which entry, only when it matters.
    const entry = el("label", "field entry");
    entry.hidden = true;
    entry.append(document.createTextNode("Munskänkarna-post"));
    const entrySelect = document.createElement("select");
    entrySelect.id = "entry";
    entry.append(entrySelect);

    const filters = el("div", "filters");
    filters.append(
      chips("Land", "countries", COUNTRIES.map((c) => [c, c])),
      chips("Färg", "colors", COLORS),
    );
    const numbers = el("div", "grid2");
    numbers.append(
      field("Lägsta betyg (av 20)", input("number", "min_score", {
        min: "0", max: "20", step: "0.5", inputmode: "decimal", placeholder: "t.ex. 16",
      })),
      field("Högsta pris (kr)", input("number", "max_price_sek", {
        min: "0", step: "1", inputmode: "numeric", placeholder: "t.ex. 300",
      })),
      field("Sortering", select("sort", SORTS)),
    );
    const fynd = el("label", "toggle");
    const fyndBox = input("checkbox", "fynd");
    fynd.append(fyndBox, document.createTextNode("Bara Fynd"));
    numbers.append(fynd);
    filters.append(numbers);

    const more = document.createElement("details");
    more.id = "more";
    const summary = el("summary", null, "Fler filter");
    const moreBody = el("div", "more");
    moreBody.append(
      field("Andra länder (kommaseparerade)", input("text", "other_countries", {
        placeholder: "t.ex. Grekland, Ungern", autocomplete: "off",
      })),
      chips("Provningstyp", "kinds", KINDS),
      field("Region (kommaseparerade)", input("text", "regions", {
        placeholder: "t.ex. Piemonte, Rioja", autocomplete: "off",
      })),
      field("Släppt från och med", input("date", "released_since")),
    );
    const current = el("label", "toggle");
    current.append(input("checkbox", "current_only"),
      document.createTextNode("Bara aktuella släpp"));
    moreBody.append(current);
    more.append(summary, moreBody);

    form.append(searchrow, entry, filters, more);
    form.addEventListener("submit", (ev) => {
      ev.preventDefault();
      this._submit();
    });
    clearBtn.addEventListener("click", () => this._clear());

    const status = el("div", "status");
    status.id = "status";
    status.setAttribute("aria-live", "polite");
    const results = el("ol", "results");
    results.id = "results";
    const morebar = el("div", "morebar");
    morebar.id = "morebar";

    wrap.append(form, status, results, morebar);
    card.append(wrap);
    root.append(style, card);
    this._renderEntryPicker();
    this._render();
  }

  // -- reading the form -----------------------------------------------------

  /** Service data from the form, or {error} when a field cannot be read. */
  _readForm() {
    const form = this._q("form");
    const data = {};
    const query = form.elements.query.value.trim();
    if (query) data.query = query;

    const countries = [
      ...checked(form, "countries"),
      ...splitList(form.elements.other_countries.value),
    ];
    if (countries.length) data.countries = [...new Set(countries)];
    const colors = checked(form, "colors");
    if (colors.length) data.colors = colors;
    const kinds = checked(form, "kinds");
    if (kinds.length) data.kinds = kinds;
    const regions = splitList(form.elements.regions.value);
    if (regions.length) data.regions = regions;

    for (const [name, label] of [["min_score", "Lägsta betyg"], ["max_price_sek", "Högsta pris"]]) {
      const box = form.elements[name];
      if (box.validity.badInput) return { error: `${label} är inte ett tal.` };
      const raw = box.value.trim();
      if (raw === "") continue; // blank means no filter, never zero
      const value = Number(raw);
      if (!Number.isFinite(value)) return { error: `${label} är inte ett tal.` };
      data[name] = value;
    }

    if (form.elements.fynd.checked) data.values = ["fynd"];
    const since = form.elements.released_since.value;
    if (since) data.released_since = since;
    if (form.elements.current_only.checked) data.current_only = true;
    data.sort = form.elements.sort.value || "score";
    data.limit = DEFAULT_LIMIT;
    return { data };
  }

  _submit() {
    const { data, error } = this._readForm();
    if (error) {
      this._seq += 1; // a pending search must not land under this message
      this._state = { status: "error", error, invalid: true };
      this._render();
      return;
    }
    this._search(data, false);
  }

  _showMore() {
    if (!this._request) return;
    const limit = Math.min(MAX_LIMIT, (this._request.limit || DEFAULT_LIMIT) + MORE_STEP);
    // The same entry as the rows on screen, whatever the picker says now.
    this._search({ ...this._request, limit }, true, this._requestEntry);
  }

  _clear() {
    this._seq += 1; // anything still in flight is now stale
    this._request = null;
    this._requestEntry = null;
    const form = this._q("form");
    form.reset();
    this._q("#more").open = false;
    this._state = { status: "idle" };
    this._render();
    const q = form.elements.query;
    if (q && typeof q.focus === "function") q.focus();
  }

  // -- calling the action ---------------------------------------------------

  async _search(data, more, entry) {
    const seq = ++this._seq;
    const request = { ...data };
    const entryId = more ? entry : this._selectedEntry();
    const serviceData = entryId ? { ...request, config_entry_id: entryId } : request;
    const previous = this._state.response;
    this._state = { status: "loading", more, response: more ? previous : undefined };
    this._render();

    let response;
    try {
      const result = await this._hass.callWS({
        type: "call_service",
        domain: DOMAIN,
        service: SERVICE,
        service_data: serviceData,
        return_response: true,
      });
      response = unwrap(result);
    } catch (err) {
      if (seq !== this._seq) return;
      let error = errorText(err);
      if (isMultipleEntries(err)) {
        // The list this card holds is missing or out of date — another entry
        // was added, or the first load failed. Fetch it again so the picker
        // the message points at is actually there.
        await this._loadEntries(true);
        if (seq !== this._seq) return;
        if (!this._pickerShown()) error = MULTIPLE_ENTRIES_NO_PICKER;
      }
      this._state = { status: "error", error };
      this._render();
      return;
    }
    if (seq !== this._seq) return; // a newer search or Rensa won
    this._request = request;
    this._requestEntry = entryId;
    this._state = { status: "done", response };
    this._render();
  }

  // -- rendering ------------------------------------------------------------

  _render() {
    const status = this._q("#status");
    const results = this._q("#results");
    const morebar = this._q("#morebar");
    if (!status) return;
    const { status: s, response, error, more } = this._state;
    const searchBtn = this._q("#search");
    // Never disabled: changing a filter and searching again while a search
    // runs is allowed, and the newer search wins.
    searchBtn.textContent = s === "loading" ? "Söker…" : "Sök";

    status.replaceChildren();
    morebar.replaceChildren();
    results.classList.toggle("loading", s === "loading");
    this.setAttribute("data-state", s);

    if (s === "idle") {
      results.replaceChildren();
      status.append(el("p", "muted",
        "Inte sökt än. Välj filter och tryck Sök — hela det sparade arkivet söks, " +
        "utan att något hämtas från Munskänkarna."));
      return;
    }
    if (s === "loading") {
      status.append(el("p", "count", more ? "Hämtar fler…" : "Söker…"));
      if (!more) results.replaceChildren();
      return;
    }
    if (s === "error") {
      results.replaceChildren();
      const box = el("div", "notice error");
      box.setAttribute("role", "alert");
      box.append(el("strong", null, "Sökningen misslyckades"), document.createElement("br"),
        document.createTextNode(error));
      status.append(box);
      return;
    }

    // done
    const res = response;
    if (res.total === 0 || res.wines.length === 0) {
      results.replaceChildren();
      status.append(el("p", "notice", res.total === 0 ? emptyText(res) : countText(res)));
      status.append(...freshnessLines(res));
      return;
    }
    status.append(el("p", "count", countText(res)));
    status.append(...freshnessLines(res));
    results.replaceChildren(...res.wines.map(wineRow));

    if (res.truncated) {
      const limit = (this._request && this._request.limit) || res.returned;
      if (limit < MAX_LIMIT) {
        const btn = el("button", null, "Visa fler");
        btn.type = "button";
        btn.id = "showmore";
        btn.addEventListener("click", () => this._showMore());
        morebar.append(btn);
      } else {
        morebar.append(el("p", "muted",
          `Det finns fler träffar än de ${MAX_LIMIT} som kan visas. ` +
          "Förfina filtren för att se resten."));
      }
    }
  }
}

// ---------------------------------------------------------------------------
// DOM helpers — scraped text only ever goes in through textContent.
// ---------------------------------------------------------------------------

function el(tag, cls, content) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (content !== undefined && content !== null) node.textContent = content;
  return node;
}

function input(type, name, attrs = {}) {
  const node = document.createElement("input");
  node.type = type;
  node.name = name;
  node.id = name;
  for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
  return node;
}

function select(name, options) {
  const node = document.createElement("select");
  node.name = name;
  node.id = name;
  for (const [value, label] of options) {
    const option = document.createElement("option");
    option.value = value;
    option.textContent = label;
    node.append(option);
  }
  return node;
}

function field(label, control) {
  const node = el("label", "field");
  node.append(document.createTextNode(label), control);
  return node;
}

function chips(legend, name, options) {
  const set = document.createElement("fieldset");
  set.dataset.name = name;
  set.append(el("legend", null, legend));
  const wrap = el("div", "chips");
  for (const [value, label] of options) {
    const chip = el("label", "chip");
    const box = document.createElement("input");
    box.type = "checkbox";
    box.name = name;
    box.value = value;
    chip.append(box, el("span", null, label));
    wrap.append(chip);
  }
  set.append(wrap);
  return set;
}

function checked(form, name) {
  return [...form.querySelectorAll(`input[type=checkbox][name="${name}"]`)]
    .filter((b) => b.checked)
    .map((b) => b.value);
}

function freshnessLines(res) {
  const categories = res.categories || {};
  const criteria = res.criteria || {};
  // Every category the search covered — not only those with rows on screen,
  // so a category that failed to refresh is reported even when none of its
  // wines matched or made the first page.
  const named = criteria.kinds && criteria.kinds.length ? criteria.kinds : null;
  const kinds = named || Object.keys(categories);
  const lines = [];
  for (const kind of kinds) {
    const c = categories[kind];
    if (!c) continue;
    const when = fmtTimestamp(c.last_checked);
    const label = c.kind_label || kind;
    if (c.stale) {
      lines.push(el("p", "muted warn",
        `⚠ ${label}: visar sparade resultat` +
        (when ? `, senast kontrollerad ${when}.` : ", aldrig kontrollerad.")));
    } else if (when) {
      lines.push(el("p", "muted", `${label} kontrollerad ${when}.`));
    }
  }
  return lines;
}

function wineRow(w) {
  const li = el("li", "wine");
  li.dataset.id = text(w.id);

  li.append(el("span", "rank", isNum(w.rank) ? `${w.rank}.` : DASH));

  const title = el("div", "name", text(w.name || w.full_name));
  const vintage = el("span", "vintage", isNum(w.vintage) ? String(w.vintage) : DASH);
  vintage.title = "Årgång";
  title.append(document.createTextNode(" "), vintage);
  li.append(title);

  const details = el("div", "details");
  const origin = [w.region, w.country].filter((v) => v && String(v).trim()).join(", ");
  const parts = [
    text(w.producer),
    origin || DASH,
    text(w.kind_label || w.kind),
    `släppt ${text(w.release_date)}`,
  ];
  if (isNum(w.release_rank)) parts.push(`plats ${w.release_rank} i släppet`);
  details.textContent = parts.join(" · ");

  const score = el("div", "score", fmtScore(w.score));
  score.title = "Betyg";

  const line2 = el("div", "line2");
  const price = el("span", "price", fmtPrice(w.price));
  price.title = "Pris";
  const valueCell = el("span", "value");
  const label = w.value_label || VALUE_LABELS[w.value] || null;
  const value = el("span", w.value === "fynd" ? "badge fynd" : "badge",
    w.value === "fynd" ? `★ ${label || "Fynd"}` : (label || DASH));
  value.title = "Prisvärdhet";
  valueCell.append(value);
  if (w.category_stale) {
    const stale = el("span", "badge stale", "Sparat resultat");
    const when = fmtTimestamp(w.category_last_checked);
    stale.title = when
      ? `Kategorin kunde inte uppdateras; senast kontrollerad ${when}`
      : "Kategorin har inte kunnat kontrolleras";
    valueCell.append(stale);
  }
  line2.append(price, valueCell);
  li.append(score, line2, details);

  if (typeof w.tasting_note === "string" && w.tasting_note.trim()) {
    li.append(el("p", "note", w.tasting_note));
  }
  const links = el("div", "links");
  const sb = safeUrl(w.url);
  const mk = safeUrl(w.review_url);
  if (sb) links.append(link(sb, "Systembolaget"));
  if (mk) links.append(link(mk, "Munskänkarna"));
  li.append(links);
  return li;
}

function link(href, label) {
  const a = el("a", null, label);
  a.href = href;
  a.target = "_blank";
  a.rel = "noopener noreferrer";
  return a;
}

MunskankarnaSearchCard.helpers = {
  fmtScore, fmtPrice, countText, emptyText, unwrap, errorText, safeUrl, splitList,
  entryOptions,
};

function register() {
  // `customElements` is looked up now, not when the module loaded: see below.
  if (customElements.get(CARD_TYPE)) return;
  customElements.define(CARD_TYPE, MunskankarnaSearchCard);
  window.customCards = window.customCards || [];
  window.customCards.push({
    type: CARD_TYPE,
    name: "Munskänkarna – Sök viner",
    description: "Sök i hela det sparade arkivet med munskankarna.search_wines.",
  });
}

// Loaded as an extra frontend module, this file can run before Home
// Assistant's app bundle. That bundle replaces window.customElements with a
// scoped-registry polyfill, and a card defined on the native registry before
// then is invisible to Lovelace ("Custom element doesn't exist"). So on a
// Home Assistant page whose app has not started yet, wait for it.
if (document.querySelector("home-assistant") && !customElements.get("home-assistant")) {
  customElements.whenDefined("home-assistant").then(register);
} else {
  register();
}
