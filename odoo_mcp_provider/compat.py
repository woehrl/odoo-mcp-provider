"""The few places where Odoo 18 and 19 differ for this module.

Keeping them here lets every other Python file be identical on both version
branches; only the version in the manifest differs.
"""

import psycopg2

from odoo import exceptions
from odoo.exceptions import AccessError
from odoo.service import model as service_model

# Odoo answers these by rolling back and running the whole request again, but
# only when they reach it: no ``except`` of this module may swallow them. Any
# other OperationalError (a statement timeout, for example) is not retried.
# ConcurrencyError is new in Odoo 19.
RETRY_EXCEPTIONS = (
    psycopg2.errors.LockNotAvailable,
    psycopg2.errors.SerializationFailure,
    psycopg2.errors.DeadlockDetected,
    psycopg2.errors.ReadOnlySqlTransaction,
) + ((exceptions.ConcurrencyError,) if hasattr(exceptions, "ConcurrencyError") else ())


def is_model_method(method):
    """Whether a method is decorated with ``@api.model`` (takes no records)."""
    if getattr(method, "_api_model", False):  # Odoo 19
        return True
    return getattr(method, "_api", None) in ("model", "model_create")  # Odoo 18


def public_method(model, name):
    """The function of a method that may be called remotely.

    Raises ``AttributeError`` when there is none and ``AccessError`` when it is private.
    """
    method = service_model.get_public_method(model, name)
    if method == getattr(model, name, None):  # classmethod or staticmethod; Odoo 18 does not check this
        raise AccessError(model.env._("The method %s cannot be called remotely.", name))
    return method


def integrity_message(env, exc):
    """What Odoo tells a user about a violated database constraint."""
    if hasattr(service_model, "_as_validation_error"):  # Odoo 18
        return str(service_model._as_validation_error(env, exc))
    model = next((env[name] for name, cls in env.registry.items() if cls._table == exc.diag.table_name), env["base"])
    return model._sql_error_to_message(exc)


def group_users_field(group):
    """Name of the field holding the users an administrator put into a group."""
    return "user_ids" if "user_ids" in group._fields else "users"
