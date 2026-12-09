# -*- coding: utf-8 -*-
from odoo import api, fields, models, _
from odoo.exceptions import UserError


class TenderDocumentPurchaseRequest(models.Model):
    _name = 'tender.document.purchase.request'
    _description = 'Tender Document Purchase Request'
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _order = 'id desc'

    name = fields.Char(
        string='Request Reference',
        required=True,
        copy=False,
        readonly=True,
        default=lambda self: _('New'),
    )
    lead_id = fields.Many2one('crm.lead', string='Tender', required=True, ondelete='cascade', tracking=True)
    employee_id = fields.Many2one('hr.employee', string='Requesting Employee', required=True, tracking=True)
    department_id = fields.Many2one('hr.department', string='Department', tracking=True)
    date = fields.Date(string='Date', required=True, default=fields.Date.context_today, tracking=True)
    amount = fields.Monetary(string='Amount Required', required=True, currency_field='currency_id', tracking=True)
    currency_id = fields.Many2one(
        'res.currency',
        string='Currency',
        required=True,
        default=lambda self: self.env.company.currency_id,
    )
    partner_id = fields.Many2one('res.partner', string='Client Name', tracking=True)
    purpose_reference = fields.Char(string='Purpose / Reference', required=True, tracking=True)

    dm_approver_id = fields.Many2one('res.users', string='DM Approver', tracking=True)
    dgm_gm_approver_id = fields.Many2one('res.users', string='DGM / GM Approver', tracking=True)
    dm_approved_date = fields.Datetime(string='DM Approved On', readonly=True)
    dgm_gm_approved_date = fields.Datetime(string='DGM / GM Approved On', readonly=True)
    bill_id = fields.Many2one('account.move', string='Vendor Bill', readonly=True, copy=False)

    state = fields.Selection([
        ('pending_dm', 'Pending DM Approval'),
        ('pending_dgm_gm', 'Pending DGM/GM Approval'),
        ('approved', 'Approved'),
        ('rejected', 'Rejected'),
    ], string='Status', default='pending_dm', required=True, tracking=True)

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get('name', _('New')) == _('New'):
                vals['name'] = self.env['ir.sequence'].next_by_code('tender.document.purchase.request') or _('DPR/NEW')
        return super().create(vals_list)

    def action_dm_approve(self):
        for rec in self:
            if rec.state != 'pending_dm':
                raise UserError(_('Only requests pending DM approval can be approved by DM.'))
            rec.write({
                'state': 'pending_dgm_gm',
                'dm_approved_date': fields.Datetime.now(),
            })
            rec.activity_feedback(['mail.mail_activity_data_todo'])
            if rec.dgm_gm_approver_id:
                rec.activity_schedule(
                    'mail.mail_activity_data_todo',
                    user_id=rec.dgm_gm_approver_id.id,
                    summary=_('DGM/GM Approval: Document Purchase Request %s') % rec.name,
                    note=_('DM approved. Please review and approve Document Purchase Request %s for %s (Amount: %.2f %s).')
                    % (rec.name, rec.purpose_reference, rec.amount, rec.currency_id.name or ''),
                )
            rec.message_post(body=_('Approved by DM (%s). Forwarded to DGM / GM.') % self.env.user.name)

    def action_dgm_gm_approve(self):
        for rec in self:
            if rec.state != 'pending_dgm_gm':
                raise UserError(_('Only requests pending DGM/GM approval can be approved by DGM / GM.'))
            bill = rec.bill_id
            if not bill:
                bill_vals = {
                    'move_type': 'in_invoice',
                    'partner_id': rec.partner_id.id if rec.partner_id else False,
                    'invoice_date': rec.date or fields.Date.context_today(rec),
                    'ref': f"{rec.name} - {rec.purpose_reference}",
                    'currency_id': rec.currency_id.id,
                    'invoice_line_ids': [(0, 0, {
                        'name': _('Tender Document Purchase: %s') % rec.purpose_reference,
                        'quantity': 1.0,
                        'price_unit': rec.amount,
                    })],
                }
                bill = self.env['account.move'].create(bill_vals)
            rec.write({
                'state': 'approved',
                'dgm_gm_approved_date': fields.Datetime.now(),
                'bill_id': bill.id,
            })
            rec.activity_feedback(['mail.mail_activity_data_todo'])
            rec.message_post(body=_('Approved by DGM / GM (%s). Vendor Bill %s created.') % (self.env.user.name, bill.name or bill.id))
            rec.lead_id.message_post(
                body=_('Document Purchase Request %s (%s %.2f) has been fully approved (DM & DGM/GM). Vendor Bill created.')
                % (rec.name, rec.currency_id.name or '', rec.amount)
            )

    def action_reject(self):
        for rec in self:
            if rec.state in ('approved', 'rejected'):
                raise UserError(_('Cannot reject an already approved or rejected request.'))
            rec.write({'state': 'rejected'})
            rec.activity_feedback(['mail.mail_activity_data_todo'])
            rec.message_post(body=_('Rejected by %s.') % self.env.user.name)
