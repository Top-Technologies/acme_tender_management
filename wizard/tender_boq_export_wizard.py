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
        workbook = Workbook()
        boq_sheet = workbook.active
        boq_sheet.title = "BOQ"
        order = tender._get_boq_order_for_summary()
        boq_lines = order.order_line.filtered(lambda line: not line.display_type) if order else self.env['sale.order.line']
        boq_sheet.append([
            "Bill No.", "Item Reference", "Description", "Quantity", "Unit",
            "Unit Rate (Foreign)", "Total Amount (Foreign)",
            "Unit Rate (ETB)", "Total Amount (ETB)",
        ])
        for line in boq_lines.sorted(key=lambda row: (row.sequence, row.id)):
            boq_sheet.append([
                line.x_bill_no or "", line.x_item_ref or "", line.name or "",
                line.product_uom_qty or 0.0, line.product_uom_id.name or "",
                line.x_boq_unit_rate or 0.0, line.x_boq_amount or 0.0,
                line.x_boq_unit_rate_etb or 0.0, line.x_boq_amount_etb or 0.0,
            ])
        self._format_sheet(boq_sheet, [14, 18, 55, 14, 14, 20, 24, 18, 22])

        bom_sheet = workbook.create_sheet("BOM")
        bom_sheet.append(["Item", "Item Description", "Unit", "Qty", "Unit Rate (ETB)",
                          "Total Amount (ETB)"])
        bom_lines = tender.x_costline_ids.sorted(key=lambda row: (row.bill_no or "", row.item or "", row.id))
        for bom in bom_lines:
            bom_sheet.append([bom.item or "",
                              bom.item_description or "", bom.bom_unit or "",
                              bom.bom_quantity or 0.0, bom.unit_rate_etb or 0.0,
                              bom.amount_etb or 0.0])
        self._format_sheet(bom_sheet, [12, 60, 14, 12, 18, 20])

        summary = workbook.create_sheet("Summary Bills")
        tender._sync_bill_summaries()
        summary.append([
            "Bill No.", "Description", "Quantity", "Unit",
            "Total Amount (Foreign)", "Total Amount (ETB)",
        ])
        summaries = tender.x_bill_summary_ids.sorted(
            key=lambda row: (int(row.bill_no) if str(row.bill_no).strip().isdigit() else 999999, str(row.bill_no), row.id)
        )
        for row in summaries:
            summary.append([
                row.bill_no or "", row.description or "", row.quantity or 0.0,
                row.unit or "", row.amount or 0.0, row.amount_etb or 0.0,
            ])
        summary.append(["", "Grand Total", "", "", tender.x_boq_amount_untaxed or 0.0,
                        tender.x_boq_grand_total_etb or 0.0])
        summary.append(["", "%s%% VAT" % (tender.x_boq_vat_rate or 0.0), "", "",
                        tender.x_boq_amount_vat or 0.0, tender.x_boq_vat_amount_etb or 0.0])
        summary.append(["", "Total With VAT", "", "", tender.x_boq_amount_total or 0.0,
                        tender.x_boq_total_with_vat_etb or 0.0])
        self._format_sheet(summary, [14, 60, 14, 14, 24, 22])

        output = io.BytesIO()
        workbook.save(output)
        filename = "%s_BOQ_BOM_Summary_Bills.xlsx" % (tender.x_tender_code or "Tender")
        self.write({"file_data": base64.b64encode(output.getvalue()).decode("ascii"), "filename": filename})
        return {"type": "ir.actions.act_url",
                "url": "/web/content/?model=%s&id=%s&field=file_data&filename_field=filename&download=true&mimetype=application/vnd.openxmlformats-officedocument.spreadsheetml.sheet" % (self._name, self.id),
                "target": "self"}
