"""An AI client signs in with OAuth and calls the MCP server: both modules over HTTP."""

import base64
import hashlib
import json
from datetime import timedelta
from urllib.parse import parse_qs, quote, urlparse

from odoo import fields
from odoo.tests import HttpCase, new_test_user, tagged

from odoo.addons.odoo_mcp_provider import compat
from odoo.addons.odoo_mcp_provider.models.server import GROUP_USER, PARAM_ALLOW_HTTP

VERIFIER = "a-valid_verifier.with~43-chars-minimum-okay"
CHALLENGE = base64.urlsafe_b64encode(hashlib.sha256(VERIFIER.encode()).digest()).rstrip(b"=").decode()
REDIRECT = "https://assistant.test/callback"
PING = {"jsonrpc": "2.0", "id": 1, "method": "ping"}


@tagged("post_install", "-at_install")
class TestMcpOAuth(HttpCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env
        params = env["ir.config_parameter"].sudo()
        params.search([("key", "=like", "odoo_mcp.%")]).unlink()
        params.set_param(PARAM_ALLOW_HTTP, "True")
        params.set_param("odoo_oidc.require_https", "False")
        env["odoo_mcp.model"].search([]).unlink()
        env["odoo_mcp.model"].create({"model_id": env["ir.model"]._get("res.partner").id})
        cls.Token = env["auth_oidc.token"]
        cls.scope = env.ref("odoo_mcp_oidc.auth_oidc_scope_mcp")
        cls.openid = env["auth_oidc.scope"].search([("name", "=", "openid")], limit=1)
        cls.member = new_test_user(env, login="oauth_member", groups=f"base.group_user,{GROUP_USER}")
        cls.outsider = new_test_user(env, login="oauth_outsider", groups="base.group_user")

    def setUp(self):
        super().setUp()
        self.env["ir.config_parameter"].sudo().set_param("odoo_oidc.issuer", self.base_url())
        self.resource = self.base_url() + "/mcp"
        self.client = self._client("mcp-client", access_token_audience=self.resource)

    def _client(self, client_id, **values):
        return self.env["auth_oidc.client"].create({
            "name": "Assistant", "client_id": client_id, "redirect_uris": REDIRECT, "is_confidential": False,
            "auto_consent": True, "allowed_scopes": [(6, 0, (self.scope | self.openid).ids)], **values,
        })

    def _mcp(self, token=None, body=PING, headers=None):
        headers = {"Content-Type": "application/json", **(headers or {})}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return self.opener.request(
            "POST", self.base_url() + "/mcp", data=json.dumps(body), headers=headers, timeout=30, allow_redirects=False
        )

    def _token_for(self, user, client=None, scopes=None, **kwargs):
        return self.Token.create_access_token(client or self.client, user, scopes or self.scope, **kwargs).token_value

    def _sign_in(self, user, scope="mcp"):
        """What the client does: send the browser to Odoo, exchange the code."""
        self.authenticate(user.login, user.login)
        response = self.url_open(
            f"/oauth/authorize?response_type=code&client_id=mcp-client&redirect_uri={quote(REDIRECT, safe='')}"
            f"&scope={scope}&code_challenge={CHALLENGE}&code_challenge_method=S256&state=abc"
            f"&resource={quote(self.resource, safe='')}",
            allow_redirects=False,
        )
        self.assertEqual(response.status_code, 303, response.text[:300])
        code = parse_qs(urlparse(response.headers["Location"]).query)["code"][0]
        return self.url_open("/oauth/token", data={
            "grant_type": "authorization_code", "code": code, "redirect_uri": REDIRECT, "code_verifier": VERIFIER,
            "client_id": "mcp-client", "resource": self.resource,
        }, allow_redirects=False).json()

    def test_metadata_tells_a_client_where_to_sign_in(self):
        challenge = self._mcp().headers["WWW-Authenticate"]
        self.assertEqual(
            challenge,
            f'Bearer resource_metadata="{self.base_url()}/.well-known/oauth-protected-resource/mcp", scope="mcp"',
        )
        for path in ("/.well-known/oauth-protected-resource/mcp", "/.well-known/oauth-protected-resource"):
            response = self.url_open(path)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json(), {
                "resource": self.resource, "authorization_servers": [self.base_url()], "scopes_supported": ["mcp"],
                "bearer_methods_supported": ["header"], "resource_name": "Odoo",
            })
            self.assertEqual(response.headers["Access-Control-Allow-Origin"], "*")
        # The authorization server is found under the name OAuth clients ask for.
        metadata = self.url_open("/.well-known/oauth-authorization-server").json()
        self.assertEqual(metadata["issuer"], self.base_url())
        self.assertIn("S256", metadata["code_challenge_methods_supported"])

    def test_nothing_is_offered_without_a_registered_application(self):
        token = self._token_for(self.member)
        self.assertEqual(self._mcp(token).status_code, 200)
        for change in ({"active": False}, {"active": True, "access_token_audience": "https://other.test/mcp"},
                       {"access_token_audience": self.resource, "allowed_scopes": [(6, 0, self.openid.ids)]}):
            self.client.write(change)
            self.assertEqual(self._mcp().headers["WWW-Authenticate"], "Bearer")
            self.assertEqual(self.url_open("/.well-known/oauth-protected-resource/mcp").status_code, 404)
            # A token issued before the change opens nothing either.
            self.assertEqual(self._mcp(token).status_code, 401, change)

    def test_the_address_comes_from_the_configuration_not_from_the_request(self):
        forged = {"Host": "evil.test", "X-Forwarded-Host": "evil.test"}
        challenge = self._mcp(headers=forged).headers["WWW-Authenticate"]
        self.assertIn(f'resource_metadata="{self.base_url()}/', challenge)
        document = self.url_open("/.well-known/oauth-protected-resource/mcp", headers=forged).json()
        self.assertEqual((document["resource"], document["authorization_servers"]), (self.resource, [self.base_url()]))

        # Another issuer: this server is now <issuer>/mcp, whatever address the requests come to.
        token = self._token_for(self.member)
        self.env["ir.config_parameter"].sudo().set_param("odoo_oidc.issuer", "http://idp.test")
        self.assertEqual(self._mcp(token).status_code, 401)
        self.assertEqual(self._mcp().headers["WWW-Authenticate"], "Bearer")
        self.client.access_token_audience = "http://idp.test/mcp"
        self.assertEqual(self._mcp(token).status_code, 200)
        self.assertIn('resource_metadata="http://idp.test/.well-known/', self._mcp().headers["WWW-Authenticate"])
        # Without an issuer nothing is offered and nothing accepted.
        params = self.env["ir.config_parameter"].sudo()
        params.set_param("odoo_oidc.issuer", False)
        params.search([("key", "=", "web.base.url")]).value = "unset"
        self.assertEqual(self._mcp(token).status_code, 401)
        self.assertEqual(self._mcp().headers["WWW-Authenticate"], "Bearer")

    def test_no_offer_while_the_issuer_is_unusable(self):
        self.env["ir.config_parameter"].sudo().set_param("odoo_oidc.require_https", "True")
        self.assertEqual(self._mcp().headers["WWW-Authenticate"], "Bearer")
        self.assertEqual(self._mcp(self._token_for(self.member)).status_code, 401)

    def test_sign_in_and_work_with_the_rights_of_the_user(self):
        tokens = self._sign_in(self.member)
        self.assertEqual(tokens["scope"], "mcp")
        self.assertNotIn("id_token", tokens)
        self.assertEqual(self._mcp(tokens["access_token"]).status_code, 200)
        call = {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                "params": {"name": "count_records", "arguments": {"model": "res.partner"}}}
        answer = self._mcp(tokens["access_token"], call).json()["result"]
        self.assertFalse(answer["isError"], answer)
        self.assertGreater(json.loads(answer["content"][0]["text"])["count"], 0)
        event = self.env["odoo_mcp.event"].search([], limit=1)
        self.assertEqual((event.user_id, event.tool, event.outcome), (self.member, "count_records", "success"))
        # A refresh token is no credential here; what it is exchanged for is.
        self.assertEqual(self._mcp(tokens["refresh_token"]).status_code, 401)
        refreshed = self.url_open("/oauth/token", data={
            "grant_type": "refresh_token", "refresh_token": tokens["refresh_token"], "client_id": "mcp-client",
            "resource": self.resource,
        }, allow_redirects=False).json()
        self.assertEqual(self._mcp(refreshed["access_token"]).status_code, 200)

    def test_sign_in_asks_the_user_first(self):
        self.client.auto_consent = False
        self.authenticate(self.member.login, self.member.login)
        page = self.url_open(
            f"/oauth/authorize?response_type=code&client_id=mcp-client&redirect_uri={quote(REDIRECT, safe='')}"
            f"&scope=mcp&code_challenge={CHALLENGE}&code_challenge_method=S256&resource={quote(self.resource, safe='')}",
            allow_redirects=False,
        )
        self.assertEqual(page.status_code, 200)
        self.assertIn("Work with Odoo records through the MCP server", page.text)

    def test_only_tokens_made_for_the_mcp_server_open_it(self):
        self.assertEqual(self._mcp(self._token_for(self.member)).status_code, 200)
        # The same application, signed in without the scope.
        self.assertEqual(self._mcp(self._token_for(self.member, scopes=self.openid)).status_code, 401)
        self.env["auth_oidc.key"].create({"name": "Test RSA"}).action_generate_rsa_key()
        signed_in = self._sign_in(self.member, scope="openid")
        self.assertEqual(signed_in["scope"], "openid")
        for value in (signed_in["access_token"], signed_in["id_token"]):
            self.assertEqual(self._mcp(value).status_code, 401)
        # Other applications of the same Odoo, whatever scope they were given.
        for number, audience in enumerate((False, "https://other.test/mcp", self.resource + "/v2")):
            other = self._client(f"other-{number}", access_token_audience=audience)
            token = self._token_for(self.member, client=other, scopes=self.scope | self.openid)
            self.assertTrue(self.Token.validate_access_token(token))
            response = self._mcp(token)
            self.assertEqual(response.status_code, 401, audience)
            self.assertIn("resource_metadata=", response.headers["WWW-Authenticate"])
        for junk in ("x" * 43, "a.b.c", "x" * 5000):
            self.assertEqual(self._mcp(junk).status_code, 401)

    def test_a_signed_token_works_like_an_opaque_one(self):
        self.env["auth_oidc.key"].create({"name": "Test RSA"}).action_generate_rsa_key()
        self.client.access_token_format = "jwt"
        token = self._token_for(self.member)
        self.assertEqual(token.count("."), 2)
        self.assertEqual(self._mcp(token).status_code, 200)
        self.Token.search([("client_id", "=", self.client.id)]).unlink()
        # Revoked: the signature alone opens nothing.
        self.assertEqual(self._mcp(token).status_code, 401)

    def test_access_follows_the_group_and_the_account(self):
        # Signing in to the application is one thing, the MCP server another.
        self.assertEqual(self._mcp(self._token_for(self.outsider)).status_code, 403)
        token = self._token_for(self.member)
        self.assertEqual(self._mcp(token).status_code, 200)
        group = self.env.ref(GROUP_USER)
        members = compat.group_users_field(group)
        group[members] -= self.member
        self.assertEqual(self._mcp(token).status_code, 403)
        group[members] += self.member
        self.assertEqual(self._mcp(token).status_code, 200)

        # The application may be limited to the group as well: then the sign-in itself is refused.
        self.client.write({"access_mode": "groups", "access_group_ids": [(6, 0, self.env.ref(GROUP_USER).ids)]})
        self.assertEqual(self._mcp(self._token_for(self.outsider)).status_code, 401)
        self.assertEqual(self._mcp(token).status_code, 200)

        self.client.active = False
        self.assertEqual(self._mcp(token).status_code, 401)
        self.client.active = True
        self.Token.search([("client_id", "=", self.client.id)]).write(
            {"expires_at": fields.Datetime.now() - timedelta(minutes=1)}
        )
        self.assertEqual(self._mcp(token).status_code, 401)
        token = self._token_for(self.member)
        self.assertEqual(self._mcp(token).status_code, 200)
        self.member.active = False
        self.assertEqual(self._mcp(token).status_code, 401)

    def test_api_keys_go_on_working(self):
        key = self.env["res.users.apikeys"].with_user(self.member).sudo()._generate("odoo_mcp", "MCP test", None)
        self.assertEqual(self._mcp(key).status_code, 200)
        general = self.env["res.users.apikeys"].with_user(self.member).sudo()._generate(None, "General", None)
        response = self._mcp(general)
        self.assertEqual(response.status_code, 401)
        self.assertIn("For the MCP server only", response.json()["error"]["message"])
