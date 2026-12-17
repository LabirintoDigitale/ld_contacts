"""LD Contacts: la rubrica del telefono (app NaviSIP) dentro Home Assistant, nei due sensi.

Il telefono manda i contatti che sono cambiati e le foto quando cambiano (API /api/ld_contacts/...).
Le modifiche fatte qui con il servizio ld_contacts.update_contact tornano sul telefono al giro successivo.
Non si creano né si cancellano contatti da Home Assistant: quelli li decide il telefono.
"""

from __future__ import annotations

import logging
import re
import time
from pathlib import Path
from typing import Any

import voluptuous as vol
from aiohttp import web

from homeassistant import config_entries
from homeassistant.components import panel_custom, websocket_api
from homeassistant.components.http import HomeAssistantView, StaticPathConfig
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.storage import Store

DOMAIN = "ld_contacts"
_LOGGER = logging.getLogger(__name__)

# Nessuna opzione in configuration.yaml: basta la riga «ld_contacts:».
CONFIG_SCHEMA = cv.empty_config_schema(DOMAIN)

STORE_VERSION = 1
SERVICE_UPDATE = "update_contact"
# id del contatto nel telefono: sono numeri (l'id grezzo della rubrica Android)
ID_RE = re.compile(r"^\d{1,20}$")
MAX_PHOTO_BYTES = 2_000_000
PANEL_URL_PATH = "ld_contacts"
PANEL_URL_PATH_JS = "/ld_contacts_panel/ld-contacts-panel.js"
PANEL_VERSION = "1.0.2"

UPDATE_SCHEMA = vol.Schema(
    {
        vol.Required("id"): cv.string,
        vol.Required("data"): dict,
    }
)


def _now_ms() -> int:
    return int(time.time() * 1000)


