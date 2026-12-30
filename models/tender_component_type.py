from odoo import fields, models


class TenderComponentType(models.Model):
    _name = 'tender.component.type'
    _description = 'Tender Cost Component Type'
    _order = 'sequence, name, id'

    name = fields.Char(required=True, translate=True)
    code = fields.Char(required=True, index=True)
    sequence = fields.Integer(default=10)
    active = fields.Boolean(default=True)
    is_stock = fields.Boolean(string='Use Inventory Product')
    _code_unique = models.Constraint('unique(code)', 'Component type codes must be unique.')
