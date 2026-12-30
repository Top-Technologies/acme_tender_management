# -*- coding: utf-8 -*-
from odoo import api, fields, models, _
from odoo.exceptions import UserError


class TenderBoqPackage(models.Model):
    _name = 'tender.boq.package'
    _description = 'Tender BOQ Package'
    _order = 'sequence, id'

    name = fields.Char(required=True, default='New BOQ')
    reference = fields.Char(readonly=True, copy=False, index=True)
    description = fields.Text()
    template_type = fields.Selection([
        ('custom', 'Custom / Existing Mapping'),
        ('option1', 'Option 1 – Bills and Price Build'),
        ('option2', 'Option 2 – Foreign and Local Build-up'),
        ('option3', 'Option 3 – Lots, Supply and Installation'),
        ('option4', 'Option 4 – Multiple Bills, Dual Currency'),
    ], string='BOQ Template', default='custom', required=True,
        help='Each package keeps its own template, BOQ, cost build-up and summaries.')
    sequence = fields.Integer(default=10)
    active = fields.Boolean(default=True)
    state = fields.Selection([('draft', 'Draft'), ('active', 'Active'), ('cancelled', 'Cancelled')], default='draft', required=True)
    tender_id = fields.Many2one('crm.lead', required=True, ondelete='cascade', index=True)
    company_id = fields.Many2one(related='tender_id.company_id', store=True, index=True)
    order_ids = fields.One2many('sale.order', 'x_tender_boq_package_id', string='Quotations')
    current_order_id = fields.Many2one('sale.order', compute='_compute_current_order', store=True)
    boq_line_ids = fields.One2many('sale.order.line', 'x_tender_boq_package_id', string='BOQ Lines')
    bom_ids = fields.One2many('tender.bom', 'package_id', string='Cost Build-ups')
    costline_ids = fields.One2many('tender.costline', 'package_id', string='Cost Components')
    template_component_ids = fields.One2many('tender.boq.price.component', 'package_id',
                                             string='Template Cost Build-up', domain=[('template_managed', '=', True)])
    summary_ids = fields.One2many('tender.bill.summary', 'package_id', string='Summary Bills')
    boq_currency_mode = fields.Selection(related='tender_id.x_boq_currency_mode', readonly=True)
    item_count = fields.Integer(compute='_compute_totals')
    is_selected = fields.Boolean(compute='_compute_is_selected')
    total_etb = fields.Monetary(compute='_compute_totals', currency_field='etb_currency_id', string='Summary Total (ETB)')
    total_reporting = fields.Monetary(compute='_compute_totals', currency_field='reporting_currency_id', string='Summary Total (Tender Currency)')
    reporting_currency_id = fields.Many2one(related='tender_id.currency_id')
    etb_currency_id = fields.Many2one('res.currency', compute='_compute_etb_currency')

    _package_reference_unique = models.Constraint(
        'unique(tender_id, reference)', 'BOQ package references must be unique within a tender.'
    )

    @api.depends('order_ids.state', 'order_ids.x_tender_revision')
    def _compute_current_order(self):
        for package in self:
            orders = package.order_ids.filtered(lambda order: order.state != 'cancel').sorted(
                key=lambda order: (order.x_tender_revision, order.id)
            )
            # An empty new revision is still current. Never fall back to a
            # populated historical quotation merely because it has more lines.
            package.current_order_id = orders[-1:]

    @api.depends('current_order_id', 'boq_line_ids.order_id', 'boq_line_ids.display_type', 'boq_line_ids.x_item_ref', 'summary_ids.calculated_amount_etb', 'summary_ids.calculated_amount')
    def _compute_totals(self):
        for package in self:
            current_order = package.current_order_id
            package.item_count = len(package.boq_line_ids.filtered(
                lambda line: not line.display_type and line.order_id == current_order
            )) if current_order else 0
            package.total_etb = sum(package.summary_ids.mapped('calculated_amount_etb'))
            package.total_reporting = sum(package.summary_ids.mapped('calculated_amount'))

    @api.depends('tender_id.x_selected_boq_package_id')
    def _compute_is_selected(self):
        for package in self:
            package.is_selected = package.tender_id.x_selected_boq_package_id == package

    def _current_costlines(self):
        self.ensure_one()
        order = self.current_order_id
        return self.costline_ids.filtered(lambda cost: cost.sale_order_line_id.order_id == order) if order else self.env['tender.costline']

    def action_select_package(self):
        self.ensure_one()
        self.tender_id.x_selected_boq_package_id = self
        return {'type': 'ir.actions.client', 'tag': 'soft_reload'}

    def _native_template_layout(self, number=1):
        """Reusable headings only. Customer items and rates are entered by users."""
        self.ensure_one()
        headings = {
            'option1': ['Bill 1', 'Bill 1 / Supply', 'Bill 1 / Installation'],
            'option2': ['Bill 1 – Equipment', 'Bill 1 / Supply', 'Bill 1 / Inland Costs', 'Bill 1 / Installation'],
            'option3': ['Lot 1 / Site 1', 'Lot 1 / Supply', 'Lot 1 / Installation', 'Lot 1 / Spare Parts', 'Lot 1 / Summary'],
            'option4': ['Bill 1', 'Bill 1 / Supply', 'Bill 1 / Civil Works', 'Bill 1 / Installation'],
        }.get(self.template_type, [])
        return [heading.replace('Bill 1', 'Bill %s' % number)
                .replace('Lot 1', 'Lot %s' % number) for heading in headings]

    def _append_native_group(self, order, number):
        headings = self._native_template_layout(number)
        start = max(order.order_line.mapped('sequence') or [0])
        self.env['sale.order.line'].create([
            {'order_id': order.id, 'display_type': 'line_section', 'name': heading,
             'sequence': start + index * 10, 'x_native_group_number': number}
            for index, heading in enumerate(headings, 1)
        ])

    def action_add_native_group(self):
        self.ensure_one()
        order = self.current_order_id
        if not order or order.state not in ('draft', 'sent') or not order.x_native_template_type:
            raise UserError(_('Generate a native BOQ on the current draft quotation first.'))
        self.env['sale.order.line']._check_tender_boq_edit(order)
        number = max(order.order_line.mapped('x_native_group_number') or [0]) + 1
        self._append_native_group(order, number)
        return {'type': 'ir.actions.client', 'tag': 'soft_reload'}

    def action_generate_boq(self):
        self.ensure_one()
        if not self.active or self.state == 'cancelled':
            raise UserError(_('Select an active BOQ package.'))
        headings = self._native_template_layout()
        if not headings:
            raise UserError(_('Select Option 1, 2, 3 or 4 first.'))
        self.action_open_quotation()
        order = self.current_order_id
        if not order or order.state not in ('draft', 'sent'):
            raise UserError(_('Generate a template only on a draft quotation.'))
        if order.x_native_template_type:
            if order.x_native_template_type != self.template_type:
                raise UserError(_('Create a new template revision first.'))
            return {'type': 'ir.actions.client', 'tag': 'soft_reload'}
        if order.order_line:
            raise UserError(_('This quotation already contains lines. Create a new template revision to generate a clean structure.'))
        self.env['sale.order.line']._check_tender_boq_edit(order)
        order.x_native_template_type = self.template_type
        self._append_native_group(order, 1)
        self.tender_id.x_selected_boq_package_id = self
        return {'type': 'ir.actions.client', 'tag': 'soft_reload'}

    def action_new_template_revision(self):
        self.ensure_one()
        order = self.current_order_id
        if not order or order.state not in ('draft', 'sent'):
            raise UserError(_('Only a draft or sent current quotation can be revised.'))
        self.env['sale.order.line']._check_tender_boq_edit(order)
        revision = max(self.order_ids.mapped('x_tender_revision') or [0]) + 1
        new_order = self.env['sale.order'].create({
            'partner_id': order.partner_id.id, 'x_tender_id': self.tender_id.id,
            'x_tender_boq_package_id': self.id, 'x_is_tender_quotation': True,
            'x_tender_revision': revision, 'x_tender_margin_percent': order.x_tender_margin_percent,
            'origin': order.name,
        })
        order._action_cancel()
        order.message_post(body=_('Template revision created: %s') % new_order.display_name)
        self.tender_id.x_selected_boq_package_id = self
        return {'type': 'ir.actions.client', 'tag': 'soft_reload'}

    def action_rename_package(self):
        self.ensure_one()
        return {'type': 'ir.actions.act_window', 'res_model': self._name, 'view_mode': 'form', 'res_id': self.id, 'target': 'new'}

    def action_open_package_actions(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': _('BOQ Package Actions'),
            'res_model': self._name,
            'view_mode': 'form',
            'res_id': self.id,
            'target': 'new',
            'context': {'form_view_initial_mode': 'edit'},
        }

    @api.depends('tender_id')
    def _compute_etb_currency(self):
        etb = self.env['res.currency'].with_context(active_test=False).search([('name', '=', 'ETB')], limit=1)
        for package in self:
            package.etb_currency_id = etb or package.tender_id.currency_id

    @api.model_create_multi
    def create(self, vals_list):
        is_manager = self.env.is_superuser() or self.env.user._is_admin() or self.env.user.has_group('acme_tender_management.group_tender_manager')
        used_by_tender = {}
        for vals in vals_list:
            tender_id = vals.get('tender_id')
            if not tender_id:
                continue
            tender = self.env['crm.lead'].browse(tender_id)
            if (not is_manager and tender.stage_id.x_tender_stage_code in
                    ('submitted', 'under_evaluation', 'won_lost', 'lost')):
                raise UserError(_('Tender packages cannot be added after submission.'))
            used = used_by_tender.setdefault(
                tender_id,
                set(self.with_context(active_test=False).search([('tender_id', '=', tender_id)]).mapped('reference')),
            )
            requested = (vals.get('reference') or '').strip()
            if not requested or requested in used:
                number = 1
                while _('BOQ %s') % number in used:
                    number += 1
                requested = _('BOQ %s') % number
            vals['reference'] = requested
            used.add(requested)
            vals.setdefault('name', requested or _('BOQ Package'))
        return super().create(vals_list)

    @api.constrains('tender_id', 'company_id')
    def _check_package_tender_company(self):
        for package in self:
            if package.company_id != package.tender_id.company_id:
                raise UserError(_('A BOQ package must belong to the same company as its tender.'))

    def action_duplicate_package(self):
        self.ensure_one()
        if not self.active or self.state == 'cancelled':
            raise UserError(_('Only an active BOQ package can be duplicated.'))
        duplicate = self.create({
            'tender_id': self.tender_id.id,
            'name': _('%s (Copy)') % self.name,
            'description': self.description,
            'template_type': self.template_type,
            'state': 'draft',
            'sequence': self.sequence + 1,
        })
        source_order = self.current_order_id
        target_order = False
        if source_order:
            target_order = self.env['sale.order'].create({
                'partner_id': self.tender_id.partner_id.id,
                'x_tender_id': self.tender_id.id,
                'x_tender_boq_package_id': duplicate.id,
                'x_is_tender_quotation': True,
                'x_native_template_type': source_order.x_native_template_type,
                'origin': _('Copied from %s') % source_order.display_name,
                'x_tender_margin_percent': source_order.x_tender_margin_percent,
            })
            for source_line in source_order.order_line:
                copied_line = source_line.with_context(skip_native_template_costs=True).copy({'order_id': target_order.id, 'x_boq_import_file_id': False})
                copied_costs = copied_line.x_costline_ids
                if copied_costs:
                    copied_costs.write({
                        'sale_order_line_id': copied_line.id,
                        'tender_id': self.tender_id.id,
                        'package_id': duplicate.id,
                        'bom_id': False,
                        'earlier_tender_costline_id': False,
                        'revision': 1,
                    })
                elif source_line.x_costline_ids:
                    for costline in source_line.x_costline_ids:
                        costline.copy({
                            'sale_order_line_id': copied_line.id,
                            'package_id': duplicate.id,
                            'tender_id': self.tender_id.id,
                            'bom_id': False,
                            'earlier_tender_costline_id': False,
                            'revision': 1,
                        })
        source_summaries = self.summary_ids
        if target_order:
            def bill_key(value):
                text = str(value or '').strip()
                return str(int(text)) if text.isdigit() else text.casefold()

            boq_bills = {
                bill_key(line.x_bill_no or line.x_item_ref.split('.')[0])
                for line in target_order.order_line.filtered(lambda line: not line.display_type)
                if line.x_bill_no or line.x_item_ref
            }
        else:
            boq_bills = set()
        for summary in source_summaries:
            existing = duplicate.summary_ids.filtered(lambda row: bill_key(row.bill_no) == bill_key(summary.bill_no)) if target_order else self.env['tender.bill.summary']
            if not existing:
                summary.copy({'tender_id': self.tender_id.id, 'package_id': duplicate.id})
                continue
            values = {
                'bill_category': summary.bill_category,
                'description': summary.description,
                'quantity': summary.quantity,
                'unit': summary.unit,
                'executed_amount_foreign': summary.executed_amount_foreign,
                'executed_amount_etb': summary.executed_amount_etb,
            }
            if bill_key(summary.bill_no) not in boq_bills:
                values.update({
                    'amount': summary.amount,
                    'amount_etb': summary.amount_etb,
                    'cost_build_up_amount': summary.cost_build_up_amount,
                    'cost_build_up_amount_etb': summary.cost_build_up_amount_etb,
                })
            existing.write(values)
        self.tender_id._sync_bill_summaries()
        self.tender_id.x_selected_boq_package_id = duplicate
        return {'type': 'ir.actions.client', 'tag': 'reload'}

    def write(self, vals):
        is_manager = self.env.is_superuser() or self.env.user._is_admin() or self.env.user.has_group('acme_tender_management.group_tender_manager')
        protected = {'active', 'state', 'tender_id', 'reference'}
        if protected.intersection(vals) and not is_manager:
            raise UserError(_('Only a Tender Manager can change package ownership, status, or archive state.'))
        if 'template_type' in vals and any(
            package.template_type != vals['template_type'] and package.current_order_id
            and (package.current_order_id.x_native_template_type or package.current_order_id.order_line)
            for package in self
        ):
            raise UserError(_('Create a new template revision before changing the template.'))
        if not is_manager and any(
            package.tender_id.stage_id.x_tender_stage_code in ('submitted', 'under_evaluation', 'won_lost', 'lost')
            for package in self
        ):
            raise UserError(_('Tender packages are locked after submission.'))
        if {'active', 'state'}.intersection(vals) and vals.get('active') is False:
            if any(package.order_ids.filtered(lambda order: order.state not in ('cancel', 'draft')) for package in self):
                raise UserError(_('A package with a confirmed quotation cannot be archived.'))
        tenders = self.mapped('tender_id')
        result = super().write(vals)
        if {'active', 'state'}.intersection(vals):
            tenders._sync_bill_summaries()
        return result

    def unlink(self):
        is_manager = self.env.is_superuser() or self.env.user._is_admin() or self.env.user.has_group('acme_tender_management.group_tender_manager')
        if not is_manager:
            raise UserError(_('Only a Tender Manager can delete BOQ packages.'))
        if any(package.order_ids.filtered(lambda order: order.state != 'cancel') for package in self):
            raise UserError(_('A package with quotation history cannot be deleted. Archive it instead.'))
        if any(package.boq_line_ids or package.bom_ids or package.costline_ids or package.summary_ids for package in self):
            raise UserError(_('A package containing BOQ, cost build-up, or summary data cannot be deleted. Archive it instead.'))
        return super().unlink()

    def action_open_quotation(self):
        self.ensure_one()
        if not self.current_order_id:
            order = self.env['sale.order'].create({
                'partner_id': self.tender_id.partner_id.id,
                'x_tender_id': self.tender_id.id,
                'x_tender_boq_package_id': self.id,
                'x_is_tender_quotation': True,
                'origin': self.tender_id.x_tender_code or self.tender_id.name,
            })
        else:
            order = self.current_order_id
        return {'type': 'ir.actions.act_window', 'res_model': 'sale.order', 'view_mode': 'form', 'res_id': order.id}

    def action_archive_package(self):
        for package in self:
            if package.order_ids.filtered(lambda order: order.state not in ('cancel', 'draft')):
                raise UserError(_('A package with a confirmed quotation cannot be archived.'))
            package.write({'active': False, 'state': 'cancelled'})
