from odoo import models
from odoo.exceptions import AccessError

from .server import tool_call_running


class ResPartner(models.Model):
    _inherit = "res.partner"

    def write(self, vals):
        # Odoo sends the link that resets a password to the e-mail address of the
        # user's contact: whoever may change it gets the account. Checked here, so
        # that nested commands, inverse fields and business methods are covered.
        if "email" in vals and tool_call_running() and self._belong_to_users():
            error = AccessError(self.env._(
                "The e-mail address of a contact that belongs to a user account cannot be changed by an AI client: "
                "links that reset the password are sent to it."
            ))
            error.odoo_mcp_audit = "E-mail address of a user account's contact"
            raise error
        return super().write(vals)

    def _belong_to_users(self):
        """Whether any of these contacts is the one of a user, archived users included."""
        Users = self.env["res.users"].sudo().with_context(active_test=False)
        return bool(Users.search_count([("partner_id", "in", self.ids)], limit=1))
