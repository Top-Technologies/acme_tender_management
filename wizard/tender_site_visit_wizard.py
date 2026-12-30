# -*- coding: utf-8 -*-
from odoo import api, fields, models, _
from odoo.exceptions import UserError


class TenderSiteVisitWizard(models.TransientModel):
    _name = 'tender.site.visit.wizard'
    _description = 'Site Visit Request Wizard (ACME/OF/71)'

    lead_id = fields.Many2one('crm.lead', string='Tender', required=True, ondelete='cascade')
    partner_id = fields.Many2one('res.partner', related='lead_id.partner_id', string='Customer Name', readonly=True)
    project_name = fields.Char(string='Project Name', required=True)
    tender_no = fields.Char(string='Tender / Project No.')
    closing_date = fields.Datetime(string='Closing Date of Tender')
    description = fields.Text(string='Description (Tender / Project)')

    place_of_visit = fields.Char(string='Place of Visit', required=True)
    reason_for_visit = fields.Text(string='Reason for Visit', required=True)
    days_required = fields.Integer(string='Days Required for Visit', default=1, required=True)
    currency_id = fields.Many2one('res.currency', string='Currency', required=True, default=lambda self: self.env.company.currency_id)
    total_cost = fields.Monetary(string='Total Cost of Visit', currency_field='currency_id')
    team_member_ids = fields.Many2many('hr.employee', string='Team Members')
    remark = fields.Text(string='Remark')

    requested_by_id = fields.Many2one(
        'hr.employee',
        string='Requested By',
        required=True,
        readonly=True,
        default=lambda self: self.env.user.employee_id,
    )
    request_date = fields.Date(string='Date', default=fields.Date.context_today, required=True)
    approver_id = fields.Many2one(
        'res.users',
        string='Approver',
        compute='_compute_approver_id',
        store=True,
        readonly=True,
    )

    @api.depends('requested_by_id', 'lead_id.company_id',
                 'lead_id.company_id.tender_employee_ids.job_id',
                 'lead_id.company_id.tender_employee_ids.user_id')
    def _compute_approver_id(self):
        for rec in self:
            company = rec.lead_id.company_id or self.env.company
            rec.approver_id = company._get_tender_site_visit_approver(rec.sudo().requested_by_id.user_id)

    def action_submit_request(self):
        self.ensure_one()
        requester = self.env.user.with_company(self.lead_id.company_id or self.env.company).employee_id
        if not requester:
            raise UserError(_('Your user account must be linked to an employee before requesting a site visit.'))
        company = self.lead_id.company_id or self.env.company
        approver = company._get_tender_site_visit_approver(self.env.user)
        if not approver:
            raise UserError(_('Configure an independent Tender DM or DGM for site visit approval.'))
        request = self.env['tender.site.visit.request'].create({
            'lead_id': self.lead_id.id,
            'project_name': self.project_name,
            'tender_no': self.tender_no,
            'closing_date': self.closing_date,
            'description': self.description,
            'place_of_visit': self.place_of_visit,
            'reason_for_visit': self.reason_for_visit,
            'days_required': self.days_required,
            'currency_id': self.currency_id.id,
            'total_cost': self.total_cost,
            'team_member_ids': [(6, 0, self.team_member_ids.ids)],
            'remark': self.remark,
            'requested_by_id': requester.id,
            'request_date': self.request_date,
        })
        request.action_submit()
        self.lead_id.sudo().write({'x_site_visit_request_id': request.id})
        self.lead_id.message_post(
            body=_('Site Visit Request <b>%s</b> submitted for approval to %s.', request.name, approver.name)
        )
        return {'type': 'ir.actions.act_window_close'}
