from odoo import api, SUPERUSER_ID


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    category = env.ref('acme_tender_management.assessment_category_submission', raise_if_not_found=False)
    if category:
        category.write({'is_submission_document': True})
