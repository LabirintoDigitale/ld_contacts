"""LD Contacts: la rubrica del telefono (app NaviSIP) dentro Home Assistant, nei due sensi.

Ogni rubrica appartiene a un utente di Home Assistant: l'utente è quello del token con cui l'app
sincronizza (API /api/ld_contacts/...). Ogni utente vede solo la sua rubrica.
Le modifiche fatte con il servizio ld_contacts.update_contact tornano sul telefono al giro successivo.
Non si creano né si cancellano contatti da Home Assistant: quelli li decide il telefono.
L'app manda anche la sua lista nera (numeri bloccati): si vede nel pannello, sezione «Lista nera»,
e in sensor.ld_contacts_lista_nera (attributo «numeri»), utile per automazioni o per il centralino.
Conserva anche i backup delle impostazioni di NaviSIP (/api/ld_contacts/backups): l'app li manda già
cifrati con una password che Home Assistant non conosce, e ogni utente vede solo i suoi.
"""

from __future__ import annotations

import json
import logging
import re
import shutil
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

# Resta 1: cambiarla senza una funzione di migrazione fa fallire il caricamento dello storage.
# La forma dei dati (contatti per utente) si riconosce dal contenuto, vedi LdContacts.async_load.
STORE_VERSION = 1
# contatti salvati dalla versione 1 (senza utente): vanno al primo utente che sincronizza
LEGACY_OWNER = "_legacy"
SERVICE_UPDATE = "update_contact"
# id del contatto nel telefono: sono numeri (l'id grezzo della rubrica Android)
ID_RE = re.compile(r"^\d{1,20}$")
# numero della lista nera: cifre, con eventuale + davanti (spazi e trattini si tolgono)
NUMBER_RE = re.compile(r"^\+?\d{3,20}$")
MAX_BLOCKED = 5000
MAX_PHOTO_BYTES = 2_000_000
# backup delle impostazioni di NaviSIP: quanti se ne tengono per utente e quanto può essere grande uno
MAX_BACKUPS = 5
MAX_BACKUP_BYTES = 60_000_000
# il file comincia sempre così (vedi Backup.kt in NaviSIP): si rifiuta tutto il resto
BACKUP_MAGIC = b"NSB1"
# id del backup: l'ora in cui è arrivato, in millisecondi
BACKUP_ID_RE = re.compile(r"^\d{13}$")
PANEL_URL_PATH = "ld_contacts"
PANEL_URL_PATH_JS = "/ld_contacts_panel/ld-contacts-panel.js"
# la versione del pannello è quella del manifest: cambia con ogni release, così il browser non tiene il pannello vecchio
PANEL_VERSION = json.loads((Path(__file__).parent / "manifest.json").read_text(encoding="utf-8"))["version"]

