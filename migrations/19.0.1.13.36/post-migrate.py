from odoo import api, SUPERUSER_ID


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    leads = env['crm.lead'].with_context(active_test=False).search([
        ('x_is_tender', '=', True), ('x_outcome_type', '!=', False),
        ('x_outcome_id', '=', False),
    ])
    for lead in leads:
        outcomes = env['tender.outcome'].search([('tender_id', '=', lead.id)])
        if len(outcomes) == 1 and outcomes.outcome_type == lead.x_outcome_type:
            lead.write({'x_outcome_id': outcomes.id})
        elif not outcomes:
            lead._ensure_final_outcome()
        # Conflicts remain intact and are visible in Outcome Linked Consistently.
