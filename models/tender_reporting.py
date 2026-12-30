from odoo import api, fields, models


class SaleOrderLine(models.Model):
    _inherit = 'sale.order.line'

    x_tender_pricing_basis_status = fields.Selection([
        ('pending', 'Pending'), ('approved', 'Approved'), ('stale', 'Review Required'),
    ], string='Pricing Basis Approval', compute='_compute_tender_pricing_basis_status')

    @api.depends('x_tender_id.x_dm_pricing_user_id', 'x_tender_id.x_dm_pricing_signature',
                 'x_tender_id.x_tender_approval_is_valid')
    def _compute_tender_pricing_basis_status(self):
        for line in self:
            tender = line.x_tender_id
            if not tender.x_dm_pricing_user_id:
                line.x_tender_pricing_basis_status = 'pending'
            elif tender.x_dm_pricing_signature == tender._tender_amount_approval_signature():
                line.x_tender_pricing_basis_status = 'approved'
            else:
                line.x_tender_pricing_basis_status = 'stale'
