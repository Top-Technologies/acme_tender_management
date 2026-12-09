# -*- coding: utf-8 -*-
from markupsafe import Markup
from odoo import api, fields, models, _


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
    dm_approver_id = fields.Many2one(
        'res.users',
        string='DM Approver',
        compute='_compute_dm_approver_id',
        store=True,
        readonly=False,
        required=True,
    )
    dgm_gm_approver_id = fields.Many2one('res.users', string='DGM / GM Approver', required=True)

    @api.depends('employee_id')
    def _compute_department_id(self):
        for rec in self:
            if rec.employee_id and rec.employee_id.department_id:
                rec.department_id = rec.employee_id.department_id
            elif not rec.department_id:
                rec.department_id = False

    @api.depends('employee_id', 'department_id')
    def _compute_dm_approver_id(self):
        for rec in self:
            manager = rec.employee_id.parent_id if rec.employee_id else False
            dept_manager = rec.department_id.manager_id if rec.department_id else False
            if manager and manager.user_id:
                rec.dm_approver_id = manager.user_id
            elif dept_manager and dept_manager.user_id:
                rec.dm_approver_id = dept_manager.user_id
            elif not rec.dm_approver_id:
                rec.dm_approver_id = False

    def action_submit_request(self):
        self.ensure_one()
        req = self.env['tender.document.purchase.request'].create({
            'lead_id': self.lead_id.id,
            'employee_id': self.employee_id.id,
            'department_id': self.department_id.id if self.department_id else False,
            'date': self.date,
            'amount': self.amount,
            'currency_id': self.currency_id.id,
            'partner_id': self.partner_id.id if self.partner_id else False,
            'purpose_reference': self.purpose_reference,
            'dm_approver_id': self.dm_approver_id.id,
            'dgm_gm_approver_id': self.dgm_gm_approver_id.id,
            'state': 'pending_dm',
        })
        if self.dm_approver_id:
            req.activity_schedule(
                'mail.mail_activity_data_todo',
                user_id=self.dm_approver_id.id,
                summary=_('DM Approval: Document Purchase Request %s') % req.name,
                note=_('Please review and approve Document Purchase Request %s for %s (Amount: %.2f %s).')
                % (req.name, self.purpose_reference, self.amount, self.currency_id.name or ''),
            )
        self.lead_id.message_post(
            body=Markup(
                _(
                    "<strong>Document Purchase Request %s Created</strong> (Pending DM &amp; DGM/GM Approval)<br/>"
                    "• <b>Amount:</b> %.2f %s<br/>"
                    "• <b>DM Approver:</b> %s<br/>"
                    "• <b>DGM / GM Approver:</b> %s"
                )
            )
            % (
                req.name,
                self.amount,
                self.currency_id.name or '',
                self.dm_approver_id.name,
                self.dgm_gm_approver_id.name,
            ),
            message_type='notification',
        )
        return {
            'name': _('Document Purchase Request'),
            'type': 'ir.actions.act_window',
            'res_model': 'tender.document.purchase.request',
            'res_id': req.id,
            'view_mode': 'form',
            'target': 'current',
        }
