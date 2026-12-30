# -*- coding: utf-8 -*-
from odoo import models, fields, api, _
from odoo.exceptions import UserError

class TenderOutcome(models.Model):
    _name = 'tender.outcome'
    _description = 'Tender Final Outcome Record'
    _inherit = ['mail.thread', 'mail.activity.mixin']

    tender_id = fields.Many2one(
        'crm.lead',
        string="Tender",
        required=True,
        ondelete='cascade',
        index=True
    )
    client_id = fields.Many2one('res.partner', related='tender_id.partner_id', store=True, index=True)
    company_id = fields.Many2one('res.company', related='tender_id.company_id', store=True, index=True)
    company_currency_id = fields.Many2one('res.currency', related='company_id.currency_id')
    win_rate = fields.Float(string='Win Rate (%)', compute='_compute_report_values', store=True, aggregator='avg')
    awarded_value = fields.Monetary(string='Awarded Value', currency_field='company_currency_id',
                                    compute='_compute_report_values', store=True)
    history_consistent = fields.Boolean(string='Outcome Linked Consistently', compute='_compute_history_consistent')

    @api.depends('outcome_type', 'acme_price', 'currency_id', 'company_id', 'company_id.currency_id', 'create_date')
    def _compute_report_values(self):
        for rec in self:
            rec.win_rate = 100.0 if rec.outcome_type == 'won' else 0.0
            value = rec.acme_price if rec.outcome_type == 'won' else 0.0
            currency = rec.company_currency_id
            if value and rec.currency_id and currency and rec.currency_id != currency:
                value = rec.currency_id._convert(value, currency, rec.company_id,
                    fields.Date.to_date(rec.create_date) or fields.Date.context_today(rec))
            rec.awarded_value = value

    @api.depends('tender_id', 'outcome_type', 'winner_name', 'winning_price', 'lost_reason_id',
                 'award_letter_attachment_id', 'tender_id.x_outcome_id', 'tender_id.x_outcome_type',
                 'tender_id.x_winner_name', 'tender_id.x_winning_price', 'tender_id.x_lost_reason_id',
                 'tender_id.x_award_letter_attachment_id')
    def _compute_history_consistent(self):
        for rec in self:
            count = self.sudo().search_count([('tender_id', '=', rec.tender_id.id)]) if rec.tender_id else 0
            rec.history_consistent = bool(count == 1 and rec.tender_id.x_outcome_id == rec
                and rec.tender_id.x_outcome_type == rec.outcome_type
                and (rec.winner_name or False) == (rec.tender_id.x_winner_name or False)
                and rec.winning_price == rec.tender_id.x_winning_price
                and rec.lost_reason_id == rec.tender_id.x_lost_reason_id
                and rec.award_letter_attachment_id == rec.tender_id.x_award_letter_attachment_id)
    name = fields.Char(string="Reference", compute='_compute_name', store=True)

    outcome_type = fields.Selection([
        ('won', 'Won'),
        ('lost', 'Lost to Competitor'),
        ('no_go', 'No-Go'),
        ('cancelled', 'Cancelled by Tenderer'),
    ], string="Outcome Type", required=True, tracking=True)

    lost_reason_id = fields.Many2one(
        'crm.lost.reason',
        string="Reason for Loss / Cancellation"
    )
    winner_name = fields.Char(string="Winner / Competitor Name", tracking=True)
    winning_price = fields.Monetary(string="Winning Price", currency_field='currency_id', tracking=True)
    acme_price = fields.Monetary(string="ACME Final Price", currency_field='currency_id')
    price_variance = fields.Monetary(
        string="Price Difference (ACME - Winner)",
        currency_field='currency_id',
        compute='_compute_variance',
        store=True
    )
    currency_id = fields.Many2one('res.currency', string="Currency", default=lambda self: self.env.company.currency_id)

    bid_security_recovery_status = fields.Selection([
        ('not_required', 'Not Required'),
        ('open', 'Open (Recovery in Progress)'),
        ('returned', 'Returned (Finance Confirmed)'),
    ], string="Bid Security Recovery Status", compute='_compute_recovery_status')

    tech_opening_id = fields.Many2one(
        'tender.opening.tech',
        string="Technical Opening",
        related='tender_id.x_opening_tech_id',
        readonly=True
    )
    fin_opening_id = fields.Many2one(
        'tender.opening.fin',
        string="Financial Opening",
        related='tender_id.x_opening_fin_id',
        readonly=True
    )

    award_letter_attachment_id = fields.Many2one('ir.attachment', string="Award Letter / Official Notice")
    notes = fields.Text(string="Lessons Learned / Analysis")
    remarks = fields.Text(string="Remarks")

    def write(self, vals):
        if 'tender_id' in vals and any(rec.tender_id.id != vals['tender_id'] for rec in self):
            if self.env['crm.lead'].sudo().search_count([('x_outcome_id', 'in', self.ids)]):
                raise UserError(_('A linked final outcome cannot be moved to another tender.'))
        protected = {'outcome_type', 'winner_name', 'winning_price', 'lost_reason_id',
                     'award_letter_attachment_id', 'acme_price', 'currency_id'}
        if protected.intersection(vals) and not self.env.su and self.env['crm.lead'].sudo().search_count([
                ('x_outcome_id', 'in', self.ids)]):
            raise UserError(_('Update linked outcome details through the tender.'))
        return super().write(vals)

    @api.depends('tender_id', 'outcome_type')
    def _compute_name(self):
        for rec in self:
            label = dict(rec._fields['outcome_type'].selection).get(rec.outcome_type, '')
            code = rec.tender_id.x_tender_code or rec.tender_id.name or 'Tender'
            rec.name = f"Outcome: {label} ({code})"

    @api.depends('winning_price', 'acme_price')
    def _compute_variance(self):
        for rec in self:
            rec.price_variance = (rec.acme_price or 0.0) - (rec.winning_price or 0.0)

    @api.depends('tender_id.x_bid_security_return_status')
    def _compute_recovery_status(self):
        for rec in self:
            rec.bid_security_recovery_status = rec.tender_id.x_bid_security_return_status

