def migrate(cr, version):
    from odoo import api, SUPERUSER_ID

    env = api.Environment(cr, SUPERUSER_ID, {})
    packages = env['tender.boq.package'].with_context(active_test=False).search([])
    env.add_to_compute(packages._fields['current_order_id'], packages)
    packages._recompute_recordset()
