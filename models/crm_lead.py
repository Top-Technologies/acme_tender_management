# -*- coding: utf-8 -*-
from datetime import timedelta
from markupsafe import Markup
from odoo import models, fields, api, _
from odoo.exceptions import UserError, ValidationError

_STAGE_TRANSITION = object()
_STAGE_EXCEPTION = object()
_ADMIN_STAGE_OVERRIDE = object()


class CrmLead(models.Model):
    _inherit = 'crm.lead'

    @api.model
    def _tender_dashboard_domains(self):
        now = fields.Datetime.now()
        base = [('x_is_tender', '=', True), ('company_id', 'in', self.env.companies.ids)]
        open_tenders = base + [('active', '=', True), ('x_outcome_type', '=', False)]
        return {
            'open': open_tenders,
            'due': open_tenders + [('x_submission_deadline', '>=', now),
                                   ('x_submission_deadline', '<=', now + timedelta(days=7))],
            'overdue': open_tenders + [('x_submission_deadline', '<', now)],
            'checklist': open_tenders + [('x_checklist_ids', 'any', [('review_status', '!=', 'approved')])],
            'security': base + [('x_bid_security_return_status', '=', 'open')],
            'won': base + [('x_outcome_type', '=', 'won')],
            'lost': base + [('x_outcome_type', 'in', ['lost', 'no_go', 'cancelled'])],
        }

    @api.model
    def get_tender_dashboard(self):
        """Count only records visible to the current user and selected companies."""
        domains = self._tender_dashboard_domains()
        leads = self.with_context(active_test=False)
        counts = {key: leads.search_count(domain) for key, domain in domains.items()}
        stages = self.env['crm.stage'].search([('x_is_tender_stage', '=', True)], order='sequence, id')
        pipeline = []
        for stage in stages:
            domain = domains['open'] + [('stage_id', '=', stage.id)]
            records = leads.search_read(domain, ['name', 'x_tender_code', 'x_submission_deadline'],
                                        limit=25, order='x_submission_deadline asc, id')
            pipeline.append({'id': stage.id, 'name': stage.display_name,
                             'count': leads.search_count(domain), 'records': records,
                             'terminal': stage.x_tender_stage_code in ('won_lost', 'lost')})
        return {
            'counts': counts,
            'stages': pipeline,
        }

    @api.model
    def action_tender_dashboard_move(self, lead_id, stage_id):
        raise UserError(_('Open the tender and use its workflow actions to change stages.'))

    def _write_tender_stage(self, vals):
        """Internal workflow entry point. RPC context values cannot forge the token."""
        return self.with_context(_tender_stage_token=_STAGE_TRANSITION).write(vals)

    def action_tender_next_stage(self):
        self.ensure_one()
        next_codes = {
            'identified': 'registered', 'registered': 'bid_nobid',
            'preparation': 'bid_security_issued', 'bid_security_issued': 'submitted', 'submitted': 'under_evaluation',
        }
        code = next_codes.get(self.stage_id.x_tender_stage_code)
        if self.stage_id.x_tender_stage_code == 'preparation' and not self.x_bid_security_required:
            code = 'submitted'
        if not self.x_is_tender or not code:
            raise UserError(_('Use the relevant tender workflow action for this stage.'))
        stage = self.env['crm.stage'].search([('x_tender_stage_code', '=', code), ('x_is_tender_stage', '=', True)], limit=1)
        if not stage:
            raise UserError(_('The next tender stage is not configured.'))
        self._write_tender_stage({'stage_id': stage.id})
        return True

    @api.model
    def action_tender_dashboard_record(self, lead_id):
        lead = self.search([('id', '=', int(lead_id)), ('x_is_tender', '=', True),
                            ('company_id', 'in', self.env.companies.ids)], limit=1)
        if not lead:
            raise UserError(_('Tender is unavailable.'))
        return {
            'type': 'ir.actions.act_window', 'name': lead.display_name,
            'res_model': 'crm.lead', 'res_id': lead.id, 'view_mode': 'form',
            'views': [(self.env.ref('acme_tender_management.view_crm_lead_tender_form').id, 'form')],
        }

    @api.model
    def action_tender_dashboard_open(self, key, stage_id=False):
        domains = self._tender_dashboard_domains()
        if key not in domains:
            raise UserError(_('Unknown tender dashboard filter.'))
        domain = domains[key]
        if stage_id:
            domain = domain + [('stage_id', '=', int(stage_id))]
        return {
            'type': 'ir.actions.act_window',
            'name': _('Tender Dashboard'),
            'res_model': 'crm.lead',
            'view_mode': 'list,form',
            'views': [(self.env.ref('acme_tender_management.view_crm_lead_tender_tree').id, 'list'),
                      (self.env.ref('acme_tender_management.view_crm_lead_tender_form').id, 'form')],
            'search_view_id': (self.env.ref('acme_tender_management.view_crm_lead_tender_search').id, 'search'),
            'domain': domain,
            'context': dict(self.env.context, active_test=False, default_x_is_tender=True,
                            default_type='opportunity', tender_pipeline_only=True),
        }

    @api.model
    def _read_group_stage_ids(self, stages, domain):
        expanded_stages = super()._read_group_stage_ids(stages, domain)
        if self.env.context.get('tender_pipeline_only'):
            return expanded_stages.filtered('x_is_tender_stage')
        return expanded_stages

    x_is_tender = fields.Boolean(
        string="Is Tender",
        default=False,
        index=True,
        help="Distinguishes tender opportunities from standard commercial sales leads."
    )
    x_tender_code = fields.Char(
        string="Tender Lifecycle Code",
        copy=False,
        readonly=True,
        index=True,
        help="One unique code generated at inception that carries through order, project, and analytic account (LC-11)."
    )
    x_tender_prepared_by_id = fields.Many2one('res.users', string='Tender Prepared By', default=lambda self: self.env.user, readonly=True, copy=False, tracking=True)

    currency_id = fields.Many2one(
        'res.currency',
        string="Tender Currency",
        default=lambda self: self.env.company.currency_id
    )
    x_boq_currency_mode = fields.Selection([
        ('convert_to_etb', 'Convert all cost currencies to ETB'),
        ('keep_original', 'Keep amounts in their entered currencies'),
    ], string='BOQ Currency Handling', default='convert_to_etb', tracking=True,
        help='Choose whether tender totals are shown in ETB or kept grouped by each cost line currency. Exchange rates come from Odoo currency configuration.')

    # Spec Section 5.1: Tender fields on opportunity
    x_tender_number = fields.Char(
        string="Tender Number",
        index=True,
        help="Unique tender identifier issued by client/procuring entity."
    )
    x_issuer_id = fields.Many2one(
        'res.partner',
        string="Procuring Entity / Issuer",
        help="Procuring entity or issuing authority (may differ from the paying client)."
    )
    x_source = fields.Selection([
        ('newspaper', 'Newspaper Announcement'),
        ('portal', 'Public Procurement Portal'),
        ('client_invitation', 'Direct Client Invitation / RFP'),
        ('other', 'Other Channel'),
    ], string="Tender Source")
    x_source_description = fields.Text(string="Tender Source Description")

    x_submission_channel = fields.Selection([
        ('online', 'Electronic / Online Portal'),
        ('physical', 'Physical / Hard Copy Delivery'),
    ], string="Submission Channel", default='physical')

    # Key Deadlines
    x_doc_purchase_deadline = fields.Datetime(string="Document Purchase Deadline")
    x_document_purchase_required = fields.Boolean(string="Document Purchase Required")
    x_completed_deadline_reminders = fields.Json(copy=False, readonly=True, default=dict)
    x_site_visit_date = fields.Datetime(string="Site Visit Date")
    x_site_visit_required = fields.Boolean(string="Site Visit Required", default=False)
    x_site_visit_request_id = fields.Many2one(
        'tender.site.visit.request',
        string="Site Visit Reference Form",
        copy=False,
        readonly=True,
    )
    x_site_visit_state = fields.Selection(
        related='x_site_visit_request_id.state',
        string="Site Visit Approval Status",
        readonly=True,
    )
    x_submission_deadline = fields.Datetime(
        string="Bid Submission Deadline",
        index=True,
        help="Mandatory tender submission date and time."
    )
    x_bid_valid_until = fields.Date(string="Bid Valid Until")
    x_tech_opening_date = fields.Datetime(string="Technical Opening Date")
    x_fin_opening_date = fields.Datetime(string="Financial Opening Date")

    # Bid Security
    x_bid_security_required = fields.Boolean(string="Bid Security Required", default=False)
    x_bid_security_type = fields.Selection([
        ('cpo', 'Cashier Payment Order (CPO)'),
        ('bank_guarantee', 'Bank Guarantee / Bid Bond'),
    ], string="Bid Security Type", default='cpo')
    x_bid_security_amount = fields.Monetary(
        string="Bid Security Amount",
        currency_field='currency_id'
    )
    x_bank_name = fields.Char(string="Issuing Bank Name")
    x_bid_security_bank_id = fields.Many2one('tender.bank', string='Issuing Bank')
    x_bid_security_issue_date = fields.Date(string="Bid Security Issue Date")
    x_expected_return_date = fields.Date(string="Expected Return Date")
    x_bid_security_return_status = fields.Selection([
        ('not_required', 'Not Required'),
        ('open', 'Open (Recovery in Progress)'),
        ('returned', 'Returned (Finance Confirmed)'),
    ], string="Bid Security Recovery Status", default='not_required', tracking=True)
    x_security_age_days = fields.Integer(string='Security Age (Days)', compute='_compute_security_age')
    x_bid_security_recovery_activity_id = fields.Many2one(
        'mail.activity', string='Recovery Activity', compute='_compute_security_recovery_activity')
    x_bid_security_recovery_owner_id = fields.Many2one(
        'res.users', string='Recovery Owner', compute='_compute_security_recovery_activity')
    x_bid_security_return_date = fields.Date(string="Actual Return Date", readonly=True)
    x_bid_security_return_evidence_id = fields.Many2one('ir.attachment', string='Finance Return Evidence', copy=False)
    x_bid_security_delegation_attachment_id = fields.Many2one('ir.attachment', string='Recovery Delegation Letter', copy=False)
    x_bid_security_return_notes = fields.Text(string="Recovery / Refund Notes")
    x_bid_security_approval_id = fields.Many2one('approval.request', string="Bid Security Approval")

    # Joint Venture & Legal
    x_joint_venture_id = fields.Many2one(
        'res.partner',
        string="Joint Venture Partner",
        help="Joint venture partner if bidding as a consortium."
    )
    x_jv_agreement_attachment_id = fields.Many2one('ir.attachment', string="JV Agreement Attachment")

    # Go/No-Go Decision
    x_go_no_go_decision = fields.Selection([
        ('go', 'Go'),
        ('conditional_go', 'Conditional Go'),
        ('no_go', 'No-Go'),
    ], string="Go/No-Go Decision", tracking=True)

    # Final Outcome
    x_outcome_type = fields.Selection([
        ('won', 'Won'),
        ('lost', 'Lost to Competitor'),
        ('no_go', 'No-Go'),
        ('cancelled', 'Cancelled by Tenderer'),
    ], string="Outcome Type", tracking=True)
    x_winner_name = fields.Char(string="Winning Bidder")
    x_winning_price = fields.Monetary(string="Winning Price", currency_field='currency_id')
    x_lost_reason_id = fields.Many2one('crm.lost.reason', string="Lost / Cancellation Reason")

    # Documents & BOQ
    x_tender_source_document_id = fields.Many2one('documents.document', string='Tender Source Document')
    x_documents_folder_id = fields.Many2one('documents.document', string="Tender Dedicated Folder")
    x_signed_package_attachment_id = fields.Many2one('ir.attachment', string='Signed Final Package')
    x_separate_submission_packages = fields.Boolean(string='Separate Technical and Financial Packages')
    x_signed_technical_package_id = fields.Many2one('ir.attachment', string='Signed Technical Package')
    x_signed_financial_package_id = fields.Many2one('ir.attachment', string='Signed Financial Package')
    x_signed_package_checksums = fields.Json(readonly=True, copy=False)
    x_submission_snapshot_ids = fields.One2many('tender.submission.snapshot', 'tender_id', readonly=True)
    x_client_format_used = fields.Boolean(string='Client Format Used')
    x_stock_sourcing_checked = fields.Boolean(string='Stock and Sourcing Checked')
    x_stock_sourcing_notes = fields.Text(string='Stock Availability / Sourcing Notes')
    x_edm_cost_review_user_id = fields.Many2one('res.users', readonly=True, copy=False)
    x_edm_cost_review_signature = fields.Char(readonly=True, copy=False)
    x_dm_pricing_user_id = fields.Many2one('res.users', readonly=True, copy=False)
    x_dm_pricing_signature = fields.Char(readonly=True, copy=False)
    x_signed_package_checksum = fields.Char(readonly=True, copy=False)
    x_signed_package_approved_by_id = fields.Many2one('res.users', string='Signed Package Approver', readonly=True, copy=False)
    x_submission_proof_attachment_id = fields.Many2one('ir.attachment', string="Proof of Submission")
    x_award_letter_attachment_id = fields.Many2one('ir.attachment', string="Award Letter / Official Notification")
    x_signed_contract_attachment_id = fields.Many2one(
        'ir.attachment', string='Signed Contract Scan', copy=False)
    x_boq_reconciliation_note = fields.Text(string="BOQ Reconciliation Note")

    # Computed Flags
    x_library_validity_warning = fields.Boolean(
        string="Library Validity Warning",
        compute='_compute_library_validity_warning',
        store=True
    )
    x_library_warning_message = fields.Char(
        string="Library Warning Message",
        compute='_compute_library_validity_warning',
        store=True
    )
    x_boq_complete = fields.Boolean(
        string="BOQ Cost Complete",
        compute='_compute_boq_complete'
    )

    # Sub-models
    x_assessment_ids = fields.One2many('tender.assessment', 'tender_id', string="Requirement Assessments")
    x_decision_ids = fields.One2many('tender.decision', 'tender_id', string="Go/No-Go Decisions")
    x_checklist_ids = fields.One2many('tender.checklist', 'tender_id', string="Submission Checklist")
    x_opening_tech_id = fields.Many2one('tender.opening.tech', string="Technical Bid Opening Record")
    x_opening_fin_id = fields.Many2one('tender.opening.fin', string="Financial Bid Opening Record")
    x_outcome_id = fields.Many2one('tender.outcome', string="Final Outcome Record")
    x_opening_tech_remarks = fields.Text(related='x_opening_tech_id.remarks', string='Technical Opening Remarks', readonly=False)

    @api.constrains('x_opening_tech_id', 'x_opening_fin_id', 'x_outcome_id')
    def _check_tender_linked_records(self):
        for tender in self:
            for record in (tender.x_opening_tech_id, tender.x_opening_fin_id, tender.x_outcome_id):
                if record and record.tender_id != tender:
                    raise ValidationError(_('Opening and outcome records must belong to the same tender.'))
    x_opening_fin_remarks = fields.Text(related='x_opening_fin_id.remarks', string='Financial Opening Remarks', readonly=False)
    x_outcome_remarks = fields.Text(related='x_outcome_id.remarks', string='Outcome Remarks', readonly=False)
    x_costline_ids = fields.One2many('tender.costline', 'tender_id', string="All BOQ Costlines")
    x_bom_ids = fields.One2many('tender.bom', 'tender_id', string='BOQ BOM / Cost Build-Ups')
    x_tender_order_ids = fields.One2many('sale.order', 'x_tender_id', string="Tender Quotations")
    x_boq_package_ids = fields.One2many('tender.boq.package', 'tender_id', string='BOQ Packages')
    x_selected_boq_package_id = fields.Many2one('tender.boq.package', string='Selected BOQ Package', domain="[('tender_id', '=', id), ('active', '=', True)]")
    x_selected_boq_template_type = fields.Selection(related='x_selected_boq_package_id.template_type', readonly=False)
    x_selected_template_component_ids = fields.One2many(
        related='x_selected_boq_package_id.template_component_ids', readonly=False)
    x_selected_package_boq_line_ids = fields.One2many(
        related='x_selected_boq_package_id.boq_line_ids', string='Selected Package BOQ Lines', readonly=False,
    )
    x_selected_package_costline_ids = fields.One2many(
        related='x_selected_boq_package_id.costline_ids', string='Selected Package Cost Components', readonly=False,
    )
    x_selected_package_bom_ids = fields.One2many(
        related='x_selected_boq_package_id.bom_ids', string='Selected Package BOMs', readonly=True,
    )
    x_selected_package_summary_ids = fields.One2many(
        related='x_selected_boq_package_id.summary_ids', string='Selected Package Summary Bills', readonly=True,
    )
    x_current_boq_order_id = fields.Many2one(
        'sale.order', string="Current Tender Quotation", compute='_compute_current_boq_order_id'
    )
    x_boq_lines_readonly = fields.Boolean(compute='_compute_current_boq_order_id')
    x_show_boq_excel_columns = fields.Boolean(string='Show Excel Columns', default=True, copy=False)
    x_selected_boq_source_table = fields.Html(
        string='BOQ Excel Columns', compute='_compute_selected_boq_source_table', sanitize=False,
    )

    @api.depends('x_show_boq_excel_columns', 'x_selected_boq_package_id', 'x_current_boq_order_id',
                 'x_selected_package_boq_line_ids.x_boq_import_source_data',
                 'x_selected_package_boq_line_ids.x_boq_amount_etb')
    def _compute_selected_boq_source_table(self):
        for lead in self:
            lead.x_selected_boq_source_table = False
            if not lead.x_show_boq_excel_columns or not lead.x_current_boq_order_id:
                continue
            lines = lead.x_current_boq_order_id.order_line.filtered(lambda line: not line.display_type)
            sources = lines._boq_source_columns_by_line(include_formulas=False)
            if not sources:
                continue
            headings = {}
            row_values = {}
            for line in lines:
                values = {}
                for column in sources.get(line.id, []):
                    key = (column.get('column', ''), column.get('heading', ''))
                    value = column.get('value')
                    values[key] = value
                    if key[1] or (value is not None and value != ''):
                        headings.setdefault(key, len(headings))
                row_values[line.id] = values
            if not headings:
                continue
            keys = sorted(headings, key=lambda key: (len(key[0]), key[0], key[1]))
            header = Markup('<th>Bill</th>') + Markup('').join(
                Markup('<th style="white-space:nowrap">%s</th>') % (heading or letter)
                for letter, heading in keys
            ) + Markup('<th style="white-space:nowrap">BOQ Total (ETB)</th>')
            rows = []
            for line in lines:
                values = row_values[line.id]
                cells = [Markup('<td>%s</td>') % (line.x_bill_no or '')]
                for key in keys:
                    value = values.get(key)
                    if not values:
                        heading = key[1].strip().casefold()
                        if heading in ('description', 'item description'):
                            value = line.name
                        elif heading in ('no', 'no.', 'item', 'item no', 'item reference'):
                            value = line.x_item_ref
                        elif heading in ('qty', 'quantity'):
                            value = line.product_uom_qty
                        elif heading in ('unit', 'uom'):
                            value = line.product_uom_id.name
                    cells.append(Markup('<td style="min-width:90px;max-width:420px;vertical-align:top">%s</td>') %
                                 ('' if value is None else str(value)))
                cells.append(Markup('<td style="white-space:nowrap">%s</td>') %
                             (line.currency_etb_id and line.currency_etb_id.round(line.x_boq_amount_etb) or 0))
                rows.append(Markup('<tr>%s</tr>') % Markup('').join(cells))
            lead.x_selected_boq_source_table = Markup(
                '<div style="overflow:auto;max-height:70vh"><table class="table table-sm table-striped" style="width:max-content;min-width:100%%">'
                '<thead><tr>%s</tr></thead><tbody>%s</tbody></table></div>'
            ) % (header, Markup('').join(rows))
    x_boq_line_ids = fields.One2many(
        'sale.order.line', 'x_tender_id', string="BoQ Lines"
    )

    # Counters
    x_quotation_count = fields.Integer(string="Tender Quotations Count", compute='_compute_quotation_count')
    x_checklist_progress = fields.Float(string="Checklist Progress %", compute='_compute_checklist_progress')
    x_can_request_bid_security = fields.Boolean(compute='_compute_tender_action_permissions')
    x_can_issue_bid_security = fields.Boolean(compute='_compute_tender_action_permissions')
    x_can_finalize_tender_outcome = fields.Boolean(compute='_compute_tender_action_permissions')
    x_can_close_no_bid = fields.Boolean(compute='_compute_tender_action_permissions')
    x_is_tender_admin_override = fields.Boolean(compute='_compute_tender_action_permissions')

    @api.depends_context('uid')
    @api.depends('company_id', 'company_id.tender_employee_ids', 'company_id.tender_employee_ids.job_id', 'company_id.tender_employee_ids.user_id', 'stage_id', 'x_go_no_go_decision', 'x_decision_ids.state', 'x_decision_ids.decision', 'x_decision_ids.authorized_by_id', 'x_bid_security_required', 'x_bid_security_approval_id', 'x_bid_security_approval_id.request_status')
    def _compute_tender_action_permissions(self):
        user = self.env.user
        is_admin = self.env.is_superuser() or user._is_admin() or user.has_group('acme_tender_management.group_tender_manager')
        is_tender_user = user.has_group('acme_tender_management.group_tender_user')
        for tender in self:
            stage = tender.stage_id.x_tender_stage_code
            tender.x_is_tender_admin_override = is_admin
            tender.x_can_request_bid_security = bool(
                tender.x_is_tender and (is_admin or (
                    is_tender_user and stage == 'preparation' and tender.x_bid_security_required
                    and not tender.x_bid_security_approval_id
                ))
            )
            tender.x_can_issue_bid_security = bool(
                tender.x_is_tender and tender.x_bid_security_required and (is_admin or (
                    is_tender_user and stage == 'preparation'
                    and (not tender.x_bid_security_required or tender._has_valid_bid_security_approval())
                ))
            )
            tender.x_can_finalize_tender_outcome = bool(is_admin or (user.has_group('acme_tender_management.group_tender_approver') and tender.company_id._get_tender_role_user('gm', required=False) == user))
            no_go = tender.x_decision_ids.filtered(lambda d: d.state == 'approved' and d.decision == 'no_go' and d.authorized_by_id == user)
            tender.x_can_close_no_bid = bool(tender.stage_id.x_tender_stage_code == 'bid_nobid' and tender.x_go_no_go_decision == 'no_go' and (is_admin or no_go))

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get('x_is_tender') or self.env.context.get('default_x_is_tender'):
                if not (self.env.is_superuser() or self.env.user._is_admin() or self.env.user.has_group('acme_tender_management.group_tender_manager') or self.env.user.has_group('acme_tender_management.group_tender_user')):
                    raise UserError(_('Only the Sales Engineer/Tender User can register a tender.'))
                vals['x_is_tender'] = True
                if not (self.env.is_superuser() or self.env.user._is_admin() or self.env.user.has_group('acme_tender_management.group_tender_manager')):
                    vals['x_tender_prepared_by_id'] = self.env.user.id
                    vals.update({
                        'x_go_no_go_decision': False,
                        'x_outcome_type': False,
                        'x_outcome_id': False,
                        'x_winner_name': False,
                        'x_winning_price': False,
                        'x_lost_reason_id': False,
                        'x_award_letter_attachment_id': False,
                        'x_bid_security_approval_id': False,
                        'x_bid_security_return_date': False,
                        'x_bid_security_return_status': 'open' if vals.get('x_bid_security_required') else 'not_required',
                    })
                if not vals.get('x_tender_code'):
                    vals['x_tender_code'] = self.env['ir.sequence'].next_by_code('acme.tender.code') or '/'
                # Assign to Tenders sales team if available
                tenders_team = self.env.ref('acme_tender_management.crm_team_tenders', raise_if_not_found=False)
                if tenders_team and not vals.get('team_id'):
                    vals['team_id'] = tenders_team.id
                # Assign initial stage Identified if not specified
                if not vals.get('stage_id'):
                    stage_id = self.env.ref('acme_tender_management.stage_tender_identified', raise_if_not_found=False)
                    if stage_id:
                        vals['stage_id'] = stage_id.id
                elif not (self.env.is_superuser() or self.env.user._is_admin() or self.env.user.has_group('acme_tender_management.group_tender_manager')):
                    stage_id = self.env.ref('acme_tender_management.stage_tender_identified', raise_if_not_found=False)
                    if stage_id:
                        vals['stage_id'] = stage_id.id
                # Set initial return status
                if vals.get('x_bid_security_required') and not vals.get('x_bid_security_return_status'):
                    vals['x_bid_security_return_status'] = 'open'
        leads = super().create(vals_list)
        for lead in leads.filtered(lambda l: l.x_is_tender):
            # Auto-create tender documents folder
            lead._auto_create_tender_folder()
        return leads

    def write(self, vals):
        is_admin = self.env.is_superuser() or self.env.user._is_admin() or self.env.user.has_group('acme_tender_management.group_tender_manager')
        tenders = self.filtered('x_is_tender')
        preparation_fields = {
            'x_tender_number', 'x_issuer_id', 'x_source', 'x_source_description', 'x_submission_channel', 'x_tender_source_document_id',
            'x_doc_purchase_deadline', 'x_document_purchase_required', 'x_site_visit_date', 'x_site_visit_required',
            'x_submission_deadline', 'x_bid_valid_until', 'x_tech_opening_date', 'x_fin_opening_date',
            'x_bid_security_required', 'x_bid_security_type', 'x_bid_security_amount',
            'x_boq_vat_rate',
            'x_bank_name', 'x_bid_security_bank_id', 'x_bid_security_issue_date', 'x_expected_return_date',
            'x_boq_currency_mode',
            'x_joint_venture_id', 'x_jv_agreement_attachment_id', 'x_submission_proof_attachment_id', 'x_signed_package_attachment_id',
            'x_separate_submission_packages', 'x_signed_technical_package_id', 'x_signed_financial_package_id',
            'x_boq_reconciliation_note', 'x_client_format_used', 'x_stock_sourcing_checked', 'x_stock_sourcing_notes',
        }
        finance_fields = {'x_bid_security_return_status', 'x_bid_security_return_date', 'x_bid_security_return_notes', 'x_bid_security_return_evidence_id', 'x_bid_security_delegation_attachment_id'}
        outcome_fields = {'x_winner_name', 'x_winning_price', 'x_lost_reason_id', 'x_outcome_id', 'x_award_letter_attachment_id'}
        if 'x_completed_deadline_reminders' in vals and not self.env.su:
            raise UserError(_('Deadline completion is recorded by the activity workflow.'))
        if 'x_bid_security_approval_id' in vals and tenders and not is_admin:
            raise UserError(_('Bid security approval links can only be set by the bid security request action.'))
        if 'x_tender_prepared_by_id' in vals and not is_admin:
            raise UserError(_('The original tender preparer is an immutable audit field.'))
        if 'user_id' in vals and tenders and not is_admin:
            raise UserError(_('Only a Tender Administrator can reassign the tender owner.'))
        is_bank_only_update = 'x_bid_security_bank_id' in vals and set(vals).issubset({'x_bid_security_bank_id'})
        if preparation_fields.intersection(vals) and tenders and not is_admin and not is_bank_only_update:
            if not self.env.user.has_group('acme_tender_management.group_tender_user'):
                raise UserError(_('Only the Sales Engineer/Tender User can edit tender preparation information.'))
            for tender in tenders:
                if tender.stage_id.x_tender_stage_code in ('submitted', 'under_evaluation', 'won_lost', 'lost'):
                    raise UserError(_('Tender preparation information is locked after submission.'))
                if tender.x_bid_security_approval_id and {
                    'x_bid_security_required', 'x_bid_security_type', 'x_bid_security_amount', 'x_bank_name',
                    'x_bid_security_issue_date', 'x_expected_return_date',
                }.intersection(vals):
                    raise UserError(_('Bid security details are locked after an approval request is submitted. Cancel the request before changing them.'))
        if 'x_bid_security_bank_id' in vals and tenders and not is_admin:
            for tender in tenders:
                request = tender.x_bid_security_approval_id.sudo()
                if not request:
                    if not self.env.user.has_group('acme_tender_management.group_tender_user'):
                        raise UserError(_('Only a Sales Engineer/Tender User can edit the issuing bank before approval is submitted.'))
                    continue
                role = tender._required_bid_security_role()
                final_approver = tender.company_id._get_tender_role_user(role, required=False)
                prior_approval = request.approver_ids.filtered(
                    lambda line: line.status == 'approved' and line.user_id != final_approver
                )
                if (request.request_status != 'pending'
                        or self.env.user != final_approver or not prior_approval):
                    raise UserError(_('Only the configured second approver can change the issuing bank after the first approval.'))
            vals = dict(vals)
            bank = self.env['tender.bank'].browse(vals['x_bid_security_bank_id']).exists()
            vals['x_bank_name'] = bank.name if bank else False
        if finance_fields.intersection(vals) and tenders and not is_admin:
            if not self.env.user.has_group('acme_tender_management.group_tender_finance') or {'x_bid_security_return_status', 'x_bid_security_return_date'}.intersection(vals):
                raise UserError(_('Bid security return status can only be recorded through the Finance action.'))
        if outcome_fields.intersection(vals) and tenders and not is_admin:
            if not self.env.user.has_group('acme_tender_management.group_tender_approver') or any(t.company_id._get_tender_role_user('gm', required=False) != self.env.user for t in tenders):
                raise UserError(_('Only the configured GM can update final outcome information.'))
        if 'x_bid_security_return_status' in vals and tenders:
            raise UserError(_('Bid security recovery status can only be changed through the Finance action.'))
        if 'x_is_tender' in vals and not is_admin:
            converting = any(not t.x_is_tender for t in self) and bool(vals['x_is_tender'])
            if converting:
                if not self.env.user.has_group('acme_tender_management.group_tender_user'):
                    raise UserError(_('Only the Sales Engineer/Tender User can register an opportunity as a tender.'))
                protected_on_convert = {'x_go_no_go_decision', 'x_outcome_type', 'x_outcome_id', 'x_bid_security_approval_id'}
                if protected_on_convert.intersection(vals):
                    raise UserError(_('Workflow decisions cannot be supplied while converting an opportunity into a tender.'))
                vals = dict(vals)
                vals['stage_id'] = self.env.ref('acme_tender_management.stage_tender_identified').id
                vals.update({
                    'x_go_no_go_decision': False,
                    'x_outcome_type': False,
                    'x_outcome_id': False,
                    'x_bid_security_approval_id': False,
                })
            if any(t.x_is_tender for t in self) and not vals['x_is_tender']:
                raise UserError(_('Only a Tender Administrator can remove tender classification.'))
        if 'x_go_no_go_decision' in vals and tenders and not is_admin:
            for tender in tenders:
                if not tender.x_decision_ids.filtered(lambda d: d.state == 'approved' and d.decision == vals['x_go_no_go_decision'] and d.authorized_by_id == self.env.user):
                    raise UserError(_('Go/No-Go decisions can only be recorded by the user who authorized the reviewed decision.'))
        if 'x_outcome_type' in vals and tenders and not is_admin:
            if not vals.get('stage_id') or self.env['crm.stage'].browse(vals['stage_id']).x_tender_stage_code not in ('won_lost', 'lost'):
                raise UserError(_('A tender outcome can only be recorded as part of the final authorized stage transition.'))
            if vals.get('x_outcome_type') == 'no_go':
                if any(not t.x_decision_ids.filtered(lambda d: d.state == 'approved' and d.decision == 'no_go' and d.authorized_by_id == self.env.user) for t in tenders):
                    raise UserError(_('No-Bid closure requires an approved No-Go decision authorized by this user.'))
            elif not self.env.user.has_group('acme_tender_management.group_tender_approver') or any(t.company_id._get_tender_role_user('gm') != self.env.user for t in tenders):
                raise UserError(_('Only the configured GM can finalize this tender outcome.'))
        if 'stage_id' in vals and tenders and any(t.stage_id.id != vals['stage_id'] for t in tenders):
            if self.env.context.get('_tender_stage_token') is not _STAGE_TRANSITION:
                raise UserError(_('Direct tender stage changes are disabled. Use the tender workflow actions.'))
        if {'x_edm_cost_review_user_id', 'x_edm_cost_review_signature', 'x_dm_pricing_user_id',
            'x_dm_pricing_signature'}.intersection(vals) and tenders:
            raise UserError(_('Cost review and pricing approval must use their workflow actions.'))
        # Signed package approval is recorded by its dedicated action.
        if {'x_signed_package_approved_by_id', 'x_signed_package_checksum', 'x_signed_package_checksums'}.intersection(vals) and tenders:
            raise UserError(_('Use the signed package approval action.'))
        if {'x_signed_package_attachment_id', 'x_separate_submission_packages', 'x_signed_technical_package_id',
            'x_signed_financial_package_id'}.intersection(vals) and tenders:
            super(CrmLead, tenders).write({'x_signed_package_approved_by_id': False,
                                          'x_signed_package_checksum': False, 'x_signed_package_checksums': False})
        # Only the system-admin Stage Exception action can bypass stage gates.
        admin_stage_override = (
            self.env.context.get('_tender_admin_stage_override') is _ADMIN_STAGE_OVERRIDE
            and (self.env.is_superuser() or self.env.user._is_admin())
        )
        if 'stage_id' in vals and tenders and not admin_stage_override:
            target_stage = self.env['crm.stage'].browse(vals['stage_id'])
            for tender in self.filtered(lambda l: l.x_is_tender):
                stage_code = target_stage.x_tender_stage_code
                current = tender.stage_id.x_tender_stage_code
                order = ['identified', 'registered', 'bid_nobid', 'preparation', 'bid_security_issued', 'submitted', 'under_evaluation', 'won_lost']
                if stage_code == 'under_evaluation' and not tender.x_submission_snapshot_ids:
                    raise UserError(_('Record the validated submission before entering evaluation.'))
                if True:
                    no_go_close = (
                        current == 'bid_nobid' and stage_code in ('won_lost', 'lost')
                        and (vals.get('x_outcome_type') == 'no_go' or tender.x_outcome_type == 'no_go')
                        and bool(tender.x_decision_ids.filtered(lambda d: d.state == 'approved' and d.decision == 'no_go' and d.authorized_by_id == self.env.user))
                    )
                    lost_close = stage_code == 'lost' and bool(tender.x_lost_reason_id or tender.x_outcome_id.lost_reason_id)
                    no_security_skip = current == 'preparation' and stage_code == 'submitted' and not tender.x_bid_security_required
                    if self.env.context.get('_tender_exception_token') is not _STAGE_EXCEPTION and not no_go_close and not lost_close and not no_security_skip and (current not in order or stage_code not in order or order.index(stage_code) != order.index(current) + 1):
                        raise UserError(_("Tender stages must be completed in sequence. Current stage: %s.", tender.stage_id.name))
                    if stage_code in ('won_lost', 'lost'):
                        if no_go_close:
                            pass
                        else:
                            is_configured_gm = self.env.user.has_group('acme_tender_management.group_tender_approver') and tender.company_id._get_tender_role_user('gm') == self.env.user
                            if not (is_configured_gm or is_admin):
                                raise UserError(_('Only the configured GM with Tender / Approver access can finalize the tender outcome.'))
                    elif not (is_admin or self.env.context.get('_tender_exception_token') is _STAGE_EXCEPTION
                              or self.env.user.has_group('acme_tender_management.group_tender_user')
                              or (stage_code == 'preparation' and tender.x_decision_ids.filtered(
                                  lambda d: d.state == 'approved' and d.authorized_by_id == self.env.user))):
                        raise UserError(_("Only the Sales Engineer/Tender User can advance the tender pipeline."))

                if stage_code == 'bid_nobid':
                    if not tender._has_tender_source_document() or not tender.x_assessment_ids:
                        raise UserError(_('Store the tender document and open a requirement assessment first.'))

                # Stage 4: Preparation requires approved Go/No-Go decision
                if stage_code == 'preparation':
                    if not tender.x_stock_sourcing_checked or not (tender.x_stock_sourcing_notes or '').strip():
                        raise UserError(_('Record stock availability and sourcing checks before Preparation.'))
                    decision = tender.x_decision_ids.filtered(lambda d: d.state == 'approved')[:1]
                    if not decision or decision.decision not in ('go', 'conditional_go'):
                        raise UserError(_(
                            "Cannot advance to 'Preparation' without an authorized Go or Conditional Go decision! "
                            "Please create and authorize a Decision record in stage 'Bid/No-Bid'."
                        ))

                    if decision.decision == 'conditional_go' and (
                            not (decision.reasons or '').strip() or not decision.condition_ids
                            or any(not c.owner_id for c in decision.condition_ids)):
                        raise UserError(_('Conditional Go requires reasons, conditions and assigned owners.'))
                    failures = tender.x_assessment_ids.filtered(lambda a: a.is_mandatory and (
                        a.failure_type == 'mandatory_failure' or a.assessment == 'does_not_meet'))
                    if failures and not (decision.decision == 'conditional_go' and decision.accepted_assessment_ids >= failures):
                        raise UserError(_('Resolve mandatory failures or explicitly accept each in the authorized Conditional Go.'))

                if stage_code == 'registered':
                    missing = []
                    if not tender.partner_id:
                        missing.append(_('Customer'))
                    if not tender.x_tender_number:
                        missing.append(_('Tender Number'))
                    if not tender.x_issuer_id:
                        missing.append(_('Procuring Entity / Issuer'))
                    if not tender.x_source or (tender.x_source == 'other' and not tender.x_source_description):
                        missing.append(_('Tender Source / Description'))
                    if not tender._has_tender_source_document():
                        missing.append(_('Tender document in the tender folder'))
                    purchases = self.env['tender.document.purchase.request'].sudo().search([('lead_id', '=', tender.id)])
                    if (tender.x_document_purchase_required or purchases) and not purchases.filtered(lambda r: r.state == 'approved'):
                        missing.append(_('Approved document purchase request'))
                    elif (tender.x_document_purchase_required or purchases) and not any(r._is_payment_confirmed() for r in purchases):
                        missing.append(_('Posted vendor bill for the document purchase'))
                    if not tender.x_submission_deadline:
                        missing.append(_('Submission Deadline'))
                    if missing:
                        raise UserError(_('Cannot register this tender. Complete: %s.', ', '.join(missing)))

                # Stage 5: Bid security issued requires bid security details
                if stage_code == 'bid_security_issued':
                    if not tender.x_bid_security_required:
                        raise UserError(_('Skip bid security issuance when security is not required.'))
                    if tender.x_site_visit_required and tender.x_site_visit_state != 'approved':
                        raise UserError(_('Approve the required site visit before issuing bid security.'))
                    if tender.x_bid_security_required and (not tender._has_valid_bid_security_approval() or not (
                            tender.x_bid_security_type and tender.x_bid_security_amount > 0 and tender.x_bank_name
                            and tender.x_bid_security_issue_date and tender.x_expected_return_date)):
                        raise UserError(_(
                            "Cannot advance to 'Bid security issued': Bid security amount and issuing bank must be recorded."
                        ))

                # Stage 6: Submitted requires approved mandatory checklist and proof of submission
                if stage_code == 'submitted':
                    if tender.x_bid_security_required and not tender._has_valid_bid_security_approval():
                        raise UserError(_("Cannot submit: required bid security approval is missing."))
                    skip_cost_checks = self.env.is_superuser() or self.env.user._is_admin()
                    if not skip_cost_checks:
                        tender.sudo()._sync_bill_summaries()
                        tender._check_summary_reconciliation()
                    if not skip_cost_checks:
                        packages = tender.x_boq_package_ids.filtered(lambda package: package.active and package.state != 'cancelled')
                        empty_packages = packages.filtered(lambda package: not package.current_order_id)
                        if empty_packages and not skip_cost_checks:
                            raise ValidationError(_('Every active BOQ package needs its own quotation before submission: %s') % ', '.join(empty_packages.mapped('display_name')))
                        quote_orders = packages.mapped('current_order_id') if packages else tender._get_boq_order_for_summary()
                        if not quote_orders and not skip_cost_checks:
                            raise ValidationError(_('BOQ validation failed before submission: no active BOQ package or tender quotation exists.'))
                        approval_errors = []
                        for boq_order in quote_orders:
                            label = boq_order.x_tender_boq_package_id.display_name if boq_order.x_tender_boq_package_id else boq_order.display_name
                            boq_errors = boq_order._tender_boq_validation_errors()
                            if boq_errors:
                                approval_errors.extend(_('%s: %s') % (label, error) for error in boq_errors)
                        if approval_errors and not skip_cost_checks:
                            raise UserError(_('Cannot submit. Review these BOQ package requirements:\n• %s') % '\n• '.join(approval_errors))
                        role = tender._required_tender_amount_approval_role()
                        if not skip_cost_checks and (not tender.x_tender_approval_is_valid or tender.x_tender_approval_role != role
                                or not tender.company_id._is_tender_approval_actor(tender.x_tender_approval_user_id, role)):
                            raise UserError(_('Cannot submit. The current total of all active BOQ package revisions needs one valid consolidated approval from the configured %s.', role.upper()))
                        signature = tender._tender_amount_approval_signature()
                        if not skip_cost_checks and (not tender.company_id._is_tender_approval_actor(tender.x_edm_cost_review_user_id, 'edm')
                                or tender.x_edm_cost_review_signature != signature
                                or not tender.company_id._is_tender_approval_actor(tender.x_dm_pricing_user_id, 'dm')
                                or tender.x_dm_pricing_signature != signature):
                            raise UserError(_('Current cost build-up requires EDM technical review and DM pricing approval.'))
                    if tender.x_site_visit_required:
                        visit = tender.x_site_visit_request_id
                        if (visit.state != 'approved' or not visit.completed_date or not visit.report_attachment_id
                                or visit.completed_date > fields.Date.to_date(tender.x_submission_deadline)):
                            raise UserError(_('Complete the required site visit before the deadline and attach its report.'))
                    tender._check_submission_checklist_approval()
                    if tender.x_client_format_used and not (tender.x_boq_reconciliation_note or '').strip():
                        raise UserError(_('Reconcile the client-format BOQ before submission.'))
                    if not tender._signed_packages_approved():
                        raise UserError(_('Attach and approve the signed final package before submission.'))
                    if not tender.x_submission_proof_attachment_id:
                        raise UserError(_(
                            "Cannot advance to 'Submitted': Proof of bid submission or final submitted package must be attached!"
                        ))

                # Stage 8: Won/Lost requires outcome record
                if stage_code in ('won_lost', 'lost'):
                    outcome_id = vals.get('x_outcome_id') or tender.x_outcome_id.id
                    outcome = self.env['tender.outcome'].browse(outcome_id) if outcome_id else self.env['tender.outcome']
                    outcome_type = vals.get('x_outcome_type') or tender.x_outcome_type or outcome.outcome_type
                    if stage_code == 'lost' and outcome_type not in ('lost', 'cancelled', 'no_go'):
                        raise UserError(_('Record a lost outcome before moving to Lost.'))
                    if not is_admin and (not self.env.user.has_group('acme_tender_management.group_tender_approver') or tender.company_id._get_tender_role_user('gm', required=False) != self.env.user):
                        raise UserError(_("Only an authorized manager can finalize a tender outcome."))
                    if not outcome_type and not outcome_id:
                        raise UserError(_(
                            "Cannot close tender in 'Won / Lost' stage without recording the outcome type and Final Outcome record."
                        ))
                    if outcome_type == 'won' and not (tender.x_award_letter_attachment_id or outcome.award_letter_attachment_id):
                        raise UserError(_("A tender award letter or completed award record is required before marking Won."))
                    if outcome_type == 'won' and not tender._current_tender_quotation_orders().filtered(
                            lambda order: order.state in ('sale', 'done')):
                        raise UserError(_('Confirm the related tender order before recording Won.'))
                    if outcome_type in ('lost', 'cancelled') and not (tender.x_lost_reason_id or outcome.lost_reason_id):
                        raise UserError(_("Select a Lost Reason before finalizing this tender as Lost."))

        result = super().write(vals)
        if 'x_bid_security_bank_id' in vals:
            for tender in tenders:
                request = tender.x_bid_security_approval_id.sudo()
                if request and request.x_tender_card_type in ('cpo', 'bank_guarantee'):
                    request.write({'x_tender_card_bank': tender.x_bid_security_bank_id.name or tender.x_bank_name})
                    request.message_post(body=_('Issuing bank updated to %s.', tender.x_bank_name or _('Not set')))
        if tenders and ({'x_outcome_type', 'x_winner_name', 'x_winning_price',
                         'x_lost_reason_id', 'x_award_letter_attachment_id'} & vals.keys()):
            for tender in tenders.filtered('x_outcome_type'):
                tender._ensure_final_outcome()
        if 'stage_id' in vals and self.env.context.get('_tender_stage_token') is _STAGE_TRANSITION:
            for tender in tenders:
                code = tender.stage_id.x_tender_stage_code
                for warning in tender._tender_stage_warnings(code):
                    tender.message_post(body=warning)
                if code == 'submitted' and not admin_stage_override:
                    tender._snapshot_submission()
        if 'x_boq_vat_rate' in vals:
            for tender in tenders:
                orders = tender._current_tender_quotation_orders()
                orders._apply_tender_vat_to_lines()
                tender._sync_bill_summaries()
                orders._invalidate_tender_quotation_approval()
        return result

    @api.depends('x_bid_security_issue_date')
    def _compute_security_age(self):
        today = fields.Date.context_today(self)
        for tender in self:
            tender.x_security_age_days = max(0, (today - tender.x_bid_security_issue_date).days) if tender.x_bid_security_issue_date else 0

    @api.depends('activity_ids.summary', 'activity_ids.user_id')
    def _compute_security_recovery_activity(self):
        for tender in self:
            activity = tender.activity_ids.filtered(
                lambda a: (a.summary or '').startswith('Bid Security Recovery Tracking:')
            )[:1]
            tender.x_bid_security_recovery_activity_id = activity
            tender.x_bid_security_recovery_owner_id = activity.user_id

    def _has_tender_source_document(self):
        self.ensure_one()
        if not self.x_documents_folder_id or not self.x_tender_source_document_id:
            return False
        return bool(self.env['documents.document'].sudo().search_count([
            ('id', '=', self.x_tender_source_document_id.id),
            ('folder_id', 'child_of', self.x_documents_folder_id.id),
            ('type', '=', 'binary'), ('active', '=', True)]))

    def _tender_stage_warnings(self, code):
        self.ensure_one()
        now = fields.Datetime.now()
        warnings = []
        if code == 'registered' and self.x_doc_purchase_deadline and self.x_doc_purchase_deadline <= now + timedelta(days=3):
            warnings.append(_('Document purchase deadline is near or has passed.'))
        if code == 'bid_nobid' and self.x_submission_deadline and self.x_submission_deadline <= now + timedelta(days=7):
            warnings.append(_('Submission deadline is near or has passed.'))
        if code == 'preparation' and self.x_assessment_ids.filtered(lambda a: a.failure_type == 'manageable_risk' and a.status != 'cleared'):
            warnings.append(_('Manageable assessment risks remain open.'))
        if code == 'bid_security_issued' and not self._get_boq_order_for_summary():
            warnings.append(_('BOQ has not been imported.'))
        if code == 'submitted' and (self.x_library_validity_warning or self.x_checklist_ids.filtered(
                lambda c: not c.is_mandatory and c.review_status != 'approved')):
            warnings.append(_('Library validity or optional checklist items need review.'))
        if code == 'under_evaluation':
            for date, record, label in [(self.x_tech_opening_date, self.x_opening_tech_id, _('Technical opening report')),
                                        (self.x_fin_opening_date, self.x_opening_fin_id, _('Financial opening report'))]:
                if date and date <= now and not record:
                    warnings.append(_('%s is missing.', label))
        if code == 'lost' and (not self.x_winner_name or not self.x_winning_price or self.x_bid_security_return_status == 'open'):
            warnings.append(_('Winner, winning price or security recovery may still be outstanding.'))
        return warnings

    def _record_cost_review(self, role):
        self.ensure_one()
        if self.stage_id.x_tender_stage_code not in ('preparation', 'bid_security_issued'):
            raise UserError(_('Cost review is available during Preparation and Bid Security Issued.'))
        user = self.env.user
        system_admin = self.env.is_superuser() or user._is_admin()
        group = 'acme_tender_management.group_tender_reviewer' if role == 'edm' else 'acme_tender_management.group_tender_approver'
        if not system_admin and (not user.has_group(group) or self.company_id._get_tender_role_user(role, required=False) != user):
            raise UserError(_('Only the configured %s can perform this review.', role.upper()))
        if not system_admin and user == (self.x_tender_prepared_by_id or self.user_id):
            raise UserError(_('The tender preparer cannot review their own pricing.'))
        if not system_admin and role == 'dm' and (not self.x_edm_cost_review_user_id
                or not self.company_id._is_tender_approval_actor(self.x_edm_cost_review_user_id, 'edm')
                or self.x_edm_cost_review_signature != self._tender_amount_approval_signature()):
            raise UserError(_('The EDM must review the current cost build-up before DM pricing approval.'))
        orders = self._current_tender_quotation_orders()
        errors = [error for order in orders for error in order._tender_boq_validation_errors()]
        for order in orders:
            for line in order.order_line.filtered(lambda line: not line.display_type):
                if not line.x_cost_built:
                    errors.append(_('Missing cost build-up: %s', line.name))
                for cost in line.x_costline_ids:
                    if cost.status != 'cleared':
                        errors.append(_('Review component price: %s', cost.description))
                    if cost.source_of_rate == 'rfq' and not cost.supplier_offer_id:
                        errors.append(_('Missing supplier RFQ: %s', cost.description))
                    if cost.source_of_rate == 'earlier_tender' and not cost.earlier_tender_costline_id:
                        errors.append(_('Missing historical cost reference: %s', cost.description))
                    if cost.is_stock_component and cost.source_of_rate == 'vendor_pricelist' and not cost.vendor_priceinfo_id:
                        errors.append(_('Missing vendor price reference: %s', cost.description))
        if not system_admin:
            self._check_summary_reconciliation()
            if not orders or errors:
                raise UserError(_('Complete all current BOQ cost build-ups before review. %s', '; '.join(errors)))
        prefix = 'x_edm_cost_review' if role == 'edm' else 'x_dm_pricing'
        super(CrmLead, self.sudo()).write({prefix + '_user_id': user.id,
                                   prefix + '_signature': self._tender_amount_approval_signature()})
        if system_admin:
            self.sudo().message_post(body=_('%s cost review recorded by system administrator %s using the validation override. Unresolved cost checks: %s.',
                                          role.upper(), user.name, len(errors)))
        else:
            self.sudo().message_post(body=_('%s cost review recorded by %s.', role.upper(), user.name))
        return True

    def _request_tender_lead_approval(self, kind):
        self.ensure_one()
        company = self.company_id
        if kind == 'pricing' and (not self.x_edm_cost_review_user_id
                or not company._is_tender_approval_actor(self.x_edm_cost_review_user_id, 'edm')
                or self.x_edm_cost_review_signature != self._tender_amount_approval_signature()):
            raise UserError(_('The EDM must review the current cost build-up before DM pricing approval.'))
        role = self._required_tender_amount_approval_role() if kind == 'final_amount' else (
            'edm' if kind == 'cost_review' else 'dm')
        users = company._get_tender_role_user(role, required=False)
        if kind == 'signoff':
            users |= company._get_tender_role_user('dgm', required=False)
        if not users:
            raise UserError(_('Configure the tender approver for %s.', role.upper()))
        signature = self._tender_amount_approval_signature() if kind != 'signoff' else repr(
            [(key, attachment.id, attachment.checksum) for key, attachment in self._signed_submission_files()])
        Request = self.env['approval.request'].sudo().with_company(company)
        existing = Request.search([('x_tender_card_tender_id', '=', self.id),
            ('x_tender_card_type', '=', kind), ('request_status', 'in', ('pending', 'approved'))])
        same = existing.filtered(lambda r: r.x_tender_card_signature == signature)[:1]
        if same:
            return same.action_open_tender_card()
        for old in existing.filtered(lambda r: r.request_status == 'pending'):
            old.action_cancel()
        category = self.env.ref('acme_tender_management.approval_cat_tender_package_signoff'
            if kind == 'signoff' else 'acme_tender_management.approval_cat_tender_pricing_basis')
        owner = self.x_tender_prepared_by_id or self.user_id or self.env.user
        request = Request.create({
            'name': _('%s: %s', dict(Request._fields['x_tender_card_type'].selection)[kind], self.display_name),
            'category_id': category.id, 'company_id': company.id, 'request_owner_id': owner.id,
            'x_tender_card_type': kind, 'x_tender_card_tender_id': self.id,
            'x_tender_card_currency_id': self.currency_id.id,
            'x_tender_card_amount': self._tender_amount_to_approve(),
            'amount': self._tender_amount_to_approve(),
            'x_tender_card_reference': self.x_tender_code or self.name,
            'reference': self.x_tender_code or self.name,
            'x_tender_card_signature': signature,
            'approver_ids': [(0, 0, {'user_id': user.id, 'required': False}) for user in users],
        })
        if kind == 'signoff':
            for key, attachment in self._signed_submission_files():
                if not attachment or not attachment.checksum:
                    raise UserError(_('Attach the signed package before requesting approval.'))
                attachment.sudo().copy({'res_model': 'approval.request', 'res_id': request.id})
        else:
            import base64
            self.env['ir.attachment'].sudo().create({
                'name': 'Tender-pricing-reference.txt', 'res_model': 'approval.request', 'res_id': request.id,
                'type': 'binary', 'datas': base64.b64encode(('%s\n%s' % (self.display_name, signature)).encode()),
            })
        request.action_confirm()
        return request.action_open_tender_card()

    def action_review_tender_cost(self):
        if self.env.is_superuser() or self.env.user._is_admin():
            return self._record_cost_review('edm')
        if not self.env.su:
            return self._request_tender_lead_approval('cost_review')
        return self._record_cost_review('edm')

    def action_approve_tender_pricing(self):
        if self.env.is_superuser() or self.env.user._is_admin():
            return self._record_cost_review('dm')
        if not self.env.su:
            return self._request_tender_lead_approval('pricing')
        return self._record_cost_review('dm')

    def _signed_submission_files(self):
        self.ensure_one()
        if self.x_separate_submission_packages:
            return [('technical', self.x_signed_technical_package_id), ('financial', self.x_signed_financial_package_id)]
        return [('final', self.x_signed_package_attachment_id)]

    def _signed_packages_approved(self):
        self.ensure_one()
        files = self._signed_submission_files()
        if not self.x_signed_package_approved_by_id or any(not attachment or not attachment.checksum for _, attachment in files):
            return False
        if len({attachment.id for _, attachment in files}) != len(files):
            return False
        checksums = {key: attachment.checksum for key, attachment in files}
        if self.x_signed_package_checksums:
            return self.x_signed_package_checksums == checksums
        return not self.x_separate_submission_packages and self.x_signed_package_checksum == checksums['final']

    def action_approve_signed_package(self):
        if not self.env.su:
            return self._request_tender_lead_approval('signoff')
        self.ensure_one()
        user = self.env.user
        roles = ('dm', 'dgm')
        if not (self.env.is_superuser() or user._is_admin()) and (
                not user.has_group('acme_tender_management.group_tender_approver') or not any(
                    self.company_id._get_tender_role_user(role, required=False) == user for role in roles)):
            raise UserError(_('Only the configured DM or DGM can approve the signed package.'))
        files = self._signed_submission_files()
        if (any(not attachment or not attachment.checksum for _, attachment in files)
                or len({attachment.id for _, attachment in files}) != len(files)
                or self.stage_id.x_tender_stage_code in ('submitted', 'under_evaluation', 'won_lost', 'lost')):
            raise UserError(_('Attach the signed package before approving it.'))
        super(CrmLead, self.sudo()).write({'x_signed_package_approved_by_id': user.id,
                                  'x_signed_package_checksum': self.x_signed_package_attachment_id.checksum if not self.x_separate_submission_packages else False,
                                  'x_signed_package_checksums': {key: attachment.checksum for key, attachment in files}})
        self.sudo().message_post(body=_('Signed final package approved by %s.', user.name))
        return True

    def _snapshot_submission(self):
        self.ensure_one()
        Snapshot = self.env['tender.submission.snapshot'].sudo()
        files = [(line.name, line.submitted_document_id.attachment_id or line.attachment_id or line.library_document_id.attachment_id,
                  line.library_document_id, line.document_version)
                 for line in self.x_checklist_ids if line._has_submission_document()]
        files += [(key.title() + ' signed package', attachment, False, False)
                  for key, attachment in self._signed_submission_files()]
        files += [(_('Submission Proof'), self.x_submission_proof_attachment_id, False, False)]
        for name, attachment, document, version in files:
            if not attachment or not attachment.datas:
                raise UserError(_('Submission file is missing: %s.', name))
            Snapshot.create({'tender_id': self.id, 'name': name, 'filename': attachment.name,
                             'file_data': attachment.datas, 'checksum': attachment.checksum,
                             'library_document_id': document.id if document else False,
                             'library_version': version, 'source_attachment_id': attachment.id})

    def _ensure_final_outcome(self):
        self.ensure_one()
        values = {'tender_id': self.id, 'outcome_type': self.x_outcome_type,
                  'lost_reason_id': self.x_lost_reason_id.id, 'winner_name': self.x_winner_name,
                  'winning_price': self.x_winning_price, 'currency_id': self.currency_id.id,
                  'acme_price': self._tender_amount_to_approve(),
                  'award_letter_attachment_id': self.x_award_letter_attachment_id.id}
        outcome = self.x_outcome_id
        if not outcome:
            candidates = self.env['tender.outcome'].sudo().search([('tender_id', '=', self.id)])
            if len(candidates) > 1 or (candidates and candidates.outcome_type != self.x_outcome_type):
                raise UserError(_('Review conflicting historical outcome records before continuing.'))
            outcome = candidates
        if outcome and outcome.tender_id != self:
            raise UserError(_('The final outcome must belong to this tender.'))
        if outcome:
            outcome.sudo().write(values)
            if not self.x_outcome_id:
                super(CrmLead, self.sudo()).write({'x_outcome_id': outcome.id})
        else:
            outcome = self.env['tender.outcome'].sudo().create(values)
            super(CrmLead, self.sudo()).write({'x_outcome_id': outcome.id})

    def _check_submission_checklist_approval(self):
        self.ensure_one()
        if not self.x_checklist_ids:
            raise UserError(_('Cannot advance to Submitted: create the submission checklist first.'))
        required = self.x_assessment_ids.filtered(lambda a: a.is_mandatory and a._is_submission_document())
        for assessment in required:
            linked = self.x_checklist_ids.filtered(lambda line: line.assessment_id == assessment and line.is_mandatory)
            if not linked:
                raise UserError(_('Generate the mandatory submission document from assessment: %s.', assessment.requirement))
        open_items = self.x_checklist_ids.filtered(
            lambda c: c.is_mandatory and (c.review_status != 'approved' or not c.reviewer_id
                or not c.checker_id or c.preparation_status != 'ready' or not c._has_submission_document()
                or not c.is_valid_for_tender
                or not c.preparer_id or (c.checker_id == c.preparer_id and not c.checker_id._is_admin())
                or (c.reviewer_id in (c.preparer_id | c.checker_id) and not c.reviewer_id._is_admin())
                or not c.approved_file_checksum or c.approved_file_checksum !=
                (c.attachment_id or c.library_document_id.attachment_id).checksum
                or not c._has_valid_submitted_copy())
        )
        if open_items:
            raise UserError(_(
                "Cannot advance to Submitted. All checklist items must be reviewed and approved, "
                "and mandatory items must have a document attached. Outstanding items: %s.",
                ", ".join(open_items.mapped('name')[:5]),
            ))
        missing_copies = self.x_checklist_ids.filtered(
            lambda line: line.review_status == 'approved' and not line._has_valid_submitted_copy())
        if missing_copies:
            raise UserError(_('Store and reapprove the current Submitted copies for: %s.',
                              ', '.join(missing_copies.mapped('name')[:5])))

    def _record_approved_tender_decision(self, decision):
        for tender in self:
            approval = decision.filtered(lambda rec: rec.tender_id == tender and rec.state == 'approved' and rec.authorized_by_id == self.env.user)
            if len(approval) != 1:
                raise UserError(_('Only the actual authorizer can record the approved Go/No-Go decision.'))
            # Workflow-validated internal update; approvers need no broad CRM write ACL.
            super(CrmLead, tender.sudo()).write({'x_go_no_go_decision': approval.decision})

    def _has_valid_bid_security_approval(self):
        self.ensure_one()
        request = self.x_bid_security_approval_id.sudo()
        amount = self.currency_id._convert(
            self.x_bid_security_amount, self.company_id.currency_id, self.company_id,
            self.x_bid_security_issue_date or fields.Date.context_today(self),
        )
        if not request or request.request_status != 'approved' or not self.company_id.currency_id.is_zero(request.amount - amount):
            return False
        category_ref = 'acme_tender_management.approval_cat_tender_cpo_request' if self.x_bid_security_type == 'cpo' else 'acme_tender_management.approval_cat_tender_bank_guarantee'
        if request.category_id != self.env.ref(category_ref):
            return False
        role = self._required_bid_security_role()
        approved = request.approver_ids.filtered(lambda line: line.status == 'approved')
        def valid_step(step_role):
            return any(self.company_id._is_tender_approval_actor(
                line.tender_approval_by_id or line.user_id, step_role
            ) for line in approved.filtered(lambda line: line.tender_approval_role == step_role or (
                not line.tender_approval_role and line.user_id == self.company_id._get_tender_role_user(step_role, required=False)
            )))
        return bool(valid_step('dm') and valid_step(role))

    def action_admin_approve_bid_security(self):
        self.ensure_one()
        if not (self.env.is_superuser() or self.env.user._is_admin()):
            raise UserError(_('Only a system administrator can approve on behalf of a bid security approver.'))
        request = self.x_bid_security_approval_id.sudo()
        if not request or request.request_status != 'pending':
            raise UserError(_('There is no pending bid security request.'))
        pending = request.approver_ids.filtered(lambda line: line.status == 'pending').sorted(
            key=lambda line: (line.tender_approval_role != 'dm', line.sequence, line.id))
        if not pending:
            raise UserError(_('There is no pending bid security approval step.'))
        pending[0].action_approve()
        self.message_post(body=_('Administrator %s approved bid security on behalf of %s.',
                                 self.env.user.name, pending[0].user_id.name))
        return True

    def action_open_bid_security_approval(self):
        self.ensure_one()
        return self.x_bid_security_approval_id.action_open_tender_card()

    @api.depends('x_tender_order_ids', 'x_tender_order_ids.x_is_tender_quotation', 'x_tender_order_ids.state')
    def _compute_quotation_count(self):
        for lead in self:
            # The tender link is authoritative. Keep existing quotations visible
            # even if x_is_tender_quotation was reset on an older record.
            lead.x_quotation_count = len(lead.x_tender_order_ids.filtered(
                lambda o: o.state != 'cancel'
            ))

    @api.depends('x_checklist_ids.review_status')
    def _compute_checklist_progress(self):
        for lead in self:
            total = len(lead.x_checklist_ids)
            if not total:
                lead.x_checklist_progress = 0.0
            else:
                approved = len(lead.x_checklist_ids.filtered(lambda c: c.review_status == 'approved'))
                lead.x_checklist_progress = (approved / total) * 100.0

    @api.depends('x_checklist_ids.is_valid_for_tender', 'x_submission_deadline', 'x_bid_valid_until')
    def _compute_library_validity_warning(self):
        for lead in self:
            invalid_docs = lead.x_checklist_ids.filtered(lambda c: not c.is_valid_for_tender or (
                lead.x_bid_valid_until and c.validity_date and c.validity_date < lead.x_bid_valid_until))
            if invalid_docs:
                lead.x_library_validity_warning = True
                lead.x_library_warning_message = _(
                    "Warning: %s checklist document(s) expire before submission or bid validity ends!", len(invalid_docs)
                )
            else:
                lead.x_library_validity_warning = False
                lead.x_library_warning_message = False

    @api.depends('x_tender_order_ids.x_boq_is_complete', 'x_tender_order_ids.order_line', 'x_tender_order_ids.order_line.display_type', 'x_boq_package_ids.active', 'x_boq_package_ids.state', 'x_boq_package_ids.current_order_id.x_boq_is_complete')
    def _compute_boq_complete(self):
        for lead in self:
            packages = lead.x_boq_package_ids.filtered(lambda package: package.active and package.state != 'cancelled')
            orders = packages.mapped('current_order_id') if packages else lead._get_boq_order_for_summary()
            lead.x_boq_complete = bool(orders) and all(order.x_boq_is_complete for order in orders)

    @api.depends(
        'x_tender_order_ids', 'x_tender_order_ids.x_is_tender_quotation',
        'x_tender_order_ids.state', 'x_tender_order_ids.x_tender_revision',
        'x_tender_order_ids.order_line', 'x_tender_order_ids.order_line.display_type',
        'x_boq_line_ids', 'x_boq_line_ids.order_id',
        'x_selected_boq_package_id', 'x_boq_package_ids.current_order_id',
    )
    def _compute_current_boq_order_id(self):
        for lead in self:
            lead.x_current_boq_order_id = lead.x_selected_boq_package_id.current_order_id or lead._get_boq_order_for_summary()
            lead.x_boq_lines_readonly = not lead.x_current_boq_order_id or lead.x_current_boq_order_id.state not in ('draft', 'sent')

    # ---------------------------------------------------------
    # Actions & Business Logic
    # ---------------------------------------------------------
    def action_generate_standard_checklist(self):
        """Generates the 24 standard document package (Spec Section 9.2)."""
        self.ensure_one()
        if self.stage_id.x_tender_stage_code in ('submitted', 'under_evaluation', 'won_lost', 'lost'):
            raise UserError(_('Submitted checklist records are frozen.'))
        existing_codes = set(self.x_checklist_ids.mapped('document_code'))
        std_package = self.env['tender.checklist'].get_standard_24_package()

        lines_to_create = []
        for idx, doc in enumerate(std_package, start=1):
            if doc['code'] in existing_codes:
                continue
            lines_to_create.append({
                'tender_id': self.id,
                'sequence': idx * 10,
                'document_code': doc['code'],
                'name': doc['name'],
                'source_type': doc['source'],
                'is_mandatory': doc['mandatory'],
                'preparer_id': self.user_id.id or self.env.user.id,
                'due_date': self.x_submission_deadline.date() if self.x_submission_deadline else False,
            })
        if lines_to_create:
            self.env['tender.checklist'].create(lines_to_create)
            self.message_post(body=_("Standard 24-document submission checklist generated."))
        self.action_generate_assessment_checklist()

    def action_generate_assessment_checklist(self):
        self.ensure_one()
        if self.stage_id.x_tender_stage_code in ('submitted', 'under_evaluation', 'won_lost', 'lost'):
            raise UserError(_('Submitted checklist records are frozen.'))
        existing = self.x_checklist_ids.mapped('assessment_id')
        assessments = self.x_assessment_ids.filtered(lambda a: a._is_submission_document() and a not in existing)
        values = []
        for assessment in assessments:
            values.append({
                'tender_id': self.id, 'assessment_id': assessment.id,
                'document_code': 'A-%s' % assessment.id,
                'sequence': 300 + assessment.id, 'name': assessment.requirement,
                'is_mandatory': assessment.is_mandatory,
                'source_type': assessment.document_source_type or 'template_draft',
                'library_document_id': assessment.library_document_id.id,
                'document_version': assessment.document_version,
                'validity_date': assessment.document_valid_until,
                'preparer_id': assessment.owner_id.id or self.user_id.id or self.env.user.id,
                'due_date': assessment.document_due_date or (
                    self.x_submission_deadline.date() if self.x_submission_deadline else False),
                'finance_evidence_required': assessment.finance_evidence_required,
                'finance_evidence_owner_id': assessment.finance_evidence_owner_id.id,
            })
        if values:
            self.env['tender.checklist'].create(values)
        return True

    def _auto_create_tender_folder(self):
        """Creates dedicated tender documents folder hierarchy under Tenders (Spec Section 10)."""
        root_folder = self.env.ref('acme_tender_management.folder_tenders_root', raise_if_not_found=False)
        if not root_folder or self.x_documents_folder_id:
            return

        folder_name = f"{self.x_tender_code} - {self.partner_id.name or self.name}"
        tender_folder = self.env['documents.document'].create({
            'name': folder_name,
            'type': 'folder',
            'folder_id': root_folder.id,
        })
        self.x_documents_folder_id = tender_folder.id

        # Standard sub-folders: Technical, Financial, Administrative, Licences, Submitted
        subfolder_names = ['Technical', 'Financial', 'Administrative', 'Licences', 'Submitted']
        for sub in subfolder_names:
            self.env['documents.document'].create({
                'name': sub,
                'type': 'folder',
                'folder_id': tender_folder.id,
            })

    def action_request_bid_security(self):
        """Opens the Bid Security Request popup wizard (Spec Section 8 & 11)."""
        self.ensure_one()
        is_admin = self.env.is_superuser() or self.env.user._is_admin() or self.env.user.has_group('acme_tender_management.group_tender_manager')
        if not (is_admin or self.env.user.has_group('acme_tender_management.group_tender_user')):
            raise UserError(_('Only the Sales Engineer or Tender Administrator can request bid security.'))
        if not is_admin:
            if self.stage_id.x_tender_stage_code != 'preparation':
                raise UserError(_('Bid security can only be requested during Preparation.'))
            if self.x_bid_security_approval_id:
                raise UserError(_('A bid security request already exists for this tender.'))
        bank = self.x_bid_security_bank_id or self.env['tender.bank'].search([('name', '=', self.x_bank_name)], limit=1)
        return {
            'name': _('Request Bid Security'),
            'type': 'ir.actions.act_window',
            'res_model': 'tender.bid.security.wizard',
            'view_mode': 'form',
            'target': 'new',
            'context': {
                'default_lead_id': self.id,
                'default_purpose': self.x_tender_number or self.name,
                'default_bid_security_type': self.x_bid_security_type or 'cpo',
                'default_amount': self.x_bid_security_amount or 0.0,
                'default_bank_id': bank.id or False,
                'default_issue_date': self.x_bid_security_issue_date or fields.Date.context_today(self),
                'default_expected_return_date': self.x_expected_return_date or False,
                'default_currency_id': self.company_currency.id if self.company_currency else self.env.company.currency_id.id,
            },
        }

    def action_change_bid_security_bank(self):
        self.ensure_one()
        request = self.x_bid_security_approval_id.sudo()
        role = self._required_bid_security_role()
        final_approver = self.company_id._get_tender_role_user(role, required=False)
        prior_approval = request.approver_ids.filtered(
            lambda line: line.status == 'approved' and line.user_id != final_approver
        )
        if (not request or request.request_status != 'pending'
                or self.env.user != final_approver or not prior_approval):
            raise UserError(_('Only the configured second approver can change the issuing bank after the first approval.'))
        return {
            'name': _('Change Issuing Bank'),
            'type': 'ir.actions.act_window',
            'res_model': 'tender.bid.security.bank.wizard',
            'view_mode': 'form',
            'target': 'new',
            'context': {
                'default_lead_id': self.id,
                'default_bank_id': self.x_bid_security_bank_id.id,
            },
        }

    def _required_bid_security_role(self, amount=None, currency=None, security_type=None, date=None):
        self.ensure_one()
        if (security_type or self.x_bid_security_type) == 'bank_guarantee':
            return 'gm'
        amount = self.x_bid_security_amount if amount is None else amount
        currency = currency or self.currency_id
        company_amount = currency._convert(amount, self.company_id.currency_id, self.company_id,
                                           date or self.x_bid_security_issue_date or fields.Date.context_today(self))
        return 'dgm' if company_amount <= 250000 else 'gm'

    def action_issue_bid_security(self):
        """Authorized Tender User records receipt of the bid-security instrument and moves the tender to Bid security issued."""
        self.ensure_one()
        if not self.x_bid_security_required:
            raise UserError(_('No bid security is required. Advance directly to Submitted.'))
        if self.x_bid_security_return_status == 'returned':
            raise UserError(_('This bid security has already been returned.'))
        is_admin = self.env.is_superuser() or self.env.user._is_admin() or self.env.user.has_group('acme_tender_management.group_tender_manager')
        if not (is_admin or self.env.user.has_group('acme_tender_management.group_tender_user')):
            raise UserError(_('Only an authorized Tender User can record receipt of the bid-security instrument.'))
        if not is_admin:
            if self.stage_id.x_tender_stage_code != 'preparation':
                raise UserError(_('Bid security can only be issued from Preparation.'))
            if self.x_bid_security_required and not self._has_valid_bid_security_approval():
                raise UserError(_('Bid security cannot be issued before its configured DGM/GM approval.'))
        recovery_owner = self.company_id._get_tender_role_user('office_manager')
        stage_issued = self.env.ref('acme_tender_management.stage_tender_bid_security_issued', raise_if_not_found=False)
        if stage_issued:
            self._write_tender_stage({'stage_id': stage_issued.id})
        issue_date = self.x_bid_security_issue_date or fields.Date.today()
        super(CrmLead, self.sudo()).write({
            'x_bid_security_return_status': 'open' if self.x_bid_security_required else 'not_required',
            'x_bid_security_issue_date': issue_date,
        })

        # Schedule Office Manager recovery activity (Spec Section 8)
        if self.x_bid_security_required:
            self._schedule_unique_tender_activity(
                activity_type=self.env.ref('mail.mail_activity_data_todo'),
                summary=_("Bid Security Recovery Tracking: %s", self.x_tender_code),
                note=_("Track instrument recovery from procuring entity. Attach the delegation letter and return evidence for Finance confirmation."),
                user_id=recovery_owner.id,
                date_deadline=self.x_expected_return_date or (fields.Date.today() + timedelta(days=90)),
            )
        self.message_post(body=_(
            "Bid security instrument received and recorded. Recovery status is OPEN. Bid security recovery activity scheduled."
        ))

    def action_confirm_bid_security_return(self):
        """Finance confirms return of bid security instrument / refund (Spec Section 8)."""
        self.ensure_one()
        is_finance = self.env.user.has_group('acme_tender_management.group_tender_finance')
        is_manager = self.env.user.has_group('acme_tender_management.group_tender_manager')
        if not (is_finance or self.env.is_superuser() or self.env.user._is_admin()):
            raise UserError(_("Only users in Tender / Finance or Tender / Administrator can confirm bid security return."))
        if not self.x_bid_security_return_evidence_id:
            raise UserError(_('Attach Finance return evidence before confirming recovery.'))
        if not self.x_bid_security_delegation_attachment_id:
            raise UserError(_('Attach the recovery delegation letter before confirming return.'))
        if not self.x_bid_security_required or self.x_bid_security_return_status != 'open':
            raise UserError(_('Only an issued bid security with open recovery can be marked returned.'))

        super(CrmLead, self.sudo()).write({
            'x_bid_security_return_status': 'returned',
            'x_bid_security_return_date': fields.Date.today(),
        })
        # Mark recovery activities as done
        recov_activities = self.activity_ids.filtered(lambda a: 'Bid Security Recovery' in (a.summary or ''))
        recov_activities.action_feedback(feedback=_("Finance confirmed return of bid security instrument."))
        self.message_post(body=_("Finance CONFIRMED return of bid security instrument/refund. Recovery closed."))

    def action_close_no_bid(self):
        self.ensure_one()
        decision = self.x_decision_ids.filtered(
            lambda item: item.state == 'approved' and item.decision == 'no_go'
        )
        if not decision:
            raise UserError(_('Create and authorize a No-Go decision before closing this tender as No-Bid.'))
        is_admin = self.env.is_superuser() or self.env.user._is_admin() or self.env.user.has_group('acme_tender_management.group_tender_manager')
        if not is_admin and (len(decision) != 1 or decision.authorized_by_id != self.env.user):
            raise UserError(_('Only the user who authorized the No-Go decision can close the tender early.'))
        if self.stage_id.x_tender_stage_code != 'bid_nobid':
            raise UserError(_('Early No-Bid closure is available only during the Bid/No-Bid stage.'))
        final_stage = self.env.ref('acme_tender_management.stage_tender_lost')
        return self._write_tender_stage({'x_outcome_type': 'no_go', 'stage_id': final_stage.id})

    def action_tender_won(self):
        """Executes Award & Handover automation (Spec Section 4.3 & 7.9)."""
        self.ensure_one()
        if not self.x_is_tender:
            raise UserError(_('Only a tender can be finalized as Won.'))
        is_admin = self.env.is_superuser() or self.env.user._is_admin() or self.env.user.has_group('acme_tender_management.group_tender_manager')
        gm = self.company_id._get_tender_role_user('gm', required=not is_admin)
        odm_user = self.company_id._get_tender_role_user('odm', required=not is_admin)
        if not (is_admin or (self.env.user.has_group('acme_tender_management.group_tender_approver') and gm == self.env.user)):
            raise UserError(_("Only an authorized manager can finalize a tender as Won."))
        if not is_admin and self.stage_id.x_tender_stage_code != 'under_evaluation':
            raise UserError(_('A tender can only be finalized as Won from Under Evaluation.'))
        outcome = self.x_outcome_id
        if not (self.x_award_letter_attachment_id or (outcome and outcome.award_letter_attachment_id)):
            raise UserError(_('Attach the award letter before finalizing this tender as Won.'))
        stage_won = self.env.ref('acme_tender_management.stage_tender_won_lost', raise_if_not_found=False)
        vals = {'x_outcome_type': 'won'}
        if stage_won:
            vals['stage_id'] = stage_won.id
        self.sudo()._write_tender_stage(vals)

        # Rename opportunity to project name, keeping lifecycle code
        current_title = self.name
        if not self.x_tender_code in current_title:
            self.sudo().write({'name': f"[{self.x_tender_code}] {self.partner_id.name or ''} - {current_title}"})

        # Schedule Operations Division Hand-over activity for ODM
        self.sudo()._schedule_unique_tender_activity(
            activity_type=self.env.ref('mail.mail_activity_data_todo'),
            summary=_("Operations Division Handover: %s", self.name),
            note=_(
                "Tender AWARDED under code %s. ODM reviews and accepts; convert opportunity to active project. "
                "Prepare acceptance letter, performance bond and advance guarantee.",
                self.x_tender_code
            ),
            user_id=odm_user.id,
            date_deadline=fields.Date.today() + timedelta(days=5),
        )
        self.sudo().message_post(body=_(
            "Tender AWARDED! Opportunity renamed to project name preserving code %s. Handover activity dispatched to Operations Division.",
            self.x_tender_code
        ))

    def action_tender_lost(self):
        self.ensure_one()
        if not (self.env.is_superuser() or self.env.user._is_admin() or self.env.user.has_group('acme_tender_management.group_tender_manager') or (self.env.user.has_group('acme_tender_management.group_tender_approver') and self.company_id._get_tender_role_user('gm', required=False) == self.env.user)):
            raise UserError(_('Only the configured GM can finalize a tender as Lost.'))
        is_admin = self.env.is_superuser() or self.env.user._is_admin() or self.env.user.has_group('acme_tender_management.group_tender_manager')
        if not (self.x_lost_reason_id or self.x_outcome_id.lost_reason_id):
            raise UserError(_('Select a Lost Reason before finalizing this tender as Lost.'))
        stage = self.env.ref('acme_tender_management.stage_tender_lost')
        self.sudo()._write_tender_stage({'x_outcome_type': 'lost', 'stage_id': stage.id})
        self.sudo().message_post(body=_('Tender finalized as Lost by %s.', self.env.user.name))

    def action_view_quotations(self):
        self.ensure_one()
        return {
            'name': _("Tender Quotations (BOQs)"),
            'type': 'ir.actions.act_window',
            'res_model': 'sale.order',
            'view_mode': 'list,form',
            'domain': [('x_tender_id', '=', self.id)],
            'context': {
                'default_x_tender_id': self.id,
                'default_x_is_tender_quotation': True,
                'default_x_tender_boq_package_id': self.x_selected_boq_package_id.id,
                'default_partner_id': self.partner_id.id,
                'default_origin': self.x_tender_code or self.name,
            }
        }

    def action_create_tender_quotation(self):
        """Create an independent BOQ package and return to its tender workspace."""
        self.ensure_one()
        package_no = self.env['tender.boq.package'].with_context(active_test=False).search_count([('tender_id', '=', self.id)]) + 1
        package = self.env['tender.boq.package'].create({
            'tender_id': self.id,
            'name': _('BOQ %s - New Package') % package_no,
            'reference': _('BOQ %s') % package_no,
            'description': '',
        })
        order = self.env['sale.order'].create({
            'partner_id': self.partner_id.id,
            'x_tender_id': self.id,
            'x_tender_boq_package_id': package.id,
            'x_is_tender_quotation': True,
            'origin': self.x_tender_code or self.name,
        })
        self.x_selected_boq_package_id = package
        order._apply_tender_vat_to_lines()
        # Restore the current form controller so its active notebook page is retained.
        return {'type': 'ir.actions.client', 'tag': 'soft_reload'}

    def action_open_selected_boq_package(self):
        self.ensure_one()
        if not self.x_selected_boq_package_id:
            raise UserError(_('Select a BOQ package first.'))
        return self.x_selected_boq_package_id.action_open_quotation()

    def action_generate_selected_boq(self):
        self.ensure_one()
        if not self.x_selected_boq_package_id:
            raise UserError(_('Select a BOQ package first.'))
        return self.x_selected_boq_package_id.action_generate_boq()

    def action_new_selected_template_revision(self):
        self.ensure_one()
        if not self.x_selected_boq_package_id:
            raise UserError(_('Select a BOQ package first.'))
        return self.x_selected_boq_package_id.action_new_template_revision()

    def action_add_selected_native_group(self):
        self.ensure_one()
        if not self.x_selected_boq_package_id:
            raise UserError(_('Select a BOQ package first.'))
        return self.x_selected_boq_package_id.action_add_native_group()

    x_project_id = fields.Many2one(
        'project.project',
        string="Linked Project",
        copy=False,
        tracking=True,
    )
    x_analytic_account_id = fields.Many2one(
        'account.analytic.account',
        string="Analytic Account",
        related='x_project_id.account_id',
        store=True,
        readonly=True,
    )

    def action_view_tender_performance_bonds(self):
        self.ensure_one()
        if not self.x_is_tender:
            raise UserError(_('Select a tender first.'))
        return {
            'type': 'ir.actions.act_window',
            'name': _('Tender Performance Bonds'),
            'res_model': 'project.performance.bond.request',
            'view_mode': 'list,form',
            'domain': [('tender_id', '=', self.id)],
            'context': {
                'default_tender_id': self.id,
                'default_contract_reference': self.x_tender_code,
                'default_company_id': self.company_id.id,
                'default_currency_id': self.currency_id.id,
            },
        }

    def _authorized_tender_performance_bond(self):
        """Only a live, fully authorized performance guarantee permits handover."""
        self.ensure_one()
        today = fields.Date.context_today(self)
        bonds = self.env['project.performance.bond.request'].sudo().search([
            ('tender_id', '=', self.id), ('company_id', '=', self.company_id.id),
            ('guarantee_purpose', '=', 'performance'), ('state', '=', 'authorized'),
        ])
        company = self.company_id
        def authorized_actor(user, allowed):
            return bool(user and (user._is_admin() or user in allowed))

        return bonds.filtered(lambda bond: (
            bond.currency_id == self.currency_id
            and (bond.contract_reference or '').strip().casefold() == (self.x_tender_code or '').strip().casefold()
            and bool(self.x_tender_code)
            and authorized_actor(bond.dm_approved_by, company.payment_certificate_dm_user_ids)
            and authorized_actor(bond.authorized_by, company.performance_bond_dgm_ops_user_ids
                                 if bond._within_dgm_limit() else company.payment_certificate_gm_user_ids)
            and bond.authorized_role == ('dgm_ops' if bond._within_dgm_limit() else 'gm')
            and bond.amount > 0 and bond.issue_date and bond.issue_date <= today
            and bond.expiry_date and bond.expiry_date >= today
            and (not bond.project_id or bond.project_id.x_tender_id == self)
        ))[:1]

    def _create_tender_handover_project(self, values, order):
        """Extension point for the configured Project Sales template."""
        return self.env['project.project'].sudo().create(values)

    def action_create_project(self):
        """Create a Project from a Won tender and link it with the Sales Order and Analytic Account."""
        self.ensure_one()
        # Serialize concurrent awards before checking for an existing project.
        self.env.cr.execute('SELECT id FROM crm_lead WHERE id = %s FOR UPDATE', [self.id])
        self.invalidate_recordset(['x_project_id'])
        if not self.x_is_tender or self.x_outcome_type != 'won':
            raise UserError(_('Only an awarded tender can be handed over to a project.'))
        if not (self.env.is_superuser() or self.env.user._is_admin()
                or self.env.user.has_group('acme_tender_management.group_tender_manager')
                or (self.env.user.has_group('acme_tender_management.group_tender_reviewer')
                    and self.company_id._get_tender_role_user('edm', required=False) == self.env.user)):
            raise UserError(_('Only the configured EDM can create the tender project.'))
        if not self.x_signed_contract_attachment_id:
            raise UserError(_('Attach the signed contract before creating the project.'))
        bond = self._authorized_tender_performance_bond()
        if not bond:
            raise UserError(_('Authorize the tender performance bond before creating the project.'))
        existing_project = self.env['project.project'].search([('x_tender_id', '=', self.id)], limit=1) if 'x_tender_id' in self.env['project.project']._fields else self.env['project.project']
        if self.x_project_id:
            if existing_project and existing_project != self.x_project_id:
                raise UserError(_('The tender and project links disagree. Review them before handover.'))
            if (self.x_project_id.company_id != self.company_id or self.x_project_id.partner_id != self.partner_id
                    or (self.x_project_id.x_tender_id and self.x_project_id.x_tender_id != self)):
                raise UserError(_('The linked project must match the tender and company.'))
            existing_project = self.x_project_id
        if 'x_project_record_id' in self._fields and self.x_project_record_id:
            sales_project = self.x_project_record_id
            if existing_project and existing_project != sales_project:
                raise UserError(_('Sales and tender records point to different projects. Review the links before handover.'))
            if (sales_project.company_id != self.company_id or sales_project.partner_id != self.partner_id
                    or (sales_project.x_tender_id and sales_project.x_tender_id != self)):
                raise UserError(_('The Sales project must match this tender and company.'))
            existing_project = sales_project
        packages = self.x_boq_package_ids.filtered(lambda p: p.active and p.state != 'cancelled').sorted(key=lambda p: (p.sequence, p.id))
        missing_packages = packages.filtered(lambda package: not package.current_order_id)
        if missing_packages:
            raise UserError(_('Every active BOQ package needs a current quotation before handover: %s', ', '.join(missing_packages.mapped('reference'))))
        handover_orders = packages.mapped('current_order_id') if packages else self._get_boq_order_for_summary()
        if not handover_orders:
            raise UserError(_('Project handover requires a current quotation for every active BOQ package.'))
        if any(order.state != 'sale' for order in handover_orders):
            raise UserError(_('Confirm the current tender Sales Orders before creating the project.'))
        order = handover_orders[:1]

        project_vals = {
            'name': self.name,
            'partner_id': self.partner_id.id,
            'company_id': self.company_id.id,
        }
        if order and order.currency_id and 'currency_id' in self.env['project.project']._fields:
            project_vals['currency_id'] = order.currency_id.id
        if 'x_tender_id' in self.env['project.project']._fields:
            project_vals['x_tender_id'] = self.id
        if 'project_code' in self.env['project.project']._fields:
            project_vals['project_code'] = self.x_tender_code
        if 'x_project_opportunity_code' in self.env['project.project']._fields:
            project_vals['x_project_opportunity_code'] = self.x_tender_code
        if existing_project:
            project = existing_project.sudo()
            if project.company_id != self.company_id or project.partner_id != self.partner_id:
                raise UserError(_('The existing project must match the tender and company.'))
            project.write({'x_tender_id': self.id})
        else:
            project = self._create_tender_handover_project(project_vals, order)

        if not project.account_id:
            analytic_plan = self.env['account.analytic.plan'].sudo().search([], limit=1)
            analytic_vals = {
                'name': project.name,
                'partner_id': self.partner_id.id,
                'company_id': self.company_id.id,
            }
            if analytic_plan:
                analytic_vals['plan_id'] = analytic_plan.id
            analytic_vals['code'] = self.x_tender_code
            if 'x_project_opportunity_code' in self.env['account.analytic.account']._fields:
                analytic_vals['x_project_opportunity_code'] = self.x_tender_code
            analytic = self.env['account.analytic.account'].sudo().create(analytic_vals)
            project.sudo().account_id = analytic.id

        self.x_project_id = project.id
        if 'x_project_record_id' in self._fields:
            self.sudo().write({'x_project_record_id': project.id})

        for current_order in handover_orders:
            if not current_order:
                raise UserError(_('Every active BOQ package must have a current quotation before project handover.'))
            order_vals = {}
            if 'project_id' in current_order._fields:
                order_vals['project_id'] = project.id
            if 'x_project_id' in current_order._fields:
                order_vals['x_project_id'] = project.id
            if 'x_project_opportunity_code' in current_order._fields:
                order_vals['x_project_opportunity_code'] = self.x_tender_code
            if 'analytic_account_id' in current_order._fields and project.account_id:
                order_vals['analytic_account_id'] = project.account_id.id
            if order_vals:
                current_order.sudo().write(order_vals)

        self._sync_tender_boq_bom_to_project(project)

        self.message_post(body=_(
            "Project %s linked with Analytic Account %s%s.",
            project.name,
            project.account_id.name if project.account_id else '-',
            _(" and Sales Order %s") % order.name if order else "",
        ))
        return self.action_view_tender_project()

    def _sync_tender_boq_bom_to_project(self, project):
        """Transfer every active package's current approved revision into project BOQ/BOM."""
        self.ensure_one()
        self.env.cr.execute('SELECT id FROM project_project WHERE id = %s FOR UPDATE', [project.id])
        if project.company_id != self.company_id or project.x_tender_id != self:
            raise UserError(_('The project must belong to this tender and company.'))
        required_models = ('project.boq.summary', 'project.tender.boq', 'project.boq.bom', 'project.boq.bom.line')
        missing = [model for model in required_models if model not in self.env]
        if missing:
            raise UserError(_('Project handover is unavailable because required models are missing: %s', ', '.join(missing)))

        Summary = self.env['project.boq.summary'].sudo()
        ProjectBoq = self.env['project.tender.boq'].sudo()
        ProjectBom = self.env['project.boq.bom'].sudo()
        ProjectBomLine = self.env['project.boq.bom.line'].sudo()
        packages = self.x_boq_package_ids.filtered(lambda p: p.active and p.state != 'cancelled').sorted(
            key=lambda p: (p.sequence, p.id)
        )
        package_orders = [(package, package.current_order_id) for package in packages]
        if not package_orders:
            order = self._get_boq_order_for_summary()
            if not order:
                raise UserError(_('Project handover requires at least one active BOQ package with a current approved quotation.'))
            package_orders = [(False, order)]

        if any(not order for package, order in package_orders):
            raise UserError(_('Every active package needs a current quotation before handover.'))
        role = self._required_tender_amount_approval_role()
        if (not self.company_id._is_tender_approval_actor(self.x_tender_approval_user_id, role) or self.x_tender_approval_role != role
                or self.x_tender_approval_signature != self._tender_amount_approval_signature()):
            raise UserError(_('The current tender BOQ/BOM must have valid consolidated approval before handover.'))

        company_currency = self.company_id.currency_id
        etb = self.env['res.currency'].with_context(active_test=False).search([('name', '=', 'ETB')], limit=1)
        expected_lines = self.env['sale.order.line'].union(*[
            order.order_line.filtered(lambda line: line.display_type in (False, 'line_section'))
            for package, order in package_orders])
        existing = ProjectBoq.search([('project_id', '=', project.id)])
        if existing:
            if set(existing.mapped('source_tender_line_id').ids) == set(expected_lines.ids) and len(existing) == len(expected_lines):
                return
            raise UserError(_('This project already contains BOQ records. Review the existing transfer before retrying.'))
        for package, order in package_orders:
            order_currency = order.currency_id or company_currency
            snapshot = (self.x_tender_exchange_snapshot or {}).get(str(order.id), {})
            if not etb:
                raise UserError(_('Activate or configure ETB before transferring tender contract rates.'))
            if snapshot and (snapshot.get('currency_id') != order_currency.id or snapshot.get('etb_id') != etb.id):
                raise UserError(_('The approved exchange snapshot does not match the current quotation currency.'))
            exchange_date = fields.Date.to_date(snapshot.get('date') or order.date_order) or fields.Date.context_today(self)
            etb_rate = snapshot.get('rate') if snapshot else (
                order_currency._convert(1, etb, self.company_id, exchange_date, round=False) if etb else 1.0)
            if not snapshot and order_currency != etb:
                self.message_post(body=_(
                    'Legacy quotation %s has no approved exchange-rate snapshot. '
                    'The transfer uses the rate currently recorded for %s. Verify the contract rates.',
                    order.name, exchange_date))
            is_foreign = bool(order_currency and etb and order_currency != etb)
            source_summaries = package.summary_ids if package else self.x_bill_summary_ids.filtered(lambda row: not row.package_id)
            summary_by_bill = {}
            for idx, bill in enumerate(source_summaries.sorted(key=lambda row: (row.bill_no or '', row.id)), start=1):
                bill_no = (bill.bill_no or str(idx)).strip()
                bill_etb = bill.calculated_amount_etb or 0.0
                bill_foreign = bill.calculated_amount or 0.0
                if not bill_etb and bill_foreign and bill.currency_id and etb:
                    bill_etb = bill.currency_id._convert(bill_foreign, etb, self.company_id, exchange_date)
                if not bill_foreign and bill_etb and etb and order_currency:
                    bill_foreign = etb._convert(bill_etb, order_currency, self.company_id, exchange_date)
                summary = Summary.create({
                    'project_id': project.id,
                    'sequence': idx * 10,
                    'code': bill_no,
                    'name': bill.description or bill.bill_category or bill_no,
                    'tender_boq_package_id': package.id if package else False,
                    'tender_amount_foreign': bill_foreign if is_foreign else 0.0,
                    'tender_amount_etb': bill_etb,
                    'currency_foreign_id': order_currency.id if order_currency else False,
                    'currency_etb_id': etb.id if etb else company_currency.id,
                })
                summary_by_bill[bill_no.casefold()] = summary

            line_map = {}
            foreign_flags = {}
            for idx, sol in enumerate(order.order_line.sorted(key=lambda line: (line.sequence, line.id)), start=1):
                if sol.display_type not in (False, 'line_section'):
                    continue
                item_no = (sol.x_item_ref or str(idx)).strip()
                bill_no = (sol.x_bill_no or '').strip()
                summary = summary_by_bill.get(bill_no.casefold())
                line_currency = sol.currency_id or order_currency
                foreign = bool(line_currency and etb and line_currency != etb)
                unit_foreign = (sol.price_unit or 0.0) * (1 - (sol.discount or 0.0) / 100)
                unit_etb = unit_foreign * etb_rate if line_currency == order_currency else (
                    line_currency._convert(unit_foreign, etb, self.company_id, exchange_date, round=False)
                    if etb and line_currency else unit_foreign)
                boq = ProjectBoq.create({
                    'project_id': project.id,
                    'summary_id': summary.id if summary else False,
                    'tender_boq_package_id': package.id if package else False,
                    'source_tender_line_id': sol.id, 'tender_exchange_date': exchange_date,
                    'tender_etb_rate': etb_rate, 'contract_rate_locked': sol.display_type != 'line_section',
                    'sequence': idx * 10,
                    'item_no': item_no,
                    'name': sol.name or item_no,
                    'is_section': sol.display_type == 'line_section',
                    'uom': sol.product_uom_id.name if sol.product_uom_id else '',
                    'uom_id': sol.product_uom_id.id if sol.product_uom_id else False,
                    'quantity': 0.0 if sol.display_type == 'line_section' else (sol.product_uom_qty or 1.0),
                    'unit_rate_foreign': 0.0 if sol.display_type == 'line_section' or not foreign else unit_foreign,
                    'unit_rate_etb': 0.0 if sol.display_type == 'line_section' else unit_etb,
                    'currency_foreign_id': line_currency.id if line_currency else False,
                    'currency_etb_id': etb.id if etb else company_currency.id,
                })
                line_map[sol.id] = boq
                foreign_flags[sol.id] = foreign

            # A BOM is transferred only through its source quotation line ID.
            # This excludes historical revisions and prevents duplicate item refs
            # in different packages from cross-linking.
            source_boms = self.env['tender.bom'].search([('sale_order_line_id', 'in', order.order_line.ids)])
            for tbom in source_boms:
                boq = line_map.get(tbom.sale_order_line_id.id)
                if not boq or boq.is_section:
                    continue
                pbom = boq.bom_id
                pbom.write({
                    'name': tbom.name or boq.item_no,
                    'currency_foreign_id': order_currency.id if order_currency else False,
                    'currency_etb_id': etb.id if etb else company_currency.id,
                })
                for c_idx, cline in enumerate(tbom.line_ids, start=1):
                    qty = cline.effective_quantity
                    source_currency = cline.currency_id or order_currency
                    total_source = cline.amount or 0.0
                    unit_foreign = total_source / qty if qty else 0.0
                    if source_currency and order_currency and source_currency != order_currency:
                        unit_foreign = source_currency._convert(unit_foreign, order_currency, self.company_id, exchange_date)
                    unit_etb = (cline.amount_etb or 0.0) / qty if qty else 0.0
                    component_map = {
                        'materials': 'product', 'labour': 'labor', 'transport': 'transport',
                        'equipment': 'equipment', 'installation': 'service',
                        'subcontracting': 'service', 'other': 'other',
                    }
                    ProjectBomLine.create({
                        'bom_id': pbom.id,
                        'source_tender_costline_id': cline.id,
                        'sequence': c_idx * 10,
                        'cost_type': component_map.get(cline.component_type, 'other'),
                        'product_id': cline.product_id.id if cline.product_id else False,
                        'name': cline.description or (cline.product_id.display_name if cline.product_id else _('Cost Item')),
                        'uom_id': cline.uom_id.id if cline.uom_id else False,
                        'quantity': qty,
                        'unit_cost_foreign': unit_foreign if foreign_flags.get(tbom.sale_order_line_id.id) else 0.0,
                        'unit_cost_etb': unit_etb,
                        'currency_foreign_id': order_currency.id if order_currency else False,
                        'currency_etb_id': etb.id if etb else company_currency.id,
                    })

    def action_reset_to_draft(self):
        """Reset a tender back to the initial Identified stage and clear outcome."""
        self.ensure_one()
        if not self._can_tender_stage_exception():
            raise UserError(_('Only the configured DM or system administrator can request a stage exception.'))
        return self.action_tender_stage_exception()

    def _can_tender_stage_exception(self):
        return self.env.is_superuser() or self.env.user._is_admin() or (
            self.company_id._get_tender_role_user('dm', required=False) == self.env.user
            and self.env.user.has_group('acme_tender_management.group_tender_approver'))

    def action_tender_stage_exception(self):
        self.ensure_one()
        if not self._can_tender_stage_exception():
            raise UserError(_('Only the configured DM or system administrator can request a stage exception.'))
        return {'type': 'ir.actions.act_window', 'res_model': 'tender.stage.exception',
                'view_mode': 'form', 'target': 'new', 'context': {'default_tender_id': self.id}}

    def _reset_tender_stage_legacy(self):
        self.ensure_one()
        stage_draft = self.env.ref('acme_tender_management.stage_tender_identified', raise_if_not_found=False)
        if not stage_draft:
            stage_draft = self.env['crm.stage'].search([('x_is_tender_stage', '=', True)], order='sequence asc', limit=1)
        vals = {'x_outcome_type': False}
        if stage_draft:
            vals['stage_id'] = stage_draft.id
        self.sudo()._write_tender_stage(vals)
        self.sudo().message_post(body=_("Tender reset to Draft (%s) by %s.", stage_draft.name if stage_draft else 'Identified', self.env.user.name))

    def action_view_tender_project(self):
        self.ensure_one()
        return {
            'name': _("Project"),
            'type': 'ir.actions.act_window',
            'res_model': 'project.project',
            'view_mode': 'form',
            'res_id': self.x_project_id.id,
        }

    def action_open_site_visit_wizard(self):
        self.ensure_one()
        return {
            'name': _('Site Visit Request & Approval Form (ACME/OF/71)'),
            'type': 'ir.actions.act_window',
            'res_model': 'tender.site.visit.wizard',
            'view_mode': 'form',
            'target': 'new',
            'context': {
                'default_lead_id': self.id,
                'default_project_name': self.name,
                'default_tender_no': self.x_tender_number or self.x_tender_code,
                'default_closing_date': self.x_submission_deadline,
                'default_description': self.description or self.name,
            },
        }

    def action_import_tender_boq(self):
        self.ensure_one()
        if not self.x_selected_boq_package_id:
            raise UserError(_('Select a BOQ package, or add one, before importing.'))
        return {
            'type': 'ir.actions.act_window',
            'name': _('Import BOQ'),
            'res_model': 'tender.boq.import.wizard',
            'view_mode': 'form',
            'target': 'new',
            'context': {'default_tender_id': self.id, 'default_package_id': self.x_selected_boq_package_id.id, 'default_import_type': 'boq'},
        }


    def action_import_tender_bom(self):
        self.ensure_one()
        if not self.x_selected_boq_package_id:
            raise UserError(_('Select a BOQ package, or add one, before importing.'))
        return {
            'type': 'ir.actions.act_window',
            'name': _('Import BOM'),
            'res_model': 'tender.boq.import.wizard',
            'view_mode': 'form',
            'target': 'new',
            'context': {'default_tender_id': self.id, 'default_package_id': self.x_selected_boq_package_id.id, 'default_import_type': 'bom'},
        }

    def action_export_tender_boq(self):
        self.ensure_one()
        if not self.x_selected_boq_package_id:
            raise UserError(_('Select a BOQ package before exporting.'))
        wizard = self.env['tender.boq.export.wizard'].create({'tender_id': self.id, 'package_id': self.x_selected_boq_package_id.id})
        return wizard.action_export()

    def action_export_customer_boq(self):
        self.ensure_one()
        package = self.x_selected_boq_package_id
        if not package:
            raise UserError(_('Select a BOQ package before exporting.'))
        wizard = self.env['tender.boq.export.wizard'].create({
            'tender_id': self.id, 'package_id': package.id, 'export_type': 'customer',
        })
        return wizard.action_export()

    def action_export_customer_summary(self):
        self.ensure_one()
        wizard = self.env['tender.boq.export.wizard'].create({
            'tender_id': self.id, 'consolidated': True, 'export_type': 'customer',
        })
        return wizard.action_export()

    def action_export_final_summary(self):
        self.ensure_one()
        wizard = self.env['tender.boq.export.wizard'].create({'tender_id': self.id, 'consolidated': True})
        return wizard.action_export()

    # ---------------------------------------------------------
    # Cron Jobs
    # ---------------------------------------------------------
    @api.model
    def _cron_check_tender_deadlines(self):
        """Scans active tenders and schedules reminder activities (Spec Section 7.1)."""
        now = fields.Datetime.now()
        active_tenders = self.search([
            ('x_is_tender', '=', True),
            ('stage_id.x_tender_stage_code', 'not in', ('won_lost', 'lost'))
        ])

        for tender in active_tenders:
            deadlines = [
                ('Document Purchase', tender.x_doc_purchase_deadline if not tender._document_purchase_completed() else False, 3),
                ('Site Visit', tender.x_site_visit_date if tender.x_site_visit_required and not tender.x_site_visit_request_id.completed_date else False, 3),
                ('Submission', tender.x_submission_deadline if tender.stage_id.x_tender_stage_code not in ('submitted', 'under_evaluation') else False, 7),
                ('Technical Opening', tender.x_tech_opening_date if not tender.x_opening_tech_id.report_attachment_id else False, 3),
                ('Financial Opening', tender.x_fin_opening_date if not tender.x_opening_fin_id.report_attachment_id else False, 3),
            ]
            completed_keys = {label for label, deadline, _days in deadlines if not deadline}
            finished = tender.activity_ids.filtered(lambda activity: activity.x_tender_deadline_key in completed_keys)
            if finished:
                finished.action_feedback(feedback=_('The associated tender requirement is complete.'))
            for label, deadline, lead_days in deadlines:
                if not deadline or deadline > now + timedelta(days=lead_days):
                    continue
                if (tender.x_completed_deadline_reminders or {}).get(label) == str(deadline.date()):
                    continue
                tender._schedule_unique_tender_activity(
                    activity_type=self.env.ref('mail.mail_activity_data_todo'),
                    summary=_('%s reminder - %s', label, tender.x_tender_code),
                    note=_('%s is scheduled for %s.', label, deadline),
                    user_id=tender.user_id.id or self.env.user.id,
                    date_deadline=deadline.date(),
                    deadline_key=label,
                )
            if tender.stage_id.x_tender_stage_code not in ('submitted', 'under_evaluation') and tender.x_submission_deadline and tender.x_submission_deadline <= now + timedelta(days=1):
                incomplete = (not tender.x_signed_package_approved_by_id
                              or not tender.x_submission_proof_attachment_id
                              or not tender.x_checklist_ids
                              or any(c.is_mandatory and (c.review_status != 'approved' or not c._has_submission_document())
                                     for c in tender.x_checklist_ids))
                if incomplete:
                    for role in ('edm', 'dm'):
                        user = tender.company_id._get_tender_role_user(role, required=False)
                        if user:
                            tender._schedule_unique_tender_activity(
                                activity_type=self.env.ref('mail.mail_activity_data_warning'),
                                summary=_('Incomplete tender submission (%s) - %s', role.upper(), tender.x_tender_code),
                                note=_('Submission is incomplete. Review the signed package, proof and checklist.'),
                                user_id=user.id, date_deadline=tender.x_submission_deadline.date(),
                                )

    def _document_purchase_completed(self):
        self.ensure_one()
        requests = self.env['tender.document.purchase.request'].sudo().search([
            ('lead_id', '=', self.id), ('state', '=', 'approved')])
        return any(request._is_payment_confirmed() for request in requests)

    def _schedule_unique_tender_activity(self, activity_type, summary, note, user_id, date_deadline,
                                         legacy_summary_prefix=False, deadline_key=False):
        """Update an existing reminder of this type instead of creating duplicates."""
        self.ensure_one()
        activity = self.activity_ids.filtered(
            lambda row: row.activity_type_id == activity_type
            and (row.summary == summary or (legacy_summary_prefix and row.summary.startswith(legacy_summary_prefix)))
        )[:1]
        values = {
            'summary': summary,
            'note': note,
            'user_id': user_id,
            'date_deadline': date_deadline,
        }
        if deadline_key:
            values['x_tender_deadline_key'] = deadline_key
        if activity:
            activity.write(values)
        else:
            self.activity_schedule(activity_type_id=activity_type.id, **values)

    @api.model
    def _cron_check_library_validity(self):
        today = fields.Date.today()
        documents = self.env['documents.document'].search([
            ('tender_valid_until', '!=', False),
            ('tender_valid_until', '<=', today + timedelta(days=30)),
        ])
        for document in documents:
            if document.tender_renewal_owner_id:
                summary = _('Renew tender document: %s', document.name)
                Activity = self.env['mail.activity']
                model = self.env['ir.model']._get('documents.document')
                activity = Activity.search([('res_model_id', '=', model.id), ('res_id', '=', document.id),
                                            ('summary', '=', summary)], limit=1)
                values = {'summary': summary, 'user_id': document.tender_renewal_owner_id.id,
                          'date_deadline': document.tender_valid_until}
                if activity:
                    activity.write(values)
                else:
                    Activity.create(dict(values, res_model_id=model.id, res_id=document.id,
                                         activity_type_id=self.env.ref('mail.mail_activity_data_warning').id))

    def action_open_document_purchase_wizard(self):
        self.ensure_one()
        return {
            'name': _('Document Purchase Request'),
            'type': 'ir.actions.act_window',
            'res_model': 'tender.document.purchase.wizard',
            'view_mode': 'form',
            'target': 'new',
            'context': {
                'default_lead_id': self.id,
                'default_purpose': self.x_tender_number or self.name,
                'default_partner_id': self.partner_id.id if self.partner_id else False,
                'default_purpose_reference': self.x_tender_number or self.name,
                'default_currency_id': self.company_currency.id if self.company_currency else self.env.company.currency_id.id,
            },
        }


