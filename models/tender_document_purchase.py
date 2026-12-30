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
    purpose_description = fields.Text(string='Purpose Description', tracking=True)

    dm_approver_id = fields.Many2one('res.users', string='DM Approver', readonly=True, tracking=True)
    dgm_gm_approver_id = fields.Many2one('res.users', string='DGM / GM Approver', readonly=True, tracking=True)
    dm_approved_date = fields.Datetime(string='DM Approved On', readonly=True)
    dgm_gm_approved_date = fields.Datetime(string='DGM / GM Approved On', readonly=True)
    bill_id = fields.Many2one('account.move', string='Vendor Bill', readonly=True, copy=False)
    approval_request_id = fields.Many2one('approval.request', string='Odoo Approval',
                                          readonly=True, copy=False, ondelete='restrict')

    def _create_odoo_approval(self):
        self.ensure_one()
        if self.approval_request_id:
            return self.approval_request_id
        category = self.env.ref('acme_tender_management.approval_cat_tender_doc_purchase')
        if not (self.dm_approver_id or self.dgm_gm_approver_id):
            raise UserError(_('Configure a DM or DGM / GM purchase approver before sending to Odoo Approvals.'))
        if not self.partner_id:
            raise UserError(_('Select the document supplier before submitting the approval.'))
        request = self.env['approval.request'].sudo().with_company(self.lead_id.company_id).create({
            'x_tender_card_type': 'document_purchase',
            'x_tender_card_tender_id': self.lead_id.id,
            'x_tender_card_amount': self.amount,
            'x_tender_card_currency_id': self.currency_id.id,
            'x_tender_card_reference': self.purpose_reference,
            'x_tender_card_description': self.purpose_description,
            'x_tender_card_employee_id': self.employee_id.id,
            'x_tender_card_department_id': self.department_id.id or False,
            'name': _('Document Purchase: %s', self.name),
            'category_id': category.id,
            'company_id': self.lead_id.company_id.id,
            'request_owner_id': self.employee_id.user_id.id or self.env.user.id,
            'amount': self.currency_id._convert(self.amount, self.lead_id.company_id.currency_id,
                self.lead_id.company_id, self.date),
            'date': self.date,
            'partner_id': self.partner_id.id,
            'reference': self.purpose_reference,
            'reason': self.purpose_description or self.purpose_reference,
            'approver_ids': [(0, 0, {'user_id': user.id, 'sequence': 10, 'required': False})
                             for user in (self.dm_approver_id | self.dgm_gm_approver_id)],
        })
        self.sudo().write({'approval_request_id': request.id})
        request.action_confirm()
        return request

    def action_open_odoo_approval(self):
        self.ensure_one()
        return self.approval_request_id.action_open_tender_card()

    def action_send_to_odoo_approval(self):
        self.ensure_one()
        if self.approval_request_id or self.state != 'pending_dm':
            raise UserError(_('Only an unlinked request pending DM approval can be sent to Odoo Approvals.'))
        if not (self.env.is_superuser() or self.env.user._is_admin()
                or self.employee_id.user_id == self.env.user):
            raise UserError(_('Only the requesting employee or a system administrator can send this request.'))
        self._create_odoo_approval()
        return self.action_open_odoo_approval()

    def action_admin_approve_next(self):
        self.ensure_one()
        if not (self.env.is_superuser() or self.env.user._is_admin()):
            raise UserError(_('Only system administrators may approve on behalf of another user.'))
        line = self.approval_request_id.sudo().approver_ids.filtered(lambda a: a.status == 'pending')[:1]
        if not line:
            raise UserError(_('No pending approval step exists.'))
        line.action_approve()
        return True

    def _is_payment_confirmed(self):
        self.ensure_one()
        bill = self.bill_id.sudo()
        return bool(self.state == 'approved' and bill and bill.move_type == 'in_invoice'
                    and bill.company_id == self.lead_id.company_id
                    and bill.state == 'posted')

    state = fields.Selection([
        ('pending_dm', 'Pending DM Approval'),
        ('pending_dgm_gm', 'Pending DGM/GM Approval'),
        ('approved', 'Approved'),
        ('rejected', 'Rejected'),
    ], string='Status', default='pending_dm', required=True, tracking=True)

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            restricted = {'state', 'dm_approved_date', 'dgm_gm_approved_date', 'bill_id', 'approval_request_id'}
            if restricted.intersection(vals) and not self.env.su:
                raise UserError(_('Approval status and audit fields are assigned by the approval workflow.'))
            if not self.env.su:
                # Ignore context defaults for workflow-owned state.
                vals['state'] = 'pending_dm'
                for field in ('dm_approved_date', 'dgm_gm_approved_date', 'bill_id', 'approval_request_id'):
                    vals[field] = False
            if vals.get('name', _('New')) == _('New'):
                vals['name'] = self.env['ir.sequence'].next_by_code('tender.document.purchase.request') or _('DPR/NEW')
            lead = self.env['crm.lead'].browse(vals.get('lead_id'))
            company = lead.company_id if lead else self.env.company
            dm_user = company._get_tender_role_user('dm')
            dgm_gm = company._get_tender_role_user_any(('dgm', 'gm'), required=False)
            vals['dm_approver_id'] = dm_user.id if dm_user else False
            vals['dgm_gm_approver_id'] = dgm_gm.id
        return super().create(vals_list)

    def write(self, vals):
        protected = {'state', 'dm_approved_date', 'dgm_gm_approved_date', 'bill_id', 'approval_request_id'}
        if protected.intersection(vals) and not self.env.su:
            raise UserError(_('Approval status and audit fields can only be changed through approval actions.'))
        if {'dm_approver_id', 'dgm_gm_approver_id'} & vals.keys() and not self.env.su:
            raise UserError(_('Approvers are assigned automatically and cannot be changed.'))
        if {'lead_id', 'amount', 'currency_id', 'partner_id', 'purpose_reference', 'purpose_description'} & vals.keys() and any(
                rec.state == 'approved' or rec.approval_request_id for rec in self):
            raise UserError(_('Submitted purchase requests cannot be changed. Create a new request.'))
        return super().write(vals)

    def action_dm_approve(self):
        for rec in self:
            if rec.approval_request_id and not self.env.su:
                raise UserError(_('Approve this request in Odoo Approvals.'))
            if rec.state != 'pending_dm':
                raise UserError(_('Only requests pending DM approval can be approved by DM.'))
            if self.env.user != rec.dm_approver_id and not (self.env.is_superuser() or self.env.user._is_admin()):
                raise UserError(_('Only the requesting employee\'s department manager can approve this request at the DM stage.'))
            rec._finalize_purchase_approval('dm')

    def action_dgm_gm_approve(self):
        for rec in self:
            if rec.approval_request_id and not self.env.su:
                raise UserError(_('Approve this request in Odoo Approvals.'))
            if rec.state not in ('pending_dm', 'pending_dgm_gm'):
                raise UserError(_('Only requests pending DGM/GM approval can be approved by DGM / GM.'))
            if self.env.user != rec.dgm_gm_approver_id and not (self.env.is_superuser() or self.env.user._is_admin()):
                raise UserError(_('Only the assigned DGM / GM approver can approve this request.'))
            rec._finalize_purchase_approval('dgm')

    def _finalize_purchase_approval(self, role):
        self.ensure_one()
        rec = self
        self.env.cr.execute('SELECT id FROM tender_document_purchase_request WHERE id = %s FOR UPDATE', [rec.id])
        rec.invalidate_recordset(['state', 'bill_id'])
        if rec.state not in ('pending_dm', 'pending_dgm_gm'):
            raise UserError(_('Only pending purchase requests can be approved.'))
        if role not in ('dm', 'dgm'):
            raise UserError(_('Invalid purchase approval role.'))
        bill = rec.bill_id
        if not bill:
            if not rec.partner_id:
                raise UserError(_('Select the document supplier before creating the vendor bill.'))
            bill_vals = {
                'company_id': rec.lead_id.company_id.id,
                'move_type': 'in_invoice',
                'partner_id': rec.partner_id.id if rec.partner_id else False,
                'invoice_date': rec.date or fields.Date.context_today(rec),
                'ref': f"{rec.name} - {rec.purpose_reference}",
                'currency_id': rec.currency_id.id,
                'invoice_line_ids': [(0, 0, {
                    'name': (rec.purpose_reference or '') + ((' — ' + rec.purpose_description) if rec.purpose_description else ''),
                    'quantity': 1.0,
                    'price_unit': rec.amount,
                })],
            }
            bill = self.env['account.move'].with_company(rec.lead_id.company_id).create(bill_vals)
        rec.sudo().write({
            'state': 'approved',
            ('dm_approved_date' if role == 'dm' else 'dgm_gm_approved_date'): fields.Datetime.now(),
            'bill_id': bill.id,
        })
        rec.activity_feedback(['mail.mail_activity_data_todo'])
        rec.message_post(body=_('Approved by %s (%s). Vendor Bill %s created.') % (
            'DM' if role == 'dm' else 'DGM / GM', self.env.user.name, bill.name or bill.id))
        rec.lead_id.message_post(
            body=_('Document Purchase Request %s (%s %.2f) has been approved. Vendor Bill created.')
            % (rec.name, rec.currency_id.name or '', rec.amount)
        )
        rec._notify_purchase_approved()

    def _notify_purchase_approved(self):
        self.ensure_one()
        requester = self.employee_id.user_id or self.approval_request_id.request_owner_id
        if not requester:
            return
        self.message_notify(
            partner_ids=[requester.partner_id.id],
            subject=_('Document Purchase Approved: %s', self.name),
            body=_('Your document purchase request %(reference)s for %(tender)s has been approved. '
                   'The vendor bill is ready for Finance to process.',
                   reference=self.name, tender=self.lead_id.display_name),
        )

    def action_reject(self):
        for rec in self:
            if rec.approval_request_id and not self.env.su:
                raise UserError(_('Reject this request in Odoo Approvals.'))
            admin = self.env.is_superuser() or self.env.user._is_admin() or self.env.user.has_group('acme_tender_management.group_tender_manager')
            assigned = rec.dm_approver_id | rec.dgm_gm_approver_id if rec.state in ('pending_dm', 'pending_dgm_gm') else self.env['res.users']
            if not admin and self.env.user not in assigned:
                raise UserError(_('Only the currently assigned approver can reject this request.'))
            if rec.state in ('approved', 'rejected'):
                raise UserError(_('Cannot reject an already approved or rejected request.'))
            rec.sudo().write({'state': 'rejected'})
            rec.activity_feedback(['mail.mail_activity_data_todo'])
            rec.message_post(body=_('Rejected by %s.') % self.env.user.name)
