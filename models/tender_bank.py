from odoo import fields, models


class TenderBank(models.Model):
    _name = 'tender.bank'
    _description = 'Issuing Bank'
    _order = 'name'
    _rec_name = 'name'

    name = fields.Char(required=True, translate=True)
    active = fields.Boolean(default=True)

    _sql_constraints = [('name_unique', 'unique(name)', 'This bank already exists.')]
