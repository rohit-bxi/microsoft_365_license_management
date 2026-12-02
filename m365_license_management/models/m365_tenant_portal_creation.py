# -*- coding: utf-8 -*-
"""Creation of a new tenant in the Ingram Micro portal (19.0.1.11.0).

The Ingram Micro API creates a tenant only with an order: to create the tenant alone,
a person creates it in the Ingram Micro portal. This wizard shows what to enter there,
in the formats Microsoft accepts (the same values as the vendor required info of the API
channel), then records that the tenant was created (``m365.tenant._portal_created``).
The Subscriptions to Buy are ordered afterwards, for the existing tenant.
"""
from odoo import _, api, fields, models
from odoo.exceptions import UserError

from .m365_ingram_tenant import DEFAULT_DATE_FORMAT


class M365TenantPortalCreation(models.TransientModel):
    _name = 'm365.tenant.portal.creation'
    _description = 'Create a Tenant in the Ingram Micro Portal'

    tenant_id = fields.Many2one('m365.tenant', string="Tenant", required=True, readonly=True,
                                ondelete='cascade')
    # What to enter in the portal
    portal_url = fields.Char(string="Ingram Micro Portal", compute='_compute_values')
    company_name = fields.Char(string="Company Name", compute='_compute_values')
    domain_prefix = fields.Char(string="Domain Name", compute='_compute_values',
                                help="Name before .onmicrosoft.com.")
    culture = fields.Char(string="Customer Culture", compute='_compute_values')
    contact_first_name = fields.Char(string="Contact First Name", compute='_compute_values')
    contact_last_name = fields.Char(string="Contact Last Name", compute='_compute_values')
    contact_email = fields.Char(string="Contact Email", compute='_compute_values')
    contact_phone = fields.Char(string="Phone Number", compute='_compute_values',
                                help="National number, digits only: the format Microsoft "
                                     "accepts.")
    address_line1 = fields.Char(string="Address Line 1", compute='_compute_values')
    address_line2 = fields.Char(string="Address Line 2", compute='_compute_values')
    city = fields.Char(string="City", compute='_compute_values')
    state = fields.Char(string="State / Region", compute='_compute_values')
    postal_code = fields.Char(string="Postal Code", compute='_compute_values')
    country = fields.Char(string="Country", compute='_compute_values')
    tax_id = fields.Char(string="Customer Tax ID", compute='_compute_values')
    mca_first_name = fields.Char(string="Agreement: First Name", compute='_compute_values')
    mca_last_name = fields.Char(string="Agreement: Last Name", compute='_compute_values')
    mca_email = fields.Char(string="Agreement: Email", compute='_compute_values')
    mca_date = fields.Char(string="Agreement: Date", compute='_compute_values',
                           help="Date the Microsoft Customer Agreement was accepted "
                                "(MM-DD-YYYY).")
    mpn = fields.Char(string="Microsoft Partner ID (MPN)", compute='_compute_values')
    indirect_reseller_domain = fields.Char(string="Indirect Reseller Domain",
                                           compute='_compute_values')
    # Result of the portal
    created_domain = fields.Char(
        string="Domain Created",
        help="The .onmicrosoft.com name created in the portal, when the portal had to use "
             "another one.")
    customer_id = fields.Many2one(
        'customer.customer', string="Tenant Customer",
        help="Customer on which the End User ID is saved: linked to the tenant when it has "
             "none (e.g. a tenant added on the customer portal).")
    has_customer = fields.Boolean(compute='_compute_values')
    end_user_id = fields.Char(
        string="Ingram Micro End User ID",
        help="ID of the customer (end user) shown by the Ingram Micro portal once the tenant "
             "is created: required to confirm, saved on the customer and sent with its "
             "license orders.")
    confirmed = fields.Boolean(string="Created in the Ingram Micro Portal")

    @api.depends('tenant_id')
    def _compute_values(self):
        Account = self.env['m365.ingram.account']
        for rec in self:
            tenant = rec.tenant_id.sudo()
            customer = tenant.tenant_customer_id
            account = Account.sudo()._get_default()
            reseller_domain = account.vmf_attribute_ids.filtered(
                lambda a: a.name == 'indirect_reseller_domain' and a.source == 'fixed')[:1]
            rec.update({
                'has_customer': bool(customer),
                'portal_url': account.portal_url or False,
                'company_name': customer.name or tenant.name,
                'domain_prefix': (tenant.domain or '').split('.')[0],
                'culture': tenant._ingram_culture(),
                'contact_first_name': tenant.contact_first_name,
                'contact_last_name': tenant.contact_last_name,
                'contact_email': tenant.contact_email,
                'contact_phone': tenant._ingram_phone(),
                'address_line1': tenant.address_line1,
                'address_line2': tenant.address_line2,
                'city': tenant.city,
                'state': tenant.address_state,
                'postal_code': tenant.postal_code,
                'country': ("%s (%s)" % (tenant.country_id.name, tenant.country_id.code)
                            if tenant.country_id else False),
                'tax_id': tenant._ingram_tax_id() or False,
                'mca_first_name': tenant.mca_first_name,
                'mca_last_name': tenant.mca_last_name,
                'mca_email': tenant.mca_email,
                'mca_date': (tenant.mca_date.strftime(DEFAULT_DATE_FORMAT)
                             if tenant.mca_date else False),
                'mpn': (account.mpn_id or '').strip() or False,
                'indirect_reseller_domain': reseller_domain.value or False,
            })

    @api.onchange('customer_id')
    def _onchange_customer_id(self):
        if self.customer_id and not (self.end_user_id or '').strip():
            self.end_user_id = (self.customer_id.ingram_end_user_id or '').strip() or False

    def action_confirm(self):
        """The tenant was created in the portal: Creating until it exists in Microsoft."""
        self.ensure_one()
        tenant = self.tenant_id
        tenant._check_admin()
        if not self.confirmed:
            raise UserError(_("Create the tenant in the Ingram Micro portal first, then tick "
                              "Created in the Ingram Micro Portal."))
        if tenant.provision_state not in ('ready', 'failed'):
            raise UserError(_("Tenant %s is not ready to be created.", tenant.name))
        if self.customer_id and not tenant.sudo().tenant_customer_id:
            # Undone with the rest when the creation is refused (e.g. no End User ID)
            tenant.sudo().tenant_customer_id = self.customer_id
        tenant._portal_created(self.created_domain, self.end_user_id)
        return {'type': 'ir.actions.act_window_close'}
