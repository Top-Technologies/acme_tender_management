# -*- coding: utf-8 -*-
from odoo import api, fields, models, _
from odoo.exceptions import ValidationError


class TenderBoqBom(models.Model):
    _name = 'tender.bom'
    _description = 'Tender BOQ BOM Cost Build-Up'
    _order = 'bill_no, item, id'

    name = fields.Char(string='Reference', required=True)
    tender_id = fields.Many2one('crm.lead', string='Tender', required=True,
                                 ondelete='cascade', index=True)
    package_id = fields.Many2one('tender.boq.package', string='BOQ Package', related='sale_order_line_id.x_tender_boq_package_id', store=True, readonly=True, index=True)
    sale_order_line_id = fields.Many2one('sale.order.line', string='BOQ Item',
                                         required=True, ondelete='cascade', index=True)
    bill_no = fields.Char(related='sale_order_line_id.x_bill_no', store=True)
    item = fields.Char(related='sale_order_line_id.x_item_ref', store=True)
    item_description = fields.Text(related='sale_order_line_id.name', store=True)
    unit = fields.Char(related='sale_order_line_id.product_uom_id.name')
    quantity = fields.Float(related='sale_order_line_id.product_uom_qty')
    line_ids = fields.One2many('tender.costline', 'bom_id', string='Cost Components')
    unit_rate_foreign = fields.Monetary(string='Unit Rate (Tender Currency)',
        compute='_compute_totals', store=True, currency_field='currency_id')
    total_amount_foreign = fields.Monetary(string='Total Amount (Tender Currency)',
        compute='_compute_totals', store=True, currency_field='currency_id')
    unit_rate_etb = fields.Monetary(string='Unit Rate (ETB)',
        compute='_compute_totals', store=True, currency_field='currency_etb_id')
    total_amount_etb = fields.Monetary(string='Total Amount (ETB)',
        compute='_compute_totals', store=True, currency_field='currency_etb_id')
    currency_totals_display = fields.Char(string='Amounts by Currency', compute='_compute_totals', store=True)
    margin_percent = fields.Float(string='Tender Markup (%)', related='sale_order_line_id.order_id.x_tender_margin_percent', readonly=True)
    currency_id = fields.Many2one(related='sale_order_line_id.currency_id', store=True)
    currency_etb_id = fields.Many2one('res.currency', compute='_compute_currency_etb')

    _tender_bom_boq_line_unique = models.Constraint(
        'unique(sale_order_line_id)',
        'Each BOQ item can have only one BOM header.',
    )

    @api.constrains('tender_id', 'sale_order_line_id')
    def _check_tender_boq_relationship(self):
        for bom in self:
            line = bom.sale_order_line_id
            if line and line.order_id.x_tender_id != bom.tender_id:
                raise ValidationError(_('A BOM must belong to the tender linked to its BOQ item.'))

    @api.depends('line_ids.amount', 'line_ids.amount_etb', 'line_ids.currency_id', 'quantity', 'margin_percent',
                 'sale_order_line_id.order_id.date_order', 'sale_order_line_id.currency_id')
    def _compute_totals(self):
        etb = self.env['res.currency'].with_context(active_test=False).search([('name', '=', 'ETB')], limit=1)
        for bom in self:
            base_etb = sum(bom.line_ids.mapped('amount_etb'))
            factor = 1.0 + (bom.margin_percent or 0.0) / 100.0
            quantity = bom.quantity or 0.0
            unit_etb = (base_etb / quantity if quantity else 0.0) * factor
            bom.unit_rate_etb = unit_etb
            bom.total_amount_etb = unit_etb * quantity if quantity else base_etb * factor
            tender = bom.tender_id
            order = bom.sale_order_line_id.order_id
            company = tender.company_id or self.env.company
            date = fields.Date.to_date(order.date_order) if order and order.date_order else fields.Date.context_today(bom)
            bom.total_amount_foreign = (bom.line_ids._amount_in_currency(bom.currency_id, company, date) * factor
                                        if bom.currency_id else bom.total_amount_etb)
            bom.unit_rate_foreign = bom.total_amount_foreign / quantity if quantity else 0.0
            totals = {}
            for line in bom.line_ids:
                if line.currency_id:
                    totals[line.currency_id] = totals.get(line.currency_id, 0.0) + (line.amount or 0.0)
            bom.currency_totals_display = '; '.join(
                '%s %s' % (currency.name, currency.round(amount * factor))
                for currency, amount in sorted(totals.items(), key=lambda item: item[0].name)
            )

    @api.depends('tender_id')
    def _compute_currency_etb(self):
        etb = self.env['res.currency'].with_context(active_test=False).search(
            [('name', '=', 'ETB')], limit=1)
        for bom in self:
            bom.currency_etb_id = etb or bom.currency_id

    @api.model_create_multi
    def create(self, vals_list):
        records = super().create(vals_list)
        for bom in records:
            bom.sale_order_line_id.x_bom_id = bom
            bom.line_ids.write({'sale_order_line_id': bom.sale_order_line_id.id})
        return records

    def write(self, vals):
        result = super().write(vals)
        if 'sale_order_line_id' in vals:
            for bom in self:
                bom.sale_order_line_id.x_bom_id = bom
                bom.line_ids.write({'sale_order_line_id': bom.sale_order_line_id.id})
        return result

    def action_open_boq_item(self):
        self.ensure_one()
        return self.sale_order_line_id.action_open_tender_bom()
