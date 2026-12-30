import re

from odoo import api, fields, models
from odoo.exceptions import AccessError, ValidationError

from .. import compat
from ..mcpcore import policy

_METHOD_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_]*")
# Every record is answered with its ID, and with its name wherever another record points to it.
ALWAYS_VISIBLE_FIELDS = frozenset({"id", "display_name"})
# Its templates are evaluated with the rights of whoever renders them: editing one means running code.
RENDER_MIXIN = "mail.render.mixin"


def write_protected(env, model):
    """Whether a model can be read at most: by the fixed policy, or because its records are templates."""
    if policy.model_write_protected(model):
        return True
    registry = env.registry
    return model in registry and RENDER_MIXIN in registry and issubclass(registry[model], registry[RENDER_MIXIN])


def method_problem(model, name):
    """Why ``call_method`` must not call this method, or None."""
    if not _METHOD_NAME.fullmatch(name):
        return "is not the name of a public method"
    # The model "base" is what every model inherits from: BaseModel and the
    # extensions other modules make to it (web_save, onchange, ...).
    if hasattr(type(model.env["base"]), name):
        return "is a generic method every model has; use the tools for reading and writing records instead"
    try:
        compat.public_method(model, name)
    except AttributeError:
        return "does not exist"
    except AccessError:
        return "is private and cannot be called remotely"
    return None


class OdooMcpModel(models.Model):
    """A model MCP clients may work with, and what they may do with it."""

    _name = "odoo_mcp.model"
    _description = "MCP Exposed Model"
    _order = "model"
    _rec_name = "model_id"

    model_id = fields.Many2one(
        "ir.model", required=True, ondelete="cascade",
        help="The kind of records AI clients can work with. A model that is not listed here is not available to them, or "
        "can only be read if Read Unlisted Models is on in the settings. Whatever is allowed here, the access rights and "
        "record rules of the user the API key belongs to apply as well.",
    )
    model = fields.Char(
        string="Technical Name", related="model_id.model", store=True, index=True,
        help="The name AI clients use for the model.",
    )
    perm_read = fields.Boolean(
        string="Read", default=True,
        help="Search, read, count and aggregate records. Fields whose name suggests a password, key or token are "
        "never available.",
    )
    perm_create = fields.Boolean(string="Create", help="Create records.")
    perm_write = fields.Boolean(string="Update", help="Change the values of existing records.")
    perm_unlink = fields.Boolean(
        string="Delete", help="Delete records for good. Archiving a record only needs the permission to update it.",
    )
    allowed_methods = fields.Text(
        string="Allowed Methods",
        help="Business methods AI clients may call on the records, one name per line, e.g. action_confirm. They run "
        "whatever the matching button in Odoo runs, including steps that cannot be undone. The generic methods for "
        "reading and writing records cannot be listed. A method that commits the database transaction itself cannot be "
        "undone when something fails, and its call is always reported as an error.",
    )
    hidden_fields = fields.Text(
        string="Hidden Fields",
        help="Fields of this model AI clients never get, one technical name per line, e.g. standard_price. A hidden "
        "field is left out of the description of the model and refused in field lists, filters, sorting, grouping "
        "and written values, also where another model shows it as a related field. What Odoo derives from it stays "
        "visible: the display name, computed fields, and whatever an allowed method returns.",
    )
    write_protected = fields.Boolean(
        compute="_compute_write_protected",
        help="Records of this model define code, access rights or accounts. They can be read at most.",
    )

    if hasattr(models, "Constraint"):  # Odoo 19+
        _model_id_uniq = models.Constraint("unique(model_id)", "This model is already exposed.")
    else:  # Odoo 18
        _sql_constraints = [("model_id_uniq", "unique(model_id)", "This model is already exposed.")]

    @api.depends("model_id")
    def _compute_write_protected(self):
        for exposure in self:
            exposure.write_protected = write_protected(self.env, exposure.model_id.model or "")

    @api.onchange("model_id")
    def _onchange_model_id(self):
        if self.write_protected:
            self.perm_create = self.perm_write = self.perm_unlink = False
            self.allowed_methods = False

    # --- Validation ---------------------------------------------------------
    @api.constrains("model_id")
    def _check_model_can_be_exposed(self):
        for exposure in self:
            name = exposure.model_id.model
            if policy.model_blocked(name):
                raise ValidationError(self.env._(
                    "%s holds credentials or configures authentication and is never available to AI clients.", name
                ))
            if name not in self.env or self.env[name]._abstract:
                raise ValidationError(self.env._("%s has no records that could be exposed.", name))

    @api.constrains("model_id", "perm_create", "perm_write", "perm_unlink", "allowed_methods")
    def _check_write_protection(self):
        for exposure in self:
            changes = (
                exposure.perm_create or exposure.perm_write or exposure.perm_unlink or exposure._method_names()
            )
            if changes and write_protected(self.env, exposure.model_id.model):
                raise ValidationError(self.env._(
                    "%s defines code, access rights or accounts. It can be exposed for reading only.",
                    exposure.model_id.model,
                ))

    @api.constrains("model_id", "allowed_methods")
    def _check_method_names(self):
        for exposure in self:
            if exposure.model_id.model not in self.env:
                continue  # refused by _check_model_can_be_exposed
            for name in exposure._method_names():
                problem = method_problem(self.env[exposure.model_id.model], name)
                if problem:
                    raise ValidationError(self.env._(
                        "The method %(method)s cannot be allowed for %(model)s: it %(problem)s.",
                        method=name, model=exposure.model_id.model, problem=self._problem_texts().get(problem, problem),
                    ))

    @api.model
    def _problem_texts(self):
        """What method_problem answers, in the administrator's language (AI clients get it in English)."""
        return {
            "is not the name of a public method": self.env._("is not the name of a public method"),
            "is a generic method every model has; use the tools for reading and writing records instead": self.env._(
                "is a generic method every model has; use the tools for reading and writing records instead"
            ),
            "does not exist": self.env._("does not exist"),
            "is private and cannot be called remotely": self.env._("is private and cannot be called remotely"),
        }

    @api.constrains("model_id", "hidden_fields")
    def _check_hidden_field_names(self):
        for exposure in self:
            if exposure.model_id.model not in self.env:
                continue  # refused by _check_model_can_be_exposed
            known = self.env[exposure.model_id.model]._fields
            for name in sorted(exposure._hidden_field_names()):
                if name not in known:
                    raise ValidationError(self.env._(
                        "%(model)s has no field %(field)s. Enter the technical names of the fields to hide, one per line.",
                        model=exposure.model_id.model, field=name,
                    ))
                if name in ALWAYS_VISIBLE_FIELDS:
                    raise ValidationError(self.env._(
                        "The field %s cannot be hidden: every answer about a record carries it.", name
                    ))

    # --- Use ----------------------------------------------------------------
    def _method_names(self):
        self.ensure_one()
        return [line.strip() for line in (self.allowed_methods or "").splitlines() if line.strip()]

    def _hidden_field_names(self):
        self.ensure_one()
        return {line.strip() for line in (self.hidden_fields or "").splitlines() if line.strip()}

    @api.model
    def _exposures(self):
        """The exposure records by model name."""
        return {exposure.model: exposure for exposure in self.sudo().search([])}
