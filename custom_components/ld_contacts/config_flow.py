"""Configurazione di LD Contacts da Impostazioni → Dispositivi e servizi → Aggiungi integrazione."""

from __future__ import annotations

from typing import Any

from homeassistant import config_entries
from homeassistant.data_entry_flow import FlowResult

DOMAIN = "ld_contacts"


class LdContactsConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Una sola istanza: non c'è niente da inserire, basta confermare."""

    VERSION = 1

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured()

        if user_input is not None:
            return self.async_create_entry(title="LD Contacts", data={})

        return self.async_show_form(step_id="user")

    async def async_step_import(self, import_data: dict[str, Any]) -> FlowResult:
        """Vecchia riga «ld_contacts:» nel configuration.yaml: crea la voce una volta sola."""
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured()
        return self.async_create_entry(title="LD Contacts", data={})
