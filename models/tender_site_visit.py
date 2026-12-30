# -*- coding: utf-8 -*-
from odoo import api, fields, models, _
from odoo.exceptions import UserError


class TenderSiteVisitRequest(models.Model):
    _name = 'tender.site.visit.request'
    _description = 'Site Visit Request & Approval Form (ACME/OF/71)'
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _order = 'id desc'

    name = fields.Char(string='Reference', required=True, copy=False, readonly=True, default='New')
    lead_id = fields.Many2one('crm.lead', string='Tender', required=True, ondelete='cascade', tracking=True)
    company_id = fields.Many2one('res.company', related='lead_id.company_id', store=True, readonly=True)
    currency_id = fields.Many2one('res.currency', string='Currency', required=True, default=lambda self: self.env.company.currency_id)

    partner_id = fields.Many2one('res.partner', related='lead_id.partner_id', string='Customer Name', readonly=True)
    project_name = fields.Char(string='Project Name', required=True)
    tender_no = fields.Char(string='Tender / Project No.')
    closing_date = fields.Datetime(string='Closing Date of Tender')
    description = fields.Text(string='Description (Tender / Project)')

    place_of_visit = fields.Char(string='Place of Visit', required=True, tracking=True)
    reason_for_visit = fields.Text(string='Reason for Visit', required=True)
    days_required = fields.Integer(string='Days Required for Visit', default=1, required=True)
    total_cost = fields.Monetary(string='Total Cost of Visit', currency_field='currency_id', tracking=True)
    team_member_ids = fields.Many2many('hr.employee', string='Team Members')
    remark = fields.Text(string='Remark')

    requested_by_id = fields.Many2one('hr.employee', string='Requested By', required=True, readonly=True, default=lambda self: self.env.user.employee_id)
    request_date = fields.Date(string='Request Date', default=fields.Date.context_today, required=True)

    approver_id = fields.Many2one('res.users', string='Approver', required=True, readonly=True, tracking=True)
    completed_date = fields.Date(string='Visit Completed On')
    report_attachment_id = fields.Many2one('ir.attachment', string='Completed Visit Report')
    approval_remark = fields.Text(string='Approval Remark')
    approved_by_id = fields.Many2one('res.users', string='Approved / Rejected By', readonly=True, tracking=True)
    approval_date = fields.Date(string='Approval Date', readonly=True)
    approval_request_id = fields.Many2one('approval.request', string='Odoo Approval',
                                          readonly=True, copy=False, ondelete='restrict')

    state = fields.Selection([
        ('draft', 'Draft'),
        ('submitted', 'Submitted'),
        ('pending', 'Pending'),
        ('approved', 'Approved'),
        ('rejected', 'Rejected'),
    ], string='Status', default='draft', required=True, tracking=True)

    @api.model_create_multi
    def create(self, vals_list):
        self.check_access('create')
        for vals in vals_list:
            if vals.get('name', 'New') == 'New':
                seq = self.env['ir.sequence'].next_by_code('tender.site.visit.request') or 'New'
                vals['name'] = seq
            lead = self.env['crm.lead'].browse(vals.get('lead_id'))
            company = lead.company_id or self.env.company
            requester = self.env.user.with_company(company).employee_id
            approver = company._get_tender_site_visit_approver(self.env.user)
            if not requester:
                raise UserError(_('Your user account must be linked to an employee before requesting a site visit.'))
            if not approver:
                raise UserError(_('Configure an independent Tender DM or DGM for site visit approval.'))
            vals['requested_by_id'] = requester.id
            vals['approver_id'] = approver.id
        # Employees may be linked by ordinary tender users without HR officer access.
        return super(TenderSiteVisitRequest, self.sudo()).create(vals_list).with_env(self.env)

    def write(self, vals):
        is_admin = self.env.su or self.env.is_superuser() or self.env.user._is_admin() or self.env.user.has_group('acme_tender_management.group_tender_manager')
        if {'requested_by_id', 'approver_id', 'approval_request_id'} & vals.keys() and not is_admin:
            raise UserError(_('Requested By and Approver are assigned automatically and cannot be changed.'))
        protected = {'state', 'approved_by_id', 'approval_date'}
        if protected.intersection(vals) and not is_admin:
            raise UserError(_('Site visit approval fields can only be changed through the approval actions.'))
        return super().write(vals)

    def _check_site_visit_approver(self):
        admin = self.env.is_superuser() or self.env.user._is_admin() or self.env.user.has_group('acme_tender_management.group_tender_manager')
        for rec in self:
            allowed = (rec.approver_id | rec.company_id._get_tender_role_user('dm', required=False)
                       | rec.company_id._get_tender_role_user('dgm', required=False))
            if not admin and (self.env.user not in allowed or rec.sudo().requested_by_id.user_id == self.env.user):
                raise UserError(_('Only the assigned approver, who did not request the visit, can decide this request.'))

    def action_submit(self):
        for rec in self:
            admin = self.env.is_superuser() or self.env.user._is_admin() or self.env.user.has_group('acme_tender_management.group_tender_manager')
            if rec.state != 'draft' or (not admin and (rec.sudo().requested_by_id.user_id != self.env.user or not self.env.user.has_group('acme_tender_management.group_tender_user'))):
                raise UserError(_('Only the request owner can submit a draft site visit request.'))
            super(TenderSiteVisitRequest, rec.sudo()).write({'state': 'submitted'})
            rec._create_odoo_approval()

    def _create_odoo_approval(self):
        self.ensure_one()
        self = self.sudo()
        if self.approval_request_id:
            return self.approval_request_id
        company = self.company_id
        requester = self.requested_by_id.user_id
        approvers = (self.approver_id | company._get_tender_role_user('dm', required=False)
                     | company._get_tender_role_user('dgm', required=False))
        approvers -= requester
        if not approvers:
            raise UserError(_('Configure an independent Tender DM or DGM for site visit approval.'))
        request = self.env['approval.request'].sudo().with_company(company).create({
            'x_tender_card_type': 'site_visit',
            'x_tender_site_visit_id': self.id,
            'x_tender_card_tender_id': self.lead_id.id,
            'x_tender_card_employee_id': self.requested_by_id.id,
            'x_tender_card_department_id': self.requested_by_id.department_id.id or False,
            'x_tender_card_currency_id': self.currency_id.id,
            'x_tender_card_amount': self.total_cost,
            'x_tender_card_reference': self.name,
            'x_tender_card_description': self.reason_for_visit,
            'name': _('Site Visit: %s', self.name),
            'category_id': self.env.ref('acme_tender_management.approval_cat_tender_site_visit').id,
            'company_id': company.id,
            'request_owner_id': requester.id,
            'date': self.request_date,
            'reference': self.name,
            'location': self.place_of_visit,
            'amount': self.currency_id._convert(self.total_cost, company.currency_id, company, self.request_date),
            'reason': self.reason_for_visit,
            'approver_ids': [(0, 0, {'user_id': user.id, 'required': False, 'sequence': 10})
                             for user in approvers],
        })
        super(TenderSiteVisitRequest, self.sudo()).write({'approval_request_id': request.id})
        request.action_confirm()
        return request

    def action_open_odoo_approval(self):
        self.ensure_one()
        return self.approval_request_id.action_open_tender_card()

    def action_pend(self):
        self._check_site_visit_approver()
        for rec in self:
            if rec.state != 'submitted':
                raise UserError(_('Only submitted site visit requests can be marked pending.'))
            super(TenderSiteVisitRequest, rec.sudo()).write({
                'state': 'pending', 'approved_by_id': self.env.user.id,
                'approval_date': fields.Date.context_today(rec),
            })
            rec.lead_id.sudo().message_post(body=_('Site Visit Request <b>%s</b> marked as <b>Pending</b> by %s.', rec.name, self.env.user.name))

    def action_approve(self):
        if not self.env.su and any(self.mapped('approval_request_id')):
            raise UserError(_('Approve this site visit in Odoo Approvals.'))
        self._check_site_visit_approver()
        for rec in self:
            if rec.state not in ('submitted', 'pending'):
                raise UserError(_('Only submitted or pending site visit requests can be approved.'))
            super(TenderSiteVisitRequest, rec.sudo()).write({
                'state': 'approved', 'approved_by_id': self.env.user.id,
                'approval_date': fields.Date.context_today(rec),
            })
            rec.activity_feedback(['mail.mail_activity_data_todo'])
            rec.lead_id.sudo().message_post(body=_('Site Visit Request <b>%s</b> has been <b>Approved</b> by %s.', rec.name, self.env.user.name))

    def action_reject(self):
        if not self.env.su and any(self.mapped('approval_request_id')):
            raise UserError(_('Reject this site visit in Odoo Approvals.'))
        self._check_site_visit_approver()
        for rec in self:
            if rec.state not in ('submitted', 'pending'):
                raise UserError(_('Only submitted or pending site visit requests can be rejected.'))
            super(TenderSiteVisitRequest, rec.sudo()).write({
                'state': 'rejected', 'approved_by_id': self.env.user.id,
                'approval_date': fields.Date.context_today(rec),
            })
            rec.activity_feedback(['mail.mail_activity_data_todo'])
            rec.lead_id.sudo().message_post(body=_('Site Visit Request <b>%s</b> has been <b>Rejected</b> by %s.', rec.name, self.env.user.name))
