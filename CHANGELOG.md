# Changelog

Changes of the modules in this repository that an administrator should know about,
newest first. *Changed behaviour* lists what an existing installation or a connected
client can notice after the update. The version numbers are those of the manifests
without the Odoo series in front (`18.0.`, `19.0.`). Earlier versions are in the git
history only.

## odoo_mcp_provider 1.1.1 (2026-12-30)

### Fixed

- **Hidden Fields could be probed through a search by name** on models that search
  by name in code of their own. `product.product`, for example, also matches by
  internal reference and barcode: with `barcode` hidden, a condition such as
  `["product_id", "ilike", "4006"]` or one on `display_name` still told whether a
  product has that barcode. Such a model now gets no search by name at all while it
  has hidden fields.

### Changed behaviour

- On a model that has **Hidden Fields** and its own name search (products, and
  whatever else overrides `_search_display_name`), conditions that name a record by
  text (`["product_id", "ilike", "x"]`, `["display_name", "=", "x"]`) are refused
  with a hint to filter on one field instead. Models without hidden fields are not
  affected, and neither are contacts (`res.partner`), whose name search looks into
  the listed fields only, unless another module overrides it.

## odoo_mcp_provider 1.1.0, odoo_mcp_oidc 1.0.0 (2026-12-30)

### Added

- New optional module **`odoo_mcp_oidc`** (*MCP Server: OAuth Sign-In*): an AI client
  signs in with the Odoo account of its user instead of an API key (OAuth 2.1). It
  accepts access tokens of the module `odoo_oidc_provider` (repository
  `odoo-oidc-provider`) that carry the scope `mcp` and belong to a client registered
  for this MCP server, and publishes the protected resource metadata (RFC 9728) that
  tells a client where to sign in. Setup and checks: `docs/oauth.md`.
- `odoo_mcp_provider`: the endpoint asks `_user_of_token()` and `_challenge()` of
  `odoo_mcp.server` for the credential. This is where `odoo_mcp_oidc` joins in.

### Changed behaviour

- None while `odoo_mcp_oidc` is not installed: API keys, the group *MCP Access*, the
  exposed models and every answer of `/mcp` are as before.
- With `odoo_mcp_oidc` installed **and** a client registered for the MCP server, a
  request without a valid credential is answered with
  `WWW-Authenticate: Bearer resource_metadata="...", scope="mcp"` where it was
  `Bearer`. A client that holds a wrong, expired or deleted API key may then start an
  OAuth sign-in where it used to report the key.

### Updating

- `odoo_mcp_provider`: nothing to do. The update changes nothing in the database.
- `odoo_mcp_oidc` needs `odoo_oidc_provider` 18.0.1.11.0 or 19.0.1.9.0, or later.
  Update that module first or in the same step: with an older one, `/mcp` answers
  HTTP 500 where it should answer 401 as soon as a client has the scope `mcp`.
- Odoo 20 Enterprise ships its own MCP server. Uninstall both modules before the
  upgrade to Odoo 20; there is no `20.0` branch.
