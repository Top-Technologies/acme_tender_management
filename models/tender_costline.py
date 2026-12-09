# -*- coding: utf-8 -*-
import re

from odoo import models, fields, api, _
from odoo.exceptions import UserError


def _bill_no_from_item(item):
    match = re.match(r"^\s*(\d+)(?:\.|$)", str(item or ""))
    return str(int(match.group(1))) if match else False

class TenderCostLine(models.Model):
    _name = 'tender.costline'
    _description = 'Tender BOQ Component Cost Build-up Line'
    _order = 'bill_no asc, item asc, id asc'

    tender_id = fields.Many2one(
        'crm.lead',
        string="Tender",
        ondelete='cascade',
        index=True
    )
    sale_order_line_id = fields.Many2one(
        'sale.order.line',
        string="Quotation Line (BOQ Item)",
        required=False,
        ondelete='set null',
        index=True
    )
    bom_id = fields.Many2one('tender.bom', string='BOM Header', ondelete='cascade', index=True)
    cost_component = fields.Selection([
        ('material', 'Material'),
        ('service', 'Service'),
        ('transportation', 'Transportation'),
        ('equipment', 'Equipment'),
        ('other', 'Other Expense'),
    ], string='Cost Component', default='material')
    margin_percent = fields.Float(string='Margin (%)', default=0.0)
    product_id = fields.Many2one(
        'product.product',
        string="Internal Reference / Component Product",
        index=True
    )
    component_type = fields.Selection([
        ('materials', 'Materials'),
        ('equipment', 'Equipment'),
        ('labour', 'Labour'),
        ('installation', 'Installation'),
        ('subcontracting', 'Subcontracting'),
        ('transport', 'Transport'),
        ('other', 'Other Direct Cost'),
    ], string="Component Type", default='materials', required=True)

    description = fields.Char(string="Component Description", required=True)
    # BOM fields are layered onto the existing costline model so upgrades keep
    # every historical cost component and its BOQ relationship intact.
    bill_no = fields.Char(string="Bill No.", compute='_compute_bill_no', store=True, index=True)
    item = fields.Char(string="Item")
    item_description = fields.Char(string="Item Description")
    bom_unit = fields.Char(string="Unit")
    bom_quantity = fields.Float(string="Qty", digits='Product Unit of Measure', default=0.0)
    currency_etb_id = fields.Many2one('res.currency', string="ETB Currency", compute='_compute_currency_etb')
    margin = fields.Monetary(string="Margin", currency_field='currency_id', default=0.0)
    unit_rate = fields.Monetary(string="Unit Rate (Foreign)", currency_field='currency_id')
    amount = fields.Monetary(string="Amount", currency_field='currency_id', compute='_compute_bom_amounts', store=True)
    unit_rate_etb = fields.Monetary(string="Unit Rate (ETB)", currency_field='currency_etb_id')
    amount_etb = fields.Monetary(string="Total Amount (ETB)", currency_field='currency_etb_id', compute='_compute_bom_amounts', store=True)
    description_detail = fields.Char(string="Description")
    unit2 = fields.Char(string="Unit2")
    qty2 = fields.Float(string="Qty2")
    flange_dn = fields.Char(string="Flange DN")
    flange_qty = fields.Float(string="Flange Qty")
    quantity = fields.Float(string="Quantity", default=1.0, digits='Product Unit of Measure')
    uom_id = fields.Many2one('uom.uom', string="Unit of Measure")

    currency_id = fields.Many2one(
        'res.currency',
        string="Currency",
        related='tender_id.currency_id',
        store=True
    )
    rate = fields.Monetary(
        string="Rate (Cost Only)",
        currency_field='currency_id',
        required=True,
        default=0.0,
        help="Direct unit cost rate. Margin must never be added here."
    )
    total_cost = fields.Monetary(
        string="Total Cost",
        currency_field='currency_id',
        compute='_compute_total_cost',
        store=True
    )

    source_of_rate = fields.Selection([
        ('vendor_pricelist', 'Vendor Price List / Standard Cost'),
        ('earlier_tender', 'Earlier Tender Rate'),
        ('rfq', 'Supplier Offer (RFQ)'),
    ], string="Source of Rate", default='vendor_pricelist', required=True)

    supplier_offer_id = fields.Many2one(
        'purchase.order',
        string="Supplier Offer (RFQ / PO)",
        domain="[('state', 'in', ('draft', 'sent', 'to approve', 'purchase', 'done'))]"
    )
    earlier_tender_costline_id = fields.Many2one(
        'tender.costline',
        string="Reference Earlier Tender Costline"
    )
    earlier_rate_display = fields.Char(
        string="Historical / Price List Rate Ref",
        compute='_compute_earlier_rate_display'
    )
    revision = fields.Integer(string="Revision", default=1)

    def init(self):
        self.env.cr.execute("""
            SELECT 1 FROM information_schema.columns
             WHERE table_name = 'sale_order' AND column_name = 'x_tender_id'
        """)
        if not self.env.cr.fetchone():
            return
        self.env.cr.execute("""
            UPDATE tender_costline AS bom
               SET tender_id = COALESCE(bom.tender_id, order_doc.x_tender_id),
                   item = COALESCE(NULLIF(bom.item, ''), boq.x_item_ref),
                   item_description = COALESCE(NULLIF(bom.item_description, ''), bom.description)
              FROM sale_order_line AS boq
              JOIN sale_order AS order_doc ON order_doc.id = boq.order_id
             WHERE bom.sale_order_line_id = boq.id
               AND ((bom.tender_id IS NULL) OR (bom.item IS NULL OR bom.item = '')
                    OR (bom.item_description IS NULL OR bom.item_description = ''))
        """)

    @api.depends('item', 'sale_order_line_id.x_bill_no')
    def _compute_bill_no(self):
        for line in self:
            line.bill_no = _bill_no_from_item(line.item) or (line.sale_order_line_id.x_bill_no or False)

    @api.onchange('sale_order_line_id')
    def _onchange_boq_line(self):
        for line in self:
            if line.sale_order_line_id:
                line.tender_id = line.sale_order_line_id.order_id.x_tender_id
                line.item = line.item or line.sale_order_line_id.x_item_ref
                line.item_description = line.item_description or line.sale_order_line_id.name
                line.bom_unit = line.bom_unit or line.sale_order_line_id.product_uom_id.name
                line.description = line.description if line.description and line.description != _('BOM item') else (line.sale_order_line_id.name or _('BOM item'))
                if not line.bom_quantity:
                    line.bom_quantity = line.sale_order_line_id.product_uom_qty

    def _check_tender_cost_edit(self, order_lines, tenders=None):
        if self.env.is_superuser() or self.env.user._is_admin() or self.env.user.has_group('acme_tender_management.group_tender_manager'):
            return
        tenders = order_lines.mapped('order_id.x_tender_id') | (tenders or self.env['crm.lead'])
        for tender in tenders:
            if not self.env.user.has_group('acme_tender_management.group_tender_user'):
                raise UserError(_('Only the Sales Engineer/Tender User can maintain tender BOQ costing.'))
            if tender.stage_id.x_tender_stage_code not in ('preparation', 'bid_security_issued'):
                raise UserError(_('Tender costing is locked outside Preparation and Bid Security Issued.'))

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            vals.setdefault('description', vals.get('item_description') or vals.get('item') or _('BOM item'))
            order_line = self.env['sale.order.line'].browse(vals.get('sale_order_line_id'))
            bom = self.env['tender.bom'].browse(vals.get('bom_id'))
            if bom and not order_line:
                order_line = bom.sale_order_line_id
                vals.setdefault('sale_order_line_id', order_line.id)
            if order_line:
                vals.setdefault('tender_id', order_line.order_id.x_tender_id.id)
                vals.setdefault('bom_id', order_line.x_bom_id.id)
                vals.setdefault('item', order_line.x_item_ref)
                vals.setdefault('item_description', order_line.name)
                vals.setdefault('bom_unit', order_line.product_uom_id.name)
                vals.setdefault('bom_quantity', order_line.product_uom_qty)
            if 'unit_rate' not in vals:
                vals['unit_rate'] = (vals.get('rate') or 0.0) + (vals.get('margin') or 0.0)
            if 'unit_rate_etb' not in vals:
                vals['unit_rate_etb'] = self._convert_rate_to_etb(vals.get('unit_rate') or 0.0, vals.get('tender_id'), order_line)
        lines = self.env['sale.order.line'].browse([vals.get('sale_order_line_id') for vals in vals_list if vals.get('sale_order_line_id')])
        tender_ids = self.env['crm.lead'].browse([vals.get('tender_id') for vals in vals_list if vals.get('tender_id')])
        self._check_tender_cost_edit(lines, tender_ids)
        result = super().create(vals_list)
        result._sync_bom_prices()
        result.mapped('tender_id')._sync_bill_summaries()
        return result

    def write(self, vals):
        vals = dict(vals)
        lines = self.mapped('sale_order_line_id')
        if vals.get('sale_order_line_id'):
            target_line = self.env['sale.order.line'].browse(vals['sale_order_line_id'])
            lines |= target_line
            if 'tender_id' not in vals:
                vals['tender_id'] = target_line.order_id.x_tender_id.id
            if 'bom_id' not in vals and target_line.x_bom_id:
                vals['bom_id'] = target_line.x_bom_id.id
        tenders = self.mapped('tender_id')
        if vals.get('tender_id'):
            tenders |= self.env['crm.lead'].browse(vals['tender_id'])
        self._check_tender_cost_edit(lines, tenders)
        old_tenders = tenders
        old_bill_nos = set(self.mapped('bill_no'))
        refresh_etb = bool({'rate', 'margin', 'unit_rate', 'tender_id', 'sale_order_line_id'}.intersection(vals)) and 'unit_rate_etb' not in vals
        if refresh_etb:
            for record in self:
                record_vals = dict(vals)
                if 'unit_rate' not in record_vals and {'rate', 'margin'}.intersection(record_vals):
                    record_vals['unit_rate'] = (
                        record_vals.get('rate', record.rate) or 0.0
                    ) + (record_vals.get('margin', record.margin) or 0.0)
                unit_rate = record_vals.get('unit_rate', record.unit_rate)
                target_tender = self.env['crm.lead'].browse(record_vals.get('tender_id')) if record_vals.get('tender_id') else record.tender_id
                target_line = self.env['sale.order.line'].browse(record_vals.get('sale_order_line_id')) if record_vals.get('sale_order_line_id') else record.sale_order_line_id
                record_vals['unit_rate_etb'] = self._convert_rate_to_etb(unit_rate, target_tender.id, target_line)
                super(TenderCostLine, record).write(record_vals)
            result = True
        else:
            result = super().write(vals)
        self._sync_bom_prices()
        (old_tenders | self.mapped('tender_id'))._sync_bill_summaries(force_bill_nos=old_bill_nos | set(self.mapped('bill_no')))
        return result

    def unlink(self):
        self._check_tender_cost_edit(self.mapped('sale_order_line_id'), self.mapped('tender_id'))
        tenders = self.mapped('tender_id')
        bill_nos = set(self.mapped('bill_no'))
        order_lines = self.mapped('sale_order_line_id')
        result = super().unlink()
        order_lines._sync_bom_price_from_costlines()
        tenders._sync_bill_summaries(force_bill_nos=bill_nos)
        return result

    def _sync_bom_prices(self):
        self.mapped('sale_order_line_id')._sync_bom_price_from_costlines()

    def action_open_bom_line(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': _('BOM Line'),
            'res_model': self._name,
            'view_mode': 'form',
            'res_id': self.id,
            'target': 'new',
        }

    @api.depends('quantity', 'rate')
    def _compute_total_cost(self):
        for line in self:
            line.total_cost = (line.quantity or 0.0) * (line.rate or 0.0)

    @api.depends('bom_quantity', 'unit_rate', 'unit_rate_etb', 'margin_percent')
    def _compute_bom_amounts(self):
        for line in self:
            factor = 1.0 + (line.margin_percent or 0.0) / 100.0
            line.amount = (line.bom_quantity or 0.0) * (line.unit_rate or 0.0) * factor
            line.amount_etb = (line.bom_quantity or 0.0) * (line.unit_rate_etb or 0.0) * factor

    @api.model
    def _convert_rate_to_etb(self, amount, tender_id=None, order_line=None):
        etb = self.env['res.currency'].with_context(active_test=False).search([('name', '=', 'ETB')], limit=1)
        tender = self.env['crm.lead'].browse(tender_id) if tender_id else self.env['crm.lead']
        source_currency = order_line.currency_id if order_line else tender.currency_id
        if not etb or not source_currency or source_currency == etb:
            return amount
        company = (order_line.company_id if order_line else tender.company_id) or self.env.company
        date = fields.Date.to_date(order_line.order_id.date_order) if order_line else fields.Date.context_today(self)
        return source_currency._convert(amount, etb, company, date or fields.Date.context_today(self))

    def _compute_currency_etb(self):
        etb = self.env['res.currency'].with_context(active_test=False).search([('name', '=', 'ETB')], limit=1)
        for line in self:
            line.currency_etb_id = etb or line.currency_id

    @api.onchange('product_id')
    def _onchange_product_id(self):
        if self.product_id:
            if not self.description:
                self.description = self.product_id.display_name
            if not self.uom_id:
                self.uom_id = self.product_id.uom_id
            # Set rate from standard_price (cost)
            if not self.rate:
                self.rate = self.product_id.standard_price

    @api.depends('product_id')
    def _compute_earlier_rate_display(self):
        for line in self:
            if not line.product_id:
                line.earlier_rate_display = False
                continue
            # Search latest earlier costline for same product in another tender
            earlier = self.search([
                ('product_id', '=', line.product_id.id),
                ('id', '!=', line._origin.id or 0),
                ('rate', '>', 0)
            ], order='id desc', limit=1)
            parts = []
            if line.product_id.standard_price:
                parts.append(f"Cost: {line.product_id.standard_price:.2f}")
            if earlier and earlier.tender_id:
                tnd_name = earlier.tender_id.x_tender_code or earlier.tender_id.name
                parts.append(f"Earlier ({tnd_name}): {earlier.rate:.2f}")
            line.earlier_rate_display = " | ".join(parts) if parts else "No earlier rates"

