# -*- coding: utf-8 -*-
import re
from collections import defaultdict
from odoo import api, fields, models, _
from odoo.exceptions import ValidationError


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
    package_id = fields.Many2one('tender.boq.package', string='BOQ Package', ondelete='cascade', index=True)
    generated_from_boq = fields.Boolean(default=False, copy=False, index=True)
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
    cost_build_up_amount_etb = fields.Monetary(
        string="Cost Build-up (ETB)", currency_field="currency_etb_id"
    )
    amount = fields.Monetary(
        string="Total Amount (Tender Currency)", currency_field="currency_id",
        help="Customer-facing BOQ selling amount. Internal BOM cost is stored separately."
    )
    currency_totals_display = fields.Char(string='Amounts by Currency', compute='_compute_currency_totals_display')
    currency_etb_id = fields.Many2one("res.currency", string="ETB Currency", compute="_compute_currency_etb")
    amount_etb = fields.Monetary(string="Total Amount (ETB)", currency_field="currency_etb_id")
    executed_amount_foreign = fields.Monetary(
        string="Executed Amount (Foreign)", currency_field="currency_id"
    )
    executed_amount_etb = fields.Monetary(
        string="Executed Amount (ETB)", currency_field="currency_etb_id"
    )
    currency_id = fields.Many2one("res.currency", related="tender_id.currency_id", store=True, readonly=True)
    calculated_amount = fields.Monetary(compute='_compute_reconciliation', currency_field='currency_id',
                                         string='Calculated BOQ Amount')
    calculated_amount_etb = fields.Monetary(compute='_compute_reconciliation', currency_field='currency_etb_id',
                                             string='Calculated BOQ Amount (ETB)')
    reconciliation_difference = fields.Monetary(compute='_compute_reconciliation', currency_field='currency_id',
                                                string='Imported Difference')
    reconciliation_error = fields.Boolean(compute='_compute_reconciliation', string='Unreconciled')

    @api.depends('amount', 'amount_etb', 'generated_from_boq', 'bill_no', 'package_id.current_order_id',
                 'package_id.current_order_id.order_line.x_boq_amount',
                 'package_id.current_order_id.order_line.x_boq_amount_etb',
                 'package_id.current_order_id.order_line.x_bill_no',
                 'package_id.current_order_id.order_line.x_item_ref')
    def _compute_reconciliation(self):
        for row in self:
            order = row.package_id.current_order_id if row.package_id else row.tender_id._get_boq_order_for_summary()
            lines = order.order_line.filtered(lambda line: not line.display_type and
                _normalize_bill_no(line.x_bill_no or _bill_no_from_ref(line.x_item_ref)) == _normalize_bill_no(row.bill_no))
            date = fields.Date.to_date(order.date_order) if order else fields.Date.context_today(row)
            company = row.tender_id.company_id or self.env.company
            amount = sum(line.currency_id._convert(line.x_boq_amount, row.currency_id, company, date)
                         for line in lines) if row.currency_id else 0.0
            amount_etb = sum(lines.mapped('x_boq_amount_etb'))
            row.calculated_amount = amount
            row.calculated_amount_etb = amount_etb
            row.reconciliation_difference = 0.0 if row.generated_from_boq else row.amount - amount
            etb = row.currency_etb_id
            row.reconciliation_error = not row.generated_from_boq and (
                bool(row.currency_id and not row.currency_id.is_zero(row.amount - amount))
                or bool(etb and not etb.is_zero(row.amount_etb - amount_etb)))

    _package_bill_unique = models.Constraint(
        "UNIQUE(package_id, bill_no)", "Each bill number must be unique per BOQ package."
    )

    @api.constrains('tender_id', 'package_id')
    def _check_package_tender(self):
        for row in self:
            if row.package_id and row.package_id.tender_id != row.tender_id:
                raise ValidationError(_('A Summary Bill package must belong to the same tender as the Summary Bill.'))
            if not row.package_id and row.tender_id.x_boq_package_ids.filtered(
                lambda package: package.active and package.state != 'cancelled'
            ):
                raise ValidationError(_('Assign this Summary Bill to its BOQ package. Summary Bills cannot be shared across packages.'))

    @api.model_create_multi
    def create(self, vals_list):
        Package = self.env['tender.boq.package']
        for vals in vals_list:
            tender = self.env['crm.lead'].browse(vals.get('tender_id'))
            package_id = vals.get('package_id') or self.env.context.get('default_package_id')
            if not package_id and tender:
                packages = tender.x_boq_package_ids.filtered(
                    lambda package: package.active and package.state != 'cancelled'
                )
                if len(packages) == 1:
                    package_id = packages.id
                elif len(packages) > 1:
                    raise ValidationError(_('Choose a BOQ package for this Summary Bill; packages have separate summaries.'))
            if package_id:
                package = Package.browse(package_id).exists()
                if package and tender and package.tender_id != tender:
                    raise ValidationError(_('A Summary Bill must be linked to a package from the same tender.'))
                vals['package_id'] = package.id
        return super().create(vals_list)

    def init(self):
        # Keep the existing bill description visible under its replacement
        # field name after upgrading the summary form.
        self.env.cr.execute("""
            UPDATE tender_bill_summary
               SET description = bill_category
             WHERE (description IS NULL OR description = '')
               AND bill_category IS NOT NULL AND bill_category != ''
        """)
        self.env.cr.execute("""
            SELECT COUNT(*) = 3
              FROM information_schema.columns
             WHERE table_schema = current_schema()
               AND ((table_name = 'sale_order' AND column_name IN ('x_tender_id', 'x_tender_boq_package_id'))
                 OR (table_name = 'sale_order_line' AND column_name = 'x_item_ref'))
               AND to_regclass(current_schema() || '.tender_boq_package') IS NOT NULL
        """)
        if not self.env.cr.fetchone()[0]:
            # The related sale.order columns are created later in a fresh
            # install; skip only the historical package backfill for now.
            return
        # Keep legacy tender-wide summary rows package-scoped when their owner
        # is unambiguous. Do not guess across multiple BOQs that share bill numbers.
        self.env.cr.execute("""
            UPDATE tender_bill_summary AS summary
               SET package_id = (
                    SELECT package.id FROM tender_boq_package AS package
                     WHERE package.tender_id = summary.tender_id
                       AND package.active IS TRUE
                       AND package.state != 'cancelled'
                     LIMIT 1
               )
             WHERE summary.package_id IS NULL
               AND 1 = (
                    SELECT COUNT(*) FROM tender_boq_package AS package
                     WHERE package.tender_id = summary.tender_id
                       AND package.active IS TRUE
                       AND package.state != 'cancelled'
               )
               AND 1 = (
                    SELECT COUNT(*) FROM tender_bill_summary AS same_legacy_bill
                     WHERE same_legacy_bill.package_id IS NULL
                       AND same_legacy_bill.tender_id = summary.tender_id
                       AND same_legacy_bill.bill_no = summary.bill_no
               )
               AND NOT EXISTS (
                    SELECT 1 FROM tender_bill_summary AS existing
                     WHERE existing.package_id = (
                            SELECT package.id FROM tender_boq_package AS package
                             WHERE package.tender_id = summary.tender_id
                               AND package.active IS TRUE
                               AND package.state != 'cancelled'
                             LIMIT 1
                     )
                       AND existing.bill_no = summary.bill_no
               )
        """)
        # For multi-package tenders, attach a legacy bill only if that bill
        # number occurs in exactly one package's BOQ. Duplicate bill numbers
        # stay unassigned because guessing could merge packages.
        self.env.cr.execute("""
            WITH package_matches AS (
                SELECT summary.id, summary.bill_no, MIN(order_doc.x_tender_boq_package_id) AS package_id,
                       COUNT(DISTINCT order_doc.x_tender_boq_package_id) AS package_count
                  FROM tender_bill_summary AS summary
                  JOIN sale_order AS order_doc
                    ON order_doc.x_tender_id = summary.tender_id
                   AND order_doc.x_tender_boq_package_id IS NOT NULL
                  JOIN sale_order_line AS boq_line ON boq_line.order_id = order_doc.id
                 WHERE summary.package_id IS NULL
                   AND COALESCE(NULLIF(TRIM(boq_line.x_bill_no), ''),
                                NULLIF(SUBSTRING(boq_line.x_item_ref FROM '^([0-9]+)'), '')) = TRIM(summary.bill_no)
                 GROUP BY summary.id, summary.bill_no
            )
            UPDATE tender_bill_summary AS summary
               SET package_id = package_matches.package_id
              FROM package_matches
             WHERE summary.id = package_matches.id
               AND package_matches.package_count = 1
               AND 1 = (
                    SELECT COUNT(*) FROM package_matches AS same_target_bill
                     WHERE same_target_bill.package_id = package_matches.package_id
                       AND same_target_bill.bill_no = package_matches.bill_no
               )
               AND NOT EXISTS (
                    SELECT 1 FROM tender_bill_summary AS existing
                     WHERE existing.package_id = package_matches.package_id
                       AND existing.bill_no = package_matches.bill_no
               )
        """)

    def _compute_currency_etb(self):
        etb = self.env["res.currency"].with_context(active_test=False).search([("name", "=", "ETB")], limit=1)
        for row in self:
            row.currency_etb_id = etb or row.currency_id

    @api.depends('bill_no', 'amount', 'currency_id', 'package_id.costline_ids.amount', 'package_id.costline_ids.currency_id', 'package_id.costline_ids.item', 'package_id.costline_ids.bill_no', 'tender_id.x_costline_ids.amount', 'tender_id.x_costline_ids.currency_id', 'tender_id.x_costline_ids.item', 'tender_id.x_costline_ids.bill_no')
    def _compute_currency_totals_display(self):
        for row in self:
            bill_no = _normalize_bill_no(row.bill_no)
            costs = (row.package_id.costline_ids if row.package_id else row.tender_id.x_costline_ids.filtered(lambda line: not line.package_id)).filtered(
                lambda line: _normalize_bill_no(line.bill_no or _bill_no_from_ref(line.item)) == bill_no
            )
            totals = defaultdict(float)
            for cost in costs:
                if cost.currency_id:
                    totals[cost.currency_id] += cost.amount or 0.0
            if not totals and row.amount and row.currency_id:
                totals[row.currency_id] = row.amount
            row.currency_totals_display = '; '.join(
                '%s %s' % (currency.name, currency.round(amount))
                for currency, amount in sorted(totals.items(), key=lambda item: item[0].name)
            )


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
    x_boq_currency_totals_display = fields.Char(string='Totals by Currency', compute='_compute_boq_currency_totals_display')
    x_boq_currency_totals_with_vat_display = fields.Char(string='Totals by Currency with VAT', compute='_compute_boq_currency_totals_display')

    @api.depends("x_bill_summary_ids.calculated_amount", "x_boq_vat_rate")
    def _compute_boq_summary_totals(self):
        for tender in self:
            rows = tender.x_bill_summary_ids.filtered(lambda row: row.package_id and row.package_id.active and row.package_id.state != 'cancelled') if tender.x_boq_package_ids else tender.x_bill_summary_ids
            untaxed = sum(rows.mapped("calculated_amount"))
            vat = untaxed * (tender.x_boq_vat_rate or 0.0) / 100.0
            tender.x_boq_amount_untaxed = untaxed
            tender.x_boq_amount_vat = vat
            tender.x_boq_amount_total = untaxed + vat

    @api.depends("x_bill_summary_ids.calculated_amount_etb", "x_boq_vat_rate")
    def _compute_boq_summary_totals_etb(self):
        for tender in self:
            rows = tender.x_bill_summary_ids.filtered(lambda row: row.package_id and row.package_id.active and row.package_id.state != 'cancelled') if tender.x_boq_package_ids else tender.x_bill_summary_ids
            grand_total = sum(rows.mapped("calculated_amount_etb"))
            vat = grand_total * (tender.x_boq_vat_rate or 0.0) / 100.0
            tender.x_boq_grand_total_etb = grand_total
            tender.x_boq_vat_amount_etb = vat
            tender.x_boq_total_with_vat_etb = grand_total + vat

    def _check_summary_reconciliation(self):
        for tender in self:
            rows = tender.x_bill_summary_ids.filtered(
                lambda row: not row.generated_from_boq and
                (not row.package_id or (row.package_id.active and row.package_id.state != 'cancelled'))
            )
            differences = rows.filtered('reconciliation_error')
            if differences:
                raise ValidationError(_('Imported Summary Bills differ from the current quotation: %s. Reconcile the source totals before approval or submission.')
                                      % ', '.join(differences.mapped('bill_no')))

    @api.depends(
        'x_costline_ids.amount', 'x_costline_ids.currency_id',
        'x_bill_summary_ids.amount', 'x_bill_summary_ids.currency_id',
        'x_boq_vat_rate', 'x_boq_package_ids.active',
        'x_boq_package_ids.costline_ids.amount',
        'x_boq_package_ids.costline_ids.currency_id',
        'x_boq_package_ids.summary_ids.amount',
    )
    def _compute_boq_summary_currency_etb(self):
        etb = self.env["res.currency"].with_context(active_test=False).search([("name", "=", "ETB")], limit=1)
        for tender in self:
            tender.x_boq_summary_currency_etb_id = etb or tender.currency_id

    @api.depends('x_costline_ids.amount', 'x_costline_ids.currency_id', 'x_bill_summary_ids.amount', 'currency_id', 'x_boq_vat_rate')
    def _compute_boq_currency_totals_display(self):
        for tender in self:
            totals = defaultdict(float)
            summaries = tender.x_bill_summary_ids.filtered(
                lambda row: row.package_id.active and row.package_id.state != 'cancelled'
            ) if tender.x_boq_package_ids else tender.x_bill_summary_ids
            for summary in summaries:
                if summary.currency_id:
                    totals[summary.currency_id] += summary.amount or 0.0
            tender.x_boq_currency_totals_display = '; '.join(
                '%s %s' % (currency.name, currency.round(amount))
                for currency, amount in sorted(totals.items(), key=lambda item: item[0].name)
            )
            rate = (tender.x_boq_vat_rate or 0.0) / 100.0
            tender.x_boq_currency_totals_with_vat_display = '; '.join(
                '%s %s' % (currency.name, currency.round(amount * (1.0 + rate)))
                for currency, amount in sorted(totals.items(), key=lambda item: item[0].name)
            )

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

        return orders[-1:]

    def _sync_bill_summaries(self, force_bill_nos=None, force_package_ids=None):
        Summary = self.env["tender.bill.summary"].sudo()
        force_bill_nos = {str(value) for value in (force_bill_nos or set()) if value}
        force_package_ids = set(force_package_ids) if force_package_ids is not None else None
        for tender in self:
            etb = self.env['res.currency'].with_context(active_test=False).search([('name', '=', 'ETB')], limit=1)
            packages = tender.x_boq_package_ids.filtered(lambda package: package.active and package.state != 'cancelled')
            work_items = [(package, package.current_order_id) for package in packages]
            if not packages:
                work_items = [(False, tender._get_boq_order_for_summary())]
            for package, order in work_items:
                package_force_bill_nos = force_bill_nos if force_package_ids is None or (package and package.id in force_package_ids) else set()
                rate_date = fields.Date.to_date(order.date_order) if order and order.date_order else fields.Date.context_today(tender)
                boq_by_bill = {}
                if order:
                    for line in order.order_line.filtered(lambda row: not row.display_type):
                        bill_no = _normalize_bill_no(line.x_bill_no or _bill_no_from_ref(line.x_item_ref))
                        if not bill_no:
                            continue
                        data = boq_by_bill.setdefault(bill_no, {
                            "description": "", "quantity": 0.0, "unit": "",
                            "selling_amount": 0.0, "selling_amount_etb": 0.0,
                            "executed_amount_foreign": 0.0, "executed_amount_etb": 0.0,
                            "execution_data_present": False,
                        })
                        if not data["description"]:
                            data["description"] = (line.name or "").strip()
                            data["quantity"] = line.product_uom_qty or 0.0
                            data["unit"] = line.product_uom_id.name or ""
                        data["selling_amount"] += line.x_boq_amount or 0.0
                        data["selling_amount_etb"] += line.x_boq_amount_etb or 0.0
                        data["executed_amount_foreign"] += line.x_tender_executed_amount_foreign or 0.0
                        data["executed_amount_etb"] += line.x_tender_executed_amount_etb or 0.0
                        data["execution_data_present"] = data["execution_data_present"] or line.x_tender_execution_data_present

                costs = package._current_costlines() if package else tender.x_costline_ids.filtered(
                    lambda row: not row.package_id and row.sale_order_line_id.order_id == order
                )
                bom_by_bill = {}
                for bom in costs:
                    bill_no = _bill_no_from_ref(bom.item) or (bom.bill_no or "").strip()
                    if bill_no:
                        data = bom_by_bill.setdefault(bill_no, {"amount": 0.0, "amount_etb": 0.0})
                        data["amount_etb"] += bom.amount_etb or 0.0
                        if tender.currency_id:
                            data['amount'] += bom._amount_in_currency(
                                tender.currency_id, tender.company_id or self.env.company, rate_date)

                existing_rows = package.summary_ids if package else tender.x_bill_summary_ids.filtered(lambda row: not row.package_id)
                existing = {_normalize_bill_no(row.bill_no): row for row in existing_rows}
                for bill_no, boq in boq_by_bill.items():
                    row = existing.get(bill_no)
                    if not row or not row.generated_from_boq:
                        continue
                    values = {}
                    if boq["description"] and not row.description:
                        values.update({"description": boq["description"], "bill_category": boq["description"]})
                    if boq["quantity"]:
                        values["quantity"] = boq["quantity"]
                    if boq["unit"]:
                        values["unit"] = boq["unit"]
                    if boq["execution_data_present"]:
                        values.update({"executed_amount_foreign": boq["executed_amount_foreign"], "executed_amount_etb": boq["executed_amount_etb"]})
                    if values:
                        row.write(values)
                bills_to_update = set(bom_by_bill) | set(boq_by_bill) | (package_force_bill_nos & set(existing))
                bills_to_update.update(key for key, row in existing.items() if row.generated_from_boq)
                for bill_no in sorted(bills_to_update):
                    bom = bom_by_bill.get(bill_no, {"amount": 0.0, "amount_etb": 0.0})
                    boq = boq_by_bill.get(bill_no, {})
                    values = {}
                    values.update({
                        "cost_build_up_amount": bom["amount"],
                        "cost_build_up_amount_etb": bom["amount_etb"],
                    })
                    if bill_no in boq_by_bill:
                        values.update({
                            "amount": boq["selling_amount"],
                            "amount_etb": boq["selling_amount_etb"],
                        })
                    if bill_no in existing:
                        # Independently imported Summary Bills are user-owned
                        # records. Keep their values intact even when the BOQ
                        # has the same bill number; generated rows alone track
                        # the current BOQ revision automatically.
                        if not existing[bill_no].generated_from_boq:
                            continue
                        if bill_no not in boq_by_bill and bill_no not in bom_by_bill:
                            existing[bill_no].unlink()
                            continue
                        if values:
                            existing[bill_no].write(values)
                        continue
                    description = boq.get("description") or ""
                    Summary.create({
                        "tender_id": tender.id,
                        "package_id": package.id if package else False,
                        "generated_from_boq": True,
                        "bill_no": bill_no,
                        "bill_category": description or (_("Bill %s") % bill_no),
                        "description": description,
                        "quantity": boq.get("quantity", 0.0),
                        "unit": boq.get("unit", ""),
                        "amount": boq.get("selling_amount", 0.0),
                        "amount_etb": boq.get("selling_amount_etb", 0.0),
                        "cost_build_up_amount": bom["amount"],
                        "cost_build_up_amount_etb": bom["amount_etb"],
                        "executed_amount_foreign": boq.get("executed_amount_foreign", 0.0),
                        "executed_amount_etb": boq.get("executed_amount_etb", 0.0),
                    })

