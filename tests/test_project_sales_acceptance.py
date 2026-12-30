from odoo.addons.account.tests.common import AccountTestInvoicingCommon
from odoo.exceptions import UserError
from odoo.tests import tagged
from unittest.mock import patch


@tagged('post_install', '-at_install')
class TestProjectCertificateFinance(AccountTestInvoicingCommon):
    def test_later_certificate_recalculates_after_prior_input_change(self):
        admin = self.env.ref('base.user_admin')
        admin.sudo().write({'company_ids': [(4, self.env.company.id)]})
        self.env['ir.config_parameter'].sudo().set_param('project_boq_bom.admin_validation_override', 'True')
        project = self.env['project.project'].sudo().create({'name': 'Cumulative certificate test'})
        boq = self.env['project.tender.boq'].sudo().create({
            'project_id': project.id, 'item_no': '1', 'name': 'Work',
            'quantity': 10, 'executed_quantity': 5,
        })
        boq.write({'executed_amount_etb': 500})
        Cert = self.env['project.payment.certificate'].with_user(admin)
        first = Cert.create({'project_id': project.id, 'certificate_type': 'interim'})
        first.action_prepare()
        first.action_check()
        first.action_approve()
        boq.write({'executed_quantity': 10, 'executed_amount_etb': 1000})
        second = Cert.create({'project_id': project.id, 'certificate_type': 'interim'})
        prior = second.previous_payment_amount
        first.write({'rebate_percent': first.rebate_percent + 10})
        self.env.flush_all()
        second.invalidate_recordset()
        self.assertNotEqual(second.previous_payment_amount, prior)
        self.assertEqual(second.previous_payment_amount, first.net_payable_excl_vat)

    def test_client_confirmation_and_unique_finance_invoice(self):
        admin = self.env.ref('base.user_admin')
        admin.sudo().write({'company_ids': [(4, self.env.company.id)]})
        project = self.env['project.project'].sudo().create({
            'name': 'Certificate acceptance test', 'partner_id': self.partner_a.id,
            'company_id': self.env.company.id,
        })
        summary = self.env['project.boq.summary'].sudo().create({
            'project_id': project.id, 'name': 'Executed bill',
        })
        boq = self.env['project.tender.boq'].sudo().create({
            'project_id': project.id, 'summary_id': summary.id, 'item_no': '1', 'name': 'Executed work',
            'quantity': 10, 'executed_quantity': 5,
        })
        boq.write({'executed_amount_etb': 500})
        cert = self.env['project.payment.certificate'].with_user(admin).create({
            'project_id': project.id, 'certificate_type': 'interim', 'vat_percent': 15,
        })
        with self.assertRaises(UserError):
            cert.action_prepare_finance_invoice()
        cert.action_prepare()
        cert.action_check()
        cert.action_approve()
        attachment = self.env['ir.attachment'].create({
            'name': 'Client approval.pdf', 'datas': 'dGVzdA==',
        })
        cert.client_confirmation_id = attachment
        cert.action_record_client_confirmation()
        finance_cert = cert.with_user(self.env.user).sudo()
        action = finance_cert.action_prepare_finance_invoice()
        invoice = self.env['account.move'].sudo().browse(action['res_id'])
        self.assertEqual(finance_cert.action_prepare_finance_invoice()['res_id'], invoice.id)
        self.assertEqual(invoice.project_payment_certificate_id, cert)
        self.assertEqual(invoice.partner_id, self.partner_a)
        self.assertGreater(cert.vat_amount, 0)
        with self.assertRaises(UserError):
            invoice.action_post()
        tax = self.tax_sale_a.copy({'name': 'Acceptance VAT 15%', 'amount': 15})
        invoice.invoice_line_ids.write({'tax_ids': [(6, 0, tax.ids)]})
        invoice.action_post()
        self.assertEqual(invoice.state, 'posted')


@tagged('post_install', '-at_install')
class TestSalesHandoverAcceptance(AccountTestInvoicingCommon):
    def test_native_handover_acceptance(self):
        if 'x_sales_handover_managed' not in self.env['project.project']._fields:
            self.skipTest('Sales/CRM integration is not installed')
        admin = self.env.ref('base.user_admin')
        lead = self.env['crm.lead'].with_user(admin).create({
            'name': 'Handover acceptance', 'partner_id': self.partner_a.id,
            'x_is_project_sales': True,
            'source_id': self.env['utm.source'].create({'name': 'Handover test source'}).id,
        })
        order = self.env['sale.order'].with_user(admin).create({
            'partner_id': self.partner_a.id, 'opportunity_id': lead.id,
            'x_sales_type': 'project',
        })
        project = order._ensure_project_from_opportunity()
        order._write_handover_decision({'x_project_handover_status': 'pending'})
        approval_type = type(self.env['acme.sales.approval'])
        with patch.object(approval_type, '_users_for_job_position', return_value=admin):
            approval = order._request_project_handover_approval()
            self.assertFalse(project.active)
            with self.assertRaises(UserError):
                project.write({'active': True})
            order._write_handover_decision({
                'x_handover_pm_id': admin.id,
                'x_handover_review_notes': 'Registration verified',
            })
            approval.approval_request_id.action_approve(
                approval.approval_request_id.approver_ids.filtered(lambda a: a.user_id == admin))
            dm = self.env['acme.sales.approval'].with_user(admin).search([
                ('reference', '=', 'sale.order,%s' % order.id),
                ('approval_type', '=', 'project_handover'), ('approval_level', '=', 'DM'),
            ], limit=1)
            self.assertTrue(dm)
            self.assertFalse(project.active)
            dm.approval_request_id.action_approve(
                dm.approval_request_id.approver_ids.filtered(lambda a: a.user_id == admin))
        self.assertTrue(project.active)
        self.assertTrue(project.x_sales_handover_accepted)
        self.assertEqual(order.x_project_handover_status, 'approved')
        self.assertEqual(order._ensure_project_from_opportunity(), project)
