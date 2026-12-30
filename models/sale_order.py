# -*- coding: utf-8 -*-
import re
import hashlib
import json
import base64
import io
from markupsafe import Markup
from odoo import models, fields, api, _
from odoo.exceptions import AccessError, UserError, ValidationError


def _bill_number_from_item_ref(item_ref):
    match = re.match(r"^\s*(\d+)(?:\.|$)", str(item_ref or ""))
    return match.group(1) if match else False

class SaleOrder(models.Model):
    _inherit = 'sale.order'

    x_is_tender_quotation = fields.Boolean(
        string="Is Tender Quotation",
        default=False,
        index=True
    )
    x_is_tender_sales_order = fields.Boolean(
        string="Tender Sales Order", default=False, copy=False, index=True,
        help="Sales order originating from a tender workflow or project sales quotation; shown in Tender Quotations.",
    )
    x_allow_productless_tender_lines = fields.Boolean(
        string="Allow Product-free Tender Lines", default=False, copy=False,
        help="Enabled only for quotations created through the dedicated Tender Quotations workflow.",
    )
    x_tender_id = fields.Many2one(
        'crm.lead',
        string="Tender",
        index=True
    )
    x_tender_boq_package_id = fields.Many2one('tender.boq.package', string='BOQ Package', index=True, ondelete='cascade')
    x_native_template_type = fields.Selection([
        ('option1', 'Option 1'), ('option2', 'Option 2'),
        ('option3', 'Option 3'), ('option4', 'Option 4'),
    ], string='Generated BOQ Template', readonly=True, copy=True)
    x_tender_bill_summary_ids = fields.One2many(related='x_tender_id.x_bill_summary_ids', string='Tender Summary Bills', readonly=True)

    x_tender_revision = fields.Integer(
        string="Tender Revision",
        default=1
    )
    x_tender_margin_percent = fields.Float(
        string="Tender Margin %",
        default=15.0,
        help="Single margin applied to rolled-up BOQ cost across the tender."
    )
    x_total_built_up_cost = fields.Monetary(
        string="Total Rolled-up Cost",
        compute='_compute_tender_totals',
        store=True,
        currency_field='currency_id'
    )
    x_total_tender_margin = fields.Monetary(
        string="Total Tender Margin",
        compute='_compute_tender_totals',
        store=True,
        currency_field='currency_id'
    )
    x_boq_is_complete = fields.Boolean(
        string="BOQ Complete",
        compute='_compute_tender_totals',
        store=True,
        help="True when all BOQ lines that have Cost Build-up components are complete; BOQ-only lines are allowed."
    )
    x_tender_approval_user_id = fields.Many2one('res.users', string='Tender Approved By', readonly=True, copy=False)
    x_tender_approval_role = fields.Selection([('dm', 'DM'), ('dgm', 'DGM'), ('gm', 'GM')], readonly=True, copy=False)
    x_tender_approval_date = fields.Datetime(readonly=True, copy=False)
    x_tender_approval_amount = fields.Monetary(string='Tender Approval Amount', readonly=True, copy=False, currency_field='currency_id')
    x_tender_approval_signature = fields.Char(readonly=True, copy=False)
    x_tender_requotation_approved_by_id = fields.Many2one('res.users', string='Re-quotation Approved By (DM)', readonly=True, copy=False)
    x_tender_requotation_approval_date = fields.Datetime(readonly=True, copy=False)
    x_tender_requotation_signature = fields.Char(readonly=True, copy=False)
    x_tender_requotation_reason = fields.Text(string='Expired Quotation Approval Reason', copy=False)
    x_tender_requotation_approved_reason = fields.Text(readonly=True, copy=False)
    x_tender_uses_sales_expiry = fields.Boolean(compute='_compute_tender_uses_sales_expiry')

    def _compute_tender_uses_sales_expiry(self):
        for order in self:
            order.x_tender_uses_sales_expiry = hasattr(order, 'action_request_quotation_expiry_extension')

    def action_request_tender_expiry_extension(self):
        self.ensure_one()
        if not self.x_is_tender_quotation or not self.is_expired:
            raise UserError(_('Only an expired tender quotation can request an extension.'))
        if not (self.x_tender_requotation_reason or '').strip():
            raise UserError(_('Enter a reason before requesting an extension.'))
        if not hasattr(self, 'action_request_quotation_expiry_extension'):
            raise UserError(_('The Sales quotation extension workflow is unavailable.'))
        self.write({'x_expiry_business_reason': self.x_tender_requotation_reason.strip()})
        return self.action_request_quotation_expiry_extension()
    x_can_approve_tender_quotation = fields.Boolean(compute='_compute_tender_action_rights')
    x_can_reapprove_tender_quotation = fields.Boolean(compute='_compute_tender_action_rights')
    x_can_confirm_tender_quotation = fields.Boolean(compute='_compute_tender_action_rights')

    @api.depends_context('uid')
    @api.depends('company_id', 'company_id.tender_employee_ids', 'company_id.tender_employee_ids.job_id', 'company_id.tender_employee_ids.user_id', 'amount_total', 'order_line.discount', 'order_line.price_unit', 'x_tender_id.stage_id', 'x_tender_id.x_tender_prepared_by_id', 'x_tender_id.x_boq_package_ids.active', 'x_tender_id.x_boq_package_ids.state', 'x_tender_id.x_boq_package_ids.current_order_id.amount_total', 'x_tender_id.x_tender_approval_is_valid', 'x_tender_id.x_tender_approval_user_id', 'x_tender_id.x_tender_approval_role', 'state', 'is_expired', 'x_tender_approval_user_id', 'x_tender_approval_role', 'x_tender_approval_signature', 'x_tender_requotation_approved_by_id', 'x_tender_requotation_signature')
    def _compute_tender_action_rights(self):
        user = self.env.user
        admin = self.env.is_superuser() or user._is_admin() or user.has_group('acme_tender_management.group_tender_manager')
        for order in self:
            is_tender = order.x_is_tender_quotation
            role = order.x_tender_id._required_tender_amount_approval_role() if is_tender and order.x_tender_id else (order._required_tender_approval_role() if is_tender else False)
            role_user = order.company_id._get_tender_role_user(role, required=False) if role else False
            role_ok = self.env.is_superuser() or user._is_admin() or (user.has_group('acme_tender_management.group_tender_approver') and role_user == user)
            preparer = order.x_tender_id.x_tender_prepared_by_id or order.x_tender_id.user_id
            not_self = admin or (preparer != user and order.create_uid != user)
            stage_ok = not order.x_tender_id or order.x_tender_id.stage_id.x_tender_stage_code in ('preparation', 'bid_security_issued')
            order.x_can_approve_tender_quotation = bool(is_tender and role_ok and not_self and stage_ok and order.state in ('draft', 'sent'))
            order.x_can_reapprove_tender_quotation = bool(is_tender and order.is_expired and order.state in ('draft', 'sent') and (self.env.is_superuser() or user._is_admin() or (user.has_group('acme_tender_management.group_tender_approver') and order.company_id._get_tender_role_user('dm', required=False) == user)) and not_self)
            approval_ok = bool(order.x_tender_id and order.x_tender_id.x_tender_approval_is_valid
                               and order.company_id._is_tender_approval_actor(order.x_tender_id.x_tender_approval_user_id, role)
                               and order.x_tender_id.x_tender_approval_role == role)
            expiry_ok = not order.is_expired or (
                order.company_id._is_tender_approval_actor(order.x_tender_requotation_approved_by_id, 'dm')
                and order.x_tender_requotation_signature == order._tender_approval_signature()
                and bool(order.x_tender_requotation_approved_reason)
            )
            bid_security_ok = not order.x_tender_id or not order.x_tender_id.x_bid_security_required or order.x_tender_id._has_valid_bid_security_approval()
            order.x_can_confirm_tender_quotation = bool(not is_tender or (
                approval_ok and expiry_ok and bid_security_ok and not order._tender_boq_validation_errors()
            ))

    @api.constrains('x_tender_id', 'x_tender_boq_package_id', 'company_id', 'x_is_tender_quotation')
    def _check_tender_package_relationship(self):
        for order in self:
            package = order.x_tender_boq_package_id
            if package and (not order.x_tender_id or package.tender_id != order.x_tender_id):
                raise ValidationError(_('A quotation package must belong to the same tender as its quotation.'))
            if package and package.company_id != order.company_id:
                raise ValidationError(_('A quotation and its BOQ package must belong to the same company.'))
            if order.x_is_tender_quotation and order.x_tender_id and package and package.tender_id != order.x_tender_id:
                raise ValidationError(_('Tender quotation/package relationships are inconsistent.'))

    def _tender_boq_validation_errors(self):
        self.ensure_one()
        errors = []
        lines = self.order_line.filtered(lambda line: not line.display_type)
        if not lines:
            return [_('No BOQ lines are present.')]
        for line in lines:
            row = line.name or _('BOQ line %s', line.id)
            if line.x_boq_product_reference and not line.product_id:
                errors.append(_('%s: internal product reference is unmatched.') % row)
            bill_no = (line.x_bill_no or _bill_number_from_item_ref(line.x_item_ref) or '').strip()
            if not bill_no:
                errors.append(_('%s: missing Bill No.') % row)
            if not (line.name or '').strip():
                errors.append(_('BOQ line %s: missing Description.') % line.id)
            if (line.product_uom_qty or 0.0) <= 0:
                errors.append(_('%s: Quantity must be greater than zero.') % row)
            # The approved customer price comes from the BOQ unit rate for
            # BOQ-only lines or the consolidated BOM Unit Rate when costed.
            if (line.price_unit or 0.0) <= 0:
                errors.append(_('%s: customer Unit Rate must be greater than zero.') % row)
            if line.x_costline_ids and not line.x_cost_built:
                errors.append(_('%s: BOM costing is incomplete.') % row)
            for cost in line.x_costline_ids:
                if cost.effective_quantity <= 0 or cost.unit_rate <= 0 or not cost.input_currency_id:
                    errors.append(_('%s: enter a positive quantity, price and currency for %s.') % (row, cost.description))
                if cost.margin_percent or cost.margin:
                    errors.append(_('%s: remove component markup from %s; apply markup at tender level only.') % (row, cost.description))
            if line.x_boq_price_component_ids.filtered('needs_price_review'):
                errors.append(_('%s: resolve and review the flagged template prices.') % row)
        return errors

    def _tender_approval_signature(self):
        self.ensure_one()
        rows = []
        for line in self.order_line.sorted('id'):
            rows.append((line.id, line.product_id.id, line.name, line.product_uom_id.id,
                         line.product_uom_qty, line.price_unit, line.discount,
                         tuple(sorted(line.tax_ids.ids)), line.x_boq_unit_rate,
                         line.x_item_ref, line.x_bill_no, line.x_tender_productless,
                         line.x_tender_income_account_id.id,
                         tuple(sorted((cost.id, cost.effective_quantity, cost.unit_rate, cost.amount_etb,
                                       cost.margin_percent, cost.input_currency_id.id, cost.status, cost.source_of_rate,
                                       cost.supplier_offer_id.id, cost.earlier_tender_costline_id.id)
                                      for cost in line.x_costline_ids)),
                         tuple(sorted((component.name, component.source_currency_id.id, component.amount,
                                       component.amount_order_currency, component.amount_etb)
                                      for component in line.x_boq_price_component_ids))))
            if line.x_native_lot or line.x_native_site or line.x_native_work_section:
                rows[-1] += ((line.x_native_lot, line.x_native_site, line.x_native_work_section),)
        data = (self.amount_total, self._tender_approval_basis_amount(), self.payment_term_id.id, self.partner_id.id, self.company_id.id,
                self.currency_id.id, self.validity_date, self.x_tender_margin_percent, tuple(rows))
        return hashlib.sha256(json.dumps(data, sort_keys=True, default=str).encode()).hexdigest()

    def _check_tender_confirmation(self):
        self.ensure_one()
        if not self.x_is_tender_quotation:
            return
        if not self.x_tender_id:
            raise UserError(_('Tender quotations must be linked to a tender before they can be confirmed.'))
        if self.x_tender_boq_package_id and self.x_tender_boq_package_id.current_order_id != self:
            raise UserError(_('Only the current BOQ package revision can be confirmed.'))
        if self.x_tender_id.stage_id.x_tender_stage_code not in ('preparation', 'bid_security_issued', 'submitted', 'under_evaluation', 'won_lost', 'lost'):
            raise UserError(_('Tender quotation confirmation is only allowed from Preparation onward.'))
        errors = self._tender_boq_validation_errors()
        if errors:
            raise UserError(_('Quotation confirmation is blocked because BOQ/Cost Build-up is incomplete:\n• %s') % '\n• '.join(errors))
        tender = self.x_tender_id
        required_role = tender._required_tender_amount_approval_role()
        if not tender.x_tender_approval_is_valid or not tender.company_id._is_tender_approval_actor(tender.x_tender_approval_user_id, required_role):
            raise UserError(_('Quotation confirmation requires a valid consolidated tender approval from the configured %s.', required_role.upper()))
        if not (self.env.is_superuser() or self.env.user._is_admin() or self.env.user.has_group('acme_tender_management.group_tender_manager')):
            if self.x_tender_approval_user_id != self.env.user:
                raise UserError(_('Only the user who approved this quotation can confirm it.'))
            if not self.env.user.has_group('acme_tender_management.group_tender_approver'):
                raise UserError(_('Quotation confirmation requires Tender / Approver access.'))
        if tender and tender.x_bid_security_required:
            if not tender._has_valid_bid_security_approval():
                raise UserError(_('Quotation confirmation requires approved bid security where applicable.'))
        if self.is_expired and (
            not self.company_id._is_tender_approval_actor(self.x_tender_requotation_approved_by_id, 'dm')
            or self.x_tender_requotation_signature != self._tender_approval_signature()
            or not self.x_tender_requotation_approved_reason
        ):
            raise UserError(_('Expired quotations require the configured DM re-quotation approval process.'))

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get('x_is_tender_quotation') and vals.get('x_tender_id'):
                tender_for_stage = self.env['crm.lead'].browse(vals['x_tender_id'])
                is_tender_admin = self.env.is_superuser() or self.env.user._is_admin() or self.env.user.has_group('acme_tender_management.group_tender_manager')
                if (not is_tender_admin and tender_for_stage.stage_id.x_tender_stage_code in
                        ('submitted', 'under_evaluation', 'won_lost', 'lost')):
                    raise UserError(_('New tender quotations cannot be created after submission.'))
            if vals.get('x_is_tender_quotation') and vals.get('x_tender_id') and not vals.get('x_tender_boq_package_id'):
                tender = self.env['crm.lead'].browse(vals['x_tender_id'])
                packages = tender.x_boq_package_ids.filtered(lambda package: package.active and package.state != 'cancelled')
                default_package_id = self.env.context.get('default_x_tender_boq_package_id')
                package = self.env['tender.boq.package'].browse(default_package_id).exists() if default_package_id else tender.x_selected_boq_package_id
                if package and package not in packages:
                    package = self.env['tender.boq.package']
                if not package and len(packages) == 1:
                    package = packages
                if package:
                    vals['x_tender_boq_package_id'] = package.id
                elif packages:
                    raise UserError(_('Select a BOQ package before creating a tender quotation.'))
            if self.env.context.get('default_x_is_tender_sales_order'):
                vals.setdefault('x_is_tender_sales_order', True)
            if self.env.context.get('default_x_allow_productless_tender_lines'):
                vals.setdefault('x_allow_productless_tender_lines', True)
            if vals.get('x_tender_id') or vals.get('x_is_tender_quotation'):
                vals['x_is_tender_sales_order'] = True
            if vals.get('x_is_tender_quotation'):
                vals['x_allow_productless_tender_lines'] = True
                vals.update({
                    'state': 'draft',
                    'x_tender_approval_user_id': False,
                    'x_tender_approval_role': False,
                    'x_tender_approval_date': False,
                    'x_tender_approval_amount': 0.0,
                    'x_tender_approval_signature': False,
                    'x_tender_requotation_approved_by_id': False,
                    'x_tender_requotation_approval_date': False,
                    'x_tender_requotation_signature': False,
                })
            elif vals.get('x_allow_productless_tender_lines'):
                raise UserError(_('Product-free lines can only be enabled on a Tender Quotation.'))
        orders = super().create(vals_list)
        if not self.env.context.get('skip_bill_summary_sync'):
            orders.filtered(lambda order: order.x_is_tender_quotation and order.x_tender_id).mapped(
                'x_tender_id'
            )._sync_bill_summaries()
        return orders

    def _invalidate_tender_quotation_approval(self):
        approved = self.filtered(lambda order: order.x_is_tender_quotation and order.state in ('draft', 'sent') and (
            order.x_tender_approval_signature or order.x_tender_requotation_signature
        ))
        for order in approved:
            super(SaleOrder, order.sudo()).write({
                'x_tender_approval_user_id': False,
                'x_tender_approval_role': False,
                'x_tender_approval_date': False,
                'x_tender_approval_amount': 0.0,
                'x_tender_approval_signature': False,
                'x_tender_requotation_approved_by_id': False,
                'x_tender_requotation_approval_date': False,
                'x_tender_requotation_signature': False,
            })

    def init(self):
        super().init()
        self.env.cr.execute("""
            UPDATE sale_order
               SET x_is_tender_sales_order = TRUE
             WHERE x_is_tender_sales_order IS DISTINCT FROM TRUE
               AND (x_is_tender_quotation = TRUE OR x_tender_id IS NOT NULL)
        """)

    def _tender_approval_basis_amount(self):
        """Current consolidated active tender value in the tender currency."""
        self.ensure_one()
        tender = self.x_tender_id
        if not tender:
            return self.amount_total
        return tender._tender_amount_to_approve()

    def _required_tender_approval_role(self):
        self.ensure_one()
        amount = self._tender_approval_basis_amount()
        tender = self.x_tender_id
        source_currency = tender.currency_id if tender else self.currency_id
        amount = source_currency._convert(
            amount, self.company_id.currency_id, self.company_id,
            fields.Date.to_date(self.date_order) or fields.Date.context_today(self),
        )
        roles = []
        roles.append('dm' if amount <= 500000 else ('dgm' if amount <= 2000000 else 'gm'))
        discount = max(self.order_line.filtered(lambda line: not line.display_type).mapped('discount') or [0])
        # Fixed tender approval policy, independent of company settings.
        if discount > 1.0:
            roles.append('dgm' if discount <= 2.0 else 'gm')
        if self.payment_term_id and self.payment_term_id != self.env.ref('account.account_payment_term_immediate', raise_if_not_found=False):
            roles.append('dgm' if amount <= 1000000 else 'gm')
        return max(roles, key={'dm': 1, 'dgm': 2, 'gm': 3}.get)

    def action_reapprove_expired_tender_quotation(self):
        for order in self.filtered(lambda rec: rec.x_is_tender_quotation and rec.is_expired):
            if order.state not in ('draft', 'sent'):
                raise UserError(_('Only a draft or sent expired quotation can be re-approved.'))
            if not (order.x_tender_requotation_reason or '').strip():
                raise UserError(_('Enter a reason before approving an expired quotation.'))
            if hasattr(order, 'action_request_quotation_expiry_extension'):
                raise UserError(_('Request a validity extension through Sales approval before confirming this quotation.'))
            system_admin = self.env.is_superuser() or self.env.user._is_admin()
            if not system_admin and (not self.env.user.has_group('acme_tender_management.group_tender_approver') or order.company_id._get_tender_role_user('dm') != self.env.user):
                raise UserError(_('Only the configured DM can approve re-quotation of an expired quotation.'))
            if not system_admin and ((order.x_tender_id and (order.x_tender_id.x_tender_prepared_by_id or order.x_tender_id.user_id) == self.env.user) or order.create_uid == self.env.user):
                raise UserError(_('The tender preparer cannot approve their own re-quotation.'))
            errors = order._tender_boq_validation_errors()
            if errors:
                raise UserError(_('Re-quotation approval is blocked because BOQ/Cost Build-up is incomplete:\n• %s') % '\n• '.join(errors))
            super(SaleOrder, order.sudo()).write({
                'x_tender_requotation_approved_by_id': self.env.user.id,
                'x_tender_requotation_approval_date': fields.Datetime.now(),
                'x_tender_requotation_signature': order._tender_approval_signature(),
                'x_tender_requotation_approved_reason': order.x_tender_requotation_reason.strip(),
            })
        return True

    def action_approve_tender_quotation(self):
        for order in self.filtered('x_is_tender_quotation'):
            if not order.x_tender_id:
                raise UserError(_('Tender quotations must be linked to a tender before approval.'))
            return order.x_tender_id.action_approve_tender_amount()

    def action_confirm(self):
        tender_orders = self.filtered('x_is_tender_quotation')
        standard_orders = self - tender_orders
        for order in tender_orders:
            order._check_tender_confirmation()
        result = super(SaleOrder, standard_orders).action_confirm() if standard_orders else True
        if tender_orders:
            tender_result = super(SaleOrder, tender_orders.sudo()).action_confirm()
            return tender_result or result
        return result

    def write(self, vals):
        if 'x_native_template_type' in vals and any(
            order.x_native_template_type != vals['x_native_template_type'] and
            (order.x_native_template_type or order.order_line or
             order.x_tender_boq_package_id.template_type != vals['x_native_template_type'])
            for order in self
        ):
            raise UserError(_('Create a new template revision to change the generated template.'))
        is_tender_admin = self.env.is_superuser() or self.env.user._is_admin() or self.env.user.has_group('acme_tender_management.group_tender_manager')
        if 'x_allow_productless_tender_lines' in vals and not is_tender_admin:
            raise UserError(_('Only Tender Administrators can change product-free tender quotation settings.'))
        if vals.get('x_allow_productless_tender_lines') and any(
                not (order.x_is_tender_quotation or vals.get('x_is_tender_quotation')) for order in self):
            raise UserError(_('Product-free lines can only be enabled on a Tender Quotation.'))
        if 'validity_date' in vals and not is_tender_admin:
            if any(order.x_is_tender_quotation and order.state != 'draft' for order in self):
                raise UserError(_('A sent tender quotation expiration cannot be changed outside the authorized re-quotation process.'))
        if vals.get('state') in ('sale', 'done'):
            for order in self.filtered('x_is_tender_quotation'):
                order._check_tender_confirmation()
            sensitive = {'partner_id', 'company_id', 'currency_id', 'payment_term_id', 'validity_date', 'x_tender_id', 'x_tender_margin_percent', 'order_line'}
            if sensitive.intersection(vals) and self.filtered('x_is_tender_quotation'):
                raise UserError(_('Quotation terms cannot be changed in the same operation that confirms an approved tender quotation.'))
        protected = {'x_tender_approval_user_id', 'x_tender_approval_role', 'x_tender_approval_date', 'x_tender_approval_amount', 'x_tender_approval_signature', 'x_tender_requotation_approved_by_id', 'x_tender_requotation_approval_date', 'x_tender_requotation_signature', 'x_tender_requotation_approved_reason'}
        if {'x_is_tender_quotation', 'x_tender_id'}.intersection(vals) and not is_tender_admin:
            for order in self.filtered('x_is_tender_quotation'):
                if vals.get('x_is_tender_quotation') is False or ('x_tender_id' in vals and not vals['x_tender_id']):
                    raise UserError(_('A tender quotation cannot be converted to an ordinary quotation by a tender user.'))
        if protected.intersection(vals):
            raise UserError(_('Tender quotation approval details can only be recorded by the approval action.'))
        old_tenders = self.mapped('x_tender_id')
        result = super().write(vals)
        if 'x_tender_margin_percent' in vals:
            self.filtered('x_is_tender_quotation').mapped('order_line')._sync_bom_price_from_costlines()
        if {'date_order', 'company_id'}.intersection(vals) and vals.get('state') not in ('sale', 'done'):
            costs = self.filtered(lambda order: order.x_is_tender_quotation and order.state in ('draft', 'sent')).mapped('order_line.x_costline_ids')
            for cost in costs:
                if not cost.rate_date:
                    cost.write({'unit_rate': cost.unit_rate})
        invalidating = {
            'partner_id', 'company_id', 'currency_id', 'payment_term_id', 'validity_date',
            'x_tender_id', 'x_is_tender_quotation', 'x_tender_margin_percent', 'order_line',
            'pricelist_id', 'fiscal_position_id',
        }
        if invalidating.intersection(vals):
            self._invalidate_tender_quotation_approval()
        if {'x_tender_id', 'x_is_tender_quotation'}.intersection(vals):
            for order in self:
                tender_id = order.x_tender_id.id if order.x_is_tender_quotation else False
                order.order_line.with_context(skip_bill_summary_sync=True).write({'x_tender_id': tender_id})
            (old_tenders | self.mapped('x_tender_id'))._sync_bill_summaries()
        return result

    @api.depends(
        'order_line.x_rolled_up_cost', 'order_line.x_cost_built', 'order_line.price_subtotal',
        'order_line.x_item_ref', 'order_line.x_bill_no', 'order_line.x_bill_category_id',
        'order_line.product_uom_qty', 'order_line.x_boq_unit_rate', 'order_line.x_costline_ids.total_cost',
    )
    def _compute_tender_totals(self):
        for order in self:
            if not order.x_is_tender_quotation:
                order.x_total_built_up_cost = 0.0
                order.x_total_tender_margin = 0.0
                order.x_boq_is_complete = True
                continue

            product_lines = order.order_line.filtered(lambda l: not l.display_type)
            # Use the cost-line totals as the authoritative internal costing
            # value. The direct fallback prevents a stale stored computed value
            # from showing 0.00 immediately after cost lines are added/updated.
            total_cost = sum(
                (line.x_rolled_up_cost or sum(line.x_costline_ids.mapped('total_cost')))
                for line in product_lines
            )
            # Tender margin is the explicit margin calculated from the pricing
            # basis, not customer BOQ value minus internal cost. BOQ-only lines
            # therefore do not create a false margin.
            total_margin = sum(product_lines.mapped('x_margin_amount'))
            order.x_total_built_up_cost = total_cost
            order.x_total_tender_margin = total_margin

            order.x_boq_is_complete = not order._tender_boq_validation_errors()

    def _get_tender_vat_tax(self):
        self.ensure_one()
        if not self.x_is_tender_quotation or not self.x_tender_id or not self.x_tender_id.x_boq_vat_rate:
            return self.env['account.tax']
        rate = self.x_tender_id.x_boq_vat_rate
        company = self.company_id or self.env.company
        taxes = self.env['account.tax'].with_company(company).search([
            ('type_tax_use', '=', 'sale'),
            ('amount_type', '=', 'percent'),
            ('amount', '=', rate),
            ('active', '=', True),
            ('company_id', 'in', [False, company.id]),
        ])
        tax = taxes.filtered(lambda row: row.company_id == company)[:1]
        tax = tax or taxes.filtered(lambda row: not row.company_id)[:1]
        if not tax:
            raise UserError(_(
                'Configure an active Sales VAT tax of %(rate)s%% for %(company)s before adding tender quotation lines.',
                rate=rate, company=company.display_name,
            ))
        return tax

    def _apply_tender_vat_to_lines(self):
        for order in self.filtered('x_is_tender_quotation'):
            tax = order._get_tender_vat_tax()
            lines = order.order_line.filtered(lambda line: not line.display_type)
            if lines:
                lines.write({'tax_ids': [(6, 0, tax.ids)]})
    def action_apply_overall_margin(self):
        """Apply the single tender markup to every BOQ line using its internal rolled-up cost."""
        self.ensure_one()
        product_lines = self.order_line.filtered(lambda l: not l.display_type)
        if not product_lines:
            raise UserError(_('Add at least one BOQ line before applying the Tender Markup Margin.'))
        incomplete = product_lines.filtered(lambda l: l.x_costline_ids and not l.x_cost_built)
        if incomplete:
            names = ', '.join((l.x_item_ref or (l.product_id.display_name if l.product_id else False) or _('BOQ line %s', l.id)) for l in incomplete[:5])
            raise UserError(_('Complete the BOQ Cost Build-up for lines that have costing components before applying the Tender Markup Margin. Incomplete: %s') % names)
        product_lines._sync_bom_price_from_costlines()
        if self.x_tender_id:
            self.x_tender_id._sync_bill_summaries()
        return True

    def action_create_tender_revision(self):
        """Creates a new quotation revision (Spec 7.5)."""
        self.ensure_one()
        if not self.x_is_tender_quotation or self.state not in ('draft', 'sent'):
            raise UserError(_('Only draft or sent tender quotations can be revised.'))
        package_orders = self.x_tender_boq_package_id.order_ids if self.x_tender_boq_package_id else self.x_tender_id.x_tender_order_ids
        if self.x_tender_boq_package_id and self.x_tender_boq_package_id.current_order_id != self:
            raise UserError(_('Revise the current BOQ package quotation.'))
        new_revision = max(package_orders.mapped('x_tender_revision') or [self.x_tender_revision]) + 1
        copy_order = self.with_context(skip_native_template_costs=True).copy({
            'name': f"{self.name}-R{new_revision}",
            'x_tender_revision': new_revision,
            'origin': self.name,
        })
        # Deep copy cost lines for each order line
        for orig_line, new_line in zip(self.order_line, copy_order.order_line):
            # One2many costs are copied by sale.order.copy. Remove those first,
            # then create one explicitly revision-tagged copy per source cost.
            if new_line.x_costline_ids:
                new_line.x_costline_ids.unlink()
            for cl in orig_line.x_costline_ids:
                cl.copy({
                    'sale_order_line_id': new_line.id,
                    'revision': new_revision,
                    'import_component_key': cl.import_component_key,
                })
        self._action_cancel()
        self.message_post(body=_("Superseded by tender quotation revision %s: %s", new_revision, copy_order.name))
        return {
            'type': 'ir.actions.act_window',
            'res_model': 'sale.order',
            'view_mode': 'form',
            'res_id': copy_order.id,
        }


