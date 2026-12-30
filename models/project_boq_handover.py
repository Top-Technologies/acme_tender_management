# -*- coding: utf-8 -*-
from odoo import api, fields, models, _
from odoo.exceptions import AccessError, ValidationError, UserError


class ProjectBondTenderLink(models.Model):
    _inherit = 'project.performance.bond.request'

    tender_id = fields.Many2one('crm.lead', string='Source Tender', index=True,
                                 copy=False, ondelete='restrict', check_company=True)

    @api.constrains('tender_id', 'company_id', 'contract_reference', 'project_id')
    def _check_tender_bond_reference(self):
        for request in self.filtered('tender_id'):
            tender = request.tender_id
            if (not tender.x_is_tender or tender.company_id != request.company_id
                    or request.contract_reference != tender.x_tender_code
                    or (request.project_id and request.project_id.x_tender_id != tender)):
                raise ValidationError(_('The bond must reference the same tender, company and project.'))

    def write(self, vals):
        if 'tender_id' in vals and any(rec.state != 'draft' for rec in self):
            raise UserError(_('The source tender cannot be changed after submission.'))
        return super().write(vals)

    def action_link_tender_project(self):
        for request in self:
            project = request.tender_id.x_project_id
            if not project or request.state != 'authorized' or request.project_id:
                raise UserError(_('An authorized tender bond and its awarded project are required.'))
            # The project module checks the authorizer, company, currency and reference.
            request.write({'project_id': project.id})
        return True


class ProjectProjectTenderLink(models.Model):
    _inherit = 'project.project'

    x_tender_id = fields.Many2one('crm.lead', string='Awarded Tender', index=True, copy=False, ondelete='set null')
    _tender_project_unique = models.Constraint(
        'unique(x_tender_id)', 'A tender can be handed over to only one project.'
    )


class ProjectBoqSummaryTenderPackage(models.Model):
    _inherit = 'project.boq.summary'

    tender_boq_package_id = fields.Many2one('tender.boq.package', string='Tender BOQ Package', index=True, ondelete='set null', copy=False)
    _package_bill_unique = models.Constraint(
        'unique(project_id, tender_boq_package_id, code)',
        'Bill numbers must be unique within a project BOQ package.',
    )


class ProjectTenderBoqTenderPackage(models.Model):
    _inherit = 'project.tender.boq'

    tender_boq_package_id = fields.Many2one('tender.boq.package', string='Tender BOQ Package', index=True, ondelete='set null', copy=False)
    is_section = fields.Boolean(string='Section Heading', default=False, copy=False)
    source_tender_line_id = fields.Many2one('sale.order.line', string='Source Tender BOQ Line',
                                            index=True, copy=False, ondelete='restrict')
    source_tender_order_id = fields.Many2one('sale.order', related='source_tender_line_id.order_id',
                                            store=True, index=True)
    tender_exchange_date = fields.Date(string='Approved Exchange Date', copy=False)
    tender_etb_rate = fields.Float(string='Approved ETB Rate', digits=(20, 12), copy=False)
    _source_line_unique = models.Constraint(
        'unique(project_id, source_tender_line_id)', 'A tender BOQ line can only be transferred once per project.')
    _package_item_unique = models.Constraint(
        'unique(project_id, tender_boq_package_id, item_no)',
        'Item references must be unique within a project BOQ package.',
    )

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if not vals.get('source_tender_line_id'):
                continue
            line = self.env['sale.order.line'].browse(vals['source_tender_line_id']).exists()
            project = self.env['project.project'].browse(vals.get('project_id')).exists()
            tender = project.x_tender_id
            if (not line or not tender or not tender.x_tender_approval_is_valid
                    or line.order_id not in tender._current_tender_quotation_orders()
                    or project.company_id != tender.company_id):
                raise AccessError(_('Only current approved tender lines can be transferred.'))
            etb = self.env['res.currency'].with_context(active_test=False).search([('name', '=', 'ETB')], limit=1)
            if not etb:
                raise UserError(_('Configure ETB before transferring tender rates.'))
            snapshot = (tender.x_tender_exchange_snapshot or {}).get(str(line.order_id.id), {})
            date = fields.Date.to_date(snapshot.get('date') or line.order_id.date_order) or fields.Date.context_today(self)
            currency = line.currency_id or line.order_id.currency_id
            rate = snapshot.get('rate') if snapshot and currency == line.order_id.currency_id else None
            if rate is None:
                rate = currency._convert(1, etb, tender.company_id, date, round=False)
            vals.update({
                'unit_rate_etb': 0.0 if line.display_type == 'line_section' else
                    line.price_unit * (1 - line.discount / 100) * rate,
                'tender_exchange_date': date, 'tender_etb_rate': rate,
                'currency_foreign_id': currency.id, 'currency_etb_id': etb.id,
            })
        approved_rates = [(vals.get('unit_rate_etb'), vals.get('tender_exchange_date'))
                          for vals in vals_list]
        records = super().create(vals_list)
        # Project's generic tender import recalculates using the live rate.
        # Restore the approved snapshot on newly transferred, locked lines.
        for record, vals, (rate, date) in zip(records, vals_list, approved_rates):
            if (vals.get('source_tender_line_id') and record.contract_rate_locked
                    and 'unit_rate_etb' in vals and vals.get('tender_exchange_date')):
                record._apply_approved_contract_change({
                    'unit_rate_etb': rate,
                    'contract_exchange_date': date,
                })
        return records


class ProjectTenderBomLineSource(models.Model):
    _inherit = 'project.boq.bom.line'

    source_tender_costline_id = fields.Many2one('tender.costline', string='Source Tender Cost Line',
                                              index=True, copy=False, ondelete='restrict')
    _source_cost_unique = models.Constraint(
        'unique(bom_id, source_tender_costline_id)', 'A tender cost component can only be transferred once per BOM.')
