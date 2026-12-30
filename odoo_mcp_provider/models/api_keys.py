from odoo import fields, models

from odoo.addons.base.models.res_users import check_identity

from .server import KEY_SCOPE


class ApiKeyDescription(models.TransientModel):
    """The dialog in which users create an API key."""

    _inherit = "res.users.apikeys.description"

    odoo_mcp_only = fields.Boolean(
        string="For the MCP server only",
        help="The key lets an AI client connect to the MCP server and is refused everywhere else. Without this, the key "
        "also opens Odoo's external API with all rights of your account, past everything the MCP server restricts.",
    )

    # Odoo runs the method by its name after asking for the password, and insists on the decorator then.
    @check_identity
    def make_key(self):
        if self.odoo_mcp_only:
            self = self.with_context(odoo_mcp_key=True)
        return super().make_key()


class ApiKeys(models.Model):
    _inherit = "res.users.apikeys"

    def _generate(self, scope, name, expiration_date):
        # make_key asks for a key without scope. The context can only narrow that.
        if scope is None and self.env.context.get("odoo_mcp_key"):
            scope = KEY_SCOPE
        return super()._generate(scope, name, expiration_date)