class CrmLeadTenderApproval(models.Model):
    _inherit = 'crm.lead'

    x_tender_exchange_snapshot = fields.Json(string='Approved Tender Exchange Rates', readonly=True, copy=False)

    x_tender_approval_user_id = fields.Many2one('res.users', string='Tender Approved By', readonly=True, copy=False)
    x_tender_approval_role = fields.Selection([('dm', 'DM'), ('dgm', 'DGM'), ('gm', 'GM')], readonly=True, copy=False)
    x_tender_approval_date = fields.Datetime(readonly=True, copy=False)
    x_tender_approval_amount = fields.Monetary(string='Final Tender Amount Approved', currency_field='currency_id', readonly=True, copy=False)
    x_tender_approval_signature = fields.Char(readonly=True, copy=False)
    x_tender_approval_is_valid = fields.Boolean(compute='_compute_tender_approval_status')
    x_can_approve_tender_amount = fields.Boolean(compute='_compute_tender_approval_status')

    @api.model_create_multi
    def create(self, vals_list):
        protected = {'x_tender_approval_user_id', 'x_tender_approval_role', 'x_tender_approval_date',
                     'x_tender_approval_amount', 'x_tender_approval_signature', 'x_tender_exchange_snapshot'}
        if not self.env.is_superuser() and any(protected.intersection(vals) for vals in vals_list):
            raise UserError(_('Consolidated tender approval details are assigned only by the approval action.'))
        return super().create(vals_list)

    def write(self, vals):
        protected = {'x_tender_approval_user_id', 'x_tender_approval_role', 'x_tender_approval_date',
                     'x_tender_approval_amount', 'x_tender_approval_signature', 'x_tender_exchange_snapshot'}
        if protected.intersection(vals) and not self.env.is_superuser():
            raise UserError(_('Consolidated tender approval details are assigned only by the approval action.'))
        return super().write(vals)

    def _current_tender_quotation_orders(self):
        self.ensure_one()
        packages = self.x_boq_package_ids.filtered(lambda package: package.active and package.state != 'cancelled')
        if packages:
            return packages.mapped('current_order_id').filtered(
                lambda order: order and order.state != 'cancel' and order.x_is_tender_quotation
            )
        return self._get_boq_order_for_summary().filtered(lambda order: order.x_is_tender_quotation)

    def _tender_amount_to_approve(self):
        self.ensure_one()
        orders = self._current_tender_quotation_orders()
        return sum(order.currency_id._convert(
            order.amount_total, self.currency_id, self.company_id,
            fields.Date.to_date(order.date_order) or fields.Date.context_today(order),
        ) for order in orders)

    def _required_tender_amount_approval_role(self):
        self.ensure_one()
        orders = self._current_tender_quotation_orders()
        if not orders:
            raise UserError(_('Create at least one current tender quotation before requesting final approval.'))
        amount = self.currency_id._convert(
            self._tender_amount_to_approve(), self.company_id.currency_id,
            self.company_id, fields.Date.context_today(self),
        )
        roles = ['dm' if amount <= 500000 else ('dgm' if amount <= 2000000 else 'gm')]
        discount = max(orders.mapped('order_line').filtered(lambda line: not line.display_type).mapped('discount') or [0])
        if discount > 1:
            roles.append('dgm' if discount <= 2 else 'gm')
        immediate = self.env.ref('account.account_payment_term_immediate', raise_if_not_found=False)
        if any(order.payment_term_id and order.payment_term_id != immediate for order in orders):
            roles.append('dgm' if amount <= 1000000 else 'gm')
        return max(roles, key={'dm': 1, 'dgm': 2, 'gm': 3}.get)

    def _tender_amount_approval_signature(self):
        self.ensure_one()
        orders = self._current_tender_quotation_orders().sorted('id')
        return hashlib.sha256(json.dumps((
            self.id, self.currency_id.id, self._tender_amount_to_approve(),
            tuple((order.id, order.x_tender_revision, order._tender_approval_signature()) for order in orders),
        ), sort_keys=True, default=str).encode()).hexdigest()

    @api.depends_context('uid')
    @api.depends(
        'company_id', 'company_id.tender_employee_ids', 'company_id.tender_employee_ids.job_id',
        'company_id.tender_employee_ids.user_id', 'x_tender_prepared_by_id', 'user_id',
        'x_tender_order_ids.state', 'x_tender_order_ids.x_tender_revision',
        'x_tender_order_ids.amount_total', 'x_tender_order_ids.order_line.price_unit',
        'x_tender_order_ids.order_line.product_uom_qty', 'x_tender_order_ids.order_line.discount',
        'x_boq_package_ids.active', 'x_boq_package_ids.state', 'x_boq_package_ids.current_order_id',
        'x_boq_package_ids.current_order_id.amount_total',
        'x_boq_package_ids.current_order_id.order_line.price_unit',
        'x_boq_package_ids.current_order_id.order_line.product_uom_qty',
        'x_tender_approval_user_id', 'x_tender_approval_role', 'x_tender_approval_amount',
        'x_tender_approval_signature', 'stage_id',
    )
    def _compute_tender_approval_status(self):
        for tender in self:
            valid = False
            can_approve = False
            if tender.x_is_tender:
                orders = tender._current_tender_quotation_orders()
                if orders:
                    amount = tender._tender_amount_to_approve()
                    role = tender._required_tender_amount_approval_role()
                    approver = tender.company_id._get_tender_role_user(role, required=False)
                    signature = tender._tender_amount_approval_signature()
                    valid = bool(tender.company_id._is_tender_approval_actor(tender.x_tender_approval_user_id, role)
                                 and tender.x_tender_approval_role == role
                                 and tender.currency_id.is_zero(tender.x_tender_approval_amount - amount)
                                 and tender.x_tender_approval_signature == signature)
                    user = self.env.user
                    preparer = tender.x_tender_prepared_by_id or tender.user_id
                    admin = self.env.is_superuser() or user._is_admin() or user.has_group('acme_tender_management.group_tender_manager')
                    can_approve = bool(
                        not valid and (self.env.is_superuser() or user._is_admin() or (
                            user.has_group('acme_tender_management.group_tender_approver')
                            and user == approver and user != preparer))
                        and tender.stage_id.x_tender_stage_code in ('preparation', 'bid_security_issued')
                        and all(order.state in ('draft', 'sent') and not order._tender_boq_validation_errors() for order in orders)
                    )
            tender.x_tender_approval_is_valid = valid
            tender.x_can_approve_tender_amount = can_approve

    def action_approve_tender_amount(self):
        if not self.env.su:
            return self._request_tender_lead_approval('final_amount')
        for tender in self:
            if not tender.x_is_tender:
                raise UserError(_('Only a tender can receive consolidated tender approval.'))
            if tender.stage_id.x_tender_stage_code not in ('preparation', 'bid_security_issued'):
                raise UserError(_('Consolidated tender approval is available during Preparation or Bid Security Issued.'))
            orders = tender._current_tender_quotation_orders()
            if not orders:
                raise UserError(_('Create at least one current tender quotation before final approval.'))
            system_admin = self.env.is_superuser() or self.env.user._is_admin()
            if not system_admin and (tender.x_tender_prepared_by_id or tender.user_id) == self.env.user:
                raise UserError(_('The tender preparer cannot approve their own tender.'))
            errors = []
            for order in orders:
                errors.extend('%s: %s' % (order.x_tender_boq_package_id.display_name or order.display_name, error)
                              for error in order._tender_boq_validation_errors())
            if errors:
                raise UserError(_('Final tender approval is blocked until the current package BOQs are complete:\n• %s') % '\n• '.join(errors))
            role = tender._required_tender_amount_approval_role()
            approver = tender.company_id._get_tender_role_user(role, required=not system_admin)
            if not system_admin and (not self.env.user.has_group('acme_tender_management.group_tender_approver') or approver != self.env.user):
                raise UserError(_('Only the configured %s can approve the consolidated tender amount.', role.upper()))
            tender.sudo()._sync_bill_summaries()
            tender._check_summary_reconciliation()
            etb = self.env['res.currency'].with_context(active_test=False).search([('name', '=', 'ETB')], limit=1)
            snapshot = {}
            for order in orders:
                date = fields.Date.to_date(order.date_order) or fields.Date.context_today(order)
                currency = order.currency_id
                if etb and currency:
                    snapshot[str(order.id)] = {
                        'date': str(date), 'currency_id': currency.id, 'etb_id': etb.id,
                        'rate': currency._convert(1, etb, tender.company_id, date, round=False),
                    }
            super(CrmLeadTenderApproval, tender.sudo()).write({
                'x_tender_approval_user_id': self.env.user.id,
                'x_tender_approval_role': role,
                'x_tender_approval_date': fields.Datetime.now(),
                'x_tender_approval_amount': tender._tender_amount_to_approve(),
                'x_tender_approval_signature': tender._tender_amount_approval_signature(),
                'x_tender_exchange_snapshot': snapshot,
            })
            tender.sudo().message_post(body=_('Consolidated tender amount approved by %(approver)s (%(role)s): %(amount)s.',
                                       approver=self.env.user.name, role=role.upper(),
                                       amount=tender.currency_id.format(tender.x_tender_approval_amount)))
        return True


