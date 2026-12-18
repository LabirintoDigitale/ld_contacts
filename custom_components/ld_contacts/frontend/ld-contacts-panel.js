// Pannello «Contatti LD» nella barra laterale di Home Assistant.
// Elenco dei contatti del telefono (app NaviSIP), ricerca e dettaglio del contatto selezionato.
// Nessun build: un custom element semplice. Tutti i testi arrivano dal websocket e vengono
// inseriti con textContent, quindi non vengono mai interpretati come HTML.

const STYLE = `
  :host { display: block; height: 100%; box-sizing: border-box; }
  .page { padding: 16px; color: var(--primary-text-color); font-family: var(--paper-font-body1_-_font-family, sans-serif); }
  .top { display: flex; align-items: center; justify-content: space-between; gap: 12px; margin: 8px 0 16px; }
  h1 { font-size: 22px; font-weight: 400; margin: 0; }
  .sync { font-size: 13px; color: var(--secondary-text-color); margin-left: 8px; }
  .icon-btn { border: 0; background: none; cursor: pointer; color: var(--primary-text-color); padding: 8px; border-radius: 50%; display: flex; }
  .icon-btn:hover { background: var(--secondary-background-color); }
  .grid { display: grid; grid-template-columns: minmax(240px, 340px) 1fr; gap: 16px; }
  @media (max-width: 760px) { .grid { grid-template-columns: 1fr; } }
  .card { background: var(--card-background-color, #fff); border-radius: 12px; box-shadow: var(--ha-card-box-shadow, none); overflow: hidden; margin-bottom: 16px; }
  .card h2 { font-size: 16px; font-weight: 500; margin: 0; padding: 14px 16px; border-bottom: 1px solid var(--divider-color); }
  .search { width: 100%; box-sizing: border-box; padding: 10px 16px; border: 0; border-bottom: 1px solid var(--divider-color); font: inherit; background: var(--card-background-color); color: inherit; outline: none; }
  .row { display: block; width: 100%; padding: 10px 16px; border: 0; background: none; color: inherit; cursor: pointer; text-align: left; border-bottom: 1px solid var(--divider-color); font: inherit; }
  .row:hover { background: var(--secondary-background-color); }
  .row.active { background: var(--primary-color); color: var(--text-primary-color, #fff); }
  .row .meta { display: block; font-size: 12px; opacity: 0.75; margin-top: 2px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .detail { padding: 16px; display: grid; gap: 14px; }
  .detail h3 { font-size: 20px; font-weight: 400; margin: 0; }
  .field { display: grid; gap: 4px; }
  .field .label { font-size: 12px; text-transform: uppercase; letter-spacing: .03em; color: var(--secondary-text-color); }
  .field .value { font-size: 14px; }
  .tag { display: inline-block; font-size: 12px; padding: 2px 8px; border-radius: 12px; background: var(--secondary-background-color); margin-left: 6px; }
  .empty { padding: 24px 16px; color: var(--secondary-text-color); }
  .error { padding: 16px; color: var(--error-color, #b00020); }
  [hidden] { display: none !important; }
`;

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = String(text);
  return node;
}

function field(label, value) {
  const wrap = el("div", "field");
  wrap.appendChild(el("span", "label", label));
  wrap.appendChild(el("span", "value", value));
  return wrap;
}

