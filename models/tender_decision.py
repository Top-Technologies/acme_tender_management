# -*- coding: utf-8 -*-
from odoo import models, fields, api, _
from odoo.exceptions import UserError

class TenderDecision(models.Model):
    _name = 'tender.decision'
    _description = 'Tender Go / No-Go Decision Record'
    _inherit = ['mail.thread', 'mail.activity.mixin']

    tender_id = fields.Many2one(
        'crm.lead',
        string="Tender",
        required=True,
        ondelete='cascade',
        index=True
    )
    name = fields.Char(string="Reference", compute='_compute_name', store=True)

    decision = fields.Selection([
        ('go', 'Go'),
        ('conditional_go', 'Conditional Go'),
        ('no_go', 'No-Go'),
    ], string="Decision", default='go', required=True, tracking=True)
    required_approval_role = fields.Selection([('dm', 'DM'), ('dgm', 'DGM'), ('gm', 'GM')], string="Required Decision Authority", default='dm', required=True)

    reasons = fields.Text(string="Reasons / Assessment Summary", required=True, tracking=True)

    state = fields.Selection([
        ('draft', 'Draft'),
        ('submitted', 'Submitted to EDM'),
        ('pending_reviewer', 'Pending Delegated Review'),
        ('reviewed', 'Reviewed by EDM'),
        ('pending_dm', 'Pending DM Approval'),
        ('pending_dgm', 'Pending DGM Approval'),
        ('approved', 'Authorized by DM/DGM/GM'),
        ('rejected', 'Rejected'),
    ], string="Status", default='draft', tracking=True)

    recommended_by_id = fields.Many2one(
        'res.users',
        string="Recommended by (Sales Engineer)",
        default=lambda self: self.env.user,
        readonly=True,
        tracking=True
    )
    reviewed_by_id = fields.Many2one(
        'res.users',
        string="Reviewed by (EDM)",
        readonly=True,
        tracking=True
    )
    reviewed_date = fields.Datetime(string='EDM Review Date', readonly=True, copy=False)
    reviewer_id = fields.Many2one('res.users', string='Delegated Reviewer', tracking=True, copy=False)
    delegated_reviewed_by_id = fields.Many2one('res.users', string='Reviewed by Delegate', readonly=True, copy=False)
    delegated_review_date = fields.Datetime(string='Delegate Review Date', readonly=True, copy=False)
    dm_approved_by_id = fields.Many2one('res.users', string='Approved by (DM)', readonly=True, copy=False, tracking=True)
    dm_approval_date = fields.Datetime(string='DM Approval Date', readonly=True, copy=False)
    authorized_by_id = fields.Many2one(
        'res.users',
        string="Authorized by (DM / DGM / GM)",
        tracking=True
    )
    approval_date = fields.Datetime(string="Authorization Date", readonly=True)
    approval_role = fields.Selection([('dm', 'DM'), ('dgm', 'DGM'), ('gm', 'GM')], readonly=True, copy=False)
    approval_request_id = fields.Many2one('approval.request', string='Odoo Approval', readonly=True, copy=False, ondelete='restrict')
    x_can_submit_for_review = fields.Boolean(compute='_compute_user_action_rights')
    x_can_review_edm = fields.Boolean(compute='_compute_user_action_rights')
    x_can_authorize = fields.Boolean(compute='_compute_user_action_rights')
    x_can_authorize_dm = fields.Boolean(compute='_compute_user_action_rights')
    x_can_authorize_dgm = fields.Boolean(compute='_compute_user_action_rights')
    x_can_complete_delegated_review = fields.Boolean(compute='_compute_user_action_rights')

    accepted_assessment_ids = fields.Many2many('tender.assessment', string='Accepted Mandatory Failures', domain="[('tender_id', '=', tender_id)]")

    condition_ids = fields.One2many(
        'tender.decision.condition',
        'decision_id',
        string="Open Conditions & Action Items"
    )

    @api.depends_context('uid')
    @api.depends('state', 'recommended_by_id', 'reviewed_by_id', 'reviewer_id', 'required_approval_role', 'tender_id.company_id', 'tender_id.company_id.tender_employee_ids', 'tender_id.company_id.tender_employee_ids.job_id', 'tender_id.company_id.tender_employee_ids.user_id')
    def _compute_user_action_rights(self):
        admin = self._is_tender_admin()
        user = self.env.user
        for rec in self:
            rec.x_can_submit_for_review = bool(admin or (rec.state == 'draft' and rec.recommended_by_id == user and rec._is_tender_preparer()))
            edm = rec.tender_id.company_id._get_tender_role_user('edm', required=False)
            edm_access = user.has_group('acme_tender_management.group_tender_reviewer')
            rec.x_can_review_edm = bool(admin or (rec.state == 'submitted' and edm_access and edm == user and rec.recommended_by_id != user))
            rec.x_can_complete_delegated_review = bool(rec.state == 'pending_reviewer' and rec.reviewer_id == user)
            approver_access = user.has_group('acme_tender_management.group_tender_approver')
            dm = rec.tender_id.company_id._get_tender_role_user('dm', required=False)
            eligible = approver_access and user not in (rec.recommended_by_id | rec.reviewed_by_id)
            rec.x_can_authorize_dm = bool(rec.state in ('pending_dm', 'pending_dgm') and (admin or (eligible and dm == user)))
            rec.x_can_authorize_dgm = False
            rec.x_can_authorize = bool(rec.x_can_authorize_dm or rec.x_can_authorize_dgm)

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            vals.update({
                'state': 'draft',
                'recommended_by_id': self.env.user.id,
                'reviewed_by_id': False,
                'authorized_by_id': False,
                'approval_date': False,
                'approval_role': False,
                'required_approval_role': 'dm',
                'dm_approved_by_id': False,
                'dm_approval_date': False,
            })
        return super().create(vals_list)

    @api.depends('tender_id', 'decision')
    def _compute_name(self):
        for rec in self:
            dec_label = dict(rec._fields['decision'].selection).get(rec.decision, '')
            tnd_name = rec.tender_id.x_tender_code or rec.tender_id.name or 'New'
            rec.name = f"Decision: {dec_label} ({tnd_name})"

    def action_submit_for_review(self):
        is_admin = self._is_tender_admin()
        for rec in self:
            if not is_admin and (rec.state != 'draft' or not rec._is_tender_preparer() or rec.recommended_by_id != self.env.user):
                raise UserError(_("Only the Sales Engineer can submit a draft decision for EDM review."))
        super(TenderDecision, self).write({'state': 'submitted'})
        self.tender_id.message_post(
            body=_("Go/No-Go Decision submitted for EDM review. Proposed Decision: %s", self.decision)
        )

    def action_review_edm(self):
        is_admin = self._is_tender_admin()
        for rec in self:
            rec._require_tender_role('edm', 'review')
            if rec.state != 'submitted' and not is_admin:
                raise UserError(_("Only a decision submitted to EDM can be reviewed."))
            if rec.recommended_by_id == self.env.user and not is_admin:
                raise UserError(_("The decision preparer cannot perform the EDM review."))
        super(TenderDecision, self).write({
            'state': 'pending_dm',
            'reviewed_by_id': self.env.user.id,
            'reviewed_date': fields.Datetime.now(),
        })
        self.activity_feedback(['mail.mail_activity_data_todo'])
        for rec in self:
            dm = rec.tender_id.company_id._get_tender_role_user('dm', required=False)
            if not dm:
                raise UserError(_('Configure a Tender DM on the company before approving the decision.'))
            rec._create_odoo_approval()
            if dm:
                rec.activity_schedule('mail.mail_activity_data_todo', user_id=dm.id, summary=_('DM Approval: Tender Decision %s', rec.name), note=_('EDM reviewed the Go/No-Go decision. Please authorize or reject it.'))
        self.tender_id.message_post(
            body=_("Go/No-Go Decision reviewed and endorsed by EDM (%s). Awaiting DM authorization.", self.env.user.name)
        )

    def _create_odoo_approval(self):
        self.ensure_one()
        if self.approval_request_id:
            return self.approval_request_id
        company = self.tender_id.company_id
        users = company._get_tender_role_user('dm', required=False)
        users -= self.recommended_by_id | self.reviewed_by_id
        if not users:
            raise UserError(_('Configure an independent decision approver before submitting to Odoo Approvals.'))
        employee = self.env['hr.employee'].sudo().search([
            ('user_id', '=', self.recommended_by_id.id), ('company_id', '=', company.id)], limit=1)
        request = self.env['approval.request'].sudo().with_company(company).create({
            'x_tender_card_type': 'go_no_go',
            'x_tender_decision_id': self.id,
            'x_tender_card_tender_id': self.tender_id.id,
            'x_tender_card_reference': self.name,
            'x_tender_card_description': self.reasons,
            'x_tender_card_employee_id': employee.id or False,
            'name': self.name,
            'category_id': self.env.ref('acme_tender_management.approval_cat_tender_go_no_go').id,
            'company_id': company.id,
            'request_owner_id': self.recommended_by_id.id,
            'partner_id': self.tender_id.partner_id.id,
            'reference': self.tender_id.x_tender_code or self.name,
            'reason': self.reasons,
            'approver_ids': [(0, 0, {'user_id': user.id, 'required': False}) for user in users],
        })
        # The decision record is the supporting document for this approval.
        import base64
        self.env['ir.attachment'].sudo().create({
            'name': 'Go-No-Go.txt', 'res_model': 'approval.request', 'res_id': request.id,
            'type': 'binary', 'datas': base64.b64encode(('%s\n%s\n%s' % (
                self.name, self.decision, self.reasons or '')).encode()),
        })
        super(TenderDecision, self.sudo()).write({'approval_request_id': request.id})
        request.action_confirm()
        return request

    def action_open_odoo_approval(self):
        self.ensure_one()
        return self.approval_request_id.action_open_tender_card()

    def action_complete_delegated_review(self):
        for rec in self:
            if rec.state != 'pending_reviewer' or rec.reviewer_id != self.env.user:
                raise UserError(_('Only the assigned reviewer can complete this delegated review.'))
        for rec in self:
            super(TenderDecision, rec).write({
                'state': 'submitted',
                'delegated_reviewed_by_id': self.env.user.id,
                'delegated_review_date': fields.Datetime.now(),
            })
            rec.activity_feedback(['mail.mail_activity_data_todo'])
            edm = rec.tender_id.company_id._get_tender_role_user('edm', required=False)
            if edm:
                rec.activity_schedule(
                    activity_type_id=self.env.ref('mail.mail_activity_data_todo').id,
                    user_id=edm.id,
                    summary=_('Delegated Review Complete: %s', rec.name),
                    note=_('%s completed the delegated review. Please review and endorse or return the decision.', self.env.user.name),
                )
            rec.tender_id.message_post(body=_('%s completed the delegated Go/No-Go review. It is ready for EDM review.', self.env.user.name))
        return True

    def action_approve(self):
        if not self.env.su and any(self.mapped('approval_request_id')):
            raise UserError(_('Authorize this decision in Odoo Approvals.'))
        is_admin = self._is_tender_admin()
        roles = []
        for rec in self:
            if rec.state not in ('pending_dm', 'pending_dgm') and not is_admin:
                raise UserError(_("The decision must pass EDM review before manager authorization."))
            role = 'dm'
            rec._require_tender_role(role, 'approve')
            if (rec.recommended_by_id == self.env.user or rec.reviewed_by_id == self.env.user) and not is_admin:
                raise UserError(_("The preparer or EDM reviewer cannot authorize this decision."))
            if rec.decision == 'conditional_go' and (not (rec.reasons or '').strip() or not rec.condition_ids
                    or any(not c.owner_id for c in rec.condition_ids)):
                raise UserError(_('Conditional Go requires reasons, conditions and owners.'))
            if any(a.tender_id != rec.tender_id for a in rec.accepted_assessment_ids):
                raise UserError(_('Accepted assessments must belong to this tender.'))
            if rec.decision == 'no_go' and not (rec.reasons or '').strip() and not is_admin:
                raise UserError(_('No-Go requires a justification.'))
            roles.append(role)
        if len(set(roles)) > 1:
            raise UserError(_('Approve decisions at one workflow stage at a time.'))
        role = roles[0]
        authorization_vals = {
            'state': 'approved',
            'authorized_by_id': self.env.user.id,
            'approval_date': fields.Datetime.now(),
            'approval_role': role,
        }
        if role == 'dm':
            authorization_vals.update({'dm_approved_by_id': self.env.user.id, 'dm_approval_date': fields.Datetime.now()})
        super(TenderDecision, self).write(authorization_vals)
        self.activity_feedback(['mail.mail_activity_data_todo'])
        self.tender_id._record_approved_tender_decision(self)
        if self.decision in ('go', 'conditional_go'):
            prep_stage = self.env.ref('acme_tender_management.stage_tender_preparation', raise_if_not_found=False)
            if prep_stage:
                self.tender_id._write_tender_stage({'stage_id': prep_stage.id})
        elif self.decision == 'no_go':
            won_lost_stage = self.env.ref('acme_tender_management.stage_tender_lost', raise_if_not_found=False)
            lost_vals = {
                'x_outcome_type': 'no_go',
                'x_lost_reason_id': self.env.ref('acme_tender_management.lost_reason_tender_no_bid').id,
                'active': False,
            }
            if won_lost_stage:
                lost_vals['stage_id'] = won_lost_stage.id
            self.tender_id._write_tender_stage(lost_vals)
        # If conditional go, create activities for open conditions
        if self.decision == 'conditional_go':
            for cond in self.condition_ids.filtered(lambda c: not c.is_done):
                cond.action_create_activity()

        self.tender_id.message_post(
            body=_(
                "Go/No-Go Decision formally AUTHORIZED by %(role)s %(user)s. Decision: %(decision)s.",
                role=role.upper(),
                user=self.env.user.name,
                decision=dict(self._fields['decision'].selection).get(self.decision),
            )
        )

    def action_reject(self):
        is_admin = self._is_tender_admin()
        for rec in self:
            if (rec.state not in ('pending_dm', 'pending_dgm') or rec.decision != 'no_go' or not (rec.reasons or '').strip()) and not is_admin:
                raise UserError(_("No-Go requires a decision awaiting DM or DGM approval and a justification."))
        return self.action_approve()

    def _is_tender_preparer(self):
        return self.env.user.has_group('acme_tender_management.group_tender_user') or self.env.user.has_group('acme_tender_management.group_tender_manager')

    def _is_tender_admin(self):
        return self.env.is_superuser() or self.env.user._is_admin() or self.env.user.has_group('acme_tender_management.group_tender_manager')

    def _decision_approval_role(self):
        return self.required_approval_role

    def _require_tender_role(self, role, action):
        company = self.tender_id.company_id
        configured = company._get_tender_role_user(role, required=not (self.env.is_superuser() or self.env.user._is_admin()))
        group_xmlid = 'acme_tender_management.group_tender_reviewer' if role == 'edm' else 'acme_tender_management.group_tender_approver'
        role_access = self.env.user.has_group(group_xmlid)
        if not (self.env.is_superuser() or self.env.user._is_admin() or (role_access and configured == self.env.user)):
            label = role.upper()
            raise UserError(_("You are not authorized to %s this tender. The required approval role is %s.", action, label))

    def write(self, vals):
        if {'decision', 'reasons'}.intersection(vals) and not self.env.su:
            if any(rec.state == 'approved' for rec in self):
                raise UserError(_('An authorized Go/No-Go decision and its justification cannot be changed.'))
        if {'recommended_by_id', 'reviewed_by_id'} & vals.keys() and not self.env.su:
            raise UserError(_('Recommended By and Reviewed By are assigned automatically and cannot be changed.'))
        protected = {'state', 'reviewed_by_id', 'reviewed_date', 'delegated_reviewed_by_id', 'delegated_review_date', 'dm_approved_by_id', 'dm_approval_date', 'authorized_by_id', 'approval_date', 'approval_role'}
        if protected.intersection(vals) and not self._is_tender_admin():
            raise UserError(_("Tender approval details can only be changed through the authorized workflow actions."))
        if {'decision', 'reasons', 'recommended_by_id'}.intersection(vals) and not self._is_tender_admin():
            for rec in self:
                if rec.state != 'draft' or rec.recommended_by_id != self.env.user:
                    raise UserError(_("Only the original preparer can edit a draft recommendation, and it is locked after submission."))
        if 'required_approval_role' in vals:
            for rec in self:
                is_edm = self.env.user.has_group('acme_tender_management.group_tender_reviewer') and rec.tender_id.company_id._get_tender_role_user('edm', required=False) == self.env.user
                is_admin = self.env.is_superuser() or self.env.user._is_admin() or self.env.user.has_group('acme_tender_management.group_tender_manager')
                if rec.state != 'submitted' or not (is_edm or is_admin):
                    raise UserError(_('Only EDM can select the required authority after the decision is submitted for review.'))
        if 'reviewer_id' in vals:
            for rec in self:
                is_edm = self.env.user.has_group('acme_tender_management.group_tender_reviewer') and rec.tender_id.company_id._get_tender_role_user('edm', required=False) == self.env.user
                is_admin = self.env.is_superuser() or self.env.user._is_admin() or self.env.user.has_group('acme_tender_management.group_tender_manager')
                if rec.state != 'submitted' or rec.delegated_reviewed_by_id or not (is_edm or is_admin):
                    raise UserError(_('Only EDM can assign a delegated Go/No-Go reviewer before review starts.'))
                reviewer = self.env['res.users'].browse(vals['reviewer_id'])
                if reviewer and (reviewer == rec.recommended_by_id or reviewer == self.env.user):
                    raise UserError(_('Choose a reviewer other than the decision preparer and EDM.'))
                if reviewer and not reviewer.has_group('acme_tender_management.group_tender_reviewer'):
                    raise UserError(_('The delegated reviewer must have the Tender Reviewer role.'))
        result = super().write(vals)
        if vals.get('reviewer_id'):
            for rec in self.filtered(lambda decision: decision.state == 'submitted' and decision.reviewer_id):
                super(TenderDecision, rec).write({'state': 'pending_reviewer'})
                rec.activity_schedule(
                    activity_type_id=self.env.ref('mail.mail_activity_data_todo').id,
                    user_id=rec.reviewer_id.id,
                    summary=_('Review Go/No-Go Decision: %s', rec.name),
                    note=_('The EDM delegated this Go/No-Go decision to you for review. Open the decision and mark the review complete.'),
                )
                rec.tender_id.message_post(body=_('EDM delegated the Go/No-Go decision to %s for review.', rec.reviewer_id.name))
        return result


class TenderDecisionCondition(models.Model):
    _name = 'tender.decision.condition'
    _description = 'Tender Decision Open Condition'

    decision_id = fields.Many2one('tender.decision', string="Decision", required=True, ondelete='cascade')
    name = fields.Char(string="Condition / Pre-requisite", required=True)
    owner_id = fields.Many2one('res.users', string="Condition Owner", required=True, default=lambda self: self.env.user)
    due_date = fields.Date(string="Due Date")
    is_done = fields.Boolean(string="Fulfilled / Cleared", default=False)
    notes = fields.Text(string="Fulfillment Evidence / Notes")

    def action_create_activity(self):
        if self.owner_id and self.decision_id.tender_id:
            self.decision_id.tender_id.activity_schedule(
                activity_type_id=self.env.ref('mail.mail_activity_data_todo').id,
                summary=_("Tender Go/No-Go Condition: %s", self.name),
                user_id=self.owner_id.id,
                date_deadline=self.due_date or fields.Date.today(),
            )

