"""End-to-end tests of the MCP server, playing the client's part over HTTP.

The protocol core has its own Odoo-independent suite in ``tests/`` at the
repository root; these tests cover what only exists inside Odoo: the endpoint
checks, API keys, policy, access rights, the tools and the audit log.
"""

import json
import time
from datetime import timedelta
from unittest.mock import patch

import psycopg2

from odoo import fields, http
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import Form, HttpCase, new_test_user, tagged
from odoo.tools import config, mute_logger

from .. import compat
from ..mcpcore import ToolError, policy
from ..models import model_access
from ..models.event import PARAM_EVENT_RETENTION
from ..models.mcp_tools import TOOLS, json_safe
from ..models.server import (
    GROUP_USER,
    PARAM_ACCEPT_GENERAL_KEYS,
    PARAM_ALLOW_HTTP,
    PARAM_ALLOW_UNLISTED_READ,
    PARAM_ALLOWED_ORIGINS,
    PARAM_MAX_RECORDS,
    PARAM_RATE_LIMIT,
)

MODERN = "2026-07-28"
READ_TOOLS = [
    "list_models", "describe_model", "search_records", "read_records", "count_records", "aggregate_records",
]
WRITE_TOOLS = ["create_records", "update_records", "delete_records", "call_method"]


class McpCase(HttpCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env
        cls.params = env["ir.config_parameter"].sudo()
        # Start from what an installation gives, whatever the database is used for.
        cls.params.search([("key", "=like", "odoo_mcp.%")]).unlink()
        env["odoo_mcp.model"].search([]).unlink()
        cls.params.set_param(PARAM_ALLOW_HTTP, "True")
        cls.Exposure = env["odoo_mcp.model"]
        cls.Event = env["odoo_mcp.event"]

        # May change contacts; the plain user may only read them.
        cls.manager = new_test_user(
            env, login="mcp_manager", groups=f"base.group_user,base.group_partner_manager,{GROUP_USER}",
            name="Mia Manager", tz="Europe/Berlin",
        )
        cls.reader = new_test_user(env, login="mcp_reader", groups=f"base.group_user,{GROUP_USER}", name="Rea Reader")
        cls.admin = new_test_user(env, login="mcp_admin", groups=f"base.group_system,base.group_partner_manager,{GROUP_USER}",
                                   name="Ada Admin")
        cls.outsider = new_test_user(env, login="mcp_outsider", groups="base.group_user", name="Otto Outsider")
        cls.portal = new_test_user(env, login="mcp_portal", groups=f"base.group_portal,{GROUP_USER}", name="Portal")
        cls.users = cls.manager | cls.reader | cls.admin | cls.outsider | cls.portal
        cls.keys = {user: cls._key(user) for user in cls.users}

        cls.tag = env["res.partner.category"].create({"name": "MCP Tag"})
        cls.company_partner = env["res.partner"].create({
            "name": "MCP Company", "is_company": True, "vat": "MCPVAT123", "category_id": [(4, cls.tag.id)],
            "country_id": env.ref("base.de").id,
        })
        cls.contacts = env["res.partner"].create([
            {"name": f"MCP Contact {index}", "parent_id": cls.company_partner.id, "color": index}
            for index in range(1, 4)
        ])

    @classmethod
    def _key(cls, user, scope="odoo_mcp", expires=None):
        return cls.env["res.users.apikeys"].with_user(user).sudo()._generate(scope, "MCP test", expires)

    @classmethod
    def _expose(cls, model, **values):
        return cls.Exposure.create({"model_id": cls.env["ir.model"]._get(model).id, **values})

    # --- The client's side of the conversation ------------------------------
    def _http(self, method="POST", body=None, headers=None, token=None, **kwargs):
        headers = {"Content-Type": "application/json", **(headers or {})}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        data = json.dumps(body) if body is not None else None
        return self.opener.request(
            method, self.base_url() + "/mcp", data=data, headers=headers, timeout=30, allow_redirects=False, **kwargs
        )

    def _rpc(self, method, params=None, user=None, headers=None):
        body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}
        response = self._http(body=body, token=self.keys[user or self.manager], headers=headers)
        self.assertEqual(response.status_code, 200, response.text[:500])
        return response.json()

    def _call(self, name, user=None, **arguments):
        """(value, None) of a successful tool call or (None, message) of a failed one."""
        answer = self._rpc("tools/call", {"name": name, "arguments": arguments}, user=user)
        self.assertIn("result", answer, answer)
        text = answer["result"]["content"][0]["text"]
        return (None, text) if answer["result"]["isError"] else (json.loads(text), None)

    def _ok(self, name, user=None, **arguments):
        value, error = self._call(name, user=user, **arguments)
        self.assertIsNone(error)
        return value

    def _fails(self, name, pattern, user=None, outcome=None, **arguments):
        value, error = self._call(name, user=user, **arguments)
        self.assertIsNotNone(error, f"{name} {arguments} should have failed: {str(value)[:300]}")
        self.assertRegex(error, pattern)
        if outcome:
            self.assertEqual(self._last_event().outcome, outcome)
        return error

    def _tool_names(self, user=None):
        return [tool["name"] for tool in self._rpc("tools/list", user=user)["result"]["tools"]]

    def _events(self, **kwargs):
        """The events of the users of this test, latest first."""
        self.env.invalidate_all()
        return self.Event.search([("user_id", "in", self.users.ids)], **kwargs)

    def _last_event(self):
        return self._events(limit=1)

    def _sql(self, query, *params):
        """Change the database behind the ORM."""
        self.env.flush_all()
        self.env.cr.execute(query, params)
        self.env.invalidate_all()

    def _business_method(self, function, model="res.partner"):
        """Give a model a method for this test and return its name."""
        patcher = patch.object(type(self.env[model]), "mcp_test_method", function, create=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        return "mcp_test_method"


@tagged("post_install", "-at_install")
class TestMcpEndpoint(McpCase):

    PING = {"jsonrpc": "2.0", "id": 1, "method": "ping"}

    def _refused(self, response, status):
        self.assertEqual(response.status_code, status, response.text[:500])
        self.assertEqual(response.headers["Content-Type"], "application/json")
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        body = response.json()
        self.assertNotIn("id", body)
        self.assertIn("message", body["error"])
        self.assertNotIn("session_id", response.cookies)

    def test_credentials(self):
        key = self.keys[self.manager]
        response = self._http(body=self.PING, token=key)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"jsonrpc": "2.0", "id": 1, "result": {}})
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertNotIn("Mcp-Session-Id", response.headers)
        self.assertNotIn("session_id", response.cookies)

        for headers in (
            {},
            {"Authorization": "Bearer "},
            {"Authorization": key},
            {"Authorization": f"Basic {key}"},
            {"Authorization": f"Bearer {key[:-1]}x"},
            {"Authorization": f"Bearer {'a' * 5000}"},
        ):
            response = self._http(body=self.PING, headers=headers)
            self._refused(response, 401)
            self.assertEqual(response.headers["WWW-Authenticate"], "Bearer")

        for scope in ("other_scope", "rpc"):
            self._refused(self._http(body=self.PING, token=self._key(self.manager, scope)), 401)
        expired = self._key(self.manager, expires=fields.Datetime.now() + timedelta(days=1))
        self.assertEqual(self._http(body=self.PING, token=expired).status_code, 200)
        self.env.cr.execute(
            "UPDATE res_users_apikeys SET expiration_date = '2020-01-01' WHERE expiration_date IS NOT NULL"
        )
        self._refused(self._http(body=self.PING, token=expired), 401)

    def test_general_api_keys(self):
        """A key that also opens Odoo's external API is refused, unless the administrator accepts it."""
        Keys = self.env["res.users.apikeys"]
        general = self._key(self.manager, None)
        self.assertEqual(Keys._check_credentials(scope="rpc", key=general), self.manager.id)
        self.assertFalse(Keys._check_credentials(scope="rpc", key=self.keys[self.manager]))
        response = self._http(body=self.PING, token=general)
        self._refused(response, 401)
        self.assertIn("For the MCP server only", response.json()["error"]["message"])
        self.assertEqual(response.headers["WWW-Authenticate"], "Bearer")
        self.params.set_param(PARAM_ACCEPT_GENERAL_KEYS, "True")
        self.assertEqual(self._http(body=self.PING, token=general).status_code, 200)
        self.assertEqual(self._http(body=self.PING, token=self.keys[self.manager]).status_code, 200)
        self._refused(self._http(body=self.PING, token=self._key(self.manager, "other_scope")), 401)
        self._refused(self._http(body=self.PING, token=self._key(self.outsider, None)), 403)

    def test_dialog_for_a_new_api_key(self):
        """The dialog as the web client uses it: as the user, over HTTP, after the check of the identity."""
        self.authenticate("mcp_manager", "mcp_manager")
        wizard = self.env["res.users.apikeys.description"].with_user(self.manager)
        arch = wizard.get_views([(False, "form")])["views"]["form"]["arch"]
        self.assertIn('name="odoo_mcp_only"', arch)

        def make_key(**values):
            record = wizard.create({"name": "MCP dialog", "duration": "7", **values})
            self.env.flush_all()
            response = self.url_open(
                "/web/dataset/call_kw/res.users.apikeys.description/make_key",
                data=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "call", "params": {
                    "model": record._name, "method": "make_key", "args": [record.ids], "kwargs": {},
                }}),
                headers={"Content-Type": "application/json"},
            )
            return response.json()["result"]

        # Without a recent check of the identity Odoo asks for the password, and remembers what to do then.
        action = make_key(odoo_mcp_only=True)
        self.assertEqual(action["res_model"], "res.users.identitycheck")
        self.assertTrue(getattr(type(wizard).make_key, "__has_check_identity", False))

        self.session["identity-check-last"] = time.time()
        http.root.session_store.save(self.session)
        Keys = self.env["res.users.apikeys"]
        for mcp_only, scope, status in ((True, "odoo_mcp", 200), (False, False, 401)):
            action = make_key(odoo_mcp_only=mcp_only)
            self.assertEqual(action["res_model"], "res.users.apikeys.show")
            key = action["context"]["default_key"]
            created = Keys.search([("user_id", "=", self.manager.id)], order="id desc", limit=1)
            self.assertEqual((created.name, created.scope), ("MCP dialog", scope))
            self.assertTrue(created.expiration_date)
            self.assertEqual(self._http(body=self.PING, token=key).status_code, status)
            self.assertEqual(bool(Keys._check_credentials(scope="rpc", key=key)), not mcp_only)

    def test_key_wins_over_the_session(self):
        """The cookie of one user next to the key of another: the key decides."""
        self._expose("res.partner", perm_create=True)
        self.authenticate("mcp_admin", "mcp_admin")
        ids = self._ok("create_records", model="res.partner", records=[{"name": "By Key"}])["created_ids"]
        self.assertEqual(self.env["res.partner"].browse(ids).create_uid, self.manager)
        self.assertEqual(self._last_event().user_id, self.manager)

    def test_session_cookie_is_not_a_credential(self):
        self.authenticate("mcp_manager", "mcp_manager")
        self.assertTrue(self.opener.cookies.get("session_id"))
        self._refused(self._http(body=self.PING), 401)

    def test_users(self):
        response = self._http(body=self.PING, token=self.keys[self.outsider])
        self._refused(response, 403)
        self.assertIn('"MCP Access"', response.json()["error"]["message"])
        self._refused(self._http(body=self.PING, token=self.keys[self.portal]), 403)
        self.manager.active = False
        self._refused(self._http(body=self.PING, token=self.keys[self.manager]), 401)

    def test_https_is_required_by_default(self):
        self.params.set_param(PARAM_ALLOW_HTTP, False)
        response = self._http(body=self.PING, token=self.keys[self.manager])
        self._refused(response, 403)
        self.assertIn("proxy_mode", response.json()["error"]["message"])
        self._refused(self._http("OPTIONS"), 403)

    def test_https_behind_a_proxy(self):
        """With proxy_mode, Odoo learns from the proxy that the client used https."""
        self.params.set_param(PARAM_ALLOW_HTTP, False)
        token = self.keys[self.manager]
        host = {"X-Forwarded-Host": "odoo.example.com"}
        https = {**host, "X-Forwarded-Proto": "https"}
        self._refused(self._http(body=self.PING, token=token, headers=https), 403)
        self.addCleanup(config.__setitem__, "proxy_mode", config["proxy_mode"])
        config["proxy_mode"] = True
        self.assertEqual(self._http(body=self.PING, token=token, headers=https).status_code, 200)
        own = {**https, "Origin": "https://odoo.example.com"}
        self.assertEqual(self._http(body=self.PING, token=token, headers=own).status_code, 200)
        self._refused(self._http(body=self.PING, token=token, headers={**host, "X-Forwarded-Proto": "http"}), 403)

    def test_size_of_the_body(self):
        token = self.keys[self.manager]
        ping = {**self.PING, "params": {"x": "a" * (1024 * 1024 - 200)}}
        self.assertEqual(self._http(body=ping, token=token).status_code, 200)
        ping["params"]["x"] += "a" * 200
        self.assertEqual(self._http(body=ping, token=token).status_code, 413)
        self.assertEqual(self._http(body=ping).status_code, 413)  # before the key is looked at

    def test_origin_and_preflight(self):
        token = self.keys[self.manager]
        foreign = {"Origin": "https://evil.example.com"}
        self._refused(self._http(body=self.PING, token=token, headers=foreign), 403)
        self._refused(self._http(body=self.PING, token=token, headers={"Origin": "null"}), 403)
        response = self._http("OPTIONS", headers=foreign)
        self._refused(response, 403)
        self.assertNotIn("Access-Control-Allow-Origin", response.headers)

        own = {"Origin": self.base_url()}
        self.assertEqual(self._http(body=self.PING, token=token, headers=own).status_code, 200)

        self.params.set_param(PARAM_ALLOWED_ORIGINS, "https://one.example.com\nhttps://ai.example.com")
        allowed = {"Origin": "https://ai.example.com"}
        response = self._http("OPTIONS", headers=allowed)
        self.assertEqual(response.status_code, 204)
        self.assertFalse(response.content)
        self.assertEqual(response.headers["Access-Control-Allow-Origin"], "https://ai.example.com")
        self.assertIn("Authorization", response.headers["Access-Control-Allow-Headers"])
        self.assertIn("MCP-Protocol-Version", response.headers["Access-Control-Allow-Headers"])
        response = self._http(body=self.PING, token=token, headers=allowed)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["Access-Control-Allow-Origin"], "https://ai.example.com")
        self.assertNotIn("Access-Control-Allow-Credentials", response.headers)

    def test_method_and_content_type(self):
        for method in ("GET", "DELETE", "PUT"):
            response = self._http(method, token=self.keys[self.manager])
            self._refused(response, 405)
            self.assertEqual(response.headers["Allow"], "POST")
        token = self.keys[self.manager]
        for content_type in ("text/plain", "application/x-www-form-urlencoded"):
            self._refused(self._http(body=self.PING, token=token, headers={"Content-Type": content_type}), 415)
        charset = {"Content-Type": "application/json; charset=utf-8"}
        self.assertEqual(self._http(body=self.PING, token=token, headers=charset).status_code, 200)

    def test_legacy_conversation(self):
        self._expose("res.partner")
        answer = self._rpc("initialize", {
            "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test", "version": "1"},
        })["result"]
        self.assertEqual(answer["protocolVersion"], "2025-06-18")
        self.assertEqual(answer["serverInfo"]["name"], "odoo-mcp-provider")
        self.assertRegex(answer["serverInfo"]["version"], r"^1[89]\.0\.1\.")
        self.assertIn("list_models", answer["instructions"])
        headers = {"MCP-Protocol-Version": "2025-06-18"}
        token = self.keys[self.manager]
        response = self._http(
            body={"jsonrpc": "2.0", "method": "notifications/initialized"}, token=token, headers=headers
        )
        self.assertEqual((response.status_code, response.content), (202, b""))
        self.assertEqual(
            [tool["name"] for tool in self._rpc("tools/list", headers=headers)["result"]["tools"]], READ_TOOLS
        )
        answer = self._rpc(
            "tools/call", {"name": "count_records", "arguments": {"model": "res.partner", "domain": [
                ["id", "in", self.contacts.ids],
            ]}}, headers=headers,
        )
        self.assertEqual(json.loads(answer["result"]["content"][0]["text"]), {"count": 3})

    def test_modern_conversation(self):
        self._expose("res.partner")

        def send(method, status=200, name=None, **params):
            params["_meta"] = {
                "io.modelcontextprotocol/protocolVersion": MODERN, "io.modelcontextprotocol/clientCapabilities": {},
            }
            headers = {"MCP-Protocol-Version": MODERN, "Mcp-Method": method}
            if name:
                headers["Mcp-Name"] = params["name"] = name
            response = self._http(
                body={"jsonrpc": "2.0", "id": "a", "method": method, "params": params},
                token=self.keys[self.manager], headers=headers,
            )
            self.assertEqual(response.status_code, status, response.text[:500])
            return response.json()

        answer = send("server/discover")["result"]
        self.assertIn(MODERN, answer["supportedVersions"])
        self.assertEqual(answer["cacheScope"], "private")
        self.assertEqual([tool["name"] for tool in send("tools/list")["result"]["tools"]], READ_TOOLS)
        answer = send("tools/call", name="read_records", arguments={"model": "res.partner", "ids": self.contacts[0].ids})
        self.assertEqual(answer["result"]["resultType"], "complete")
        self.assertFalse(answer["result"]["isError"])
        self.assertIn("MCP Contact 1", answer["result"]["content"][0]["text"])
        self.assertEqual(send("ping", status=404)["error"]["code"], -32601)