class SaleOrderLine(models.Model):
    _inherit = 'sale.order.line'

    x_tender_productless = fields.Boolean(string="Tender Product-free Line", default=False, copy=False, index=True)
    x_tender_income_account_id = fields.Many2one(
        'account.account', string="Tender Revenue Account", check_company=True,
        domain="[('account_type', '=', 'income'), ('active', '=', True)]",
    )

    @api.model
    def _get_tender_income_account(self, company):
        if company and 'x_tender_income_account_id' in company._fields and company.x_tender_income_account_id:
            return company.x_tender_income_account_id
        account = company.income_account_id if 'income_account_id' in company._fields else self.env['account.account']
        if not account:
            account = self.env['account.account'].search([
                ('company_ids', 'in', company.ids),
                ('account_type', '=', 'income'),
                ('active', '=', True),
            ], limit=1)
        return account

    _accountable_required_fields = models.Constraint(
        'CHECK(display_type IS NOT NULL OR is_downpayment OR '
        '(product_id IS NOT NULL AND product_uom_id IS NOT NULL) OR '
        '(x_tender_productless AND product_uom_id IS NOT NULL))',
        'Missing required fields on accountable sale order line.',
    )

    def _prepare_invoice_line(self, **optional_values):
        values = super()._prepare_invoice_line(**optional_values)
        if self.x_tender_productless:
            account = self.x_tender_income_account_id or self._get_tender_income_account(self.company_id)
            if not account:
                raise UserError(_('Configure the company Income Account before invoicing product-free tender lines.'))
            values.update({'product_id': False, 'account_id': account.id})
        return values

    @api.depends('product_id', 'product_uom_id', 'product_uom_qty', 'x_tender_productless')
    def _compute_price_unit(self):
        tender_prices = {line.id: line.price_unit for line in self if line.x_tender_productless}
        super()._compute_price_unit()
        for line in self:
            if line.x_tender_productless:
                line.price_unit = tender_prices.get(line.id, line.price_unit)

    @api.depends('qty_invoiced', 'qty_delivered', 'product_uom_qty', 'state', 'x_tender_productless')
    def _compute_qty_to_invoice(self):
        super()._compute_qty_to_invoice()
        for line in self.filtered(lambda rec: rec.x_tender_productless and rec.state == 'sale' and not rec.display_type):
            line.qty_to_invoice = line.product_uom_qty - line.qty_invoiced

    def _sync_bom_price_from_costlines(self):
        for line in self.filtered(lambda row: row.order_id.x_is_tender_quotation and not row.display_type):
            bom_lines = line.x_costline_ids
            if not bom_lines:
                values = {'x_margin_percent': 0.0}
                if line.price_unit != line.x_boq_unit_rate:
                    values['price_unit'] = line.x_boq_unit_rate or 0.0
                if values:
                    line.with_context(preserve_boq_unit_rate=True).write(values)
                continue
            quantity = line.product_uom_qty or 0.0
            if quantity <= 0:
                continue
            # BOM rows are detail items; the customer quote line is the BOQ
            # bill. Use the grouped BOM value as its total, then derive the
            # quote's unit price from the BOQ quantity.
            etb = self.env['res.currency'].with_context(active_test=False).search(
                [('name', '=', 'ETB')], limit=1
            )
            total_etb = sum(bom.amount_etb or 0.0 for bom in bom_lines)
            total = line.x_costline_ids._amount_in_currency(
                line.currency_id, line.company_id,
                fields.Date.to_date(line.order_id.date_order) or fields.Date.context_today(line),
            ) if line.currency_id else total_etb
            unit_cost = total / quantity
            margin = line.order_id.x_tender_margin_percent or 0.0
            unit_price = unit_cost * (1.0 + margin / 100.0)
            line.with_context(preserve_boq_unit_rate=True).write({
                'x_margin_percent': margin,
                'price_unit': unit_price,
            })

    x_tender_id = fields.Many2one('crm.lead', string="Tender", index=True, ondelete='set null')
    x_tender_boq_package_id = fields.Many2one(
        'tender.boq.package', string='BOQ Package', related='order_id.x_tender_boq_package_id',
        store=True, readonly=True, index=True, ondelete='cascade'
    )
    x_native_lot = fields.Char(string='Lot')
    x_native_site = fields.Char(string='Site')
    x_native_group_number = fields.Integer(string='Template Group Number', readonly=True, copy=True)
    x_native_work_section = fields.Char(string='Work Section',
        help='Customer subsection, such as Supply, Installation, Spare Parts or Civil Works.')
    x_boq_import_file_id = fields.Many2one(
        'tender.boq.import.file',
        string="BOQ Import File",
        index=True,
        ondelete='set null',
        copy=False,
    )
    x_boq_last_import_file_id = fields.Many2one('tender.boq.import.file', string='Last BOQ Import', ondelete='set null', copy=False)
    x_boq_import_source_data = fields.Json(string='BOQ Import Source & Calculation Audit', copy=False)
    x_boq_source_columns_display = fields.Html(string='Excel Source Columns', compute='_compute_boq_source_columns_display', sanitize=True)
    x_boq_price_component_ids = fields.One2many('tender.boq.price.component', 'sale_order_line_id', string='Imported Price Components', copy=False)

    @api.depends('x_boq_import_source_data', 'x_boq_last_import_file_id')
    def _compute_boq_source_columns_display(self):
        for line in self:
            columns = (line.x_boq_import_source_data or {}).get('source_columns', [])
            if not columns:
                columns = line._legacy_boq_source_columns()
            if not columns:
                line.x_boq_source_columns_display = False
                continue
            rows = []
            for column in columns:
                value = column.get('value')
                formula = column.get('formula') or ''
                if value is None and not formula:
                    continue
                rows.append(Markup('<tr><td>%s</td><td>%s</td><td>%s</td><td>%s</td></tr>') % (
                    column.get('column', ''), column.get('heading', ''), '' if value is None else str(value), formula))
            line.x_boq_source_columns_display = Markup(
                '<table class="table table-sm"><thead><tr><th>Column</th><th>Heading</th><th>Value</th><th>Formula</th></tr></thead><tbody>%s</tbody></table>'
            ) % Markup('').join(rows)

    def _legacy_boq_source_columns(self):
        """Read the original row for imports made before source columns were stored."""
        self.ensure_one()
        return self._boq_source_columns_by_line().get(self.id, [])

    def _boq_source_columns_by_line(self, include_formulas=True):
        """Load each historical workbook once for the displayed BOQ lines."""
        from openpyxl.utils import get_column_letter
        result, pending = {}, {}
        for line in self:
            data = line.x_boq_import_source_data or {}
            if data.get('source_columns'):
                result[line.id] = data['source_columns']
                continue
            source = line.x_boq_last_import_file_id or line.x_boq_import_file_id
            if source and data.get('worksheet') and data.get('excel_row'):
                pending.setdefault(source.id, {}).setdefault(data['worksheet'], {}).setdefault(data['excel_row'], []).append(line.id)
        for source_id, sheets in pending.items():
            source = self.env['tender.boq.import.file'].browse(source_id)
            try:
                content = base64.b64decode(source.with_context(bin_size=False).file or b'')
                labels = {item['column_index']: item.get('column_label', '') for item in (source.mapping_json or [])
                          if 'column_index' in item}
                if (source.filename or '').lower().endswith('.xls'):
                    import xlrd
                    book = xlrd.open_workbook(file_contents=content)
                    formula_book = False
                else:
                    from openpyxl import load_workbook
                    book = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
                    formula_book = load_workbook(io.BytesIO(content), read_only=True, data_only=False) if include_formulas else False
                for sheet_name, wanted in sheets.items():
                    if (source.filename or '').lower().endswith('.xls'):
                        sheet = book.sheet_by_name(sheet_name)
                        rows = (sheet.row_values(i) for i in range(sheet.nrows))
                    else:
                        rows = book[sheet_name].iter_rows(values_only=True)
                    formula_rows = iter(formula_book[sheet_name].iter_rows(values_only=True)) if formula_book else iter(())
                    for number, values in enumerate(rows, 1):
                        formulas = next(formula_rows, ())
                        if number not in wanted:
                            continue
                        columns = [{'column': get_column_letter(i), 'heading': labels.get(i) or get_column_letter(i), 'value': value,
                                    'formula': formulas[i] if i < len(formulas) and isinstance(formulas[i], str) and formulas[i].startswith('=') else ''}
                                   for i, value in enumerate(values)]
                        for line_id in wanted[number]:
                            result[line_id] = columns

                if hasattr(book, 'close'):
                    book.close()
                if formula_book:
                    formula_book.close()
            except (AccessError, ImportError, KeyError, IndexError, StopIteration, ValueError, OSError):
                continue
        return result

    def action_open_boq_source_columns(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window', 'name': _('BOQ Item and Excel Columns'),
            'res_model': 'sale.order.line', 'res_id': self.id, 'view_mode': 'form',
            'views': [(self.env.ref('acme_tender_management.view_tender_boq_cost_build_form').id, 'form')],
            'target': 'new',
        }
    x_item_ref = fields.Char(string="Item Reference", index=True)
    x_boq_product_reference = fields.Char(string="Internal Product Reference", index=True)
    x_item_request_id = fields.Many2one('approval.request', string='Item Request', copy=False, ondelete='set null')

    def action_request_tender_item(self):
        self.ensure_one()
        if not self.order_id.x_is_tender_quotation or self.display_type:
            raise UserError(_('Select a tender BOQ item first.'))
        request = self.x_item_request_id
        if not request:
            category = self.env.ref('acme_tender_management.approval_cat_tender_item_request')
            company = self.order_id.company_id
            approver = company._get_tender_role_user('edm', required=False)
            if not approver:
                raise UserError(_('Configure the Tender EDM to review item requests.'))
            request = self.env['approval.request'].sudo().with_company(company).create({
                'company_id': company.id,
                'request_owner_id': self.env.user.id,
                'approver_ids': [(0, 0, {'user_id': approver.id, 'required': True})],
                'x_tender_card_type': 'item',
                'x_tender_card_tender_id': self.order_id.x_tender_id.id,
                'x_tender_card_reference': self.order_id.name,
                'x_tender_card_item_ref': self.x_boq_product_reference or self.x_item_ref,
                'x_tender_card_item_description': self.name,
                'x_tender_card_quantity': self.product_uom_qty,
                'x_tender_card_uom': self.product_uom_id.name,
                'name': _('Item Request - %s') % (self.x_boq_product_reference or self.x_item_ref or self.name),
                'category_id': category.id,
                'reference': '%s / %s' % (self.order_id.name, self.x_item_ref or self.id),
                'reason': Markup('<p>%s</p><p>%s</p>') % (
                    self.x_boq_product_reference or '', self.name or ''),
            })
            request.action_confirm()
            self.x_item_request_id = request
        return request.action_open_tender_card()

    def action_match_tender_product(self):
        self.ensure_one()
        if not self.order_id.x_is_tender_quotation or self.display_type:
            raise UserError(_('Select a tender BOQ item first.'))
        reference = (self.x_boq_product_reference or '').strip()
        if not reference:
            raise UserError(_('Enter the internal product reference first.'))
        products = self.env['product.product'].search([
            ('default_code', '=', reference), ('company_id', 'in', [False, self.company_id.id]),
        ], limit=2)
        if len(products) != 1:
            raise UserError(_('The reference must identify exactly one active product in this company.'))
        self.with_context(preserve_boq_unit_rate=True).write({
            'product_id': products.id, 'name': self.name,
        })
        return self.action_open_boq_source_columns()
    x_bill_no = fields.Char(string="Bill No.", index=True)
    x_bill_category_id = fields.Many2one(
        'tender.bill.category', string="Tender Bill Category", ondelete='set null', index=True
    )
    x_boq_unit_rate = fields.Monetary(
        string="Unit Rate", currency_field='currency_id',
        help="BOQ unit rate. Selecting a product fills this from its cost without changing the quotation price."
    )
    x_boq_amount = fields.Monetary(
        string="Amount", currency_field='currency_id', compute='_compute_boq_amount', store=True
    )
    x_currency_totals_display = fields.Char(
        string='Amounts by Currency', compute='_compute_boq_currency_totals_display', store=True
    )
    currency_etb_id = fields.Many2one('res.currency', string="ETB Currency", compute='_compute_boq_currency_etb')
    x_boq_unit_rate_etb = fields.Monetary(
        string="Unit Rate (ETB)", currency_field='currency_etb_id', compute='_compute_boq_amount', store=True
    )
    x_boq_amount_etb = fields.Monetary(
        string="Total Amount (ETB)", currency_field='currency_etb_id', compute='_compute_boq_amount', store=True
    )
    x_tender_executed_qty = fields.Float(string="Executed Qty", default=0.0)
    x_tender_execution_data_present = fields.Boolean(default=False, copy=False)
    x_tender_executed_amount_foreign = fields.Monetary(
        string="Executed Amount (Foreign)", currency_field='currency_id',
    )
    x_tender_executed_amount_etb = fields.Monetary(
        string="Executed Amount (ETB)", currency_field='currency_etb_id',
    )

    def init(self):
        super().init()
        # Product-free line validity is maintained by the model Constraint
        # above. Keep data backfills in versioned migrations; running DDL and
        # a full-table UPDATE here would acquire locks on every server start.

    x_costline_ids = fields.One2many(
        'tender.costline',
        'sale_order_line_id',
        string="Cost Build-up Components"
    )
    x_bom_id = fields.Many2one('tender.bom', string='BOM / Cost Build-Up', copy=False)
    x_rolled_up_cost = fields.Monetary(
        string="Rolled-up Cost",
        compute='_compute_cost_and_margin',
        store=True,
        currency_field='currency_id'
    )
    x_unit_cost = fields.Monetary(
        string="Unit Cost",
        compute='_compute_cost_and_margin',
        store=True,
        currency_field='currency_id'
    )
    x_margin_percent = fields.Float(
        string="Margin %",
        default=0.0
    )
    x_margin_amount = fields.Monetary(
        string="Margin Amount",
        compute='_compute_cost_and_margin',
        store=True,
        currency_field='currency_id'
    )
    x_is_current_active_tender_line = fields.Boolean(
        compute='_compute_current_active_tender_line', store=True, index=True)

    @api.depends('order_id.x_is_tender_quotation', 'order_id.state',
                 'order_id.x_tender_boq_package_id.active', 'order_id.x_tender_boq_package_id.state',
                 'order_id.x_tender_boq_package_id.current_order_id')
    def _compute_current_active_tender_line(self):
        for line in self:
            order = line.order_id
            package = order.x_tender_boq_package_id
            line.x_is_current_active_tender_line = bool(order.x_is_tender_quotation and order.state != 'cancel'
                and package.active and package.state != 'cancelled' and package.current_order_id == order)

    x_cost_built = fields.Boolean(
        string="Cost Built",
        compute='_compute_cost_and_margin',
        store=True
    )

    @api.constrains('order_id', 'x_item_ref', 'display_type')
    def _check_unique_tender_item_reference(self):
        if self.env.is_superuser() or self.env.user._is_admin() or self.env.user.has_group('acme_tender_management.group_tender_manager'):
            return
        for line in self:
            order = line.order_id
            reference = re.sub(r'\.$', '', (line.x_item_ref or '').strip()).casefold()
            if not order.x_is_tender_quotation or line.display_type or not reference:
                continue
            duplicate = order.order_line.filtered(
                lambda other: other.id != line.id
                and not other.display_type
                and re.sub(r'\.$', '', (other.x_item_ref or '').strip()).casefold() == reference
            )[:1]
            if duplicate:
                raise ValidationError(_("Item Reference '%s' already exists on this tender quotation.", line.x_item_ref))

    def _check_tender_boq_edit(self, orders):
        if self.env.is_superuser() or self.env.user._is_admin() or self.env.user.has_group('acme_tender_management.group_tender_manager'):
            return
        for order in orders.filtered('x_is_tender_quotation'):
            if not self.env.user.has_group('acme_tender_management.group_tender_user'):
                raise UserError(_('Only the Sales Engineer/Tender User can maintain tender BOQ lines and costs.'))
            if not order.x_tender_id:
                raise UserError(_('Tender BOQ lines must be linked to a tender opportunity.'))
            if order.x_tender_id.stage_id.x_tender_stage_code not in ('preparation', 'bid_security_issued'):
                raise UserError(_('Tender BOQ lines are locked outside Preparation and Bid Security Issued.'))

    @api.depends(
        'product_uom_qty', 'price_unit', 'discount', 'price_subtotal',
        'currency_id', 'order_id.date_order', 'company_id',
        'x_boq_price_component_ids.amount_etb',
    )
    def _compute_boq_amount(self):
        etb = self.env['res.currency'].with_context(active_test=False).search([('name', '=', 'ETB')], limit=1)
        for line in self:
            # BOQ Summary is customer-facing: use the actual discounted sales
            # subtotal. Cost components remain available on the separate BOM.
            line.x_boq_amount = line.price_subtotal or 0.0
            # The summary is customer-facing and must follow the actual
            # quotation subtotal after manual price edits and discount. Imported
            # multi-currency components remain a separate audit display and are
            # never allowed to replace the approved selling amount.
            line.x_boq_amount_etb = line.currency_id._convert(
                line.x_boq_amount, etb, line.company_id,
                fields.Date.to_date(line.order_id.date_order) or fields.Date.context_today(line),
            ) if etb and line.currency_id and etb != line.currency_id else line.x_boq_amount
            quantity = line.product_uom_qty or 0.0
            line.x_boq_unit_rate_etb = line.x_boq_amount_etb / quantity if quantity else 0.0

    @api.depends('x_costline_ids.amount', 'x_costline_ids.currency_id', 'x_boq_unit_rate', 'currency_id',
                 'x_boq_price_component_ids.amount', 'x_boq_price_component_ids.currency_id', 'x_boq_price_component_ids.included_in_total')
    def _compute_boq_currency_totals_display(self):
        for line in self:
            totals = {}
            price_components = line.x_boq_price_component_ids
            for component in price_components.filtered('included_in_total'):
                if component.currency_id:
                    totals[component.currency_id] = totals.get(component.currency_id, 0.0) + (component.amount or 0.0)
            if not price_components:
                for cost in line.x_costline_ids:
                    if cost.currency_id:
                        totals[cost.currency_id] = totals.get(cost.currency_id, 0.0) + (cost.amount or 0.0)
            if not totals and line.x_boq_unit_rate and line.currency_id:
                totals[line.currency_id] = (line.product_uom_qty or 0.0) * line.x_boq_unit_rate
            line.x_currency_totals_display = '; '.join(
                '%s %s' % (currency.name, currency.round(amount))
                for currency, amount in sorted(totals.items(), key=lambda item: item[0].name)
            )

    def _compute_boq_currency_etb(self):
        etb = self.env['res.currency'].with_context(active_test=False).search([('name', '=', 'ETB')], limit=1)
        for line in self:
            line.currency_etb_id = etb or line.currency_id

    def _boq_to_etb(self, amount, etb_currency):
        self.ensure_one()
        source_currency = self.currency_id
        if not etb_currency or not source_currency or source_currency == etb_currency:
            return amount
        company = self.company_id or self.env.company
        date = fields.Date.to_date(self.order_id.date_order) or fields.Date.context_today(self)
        return source_currency._convert(amount, etb_currency, company, date)

    @api.onchange('product_id')
    def _onchange_tender_boq_product(self):
        for line in self:
            if line.order_id.x_is_tender_quotation and line.product_id:
                line.name = line.product_id.description_sale or line.product_id.name
                line.product_uom_id = line.product_id.uom_id
                line.x_boq_unit_rate = line.product_id.standard_price

    @api.onchange('x_item_ref', 'x_bill_no')
    def _onchange_tender_boq_item_ref(self):
        for line in self:
            number = _bill_number_from_item_ref(line.x_item_ref)
            if number:
                line.x_bill_no = number
            else:
                number = line.x_bill_no
            sibling = line.order_id.order_line.filtered(
                lambda other: other != line and other.x_bill_no == number and other.x_bill_category_id
            )[:1] if number else self.env['sale.order.line']
            line.x_bill_category_id = sibling.x_bill_category_id if sibling else False

    @api.onchange('x_bill_category_id')
    def _onchange_tender_boq_category(self):
        for line in self:
            if line.order_id and line.x_bill_no:
                for sibling in line.order_id.order_line.filtered(
                    lambda other: other != line and other.x_bill_no == line.x_bill_no
                ):
                    sibling.x_bill_category_id = line.x_bill_category_id

    @api.model
    def _prepare_tender_boq_vals(self, vals):
        vals = dict(vals)
        if vals.get('x_item_ref') and not vals.get('x_bill_no'):
            vals['x_bill_no'] = _bill_number_from_item_ref(vals['x_item_ref']) or vals.get('x_bill_no')
        order_id = vals.get('order_id') or self.env.context.get('default_order_id')
        order = self.env['sale.order'].browse(order_id) if order_id else self.env['sale.order']
        product_id = vals.get('product_id')
        if order.x_is_tender_quotation and product_id:
            product = self.env['product.product'].browse(product_id)
            product_values = {
                'name': product.description_sale or product.name,
                'product_uom_id': product.uom_id.id,
            }
            if not self.env.context.get('preserve_boq_unit_rate') or 'x_boq_unit_rate' not in vals:
                product_values['x_boq_unit_rate'] = product.standard_price
            # A tender BOQ line must also have a customer-facing quotation price.
            # If no explicit quotation price was supplied, use the BOQ unit rate
            # so the standard Odoo quotation totals are populated immediately.
            if not vals.get('price_unit') and product_values.get('x_boq_unit_rate'):
                product_values['price_unit'] = product_values['x_boq_unit_rate']
            vals.update(product_values)
        elif order.x_is_tender_quotation and vals.get('x_boq_unit_rate') and not vals.get('price_unit'):
            # Imported/manual BOQ rows without a product still need a quotation
            # price when their BOQ unit rate is provided.
            vals['price_unit'] = vals['x_boq_unit_rate']
        elif order.x_is_tender_quotation and 'x_boq_unit_rate' in vals and 'price_unit' not in vals:
            # Keep the customer quotation amount aligned when a manual BOQ rate
            # is changed inline, including when the user enters zero.
            vals['price_unit'] = vals['x_boq_unit_rate'] or 0.0
        if order.x_is_tender_quotation:
            tax = order._get_tender_vat_tax()
            vals['tax_ids'] = [(6, 0, tax.ids)]
        return vals

    def _sync_tender_bill_category(self, category_is_authoritative=False):
        for line in self.filtered(lambda row: row.order_id.x_is_tender_quotation and row.x_bill_no):
            siblings = line.order_id.order_line.filtered(
                lambda other: other != line and not other.display_type and other.x_bill_no == line.x_bill_no
            )
            if line.x_bill_category_id or category_is_authoritative:
                category_id = line.x_bill_category_id.id or False
                mismatched = siblings.filtered(lambda other: other.x_bill_category_id.id != category_id)
                if mismatched:
                    mismatched.with_context(skip_bill_category_sync=True).write({'x_bill_category_id': category_id})
            else:
                category = siblings.filtered('x_bill_category_id')[:1].x_bill_category_id
                if category:
                    line.with_context(skip_bill_category_sync=True).write({'x_bill_category_id': category.id})

    @api.model_create_multi
    def create(self, vals_list):
        prepared_vals = []
        for source_vals in vals_list:
            vals = dict(source_vals)
            if {'x_tender_executed_qty', 'x_tender_executed_amount_foreign',
                    'x_tender_executed_amount_etb'}.intersection(vals):
                vals['x_tender_execution_data_present'] = True
            order_id = vals.get('order_id') or self.env.context.get('default_order_id')
            tender_id = vals.get('x_tender_id') or self.env.context.get('default_x_tender_id')
            package_id = vals.get('x_tender_boq_package_id') or self.env.context.get('default_x_tender_boq_package_id')
            if not order_id and package_id and not tender_id:
                tender_id = self.env['tender.boq.package'].browse(package_id).tender_id.id
            if not order_id and tender_id:
                tender = self.env['crm.lead'].browse(tender_id)
                packages = tender.x_boq_package_ids.filtered(lambda package: package.active and package.state != 'cancelled')
                if packages:
                    package_id = vals.get('x_tender_boq_package_id') or self.env.context.get('default_x_tender_boq_package_id') or tender.x_selected_boq_package_id.id
                    package = self.env['tender.boq.package'].browse(package_id).exists()
                    if not package or package.tender_id != tender:
                        raise UserError(_('Select a BOQ package before adding a tender BOQ line.'))
                    order = package.current_order_id
                    if not order or order.state not in ('draft', 'sent'):
                        order = self.env['sale.order'].create({
                            'partner_id': tender.partner_id.id, 'x_tender_id': tender.id,
                            'x_tender_boq_package_id': package.id, 'x_is_tender_quotation': True,
                            'origin': tender.x_tender_code or tender.name,
                        })
                    order_id = order.id
                    vals['order_id'] = order_id
                else:
                    order = self.env['sale.order'].search([
                    ('x_tender_id', '=', tender.id),
                        ('x_is_tender_quotation', '=', True),
                        ('state', 'in', ('draft', 'sent')),
                    ], order='x_tender_revision desc, id desc', limit=1)
                    if not order:
                        if not tender.partner_id:
                            raise UserError(_('Set the tender customer before adding BoQ lines.'))
                        order = self.env['sale.order'].create({
                            'partner_id': tender.partner_id.id,
                            'x_tender_id': tender.id,
                            'x_is_tender_quotation': True,
                            'origin': tender.x_tender_code or tender.name,
                        })
                    order_id = order.id
                    vals['order_id'] = order_id
            if order_id:
                # Defaults from the related BOQ workspace must be explicit on
                # the line before the required order_id constraint is checked.
                vals['order_id'] = order_id
                order = self.env['sale.order'].browse(order_id)
                if order.x_native_template_type == 'option3' and vals.get('x_native_lot') and not vals.get('x_bill_no'):
                    vals['x_bill_no'] = vals['x_native_lot']
                if order.x_is_tender_quotation:
                    self._check_tender_boq_edit(order)
                    vals['x_tender_id'] = order.x_tender_id.id
                if not vals.get('display_type'):
                    has_product = bool(vals.get('product_id'))
                    if not has_product:
                        if not (order.x_is_tender_quotation and order.x_allow_productless_tender_lines) and not (order._fields.get("x_submission_request_id") and order.x_submission_request_id and order._fields.get("x_sales_type") and order.x_sales_type == "project"):
                            raise UserError(_('Products are optional only on Tender Quotations.'))
                        vals['x_tender_productless'] = True
                        income_account = self._get_tender_income_account(order.company_id)
                        vals.setdefault('x_tender_income_account_id', income_account.id or False)
                    elif vals.get('x_tender_productless') and not (order.x_is_tender_quotation and order.x_allow_productless_tender_lines):
                        raise UserError(_('Product-free lines are allowed only on Tender Quotations.'))
            elif vals.get('x_tender_productless'):
                raise UserError(_('Product-free lines must belong to a Tender Quotation.'))
            prepared_vals.append(self._prepare_tender_boq_vals(vals))
        vals_list = prepared_vals
        lines = super().create(vals_list)
        if not self.env.context.get('skip_bill_category_sync'):
            lines._sync_tender_bill_category()
        lines._ensure_tender_bom_rows()
        lines._ensure_native_template_costs()
        if not self.env.context.get('skip_bill_summary_sync'):
            lines.mapped('order_id.x_tender_id')._sync_bill_summaries()
        lines.mapped('order_id')._invalidate_tender_quotation_approval()
        return lines

    def _ensure_native_template_costs(self):
        """Create cost-only inputs once for manually entered native BOQ items."""
        if self.env.context.get('skip_native_template_costs'):
            return
        layouts = {
            'option1': ['Foreign supply', 'Freight', 'Insurance', 'Inland transport', 'Installation'],
            'option2': ['FOB equipment', 'Freight', 'Insurance', 'Inland costs', 'Customs and duties', 'Installation'],
            'option3': ['FOB supply', 'Carriage', 'Marine insurance', 'Inland transport', 'Customs', 'Installation'],
            'option4': ['Foreign supply', 'Local supply', 'Civil works', 'Installation'],
        }
        for line in self.filtered(lambda row: not row.display_type and row.x_item_ref
                                  and row.order_id.x_native_template_type
                                  and not row.x_boq_last_import_file_id
                                  and not row.x_boq_price_component_ids
                                  and not row.x_costline_ids):
            currency = line.currency_id or line.company_id.currency_id
            self.env['tender.costline'].create([
                {'sale_order_line_id': line.id, 'description': label,
                 'bom_quantity': 1, 'quantity_basis': 'per_unit',
                 'input_currency_id': currency.id, 'unit_rate': 0, 'rate': 0,
                 'margin_percent': 0, 'status': 'draft', 'native_template_input': True,
                 'native_role': ('fob' if index == 0 else 'charge')
                     if line.order_id.x_native_template_type == 'option3' else False}
                for index, label in enumerate(layouts.get(line.order_id.x_native_template_type, []))
            ])

    def _ensure_tender_bom_rows(self):
        """Ensure each tender BOQ item has its own BOM header."""
        CostLine = self.env['tender.costline']
        for line in self.filtered(lambda row: row.order_id.x_is_tender_quotation
                                  and not row.display_type and row.x_item_ref):
            bom = line.x_bom_id or self.env['tender.bom'].search(
                [('sale_order_line_id', '=', line.id)], limit=1)
            if not bom:
                bom = self.env['tender.bom'].create({
                    'name': '%s - %s' % (line.x_item_ref, line.name or ''),
                    'tender_id': line.order_id.x_tender_id.id,
                    'sale_order_line_id': line.id,
                })
            elif line.x_bom_id != bom:
                line.x_bom_id = bom
            expected_name = '%s - %s' % (line.x_item_ref, line.name or '')
            if bom.name != expected_name:
                bom.name = expected_name
            values = {
                'tender_id': line.order_id.x_tender_id.id,
                'sale_order_line_id': line.id,
                'bom_id': bom.id,
                'item': line.x_item_ref,
                'item_description': line.name,
                'bom_unit': line.product_uom_id.name or '',
            }
            if line.x_costline_ids:
                for costline in line.x_costline_ids:
                    update = {}
                    for key, value in values.items():
                        current = costline[key]
                        if costline._fields[key].type == 'many2one':
                            current = current.id or False
                        if current != value:
                            update[key] = value
                    if update:
                        costline.write(update)
                continue
            unlinked = CostLine.search([
                ('tender_id', '=', line.order_id.x_tender_id.id),
                ('package_id', '=', line.order_id.x_tender_boq_package_id.id),
                ('sale_order_line_id', '=', False),
                ('item', '=', line.x_item_ref),
            ])
            if unlinked:
                unlinked.write(values)

    def action_open_tender_bom(self):
        self.ensure_one()
        self._ensure_tender_bom_rows()
        return {
            'type': 'ir.actions.act_window',
            'name': _('Open: All BOQ Costlines'),
            'res_model': 'tender.bom',
            'res_id': self.x_bom_id.id,
            'view_mode': 'form',
            'target': 'new',
        }

    def write(self, vals):
        if vals.get('x_native_lot') and 'x_bill_no' not in vals and self and all(
                line.order_id.x_native_template_type == 'option3' for line in self):
            vals = dict(vals, x_bill_no=vals['x_native_lot'])
        if 'x_tender_productless' in vals and not (
                self.env.is_superuser() or self.env.user._is_admin()
                or self.env.user.has_group('acme_tender_management.group_tender_manager')):
            raise UserError(_('Product-free line settings can only be changed by a Tender Administrator.'))
        if {'x_tender_executed_qty', 'x_tender_executed_amount_foreign',
                'x_tender_executed_amount_etb'}.intersection(vals):
            vals = dict(vals, x_tender_execution_data_present=True)
        orders = self.mapped('order_id')
        target_order_id = vals.get('order_id')
        if target_order_id:
            target_order = self.env['sale.order'].browse(target_order_id)
            orders |= target_order
            if self.filtered('x_tender_productless') and not (target_order._fields.get("x_submission_request_id") and target_order.x_submission_request_id and target_order._fields.get("x_sales_type") and target_order.x_sales_type == "project") and not (
                    target_order.x_is_tender_quotation and target_order.x_allow_productless_tender_lines):
                raise UserError(_('A product-free line cannot be moved to a standard sales quotation.'))
        if vals.get('product_id') is False and any(
                (not line.order_id.x_is_tender_quotation or not line.order_id.x_allow_productless_tender_lines) and not (line.order_id._fields.get("x_submission_request_id") and line.order_id.x_submission_request_id and line.order_id._fields.get("x_sales_type") and line.order_id.x_sales_type == "project")
                for line in self.filtered(lambda rec: not rec.display_type)):
            raise UserError(_('Products are required on standard sales quotations.'))
        if vals.get('product_id') is False:
            vals = dict(vals, x_tender_productless=True)
            for line in self.filtered(lambda rec: not rec.display_type):
                account = self._get_tender_income_account(line.company_id)
                vals.setdefault('x_tender_income_account_id', account.id or False)
        elif vals.get('product_id') and 'x_tender_productless' not in vals:
            vals = dict(vals, x_tender_productless=False)
        if vals.get('x_tender_productless'):
            target_order = self.env['sale.order'].browse(vals.get('order_id')) if vals.get('order_id') else self.mapped('order_id')
            if any((not order.x_is_tender_quotation or not order.x_allow_productless_tender_lines) and not (order._fields.get("x_submission_request_id") and order.x_submission_request_id and order._fields.get("x_sales_type") and order.x_sales_type == "project") for order in target_order):
                raise UserError(_('Product-free lines are allowed only on Tender Quotations.'))
        self._check_tender_boq_edit(orders)
        old_tenders = self.mapped('order_id.x_tender_id')
        if {'x_item_ref', 'x_bill_no', 'product_id', 'order_id'}.intersection(vals):
            for line in self:
                line_vals = dict(vals)
                if 'x_item_ref' in vals and 'x_bill_no' not in vals:
                    inferred = _bill_number_from_item_ref(vals.get('x_item_ref'))
                    if inferred:
                        line_vals['x_bill_no'] = inferred
                if 'x_bill_no' in line_vals and line_vals['x_bill_no'] != line.x_bill_no:
                    inferred = line_vals['x_bill_no']
                    if inferred:
                        line_vals['x_bill_no'] = str(inferred).strip()
                    if 'x_bill_category_id' not in vals:
                        line_vals['x_bill_category_id'] = False
                line_vals['order_id'] = vals.get('order_id') or line.order_id.id
                if 'order_id' in vals:
                    target_order = self.env['sale.order'].browse(line_vals['order_id'])
                    line_vals['x_tender_id'] = target_order.x_tender_id.id if target_order.x_is_tender_quotation else False
                line_vals = self._prepare_tender_boq_vals(line_vals)
                super(SaleOrderLine, line).write(line_vals)
        else:
            super().write(vals)

        if ('product_uom_qty' in vals and not self.env.context.get('preserve_boq_unit_rate')
                and not self.env.context.get('skip_template_recalculation')):
            self.filtered(lambda line: not line.x_costline_ids).mapped('x_boq_price_component_ids').filtered('template_managed')._recalculate_template_lines()
        if 'product_uom_qty' in vals:
            self.filtered('x_costline_ids')._sync_bom_price_from_costlines()
        if not self.env.context.get('skip_bill_category_sync'):
            authoritative = 'x_bill_category_id' in vals
            self._sync_tender_bill_category(category_is_authoritative=authoritative)

        if {'x_item_ref', 'name', 'product_uom_qty', 'product_uom_id', 'order_id', 'x_boq_unit_rate'}.intersection(vals):
            self._ensure_tender_bom_rows()
        if 'x_item_ref' in vals:
            self._ensure_native_template_costs()

        if not self.env.context.get('skip_bill_summary_sync'):
            (old_tenders | self.mapped('order_id.x_tender_id'))._sync_bill_summaries()
        (orders | self.mapped('order_id'))._invalidate_tender_quotation_approval()
        return True

    def unlink(self):
        self._check_tender_boq_edit(self.mapped('order_id'))
        orders = self.mapped('order_id')
        tenders = self.mapped('order_id.x_tender_id')
        result = super().unlink()
        if not self.env.context.get('skip_bill_summary_sync'):
            tenders._sync_bill_summaries()
        orders._invalidate_tender_quotation_approval()
        return result

    @api.depends(
        'x_costline_ids.amount_etb', 'x_costline_ids.amount', 'x_costline_ids.rate_date',
        'x_costline_ids.input_currency_id', 'x_costline_ids.bom_quantity', 'product_uom_qty',
        'x_margin_percent', 'order_id.x_is_tender_quotation', 'currency_id',
        'company_id', 'order_id.date_order',
    )
    def _compute_cost_and_margin(self):
        for line in self:
            if not line.order_id.x_is_tender_quotation:
                line.x_rolled_up_cost = 0.0
                line.x_unit_cost = 0.0
                line.x_margin_amount = 0.0
                line.x_cost_built = True
                continue

            etb = self.env['res.currency'].with_context(active_test=False).search(
                [('name', '=', 'ETB')], limit=1
            )
            total_cost_etb = sum(line.x_costline_ids.mapped('amount_etb'))
            total_cost = line.x_costline_ids._amount_in_currency(
                line.currency_id, line.company_id,
                fields.Date.to_date(line.order_id.date_order) or fields.Date.context_today(line),
            ) if line.currency_id else total_cost_etb
            line.x_rolled_up_cost = total_cost
            qty = line.product_uom_qty or 1.0
            unit_cost = total_cost / qty if qty > 0 else 0.0
            line.x_unit_cost = unit_cost
            line.x_cost_built = bool(line.x_costline_ids and total_cost > 0)
            line.x_margin_amount = (unit_cost * (line.x_margin_percent / 100.0)) * qty

    @api.onchange('x_margin_percent', 'x_unit_cost')
    def _onchange_tender_margin(self):
        if self.order_id.x_is_tender_quotation and self.x_unit_cost > 0:
            self.price_unit = self.x_unit_cost * (1.0 + (self.x_margin_percent / 100.0))


