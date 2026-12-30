# Security policy

This module puts an Odoo database within reach of AI clients. A flaw in it can
expose or change business data, so reports are welcome and handled first.

## Reporting a vulnerability

**Do not open a public issue.** Use one of these:

- GitHub: *Security* → *Report a vulnerability* in this repository (private
  advisory).
- E-mail: fw@woehrl.biz, subject starting with `[odoo-mcp-provider security]`.

Please include the Odoo series (18.0 or 19.0), the version of the module from
`__manifest__.py`, the relevant settings (*Read Unlisted Models*, *Accept General
API Keys*, the exposed models and their permissions), and the requests that show
the problem. Leave real keys and real data out.

You get an answer within five working days. This is a project of one person:
there is no bug bounty and no guaranteed time to a fix, but a confirmed
vulnerability is fixed before anything else, on both branches, and credited to
you in the release notes unless you prefer otherwise.

## What counts

- Reaching a blocked model, a sensitive field or a write-protected model through
  any tool.
- Reading or changing records beyond the rights of the key's user, or beyond
  what the administrator exposed.
- Using the endpoint without a valid MCP key, with a session cookie, or from a
  web page of another origin.
- Field values, domains, results or API keys in the audit log.
- A request that makes the server unavailable to others.

## What is known and documented

`docs/security.md` lists what the module does not protect against on purpose,
such as what a method listed for `call_method` does, secrets in fields whose
names give no hint, and text in records that instructs the language model. A
report that shows one of these to be worse than described is welcome too.

## Supported versions

The branches `18.0` and `19.0`, latest commit each.
