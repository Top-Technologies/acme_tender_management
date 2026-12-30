from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    Bank = env['tender.bank'].with_context(active_test=False)
    Tender = env['crm.lead'].with_context(active_test=False)

    banks_by_name = {
        (bank.name or '').strip().casefold(): bank
        for bank in Bank.search([])
        if (bank.name or '').strip()
    }
    tenders = Tender.search([
        ('x_is_tender', '=', True),
        ('x_bank_name', '!=', False),
        ('x_bid_security_bank_id', '=', False),
    ])
    for tender in tenders:
        name = (tender.x_bank_name or '').strip()
        if not name:
            continue
        bank = banks_by_name.get(name.casefold())
        if not bank:
            bank = Bank.create({'name': name})
            banks_by_name[name.casefold()] = bank
        tender.write({'x_bid_security_bank_id': bank.id})
