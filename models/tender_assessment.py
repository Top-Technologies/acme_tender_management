# -*- coding: utf-8 -*-
from odoo import models, fields, api, _
from odoo.exceptions import UserError, ValidationError

class TenderAssessment(models.Model):
    _name = 'tender.assessment'
    _description = 'Tender Requirement Assessment Line'
    _order = 'is_mandatory desc, id asc'

    tender_id = fields.Many2one(
        'crm.lead',
        string="Tender",
        required=True,
        ondelete='cascade',
        index=True
    )
    category = fields.Selection([
        ('scope', 'Scope of Work'),
        ('eligibility', 'Eligibility & Legal'),
        ('technical', 'Technical Specifications'),
        ('commercial', 'Commercial & Payment Terms'),
        ('evaluation_criteria', 'Evaluation Criteria'),
        ('submission_document', 'Submission Documents'),
        ('date', 'Key Deadlines'),
        ('security', 'Bid / Performance Security'),
        ('risk', 'Identified Risks & Liabilities'),
    ], string="Legacy Category", required=False, copy=False)
    category_id = fields.Many2one(
        'tender.assessment.category', string="Category",
        default=lambda self: self.env.ref(
            'acme_tender_management.assessment_category_technical', raise_if_not_found=False
        ),
        ondelete='restrict',
    )

    requirement = fields.Text(string="Requirement / Clause Description", required=True)
    source_page_clause = fields.Char(string="Source Page / Clause")
    is_mandatory = fields.Boolean(string="Mandatory", default=True)

    assessment = fields.Selection([
        ('meets', 'Meets Fully'),
        ('partly_meets', 'Partly Meets'),
        ('does_not_meet', 'Does Not Meet'),
    ], string="Assessment", default='meets', required=True)

    failure_type = fields.Selection([
        ('none', 'None'),
        ('mandatory_failure', 'Mandatory Failure'),
        ('manageable_risk', 'Manageable Risk'),
    ], string="Failure Type", default='none')

    evidence = fields.Text(string="Evidence / Reference")
    attachment_id = fields.Many2one('ir.attachment', string="Attached Evidence")
    gap = fields.Text(string="Identified Gap")
    owner_id = fields.Many2one('res.users', string="Action Owner", default=lambda self: self.env.user)
    document_source_type = fields.Selection([
        ('existing_record', 'Existing Record in Library'), ('template_draft', 'Template Draft'),
        ('drafted_no_template', 'Drafted Without Template'), ('extracted_filled', 'Extracted and Filled'),
        ('requested_external', 'Requested Externally'), ('product_attached', 'Attached per Product'),
        ('external_calc', 'External Calculation'),
    ], default='template_draft', string='Submission Document Source')
    library_document_id = fields.Many2one('documents.document', string='Submission Library Document',
                                          domain="[('type', '=', 'binary')]")
    document_version = fields.Char(default='v1.0')
    document_valid_until = fields.Date()
    document_due_date = fields.Date()
    finance_evidence_required = fields.Boolean(string='Finance Evidence Required')
    finance_evidence_owner_id = fields.Many2one('res.users', string='Finance Evidence Owner')

    def _is_submission_document(self):
        self.ensure_one()
        standard = self.env.ref('acme_tender_management.assessment_category_submission', raise_if_not_found=False)
        return bool(self.category_id.is_submission_document or self.category_id == standard
                    or self.category == 'submission_document')

    def write(self, vals):
        material = {'tender_id', 'category_id', 'category', 'requirement', 'source_page_clause',
                    'is_mandatory', 'document_source_type', 'library_document_id', 'document_version',
                    'document_valid_until', 'document_due_date', 'finance_evidence_required',
                    'finance_evidence_owner_id'}
        if material.intersection(vals):
            linked = self.env['tender.checklist'].sudo().search([('assessment_id', 'in', self.ids)])
            if linked:
                linked._check_submission_editable()
                if 'tender_id' in vals and any(line.tender_id.id != vals['tender_id'] for line in linked):
                    raise UserError(_('A linked assessment cannot be moved to another tender.'))
                result = super().write(vals)
                linked._invalidate_assessment_review()
                return result
        return super().write(vals)
    action = fields.Text(string="Mitigation Action")

    @api.model_create_multi
    def create(self, vals_list):
        Category = self.env['tender.assessment.category']
        default_category = Category.search([('name', '=', 'Technical Specifications')], limit=1) or Category.search([], limit=1)
        for vals in vals_list:
            if not vals.get('category_id'):
                if not default_category:
                    raise UserError(_('Create at least one requirement assessment category before adding assessment lines.'))
                vals['category_id'] = default_category.id
        return super().create(vals_list)

    @api.constrains('category_id')
    def _check_category_id(self):
        if any(not line.category_id for line in self):
            raise ValidationError(_('Select a requirement assessment category.'))

    @api.model
    def _migrate_legacy_categories(self):
        category_names = {
            'scope': 'Scope of Work',
            'eligibility': 'Eligibility & Legal',
            'technical': 'Technical Specifications',
            'commercial': 'Commercial & Payment Terms',
            'evaluation_criteria': 'Evaluation Criteria',
            'submission_document': 'Submission Documents',
            'date': 'Key Deadlines',
            'security': 'Bid / Performance Security',
            'risk': 'Identified Risks & Liabilities',
        }
        for legacy_value, name in category_names.items():
            category = self.env['tender.assessment.category'].search([('name', '=', name)], limit=1)
            if category:
                self.sudo().search([
                    ('category_id', '=', False), ('category', '=', legacy_value),
                ]).write({'category_id': category.id})

    status = fields.Selection([
        ('draft', 'Draft'),
        ('in_progress', 'In Progress'),
        ('cleared', 'Cleared / Compliant'),
        ('failed', 'Disqualifying Failure'),
    ], string="Status", default='draft', required=True)

    @api.onchange('assessment', 'is_mandatory')
    def _onchange_assessment(self):
        if self.assessment == 'does_not_meet':
            if self.is_mandatory:
                self.failure_type = 'mandatory_failure'
                self.status = 'failed'
            else:
                self.failure_type = 'manageable_risk'
                self.status = 'in_progress'
        elif self.assessment == 'partly_meets':
            self.failure_type = 'manageable_risk'
            self.status = 'in_progress'
        else:
            self.failure_type = 'none'
            self.status = 'cleared'


class TenderAssessmentCategory(models.Model):
    _name = 'tender.assessment.category'
    _description = 'Tender Requirement Assessment Category'
    _order = 'sequence, name'

    name = fields.Char(required=True, translate=True)
    sequence = fields.Integer(default=10)
    active = fields.Boolean(default=True)
    is_submission_document = fields.Boolean(string='Submission Document Category')

    _category_name_unique = models.Constraint('UNIQUE(name)', 'Assessment category names must be unique.')

