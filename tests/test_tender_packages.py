# -*- coding: utf-8 -*-
import base64
import io
import os
from pathlib import Path
from unittest.mock import patch

from openpyxl import Workbook, load_workbook

from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import TransactionCase, tagged
from odoo.tests.common import new_test_user


@tagged('post_install', '-at_install')
class TestTenderPackages(TransactionCase):
    def test_opening_acme_attendees_multiple_employees(self):
        employees = self.env['hr.employee'].create([
            {'name': 'Opening attendee One', 'company_id': self.company.id},
            {'name': 'Opening attendee Two', 'company_id': self.company.id},
        ])
        for model in ('tender.opening.tech', 'tender.opening.fin'):
            opening = self.env[model].create({
                'tender_id': self.tender.id,
                'acme_attendees': [(6, 0, employees.ids)],
            })
            self.assertEqual(set(opening.acme_attendees.ids), set(employees.ids))
            self.assertNotIn('attendee_user_ids', opening._fields)

    def test_standard_stage_initialization_and_protection(self):
        from odoo import Command
        stage = self.env.ref('acme_tender_management.stage_tender_identified')
        team = self.env.ref('acme_tender_management.crm_team_tenders')
        original_id = stage.id
        stage.write({
            'sequence': stage.sequence, 'is_won': stage.is_won,
            'x_is_tender_stage': stage.x_is_tender_stage,
            'x_tender_stage_code': stage.x_tender_stage_code,
            'team_ids': [Command.link(team.id)],
        })
        stage.write({'team_ids': [Command.set(stage.team_ids.ids)]})
        with self.assertRaises(UserError):
            stage.write({'sequence': stage.sequence + 1})
        with self.assertRaises(UserError):
            stage.write({'team_ids': [Command.unlink(team.id)]})
        with self.assertRaises(UserError):
            stage.write({'team_ids': [Command.update(team.id, {'name': 'Changed'})]})
        self.env['crm.stage']._initialize_standard_tender_stages()
        self.env['crm.stage']._initialize_standard_tender_stages()
        self.assertEqual(stage.id, original_id)
        self.assertIn(team, stage.team_ids)
        self.assertEqual(stage.x_tender_stage_code, 'identified')

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.partner = cls.env['res.partner'].create({'name': 'Tender Package Test Customer'})
        cls.product = cls.env['product.product'].create({
            'name': 'Tender Package Test Item',
            'type': 'service',
            'list_price': 100.0,
        })
        cls.source = cls.env['utm.source'].search([], limit=1) or cls.env['utm.source'].create({'name': 'Tender Package Test Source'})
        cls.tender = cls.env['crm.lead'].sudo().create({
            'name': 'Tender Package Test',
            'type': 'opportunity',
            'partner_id': cls.partner.id,
            'company_id': cls.company.id,
            'source_id': cls.source.id,
            'x_is_tender': True,
            'x_boq_vat_rate': 0.0,
        })

    def _package(self, name):
        return self.env['tender.boq.package'].create({
            'tender_id': self.tender.id,
            'name': name,
        })

    def test_tender_approval_card_requester_department(self):
        department = self.env['hr.department'].create({'name': 'Tender Card Department', 'company_id': self.company.id})
        user = new_test_user(self.env, login='tender_card_owner', groups='base.group_user')
        employee = self.env['hr.employee'].create({
            'name': 'Tender Card Employee', 'user_id': user.id,
            'company_id': self.company.id, 'department_id': department.id,
        })
        request = self.env['approval.request'].sudo().create({
            'name': 'Tender purchase card', 'category_id': self.env.ref(
                'acme_tender_management.approval_cat_tender_doc_purchase').id,
            'request_owner_id': user.id, 'x_tender_card_type': 'document_purchase',
            'x_tender_card_tender_id': self.tender.id, 'x_tender_card_amount': 100,
            'x_tender_card_reference': 'DPR-TEST',
        })
        self.assertEqual(request.x_tender_card_employee_id, employee)
        self.assertEqual(request.x_tender_card_department_id, department)
        self.assertEqual(request.x_tender_card_client_id, self.partner)
        self.assertEqual(request.action_open_tender_card()['res_id'], request.id)
        view = self.env['approval.request'].get_view(
            view_id=self.env.ref('approvals.approval_request_view_form').id, view_type='form')
        self.assertIn('Document Purchase Details', view['arch'])
        self.assertIn('Bid Security Purpose', view['arch'])
        self.assertIn('Item Request Details', view['arch'])
        card_view = self.env.ref('acme_tender_management.view_tender_approval_card')
        self.assertFalse(card_view.inherit_id)
        self.assertEqual(request.action_open_tender_card()['view_id'], card_view.id)
        card = self.env['approval.request'].get_view(view_id=card_view.id, view_type='form')
        from lxml import etree
        arch = etree.fromstring(card['arch'].encode())
        self.assertEqual(len(arch.xpath("//field[@name='x_tender_card_department_id']")), 1)
        self.assertFalse(arch.xpath("//field[@name='elmi_department_id' or @name='department_id']"))

    def _checklist_user(self, login):
        return new_test_user(self.env, login=login,
                             groups='acme_tender_management.group_tender_reviewer')

    def _check_and_approve(self, line):
        self._share_checklist_fixture(line)
        line.with_user(self._checklist_user('checklist_checker')).action_mark_checked()
        reviewer = self._checklist_user('checklist_reviewer')
        line.with_user(reviewer).action_approve()
        line.approval_request_id.approver_ids.with_user(reviewer).action_approve()

    def _share_checklist_fixture(self, line):
        # Test reviewers need access to the actual files they are asked to review.
        (line.library_document_id | line.submission_document_id).write({'access_internal': 'view'})
        if line.attachment_id and not line.submission_document_id:
            line.attachment_id.write({'public': True})

    def test_add_boq_restores_current_form(self):
        action = self.tender.action_create_tender_quotation()
        self.assertEqual(action['tag'], 'soft_reload')
        self.assertEqual(self.tender.x_selected_boq_package_id.tender_id, self.tender)
        self.assertTrue(self.tender.x_selected_boq_package_id.current_order_id)

    def test_native_template_generation_and_costs(self):
        for template, count in [('option1', 5), ('option2', 6), ('option3', 6), ('option4', 4)]:
            with self.subTest(template=template):
                package = self._package(template)
                package.template_type = template
                package.action_generate_boq()
                order = package.current_order_id
                self.assertEqual(order.x_native_template_type, template)
                sections = order.order_line.filtered(lambda line: line.display_type == 'line_section')
                self.assertTrue(sections)
                package.action_generate_boq()
                self.assertEqual(order.order_line, sections)
                package.action_add_native_group()
                self.assertEqual(max(order.order_line.mapped('x_native_group_number')), 2)
                item = self.env['sale.order.line'].create({
                    'order_id': order.id, 'name': 'Customer wording', 'x_item_ref': '1.1',
                    'x_bill_no': '1', 'product_uom_qty': 3,
                })
                self.assertEqual(len(item.x_costline_ids), count)
                item.x_costline_ids[0].write({'unit_rate': 100, 'rate': 100})
                self.assertAlmostEqual(item.price_unit, 100 * (1 + order.x_tender_margin_percent / 100))
                self.assertAlmostEqual(sum(item.x_costline_ids.mapped('amount')), 300)
                with self.assertRaises(UserError), self.cr.savepoint():
                    package.write({'template_type': 'custom'})
                package.action_new_template_revision()
                self.assertEqual(order.state, 'cancel')
                self.assertFalse(package.current_order_id.order_line)
                package.template_type = 'custom'
                self.assertTrue(order.order_line)

    def test_native_template_reference_arithmetic(self):
        # Representative source values from the four supplied workbooks.
        # Values here are inputs, never defaults copied into a tender.
        from odoo import fields
        date = fields.Date.context_today(self)
        eur = self.env.ref('base.EUR')
        etb = self.env['res.currency'].with_context(active_test=False).search([('name', '=', 'ETB')], limit=1)
        eur.active = True
        etb.active = True
        for currency, rate in ((eur, 0.01), (etb, 1.0)):
            self.env['res.currency.rate'].create({
                'currency_id': currency.id, 'company_id': self.company.id,
                'name': date, 'rate': rate,
            })
        cases = [
            # Option 1, BILL NO 1 H7
            ('option1', 1, [11000, 2705, 117, 435, 15.63], 14272.63),
            # Option 2, INTAKE PUMPS E6/F6, FOB unit and total
            ('option2', 2, [10676.452946877076], 21352.905893754152),
            # Option 3, Lot 2 N7 and charge factors, G7 through M7
            ('option3', 2, [34776, 579.6, 13800, 77280, 441600], 1136071.2),
        ]
        for template, quantity, rates, expected in cases:
            with self.subTest(template=template):
                package = self._package(template + ' reference')
                package.template_type = template
                package.action_generate_boq()
                line = self.env['sale.order.line'].create({
                    'order_id': package.current_order_id.id, 'name': 'Reference item',
                    'x_item_ref': '1.1', 'product_uom_qty': quantity,
                })
                line.order_id.x_tender_margin_percent = 0
                components = line.x_costline_ids.sorted('id')
                for component, rate in zip(components, rates):
                    component.write({'unit_rate': rate, 'rate': rate})
                self.assertAlmostEqual(sum(components.mapped('amount')), expected, delta=0.01)
                self.assertAlmostEqual(line.price_unit * quantity, expected, delta=0.01)

        # Option 4, Bl 1 E7/G7: independent EUR and ETB selling portions.
        package = self._package('Option 4 reference')
        package.template_type = 'option4'
        package.action_generate_boq()
        line = self.env['sale.order.line'].create({
            'order_id': package.current_order_id.id, 'name': 'Dual currency item',
            'x_item_ref': '1.1', 'product_uom_qty': 1,
        })
        line.order_id.x_tender_margin_percent = 0
        components = line.x_costline_ids.sorted('id')
        components[0].write({'input_currency_id': eur.id, 'rate_date': date,
                             'unit_rate': 16956.89045936, 'rate': 16956.89045936})
        components[1].write({'input_currency_id': etb.id, 'rate_date': date,
                             'unit_rate': 1800000, 'rate': 1800000})
        expected = (eur._convert(eur.round(16956.89045936), line.currency_id, self.company, date, round=False)
                    + etb._convert(1800000, line.currency_id, self.company, date, round=False))
        self.assertAlmostEqual(line.price_unit, expected, places=2)

    def test_native_option3_factor_recalculates(self):
        package = self._package('Factor BOQ')
        package.template_type = 'option3'
        package.action_generate_boq()
        item = self.env['sale.order.line'].create({
            'order_id': package.current_order_id.id, 'name': 'Pump',
            'x_item_ref': '1.1', 'product_uom_qty': 2,
        })
        base = item.x_costline_ids.filtered(lambda c: c.native_role == 'fob')
        freight = item.x_costline_ids.filtered(lambda c: c.description == 'Carriage')
        base.write({'unit_rate': 100})
        freight.write({'native_rate_method': 'fob_factor', 'native_factor': 0.1})
        self.assertAlmostEqual(freight.unit_rate, 10)
        base.write({'unit_rate': 200})
        self.assertAlmostEqual(freight.unit_rate, 20)
        self.assertAlmostEqual(item.price_unit, 220 * (1 + item.order_id.x_tender_margin_percent / 100))
        with self.assertRaises(UserError), self.cr.savepoint():
            freight.write({'margin_percent': 5})

    def test_native_customer_export_excludes_costs(self):
        package = self._package('Native customer export')
        package.template_type = 'option3'
        package.action_generate_boq()
        item = self.env['sale.order.line'].create({
            'order_id': package.current_order_id.id, 'name': 'Customer item',
            'x_item_ref': '1.1', 'x_native_lot': 'Lot A', 'x_native_site': 'Site B',
            'x_native_work_section': 'Supply', 'product_uom_qty': 2,
        })
        item.x_costline_ids[0].write({'unit_rate': 100})
        wizard = self.env['tender.boq.export.wizard'].create({
            'tender_id': self.tender.id, 'package_id': package.id, 'export_type': 'customer',
        })
        wizard.action_export()
        book = load_workbook(io.BytesIO(base64.b64decode(wizard.file_data)), data_only=True)
        self.assertNotIn('BOM', book.sheetnames)
        self.assertIn('Option 3 Offer', book.sheetnames)
        headers = list(next(book['Option 3 Offer'].values))
        self.assertEqual(headers[:3], ['Lot', 'Site', 'Work Section'])
        self.assertFalse(any('cost' in str(header).lower() or 'margin' in str(header).lower() for header in headers))

    def test_advanced_mapping_requires_manager(self):
        user = new_test_user(self.env, login='native_boq_user',
                             groups='acme_tender_management.group_tender_user')
        profiles = self.env['tender.boq.import.profile'].with_user(user)
        self.assertFalse(profiles.has_access('create'))
        self.assertFalse(profiles.has_access('write'))
        self.assertTrue(self.env['tender.boq.import.profile'].has_access('create'))

    def test_manual_boq_line_uses_selected_package_order(self):
        package = self._package('Manual BOQ')
        line = self.env['sale.order.line'].with_context(
            default_x_tender_id=self.tender.id, default_x_tender_boq_package_id=package.id,
        ).create({'name': 'Manual item', 'x_item_ref': '1.1', 'product_uom_qty': 2})
        self.assertTrue(line.order_id)
        self.assertEqual(line.order_id.x_tender_boq_package_id, package)

    def test_stock_component_and_custom_type(self):
        package = self._package('Inventory components')
        item = self._line(package)
        stock_type = self.env.ref('acme_tender_management.component_type_stock')
        with self.assertRaises(UserError), self.cr.savepoint():
            self.env['tender.costline'].create({
                'sale_order_line_id': item.id, 'component_type_id': stock_type.id,
                'description': 'Missing product',
            })
        product = self.env['product.product'].create({'name': 'Stock component', 'type': 'consu'})
        component = self.env['tender.costline'].create({
            'sale_order_line_id': item.id, 'component_type_id': stock_type.id,
            'product_id': product.id,
        })
        self.assertEqual(component.product_id, product)
        self.assertEqual(component.uom_id, product.uom_id)
        custom = self.env['tender.component.type'].create({'name': 'Testing', 'code': 'testing'})
        component.write({'component_type_id': custom.id})
        self.assertEqual(component.component_type_id, custom)

    def test_stock_component_uses_last_confirmed_purchase(self):
        from odoo import fields
        product = self.env['product.product'].create({'name': 'Purchased goods', 'type': 'consu'})
        purchase = self.env['purchase.order'].create({
            'partner_id': self.partner.id, 'company_id': self.company.id,
            'order_line': [(0, 0, {'product_id': product.id, 'product_qty': 2,
                                  'product_uom_id': product.uom_id.id, 'price_unit': 100,
                                  'discount': 10, 'tax_ids': [(5, 0, 0)]})],
        })
        purchase.write({'state': 'purchase', 'date_approve': fields.Datetime.now()})
        self.env['purchase.order'].create({
            'partner_id': self.partner.id, 'company_id': self.company.id,
            'order_line': [(0, 0, {'product_id': product.id, 'product_qty': 1, 'price_unit': 999})],
        })
        item = self._line(self._package('Last purchase price'))
        component = self.env['tender.costline'].create({
            'sale_order_line_id': item.id, 'component_type_id': self.env.ref('acme_tender_management.component_type_stock').id,
            'product_id': product.id,
        })
        self.assertEqual(component.last_purchase_order_ref, purchase.name)
        self.assertAlmostEqual(component.rate, 90)
        self.assertAlmostEqual(component.unit_rate, 90)
        self.assertEqual(component.source_of_rate, 'last_purchase')
        component.action_refresh_last_purchase_price()
        self.assertAlmostEqual(component.rate, 90)

    def test_mapped_bom_import(self):
        from odoo import fields
        product = self.env['product.product'].create({'name': 'Imported stock', 'type': 'consu'})
        purchase = self.env['purchase.order'].create({
            'partner_id': self.partner.id, 'company_id': self.company.id,
            'order_line': [(0, 0, {'product_id': product.id, 'product_qty': 2,
                                  'product_uom_id': product.uom_id.id, 'price_unit': 100,
                                  'tax_ids': [(5, 0, 0)]})],
        })
        purchase.write({'state': 'purchase', 'date_approve': fields.Datetime.now()})
        vendor_price = self.env['product.supplierinfo'].create({
            'partner_id': self.partner.id, 'product_tmpl_id': product.product_tmpl_id.id,
            'company_id': self.company.id, 'currency_id': self.company.currency_id.id, 'price': 100,
        })
        workbook = Workbook()
        workbook.active.append(['Item', 'Description', 'Unit', 'Qty', 'Unit Price ETB'])
        workbook.active.append(['1.1', 'Imported pump', 'Units', 3, 999])
        buffer = io.BytesIO()
        workbook.save(buffer)
        package = self._package('Mapped costs')
        wizard = self.env['tender.boq.import.wizard'].create({
            'tender_id': self.tender.id, 'package_id': package.id,
            'file': base64.b64encode(buffer.getvalue()), 'filename': 'mapped.xlsx',
            'import_type': 'boq',
        })
        wizard.action_analyze_workbook()
        mapping = wizard.column_mapping_ids.filtered(lambda c: c.target_field == 'price_component')
        self.assertEqual(len(mapping), 1)
        mapping.write({'build_component': True,
                       'component_type_id': self.env.ref('acme_tender_management.component_type_stock').id,
                       'stock_product_id': product.id, 'price_basis': 'unit'})
        wizard.action_preview()
        self.assertTrue(wizard.preview_line_ids.bom_preview)
        wizard.action_import()
        line = package.boq_line_ids.filtered(lambda l: not l.display_type)
        self.assertEqual(len(line), 1)
        self.assertEqual(len(line.x_costline_ids), 1)
        self.assertEqual(line.x_costline_ids.vendor_priceinfo_id, vendor_price)
        self.assertAlmostEqual(line.x_costline_ids.rate, 100)
        self.assertAlmostEqual(line.x_costline_ids.bom_quantity, 3)
        wizard.action_import()
        self.assertEqual(len(line.x_costline_ids), 1)

    def test_current_revision_excludes_historical_costs(self):
        package = self._package('Revision costs')
        line = self._line(package)
        self.env['tender.costline'].create({
            'sale_order_line_id': line.id, 'description': 'Old cost',
            'bom_quantity': 2, 'unit_rate': 10, 'rate': 10,
        })
        new_order = self.env['sale.order'].create({
            'partner_id': self.partner.id, 'x_tender_id': self.tender.id,
            'x_tender_boq_package_id': package.id, 'x_is_tender_quotation': True,
            'x_tender_revision': 2,
        })
        self.assertEqual(package.current_order_id, new_order)
        self.assertFalse(package._current_costlines())
        self.tender._sync_bill_summaries()
        self.assertEqual(package.total_etb, 0)

    def test_per_unit_cost_and_single_markup(self):
        line = self._line(self._package('Quantity basis'))
        line.order_id.x_tender_margin_percent = 20
        cost = self.env['tender.costline'].create({
            'sale_order_line_id': line.id, 'description': 'Labour',
            'bom_quantity': 3, 'quantity_basis': 'per_unit', 'unit_rate': 10, 'rate': 10,
        })
        self.assertAlmostEqual(cost.effective_quantity, 6)
        line.invalidate_recordset()
        self.assertAlmostEqual(line.price_unit, 36)
        line.product_uom_qty = 4
        self.assertAlmostEqual(cost.effective_quantity, 12)
        self.assertAlmostEqual(line.price_unit, 36)
        cost.margin_percent = 10
        self.assertTrue(any('component markup' in error for error in line.order_id._tender_boq_validation_errors()))

    def test_imported_summary_reconciliation(self):
        package = self._package('Reconciliation')
        line = self._line(package)
        self.tender._sync_bill_summaries()
        summary = package.summary_ids.filtered(lambda row: row.bill_no == '1')
        summary.write({'generated_from_boq': False, 'amount': 999, 'amount_etb': 999})
        self.assertTrue(summary.reconciliation_error)
        with self.assertRaises(ValidationError):
            self.tender._check_summary_reconciliation()
        summary.write({'amount': summary.calculated_amount, 'amount_etb': summary.calculated_amount_etb})
        self.assertFalse(summary.reconciliation_error)
        self.tender._check_summary_reconciliation()

    def test_component_exchange_date_is_used(self):
        from odoo import fields
        currency = self.env.ref('base.USD')
        currency.active = True
        date = fields.Date.to_date('2024-01-01')
        self.env['res.currency.rate'].create({
            'currency_id': currency.id, 'company_id': self.company.id,
            'name': date, 'rate': 0.02,
        })
        line = self._line(self._package('Exchange date'))
        cost = self.env['tender.costline'].create({
            'sale_order_line_id': line.id, 'description': 'Imported cost',
            'input_currency_id': currency.id, 'rate_date': date,
            'bom_quantity': 2, 'unit_rate': 10, 'rate': 10,
        })
        etb = self.env['res.currency'].with_context(active_test=False).search([('name', '=', 'ETB')], limit=1)
        self.assertTrue(etb)
        expected = currency._convert(10, etb, self.company, date, round=False)
        self.assertAlmostEqual(cost.unit_rate_etb, expected, places=6)
        self.assertAlmostEqual(cost.amount_etb, expected * 2, places=6)
        self.assertAlmostEqual(cost._amount_in_currency(line.currency_id, self.company, date),
                               currency._convert(20, line.currency_id, self.company, date, round=False), places=6)

    def test_template_price_columns_do_not_double_count(self):
        package = self._package('Dual currency template')
        package.template_type = 'option4'
        wizard = self.env['tender.boq.import.wizard'].new({
            'tender_id': self.tender.id, 'package_id': package.id,
        })
        columns = [
            {'target_field': 'price_component', 'column_label': label, 'currency_id': False}
            for label in ('Unit Price USD', 'Total Price USD', 'Unit Price ETB', 'Total Price ETB')
        ]
        wizard._apply_template_columns(columns)
        self.assertEqual([col['include_in_total'] for col in columns], [True, False, True, False])
        self.assertEqual(columns[0]['price_basis'], 'unit')

    def test_supplied_template_workbooks(self):
        directory = os.environ.get('ACME_BOQ_FIXTURE_DIR')
        if not directory:
            self.skipTest('Set ACME_BOQ_FIXTURE_DIR to the folder containing the four customer workbooks.')
        cases = (
            ('Option 1.xlsx', 'option1', 'BILL NO 1'),
            ('Option 2.xls', 'option2', 'INTAKE PUMPS'),
            ('Option 3.xlsx', 'option3', 'Lot 2'),
            ('Option 4.xlsx', 'option4', 'Bl 1'),
        )
        for filename, template, sheet in cases:
            with self.subTest(template=template):
                package = self._package(template)
                package.template_type = template
                wizard = self.env['tender.boq.import.wizard'].create({
                    'tender_id': self.tender.id, 'package_id': package.id,
                    'file': base64.b64encode((Path(directory) / filename).read_bytes()),
                    'filename': filename, 'sheet_name': sheet, 'import_type': 'boq',
                    'import_all_boq_sheets': False, 'allow_unresolved_prices': True,
                })
                wizard.action_analyze_workbook()
                wizard.action_preview()
                self.assertTrue(wizard.preview_line_ids)
                wizard.action_import()
                lines = package.boq_line_ids.filtered(lambda line: not line.display_type)
                count = len(lines)
                self.assertGreater(count, 0)
                wizard.action_import()
                self.assertEqual(len(package.boq_line_ids.filtered(lambda line: not line.display_type)), count)

    def test_template_unit_build_recalculates_and_blocks_unreviewed_prices(self):
        package = self._package('Template calculation')
        package.template_type = 'option3'
        line = self._line(package)
        components = self.env['tender.boq.price.component'].create([
            {'sale_order_line_id': line.id, 'name': role, 'template_managed': True,
             'template_role': role, 'source_basis': 'unit', 'source_unit_value': value,
             'source_currency_id': line.currency_id.id, 'included_in_total': role == 'foreign_unit_total'}
            for role, value in [('fob_unit', 10), ('freight_unit', 2), ('foreign_unit_total', 12)]
        ])
        components.filtered(lambda c: c.template_role == 'fob_unit').write({'source_unit_value': 20})
        self.assertAlmostEqual(line.price_unit, 22)
        components[-1].write({'needs_price_review': True})
        self.assertTrue(line.order_id._tender_boq_validation_errors())

    def test_tender_pipeline_terminal_stages(self):
        won = self.env.ref('acme_tender_management.stage_tender_won_lost')
        lost = self.env.ref('acme_tender_management.stage_tender_lost')
        self.assertEqual(won.name, 'Won')
        self.assertTrue(won.is_won)
        self.assertFalse(lost.is_won)
        self.assertGreater(lost.sequence, won.sequence)
        self.assertEqual(lost.x_tender_stage_code, 'lost')
        self.assertTrue(self.env.ref('acme_tender_management.lost_reason_tender_no_bid'))

    def test_direct_stage_change_and_missing_registration_source_are_blocked(self):
        stage = self.env.ref('acme_tender_management.stage_tender_registered')
        with self.assertRaises(UserError):
            self.tender.write({'stage_id': stage.id})
        with self.assertRaises(UserError):
            self.tender.action_tender_next_stage()
        self.assertNotEqual(self.tender.stage_id, stage)

    def test_registration_requires_document_in_tender_folder(self):
        from odoo import fields
        self.tender.write({'x_tender_number': 'REG-TEST', 'x_issuer_id': self.partner.id,
                           'x_source': 'client_invitation', 'x_submission_deadline': fields.Datetime.now()})
        with self.assertRaises(UserError):
            self.tender.action_tender_next_stage()
        folder = self.env['documents.document'].create({'name': 'Tender test folder', 'type': 'folder'})
        doc = self.env['documents.document'].create({
            'name': 'Tender notice.txt', 'type': 'binary', 'folder_id': folder.id,
            'datas': base64.b64encode(b'notice')})
        self.tender.write({'x_documents_folder_id': folder.id, 'x_tender_source_document_id': doc.id})
        self.tender.action_tender_next_stage()
        self.assertEqual(self.tender.stage_id, self.env.ref('acme_tender_management.stage_tender_registered'))
        with self.assertRaises(UserError):
            self.tender.action_tender_next_stage()

    def test_cost_review_fields_cannot_be_forged(self):
        with self.assertRaises(UserError):
            self.tender.write({'x_edm_cost_review_signature': 'forged'})
        with self.assertRaises(UserError):
            self.tender.write({'x_dm_pricing_user_id': self.env.user.id})

    def test_tender_workflow_registration_to_submission(self):
        from odoo import fields
        preparer = new_test_user(self.env, login='blueprint_test_preparer',
                                 groups='acme_tender_management.group_tender_user')
        self.tender.write({'x_tender_prepared_by_id': preparer.id, 'x_tender_number': 'E2E-1',
                           'x_issuer_id': self.partner.id, 'x_source': 'client_invitation',
                           'x_submission_deadline': fields.Datetime.now(),
                           'x_stock_sourcing_checked': True, 'x_stock_sourcing_notes': 'Stock and RFQ reviewed.'})
        folder = self.env['documents.document'].create({'name': 'E2E tender', 'type': 'folder'})
        doc = self.env['documents.document'].create({'name': 'Notice', 'type': 'binary',
              'folder_id': folder.id, 'datas': base64.b64encode(b'notice')})
        self.tender.write({'x_documents_folder_id': folder.id, 'x_tender_source_document_id': doc.id})
        self.tender.action_tender_next_stage()
        self.env['tender.assessment'].create({'tender_id': self.tender.id, 'requirement': 'Scope'})
        self.tender.action_tender_next_stage()
        reviewer = new_test_user(self.env, login='blueprint_test_reviewer',
            groups='acme_tender_management.group_tender_reviewer,acme_tender_management.group_tender_approver')
        company_type = type(self.company)
        def approve_card(action):
            request = self.env['approval.request'].sudo().browse(action['res_id'])
            request.approver_ids.filtered(lambda line: line.user_id == reviewer).with_user(reviewer).action_approve()
            self.assertEqual(request.request_status, 'approved')
        with patch.object(company_type, '_get_tender_role_user', return_value=reviewer):
            decision = self.env['tender.decision'].create({'tender_id': self.tender.id,
                                                            'decision': 'go', 'reasons': 'Compliant'})
            decision.action_submit_for_review()
            decision.action_review_edm()
            approve_card(decision.action_open_odoo_approval())
            self.assertEqual(self.tender.stage_id.x_tender_stage_code, 'preparation')
            package = self._package('E2E')
            line = self._line(package)
            self.env['tender.costline'].create({'sale_order_line_id': line.id,
                'description': 'Material', 'bom_quantity': 2, 'unit_rate': 10,
                'rate': 10, 'status': 'cleared'})
            approve_card(self.tender.with_user(reviewer).action_review_tender_cost())
            approve_card(self.tender.with_user(reviewer).action_approve_tender_pricing())
            approve_card(self.tender.with_user(reviewer).action_approve_tender_amount())
            checklist = self.env['tender.checklist'].create({'tender_id': self.tender.id,
                'name': 'Submission', 'source_type': 'existing_record', 'library_document_id': doc.id})
            self._check_and_approve(checklist)
            attachment = self.env['ir.attachment'].create({'name': 'Signed',
                'datas': base64.b64encode(b'signed')})
            self.tender.write({'x_signed_package_attachment_id': attachment.id,
                               'x_submission_proof_attachment_id': attachment.id})
            approve_card(self.tender.with_user(reviewer).action_approve_signed_package())
            self.tender.action_tender_next_stage()
            self.assertEqual(self.tender.stage_id.x_tender_stage_code, 'submitted')
            self.assertEqual(self.tender.stage_id.x_tender_stage_code, 'submitted')
            self.assertTrue(self.tender.x_submission_snapshot_ids)
            with self.assertRaises(UserError):
                checklist.write({'name': 'Changed'})
            self.tender.action_tender_next_stage()
            self.assertEqual(self.tender.stage_id.x_tender_stage_code, 'under_evaluation')

    def test_dashboard_cannot_move_stages(self):
        with self.assertRaises(UserError):
            self.env['crm.lead'].action_tender_dashboard_move(
                self.tender.id, self.env.ref('acme_tender_management.stage_tender_registered').id)

    def test_submission_snapshot_preserves_file_content(self):
        attachment = self.env['ir.attachment'].create({
            'name': 'signed.txt', 'datas': base64.b64encode(b'signed package')})
        proof = self.env['ir.attachment'].create({
            'name': 'proof.txt', 'datas': base64.b64encode(b'proof')})
        self.tender.write({'x_signed_package_attachment_id': attachment.id,
                           'x_submission_proof_attachment_id': proof.id})
        self.tender._snapshot_submission()
        snapshots = self.env['tender.submission.snapshot'].search([('tender_id', '=', self.tender.id)])
        self.assertEqual(len(snapshots), 2)
        attachment.datas = base64.b64encode(b'changed')
        snapshot = snapshots.filtered(lambda row: row.source_attachment_id == attachment)
        self.assertEqual(base64.b64decode(snapshot.file_data), b'signed package')
        with self.assertRaises(UserError):
            snapshot.write({'name': 'Changed'})
        with self.assertRaises(UserError):
            snapshot.unlink()

    def test_finance_return_requires_evidence(self):
        self.tender.sudo().write({'x_bid_security_required': True})
        with self.assertRaises(UserError):
            self.tender.action_confirm_bid_security_return()

    def test_final_outcome_is_linked_and_reused(self):
        self.tender.sudo().write({'x_outcome_type': 'lost'})
        self.tender._ensure_final_outcome()
        outcome = self.tender.x_outcome_id
        self.assertEqual(outcome.tender_id, self.tender)
        self.tender._ensure_final_outcome()
        self.assertEqual(self.tender.x_outcome_id, outcome)

    def test_submission_requires_all_checklist_approvals(self):
        with self.assertRaises(UserError):
            self.tender._check_submission_checklist_approval()

        line = self.env['tender.checklist'].create({
            'tender_id': self.tender.id, 'name': 'Required document', 'is_mandatory': True,
            'source_type': 'drafted_no_template',
            'attachment_id': self.env['ir.attachment'].create({
                'name': 'Optional.txt', 'datas': base64.b64encode(b'test'),
            }).id,
        })
        with self.assertRaises(UserError):
            self.tender._check_submission_checklist_approval()
        self._check_and_approve(line)
        self.tender._check_submission_checklist_approval()
        line.action_reject()
        with self.assertRaises(UserError):
            self.tender._check_submission_checklist_approval()

    def test_checklist_template_keeps_original_and_requires_edited_copy(self):
        original = self.env['documents.document'].create({
            'name': 'Cover template.txt', 'type': 'binary', 'datas': base64.b64encode(b'original'),
        })
        line = self.env['tender.checklist'].create({
            'tender_id': self.tender.id, 'name': 'Cover letter', 'source_type': 'template_draft',
            'library_document_id': original.id,
        })
        self.assertIn(str(original.id), line.action_download_library_document()['url'])
        with self.assertRaises(UserError):
            line.action_approve()
        line.write({'edited_file': base64.b64encode(b'edited'), 'edited_filename': 'Cover completed.txt'})
        line.action_attach_edited_template()
        self.assertNotEqual(line.submission_document_id, original)
        self.assertEqual(original.datas, base64.b64encode(b'original'))
        self.assertEqual(line.attachment_id, line.submission_document_id.attachment_id)
        self._check_and_approve(line)
        self.assertEqual(line.review_status, 'approved')

    def test_commercial_discount_escalates_tender_approval(self):
        package = self._package('Commercial test')
        line = self._line(package, amount=100)
        line.discount = 1.5
        self.assertEqual(line.order_id._required_tender_approval_role(), 'dgm')
        line.discount = 2.1
        self.assertEqual(line.order_id._required_tender_approval_role(), 'gm')

    def test_revision_cancels_previous_quotation(self):
        package = self._package('Revision cancellation')
        line = self._line(package)
        original = line.order_id
        action = original.action_create_tender_revision()
        revision = self.env['sale.order'].browse(action['res_id'])
        self.assertEqual(original.state, 'cancel')
        self.assertEqual(package.current_order_id, revision)
        self.assertTrue(original.order_line)
        self.assertTrue(revision.order_line)

    def test_bid_security_role_boundary(self):
        self.assertEqual(self.tender._required_bid_security_role(
            amount=250000, currency=self.company.currency_id, security_type='cpo'), 'dgm')
        self.assertEqual(self.tender._required_bid_security_role(
            amount=250001, currency=self.company.currency_id, security_type='cpo'), 'gm')
        self.assertEqual(self.tender._required_bid_security_role(
            amount=1, currency=self.company.currency_id, security_type='bank_guarantee'), 'gm')

    def test_tender_dashboard_metrics_and_drilldown(self):
        data = self.env['crm.lead'].get_tender_dashboard()
        self.assertIn('due', data['counts'])
        action = self.env['crm.lead'].action_tender_dashboard_open('open', self.tender.stage_id.id)
        self.assertEqual(action['res_model'], 'crm.lead')
        self.assertIn(('stage_id', '=', self.tender.stage_id.id), action['domain'])
        self.assertGreaterEqual(data['counts']['open'], 1)
        stage = self.env.ref('acme_tender_management.stage_tender_identified')
        self.assertTrue(any(column['id'] == stage.id for column in data['stages']))
        with self.assertRaises(UserError):
            self.env['crm.lead'].action_tender_dashboard_move(
                self.tender.id, self.env.ref('acme_tender_management.stage_tender_lost').id)

    def test_expired_quotation_requires_business_reason(self):
        from datetime import timedelta
        from odoo import fields
        package = self._package('Expired quotation')
        order = self._line(package).order_id
        order.validity_date = fields.Date.context_today(order) - timedelta(days=1)
        with self.assertRaisesRegex(UserError, 'reason'):
            order.action_reapprove_expired_tender_quotation()

    def test_integrated_expiry_uses_sales_extension(self):
        from datetime import timedelta
        from odoo import fields
        package = self._package('Sales expiry integration')
        order = self._line(package).order_id
        if not hasattr(order, 'action_request_quotation_expiry_extension'):
            self.skipTest('Sales/CRM is not installed')
        dm = new_test_user(self.env, login='tender_expiry_dm', groups='base.group_user')
        job = self.env['hr.job'].create({'name': 'Department Manager', 'company_id': self.company.id})
        self.env['hr.employee'].create({
            'name': 'Tender expiry DM', 'user_id': dm.id,
            'job_id': job.id, 'company_id': self.company.id,
        })
        order.validity_date = fields.Date.context_today(order) - timedelta(days=1)
        order.x_tender_requotation_reason = 'Customer requested a revised validity period'
        with self.assertRaisesRegex(UserError, 'validity extension'):
            order.action_reapprove_expired_tender_quotation()
        order.action_request_tender_expiry_extension()
        self.assertEqual(order.x_expiry_business_reason, order.x_tender_requotation_reason)
        request = self.env['acme.sales.approval'].search([
            ('reference', '=', f'sale.order,{order.id}'),
            ('approval_type', '=', 'quotation_expiry'), ('status', '=', 'pending'),
        ])
        self.assertEqual(len(request), 1)
        self.assertTrue(order.is_expired)

    def test_award_reuses_existing_project_and_links_orders(self):
        self._exercise_award_transfer(existing=True)

    def test_award_transfers_current_boq_bom_once(self):
        self._exercise_award_transfer()

    def test_native_award_transfers_current_boq_bom_once(self):
        self._exercise_award_transfer(native=True)

    def test_multi_package_award_transfer(self):
        self._exercise_award_transfer(multi=True)

    def test_multi_package_project_sales_award(self):
        if 'x_source_tender_id' not in self.env['crm.lead']._fields:
            self.skipTest('Sales/CRM integration is not installed')
        approval_type = type(self.env['acme.sales.approval'])
        with patch.object(approval_type, '_users_for_job_position', return_value=self.env.user):
            self._exercise_award_transfer(multi=True, integrated=True)

    def _exercise_award_transfer(self, native=False, existing=False, multi=False, integrated=False):
        package = self._package('Award package')
        if native:
            package.template_type = 'option1'
            package.action_generate_boq()
        line = self._line(package)
        if native:
            # Keep one applicable cost component for this item.
            line.x_costline_ids[1:].unlink()
            line.x_costline_ids.write({'unit_rate': 10, 'status': 'cleared'})
        line.discount = 10
        bom = line.x_bom_id
        self.assertTrue(bom)
        if not native:
            self.env['tender.costline'].create({
                'tender_id': self.tender.id, 'sale_order_line_id': line.id,
                'bom_id': bom.id, 'description': 'Award material', 'rate': 10, 'quantity': 2,
            })
        extra = self.env['sale.order.line']
        if multi:
            extra = self._line(self._package('Second award package'), item_ref='2.1', amount=250)
            self.env['tender.costline'].create({
                'tender_id': self.tender.id, 'sale_order_line_id': extra.id,
                'bom_id': extra.x_bom_id.id, 'description': 'Second material', 'rate': 20, 'quantity': 2,
            })
        if integrated:
            action = self.tender.action_open_project_sales_from_tender()
            lead = self.env['crm.lead'].browse(action['res_id'])
        company_type = type(self.company)
        with patch.object(company_type, '_get_tender_role_user', return_value=self.env.user):
            role = self.tender._required_tender_amount_approval_role()
            etb = self.env['res.currency'].with_context(active_test=False).search([('name', '=', 'ETB')], limit=1)
            rate = 123.0 if line.order_id.currency_id != etb else 1.0
            self.tender.sudo().write({
                'x_outcome_type': 'won', 'x_tender_approval_user_id': self.env.user.id,
                'x_tender_approval_role': role,
                'x_tender_approval_amount': self.tender._tender_amount_to_approve(),
                'x_tender_approval_signature': self.tender._tender_amount_approval_signature(),
                'x_tender_exchange_snapshot': {str(order.id): {
                    'date': str(order.date_order.date()),
                    'currency_id': order.currency_id.id, 'etb_id': etb.id, 'rate': rate,
                } for order in (line | extra).order_id},
            })
            with self.assertRaises(UserError):
                self.tender.action_create_project()
            attachment = self.env['ir.attachment'].create({'name': 'Signed contract.pdf', 'datas': 'dGVzdA=='})
            self.tender.x_signed_contract_attachment_id = attachment
            bond = self._authorized_test_bond()
            with self.assertRaises(UserError):
                self.tender.action_create_project()
            # Confirmation controls have separate workflow tests. Confirm the
            # fixture order so this test can isolate the handover.
            self.partner.credit_limit = 1000000
            from contextlib import ExitStack
            with ExitStack() as stack:
                order_type = type(line.order_id)
                stack.enter_context(patch.object(order_type, '_check_tender_confirmation', return_value=None))
                # The Sales/CRM addon owns its payment and approval workflow.
                # This handover test isolates it from the project-transfer assertions.
                if hasattr(order_type, '_requires_prepaid_payment'):
                    stack.enter_context(patch.object(order_type, '_requires_prepaid_payment', return_value=False))
                if hasattr(order_type, '_get_approval_progress'):
                    stack.enter_context(patch.object(order_type, '_get_approval_progress',
                                                     return_value={'approved': [], 'rejected': [], 'pending': [], 'missing': []}))
                (line | extra).order_id.action_confirm()
            if integrated:
                # Confirmation policy is covered separately. Link the confirmed
                # fixture orders to exercise the award and handover bridge.
                (line | extra).order_id.write({'opportunity_id': lead.id, 'x_sales_type': 'project'})
                template = self.env['project.project'].create({
                    'name': 'Tender handover template', 'company_id': self.company.id, 'is_template': True,
                })
                self.env['project.task'].create({'name': 'Template mobilization', 'project_id': template.id})
                (line | extra).order_id[:1].x_sales_project_template_id = template
                self.tender.sudo().write({
                    'x_tender_approval_amount': self.tender._tender_amount_to_approve(),
                    'x_tender_approval_signature': self.tender._tender_amount_approval_signature(),
                })
            prior_project = self.env['project.project']
            if existing:
                prior_project = self.env['project.project'].create({
                    'name': 'Existing Sales project', 'company_id': self.company.id,
                    'partner_id': self.partner.id,
                })
                if 'x_project_record_id' in self.tender._fields:
                    self.tender.sudo().write({'x_project_record_id': prior_project.id})
                else:
                    prior_project.x_tender_id = self.tender
            self.tender.action_create_project()
            project = self.tender.x_project_id
            if integrated:
                self.assertEqual(lead.x_project_record_id, project)
                self.assertFalse(project.active)
                self.assertEqual((line | extra).order_id[:1].x_project_handover_status, 'pending')
                self.assertTrue(self.env['project.task'].with_context(active_test=False).search([
                    ('project_id', '=', project.id), ('name', '=', 'Template mobilization')]))
            if existing:
                self.assertEqual(project, prior_project)
                self.assertTrue(project.account_id)
                if 'analytic_account_id' in line.order_id._fields:
                    self.assertEqual(line.order_id.analytic_account_id, project.account_id)
                if 'x_project_id' in line.order_id._fields:
                    self.assertEqual(line.order_id.x_project_id, project)
            self.assertEqual(project.x_tender_id, self.tender)
            bond.action_link_tender_project()
            self.assertEqual(bond.project_id, project)
            boq = self.env['project.tender.boq'].search([
                ('project_id', '=', project.id), ('tender_boq_package_id', '=', package.id),
                ('is_section', '=', False),
            ])
            self.assertEqual(len(boq), 1)
            self.assertEqual(boq.name, line.name)
            self.assertTrue(boq.bom_id.line_ids)
            self.assertTrue(boq.contract_rate_locked)
            self.assertEqual(boq.source_tender_line_id, line)
            self.assertAlmostEqual(boq.tender_etb_rate, rate, places=6)
            self.assertAlmostEqual(boq.unit_rate_etb, line.price_unit * 0.9 * boq.tender_etb_rate, places=2)
            original_rate = boq.unit_rate_etb
            boq.bom_id.line_ids[:1].write({'unit_cost_etb': 999})
            self.assertEqual(boq.unit_rate_etb, original_rate)
            self.tender._sync_tender_boq_bom_to_project(project)
            if extra:
                transferred = self.env['project.tender.boq'].search([
                    ('project_id', '=', project.id), ('source_tender_line_id', '=', extra.id)])
                self.assertEqual(len(transferred), 1)
                self.assertTrue(transferred.contract_rate_locked)
                self.assertTrue(transferred.bom_id.line_ids)
                self.assertEqual(extra.order_id.x_project_id, project) if 'x_project_id' in extra.order_id._fields else None
            self.assertEqual(self.env['project.tender.boq'].search_count([
                ('project_id', '=', project.id), ('source_tender_line_id', '=', line.id)]), 1)
            self.tender.action_create_project()
            self.assertEqual(self.tender.x_project_id, project)

    def _authorized_test_bond(self):
        from odoo import fields
        from datetime import timedelta
        today = fields.Date.context_today(self.tender)
        bond = self.env['project.performance.bond.request'].create({
            'tender_id': self.tender.id, 'contract_reference': self.tender.x_tender_code,
            'company_id': self.tender.company_id.id, 'currency_id': self.tender.currency_id.id,
            'guarantee_type': 'other', 'amount': 100,
            'issue_date': today, 'expiry_date': today + timedelta(days=30),
        })
        bond.action_submit()
        bond.action_approve_dm()
        bond.action_authorize()
        return bond

    def test_sensitive_tender_records_are_company_scoped(self):
        other_company = self.env['res.company'].create({'name': 'Other Tender Company'})
        other = self.env['crm.lead'].sudo().create({
            'name': 'Other company tender', 'company_id': other_company.id,
            'x_is_tender': True, 'type': 'opportunity',
        })
        own = self.env['tender.opening.tech'].sudo().create({'tender_id': self.tender.id})
        foreign = self.env['tender.opening.tech'].sudo().create({'tender_id': other.id})
        user = self._checklist_user('company_scoped_reviewer')
        records = self.env['tender.opening.tech'].with_user(user).with_context(
            allowed_company_ids=[self.company.id]).search([('id', 'in', (own | foreign).ids)])
        self.assertEqual(records.ids, own.ids)

    def test_system_admin_stage_override_requires_reason_and_logs(self):
        stage = self.env.ref('acme_tender_management.stage_tender_submitted')
        wizard = self.env['tender.stage.exception'].create({
            'tender_id': self.tender.id, 'stage_id': stage.id, 'reason': 'Approved emergency exception',
        })
        wizard.action_apply()
        self.assertEqual(self.tender.stage_id, stage)
        self.assertFalse(self.tender.x_submission_snapshot_ids)
        wizard.stage_id = self.env.ref('acme_tender_management.stage_tender_identified')
        wizard.action_apply()
        self.assertEqual(self.tender.stage_id, wizard.stage_id)
        self.assertFalse(self.tender.x_submission_snapshot_ids)
        self.assertTrue(self.tender.message_ids.filtered(
            lambda message: 'Approved emergency exception' in (message.body or '')))
        wizard.reason = ' '
        with self.assertRaises(UserError):
            wizard.action_apply()

    def test_non_admin_cannot_forge_stage_override(self):
        user = self._checklist_user('stage_override_reviewer')
        wizard = self.env['tender.stage.exception'].sudo().create({
            'tender_id': self.tender.id,
            'stage_id': self.env.ref('acme_tender_management.stage_tender_submitted').id,
            'reason': 'Attempt',
        })
        with self.assertRaises(UserError):
            wizard.with_user(user).action_apply()

    def test_separate_signed_packages_require_distinct_approved_files(self):
        attachments = self.env['ir.attachment'].create([
            {'name': 'Technical.pdf', 'datas': base64.b64encode(b'technical')},
            {'name': 'Financial.pdf', 'datas': base64.b64encode(b'financial')},
        ])
        self.tender.write({'x_separate_submission_packages': True,
                           'x_signed_technical_package_id': attachments[0].id,
                           'x_signed_financial_package_id': attachments[0].id})
        with self.assertRaises(UserError):
            self.tender.action_approve_signed_package()
        self.tender.x_signed_financial_package_id = attachments[1]
        self.tender.action_approve_signed_package()
        self.assertTrue(self.tender._signed_packages_approved())
        attachments[1].datas = base64.b64encode(b'changed')
        self.assertFalse(self.tender._signed_packages_approved())

    def test_performance_bond_selection_rejects_advance_and_released(self):
        bond = self._authorized_test_bond()
        self.assertEqual(self.tender._authorized_tender_performance_bond(), bond)
        self.env['ir.config_parameter'].sudo().set_param('project_boq_bom.admin_validation_override', 'True')
        bond.write({'guarantee_purpose': 'advance'})
        self.assertFalse(self.tender._authorized_tender_performance_bond())
        bond.write({'guarantee_purpose': 'performance'})
        original_authorizer = bond.authorized_by
        unauthorized = new_test_user(self.env, login='invalid_bond_authorizer', groups='base.group_user')
        bond.write({'authorized_by': unauthorized.id})
        self.assertFalse(self.tender._authorized_tender_performance_bond())
        bond.write({'authorized_by': original_authorizer.id})
        bond.action_release()
        self.assertFalse(self.tender._authorized_tender_performance_bond())

    def test_vendor_price_reference_is_scoped_and_dated(self):
        from odoo import fields
        from datetime import timedelta
        today = fields.Date.context_today(self.tender)
        product = self.env['product.product'].create({'name': 'Vendor reference goods', 'type': 'consu'})
        values = {'partner_id': self.partner.id, 'product_tmpl_id': product.product_tmpl_id.id,
                  'company_id': self.company.id, 'currency_id': self.company.currency_id.id}
        self.env['product.supplierinfo'].create(dict(values, price=10, date_start=today - timedelta(days=10)))
        latest = self.env['product.supplierinfo'].create(dict(values, price=80, discount=10, date_start=today))
        self.env['product.supplierinfo'].create(dict(values, price=999, date_start=today + timedelta(days=1)))
        item = self._line(self._package('Vendor reference'))
        component = self.env['tender.costline'].create({
            'sale_order_line_id': item.id, 'component_type_id': self.env.ref('acme_tender_management.component_type_stock').id,
            'product_id': product.id, 'rate_date': today,
        })
        reference = component._stock_reference_values(product, self.company, self.company.currency_id, today)
        self.assertEqual(reference['vendor_priceinfo_id'], latest.id)
        self.assertAlmostEqual(reference['rate'], 72)
        self.assertEqual(component.source_of_rate, 'last_purchase')
        self.assertAlmostEqual(component.unit_rate, 0)
        self.assertFalse(component.last_purchase_order_ref)
        with self.assertRaises(UserError):
            component.action_refresh_last_purchase_price()

    def test_preproject_bond_uses_project_approval_workflow(self):
        from odoo import fields
        from datetime import timedelta
        today = fields.Date.context_today(self.tender)
        bond = self.env['project.performance.bond.request'].create({
            'tender_id': self.tender.id, 'contract_reference': self.tender.x_tender_code,
            'company_id': self.tender.company_id.id, 'currency_id': self.tender.currency_id.id,
            'guarantee_type': 'other', 'amount': 100,
            'issue_date': today, 'expiry_date': today + timedelta(days=30),
        })
        self.assertFalse(bond.project_id)
        bond.action_submit()
        bond.action_approve_dm()
        bond.action_authorize()
        self.assertEqual(bond.state, 'authorized')
        with self.assertRaises(UserError):
            bond.write({'tender_id': False})
        self.assertIn(bond.id, self.env['project.performance.bond.request'].search(
            self.tender.action_view_tender_performance_bonds()['domain']).ids)

    def test_openings_and_outcome_cannot_link_other_tender(self):
        other = self._tender_at_stage('identified')
        tech = self.env['tender.opening.tech'].create({'tender_id': other.id})
        with self.assertRaises(ValidationError):
            self.tender.write({'x_opening_tech_id': tech.id})
        with self.assertRaises(ValidationError):
            self.env['tender.opening.fin'].create({'tender_id': self.tender.id, 'tech_opening_id': tech.id})
        outcome = self.env['tender.outcome'].sudo().create({'tender_id': other.id, 'outcome_type': 'lost'})
        with self.assertRaises(ValidationError):
            self.tender.sudo().write({'x_outcome_id': outcome.id})

    def _line(self, package, item_ref='1.1', amount=100.0):
        order = package.current_order_id
        if not order:
            self.env['sale.order'].create({
                'partner_id': self.partner.id,
                'company_id': self.company.id,
                'x_tender_id': self.tender.id,
                'x_tender_boq_package_id': package.id,
                'x_is_tender_quotation': True,
            })
            order = package.current_order_id or package.order_ids[:1]
        return self.env['sale.order.line'].create({
            'order_id': order.id,
            'product_id': self.product.id,
            'name': 'Tender BOQ Item',
            'x_item_ref': item_ref,
            'x_bill_no': '1',
            'product_uom_id': self.env.ref('uom.product_uom_unit').id,
            'product_uom_qty': 2.0,
            'price_unit': amount,
            'x_boq_unit_rate': amount,
        })

    def test_internal_reference_matching_and_item_request(self):
        self.product.default_code = 'TENDER-TEST-REF'
        wizard = self.env['tender.boq.import.wizard'].create({
            'tender_id': self.tender.id, 'package_id': self._package('Reference matching').id,
            'file': base64.b64encode(b'test'), 'filename': 'test.xlsx',
        })
        self.assertEqual(wizard._find_product('TENDER-TEST-REF', reference_only=True), self.product)
        self.env['product.product'].create({
            'name': 'Ambiguous tender product', 'default_code': 'TENDER-TEST-REF',
        })
        self.assertFalse(wizard._find_product('TENDER-TEST-REF', reference_only=True))
        line = self._line(wizard.package_id)
        line.write({'product_id': False, 'x_boq_product_reference': 'MISSING-REF'})
        with patch.object(type(self.company), '_get_tender_role_user', return_value=self.env.user):
            action = line.action_request_tender_item()
        self.assertEqual(action['res_id'], line.x_item_request_id.id)
        self.assertEqual(line.action_request_tender_item()['res_id'], action['res_id'])
        self.assertTrue(any('unmatched' in error for error in line.order_id._tender_boq_validation_errors()))
        product = self.env['product.product'].create({'name': 'Requested item', 'default_code': 'MISSING-REF'})
        line.action_match_tender_product()
        self.assertEqual(line.product_id, product)

    def test_importer_detects_grouped_multirow_headers(self):
        wizard_model = self.env['tender.boq.import.wizard']
        rows = [
            ('S/N', 'Description', 'Unit', 'Qty', 'Foreign Portion (EURO)', '', '', 'Local Portion (ETB)'),
            ('', '', '', '', 'Unit rate FOB', 'Total amount FOB', 'Total Freight', 'Unit rate'),
            ('1.1', 'Pump', 'pcs', 2, 100, 200, 5, 10000),
        ]
        self.assertEqual(wizard_model._guess_header_depth(rows, 0), 2)
        headers = wizard_model._combined_header(rows, 0, 2)
        self.assertEqual(headers[4], 'Foreign Portion (EURO) / Unit rate FOB')
        self.assertEqual(headers[5], 'Total amount FOB')
        self.assertEqual(headers[7], 'Local Portion (ETB) / Unit rate')

    def test_importer_imports_multiple_bill_worksheets(self):
        package = self._package('Multi Worksheet Import')
        workbook = Workbook()
        first = workbook.active
        first.title = 'Bill No 1'
        first.append(['BILL NO. 1'])
        first.append([])
        first.append(['Item', 'Item Description', 'Unit', 'QTY', 'Unit Price (ETB)', 'Total Amount (ETB)'])
        first.append([1, 'First bill line', 'No.', 2, 100, 200])
        second = workbook.create_sheet('Bill No 2')
        second.append(['BILL NO. 2'])
        second.append([])
        second.append(['Item', 'Item Description', 'Unit', 'QTY', 'Unit Price (ETB)', 'Total Amount (ETB)'])
        second.append([1, 'Second bill line', 'No.', 3, 50, 150])
        buffer = io.BytesIO()
        workbook.save(buffer)
        wizard = self.env['tender.boq.import.wizard'].create({
            'tender_id': self.tender.id,
            'package_id': package.id,
            'file': base64.b64encode(buffer.getvalue()),
            'filename': 'multi_bill.xlsx',
            'import_type': 'boq',
            'import_all_boq_sheets': True,
        })
        wizard.write({'sheet_name': 'Bill No 1'})
        wizard.action_analyze_workbook()
        self.assertEqual(set(wizard.column_mapping_ids.mapped('target_field')) & {'description', 'quantity'}, {'description', 'quantity'})
        self.assertTrue(wizard._mapped_rows(limit=1)[0])
        wizard.action_import()
        lines = package.boq_line_ids.filtered(lambda line: not line.display_type)
        self.assertEqual(len(lines), 2)
        self.assertEqual(set(lines.mapped('x_bill_no')), {'1', '2'})
        self.assertEqual(set(lines.mapped('x_item_ref')), {'1.1', '2.1'})
        self.assertIn('Bill No 1', wizard.result_message)
        self.assertIn('Bill No 2', wizard.result_message)

    def test_complete_import_detects_customer_named_boq_sheets(self):
        package = self._package('Customer Named Sheets')
        workbook = Workbook()
        workbook.active.title = 'Grd Sum'
        workbook.active.append(['Project Name', 'Total Price (ETB)'])
        for number in (1, 2):
            sheet = workbook.create_sheet('Bl %s' % number)
            sheet.append(['Price Schedule'])
            sheet.append(['Item No', 'Description', 'Unit', 'Qty', 'Unit Price (ETB)', 'Total Price (ETB)'])
            sheet.append(['%s.1' % number, 'Pump %s' % number, 'Pcs', 2, 100, 200])
        buffer = io.BytesIO()
        workbook.save(buffer)
        wizard = self.env['tender.boq.import.wizard'].create({
            'tender_id': self.tender.id, 'package_id': package.id,
            'file': base64.b64encode(buffer.getvalue()), 'filename': 'customer.xlsx',
            'import_type': 'complete',
        })
        wizard.action_import()
        self.assertEqual(len(package.boq_line_ids.filtered(lambda line: not line.display_type)), 2)
        self.assertIn('BOQ worksheets imported: 2', wizard.result_message)

    def test_import_retains_breakdown_without_counting_it_twice(self):
        package = self._package('Breakdown Import')
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = 'Lot 2'
        sheet.append(['No', 'Description', 'Unit', 'Qty', 'Inland Transport (ETB)',
                      'Customs Duties (ETB)', 'Total Price Foreign (EURO)', 'Total Local Price (ETB)'])
        sheet.append(['1.1', 'Pump', 'Pcs', 2, 20, 30, 10, 50])
        buffer = io.BytesIO()
        workbook.save(buffer)
        wizard = self.env['tender.boq.import.wizard'].create({
            'tender_id': self.tender.id, 'package_id': package.id,
            'file': base64.b64encode(buffer.getvalue()), 'filename': 'breakdown.xlsx',
        })
        wizard.action_analyze_workbook()
        wizard.action_preview()
        rows, _warnings, _currency, _etb, _date = wizard._mapped_rows()
        self.assertEqual(len(rows[0]['source_columns']), 8)
        self.assertEqual(len([c for c in rows[0]['components'] if c['included']]), 2)
        wizard.action_import()
        line = package.boq_line_ids.filtered(lambda row: not row.display_type)
        self.assertEqual(len(line.x_boq_import_source_data['source_columns']), 8)
        self.assertEqual(len(line.x_boq_price_component_ids.filtered('included_in_total')), 2)

    def test_boq_workspace_shows_source_headings_and_values(self):
        package = self._package('Excel Columns Workspace')
        line = self._line(package, '1.1', 100)
        line.x_boq_import_source_data = {'source_columns': [
            {'column': 'A', 'heading': 'Description', 'value': 'Pump'},
            {'column': 'L', 'heading': 'Total Price Foreign (EURO)', 'value': 123},
            {'column': 'M', 'heading': 'Local Costs (ETB)', 'value': 456},
        ]}
        self.tender.x_selected_boq_package_id = package
        self.tender.x_show_boq_excel_columns = True
        table = self.tender.x_selected_boq_source_table
        self.assertIn('Total Price Foreign (EURO)', table)
        self.assertIn('Local Costs (ETB)', table)
        self.assertIn('456', table)
        self.tender.x_show_boq_excel_columns = False
        self.assertFalse(self.tender.x_selected_boq_source_table)

    def test_document_purchase_approval_fields_cannot_be_written_directly(self):
        user = new_test_user(self.env, login='tender_dpr_guard', groups='base.group_user')
        request = self.env['tender.document.purchase.request'].with_user(user).browse()
        with self.assertRaises(UserError):
            request.write({'state': 'approved'})

    def test_same_item_reference_is_independent_per_package(self):
        first = self._package('Package One')
        second = self._package('Package Two')
        first_line = self._line(first, '1.1', 100.0)
        second_line = self._line(second, '1.1', 250.0)
        self.assertEqual(first_line.x_tender_boq_package_id, first)
        self.assertEqual(second_line.x_tender_boq_package_id, second)
        self.assertEqual(first_line.order_id.x_tender_id, second_line.order_id.x_tender_id)

    def test_summary_uses_customer_selling_amount(self):
        package = self._package('Selling Amount Package')
        line = self._line(package, '1.1', 275.0)
        line.write({'discount': 10.0})
        line._compute_boq_amount()
        self.tender._sync_bill_summaries()
        summary = package.summary_ids.filtered(lambda row: row.bill_no == '1')
        self.assertEqual(len(summary), 1)
        self.assertAlmostEqual(summary.amount, line.price_subtotal, places=2)
        self.assertAlmostEqual(summary.amount, 495.0, places=2)
        self.assertEqual(summary.cost_build_up_amount, 0.0)

    def test_line_unlink_invalidates_quotation_without_undefined_orders(self):
        package = self._package('Unlink Regression')
        line = self._line(package, '1.1', 100.0)
        order = line.order_id
        line.unlink()
        self.assertFalse(order.order_line.filtered(lambda row: not row.display_type))

    def test_apply_overall_margin_syncs_from_tender(self):
        package = self._package('Margin Sync Regression')
        line = self._line(package, '1.1', 100.0)
        self.assertTrue(line.order_id.action_apply_overall_margin())
        self.assertEqual(len(package.summary_ids.filtered(lambda row: row.bill_no == '1')), 1)

    def test_imported_summary_is_independent_of_boq_rollup(self):
        package = self._package('Independent Summary')
        line = self._line(package, '1.1', 100.0)
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = 'Summary Bills'
        sheet.append(['Bill No.', 'Description', 'Quantity', 'Unit', 'Customer Selling Amount', 'Customer Selling Amount (ETB)'])
        sheet.append(['1', 'Customer supplied bill description', 2, 'Lot', 777.0, 777.0])
        wizard = self.env['tender.boq.import.wizard'].create({
            'tender_id': self.tender.id, 'package_id': package.id,
            'file': base64.b64encode(b'workbook placeholder'),
            'filename': 'independent_summary.xlsx', 'import_type': 'summary',
        })
        wizard._import_summary_sheet(workbook, required=True)
        summary = package.summary_ids.filtered(lambda row: row.bill_no == '1')
        self.assertFalse(summary.generated_from_boq)
        line.write({'price_unit': 250.0})
        self.tender._sync_bill_summaries()
        self.assertAlmostEqual(summary.amount, 777.0, places=2)
        self.assertEqual(len(package.summary_ids.filtered(lambda row: row.bill_no == '1')), 1)

    def test_package_item_count_uses_only_current_revision(self):
        package = self._package('Current Revision Count')
        first = self._line(package, '1.1', 100.0)
        second_order = self.env['sale.order'].create({
            'partner_id': self.partner.id, 'company_id': self.company.id,
            'x_tender_id': self.tender.id, 'x_tender_boq_package_id': package.id,
            'x_is_tender_quotation': True, 'x_tender_revision': first.order_id.x_tender_revision + 1,
        })
        self.env['sale.order.line'].create({
            'order_id': second_order.id, 'name': 'Current revision line one',
            'x_item_ref': '1.1', 'x_bill_no': '1', 'product_uom_id': self.env.ref('uom.product_uom_unit').id,
            'product_uom_qty': 1.0, 'price_unit': 100.0, 'x_boq_unit_rate': 100.0,
        })
        self.env['sale.order.line'].create({
            'order_id': second_order.id, 'name': 'Current revision line two',
            'x_item_ref': '1.2', 'x_bill_no': '1', 'product_uom_id': self.env.ref('uom.product_uom_unit').id,
            'product_uom_qty': 1.0, 'price_unit': 100.0, 'x_boq_unit_rate': 100.0,
        })
        self.assertEqual(package.current_order_id, second_order)
        self.assertEqual(package.item_count, 2)

    def test_product_free_lines_are_tender_only_and_use_company_revenue_account(self):
        package = self._package('Product-free Quotation')
        order = package.current_order_id
        if not order:
            order = self.env['sale.order'].create({
                'partner_id': self.partner.id, 'company_id': self.company.id,
                'x_tender_id': self.tender.id, 'x_tender_boq_package_id': package.id,
                'x_is_tender_quotation': True,
            })
        account = self.env['account.account'].create({
            'name': 'Tender Product-free Revenue Test',
            'code': 'TST%s' % package.id,
            'account_type': 'income',
            'company_ids': [(6, 0, [self.company.id])],
        })
        self.company.x_tender_income_account_id = account
        line = self.env['sale.order.line'].create({
            'order_id': order.id, 'name': 'Manual service description',
            'x_item_ref': '1.1', 'x_bill_no': '1', 'product_uom_id': self.env.ref('uom.product_uom_unit').id,
            'product_uom_qty': 1.0, 'price_unit': 100.0,
            'x_tender_productless': True,
        })
        invoice_values = line._prepare_invoice_line()
        self.assertFalse(invoice_values.get('product_id'))
        self.assertEqual(invoice_values.get('account_id'), account.id)
        standard = self.env['sale.order'].create({'partner_id': self.partner.id, 'company_id': self.company.id})
        with self.assertRaises(UserError):
            self.env['sale.order.line'].create({
                'order_id': standard.id, 'name': 'Product-free standard line',
                'product_uom_id': self.env.ref('uom.product_uom_unit').id,
                'product_uom_qty': 1.0, 'price_unit': 100.0,
            })

    def test_customer_export_omits_internal_bom_costs(self):
        package = self._package('Export Package')
        self.env['tender.bill.summary'].create({
            'tender_id': self.tender.id,
            'package_id': package.id,
            'bill_no': '1',
            'bill_category': 'Site Works',
            'description': 'Site Works',
            'amount': 1000.0,
            'amount_etb': 1000.0,
            'cost_build_up_amount': 700.0,
            'cost_build_up_amount_etb': 700.0,
        })
        wizard = self.env['tender.boq.export.wizard'].create({
            'tender_id': self.tender.id,
            'package_id': package.id,
            'export_type': 'customer',
        })
        wizard.action_export()
        workbook = load_workbook(io.BytesIO(base64.b64decode(wizard.file_data)), data_only=True)
        self.assertNotIn('BOM', workbook.sheetnames)
        values = {str(cell.value) for sheet in workbook.worksheets for row in sheet.iter_rows() for cell in row if cell.value is not None}
        self.assertNotIn('Cost Build-up', values)
        self.assertNotIn('Cost Build-up (ETB)', values)
        self.assertIn('Customer Selling Amount', values)

    def test_customer_summary_export_columns_reimport_as_selling_amounts(self):
        package = self._package('Summary Round Trip Package')
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = 'Summary Bills'
        sheet.append(['Bill No.', 'Description', 'Quantity', 'Unit', 'Customer Selling Amount', 'Customer Selling Amount (ETB)'])
        sheet.append(['4', 'Imported customer bill', 3, 'Lot', 875.5, 875.5])
        wizard = self.env['tender.boq.import.wizard'].create({
            'tender_id': self.tender.id,
            'package_id': package.id,
            'file': base64.b64encode(b'workbook placeholder'),
            'filename': 'customer_summary.xlsx',
            'import_type': 'summary',
        })
        created, updated = wizard._import_summary_sheet(workbook, required=True)
        summary = package.summary_ids.filtered(lambda row: row.bill_no == '4')
        self.assertEqual((created, updated), (1, 0))
        self.assertAlmostEqual(summary.amount, 875.5, places=2)
        self.assertAlmostEqual(summary.amount_etb, 875.5, places=2)
        self.tender._sync_bill_summaries()
        self.assertAlmostEqual(summary.amount, 875.5, places=2)

    def test_job_position_resolver_requires_exactly_one_active_employee(self):
        company = self.env['res.company'].create({'name': 'Tender Role Resolver Test Company'})
        with self.assertRaises(UserError):
            company._get_tender_role_user('dm')
        job = self.env['hr.job'].create({
            'name': 'Department Manager',
            'company_id': company.id,
        })
        user = new_test_user(self.env, login='tender_dm_one', groups='base.group_user')
        self.env['hr.employee'].create({
            'name': 'Department Manager One',
            'company_id': company.id,
            'job_id': job.id,
            'user_id': user.id,
        })
        self.assertEqual(company._get_tender_role_user('dm'), user)
        second_user = new_test_user(self.env, login='tender_dm_two', groups='base.group_user')
        self.env['hr.employee'].create({
            'name': 'Department Manager Two',
            'company_id': company.id,
            'job_id': job.id,
            'user_id': second_user.id,
        })
        with self.assertRaises(UserError):
            company._get_tender_role_user('dm')

    def test_latest_package_revision_is_the_only_current_revision(self):
        package = self._package('Revisions')
        first = self.env['sale.order'].create({
            'partner_id': self.partner.id, 'company_id': self.company.id,
            'x_tender_id': self.tender.id, 'x_tender_boq_package_id': package.id,
            'x_is_tender_quotation': True, 'x_tender_revision': 1,
        })
        second = self.env['sale.order'].create({
            'partner_id': self.partner.id, 'company_id': self.company.id,
            'x_tender_id': self.tender.id, 'x_tender_boq_package_id': package.id,
            'x_is_tender_quotation': True, 'x_tender_revision': 2,
        })
        self.assertNotEqual(first, second)
        self.assertEqual(package.current_order_id, second)

    def test_package_duplication_remaps_order_lines_and_is_independent(self):
        source = self._package('Package To Copy')
        original_line = self._line(source, '2.1', 125.0)
        source.action_duplicate_package()
        duplicate = self.env['tender.boq.package'].search([
            ('tender_id', '=', self.tender.id), ('id', '!=', source.id),
        ], order='id desc', limit=1)
        self.assertTrue(duplicate)
        self.assertNotEqual(source.reference, duplicate.reference)
        copied_line = duplicate.current_order_id.order_line.filtered(lambda line: line.x_item_ref == '2.1')
        self.assertEqual(len(copied_line), 1)
        self.assertEqual(copied_line.x_tender_boq_package_id, duplicate)
        copied_line.write({'price_unit': 900.0})
        self.assertNotEqual(original_line.price_unit, copied_line.price_unit)

    def test_approval_basis_uses_all_active_package_quotations(self):
        first_package = self._package('Threshold Package One')
        second_package = self._package('Threshold Package Two')
        first_line = self._line(first_package, '3.1', 100.0)
        second_line = self._line(second_package, '3.1', 200.0)
        expected = first_line.order_id.amount_total + second_line.order_id.amount_total
        self.assertAlmostEqual(first_line.order_id._tender_approval_basis_amount(), expected, places=2)
        self.assertAlmostEqual(self.tender._tender_amount_to_approve(), expected, places=2)
        signature_before = first_line.order_id._tender_approval_signature()
        final_signature_before = self.tender._tender_amount_approval_signature()
        second_line.write({'price_unit': 350.0})
        self.assertNotEqual(first_line.order_id._tender_approval_signature(), signature_before)
        self.assertNotEqual(self.tender._tender_amount_approval_signature(), final_signature_before)
        second_package.write({'active': False, 'state': 'cancelled'})
        self.assertAlmostEqual(self.tender._tender_amount_to_approve(), first_line.order_id.amount_total, places=2)

    def test_approval_authority_uses_combined_package_value(self):
        first = self._line(self._package('Aggregate A'), '1', 300000)
        second = self._line(self._package('Aggregate B'), '1', 300000)
        self.assertEqual(self.tender._required_tender_amount_approval_role(), 'dgm')
        first.write({'price_unit': 1100000})
        second.write({'price_unit': 1100000})
        self.assertEqual(self.tender._required_tender_amount_approval_role(), 'gm')

    def test_opening_reminder_closes_when_report_is_attached(self):
        from odoo import fields
        from datetime import timedelta
        tender = self._tender_at_stage('under_evaluation')
        tender.sudo().write({'x_tech_opening_date': fields.Datetime.now() - timedelta(days=1)})
        self.env['crm.lead']._cron_check_tender_deadlines()
        reminders = tender.activity_ids.filtered(lambda a: a.x_tender_deadline_key == 'Technical Opening')
        self.assertTrue(reminders)
        attachment = self.env['ir.attachment'].create({'name': 'Opening.pdf', 'datas': base64.b64encode(b'report')})
        opening = self.env['tender.opening.tech'].create({'tender_id': tender.id,
                                                         'report_attachment_id': attachment.id})
        tender.sudo().write({'x_opening_tech_id': opening.id})
        self.env['crm.lead']._cron_check_tender_deadlines()
        self.assertFalse(tender.activity_ids.filtered(lambda a: a.x_tender_deadline_key == 'Technical Opening'))

    def test_security_recovery_has_office_manager_and_is_not_duplicated(self):
        tender = self._tender_at_stage('preparation')
        tender.sudo().write({'x_bid_security_required': True})
        with patch.object(type(self.company), '_get_tender_role_user', return_value=self.env.user), \
             patch.object(type(tender), '_write_tender_stage', return_value=True):
            tender.action_issue_bid_security()
            tender.action_issue_bid_security()
        activities = tender.activity_ids.filtered(lambda a: (a.summary or '').startswith('Bid Security Recovery Tracking:'))
        self.assertEqual(len(activities), 1)
        self.assertEqual(activities.user_id, self.env.user)
        self.assertEqual(tender.x_bid_security_recovery_activity_id, activities)

    def _tender_at_stage(self, stage):
        return self.env['crm.lead'].sudo().create({
            'name': 'Control test ' + stage, 'type': 'opportunity', 'x_is_tender': True,
            'partner_id': self.partner.id, 'company_id': self.company.id,
            'stage_id': self.env.ref('acme_tender_management.stage_tender_' + stage).id,
        })

    def test_no_security_skips_issuance_but_not_submission_controls(self):
        tender = self._tender_at_stage('preparation')
        with patch.object(type(tender), '_write_tender_stage', return_value=True) as move:
            tender.action_tender_next_stage()
        self.assertEqual(move.call_args.args[0]['stage_id'],
                         self.env.ref('acme_tender_management.stage_tender_submitted').id)
        with self.assertRaises(UserError):
            tender.action_tender_next_stage()
        with self.assertRaises(UserError):
            tender.action_issue_bid_security()
        tender.sudo().write({'x_bid_security_required': True})
        with patch.object(type(tender), '_write_tender_stage', return_value=True) as move:
            tender.action_tender_next_stage()
        self.assertEqual(move.call_args.args[0]['stage_id'],
                         self.env.ref('acme_tender_management.stage_tender_bid_security_issued').id)

    def test_required_purchase_needs_approved_request(self):
        tender = self._tender_at_stage('identified')
        folder = self.env['documents.document'].create({'name': 'Purchase folder', 'type': 'folder'})
        doc = self.env['documents.document'].create({'name': 'Notice', 'type': 'binary',
            'folder_id': folder.id, 'datas': base64.b64encode(b'notice')})
        from odoo import fields
        tender.write({'x_tender_number': 'P-1', 'x_issuer_id': self.partner.id,
            'x_source': 'client_invitation', 'x_submission_deadline': fields.Datetime.now(),
            'x_documents_folder_id': folder.id, 'x_tender_source_document_id': doc.id,
            'x_document_purchase_required': True})
        with self.assertRaises(UserError):
            tender.action_tender_next_stage()
        with patch.object(type(self.company), '_get_tender_role_user', return_value=self.env.user), \
             patch.object(type(self.company), '_get_tender_role_user_any', return_value=self.env.user):
            request = self.env['tender.document.purchase.request'].sudo().create({
                'lead_id': tender.id, 'employee_id': self.env.user.employee_id.id or
                    self.env['hr.employee'].create({'name': 'Purchase tester', 'company_id': self.company.id}).id,
                'amount': 10, 'purpose_reference': 'P-1', 'state': 'pending_dm'})
        with self.assertRaises(UserError):
            tender.action_tender_next_stage()
        request.sudo().write({'state': 'approved'})
        with self.assertRaisesRegex(UserError, 'Posted vendor bill'):
            tender.action_tender_next_stage()
        with patch.object(type(request), '_is_payment_confirmed', return_value=True):
            tender.action_tender_next_stage()
        self.assertEqual(tender.stage_id.x_tender_stage_code, 'registered')

    def test_system_admin_can_override_cost_review_checks(self):
        tender = self._tender_at_stage('preparation').with_user(self.env.ref('base.user_admin'))
        tender.action_review_tender_cost()
        self.assertEqual(tender.x_edm_cost_review_user_id, self.env.ref('base.user_admin'))
        tender.action_approve_tender_pricing()
        self.assertEqual(tender.x_dm_pricing_user_id, self.env.ref('base.user_admin'))

    def test_dm_pricing_requires_current_edm_review(self):
        tender = self._tender_at_stage('preparation')
        reviewer = new_test_user(self.env, login='pricing_reviewer',
            groups='acme_tender_management.group_tender_reviewer,acme_tender_management.group_tender_approver')
        with patch.object(type(self.company), '_get_tender_role_user', return_value=reviewer):
            with self.assertRaisesRegex(UserError, 'EDM'):
                tender.with_user(reviewer).action_approve_tender_pricing()

    def test_cost_report_shows_missing_cost_and_basis_status(self):
        package = self._package('Report package')
        line = self._line(package)
        self.assertFalse(line.x_cost_built)
        self.assertEqual(line.x_tender_pricing_basis_status, 'pending')
        action = self.env.ref('acme_tender_management.action_report_boq_completeness')
        self.assertTrue(action.search_view_id)
        self.assertIn(line, self.env['sale.order.line'].search(
            [('x_tender_id', '=', self.tender.id), ('x_cost_built', '=', False)]))

    def test_win_loss_report_groups_clients_and_awarded_value(self):
        won = self.env['tender.outcome'].sudo().create({
            'tender_id': self.tender.id, 'outcome_type': 'won', 'acme_price': 120})
        other = self._tender_at_stage('identified')
        lost = self.env['tender.outcome'].sudo().create({
            'tender_id': other.id, 'outcome_type': 'lost', 'acme_price': 80})
        self.assertEqual(won.client_id, self.partner)
        self.assertEqual(won.win_rate, 100)
        self.assertEqual(lost.win_rate, 0)
        self.assertEqual(won.awarded_value, 120)
        self.assertEqual(lost.awarded_value, 0)

    def test_library_report_defaults_to_expiring_soon(self):
        action = self.env.ref('acme_tender_management.action_report_library_expiry')
        self.assertIn('search_default_expiring_soon', action.context)
        self.assertTrue(action.search_view_id)

    def test_completed_deadline_activity_is_not_rescheduled(self):
        from odoo import fields
        tender = self._tender_at_stage('identified')
        tender.write({'x_tech_opening_date': fields.Datetime.now()})
        self.env['crm.lead']._cron_check_tender_deadlines()
        activity = tender.activity_ids.filtered(lambda a: a.x_tender_deadline_key == 'Technical Opening')
        self.assertTrue(activity)
        activity.action_done()
        self.env['crm.lead']._cron_check_tender_deadlines()
        self.assertFalse(tender.activity_ids.filtered(lambda a: a.x_tender_deadline_key == 'Technical Opening'))

    def test_checklist_segregation_and_historical_outcome_conflicts(self):
        checker = self._checklist_user('segregation_checker')
        line = self.env['tender.checklist'].create({'tender_id': self.tender.id,
            'name': 'Document', 'source_type': 'drafted_no_template',
            'attachment_id': self.env['ir.attachment'].create({
                'name': 'doc', 'datas': base64.b64encode(b'doc')}).id})
        line.write({'preparer_id': checker.id})
        self._share_checklist_fixture(line)
        with self.assertRaises(UserError):
            line.with_user(checker).action_mark_checked()
        other_checker = self._checklist_user('segregation_other_checker')
        line.with_user(other_checker).action_mark_checked()
        with self.assertRaises(UserError):
            line.with_user(other_checker).action_approve()
        outcome = self.env['tender.outcome'].sudo().create({
            'tender_id': self.tender.id, 'outcome_type': 'lost'})
        with self.assertRaises(UserError):
            self.tender.sudo().write({'x_outcome_type': 'won'})
        self.assertEqual(outcome.outcome_type, 'lost')
        self.assertFalse(outcome.history_consistent)

    def _submission_assessment(self, **values):
        vals = {'tender_id': self.tender.id, 'requirement': 'Tender-specific certificate',
                'category_id': self.env.ref('acme_tender_management.assessment_category_submission').id}
        vals.update(values)
        return self.env['tender.assessment'].create(vals)

    def test_assessment_checklist_conversion_is_additive_and_idempotent(self):
        library = self.env['documents.document'].create({
            'name': 'Certificate', 'type': 'binary', 'datas': base64.b64encode(b'certificate')})
        assessment = self._submission_assessment(document_source_type='existing_record',
            library_document_id=library.id, document_version='v3')
        self.env['tender.assessment'].create({'tender_id': self.tender.id, 'requirement': 'Unrelated',
            'category_id': self.env.ref('acme_tender_management.assessment_category_scope').id})
        self.tender.action_generate_standard_checklist()
        line = self.tender.x_checklist_ids.filtered(lambda c: c.assessment_id == assessment)
        self.assertEqual(len(self.tender.x_checklist_ids), 25)
        self.assertEqual(len(line), 1)
        self.assertEqual(line.library_document_id, library)
        self.assertEqual(line.document_version, 'v3')
        self.assertEqual(line.source_type, 'existing_record')
        self._check_and_approve(line)
        assessment.write({'requirement': 'Changed assessment wording'})
        self.assertEqual(line.review_status, 'pending')
        self.tender.action_generate_standard_checklist()
        self.assertEqual(len(self.tender.x_checklist_ids), 25)
        self.assertEqual(line.name, 'Tender-specific certificate')
        self.assertEqual(line.review_status, 'pending')

    def test_missing_mandatory_assessment_blocks_submission(self):
        assessment = self._submission_assessment()
        self.env['tender.checklist'].create({'tender_id': self.tender.id, 'name': 'Other',
            'is_mandatory': False})
        with self.assertRaisesRegex(UserError, 'assessment'):
            self.tender._check_submission_checklist_approval()
        self.tender.action_generate_assessment_checklist()
        line = self.tender.x_checklist_ids.filtered(lambda c: c.assessment_id == assessment)
        with self.assertRaises(UserError):
            self.tender._check_submission_checklist_approval()
        line.write({'is_mandatory': False})
        with self.assertRaisesRegex(UserError, 'assessment'):
            self.tender._check_submission_checklist_approval()

    def test_assessment_followups_and_expiry_warning(self):
        from odoo import fields
        from datetime import timedelta
        today = fields.Date.context_today(self.tender)
        self.tender.write({'x_bid_valid_until': today + timedelta(days=30)})
        assessment = self._submission_assessment(document_source_type='requested_external',
            document_valid_until=today, document_due_date=today + timedelta(days=2),
            finance_evidence_required=True, finance_evidence_owner_id=self.env.user.id)
        self.tender.action_generate_assessment_checklist()
        line = self.tender.x_checklist_ids.filtered(lambda c: c.assessment_id == assessment)
        self.assertFalse(line.is_valid_for_tender)
        self.assertTrue(line.validity_warning)
        activities = self.tender.activity_ids.filtered(lambda a: '[checklist %s]' % line.id in (a.summary or ''))
        self.assertEqual(len(activities), 2)
        self.assertEqual(set(activities.mapped('date_deadline')), {today + timedelta(days=2)})
        self.tender.action_generate_assessment_checklist()
        self.assertEqual(len(self.tender.activity_ids.filtered(
            lambda a: '[checklist %s]' % line.id in (a.summary or ''))), 2)

    def test_expired_mandatory_document_blocks_submission(self):
        from odoo import fields
        from datetime import timedelta
        today = fields.Date.context_today(self.tender)
        self.tender.x_bid_valid_until = today + timedelta(days=30)
        line = self.env['tender.checklist'].create({
            'tender_id': self.tender.id, 'name': 'Expiring certificate', 'is_mandatory': True,
            'source_type': 'drafted_no_template', 'validity_date': today,
            'attachment_id': self.env['ir.attachment'].create({
                'name': 'Certificate.txt', 'datas': base64.b64encode(b'certificate')}).id,
        })
        self._check_and_approve(line)
        self.assertFalse(line.is_valid_for_tender)
        with self.assertRaises(UserError):
            self.tender._check_submission_checklist_approval()

    def test_submitted_checklist_cannot_be_regenerated(self):
        tender = self._tender_at_stage('submitted')
        with self.assertRaises(UserError):
            tender.action_generate_standard_checklist()
        with self.assertRaises(UserError):
            tender.action_generate_assessment_checklist()

    def test_system_admin_can_check_and_approve_own_document(self):
        admin = self.env.ref('base.user_admin')
        line = self.env['tender.checklist'].sudo().create({
            'tender_id': self.tender.id, 'name': 'Admin document',
            'source_type': 'drafted_no_template', 'preparer_id': admin.id,
            'attachment_id': self.env['ir.attachment'].create({
                'name': 'admin-doc', 'datas': base64.b64encode(b'content')}).id,
        }).with_user(admin)
        line.action_mark_checked()
        line.action_approve()
        line.approval_request_id.approver_ids.with_user(admin).action_approve()
        self.assertEqual(line.checker_id, admin)
        self.assertEqual(line.reviewer_id, admin)
        self.assertEqual(line.review_status, 'approved')
        self.tender._check_submission_checklist_approval()

    def test_admin_is_valid_tender_approval_actor(self):
        admin = self.env.ref('base.user_admin')
        ordinary = self._checklist_user('ordinary_approval_actor')
        self.assertTrue(self.company._is_tender_approval_actor(admin, 'dm'))
        self.assertFalse(self.company._is_tender_approval_actor(ordinary, 'dm'))

    def test_purchase_wizard_reports_missing_role_configuration(self):
        company = self.env['res.company'].create({'name': 'Unconfigured Purchase Company'})
        lead = self.env['crm.lead'].sudo().create({
            'name': 'Purchase configuration test', 'company_id': company.id, 'source_id': self.source.id,
        })
        employee = self.env['hr.employee'].create({'name': 'Purchase requester', 'company_id': company.id})
        wizard = self.env['tender.document.purchase.wizard'].sudo().create({
            'lead_id': lead.id, 'employee_id': employee.id, 'amount': 10,
            'purpose_reference': 'Test', 'purpose_description': 'Test purchase',
        })
        self.assertFalse(wizard.dm_approver_id)
        self.assertFalse(wizard.dgm_gm_approver_id)
        with self.assertRaisesRegex(UserError, 'DM or DGM'):
            wizard.action_submit_request()

    def test_purchase_wizard_submits_without_forging_approval_state(self):
        admin = self.env.ref('base.user_admin')
        final = new_test_user(self.env, login='purchase_final_approver',
                              groups='acme_tender_management.group_tender_approver')
        employee = self.env['hr.employee'].create({'name': 'Purchase requester', 'company_id': self.company.id})
        wizard = self.env['tender.document.purchase.wizard'].with_user(admin).create({
            'lead_id': self.tender.id, 'employee_id': employee.id, 'amount': 10, 'partner_id': self.partner.id,
            'purpose_reference': 'Test', 'purpose_description': 'Test purchase',
        })
        with patch.object(type(self.company), '_get_tender_role_user', return_value=admin), \
             patch.object(type(self.company), '_get_tender_role_user_any', return_value=final):
            action = wizard.action_submit_request()
        self.assertEqual(action['res_model'], 'approval.request')
        request = self.env['tender.document.purchase.request'].search([
            ('approval_request_id', '=', action['res_id'])])
        self.assertEqual(request.state, 'pending_dm')
        self.assertEqual(request.dm_approver_id, admin)
        self.assertFalse(request.dm_approved_date)
        def finalize_without_bill(purchase, role):
            from odoo import fields
            purchase.write({'state': 'approved', 'dm_approved_date': fields.Datetime.now()})
        with patch.object(type(request), '_finalize_purchase_approval', autospec=True,
                          side_effect=finalize_without_bill):
            request.with_user(admin).action_admin_approve_next()
        self.assertEqual(request.state, 'approved')
        self.assertTrue(request.dm_approved_date)
        self.assertFalse(request.dgm_gm_approved_date)
        self.assertEqual(request.approval_request_id.request_status, 'approved')
        with self.assertRaises(UserError):
            request.approval_request_id.sudo().approver_ids.filtered(
                lambda a: a.user_id == final).with_user(final).action_approve()

    def test_document_purchase_dgm_can_approve_first(self):
        dm = new_test_user(self.env, login='purchase_dm_alternative', groups='base.group_user')
        dgm = new_test_user(self.env, login='purchase_dgm_alternative', groups='base.group_user')
        employee = self.env['hr.employee'].create({'name': 'Alternative requester', 'company_id': self.company.id})
        wizard = self.env['tender.document.purchase.wizard'].sudo().create({
            'lead_id': self.tender.id, 'employee_id': employee.id, 'amount': 10,
            'partner_id': self.partner.id, 'purpose_reference': 'Alternative',
            'purpose_description': 'Document purchase',
        })
        with patch.object(type(self.company), '_get_tender_role_user', return_value=dm), \
             patch.object(type(self.company), '_get_tender_role_user_any', return_value=dgm):
            action = wizard.action_submit_request()
        approval = self.env['approval.request'].sudo().browse(action['res_id'])
        self.assertEqual(set(approval.approver_ids.mapped('status')), {'pending'})
        def finalize_without_bill(purchase, role):
            from odoo import fields
            self.assertEqual(role, 'dgm')
            purchase.write({'state': 'approved', 'dgm_gm_approved_date': fields.Datetime.now()})
        purchase_model = self.env['tender.document.purchase.request']
        with patch.object(type(purchase_model), '_finalize_purchase_approval', autospec=True,
                          side_effect=finalize_without_bill):
            approval.approver_ids.filtered(lambda line: line.user_id == dgm).with_user(dgm).action_approve()
        purchase = self.env['tender.document.purchase.request'].sudo().search([
            ('approval_request_id', '=', approval.id)])
        self.assertEqual(purchase.state, 'approved')
        self.assertTrue(purchase.dgm_gm_approved_date)
        self.assertFalse(purchase.dm_approved_date)
        self.assertEqual(approval.request_status, 'approved')

    def test_document_purchase_approval_notifies_requester(self):
        requester = new_test_user(self.env, login='purchase_notification_requester', groups='base.group_user')
        employee = self.env['hr.employee'].create({
            'name': 'Purchase notification requester', 'user_id': requester.id, 'company_id': self.company.id,
        })
        with patch.object(type(self.company), '_get_tender_role_user', return_value=requester), \
             patch.object(type(self.company), '_get_tender_role_user_any', return_value=requester):
            purchase = self.env['tender.document.purchase.request'].sudo().create({
                'lead_id': self.tender.id, 'employee_id': employee.id,
                'amount': 10, 'purpose_reference': 'Notification test',
            })
        with patch.object(type(purchase), 'message_notify', autospec=True) as notify:
            purchase._notify_purchase_approved()
        self.assertEqual(notify.call_args.kwargs['partner_ids'], [requester.partner_id.id])
        self.assertIn(purchase.name, notify.call_args.kwargs['subject'])

    def test_site_visit_wizard_and_request_use_same_approver(self):
        requester = new_test_user(self.env, login='site_requester',
                                  groups='acme_tender_management.group_tender_user')
        approver = new_test_user(self.env, login='site_approver', groups='base.group_user')
        self.env['hr.employee'].create({'name': 'Site requester', 'user_id': requester.id,
                                        'company_id': self.company.id})
        with patch.object(type(self.company), '_get_tender_site_visit_approver', return_value=approver):
            wizard = self.env['tender.site.visit.wizard'].with_user(requester).create({
                'lead_id': self.tender.id, 'project_name': 'Site test',
                'place_of_visit': 'Site', 'reason_for_visit': 'Inspection',
            })
            self.assertEqual(wizard.approver_id, approver)
            wizard.action_submit_request()
        visit = self.env['tender.site.visit.request'].sudo().search([
            ('lead_id', '=', self.tender.id)], limit=1, order='id desc')
        self.assertEqual(visit.approver_id, approver)
        self.assertTrue(visit.approval_request_id)
        visit.approval_request_id.approver_ids.filtered(
            lambda line: line.user_id == approver).with_user(approver).action_approve()
        self.assertEqual(visit.state, 'approved')
        self.assertEqual(visit.approved_by_id, approver)

    def test_site_visit_missing_approver_gives_actionable_error(self):
        employee = self.env['hr.employee'].create({
            'name': 'Site employee', 'user_id': self.env.user.id, 'company_id': self.company.id,
        })
        with patch.object(type(self.company), '_get_tender_site_visit_approver',
                          return_value=self.env['res.users']):
            wizard = self.env['tender.site.visit.wizard'].create({
                'lead_id': self.tender.id, 'project_name': 'Site test',
                'place_of_visit': 'Site', 'reason_for_visit': 'Inspection',
                'requested_by_id': employee.id,
            })
            with self.assertRaisesRegex(UserError, 'independent Tender DM or DGM'):
                wizard.action_submit_request()

