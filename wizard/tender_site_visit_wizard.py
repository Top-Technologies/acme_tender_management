# -*- coding: utf-8 -*-
from odoo import api, fields, models, _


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
        default=lambda self: self.env.user.employee_id,
    )
    request_date = fields.Date(string='Date', default=fields.Date.context_today, required=True)
    approver_id = fields.Many2one(
        'res.users',
        string='Approver',
        compute='_compute_approver_id',
        store=True,
        readonly=False,
        required=True,
    )

    @api.depends('requested_by_id')
    def _compute_approver_id(self):
        for rec in self:
            emp = rec.requested_by_id
            manager = emp.parent_id if emp else False
            dept_manager = emp.department_id.manager_id if emp and emp.department_id else False
            if manager and manager.user_id:
                rec.approver_id = manager.user_id
            elif dept_manager and dept_manager.user_id:
                rec.approver_id = dept_manager.user_id
            elif not rec.approver_id:
                rec.approver_id = False

    def action_submit_request(self):
        self.ensure_one()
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
            'requested_by_id': self.requested_by_id.id,
            'request_date': self.request_date,
            'approver_id': self.approver_id.id,
        })
        request.action_submit()
        self.lead_id.sudo().write({'x_site_visit_request_id': request.id})
        self.lead_id.message_post(
            body=_('Site Visit Request <b>%s</b> submitted for approval to %s.', request.name, self.approver_id.name)
        )
        return {'type': 'ir.actions.act_window_close'}
