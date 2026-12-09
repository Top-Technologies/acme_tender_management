# -*- coding: utf-8 -*-
import base64
import io
import re

from openpyxl import load_workbook
from odoo import fields, models, _
from odoo.exceptions import UserError


def _text(value):
    return "" if value is None else str(value).replace("\xa0", " ").strip()


def _number(value):
    try:
        if value in (None, ""):
            return 0.0
        if isinstance(value, (int, float)):
            return float(value)
        text = _text(value)
        negative = text.startswith("(") and text.endswith(")")
        cleaned = re.sub(r"[^0-9.+-]", "", text.replace(",", ""))
        number = float(cleaned) if cleaned else 0.0
        return -number if negative else number
    except (TypeError, ValueError):
        return 0.0


def _bill_from_reference(item_ref):
    match = re.match(r"^\s*(\d+)(?:\.|$)", str(item_ref or ""))
    return str(int(match.group(1))) if match else False


def _bill_number(value):
    text = _text(value)
    match = re.search(r"(?:\bbill\s*)?(\d+)", text, re.IGNORECASE)
    return str(int(match.group(1))) if match else text


def _reference_key(item_ref):
    return re.sub(r"\.$", "", _text(item_ref)).strip().casefold()


class TenderBoqImportWizard(models.TransientModel):
    _name = "tender.boq.import.wizard"
    _description = "Import Tender BoQ Lines"

    tender_id = fields.Many2one("crm.lead", required=True, readonly=True)
    import_type = fields.Selection([
        ("boq", "BOQ"),
        ("bom", "BOM"),
        ("summary", "Summary Bills"),
        ("complete", "Complete Workbook (BOQ, BOM and Summary Bills)"),
    ], string="Import", required=True, default="boq")
    file = fields.Binary(string="BoQ Excel File", required=True)
    filename = fields.Char(string="Filename")
    result_message = fields.Text(readonly=True)
    import_done = fields.Boolean(readonly=True)

    @staticmethod
    def _header_key(value):
        return re.sub(r"[^a-z0-9]+", " ", _text(value).casefold()).strip()

    @classmethod
    def _find_header(cls, rows, aliases, required=("item_ref", "description")):
        normalized = {key: {cls._header_key(alias) for alias in options} for key, options in aliases.items()}
        for row_index, row in enumerate(rows[:30]):
            found = {}
            for column, value in enumerate(row):
                key = cls._header_key(value)
                for target, options in normalized.items():
                    matched = key in options or any(
                        len(alias) >= 5 and (key.startswith(alias + " ") or key.endswith(" " + alias))
                        for alias in options
                    )
                    if matched and target not in found:
                        found[target] = column
            if all(key in found for key in required):
                return row_index, found
        return None, {}

    @staticmethod
    def _cell(row, columns, name):
        index = columns.get(name)
        return row[index] if index is not None and index < len(row) else None

    def _load_workbook(self):
        try:
            content = base64.b64decode(self.file)
            return load_workbook(io.BytesIO(content), data_only=True, read_only=True)
        except Exception as error:
            raise UserError(_("Unable to read the workbook. Upload a valid .xlsx file. %s") % error) from error

    def _import_summary_sheet(self, workbook, required=False):
        """Import bill descriptions and tender totals from a Summary Bills sheet."""
        sheet_name = next((
            name for name in workbook.sheetnames
            if name.casefold() in ("summary bills", "summary of bills", "summary")
        ), None)
        if not sheet_name:
            if required:
                raise UserError(_("The workbook must contain a Summary Bills or Summary of Bills sheet."))
            return 0, 0

        rows = list(workbook[sheet_name].iter_rows(values_only=True))
        header, columns = self._find_header(rows, {
            "bill_no": ("bill", "bill no", "bill number", "bill no."),
            "description": ("description", "tender bill category", "bill category", "bill description"),
            "quantity": ("quantity", "qty"),
            "unit": ("unit", "uom", "unit of measure"),
            "amount_foreign": ("total amount foreign", "total amount (foreign)", "amount foreign", "total foreign"),
            "amount_etb": ("total amount etb", "total amount (etb)", "total etb", "amount etb", "amount"),
            "executed_amount_foreign": ("executed amount foreign", "executed amount (foreign)"),
            "executed_amount_etb": ("executed amount etb", "executed amount (etb)"),
        }, required=("bill_no", "description"))
        if header is None:
            raise UserError(_("The Summary Bills sheet needs Bill No. and Description columns."))

        Summary = self.env["tender.bill.summary"].sudo()
        existing = {
            _bill_number(row.bill_no): row
            for row in Summary.search([("tender_id", "=", self.tender_id.id)])
        }
        created = updated = 0
        for row_index, row in enumerate(rows):
            if row_index <= header:
                continue
            values_row = list(row)
            bill_no = _bill_number(self._cell(values_row, columns, "bill_no"))
            description = _text(self._cell(values_row, columns, "description"))
            if not bill_no or not description or re.match(r"^(?:grand\s+total|sub\s*total|total)\b", description, re.IGNORECASE):
                continue
            values = {
                "tender_id": self.tender_id.id,
                "bill_no": bill_no,
                "bill_category": description,
                "description": description,
            }
            quantity = self._cell(values_row, columns, "quantity")
            unit = _text(self._cell(values_row, columns, "unit"))
            amount_foreign = self._cell(values_row, columns, "amount_foreign")
            amount_etb = self._cell(values_row, columns, "amount_etb")
            if quantity not in (None, ""):
                values["quantity"] = _number(quantity)
            if unit:
                values["unit"] = unit
            if amount_foreign not in (None, ""):
                values["boq_amount"] = _number(amount_foreign)
            if amount_etb not in (None, ""):
                # The customer-facing Summary Bills export labels its ETB total "Amount".
                values["amount_etb"] = _number(amount_etb)
            executed_foreign = self._cell(values_row, columns, "executed_amount_foreign")
            executed_etb = self._cell(values_row, columns, "executed_amount_etb")
            if executed_foreign not in (None, ""):
                values["executed_amount_foreign"] = _number(executed_foreign)
            if executed_etb not in (None, ""):
                values["executed_amount_etb"] = _number(executed_etb)

            summary = existing.get(bill_no)
            if summary:
                summary.write(values)
                updated += 1
            else:
                existing[bill_no] = Summary.create(values)
                created += 1
        return created, updated

    def _extract_lines(self, workbook):
        boq_names = {"bills", "tender boq", "boq", "tender bill"}
        summary_names = {"summary bills", "summary of bills", "summary"}
        bom_names = {"bom", "bom(cost build up sheet)", "cost build up", "cost build-up"}
        sheet = next((name for name in workbook.sheetnames if name.casefold() in boq_names), None)
        if not sheet:
            sheet = next((name for name in workbook.sheetnames
                          if name.casefold() not in summary_names | bom_names), workbook.sheetnames[0])
        rows = list(workbook[sheet].iter_rows(values_only=True))
        aliases = {
            "bill_no": ("bill", "bill no", "bill number", "bill no."),
            "category": ("tender bill category", "bill category", "category"),
            "item_ref": ("item reference", "item ref", "item no", "item number", "item", "reference", "ref"),
            "product": ("inventory product", "product", "product code", "default code", "internal reference"),
            "description": ("description", "item description", "work description"),
            "unit": ("unit", "uom", "unit of measure"),
            "quantity": ("quantity", "qty"),
            "unit_rate": (
                "unit rate", "unit rate birr", "unit rate in birr", "unit rate br", "unit rate etb",
                "rate per unit", "rate", "rate birr", "rate in birr", "rate br", "rate etb",
                "unit price", "unit price birr", "unit price in birr", "unit price br", "unit price etb",
                "price", "price birr", "price br", "price etb",
            ),
            "amount": ("amount", "line amount", "line total", "total amount"),
            "executed_quantity": ("executed qty", "executed quantity"),
            "executed_amount_foreign": ("executed amount foreign", "executed amount (foreign)"),
            "executed_amount_etb": ("executed amount etb", "executed amount (etb)"),
        }
        # The replacement BOQ workbook has only Bill No, Description,
        # Quantity, Unit and Amount; Item Reference remains an internal key.
        header_row, columns = self._find_header(rows, aliases, required=("description",))
        if header_row is None:
            # Standard reference workbook layout: Bill, Reference, Description, Unit, Quantity, Unit Rate.
            columns = {
                "bill_no": 0, "item_ref": 1, "description": 2, "unit": 3,
                "quantity": 4, "unit_rate": 5, "amount": 6,
            }

        category_by_bill = {}
        summary_sheet = next((
            name for name in workbook.sheetnames
            if name.casefold() in ("summary bills", "summary of bills")
        ), None)
        if summary_sheet:
            summary_rows = list(workbook[summary_sheet].iter_rows(values_only=True))
            summary_header, summary_columns = self._find_header(summary_rows, {
                "bill_no": ("bill", "bill no", "bill number", "bill no."),
                "category": ("tender bill category", "bill category", "category", "description", "bill description"),
            }, required=("bill_no", "category"))
            if summary_header is not None:
                for row_index, row in enumerate(summary_rows):
                    if row_index == summary_header:
                        continue
                    bill_no = _bill_number(self._cell(list(row), summary_columns, "bill_no"))
                    category = _text(self._cell(list(row), summary_columns, "category"))
                    if bill_no and category:
                        category_by_bill.setdefault(bill_no, category)

        imported = []
        skipped = []
        seen_refs = {}
        generated_ref_counts = {}
        current_bill = False
        for row_index, row in enumerate(rows):
            values = list(row)
            if row_index == header_row:
                continue
            heading = " ".join(_text(value) for value in values if value is not None)
            bill_heading = re.search(r"\bBILL\s*(\d+)\b", heading, re.IGNORECASE)
            ref = _text(self._cell(values, columns, "item_ref"))
            description = _text(self._cell(values, columns, "description"))
            total_row = r"^(?:grand\s+total|sub\s*total|total)\b"
            tax_row = r"^(?:\d+(?:[.,]\d+)?\s*%\s*)?(?:vat|tax)\b"
            if (re.match(total_row, ref, re.IGNORECASE) or re.match(total_row, description, re.IGNORECASE)
                    or "%" in ref or re.match(tax_row, ref, re.IGNORECASE)
                    or re.match(tax_row, description, re.IGNORECASE)):
                continue
            if bill_heading and (not ref or not description or "TOTAL" in heading.upper()):
                current_bill = bill_heading.group(1)
                continue
            if not ref and not description:
                if any(_text(value) for value in values):
                    skipped.append((row_index + 1, "No Item Reference or Description; not a BOQ line"))
                continue
            excel_row = row_index + 1
            if not description or ref.casefold() in {"item", "item reference", "reference"}:
                skipped.append((excel_row, "Missing Description"))
                continue
            ref = re.sub(r"\.$", "", ref).strip()
            bill_no = _bill_from_reference(ref) or _bill_number(self._cell(values, columns, "bill_no")) or current_bill
            if not bill_no:
                skipped.append((excel_row, "Could not determine Bill No."))
                continue
            if not ref:
                generated_ref_counts[bill_no] = generated_ref_counts.get(bill_no, 0) + 1
                ref = "%s.%s" % (bill_no, generated_ref_counts[bill_no])
            category = _text(self._cell(values, columns, "category"))
            if category:
                category_by_bill.setdefault(bill_no, category)
            raw_unit_rate = self._cell(values, columns, "unit_rate")
            quantity = _number(self._cell(values, columns, "quantity"))
            raw_amount = self._cell(values, columns, "amount")
            has_unit_rate = bool(_text(raw_unit_rate))
            unit_rate = _number(raw_unit_rate)
            if not has_unit_rate:
                if _text(raw_amount) and quantity:
                    unit_rate = _number(raw_amount) / quantity
                else:
                    # A BOQ line can be imported before its tender rate is
                    # known; the user can build its cost from the BOM later.
                    unit_rate = 0.0
                has_unit_rate = True
            if quantity <= 0:
                skipped.append((excel_row, "Quantity is missing or not positive"))
                continue
            key = _reference_key(ref)
            if key in seen_refs and re.match(r"^\d+\.\d+$", ref):
                candidate = ref + "0"
                candidate_key = _reference_key(candidate)
                if candidate_key not in seen_refs:
                    ref = candidate
                    key = candidate_key
            if key in seen_refs:
                skipped.append((excel_row, "Duplicate Item Reference %s (first seen on row %s)" % (ref, seen_refs[key])))
                continue
            seen_refs[key] = excel_row
            imported.append({
                "excel_row": excel_row,
                "item_ref": ref,
                "bill_no": bill_no,
                "category": category_by_bill.get(bill_no, ""),
                "product_text": _text(self._cell(values, columns, "product")),
                "description": description,
                "unit": _text(self._cell(values, columns, "unit")),
                "quantity": quantity,
                "executed_quantity": self._cell(values, columns, "executed_quantity"),
                "executed_amount_foreign": self._cell(values, columns, "executed_amount_foreign"),
                "executed_amount_etb": self._cell(values, columns, "executed_amount_etb"),
                "unit_rate": unit_rate,
                "has_unit_rate": has_unit_rate,
            })
        if not imported and not skipped:
            raise UserError(_("No BoQ item rows were found. Include Item Reference and Description columns."))

        # Apply a category discovered later in the workbook to every row for its bill.
        for values in imported:
            if not values["category"]:
                values["category"] = category_by_bill.get(values["bill_no"], "")
        return imported, skipped

    def _find_product(self, text):
        if not text:
            return self.env["product.product"]
        Product = self.env["product.product"]
        product = Product.search([("default_code", "=", text)], limit=1)
        if not product:
            product = Product.search([("name", "=", text)], limit=1)
        return product

    def _find_category(self, bill_no, label, order):
        Category = self.env["tender.bill.category"]
        existing = order.order_line.filtered(
            lambda line: line.x_bill_no == bill_no and line.x_bill_category_id
        )[:1].x_bill_category_id
        if existing and (not label or existing.name == label):
            return existing
        name = label or ("Bill %s" % bill_no)
        category = Category.search([("name", "=", name)], limit=1)
        if category:
            if not category.code:
                category.code = bill_no
            return category
        return Category.create({"name": name, "code": bill_no})

    def _get_target_order(self):
        tender = self.tender_id
        order = tender._get_boq_order_for_summary()
        if order:
            if order.state not in ("draft", "sent"):
                raise UserError(_("The latest tender quotation is confirmed or closed. Create a draft tender quotation before importing BoQ lines."))
            return order
        if not tender.partner_id:
            raise UserError(_("Set the tender customer before importing BoQ lines."))
        return self.env["sale.order"].create({
            "partner_id": tender.partner_id.id,
            "x_tender_id": tender.id,
            "x_is_tender_quotation": True,
            "origin": tender.x_tender_code or tender.name,
        })

    def action_import(self):
        self.ensure_one()
        if not self.tender_id.x_is_tender:
            raise UserError(_("BoQ lines can only be imported for a tender."))
        workbook = self._load_workbook()
        complete_workbook = self.import_type == "complete"
        summary_created, summary_updated = self._import_summary_sheet(
            workbook, required=self.import_type == "summary")
        if self.import_type == "summary":
            self.tender_id._sync_bill_summaries()
            message = _("Summary Bills import complete. Created: %s\nUpdated: %s") % (
                summary_created, summary_updated)
            self.write({"import_done": True, "result_message": message})
            self.tender_id.message_post(body=message.replace("\n", "<br/>"))
            return self._result_action()
        if self.import_type == "bom":
            return self._import_bom(workbook, (summary_created, summary_updated))
        rows, skipped = self._extract_lines(workbook)
        import_file = self.env["tender.boq.import.file"].create({
            "tender_id": self.tender_id.id,
            "filename": self.filename or "BoQ.xlsx",
            "file": self.file,
        })

        if not rows:
            if complete_workbook:
                if not (summary_created or summary_updated):
                    raise UserError(_("The workbook must contain Summary Bills or BOQ lines."))
                bom_result = self._import_bom(
                    workbook, (summary_created, summary_updated), finalize=False, allow_missing=True)
                self.tender_id._sync_bill_summaries()
                message = _("Workbook import complete. BOQ Created: 0\nBOQ Updated: 0\nSummary Bills Created: %s\nSummary Bills Updated: %s\nBOM Created: %s\nBOM Updated: %s\nSkipped BOQ rows: %s\nSkipped BOM rows: %s") % (
                    summary_created, summary_updated, bom_result["created"], bom_result["updated"],
                    len(skipped), len(bom_result["skipped"]))
                details = ["BOQ row %s: %s" % item for item in skipped]
                details += ["BOM row %s: %s" % item for item in bom_result["skipped"]]
                if details:
                    message += "\n\n" + _("Skipped rows:") + "\n" + "\n".join(details)
                self.write({"import_done": True, "result_message": message})
                self.tender_id.message_post(body=message.replace("\n", "<br/>"))
                return self._result_action()
            if summary_created or summary_updated:
                self.tender_id._sync_bill_summaries()
                message = _("Summary Bills imported. Created: %s\nUpdated: %s") % (
                    summary_created, summary_updated)
            else:
                message = _("Created: 0\nUpdated: 0\nSkipped: %s\n%s") % (
                    len(skipped), "\n".join("Row %s: %s" % item for item in skipped))
            self.write({"import_done": True, "result_message": message})
            self.tender_id.message_post(body=message.replace("\n", "<br/>"))
            return self._result_action()

        order = self._get_target_order()
        Unit = self.env["uom.uom"]
        default_unit = self.env.ref("uom.product_uom_unit", raise_if_not_found=False)
        existing_by_ref = {}
        for line in order.order_line.filtered(lambda row: not row.display_type and row.x_item_ref):
            existing_by_ref.setdefault(_reference_key(line.x_item_ref), line)

        created = updated = 0
        for row in rows:
            product = self._find_product(row["product_text"])
            unit = product.uom_id if product else Unit.search([("name", "=", row["unit"])], limit=1)
            unit = unit or default_unit
            category = self._find_category(row["bill_no"], row["category"], order) if row["category"] else False
            values = {
                "order_id": order.id,
                "x_item_ref": row["item_ref"],
                "x_bill_no": row["bill_no"],
                "x_bill_category_id": category.id if category else False,
                "product_id": product.id or False,
                "name": row["description"],
                "product_uom_id": unit.id if unit else False,
                "product_uom_qty": row["quantity"],
            }
            if row["executed_quantity"] not in (None, ""):
                values["x_tender_executed_qty"] = _number(row["executed_quantity"])
            if row["executed_amount_foreign"] not in (None, ""):
                values["x_tender_executed_amount_foreign"] = _number(row["executed_amount_foreign"])
            if row["executed_amount_etb"] not in (None, ""):
                values["x_tender_executed_amount_etb"] = _number(row["executed_amount_etb"])
            if row["has_unit_rate"]:
                values["x_boq_unit_rate"] = row["unit_rate"]
                # Keep the customer quotation amount populated for BOQ-only lines.
                # Cost Build-up is optional and can later replace this with the
                # rolled-up cost plus tender margin where applicable.
                values["price_unit"] = row["unit_rate"]
            ref_key = _reference_key(row["item_ref"])
            existing = existing_by_ref.get(ref_key)
            if existing:
                existing.with_context(preserve_boq_unit_rate=True).write(values)
                updated += 1
            else:
                create_values = dict(values, x_boq_import_file_id=import_file.id)
                existing_by_ref[ref_key] = self.env["sale.order.line"].with_context(
                    preserve_boq_unit_rate=True
                ).create(create_values)
                created += 1

        # If BOM was imported before BOQ, attach matching BOM items now that
        # the quotation BOQ lines exist. Their imported quantities/rates stay
        # independent; this link only enables quotation roll-up and navigation.
        unlinked_bom = self.env["tender.costline"].search([
            ("tender_id", "=", self.tender_id.id), ("sale_order_line_id", "=", False),
        ])
        for bom in unlinked_bom:
            target_line = existing_by_ref.get(_reference_key(bom.item))
            if target_line:
                bom.write({"sale_order_line_id": target_line.id})

        self.tender_id._sync_bill_summaries()
        details = "\n".join("Row %s: %s" % item for item in skipped)
        if complete_workbook:
            bom_result = self._import_bom(
                workbook, (summary_created, summary_updated), finalize=False, allow_missing=True)
            result = _("Workbook import complete. BOQ Created: %s\nBOQ Updated: %s\nSummary Bills Created: %s\nSummary Bills Updated: %s\nBOM Created: %s\nBOM Updated: %s\nSkipped BOQ rows: %s\nSkipped BOM rows: %s") % (
                created, updated, summary_created, summary_updated, bom_result["created"],
                bom_result["updated"], len(skipped), len(bom_result["skipped"]))
            details_list = ["BOQ row %s: %s" % item for item in skipped]
            details_list += ["BOM row %s: %s" % item for item in bom_result["skipped"]]
            details = "\n".join(details_list)
        else:
            result = _("BOQ Created: %s\nBOQ Updated: %s\nSummary Bills Created: %s\nSummary Bills Updated: %s\nSkipped: %s") % (
                created, updated, summary_created, summary_updated, len(skipped))
        if details:
            result += "\n\n" + _("Skipped rows:") + "\n" + details
        self.write({"import_done": True, "result_message": result})
        self.tender_id.message_post(body=result.replace("\n", "<br/>"))
        return self._result_action()

    def _import_bom(self, workbook, summary_result=(0, 0), finalize=True, allow_missing=False):
        aliases = {
            "item": ("item", "item reference", "item ref"),
            "boq_description": ("boq description", "item description"),
            "description": ("additional description", "cost description", "description", "item description"),
            "product": ("product", "product name", "inventory product"),
            "unit": ("unit", "uom", "unit of measure"),
            "quantity": ("qty", "quantity"),
            "unit_rate_foreign": (
                "unit rate foreign", "unit rate (foreign)", "unit rate foriegn",
                "unit rate (foriegn)", "unit cost foreign", "cost unit rate", "unit rate",
            ),
            "amount_foreign": ("total amount foreign", "total amount (foreign)", "total foreign", "amount foreign"),
            "unit_rate_etb": ("unit rate etb", "unit rate (etb)", "unit cost etb"),
            "amount_etb": ("total amount etb", "total amount (etb)", "total etb", "amount etb"),
            "cost_type": ("cost type", "type of cost"),
        }
        sheet_name, rows, header, columns = False, [], None, {}
        bom_sheet_names = {"bom", "bom(cost build up sheet)", "cost build up", "cost build-up"}
        named_bom_sheets = [name for name in workbook.sheetnames
                            if name.casefold() in bom_sheet_names or name.casefold().startswith("bom ")]
        scan_names = named_bom_sheets or [name for name in workbook.sheetnames
                                          if name.casefold() not in ("summary bills", "summary of bills", "summary", "tender boq", "boq", "bills")]
        for name in scan_names:
            candidate_rows = list(workbook[name].iter_rows(values_only=True))
            candidate_header, candidate_columns = self._find_header(
                candidate_rows, aliases, required=("item", "unit", "quantity", "unit_rate_etb")
            )
            if candidate_header is not None:
                sheet_name, rows, header, columns = name, candidate_rows, candidate_header, candidate_columns
                component_description_headers = {"additional description", "cost description", "description"}
                for column, value in enumerate(candidate_rows[candidate_header]):
                    if self._header_key(value) in component_description_headers:
                        columns["description"] = column
                        break
                break
        has_named_bom_sheet = bool(named_bom_sheets)
        if header is None and allow_missing and not has_named_bom_sheet:
            return {"created": 0, "updated": 0, "skipped": []}
        if header is None or ("unit_rate_foreign" not in columns and "unit_rate_etb" not in columns):
            raise UserError(_("BOM sheet must include Item, Unit, Qty, and at least one unit cost rate column."))

        tender = self.tender_id
        CostLine = self.env["tender.costline"]
        existing_by_item = {}
        for costline in CostLine.search([("tender_id", "=", tender.id)]):
            if costline.item:
                existing_by_item.setdefault(costline.item.strip().casefold(), []).append(costline)
        existing_by_key = {}
        for item_key, costlines in existing_by_item.items():
            for costline in costlines:
                product_key = costline.product_id.id or 0
                existing_by_key[(item_key, (costline.description or "").strip().casefold(), product_key)] = costline
        boq_order = tender._get_boq_order_for_summary()
        boq_by_item = {}
        if boq_order:
            boq_by_item = {line.x_item_ref.strip().casefold(): line for line in boq_order.order_line
                           if not line.display_type and line.x_item_ref}
        created = updated = 0
        skipped = []
        used_costlines = set()
        for index, row in enumerate(rows):
            if index <= header:
                continue
            values_row = list(row)
            item = _text(self._cell(values_row, columns, "item"))
            if not item:
                continue
            bill_no = _bill_from_reference(item)
            if not bill_no:
                skipped.append((index + 1, "Item must begin with a numeric Bill No. such as 1.1."))
                continue
            item_key = item.casefold()
            raw_quantity = self._cell(values_row, columns, "quantity")
            quantity = _number(raw_quantity) or 1.0
            raw_rate_etb = self._cell(values_row, columns, "unit_rate_etb")
            raw_rate_foreign = self._cell(values_row, columns, "unit_rate_foreign")
            unit_rate_etb = _number(raw_rate_etb)
            if quantity <= 0:
                skipped.append((index + 1, "Qty must be greater than zero."))
                continue
            if unit_rate_etb < 0 or _number(raw_rate_foreign) < 0:
                skipped.append((index + 1, "Unit cost rates cannot be negative."))
                continue
            unit_rate_foreign = _number(raw_rate_foreign)
            description = _text(self._cell(values_row, columns, "description"))
            product_text = _text(self._cell(values_row, columns, "product"))
            boq_description = _text(self._cell(values_row, columns, "boq_description"))
            if not description and not product_text:
                skipped.append((index + 1, "Missing cost component description or product."))
                continue
            component_name = description or product_text or boq_description or item
            product = self._find_product(product_text)
            unit = _text(self._cell(values_row, columns, "unit"))
            boq_line = boq_by_item.get(item_key)
            uom = self.env["uom.uom"].search([("name", "=", unit)], limit=1) if unit else False
            item_description = boq_line.name if boq_line else (boq_description or description or item)
            imported_cost_type = _text(self._cell(values_row, columns, "cost_type")).casefold()
            cost_type_map = {
                "product": "materials", "inventory product": "materials", "material": "materials",
                "materials": "materials", "labor": "labour", "labour": "labour",
                "transportation": "transport", "transport": "transport",
                "equipment": "equipment", "service": "other", "other expense": "other",
                "other": "other", "installation": "installation", "subcontracting": "subcontracting",
            }
            existing_key = (item_key, component_name.strip().casefold(), product.id or 0)
            target = existing_by_key.get(existing_key)
            if not target:
                target = next((candidate for candidate in existing_by_item.get(item_key, [])
                               if candidate.id not in used_costlines
                               and not candidate.unit_rate and not candidate.unit_rate_etb
                               and candidate.sale_order_line_id == boq_line), False)
            vals = {
                "tender_id": tender.id,
                "item": item,
                "item_description": item_description,
                "bom_unit": unit,
                "bom_quantity": quantity,
                "unit_rate": unit_rate_foreign,
                "unit_rate_etb": unit_rate_etb,
                # Retain the old costing columns for compatibility with earlier
                # records and quotation roll-ups; the BOM rates above are now
                # the authoritative imported customer-facing rates.
                "rate": unit_rate_foreign,
                "quantity": quantity,
                "description": component_name,
                "product_id": product.id or False,
                "uom_id": uom.id if uom else (product.uom_id.id if product else False),
                "component_type": cost_type_map.get(imported_cost_type, "materials" if product else "other"),
            }
            if boq_line:
                vals["sale_order_line_id"] = boq_line.id
            if target:
                target.write(vals)
                updated += 1
            else:
                target = CostLine.create(vals)
                created += 1
            used_costlines.add(target.id)
            existing_by_item.setdefault(item_key, []).append(target)
            existing_by_key[existing_key] = target
        tender._sync_bill_summaries()
        if not finalize:
            return {"created": created, "updated": updated, "skipped": skipped}
        details = "\n".join("Row %s: %s" % item for item in skipped)
        message = _("BOM import complete. Created: %s\nUpdated: %s\nSummary Bills Created: %s\nSummary Bills Updated: %s\nSkipped: %s") % (
            created, updated, summary_result[0], summary_result[1], len(skipped))
        if details:
            message += "\n\n" + _("Skipped rows:") + "\n" + details
        self.write({"import_done": True, "result_message": message})
        self.tender_id.message_post(body=message.replace("\n", "<br/>"))
        return self._result_action()

    def _result_action(self):
        return {"type": "ir.actions.act_window", "res_model": self._name, "view_mode": "form",
                "res_id": self.id, "target": "new"}
