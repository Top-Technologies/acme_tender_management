# -*- coding: utf-8 -*-
import base64
import io
import re

from openpyxl import load_workbook
try:
    import xlrd
except ImportError:  # The Odoo Python environment normally includes xlrd.
    xlrd = None
from odoo import api, fields, models, _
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


class _RowsSheet:
    def __init__(self, rows):
        self.rows = rows

    def iter_rows(self, values_only=False):
        return iter(self.rows)


class _RowsWorkbook:
    def __init__(self, sheets):
        self._sheets = sheets
        self.sheetnames = list(sheets)

    def __getitem__(self, name):
        return _RowsSheet(self._sheets[name])


class TenderBoqImportColumn(models.TransientModel):
    _name = 'tender.boq.import.column'
    _description = 'Tender BOQ Import Column Mapping'
    _order = 'column_index'

    wizard_id = fields.Many2one('tender.boq.import.wizard', required=True, ondelete='cascade')
    column_index = fields.Integer(required=True)
    column_label = fields.Char(string='Source Column')
    target_field = fields.Selection([
        ('ignore', 'Ignore'), ('bill_no', 'Bill No.'), ('item_ref', 'Item Reference'),
        ('description', 'Description'), ('unit', 'Unit'), ('quantity', 'Quantity'),
        ('product_reference', 'Internal Product Reference'),
        ('currency', 'Currency by Row'), ('price_component', 'Price Component'),
    ], required=True, default='ignore')
    component_name = fields.Char(string='Component Name')
    currency_id = fields.Many2one('res.currency', string='Currency')
    price_basis = fields.Selection([('unit', 'Unit Price'), ('total', 'Line Total')], default='total')
    include_in_total = fields.Boolean(default=True, string='Include in Total', help='Clear for a breakdown column already included in another total.')
    build_component = fields.Boolean(string='Create BOM Component')
    component_type_id = fields.Many2one('tender.component.type', string='Component Type')
    stock_product_id = fields.Many2one('product.product', string='Stock Product',
                                       domain="[('type', '=', 'consu')]")
    use_boq_product = fields.Boolean(string='Use BOQ Internal Reference',
                                    help='Match each row by its exact internal product reference.')
    is_stock = fields.Boolean(related='component_type_id.is_stock')


class TenderBoqImportPreview(models.TransientModel):
    _name = 'tender.boq.import.preview'
    _description = 'Tender BOQ Import Preview'
    _order = 'row_number'

    wizard_id = fields.Many2one('tender.boq.import.wizard', required=True, ondelete='cascade')
    row_number = fields.Integer(string='Excel Row')
    item_ref = fields.Char(string='Item Ref.')
    description = fields.Char()
    quantity = fields.Float()
    amounts_by_currency = fields.Char()
    calculated_total = fields.Monetary(currency_field='currency_id', string='Calculated Total')
    calculated_etb = fields.Monetary(currency_field='currency_etb_id', string='ETB Equivalent')
    currency_id = fields.Many2one('res.currency')
    currency_etb_id = fields.Many2one('res.currency')
    warning = fields.Char()
    bom_preview = fields.Text(string='BOM Components')


