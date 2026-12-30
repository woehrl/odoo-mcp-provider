import pytest
from mcpcore import policy


@pytest.mark.parametrize(
    "model",
    [
        "ir.config_parameter",
        "res.config.settings",
        "ir.mail_server",
        "fetchmail.server",
        "payment.provider",
        "iap.account",
        "ir.logging",
        "ir.profile",
        "base.automation",
        "mail.push",
        "mail.push.device",
        "change.password.wizard",
        "change.password.user",
        "change.password.own",
        "res.users.identitycheck",
        "auth.oauth.provider",
        "res.company.ldap",
        "certificate.key",
        "certificate.certificate",
        "res.device",
        "res.device.log",
        "mail.mail",
        "res.users.apikeys",
        "res.users.apikeys.description",
        "auth_totp.device",
        "auth.passkey.key",
        "auth_oidc.client",
        "saml_idp.key",
        "odoo_mcp.model",
        "base.module.upgrade",
    ],
)
def test_blocked(model):
    assert policy.model_blocked(model)


@pytest.mark.parametrize(
    "model",
    ["res.partner", "res.users", "ir.model", "payment.transaction", "mail.message", "res.company", "res.users.deletion"],
)
def test_not_blocked(model):
    assert not policy.model_blocked(model)


@pytest.mark.parametrize(
    "model",
    ["ir.actions.server", "ir.model.access", "ir.rule", "ir.cron", "res.users", "res.groups", "res.groups.privilege"]
    + ["res.users.deletion", "res.users.settings", "server.action.history.wizard"],
)
def test_write_protected(model):
    assert policy.model_write_protected(model)


@pytest.mark.parametrize("model", ["res.partner", "res.user", "irrigation.plan", "sale.order"])
def test_not_write_protected(model):
    assert not policy.model_write_protected(model)


@pytest.mark.parametrize(
    "field",
    ["password", "new_password", "smtp_passwd", "client_secret", "totp_secret", "access_token", "x_API_KEY"]
    + ["apikey", "private_key_id", "credentials", "signup_url", "webhook_url", "pin", "index_content"]
    + ["ftp_pwd", "key_passphrase", "ups_passkey", "google_gmail_authorization_code"]
    + ["fedex_developer_key", "plausible_shared_key", "paytm_merchant_key", "x_License_Key"],
)
def test_sensitive(field):
    assert policy.field_sensitive(field)


@pytest.mark.parametrize(
    "field",
    ["name", "login", "key", "email", "pass_count", "signup_type", "pinned", "shipping", "index"]
    + ["keys", "key_id", "keyboard", "monkey", "code", "authorization"],
)
def test_not_sensitive(field):
    assert not policy.field_sensitive(field)


@pytest.mark.parametrize(
    "field", ["python_compute", "condition_python", "amount_python_compute", "Python_Code", "compute_code"]
)
def test_holds_code(field):
    assert policy.field_holds_code(field)


@pytest.mark.parametrize("field", ["code", "compute", "name", "default_code", "arch", "body_html"])
def test_holds_no_code(field):
    assert not policy.field_holds_code(field)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, None),
        (5, 5),
        ("plain text, a = b", "plain text, a = b"),
        ({"id": 1, "access_token": "abc"}, {"id": 1, "access_token": "[hidden]"}),
        ([{"a": {"client_secret": ["x"], "b": 2}}], [{"a": {"client_secret": "[hidden]", "b": 2}}]),
        ("/my/orders/1?access_token=abc&page=2#top", "/my/orders/1?access_token=[hidden]&page=2#top"),
        ({"url": "https://x.example/?a=1&pin=1234"}, {"url": "https://x.example/?a=1&pin=[hidden]"}),
        ('<a href="/x?token=abc">open</a> token=d', '<a href="/x?token=[hidden]">open</a> token=[hidden]'),
        ("/login?redirect=%2Fmy%3Faccess_token%3Dabc%26b%3D2", "/login?redirect=%2Fmy%3Faccess_token%3D[hidden]%26b%3D2"),
        ("/x?redirect=%2Fmy%3Fpin%3D12", "/x?redirect=%2Fmy%3Fpin%3D[hidden]"),
        ("access_token=", "access_token=[hidden]"),
        ("a_token=b?c_token=d", "a_token=[hidden]"),
        ("shipping=1&spin=2", "shipping=1&spin=2"),
    ],
)
def test_hide_sensitive(value, expected):
    assert policy.hide_sensitive(value) == expected


def test_hide_sensitive_is_linear():
    text = "a" * 300_000
    assert policy.hide_sensitive(text) == text
