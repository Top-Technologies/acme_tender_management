# -*- coding: utf-8 -*-
from lxml import etree
from unittest.mock import patch

from odoo.exceptions import AccessError
from odoo.tests import TransactionCase, tagged
from odoo.tests.common import new_test_user


@tagged('post_install', '-at_install')
class TestApprovalCardAccess(TransactionCase):
    def test_internal_users_open_correct_cards_and_only_assigned_requests(self):
        owner = new_test_user(self.env, login='card_access_owner', groups='base.group_user')
        approver = new_test_user(self.env, login='card_access_approver', groups='base.group_user')
        unrelated = new_test_user(self.env, login='card_access_unrelated', groups='base.group_user')
        tender_view = self.env.ref('acme_tender_management.view_tender_approval_card').sudo()
        sales_view = self.env.ref(
            'acme_sales_crm_custom.approval_request_view_form_acme_card', raise_if_not_found=False
        )
        categories = [(self.env.ref('acme_tender_management.approval_cat_tender_site_visit'), True)]
        if sales_view:
            for xmlid in ('approval_category_agent_agreement', 'approval_category_sales_crm'):
                category = self.env.ref(f'acme_sales_crm_custom.{xmlid}')
                categories.append((category, False))
        for category, is_tender in categories:
            values = {
                'name': category.name,
                'category_id': category.id,
                'company_id': self.env.company.id,
                'request_owner_id': owner.id,
                'approver_ids': [(0, 0, {'user_id': approver.id, 'required': True})],
            }
            if is_tender:
                values['x_tender_card_type'] = 'site_visit'
            request = self.env['approval.request'].sudo().create(values)
            request.action_confirm()
            for user in (owner, approver):
                accessible = request.with_user(user)
                accessible.check_access('read')
                view = tender_view if is_tender else sales_view
                form = self.env['approval.request'].with_user(user).get_view(
                    view_id=view.id, view_type='form')
                arch = etree.fromstring(form['arch'].encode())
                self.assertTrue(arch.xpath("//button[@name='action_approve']"))
                if is_tender:
                    self.assertEqual(accessible.action_open_tender_card()['view_id'], tender_view.id)
                else:
                    self.assertTrue(arch.xpath("//field[@name='x_acme_source_summary']"))
            with self.assertRaises(AccessError):
                request.with_user(unrelated).check_access('read')
            request.with_user(approver).action_approve()
            self.assertEqual(request.request_status, 'approved')

    def test_generic_form_loads_for_nontechnical_users(self):
        user = new_test_user(self.env, login='card_generic_user', groups='base.group_user')
        view = self.env.ref('approvals.approval_request_view_form').sudo()
        form = self.env['approval.request'].with_user(user).get_view(view_id=view.id, view_type='form')
        self.assertIn('x_tender_card_type', form['arch'])

    def test_sales_and_agent_source_cards_for_assigned_users(self):
        if 'acme.sales.approval' not in self.env:
            self.skipTest('Sales/CRM is not installed')
        owner = new_test_user(self.env, login='source_card_owner', groups='base.group_user')
        approver = new_test_user(self.env, login='source_card_approver', groups='base.group_user')
        other = new_test_user(self.env, login='source_card_other', groups='base.group_user')
        partner = self.env['res.partner'].create({'name': 'Agent card test'})
        order = self.env['sale.order'].create({'partner_id': partner.id})
        History = self.env['acme.sales.approval'].with_context(acme_approval_request_owner_id=owner.id)
        group = self.env.ref('base.group_user')
        view = self.env.ref('acme_sales_crm_custom.approval_request_view_form_acme_card').sudo()
        with patch.object(type(History), '_users_for_job_position', return_value=approver):
            histories = [
                History.create_for(partner, 'agent_agreement', 'DM', group),
                History.create_for(order, 'quotation_creation', 'DM', group),
            ]
        for history, expected in zip(histories, ('Agent start date', 'Quotation total')):
            request = history.approval_request_id
            request.with_user(owner).check_access('read')
            request.with_user(approver).check_access('read')
            with self.assertRaises(AccessError):
                request.with_user(other).check_access('read')
            self.assertIn(expected, request.with_user(approver).x_acme_source_summary)
            form = self.env['approval.request'].with_user(approver).get_view(view_id=view.id, view_type='form')
            self.assertIn('x_acme_source_summary', form['arch'])

    def test_tender_refusal_uses_tender_reason(self):
        owner = new_test_user(self.env, login='refusal_card_owner', groups='base.group_user')
        approver = new_test_user(self.env, login='refusal_card_approver', groups='base.group_user')
        request = self.env['approval.request'].sudo().create({
            'name': 'Tender refusal test', 'company_id': self.env.company.id,
            'category_id': self.env.ref('acme_tender_management.approval_cat_tender_site_visit').id,
            'x_tender_card_type': 'site_visit', 'request_owner_id': owner.id,
            'approver_ids': [(0, 0, {'user_id': approver.id, 'required': True})],
        })
        request.action_confirm()
        request.with_user(approver).write({'x_tender_refusal_reason': 'Visit date needs correction.'})
        request.with_user(approver).action_refuse()
        self.assertEqual(request.request_status, 'refused')
