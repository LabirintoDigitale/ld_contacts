"""Configurazione di LD Contacts da Impostazioni → Dispositivi e servizi → Aggiungi integrazione.

Da «Configura» si possono cancellare le rubriche salvate per utente (solo in Home Assistant).
"""

from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.data_entry_flow import FlowResult
from homeassistant.helpers import selector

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

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: config_entries.ConfigEntry) -> LdContactsOptionsFlow:
        return LdContactsOptionsFlow()


class LdContactsOptionsFlow(config_entries.OptionsFlow):
    """Pulsante «Configura»: cancella le rubriche scelte da Home Assistant."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        data = self.hass.data.get(DOMAIN)
        if data is None:
            return self.async_abort(reason="not_loaded")

        owners = data.owners()
        if not owners:
            return self.async_abort(reason="no_contacts")
        known = {owner for owner, _label in owners}

        errors: dict[str, str] = {}
        if user_input is not None:
            chosen = [o for o in user_input.get("utenti", []) if o in known]
            if not user_input.get("conferma"):
                errors["base"] = "not_confirmed"
            elif not chosen:
                errors["base"] = "nothing_selected"
            else:
                await data.async_clear(chosen)
                return self.async_create_entry(title="", data={})

        schema = vol.Schema(
            {
                vol.Required("utenti", default=[]): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=[
                            selector.SelectOptionDict(value=owner, label=label)
                            for owner, label in owners
                        ],
                        multiple=True,
                        mode=selector.SelectSelectorMode.LIST,
                    )
                ),
                vol.Required("conferma", default=False): selector.BooleanSelector(),
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema, errors=errors)
