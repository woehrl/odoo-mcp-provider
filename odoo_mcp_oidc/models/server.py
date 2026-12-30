from odoo import api, models

from odoo.addons.odoo_oidc_provider.models.settings import issuer_problem

# The scope an access token must carry to open the MCP endpoint.
SCOPE = "mcp"
RESOURCE_PATH = "/mcp"
METADATA_PATH = "/.well-known/oauth-protected-resource"
# Opaque tokens are 43 characters. A signed one (JWT) grows with its claims: with the scope `groups` and a user in
# very many groups it can exceed this, and is then refused.
MAX_TOKEN_LENGTH = 4096


class OdooMcpServer(models.AbstractModel):
    """OAuth access tokens of the OpenID Connect Provider as a second credential.

    The MCP server and the authorization server are the same database, so a
    token is looked up, not verified from afar: a revoked token stops working
    with the next request.
    """

    _inherit = "odoo_mcp.server"

    @api.model
    def _oauth_issuer(self):
        """The issuer of the authorization server, or None while it cannot be used.

        It comes from the configuration, never from the Host header.
        """
        parameters = self.env["ir.config_parameter"].sudo()
        issuer = self.env["auth_oidc.token"]._issuer()
        require_https = str(parameters.get_param("odoo_oidc.require_https", "True")).strip().lower() != "false"
        return None if issuer_problem(issuer, require_https) else issuer

    @api.model
    def _oauth_resource(self):
        """The identifier of this MCP server for OAuth (RFC 8707, RFC 9728): its URL."""
        issuer = self._oauth_issuer()
        return f"{issuer}{RESOURCE_PATH}" if issuer else None

    @api.model
    def _oauth_clients(self):
        """The applications registered for this MCP server: those whose access
        tokens are for it (Access Token Audience) and that may ask for the scope."""
        resource = self._oauth_resource()
        if not resource:
            return self.env["auth_oidc.client"].sudo().browse()
        clients = self.env["auth_oidc.client"].sudo().search([("allowed_scopes.name", "=", SCOPE)])
        return clients.filtered(lambda client: client._resource_audience() == resource)

    @api.model
    def _user_of_token(self, token):
        user, general = super()._user_of_token(token)
        if user or not token or len(token) > MAX_TOKEN_LENGTH:
            return user, general
        # Expired tokens, archived clients and users who may not sign in to the client are refused in there.
        access = self.env["auth_oidc.token"].sudo().validate_access_token(token)
        if not access or SCOPE not in access.scope_ids.mapped("name"):
            return user, False
        # A token of any other application is not for this server, whatever scope it carries.
        if access.client_id not in self._oauth_clients():
            return user, False
        return access.user_id, False

    @api.model
    def _challenge(self):
        if not self._oauth_clients():
            return super()._challenge()
        metadata = f"{self._oauth_issuer()}{METADATA_PATH}{RESOURCE_PATH}"
        return f'Bearer resource_metadata="{metadata}", scope="{SCOPE}"'
