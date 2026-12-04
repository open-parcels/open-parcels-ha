// The Open Parcels sidebar item: gets a proxy session from Home Assistant (an HttpOnly cookie
// scoped to the proxy path, see sidebar.py), then shows the web UI through that proxy in a frame.
// The session lasts 15 minutes; it is renewed every 5 while the panel is open.

const RENEW_MS = 5 * 60 * 1000;

class OpenParcelsPanel extends HTMLElement {
  constructor() {
    super();
    this._hass = undefined;
    this._panel = undefined;
    this._narrow = false;
    this._timer = undefined;
    this._frame = undefined;
    this._menu = undefined;
    this._renew = this._renew.bind(this);
    const root = this.attachShadow({ mode: "open" });
    root.innerHTML = `
      <style>
        /* Home Assistant gives a custom panel no height of its own: fill the viewport. */
        :host { display: flex; flex-direction: column; height: 100vh; height: 100dvh; }
        header { display: none; align-items: center; height: 56px; padding: 0 4px;
          background: var(--app-header-background-color); color: var(--app-header-text-color); }
        :host([narrow]) header { display: flex; }
        iframe { flex: 1; min-height: 0; width: 100%; border: 0; display: block; }
        p { padding: 16px; color: var(--error-color); }
      </style>
      <header></header>`;
  }

  set hass(hass) {
    this._hass = hass;
    if (this._menu !== undefined) this._menu.hass = hass;
    this._start();
  }

  set panel(panel) {
    this._panel = panel;
    this._start();
  }

  set narrow(narrow) {
    this._narrow = narrow;
    this.toggleAttribute("narrow", narrow);
    if (this._menu !== undefined) this._menu.narrow = narrow;
  }

  connectedCallback() {
    this._start();
  }

  disconnectedCallback() {
    if (this._timer !== undefined) {
      clearInterval(this._timer);
      this._timer = undefined;
    }
  }

  /** Renews the session; the frame is added after the first one that works. */
  async _renew() {
    try {
      await this._hass.callApi("POST", this._panel.config.session_api);
    } catch (err) {
      this._showError(err);
      return;
    }
    this.shadowRoot.querySelector("p")?.remove();
    if (this._frame === undefined) {
      this._frame = document.createElement("iframe");
      this._frame.title = this._panel.title ?? "Open Parcels";
      this._frame.allow = "geolocation";
      this._frame.src = this._panel.config.ui_path;
      this.shadowRoot.append(this._frame);
    }
  }

  async _start() {
    if (this._hass === undefined || this._panel === undefined || !this.isConnected) return;
    if (this._timer !== undefined) return;
    this._timer = setInterval(this._renew, RENEW_MS);
    if (this._menu === undefined) {
      // Home Assistant's own menu button, so the sidebar can be opened on a phone.
      this._menu = document.createElement("ha-menu-button");
      this._menu.hass = this._hass;
      this._menu.narrow = this._narrow;
      this.shadowRoot.querySelector("header").append(this._menu);
    }
    await this._renew();
  }

  _showError(err) {
    const message = document.createElement("p");
    message.textContent = err?.body?.message ?? err?.message ?? String(err);
    this.shadowRoot.querySelector("p")?.remove();
    this.shadowRoot.append(message);
  }
}

customElements.define("open-parcels-panel", OpenParcelsPanel);
