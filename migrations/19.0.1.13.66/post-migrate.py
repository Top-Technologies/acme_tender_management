from odoo import api, SUPERUSER_ID


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    cr.execute('SELECT kind, opening_id, user_id FROM acme_tender_attendee_migration')
    for kind, opening_id, user_id in cr.fetchall():
        opening = env[f'tender.opening.{kind}'].browse(opening_id).exists()
        user = env['res.users'].browse(user_id).exists()
        if not opening or not user:
            continue
        employees = env['hr.employee'].with_context(active_test=False).search([
            ('user_id', '=', user.id), ('company_id', '=', opening.company_id.id)])
        if len(employees) == 1:
            opening.write({'acme_attendees': [(4, employees.id)]})
        else:
            previous = opening.acme_attendees_legacy or ''
            opening.acme_attendees_legacy = '\n'.join(filter(None, [previous, user.display_name]))
    # Match only exact, unambiguous historical names; retain the original text.
    for kind in ('tech', 'fin'):
        for opening in env[f'tender.opening.{kind}'].search([('acme_attendees_legacy', '!=', False)]):
            import re
            names = re.split(r'[;,\n]+', opening.acme_attendees_legacy or '')
            for name in filter(None, (n.strip() for n in names)):
                employees = env['hr.employee'].with_context(active_test=False).search([
                    ('name', '=', name), ('company_id', '=', opening.company_id.id)])
                if len(employees) == 1:
                    opening.write({'acme_attendees': [(4, employees.id)]})
    cr.execute('DROP TABLE acme_tender_attendee_migration')
