# -*- coding: utf-8 -*-
import re

from odoo import models, fields, api, _
from odoo.exceptions import UserError, ValidationError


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
    package_id = fields.Many2one('tender.boq.package', string='BOQ Package', ondelete='cascade', index=True)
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
    component_type_id = fields.Many2one(
        'tender.component.type', string='Component Type', index=True,
        default=lambda self: self.env.ref('acme_tender_management.component_type_materials', raise_if_not_found=False),
    )
    is_stock_component = fields.Boolean(related='component_type_id.is_stock')
    last_purchase_order_ref = fields.Char(string='Last Purchase Order', readonly=True, copy=False)
    last_purchase_date = fields.Date(string='Last Purchase Date', readonly=True, copy=False)
    vendor_priceinfo_id = fields.Many2one('product.supplierinfo', string='Vendor Price Reference',
                                        readonly=True, copy=False, ondelete='set null')
    vendor_price_date = fields.Date(string='Vendor Price Effective Date', readonly=True, copy=False)
    import_component_key = fields.Char(string='Imported Component Key', index=True, copy=False, readonly=True)
    native_role = fields.Selection([('fob', 'FOB base'), ('charge', 'Charge')],
                                   string='Template Role', readonly=True)
    native_template_input = fields.Boolean(readonly=True, copy=True)
    native_rate_method = fields.Selection([('direct', 'Direct unit cost'), ('fob_factor', 'FOB × factor')],
                                          default='direct', required=True, string='Rate Basis')
    native_factor = fields.Float(string='FOB Factor', default=0, digits=(16, 6))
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
    quantity_basis = fields.Selection([
        ('total', 'Total for BOQ line'), ('per_unit', 'Per BOQ unit'),
    ], default='total', required=True,
       help='Total quantities are used directly. Per-unit quantities are multiplied by the BOQ quantity.')
    effective_quantity = fields.Float(compute='_compute_effective_quantity', store=True,
                                      digits='Product Unit of Measure')
    currency_etb_id = fields.Many2one('res.currency', string="ETB Currency", compute='_compute_currency_etb')
    margin = fields.Monetary(string="Margin", currency_field='currency_id', default=0.0)
    # Keep unit prices at higher precision than currency totals. Rounding the
    # unit price to cents before multiplying can materially change a bill.
    unit_rate = fields.Float(string="Unit Rate", digits=(20, 8))
    amount = fields.Monetary(string="Total Amount", currency_field='currency_id', compute='_compute_bom_amounts', store=True)
    unit_rate_etb = fields.Float(string="Unit Rate (ETB)", digits=(20, 8))
    amount_etb = fields.Monetary(string="Total Amount (ETB)", currency_field='currency_etb_id', compute='_compute_bom_amounts', store=True)
    description_detail = fields.Char(string="Description")
    unit2 = fields.Char(string="Unit2")
    qty2 = fields.Float(string="Qty2")
    flange_dn = fields.Char(string="Flange DN")
    flange_qty = fields.Float(string="Flange Qty")
    quantity = fields.Float(string="Quantity", default=1.0, digits='Product Unit of Measure')
    uom_id = fields.Many2one('uom.uom', string="Unit of Measure")

    input_currency_id = fields.Many2one(
        'res.currency', string='Cost Currency', required=True,
        default=lambda self: (
            self.env['crm.lead'].browse(self.env.context.get('default_tender_id')).currency_id
            or self.env.company.currency_id
        ),
    )
    rate_date = fields.Date(string='Exchange Rate Date',
                            help='Date used to convert the component cost. Blank uses the quotation date.')
    currency_id = fields.Many2one(
        'res.currency',
        string="Currency",
        related='input_currency_id',
        store=True
    )
    rate = fields.Float(
        string="Rate (Cost Only)",
        digits=(20, 8),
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

    status = fields.Selection([('draft', 'Pending Review'), ('cleared', 'Reviewed')],
                              string='Price Review', default='draft', required=True, copy=False)

    source_of_rate = fields.Selection([
        ('vendor_pricelist', 'Vendor Price List'),
        ('last_purchase', 'Last Confirmed Purchase'),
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

    @api.constrains('tender_id', 'package_id', 'sale_order_line_id', 'bom_id')
    def _check_package_tender_relationships(self):
        for line in self:
            source_order = line.sale_order_line_id.order_id if line.sale_order_line_id else self.env['sale.order']
            if source_order and line.tender_id and source_order.x_tender_id != line.tender_id:
                raise ValidationError(_('A cost line must belong to the tender linked to its BOQ quotation.'))
            if source_order and line.package_id and source_order.x_tender_boq_package_id != line.package_id:
                raise ValidationError(_('A cost line cannot be linked across BOQ packages.'))
            if line.package_id and line.tender_id and line.package_id.tender_id != line.tender_id:
                raise ValidationError(_('A cost line package must belong to the same tender.'))
            if (line.tender_id and not line.package_id and line.tender_id.x_boq_package_ids.filtered(
                    lambda package: package.active and package.state != 'cancelled')):
                raise ValidationError(_('Assign this cost line to its BOQ package. Cost build-ups cannot be shared across packages.'))
            if line.bom_id and line.sale_order_line_id and line.bom_id.sale_order_line_id != line.sale_order_line_id:
                raise ValidationError(_('A cost line BOM must use the same BOQ item.'))

    def init(self):
        self.env.cr.execute("""
            UPDATE tender_costline AS cost
               SET input_currency_id = tender.currency_id
              FROM crm_lead AS tender
             WHERE cost.tender_id = tender.id
               AND cost.input_currency_id IS NULL
               AND tender.currency_id IS NOT NULL
        """)
        self.env.cr.execute("""
            SELECT COUNT(*) = 3
              FROM information_schema.columns
             WHERE table_schema = current_schema()
               AND ((table_name = 'sale_order' AND column_name IN ('x_tender_id', 'x_tender_boq_package_id'))
                 OR (table_name = 'sale_order_line' AND column_name = 'x_item_ref'))
        """)
        if not self.env.cr.fetchone()[0]:
            # Fresh install can initialize this model before the inherited
            # sale.order fields have been added to the database schema.
            return
        # Safely attach legacy cost rows to their source quotation package.
        # This is an unambiguous relationship, unlike matching only by bill number.
        self.env.cr.execute("""
            UPDATE tender_costline AS cost
               SET package_id = order_doc.x_tender_boq_package_id
              FROM sale_order_line AS boq
              JOIN sale_order AS order_doc ON order_doc.id = boq.order_id
             WHERE cost.sale_order_line_id = boq.id
               AND cost.package_id IS NULL
               AND cost.tender_id = order_doc.x_tender_id
               AND order_doc.x_tender_boq_package_id IS NOT NULL
        """)
        # For unlinked legacy cost rows, use an exact BOQ item reference only
        # when it identifies one package. Never infer package from a shared bill.
        self.env.cr.execute("""
            WITH package_matches AS (
                SELECT cost.id, MIN(order_doc.x_tender_boq_package_id) AS package_id,
                       COUNT(DISTINCT order_doc.x_tender_boq_package_id) AS package_count
                  FROM tender_costline AS cost
                  JOIN crm_lead AS tender ON tender.id = cost.tender_id
                  JOIN sale_order AS order_doc
                    ON order_doc.x_tender_id = tender.id
                   AND order_doc.x_tender_boq_package_id IS NOT NULL
                  JOIN sale_order_line AS boq_line
                    ON boq_line.order_id = order_doc.id
                   AND TRIM(boq_line.x_item_ref) = TRIM(cost.item)
                 WHERE cost.package_id IS NULL
                   AND NULLIF(TRIM(cost.item), '') IS NOT NULL
                 GROUP BY cost.id
            )
            UPDATE tender_costline AS cost
               SET package_id = package_matches.package_id
              FROM package_matches
             WHERE cost.id = package_matches.id
               AND package_matches.package_count = 1
        """)
        # If there is only one active package, legacy tender-level costs can be
        # assigned safely. Leave ambiguous multi-package rows unassigned.
        self.env.cr.execute("""
            UPDATE tender_costline AS cost
               SET package_id = (
                    SELECT package.id FROM tender_boq_package AS package
                     WHERE package.tender_id = cost.tender_id
                       AND package.active IS TRUE
                       AND package.state != 'cancelled'
                     LIMIT 1
               )
             WHERE cost.package_id IS NULL
               AND cost.tender_id IS NOT NULL
               AND 1 = (
                    SELECT COUNT(*) FROM tender_boq_package AS count_package
                     WHERE count_package.tender_id = cost.tender_id
                       AND count_package.active IS TRUE
                       AND count_package.state != 'cancelled'
               )
        """)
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
        self.env.cr.execute("""
            UPDATE tender_costline AS cost
               SET input_currency_id = tender.currency_id
              FROM sale_order_line AS boq
              JOIN sale_order AS order_doc ON order_doc.id = boq.order_id
              JOIN crm_lead AS tender ON tender.id = order_doc.x_tender_id
             WHERE cost.sale_order_line_id = boq.id
               AND cost.input_currency_id IS NULL
               AND tender.currency_id IS NOT NULL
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
            if vals.get('component_type_id'):
                vals['component_type'] = self._legacy_component_type(vals['component_type_id'])
                if vals.get('product_id') and self.env['tender.component.type'].browse(vals['component_type_id']).is_stock:
                    product = self.env['product.product'].browse(vals['product_id'])
                    company = self.env['crm.lead'].browse(vals.get('tender_id')).company_id or self.env.company
                    currency = self.env['res.currency'].browse(vals.get('input_currency_id')) or company.currency_id
                    purchase = self._last_purchase_values(product, company, currency)
                    rate = purchase['rate']
                    vals.update({key: value for key, value in purchase.items() if key != 'rate'})
                    vals.update(source_of_rate='last_purchase', rate=rate, unit_rate=rate)
                    vals.pop('unit_rate_etb', None)
                    vals.setdefault('description', product.display_name)
                    vals.setdefault('uom_id', product.uom_id.id)
                    vals.setdefault('bom_unit', product.uom_id.name)
                    vals.setdefault('rate', rate)
                    vals.setdefault('unit_rate', vals['rate'])
            if vals.get('component_type') and not vals.get('component_type_id'):
                vals['component_type_id'] = self.env['tender.component.type'].search(
                    [('code', '=', vals['component_type'])], limit=1).id or False
            vals.setdefault('description', vals.get('item_description') or vals.get('item') or _('BOM item'))
            order_line = self.env['sale.order.line'].browse(vals.get('sale_order_line_id'))
            bom = self.env['tender.bom'].browse(vals.get('bom_id'))
            if bom and not order_line:
                order_line = bom.sale_order_line_id
                vals.setdefault('sale_order_line_id', order_line.id)
            if order_line:
                vals.setdefault('tender_id', order_line.order_id.x_tender_id.id)
                vals.setdefault('package_id', order_line.order_id.x_tender_boq_package_id.id)
                vals.setdefault('bom_id', order_line.x_bom_id.id)
                vals.setdefault('item', order_line.x_item_ref)
                vals.setdefault('item_description', order_line.name)
                vals.setdefault('bom_unit', order_line.product_uom_id.name)
                vals.setdefault('bom_quantity', order_line.product_uom_qty)
            tender = self.env['crm.lead'].browse(vals.get('tender_id'))
            if tender and not vals.get('package_id'):
                package_id = self.env.context.get('default_package_id')
                packages = tender.x_boq_package_ids.filtered(
                    lambda package: package.active and package.state != 'cancelled'
                )
                if package_id:
                    vals['package_id'] = package_id
                elif len(packages) == 1:
                    vals['package_id'] = packages.id
                elif len(packages) > 1:
                    raise UserError(_('Choose a BOQ package before creating a cost line. Each package has its own cost build-up.'))
            if not vals.get('input_currency_id'):
                vals['input_currency_id'] = (order_line.currency_id or tender.currency_id).id or False
            if 'unit_rate' not in vals:
                vals['unit_rate'] = vals.get('rate') or 0.0
            if 'unit_rate_etb' not in vals:
                vals['unit_rate_etb'] = self._convert_rate_to_etb(
                    vals.get('unit_rate') or 0.0, vals.get('tender_id'), order_line,
                    self.env['res.currency'].browse(vals['input_currency_id']),
                    vals.get('rate_date'),
                )
        lines = self.env['sale.order.line'].browse([vals.get('sale_order_line_id') for vals in vals_list if vals.get('sale_order_line_id')])
        tender_ids = self.env['crm.lead'].browse([vals.get('tender_id') for vals in vals_list if vals.get('tender_id')])
        self._check_tender_cost_edit(lines, tender_ids)
        result = super().create(vals_list)
        result._sync_native_factor_rates()
        result._sync_bom_prices()
        result.mapped('tender_id')._sync_bill_summaries()
        return result

    def write(self, vals):
        if vals.get('margin_percent') and any(self.mapped('native_template_input')):
            raise UserError(_('Apply markup once at tender level for native template costs.'))
        if {'unit_rate', 'rate', 'bom_quantity', 'quantity_basis', 'input_currency_id',
                'native_factor', 'native_rate_method', 'rate_date'}.intersection(vals):
            if self.filtered('native_template_input'):
                vals = dict(vals, status='draft')
        if len(self) > 1 and (vals.get('product_id') or vals.get('component_type_id')):
            for line in self:
                line.write(vals)
            return True
        vals = dict(vals)
        if vals.get('component_type_id'):
            vals['component_type'] = self._legacy_component_type(vals['component_type_id'])
        elif vals.get('component_type') and 'component_type_id' not in vals:
            vals['component_type_id'] = self.env['tender.component.type'].search(
                [('code', '=', vals['component_type'])], limit=1).id or False
        if vals.get('product_id') or vals.get('component_type_id'):
            for line in self:
                product = self.env['product.product'].browse(vals['product_id']) if vals.get('product_id') else line.product_id
                component_type = (self.env['tender.component.type'].browse(vals['component_type_id'])
                                  if vals.get('component_type_id') else line.component_type_id)
                if product and component_type.is_stock:
                    company = line.tender_id.company_id or self.env.company
                    currency = self.env['res.currency'].browse(vals.get('input_currency_id')) or line.input_currency_id
                    if product != line.product_id or component_type != line.component_type_id:
                        purchase = self._last_purchase_values(product, company, currency)
                        vals.update(purchase, unit_rate=purchase['rate'], source_of_rate='last_purchase',
                                    vendor_priceinfo_id=False, vendor_price_date=False)
        lines = self.mapped('sale_order_line_id')
        if vals.get('sale_order_line_id'):
            target_line = self.env['sale.order.line'].browse(vals['sale_order_line_id'])
            lines |= target_line
            if 'tender_id' not in vals:
                vals['tender_id'] = target_line.order_id.x_tender_id.id
            if 'package_id' not in vals:
                vals['package_id'] = target_line.order_id.x_tender_boq_package_id.id
            if 'bom_id' not in vals and target_line.x_bom_id:
                vals['bom_id'] = target_line.x_bom_id.id
        tenders = self.mapped('tender_id')
        if vals.get('tender_id'):
            tenders |= self.env['crm.lead'].browse(vals['tender_id'])
        self._check_tender_cost_edit(lines, tenders)
        old_tenders = tenders
        old_package_ids = set(self.mapped('package_id').ids)
        old_bill_nos = set(self.mapped('bill_no'))
        refresh_etb = bool({'rate', 'margin', 'unit_rate', 'input_currency_id', 'tender_id', 'sale_order_line_id', 'rate_date'}.intersection(vals)) and 'unit_rate_etb' not in vals
        if refresh_etb:
            for record in self:
                record_vals = dict(vals)
                if 'unit_rate' not in record_vals and 'rate' in record_vals:
                    record_vals['unit_rate'] = record_vals['rate'] or 0.0
                unit_rate = record_vals.get('unit_rate', record.unit_rate)
                target_tender = self.env['crm.lead'].browse(record_vals.get('tender_id')) if record_vals.get('tender_id') else record.tender_id
                target_line = self.env['sale.order.line'].browse(record_vals.get('sale_order_line_id')) if record_vals.get('sale_order_line_id') else record.sale_order_line_id
                source_currency = self.env['res.currency'].browse(record_vals.get('input_currency_id')) if record_vals.get('input_currency_id') else record.input_currency_id
                record_vals['unit_rate_etb'] = self._convert_rate_to_etb(
                    unit_rate, target_tender.id, target_line, source_currency, record_vals.get('rate_date', record.rate_date))
                super(TenderCostLine, record).write(record_vals)
            result = True
        else:
            result = super().write(vals)
        if not self.env.context.get('skip_native_factor_sync'):
            self._sync_native_factor_rates()
        self._sync_bom_prices()
        (old_tenders | self.mapped('tender_id'))._sync_bill_summaries(
            force_bill_nos=old_bill_nos | set(self.mapped('bill_no')),
            force_package_ids=old_package_ids | set(self.mapped('package_id').ids),
        )
        return result

    def _sync_native_factor_rates(self):
        """Optional charges use the item's FOB unit cost in the charge currency."""
        items = self.filtered('native_role').mapped('sale_order_line_id')
        for item in items:
            components = item.x_costline_ids
            bases = components.filtered(lambda c: c.native_role == 'fob')
            charges = components.filtered(lambda c: c.native_role == 'charge' and c.native_rate_method == 'fob_factor')
            if charges and len(bases) != 1:
                raise UserError(_('A factor-based charge requires exactly one FOB base.'))
            for charge in charges:
                base = bases[0]
                date = charge.rate_date or fields.Date.to_date(item.order_id.date_order) or fields.Date.context_today(charge)
                company = item.company_id or self.env.company
                rate = base.input_currency_id._convert(base.unit_rate, charge.input_currency_id, company, date) * charge.native_factor
                if abs(charge.unit_rate - rate) > 0.000001 or charge.margin_percent:
                    charge.with_context(skip_native_factor_sync=True).write(
                        {'unit_rate': rate, 'rate': rate, 'margin_percent': 0})

    def unlink(self):
        self._check_tender_cost_edit(self.mapped('sale_order_line_id'), self.mapped('tender_id'))
        tenders = self.mapped('tender_id')
        bill_nos = set(self.mapped('bill_no'))
        package_ids = set(self.mapped('package_id').ids)
        order_lines = self.mapped('sale_order_line_id')
        result = super().unlink()
        order_lines._sync_bom_price_from_costlines()
        tenders._sync_bill_summaries(force_bill_nos=bill_nos, force_package_ids=package_ids)
        return result

    def _sync_bom_prices(self):
        self.mapped('sale_order_line_id')._sync_bom_price_from_costlines()

    @api.model
    def _legacy_component_type(self, type_id):
        code = self.env['tender.component.type'].browse(type_id).code
        return code if code in ('materials', 'equipment', 'labour', 'installation',
                                'subcontracting', 'transport', 'other') else 'materials' if code == 'stock' else 'other'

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

    @api.depends('bom_quantity', 'quantity_basis', 'sale_order_line_id.product_uom_qty')
    def _compute_effective_quantity(self):
        for line in self:
            multiplier = (line.sale_order_line_id.product_uom_qty or 0.0) if line.quantity_basis == 'per_unit' else 1.0
            line.effective_quantity = (line.bom_quantity or 0.0) * multiplier

    @api.depends('effective_quantity', 'unit_rate', 'unit_rate_etb', 'margin_percent')
    def _compute_bom_amounts(self):
        for line in self:
            factor = 1.0 + (line.margin_percent or 0.0) / 100.0
            line.amount = (line.effective_quantity or 0.0) * (line.unit_rate or 0.0) * factor
            line.amount_etb = (line.effective_quantity or 0.0) * (line.unit_rate_etb or 0.0) * factor

    @api.model
    def _convert_rate_to_etb(self, amount, tender_id=None, order_line=None, source_currency=None, rate_date=None):
        etb = self.env['res.currency'].with_context(active_test=False).search([('name', '=', 'ETB')], limit=1)
        tender = self.env['crm.lead'].browse(tender_id) if tender_id else self.env['crm.lead']
        source_currency = source_currency or (order_line.currency_id if order_line else tender.currency_id)
        if not etb or not source_currency or source_currency == etb:
            return amount
        company = (order_line.company_id if order_line else tender.company_id) or self.env.company
        date = rate_date or (fields.Date.to_date(order_line.order_id.date_order) if order_line else fields.Date.context_today(self))
        return source_currency._convert(amount, etb, company, date or fields.Date.context_today(self), round=False)

    def _amount_in_currency(self, currency, company, fallback_date):
        return sum(line.currency_id._convert(
            line.amount or 0.0, currency, company, line.rate_date or fallback_date, round=False
        ) for line in self if line.currency_id)

    def _compute_currency_etb(self):
        etb = self.env['res.currency'].with_context(active_test=False).search([('name', '=', 'ETB')], limit=1)
        for line in self:
            line.currency_etb_id = etb or line.currency_id

    @api.onchange('input_currency_id', 'unit_rate')
    def _onchange_input_currency_or_rate(self):
        for line in self:
            if line.input_currency_id:
                line.unit_rate_etb = self._convert_rate_to_etb(
                    line.unit_rate or 0.0, line.tender_id.id, line.sale_order_line_id,
                    line.input_currency_id, line.rate_date,
                )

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
            if self.is_stock_component:
                self.description = self.product_id.display_name
                self.uom_id = self.product_id.uom_id
                self.bom_unit = self.product_id.uom_id.name
                company = self.tender_id.company_id or self.env.company
                currency = self.input_currency_id or company.currency_id
                self.source_of_rate = 'last_purchase'
                purchase = self._last_purchase_values(self.product_id, company, currency)
                self.update(purchase)
                self.unit_rate = purchase['rate']
                if not purchase.get('last_purchase_order_ref'):
                    return {'warning': {'title': _('No reference cost'),
                        'message': _('No confirmed purchase was found for this product in the tender company.')}}

    @api.model
    def _stock_reference_values(self, product, company, currency, date=None, source='vendor_pricelist'):
        if source == 'last_purchase':
            return self._last_purchase_values(product, company, currency)
        empty = {'rate': 0.0, 'vendor_priceinfo_id': False, 'vendor_price_date': False}
        if source != 'vendor_pricelist':
            return empty
        date = date or fields.Date.context_today(self)
        sellers = self.env['product.supplierinfo'].sudo().search([
            ('product_tmpl_id', '=', product.product_tmpl_id.id),
            '|', ('product_id', '=', False), ('product_id', '=', product.id),
            '|', ('company_id', '=', False), ('company_id', '=', company.id),
            '|', ('date_start', '=', False), ('date_start', '<=', date),
            '|', ('date_end', '=', False), ('date_end', '>=', date),
            ('partner_id.active', '=', True),
        ]).filtered(lambda s: s.min_qty <= product.uom_id._compute_quantity(1, s.product_uom_id))
        if not sellers:
            return empty
        # Respect Odoo vendor priority, then use the latest effective price
        # within that priority. Quantity breaks are evaluated for one unit.
        seller = sorted(sellers, key=lambda s: (s.sequence, -(s.date_start.toordinal() if s.date_start else 0),
                        -s.min_qty, -(s.write_date.timestamp() if s.write_date else 0), -s.id))[0]
        unit = seller.product_uom_id._compute_price(seller.price * (1 - seller.discount / 100), product.uom_id)
        return {'rate': seller.currency_id._convert(unit, currency, company, date, round=False),
                'vendor_priceinfo_id': seller.id, 'vendor_price_date': seller.date_start or fields.Date.to_date(seller.write_date)}

    @api.model
    def _last_purchase_values(self, product, company, currency):
        # Limit the lookup to the tender company. Tender users need not have
        # Purchase access to use the confirmed unit cost in a tender.
        order = self.env['purchase.order'].sudo().search([
            ('company_id', '=', company.id), ('state', '=', 'purchase'),
            ('order_line', 'any', [('product_id', '=', product.id), ('product_qty', '>', 0)]),
        ], order='date_approve desc, id desc', limit=1)
        purchase_line = order.order_line.filtered(
            lambda line: line.product_id == product and line.product_qty > 0
        ).sorted('id')[-1:]
        if not purchase_line:
            return {'rate': 0.0, 'last_purchase_order_ref': False, 'last_purchase_date': False}
        date = fields.Date.to_date(order.date_approve or order.date_order) or fields.Date.context_today(self)
        # Subtotal excludes tax and includes the supplier discount.
        unit_cost = purchase_line.price_subtotal / purchase_line.product_qty
        unit_cost = purchase_line.product_uom_id._compute_price(unit_cost, product.uom_id)
        rate = order.currency_id._convert(unit_cost, currency or company.currency_id, company, date)
        return {'rate': rate, 'last_purchase_order_ref': order.name, 'last_purchase_date': date}

    def action_load_source_rate(self):
        """Load a referenced historical or supplier cost in the component currency."""
        self.ensure_one()
        company = self.tender_id.company_id or self.env.company
        currency = self.input_currency_id or company.currency_id
        date = self.rate_date or fields.Date.context_today(self)
        if self.source_of_rate == 'earlier_tender':
            source = self.earlier_tender_costline_id
            if not source or source == self or source.tender_id == self.tender_id or source.tender_id.company_id != company:
                raise UserError(_('Select a cost line from an earlier tender in the same company.'))
            if self.product_id and source.product_id != self.product_id:
                raise UserError(_('The historical cost must refer to the same product.'))
            rate = source.input_currency_id._convert(source.unit_rate, currency, company, date)
            if self.uom_id and source.uom_id:
                rate = source.uom_id._compute_price(rate, self.uom_id)
        elif self.source_of_rate == 'rfq':
            order = self.supplier_offer_id
            if not order or order.company_id != company or order.state not in ('draft', 'sent', 'to approve', 'purchase', 'done'):
                raise UserError(_('Select a supplier RFQ or purchase order for this company.'))
            lines = order.order_line.filtered(lambda line: not line.display_type and line.product_qty > 0
                                               and (not self.product_id or line.product_id == self.product_id))
            if len(lines) != 1:
                raise UserError(_('The supplier offer must contain one matching product line.'))
            line = lines[0]
            rate = order.currency_id._convert(line.price_subtotal / line.product_qty, currency, company, date)
            if self.uom_id:
                rate = line.product_uom_id._compute_price(rate, self.uom_id)
        elif self.source_of_rate in ('vendor_pricelist', 'last_purchase'):
            if not self.product_id:
                raise UserError(_('Select a product for the reference cost.'))
            values = self._stock_reference_values(self.product_id, company, currency, date, self.source_of_rate)
            if not values.get('vendor_priceinfo_id') and not values.get('last_purchase_order_ref'):
                raise UserError(_('No applicable reference cost was found.'))
            self.write(dict(values, unit_rate=values['rate'], status='draft'))
            return True
        else:
            raise UserError(_('Choose a reference cost source.'))
        self.write({'unit_rate': rate, 'rate': rate, 'status': 'draft'})
        return True

    def action_refresh_last_purchase_price(self):
        for line in self.filtered(lambda item: item.is_stock_component and item.product_id):
            company = line.tender_id.company_id or self.env.company
            values = line._last_purchase_values(line.product_id, company, line.input_currency_id or company.currency_id)
            if not values.get('last_purchase_order_ref'):
                raise UserError(_('No applicable reference cost was found for %s.') % line.product_id.display_name)
            line.write(dict(values, unit_rate=values['rate'], source_of_rate='last_purchase'))
        return True

    @api.constrains('component_type_id', 'product_id')
    def _check_stock_component(self):
        for line in self:
            if line.is_stock_component and not line.product_id:
                raise ValidationError(_('Select an inventory product for a Stock component.'))
            if line.is_stock_component and line.product_id.type != 'consu':
                raise ValidationError(_('Stock components must use a goods product from Inventory.'))

    @api.onchange('component_type_id')
    def _onchange_component_type_id(self):
        for line in self.filtered(lambda item: item.is_stock_component and item.product_id):
            line._onchange_product_id()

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

