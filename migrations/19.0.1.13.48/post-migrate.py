from odoo import api, SUPERUSER_ID


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    purchases = env['tender.document.purchase.request'].search([
        ('state', 'in', ('pending_dm', 'pending_dgm_gm')),
        ('approval_request_id', '!=', False),
    ])
    for purchase in purchases:
        request = purchase.approval_request_id
        if request.request_status != 'pending':
            continue
        lines = request.approver_ids
        # Preserve completed steps on legacy partially approved requests.
        if not lines.filtered(lambda line: line.status == 'approved'):
            lines.write({'required': False})
        waiting = lines.filtered(lambda line: line.status == 'waiting')
        waiting.write({'status': 'pending'})
        waiting._create_activity()
