from odoo import fields, models


class MailActivity(models.Model):
    _inherit = 'mail.activity'

    x_tender_deadline_key = fields.Char(copy=False, index=True)

    def _action_done(self, feedback=False, attachment_ids=None):
        for activity in self.filtered(lambda a: a.res_model == 'crm.lead' and a.x_tender_deadline_key):
            lead = self.env['crm.lead'].sudo().browse(activity.res_id).exists()
            if lead and lead.x_is_tender:
                completed = dict(lead.x_completed_deadline_reminders or {})
                completed[activity.x_tender_deadline_key] = str(activity.date_deadline)
                lead.write({'x_completed_deadline_reminders': completed})
        return super()._action_done(feedback=feedback, attachment_ids=attachment_ids)
