# -*- coding: utf-8 -*-
from odoo import api, fields, models, _
from odoo.exceptions import UserError


class TenderBoqImportProfile(models.Model):
    _name = 'tender.boq.import.profile'
    _description = 'Tender BOQ Import Mapping Profile'
    _order = 'partner_id, name, id'

    name = fields.Char(required=True)
    active = fields.Boolean(default=True)
    company_id = fields.Many2one('res.company', required=True, default=lambda self: self.env.company, index=True)
    partner_id = fields.Many2one('res.partner', string='Customer / Template Owner', index=True)
    sheet_name = fields.Char(string='Worksheet Name')
    header_row = fields.Integer(default=1)
    header_depth = fields.Integer(default=1, help='Number of worksheet rows combined to form the column headings.')
    mapping_json = fields.Json(required=True, default=list)
    currency_id = fields.Many2one('res.currency', string='Fallback Currency')
    rate_date_mode = fields.Selection([
        ('import_date', 'Date selected for import'),
        ('tender_date', 'Tender submission date'),
    ], default='import_date', required=True)
    vat_handling = fields.Selection([
        ('exclusive', 'Source prices exclude VAT'),
        ('inclusive', 'Source prices include VAT; back VAT out before applying Odoo tax'),
    ], default='exclusive', required=True)
    margin_handling = fields.Selection([
        ('none', 'Use mapped prices as entered'),
        ('tender', 'Add the tender margin to mapped prices'),
    ], default='none', required=True)


