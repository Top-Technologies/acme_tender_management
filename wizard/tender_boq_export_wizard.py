# -*- coding: utf-8 -*-
import base64
import io

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter
from odoo import fields, models, _
from odoo.exceptions import UserError


class TenderBoqExportWizard(models.TransientModel):
    _name = "tender.boq.export.wizard"
    _description = "Export Tender BOQ, BOM and Summary Bills"

    tender_id = fields.Many2one("crm.lead", required=True, readonly=True)
    package_id = fields.Many2one('tender.boq.package', readonly=True)
    consolidated = fields.Boolean(default=False, readonly=True)
    export_type = fields.Selection([('internal', 'Internal Export'), ('customer', 'Customer Export')], default='internal', required=True)
    file_data = fields.Binary(readonly=True)
    filename = fields.Char(readonly=True)

    @staticmethod
    def _format_sheet(sheet, widths):
        sheet.freeze_panes = "A2"
        sheet.auto_filter.ref = sheet.dimensions
        for cell in sheet[1]:
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = PatternFill("solid", fgColor="1F4E78")
        for index, width in enumerate(widths, start=1):
            sheet.column_dimensions[get_column_letter(index)].width = width

    def action_export(self):
        self.ensure_one()
        tender = self.tender_id
        if not tender.x_is_tender:
            raise UserError(_("BOQ Excel export is available only for tenders."))
        if self.consolidated:
            return self._export_consolidated(tender)
        workbook = Workbook()
        boq_sheet = workbook.active
        boq_sheet.title = "BOQ"
        package = self.package_id
        if package.tender_id != tender:
            raise UserError(_('Select a BOQ package belonging to this tender.'))
        order = package.current_order_id
        boq_lines = order.order_line.filtered(lambda line: not line.display_type or line.display_type == 'line_section') if order else self.env['sale.order.line']
        boq_sheet.append([
            "Bill No.", "Item Reference", "Description", "Quantity", "Unit",
            "Unit Rate (Foreign)", "Total Amount (Foreign)",
            "Unit Rate (ETB)", "Total Amount (ETB)",
        ])
        for line in boq_lines.sorted(key=lambda row: (row.sequence, row.id)):
            if line.display_type == 'line_section':
                boq_sheet.append([line.x_bill_no or '', line.x_item_ref or '', line.name or '', '', '', '', '', '', ''])
                continue
            boq_sheet.append([
                line.x_bill_no or "", line.x_item_ref or "", line.name or "",
                line.product_uom_qty or 0.0, line.product_uom_id.name or "",
                line.price_unit or 0.0, line.x_boq_amount or 0.0,
                line.x_boq_unit_rate_etb or 0.0, line.x_boq_amount_etb or 0.0,
            ])
        self._format_sheet(boq_sheet, [14, 18, 55, 14, 14, 20, 24, 18, 22])

        if order and order.x_native_template_type:
            template = order.x_native_template_type
            offer = workbook.create_sheet("Option %s Offer" % template[-1])
            hierarchy = {
                'option1': ['Bill', 'Work Section'],
                'option2': ['Equipment Bill', 'Work Section'],
                'option3': ['Lot', 'Site', 'Work Section'],
                'option4': ['Bill', 'Work Section'],
            }[template]
            offer.append(hierarchy + ['Item Reference', 'Description', 'Quantity', 'Unit',
                                       'Selling Unit Rate', 'Selling Amount', 'Currency', 'Amount (ETB)'])
            for line in boq_lines.filtered(lambda row: not row.display_type).sorted(key=lambda row: (row.sequence, row.id)):
                values = {
                    'Bill': line.x_bill_no or '', 'Equipment Bill': line.x_bill_no or '',
                    'Lot': line.x_native_lot or '', 'Site': line.x_native_site or '',
                    'Work Section': line.x_native_work_section or '',
                }
                offer.append([values[key] for key in hierarchy] + [
                    line.x_item_ref or '', line.name or '', line.product_uom_qty or 0,
                    line.product_uom_id.name or '', line.price_unit or 0, line.x_boq_amount or 0,
                    line.currency_id.name or '', line.x_boq_amount_etb or 0,
                ])
            self._format_sheet(offer, [20] * len(hierarchy) + [18, 55, 14, 14, 20, 22, 14, 22])

        if self.export_type == 'internal':
            bom_sheet = workbook.create_sheet("BOM")
            bom_sheet.append(["Item", "Item Description", "Unit", "Qty", "Cost Currency",
                              "Unit Rate", "Total Amount", "Unit Rate (ETB)", "Total Amount (ETB)", "Quantity Basis", "Total Quantity"])
            bom_lines = package._current_costlines().sorted(key=lambda row: (row.bill_no or "", row.item or "", row.id))
            for bom in bom_lines:
                bom_sheet.append([bom.item or "",
                                  bom.item_description or "", bom.bom_unit or "",
                                  bom.bom_quantity or 0.0, bom.currency_id.name or "",
                                  bom.unit_rate or 0.0, bom.amount or 0.0, bom.unit_rate_etb or 0.0,
                                  bom.amount_etb or 0.0, bom.quantity_basis, bom.effective_quantity])
            self._format_sheet(bom_sheet, [12, 60, 14, 12, 16, 18, 20, 18, 20])

        summary = workbook.create_sheet("Summary Bills")
        tender._sync_bill_summaries()
        summary.append(
            ["Bill No.", "Description", "Quantity", "Unit", "Customer Selling Amount", "Customer Selling Amount (ETB)"]
            if self.export_type == 'customer' else
            ["Bill No.", "Description", "Quantity", "Unit", "Customer Selling Amount", "Cost Build-up", "Cost Build-up (ETB)", "Customer Selling Amount (ETB)"]
        )
        summaries = package.summary_ids.sorted(
            key=lambda row: (int(row.bill_no) if str(row.bill_no).strip().isdigit() else 999999, str(row.bill_no), row.id)
        )
        for row in summaries:
            summary.append([
                row.bill_no or "", row.description or "", row.quantity or 0.0,
                row.unit or "", row.calculated_amount or 0.0,
                *([] if self.export_type == 'customer' else [row.cost_build_up_amount or 0.0, row.cost_build_up_amount_etb or 0.0]),
                row.calculated_amount_etb or 0.0,
            ])
        package_untaxed = sum(summaries.mapped('calculated_amount'))
        package_etb = sum(summaries.mapped('calculated_amount_etb'))
        package_vat = package_untaxed * (tender.x_boq_vat_rate or 0.0) / 100.0
        package_vat_etb = package_etb * (tender.x_boq_vat_rate or 0.0) / 100.0
        footer = lambda label, foreign, etb: (["", label, "", "", foreign, etb] if self.export_type == 'customer' else ["", label, "", "", foreign, "", "", etb])
        summary.append(footer("Package Total", package_untaxed, package_etb))
        summary.append(footer("%s%% VAT" % (tender.x_boq_vat_rate or 0.0), package_vat, package_vat_etb))
        summary.append(footer("Total With VAT", package_untaxed + package_vat, package_etb + package_vat_etb))
        self._format_sheet(summary, [14, 60, 14, 14, 24, 24, 22, 22] if self.export_type == "internal" else [14, 60, 14, 14, 24, 22])

        output = io.BytesIO()
        workbook.save(output)
        filename = "%s_%s_%s.xlsx" % (tender.x_tender_code or "Tender", package.reference or 'BOQ', "Internal" if self.export_type == "internal" else "Customer")
        self.write({"file_data": base64.b64encode(output.getvalue()).decode("ascii"), "filename": filename})
        return {"type": "ir.actions.act_url",
                "url": "/web/content/?model=%s&id=%s&field=file_data&filename_field=filename&download=true&mimetype=application/vnd.openxmlformats-officedocument.spreadsheetml.sheet" % (self._name, self.id),
                "target": "self"}

    def _export_consolidated(self, tender):
        tender._sync_bill_summaries()
        packages = tender.x_boq_package_ids.filtered(lambda package: package.active and package.state != 'cancelled').sorted(key=lambda package: (package.sequence, package.id))
        if not packages:
            raise UserError(_('This tender has no active BOQ packages to export.'))
        workbook = Workbook()
        index = workbook.active
        index.title = 'BOQ Package Index'
        index.append(['BOQ Package', 'Description', 'Items', 'Summary Total (ETB)', 'Status'])
        for package in packages:
            index.append([package.reference or package.name, package.description or '', package.item_count, package.total_etb, package.state])
            order = package.current_order_id
            boq = workbook.create_sheet(self._sheet_name('%s BOQ' % (package.reference or package.name)))
            boq.append(['Bill No.', 'Item Reference', 'Description', 'Quantity', 'Unit', 'Unit Rate (Foreign)', 'Total (Foreign)', 'Unit Rate (ETB)', 'Total (ETB)'])
            if order:
                for line in order.order_line.filtered(lambda row: not row.display_type or row.display_type == 'line_section').sorted(key=lambda row: (row.sequence, row.id)):
                    if line.display_type == 'line_section':
                        boq.append([line.x_bill_no or '', line.x_item_ref or '', line.name or '', '', '', '', '', '', ''])
                        continue
                    boq.append([line.x_bill_no or '', line.x_item_ref or '', line.name or '', line.product_uom_qty or 0.0, line.product_uom_id.name or '', line.price_unit or 0.0, line.x_boq_amount or 0.0, line.x_boq_unit_rate_etb or 0.0, line.x_boq_amount_etb or 0.0])
            self._format_sheet(boq, [14, 18, 55, 14, 14, 20, 24, 18, 22])

            if self.export_type == 'internal':
                bom = workbook.create_sheet(self._sheet_name('%s BOM' % (package.reference or package.name)))
                bom.append(['Item', 'Item Description', 'Component', 'Cost Type', 'Quantity', 'Unit', 'Cost Currency', 'Unit Rate', 'Total Amount', 'Total Amount (ETB)', 'Quantity Basis', 'Total Quantity'])
                for line in package._current_costlines().sorted(key=lambda row: (row.bill_no or '', row.item or '', row.id)):
                    bom.append([line.item or '', line.item_description or '', line.description or '', line.component_type or '', line.bom_quantity or 0.0, line.bom_unit or '', line.currency_id.name or '', line.unit_rate or 0.0, line.amount or 0.0, line.amount_etb or 0.0, line.quantity_basis, line.effective_quantity])
                self._format_sheet(bom, [14, 45, 40, 22, 14, 14, 16, 18, 20, 22])

            summary = workbook.create_sheet(self._sheet_name('%s Summary' % (package.reference or package.name)))
            summary.append(['Bill No.', 'Description', 'Quantity', 'Unit', 'Customer Selling Amount', 'Customer Selling Amount (ETB)'] if self.export_type == 'customer' else ['Bill No.', 'Description', 'Quantity', 'Unit', 'Customer Selling Amount', 'Cost Build-up', 'Cost Build-up (ETB)', 'Customer Selling Amount (ETB)'])
            rows = package.summary_ids.sorted(key=lambda row: (str(row.bill_no), row.id))
            for row in rows:
                summary.append([row.bill_no or '', row.description or '', row.quantity or 0.0, row.unit or '', row.calculated_amount or 0.0] + ([] if self.export_type == 'customer' else [row.cost_build_up_amount or 0.0, row.cost_build_up_amount_etb or 0.0]) + [row.calculated_amount_etb or 0.0])
            self._format_sheet(summary, [14, 60, 14, 14, 24, 24, 22, 22] if self.export_type == 'internal' else [14, 60, 14, 14, 24, 22])

        final = workbook.create_sheet('Final Summary')
        final.append(['BOQ Package', 'Description', 'Total (Tender Currency)', 'Total Amount (ETB)'])
        for package in packages:
            final.append([package.reference or package.name, package.description or package.name, package.total_reporting, package.total_etb])
        final.append(['', 'Grand Total', tender.x_boq_amount_untaxed, tender.x_boq_grand_total_etb])
        final.append(['', 'VAT', tender.x_boq_amount_vat, tender.x_boq_vat_amount_etb])
        final.append(['', 'Total With VAT', tender.x_boq_amount_total, tender.x_boq_total_with_vat_etb])
        self._format_sheet(final, [24, 55, 30, 24])
        output = io.BytesIO()
        workbook.save(output)
        filename = '%s_%s_BOQ_Summary.xlsx' % (tender.x_tender_code or 'Tender', 'Internal' if self.export_type == 'internal' else 'Customer')
        self.write({'file_data': base64.b64encode(output.getvalue()).decode('ascii'), 'filename': filename})
        return {'type': 'ir.actions.act_url', 'url': '/web/content/?model=%s&id=%s&field=file_data&filename_field=filename&download=true&mimetype=application/vnd.openxmlformats-officedocument.spreadsheetml.sheet' % (self._name, self.id), 'target': 'self'}

    @staticmethod
    def _sheet_name(label):
        import re
        cleaned = re.sub(r'[\\/*?:\[\]]', ' ', label).strip() or 'BOQ'
        return cleaned[:31]
