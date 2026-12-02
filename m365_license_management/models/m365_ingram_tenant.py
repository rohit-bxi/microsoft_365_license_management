# -*- coding: utf-8 -*-
"""New tenants created through Ingram Micro (19.0.1.10.0, portal channel 19.0.1.11.0).

Ingram Micro has no API that only creates a customer: through the API, a new Microsoft
tenant is created with the first order of the customer, whose lines carry the vendor
required information (``vriAdditionalAttributes``) ``tenant_preference = new`` and the
data of the tenant::

    POST /resellers/v7/vendorrequiredinfo   the fields Microsoft requires for the plans
    POST /resellers/v7/orders               order + new tenant (result by webhook)

**Portal channel** (``creation_channel`` ingram_portal, the default): the tenant alone is
created in the Ingram Micro portal by a person, then the Subscriptions to Buy are ordered
through the API for the existing tenant::

    To Check --Check--> Ready --Create in Ingram Micro Portal--> Creating --> Created
                 (no Subscriptions        (wizard: what to enter in       |   (domain found
                  to Buy needed)           the portal; Created in Portal) |    in Microsoft)
                                                                          v
                         Order Subscriptions to Buy (tenant_preference existing), approved

* Check: the data of the tenant, the Customer Agreement recorded, the Tax ID where
  Microsoft requires it, the .onmicrosoft.com domain free; no call to Ingram Micro.
* Created in Portal: the final .onmicrosoft.com domain and the End User ID shown by the
  portal (required; saved on the customer, sent with the later orders) are recorded.
* Created: as for the API channel, once the domain exists in Microsoft 365; Ingram
  Micro is its indirect provider.
* Still not in Microsoft 365 24 hours after it was recorded as created in the portal (or
  after Ingram Micro accepted the order of the API channel): the administrators get a
  to-do, removed once the tenant is no longer Creating. A sandbox account of Ingram Micro
  creates no real tenant: the tenant form and the messages say so.

**API channel** (``creation_channel`` ingram), a tenant of type New::

    To Check --Check--> Ready --Create in Microsoft 365--> Creating --> Created
                                  (order of the Subscriptions     |
                                   to Buy, sent once approved)    +--order refused,
                                                                     cancelled--> Failed

* Check: the data of the tenant, the Customer Agreement recorded, the Subscriptions to
  Buy found in the Ingram Micro catalog, the .onmicrosoft.com domain free.
* Creating: the order waits for its approval, then for Ingram Micro. The tenant is
  Created once its domain exists in Microsoft 365: the OpenID configuration of the
  domain (public, no sign-in) gives its Directory ID. Checked after the confirmation of
  Ingram Micro, every hour and with Next Step / Check Creation.
* The tenant fields are sent flat in ``additionalAttributes``: the attributes of the
  ``new`` choice of ``tenant_preference`` given by the vendor required info, and its
  other attributes (e.g. ``tier1_mpn``) with the value Ingram Micro returns. A Vendor
  Field of the account with the same name overrides a value. Without vendor required
  info, the fields known to Odoo are sent.
* Ingram Micro is the indirect provider of the tenant it creates: the relationship is
  recorded. Ingram Micro gives the initial admin user, not Odoo.

The orders of an existing tenant carry the same vendor required info with
``tenant_preference = existing``: its ``.onmicrosoft.com`` domain (``microsoft_domain``)
tells Ingram Micro which tenant receives the licenses.
"""
import logging
import re
import urllib.parse
from datetime import date, datetime, timedelta, timezone

import requests

from odoo import Command, _, api, fields, models
from odoo.exceptions import UserError, ValidationError

from .customer_customer import INGRAM_END_USER_ID_MAX
from .m365_ingram_account import M365IngramError
from .m365_tenant import M365GraphError
from .m365_tenant_creation import DOMAIN_RE, REGISTRATION_COUNTRIES

_logger = logging.getLogger(__name__)

DOMAIN_PREFIX_MAX = 27  # microsoft_domain: "Up to 27 characters long"
GUID_RE = re.compile(r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}', re.I)
PERIOD_RE = re.compile(r'^\s*(\d+)\s*([a-z]+)', re.I)
# Date format in the hint (or description) of a vendor required field, e.g. MM-DD-YYYY
DATE_HINT_RE = re.compile(r'(?<![A-Za-z])(YYYY|YY|MM|DD)([-/. ])(YYYY|YY|MM|DD)\2'
                          r'(YYYY|YY|MM|DD)(?![A-Za-z])', re.I)
DATE_TOKENS = {'YYYY': '%Y', 'YY': '%y', 'MM': '%m', 'DD': '%d'}
DEFAULT_DATE_FORMAT = '%m-%d-%Y'  # agreement_date as Ingram Micro accepted it
# Countries whose national phone numbers keep their leading 0
KEEP_LEADING_ZERO = ('IT', 'SM', 'VA')
CHECK_AFTER = timedelta(minutes=5)  # first look for the tenant after Ingram's answer
# Still not in Microsoft 365 this long after it was created in the portal, or after Ingram
# Micro accepted the order creating it: the administrators are told (to-do)
CREATION_ALERT_AFTER = timedelta(hours=24)
# Order statuses: the tenant is being created / Ingram Micro accepted the order
OPEN_STATES = ('submitted', 'sending', 'sent', 'confirmed', 'delivered')
ACCEPTED_STATES = ('sent', 'confirmed', 'delivered')
# Choice of the new tenant in the vendor required info
TENANT_PREFERENCE = 'tenant_preference'
# Confirmation of the Microsoft Customer Agreement by the partner (choices Yes,No), besides
# the mca_acceptance of a new tenant
MCA_CONFIRMATION = 'MCA_Agreement_Acceptance'
# Microsoft Partner ID of the reseller, required for the Microsoft plans
TIER1_MPN = 'tier1_mpn'
DEFAULT_CULTURE = 'en-US'


