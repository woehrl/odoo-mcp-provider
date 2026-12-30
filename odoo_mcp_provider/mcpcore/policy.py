"""Models and field names that never leave Odoo, whatever an administrator allows."""

import re

BLOCKED_MODELS = frozenset(
    {
        # System parameters hold secrets such as database.secret and API keys of services.
        "ir.config_parameter",
        # The settings form shows and writes those parameters.
        "res.config.settings",
        # Passwords of the outgoing and incoming mail servers.
        "ir.mail_server",
        "fetchmail.server",
        # Credentials of payment providers.
        "payment.provider",
        # Tokens of the in-app purchase accounts.
        "iap.account",
        # Tracebacks and messages may contain anything.
        "ir.logging",
        # Profiling results hold the SQL statements with their parameters.
        "ir.profile",
        # The wizards take new passwords in plain text ...
        "change.password.wizard",
        "change.password.user",
        "change.password.own",
        # ... or confirm the user's identity.
        "res.users.identitycheck",
        # Sign-in configuration of external identity providers and directories.
        "auth.oauth.provider",
        "res.company.ldap",
        # Private keys and certificates (pem_key and the like match no field pattern).
        "certificate.key",
        "certificate.certificate",
        # Session identifiers of signed-in browsers.
        "res.device",
        "res.device.log",
        # Outgoing mail queue: invitations and password resets carry sign-in links.
        "mail.mail",
        # Automation rules run code, and whoever knows the URL of a webhook can trigger one.
        "base.automation",
    }
)

BLOCKED_PREFIXES = (
    # API keys and the wizards that create them: a key must not beget keys.
    "res.users.apikeys",
    # Second factors and passkeys.
    "auth_totp.",
    "auth.passkey.",
    # Clients, keys and signing certificates of the sister modules.
    "auth_oidc.",
    "saml_idp.",
    # This module: exposure rules and audit log.
    "odoo_mcp.",
    # Installing, upgrading and removing modules.
    "base.module.",
    # Queued push messages and the keys of the browsers that receive them (mail.push, mail.push.device).
    "mail.push",
)

WRITE_PROTECTED_MODELS = frozenset(
    {
        # Accounts and access rights.
        "res.users",
        "res.groups",
        "res.groups.privilege",
    }
)

WRITE_PROTECTED_PREFIXES = (
    # Server actions, scheduled jobs, views, access rights, record rules, modules.
    "ir.",
    # What belongs to accounts and groups, such as res.users.deletion: a job deletes the users listed there.
    "res.users.",
    "res.groups.",
    # Wizards that write the code of server actions.
    "server.action.",
)

SENSITIVE_FIELD_PARTS = (
    # Passwords, including new_password, smtp_password and password_crypt.
    "password",
    "passwd",
    "pwd",
    "passphrase",
    # Keys that sign in without a password, such as ups_passkey.
    "passkey",
    # Shared secrets, including client_secret and totp_secret.
    "secret",
    # Access, refresh and signup tokens; access_token opens portal documents without login.
    "token",
    # Keys of external services.
    "api_key",
    "apikey",
    "private_key",
    "credential",
    # What an OAuth sign-in returns before it is exchanged for a token.
    "authorization_code",
    # Contains the signup token.
    "signup_url",
    # Whoever knows the URL can trigger what is behind it.
    "webhook",
)

# Keys of all kinds: developer_key, merchant_key, shared_key, license_key. A field called just "key" is the name
# of something, such as the key of a view, and stays available.
SENSITIVE_FIELD_SUFFIXES = ("_key",)

# Too short or too general to look for inside other names.
SENSITIVE_FIELD_NAMES = frozenset(
    {
        # The PIN of an employee.
        "pin",
        # The text of an attachment; its binary content is not transferred either.
        "index_content",
    }
)

# Fields whose text Odoo runs as Python: python_compute, condition_python, amount_python_compute, python_code.
# They may be read, like the code of a server action, but never written.
CODE_FIELD_PARTS = ("python",)
CODE_FIELD_NAMES = frozenset(
    {
        # The code that computes a goal of the gamification module.
        "compute_code",
    }
)

HIDDEN = "[hidden]"

# "name=" of a query parameter, also inside a URL that is itself a parameter (percent-encoded once).
_PARAMETER = re.compile(r"(?:%3F|%26|(?<![\w.\-]))([\w.\-]+)(=|%3D)", re.IGNORECASE)
_PLAIN_VALUE = re.compile(r"[^&#\s\"'<>]*")
_ENCODED_VALUE = re.compile(r"[^&#\s\"'<>%]*")


def model_blocked(model):
    """Tell whether a model cannot be reached through MCP at all."""
    return model in BLOCKED_MODELS or model.startswith(BLOCKED_PREFIXES)


def model_write_protected(model):
    """Tell whether a model can be read at most. Blocked models are a separate question."""
    return model in WRITE_PROTECTED_MODELS or model.startswith(WRITE_PROTECTED_PREFIXES)


def field_sensitive(field_name):
    """Tell whether a field must not be read, written, filtered, sorted or grouped on."""
    name = field_name.lower()
    return (
        name in SENSITIVE_FIELD_NAMES
        or name.endswith(SENSITIVE_FIELD_SUFFIXES)
        or any(part in name for part in SENSITIVE_FIELD_PARTS)
    )


def field_holds_code(field_name):
    """Tell whether a field must not be written because Odoo runs its text as code."""
    name = field_name.lower()
    return name in CODE_FIELD_NAMES or any(part in name for part in CODE_FIELD_PARTS)


def hide_sensitive(value):
    """Replace what stands under a sensitive name in JSON data: entries of objects, query parameters in text."""
    if isinstance(value, dict):
        return {key: HIDDEN if field_sensitive(key) else hide_sensitive(item) for key, item in value.items()}
    if isinstance(value, list):
        return [hide_sensitive(item) for item in value]
    return _hide_parameters(value) if isinstance(value, str) else value


def _hide_parameters(text):
    result, position = [], 0
    for match in _PARAMETER.finditer(text):
        if match.start() >= position and field_sensitive(match[1]):
            pattern = _PLAIN_VALUE if match[2] == "=" else _ENCODED_VALUE
            result += [text[position : match.end()], HIDDEN]
            position = pattern.match(text, match.end()).end()
    return "".join([*result, text[position:]])
