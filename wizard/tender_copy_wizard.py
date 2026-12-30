# -*- coding: utf-8 -*-
from odoo import models, fields, api, _
from odoo.exceptions import UserError

class TenderCopyWizard(models.TransientModel):
    _name = 'tender.copy.wizard'
    _description = 'Start Tender from Earlier Tender'

    target_tender_id = fields.Many2one(
        'crm.lead',
        string="Target Tender",
        required=True
    )
    source_tender_id = fields.Many2one(
        'crm.lead',
        string="Source Earlier Tender",
        required=True,
        domain="[('x_is_tender', '=', True), ('id', '!=', target_tender_id)]"
    )
    copy_assessments = fields.Boolean(string="Copy Requirement Assessment Lines", default=True)
    copy_checklist = fields.Boolean(string="Copy Submission Checklist Lines", default=True)
    copy_boq = fields.Boolean(string="Copy BOQ and Cost Build-up Lines", default=True)

    @api.model
    def default_get(self, fields_list):
        res = super().default_get(fields_list)
        active_id = self.env.context.get('active_id')
        if active_id and 'target_tender_id' in fields_list:
            res['target_tender_id'] = active_id
        return res

    def _copy_package_summaries(self, source_rows, target_tender, target_package, target_order=False):
        def bill_key(value):
            text = str(value or '').strip()
            return str(int(text)) if text.isdigit() else text.casefold()

        boq_bills = set()
        if target_order:
            for line in target_order.order_line.filtered(lambda row: not row.display_type):
                bill = line.x_bill_no or (line.x_item_ref.split('.')[0] if line.x_item_ref else '')
                if bill:
                    boq_bills.add(bill_key(bill))
        for source_row in source_rows:
            existing = target_package.summary_ids.filtered(lambda row: bill_key(row.bill_no) == bill_key(source_row.bill_no))
            if not existing:
                source_row.copy({'tender_id': target_tender.id, 'package_id': target_package.id})
                continue
            values = {
                'bill_category': source_row.bill_category,
                'description': source_row.description,
                'quantity': source_row.quantity,
                'unit': source_row.unit,
                'executed_amount_foreign': source_row.executed_amount_foreign,
                'executed_amount_etb': source_row.executed_amount_etb,
            }
            if bill_key(source_row.bill_no) not in boq_bills:
                values.update({
                    'amount': source_row.amount,
                    'amount_etb': source_row.amount_etb,
                    'cost_build_up_amount': source_row.cost_build_up_amount,
                    'cost_build_up_amount_etb': source_row.cost_build_up_amount_etb,
                })
            existing.write(values)

    def action_copy_tender_data(self):
        self.ensure_one()
        source = self.source_tender_id
        target = self.target_tender_id

        copied_items = []

        # 1. Copy Requirement Assessments
        if self.copy_assessments and source.x_assessment_ids:
            for line in source.x_assessment_ids:
                line.copy({
                    'tender_id': target.id,
                    'status': 'draft',
                })
            copied_items.append(f"{len(source.x_assessment_ids)} Requirement Assessment lines")

        # 2. Copy Submission Checklist
        if self.copy_checklist and source.x_checklist_ids:
            for line in source.x_checklist_ids:
                line.copy({
                    'tender_id': target.id,
                    'preparation_status': 'not_started',
                    'review_status': 'pending',
                    'attachment_id': False,
                    'due_date': target.x_submission_deadline.date() if target.x_submission_deadline else False,
                })
            copied_items.append(f"{len(source.x_checklist_ids)} Submission Checklist lines")

        # 3. Copy BOQ and Cost Build-up Lines
        if self.copy_boq:
            source_packages = source.x_boq_package_ids.filtered(lambda package: package.active and package.state != 'cancelled').sorted(key=lambda package: (package.sequence, package.id))
            if source_packages:
                count_lines = 0
                for index, source_package in enumerate(source_packages, start=1):
                    source_order = source_package.current_order_id
                    target_package = self.env['tender.boq.package'].create({
                        'tender_id': target.id,
                        'name': source_package.name,
                        'reference': f'BOQ {index}',
                        'description': source_package.description,
                    })
                    target_order = self.env['sale.order'].create({
                        'partner_id': target.partner_id.id,
                        'x_tender_id': target.id,
                        'x_tender_boq_package_id': target_package.id,
                        'x_is_tender_quotation': True,
                        'origin': f"Cloned from {source.x_tender_code or source.name}",
                        'x_tender_margin_percent': source_order.x_tender_margin_percent if source_order else 15.0,
                    })
                    for s_line in source_order.order_line if source_order else self.env['sale.order.line']:
                        t_line = s_line.copy({'order_id': target_order.id, 'x_boq_import_file_id': False})
                        if t_line.x_costline_ids:
                            t_line.x_costline_ids.write({
                                'sale_order_line_id': t_line.id,
                                'tender_id': target.id,
                                'package_id': target_package.id,
                                'bom_id': False,
                                'earlier_tender_costline_id': False,
                                'revision': 1,
                            })
                            count_lines += len(t_line.x_costline_ids)
                        elif s_line.x_costline_ids:
                            for cl in s_line.x_costline_ids:
                                cl.copy({'sale_order_line_id': t_line.id, 'tender_id': target.id, 'package_id': target_package.id, 'bom_id': False, 'earlier_tender_costline_id': False, 'revision': 1})
                                count_lines += 1
                    self._copy_package_summaries(source_package.summary_ids, target, target_package, target_order)
                copied_items.append(f"{len(source_packages)} BOQ package(s) with {count_lines} cost build-up component lines")
            else:
                source_order = source._get_boq_order_for_summary()
                if source_order:
                    target_package = self.env['tender.boq.package'].create({
                        'tender_id': target.id, 'name': source_order.display_name, 'reference': 'BOQ 1',
                        'description': _('Copied from %s') % (source.x_tender_code or source.name),
                    })
                    target_order = self.env['sale.order'].create({
                        'partner_id': target.partner_id.id, 'x_tender_id': target.id,
                        'x_tender_boq_package_id': target_package.id,
                        'x_is_tender_quotation': True,
                        'origin': f"Cloned from {source.x_tender_code or source.name}",
                        'x_tender_margin_percent': source_order.x_tender_margin_percent,
                    })
                    count_lines = 0
                    for s_line in source_order.order_line:
                        t_line = s_line.copy({'order_id': target_order.id, 'x_boq_import_file_id': False})
                        if t_line.x_costline_ids:
                            t_line.x_costline_ids.write({
                                'sale_order_line_id': t_line.id,
                                'tender_id': target.id,
                                'package_id': target_package.id,
                                'bom_id': False,
                                'earlier_tender_costline_id': False,
                                'revision': 1,
                            })
                            count_lines += len(t_line.x_costline_ids)
                        elif s_line.x_costline_ids:
                            for cl in s_line.x_costline_ids:
                                cl.copy({'sale_order_line_id': t_line.id, 'tender_id': target.id, 'package_id': target_package.id, 'bom_id': False, 'earlier_tender_costline_id': False, 'revision': 1})
                                count_lines += 1
                    self._copy_package_summaries(
                        source.x_bill_summary_ids.filtered(lambda row: not row.package_id),
                        target, target_package, target_order,
                    )
                    copied_items.append(f"1 BOQ package with {count_lines} cost build-up component lines")

        target.message_post(
            body=_(
                "Started from earlier tender %s (%s). Copied: %s.",
                source.x_tender_code,
                source.name,
                ", ".join(copied_items) if copied_items else "Nothing selected"
            )
        )
        return {'type': 'ir.actions.act_window_close'}