class LdContactsPanel extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._hass = null;
    this._built = false;
    this._contacts = [];
    this._lastSync = "";
    this._selected = null;
    this._query = "";
    this._loading = false;
    this._error = "";
  }

  set hass(hass) {
    this._hass = hass;
    if (!this._loaded && !this._loading) this._load();
  }

  set narrow(value) {
    this._narrow = value;
  }

  connectedCallback() {
    this._build();
    this._render();
    if (this._hass && !this._loaded && !this._loading) this._load();
  }

  _build() {
    if (this._built) return;
    this._built = true;
    const style = document.createElement("style");
    style.textContent = STYLE;
    this.shadowRoot.appendChild(style);

    this._page = el("div", "page");
    this.shadowRoot.appendChild(this._page);

    const top = el("div", "top");
    const title = el("div");
    title.style.display = "flex";
    title.style.alignItems = "baseline";
    title.appendChild(el("h1", null, "Contatti LD"));
    this._syncLabel = el("span", "sync", "");
    title.appendChild(this._syncLabel);
    top.appendChild(title);

    const refresh = el("button", "icon-btn");
    refresh.title = "Aggiorna";
    refresh.setAttribute("aria-label", "Aggiorna");
    const icon = document.createElement("ha-icon");
    icon.setAttribute("icon", "mdi:refresh");
    refresh.appendChild(icon);
    refresh.addEventListener("click", () => this._load());
    top.appendChild(refresh);
    this._page.appendChild(top);

    this._body = el("div");
    this._page.appendChild(this._body);
  }

  async _load() {
    if (!this._hass) return;
    this._loading = true;
    try {
      const res = await this._hass.callWS({ type: "ld_contacts/list" });
      this._contacts = res.contacts || [];
      this._lastSync = res.last_sync || "";
      this._user = res.utente || "";
      this._loaded = true;
      this._error = "";
    } catch (err) {
      this._error = (err && err.message) || "Impossibile leggere i contatti.";
    } finally {
      this._loading = false;
      this._render();
    }
  }

  _filtered() {
    const q = this._query.trim().toLowerCase();
    if (!q) return this._contacts;
    return this._contacts.filter((c) => {
      const haystack = [c.name, c.company, ...(c.phones || []), ...(c.emails || [])].join(" ").toLowerCase();
      return haystack.includes(q);
    });
  }

  _render() {
    if (!this._built) return;
    const who = this._user ? `rubrica di ${this._user}` : "";
    const when = this._lastSync ? `ultima sincronizzazione ${this._lastSync}` : "";
    this._syncLabel.textContent = [who, when].filter(Boolean).join(" · ");
    this._body.textContent = "";

    if (this._error) {
      this._body.appendChild(el("div", "card error", this._error));
      return;
    }
    if (!this._loaded) {
      this._body.appendChild(el("div", "card empty", "Caricamento…"));
      return;
    }
    if (!this._contacts.length) {
      this._body.appendChild(el("div", "card empty", "Nessun contatto. Attiva la rubrica nell'app NaviSIP."));
      return;
    }

    const shown = this._filtered();
    if (!shown.some((c) => c.id === this._selected)) {
      this._selected = shown.length ? shown[0].id : null;
    }
    const selected = shown.find((c) => c.id === this._selected) || null;

    const grid = el("div", "grid");

    const listCard = el("div", "card");
    listCard.appendChild(el("h2", null, `Contatti (${shown.length})`));
    const search = document.createElement("input");
    search.type = "search";
    search.className = "search";
    search.placeholder = "Cerca per nome, numero o email";
    search.value = this._query;
    search.addEventListener("input", () => {
      this._query = search.value;
      this._render();
      const again = this.shadowRoot.querySelector(".search");
      if (again) {
        again.focus();
        again.setSelectionRange(again.value.length, again.value.length);
      }
    });
    listCard.appendChild(search);

    if (!shown.length) {
      listCard.appendChild(el("div", "empty", "Nessun risultato."));
    }
    for (const c of shown) {
      const btn = el("button", "row" + (c.id === this._selected ? " active" : ""));
      btn.appendChild(document.createTextNode(c.name));
      btn.appendChild(el("span", "meta", c.phones.length ? c.phones.join(" · ") : "(nessun numero)"));
      btn.addEventListener("click", () => {
        this._selected = c.id;
        this._render();
      });
      listCard.appendChild(btn);
    }
    grid.appendChild(listCard);

    const detailCard = el("div", "card");
    detailCard.appendChild(el("h2", null, selected ? "Dettaglio" : "Dettagli"));
    if (selected) {
      const box = el("div", "detail");
      const head = el("h3", null, selected.name);
      if (selected.origin === "ha") head.appendChild(el("span", "tag", "modificato in HA"));
      box.appendChild(head);
      box.appendChild(field("Telefoni", selected.phones.join("\n") || "—"));
      box.appendChild(field("Email", selected.emails.join("\n") || "—"));
      if (selected.company) box.appendChild(field("Azienda", selected.company));
      box.appendChild(field("Provenienza", (selected.sources || []).join(", ") || "—"));
      box.appendChild(field("Foto", selected.photo ? "sì" : "no"));
      box.appendChild(field("ID telefono", selected.id));
      detailCard.appendChild(box);
    }
    grid.appendChild(detailCard);

    this._body.appendChild(grid);
  }
}

if (!customElements.get("ld-contacts-panel")) {
  customElements.define("ld-contacts-panel", LdContactsPanel);
}