class M365IngramAccountTenant(models.Model):
    _inherit = 'm365.ingram.account'

    mpn_id = fields.Char(
        string="Microsoft Partner ID (MPN)", tracking=True,
        help="Your Microsoft Partner ID, sent as tier1_mpn (Microsoft Partner Number) in "
             "the orders: Ingram Micro requires it for the Microsoft subscriptions. A "
             "number, e.g. 6975458.")
    portal_url = fields.Char(
        string="Ingram Micro Portal",
        help="Address of the Ingram Micro portal where the tenants of the channel \"Ingram "
             "Micro Portal, then Subscriptions\" are created: shown with what to enter "
             "there.")

    def _mpn_error(self):
        """The Microsoft Partner ID is a number: anything else (UAT, Dec 2026: the part
        number CFQ7TTC0LH18:0001 of a plan) is refused by Microsoft. :return: error or ''"""
        self.ensure_one()
        mpn = (self.mpn_id or '').strip()
        if not mpn or mpn.isdigit():
            return ''
        return _("The Microsoft Partner ID (MPN) of Ingram Micro account %(account)s is "
                 "%(mpn)s: a Microsoft Partner ID is a number, e.g. 6975458 (not the part "
                 "number of a plan). Correct it on the account.", account=self.name, mpn=mpn)

    @api.constrains('mpn_id')
    def _check_mpn_id(self):
        for rec in self:
            error = rec._mpn_error()
            if error:
                raise ValidationError(error)

    def _vendor_required_info(self, plans):
        """Fields Microsoft requires to order the plans.

        :return: {plan ID: entry of POST /resellers/v7/vendorrequiredinfo}
        """
        self.ensure_one()
        if not plans:
            return {}
        _status, data = self._im_request(
            'POST', '/resellers/v7/vendorrequiredinfo',
            json_body={'products': [{'planID': plan.plan_id} for plan in plans]})
        entries = data if isinstance(data, list) else [data]
        return {str(entry['planId']): entry for entry in entries
                if isinstance(entry, dict) and entry.get('planId')}


