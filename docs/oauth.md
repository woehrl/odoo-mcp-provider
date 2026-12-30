# Sign-in with OAuth (`odoo_mcp_oidc`)

Out of the box an AI client shows an API key. The optional module `odoo_mcp_oidc`
(*MCP Server: OAuth Sign-In*, in this repository) adds a second way: the client
sends the user's browser to Odoo, the user signs in and agrees, and the client gets
an access token for that user. Nobody copies a key, every person works with their
own rights, and the audit log names them. API keys go on working.

It needs the module `odoo_oidc_provider` (OpenID Connect Provider, repository
`odoo-oidc-provider`: 18.0.1.11.0 or 19.0.1.9.0, or later), which is the authorization server. Both
run in the same database.

**Status (2026-12-30):** the tests play the client over HTTP on Odoo 18 and 19. Claude Code,
Claude Desktop and claude.ai signed in to an Odoo 19.0 and worked with it, over https without
a reverse proxy. Not yet tried: other clients, and a real client with Odoo 18.0.

## Setup

1. Install **MCP Server: OAuth Sign-In**. It adds the scope `mcp`.
2. Check the issuer under *Settings → OpenID Connect*: it must be the public https
   address of Odoo. The MCP server is `<issuer>/mcp`, and clients must be given
   exactly that URL.
3. Register the AI client under *OpenID Connect → Clients*:

   | Field | Value |
   |-------|-------|
   | Redirect URIs | what the client documents, e.g. `https://claude.ai/api/mcp/auth_callback` |
   | Allowed Scopes | `mcp` |
   | Access Tokens → Access Token Audience | `<issuer>/mcp` |
   | Who May Sign In | *Members of selected groups* → *MCP Access* |
   | Stay Connected After Sign-Out | on, if signing out of Odoo in the browser should not disconnect the assistant |

   Keep the client confidential and create a secret with *Generate New Secret*:
   only whoever has the secret can then use this registration.
4. Give the client the URL, the client ID and the secret. In claude.ai an owner adds
   a custom connector with *OAuth* and *Your own OAuth client*; every member then
   connects with their own Odoo account.

The users still need the group *MCP Access*, and models still have to be exposed.

## How a client finds its way

- `/mcp` answers a request without a valid credential with HTTP 401 and
  `WWW-Authenticate: Bearer resource_metadata="<issuer>/.well-known/oauth-protected-resource/mcp", scope="mcp"`.
- That document (RFC 9728; also served without the `/mcp` suffix) names the resource
  `<issuer>/mcp` and the issuer as its authorization server.
- The authorization server publishes its metadata under
  `/.well-known/oauth-authorization-server` and `/.well-known/openid-configuration`.

While no client is registered for the MCP server, or the issuer is not usable (not
https), none of this is offered: the 401 says `Bearer` and the document answers 404.

There is no dynamic client registration and no client ID metadata document: a client
must be registered by an administrator.

## What is checked on every request

An access token opens `/mcp` only if all of this holds; otherwise the answer is 401:

- it is an access token of the OpenID Connect Provider that has not expired or been
  revoked (it is looked up in the database, a signature alone opens nothing);
- it carries the scope `mcp`;
- it belongs to a client whose *Access Token Audience* is `<issuer>/mcp` and that may
  ask for the scope `mcp`. Tokens of every other application are refused, whatever
  scope they carry;
- the client is active and the user may sign in to it.

After that everything is as with an API key: the user must be internal and in the
group *MCP Access* (403 otherwise), and the three permission layers apply.

The authorization server refuses a sign-in or token request that names another
`resource` (RFC 8707) than the client's audience.

## Ending access

- Archive the client, or use *Revoke All Sessions* on it: every assistant connected
  through it is cut off with the next request.
- Take the user out of *MCP Access*, deactivate the user, or change the password.
- An access token lives one hour, a sign-in at most as long as the refresh token
  lifetime of the OpenID Connect Provider allows (90 days by default).

## Limits

- The audit log of the MCP server does not say whether a call came with an API key
  or a token; the events of the OpenID Connect Provider show when tokens were issued.
- The consent page shows the description of the scope in English.
