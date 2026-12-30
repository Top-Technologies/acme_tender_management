from odoo import api, models, fields, _
from odoo.exceptions import UserError
from copy import deepcopy
from lxml import etree


class ApprovalRequest(models.Model):
    _inherit = 'approval.request'

    x_can_admin_approve_tender = fields.Boolean(compute='_compute_can_admin_approve_tender')

    @api.depends('x_tender_card_type')
    @api.depends_context('uid')
    def _compute_can_admin_approve_tender(self):
        admin = self.env.is_superuser() or self.env.user._is_admin()
        for request in self:
            request.x_can_admin_approve_tender = bool(admin and request.x_tender_card_type)

    def action_approve(self, approver=None):
        if not self.env.su and self.env.user._is_admin() and self.x_tender_card_type:
            pending = self.approver_ids.sudo().filtered(lambda line: line.status == 'pending')[:1]
            if not pending:
                raise UserError(_('No pending tender approval step exists.'))
            return super(ApprovalRequest, self.sudo()).action_approve(pending)
        return super().action_approve(approver) if approver else super().action_approve()

    x_tender_card_type = fields.Selection([
        ('document_purchase', 'Document Purchase'), ('cpo', 'CPO'),
        ('bank_guarantee', 'Bank Guarantee'), ('item', 'Item Request'),
        ('go_no_go', 'Go / No-Go'), ('pricing', 'Pricing Basis'),
        ('site_visit', 'Site Visit'), ('signoff', 'Package Sign-off'),
        ('cost_review', 'EDM Cost Review'), ('final_amount', 'Final Tender Amount'),
        ('checklist', 'Submission Document Review'),
        ('correspondence', 'Correspondence'),
    ], readonly=True, copy=False, index=True)
    x_tender_card_tender_id = fields.Many2one('crm.lead', string='Tender', readonly=True, copy=False)
    x_tender_card_client_id = fields.Many2one('res.partner', string='Tender Client', readonly=True, copy=False)
    x_tender_card_employee_id = fields.Many2one('hr.employee', string='Requester Employee', readonly=True, copy=False)
    x_tender_card_department_id = fields.Many2one('hr.department', string='Department', readonly=True, copy=False)
    x_tender_card_currency_id = fields.Many2one('res.currency', string='Request Currency', readonly=True, copy=False)
    x_tender_card_amount = fields.Monetary(string='Amount', currency_field='x_tender_card_currency_id', readonly=True, copy=False)
    x_tender_card_reference = fields.Char(string='Purpose / Reference', readonly=True, copy=False)
    x_tender_card_description = fields.Text(string='Request Details', readonly=True, copy=False)
    x_tender_card_bank = fields.Char(string='Issuing Bank', readonly=True, copy=False)
    x_tender_card_issue_date = fields.Date(string='Issue Date', readonly=True, copy=False)
    x_tender_card_return_date = fields.Date(string='Expected Return Date', readonly=True, copy=False)
    x_tender_card_item_ref = fields.Char(string='Internal Product Reference', readonly=True, copy=False)
    x_tender_card_item_description = fields.Char(string='BOQ Description', readonly=True, copy=False)
    x_tender_card_quantity = fields.Float(string='Quantity', readonly=True, copy=False)
    x_tender_card_uom = fields.Char(string='Unit', readonly=True, copy=False)
    x_tender_card_signature = fields.Char(readonly=True, copy=False)
    x_tender_refusal_reason = fields.Text(string='Tender Refusal Reason', copy=False)
    x_tender_checklist_id = fields.Many2one('tender.checklist', readonly=True, copy=False, ondelete='set null')
    x_tender_site_visit_id = fields.Many2one('tender.site.visit.request', readonly=True, copy=False, ondelete='set null')
    x_tender_decision_id = fields.Many2one('tender.decision', readonly=True, copy=False, ondelete='set null')
    x_tender_visit_days = fields.Integer(related='x_tender_site_visit_id.days_required', readonly=True)
    x_tender_visit_team_ids = fields.Many2many(related='x_tender_site_visit_id.team_member_ids', readonly=True)
    x_tender_decision_value = fields.Selection(related='x_tender_decision_id.decision', readonly=True)
    x_tender_decision_reviewer_id = fields.Many2one(related='x_tender_decision_id.reviewed_by_id', readonly=True)

    def _tender_card_owner_values(self, owner_id, tender):
        company = tender.company_id or self.env.company
        employee = self.env['hr.employee'].sudo().search([
            ('user_id', '=', owner_id), ('company_id', '=', company.id), ('active', '=', True),
        ], limit=1)
        return {
            'x_tender_card_employee_id': employee.id or False,
            'x_tender_card_department_id': employee.department_id.id or False,
        }

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if not vals.get('x_tender_card_type'):
                continue
            owner_id = vals.get('request_owner_id') or self.env.uid
            tender = self.env['crm.lead'].sudo().browse(vals.get('x_tender_card_tender_id')).exists()
            company = tender.company_id or self.env.company
            owner_values = self._tender_card_owner_values(owner_id, tender)
            department_id = vals.get('x_tender_card_department_id') or owner_values['x_tender_card_department_id']
            vals.setdefault('request_owner_id', owner_id)
            vals.setdefault('x_tender_card_client_id', tender.partner_id.id or False)
            for key, value in owner_values.items():
                vals.setdefault(key, value)
            vals.setdefault('x_tender_card_currency_id', company.currency_id.id)
            # Installed approval extensions can require their own department field.
            for name in ('department_id', 'elmi_department_id'):
                field = self._fields.get(name)
                if field and field.type == 'many2one' and field.comodel_name == 'hr.department':
                    vals.setdefault(name, department_id)
        return super().create(vals_list)

    def _get_view(self, view_id=None, view_type='form', **options):
        arch, view = super()._get_view(view_id=view_id, view_type=view_type, **options)
        if view_type != 'form':
            return arch, view
        # Use the standalone tender form for tender requests opened through
        # generic approval lists. Other requests retain their original form.
        card_view = self.env.ref('acme_tender_management.view_tender_approval_card', raise_if_not_found=False)
        # View definitions are technical metadata. Ordinary approval users
        # need the form architecture, not permission to browse technical views.
        card_view = card_view.sudo() if card_view else card_view
        if not card_view or (view and view.id == card_view.id):
            return arch, view
        sheets = arch.xpath('//sheet')
        if not sheets:
            return arch, view
        source = etree.fromstring(card_view.arch_db.encode())
        card_sheet = source.find('sheet')
        if card_sheet is None:
            return arch, view
        headers = arch.xpath('//form/header')
        card_header = source.find('header')
        if headers and card_header is not None:
            header = headers[0]
            for node in list(header):
                previous = node.get('invisible')
                node.set('invisible', 'bool(x_tender_card_type)' + (' or (%s)' % previous if previous else ''))
            for index, node in enumerate(card_header):
                copy = deepcopy(node)
                previous = copy.get('invisible')
                copy.set('invisible', 'not x_tender_card_type' + (' or (%s)' % previous if previous else ''))
                header.insert(index, copy)
        sheet = sheets[0]
        for node in list(sheet):
            previous = node.get('invisible')
            node.set('invisible', 'bool(x_tender_card_type)' + (' or (%s)' % previous if previous else ''))
        for index, node in enumerate(card_sheet):
            copy = deepcopy(node)
            if copy.tag != 'field' or copy.get('name') != 'x_tender_card_type':
                copy.set('invisible', 'not x_tender_card_type' if not copy.get('invisible')
                         else 'not x_tender_card_type or (%s)' % copy.get('invisible'))
            sheet.insert(index, copy)
        return arch, view

    def action_open_tender_card(self):
        self.ensure_one()
        return {'type': 'ir.actions.act_window', 'res_model': 'approval.request',
                'res_id': self.id, 'view_mode': 'form',
                'view_id': self.env.ref('acme_tender_management.view_tender_approval_card').sudo().id}

    def write(self, vals):
        # The Sales/CRM extension validates its refusal field before calling
        # super(). Keep it in sync when a tender reviewer saves the reason.
        if ('x_tender_refusal_reason' in vals and 'x_acme_rejection_reason' in self._fields
                and self and all(self.mapped('x_tender_card_type'))):
            vals = dict(vals, x_acme_rejection_reason=vals['x_tender_refusal_reason'])
        return super().write(vals)

    is_tender_purchase_approval = fields.Boolean(compute='_compute_is_tender_purchase_approval')

    def _compute_is_tender_purchase_approval(self):
        purchases = self.env['tender.document.purchase.request'].sudo().search([
            ('approval_request_id', 'in', self.ids)])
        linked = set(purchases.mapped('approval_request_id').ids)
        for request in self:
            request.is_tender_purchase_approval = request.id in linked

    def action_admin_approve_tender_purchase(self):
        self.ensure_one()
        if not (self.env.is_superuser() or self.env.user._is_admin()):
            raise UserError(_('Only system administrators may approve on behalf of another user.'))
        purchase = self.env['tender.document.purchase.request'].sudo().search([
            ('approval_request_id', '=', self.id)], limit=2)
        if len(purchase) != 1:
            raise UserError(_('A linked tender purchase is required.'))
        return purchase.action_admin_approve_next()


