from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    lines = env['sale.order.line'].search([
        ('order_id.x_is_tender_quotation', '=', True),
        ('display_type', '=', False),
        ('x_item_ref', '!=', False),
    ])
    lines._ensure_tender_bom_rows()
    tenders = lines.mapped('order_id.x_tender_id')
    tenders._sync_bill_summaries()
