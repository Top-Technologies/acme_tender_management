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

    requested_by_id = fields.Many2one('hr.employee', string='Requested By', required=True, default=lambda self: self.env.user.employee_id)
    request_date = fields.Date(string='Request Date', default=fields.Date.context_today, required=True)

    approver_id = fields.Many2one('res.users', string='Approver', required=True, tracking=True)
    approval_remark = fields.Text(string='Approval Remark')
    approved_by_id = fields.Many2one('res.users', string='Approved / Rejected By', readonly=True, tracking=True)
    approval_date = fields.Date(string='Approval Date', readonly=True)

    state = fields.Selection([
        ('draft', 'Draft'),
        ('submitted', 'Submitted'),
        ('pending', 'Pending'),
        ('approved', 'Approved'),
        ('rejected', 'Rejected'),
    ], string='Status', default='draft', required=True, tracking=True)

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get('name', 'New') == 'New':
                seq = self.env['ir.sequence'].next_by_code('tender.site.visit.request') or 'New'
                vals['name'] = seq
        return super().create(vals_list)

    def action_submit(self):
        for rec in self:
            rec.state = 'submitted'
            if rec.approver_id:
                rec.activity_schedule(
                    'mail.mail_activity_data_todo',
                    user_id=rec.approver_id.id,
                    summary=_('Site Visit Request Approval: %s', rec.name),
                    note=_('Please review and approve Site Visit Request %s for tender %s.', rec.name, rec.lead_id.display_name),
                )

    def action_pend(self):
        for rec in self:
            rec.state = 'pending'
            rec.approved_by_id = self.env.user
            rec.approval_date = fields.Date.context_today(rec)
            rec.lead_id.message_post(body=_('Site Visit Request <b>%s</b> marked as <b>Pending</b> by %s.', rec.name, self.env.user.name))

    def action_approve(self):
        for rec in self:
            rec.state = 'approved'
            rec.approved_by_id = self.env.user
            rec.approval_date = fields.Date.context_today(rec)
            rec.activity_feedback(['mail.mail_activity_data_todo'])
            rec.lead_id.message_post(body=_('Site Visit Request <b>%s</b> has been <b>Approved</b> by %s.', rec.name, self.env.user.name))

    def action_reject(self):
        for rec in self:
            rec.state = 'rejected'
            rec.approved_by_id = self.env.user
            rec.approval_date = fields.Date.context_today(rec)
            rec.activity_feedback(['mail.mail_activity_data_todo'])
            rec.lead_id.message_post(body=_('Site Visit Request <b>%s</b> has been <b>Rejected</b> by %s.', rec.name, self.env.user.name))
