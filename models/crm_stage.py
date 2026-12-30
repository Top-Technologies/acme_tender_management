# -*- coding: utf-8 -*-
from odoo import models, fields, api, _
from odoo.exceptions import AccessError, UserError, ValidationError

class CrmStage(models.Model):
    _inherit = 'crm.stage'

    x_is_tender_stage = fields.Boolean(
        string="Is Tender Stage",
        default=False,
        help="Flag this stage as specifically belonging to the ACME Tender pipeline."
    )
    x_tender_stage_code = fields.Selection([
        ('identified', 'Identified'),
        ('registered', 'Registered'),
        ('bid_nobid', 'Bid/No-Bid'),
        ('preparation', 'Preparation'),
        ('bid_security_issued', 'Bid security issued'),
        ('submitted', 'Submitted'),
        ('under_evaluation', 'Under evaluation'),
        ('won_lost', 'Won / Lost'),
        ('lost', 'Lost'),
    ], string="Tender Stage Code", help="Standard ACME stage code used in pipeline business rules.")

    x_is_standard_tender_stage = fields.Boolean(compute='_compute_standard_tender_stage')

    def _compute_standard_tender_stage(self):
        standard = self._standard_tender_stages()
        for stage in self:
            stage.x_is_standard_tender_stage = stage in standard

    @api.model_create_multi
    def create(self, vals_list):
        if any(v.get('x_is_tender_stage') or v.get('x_tender_stage_code') for v in vals_list):
            if not (self.env.su or self.env.user._is_admin()):
                raise AccessError(_('Only system administrators can configure tender stages.'))
        return super().create(vals_list)

    def _standard_tender_stages(self):
        ids = []
        for code in ('identified', 'registered', 'bid_nobid', 'preparation',
                     'bid_security_issued', 'submitted', 'under_evaluation', 'won_lost', 'lost'):
            stage = self.env.ref('acme_tender_management.stage_tender_' + code, raise_if_not_found=False)
            if stage:
                ids.append(stage.id)
        return self.browse(ids)

    def write(self, vals):
        if self.filtered('x_is_tender_stage') and not (self.env.su or self.env.user._is_admin()):
            raise AccessError(_('Only system administrators can configure tender stages.'))
        protected = {'x_is_tender_stage', 'x_tender_stage_code', 'sequence', 'is_won', 'team_ids'}
        if protected.intersection(vals):
            for stage in self & self._standard_tender_stages():
                if any(key in vals and key != 'team_ids' and vals[key] != stage[key] for key in protected):
                    raise UserError(_('The standard tender stage code, sequence and Won status are protected.'))
                if 'team_ids' in vals:
                    raise UserError(_('The team of a standard tender stage is protected.'))
        return super().write(vals)

    def unlink(self):
        if self & self._standard_tender_stages():
            raise UserError(_('Standard tender stages cannot be deleted.'))
        return super().unlink()

    def copy(self, default=None):
        if self & self._standard_tender_stages():
            raise UserError(_('Standard tender stages cannot be duplicated.'))
        return super().copy(default)

    @api.constrains('x_is_tender_stage', 'x_tender_stage_code')
    def _check_tender_stage_code_unique(self):
        for stage in self.filtered(lambda s: s.x_is_tender_stage and s.x_tender_stage_code):
            if self.search_count([('id', '!=', stage.id), ('x_is_tender_stage', '=', True),
                                  ('x_tender_stage_code', '=', stage.x_tender_stage_code)]):
                raise ValidationError(_('A tender stage already uses this stage code.'))

