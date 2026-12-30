from odoo import models, fields, _
from odoo.exceptions import UserError


class ResCompany(models.Model):
    _inherit = 'res.company'

    tender_employee_ids = fields.One2many('hr.employee', 'company_id', string='Employees for Tender Roles')
    x_tender_income_account_id = fields.Many2one(
        'account.account', string='Tender Quotation Revenue Account', check_company=True,
        domain="[('account_type', '=', 'income'), ('active', '=', True)]",
        help='Used for Tender Quotation lines without a product when creating customer invoices.',
    )

    _TENDER_ROLE_JOB_TITLES = {
        'edm': 'Executive Division Manager',
        'dm': 'Department Manager',
        'dgm': 'Deputy General Manager',
        'gm': 'General Manager',
        'odm': 'Operations Division Manager',
        'office_manager': 'Office Manager',
    }

    def _get_tender_role_employee(self, role, required=True):
        self.ensure_one()
        title = self._TENDER_ROLE_JOB_TITLES.get(role)
        if not title:
            raise UserError(_('Unknown tender approval role: %s', role))
        employees = self.env['hr.employee'].sudo().with_context(active_test=False).search([
            ('active', '=', True), ('company_id', '=', self.id),
            ('job_id.name', '=ilike', title), ('user_id', '!=', False),
            ('user_id.active', '=', True), ('user_id.share', '=', False),
        ])
        if len(employees) != 1:
            if not required:
                return self.env['hr.employee']
            reason = _('no eligible employee') if not employees else _('multiple eligible employees')
            raise UserError(_('Tender role %(role)s requires exactly one active employee with job position "%(title)s" and an active internal user in %(company)s; found %(reason)s.', role=role.upper(), title=title, company=self.display_name, reason=reason))
        return employees

    def _get_tender_role_user_any(self, roles, required=True):
        self.ensure_one()
        for role in roles:
            title = self._TENDER_ROLE_JOB_TITLES[role]
            employees = self.env['hr.employee'].sudo().with_context(active_test=False).search([
                ('active', '=', True), ('company_id', '=', self.id),
                ('job_id.name', '=ilike', title), ('user_id', '!=', False),
                ('user_id.active', '=', True), ('user_id.share', '=', False),
            ])
            if len(employees) > 1:
                if not required:
                    return self.env['res.users']
                raise UserError(_('Tender role %(role)s has multiple eligible employees in %(company)s.', role=role.upper(), company=self.display_name))
            if employees:
                return employees.user_id
        if not required:
            return self.env['res.users']
        raise UserError(_('No eligible employee with an active internal user holds any required tender job position: %s.', ', '.join(self._TENDER_ROLE_JOB_TITLES[role] for role in roles)))

    def _get_tender_role_user(self, role, required=True):
        employee = self._get_tender_role_employee(role, required=required)
        return employee.user_id if employee else self.env['res.users']

    def _get_tender_site_visit_approver(self, requester):
        self.ensure_one()
        for role in ('dm', 'dgm'):
            user = self._get_tender_role_user(role, required=False)
            if user and user != requester:
                return user
        return self.env['res.users']

    def _is_tender_approval_actor(self, user, role):
        """System administrators may perform any tender approval role."""
        self.ensure_one()
        return bool(user and (user._is_admin() or self._get_tender_role_user(role, required=False) == user))
