# -*- coding: utf-8 -*-
from odoo import api, fields, models, _
from odoo.exceptions import UserError
from markupsafe import Markup


class TenderBidSecurityWizard(models.TransientModel):
    _name = 'tender.bid.security.wizard'
    _description = 'Bid Security Request Wizard'

    lead_id = fields.Many2one('crm.lead', string='Tender', required=True, ondelete='cascade')
    employee_id = fields.Many2one(
        'hr.employee',
        string='Requester Name',
        required=True,
        default=lambda self: self.env.user.employee_id,
    )
    department_id = fields.Many2one(
        'hr.department',
        string='Department',
        compute='_compute_department_and_dm',
        store=True,
        readonly=True,
    )
    purpose = fields.Char(string='Purpose / Reference', required=True)
    purpose_description = fields.Text(string='Purpose Description', required=True)
    bid_security_type = fields.Selection([
        ('cpo', 'CPO'),
        ('bank_guarantee', 'Bank Guarantee'),
    ], string='Security Type', required=True, default='cpo')
    amount = fields.Monetary(string='Amount', required=True, currency_field='currency_id')
    currency_id = fields.Many2one(
        'res.currency',
        string='Currency',
        required=True,
        default=lambda self: self.env.company.currency_id,
    )
    bank_id = fields.Many2one('tender.bank', string='Issuing Bank', required=True)
    issue_date = fields.Date(string='Issue Date', required=True, default=fields.Date.context_today)
    expected_return_date = fields.Date(string='Expected Return Date', required=True)

    dm_approver_id = fields.Many2one(
        'res.users',
        string='DM Approver (Check)',
        compute='_compute_department_and_dm',
        store=True,
        readonly=True,
    )
    dgm_gm_approver_id = fields.Many2one(
        'res.users',
        string='DGM / GM Approver (Authorize)',
        compute='_compute_dgm_gm_approver_id',
        store=True,
        readonly=True,
    )

    @api.depends('employee_id', 'lead_id.company_id', 'lead_id.company_id.tender_employee_ids', 'lead_id.company_id.tender_employee_ids.job_id', 'lead_id.company_id.tender_employee_ids.user_id')
    def _compute_department_and_dm(self):
        for rec in self:
            emp = rec.employee_id
            dept = emp.department_id if emp else False
            rec.department_id = dept.id if dept else False
            company = rec.lead_id.company_id if rec.lead_id else self.env.company
            rec.dm_approver_id = company._get_tender_role_user('dm', required=False)

    @api.depends('lead_id', 'bid_security_type', 'amount', 'currency_id', 'issue_date',
                 'lead_id.company_id', 'lead_id.company_id.tender_employee_ids.job_id',
                 'lead_id.company_id.tender_employee_ids.user_id')
    def _compute_dgm_gm_approver_id(self):
        for rec in self:
            lead = rec.lead_id
            if not lead:
                rec.dgm_gm_approver_id = False
                continue
            role = lead._required_bid_security_role(
                amount=rec.amount, currency=rec.currency_id or lead.currency_id,
                security_type=rec.bid_security_type, date=rec.issue_date,
            )
            rec.dgm_gm_approver_id = lead.company_id._get_tender_role_user(role, required=False)

    def action_submit(self):
        self.ensure_one()
        lead = self.lead_id
        if self.amount <= 0 or not self.bank_id:
            raise UserError(_('Please specify a valid Bid Security Amount and Issuing Bank.'))
        dm_approver = lead.company_id._get_tender_role_user('dm')
        amount = self.currency_id._convert(self.amount, lead.currency_id, lead.company_id, self.issue_date)
        final_role = lead._required_bid_security_role(amount=amount, currency=lead.currency_id,
                                                      security_type=self.bid_security_type, date=self.issue_date)
        final_approver = lead.company_id._get_tender_role_user(final_role)
        if dm_approver == final_approver:
            raise UserError(_('The Department Manager and final bid security approver must be different employees.'))

        lead.write({
            'x_bid_security_required': True,
            'x_bid_security_type': self.bid_security_type,
            'x_bid_security_amount': amount,
            'x_bank_name': self.bank_id.name,
            'x_bid_security_bank_id': self.bank_id.id,
            'x_bid_security_issue_date': self.issue_date,
            'x_expected_return_date': self.expected_return_date,
        })

        category_ref = (
            'acme_tender_management.approval_cat_tender_cpo_request'
            if self.bid_security_type == 'cpo'
            else 'acme_tender_management.approval_cat_tender_bank_guarantee'
        )
        cat = self.env.ref(category_ref, raise_if_not_found=False)
        if not cat:
            raise UserError(_('Approval Category for Bid Security not found.'))

        approver_ids = []
        approver_ids = [dm_approver.id, final_approver.id]

        app_req = self.env['approval.request'].sudo().create({
            'x_tender_card_type': self.bid_security_type,
            'x_tender_card_tender_id': lead.id,
            'x_tender_card_amount': self.amount,
            'x_tender_card_currency_id': self.currency_id.id,
            'x_tender_card_reference': self.purpose,
            'x_tender_card_description': self.purpose_description,
            'x_tender_card_employee_id': self.employee_id.id,
            'x_tender_card_department_id': self.department_id.id or False,
            'x_tender_card_bank': self.bank_id.name,
            'x_tender_card_issue_date': self.issue_date,
            'x_tender_card_return_date': self.expected_return_date,
            'name': f"Bid Security: {lead.x_tender_code} ({lead.name})",
            'category_id': cat.id,
            'amount': self.currency_id._convert(self.amount, lead.company_id.currency_id, lead.company_id, self.issue_date),
            'partner_id': lead.x_issuer_id.id or lead.partner_id.id,
            'date': self.issue_date,
            'reference': lead.x_tender_number or lead.x_tender_code,
            'reason': Markup('<p><strong>%s</strong> %s</p><p><strong>%s</strong> %s</p>') % (
                _('Purpose / Reference:'), self.purpose,
                _('Purpose Description:'), self.purpose_description,
            ),
            'request_owner_id': self.employee_id.user_id.id or self.env.user.id,
            'approver_ids': [
                (0, 0, {
                    'user_id': uid,
                    'required': True,
                    'tender_approval_role': (
                        'dm' if uid == dm_approver.id
                        else final_role
                    ),
                })
                for uid in approver_ids
            ],
        })
        app_req.action_confirm()
        lead.write({'x_bid_security_approval_id': app_req.id})
        lead.message_post(
            body=_('Bid Security Request (%s, %.2f) submitted for DM & DGM/GM approval.')
            % (dict(self._fields['bid_security_type'].selection).get(self.bid_security_type), self.amount)
        )
        return {'type': 'ir.actions.act_window_close'}