UPDATE_SCHEMA = vol.Schema(
    {
        vol.Required("id"): cv.string,
        # utente a cui appartiene la rubrica; se manca si usa l'utente che chiama il servizio
        vol.Optional("user"): cv.string,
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


def _remove_photo_dirs(dirs: list[Path]) -> None:
    for folder in dirs:
        if folder.exists():
            shutil.rmtree(folder, ignore_errors=True)


def _move_dir(src: Path, dst: Path) -> None:
    if src.exists() and not dst.exists():
        src.rename(dst)


def _list_backups(folder: Path) -> list[dict[str, Any]]:
    """I backup di una cartella, dal più recente. Le descrizioni sono nel file .json accanto."""
    out = []
    for path in folder.glob("*.nsb"):
        if not BACKUP_ID_RE.match(path.stem):
            continue
        try:
            info = json.loads(path.with_suffix(".json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            info = {}
        out.append(
            {
                "id": path.stem,
                "time": int(path.stem),
                "size": path.stat().st_size,
                "device": str(info.get("device", "")),
                "version": str(info.get("version", "")),
            }
        )
    return sorted(out, key=lambda b: b["time"], reverse=True)


def _write_backup(folder: Path, body: bytes, info: dict[str, str]) -> str:
    """Salva un backup e toglie i più vecchi oltre MAX_BACKUPS."""
    folder.mkdir(parents=True, exist_ok=True)
    stamp = _now_ms()
    while (folder / f"{stamp}.nsb").exists():
        stamp += 1
    # prima su un file provvisorio: un'interruzione non lascia un backup a metà
    tmp = folder / f"{stamp}.tmp"
    tmp.write_bytes(body)
    (folder / f"{stamp}.json").write_text(json.dumps(info), encoding="utf-8")
    tmp.rename(folder / f"{stamp}.nsb")
    for old in _list_backups(folder)[MAX_BACKUPS:]:
        for suffix in ("nsb", "json"):
            (folder / f"{old['id']}.{suffix}").unlink(missing_ok=True)
    return str(stamp)


def _read_backup(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def _owner_id(request: web.Request) -> str | None:
    """L'utente di Home Assistant del token con cui arriva la richiesta."""
    user = request.get("hass_user")
    return user.id if user is not None else None


class LdContacts:
    """Stato condiviso: le rubriche per utente, salvate nello storage di Home Assistant.

    contacts: {id utente: {id del telefono: contatto}}
    Ogni contatto: {"data": {...}, "rev": ms, "origin": "phone" | "ha", "photo": bool}.
    «rev» è l'ora dell'ultima modifica (del telefono, o di Home Assistant se origin è "ha").
    """

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self.store: Store = Store(hass, STORE_VERSION, DOMAIN)
        self.contacts: dict[str, dict[str, dict[str, Any]]] = {}
        self.names: dict[str, str] = {}
        # lista nera per utente: [{"number": "+39...", "time": ms}]
        self.blocked: dict[str, list[dict[str, Any]]] = {}
        self.photo_root = Path(hass.config.path(DOMAIN, "photos"))
        self.backup_root = Path(hass.config.path(DOMAIN, "backups"))
        self.last_sync = ""

    async def async_load(self) -> None:
        stored = await self.store.async_load() or {}
        raw = stored.get("contacts", {})
        # formato della versione 1: un solo elenco di contatti, senza utente
        if raw and any(isinstance(v, dict) and "data" in v for v in raw.values()):
            raw = {LEGACY_OWNER: raw}
        self.contacts = raw
        self.names = stored.get("names", {})
        self.blocked = stored.get("blocked", {})

    async def async_save(self) -> None:
        await self.store.async_save(
            {"contacts": self.contacts, "names": self.names, "blocked": self.blocked}
        )
        self.publish_state()

    def of(self, owner: str) -> dict[str, dict[str, Any]]:
        """La rubrica di un utente (vuota se non ne ha ancora)."""
        return self.contacts.setdefault(owner, {})

    def adopt_legacy(self, owner: str) -> bool:
        """Dalla versione 1: la rubrica senza utente passa al primo utente che sincronizza."""
        if LEGACY_OWNER in self.contacts and owner != LEGACY_OWNER and not self.contacts.get(owner):
            self.contacts[owner] = self.contacts.pop(LEGACY_OWNER)
            return True
        return False

    def photo_path(self, owner: str, cid: str) -> Path:
        return self.photo_root / owner / f"{cid}.jpg"

    def owners(self) -> list[tuple[str, str]]:
        """Utenti con una rubrica: (id, nome da mostrare con il numero di contatti)."""
        out = []
        for owner in sorted(set(self.contacts) | set(self.names) | set(self.blocked)):
            if owner == LEGACY_OWNER:
                label = "Senza utente (versione precedente)"
            else:
                label = self.names.get(owner) or owner
            count = len(self.contacts.get(owner, {}))
            jail = len(self.blocked.get(owner, []))
            extra = f", {jail} in lista nera" if jail else ""
            out.append((owner, f"{label} ({count} contatti{extra})"))
        return sorted(out, key=lambda item: item[1].casefold())

    async def async_clear(self, owners: list[str]) -> int:
        """Cancella da Home Assistant le rubriche scelte. Non tocca il telefono: al sync può rimandarle."""
        removed = 0
        for owner in owners:
            removed += len(self.contacts.pop(owner, {}))
            self.names.pop(owner, None)
            self.blocked.pop(owner, None)
        await self.hass.async_add_executor_job(
            _remove_photo_dirs, [self.photo_root / owner for owner in owners]
        )
        await self.async_save()
        return removed

    def publish_state(self) -> None:
        everyone = [c for mine in self.contacts.values() for c in mine.values()]
        self.hass.states.async_set(
            f"sensor.{DOMAIN}",
            str(len(everyone)),
            {
                "friendly_name": "Contatti LD",
                "icon": "mdi:contacts",
                "modifiche_da_ha": sum(1 for c in everyone if c.get("origin") == "ha"),
                "ultima_sincronizzazione": self.last_sync,
                "con_foto": sum(1 for c in everyone if c.get("photo")),
                "utenti": sum(1 for mine in self.contacts.values() if mine),
                "lista_nera": len(self.all_blocked()),
            },
        )
        numbers = self.all_blocked()
        self.hass.states.async_set(
            f"sensor.{DOMAIN}_lista_nera",
            str(len(numbers)),
            {
                "friendly_name": "Contatti LD lista nera",
                "icon": "mdi:phone-cancel",
                "numeri": numbers,
                "ultima_sincronizzazione": self.last_sync,
            },
        )

    def all_blocked(self) -> list[str]:
        """Tutti i numeri bloccati, di tutti gli utenti, senza doppioni."""
        return sorted({b["number"] for mine in self.blocked.values() for b in mine if b.get("number")})


class _LdView(HomeAssistantView):
    requires_auth = True

    def __init__(self, data: LdContacts) -> None:
        self.data = data


class PushView(_LdView):
    """POST /api/ld_contacts/push: i contatti cambiati e l'elenco completo degli id del telefono."""

    url = "/api/ld_contacts/push"
    name = "api:ld_contacts:push"

    async def post(self, request: web.Request) -> web.Response:
        owner = _owner_id(request)
        if owner is None:
            return web.Response(status=401)
        data = self.data
        data.names[owner] = request["hass_user"].name or ""
        if data.adopt_legacy(owner):
            await data.hass.async_add_executor_job(
                _move_dir, data.photo_root / LEGACY_OWNER, data.photo_root / owner
            )
        mine = data.of(owner)

        body = await request.json()
        ids = {str(i) for i in body.get("ids", []) if ID_RE.match(str(i))}
        no_photo: list[Path] = []

        for item in body.get("contacts", []):
            cid = str(item.get("id", ""))
            if not ID_RE.match(cid):
                continue
            rev = int(item.get("rev", 0))
            old = mine.get(cid)
            if old and old.get("origin") == "ha" and old.get("rev", 0) > rev:
                # modificato in Home Assistant dopo: resta la versione di Home Assistant
                continue
            has_photo = bool(item.get("photo"))
            mine[cid] = {
                "data": item.get("data", {}),
                "rev": rev,
                "origin": "phone",
                "photo": has_photo,
            }
            if not has_photo:
                no_photo.append(data.photo_path(owner, cid))

        # cancellati sul telefono: via anche qui. Senza elenco (vuoto) non cancello niente.
        if ids:
            for cid in [c for c in mine if c not in ids]:
                del mine[cid]
                no_photo.append(data.photo_path(owner, cid))

        if no_photo:
            await data.hass.async_add_executor_job(_remove_photos, no_photo)

        data.last_sync = time.strftime("%Y-%m-%d %H:%M:%S")
        await data.async_save()
        return self.json({"ok": True, "contacts": len(mine)})


class BlockedView(_LdView):
    """POST /api/ld_contacts/blocked: la lista nera intera del telefono, {"blocked": [{"number", "time"}]}."""

    url = "/api/ld_contacts/blocked"
    name = "api:ld_contacts:blocked"

    async def post(self, request: web.Request) -> web.Response:
        owner = _owner_id(request)
        if owner is None:
            return web.Response(status=401)
        try:
            body = await request.json()
        except ValueError:
            return web.Response(status=400)
        items = body.get("blocked") if isinstance(body, dict) else None
        if not isinstance(items, list):
            return web.Response(status=400)
        out: list[dict[str, Any]] = []
        seen: set[str] = set()
        for item in items[:MAX_BLOCKED]:
            if not isinstance(item, dict):
                continue
            number = re.sub(r"[\s\-./()]", "", str(item.get("number", "")))
            if not NUMBER_RE.match(number) or number in seen:
                continue
            seen.add(number)
            try:
                when = int(item.get("time", 0))
            except (TypeError, ValueError):
                when = 0
            out.append({"number": number, "time": when})
        out.sort(key=lambda b: b["time"], reverse=True)
        data = self.data
        data.names[owner] = request["hass_user"].name or ""
        data.blocked[owner] = out
        data.last_sync = time.strftime("%Y-%m-%d %H:%M:%S")
        await data.async_save()
        return self.json({"ok": True, "blocked": len(out)})


class ChangesView(_LdView):
    """GET /api/ld_contacts/changes?since=ms: le modifiche fatte in Home Assistant dopo quel momento."""

    url = "/api/ld_contacts/changes"
    name = "api:ld_contacts:changes"

    async def get(self, request: web.Request) -> web.Response:
        owner = _owner_id(request)
        if owner is None:
            return web.Response(status=401)
        try:
            since = int(request.query.get("since", "0"))
        except ValueError:
            since = 0
        out = [
            {"id": cid, "rev": c.get("rev", 0), "data": c.get("data", {})}
            for cid, c in self.data.of(owner).items()
            if c.get("origin") == "ha" and c.get("rev", 0) > since
        ]
        return self.json({"contacts": out, "now": _now_ms()})


class PhotoView(_LdView):
    """GET e PUT /api/ld_contacts/photo/{cid}: la foto JPEG di un contatto (si legge solo con il token)."""

    url = "/api/ld_contacts/photo/{cid}"
    name = "api:ld_contacts:photo"

    async def get(self, request: web.Request, cid: str) -> web.Response:
        owner = _owner_id(request)
        if owner is None:
            return web.Response(status=401)
        if not ID_RE.match(cid):
            return web.Response(status=400)
        path = self.data.photo_path(owner, cid)
        hass = self.data.hass
        if not await hass.async_add_executor_job(path.exists):
            return web.Response(status=404)
        body = await hass.async_add_executor_job(path.read_bytes)
        return web.Response(body=body, content_type="image/jpeg")

    async def put(self, request: web.Request, cid: str) -> web.Response:
        owner = _owner_id(request)
        if owner is None:
            return web.Response(status=401)
        if not ID_RE.match(cid):
            return web.Response(status=400)
        if cid not in self.data.of(owner):
            # una foto si associa solo a un contatto che c'è nella rubrica di questo utente
            return web.Response(status=404)
        body = await request.read()
        if not body:
            return web.Response(status=400)
        if len(body) > MAX_PHOTO_BYTES:
            return web.Response(status=413)
        await self.data.hass.async_add_executor_job(
            _write_photo, self.data.photo_path(owner, cid), body
        )
        # il contatto può essere sparito nel frattempo (sync dal telefono): in quel caso non c'è niente da aggiornare
        contact = self.data.of(owner).get(cid)
        if contact is not None and not contact.get("photo"):
            contact["photo"] = True
            await self.data.async_save()  # salva e aggiorna il sensore (con_foto)
        return self.json({"ok": True})


class BackupsView(_LdView):
    """/api/ld_contacts/backups: GET = elenco dei backup dell'utente, POST = un backup nuovo (cifrato dall'app)."""

    url = "/api/ld_contacts/backups"
    name = "api:ld_contacts:backups"

    async def get(self, request: web.Request) -> web.Response:
        owner = _owner_id(request)
        if owner is None:
            return web.Response(status=401)
        rows = await self.data.hass.async_add_executor_job(
            _list_backups, self.data.backup_root / owner
        )
        return self.json({"backups": rows, "max": MAX_BACKUPS})

    async def post(self, request: web.Request) -> web.Response:
        owner = _owner_id(request)
        if owner is None:
            return web.Response(status=401)
        # a pezzi: request.read() si ferma al limite generale di Home Assistant (16 MB)
        body = bytearray()
        async for chunk in request.content.iter_chunked(65536):
            body.extend(chunk)
            if len(body) > MAX_BACKUP_BYTES:
                return web.Response(status=413)
        if not body.startswith(BACKUP_MAGIC):
            return web.Response(status=400)
        info = {
            "device": request.query.get("device", "")[:80],
            "version": request.query.get("version", "")[:40],
        }
        bid = await self.data.hass.async_add_executor_job(
            _write_backup, self.data.backup_root / owner, bytes(body), info
        )
        return self.json({"ok": True, "id": bid})


class BackupView(_LdView):
    """GET /api/ld_contacts/backups/{bid}: il contenuto di un backup dell'utente, com'è arrivato (cifrato)."""

    url = "/api/ld_contacts/backups/{bid}"
    name = "api:ld_contacts:backup"

    async def get(self, request: web.Request, bid: str) -> web.Response:
        owner = _owner_id(request)
        if owner is None:
            return web.Response(status=401)
        if not BACKUP_ID_RE.match(bid):
            return web.Response(status=400)
        body = await self.data.hass.async_add_executor_job(
            _read_backup, self.data.backup_root / owner / f"{bid}.nsb"
        )
        if body is None:
            return web.Response(status=404)
        return web.Response(body=body, content_type="application/octet-stream")


def _display_name(d: dict[str, Any]) -> str:
    if d.get("name"):
        return str(d["name"])
    full = " ".join(str(p) for p in (d.get("given"), d.get("family")) if p)
    return full or "(senza nome)"


@websocket_api.websocket_command({vol.Required("type"): "ld_contacts/list"})
@callback
def ws_list(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict) -> None:
    """Elenco dei contatti dell'utente che apre il pannello, in ordine di nome."""
    data: LdContacts = hass.data[DOMAIN]
    user = connection.user
    if user is None:
        connection.send_error(msg["id"], "no_user", "Serve un utente di Home Assistant")
        return
    rows = []
    for cid, c in data.contacts.get(user.id, {}).items():
        d = c.get("data", {})
        rows.append(
            {
                "id": cid,
                "name": _display_name(d),
                "phones": [p.get("number", "") for p in d.get("phones", []) if isinstance(p, dict)],
                "emails": [e.get("address", "") for e in d.get("emails", []) if isinstance(e, dict)],
                "company": d.get("company", ""),
                "sources": [str(x) for x in d.get("sources", []) if x],
                "photo": bool(c.get("photo")),
                "origin": c.get("origin", "phone"),
                "data": d,
            }
        )
    rows.sort(key=lambda r: r["name"].casefold())
    connection.send_result(
        msg["id"],
        {
            "contacts": rows,
            "blocked": data.blocked.get(user.id, []),
            "last_sync": data.last_sync,
            "utente": user.name or "",
        },
    )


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
    """Carica le rubriche e registra API, pannello e servizio. Si chiama una sola volta."""
    data = LdContacts(hass)
    await data.async_load()
    hass.data[DOMAIN] = data

    hass.http.register_view(PushView(data))
    hass.http.register_view(ChangesView(data))
    hass.http.register_view(BlockedView(data))
    hass.http.register_view(PhotoView(data))
    hass.http.register_view(BackupsView(data))
    hass.http.register_view(BackupView(data))
    await _async_register_panel(hass)

    async def handle_update(call: ServiceCall) -> None:
        owner = str(call.data.get("user") or call.context.user_id or "")
        if not owner:
            raise HomeAssistantError(
                "Indica la rubrica con «user» (id utente), oppure chiama il servizio da un utente di Home Assistant"
            )
        cid = str(call.data["id"])
        mine = data.of(owner)
        old = mine.get(cid)
        if old is None:
            raise HomeAssistantError(
                f"Contatto {cid} non trovato nella rubrica di questo utente: si modificano solo i contatti che ci sono nel telefono"
            )
        # i campi passati sostituiscono quelli di prima (le liste, come «phones», vanno passate per intero)
        merged = {**old.get("data", {}), **call.data["data"]}
        mine[cid] = {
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
    _LOGGER.info("LD Contacts pronto: %d rubriche", len(hass.data[DOMAIN].contacts))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Alla disattivazione toglie il sensore; API e pannello restano registrati fino al riavvio."""
    hass.states.async_remove(f"sensor.{DOMAIN}")
    hass.states.async_remove(f"sensor.{DOMAIN}_lista_nera")
    return True
