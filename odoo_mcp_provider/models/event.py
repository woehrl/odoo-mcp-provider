import re
from datetime import timedelta

from odoo import api, fields, models, tools
from odoo.http import request

# Audit events older than this many days are deleted; 0 keeps them for good.
PARAM_EVENT_RETENTION = "odoo_mcp.event_retention_days"
DEFAULT_EVENT_RETENTION_DAYS = 180
MAX_EVENT_RETENTION_DAYS = 36500  # a hundred years: enough, and still a date

# PostgreSQL refuses a NUL byte, and an event that cannot be written undoes the call.
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f\ud800-\udfff]")


def _line(text, length):
    return _CONTROL.sub("", text or "")[:length] or False


class OdooMcpEvent(models.Model):
    """One tool call: who, what and how it ended, but never the data itself."""

    _name = "odoo_mcp.event"
    _description = "MCP Audit Event"
    _order = "id desc"
    _rec_name = "tool"

    user_id = fields.Many2one("res.users", ondelete="set null", readonly=True)
    tool = fields.Char(required=True, readonly=True, index=True)
    model = fields.Char(readonly=True, index=True)
    outcome = fields.Selection(
        [("success", "Success"), ("error", "Failed"), ("denied", "Denied")], required=True, readonly=True, index=True,
    )
    summary = fields.Char(
        readonly=True, help="Record IDs, names of written fields, method and counts. Values are never recorded.",
    )
    error_message = fields.Char(
        readonly=True,
        help="Why the call failed. For an error raised by Odoo only its kind is kept, because its text may quote data.",
    )
    duration_ms = fields.Integer(string="Duration (ms)", readonly=True)
    ip_address = fields.Char(string="IP Address", readonly=True)
    user_agent = fields.Char(readonly=True)

    def init(self):
        # The rate limit counts the latest events of the user on every call.
        tools.create_index(
            self.env.cr, "odoo_mcp_event_user_create_date_idx", self._table, ["user_id", "create_date"]
        )

    @api.model
    def _log(self, tool, model, outcome, summary=None, error=None, duration_ms=0):
        """Record a tool call. Never pass field values, domains or results."""
        values = {
            "user_id": self.env.uid,
            "tool": tool,
            "model": model or False,
            "outcome": outcome,
            "summary": _line(summary, 500),
            "error_message": _line(error, 300),
            "duration_ms": duration_ms,
        }
        if request:
            values["ip_address"] = _line(request.httprequest.remote_addr, 100)
            values["user_agent"] = _line(request.httprequest.headers.get("User-Agent"), 300)
        return self.sudo().create(values)

    @api.model
    def _calls_in_last_minute(self, limit):
        """Number of calls of the current user, counted up to ``limit``."""
        since = fields.Datetime.now() - timedelta(seconds=60)
        return self.sudo().search_count([("user_id", "=", self.env.uid), ("create_date", ">", since)], limit=limit)

    @api.model
    def _retention_days(self):
        """Days an event is kept. 0 keeps events for good; a missing, negative
        or unreadable setting means the default."""
        # Missing is False, and int(False) would be a valid 0.
        value = self.env["ir.config_parameter"].sudo().get_param(PARAM_EVENT_RETENTION) or ""
        try:
            days = int(value)
        except (TypeError, ValueError):
            return DEFAULT_EVENT_RETENTION_DAYS
        return min(days, MAX_EVENT_RETENTION_DAYS) if days >= 0 else DEFAULT_EVENT_RETENTION_DAYS

    @api.autovacuum
    def _gc_events(self):
        # Events hold IP addresses and user agents: personal data that must
        # not pile up for ever, in a table every tool call adds to.
        days = self._retention_days()
        if not days:
            return
        self.flush_model()
        self.env.cr.execute(
            "DELETE FROM odoo_mcp_event WHERE create_date < %s", [fields.Datetime.now() - timedelta(days=days)]
        )
        self.invalidate_model()
