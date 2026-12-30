# -*- coding: utf-8 -*-
from odoo import models, fields, api, _
from odoo.exceptions import AccessError, UserError, ValidationError

_TENDER_STAGES = (
    ('identified', 1), ('registered', 2), ('bid_nobid', 3),
    ('preparation', 4), ('bid_security_issued', 5), ('submitted', 6),
    ('under_evaluation', 7), ('won_lost', 8), ('lost', 9),
)
_STAGE_FIELDS = {'x_is_tender_stage', 'x_tender_stage_code', 'sequence', 'is_won', 'team_ids'}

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
        for code, _sequence in _TENDER_STAGES:
            stage = self.env.ref('acme_tender_management.stage_tender_' + code, raise_if_not_found=False)
            if stage:
                ids.append(stage.id)
        return self.browse(ids)

    @api.model
    def _initialize_standard_tender_stages(self):
        """Install/versioned migration only. Never accepts caller-supplied values."""
        team = self.env.ref('acme_tender_management.crm_team_tenders')
        stages = [(self.env.ref('acme_tender_management.stage_tender_' + code), code, sequence)
                  for code, sequence in _TENDER_STAGES]
        if len({stage.id for stage, _code, _seq in stages}) != len(_TENDER_STAGES):
            raise ValidationError(_('Standard tender stage XML IDs must be distinct.'))
        for stage, code, sequence in stages:
            if stage._name != 'crm.stage':
                raise ValidationError(_('Invalid standard tender stage XML ID.'))
            values = {
                'x_is_tender_stage': True, 'x_tender_stage_code': code,
                'sequence': sequence, 'is_won': code == 'won_lost',
            }
            if team not in stage.team_ids:
                values['team_ids'] = [(4, team.id)]
            if any(stage[key] != value for key, value in values.items() if key != 'team_ids') or 'team_ids' in values:
                # Bypass only this guard, for these XML IDs and fixed values.
                super(CrmStage, stage).write(values)

    def _tender_team_ids_after_commands(self, commands):
        """Return final membership, or None for commands with other side effects."""
        ids = set(self.team_ids.ids)
        for command in commands:
            if not isinstance(command, (tuple, list)) or not command:
                return None
            op = command[0]
            if op == 3:
                ids.discard(command[1])
            elif op == 4:
                ids.add(command[1])
            elif op == 5:
                ids.clear()
            elif op == 6:
                ids = set(command[2])
            else:
                # Create, update and delete can modify the shared team records.
                return None
        return ids

    def write(self, vals):
        protected = _STAGE_FIELDS.intersection(vals)
        standard = self & self._standard_tender_stages() if protected else self.browse()
        for stage in self:
            changed = any(stage[key] != vals[key] for key in protected - {'team_ids'})
            if 'team_ids' in protected:
                changed |= stage._tender_team_ids_after_commands(vals['team_ids']) != set(stage.team_ids.ids)
            if changed and stage in standard:
                raise UserError(_('The standard tender stage code, sequence, Won status and teams are protected.'))
            if changed and (stage.x_is_tender_stage or vals.get('x_is_tender_stage') or vals.get('x_tender_stage_code')) and not (self.env.su or self.env.user._is_admin()):
                raise AccessError(_('Only system administrators can configure tender stages.'))
        # Avoid executing redundant relational commands on protected stages.
        if 'team_ids' in vals and standard:
            others = self - standard
            result = super(CrmStage, standard).write({k: v for k, v in vals.items() if k != 'team_ids'})
            return super(CrmStage, others).write(vals) and result if others else result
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

