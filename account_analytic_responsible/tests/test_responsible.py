from odoo import Command
from odoo.tests import tagged
from odoo.tests.common import TransactionCase

from odoo.addons.account_analytic_responsible.hooks import (
    AUTO_CTX,
    AUTOMATIONS,
    MODULE,
    _ensure_automations,
    _prepare_automation_values,
)

XMLID_PROJECT = "%s.automation_from_project" % MODULE
XMLID_SALE = "%s.automation_from_sale_order" % MODULE


@tagged("post_install", "-at_install")
class TestResponsible(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.plan = cls.env["account.analytic.plan"].create({"name": "Test plan"})
        cls.account = cls.env["account.analytic.account"].create(
            {"name": "Test account", "plan_id": cls.plan.id}
        )
        users = cls.env["res.users"].with_context(no_reset_password=True)
        cls.user_a = users.create({"name": "Responsible A", "login": "aar_user_a"})
        cls.user_b = users.create({"name": "Responsible B", "login": "aar_user_b"})

    def tearDown(self):
        # Enabling an automation makes `base.automation` patch the methods of
        # the models it watches. Remove those patches, as `base.automation`'s
        # own tests do, so that the test framework does not report them as
        # unexpected model attributes on the following tests.
        self.env["base.automation"]._unregister_hook()
        super().tearDown()

    def _module_automations(self):
        imd = self.env["ir.model.data"].search(
            [("module", "=", MODULE), ("model", "=", "base.automation")]
        )
        return self.env["base.automation"].with_context(active_test=False).browse(
            imd.mapped("res_id")
        )

    # 1
    def test_manual_assignment_marks_manual(self):
        self.account.responsible_id = self.user_a
        self.assertTrue(self.account.responsible_manual)

        account = self.env["account.analytic.account"].create(
            {
                "name": "Created with responsible",
                "plan_id": self.plan.id,
                "responsible_id": self.user_b.id,
            }
        )
        self.assertTrue(account.responsible_manual)

    def test_change_is_tracked(self):
        # Finish the creation tracking first, as if it had been committed
        self.env.flush_all()
        self.env.cr.precommit.run()
        self.account.responsible_id = self.user_a
        self.env.flush_all()
        self.env.cr.precommit.run()
        tracking = self.env["mail.tracking.value"].search(
            [
                ("mail_message_id.model", "=", "account.analytic.account"),
                ("mail_message_id.res_id", "=", self.account.id),
                ("field_id.name", "=", "responsible_id"),
            ]
        )
        self.assertEqual(tracking.new_value_integer, self.user_a.id)

    # 2
    def test_manual_clear_unmarks_manual(self):
        self.account.responsible_id = self.user_a
        self.account.responsible_id = False
        self.assertFalse(self.account.responsible_manual)

    # 3
    def test_auto_context_does_not_mark_manual(self):
        self.account.with_context(**{AUTO_CTX: True}).responsible_id = self.user_a
        self.assertEqual(self.account.responsible_id, self.user_a)
        self.assertFalse(self.account.responsible_manual)

    def test_explicit_manual_value_is_respected(self):
        self.account.write({"responsible_id": self.user_a.id, "responsible_manual": False})
        self.assertFalse(self.account.responsible_manual)

    # 4
    def test_analytic_lines_follow_account(self):
        line = self.env["account.analytic.line"].create(
            {"name": "Line", "account_id": self.account.id, "amount": 100.0}
        )
        self.assertFalse(line.analytic_responsible_id)
        self.account.responsible_id = self.user_a
        self.assertEqual(line.analytic_responsible_id, self.user_a)
        self.account.responsible_id = self.user_b
        self.assertEqual(line.analytic_responsible_id, self.user_b)
        lines = self.env["account.analytic.line"].search(
            [("analytic_responsible_id", "=", self.user_b.id)]
        )
        self.assertIn(line, lines)
        # _read_group returns tuples since 17.0
        groups = self.env["account.analytic.line"]._read_group(
            [("account_id", "=", self.account.id)],
            ["analytic_responsible_id"],
            ["amount:sum"],
        )
        self.assertEqual(len(groups), 1)
        responsible, amount = groups[0]
        self.assertEqual(responsible, self.user_b)
        self.assertEqual(amount, 100.0)

    # 5
    def test_no_automation_without_model(self):
        definitions = [dict(AUTOMATIONS[0], xml_name="automation_missing", model="x.missing.model")]
        self.assertFalse(_ensure_automations(self.env, definitions))
        self.assertFalse(self.env.ref("%s.automation_missing" % MODULE, raise_if_not_found=False))
        for definition in AUTOMATIONS:
            if definition["model"] not in self.env:
                self.assertFalse(
                    self.env.ref("%s.%s" % (MODULE, definition["xml_name"]), raise_if_not_found=False)
                )

    # 6
    def test_automation_project_exists_inactive(self):
        if "project.project" not in self.env:
            self.skipTest("project is not installed")
        automation = self.env.ref(XMLID_PROJECT)
        self.assertFalse(automation.active)
        self.assertEqual(automation.model_id.model, "project.project")
        self.assertEqual(automation.trigger, "on_create_or_write")
        self.assertEqual(
            sorted(automation.trigger_field_ids.mapped("name")),
            ["account_id", "user_id"],
        )
        self.assertEqual(self._code_action(automation).state, "code")

    def test_automation_sale_exists_inactive(self):
        if "sale.order" not in self.env:
            self.skipTest("sale is not installed")
        automation = self.env.ref(XMLID_SALE)
        self.assertFalse(automation.active)
        self.assertEqual(automation.model_id.model, "sale.order")
        self.assertEqual(automation.trigger, "on_write")
        self.assertEqual(automation.trigger_field_ids.mapped("name"), ["state"])
        self.assertEqual(self._code_action(automation).state, "code")

    def _code_action(self, automation):
        """Since 17.0 the code of an automation lives on a server action."""
        self.assertEqual(len(automation.action_server_ids), 1)
        action = automation.action_server_ids
        self.assertEqual(action.model_id, automation.model_id)
        self.assertEqual(action.usage, "base_automation")
        return action

    def test_prepare_automation_values(self):
        """The automation is created inactive and runs a "code" server action."""
        definition = {
            "xml_name": "automation_test",
            "model": "account.analytic.account",
            "name": "Test automation",
            "trigger": "on_create_or_write",
            "trigger_fields": ["partner_id"],
            "code": "for account in records:\n    account.name = account.name\n",
        }
        model = self.env["ir.model"]._get("account.analytic.account")
        values = _prepare_automation_values(self.env, definition, model)
        self.assertFalse(values["active"])
        self.assertEqual(values["name"], definition["name"])
        self.assertEqual(values["model_id"], model.id)
        self.assertEqual(values["trigger"], "on_create_or_write")
        partner_field = self.env["ir.model.fields"]._get(
            "account.analytic.account", "partner_id"
        )
        self.assertEqual(values["trigger_field_ids"], [Command.set(partner_field.ids)])
        (command, _action_id, action_values), = values["action_server_ids"]
        self.assertEqual(command, Command.CREATE)
        self.assertEqual(action_values["model_id"], model.id)
        self.assertEqual(action_values["usage"], "base_automation")
        self.assertEqual(action_values["state"], "code")
        self.assertEqual(action_values["code"], definition["code"])

    # 7
    def test_ensure_automations_idempotent(self):
        before = self._module_automations()
        _ensure_automations(self.env)
        _ensure_automations(self.env)
        self.assertEqual(self._module_automations(), before)

    def test_deleted_automation_is_recreated(self):
        before = self._module_automations()
        if not before:
            self.skipTest("neither project nor sale is installed")
        before[0].unlink()
        created = _ensure_automations(self.env)
        self.assertEqual(len(created), 1)
        self.assertFalse(created.active)
        self.assertEqual(len(self._module_automations()), len(before))

    # 8
    def test_automation_from_project(self):
        if "project.project" not in self.env:
            self.skipTest("project is not installed")
        self.env.ref(XMLID_PROJECT).active = True
        project = self.env["project.project"].create(
            {
                "name": "Project",
                "account_id": self.account.id,
                "user_id": self.user_a.id,
            }
        )
        self.assertEqual(self.account.responsible_id, self.user_a)
        self.assertFalse(self.account.responsible_manual)

        project.user_id = self.user_b
        self.assertEqual(self.account.responsible_id, self.user_b)
        self.assertFalse(self.account.responsible_manual)

        # A manual assignment is not overwritten any more
        self.account.responsible_id = self.user_a
        self.assertTrue(self.account.responsible_manual)
        project.user_id = self.user_b
        self.assertEqual(self.account.responsible_id, self.user_a)

        # Unchecking the flag gives control back to the automation
        self.account.responsible_manual = False
        project.user_id = self.env.user
        self.assertEqual(self.account.responsible_id, self.env.user)

    def test_automation_from_project_inactive(self):
        if "project.project" not in self.env:
            self.skipTest("project is not installed")
        self.env["project.project"].create(
            {
                "name": "Project",
                "account_id": self.account.id,
                "user_id": self.user_a.id,
            }
        )
        self.assertFalse(self.account.responsible_id)

    # 9
    def _create_order(self, account, user):
        product = self.env["product.product"].create(
            {"name": "Service", "type": "service", "list_price": 100.0}
        )
        partner = self.env["res.partner"].create({"name": "Customer"})
        # Since 17.0 the order has no analytic account: it is set on its lines
        return self.env["sale.order"].create(
            {
                "partner_id": partner.id,
                "user_id": user.id,
                "order_line": [
                    (
                        0,
                        0,
                        {
                            "product_id": product.id,
                            "product_uom_qty": 1,
                            "analytic_distribution": {str(account.id): 100},
                        },
                    )
                ],
            }
        )

    def test_automation_from_sale_order(self):
        if "sale.order" not in self.env:
            self.skipTest("sale is not installed")
        self.env.ref(XMLID_SALE).active = True

        order = self._create_order(self.account, self.user_a)
        self.assertFalse(self.account.responsible_id)
        order.action_confirm()
        self.assertEqual(self.account.responsible_id, self.user_a)
        self.assertFalse(self.account.responsible_manual)

        # The account already has a responsible: a second order does not change it
        order_2 = self._create_order(self.account, self.user_b)
        order_2.action_confirm()
        self.assertEqual(self.account.responsible_id, self.user_a)

    def test_automation_from_sale_order_manual(self):
        if "sale.order" not in self.env:
            self.skipTest("sale is not installed")
        self.env.ref(XMLID_SALE).active = True
        # Manually set without responsible cannot happen through the UI, but
        # the automation must respect the flag anyway.
        self.account.write({"responsible_id": False, "responsible_manual": True})
        order = self._create_order(self.account, self.user_b)
        order.action_confirm()
        self.assertFalse(self.account.responsible_id)

    # 10
    def test_copy_keeps_responsible_not_manual(self):
        self.account.responsible_id = self.user_a
        self.assertTrue(self.account.responsible_manual)
        copy = self.account.copy()
        self.assertEqual(copy.responsible_id, self.user_a)
        self.assertFalse(copy.responsible_manual)
