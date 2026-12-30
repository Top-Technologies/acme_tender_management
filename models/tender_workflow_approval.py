# -*- coding: utf-8 -*-
from odoo import api, fields, models, _
from odoo.exceptions import UserError


class TenderWorkflowApproval(models.Model):
    _name = 'tender.workflow.approval'
    _description = 'Tender Workflow Approval'
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _order = 'create_date desc, id desc'

    tender_id = fields.Many2one('crm.lead', required=True, ondelete='cascade', index=True, tracking=True)
    company_id = fields.Many2one(related='tender_id.company_id', store=True, readonly=True, index=True)
    approval_type = fields.Selection([
        ('document_purchase', 'Tender Document Purchase'),
        ('site_visit', 'Tender Site Visit'),
        ('package_signoff', 'Tender Package Sign-off'),
        ('correspondence', 'Tender Correspondence'),
    ], required=True, tracking=True)
    name = fields.Char(required=True, tracking=True)
    state = fields.Selection([
        ('draft', 'Draft'),
        ('pending_review', 'Pending EDM Review'),
        ('pending_approval', 'Pending Manager Approval'),
        ('approved', 'Approved'),
        ('rejected', 'Rejected'),
    ], required=True, default='draft', tracking=True)
    final_role = fields.Selection([
        ('dm', 'DM'), ('dgm', 'DGM'), ('gm', 'GM'),
    ], required=True, default='dm', tracking=True)
    currency_id = fields.Many2one(related='tender_id.currency_id', readonly=True)
    amount = fields.Monetary(currency_field='currency_id', tracking=True)
    partner_id = fields.Many2one('res.partner', string='Payee / Issuer')
    reference = fields.Char()
    visit_location = fields.Char()
    attachment_id = fields.Many2one('ir.attachment', string='Request / Approved Document')
    notes = fields.Text()
    requested_by_id = fields.Many2one('res.users', required=True, default=lambda self: self.env.user, readonly=True)
    reviewed_by_id = fields.Many2one('res.users', readonly=True, copy=False, tracking=True)
    reviewed_date = fields.Datetime(readonly=True, copy=False)
    approved_by_id = fields.Many2one('res.users', readonly=True, copy=False, tracking=True)
    approved_date = fields.Datetime(readonly=True, copy=False)

    def _is_tender_admin(self):
        return self.env.is_superuser() or self.env.user._is_admin() or self.env.user.has_group(
            'acme_tender_management.group_tender_manager'
        )

    def _configured_user(self, role):
        return self.tender_id.company_id._get_tender_role_user(role, required=not self._is_tender_admin())

    def _check_role(self, role, action):
        self.ensure_one()
        if self._is_tender_admin():
            return
        group = 'acme_tender_management.group_tender_reviewer' if role == 'edm' else 'acme_tender_management.group_tender_approver'
        if not self.env.user.has_group(group) or self._configured_user(role) != self.env.user:
            raise UserError(_('Only the configured %s can %s this approval.', role.upper(), action))

    def action_submit(self):
        for record in self:
            if not record._is_tender_admin() and (
                not self.env.user.has_group('acme_tender_management.group_tender_user')
                or record.requested_by_id != self.env.user
            ):
                raise UserError(_('Only the request owner in Tender / User can submit this approval.'))
            if record.state != 'draft' and not record._is_tender_admin():
                raise UserError(_('Only draft approval requests can be submitted.'))
            if record.approval_type == 'document_purchase' and record.amount <= 0:
                raise UserError(_('Enter the tender dossier purchase amount.'))
            if record.approval_type == 'site_visit' and not record.visit_location:
                raise UserError(_('Enter the site visit location.'))
            if not record._configured_user(record.final_role) and not record._is_tender_admin():
                raise UserError(_('Configure the Tender %s user on the company.', record.final_role.upper()))
            state = 'pending_review' if record.approval_type == 'document_purchase' else 'pending_approval'
            record.sudo().write({'state': state})
            record.tender_id.message_post(body=_('Approval request submitted: %s.', record.name))

    def action_review_edm(self):
        for record in self:
            if record.approval_type != 'document_purchase' or record.state != 'pending_review':
                raise UserError(_('Only a tender document purchase request pending review can be reviewed by EDM.'))
            record._check_role('edm', 'review')
            if record.requested_by_id == self.env.user and not record._is_tender_admin():
                raise UserError(_('The request owner cannot review their own request.'))
            record.sudo().write({
                'state': 'pending_approval',
                'reviewed_by_id': self.env.user.id,
                'reviewed_date': fields.Datetime.now(),
            })
            record.tender_id.message_post(body=_('EDM reviewed tender document purchase: %s.', record.name))

    def action_approve(self):
        for record in self:
            if record.state != 'pending_approval' and not record._is_tender_admin():
                raise UserError(_('This request is not pending manager approval.'))
            record._check_role(record.final_role, 'approve')
            if not record._is_tender_admin() and self.env.user in (record.requested_by_id | record.reviewed_by_id):
                raise UserError(_('The request owner or EDM reviewer cannot approve the same request.'))
            record.sudo().write({
                'state': 'approved',
                'approved_by_id': self.env.user.id,
                'approved_date': fields.Datetime.now(),
            })
            record.tender_id.message_post(body=_('Approval granted: %s.', record.name))

    def action_reject(self):
        for record in self:
            if record.state not in ('pending_review', 'pending_approval') and not record._is_tender_admin():
                raise UserError(_('Only a pending request can be rejected.'))
            if record.approval_type == 'document_purchase' and record.state == 'pending_review':
                record._check_role('edm', 'reject')
            else:
                record._check_role(record.final_role, 'reject')
            record.sudo().write({
                'state': 'rejected',
                'approved_by_id': self.env.user.id,
                'approved_date': fields.Datetime.now(),
            })
            record.tender_id.message_post(body=_('Approval rejected: %s.', record.name))

    def write(self, vals):
        protected = {'state', 'reviewed_by_id', 'reviewed_date', 'approved_by_id', 'approved_date'}
        if protected.intersection(vals) and not self._is_tender_admin() and not self.env.su:
            raise UserError(_('Approval workflow fields can only be changed through approval actions.'))
        if {'approval_type', 'final_role', 'amount', 'partner_id', 'reference', 'visit_location', 'attachment_id', 'notes'}.intersection(vals):
            if any(record.state != 'draft' for record in self) and not self._is_tender_admin():
                raise UserError(_('Submitted approval requests are locked. Create a new request for changes.'))
        return super().write(vals)
