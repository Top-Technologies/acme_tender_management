from odoo import api, SUPERUSER_ID


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    leads = env['crm.lead'].with_context(active_test=False).search([
        ('x_is_tender', '=', True), ('x_outcome_type', '!=', False),
        ('x_outcome_id', '=', False),
    ])
    for lead in leads:
        existing = env['tender.outcome'].search([('tender_id', '=', lead.id)], limit=1)
        if existing:
            lead.write({'x_outcome_id': existing.id})
        else:
            lead._ensure_final_outcome()
