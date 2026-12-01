# -*- coding: utf-8 -*-
import re
from odoo import api, fields, models


def _bill_no_from_ref(item_ref):
    match = re.match(r"^\s*(\d+)(?:\.|$)", str(item_ref or ""))
    return str(int(match.group(1))) if match else False


def _normalize_bill_no(value):
    text = str(value or "").strip()
    return str(int(text)) if text.isdigit() else text


class TenderBillSummary(models.Model):
    _name = "tender.bill.summary"
    _description = "Tender BOQ Bill Summary"
    _order = "bill_no asc, id asc"

    tender_id = fields.Many2one("crm.lead", string="Tender", required=True, ondelete="cascade", index=True)
    bill_no = fields.Char(string="Bill No.", required=True, index=True)
    bill_category = fields.Char(string="Tender Bill Category", required=True)
    description = fields.Char(string="Description")
    quantity = fields.Float(string="Quantity")
    unit = fields.Char(string="Unit")
    boq_amount = fields.Monetary(
        string="BOQ Amount", currency_field="currency_id"
    )
    cost_build_up_amount = fields.Monetary(
        string="Cost Build-up", currency_field="currency_id"
    )
    amount = fields.Monetary(
        string="Total Amount (Foreign)", currency_field="currency_id",
        help="Sum of the BOM amounts for this bill in the tender currency."
    )
    currency_etb_id = fields.Many2one("res.currency", string="ETB Currency", compute="_compute_currency_etb")
    amount_etb = fields.Monetary(string="Total Amount (ETB)", currency_field="currency_etb_id")
    executed_amount_foreign = fields.Monetary(
        string="Executed Amount (Foreign)", currency_field="currency_id"
    )
    executed_amount_etb = fields.Monetary(
        string="Executed Amount (ETB)", currency_field="currency_etb_id"
    )
    currency_id = fields.Many2one("res.currency", related="tender_id.currency_id", store=True, readonly=True)

    _tender_bill_unique = models.Constraint(
        "UNIQUE(tender_id, bill_no)", "Each bill number must be unique per tender."
    )

    def init(self):
        # Keep the existing bill description visible under its replacement
        # field name after upgrading the summary form.
        self.env.cr.execute("""
            UPDATE tender_bill_summary
               SET description = bill_category
             WHERE (description IS NULL OR description = '')
               AND bill_category IS NOT NULL AND bill_category != ''
        """)

    def _compute_currency_etb(self):
        etb = self.env["res.currency"].with_context(active_test=False).search([("name", "=", "ETB")], limit=1)
        for row in self:
            row.currency_etb_id = etb or row.currency_id