class TenderBoqPriceComponent(models.Model):
    _name = 'tender.boq.price.component'
    _description = 'Imported Tender BOQ Price Component'
    _order = 'sale_order_line_id, sequence, id'

    sale_order_line_id = fields.Many2one('sale.order.line', required=True, ondelete='cascade', index=True)
    sequence = fields.Integer(default=10)
    name = fields.Char(required=True)
    source_column = fields.Char()
    source_formula = fields.Char()
    source_unit_value = fields.Float()
    source_total_value = fields.Float()
    source_basis = fields.Selection([('unit', 'Unit price'), ('total', 'Line total')], required=True, default='total')
    included_in_total = fields.Boolean(default=True, help='Include this component in the BOQ selling total.')
    source_currency_id = fields.Many2one('res.currency', required=True, ondelete='restrict')
    currency_id = fields.Many2one(related='source_currency_id', store=True)
    order_currency_id = fields.Many2one(related='sale_order_line_id.currency_id')
    currency_etb_id = fields.Many2one('res.currency', compute='_compute_etb_currency')
    source_amount = fields.Monetary(currency_field='currency_id', help='Amount before VAT or tender margin adjustments.')
    amount = fields.Monetary(currency_field='currency_id', help='Calculated component total before VAT.')
    amount_order_currency = fields.Monetary(currency_field='order_currency_id')
    amount_etb = fields.Monetary(currency_field='currency_etb_id')
    rate_date = fields.Date()
    exchange_rate_etb = fields.Float(digits=(16, 8), help='ETB value for one unit of the source currency on the selected rate date.')
    import_file_id = fields.Many2one('tender.boq.import.file', ondelete='set null', index=True)
    template_managed = fields.Boolean(default=False, index=True)
    needs_price_review = fields.Boolean(string='Price Needs Review', default=False)
    template_role = fields.Selection([
        ('input', 'Input'), ('fob_unit', 'FOB unit'), ('fob_total', 'FOB total'),
        ('freight', 'Freight total'), ('insurance', 'Insurance total'),
        ('transport', 'Local transport total'), ('customs', 'Customs total'),
        ('foreign_total', 'Foreign total'), ('local_total', 'Local total'),
        ('freight_unit', 'Freight per unit'), ('insurance_unit', 'Insurance per unit'),
        ('foreign_unit_total', 'Foreign unit total'), ('transport_unit', 'Local transport per unit'),
    ], default='input')
    template_derived = fields.Boolean(compute='_compute_template_derived')
    package_id = fields.Many2one(related='sale_order_line_id.x_tender_boq_package_id', store=True, index=True)
    order_id = fields.Many2one(related='sale_order_line_id.order_id', store=True, index=True)
    item_reference = fields.Char(related='sale_order_line_id.x_item_ref')

    @api.depends('template_role')
    def _compute_template_derived(self):
        for component in self:
            component.template_derived = component.template_role in ('fob_total', 'foreign_total', 'local_total', 'foreign_unit_total')

    def write(self, vals):
        result = super().write(vals)
        if not self.env.context.get('skip_template_recalculation') and {
            'source_unit_value', 'source_total_value', 'source_basis', 'source_currency_id', 'included_in_total',
            'needs_price_review',
        }.intersection(vals):
            self.filtered('template_managed')._recalculate_template_lines()
        return result

    def _recalculate_template_lines(self):
        for line in self.mapped('sale_order_line_id'):
            components = line.x_boq_price_component_ids.filtered('template_managed')
            if not components:
                continue
            if line.order_id.state not in ('draft', 'sent'):
                raise UserError(_('Only draft or sent quotations can be recalculated.'))
            if line.x_costline_ids:
                raise UserError(_('This item already has inventory cost components. Use its cost build-up to calculate the price.'))
            roles = {component.template_role: component for component in components
                     if component.template_role and component.template_role != 'input'}
            derived = {}
            if 'foreign_unit_total' in roles and 'fob_unit' in roles:
                unit_total = sum(roles[role].source_unit_value for role in
                                 ('fob_unit', 'freight_unit', 'insurance_unit') if role in roles)
                if not roles['foreign_unit_total'].needs_price_review:
                    roles['foreign_unit_total'].with_context(skip_template_recalculation=True).write(
                        {'source_unit_value': unit_total})
            if 'fob_unit' in roles and 'fob_total' in roles:
                derived['fob_total'] = roles['fob_unit'].source_unit_value * line.product_uom_qty
            if 'foreign_total' in roles and ('fob_total' in roles or 'freight' in roles):
                derived['foreign_total'] = derived.get('fob_total', roles['fob_total'].source_total_value if 'fob_total' in roles else 0) + (
                    roles['freight'].source_total_value if 'freight' in roles else 0)
            if 'local_total' in roles and any(role in roles for role in ('insurance', 'transport', 'customs')):
                derived['local_total'] = sum(roles[role].source_total_value for role in ('insurance', 'transport', 'customs') if role in roles)
            for role, value in derived.items():
                if not roles[role].needs_price_review:
                    roles[role].with_context(skip_template_recalculation=True).write({'source_total_value': value})
            total = 0.0
            for component in components:
                source = (component.source_unit_value * line.product_uom_qty
                          if component.source_basis == 'unit' else component.source_total_value)
                rules = component.import_file_id
                net = source
                if rules.vat_handling == 'inclusive':
                    net /= 1 + (line.order_id.x_tender_id.x_boq_vat_rate or 0) / 100
                if rules.margin_handling == 'tender':
                    net *= 1 + (line.order_id.x_tender_margin_percent or 0) / 100
                currency = component.source_currency_id
                company = line.company_id or self.env.company
                date = component.rate_date or fields.Date.context_today(component)
                etb = component.currency_etb_id
                order_amount = currency._convert(net, line.currency_id, company, date)
                etb_amount = currency._convert(net, etb, company, date)
                component.with_context(skip_template_recalculation=True).write({
                    'source_amount': source, 'amount': net, 'amount_order_currency': order_amount,
                    'amount_etb': etb_amount, 'exchange_rate_etb': currency._convert(1, etb, company, date),
                })
                if component.included_in_total:
                    total += order_amount
            if not line.product_uom_qty:
                raise UserError(_('Enter a positive BOQ quantity before recalculating.'))
            rate = total / line.product_uom_qty
            line.with_context(preserve_boq_unit_rate=True).write({'price_unit': rate, 'x_boq_unit_rate': rate})

    def action_recalculate_template(self):
        self._recalculate_template_lines()
        return {'type': 'ir.actions.client', 'tag': 'reload'}

    @api.depends('source_currency_id')
    def _compute_etb_currency(self):
        etb = self.env['res.currency'].with_context(active_test=False).search([('name', '=', 'ETB')], limit=1)
        for component in self:
            component.currency_etb_id = etb or component.source_currency_id
