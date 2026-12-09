# -*- coding: utf-8 -*-
from odoo import api, fields, models, _
from odoo.exceptions import UserError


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
        readonly=False,
    )
    purpose = fields.Char(string='Purpose / Reference', required=True)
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
    bank_name = fields.Char(string='Issuing Bank', required=True)
    issue_date = fields.Date(string='Issue Date', required=True, default=fields.Date.context_today)
    expected_return_date = fields.Date(string='Expected Return Date', required=True)

    dm_approver_id = fields.Many2one(
        'res.users',
        string='DM Approver (Check)',
        compute='_compute_department_and_dm',
        store=True,
        readonly=False,
        required=True,
    )
    dgm_gm_approver_id = fields.Many2one(
        'res.users',
        string='DGM / GM Approver (Authorize)',
        compute='_compute_dgm_gm_approver_id',
        store=True,
        readonly=False,
        required=True,
    )

    @api.depends('employee_id')
    def _compute_department_and_dm(self):
        for rec in self:
            emp = rec.employee_id
            dept = emp.department_id if emp else False
            rec.department_id = dept.id if dept else False
            manager = emp.parent_id if emp else False
            dept_manager = dept.manager_id if dept else False
            if manager and manager.user_id:
                rec.dm_approver_id = manager.user_id
            elif dept_manager and dept_manager.user_id:
                rec.dm_approver_id = dept_manager.user_id
            elif not rec.dm_approver_id:
                rec.dm_approver_id = False

    @api.depends('lead_id', 'amount')
    def _compute_dgm_gm_approver_id(self):
        for rec in self:
            lead = rec.lead_id
            if not lead:
                rec.dgm_gm_approver_id = False
                continue
            company = lead.company_id or self.env.company
            limit = getattr(company, 'tender_dgm_approval_limit', 0.0) or 0.0
            role = 'gm' if (limit and rec.amount > limit) else 'dgm'
            approver = getattr(company, f'tender_{role}_user_id', False)
            if not approver:
                approver = getattr(company, 'tender_gm_user_id', False) or getattr(company, 'tender_dgm_user_id', False)
            rec.dgm_gm_approver_id = approver or False

    def action_submit(self):
        self.ensure_one()
        lead = self.lead_id
        if self.amount <= 0 or not self.bank_name:
            raise UserError(_('Please specify a valid Bid Security Amount and Issuing Bank.'))

        lead.write({
            'x_bid_security_required': True,
            'x_bid_security_type': self.bid_security_type,
            'x_bid_security_amount': self.amount,
            'x_bank_name': self.bank_name,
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
        if self.dm_approver_id:
            approver_ids.append(self.dm_approver_id.id)
        if self.dgm_gm_approver_id and self.dgm_gm_approver_id.id not in approver_ids:
            approver_ids.append(self.dgm_gm_approver_id.id)

        min_approvals = len(approver_ids) or 1
        if cat.sudo().approval_minimum != min_approvals:
            cat.sudo().write({'approval_minimum': min_approvals})

        app_req = self.env['approval.request'].sudo().create({
            'name': f"Bid Security: {lead.x_tender_code} ({lead.name})",
            'category_id': cat.id,
            'amount': self.amount,
            'partner_id': lead.x_issuer_id.id or lead.partner_id.id,
            'date': self.issue_date,
            'reference': lead.x_tender_number or lead.x_tender_code,
            'request_owner_id': self.env.user.id,
            'approval_minimum': min_approvals,
            'approver_ids': [(0, 0, {'user_id': uid, 'required': True}) for uid in approver_ids],
        })
        app_req.action_confirm()
        lead.write({'x_bid_security_approval_id': app_req.id})
        lead.message_post(
            body=_('Bid Security Request (%s, %.2f) submitted for DM & DGM/GM approval.')
            % (dict(self._fields['bid_security_type'].selection).get(self.bid_security_type), self.amount)
        )
        return {'type': 'ir.actions.act_window_close'}
