# -*- coding: utf-8 -*-
from markupsafe import Markup
from odoo import api, fields, models, _
from odoo.exceptions import UserError


class TenderDocumentPurchaseWizard(models.TransientModel):
    _name = 'tender.document.purchase.wizard'
    _description = 'Tender Document Purchase Request Wizard'

    lead_id = fields.Many2one('crm.lead', string='Tender', required=True, ondelete='cascade')
    employee_id = fields.Many2one(
        'hr.employee',
        string='Requesting Employee',
        required=True,
        default=lambda self: self.env.user.employee_id,
    )
    department_id = fields.Many2one(
        'hr.department',
        string='Department',
        compute='_compute_department_id',
        store=True,
        readonly=False,
    )
    date = fields.Date(
        string='Date',
        required=True,
        default=fields.Date.context_today,
    )
    amount = fields.Monetary(
        string='Amount Required',
        required=True,
        currency_field='currency_id',
    )
    currency_id = fields.Many2one(
        'res.currency',
        string='Currency',
        required=True,
        default=lambda self: self.env.company.currency_id,
    )
    partner_id = fields.Many2one('res.partner', string='Client Name')
    purpose_reference = fields.Char(string='Purpose / Reference', required=True)
    purpose_description = fields.Text(string='Purpose Description', required=True)
    dm_approver_id = fields.Many2one(
        'res.users',
        string='DM Approver',
        compute='_compute_dm_approver_id',
        store=True,
        readonly=True,
    )
    dgm_gm_approver_id = fields.Many2one('res.users', string='DGM / GM Approver', compute='_compute_dgm_gm_approver_id', store=True, readonly=True)

    @api.depends('employee_id')
    def _compute_department_id(self):
        for rec in self:
            if rec.employee_id and rec.employee_id.department_id:
                rec.department_id = rec.employee_id.department_id
            elif not rec.department_id:
                rec.department_id = False

    @api.depends('lead_id.company_id', 'lead_id.company_id.tender_employee_ids.job_id',
                 'lead_id.company_id.tender_employee_ids.user_id')
    def _compute_dm_approver_id(self):
        for rec in self:
            company = rec.lead_id.company_id or self.env.company
            rec.dm_approver_id = company._get_tender_role_user('dm', required=False)

    @api.depends('lead_id.company_id', 'lead_id.company_id.tender_employee_ids', 'lead_id.company_id.tender_employee_ids.job_id', 'lead_id.company_id.tender_employee_ids.user_id')
    def _compute_dgm_gm_approver_id(self):
        for rec in self:
            company = rec.lead_id.company_id if rec.lead_id else self.env.company
            rec.dgm_gm_approver_id = company._get_tender_role_user_any(('dgm', 'gm'), required=False)

    def action_submit_request(self):
        self.ensure_one()
        company = self.lead_id.company_id
        dm = company._get_tender_role_user('dm', required=False)
        final_approver = company._get_tender_role_user_any(('dgm', 'gm'), required=False)
        if not (dm or final_approver):
            raise UserError(_('Configure a DM or DGM / GM for document purchase approval.'))
        if not self.partner_id:
            raise UserError(_('Select the document supplier before submitting the purchase request.'))
        req = self.env['tender.document.purchase.request'].create({
            'lead_id': self.lead_id.id,
            'employee_id': self.employee_id.id,
            'department_id': self.department_id.id if self.department_id else False,
            'date': self.date,
            'amount': self.amount,
            'currency_id': self.currency_id.id,
            'partner_id': self.partner_id.id if self.partner_id else False,
            'purpose_reference': self.purpose_reference,
            'purpose_description': self.purpose_description,
            'dm_approver_id': dm.id,
            'dgm_gm_approver_id': final_approver.id,
        })
        for approver in (dm | final_approver):
            req.activity_schedule(
                'mail.mail_activity_data_todo',
                user_id=approver.id,
                summary=_('Document Purchase Approval: %s') % req.name,
                note=_('Please review and approve Document Purchase Request %s for %s. Purpose: %s (Amount: %.2f %s).')
                % (req.name, self.purpose_reference, self.purpose_description, self.amount, self.currency_id.name or ''),
            )
        self.lead_id.message_post(
            body=Markup(
                _(
                    "<strong>Document Purchase Request %s Created</strong> (Pending DM or DGM/GM Approval)<br/>"
                    "• <b>Amount:</b> %.2f %s<br/>"
                    "• <b>Purpose:</b> %s<br/>"
                    "• <b>Purpose Description:</b> %s<br/>"
                    "• <b>DM Approver:</b> %s<br/>"
                    "• <b>DGM / GM Approver:</b> %s"
                )
            )
            % (
                req.name,
                self.amount,
                self.currency_id.name or '',
                self.purpose_reference,
                self.purpose_description,
                dm.name or '—',
                final_approver.name or '—',
            ),
            message_type='notification',
        )
        req._create_odoo_approval()
        return req.action_open_odoo_approval()
