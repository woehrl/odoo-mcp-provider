from odoo import api, fields, models
from odoo.exceptions import ValidationError

from ..mcpcore import origin_allowed
from .event import DEFAULT_EVENT_RETENTION_DAYS, MAX_EVENT_RETENTION_DAYS, PARAM_EVENT_RETENTION
from .server import (
    DEFAULT_MAX_RECORDS,
    DEFAULT_RATE_LIMIT,
    MAX_MAX_RECORDS,
    PARAM_ACCEPT_GENERAL_KEYS,
    PARAM_ALLOW_HTTP,
    PARAM_ALLOW_UNLISTED_READ,
    PARAM_ALLOWED_ORIGINS,
    PARAM_MAX_RECORDS,
    PARAM_RATE_LIMIT,
    split_origins,
)


class ResConfigSettings(models.TransientModel):
    _inherit = "res.config.settings"

    # Filled in get_values: the settings form shows a record that does not exist yet.
    odoo_mcp_endpoint_url = fields.Char(
        string="Endpoint URL",
        readonly=True,
        help="The address to enter in the AI client. It is derived from the system parameter web.base.url.",
    )
    odoo_mcp_allow_unlisted_read = fields.Boolean(
        string="Read Unlisted Models",
        config_parameter=PARAM_ALLOW_UNLISTED_READ,
        help="Let AI clients read every model that is not listed under Exposed Models, within the access rights of the "
        "user. A listed model keeps its own permissions, so a record without Read hides a model. Models that hold "
        "credentials, and wizards, stay unavailable.",
    )
    odoo_mcp_max_records = fields.Integer(
        string="Maximum Records per Call",
        config_parameter=PARAM_MAX_RECORDS,
        default=DEFAULT_MAX_RECORDS,
        help="Most records a single call can read. Clients fetch more in several calls.",
    )
    odoo_mcp_rate_limit = fields.Integer(
        string="Rate Limit per Minute",
        config_parameter=PARAM_RATE_LIMIT,
        default=DEFAULT_RATE_LIMIT,
        help="Most tool calls one user can make in 60 seconds. 0 switches the limit off.",
    )
    odoo_mcp_event_retention_days = fields.Integer(
        string="Keep MCP Events (days)",
        config_parameter=PARAM_EVENT_RETENTION,
        default=DEFAULT_EVENT_RETENTION_DAYS,
        help="Audit events older than this are deleted by the daily cleanup. 0 keeps them for good.",
    )
    # A Text field cannot use config_parameter.
    odoo_mcp_allowed_origins = fields.Text(
        string="Allowed Origins",
        help="Origins of web applications that may call the endpoint from a browser, one per line or separated by "
        "commas, e.g. https://ai.example.com. Desktop and server clients send no origin and need no entry.",
    )
    odoo_mcp_accept_general_keys = fields.Boolean(
        string="Accept General API Keys",
        config_parameter=PARAM_ACCEPT_GENERAL_KEYS,
        help="Accept API keys that were not created for the MCP server only. Such a key also opens Odoo's external API "
        "with all rights of the user, where neither the exposed models nor the audit log apply: an AI client that can "
        "read its own configuration can go around the MCP server.",
    )
    odoo_mcp_allow_http = fields.Boolean(
        string="Allow Plain HTTP for MCP",
        config_parameter=PARAM_ALLOW_HTTP,
        help="Serve the MCP endpoint without https. API keys then cross the network unencrypted: for local "
        "development only.",
    )

    @api.model
    def get_values(self):
        values = super().get_values()
        base_url = self.env["ir.config_parameter"].sudo().get_param("web.base.url") or ""
        values["odoo_mcp_endpoint_url"] = f"{base_url.rstrip('/')}/mcp"
        # What applies, not what somebody wrote into the parameter by hand: an
        # unusable value must not keep an administrator from saving other settings.
        config = self.env["odoo_mcp.server"]._config()
        values["odoo_mcp_max_records"] = config.max_records
        values["odoo_mcp_rate_limit"] = config.rate_limit
        values["odoo_mcp_event_retention_days"] = self.env["odoo_mcp.event"]._retention_days()
        origins = split_origins(self.env["ir.config_parameter"].sudo().get_param(PARAM_ALLOWED_ORIGINS))
        values["odoo_mcp_allowed_origins"] = "\n".join(origins) or False
        return values

    def set_values(self):
        stored = split_origins(self.env["ir.config_parameter"].sudo().get_param(PARAM_ALLOWED_ORIGINS))
        for settings in self:
            for origin in split_origins(settings.odoo_mcp_allowed_origins):
                if origin in stored:
                    continue  # not typed now; an unusable one matches nothing
                # An entry the check cannot parse does not even match itself.
                if not origin.startswith(("https://", "http://")) or not origin_allowed(origin, [origin]):
                    raise ValidationError(self.env._(
                        "Invalid allowed origin %s: enter scheme and host only, e.g. https://ai.example.com.", origin
                    ))
            if not 1 <= settings.odoo_mcp_max_records <= MAX_MAX_RECORDS:
                raise ValidationError(self.env._(
                    "The maximum number of records per call must be between 1 and %s.", MAX_MAX_RECORDS
                ))
            if settings.odoo_mcp_rate_limit < 0:
                raise ValidationError(self.env._("The rate limit cannot be negative."))
            if not 0 <= settings.odoo_mcp_event_retention_days <= MAX_EVENT_RETENTION_DAYS:
                raise ValidationError(self.env._(
                    "The number of days events are kept must be between 0 and %s.", MAX_EVENT_RETENTION_DAYS
                ))
        result = super().set_values()
        for settings in self:
            self.env["ir.config_parameter"].sudo().set_param(
                PARAM_ALLOWED_ORIGINS, "\n".join(split_origins(settings.odoo_mcp_allowed_origins)) or False
            )
        return result