@tagged("post_install", "-at_install")
class TestMcpTools(McpCase):

    # ------------------------------------------------------------------
    # Reading
    # ------------------------------------------------------------------
    def test_definitions(self):
        """What clients insist on, and what they are told about each tool."""
        def check(schema, path):
            if schema == {}:
                return
            self.assertIn("type", schema, path)
            if schema["type"] == "array":
                self.assertIn("items", schema, path)
                check(schema["items"], f"{path}[]")
            for name, subschema in schema.get("properties", {}).items():
                check(subschema, f"{path}.{name}")

        definitions = [tool.definition() for tool, _needs in TOOLS]
        self.assertEqual([definition["name"] for definition in definitions], READ_TOOLS + WRITE_TOOLS)
        for definition in definitions:
            check(definition["inputSchema"], definition["name"])
        hints = {
            definition["name"]: tuple(
                definition["annotations"][hint]
                for hint in ("readOnlyHint", "destructiveHint", "idempotentHint", "openWorldHint")
            )
            for definition in definitions
        }
        self.assertEqual(hints, {
            **{name: (True, False, True, False) for name in READ_TOOLS},
            "create_records": (False, False, False, False),
            # Not idempotent: a command [0, 0, {...}] creates a line on every call.
            "update_records": (False, True, False, False),
            "delete_records": (False, True, True, False),
            "call_method": (False, True, False, False),
        })

    def test_list_models(self):
        self._expose("res.partner", perm_create=True, perm_unlink=True, allowed_methods="create_company")
        self._expose("res.country")
        models = {entry["model"]: entry for entry in self._ok("list_models")["models"]}
        self.assertEqual(set(models), {"res.partner", "res.country"})
        self.assertEqual(models["res.partner"]["operations"], ["read", "create", "delete"])
        self.assertEqual(models["res.partner"]["methods"], ["create_company"])
        self.assertEqual(models["res.partner"]["label"], "Contact")
        self.assertEqual(models["res.country"]["operations"], ["read"])
        # The user's own access rights narrow the list.
        models = {entry["model"]: entry for entry in self._ok("list_models", user=self.reader)["models"]}
        self.assertEqual(models["res.partner"]["operations"], ["read"])
        self.assertEqual(
            [entry["model"] for entry in self._ok("list_models", filter="COUNTRY")["models"]], ["res.country"]
        )

    def test_describe_model(self):
        self._expose("res.partner")
        self._expose("res.users")
        answer = self._ok("describe_model", model="res.partner")
        described = {field["name"]: field for field in answer["fields"]}
        self.assertEqual(answer["label"], "Contact")
        self.assertEqual(described["country_id"]["relation"], "res.country")
        self.assertEqual(described["country_id"]["type"], "many2one")
        self.assertIn(["contact", "Contact"], described["type"]["selection"])
        self.assertIs(described["display_name"]["stored"], False)
        self.assertIs(described["create_uid"]["readonly"], True)
        self.assertNotIn("stored", described["name"])
        self.assertIn("label", described["name"])
        only = self._ok("describe_model", model="res.partner", fields=["name", "email"])["fields"]
        self.assertEqual([field["name"] for field in only], ["email", "name"])
        # The filter looks at names and labels, whatever the case.
        for text, found, missing in (("COUNTRY", "country_id", "city"), ("job pos", "function", "city")):
            names = {field["name"] for field in self._ok("describe_model", model="res.partner", filter=text)["fields"]}
            self.assertIn(found, names)
            self.assertNotIn(missing, names)
        only = self._ok("describe_model", model="res.partner", fields=["name", "email"], filter="mail")["fields"]
        self.assertEqual([field["name"] for field in only], ["email"])
        self.assertEqual(self._ok("describe_model", model="res.users", filter="password")["fields"], [])

        # Sensitive fields and those of groups the user is not in are absent.
        names = {field["name"] for field in self._ok("describe_model", model="res.users")["fields"]}
        self.assertIn("login", names)
        self.assertFalse([name for name in names if "password" in name or "token" in name or "api_key" in name])
        self.assertLessEqual(names, set(self.env["res.users"]._fields))

    def test_search_records(self):
        self._expose("res.partner")
        self._expose("res.country")
        domain = [["parent_id", "=", self.company_partner.id]]
        answer = self._ok("search_records", model="res.partner", domain=domain, fields=["name", "parent_id", "color"],
                          order="color desc", limit=2)
        self.assertEqual([row["color"] for row in answer["records"]], [3, 2])
        self.assertTrue(answer["has_more"])
        self.assertEqual(answer["records"][0], {
            "id": self.contacts[2].id, "name": "MCP Contact 3", "color": 3,
            "parent_id": [self.company_partner.id, "MCP Company"],
        })
        answer = self._ok("search_records", model="res.partner", domain=domain, order="color desc", limit=2, offset=2)
        self.assertEqual(answer["records"], [
            {"id": self.contacts[0].id, "display_name": "MCP Company, MCP Contact 1"},
        ])
        self.assertFalse(answer["has_more"])

        # Types: x2many, datetime, html and binary values.
        self.company_partner.write({"comment": "<p>Hello</p>", "image_1920": self.env.ref("base.partner_admin").avatar_1920})
        row = self._ok("search_records", model="res.partner", domain=[["id", "=", self.company_partner.id]],
                       fields=["category_id", "create_date", "comment", "image_1920", "avatar_128", "phone"])["records"][0]
        self.assertEqual(row["category_id"], self.tag.ids)
        self.assertRegex(row["create_date"], r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d$")
        self.assertEqual(row["comment"], "<p>Hello</p>")
        self.assertRegex(row["image_1920"], r"^[0-9.]+ (bytes|[KM]b)$")
        self.assertRegex(row["avatar_128"], r"^[0-9.]+ (bytes|[KM]b)$")
        self.assertIs(row["phone"], False)

        # A path across an exposed model, a disjunction, and archived records.
        domain = [["country_id.code", "=", "DE"], "|", ["name", "=", "MCP Company"], ["name", "=", "nobody"]]
        answer = self._ok("search_records", model="res.partner", domain=domain)
        self.assertEqual([row["id"] for row in answer["records"]], self.company_partner.ids)
        self.contacts[0].active = False
        domain = [["id", "in", self.contacts.ids]]
        self.assertEqual(self._ok("count_records", model="res.partner", domain=domain)["count"], 2)
        domain.append(["active", "in", [True, False]])
        self.assertEqual(self._ok("count_records", model="res.partner", domain=domain)["count"], 3)

    def test_limits(self):
        self._expose("res.country", perm_write=True)
        self.assertEqual(len(self._ok("search_records", model="res.country")["records"]), 20)
        self.assertEqual(len(self._ok("search_records", model="res.country", limit=5000)["records"]), 200)
        self.params.set_param(PARAM_MAX_RECORDS, "10")
        self.assertEqual(len(self._ok("search_records", model="res.country", limit=50)["records"]), 10)
        # Exactly as many as a call may return are not "more".
        for count, more in ((10, False), (11, True)):
            answer = self._ok("search_records", model="res.country", limit=50, domain=[
                ["id", "in", self.env["res.country"].search([], limit=count).ids],
            ])
            self.assertEqual((len(answer["records"]), answer["has_more"]), (10, more))
            answer = self._ok("aggregate_records", model="res.country", limit=50, groupby=["code"], domain=[
                ["id", "in", self.env["res.country"].search([("code", "!=", False)], limit=count).ids],
            ])
            self.assertEqual((len(answer["groups"]), answer["has_more"]), (10, more))
        ids = self.env["res.country"].search([], limit=101).ids
        self._fails("read_records", "At most 10", model="res.country", ids=ids[:11])
        self._fails("update_records", "at most 100", model="res.country", ids=ids, values={"name": "x"})

    def test_read_records(self):
        self._expose("res.partner")
        ids = [self.contacts[1].id, self.contacts[0].id, self.contacts[1].id]
        answer = self._ok("read_records", model="res.partner", ids=ids, fields=["name"])
        self.assertEqual(answer["records"], [
            {"id": self.contacts[1].id, "name": "MCP Contact 2"}, {"id": self.contacts[0].id, "name": "MCP Contact 1"},
        ])
        self._fails("read_records", "no records with these IDs: 99999999", outcome="error",
                    model="res.partner", ids=[self.contacts[0].id, 99999999])

    def test_aggregate_records(self):
        self._expose("res.partner")
        domain = [["parent_id", "=", self.company_partner.id]]
        self.assertEqual(
            self._ok("aggregate_records", model="res.partner", domain=domain, aggregates=["color:sum", "__count"]),
            {"groups": [{"color:sum": 6, "__count": 3}], "has_more": False},
        )
        answer = self._ok(
            "aggregate_records", model="res.partner", domain=[["id", "in", (self.contacts | self.company_partner).ids]],
            groupby=["parent_id"], order="__count desc", limit=1,
        )
        self.assertEqual(answer, {
            "groups": [{"parent_id": [self.company_partner.id, "MCP Company"], "__count": 3}], "has_more": True,
        })
        answer = self._ok("aggregate_records", model="res.partner", domain=domain, groupby=["create_date:month"],
                          order="create_date:month")
        self.assertEqual(len(answer["groups"]), 1)
        self.assertRegex(answer["groups"][0]["create_date:month"], r"^\d{4}-\d\d-01$")
        self.assertEqual(
            self._ok("aggregate_records", model="res.partner", domain=[["id", "=", self.company_partner.id]],
                     groupby=["category_id"])["groups"],
            [{"category_id": [self.tag.id, "MCP Tag"], "__count": 1}],
        )
        for pattern, arguments in (
            ("group by create_date:day", {"groupby": ["create_date"]}),
            ("takes no period", {"groupby": ["name:month"]}),
            ("cannot be grouped", {"groupby": ["child_ids"]}),
            ("sum cannot be computed", {"aggregates": ["name:sum"]}),
            ("cannot be aggregated", {"aggregates": ["display_name:count"]}),
            ("order takes entries", {"groupby": ["parent_id"], "order": "name desc"}),
        ):
            self._fails("aggregate_records", pattern, model="res.partner", outcome="error", **arguments)

    def test_periods_are_utc(self):
        """The user lives in Berlin, where this contact was created in the next year."""
        self._expose("res.partner")
        self.assertEqual(self.manager.tz, "Europe/Berlin")
        contact = self.contacts[0]
        self._sql("UPDATE res_partner SET create_date = '2025-12-31 23:30:00' WHERE id = %s", contact.id)

        def count(tool, *domain, **arguments):
            return self._ok(tool, model="res.partner", domain=[["id", "=", contact.id], *domain], **arguments)

        for period, start, end in (
            ("day", "2025-12-31", "2026-01-01"), ("month", "2025-12-01", "2026-01-01"),
            ("quarter", "2025-10-01", "2026-01-01"), ("year", "2025-01-01", "2026-01-01"),
        ):
            spec = f"create_date:{period}"
            self.assertEqual(count("aggregate_records", groupby=[spec])["groups"], [{spec: start, "__count": 1}])
            # The value is a bound that finds the same record.
            bounds = [["create_date", ">=", start], ["create_date", "<", end]]
            self.assertEqual(count("count_records", *bounds)["count"], 1, period)
            self.assertEqual(len(count("search_records", *bounds)["records"]), 1, period)
            self.assertEqual(count("aggregate_records", *bounds)["groups"], [{"__count": 1}], period)
        self.assertEqual(count("count_records", ["create_date", ">=", "2026-01-01"])["count"], 0)
        # Weeks, a field without time, no value at all, and a value that is no period.
        week = count("aggregate_records", groupby=["create_date:week"])["groups"][0]["create_date:week"]
        self.assertRegex(week, r"^2025-12-(28|29)$")
        self._expose("res.currency.rate")
        rate = self.env["res.currency.rate"].create({
            "name": "2025-11-17", "rate": 2, "currency_id": self.env.ref("base.USD").id,
        })
        self.assertEqual(
            self._ok("aggregate_records", model="res.currency.rate", domain=[["id", "=", rate.id]],
                     groupby=["name:month"], aggregates=["name:max"])["groups"],
            [{"name:month": "2025-11-01", "name:max": "2025-11-17"}],
        )
        self._sql("UPDATE res_partner SET create_date = NULL WHERE id = %s", contact.id)
        self.assertEqual(count("aggregate_records", groupby=["create_date:day"])["groups"],
                         [{"create_date:day": False, "__count": 1}])

    def test_names_of_groups_are_read_together(self):
        """The names of many2one groups cost the same number of queries for 2 groups as for 12."""
        self._expose("res.partner")
        industries = self.env["res.partner.industry"].create([{"name": f"MCP Industry {index}"} for index in range(12)])
        partners = self.env["res.partner"].create([
            {"name": f"Grouped {index}", "industry_id": industry.id} for index, industry in enumerate(industries)
        ])
        provider = self.env["odoo_mcp.server"].with_user(self.manager)
        tool = next(tool for tool in provider._tools() if tool.name == "aggregate_records")

        def queries(records):
            self.env.flush_all()
            self.env.invalidate_all()
            before = self.env.cr.sql_log_count
            result = provider._call_tool(tool, {
                "model": "res.partner", "domain": [["id", "in", records.ids]], "groupby": ["industry_id"],
            })
            self.assertEqual(len(result["groups"]), len(records))
            self.assertTrue(all(group["industry_id"][1].startswith("MCP Industry") for group in result["groups"]))
            return self.env.cr.sql_log_count - before

        queries(partners)  # fills the caches of access rights and fields
        self.assertEqual(queries(partners[:2]), queries(partners))

    def test_pages_of_groups_do_not_overlap(self):
        self._expose("res.partner")
        self._expose("res.partner.industry")
        # Sorting by the name of these industries leaves them tied.
        industries = self.env["res.partner.industry"].create([{"name": "MCP Same Name"}] * 8)
        cities = ["Mainz", "Aachen", "Zwickau", "Fulda", "Ulm", "Bonn", "Trier", "Celle"]
        partners = self.env["res.partner"].create([
            {"name": "Paged", "city": city, "industry_id": industry.id}
            for city, industry in zip(cities, reversed(industries), strict=True)
        ])

        def pages(group, order):
            answers = [
                self._ok("aggregate_records", model="res.partner", domain=[["id", "in", partners.ids]],
                         groupby=[group], order=order, limit=1, offset=offset)
                for offset in range(len(cities))
            ]
            self.assertEqual([answer["has_more"] for answer in answers], [True] * 7 + [False])
            return [answer["groups"][0][group] for answer in answers]

        self.assertEqual(pages("city", "__count desc"), sorted(cities))
        for order in ("__count desc", "industry_id", "industry_id desc"):
            ids = [value[0] for value in pages("industry_id", order)]
            # Odoo 19 has the ID in the order of the industries, and turns it round for desc.
            self.assertEqual(sorted(ids) if order.endswith("_id desc") else ids, industries.ids, order)

    def test_order_by_a_related_model(self):
        """Sorting by a many2one sorts by what the other model is sorted by."""
        self._expose("res.partner")
        for tool, arguments in (
            ("search_records", {"order": "name, country_id"}),
            ("aggregate_records", {"groupby": ["country_id"], "order": "country_id"}),
        ):
            self._fails(tool, "'res.country' is not available", model="res.partner", outcome="denied", **arguments)
        self._ok("aggregate_records", model="res.partner", groupby=["country_id"], order="__count desc")
        self._ok("aggregate_records", model="res.partner", groupby=["country_id"])
        self._expose("res.country")
        self._ok("search_records", model="res.partner", order="country_id desc")
        self._ok("aggregate_records", model="res.partner", groupby=["country_id"], order="country_id")

    @mute_logger("odoo.sql_db")
    def test_wrong_input_is_a_tool_error(self):
        """What a model gets wrong must come back as a message, not as an internal error."""
        self._expose("res.partner", perm_write=True, perm_create=True)
        self._expose("res.partner.category", perm_create=True)
        for pattern, domain in (
            ("(?i)timestamp|invalid", [["create_date", ">", "yesterday-ish"]]),
            ("many", [["color", ">", "many"]]),
            ("has no field 'no_such_field'", [["no_such_field", "=", 1]]),
            ("not a relation", [["name.foo", "=", 1]]),
            ('"any" is not a supported operator', [["name", "any", [["id", "=", 1]]]]),
            ("computed and cannot be used", [["contact_address", "=", "x"]]),
            ("is binary", [["image_1920", "=ilike", "a%"]]),
            ("needs a string", [["name", "ilike", 5]]),
            ("not a logical operator", ["name", "=", "x"]),
        ):
            self._fails("search_records", pattern, model="res.partner", domain=domain, outcome="error")
        # An ID no column can hold: refused on 18, matches nothing on 19.
        value, _error = self._call("search_records", model="res.partner", domain=[["id", "=", 10**30]])
        self.assertFalse(value and value["records"])
        self._fails("read_records", "out of range|no records with these IDs", model="res.partner", ids=[10**30],
                    outcome="error")
        self._fails("search_records", "cannot be sorted", model="res.partner", order="contact_address")
        partner_id = self.contacts[0].id
        for pattern, values in (
            ("blue", {"color": "blue"}),
            ("wrong|Wrong", {"type": "no such type"}),
            ("the ID of a record", {"parent_id": [self.company_partner.id, "MCP Company"]}),
            ("the ID of a record", {"parent_id": "MCP Company"}),
            ("the ID of a record", {"parent_id": True}),
            ("has no field 'no_such_field'", {"no_such_field": 1}),
            ("a list of commands", {"category_id": "x"}),
            ("a list of commands", {"category_id": [[7, 1]]}),
            ("a list of commands", {"category_id": [[4]]}),
            ("a list of commands", {"category_id": [4, "x"]}),
            ("must be an object", {"category_id": [[0, 0]]}),
            ("use false or \\[\\[5\\]\\]", {"category_id": []}),
            ("a single value", {"name": ["x"]}),
            ("is binary", {"image_1920": "aGVsbG8="}),
            ("no values to write", {}),
        ):
            self._fails("update_records", pattern, model="res.partner", ids=[partner_id], values=values, outcome="error")
        self._expose("res.currency.rate", perm_create=True)
        self._fails("create_records", "someday", model="res.currency.rate", user=self.admin, outcome="error", records=[
            {"name": "someday", "rate": 1, "currency_id": self.env.ref("base.USD").id},
        ])
        self._fails("search_records", "is not a known argument", model="res.partner", context={})

    # ------------------------------------------------------------------
    # Writing
    # ------------------------------------------------------------------
    def test_create_update_delete(self):
        self._expose("res.partner", perm_create=True, perm_write=True, perm_unlink=True)
        ids = self._ok("create_records", model="res.partner", records=[
            {"name": "Created One", "parent_id": self.company_partner.id, "category_id": [[4, self.tag.id]]},
            {"name": "Created Two", "category_id": [self.tag.id]},
        ])["created_ids"]
        records = self.env["res.partner"].browse(ids)
        self.assertEqual(records.mapped("name"), ["Created One", "Created Two"])
        self.assertEqual(records[0].parent_id, self.company_partner)
        self.assertEqual([record.category_id for record in records], [self.tag, self.tag])
        self.assertEqual(records.create_uid, self.manager)

        answer = self._ok("update_records", model="res.partner", ids=ids, values={"city": "Köln", "category_id": False})
        self.assertEqual(answer, {"updated": 2})
        records.invalidate_recordset()
        self.assertEqual(records.mapped("city"), ["Köln", "Köln"])
        self.assertFalse(records.category_id)

        self.assertEqual(self._ok("delete_records", model="res.partner", ids=ids), {"deleted": 2})
        self.assertFalse(records.exists())

    def test_values_survive_the_round_trip(self):
        """Every type of field that Odoo's base module has on a model that can be written.

        It has no such model with a datetime, monetary or JSON field.
        """
        def round_trip(model, values):
            record_id = self._ok("create_records", user=self.admin, model=model, records=[values])["created_ids"][0]
            row = self._ok("read_records", user=self.admin, model=model, ids=[record_id], fields=list(values))
            return row["records"][0]

        self._expose("res.partner", perm_create=True, perm_write=True)
        self._expose("res.currency.rate", perm_create=True)
        values = {
            "name": "Käse & Söhne 🧀", "color": 7, "is_company": True, "type": "invoice", "vat": False,
            "partner_latitude": 48.1371543, "comment": "<p>Hello <b>you</b></p>",
        }
        row = round_trip("res.partner", {
            **values, "country_id": self.env.ref("base.de").id, "category_id": [[4, self.tag.id]],
            "child_ids": [[0, 0, {"name": "Child"}]],
        })
        self.assertEqual(row["country_id"], [self.env.ref("base.de").id, "Germany"])
        self.assertEqual(row["category_id"], self.tag.ids)
        self.assertEqual(self.env["res.partner"].browse(row["child_ids"]).name, "Child")
        for name, value in values.items():
            self.assertEqual(row[name], value, name)
            self.assertIs(type(row[name]), type(value), name)
        row = round_trip("res.currency.rate", {
            "name": "2025-11-17", "rate": 1.25, "currency_id": self.env.ref("base.USD").id,
        })
        self.assertEqual((row["name"], row["rate"]), ("2025-11-17", 1.25))
        if "properties" in self.env["res.partner"]._fields:  # Odoo 19
            definition = self.env["properties.base.definition"]._get_definition_for_property_field(
                "res.partner", "properties")
            definition.properties_definition = [{"name": "mcp_size", "string": "Size", "type": "char"}]
            row = round_trip("res.partner", {"name": "With Property", "properties": {"mcp_size": "XL"}})
            self.assertIn("XL", json.dumps(row["properties"]))

    @mute_logger("odoo.sql_db")
    def test_failed_tool_leaves_nothing_behind(self):
        self._expose("res.country", perm_create=True)
        self._expose("res.partner", perm_create=True)
        self._fails("create_records", "code", user=self.admin, outcome="error", model="res.country", records=[
            {"name": "MCP Land", "code": "Q1"}, {"name": "Other Land", "code": "DE"},
        ])
        self.assertFalse(self.env["res.country"].search([("code", "=", "Q1")]))
        self.assertIn("database", self._last_event().error_message)
        # The records exist when the second line fails.
        self._fails("create_records", ".", model="res.partner", outcome="error", records=[
            {"name": "Half Done"}, {"name": False, "type": "contact"},
        ])
        self.assertFalse(self.env["res.partner"].search([("name", "=", "Half Done")]))

    def test_unexpected_error(self):
        """Not a word about the reason, nothing written, but an event."""
        self._expose("res.partner", perm_write=True)
        contact = self.contacts[0]

        def broken_write(records, values):
            self.env.cr.execute("UPDATE res_partner SET color = 9 WHERE id = %s", [contact.id])
            raise ZeroDivisionError("secret detail")

        with patch.object(type(contact), "write", broken_write), mute_logger("odoo.addons.odoo_mcp_provider.mcpcore.server"):
            answer = self._rpc("tools/call", {"name": "update_records", "arguments": {
                "model": "res.partner", "ids": contact.ids, "values": {"city": "x"},
            }})
        self.assertEqual(answer["error"]["code"], -32603)
        self.assertNotIn("secret", json.dumps(answer))
        contact.invalidate_recordset()
        self.assertEqual(contact.color, 1)
        self.assertEqual(self._last_event().error_message, "Internal error (ZeroDivisionError)")

    def test_failed_tool_sends_nothing(self):
        """Hooks a failed tool registered are dropped."""
        self._expose("res.partner", perm_write=True)
        provider = self.env["odoo_mcp.server"].with_user(self.manager)
        tool = next(tool for tool in provider._tools() if tool.name == "update_records")
        arguments = {"model": "res.partner", "ids": self.contacts[0].ids, "values": {"city": "x"}}
        postcommit, precommit = self.env.cr.postcommit, self.env.cr.precommit
        self.addCleanup(postcommit.clear)
        self.addCleanup(precommit.clear)
        postcommit.clear()

        def notify_and_fail(records, values):
            postcommit.add(lambda: None)
            # What the tracking of changes leaves for the commit: it would run on records that are gone.
            precommit.add(lambda: None)
            precommit.data["mcp_test"] = records.ids
            raise ValidationError("no")

        with patch.object(type(self.contacts), "write", notify_and_fail):
            with self.assertRaises(ToolError):
                provider._call_tool(tool, arguments)
            self.assertEqual(len(postcommit), 0)
            self.assertEqual((len(precommit), dict(precommit.data)), (0, {}))

    def test_batch(self):
        """Odoo may repeat a batch as a whole, so it runs nothing that changes data."""
        self._expose("res.partner", perm_write=True)
        contact = self.contacts[0]
        response = self._http(token=self.keys[self.manager], body=[
            {"jsonrpc": "2.0", "id": index, "method": "tools/call", "params": {"name": tool, "arguments": {
                "model": "res.partner", **arguments,
            }}} for index, (tool, arguments) in enumerate((
                ("read_records", {"ids": contact.ids}), ("read_records", {"ids": [99999999]}),
                ("update_records", {"ids": contact.ids, "values": {"city": "Trier"}}),
            ))
        ])
        answers = response.json()
        self.assertEqual([answer["result"]["isError"] for answer in answers[:2]], [False, True])
        self.assertEqual(answers[2]["error"]["code"], -32600)
        contact.invalidate_recordset()
        self.assertNotEqual(contact.city, "Trier")
        self.assertEqual(self._events(order="id").mapped("outcome"), ["success", "error"])

    def test_concurrency_errors_reach_odoo(self):
        """Odoo runs the request again: the effect is there once, and so is the event."""
        self._expose("res.partner", perm_create=True)
        Server = type(self.env["odoo_mcp.server"])
        original, calls = Server._tool_create_records, []

        def conflicting(provider, **arguments):
            calls.append(1)
            result = original(provider, **arguments)
            if len(calls) == 1:
                provider.env.cr.execute("DO $$ BEGIN RAISE EXCEPTION 'simulated' USING ERRCODE = '40001'; END $$")
            return result

        with patch.object(Server, "_tool_create_records", conflicting), mute_logger("odoo.sql_db"):
            answer = self._ok("create_records", model="res.partner", records=[{"name": "MCP Retried"}])
        self.assertEqual(len(calls), 2)
        self.assertEqual(self.env["res.partner"].search([("name", "=", "MCP Retried")]).ids, answer["created_ids"])
        self.assertEqual(self._events().mapped("outcome"), ["success"])

    @mute_logger("odoo.sql_db")
    def test_database_errors_odoo_does_not_retry(self):
        """A statement timeout, for example, is a tool error, whatever the tool."""
        def times_out(records):
            records.env.cr.execute("DO $$ BEGIN RAISE EXCEPTION 'too slow' USING ERRCODE = '57014'; END $$")

        method = self._business_method(times_out)
        self._expose("res.partner", allowed_methods=method)
        self._fails("call_method", "too slow", model="res.partner", method=method, ids=self.contacts[0].ids,
                    outcome="error")
        self.assertEqual(self._last_event().error_message, "Refused by the database (QueryCanceled)")
        with patch.object(type(self.env["odoo_mcp.server"]), "_tool_count_records", lambda provider, **_kw: times_out(provider)):
            self._fails("count_records", "too slow", model="res.partner", outcome="error")

    def test_no_change_without_an_event(self):
        self._expose("res.partner", perm_write=True)
        contact = self.contacts[0]
        Event = type(self.Event)
        original = Event._log

        def broken_log(events, tool, model, outcome, **kwargs):
            if outcome == "success":
                raise RuntimeError("no event")
            return original(events, tool, model, outcome, **kwargs)

        arguments = {"model": "res.partner", "ids": contact.ids, "values": {"city": "Trier"}}
        with patch.object(Event, "_log", broken_log), mute_logger("odoo.addons.odoo_mcp_provider.mcpcore.server"):
            answer = self._rpc("tools/call", {"name": "update_records", "arguments": arguments})
        self.assertEqual(answer["error"]["code"], -32603)
        self.assertEqual(self._events().mapped("outcome"), ["error"])
        self.assertNotEqual(contact.city, "Trier")
        # Control characters in what the client sends are no way to get there.
        answer = self._rpc("tools/call", {"name": "update_records", "arguments": arguments},
                           headers={"User-Agent": "evil\x00agent\x07"})
        self.assertFalse(answer["result"]["isError"])
        event = self._last_event()
        self.assertEqual((event.outcome, event.user_agent), ("success", "evilagent"))

    @mute_logger("odoo.sql_db")
    def test_method_that_ends_the_transaction(self):
        """What it did is permanent, so the client must know, and so must the audit log."""
        contact = self.contacts[0]

        def commits(records, then=None):
            records.city = "Committed"
            records.env.cr.commit()
            records.city = "Not Committed"
            if then == "raise":
                raise ValidationError("changed my mind")
            if then == "conflict":
                # Must not be repeated by Odoo.
                records.env.cr.execute("DO $$ BEGIN RAISE EXCEPTION 'simulated' USING ERRCODE = '40001'; END $$")
            if then == "swallow":
                try:
                    records.env.cr.execute("SELECT 1 / 0")
                except psycopg2.Error:
                    pass

        method = self._business_method(commits)
        self._expose("res.partner", allowed_methods=method)
        for then in (None, "raise", "conflict", "swallow"):
            contact.city = "Before"
            self.env.flush_all()
            self._fails("call_method", "carried out at least in part", model="res.partner", method=method,
                        ids=contact.ids, arguments={"then": then}, outcome="error")
            self.assertIn("ended the database transaction", self._last_event().error_message)
            self.assertEqual(contact.city, "Committed", then)
        self.assertEqual(len(self._events()), 4)

    @mute_logger("odoo.sql_db", "odoo.addons.odoo_mcp_provider.mcpcore.server")
    def test_method_that_swallows_a_database_error(self):
        """The transaction is unusable then, but the savepoint is there: undone and recorded."""
        contact = self.contacts[0]

        def swallows(records):
            records.city = "Swallowed"
            records.flush_recordset()
            try:
                records.env.cr.execute("SELECT 1 / 0")
            except psycopg2.Error:
                pass

        method = self._business_method(swallows)
        self._expose("res.partner", allowed_methods=method)
        answer = self._rpc("tools/call", {"name": "call_method", "arguments": {
            "model": "res.partner", "method": method, "ids": contact.ids,
        }})
        self.assertEqual(answer["error"]["code"], -32603)
        self.assertEqual(self._events().mapped("outcome"), ["error"])
        self.assertNotEqual(contact.city, "Swallowed")

    def test_result_of_a_method(self):
        """An action is not success yet, and tokens stay in Odoo."""
        results = [
            {"type": "ir.actions.act_window", "res_model": "some.wizard", "target": "new"},
            {"type": "contact"},
            {"url": "/my/orders/1?access_token=s3cret&page=1", "access_token": "s3cret", "rows": [{"api_key": 1}]},
            "/my/orders/1?access_token=s3cret",
        ]
        method = self._business_method(lambda records, index: results[index])
        self._expose("res.partner", allowed_methods=method)
        answers = [
            self._ok("call_method", model="res.partner", method=method, ids=self.contacts[0].ids, arguments={"index": index})
            for index in range(len(results))
        ]
        self.assertEqual(answers[0]["result"], results[0])
        self.assertIn("may not be complete", answers[0]["note"])
        self.assertEqual(answers[1], {"result": {"type": "contact"}})
        self.assertEqual(answers[2]["result"], {
            "url": "/my/orders/1?access_token=[hidden]&page=1", "access_token": "[hidden]",
            "rows": [{"api_key": "[hidden]"}],
        })
        self.assertEqual(answers[3], {"result": "/my/orders/1?access_token=[hidden]"})

    def test_lookups_happen_once_per_call(self):
        self._expose("res.partner", perm_write=True)
        self._expose("res.partner.category", perm_create=True)
        self._expose("res.users")
        provider = self.env["odoo_mcp.server"].with_user(self.manager)
        tools = {tool.name: tool for tool in provider._tools()}

        def update(count):
            return {"model": "res.partner", "ids": self.contacts[0].ids, "values": {
                "category_id": [[0, 0, {"name": f"MCP Tag {index}"}] for index in range(count)],
            }}

        Exposure, Users = type(self.Exposure), type(self.env["res.users"])
        with patch.object(Exposure, "_exposures", autospec=True, side_effect=Exposure._exposures) as exposures:
            provider._call_tool(tools["update_records"], update(20))
        self.assertEqual(exposures.call_count, 1)
        with patch.object(Users, "fields_get", autospec=True, side_effect=Users.fields_get) as fields_get:
            provider._call_tool(tools["describe_model"], {"model": "res.users"})
        self.assertLessEqual(fields_get.call_count, 2)
        # The checks of 20 commands cost no query beyond those of one: the exposures.
        original = type(provider)._check_values

        def checked(provider, Model, values, depth=0):
            if depth:
                return original(provider, Model, values, depth)
            self.env.invalidate_all()
            with self.assertQueryCount(1):
                return original(provider, Model, values, depth)

        with patch.object(type(provider), "_check_values", checked):
            provider._call_tool(tools["update_records"], update(20))
        # Nothing is remembered from one call to the next.
        self.Exposure.search([("model", "=", "res.partner")]).perm_write = False
        with self.assertRaisesRegex(ToolError, "not permitted"):
            provider._call_tool(tools["update_records"], update(1))

    def test_call_method(self):
        self._expose("res.partner", allowed_methods="create_company\naddress_get\n")
        self._expose("res.partner.bank", allowed_methods="retrieve_acc_type")
        self._expose("res.currency", allowed_methods="amount_to_text")
        contact = self.contacts[0]
        answer = self._ok("call_method", model="res.partner", method="address_get", ids=contact.ids,
                          arguments={"adr_pref": ["contact"]})
        self.assertEqual(answer, {"result": {"contact": contact.id}})
        euro = self.env.ref("base.EUR")
        answer = self._ok("call_method", model="res.currency", method="amount_to_text", ids=euro.ids,
                          arguments={"amount": 3})
        self.assertIn("Three", answer["result"])
        # An @api.model method takes no ids.
        answer = self._ok("call_method", model="res.partner.bank", method="retrieve_acc_type",
                          arguments={"acc_number": "123"})
        self.assertEqual(answer, {"result": "bank"})
        self.assertIn("method retrieve_acc_type", self._last_event().summary)
        self._fails("call_method", "without ids", model="res.partner.bank", method="retrieve_acc_type", ids=[1],
                    arguments={"acc_number": "123"}, outcome="error")
        self._fails("call_method", "pass their ids", model="res.partner", method="address_get", outcome="error")
        self._fails("call_method", "Wrong arguments", model="res.partner", method="address_get", ids=contact.ids,
                    arguments={"nonsense": 1}, outcome="error")
        self._fails("call_method", "context", model="res.partner", method="address_get", ids=contact.ids,
                    arguments={"context": {"active_test": False}}, outcome="denied")
        for method in ("open_commercial_entity", "_compute_display_name", "write", "no_such_method"):
            self._fails("call_method", "is not permitted", model="res.partner", method=method, ids=contact.ids,
                        outcome="denied")
        self._fails("call_method", "not available", model="res.country", method="get_address_fields", ids=[1],
                    outcome="denied")

    def test_call_method_rechecks_the_list(self):
        """A private or generic method is refused even if it got into the list."""
        exposure = self._expose("res.partner")
        self.env.cr.execute(
            "UPDATE odoo_mcp_model SET allowed_methods = %s WHERE id = %s",
            ["_compute_display_name\nunlink\nsudo\nweb_save", exposure.id],
        )
        exposure.invalidate_recordset()
        for method, reason in (("_compute_display_name", "not the name of a public"), ("unlink", "generic"),
                               ("sudo", "generic"), ("web_save", "generic")):
            self._fails("call_method", reason, model="res.partner", method=method, ids=self.contacts[0].ids,
                        outcome="denied")
        self.assertTrue(self.contacts[0].exists())

    def test_json_safe(self):
        value = {
            1: (self.contacts, {"a"}), "d": fields.Date.to_date("2026-01-02"), "b": b"abc", "n": float("inf"),
            "t": fields.Datetime.to_datetime("2026-01-02 03:04:05"), "o": self.env.ref, "none": None, "x": 1.5,
        }
        safe = json_safe(value)
        self.assertEqual(safe["1"], [self.contacts.ids, ["a"]])
        self.assertEqual((safe["d"], safe["t"]), ("2026-01-02", "2026-01-02 03:04:05"))
        self.assertEqual((safe["b"], safe["n"], safe["none"], safe["x"]), ("3 bytes", "inf", None, 1.5))
        self.assertIsInstance(safe["o"], str)
        json.dumps(safe, allow_nan=False)

    # ------------------------------------------------------------------
    # Policy
    # ------------------------------------------------------------------
    def test_default_deny(self):
        for user in (self.manager, self.admin):
            for model in ("res.partner", "no.such.model", "base", "mail.thread"):
                error = self._fails("search_records", "is not available", user=user, model=model, outcome="denied")
                self.assertIn(model, error)
            self.assertEqual(self._tool_names(user), READ_TOOLS)

    def test_read_unlisted_models(self):
        self.params.set_param(PARAM_ALLOW_UNLISTED_READ, "True")
        self.assertTrue(self._ok("count_records", model="res.partner")["count"])
        models = {entry["model"]: entry for entry in self._ok("list_models", user=self.admin)["models"]}
        self.assertEqual(models["res.partner"]["operations"], ["read"])
        for model in ("ir.config_parameter", "res.users.apikeys", "odoo_mcp.event", "odoo_mcp.model",
                      "res.config.settings", "base", "base.language.export"):
            self.assertNotIn(model, models)
            self._fails("search_records", "is not available", user=self.admin, model=model, outcome="denied")
        self.assertEqual(self._tool_names(), READ_TOOLS)
        # A listed model keeps its own permissions.
        self._expose("res.country", perm_read=False)
        self._fails("count_records", "is not available", model="res.country", outcome="denied")
        self.params.set_param(PARAM_ALLOW_UNLISTED_READ, False)
        self._fails("count_records", "is not available", model="res.partner", outcome="denied")

    def test_each_permission(self):
        exposure = self._expose("res.partner", perm_read=False)
        contact = self.contacts[0]
        calls = {
            "perm_read": ("read_records", {"ids": contact.ids}),
            "perm_create": ("create_records", {"records": [{"name": "Permission Test"}]}),
            "perm_write": ("update_records", {"ids": contact.ids, "values": {"city": "Ulm"}}),
            "perm_unlink": ("delete_records", {"ids": self.contacts[2].ids}),
        }
        # Another model keeps every tool listed, so the refusal is the model's.
        self._expose("res.partner.category", perm_create=True, perm_write=True, perm_unlink=True)
        for granted in calls:
            exposure.write({permission: permission == granted for permission in calls})
            for permission, (tool, arguments) in calls.items():
                if permission != granted:
                    self._fails(tool, "is not permitted", model="res.partner", outcome="denied", **arguments)
            tool, arguments = calls[granted]
            self._ok(tool, model="res.partner", **arguments)
        self.assertEqual(contact.city, "Ulm")

    def test_tools_list_follows_the_permissions(self):
        exposure = self._expose("res.partner")
        self.assertEqual(self._tool_names(), READ_TOOLS)
        for permission, tool in (("perm_create", "create_records"), ("perm_write", "update_records"),
                                 ("perm_unlink", "delete_records")):
            exposure.write({"perm_create": False, "perm_write": False, "perm_unlink": False, permission: True})
            self.assertEqual(self._tool_names(), [*READ_TOOLS, tool])
        exposure.allowed_methods = "create_company"
        self.assertEqual(self._tool_names(), [*READ_TOOLS, "delete_records", "call_method"])
        # A tool that is not listed cannot be called either.
        answer = self._rpc("tools/call", {"name": "create_records", "arguments": {"model": "res.partner"}})
        self.assertEqual(answer["error"]["code"], -32602)
        definitions = {tool["name"]: tool for tool in self._rpc("tools/list")["result"]["tools"]}
        self.assertTrue(definitions["search_records"]["annotations"]["readOnlyHint"])
        self.assertTrue(definitions["delete_records"]["annotations"]["destructiveHint"])
        self.assertTrue(all(tool["inputSchema"]["additionalProperties"] is False for tool in definitions.values()))

    def test_write_protected_model(self):
        """Read at most, for an administrator and even if the database row says otherwise."""
        self._expose("res.partner", perm_write=True, perm_create=True, perm_unlink=True)
        exposure = self._expose("res.users")
        self._ok("read_records", user=self.admin, model="res.users", ids=self.reader.ids, fields=["login"])
        self.env.cr.execute(
            "UPDATE odoo_mcp_model SET perm_create = true, perm_write = true, perm_unlink = true WHERE id = %s",
            [exposure.id],
        )
        exposure.invalidate_recordset()
        for tool, arguments in (
            ("create_records", {"records": [{"name": "x", "login": "x"}]}),
            ("update_records", {"ids": self.reader.ids, "values": {"name": "x"}}),
            ("delete_records", {"ids": self.reader.ids}),
        ):
            self._fails(tool, "write-protected", user=self.admin, model="res.users", outcome="denied", **arguments)
        # Not through a relation of another model either.
        for values in (
            {"user_ids": [[1, self.reader.id, {"name": "x"}]]},
            {"user_ids": [[4, self.reader.id]]},
            {"user_ids": [[2, self.reader.id]]},
            {"user_ids": [[6, 0, [self.reader.id]]]},
        ):
            self._fails("update_records", "write-protected", user=self.admin, model="res.partner",
                        ids=self.contacts[0].ids, values=values, outcome="denied")

    def test_link_that_changes_a_protected_model(self):
        """The users of a company are the companies of a user, seen from the other side."""
        self._expose("res.company", perm_write=True)
        company = self.env["res.company"].create({"name": "MCP Second Company"})
        for command in ([4, self.reader.id], [6, 0, [self.reader.id]], [3, self.reader.id], [5]):
            self._fails("update_records", "write-protected", user=self.admin, model="res.company", ids=company.ids,
                        values={"user_ids": [command]}, outcome="denied")
        self.assertNotIn(company, self.reader.company_ids)

    def test_related_field_of_a_protected_model(self):
        """Writing a related field writes the model it stands for."""
        self._expose("res.company", perm_write=True)
        company = self.env["res.company"].create({"name": "MCP Third Company"})
        arguments = {"user": self.admin, "model": "res.company", "ids": company.ids, "values": {"email": "a@example.com"}}
        # It needs the permission to update that model, whether it is not exposed or for reading only.
        self._fails("update_records", "stored in res.partner, and updating", outcome="denied", **arguments)
        exposure = self._expose("res.partner")
        self._fails("update_records", "stored in res.partner, and updating", outcome="denied", **arguments)
        exposure.perm_write = True
        with patch.object(policy, "model_write_protected", lambda model: model == "res.partner"):
            self._fails("update_records", "stored in res.partner, which is write-protected", outcome="denied", **arguments)
        self._ok("update_records", **arguments)
        self.env.invalidate_all()
        self.assertEqual(company.partner_id.email, "a@example.com")
        # Reading needs no permission for the other model.
        exposure.unlink()
        self._ok("read_records", user=self.admin, model="res.company", ids=company.ids, fields=["email"])

    def test_email_of_a_user(self):
        """Whoever sets the address a password reset goes to owns the account."""
        def by_method(records, email):
            records.sudo().with_context({}).write({"email": email})

        method = self._business_method(by_method)
        self._expose("res.partner", perm_write=True, perm_create=True, allowed_methods=method)
        archived = new_test_user(self.env, login="mcp_archived", groups="base.group_user")
        archived.active = False
        company = self.env["res.company"].create({"name": "MCP Fourth Company"})
        self._expose("res.company", perm_write=True)
        self.outsider.partner_id.parent_id = self.company_partner
        mail = {"email": "attacker@example.com"}
        before = {user: user.partner_id.email for user in self.users | archived}
        for user, arguments in (
            (self.admin, {"ids": self.reader.partner_id.ids, "values": mail}),
            (self.admin, {"ids": self.admin.partner_id.ids, "values": mail}),  # the owner of the key
            (self.manager, {"ids": self.portal.partner_id.ids, "values": mail}),
            (self.admin, {"ids": archived.partner_id.ids, "values": mail}),
            (self.admin, {"ids": [self.contacts[0].id, self.reader.partner_id.id], "values": {"city": "x", **mail}}),
            (self.admin, {"ids": self.company_partner.ids, "values": {
                "child_ids": [[1, self.outsider.partner_id.id, mail]],
            }}),
        ):
            self._fails("update_records", "belongs to a user account", user=user, model="res.partner", outcome="denied",
                        **arguments)
            self.assertEqual(self._last_event().error_message, "E-mail address of a user account's contact")
        # Through a related field of another model, and through a method that drops the context.
        company.partner_id = self.reader.partner_id
        self._fails("update_records", "belongs to a user account", user=self.admin, model="res.company",
                    ids=company.ids, values=mail, outcome="denied")
        self._fails("call_method", "belongs to a user account", user=self.admin, model="res.partner", method=method,
                    ids=self.reader.partner_id.ids, arguments=mail, outcome="denied")
        self.env.invalidate_all()
        self.assertEqual({user: user.partner_id.email for user in before}, before)

        # Other fields of such a contact, the address of any other contact, and everything outside of MCP.
        self._ok("update_records", user=self.admin, model="res.partner", ids=self.reader.partner_id.ids, values={"city": "Bonn"})
        self._ok("update_records", model="res.partner", ids=self.contacts.ids, values=mail)
        self._ok("create_records", model="res.partner", records=[{"name": "New", **mail}])
        self.reader.partner_id.with_user(self.admin).write({"email": "changed@example.com"})
        self.assertEqual(self.reader.email, "changed@example.com")

    def test_templates_are_write_protected(self):
        """Their expressions run with the rights of whoever renders them.

        base has no such model, so contacts and companies stand in for templates here.
        """
        exposure = self._expose("res.partner", perm_write=True)
        with patch.object(model_access, "RENDER_MIXIN", "format.address.mixin"):
            self.assertEqual(self._tool_names(), READ_TOOLS)
            self.assertEqual(self._ok("list_models")["models"][0]["operations"], ["read"])
            exposure.invalidate_recordset()
            self.assertTrue(exposure.write_protected)
            other = self._expose("res.partner.category", perm_write=True)
            self._fails("update_records", "write-protected", model="res.partner", ids=self.contacts[0].ids,
                        values={"city": "x"}, outcome="denied")
            other.unlink()
            with self.assertRaises(ValidationError):
                self._expose("res.company", perm_write=True)
            self._ok("read_records", model="res.partner", ids=self.contacts[0].ids)
        for model in ("mail.template", "mail.compose.message", "sms.template"):
            if model in self.env:
                with self.assertRaises(ValidationError, msg=model):
                    self._expose(model, perm_write=True)

    def test_definition_of_properties_cannot_be_written(self):
        """It may name any model, and reading it back returns the names of that model's records."""
        self._expose("res.partner", perm_write=True)
        with patch.object(self.env["res.partner"]._fields["comment"], "type", "properties_definition"):
            for value in ([{"name": "a", "type": "many2many", "comodel": "res.users", "default": [1]}], False):
                self._fails("update_records", "defines properties", model="res.partner", ids=self.contacts[0].ids,
                            values={"comment": value}, outcome="denied")

    def test_sensitive_fields(self):
        self._expose("res.users")
        self._expose("res.partner", perm_write=True)
        for tool, arguments in (
            ("search_records", {"fields": ["login", "password"]}),
            ("search_records", {"domain": [["password", "=like", "a%"]]}),
            ("search_records", {"domain": [["partner_id.user_ids.password", "!=", False]]}),
            ("search_records", {"order": "password"}),
            ("count_records", {"domain": [["login", "=", "x"], ["new_password", "!=", False]]}),
            ("read_records", {"ids": self.reader.ids, "fields": ["password"]}),
            ("describe_model", {"fields": ["password"]}),
            ("aggregate_records", {"groupby": ["password"]}),
            ("aggregate_records", {"aggregates": ["password:max"]}),
        ):
            self._fails(tool, "may hold a password", user=self.admin, model="res.users", outcome="denied", **arguments)
        self._fails("update_records", "may hold a password", model="res.partner", ids=self.contacts[0].ids,
                    values={"signup_token": "x"}, outcome="denied")

    def test_hidden_fields(self):
        """What the administrator hides for a model is treated like a field that may hold a secret."""
        partners = self._expose("res.partner", perm_create=True, perm_write=True, hidden_fields=" ref \n\nvat")
        self._expose("res.company")
        self._expose("res.partner.bank")
        self.assertEqual(partners._hidden_field_names(), {"ref", "vat"})
        contact = self.contacts[0]
        contact.write({"ref": "MCP-REF", "vat": "DE123456789"})
        for tool, arguments in (
            ("search_records", {"fields": ["name", "ref"]}),
            ("search_records", {"domain": [["ref", "=like", "MCP%"]]}),
            ("search_records", {"domain": [["parent_id.vat", "!=", False]]}),
            ("search_records", {"order": "ref"}),
            ("count_records", {"domain": [["name", "!=", "x"], ["vat", "ilike", "DE"]]}),
            ("read_records", {"ids": contact.ids, "fields": ["vat"]}),
            ("describe_model", {"fields": ["ref"]}),
            ("aggregate_records", {"groupby": ["ref"]}),
            ("aggregate_records", {"groupby": ["city"], "aggregates": ["vat:max"]}),
            ("update_records", {"ids": contact.ids, "values": {"ref": "x"}}),
            ("update_records", {"ids": self.company_partner.ids, "values": {"child_ids": [[1, contact.id, {"vat": "x"}]]}}),
            ("create_records", {"records": [{"name": "MCP Hidden", "ref": "x"}]}),
        ):
            self._fails(tool, "the administrator has hidden it", model="res.partner", outcome="denied", **arguments)
            self.assertRegex(self._last_event().error_message, "^Hidden field (ref|vat)$")
        # A search by name would look into ref and vat as well (_rec_names_search of res.partner).
        for model, domain in (
            ("res.partner.bank", [["partner_id", "ilike", "DE123"]]),
            ("res.partner", [["parent_id", "not ilike", "MCP-REF"]]),
            ("res.partner", [["display_name", "ilike", "DE123"]]),
            ("res.partner.bank", [["partner_id.display_name", "=", "MCP-REF"]]),
        ):
            error = self._fails("count_records", "also looks into its field 'ref'", model=model, domain=domain,
                                outcome="denied")
            self.assertRegex(error, r"for example (partner_id\.|parent_id\.)?name")
        self.assertEqual(self._ok("count_records", model="res.partner", domain=[
            ["id", "=", contact.id], ["name", "ilike", "MCP"],
        ])["count"], 1)
        self._ok("count_records", model="res.partner.bank", domain=[["partner_id.name", "ilike", "MCP"]])
        # Through another model: a path into the model, and a related field that stands for the hidden one.
        self._fails("search_records", "the administrator has hidden it", model="res.partner.bank",
                    domain=[["partner_id.ref", "=", "MCP-REF"]], outcome="denied")
        self._fails("search_records", "not available by policy", model="res.company", fields=["vat"], outcome="denied")
        names = [field["name"] for field in self._ok("describe_model", model="res.partner")["fields"]]
        self.assertFalse({"ref", "vat"} & set(names))
        self.assertIn("city", names)
        self.assertNotIn("vat", [field["name"] for field in self._ok("describe_model", model="res.company")["fields"]])
        self.env.invalidate_all()
        self.assertEqual((contact.ref, contact.vat), ("MCP-REF", "DE123456789"))
        # Everything else works as before, and the list is read anew for every call.
        answer = self._ok("search_records", model="res.partner", domain=[["id", "=", contact.id]], fields=["name", "city"])
        self.assertEqual(answer["records"][0]["name"], contact.name)
        partners.hidden_fields = False
        answer = self._ok("read_records", model="res.partner", ids=contact.ids, fields=["ref", "vat"])
        self.assertEqual(answer["records"], [{"id": contact.id, "ref": "MCP-REF", "vat": "DE123456789"}])

    def test_hidden_fields_and_a_name_search_of_the_model_itself(self):
        """Code that searches by name may read any field: product.product looks into the barcode."""
        partners = self._expose("res.partner", hidden_fields="city")
        self._expose("res.partner.bank")
        contact = self.contacts[0]
        contact.city = "Zanzibar"
        by_name = (
            ("res.partner", [["display_name", "=", "Zanzibar"]]),
            ("res.partner", [["parent_id", "ilike", "Zanz"]]),
            ("res.partner.bank", [["partner_id", "ilike", "Zanz"]]),
            ("res.partner.bank", [["partner_id.display_name", "ilike", "Zanz"]]),
        )
        # city is not among the fields Odoo lists for the search by name of a contact: nothing to refuse.
        for model, domain in by_name:
            self._ok("count_records", model=model, domain=domain)

        def by_city(records, operator, value):
            return [("city", operator, value)]

        # The model searches in code of its own, as product.product does: what it reads cannot be told.
        with patch.object(type(self.env["res.partner"]), "_search_display_name", by_city):
            for model, domain in by_name:
                error = self._fails("count_records", "fields of its own choice", model=model, domain=domain,
                                    outcome="denied")
                self.assertRegex(error, r"for example (partner_id\.|parent_id\.)?(complete_name|name)")
                self.assertEqual(
                    self._last_event().error_message,
                    "Search by name on a model with hidden fields and a name search of its own",
                )
            # By ID or on a single field it still works ...
            self._ok("count_records", model="res.partner", domain=[["parent_id", "=", self.company_partner.id]])
            self._ok("count_records", model="res.partner.bank", domain=[["partner_id.name", "ilike", "MCP"]])
            # ... and without hidden fields the search by name is Odoo's business.
            partners.hidden_fields = False
            for model, domain in by_name:
                self._ok("count_records", model=model, domain=domain)

    def test_tokens_inside_text_stay_in_odoo(self):
        """A link in a text must not give away what the field of that name would not."""
        self._expose("res.partner")
        contact = self.contacts[0]
        contact.street = "see /my/orders/1?access_token=s3cret&page=1"
        hidden = "see /my/orders/1?access_token=[hidden]&page=1"
        answer = self._ok("read_records", model="res.partner", ids=contact.ids, fields=["street", "name"])
        self.assertEqual(answer["records"], [{"id": contact.id, "street": hidden, "name": "MCP Contact 1"}])
        answer = self._ok("search_records", model="res.partner", domain=[["id", "=", contact.id]], fields=["street"])
        self.assertEqual(answer["records"], [{"id": contact.id, "street": hidden}])
        answer = self._ok("aggregate_records", model="res.partner", domain=[["id", "=", contact.id]], groupby=["street"])
        self.assertEqual(answer["groups"], [{"street": hidden, "__count": 1}])

    def test_code_fields_cannot_be_written(self):
        """A field whose text Odoo runs as code can be read at most."""
        self._expose("res.partner", perm_create=True, perm_write=True)
        contact = self.contacts[0]
        # Base has no such field outside the write-protected models: let one of res.partner stand in.
        with patch.object(policy, "CODE_FIELD_NAMES", frozenset({"city"})):
            self._fails("update_records", "holds code", model="res.partner", ids=contact.ids,
                        values={"city": "x"}, outcome="denied")
            self.assertEqual(self._last_event().error_message, "Code field city")
            self._fails("create_records", "holds code", model="res.partner",
                        records=[{"name": "MCP Code", "city": "x"}], outcome="denied")
            self._fails("update_records", "holds code", model="res.partner", ids=self.company_partner.ids,
                        values={"child_ids": [[1, contact.id, {"city": "x"}]]}, outcome="denied")
            self._ok("read_records", model="res.partner", ids=contact.ids, fields=["city"])
        self.assertFalse(contact.city)
        self._ok("update_records", model="res.partner", ids=contact.ids, values={"city": "x"})

    def test_domain_paths(self):
        self._expose("res.partner")
        path = [["country_id.code", "=", "DE"]]
        self._fails("count_records", "'res.country' is not available", model="res.partner", domain=path, outcome="denied")
        self._fails("aggregate_records", "'res.country' is not available", model="res.partner", domain=path)
        # A text comparison searches the other model, an ID or false does not.
        self._fails("count_records", "'res.country' is not available", model="res.partner",
                    domain=[["country_id", "ilike", "germ"]], outcome="denied")
        self._fails("count_records", "'res.country' is not available", model="res.partner",
                    domain=[["country_id", "in", ["Germany"]]], outcome="denied")
        # Whatever is not an ID or false may be looked for among the names (a number with ilike, on Odoo 19).
        for operator, value in (
            ("ilike", "4711"), ("=", "4711"), ("=", True), ("=", 0), ("=", -1), ("=", 1.5), ("=", None),
            ("in", [1, True]), ("in", [1, 0]), ("not in", [1, "x"]), ("!=", 2.5), (">", 1), ("<=", 1), ("=?", 1),
            ("child_of", 1), ("parent_of", [1]),
        ):
            for model, field in (("res.company", "company_id"), ("res.country", "country_id")):
                if (operator, model) in (("child_of", "res.country"), ("parent_of", "res.country")):
                    continue  # no hierarchy
                self._fails("count_records", f"'{model}' is not available", model="res.partner",
                            domain=[[field, operator, value]], outcome="denied")
        for operator, value in (("=", False), ("!=", False), ("in", [1, False]), ("not in", [1]), ("in", [])):
            self._ok("count_records", model="res.partner", domain=[["country_id", operator, value]])
        self._ok("count_records", model="res.partner", domain=[["country_id", "=", self.env.ref("base.de").id]])
        exposure = self._expose("res.country", perm_read=False, perm_write=True)
        self._fails("count_records", "not permitted", model="res.partner", domain=path, outcome="denied")
        exposure.perm_read = True
        self.assertTrue(self._ok("count_records", model="res.partner", domain=path)["count"])
        self.assertTrue(self._ok("count_records", model="res.partner", domain=[["country_id", "ilike", "germ"]])["count"])
        # Several steps: each model counts.
        self._fails("count_records", "'res.users' is not available", model="res.partner",
                    domain=[["child_ids.user_ids.login", "=", "admin"]], outcome="denied")

    def test_commands_need_the_other_model(self):
        self._expose("res.partner", perm_create=True, perm_write=True)
        contact = self.contacts[0]

        def update(command):
            return {"model": "res.partner", "ids": contact.ids, "values": {"category_id": [command]}}

        self._ok("update_records", **update([4, self.tag.id]))
        self._ok("update_records", **update([3, self.tag.id]))
        self._ok("update_records", **update([6, 0, [self.tag.id]]))
        self._ok("update_records", **update([5]))
        exposure = self._expose("res.partner.category")
        commands = {
            "perm_create": [0, 0, {"name": "By Command"}],
            "perm_write": [1, self.tag.id, {"name": "Renamed"}],
            "perm_unlink": [2, self.tag.id],
        }
        for command in commands.values():
            self._fails("update_records", "not permitted", outcome="denied", **update(command))
        for permission, command in commands.items():
            exposure[permission] = True
            self._ok("update_records", **update(command))
        self.assertTrue(self.env["res.partner.category"].search([("name", "=", "By Command")]))
        self.assertFalse(self.tag.exists())
        # Nested values are checked like top-level ones.
        self._fails("update_records", "no field 'nonsense'", **update([0, 0, {"name": "x", "nonsense": 1}]))
        self._fails("update_records", "may hold a password", **update([0, 0, {"name": "x", "partner_ids": [
            [0, 0, {"name": "x", "signup_token": "x"}],
        ]}]))

    def test_one2many_links_change_the_lines(self):
        self._expose("res.country", perm_write=True)
        germany = self.env.ref("base.de")
        state = germany.state_ids[0]
        exposure = self._expose("res.country.state")

        def update(command):
            return {"model": "res.country", "ids": germany.ids, "values": {"state_ids": [command]}, "user": self.admin}

        for command in ([4, state.id], [3, state.id], [5], [6, 0, [state.id]]):
            self._fails("update_records", "not permitted", outcome="denied", **update(command))
        exposure.perm_unlink = True
        self._fails("update_records", "Updating", outcome="denied", **update([4, state.id]))
        exposure.perm_write = True
        self._ok("update_records", **update([4, state.id]))

    def test_access_rights_of_the_user_apply(self):
        self._expose("res.partner", perm_create=True, perm_write=True, perm_unlink=True)
        with mute_logger("odoo.addons.base.models.ir_model"):
            for tool, arguments in (
                ("create_records", {"records": [{"name": "Not Allowed"}]}),
                ("update_records", {"ids": self.contacts[0].ids, "values": {"city": "Nowhere"}}),
                ("delete_records", {"ids": self.contacts[0].ids}),
            ):
                self._fails(tool, ".", user=self.reader, model="res.partner", outcome="denied", **arguments)
        self.assertNotEqual(self.contacts[0].city, "Nowhere")
        # A model only administrators may read.
        self._expose("ir.cron")
        with mute_logger("odoo.addons.base.models.ir_model"):
            self._fails("search_records", ".", model="ir.cron", outcome="denied")
            self._fails("describe_model", ".", model="ir.cron", outcome="denied")
        self._ok("search_records", user=self.admin, model="ir.cron")

    def test_record_rules_of_the_user_apply(self):
        self._expose("res.partner", perm_write=True)
        self.env["ir.rule"].create({
            "name": "MCP test", "model_id": self.env["ir.model"]._get("res.partner").id,
            "domain_force": [("id", "!=", self.contacts[0].id)],
            "groups": [(4, self.env.ref("base.group_user").id)],
        })
        # Other rules for the group would be combined with OR.
        self.env["ir.rule"].search([
            ("model_id.model", "=", "res.partner"), ("name", "!=", "MCP test"), ("groups", "!=", False),
        ]).active = False
        domain = [["id", "in", self.contacts.ids]]
        self.assertEqual(self._ok("count_records", model="res.partner", domain=domain)["count"], 2)
        answer = self._ok("aggregate_records", model="res.partner", domain=domain)
        self.assertEqual(answer["groups"], [{"__count": 2}])
        with mute_logger("odoo.addons.base.models.ir_rule"):
            self._fails("read_records", ".", model="res.partner", ids=self.contacts[0].ids, outcome="denied")
            self._fails("update_records", ".", model="res.partner", ids=self.contacts[0].ids, values={"city": "x"},
                        outcome="denied")
        # A record out of reach is answered like one that does not exist; only the audit log tells them apart.
        out_of_reach, unused = self.contacts[0].id, 99999999
        for tool, arguments in (
            ("read_records", {}), ("update_records", {"values": {"city": "x"}}), ("delete_records", {}),
        ):
            if tool == "delete_records":
                self.Exposure.search([("model", "=", "res.partner")]).perm_unlink = True
            hidden = self._fails(tool, "no records with these IDs", model="res.partner", ids=[out_of_reach],
                                 outcome="denied", **arguments)
            self.assertEqual(self._last_event().error_message, "Records the user may not read")
            missing = self._fails(tool, "no records with these IDs", model="res.partner", ids=[unused],
                                  outcome="error", **arguments)
            self.assertEqual(hidden.replace(str(out_of_reach), "N"), missing.replace(str(unused), "N"))
        self.assertTrue(self.contacts[0].exists())

    # ------------------------------------------------------------------
    # Audit
    # ------------------------------------------------------------------
    def test_audit_events(self):
        self._expose("res.partner", perm_create=True, perm_write=True)
        marker = "Zanzibar"
        created = self._ok("create_records", model="res.partner", records=[{"name": marker, "city": marker}])
        event = self._last_event()
        self.assertEqual((event.user_id, event.tool, event.model, event.outcome),
                         (self.manager, "create_records", "res.partner", "success"))
        self.assertEqual(event.summary, f"1 records, fields city, name, created ids {created['created_ids'][0]}")
        self.assertTrue(event.ip_address)
        self.assertIn("python-requests", event.user_agent)
        self.assertGreaterEqual(event.duration_ms, 0)

        self._ok("search_records", model="res.partner", domain=[["name", "=", marker]], fields=["name"])
        self.assertEqual(self._last_event().summary, "returned 1 records")
        ids = created["created_ids"]
        self._ok("update_records", model="res.partner", ids=ids, values={"city": marker})
        self.assertEqual(self._last_event().summary, f"ids {ids[0]}, fields city")

        # Failures: refused by this module, by the core, by Odoo and by the database.
        self._fails("read_records", marker, model=marker, ids=[1], outcome="denied")
        self.assertFalse(self._last_event().model)
        self._fails("update_records", ".", model="res.partner", ids=ids, values={marker.lower(): marker}, outcome="error")
        self._fails("search_records", marker, model="res.partner", domain=[["name", marker, 1]], outcome="error")
        with mute_logger("odoo.sql_db"):
            self._fails("search_records", marker, model="res.partner", domain=[["color", "=", marker]], outcome="error")
        with patch.object(type(self.env["res.partner"]), "write", side_effect=ValidationError(f"Bad city {marker}")):
            self._fails("update_records", marker, model="res.partner", ids=ids, values={"city": marker}, outcome="error")
        self.assertEqual(self._last_event().error_message, "Refused by Odoo (ValidationError)")
        with mute_logger("odoo.addons.base.models.ir_model"):
            self._fails("update_records", ".", user=self.reader, model="res.partner", ids=ids, values={"city": marker},
                        outcome="denied")
        self.assertEqual(self._last_event().user_id, self.reader)

        self.assertEqual(len(self._events()), 9)
        for event in self._events():
            recorded = " ".join(str(event[name]) for name in ("tool", "model", "summary", "error_message"))
            self.assertNotIn(marker.lower(), recorded.lower())
        self.assertTrue(all(event.error_message for event in self._events() if event.outcome != "success"))

    def test_old_events_are_deleted(self):
        def old_event(days):
            event = self.Event._log("count_records", "res.partner", "success")
            event.flush_recordset()
            self.env.cr.execute(
                "UPDATE odoo_mcp_event SET create_date = now() at time zone 'utc' - make_interval(days => %s) "
                "WHERE id = %s", [days, event.id],
            )
            event.invalidate_recordset()
            return event

        # Without a setting, events are kept for 180 days.
        self.params.search([("key", "=", PARAM_EVENT_RETENTION)]).unlink()
        self.assertEqual(self.Event._retention_days(), 180)
        recent, expired = old_event(170), old_event(190)
        self.Event._gc_events()
        self.assertTrue(recent.exists())
        self.assertFalse(expired.exists())
        self.params.set_param(PARAM_EVENT_RETENTION, "30")
        self.Event._gc_events()
        self.assertFalse(recent.exists())
        # 0 keeps everything; nonsense falls back to the default.
        self.params.set_param(PARAM_EVENT_RETENTION, "0")
        ancient = old_event(4000)
        self.Event._gc_events()
        self.assertTrue(ancient.exists())
        for value in ("-5", "soon"):
            self.params.set_param(PARAM_EVENT_RETENTION, value)
            self.assertEqual(self.Event._retention_days(), 180)
        self.params.set_param(PARAM_EVENT_RETENTION, "9" * 12)  # no date is that old
        self.Event._gc_events()
        self.assertTrue(ancient.exists())


@tagged("post_install", "-at_install")
class TestMcpRateLimit(McpCase):
    # On its own: in a test, now() is the start of the class, and only the last minute counts.

    def test_rate_limit(self):
        self._expose("res.partner")
        config = self.env["odoo_mcp.server"]._config()
        self.assertEqual((config.max_records, config.rate_limit), (200, 120))  # without any setting
        self.params.set_param(PARAM_RATE_LIMIT, "2")
        for _index in range(2):
            self._ok("count_records", model="res.partner")
        self._fails("count_records", "limit of 2 calls per minute", model="res.partner")
        self.assertEqual(len(self._events()), 2)
        # Per user, and without calls nothing is limited.
        self._ok("count_records", user=self.reader, model="res.partner")
        self._rpc("tools/list")
        self.params.set_param(PARAM_RATE_LIMIT, "0")
        self._ok("count_records", model="res.partner")


@tagged("post_install", "-at_install")
class TestMcpAdministration(McpCase):

    @mute_logger("odoo.sql_db")
    def test_exposure_constraints(self):
        for model in ("ir.config_parameter", "res.users.apikeys", "odoo_mcp.event", "base"):
            with self.assertRaises(ValidationError, msg=model):
                self._expose(model)
        for values in ({"perm_create": True}, {"perm_write": True}, {"perm_unlink": True},
                       {"allowed_methods": "action_reset_password"}):
            with self.assertRaises(ValidationError, msg=values):
                self._expose("res.users", **values)
        self.assertTrue(self._expose("res.users").write_protected)
        for method in ("_compute_display_name", "write", "sudo", "web_save", "no_such_method", "name", "a b"):
            with self.assertRaises(ValidationError, msg=method):
                self._expose("res.partner", allowed_methods=f"create_company\n{method}")
            # The reason reaches the administrator through a text that can be translated.
            self.assertIn(model_access.method_problem(self.env["res.partner"], method), self.Exposure._problem_texts(), method)
        for hidden in ("no_such_field", "name\nno_such_field", "id", "display_name", "parent_id.name"):
            with self.assertRaises(ValidationError, msg=hidden):
                self._expose("res.partner", hidden_fields=hidden)
        exposure = self._expose("res.partner", allowed_methods=" create_company \n\n address_get")
        self.assertEqual(exposure._method_names(), ["create_company", "address_get"])
        self.assertEqual(exposure.model, "res.partner")
        with self.assertRaises(psycopg2.IntegrityError), self.env.cr.savepoint():
            self._expose("res.partner")

    def test_models_are_for_administrators_only(self):
        """The tests above run as superuser; this is what the access file grants."""
        for model in ("odoo_mcp.model", "odoo_mcp.event"):
            self.env[model].with_user(self.admin).search([], limit=1).read()
            with self.assertRaises(AccessError, msg=model):
                self.env[model].with_user(self.manager).search([], limit=1)
        with Form(self.Exposure.with_user(self.admin)) as form:
            form.model_id = self.env["ir.model"]._get("res.partner")
            form.perm_write = True
            form.allowed_methods = "create_company"
        exposure = form.record
        self.assertEqual((exposure.model, exposure.perm_read, exposure.perm_write), ("res.partner", True, True))
        # Choosing a protected model takes the write permissions back.
        with Form(exposure) as form:
            form.model_id = self.env["ir.model"]._get("res.users")
        self.assertFalse(exposure.perm_write or exposure.allowed_methods)
        exposure.unlink()
        event = self.Event._log("count_records", "res.partner", "success")
        for change in (lambda: event.with_user(self.admin).write({"tool": "x"}), event.with_user(self.admin).unlink):
            with self.assertRaises(AccessError):
                change()

    def test_views_load_for_an_administrator(self):
        for xmlid in ("action_odoo_mcp_model", "action_odoo_mcp_event", "action_odoo_mcp_users"):
            action = self.env.ref(f"odoo_mcp_provider.{xmlid}")
            modes = [(False, mode) for mode in action.view_mode.split(",")] + [(False, "search")]
            self.assertTrue(self.env[action.res_model].with_user(self.admin).get_views(modes)["views"], xmlid)

    def test_users_with_access(self):
        """The menu opens the group, and an administrator can add users there."""
        action = self.env.ref("odoo_mcp_provider.action_odoo_mcp_users")
        group = self.env.ref(GROUP_USER)
        self.assertEqual((action.res_model, action.res_id), ("res.groups", group.id))
        self.assertFalse(self.outsider.has_group(GROUP_USER))
        with Form(group.with_user(self.admin), view=action.view_id) as form:
            getattr(form, compat.group_users_field(group)).add(self.outsider)
        self.assertTrue(self.outsider.has_group(GROUP_USER))

    def test_settings(self):
        Settings = self.env["res.config.settings"].with_user(self.admin)
        arch = Settings.get_views([(False, "form")])["views"]["form"]["arch"]
        for name in ("endpoint_url", "allow_http", "allow_unlisted_read", "allowed_origins", "max_records",
                     "rate_limit", "event_retention_days", "accept_general_keys"):
            self.assertIn(f'name="odoo_mcp_{name}"', arch)
        for xmlid in ("action_odoo_mcp_users", "action_odoo_mcp_model"):
            self.assertIn(f'name="{self.env.ref(f"odoo_mcp_provider.{xmlid}").id}"', arch)
        # What the form shows before anything is saved (a computed field stayed empty there).
        shown = Settings.onchange({}, [], {"odoo_mcp_endpoint_url": {}})["value"]
        self.assertEqual(shown["odoo_mcp_endpoint_url"], f"{self.base_url()}/mcp")
        settings = Settings.create({})
        self.assertEqual(settings.odoo_mcp_endpoint_url, f"{self.base_url()}/mcp")
        self.assertEqual((settings.odoo_mcp_max_records, settings.odoo_mcp_rate_limit,
                          settings.odoo_mcp_event_retention_days), (200, 120, 180))
        settings.write({
            "odoo_mcp_allowed_origins": "https://a.example.com, https://b.example.com:8443\nhttp://localhost:6274",
            "odoo_mcp_max_records": 50, "odoo_mcp_rate_limit": 0, "odoo_mcp_event_retention_days": 0,
            "odoo_mcp_allow_unlisted_read": True, "odoo_mcp_allow_http": False, "odoo_mcp_accept_general_keys": True,
        })
        settings.execute()
        config = self.env["odoo_mcp.server"]._config()
        self.assertEqual(
            config.allowed_origins, ["https://a.example.com", "https://b.example.com:8443", "http://localhost:6274"]
        )
        self.assertEqual((config.allow_http, config.allow_unlisted_read, config.accept_general_keys), (False, True, True))
        self.assertEqual((config.max_records, config.rate_limit), (50, 0))
        self.assertEqual(self.Event._retention_days(), 0)
        settings = Settings.create({})
        self.assertEqual(settings.odoo_mcp_rate_limit, 0)
        self.assertEqual(settings.odoo_mcp_allowed_origins.count("\n"), 2)
        for values in (
            {"odoo_mcp_allowed_origins": "*"}, {"odoo_mcp_allowed_origins": "https://a.example.com/path"},
            {"odoo_mcp_allowed_origins": "a.example.com"}, {"odoo_mcp_max_records": 0},
            {"odoo_mcp_max_records": 5000}, {"odoo_mcp_rate_limit": -1},
            {"odoo_mcp_event_retention_days": -1}, {"odoo_mcp_event_retention_days": 36501},
        ):
            with self.assertRaises(ValidationError, msg=values):
                Settings.create(values).execute()

    @mute_logger("odoo.addons.base.models.res_config")
    def test_settings_with_unusable_parameters(self):
        """What somebody wrote into a parameter by hand must not keep other settings from being saved."""
        Settings = self.env["res.config.settings"].with_user(self.admin)
        for max_records, rate_limit, days, effective in (
            ("5000", "-1", "-1", (1000, 120, 180)),
            ("abc", "abc", "abc", (200, 120, 180)),
            ("0", "9" * 30, "9" * 30, (200, 2**31 - 1, 36500)),
        ):
            self.params.set_param(PARAM_MAX_RECORDS, max_records)
            self.params.set_param(PARAM_RATE_LIMIT, rate_limit)
            self.params.set_param(PARAM_EVENT_RETENTION, days)
            self.params.set_param(PARAM_ALLOWED_ORIGINS, "nonsense\nhttps://a.example.com")
            settings = Settings.create({"odoo_mcp_allow_unlisted_read": True})
            self.assertEqual((settings.odoo_mcp_max_records, settings.odoo_mcp_rate_limit,
                              settings.odoo_mcp_event_retention_days), effective)
            settings.execute()
            config = self.env["odoo_mcp.server"]._config()
            self.assertEqual((config.max_records, config.rate_limit, self.Event._retention_days()), effective)
        with self.assertRaises(ValidationError):
            Settings.create({"odoo_mcp_allowed_origins": "nonsense\nmore nonsense"}).execute()

    def test_nobody_has_access_after_installation(self):
        group = self.env.ref(GROUP_USER)
        tested = self.manager | self.reader | self.admin | self.outsider | self.portal
        self.assertFalse(group[compat.group_users_field(group)] - tested)