class M365IngramOrderTenant(models.Model):
    _inherit = 'm365.ingram.order'

    create_tenant = fields.Boolean(
        string="Creates the Tenant", readonly=True, copy=False,
        help="Ingram Micro creates the Microsoft tenant with this order (tenant_preference "
             "= new).")

    def write(self, vals):
        res = super().write(vals)
        if 'state' in vals:
            self.filtered('create_tenant')._sync_tenant_creation()
        return res

    def _validate_tenant_creation(self):
        self.ensure_one()
        tenant = self.tenant_id
        if tenant.tenant_type != 'new':
            raise UserError(_("Only a new tenant is created by its order."))
        if tenant.creation_channel == 'ingram_portal':
            raise UserError(_(
                "Tenant %s is created in the Ingram Micro portal, not by an order: set Create "
                "Through to Ingram Micro API, with the First Order to create it with this "
                "order.", tenant.name))
        if tenant.provision_state == 'done':
            raise UserError(_("Tenant %s is already created.", tenant.name))
        if tenant.provision_state == 'draft':
            raise UserError(_("Check tenant %s first.", tenant.name))
        if not tenant._mca_recorded():
            raise UserError(_(
                "Record first who accepted the Microsoft Customer Agreement for tenant %s, "
                "and when: Microsoft requires it to create the tenant.", tenant.name))
        other = tenant.sudo().ingram_order_ids.filtered(
            lambda o: o.create_tenant and o.id != self.id
            and o.state not in ('cancelled', 'rejected'))
        if other:
            raise UserError(_("Order %(order)s already creates tenant %(tenant)s.",
                              order=other[0].name, tenant=tenant.name))

    def _sync_tenant_creation(self):
        """Creation status of the tenant, from the status of the order creating it."""
        for order in self:
            tenant = order.tenant_id.sudo()
            # A tenant created in the Ingram Micro portal does not follow an order
            if (tenant.tenant_type != 'new' or tenant.provision_state in (False, 'done')
                    or tenant.creation_channel == 'ingram_portal'):
                continue
            if order.state in OPEN_STATES:
                vals = {'provision_state': 'queued', 'provision_error': False}
            elif order.state == 'failed':
                vals = {'provision_state': 'failed', 'provision_error': _(
                    "Order %(order)s failed: %(error)s", order=order.name,
                    error=order.error_message or '-')}
            elif order.state in ('cancelled', 'rejected'):
                vals = {'provision_state': 'failed', 'provision_error': _(
                    "Order %(order)s was %(status)s. Retry orders the Subscriptions to Buy "
                    "again.", order=order.name,
                    status=_("cancelled") if order.state == 'cancelled' else _("rejected"))}
            else:
                continue
            if any(tenant[key] != value for key, value in vals.items()):
                tenant.write(vals)
            if order.state in ACCEPTED_STATES:
                tenant._trigger_creation_check()

    def _creation_required_info(self):
        """Vendor required info of the plans (new or existing tenant); when Ingram Micro
        does not give it, the fields known to Odoo are sent."""
        self.ensure_one()
        try:
            return self.account_id._vendor_required_info(self.line_ids.plan_id)
        except M365IngramError as exc:
            if exc.status != 404:
                # e.g. login refused: the order is not sent with guessed fields
                raise
            _logger.info("Vendor required info of order %s not read: %s", self.name, exc)
            self.message_post(body=_("Ingram Micro gave no vendor required info (%s): the "
                                     "tenant fields known to Odoo are sent.", exc))
            return {}

    def _tenant_creation_values(self):
        """Value of the new tenant fields, by attribute name."""
        tenant = self.tenant_id
        return {
            TENANT_PREFERENCE: 'new',
            MCA_CONFIRMATION: 'yes' if tenant._mca_recorded() else '',
            'customer_culture': tenant._ingram_culture(),
            'customer_tax_id': tenant._ingram_tax_id(),
            'microsoft_domain': (tenant.domain or '').split('.')[0],
            'effective_address': tenant.address_line1 or '',
            'effective_city': tenant.city or '',
            'effective_state': tenant.address_state or '',
            'effective_postal_code': tenant.postal_code or '',
            'effective_country': tenant.country_id.code or '',
            'effective_phonenumber': tenant._ingram_phone(),
            'mca_acceptance': 'yes',
            'first_name_agreement': tenant.mca_first_name or '',
            'last_name_agreement': tenant.mca_last_name or '',
            'email_address_agreement': tenant.mca_email or '',
            # Written in the format of its hint, else DEFAULT_DATE_FORMAT
            'agreement_date': tenant.mca_date or '',
            'partner_on_record_attestation_accepted': 'attestation_accepted',
            'special_qualifications': 'None',
            'address_approved_by_user': 'approved',
        }

    def _tenant_existing_values(self):
        """Value of the fields of an order for an existing tenant, by attribute name."""
        tenant = self.tenant_id
        return {
            TENANT_PREFERENCE: 'existing',
            MCA_CONFIRMATION: 'yes' if tenant._mca_recorded() else '',
            'microsoft_domain': tenant._initial_domain_prefix(),
            # The reseller relationship request is needed only when there is none yet
            'relationship_url': 'no' if tenant.ingram_relationship else 'yes',
            # Also asked for existing tenants in India (vendor required info, Dec 2026)
            'partner_on_record_attestation_accepted': 'attestation_accepted',
            'special_qualifications': 'None',
        }

    def _vendor_info_values(self):
        values = (self._tenant_creation_values() if self.create_tenant
                  else self._tenant_existing_values())
        error = self.account_id._mpn_error()  # saved before it was checked
        if error:
            raise M365IngramError(error)
        mpn = (self.account_id.mpn_id or '').strip()
        if mpn:  # else the value Ingram Micro gives, if any
            values[TIER1_MPN] = mpn
        return values

    @staticmethod
    def _required_attributes(group, preference='new'):
        """(name, value given by Ingram Micro) of a group of the vendor required info; for
        ``tenant_preference``, the attributes of its ``new`` or ``existing`` choice."""
        for attr in group.get('additionalAttributes') or []:
            name = attr.get('attributeName') if isinstance(attr, dict) else None
            if not name:
                continue
            if name != TENANT_PREFERENCE:
                yield name, attr.get('attributeValue')
                continue
            yield name, preference
            choice = next((c for c in attr.get('choices') or [] if isinstance(c, dict)
                           and c.get('attributeValue') == preference), {})
            for sub in choice.get('choices') or []:
                sub_name = isinstance(sub, dict) and (sub.get('attributeName')
                                                      or sub.get('attributename'))
                if sub_name:
                    yield sub_name, sub.get('attributeValue')

    @classmethod
    def _attribute_labels(cls, node, labels, key='attributeDescription'):
        """{attribute name: text of Ingram Micro} of a vendor required info group: its
        description (e.g. tier1_mpn: Microsoft Partner Number), or its hint with
        ``key='attributeHint'`` (e.g. agreement_date: MM-DD-YYYY)."""
        if isinstance(node, dict):
            name = node.get('attributeName') or node.get('attributename')
            text = str(node.get(key) or node.get(key.lower()) or '').strip()
            if name and text:
                labels.setdefault(name, text)
            for sub_key in ('additionalAttributes', 'choices'):
                cls._attribute_labels(node.get(sub_key), labels, key)
        elif isinstance(node, list):
            for item in node:
                cls._attribute_labels(item, labels, key)
        return labels

    @staticmethod
    def _hint_date_format(*texts):
        """strftime format of the first date format given by the texts (hint, then
        description of the field), e.g. YYYY-MM-DD -> %Y-%m-%d; else MM-DD-YYYY."""
        for text in texts:
            match = DATE_HINT_RE.search(str(text or ''))
            if not match:
                continue
            tokens = [match.group(i).upper() for i in (1, 3, 4)]
            if sorted(token[0] for token in tokens) == ['D', 'M', 'Y']:
                return match.group(2).join(DATE_TOKENS[token] for token in tokens)
        return DEFAULT_DATE_FORMAT

    @classmethod
    def _attribute_value(cls, name, value, hints, labels):
        """A date written in the format the hint of the field gives."""
        if isinstance(value, date):
            return value.strftime(cls._hint_date_format(hints.get(name), labels.get(name)))
        return value

    def _vendor_info_errors(self):
        """The fields Ingram Micro requires for the plans of the order, checked without
        sending anything (Check of a new tenant). :return: errors"""
        self.ensure_one()
        try:
            required = self.account_id._vendor_required_info(self.line_ids.plan_id)
        except M365IngramError as exc:
            if exc.status == 404:  # no vendor required info: the fields known to Odoo
                _logger.info("No vendor required info for tenant %s: %s",
                             self.tenant_id.id, exc)
                return []
            # Else the order would fail the same way: not Ready (UAT: login refused)
            return [_("Ingram Micro could not tell which fields the order needs: %s", exc)]
        errors = []
        for line in self.line_ids:
            try:
                self._vendor_info_line(line, required.get(line.plan_id.plan_id))
            except M365IngramError as exc:
                if str(exc) not in errors:
                    errors.append(str(exc))
        return errors

    @staticmethod
    def _choice_value(name, value, given):
        """The value written as Ingram Micro lists it among the choices of the attribute
        (``given``, e.g. "Yes,No": ``yes`` -> ``Yes``). A culture Ingram Micro does not
        offer becomes en-US, else its first one."""
        choices = [c.strip() for c in str(given or '').split(',') if c.strip()]
        if len(choices) < 2 or not value:
            return value
        match = next((c for c in choices if c.lower() == str(value).lower()), None)
        if match:
            return match
        if name == 'customer_culture':
            return next((c for c in choices if c.lower() == DEFAULT_CULTURE.lower()),
                        choices[0])
        return value

    def _vendor_info_attributes(self, line, required):
        """``vriAdditionalAttributes`` of a line: the new tenant it creates, or the existing
        tenant receiving the licenses.

        :param required: entry of the vendor required info of the plan, or None
        :raise M365IngramError: a field Ingram Micro requires has no value
        """
        values = self._vendor_info_values()
        preference = values[TENANT_PREFERENCE]
        labels, hints = {}, {}
        for group in (required or {}).get('vriAdditionalAttributes') or []:
            self._attribute_labels(group, labels)
            self._attribute_labels(group, hints, 'attributeHint')
        overrides = {attr.name: attr._payload(self, line)['attributeValue']
                     for attr in self.account_id.vmf_attribute_ids}
        groups, missing = [], []
        for group in (required or {}).get('vriAdditionalAttributes') or []:
            if not isinstance(group, dict):
                continue
            attributes = []
            for name, given in self._required_attributes(group, preference):
                if name in overrides:
                    value = overrides[name]
                elif name in values:
                    value = values[name]
                else:  # e.g. tier1_mpn; a list of choices ("yes,no") is not a value
                    value = '' if ',' in str(given or '') else str(given or '')
                value = self._attribute_value(name, value, hints, labels)
                value = self._choice_value(name, value, given)
                if not value:
                    missing.append(name)
                attributes.append({'attributeName': name, 'attributeValue': value})
            groups.append(dict({key: group[key] for key in ('vendorName', 'productId')
                                if group.get(key)}, additionalAttributes=attributes))
        if not any(attr['attributeName'] == TENANT_PREFERENCE
                   for group in groups for attr in group['additionalAttributes']):
            # No vendor required info for the plan: the fields known to Odoo
            if not groups:
                groups.append({'vendorName': self.account_id.vendor_name,
                               'additionalAttributes': []})
            known = {attr['attributeName'] for attr in groups[0]['additionalAttributes']}
            groups[0]['additionalAttributes'] += [
                {'attributeName': name, 'attributeValue': self._attribute_value(
                    name, overrides.get(name, value), hints, labels)}
                for name, value in values.items()
                if name not in known and overrides.get(name, value)]
            if not self.create_tenant and not overrides.get('microsoft_domain',
                                                            values['microsoft_domain']):
                missing.append('microsoft_domain')  # else Ingram cannot find the tenant
        if TIER1_MPN in missing:
            # Of the reseller, not of the tenant: the same for all the orders
            raise M365IngramError(_(
                "Ingram Micro requires tier1_mpn (Microsoft Partner Number): enter your "
                "Microsoft Partner ID (MPN) on Ingram Micro account %s.",
                self.account_id.name))
        if 'customer_tax_id' in missing and self.create_tenant:
            tenant = self.tenant_id
            raise M365IngramError(_(
                "%s is required (e.g. the GSTIN in India), on the tenant or as Tax ID of its "
                "customer: Ingram Micro sends it to Microsoft to create the tenant.",
                tenant._fields['organization_registration_number'].string))
        # With what Ingram Micro says of the field: description; hint
        texts = {name: "; ".join(filter(None, (labels.get(name), hints.get(name))))
                 for name in set(missing)}
        missing = ", ".join("%s (%s)" % (name, texts[name]) if texts[name] else name
                            for name in sorted(set(missing)))
        if missing and self.create_tenant:
            raise M365IngramError(_(
                "Ingram Micro requires %s to create the tenant: complete the tenant, or add "
                "the field as a Vendor Field of the Ingram Micro account.", missing))
        if missing:
            raise M365IngramError(_(
                "Ingram Micro requires %(fields)s to order for tenant %(tenant)s: refresh its "
                "domains (its .onmicrosoft.com domain), or add the field as a Vendor Field of "
                "the Ingram Micro account.", fields=missing, tenant=self.tenant_id.name))
        return groups

    @staticmethod
    def _subscription_period(term):
        """``subscriptionPeriod`` of a line: the period of the catalog, e.g. 1 YEARS."""
        if not term:
            return False
        match = PERIOD_RE.match(term.code or '')
        if match:
            return {'type': match.group(2).upper(), 'duration': int(match.group(1))}
        if term.months:
            return ({'type': 'YEARS', 'duration': term.months // 12} if term.months % 12 == 0
                    else {'type': 'MONTHS', 'duration': term.months})
        return False

    def _vendor_info_line(self, line, required):
        """Values of a line: plan, subscription period and vendor required info."""
        vals = {'planid': line.plan_id.plan_id,
                'vriAdditionalAttributes': self._vendor_info_attributes(line, required)}
        period = self._subscription_period(line.term_id)
        if period:
            vals['subscriptionPeriod'] = period
        return vals


class M365TenantIngramCreation(models.Model):
    _inherit = 'm365.tenant'

    ingram_creation_order_id = fields.Many2one(
        'm365.ingram.order', string="Creation Order", compute='_compute_ingram_creation_order',
        help="Ingram Micro order that creates the tenant.")
    ingram_active_order_count = fields.Integer(
        compute='_compute_ingram_creation_order',
        help="License orders not cancelled nor rejected.")
    portal_created_date = fields.Datetime(
        string="Created in Portal On", readonly=True, copy=False,
        help="When the tenant was recorded as created in the Ingram Micro portal.")
    creation_alert_date = fields.Datetime(
        readonly=True, copy=False,
        help="When the administrators were told that the tenant does not exist in Microsoft "
             "365 yet.")
    ingram_sandbox = fields.Boolean(
        compute='_compute_ingram_sandbox',
        help="The Ingram Micro account is a sandbox: its orders create no real tenant.")

    @api.depends('ingram_order_ids.state', 'ingram_order_ids.create_tenant')
    def _compute_ingram_creation_order(self):
        for rec in self:
            rec.ingram_creation_order_id = rec._ingram_creation_order()
            rec.ingram_active_order_count = len(rec.ingram_order_ids.filtered(
                lambda o: o.state not in ('cancelled', 'rejected')))

    @api.depends('creation_channel')
    def _compute_ingram_sandbox(self):
        account = self.env['m365.ingram.account'].sudo()._get_default()
        sandbox = bool(account) and account._is_sandbox()
        for rec in self:
            rec.ingram_sandbox = sandbox

    def write(self, vals):
        res = super().write(vals)
        if vals.get('creation_channel') == 'ingram_portal':
            self._cancel_creation_orders()
        if vals.get('provision_state') and vals['provision_state'] != 'queued':
            # Created, failed or back to Ready: no longer waited for in Microsoft 365
            for rec in self:
                rec.sudo().activity_ids.filtered(
                    lambda a, summary=rec._creation_alert_summary(): a.summary == summary
                ).unlink()
        return res

    def _cancel_creation_orders(self):
        """Orders creating the tenants, not sent to Ingram Micro, cancelled: a tenant of
        the portal channel is created in the Ingram Micro portal, not by an order. An order
        Ingram Micro may have received is refused instead: it may create a second tenant."""
        for rec in self:
            orders = rec.sudo().ingram_order_ids.filtered(
                lambda o: o.create_tenant and o.state not in ('cancelled', 'rejected'))
            received = orders.filtered(lambda o: o.send_attempted
                                       or o.state not in ('draft', 'submitted', 'failed'))
            if received:
                raise UserError(_(
                    "Ingram Micro may have received order %(order)s, which creates tenant "
                    "%(tenant)s: it is not cancelled, so that Ingram Micro does not create a "
                    "second tenant. Retry it with Create Through Ingram Micro API, with the "
                    "First Order (Odoo looks for it at Ingram Micro first), or have Ingram "
                    "Micro cancel it, before creating the tenant in the Ingram Micro portal.",
                    order=received[0].name, tenant=rec.name))
            for order in orders:
                order.write({'state': 'cancelled'})
                order.activity_unlink(['mail.mail_activity_data_todo'])
                order.message_post(body=_(
                    "Cancelled by %(user)s: tenant %(tenant)s is created in the Ingram Micro "
                    "portal, not by this order.", user=self.env.user.name, tenant=rec.name))
            if orders:
                rec.sudo().message_post(body=_(
                    "Order(s) %s cancelled: the tenant is created in the Ingram Micro portal.",
                    ", ".join(orders.mapped('name'))))

    def _initial_domain_prefix(self):
        """Prefix of the .onmicrosoft.com domain of the tenant (``microsoft_domain``), read
        from Microsoft 365 when the domains of a connected tenant are not known yet."""
        self.ensure_one()
        rec = self.sudo()
        if not rec.domain_ids and rec.state == 'connected':
            try:
                rec._sync_domains()
            except M365GraphError as exc:
                _logger.info("Domains of tenant %s not read: %s", rec.id, exc)
        name = rec.domain_ids.filtered('is_initial')[:1].name or ''
        if not name and (rec.domain or '').lower().endswith('.onmicrosoft.com'):
            name = rec.domain
        return name.split('.')[0] if name else ''

    def _ingram_culture(self):
        """Culture of the customer (``customer_culture``), e.g. en-IN: the one of the
        tenant, else English of its country."""
        self.ensure_one()
        if (self.culture or '').strip():
            return self.culture.strip()
        return 'en-%s' % self.country_id.code if self.country_id.code else DEFAULT_CULTURE

    def _ingram_phone(self):
        """Contact phone as Microsoft accepts it (``effective_phonenumber``): the national
        number, digits only, e.g. +91 80 5555 0100 or 080 5555 0100 -> 8055550100,
        +1 425 555 0100 -> 4255550100. Written otherwise, Microsoft refuses it ("The phone
        number +1 425 555 0100 has an invalid format", Ingram Micro sandbox, Dec 2026)."""
        self.ensure_one()
        phone = (self.contact_phone or '').strip()
        digits = re.sub(r'\D', '', phone)
        code = str(self.country_id.phone_code or '')
        if phone.startswith(('+', '00')):  # international: without the country code
            if phone.startswith('00'):
                digits = digits[2:]
            if code and digits.startswith(code):
                digits = digits[len(code):]
        elif code == '1' and len(digits) == 11 and digits.startswith('1'):
            digits = digits[1:]  # 1 425 555 0100: trunk prefix of North America
        if self.country_id.code not in KEEP_LEADING_ZERO:
            digits = digits.lstrip('0')  # trunk prefix, e.g. 080 in India
        return digits

    def _ingram_tax_id(self):
        """Tax ID of the customer (``customer_tax_id``): the one of the tenant, else the Tax
        ID of its customer or of the company of that customer."""
        self.ensure_one()
        customer = self.sudo().tenant_customer_id
        return ((self.organization_registration_number or '').strip()
                or (customer.vat or '').strip() or (customer.parent_id.vat or '').strip())

    def _ingram_creation_order(self):
        """Order creating the tenant: the latest one not cancelled nor rejected."""
        self.ensure_one()
        return self.ingram_order_ids.filtered(
            lambda o: o.create_tenant and o.state not in ('cancelled', 'rejected'))[:1]

    # ------------------------------------------------------------------
    # Check
    # ------------------------------------------------------------------
    def _check_values(self):
        """Errors in the data (also when a form or a file row is saved)."""
        errors = super()._check_values()
        prefix = (self.domain or '').split('.')[0]
        if len(prefix) > DOMAIN_PREFIX_MAX:
            errors.append(_("Ingram Micro accepts %(max)s characters at most before "
                            ".onmicrosoft.com: %(prefix)s has %(count)s.",
                            max=DOMAIN_PREFIX_MAX, prefix=prefix, count=len(prefix)))
        return errors

    def _ingram_creation_errors(self):
        """What Ingram Micro needs to create the tenant (Check button)."""
        self.ensure_one()
        if self.creation_channel == 'ingram_portal':
            return self._portal_creation_errors()
        errors = []
        if not self.env['m365.ingram.account']._get_default():
            errors.append(_("Add an Ingram Micro account first."))
            return errors
        if not self.address_state and self.country_id.state_ids:
            errors.append(_("%s is required: Ingram Micro sends it to Microsoft.",
                            self._fields['address_state'].string))
        if not self._mca_recorded():
            errors.append(_("Record who accepted the Microsoft Customer Agreement, and when: "
                            "Ingram Micro sends it to Microsoft to create the tenant."))
        # The Tax ID is checked with the fields Ingram Micro requires (customer_tax_id, e.g.
        # in India; not in the US)
        order = self._ingram_creation_order()
        if not order:
            if not (self.requested_subscriptions or '').strip():
                errors.append(_("Enter the Subscriptions to Buy: Ingram Micro creates the "
                                "tenant with the first order."))
                return errors
            lines, line_errors = self._parse_requested_ingram()
            if line_errors:
                return errors + line_errors
            account = self.env['m365.ingram.account']._get_default()
            order = self.env['m365.ingram.order'].new({
                'tenant_id': self.id, 'account_id': account.id, 'create_tenant': True,
                'line_ids': [Command.create({'plan_id': plan.id, 'term_id': term.id or False,
                                             'quantity': qty})
                             for plan, term, qty in lines],
            })
        if not errors:
            # What the order will send: the fields Ingram Micro requires (e.g. tier1_mpn)
            # and the End User ID are reported now, not when the order fails
            errors += list(filter(None, [order._end_user_id_error(),
                                         order._end_user_errors()]))
            errors += order._vendor_info_errors()
        return errors

    def _portal_creation_errors(self):
        """What the Ingram Micro portal asks to create the tenant alone: no Subscriptions
        to Buy needed, no call to Ingram Micro. Subscriptions to Buy, when entered, must
        be found in the catalog: they are ordered once the tenant is created."""
        self.ensure_one()
        errors = []
        if not self.address_state and self.country_id.state_ids:
            errors.append(_("%s is required: the Ingram Micro portal sends it to Microsoft.",
                            self._fields['address_state'].string))
        if not self._mca_recorded():
            errors.append(_("Record who accepted the Microsoft Customer Agreement, and when: "
                            "the Ingram Micro portal asks for it to create the tenant."))
        if self.country_id.code in REGISTRATION_COUNTRIES and not self._ingram_tax_id():
            errors.append(_("%(field)s is required for %(country)s (e.g. the GSTIN in India), "
                            "on the tenant or as Tax ID of its customer: the Ingram Micro "
                            "portal asks for it to create the tenant.",
                            field=self._fields['organization_registration_number'].string,
                            country=self.country_id.name))
        if (self.requested_subscriptions or '').strip():
            _lines, line_errors = self._parse_requested_ingram()
            errors += line_errors
        return errors

    def _check_with_microsoft(self):
        """What Ingram Micro needs, and the domain free (the address is checked by Ingram
        Micro and Microsoft with the order). :return: errors"""
        self.ensure_one()
        return self._ingram_creation_errors() or self._check_domain()

    def _domain_available(self, domain):
        """The .onmicrosoft.com domain has no tenant in Microsoft 365."""
        self.ensure_one()
        tenant_guid = self._lookup_tenant_id(domain)
        if tenant_guid is None:
            raise M365GraphError(_("Microsoft 365 did not tell whether %s is free: check "
                                   "again later.", domain))
        return not tenant_guid

    def _lookup_tenant_id(self, domain):
        """Directory ID of the tenant owning a domain, from the public OpenID configuration
        of the domain.

        :return: the ID; False when no tenant has the domain; None when Microsoft gave no
            answer
        """
        self.ensure_one()
        authority = (self.authority_url or 'https://login.microsoftonline.com').rstrip('/')
        url = "%s/%s/v2.0/.well-known/openid-configuration" % (
            authority, urllib.parse.quote(domain or '', safe=''))
        try:
            resp = requests.get(url, timeout=20)
        except requests.RequestException as exc:
            _logger.info("Tenant of %s not looked up: %s", domain, exc)
            return None
        if resp.status_code in (400, 404):  # AADSTS90002: tenant not found
            return False
        if resp.status_code != 200:
            return None
        try:
            issuer = (resp.json() or {}).get('issuer') or ''
        except ValueError:
            return None
        match = GUID_RE.search(issuer)
        return match.group(0).lower() if match else None

    # ------------------------------------------------------------------
    # Creation
    # ------------------------------------------------------------------
    def action_create(self):
        """Order the Subscriptions to Buy of the checked (or failed) new tenants from
        Ingram Micro, approved by the administrator: Ingram Micro creates the tenants.
        A tenant of the portal channel opens instead what to enter in the portal."""
        self._check_admin()
        todo = self.filtered(lambda t: t.tenant_type == 'new'
                             and t.provision_state in ('ready', 'failed'))
        if not todo:
            raise UserError(_("Check the tenants first: only checked or failed new tenants "
                              "can be created."))
        portal = todo.filtered(lambda t: t.creation_channel == 'ingram_portal')
        if portal:
            if len(todo) > 1:
                raise UserError(_("Tenants created in the Ingram Micro portal are created one "
                                  "by one: open %s.", ", ".join(portal.mapped('name'))))
            return portal.action_create_in_portal()
        messages, errors = [], []
        for rec in todo:
            try:
                rec._ingram_start_creation(approve=True)
            except UserError as exc:  # M365GraphError included
                errors.append("%s: %s" % (rec.name, exc))
                continue
            if rec.provision_state != 'queued':
                errors.append("%s: %s" % (rec.name, rec.provision_error or '-'))
        sent = todo.filtered(lambda t: t.provision_state == 'queued')
        sandbox = sent.sudo().ingram_creation_order_id.account_id.filtered(
            lambda a: a._is_sandbox())
        if sent:
            messages.append(_(
                "%s tenant(s) ordered from Ingram Micro, which creates them. Odoo sees each "
                "tenant once its domain exists in Microsoft 365 (checked every hour).",
                len(sent)))
        if sandbox:
            messages.append(_("Ingram Micro account %s is a sandbox: its orders create no "
                              "real Microsoft 365 tenant.", ", ".join(sandbox.mapped('name'))))
        if errors:
            messages.append(_("Not ordered: %s", "; ".join(errors)))
        return self._notify(" ".join(messages),
                            'warning' if errors or sandbox else 'success')

    def _ingram_start_creation(self, approve):
        """Order of the Subscriptions to Buy that creates the tenant, submitted; sent when
        ``approve``. An order that failed is sent again (looked for at Ingram Micro first
        when it may exist there). :return: the order"""
        self.ensure_one()
        order = self._ingram_creation_order()
        if not order:
            order = self._order_requested_ingram(create_tenant=True)
        elif order.state == 'draft':
            order.action_submit()
        self.sudo().queued_by = self.env.uid
        if approve and order.state == 'submitted':
            order.action_approve()
        elif approve and order.state in ('failed', 'sending'):
            order.action_retry()
        order._sync_tenant_creation()
        return order

    def _trigger_creation_check(self):
        cron = self.env.ref('m365_license_management.ir_cron_m365_create_tenants',
                            raise_if_not_found=False)
        if cron:
            cron.sudo()._trigger(at=datetime.now(timezone.utc).replace(tzinfo=None)
                                 + CHECK_AFTER)

    # Portal channel
    def action_create_in_portal(self):
        """What to enter in the Ingram Micro portal to create the tenant alone."""
        self._check_admin()
        self.ensure_one()
        if self.tenant_type != 'new' or self.creation_channel != 'ingram_portal':
            raise UserError(_("%s is not a new tenant created in the Ingram Micro portal.",
                              self.name))
        if self.provision_state not in ('ready', 'failed'):
            raise UserError(_("Check tenant %s first.", self.name))
        # e.g. the order of a tenant moved from the API channel before 19.0.1.11.1
        self._cancel_creation_orders()
        customer = self.sudo().tenant_customer_id
        wizard = self.env['m365.tenant.portal.creation'].create({
            'tenant_id': self.id,
            'created_domain': (self.domain or '').split('.')[0],
            'customer_id': customer.id or False,
            'end_user_id': (customer.ingram_end_user_id or '').strip() or False,
        })
        return {
            'type': 'ir.actions.act_window',
            'name': _("Create in Ingram Micro Portal"),
            'res_model': 'm365.tenant.portal.creation',
            'res_id': wizard.id,
            'view_mode': 'form',
            'target': 'new',
        }

    def _portal_creation_summary(self):
        return _("Create %s in the Ingram Micro portal", self.name)

    def _request_portal_creation(self, user):
        """Creation asked by a portal user (Create of the customer portal): the
        administrators create the tenant in the Ingram Micro portal (to-do)."""
        self.ensure_one()
        message = _("Creation requested on the portal by %s: create the tenant in the Ingram "
                    "Micro portal (Create in Ingram Micro Portal).", user.name)
        self._schedule_prov_activity(self._portal_creation_summary(), message)
        self._message_log(body=message)
        self._log('provision_tenant', 'info', "%s: %s" % (self.name, message), user=user)

    def _portal_created(self, domain=None, end_user_id=None):
        """The tenant was created in the Ingram Micro portal: Creating until its domain
        exists in Microsoft 365.

        :param domain: the .onmicrosoft.com domain created, when not the one of Odoo
        :param end_user_id: the End User ID of the customer shown by the portal, saved on
            the customer and sent with its orders. Required (else the one already on the
            customer): on UAT (Dec 2026) a tenant was recorded as created 36 seconds after
            Check, without being created, and waited for ever.
        """
        self.ensure_one()
        sudo = self.sudo()
        domain = self._normalise_domain(domain) or self.domain
        if not DOMAIN_RE.match(domain or ''):
            raise UserError(_("Domain \"%s\" is not valid, e.g. contoso.onmicrosoft.com.",
                              domain))
        if len(domain.split('.')[0]) > DOMAIN_PREFIX_MAX:
            raise UserError(_("Ingram Micro accepts %s characters at most before "
                              ".onmicrosoft.com.", DOMAIN_PREFIX_MAX))
        customer = sudo.tenant_customer_id
        if not customer:
            raise UserError(_("Link tenant %s to a tenant customer first: its End User ID is "
                              "saved on the customer.", self.name))
        end_user_id = ((end_user_id or '').strip()
                       or (customer.ingram_end_user_id or '').strip())
        if not end_user_id:
            raise UserError(_(
                "Enter the Ingram Micro End User ID that the portal shows for the customer "
                "once tenant %s is created there: Odoo records the tenant as created with "
                "it, and its license orders need it.", self.name))
        if len(end_user_id) > INGRAM_END_USER_ID_MAX:
            raise UserError(_("Ingram Micro accepts an End User ID of %s characters at "
                              "most.", INGRAM_END_USER_ID_MAX))
        if customer.ingram_end_user_id != end_user_id:
            customer.ingram_end_user_id = end_user_id
        changed = domain != self.domain
        old = self.domain
        sudo.write({'domain': domain, 'provision_state': 'queued', 'provision_error': False,
                    'queued_by': self.env.uid, 'portal_created_date': fields.Datetime.now()})
        message = _("Created in the Ingram Micro portal by %(user)s, as %(domain)s.",
                    user=self.env.user.name, domain=domain)
        if changed:
            message += " " + _("(instead of %s)", old)
        message += " " + _("Ingram Micro End User ID: %s.", end_user_id)
        sudo.message_post(body=message)
        self._log('provision_tenant', 'info', "%s: %s" % (self.name, message))
        # The request of the portal user is done
        sudo.activity_ids.filtered(
            lambda a: a.summary == sudo._portal_creation_summary()).unlink()
        self._trigger_creation_check()
        return True

    def action_portal_back_to_ready(self):
        """Not created in the portal after all (or with other data): back to Ready."""
        self._check_admin()
        for rec in self.filtered(lambda t: t.creation_channel == 'ingram_portal'
                                 and t.provision_state == 'queued'):
            rec.sudo().write({'provision_state': 'ready', 'portal_created_date': False})
            rec.message_post(body=_("Back to Ready by %s: not created in the Ingram Micro "
                                    "portal yet.", self.env.user.name))
        return True

    def action_order_requested_subscriptions(self):
        """Order the Subscriptions to Buy of a created tenant (existing tenant at Ingram
        Micro), submitted for approval."""
        self._check_admin()
        self.ensure_one()
        if self.tenant_type == 'new' and self.provision_state != 'done':
            raise UserError(_("Create tenant %s first: its Subscriptions to Buy are ordered "
                              "once it exists in Microsoft 365.", self.name))
        if self.sudo()._purchase_orders():
            return self.action_view_ingram_orders()
        order = self._order_requested_ingram()
        return {
            'type': 'ir.actions.act_window',
            'res_model': 'm365.ingram.order',
            'res_id': order.id,
            'view_mode': 'form',
            'target': 'current',
        }

    def _ingram_check_created(self):
        """Tenants whose creation order Ingram Micro accepted, or created in the Ingram
        Micro portal: Created once their domain exists in Microsoft 365. :return: the
        tenants created"""
        created = self.browse()
        for rec in self.filtered(lambda t: t.provision_state == 'queued'):
            portal = rec.creation_channel == 'ingram_portal'
            order = rec.env['m365.ingram.order'] if portal else rec.sudo()._ingram_creation_order()
            if not portal and order.state not in ACCEPTED_STATES:
                continue
            tenant_guid = rec._lookup_tenant_id(rec.domain)
            if tenant_guid and rec._ingram_creation_done(tenant_guid, order):
                created |= rec
            elif tenant_guid is False:  # not None: Microsoft 365 gave no answer
                rec._creation_overdue_alert(order)
            rec._commit()
        return created

    def _creation_alert_summary(self):
        return _("%s not found in Microsoft 365", self.name)

    def _creation_overdue_alert(self, order):
        """Tell the administrators, once per wait, that the tenant still does not exist in
        Microsoft 365 CREATION_ALERT_AFTER after it was recorded as created in the Ingram
        Micro portal, or after Ingram Micro accepted the order creating it (UAT, Dec 2026:
        a tenant recorded as created in the portal, but not created, stayed Creating and
        nobody was told). :return: True when told now"""
        self.ensure_one()
        portal = self.creation_channel == 'ingram_portal'
        since = (self.portal_created_date if portal
                 else order.sent_date or order.confirmed_date)
        now = fields.Datetime.now()
        if (not since or now - since < CREATION_ALERT_AFTER
                or (self.creation_alert_date and self.creation_alert_date >= since)):
            return False
        hours = int((now - since).total_seconds() // 3600)
        if portal:
            message = _(
                "%(domain)s does not exist in Microsoft 365 %(hours)s hours after %(name)s "
                "was recorded as created in the Ingram Micro portal. Check in the portal that "
                "the tenant was created, with this .onmicrosoft.com name. If it was not, press "
                "Back to Ready.", domain=self.domain, hours=hours, name=self.name)
        else:
            message = _(
                "%(domain)s does not exist in Microsoft 365 %(hours)s hours after Ingram Micro "
                "accepted order %(order)s (confirmation %(number)s), which creates %(name)s: "
                "ask Ingram Micro about the order.", domain=self.domain, hours=hours,
                order=order.name, number=order.confirmation_number or '-', name=self.name)
            if order.account_id._is_sandbox():
                message += " " + _("Ingram Micro account %s is a sandbox: its orders create "
                                   "no real Microsoft 365 tenant.", order.account_id.name)
        sudo = self.sudo()
        sudo.creation_alert_date = now
        sudo.message_post(body=message)
        self._log('provision_tenant', 'failed', "%s: %s" % (self.name, message),
                  user=sudo.queued_by or None)
        self._schedule_prov_activity(self._creation_alert_summary(), message)
        return True

    def _ingram_creation_done(self, tenant_guid, order):
        self.ensure_one()
        sudo = self.sudo()
        other = sudo.with_context(active_test=False).search(
            [('tenant_id', '=ilike', tenant_guid), ('id', '!=', self.id)], limit=1)
        if other:
            sudo.write({'provision_state': 'failed', 'provision_error': _(
                "%(domain)s belongs to the tenant %(id)s, already in Odoo as %(name)s.",
                domain=self.domain, id=tenant_guid, name=other.name)})
            return False
        sudo.write({
            'provision_state': 'done',
            'provision_error': False,
            'tenant_id': tenant_guid,
            'created_date': fields.Datetime.now(),
            'ingram_relationship': True,
            'ingram_relationship_date': fields.Date.context_today(self),
        })
        if order:
            how = _("by Ingram Micro (order %s)", order.name)
        else:
            how = _("in the Ingram Micro portal")
        sudo.message_post(body=_("Tenant created in Microsoft 365 %(how)s. Directory (tenant) "
                                 "ID: %(id)s. Ingram Micro gives the initial admin user.",
                                 how=how, id=tenant_guid))
        self._log('provision_tenant', 'success',
                  _("%(name)s (%(domain)s) created %(how)s.",
                    name=self.name, domain=self.domain, how=how),
                  user=sudo.queued_by or None)
        return True

    @api.model
    def _cron_provision_tenants(self):
        """Look for the tenants ordered from Ingram Micro in Microsoft 365."""
        self.search([('tenant_type', '=', 'new'), ('provision_state', '=', 'queued')],
                    order='id')._ingram_check_created()

    def action_check_ingram_creation(self):
        """Look for the tenants ordered from Ingram Micro in Microsoft 365."""
        self._check_admin()
        queued = self.filtered(lambda t: t.provision_state == 'queued')
        created = queued._ingram_check_created()
        if created:
            return self._notify(_("%s tenant(s) created in Microsoft 365.", len(created)))
        waiting = queued.filtered(
            lambda t: t.sudo()._ingram_creation_order().state == 'submitted')
        if waiting:
            return self._notify(_("Approve first the order(s) %s, which create the tenant.",
                                  ", ".join(waiting.sudo().mapped(
                                      lambda t: t._ingram_creation_order().name))), 'warning')
        if queued.filtered(lambda t: t.creation_channel == 'ingram_portal'):
            return self._notify(_(
                "%s does not exist in Microsoft 365 yet: checked again every hour. If it was "
                "created in the Ingram Micro portal with another .onmicrosoft.com name, press "
                "Back to Ready and create it again in Odoo with that name.",
                ", ".join(queued.mapped('domain'))), 'info')
        return self._notify(_("Ingram Micro has not created the tenant yet: checked again "
                              "every hour."), 'info')

    # ------------------------------------------------------------------
    # Provisioning step
    # ------------------------------------------------------------------
    def _prov_order_failed(self, order, interactive):
        """Result of the step when the order creating the tenant failed."""
        if order.send_attempted and not interactive:
            raise M365GraphError(order.error_message or _("Order failed."))  # retried later
        return 'action', _("Order %(order)s failed: %(error)s", order=order.name,
                           error=order.error_message or '-')

    def _prov_run_tenant(self, interactive):
        if self.provision_state == 'draft':
            self.action_check()
            if self.provision_state != 'ready':
                return 'action', _("Check failed: %s", self.provision_error or '-')
        if self.creation_channel == 'ingram_portal':
            return self._prov_run_tenant_portal(interactive)
        order = self._ingram_creation_order()
        if order.state == 'failed':
            if not (interactive or order.send_attempted):
                return 'action', _("Ingram Micro refused the order %(order)s: %(error)s",
                                   order=order.name, error=order.error_message or '-')
            order.action_retry()  # looks for it at Ingram Micro first when it may exist
            if order.state == 'failed':
                return self._prov_order_failed(order, interactive)
        elif not order and self.provision_state == 'failed' and not interactive:
            # The order was cancelled or rejected: ordering again is for a person
            return 'action', self.provision_error or _("Order cancelled.")
        elif not order or order.state == 'draft':
            order = self._ingram_start_creation(approve=False)
        if order.state == 'submitted':
            if not self.prov_approve_orders:
                return 'action', _("Approval of the order %s, which creates the tenant",
                                   order.name)
            order._log('info', _("approved automatically (option of the customer file "
                                 "imported by %s).", self.env.user.name))
            order.action_approve()
            if order.state == 'failed':
                return self._prov_order_failed(order, interactive)
        if self.provision_state == 'done' or self._ingram_check_created():
            return 'progress', _("Tenant created by Ingram Micro.")
        return 'waiting', _("Ingram Micro to create the tenant (order %s)", order.name)

    def _prov_run_tenant_portal(self, interactive):
        """Step of a tenant created in the Ingram Micro portal: a person creates it there;
        the Subscriptions to Buy are ordered by the Subscriptions step afterwards."""
        if self.provision_state == 'done' or self._ingram_check_created():
            return 'progress', _("Tenant created in the Ingram Micro portal.")
        if self.provision_state == 'queued':
            return 'waiting', _("%s in Microsoft 365, created in the Ingram Micro portal",
                                self.domain)
        message = _("Create %(name)s in the Ingram Micro portal (Create in Ingram Micro "
                    "Portal): %(error)s", name=self.name, error=self.provision_error or '-') \
            if self.provision_state == 'failed' else \
            _("Create %s in the Ingram Micro portal (Create in Ingram Micro Portal)", self.name)
        if interactive:
            return 'action', message, self.action_create_in_portal()
        return 'action', message
