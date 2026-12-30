from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    lines = env['sale.order.line'].sudo().search([
        ('order_id.x_is_tender_quotation', '=', True),
        ('display_type', '=', False),
    ])
    lines._compute_boq_amount()
    tenders = env['crm.lead'].sudo().search([('x_is_tender', '=', True)])
    tenders._sync_bill_summaries()