class CrmLeadBillSummary(models.Model):
    _inherit = "crm.lead"

    x_bill_summary_ids = fields.One2many("tender.bill.summary", "tender_id", string="Summary of Bills")
    x_boq_vat_rate = fields.Float(string="VAT (%)", default=15.0)
    x_boq_amount_untaxed = fields.Monetary(
        string="Amount Untaxed", currency_field="currency_id", compute="_compute_boq_summary_totals"
    )
    x_boq_amount_vat = fields.Monetary(
        string="Amount VAT", currency_field="currency_id", compute="_compute_boq_summary_totals"
    )
    x_boq_amount_total = fields.Monetary(
        string="Amount Total", currency_field="currency_id", compute="_compute_boq_summary_totals"
    )
    x_boq_summary_currency_etb_id = fields.Many2one(
        "res.currency", string="Summary Currency (ETB)", compute="_compute_boq_summary_currency_etb"
    )
    x_boq_grand_total_etb = fields.Monetary(
        string="Grand Total (ETB)", currency_field="x_boq_summary_currency_etb_id",
        compute="_compute_boq_summary_totals_etb",
    )
    x_boq_vat_amount_etb = fields.Monetary(
        string="15% VAT (ETB)", currency_field="x_boq_summary_currency_etb_id",
        compute="_compute_boq_summary_totals_etb",
    )
    x_boq_total_with_vat_etb = fields.Monetary(
        string="Total With VAT (ETB)", currency_field="x_boq_summary_currency_etb_id",
        compute="_compute_boq_summary_totals_etb",
    )

    @api.depends("x_bill_summary_ids.amount", "x_bill_summary_ids.amount_etb", "x_boq_vat_rate")
    def _compute_boq_summary_totals(self):
        for tender in self:
            untaxed = sum(tender.x_bill_summary_ids.mapped("amount"))
            vat = untaxed * (tender.x_boq_vat_rate or 0.0) / 100.0
            tender.x_boq_amount_untaxed = untaxed
            tender.x_boq_amount_vat = vat
            tender.x_boq_amount_total = untaxed + vat

    @api.depends("x_bill_summary_ids.amount_etb", "x_boq_vat_rate")
    def _compute_boq_summary_totals_etb(self):
        for tender in self:
            grand_total = sum(tender.x_bill_summary_ids.mapped("amount_etb"))
            vat = grand_total * (tender.x_boq_vat_rate or 0.0) / 100.0
            tender.x_boq_grand_total_etb = grand_total
            tender.x_boq_vat_amount_etb = vat
            tender.x_boq_total_with_vat_etb = grand_total + vat

    @api.depends()
    def _compute_boq_summary_currency_etb(self):
        etb = self.env["res.currency"].with_context(active_test=False).search([("name", "=", "ETB")], limit=1)
        for tender in self:
            tender.x_boq_summary_currency_etb_id = etb or tender.currency_id

    def _get_boq_order_for_summary(self):
        self.ensure_one()

        # Primary source: every quotation explicitly linked to this tender.
        # Do NOT require x_is_tender_quotation here. Older/existing quotation
        # records can still contain the tender BOQ even if that flag was reset
        # during a quotation edit or module upgrade. The tender link is the
        # authoritative relationship for this tender's BOQ.
        orders = self.x_tender_order_ids.filtered(
            lambda order: order.state != "cancel"
        ).sorted(key=lambda order: (order.x_tender_revision, order.id))

        # Recovery source: if the quotation's tender link is missing but its
        # BOQ lines still point to this tender, recover that quotation instead
        # of showing an empty BOQ tab or creating a duplicate quotation.
        if not orders:
            line_orders = self.env['sale.order'].search([
                ('state', '!=', 'cancel'),
                ('order_line.x_tender_id', '=', self.id),
            ]).sorted(key=lambda order: (order.x_tender_revision, order.id))
            orders = line_orders

        if not orders:
            return self.env['sale.order']

        # Treat populated editable quotations as the current BOQ. Empty quotes
        # created alongside/imported after an existing BOQ must not hide the
        # actual lines from the BOQ tab, summary, or submission gate.
        editable = orders.filtered(lambda order: order.state in ("draft", "sent"))
        populated_editable = editable.filtered(
            lambda order: bool(order.order_line.filtered(lambda line: not line.display_type))
        )
        if populated_editable:
            return populated_editable[-1:]
        if editable:
            return editable[-1:]

        populated = orders.filtered(
            lambda order: bool(order.order_line.filtered(lambda line: not line.display_type))
        )
        return populated[-1:] if populated else orders[-1:]

    def _sync_bill_summaries(self, force_bill_nos=None):
        Summary = self.env["tender.bill.summary"].sudo()
        force_bill_nos = {str(value) for value in (force_bill_nos or set()) if value}
        for tender in self:
            boq_by_bill = {}
            order = tender._get_boq_order_for_summary()
            if order:
                for line in order.order_line.filtered(lambda row: not row.display_type):
                    bill_no = _normalize_bill_no(line.x_bill_no or _bill_no_from_ref(line.x_item_ref))
                    if not bill_no:
                        continue
                    data = boq_by_bill.setdefault(bill_no, {
                        "description": "", "quantity": 0.0, "unit": "",
                        "executed_amount_foreign": 0.0, "executed_amount_etb": 0.0,
                        "execution_data_present": False,
                    })
                    if not data["description"]:
                        # Summary descriptions are the customer's BOQ text. The
                        # legacy bill category is a separate classification and
                        # must not replace the imported BOQ description.
                        data["description"] = (line.name or "").strip()
                        data["quantity"] = line.product_uom_qty or 0.0
                        data["unit"] = line.product_uom_id.name or ""
                    data["executed_amount_foreign"] += line.x_tender_executed_amount_foreign or 0.0
                    data["executed_amount_etb"] += line.x_tender_executed_amount_etb or 0.0
                    data["execution_data_present"] = (
                        data["execution_data_present"] or line.x_tender_execution_data_present
                    )

            bom_by_bill = {}
            for bom in tender.x_costline_ids:
                bill_no = _bill_no_from_ref(bom.item) or (bom.bill_no or "").strip()
                if not bill_no:
                    continue
                data = bom_by_bill.setdefault(bill_no, {"amount": 0.0, "amount_etb": 0.0})
                data["amount"] += bom.amount or 0.0
                data["amount_etb"] += bom.amount_etb or 0.0

            existing = {_normalize_bill_no(row.bill_no): row for row in tender.x_bill_summary_ids}
            # BOQ supplies bill descriptions and quantities, so imported or
            # manually added BOQ bills also appear in Summary Bills.
            for bill_no, boq in boq_by_bill.items():
                row = existing.get(bill_no)
                if not row:
                    continue
                values = {}
                # Keep a bill-level description imported from the Summary
                # sheet. BOQ line descriptions are only a fallback when the
                # Summary has no description yet.
                if boq["description"] and not row.description:
                    values.update({"description": boq["description"], "bill_category": boq["description"]})
                if boq["quantity"]:
                    values["quantity"] = boq["quantity"]
                if boq["unit"]:
                    values["unit"] = boq["unit"]
                if boq["execution_data_present"]:
                    values["executed_amount_foreign"] = boq["executed_amount_foreign"]
                    values["executed_amount_etb"] = boq["executed_amount_etb"]
                if values:
                    row.write(values)

            # BOM owns all calculated amounts. Item refs 1.1, 1.2, etc. roll
            # up under Bill No. 1. Imported Summary amounts remain until
            # components are entered; BOM costs then own the calculated amount.
            bills_to_update = set(bom_by_bill) | set(boq_by_bill) | (force_bill_nos & set(existing))
            for bill_no in sorted(bills_to_update):
                bom = bom_by_bill.get(bill_no, {"amount": 0.0, "amount_etb": 0.0})
                boq = boq_by_bill.get(bill_no, {})
                if bill_no in existing:
                    if bill_no in bom_by_bill or bill_no in force_bill_nos:
                        existing[bill_no].write({"amount": bom["amount"], "amount_etb": bom["amount_etb"]})
                    continue
                description = boq.get("description") or ""
                Summary.create({
                    "tender_id": tender.id,
                    "bill_no": bill_no,
                    "bill_category": description or ("Bill %s" % bill_no),
                    "description": description,
                    "quantity": boq.get("quantity", 0.0),
                    "unit": boq.get("unit", ""),
                    "amount": bom["amount"],
                    "amount_etb": bom["amount_etb"],
                    "executed_amount_foreign": boq.get("executed_amount_foreign", 0.0),
                    "executed_amount_etb": boq.get("executed_amount_etb", 0.0),
                })

