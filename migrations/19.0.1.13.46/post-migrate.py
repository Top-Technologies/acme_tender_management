from odoo import api, SUPERUSER_ID
from odoo.tools import html2plaintext


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})

    def populate(request, tender, values):
        if not request or request.x_tender_card_type:
            return
        owner = request.request_owner_id or env.user
        values.update({
            'x_tender_card_tender_id': tender.id,
            'x_tender_card_client_id': tender.partner_id.id or False,
            **request._tender_card_owner_values(owner.id, tender),
        })
        if not values.get('x_tender_card_currency_id'):
            values['x_tender_card_currency_id'] = tender.company_id.currency_id.id
        request.write(values)

    for purchase in env['tender.document.purchase.request'].search([('approval_request_id', '!=', False)]):
        populate(purchase.approval_request_id, purchase.lead_id, {
            'x_tender_card_type': 'document_purchase', 'x_tender_card_amount': purchase.amount,
            'x_tender_card_currency_id': purchase.currency_id.id,
            'x_tender_card_reference': purchase.purpose_reference,
            'x_tender_card_description': purchase.purpose_description,
        })
    for tender in env['crm.lead'].search([('x_bid_security_approval_id', '!=', False)]):
        populate(tender.x_bid_security_approval_id, tender, {
            'x_tender_card_type': tender.x_bid_security_type,
            'x_tender_card_amount': tender.x_bid_security_amount,
            'x_tender_card_currency_id': tender.currency_id.id,
            'x_tender_card_bank': tender.x_bid_security_bank_id.name or tender.x_bank_name,
            'x_tender_card_issue_date': tender.x_bid_security_issue_date,
            'x_tender_card_return_date': tender.x_expected_return_date,
            'x_tender_card_reference': tender.x_tender_number or tender.x_tender_code,
            'x_tender_card_description': html2plaintext(tender.x_bid_security_approval_id.reason or ''),
        })
    for line in env['sale.order.line'].search([('x_item_request_id', '!=', False)]):
        populate(line.x_item_request_id, line.order_id.x_tender_id, {
            'x_tender_card_type': 'item', 'x_tender_card_reference': line.order_id.name,
            'x_tender_card_item_ref': line.x_boq_product_reference or line.x_item_ref,
            'x_tender_card_item_description': line.name,
            'x_tender_card_quantity': line.product_uom_qty, 'x_tender_card_uom': line.product_uom_id.name,
        })
