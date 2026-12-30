# -*- coding: utf-8 -*-
from odoo import models, fields, api, _
from odoo.exceptions import UserError, ValidationError

class TenderChecklist(models.Model):
    _name = 'tender.checklist'
    _description = 'Tender Submission Checklist Line'
    _order = 'sequence asc, id asc'

    tender_id = fields.Many2one(
        'crm.lead',
        string="Tender",
        required=True,
        ondelete='cascade',
        index=True
    )
    sequence = fields.Integer(string="Seq", default=10)
    document_code = fields.Char(string="Doc #")
    name = fields.Char(string="Document Description", required=True)
    is_mandatory = fields.Boolean(string="Mandatory", default=True)
    assessment_id = fields.Many2one('tender.assessment', string='Originating Assessment', index=True,
                                    ondelete='restrict', copy=False)
    finance_evidence_required = fields.Boolean(string='Finance Evidence Required')
    finance_evidence_owner_id = fields.Many2one('res.users', string='Finance Evidence Owner')
    _assessment_unique = models.Constraint('UNIQUE(tender_id, assessment_id)',
                                           'An assessment can only have one checklist line per tender.')

    @api.constrains('assessment_id', 'tender_id')
    def _check_assessment_tender(self):
        for line in self:
            if line.assessment_id and line.assessment_id.tender_id != line.tender_id:
                raise ValidationError(_('The assessment must belong to the same tender.'))

    source_type = fields.Selection([
        ('existing_record', 'Existing Record in Library'),
        ('template_draft', 'Template Draft'),
        ('drafted_no_template', 'Drafted Without Template'),
        ('extracted_filled', 'Extracted and Filled'),
        ('requested_external', 'Requested Externally'),
        ('product_attached', 'Attached per Product'),
        ('external_calc', 'External Calculation'),
    ], string="Source Type", default='template_draft', required=True)

    library_document_id = fields.Many2one(
        'documents.document',
        string="Linked Library Document",
        domain="[('type', '=', 'binary')]"
    )
    renewal_owner_id = fields.Many2one('res.users', related='library_document_id.tender_renewal_owner_id', readonly=False)
    library_valid_until = fields.Date(related='library_document_id.tender_valid_until', readonly=False)
    document_version = fields.Char(string="Version / Ref", default="v1.0")

    preparer_id = fields.Many2one('res.users', string="Preparer", default=lambda self: self.env.user)
    checker_id = fields.Many2one('res.users', string="Checker")
    reviewer_id = fields.Many2one('res.users', string="Reviewer")

    validity_date = fields.Date(string="Document Validity Date")
    is_valid_for_tender = fields.Boolean(
        string="Valid for Submission",
        compute='_compute_validity_warning',
        store=True,
        help="Checks whether document validity extends past tender submission deadline."
    )
    validity_warning = fields.Char(
        string="Validity Warning",
        compute='_compute_validity_warning',
        store=True
    )

    preparation_status = fields.Selection([
        ('not_started', 'Not Started'),
        ('drafting', 'Drafting'),
        ('ready', 'Ready for Review'),
    ], string="Preparation Status", default='not_started', required=True)

    review_status = fields.Selection([
        ('pending', 'Pending Review'),
        ('approved', 'Approved'),
        ('rejected', 'Rejected / Revisions Needed'),
    ], string="Review Status", default='pending', required=True)

    approved_file_checksum = fields.Char(readonly=True, copy=False)
    approval_request_id = fields.Many2one('approval.request', string='Odoo Approval', readonly=True, copy=False, ondelete='restrict')
    attachment_id = fields.Many2one('ir.attachment', string="Attached File / Submission Draft")
    submission_document_id = fields.Many2one('documents.document', string='Tender Submission Document', copy=False)
    submitted_document_id = fields.Many2one('documents.document', string='Submitted Copy', readonly=True, copy=False)
    edited_file = fields.Binary(string='Edited Template File', attachment=True, copy=False)
    edited_filename = fields.Char(copy=False)
    due_date = fields.Date(string="Due Date")
    notes = fields.Char(string="Remarks")

    def _has_submission_document(self):
        self.ensure_one()
        if self.source_type == 'template_draft':
            return bool(self.attachment_id and self.attachment_id != self.library_document_id.attachment_id)
        return bool(self.attachment_id or self.library_document_id)

    def _check_submission_editable(self):
        if any(line.tender_id.stage_id.x_tender_stage_code in ('submitted', 'under_evaluation', 'won_lost', 'lost') for line in self):
            raise UserError(_('Submitted checklist records are frozen.'))

    @api.model_create_multi
    def create(self, vals_list):
        self.browse()._check_submission_editable()
        tenders = self.env['crm.lead'].browse([v['tender_id'] for v in vals_list if v.get('tender_id')])
        if any(t.stage_id.x_tender_stage_code in ('submitted', 'under_evaluation', 'won_lost', 'lost') for t in tenders):
            raise UserError(_('Submitted checklist records are frozen.'))
        for vals in vals_list:
            if vals.get('submission_document_id'):
                document = self.env['documents.document'].browse(vals['submission_document_id']).exists()
                vals['attachment_id'] = document.attachment_id.id or False
            vals.update({'review_status': 'pending', 'reviewer_id': False, 'checker_id': False, 'approved_file_checksum': False})
        lines = super().create(vals_list)
        lines._schedule_document_followups()
        return lines

    def unlink(self):
        self._check_submission_editable()
        return super().unlink()

    def write(self, vals):
        self._check_submission_editable()
        if 'submission_document_id' in vals:
            document = self.env['documents.document'].browse(vals['submission_document_id']).exists()
            vals = dict(vals, attachment_id=document.attachment_id.id or False)
        if {'reviewer_id', 'checker_id', 'approved_file_checksum', 'approval_request_id', 'submitted_document_id'}.intersection(vals) or vals.get('review_status') in ('approved', 'rejected'):
            raise UserError(_('Use the checklist checking and review actions.'))
        document_fields = {'source_type', 'library_document_id', 'attachment_id', 'submission_document_id', 'document_version', 'validity_date'}
        if document_fields.intersection(vals):
            super(TenderChecklist, self).write({'submitted_document_id': False, 'review_status': 'pending', 'reviewer_id': False,
                                               'checker_id': False, 'approved_file_checksum': False, 'preparation_status': 'not_started'})
        result = super().write(vals)
        if {'source_type', 'preparer_id', 'due_date', 'finance_evidence_required',
            'finance_evidence_owner_id', 'attachment_id', 'library_document_id'}.intersection(vals):
            self._schedule_document_followups()
        return result

    def _schedule_document_followups(self):
        for line in self:
            if line.review_status == 'approved' or line._has_submission_document():
                continue
            tender = line.tender_id
            due = line.due_date or (tender.x_submission_deadline.date() if tender.x_submission_deadline
                                    else fields.Date.context_today(line))
            activity_type = self.env.ref('mail.mail_activity_data_todo')
            owners = []
            if line.source_type == 'requested_external':
                owners.append(('External document', line.preparer_id or tender.user_id))
            if line.finance_evidence_required:
                owner = line.finance_evidence_owner_id
                if not owner:
                    raise UserError(_('Assign a Finance evidence owner for %s.', line.name))
                owners.append(('Finance evidence', owner))
            for label, owner in owners:
                if not owner:
                    raise UserError(_('Assign a responsible user for %s.', line.name))
                tender._schedule_unique_tender_activity(
                    activity_type, _('%s: %s [checklist %s]', label, line.name, line.id),
                    _('Collect and attach the required checklist evidence.'), owner.id, due)

    def _invalidate_assessment_review(self):
        self._check_submission_editable()
        return super(TenderChecklist, self).write({
            'review_status': 'pending', 'reviewer_id': False, 'checker_id': False,
            'approved_file_checksum': False, 'preparation_status': 'not_started',
        })

    def action_download_library_document(self):
        self.ensure_one()
        document = self.library_document_id
        if not document or document.type != 'binary' or not document.attachment_id:
            raise UserError(_('Link a file from Documents first.'))
        document.check_access('read')
        return {'type': 'ir.actions.act_url', 'target': 'self',
                'url': f'/web/content/documents.document/{document.id}/raw?download=true&filename_field=name'}

    def action_download_submission_document(self):
        self.ensure_one()
        if self.submission_document_id:
            document = self.submission_document_id
            document.check_access('read')
            return {'type': 'ir.actions.act_url', 'target': 'self',
                    'url': f'/web/content/documents.document/{document.id}/raw?download=true&filename_field=name'}
        if not self.attachment_id:
            raise UserError(_('Attach the completed document first.'))
        self.attachment_id.check_access('read')
        return {'type': 'ir.actions.act_url', 'target': 'self',
                'url': f'/web/content/{self.attachment_id.id}?download=true'}

    def action_open_document_editor(self):
        self.ensure_one()
        return {'type': 'ir.actions.act_window', 'res_model': 'tender.checklist',
                'res_id': self.id, 'view_mode': 'form', 'target': 'new',
                'views': [(self.env.ref('acme_tender_management.view_tender_checklist_form').id, 'form')]}

    def action_attach_edited_template(self):
        self.ensure_one()
        if self.source_type != 'template_draft' or not self.edited_file or not self.edited_filename:
            raise UserError(_('Upload the edited template file with its filename first.'))
        tender = self.tender_id
        if not tender.x_documents_folder_id:
            tender._auto_create_tender_folder()
        if not tender.x_documents_folder_id:
            raise UserError(_('Create the tender Documents folder first.'))
        folder = self.env['documents.document'].search([
            ('folder_id', '=', tender.x_documents_folder_id.id), ('type', '=', 'folder'),
            ('name', '=', 'Submitted')], limit=1) or tender.x_documents_folder_id
        document = self.env['documents.document'].create({
            'name': self.edited_filename, 'type': 'binary', 'folder_id': folder.id,
            'datas': self.edited_file,
        })
        if not document.attachment_id:
            raise UserError(_('The uploaded document could not be saved.'))
        self.write({'submission_document_id': document.id, 'attachment_id': document.attachment_id.id,
                    'edited_file': False, 'edited_filename': False, 'preparation_status': 'ready'})
        return self.action_open_document_editor()

    @api.depends('validity_date', 'library_valid_until', 'tender_id.x_submission_deadline', 'tender_id.x_bid_valid_until')
    def _compute_validity_warning(self):
        for line in self:
            warning = False
            is_valid = True
            dates = [d for d in (line.tender_id.x_submission_deadline.date()
                     if line.tender_id.x_submission_deadline else False, line.tender_id.x_bid_valid_until) if d]
            valid_until = min((d for d in (line.validity_date, line.library_valid_until) if d), default=False)
            if valid_until and dates and valid_until < max(dates):
                is_valid = False
                warning = _('Document expires on %s before required validity date %s.', valid_until, max(dates))
            line.is_valid_for_tender = is_valid
            line.validity_warning = warning

    def action_mark_ready(self):
        self.write({'preparation_status': 'ready'})

    def _require_checklist_reviewer(self):
        if not (self.env.is_superuser() or self.env.user._is_admin() or self.env.user.has_group('acme_tender_management.group_tender_reviewer')
                or self.env.user.has_group('acme_tender_management.group_tender_approver')):
            raise UserError(_('Only a tender reviewer or approver can review checklist documents.'))

    def action_mark_checked(self):
        self._check_submission_editable()
        self._require_checklist_reviewer()
        if not (self.env.is_superuser() or self.env.user._is_admin()) and any(line.preparer_id == self.env.user for line in self):
            raise UserError(_('The preparer cannot check their own checklist document.'))
        if any(not line._has_submission_document() for line in self):
            raise UserError(_('Attach the completed document first.'))
        return super(TenderChecklist, self).write({'checker_id': self.env.user.id, 'preparation_status': 'ready'})

    def action_approve(self):
        self._check_submission_editable()
        self._require_checklist_reviewer()
        if any(not line._has_submission_document() for line in self):
            raise UserError(_('Attach the completed document before approving this checklist item.'))
        if any(line.is_mandatory and (not line.checker_id or line.preparation_status != 'ready') for line in self):
            raise UserError(_('Mark mandatory documents ready and checked before approval.'))
        if not (self.env.is_superuser() or self.env.user._is_admin()) and any(self.env.user in (line.preparer_id | line.checker_id) for line in self):
            raise UserError(_('The reviewer must be different from the preparer and checker.'))
        if not self.env.su:
            self.ensure_one()
            return self._request_odoo_checklist_approval()
        for line in self:
            attachment = line.attachment_id or line.library_document_id.attachment_id
            document = line._store_submitted_copy(attachment)
            super(TenderChecklist, line).write({'review_status': 'approved', 'reviewer_id': self.env.user.id,
                                               'submitted_document_id': document.id,
                                               'approved_file_checksum': attachment.checksum})
        return True

    def _store_submitted_copy(self, attachment):
        self.ensure_one()
        tender = self.tender_id
        if not tender.x_documents_folder_id:
            tender._auto_create_tender_folder()
        if not tender.x_documents_folder_id or not attachment or not attachment.datas:
            raise UserError(_('A tender folder and completed document are required.'))
        Documents = self.env['documents.document'].sudo()
        folder = Documents.search([
            ('folder_id', '=', tender.x_documents_folder_id.id),
            ('type', '=', 'folder'), ('name', '=', 'Submitted')], limit=1)
        if not folder:
            folder = Documents.create({'name': 'Submitted', 'type': 'folder',
                                       'folder_id': tender.x_documents_folder_id.id})
        existing = self.submitted_document_id.sudo()
        if existing and existing.folder_id == folder and existing.attachment_id.checksum == attachment.checksum:
            return existing
        document = Documents.create({'name': attachment.name or self.name, 'type': 'binary',
                                     'folder_id': folder.id, 'datas': attachment.datas})
        if document.attachment_id.checksum != attachment.checksum:
            raise UserError(_('The submitted copy does not match the reviewed document.'))
        return document

    def _has_valid_submitted_copy(self):
        self.ensure_one()
        document = self.submitted_document_id
        folder = document.folder_id
        source = self.attachment_id or self.library_document_id.attachment_id
        return bool(document and folder.name == 'Submitted' and folder.folder_id == self.tender_id.x_documents_folder_id
                    and source and document.attachment_id.checksum == source.checksum)

    def _checklist_approval_signature(self):
        self.ensure_one()
        attachment = self.attachment_id or self.library_document_id.attachment_id
        return repr((attachment.id, attachment.checksum, self.document_version, self.source_type))

    def _request_odoo_checklist_approval(self):
        self.ensure_one()
        signature = self._checklist_approval_signature()
        if self.approval_request_id:
            old = self.approval_request_id.sudo()
            if old.request_status == 'pending' and old.x_tender_card_signature == signature and old.approver_ids.user_id == self.env.user:
                return old.action_open_tender_card()
            if old.request_status == 'pending':
                old.action_cancel()
        company = self.tender_id.company_id
        request = self.env['approval.request'].sudo().with_company(company).create({
            'name': _('Submission Document: %s', self.name),
            'category_id': self.env.ref('acme_tender_management.approval_cat_tender_checklist').id,
            'company_id': company.id, 'request_owner_id': self.preparer_id.id or self.env.user.id,
            'x_tender_card_type': 'checklist', 'x_tender_card_tender_id': self.tender_id.id,
            'x_tender_checklist_id': self.id, 'x_tender_card_reference': self.document_code or self.name,
            'x_tender_card_signature': signature,
            'approver_ids': [(0, 0, {'user_id': self.env.user.id, 'required': True})],
        })
        attachment = self.attachment_id or self.library_document_id.attachment_id
        attachment.sudo().copy({'res_model': 'approval.request', 'res_id': request.id})
        super(TenderChecklist, self.sudo()).write({'approval_request_id': request.id})
        request.action_confirm()
        return request.action_open_tender_card()

    def action_reject(self):
        self._check_submission_editable()
        self._require_checklist_reviewer()
        return super(TenderChecklist, self).write({'review_status': 'rejected', 'reviewer_id': self.env.user.id})

    @api.model
    def get_standard_24_package(self):
        """Returns the standard 24-document package definitions (Spec Section 9.2)."""
        return [
            {'code': '01', 'name': 'Covering letter', 'source': 'template_draft', 'mandatory': True},
            {'code': '02', 'name': 'Licence', 'source': 'existing_record', 'mandatory': True},
            {'code': '03', 'name': 'Power of attorney', 'source': 'existing_record', 'mandatory': True},
            {'code': '04', 'name': 'Bid submission sheet', 'source': 'extracted_filled', 'mandatory': True},
            {'code': '05', 'name': 'Bidder form', 'source': 'extracted_filled', 'mandatory': True},
            {'code': '06', 'name': 'Bill of quantity (BOQ)', 'source': 'extracted_filled', 'mandatory': True},
            {'code': '07', 'name': 'Audited financial report and financial fitness evidence', 'source': 'existing_record', 'mandatory': True},
            {'code': '08', 'name': "Manufacturer's authorization", 'source': 'requested_external', 'mandatory': True},
            {'code': '09', 'name': 'Quality and test certificates', 'source': 'product_attached', 'mandatory': True},
            {'code': '10', 'name': 'Implementation schedule', 'source': 'template_draft', 'mandatory': True},
            {'code': '11', 'name': 'Technical compliance sheet', 'source': 'extracted_filled', 'mandatory': True},
            {'code': '12', 'name': 'Technical proposal', 'source': 'template_draft', 'mandatory': True},
            {'code': '13', 'name': 'Sizing and design calculations', 'source': 'external_calc', 'mandatory': False},
            {'code': '14', 'name': 'Technical datasheet and catalogue', 'source': 'product_attached', 'mandatory': True},
            {'code': '15', 'name': 'Satisfactory execution certificates', 'source': 'existing_record', 'mandatory': True},
            {'code': '16', 'name': 'Work methodology', 'source': 'existing_record', 'mandatory': True},
            {'code': '17', 'name': 'Equipment list and ownership proof', 'source': 'existing_record', 'mandatory': True},
            {'code': '18', 'name': 'Key personnel (CVs & credentials)', 'source': 'existing_record', 'mandatory': True},
            {'code': '19', 'name': 'Warranty declaration', 'source': 'template_draft', 'mandatory': True},
            {'code': '20', 'name': 'Delivery and completion schedule', 'source': 'template_draft', 'mandatory': True},
            {'code': '21', 'name': 'Terms and conditions', 'source': 'template_draft', 'mandatory': True},
            {'code': '22', 'name': 'After-sales statement', 'source': 'template_draft', 'mandatory': True},
            {'code': '23', 'name': 'Declaration to provide training', 'source': 'template_draft', 'mandatory': True},
            {'code': '24', 'name': 'Company profile', 'source': 'existing_record', 'mandatory': True},
        ]

