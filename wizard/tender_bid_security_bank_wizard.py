from odoo import fields, models, _
from odoo.exceptions import UserError


class TenderBidSecurityBankWizard(models.TransientModel):
    _name = 'tender.bid.security.bank.wizard'
    _description = 'Change Bid Security Issuing Bank'

    lead_id = fields.Many2one('crm.lead', required=True, readonly=True)
    bank_id = fields.Many2one('tender.bank', string='Issuing Bank', required=True)

    def action_save(self):
        self.ensure_one()
        lead = self.lead_id.sudo()
        request = lead.x_bid_security_approval_id
        role = lead._required_bid_security_role()
        final_approver = lead.company_id._get_tender_role_user(role)
        prior_approval = request.approver_ids.filtered(
            lambda line: line.status == 'approved' and line.user_id != final_approver
        )
        if (not request or request.request_status != 'pending'
                or self.env.user != final_approver or not prior_approval):
            raise UserError(_('Only the configured second approver can change the issuing bank after the first approval.'))
        old_bank = lead.x_bank_name or _('Not set')
        lead.write({
            'x_bid_security_bank_id': self.bank_id.id,
            'x_bank_name': self.bank_id.name,
        })
        lead.message_post(body=_('Issuing bank changed by the second approver from %s to %s.') % (old_bank, self.bank_id.name))
        return {'type': 'ir.actions.act_window_close'}