class TenderBoqImportWizard(models.TransientModel):
    _name = "tender.boq.import.wizard"
    _description = "Import Tender BoQ Lines"

    tender_id = fields.Many2one("crm.lead", required=True, readonly=True)
    company_id = fields.Many2one(related='tender_id.company_id', readonly=True)
    partner_id = fields.Many2one(related='tender_id.partner_id', readonly=True)
    package_id = fields.Many2one('tender.boq.package', string='BOQ Package', required=True, readonly=True)
    template_type = fields.Selection(related='package_id.template_type', readonly=False, string='BOQ Template')
    import_type = fields.Selection([
        ("boq", "BOQ"),
        ("bom", "BOM"),
        ("summary", "Summary Bills"),
        ("complete", "Complete Workbook (BOQ, BOM and Summary Bills)"),
    ], string="Import", required=True, default="boq")
    file = fields.Binary(string="BoQ Excel File", required=True)
    filename = fields.Char(string="Filename")
    import_all_boq_sheets = fields.Boolean(
        string='Import all compatible BOQ worksheets', default=False,
        help='Automatically import each worksheet with recognizable BOQ item rows. Summary, installation and price-build helper sheets are skipped.',
    )
    allow_unresolved_prices = fields.Boolean(
        string='Import unresolved prices for review',
        help='Keep rows with broken or missing Excel calculations as unpriced components. '
             'Tender approval is blocked until each flagged component is reviewed.')
    result_message = fields.Text(readonly=True)
    import_done = fields.Boolean(readonly=True)
    mapping_profile_id = fields.Many2one(
        'tender.boq.import.profile', string='Saved Mapping',
        domain="[('active', '=', True), ('company_id', '=', company_id), '|', ('partner_id', '=', False), ('partner_id', '=', partner_id)]",
    )
    save_profile_name = fields.Char(string='Save Mapping As')
    sheet_name = fields.Char(
        string='BOQ Worksheet',
        help='Enter a worksheet name from the Available Worksheets list. Leave blank to auto-detect the first sheet with BOQ-like columns.',
    )
    available_sheets = fields.Char(string='Available Worksheets', compute='_compute_available_sheets')
    header_row = fields.Integer(string='Header Row', default=1, help='1-based row number containing column headings.')
    header_depth = fields.Integer(
        string='Header Rows', default=1,
        help='Combine this many rows starting at Header Row. Use 2 for grouped headings such as Foreign Portion / Unit Rate FOB.',
    )
    rate_date = fields.Date(string='Exchange Rate Date', default=fields.Date.context_today)
    rate_date_mode = fields.Selection([
        ('import_date', 'Date selected below'), ('tender_date', 'Tender submission date'),
    ], default='import_date', required=True)
    vat_handling = fields.Selection([
        ('exclusive', 'Source prices exclude VAT'), ('inclusive', 'Source prices include VAT; remove VAT before applying Odoo taxes'),
    ], default='exclusive', required=True)
    margin_handling = fields.Selection([
        ('none', 'Mapped prices as entered'), ('tender', 'Add configured tender margin'),
    ], default='none', required=True)
    default_currency_id = fields.Many2one('res.currency', string='Fallback Currency')
    column_mapping_ids = fields.One2many('tender.boq.import.column', 'wizard_id', string='Column Mapping')
    preview_line_ids = fields.One2many('tender.boq.import.preview', 'wizard_id', string='Preview')
    preview_done = fields.Boolean(default=False)
    preview_message = fields.Char(readonly=True)

    @api.model
    def default_get(self, fields_list):
        values = super().default_get(fields_list)
        package_id = values.get('package_id') or self.env.context.get('default_package_id')
        if package_id and 'import_all_boq_sheets' in fields_list:
            package = self.env['tender.boq.package'].browse(package_id)
            if package.template_type != 'custom':
                values['import_all_boq_sheets'] = True
        return values

    @api.depends('file', 'filename')
    def _compute_available_sheets(self):
        for wizard in self:
            wizard.available_sheets = ''
            if wizard.file:
                try:
                    wizard.available_sheets = ', '.join(wizard._load_workbook().sheetnames)
                except Exception:
                    pass

    @api.onchange('file', 'sheet_name', 'header_row', 'header_depth', 'rate_date', 'rate_date_mode',
                  'vat_handling', 'margin_handling', 'default_currency_id', 'mapping_profile_id', 'allow_unresolved_prices',
                  'column_mapping_ids')
    def _onchange_import_configuration(self):
        self.preview_done = False

    def _effective_rate_date(self):
        self.ensure_one()
        deadline = self.tender_id.x_submission_deadline
        return (fields.Date.to_date(deadline) if self.rate_date_mode == 'tender_date' and deadline
                else self.rate_date or fields.Date.context_today(self))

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
            if (self.filename or '').lower().endswith('.xls'):
                if not xlrd:
                    raise UserError(_('Legacy .xls files require the xlrd Python package. Save the workbook as .xlsx and retry.'))
                book = xlrd.open_workbook(file_contents=content)
                sheets = {}
                for sheet in book.sheets():
                    rows = []
                    for row_index in range(sheet.nrows):
                        rows.append(tuple(sheet.cell_value(row_index, col) for col in range(sheet.ncols)))
                    sheets[sheet.name] = rows
                return _RowsWorkbook(sheets)
            return load_workbook(io.BytesIO(content), data_only=True, read_only=True)
        except Exception as error:
            if isinstance(error, UserError):
                raise
            raise UserError(_("Unable to read the workbook. Upload a valid .xls or .xlsx file. %s") % error) from error

    @staticmethod
    def _column_letter(index):
        result = ''
        index += 1
        while index:
            index, rem = divmod(index - 1, 26)
            result = chr(65 + rem) + result
        return result

    @classmethod
    def _combined_header(cls, rows, start, depth, carry_portions=False):
        depth = max(1, min(int(depth or 1), 5))
        selected = rows[start:start + depth]
        width = max((len(row) for row in selected), default=0)
        labels = []
        parent = ''
        for column in range(width):
            parts = []
            for row_index, row in enumerate(selected):
                value = _text(row[column]) if column < len(row) else ''
                if row_index == 0:
                    if value:
                        parent = value if 'portion' in cls._header_key(value) else ''
                    elif carry_portions and parent and len(selected) > 1:
                        value = parent
                if value and (not parts or cls._header_key(value) != cls._header_key(parts[-1])):
                    parts.append(value)
            labels.append(' / '.join(parts))
        return labels

    @classmethod
    def _guess_header_depth(cls, rows, start):
        """Detect a second band of grouped price headings without assuming a template."""
        if start + 1 >= len(rows):
            return 1
        parent = rows[start]
        child = rows[start + 1]
        child_labels = [cls._header_key(value) for value in child if _text(value)]
        subheading_terms = ('unit', 'rate', 'price', 'total', 'amount', 'freight', 'fob', 'insurance', 'currency')
        subheading_hits = sum(any(term in label for term in subheading_terms) for label in child_labels)
        parent_has_grouped_blanks = any(
            _text(parent[index]) and index + 1 < len(parent) and not _text(parent[index + 1])
            for index in range(len(parent))
        )
        child_is_data = any(isinstance(value, (int, float)) for value in child)
        return 2 if subheading_hits >= 2 and parent_has_grouped_blanks and not child_is_data else 1

    def _currency_from_header(self, label):
        key = self._header_key(label)
        aliases = {'ETB': ('etb', 'birr', 'br'), 'USD': ('usd', 'us dollar'), 'EUR': ('eur', 'euro'),
                   'GBP': ('gbp', 'pound'), 'AED': ('aed',), 'CNY': ('cny', 'rmb'), 'JPY': ('jpy',)}
        for code, words in aliases.items():
            if any(re.search(r'\b%s\b' % re.escape(word), key) for word in words):
                currency = self.env['res.currency'].with_context(active_test=False).search([('name', '=', code)], limit=1)
                if currency:
                    return currency
        return self.default_currency_id or self.tender_id.currency_id

    def _apply_template_columns(self, lines):
        """Select price drivers explicitly; totals and their breakdown must never both count."""
        template = self.template_type
        if template == 'custom' or self.mapping_profile_id:
            return
        price_lines = [line for line in lines if line['target_field'] == 'price_component']
        selected = 0
        for line in price_lines:
            key = self._header_key(line['column_label'])
            line['component_name'] = line['column_label']
            unit = any(term in key for term in ('unit price', 'unit rate', 'price per', 'rate per'))
            total = any(term in key for term in ('total price', 'total amount', 'total freight'))
            foreign = any(term in key for term in ('usd', 'eur', 'euro', 'foreign'))
            local = any(term in key for term in ('etb', 'birr', 'local'))
            use = False
            if template == 'option1':
                use = unit and local
            elif template == 'option2':
                use = (total and ('fob' in key or 'freight' in key or local)) and not ('foreign portion' in key and local)
            elif template == 'option3':
                use = total and ('total price foreign' in key or 'total local price' in key
                                  or 'total price local' in key or 'total foreign price' in key)
                # General items use standalone Euro / Birr columns.
                use = use or key in ('euro', 'eur', 'birr', 'etb')
            elif template == 'option4':
                use = unit and (foreign or local)
            line['include_in_total'] = bool(use)
            if use:
                selected += 1
                line['price_basis'] = 'unit' if unit else 'total'
                line['component_name'] = line['column_label']
                currency = self._currency_from_header(line['column_label'])
                line['currency_id'] = currency.id if currency else False
            if template == 'option3':
                code = 'EUR' if 'carriage' in key or 'freight' in key else (
                    'ETB' if any(word in key for word in ('insurance', 'transport', 'customs')) else False)
                if code:
                    line['currency_id'] = self.env['res.currency'].with_context(active_test=False).search(
                        [('name', '=', code)], limit=1).id
        if not selected and template in ('option1', 'option3', 'option4'):
            alternate = template == 'option3' and any(
                'unit price' in self._header_key(line['column_label'])
                and re.search(r'\b\d+\s+\d+\s+\d+\b', self._header_key(line['column_label']))
                for line in price_lines)
            if alternate:
                for line in price_lines:
                    key = self._header_key(line['column_label'])
                    role = self._template_component_role(line['column_label'])
                    line['include_in_total'] = role in ('foreign_unit_total', 'transport_unit')
                    line['price_basis'] = 'unit' if role != 'input' else line['price_basis']
                    line['component_name'] = line['column_label']
                selected = sum(bool(line['include_in_total']) for line in price_lines)
        if not selected and template in ('option1', 'option3', 'option4'):
            # Some detail sheets contain only unit prices or only final amounts.
            # Choose one basis per currency, preferring unit prices when available.
            chosen = {}
            for line in price_lines:
                key = self._header_key(line['column_label'])
                if not any(word in key for word in ('price', 'rate', 'amount', 'euro', 'birr')):
                    continue
                currency = line.get('currency_id') or 0
                unit = 'unit price' in key or 'unit rate' in key
                if currency not in chosen or unit:
                    chosen[currency] = (line, unit)
            for line, unit in chosen.values():
                line.update({'include_in_total': True, 'price_basis': 'unit' if unit else 'total',
                             'component_name': line['column_label']})
                selected += 1
        if price_lines and not selected:
            raise UserError(_('The selected template does not match these price headings. Choose Custom / Existing Mapping and review the columns.'))

    def _template_component_role(self, name):
        if self.template_type != 'option3':
            return 'input'
        key = self._header_key(name)
        if re.search(r'unit price.*\b\d+\s+\d+\s+\d+\b', key):
            return 'foreign_unit_total'
        if 'unit price fob' in key or 'fob unit price' in key:
            return 'fob_unit'
        if 'cost of inland transport' in key:
            return 'transport_unit'
        if 'inland transport' in key:
            return 'transport'
        if 'carriage' in key and any(code in key for code in ('usd', 'euro', 'eur')):
            return 'freight_unit'
        if 'insurance' in key and any(code in key for code in ('usd', 'euro', 'eur')):
            return 'insurance_unit'
        if 'carriage' in key:
            return 'freight_unit'
        if 'insurance' in key:
            return 'insurance_unit'
        if 'total price foreign' in key or 'total foreign price' in key:
            return 'foreign_total'
        if 'total local price' in key or 'total price local' in key:
            return 'local_total'
        if 'fob' in key and ('unit price' in key or 'unit rate' in key):
            return 'fob_unit'
        if 'fob' in key and 'total' in key:
            return 'fob_total'
        for word, role in (('carriage', 'freight'), ('freight', 'freight'), ('insurance', 'insurance'),
                           ('transport', 'transport'), ('customs', 'customs')):
            if word in key:
                return role
        return 'input'

    def action_analyze_workbook(self):
        self.ensure_one()
        workbook = self._load_workbook()
        if not workbook.sheetnames:
            raise UserError(_('The workbook has no worksheets.'))
        rows_by_sheet = {name: list(workbook[name].iter_rows(values_only=True)) for name in workbook.sheetnames}
        sheet_name = self.sheet_name if self.sheet_name in rows_by_sheet else False
        if not sheet_name and self.mapping_profile_id and self.mapping_profile_id.sheet_name in rows_by_sheet:
            sheet_name = self.mapping_profile_id.sheet_name
            self.header_row = self.mapping_profile_id.header_row or self.header_row
            self.header_depth = self.mapping_profile_id.header_depth or 1
        aliases = {
            'bill_no': ('bill', 'bill no', 'bill number', 'bill nr', 'lot bill'),
            'item_ref': ('item reference', 'item ref', 'item no', 'item number', 'item', 'reference', 'ref', 'no', 'no.', 's/n', 'serial no', 'line no'),
            'description': ('description', 'item description', 'item description of work', 'description of work', 'work description', 'particulars', 'goods description', 'specification'),
            'unit': ('unit', 'uom', 'unit of measure', 'unit of measurement'),
            'quantity': ('quantity', 'qty', 'qty.', 'quantity of goods', 'no of items'),
            'product_reference': ('internal product reference', 'internal reference', 'product reference', 'product code', 'default code', 'sku'),
            'currency': ('currency', 'currency code', 'price currency', 'ccy'),
        }
        if not sheet_name:
            # Customer workbooks often contain helper tabs (summaries, price
            # build-ups, installation schedules) before the actual BOQ tabs.
            # Select the sheet with the most plausible item rows instead of
            # stopping at the first tab that happens to contain Description
            # and Qty headings.
            candidates = []
            for candidate in workbook.sheetnames:
                rows = rows_by_sheet[candidate]
                for header_idx, row in enumerate(rows[:35]):
                    labels = [self._header_key(v) for v in row]
                    desc = any(x and ('description' in x or 'particulars' in x) for x in labels)
                    qty = any(x in ('qty', 'quantity') or x.startswith(('qty ', 'quantity ')) for x in labels)
                    if desc and qty and not any(x in ('summary', 'grand total') for x in labels):
                        desc_idx = next((i for i, value in enumerate(labels)
                                         if 'description' in value or 'particulars' in value), None)
                        qty_idx = next((i for i, value in enumerate(labels)
                                        if value in ('qty', 'quantity')
                                        or value.startswith(('qty ', 'quantity '))), None)
                        detail_count = 0
                        for data_row in rows[header_idx + 1:]:
                            description = _text(data_row[desc_idx]) if desc_idx is not None and desc_idx < len(data_row) else ''
                            quantity = _number(data_row[qty_idx]) if qty_idx is not None and qty_idx < len(data_row) else 0
                            if (description and quantity > 0
                                    and not re.match(r'^(grand\s+total|sub\s*total|total|vat|tax)\b', description, re.I)):
                                detail_count += 1
                        if detail_count:
                            candidates.append((detail_count, candidate, header_idx))
                        break
            if candidates:
                _count, sheet_name, selected_header = max(candidates, key=lambda item: (item[0], item[1]))
                self.header_row = selected_header + 1
                self.header_depth = self._guess_header_depth(rows_by_sheet[sheet_name], selected_header)
        sheet_name = sheet_name or workbook.sheetnames[0]
        rows = rows_by_sheet[sheet_name]
        header_index = max(0, min((self.header_row or 1) - 1, max(0, len(rows) - 1)))
        header_depth = max(1, min(self.header_depth or 1, 5))
        header = self._combined_header(rows, header_index, header_depth, self.template_type != 'custom') if rows else []
        # The chosen row must contain both required headings. A title or note
        # can contain the word "Description" by itself; treating that as a
        # valid header prevented the actual column heading row from being found.
        def has_description_heading(values):
            return any(
                'description' in self._header_key(value)
                or 'particulars' in self._header_key(value)
                or self._header_key(value) == 'specification'
                for value in values
            )

        def has_quantity_heading(values):
            return any(
                self._header_key(value) in ('qty', 'quantity')
                or self._header_key(value).startswith(('qty ', 'quantity '))
                for value in values
            )

        # Auto-select a recognizable heading row when the current default row
        # does not contain both required columns.
        if rows and not (has_description_heading(header) and has_quantity_heading(header)):
            for idx, row in enumerate(rows[:35]):
                labels = [self._header_key(v) for v in row]
                if has_description_heading(labels) and has_quantity_heading(labels):
                    header_index = idx
                    header_depth = self._guess_header_depth(rows, idx)
                    header = self._combined_header(rows, idx, header_depth, self.template_type != 'custom')
                    self.header_row, self.header_depth = idx + 1, header_depth
                    break
        self.column_mapping_ids.unlink()
        profile = self.mapping_profile_id
        profile_map = profile.mapping_json or [] if profile else []
        new_lines = []
        for idx, value in enumerate(header):
            label = _text(value) or self._column_letter(idx)
            key = self._header_key(label)
            mapped = next((x for x in profile_map if self._header_key(x.get('column_label')) == key), None)
            target = mapped.get('target_field') if mapped else 'ignore'
            if not mapped:
                # Customer templates commonly expand the label (for example,
                # "Item Description of Work" or "Brief Description"). Treat
                # any description heading as the BOQ description column.
                if key.startswith(('unit price', 'unit rate', 'price per', 'rate per')):
                    target = 'price_component'
                elif 'description' in key or 'particulars' in key:
                    target = 'description'
                for field_name, options in aliases.items():
                    if target != 'ignore':
                        break
                    option_keys = {self._header_key(x) for x in options}
                    if key in option_keys or any(
                        len(option) >= 4 and (key.startswith(option + ' ') or key.endswith(' ' + option))
                        for option in option_keys
                    ):
                        target = field_name
                        break
                if target == 'ignore' and any(word in key for word in (
                    'price', 'rate', 'amount', 'total', 'cost', 'foreign', 'local',
                    'etb', 'birr', 'br', 'usd', 'eur', 'euro', 'gbp', 'pound',
                    'aed', 'cny', 'rmb', 'jpy', 'yen', 'currency',
                )):
                    target = 'price_component'
            currency = self.env['res.currency'].browse(mapped.get('currency_id')) if mapped and mapped.get('currency_id') else (
                self._currency_from_header(label) if target == 'price_component' else self.env['res.currency'])
            component = (mapped.get('component_name') if mapped else '') or re.sub(r'\b(unit|rate|price|total|amount|etb|birr|br|usd|eur|gbp|foreign|local|cost)\b', '', key).strip().title() or 'BOQ Price'
            basis = mapped.get('price_basis') if mapped else ('unit' if any(w in key for w in ('unit rate', 'unit price', 'rate per', 'price per')) else 'total')
            new_lines.append((0, 0, {
                'column_index': idx, 'column_label': label, 'target_field': target,
                'component_name': component if target == 'price_component' else False,
                'currency_id': currency.id if currency else False, 'price_basis': basis,
                'include_in_total': mapped.get('include_in_total', True) if mapped else True,
                'build_component': mapped.get('build_component', False) if mapped else False,
                'component_type_id': mapped.get('component_type_id', False) if mapped else False,
                'stock_product_id': mapped.get('stock_product_id', False) if mapped else False,
                'use_boq_product': mapped.get('use_boq_product', False) if mapped else False,
            }))
        # Some schedules show both detailed costs and final foreign/local
        # totals. Keep the detail columns, with only the totals contributing.
        if not profile_map:
            price_lines = [item[2] for item in new_lines if item[2]['target_field'] == 'price_component']
            total_keys = ('total price foreign', 'total foreign price', 'total local price', 'total price local')
            if any(any(key in self._header_key(line['column_label']) for key in total_keys) for line in price_lines):
                for line in price_lines:
                    line['include_in_total'] = any(key in self._header_key(line['column_label']) for key in total_keys)
        if not profile_map:
            self._apply_template_columns([item[2] for item in new_lines])
        values = {'sheet_name': sheet_name, 'header_row': header_index + 1, 'header_depth': header_depth,
                  'column_mapping_ids': [(5, 0, 0)] + new_lines, 'preview_done': False,
                  'preview_line_ids': [(5, 0, 0)]}
        if profile:
            values.update({'rate_date_mode': profile.rate_date_mode, 'vat_handling': profile.vat_handling,
                           'margin_handling': profile.margin_handling, 'default_currency_id': profile.currency_id.id})
        self.write(values)
        return self._result_action()

    def action_load_profile(self):
        self.ensure_one()
        if not self.mapping_profile_id:
            raise UserError(_('Select a saved mapping first.'))
        self.write({'sheet_name': self.mapping_profile_id.sheet_name, 'header_row': self.mapping_profile_id.header_row,
                    'header_depth': self.mapping_profile_id.header_depth or 1,
                    'rate_date_mode': self.mapping_profile_id.rate_date_mode, 'vat_handling': self.mapping_profile_id.vat_handling,
                    'margin_handling': self.mapping_profile_id.margin_handling,
                    'default_currency_id': self.mapping_profile_id.currency_id.id})
        return self.action_analyze_workbook()

    def _mapping_json(self):
        return [{
            'column_index': row.column_index, 'column_label': row.column_label, 'target_field': row.target_field,
            'component_name': row.component_name, 'currency_id': row.currency_id.id or False,
            'price_basis': row.price_basis, 'include_in_total': row.include_in_total,
            'build_component': row.build_component, 'component_type_id': row.component_type_id.id or False,
            'stock_product_id': row.stock_product_id.id or False, 'use_boq_product': row.use_boq_product,
        } for row in self.column_mapping_ids]

    def action_save_profile(self):
        self.ensure_one()
        if not (self.env.is_superuser() or self.env.user._is_admin()
                or self.env.user.has_group('acme_tender_management.group_tender_manager')):
            raise UserError(_('Only Tender Managers can save import mappings.'))
        if not self.save_profile_name:
            raise UserError(_('Enter a name for this mapping profile.'))
        vals = {'name': self.save_profile_name, 'company_id': self.env.company.id,
                'partner_id': self.tender_id.partner_id.id, 'sheet_name': self.sheet_name,
                'header_row': self.header_row, 'header_depth': self.header_depth or 1,
                'mapping_json': self._mapping_json(),
                'currency_id': self.default_currency_id.id, 'rate_date_mode': self.rate_date_mode,
                'vat_handling': self.vat_handling, 'margin_handling': self.margin_handling}
        if self.mapping_profile_id:
            self.mapping_profile_id.write(vals)
        else:
            profile = self.env['tender.boq.import.profile'].create(vals)
            self.mapping_profile_id = profile
        self.preview_done = False
        return self._result_action()

    def _mapped_rows(self, limit=None):
        self.ensure_one()
        if not self.sheet_name or not self.column_mapping_ids:
            raise UserError(_('Analyze the workbook and map its columns before previewing.'))
        workbook = self._load_workbook()
        rows = list(workbook[self.sheet_name].iter_rows(values_only=True))
        header_index = (self.header_row or 1) - 1
        header_depth = max(1, min(self.header_depth or 1, 5))
        target_order = self.package_id.current_order_id
        order_currency = target_order.currency_id if target_order else (self.tender_id.currency_id or self.env.company.currency_id)
        margin_percent = target_order.x_tender_margin_percent if target_order else 0.0
        etb = self.env['res.currency'].with_context(active_test=False).search([('name', '=', 'ETB')], limit=1)
        submission_deadline = self.tender_id.x_submission_deadline
        rate_date = fields.Date.to_date(submission_deadline) if self.rate_date_mode == 'tender_date' and submission_deadline else self.rate_date or fields.Date.context_today(self)
        company = target_order.company_id if target_order else self.env.company
        line_maps = {m.column_index: m for m in self.column_mapping_ids}
        formula_workbook = False
        if self.filename and self.filename.lower().endswith('.xlsx'):
            try:
                formula_workbook = load_workbook(io.BytesIO(base64.b64decode(self.file)), data_only=False, read_only=True)
            except Exception:
                formula_workbook = False
        formula_rows = iter(formula_workbook[self.sheet_name].iter_rows(values_only=True)) if formula_workbook else iter(())
        if not any(m.target_field == 'description' for m in line_maps.values()) or not any(m.target_field == 'quantity' for m in line_maps.values()):
            raise UserError(_('Map at least Description and Quantity.'))
        output, warnings = [], []
        current_bill = False
        sheet_bill_match = re.search(
            r'\b(?:bill\s*(?:no\.?|number)?|bl|lot)\s*[-._ ]*(\d+[a-z]?)\b',
            self.sheet_name or '', re.I,
        )
        sheet_bill = sheet_bill_match.group(1).upper() if sheet_bill_match else False
        civil_match = re.search(r'\bbl\s*(\d+)\s*cw\b', self.sheet_name or '', re.I)
        if civil_match:
            sheet_bill = civil_match.group(1)
        if self.template_type == 'option3' and self.sheet_name.strip().casefold() == 'g items':
            sheet_bill = '1'
        seen = set()
        for row_index, raw in enumerate(rows):
            formula_row = next(formula_rows, ())
            if row_index < header_index + header_depth:
                continue
            row = list(raw)
            get = lambda field: next((row[m.column_index] for m in line_maps.values() if m.target_field == field and m.column_index < len(row)), None)
            description = _text(get('description'))
            ref = _text(get('item_ref'))
            fallback_bill = sheet_bill or str(workbook.sheetnames.index(self.sheet_name) + 1)
            bill = _bill_number(get('bill_no')) or current_bill or sheet_bill or _bill_from_reference(ref) or fallback_bill
            heading = ' '.join(_text(v) for v in row if v is not None)
            bill_heading = re.search(r'\bBILL\s*(\d+)\b', heading, re.I)
            if bill_heading and not description:
                current_bill = bill_heading.group(1)
                continue
            if not description or re.match(r'^(grand\s+total|sub\s*total|total|vat|tax)\b', description, re.I):
                continue
            quantity = _number(get('quantity'))
            if quantity <= 0:
                continue
            if not bill:
                bill = '1'
            if ref.isdigit():
                ref = '%s.%s' % (bill, ref)
            if not ref:
                ref = '%s.%s' % (bill, len(output) + 1)
            if self.template_type != 'custom' and civil_match:
                ref = '%s.CW.%s' % (sheet_bill, ref)
            elif self.template_type != 'custom' and sheet_bill and not ref.casefold().startswith(sheet_bill.casefold() + '.'):
                ref = '%s.%s' % (sheet_bill, ref)
            key = _reference_key(ref)
            if key in seen:
                warnings.append('Duplicate reference %s at row %s' % (ref, row_index + 1))
                continue
            seen.add(key)
            component_groups = {}
            row_currency_value = _text(get('currency')).upper()
            for mapping in line_maps.values():
                if mapping.target_field != 'price_component' or mapping.column_index >= len(row):
                    continue
                raw_value = row[mapping.column_index]
                formula_value = formula_row[mapping.column_index] if mapping.column_index < len(formula_row) else False
                unresolved = False
                role = self._template_component_role(mapping.component_name or mapping.column_label)
                tracked = mapping.include_in_total or role in (
                    'fob_unit', 'fob_total', 'freight_unit', 'insurance_unit', 'freight', 'insurance',
                    'transport', 'customs', 'foreign_unit_total', 'foreign_total', 'local_total', 'transport_unit')
                if raw_value in (None, '') and isinstance(formula_value, str) and formula_value.startswith('='):
                    if tracked and self.allow_unresolved_prices:
                        unresolved = True
                        raw_value = 0.0
                        warnings.append('Unresolved source price at row %s, column %s' % (row_index + 1, mapping.column_label))
                    elif mapping.include_in_total:
                        warnings.append('Formula in %s has no cached result at row %s; open and save the source workbook in Excel before importing.' % (mapping.column_label, row_index + 1))
                    if not unresolved:
                        continue
                if raw_value in (None, ''):
                    continue
                if isinstance(raw_value, str) and raw_value.startswith('#'):
                    if tracked and self.allow_unresolved_prices:
                        unresolved = True
                        raw_value = 0.0
                        warnings.append('Unresolved source price at row %s, column %s' % (row_index + 1, mapping.column_label))
                    elif mapping.include_in_total:
                        warnings.append('Excel calculation error %s at row %s, column %s' % (raw_value, row_index + 1, mapping.column_label))
                    if not unresolved:
                        continue
                currency = mapping.currency_id
                if not currency and row_currency_value:
                    currency = self.env['res.currency'].with_context(active_test=False).search([('name', '=', row_currency_value)], limit=1)
                    if not currency:
                        currency = self._currency_from_header(row_currency_value)
                currency = currency or self.default_currency_id or self.tender_id.currency_id
                if not currency:
                    warnings.append('No currency configured for %s at row %s' % (mapping.column_label, row_index + 1))
                    continue
                group = (mapping.component_name or 'BOQ Price', currency.id, mapping.include_in_total)
                data = component_groups.setdefault(group, {'name': group[0], 'currency': currency, 'unit': None, 'total': None, 'column': [], 'formula': [], 'included': mapping.include_in_total})
                data['unresolved'] = data.get('unresolved', False) or unresolved
                value = _number(raw_value)
                if mapping.price_basis == 'unit':
                    data['unit'] = value
                else:
                    data['total'] = value
                data['column'].append(mapping.column_label)
                if isinstance(formula_value, str) and formula_value.startswith('='):
                    data['formula'].append(formula_value)
            values = []
            total_order = total_etb = 0.0
            for data in component_groups.values():
                source_total = data['total'] if data['total'] is not None else (data['unit'] or 0.0) * quantity
                if data['total'] is not None and data['unit'] is not None and abs(data['total'] - data['unit'] * quantity) > max(0.01, abs(data['total']) * 0.01):
                    warnings.append('Unit × quantity does not match line total at row %s (%s)' % (row_index + 1, data['name']))
                net = source_total
                if self.vat_handling == 'inclusive':
                    vat_rate = self.tender_id.x_boq_vat_rate or 0.0
                    net = net / (1.0 + vat_rate / 100.0) if vat_rate else net
                if self.margin_handling == 'tender':
                    net *= 1.0 + ((margin_percent or 0.0) / 100.0)
                order_value = data['currency']._convert(net, order_currency, company, rate_date) if order_currency and data['currency'] != order_currency else net
                etb_value = data['currency']._convert(net, etb, company, rate_date) if etb and data['currency'] != etb else net
                if data['included']:
                    total_order += order_value
                    total_etb += etb_value
                values.append({'name': data['name'], 'currency': data['currency'], 'source_amount': source_total,
                               'amount': net, 'unit': data['unit'], 'total': data['total'],
                               'source_column': ', '.join(data['column']), 'rate_date': rate_date,
                               'source_formula': '; '.join(data['formula']),
                               'order_amount': order_value, 'etb_amount': etb_value, 'included': data['included'],
                               'unresolved': data.get('unresolved', False)})
            source_columns = []
            for index in range(max(len(row), len(formula_row))):
                mapping = line_maps.get(index)
                value = row[index] if index < len(row) else None
                formula = formula_row[index] if index < len(formula_row) else None
                source_columns.append({
                    'column': self._column_letter(index),
                    'heading': mapping.column_label if mapping else self._column_letter(index),
                    'value': value if isinstance(value, (str, int, float, bool)) or value is None else str(value),
                    'formula': formula if isinstance(formula, str) and formula.startswith('=') else '',
                })
            output.append({'excel_row': row_index + 1, 'item_ref': ref, 'bill_no': bill, 'description': description,
                           'unit': _text(get('unit')), 'quantity': quantity, 'components': values,
                           'product_reference': _text(get('product_reference')),
                           'source_columns': source_columns,
                           'total_order': total_order, 'total_etb': total_etb,
                           'amounts': '; '.join('%s %.2f' % (v['currency'].name, v['amount']) for v in values)})
            if limit and len(output) >= limit:
                break
        return output, warnings, order_currency, etb, rate_date

    def _mapped_bom_values(self, row, rate_date, cache):
        """Build only explicitly selected cost drivers; never sum a total and its breakdown implicitly."""
        values, errors, used = [], [], set()
        company = self.tender_id.company_id or self.env.company
        for mapping in self.column_mapping_ids.filtered('build_component'):
            label = mapping.column_label
            if mapping.target_field != 'price_component' or not mapping.component_type_id:
                errors.append(_('Choose a component type for price column %s.') % label)
                continue
            matches = [component for component in row['components']
                       if label == component['source_column'] or label in component['source_column'].split(', ')]
            if len(matches) != 1:
                errors.append(_('Row %s: no unique value for %s.') % (row['excel_row'], label))
                continue
            component = matches[0]
            key = component['source_column']
            if key in used:
                errors.append(_('Map only one column per cost driver: %s.') % key)
                continue
            used.add(key)
            currency = component['currency']
            quantity = row['quantity'] if mapping.price_basis == 'unit' else 1.0
            product = self.env['product.product']
            purchase = {}
            if mapping.component_type_id.is_stock:
                product = mapping.stock_product_id
                if mapping.use_boq_product:
                    product = self._find_product(row['product_reference'], reference_only=True)
                if not product:
                    errors.append(_('Row %s: select an Inventory product for %s.') % (row['excel_row'], label))
                    continue
                if product.type != 'consu' or (product.company_id and product.company_id != company):
                    errors.append(_('Row %s: select a goods product available to the tender company.') % row['excel_row'])
                    continue
                cache_key = (product.id, currency.id, company.id)
                if cache_key not in cache:
                    cache[cache_key] = self.env['tender.costline']._stock_reference_values(
                        product, company, currency, rate_date)
                purchase = cache[cache_key]
                if not purchase.get('vendor_priceinfo_id'):
                    errors.append(_('Row %s: no applicable vendor price for %s.') % (row['excel_row'], product.display_name))
                    continue
                rate = purchase['rate']
            else:
                if component.get('unresolved'):
                    errors.append(_('Row %s: resolve the source price for %s.') % (row['excel_row'], label))
                    continue
                rate = (component['unit'] if mapping.price_basis == 'unit' and component['unit'] is not None
                        else component['source_amount'] / quantity if quantity else 0.0)
                if self.vat_handling == 'inclusive':
                    rate /= 1 + (self.tender_id.x_boq_vat_rate or 0.0) / 100
            vals = {
                'description': mapping.component_name or label,
                'component_type_id': mapping.component_type_id.id, 'product_id': product.id or False,
                'bom_quantity': quantity, 'input_currency_id': currency.id,
                'rate': rate, 'unit_rate': rate, 'import_component_key': key, 'rate_date': rate_date,
            }
            if purchase:
                vals.update({name: value for name, value in purchase.items() if name != 'rate'})
            values.append(vals)
        return values, errors

    def action_preview(self):
        self.ensure_one()
        rows, warnings, order_currency, etb, _rate_date = self._mapped_rows(limit=100)
        if self.column_mapping_ids.filtered('build_component'):
            self.import_all_boq_sheets = False
        self.preview_line_ids.unlink()
        vals = []
        cache = {}
        for row in rows:
            bom, errors = self._mapped_bom_values(row, rate_date=_rate_date, cache=cache)
            total_order, total_etb = row['total_order'], row['total_etb']
            if bom and etb:
                company = self.tender_id.company_id or self.env.company
                rate_date = _rate_date
                total_etb = sum(self.env['res.currency'].browse(v['input_currency_id'])._convert(
                    v['unit_rate'] * v['bom_quantity'], etb, company, rate_date
                ) for v in bom)
                total_order = etb._convert(total_etb, order_currency, company, rate_date) if order_currency else total_etb
                total_order *= 1 + (self.package_id.current_order_id.x_tender_margin_percent or 0.0) / 100
            vals.append((0, 0, {'row_number': row['excel_row'], 'item_ref': row['item_ref'],
                'description': row['description'], 'quantity': row['quantity'], 'amounts_by_currency': row['amounts'],
                'calculated_total': total_order, 'currency_id': order_currency.id if order_currency else False,
                'calculated_etb': total_etb, 'currency_etb_id': etb.id if etb else (order_currency.id if order_currency else False),
                'warning': '; '.join(errors),
                'bom_preview': '\n'.join('%s: %.4f × %.4f (%s)' % (
                    self.env['tender.component.type'].browse(v['component_type_id']).display_name,
                    v['bom_quantity'], v['unit_rate'], self.env['res.currency'].browse(v['input_currency_id']).name
                ) for v in bom)}))
        message = _('%s BOQ lines previewed.') % len(rows)
        if warnings:
            message += ' ' + _('%s calculation or duplicate warnings; inspect source rows before importing.') % len(warnings)
        if any(value[2].get('warning') for value in vals):
            message += ' ' + _('Some BOM mappings need attention before import.')
        self.write({'preview_line_ids': vals, 'preview_done': bool(rows), 'preview_message': message})
        return self._result_action()

    def _action_import_mapped_boq(self):
        self.ensure_one()
        if not self.preview_done:
            raise UserError(_('Preview the mapped BOQ and calculations before importing.'))
        rows, warnings, order_currency, etb, rate_date = self._mapped_rows()
        blocking_warnings = [warning for warning in warnings if 'no cached result' in warning or 'Excel calculation error' in warning]
        if blocking_warnings:
            raise UserError(_('Resolve formula or Excel errors in the source workbook before importing:\n%s') % '\n'.join(blocking_warnings[:20]))
        if not rows:
            raise UserError(_('No valid BOQ lines were found with the current mapping.'))
        bom_by_row, bom_errors, cache = {}, [], {}
        for row in rows:
            bom, errors = self._mapped_bom_values(row, rate_date, cache)
            bom_by_row[row['excel_row']] = bom
            bom_errors.extend(errors)
        if bom_errors:
            raise UserError(_('Resolve the BOM mapping before importing:\n%s') % '\n'.join(bom_errors[:20]))
        order = self._get_target_order()
        import_file = self.env['tender.boq.import.file'].create({
            'tender_id': self.tender_id.id, 'filename': self.filename or 'BOQ.xlsx', 'file': self.file,
            'profile_id': self.mapping_profile_id.id or False, 'worksheet_name': self.sheet_name,
            'header_row': self.header_row, 'header_depth': self.header_depth or 1,
            'mapping_json': self._mapping_json(), 'rate_date': rate_date,
            'vat_handling': self.vat_handling, 'margin_handling': self.margin_handling,
            'calculation_summary': {'line_count': len(rows), 'warning_count': len(warnings),
                                    'source_currencies': list({c['currency'].name for row in rows for c in row['components']})},
        })
        existing_by_ref = {}
        for line in order.order_line.filtered(lambda l: not l.display_type and l.x_item_ref):
            existing_by_ref.setdefault(_reference_key(line.x_item_ref), line)
        Uom = self.env['uom.uom']
        default_uom = self.env.ref('uom.product_uom_unit', raise_if_not_found=False)
        created = updated = 0
        for row in rows:
            product = self._find_product(row['product_reference'], reference_only=True)
            uom = Uom.search([('name', '=', row['unit'])], limit=1) if row['unit'] else self.env['uom.uom']
            uom = uom or product.uom_id or default_uom
            category = self._find_category(row['bill_no'], '', order)
            amount = sum(component['order_amount'] for component in row['components'] if component['included'])
            unit_rate = amount / row['quantity'] if row['quantity'] else 0.0
            source_data = {
                'filename': self.filename, 'worksheet': self.sheet_name, 'excel_row': row['excel_row'],
                'rate_date': str(rate_date), 'vat_handling': self.vat_handling, 'margin_handling': self.margin_handling,
                'amounts_by_currency': row['amounts'], 'calculated_order_currency_total': amount,
                'calculated_etb_total': row['total_etb'],
                'source_columns': row['source_columns'],
                'components': [{'name': item['name'], 'source_column': item['source_column'],
                    'source_formula': item['source_formula'], 'currency': item['currency'].name,
                    'source_amount': item['source_amount'], 'amount_after_rules': item['amount'],
                    'included_in_total': item['included'],
                    'order_currency_amount': item['order_amount'], 'etb_amount': item['etb_amount']}
                    for item in row['components']],
            }
            values = {'order_id': order.id, 'x_item_ref': row['item_ref'], 'x_bill_no': row['bill_no'],
                      'x_bill_category_id': category.id if category else False, 'name': row['description'],
                      'product_id': product.id or False, 'x_boq_product_reference': row['product_reference'],
                      'product_uom_id': uom.id if uom else False,
                      'product_uom_qty': row['quantity'], 'price_unit': unit_rate, 'x_boq_unit_rate': unit_rate,
                      'x_boq_last_import_file_id': import_file.id, 'x_boq_import_source_data': source_data}
            key = _reference_key(row['item_ref'])
            line = existing_by_ref.get(key)
            if line:
                line.with_context(preserve_boq_unit_rate=True).write(values)
                line.x_boq_price_component_ids.filtered('import_file_id').unlink()
                updated += 1
            else:
                values['x_boq_import_file_id'] = import_file.id
                line = self.env['sale.order.line'].with_context(preserve_boq_unit_rate=True).create(values)
                existing_by_ref[key] = line
                created += 1
            component_vals = []
            for sequence, component in enumerate(row['components'], 10):
                currency = component['currency']
                source_amount = component['source_amount']
                adjusted = component['amount']
                etb_value = component['etb_amount']
                component_vals.append({
                    'sale_order_line_id': line.id, 'sequence': sequence, 'name': component['name'],
                    'source_column': component['source_column'], 'source_unit_value': component['unit'] or 0.0,
                    'source_formula': component['source_formula'],
                    'source_total_value': component['total'] or 0.0,
                    'source_basis': 'total' if component['total'] is not None else 'unit',
                    'included_in_total': component['included'],
                    'source_currency_id': currency.id, 'source_amount': source_amount,
                    'amount': adjusted, 'amount_order_currency': component['order_amount'],
                    'amount_etb': etb_value, 'rate_date': rate_date,
                    'exchange_rate_etb': etb_value / adjusted if adjusted else 0.0,
                    'import_file_id': import_file.id,
                    'template_managed': self.template_type != 'custom',
                    'template_role': self._template_component_role(component['name']),
                    'needs_price_review': component.get('unresolved', False),
                })
            if component_vals:
                self.env['tender.boq.price.component'].create(component_vals)
            CostLine = self.env['tender.costline']
            existing_costs = line.x_costline_ids.filtered('import_component_key')
            selected_keys = {v['import_component_key'] for v in bom_by_row[row['excel_row']]}
            if selected_keys and existing_costs.filtered(lambda cost: cost.import_component_key not in selected_keys):
                raise UserError(_('The BOM mapping changed for %s. Review the previously imported cost components before reimporting.') % line.x_item_ref)
            for cost_vals in bom_by_row[row['excel_row']]:
                target = existing_costs.filtered(lambda cost: cost.import_component_key == cost_vals['import_component_key'])[:1]
                if target:
                    target.write(cost_vals)
                else:
                    CostLine.create(dict(cost_vals, sale_order_line_id=line.id, tender_id=self.tender_id.id,
                                         package_id=self.package_id.id))
        import_file.write({'calculation_summary': dict(import_file.calculation_summary or {}, created=created, updated=updated)})
        self.tender_id._sync_bill_summaries()
        message = _('BOQ import complete. Created: %s; Updated: %s; Worksheet: %s; Currency conversion date: %s.') % (
            created, updated, self.sheet_name, rate_date)
        if warnings:
            message += '\n' + _('Calculation warnings:') + '\n' + '\n'.join(warnings[:40])
        self.write({'import_done': True, 'result_message': message})
        self.tender_id.message_post(body=message.replace('\n', '<br/>'))
        return self._result_action()

    def _action_import_all_mapped_boq_sheets(self, finalize=True, allow_missing=False):
        """Import all recognized BOQ detail tabs using automatic per-tab mapping."""
        self.ensure_one()
        if self.column_mapping_ids.filtered('build_component'):
            raise UserError(_('Import one worksheet at a time when mapping BOM components.'))
        workbook = self._load_workbook()
        ignored_terms = ('summary', 'price build', 'build up', 'installation', 'assumption')
        imported, skipped = [], []
        for sheet_name in workbook.sheetnames:
            normalized_name = sheet_name.strip().casefold()
            if (any(term in normalized_name for term in ignored_terms)
                    or re.search(r'(?:sum|inst\.|cwlist|list of sites)$', normalized_name)
                    or re.search(r'(?:sum|summary)$', normalized_name)
                    or normalized_name.startswith('bom') or normalized_name in ('cost build-up', 'grand sum', 'grd sum')):
                skipped.append('%s (helper sheet)' % sheet_name)
                continue
            self.write({
                'sheet_name': sheet_name, 'header_row': 1, 'header_depth': 1,
                'mapping_profile_id': False, 'preview_done': False,
                'import_done': False, 'result_message': False,
            })
            try:
                self.action_analyze_workbook()
            except UserError as error:
                if 'selected template does not match' not in str(error):
                    raise
                skipped.append('%s (price headings do not match selected template)' % sheet_name)
                continue
            if not any(line.target_field == 'description' for line in self.column_mapping_ids) or not any(
                line.target_field == 'quantity' for line in self.column_mapping_ids
            ):
                skipped.append('%s (missing Description or Quantity)' % sheet_name)
                continue
            rows, _warnings, _order_currency, _etb, _rate_date = self._mapped_rows(limit=1)
            if not rows:
                skipped.append('%s (no item rows)' % sheet_name)
                continue
            self.preview_done = True
            self._action_import_mapped_boq()
            imported.append('%s: %s' % (sheet_name, (self.result_message or '').split('; Worksheet:')[0]))
        if not imported and not allow_missing:
            raise UserError(_('No compatible BOQ detail worksheets were found. Check the worksheet names and column headings, or import one worksheet with a saved/custom mapping.'))
        if not finalize:
            return imported, skipped
        message = _('BOQ workbook import finished.\n') + '\n'.join(imported)
        if skipped:
            message += '\n' + _('Skipped worksheets:') + '\n' + '\n'.join(skipped)
        self.write({'import_done': True, 'result_message': message})
        self.tender_id.message_post(body=message.replace('\n', '<br/>'))
        return self._result_action()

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
            "amount_foreign": (
                "total amount foreign", "total amount (foreign)", "amount foreign", "total foreign",
                "customer selling amount", "customer selling amount foreign",
            ),
            "amount_etb": (
                "total amount etb", "total amount (etb)", "total etb", "amount etb", "amount",
                "customer selling amount etb",
            ),
            "executed_amount_foreign": ("executed amount foreign", "executed amount (foreign)"),
            "executed_amount_etb": ("executed amount etb", "executed amount (etb)"),
        }, required=("bill_no", "description"))
        if header is None and not required:
            return 0, 0
        if header is None:
            raise UserError(_("The Summary Bills sheet needs Bill No. and Description columns."))

        Summary = self.env["tender.bill.summary"].sudo()
        existing = {
            _bill_number(row.bill_no): row
            for row in Summary.search([("package_id", "=", self.package_id.id)])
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
                "package_id": self.package_id.id,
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
                values["amount"] = _number(amount_foreign)
                values["boq_amount"] = _number(amount_foreign)
            if amount_etb not in (None, ""):
                # The customer-facing Summary Bills export labels its ETB total "Amount".
                values["amount_etb"] = _number(amount_etb)
            elif amount_foreign not in (None, ""):
                etb = self.env['res.currency'].with_context(active_test=False).search([('name', '=', 'ETB')], limit=1)
                currency = self.tender_id.currency_id
                if etb and currency:
                    values['amount_etb'] = currency._convert(_number(amount_foreign), etb,
                        self.tender_id.company_id or self.env.company, self._effective_rate_date())
            executed_foreign = self._cell(values_row, columns, "executed_amount_foreign")
            executed_etb = self._cell(values_row, columns, "executed_amount_etb")
            if executed_foreign not in (None, ""):
                values["executed_amount_foreign"] = _number(executed_foreign)
            if executed_etb not in (None, ""):
                values["executed_amount_etb"] = _number(executed_etb)

            summary = existing.get(bill_no)
            if summary:
                # These rows come from an independently supplied Summary
                # Bills sheet and must not be treated as generated roll-ups.
                summary.write(dict(values, generated_from_boq=False))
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
            # Numbered rows without a quantity are section/sub-BOQ headings.
            # Preserve them as non-billable sale.order.line sections.
            if quantity <= 0 and re.fullmatch(r"\d+(?:\.\d+)*", ref):
                key = _reference_key(ref)
                if key in seen_refs:
                    skipped.append((excel_row, "Duplicate Item Reference %s (first seen on row %s)" % (ref, seen_refs[key])))
                    continue
                seen_refs[key] = excel_row
                imported.append({
                    "excel_row": excel_row, "item_ref": ref, "bill_no": bill_no,
                    "category": category_by_bill.get(bill_no, ""), "product_text": "",
                    "description": description, "unit": "", "quantity": 0.0,
                    "executed_quantity": None, "executed_amount_foreign": None,
                    "executed_amount_etb": None, "unit_rate": 0.0,
                    "has_unit_rate": False, "section": True,
                })
                continue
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

    def _find_product(self, text, reference_only=False):
        if not text:
            return self.env["product.product"]
        Product = self.env["product.product"]
        company = self.tender_id.company_id or self.env.company
        domain = [("default_code", "=", text), ("company_id", "in", [False, company.id])]
        products = Product.search(domain, limit=2)
        if not products and not reference_only:
            products = Product.search([("name", "=", text), ("company_id", "in", [False, company.id])], limit=2)
        return products if len(products) == 1 else Product.browse()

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
        order = self.package_id.current_order_id
        if order:
            if order.state not in ("draft", "sent"):
                raise UserError(_("The latest tender quotation is confirmed or closed. Create a draft tender quotation before importing BoQ lines."))
            return order
        if not tender.partner_id:
            raise UserError(_("Set the tender customer before importing BoQ lines."))
        order_vals = {
            "partner_id": tender.partner_id.id,
            "x_tender_id": tender.id,
            "x_tender_boq_package_id": self.package_id.id,
            "x_is_tender_quotation": True,
            "origin": tender.x_tender_code or tender.name,
        }
        if tender.currency_id:
            pricelist = self.env['product.pricelist'].search([
                ('currency_id', '=', tender.currency_id.id),
                '|', ('company_id', '=', False), ('company_id', '=', self.env.company.id),
            ], limit=1)
            if pricelist:
                order_vals['pricelist_id'] = pricelist.id
            elif tender.currency_id != self.env.company.currency_id:
                raise UserError(_('Configure a sales pricelist in %s before importing BOQ prices into that tender currency.') % tender.currency_id.name)
        return self.env["sale.order"].create(order_vals)

    def action_import(self):
        self.ensure_one()
        if not self.tender_id.x_is_tender:
            raise UserError(_("BoQ lines can only be imported for a tender."))
        workbook = self._load_workbook()
        if not self.package_id or self.package_id.tender_id != self.tender_id:
            raise UserError(_('Select a BOQ package belonging to this tender.'))
        if self.import_type == 'boq':
            if self.import_all_boq_sheets:
                return self._action_import_all_mapped_boq_sheets()
            return self._action_import_mapped_boq()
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
        # Customer workbooks often use names such as “Bl 1” instead of
        # “BOQ”. Detect detail sheets by their columns for complete imports.
        standard_boq_names = {'bills', 'tender boq', 'boq', 'tender bill'}
        if complete_workbook and not any(name.strip().casefold() in standard_boq_names for name in workbook.sheetnames):
            imported, skipped = self._action_import_all_mapped_boq_sheets(finalize=False, allow_missing=True)
            bom_names = {'bom', 'bom(cost build up sheet)', 'cost build up', 'cost build-up'}
            has_bom = any(name.strip().casefold() in bom_names or name.strip().casefold().startswith('bom ')
                          for name in workbook.sheetnames)
            bom_result = self._import_bom(workbook, finalize=False, allow_missing=True) if has_bom else {
                'created': 0, 'updated': 0, 'skipped': [],
            }
            if not (imported or summary_created or summary_updated or bom_result['created'] or bom_result['updated']):
                raise UserError(_('No compatible BOQ, BOM or Summary Bills were found. Choose BOQ, select the detail worksheet and map Description and Quantity.'))
            self.tender_id._sync_bill_summaries()
            message = _('Workbook import complete. BOQ worksheets imported: %s\nSummary Bills Created: %s\nSummary Bills Updated: %s\nBOM Created: %s\nBOM Updated: %s') % (
                len(imported), summary_created, summary_updated, bom_result['created'], bom_result['updated'])
            if imported:
                message += '\n' + '\n'.join(imported)
            if skipped:
                message += '\n' + _('Skipped worksheets:') + '\n' + '\n'.join(skipped)
            self.write({'import_done': True, 'result_message': message})
            self.tender_id.message_post(body=message.replace('\n', '<br/>'))
            return self._result_action()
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
        for line in order.order_line.filtered(lambda row: (not row.display_type or row.display_type == 'line_section') and row.x_item_ref):
            existing_by_ref.setdefault(_reference_key(line.x_item_ref), line)

        created = updated = 0
        for row in rows:
            product = self._find_product(row["product_text"], reference_only=True)
            unit = product.uom_id if product else Unit.search([("name", "=", row["unit"])], limit=1)
            unit = unit or default_unit
            category = self._find_category(row["bill_no"], row["category"], order) if row["category"] else False
            values = {
                "order_id": order.id,
                "x_item_ref": row["item_ref"],
                "x_bill_no": row["bill_no"],
                "x_bill_category_id": category.id if category else False,
                "product_id": product.id or False,
                "x_boq_product_reference": row["product_text"],
                "name": row["description"],
                "product_uom_id": unit.id if unit else False,
                "product_uom_qty": row["quantity"],
            }
            if row.get("section"):
                values.update({"display_type": "line_section", "product_id": False, "product_uom_id": False})
            else:
                values['display_type'] = False
            if row["executed_quantity"] not in (None, ""):
                values["x_tender_executed_qty"] = _number(row["executed_quantity"])
            if row["executed_amount_foreign"] not in (None, ""):
                values["x_tender_executed_amount_foreign"] = _number(row["executed_amount_foreign"])
            if row["executed_amount_etb"] not in (None, ""):
                values["x_tender_executed_amount_etb"] = _number(row["executed_amount_etb"])
            if row["has_unit_rate"] and not row.get("section"):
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
            ("tender_id", "=", self.tender_id.id), ("package_id", "=", self.package_id.id),
            ("sale_order_line_id", "=", False),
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
            "input_currency": ("cost currency", "currency", "currency code"),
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
                candidate_rows, aliases, required=("item", "unit", "quantity")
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
        for costline in CostLine.search([("package_id", "=", self.package_id.id)]):
            if costline.item:
                existing_by_item.setdefault(costline.item.strip().casefold(), []).append(costline)
        existing_by_key = {}
        for item_key, costlines in existing_by_item.items():
            for costline in costlines:
                product_key = costline.product_id.id or 0
                existing_by_key[(item_key, (costline.description or "").strip().casefold(), product_key)] = costline
        boq_order = self.package_id.current_order_id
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
            raw_currency = _text(self._cell(values_row, columns, "input_currency")).upper()
            if quantity <= 0:
                skipped.append((index + 1, "Qty must be greater than zero."))
                continue
            if unit_rate_etb < 0 or _number(raw_rate_foreign) < 0:
                skipped.append((index + 1, "Unit cost rates cannot be negative."))
                continue
            unit_rate_foreign = _number(raw_rate_foreign)
            etb_currency = self.env["res.currency"].with_context(active_test=False).search([("name", "=", "ETB")], limit=1)
            input_currency = self.env["res.currency"].with_context(active_test=False).search(
                [("name", "=", raw_currency)], limit=1
            ) if raw_currency else False
            if raw_currency and not input_currency:
                skipped.append((index + 1, "Unknown currency code: %s" % raw_currency))
                continue
            if raw_rate_foreign not in (None, ""):
                input_currency = input_currency or tender.currency_id
            else:
                input_currency = etb_currency
            if not input_currency:
                skipped.append((index + 1, "Select or configure a cost currency."))
                continue
            unit_rate = unit_rate_foreign if raw_rate_foreign not in (None, "") else unit_rate_etb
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
                "package_id": self.package_id.id,
                "item": item,
                "item_description": item_description,
                "bom_unit": unit,
                "bom_quantity": quantity,
                "unit_rate": unit_rate,
                "input_currency_id": input_currency.id,
                # Retain the old costing columns for compatibility with earlier
                # records and quotation roll-ups; the BOM rates above are now
                # the authoritative imported customer-facing rates.
                "rate": unit_rate,
                "quantity": quantity,
                "description": component_name,
                "product_id": product.id or False,
                "uom_id": uom.id if uom else (product.uom_id.id if product else False),
                "component_type": cost_type_map.get(imported_cost_type, "materials" if product else "other"),
            }
            if raw_rate_etb not in (None, ""):
                vals["unit_rate_etb"] = unit_rate_etb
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