def _write_photo(path: Path, body: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(body)


def _remove_photos(paths: list[Path]) -> None:
    """Toglie le foto che esistono; una sola chiamata per tutta la sincronizzazione."""
    for path in paths:
        if path.exists():
            path.unlink(missing_ok=True)


class LdContacts:
    """Stato condiviso: i contatti (id del telefono -> dati), salvati nello storage di Home Assistant.

    Ogni contatto: {"data": {...}, "rev": ms, "origin": "phone" | "ha", "photo": bool}.
    «rev» è l'ora dell'ultima modifica (del telefono, o di Home Assistant se origin è "ha").
    """

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self.store: Store = Store(hass, STORE_VERSION, DOMAIN)
        self.contacts: dict[str, dict[str, Any]] = {}
        self.photo_dir = Path(hass.config.path(DOMAIN, "photos"))
        self.last_sync = ""

    async def async_load(self) -> None:
        stored = await self.store.async_load() or {}
        self.contacts = stored.get("contacts", {})

    async def async_save(self) -> None:
        await self.store.async_save({"contacts": self.contacts})
        self.publish_state()

    def photo_path(self, cid: str) -> Path:
        return self.photo_dir / f"{cid}.jpg"

    def publish_state(self) -> None:
        ha_edits = sum(1 for c in self.contacts.values() if c.get("origin") == "ha")
        self.hass.states.async_set(
            f"sensor.{DOMAIN}",
            str(len(self.contacts)),
            {
                "friendly_name": "Contatti LD",
                "icon": "mdi:contacts",
                "modifiche_da_ha": ha_edits,
                "ultima_sincronizzazione": self.last_sync,
                "con_foto": sum(1 for c in self.contacts.values() if c.get("photo")),
            },
        )


class _LdView(HomeAssistantView):
    requires_auth = True

    def __init__(self, data: LdContacts) -> None:
        self.data = data


class PushView(_LdView):
    """POST /api/ld_contacts/push: i contatti cambiati e l'elenco completo degli id del telefono."""

    url = "/api/ld_contacts/push"
    name = "api:ld_contacts:push"

    async def post(self, request: web.Request) -> web.Response:
        body = await request.json()
        data = self.data
        ids = {str(i) for i in body.get("ids", []) if ID_RE.match(str(i))}
        no_photo: list[Path] = []

        for item in body.get("contacts", []):
            cid = str(item.get("id", ""))
            if not ID_RE.match(cid):
                continue
            rev = int(item.get("rev", 0))
            old = data.contacts.get(cid)
            if old and old.get("origin") == "ha" and old.get("rev", 0) > rev:
                # modificato in Home Assistant dopo: resta la versione di Home Assistant
                continue
            has_photo = bool(item.get("photo"))
            data.contacts[cid] = {
                "data": item.get("data", {}),
                "rev": rev,
                "origin": "phone",
                "photo": has_photo,
            }
            if not has_photo:
                no_photo.append(data.photo_path(cid))

        # cancellati sul telefono: via anche qui. Senza elenco (vuoto) non cancello niente.
        if ids:
            for cid in [c for c in data.contacts if c not in ids]:
                del data.contacts[cid]
                no_photo.append(data.photo_path(cid))

        if no_photo:
            await data.hass.async_add_executor_job(_remove_photos, no_photo)

        data.last_sync = time.strftime("%Y-%m-%d %H:%M:%S")
        await data.async_save()
        return self.json({"ok": True, "contacts": len(data.contacts)})


class ChangesView(_LdView):
    """GET /api/ld_contacts/changes?since=ms: le modifiche fatte in Home Assistant dopo quel momento."""

    url = "/api/ld_contacts/changes"
    name = "api:ld_contacts:changes"

    async def get(self, request: web.Request) -> web.Response:
        try:
            since = int(request.query.get("since", "0"))
        except ValueError:
            since = 0
        out = [
            {"id": cid, "rev": c.get("rev", 0), "data": c.get("data", {})}
            for cid, c in self.data.contacts.items()
            if c.get("origin") == "ha" and c.get("rev", 0) > since
        ]
        return self.json({"contacts": out, "now": _now_ms()})


class PhotoView(_LdView):
    """GET e PUT /api/ld_contacts/photo/{cid}: la foto JPEG di un contatto (si legge solo con il token)."""

    url = "/api/ld_contacts/photo/{cid}"
    name = "api:ld_contacts:photo"

    async def get(self, request: web.Request, cid: str) -> web.Response:
        if not ID_RE.match(cid):
            return web.Response(status=400)
        path = self.data.photo_path(cid)
        hass = self.data.hass
        if not await hass.async_add_executor_job(path.exists):
            return web.Response(status=404)
        body = await hass.async_add_executor_job(path.read_bytes)
        return web.Response(body=body, content_type="image/jpeg")

    async def put(self, request: web.Request, cid: str) -> web.Response:
        if not ID_RE.match(cid):
            return web.Response(status=400)
        if cid not in self.data.contacts:
            # una foto si associa solo a un contatto che c'è nel telefono
            return web.Response(status=404)
        body = await request.read()
        if not body:
            return web.Response(status=400)
        if len(body) > MAX_PHOTO_BYTES:
            return web.Response(status=413)
        await self.data.hass.async_add_executor_job(_write_photo, self.data.photo_path(cid), body)
        # il contatto può essere sparito nel frattempo (sync dal telefono): in quel caso non c'è niente da aggiornare
        contact = self.data.contacts.get(cid)
        if contact is not None and not contact.get("photo"):
            contact["photo"] = True
            await self.data.async_save()  # salva e aggiorna il sensore (con_foto)
        return self.json({"ok": True})


def _display_name(d: dict[str, Any]) -> str:
    if d.get("name"):
        return str(d["name"])
    full = " ".join(str(p) for p in (d.get("given"), d.get("family")) if p)
    return full or "(senza nome)"


@websocket_api.websocket_command({vol.Required("type"): "ld_contacts/list"})
@callback
def ws_list(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict) -> None:
    """Elenco dei contatti per il pannello laterale, in ordine di nome."""
    data: LdContacts = hass.data[DOMAIN]
    rows = []
    for cid, c in data.contacts.items():
        d = c.get("data", {})
        rows.append(
            {
                "id": cid,
                "name": _display_name(d),
                "phones": [p.get("number", "") for p in d.get("phones", []) if isinstance(p, dict)],
                "emails": [e.get("address", "") for e in d.get("emails", []) if isinstance(e, dict)],
                "company": d.get("company", ""),
                "photo": bool(c.get("photo")),
                "origin": c.get("origin", "phone"),
                "data": d,
            }
        )
    rows.sort(key=lambda r: r["name"].casefold())
    connection.send_result(msg["id"], {"contacts": rows, "last_sync": data.last_sync})


async def _async_register_panel(hass: HomeAssistant) -> None:
    """Voce «Contatti LD» nella barra laterale. Un errore qui non deve fermare l'integrazione."""
    try:
        websocket_api.async_register_command(hass, ws_list)
        await hass.http.async_register_static_paths(
            [
                StaticPathConfig(
                    PANEL_URL_PATH_JS,
                    str(Path(__file__).parent / "frontend" / "ld-contacts-panel.js"),
                    False,
                )
            ]
        )
        await panel_custom.async_register_panel(
            hass,
            webcomponent_name="ld-contacts-panel",
            frontend_url_path=PANEL_URL_PATH,
            module_url=f"{PANEL_URL_PATH_JS}?v={PANEL_VERSION}",
            sidebar_title="Contatti LD",
            sidebar_icon="mdi:contacts",
            require_admin=False,
        )
    except Exception:  # noqa: BLE001
        _LOGGER.exception("LD Contacts: pannello laterale non registrato")


async def _async_setup_once(hass: HomeAssistant) -> None:
    """Carica i contatti salvati e registra API, pannello e servizio. Si chiama una sola volta."""
    data = LdContacts(hass)
    await data.async_load()
    hass.data[DOMAIN] = data

    hass.http.register_view(PushView(data))
    hass.http.register_view(ChangesView(data))
    hass.http.register_view(PhotoView(data))
    await _async_register_panel(hass)

    async def handle_update(call: ServiceCall) -> None:
        cid = str(call.data["id"])
        old = data.contacts.get(cid)
        if old is None:
            raise HomeAssistantError(
                f"Contatto {cid} non trovato: si modificano solo i contatti che ci sono nel telefono"
            )
        # i campi passati sostituiscono quelli di prima (le liste, come «phones», vanno passate per intero)
        merged = {**old.get("data", {}), **call.data["data"]}
        data.contacts[cid] = {
            "data": merged,
            "rev": _now_ms(),
            "origin": "ha",
            "photo": old.get("photo", False),
        }
        await data.async_save()

    hass.services.async_register(DOMAIN, SERVICE_UPDATE, handle_update, schema=UPDATE_SCHEMA)


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    """Con la riga «ld_contacts:» nel configuration.yaml avvia la configurazione, se non è già fatta."""
    if DOMAIN in config:
        hass.async_create_task(
            hass.config_entries.flow.async_init(
                DOMAIN, context={"source": config_entries.SOURCE_IMPORT}, data={}
            )
        )
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Attiva LD Contacts dalla voce creata in «Aggiungi integrazione»."""
    if DOMAIN not in hass.data:
        await _async_setup_once(hass)
    hass.data[DOMAIN].publish_state()
    _LOGGER.info("LD Contacts pronto: %d contatti", len(hass.data[DOMAIN].contacts))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Alla disattivazione toglie il sensore; API e pannello restano registrati fino al riavvio."""
    hass.states.async_remove(f"sensor.{DOMAIN}")
    return True
