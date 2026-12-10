import logging

from odoo import Command

_logger = logging.getLogger(__name__)

MODULE = "account_analytic_responsible"

# Context key used by the automated actions when they write the responsible,
# so that the write is not taken as a manual assignment.
AUTO_CTX = "analytic_responsible_auto"

CODE_FROM_PROJECT = """\
# Copy the project manager to the analytic account of the project.
# Accounts whose responsible was set manually are left untouched.
for project in records:
    account = project.account_id
    if (
        account
        and not account.responsible_manual
        and account.responsible_id != project.user_id
    ):
        account.sudo().with_context(analytic_responsible_auto=True).write(
            {"responsible_id": project.user_id.id}
        )
"""

CODE_FROM_SALE_ORDER = """\
# Copy the salesperson of the confirmed order to the analytic accounts of its
# lines, only when an account has no responsible yet and was not set manually.
# Since Odoo 17 the order has no analytic account: it is set line by line with
# the analytic distribution, so the accounts are taken from the order lines.
for order in records:
    if order.state != "sale":
        continue
    accounts = order.order_line.distribution_analytic_account_ids
    for account in accounts:
        if not account.responsible_manual and not account.responsible_id:
            account.sudo().with_context(analytic_responsible_auto=True).write(
                {"responsible_id": order.user_id.id}
            )
"""

# Since Odoo 17 the automated action has no code of its own: the code and its
# type are stored on the server action(s) it runs. `filter_domain` and
# `filter_pre_domain` became computed fields of the automation, so the
# conditions they used to hold (an analytic account, a confirmed order) are
# checked by the code itself.
AUTOMATIONS = [
    {
        "xml_name": "automation_from_project",
        "model": "project.project",
        "name": "Analytic account responsible: copy project manager",
        "name_es": (
            "Responsable de cuenta analítica: copiar responsable del proyecto"
        ),
        "trigger": "on_create_or_write",
        "trigger_fields": ["user_id", "account_id"],
        "code": CODE_FROM_PROJECT,
    },
    {
        "xml_name": "automation_from_sale_order",
        "model": "sale.order",
        "name": "Analytic account responsible: copy salesperson of confirmed order",
        "name_es": (
            "Responsable de cuenta analítica: "
            "copiar comercial del pedido confirmado"
        ),
        "trigger": "on_write",
        "trigger_fields": ["state"],
        "code": CODE_FROM_SALE_ORDER,
    },
]


def _prepare_automation_values(env, definition, model):
    """Return the values of the inactive automation described by a definition."""
    trigger_fields = env["ir.model.fields"].search(
        [
            ("model_id", "=", model.id),
            ("name", "in", definition["trigger_fields"]),
        ]
    )
    return {
        "name": definition["name"],
        "model_id": model.id,
        "trigger": definition["trigger"],
        "trigger_field_ids": [Command.set(trigger_fields.ids)],
        "active": False,
        "action_server_ids": [
            Command.create(
                {
                    "name": definition["name"],
                    "model_id": model.id,
                    "usage": "base_automation",
                    "state": "code",
                    "code": definition["code"],
                }
            )
        ],
    }


def _ensure_automations(env, definitions=None):
    """Create the (inactive) automated actions whose model is installed.

    Idempotent: an automation whose XML id already exists is skipped, so it
    is cheap to call on every registry load. Returns the created records.
    """
    created = env["base.automation"]
    for definition in definitions if definitions is not None else AUTOMATIONS:
        xml_id = "%s.%s" % (MODULE, definition["xml_name"])
        if definition["model"] not in env:
            continue
        if env.ref(xml_id, raise_if_not_found=False):
            continue
        model = env["ir.model"]._get(definition["model"])
        values = _prepare_automation_values(env, definition, model)
        automation = env["base.automation"]._load_records(
            [{"xml_id": xml_id, "values": values, "noupdate": True}]
        )
        _set_spanish_name(env, automation, definition)
        _logger.info("Created inactive automated action %s", xml_id)
        created |= automation
    return created


def _set_spanish_name(env, automation, definition):
    if not definition.get("name_es"):
        return
    langs = [
        code for code, _name in env["res.lang"].get_installed() if code[:2] == "es"
    ]
    if langs:
        automation.update_field_translations(
            "name", {lang: definition["name_es"] for lang in langs}
        )


def post_init_hook(env):
    _ensure_automations(env)