class TenderSubmissionSnapshot(models.Model):
    _name = 'tender.submission.snapshot'
    _description = 'Frozen Tender Submission File'

    tender_id = fields.Many2one('crm.lead', required=True, ondelete='restrict', index=True)
    name = fields.Char(required=True)
    filename = fields.Char()
    file_data = fields.Binary(attachment=False, required=True)
    checksum = fields.Char()
    library_document_id = fields.Many2one('documents.document', ondelete='set null')
    library_version = fields.Char()
    source_attachment_id = fields.Many2one('ir.attachment', ondelete='set null')

    def write(self, vals):
        raise UserError(_('Submitted files are frozen.'))

    def unlink(self):
        raise UserError(_('Submitted files are frozen.'))


class TenderStageException(models.TransientModel):
    _name = 'tender.stage.exception'
    _description = 'Authorized Tender Stage Exception'

    tender_id = fields.Many2one('crm.lead', required=True, readonly=True)
    stage_id = fields.Many2one('crm.stage', required=True, domain="[('x_is_tender_stage', '=', True)]")
    reason = fields.Text(required=True)
    outcome_type = fields.Selection([
        ('won', 'Won'), ('lost', 'Lost'), ('no_go', 'No-Go'), ('cancelled', 'Cancelled'),
    ], string='Outcome for closing stage')

    can_override_gates = fields.Boolean(compute='_compute_can_override_gates')

    @api.depends_context('uid')
    def _compute_can_override_gates(self):
        for record in self:
            record.can_override_gates = self.env.is_superuser() or self.env.user._is_admin()

    def action_apply(self):
        self.ensure_one()
        tender = self.tender_id
        if not tender.x_is_tender or not tender._can_tender_stage_exception() or not (self.reason or '').strip():
            raise UserError(_('A configured DM or system administrator must provide an exception reason.'))
        if not self.stage_id.x_is_tender_stage:
            raise UserError(_('Select a tender stage.'))
        is_admin = self.env.is_superuser() or self.env.user._is_admin()
        terminal = self.stage_id.x_tender_stage_code in ('won_lost', 'lost')
        if terminal and not is_admin:
            raise UserError(_('Use the award or loss workflow to close a tender.'))
        vals = {'stage_id': self.stage_id.id}
        if terminal:
            if not self.outcome_type or (self.stage_id.x_tender_stage_code == 'lost' and self.outcome_type == 'won'):
                raise UserError(_('Select an outcome compatible with the closing stage.'))
            vals['x_outcome_type'] = self.outcome_type
        context = {'_tender_exception_token': _STAGE_EXCEPTION}
        if is_admin:
            context['_tender_admin_stage_override'] = _ADMIN_STAGE_OVERRIDE
        tender.with_context(**context)._write_tender_stage(vals)
        tender.message_post(body=_('Stage exception by %(user)s to %(stage)s: %(reason)s',
                                   user=self.env.user.name, stage=self.stage_id.display_name, reason=self.reason))
        return {'type': 'ir.actions.act_window', 'res_model': 'crm.lead', 'res_id': tender.id,
                'view_mode': 'form', 'target': 'current'}


class DocumentsDocument(models.Model):
    _inherit = 'documents.document'

    tender_renewal_owner_id = fields.Many2one('res.users', string='Tender Renewal Owner')
    tender_valid_until = fields.Date(string='Tender Document Valid Until')
    tender_linked_lead_ids = fields.Many2many('crm.lead', compute='_compute_tender_linked_leads', string='Linked Tenders')

    def _compute_tender_linked_leads(self):
        lines = self.env['tender.checklist'].search([('library_document_id', 'in', self.ids)])
        for document in self:
            document.tender_linked_lead_ids = lines.filtered(lambda line: line.library_document_id == document).mapped('tender_id')