class ApprovalApprover(models.Model):
    _inherit = 'approval.approver'

    tender_approval_role = fields.Selection([('dm', 'Department Manager'), ('dgm', 'DGM'), ('gm', 'GM')], readonly=True, copy=False)
    tender_approval_date = fields.Datetime(readonly=True, copy=False)
    tender_approval_by_id = fields.Many2one('res.users', string='Approved By', readonly=True, copy=False)

    def _tender_security_request(self):
        return self.env['crm.lead'].sudo().search([
            ('x_bid_security_approval_id', '=', self.request_id.id),
            ('x_is_tender', '=', True),
        ], limit=1)

    def _tender_purchase_request(self):
        if not self.request_id:
            return self.env['tender.document.purchase.request']
        return self.env['tender.document.purchase.request'].sudo().search([
            ('approval_request_id', '=', self.request_id.id)
        ], limit=1)

    def _tender_site_visit_request(self):
        return self.env['tender.site.visit.request'].sudo().search([
            ('approval_request_id', '=', self.request_id.id)
        ], limit=1) if self.request_id else self.env['tender.site.visit.request']

    def _tender_decision_request(self):
        return self.env['tender.decision'].sudo().search([
            ('approval_request_id', '=', self.request_id.id)
        ], limit=1) if self.request_id else self.env['tender.decision']

    def _check_tender_purchase_approval(self):
        self.ensure_one()
        purchase = self._tender_purchase_request()
        if not purchase:
            return False
        role = 'dm' if self.user_id == purchase.dm_approver_id else (
            'dgm' if self.user_id == purchase.dgm_gm_approver_id else False)
        if not role or self.status != 'pending' or purchase.state not in ('pending_dm', 'pending_dgm_gm'):
            raise UserError(_('This purchase approval step is not pending.'))
        if self.env.user != self.user_id and not (self.env.is_superuser() or self.env.user._is_admin()):
            raise UserError(_('Only the assigned purchase approver can act on this step.'))
        return role

    def _check_tender_approver(self):
        for approver_line in self:
            tender = approver_line._tender_security_request()
            if not tender:
                continue
            final_role = tender._required_bid_security_role()
            final_approver = tender.company_id._get_tender_role_user(final_role, required=False)
            dm_approver = tender.company_id._get_tender_role_user('dm', required=False)
            role = approver_line.tender_approval_role or (
                'dm' if dm_approver and approver_line.user_id == dm_approver and dm_approver != final_approver
                else final_role
            )
            expected = dm_approver if role == 'dm' else final_approver
            expected_category = self.env.ref(
                'acme_tender_management.approval_cat_tender_cpo_request'
                if tender.x_bid_security_type == 'cpo'
                else 'acme_tender_management.approval_cat_tender_bank_guarantee'
            )
            is_admin = self.env.is_superuser() or self.env.user._is_admin() or self.env.user.has_group('acme_tender_management.group_tender_manager')
            has_approver_access = self.env.user.has_group('acme_tender_management.group_tender_approver')
            if not is_admin and (not has_approver_access or approver_line.user_id != self.env.user or expected != self.env.user):
                raise UserError(_("You are not authorized to approve this tender. The required approval role is %s.", role.upper()))
            if role != 'dm':
                department_approvals = approver_line.request_id.approver_ids.filtered(
                    lambda line: line.tender_approval_role == 'dm'
                )
                if department_approvals and not department_approvals.filtered(lambda line: line.status == 'approved'):
                    raise UserError(_('The Department Manager must approve the bid security request first.'))
            if not is_admin and (tender.x_tender_prepared_by_id or tender.user_id) == self.env.user:
                raise UserError(_('The tender preparer cannot approve their own bid security request.'))
            if tender.x_bid_security_amount <= 0:
                raise UserError(_('Bid security amount must be greater than zero.'))
            if approver_line.request_id.amount != tender.x_bid_security_amount:
                raise UserError(_('The bid security amount changed after the request was submitted. Cancel and submit a new request.'))
            if approver_line.request_id.category_id != expected_category:
                raise UserError(_('The bid security type changed after the request was submitted. Cancel and submit a new request.'))
            if approver_line.request_id.request_status != 'pending':
                raise UserError(_('Only a submitted bid security request can be approved.'))
            return role

    def action_approve(self):
        self._check_tender_approver()
        if self._tender_purchase_request():
            self._check_tender_purchase_approval()
            return self.request_id.sudo().action_approve(self.sudo())
        if (self.env.is_superuser() or self.env.user._is_admin()) and self._tender_security_request():
            # Approve the selected workflow step on behalf of its assigned
            # approver. The audit fields retain the actual administrator.
            return self.request_id.sudo().action_approve(self.sudo())
        return super().action_approve()

    def action_refuse(self):
        self._check_tender_approver()
        if self._tender_purchase_request():
            self._check_tender_purchase_approval()
            return self.request_id.sudo().action_refuse(self.sudo())
        if (self.env.is_superuser() or self.env.user._is_admin()) and self._tender_security_request():
            return self.request_id.sudo().action_refuse(self.sudo())
        return super().action_refuse()

    def write(self, vals):
        audit_fields = {'tender_approval_role', 'tender_approval_date', 'tender_approval_by_id'}
        is_admin = self.env.su or self.env.user._is_admin() or self.env.user.has_group('acme_tender_management.group_tender_manager')
        if audit_fields.intersection(vals) and not is_admin:
            raise UserError(_('Tender approval audit fields are system recorded.'))
        purchase_steps = []
        site_steps = []
        decision_steps = []
        lead_steps = []
        checklist_steps = []
        if vals.get('status') in ('approved', 'refused'):
            for line in self:
                request = line.request_id
                kind = request.x_tender_card_type
                if kind == 'checklist':
                    checklist = request.x_tender_checklist_id.sudo()
                    if (not checklist or line.status != 'pending' or
                            (line.user_id != self.env.user and not (self.env.is_superuser() or self.env.user._is_admin()))
                            or checklist._checklist_approval_signature() != request.x_tender_card_signature):
                        raise UserError(_('This document review is outdated or belongs to another reviewer.'))
                    checklist_steps.append(checklist)
                if kind in ('cost_review', 'pricing', 'signoff', 'final_amount'):
                    tender = request.x_tender_card_tender_id
                    admin = self.env.is_superuser() or self.env.user._is_admin()
                    role = (tender._required_tender_amount_approval_role() if kind == 'final_amount'
                            else 'edm' if kind == 'cost_review' else 'dm')
                    allowed = tender.company_id._get_tender_role_user(role, required=False)
                    if kind == 'signoff':
                        allowed |= tender.company_id._get_tender_role_user('dgm', required=False)
                    signature = (repr([(key, attachment.id, attachment.checksum)
                        for key, attachment in tender._signed_submission_files()]) if kind == 'signoff'
                        else tender._tender_amount_approval_signature())
                    if (not tender or line.status != 'pending' or request.request_status != 'pending'
                            or (not admin and (line.user_id != self.env.user or self.env.user not in allowed))
                            or signature != request.x_tender_card_signature):
                        raise UserError(_('This tender approval is outdated or you are not its authorized approver.'))
                    lead_steps.append((tender, kind))
                decision = line._tender_decision_request()
                if decision:
                    admin = self.env.is_superuser() or self.env.user._is_admin()
                    if (decision.state not in ('pending_dm', 'pending_dgm') or line.status != 'pending'
                            or (line.user_id != self.env.user and not admin)):
                        raise UserError(_('Only the assigned approver can decide a pending Go/No-Go request.'))
                    decision_steps.append(decision)
                visit = line._tender_site_visit_request()
                if visit:
                    visit._check_site_visit_approver()
                    if (visit.state not in ('submitted', 'pending') or line.status != 'pending'
                            or (line.user_id != self.env.user and not
                                (self.env.is_superuser() or self.env.user._is_admin()))):
                        raise UserError(_('Only the assigned approver can decide a pending site visit.'))
                    site_steps.append(visit)
                purchase = line._tender_purchase_request()
                if purchase:
                    role = line._check_tender_purchase_approval()
                    purchase_steps.append((purchase, role))
                    vals = dict(vals, tender_approval_role=role,
                                tender_approval_date=fields.Datetime.now(), tender_approval_by_id=self.env.user.id)
        if vals.get('status') in ('approved', 'refused') and (not self.env.su or self.env.user._is_admin()):
            role = self._check_tender_approver()
            vals = dict(vals)
            if role:
                vals.update({
                    'tender_approval_role': role,
                    'tender_approval_date': fields.Datetime.now(),
                    'tender_approval_by_id': self.env.user.id,
                })
        result = super().write(vals)
        for checklist in checklist_steps:
            if vals['status'] == 'approved':
                checklist.sudo().action_approve()
            else:
                checklist.sudo().action_reject()
        for tender, kind in lead_steps:
            if vals['status'] == 'approved':
                target = tender.sudo()
                if kind == 'cost_review':
                    target.action_review_tender_cost()
                elif kind == 'pricing':
                    target.action_approve_tender_pricing()
                elif kind == 'signoff':
                    target.action_approve_signed_package()
                else:
                    target.action_approve_tender_amount()
            else:
                tender.sudo().message_post(body=_('Tender approval refused: %s.', kind))
        for decision in decision_steps:
            if vals['status'] == 'approved':
                decision.sudo().action_approve()
            else:
                super(type(decision), decision.sudo()).write({
                    'state': 'rejected', 'authorized_by_id': self.env.user.id,
                    'approval_date': fields.Datetime.now(),
                })
                decision.tender_id.sudo().message_post(body=_('Go/No-Go authorization refused: %s.', decision.name))
        for visit in site_steps:
            if vals['status'] == 'approved':
                visit.sudo().action_approve()
            else:
                visit.sudo().action_reject()
            visit.sudo().message_notify(
                partner_ids=[visit.requested_by_id.user_id.partner_id.id],
                body=_('Site visit %s was %s.', visit.name,
                       _('approved') if vals['status'] == 'approved' else _('refused')),
            )
        for record in site_steps + decision_steps:
            request = record.approval_request_id
            for user in request.approver_ids.user_id:
                request.sudo()._get_user_approval_activities(user=user).action_feedback()
        for purchase, role in purchase_steps:
            if vals['status'] == 'refused':
                purchase.sudo().action_reject()
            else:
                purchase.sudo()._finalize_purchase_approval(role)
                for user in purchase.dm_approver_id | purchase.dgm_gm_approver_id:
                    purchase.approval_request_id.sudo()._get_user_approval_activities(user=user).action_feedback()
        return result
