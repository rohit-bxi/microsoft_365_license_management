# -*- coding: utf-8 -*-
"""New tenants created by Ingram Micro with their first order (19.0.1.10.0)."""
import copy
from datetime import timedelta
from unittest.mock import patch

import requests

from odoo import fields
from odoo.exceptions import UserError, ValidationError
from odoo.tests import tagged

from ..models.m365_ingram_account import M365IngramAuthError, M365IngramError
from .common import MODELS, http_response
from .test_m365_ingram import IM_PATH, ORDERS, FakeIngram, IngramCommon

TENANT_MODULE = MODELS + '.m365_ingram_tenant'
LOOKUP = TENANT_MODULE + '.M365TenantIngramCreation._lookup_tenant_id'
HTTP_GET = TENANT_MODULE + '.requests.get'
VRI = '/resellers/v7/vendorrequiredinfo'
GUID_NEW = 'abcdef01-2345-6789-abcd-ef0123456789'


def sub(name, value='', **extra):
    return dict({'attributeName': name, 'attributeValue': value, 'choices': []}, **extra)


# Vendor required info of a Microsoft plan, as Ingram Micro returns it (UAT, Nov 2026)
REQUIRED_INFO = [{
    'planId': '438292', 'planName': 'Microsoft 365 E3 (NCE COM MTH)', 'responseMessages': [],
    'vmfAdditionalAttributes': [],
    'vriAdditionalAttributes': [{
        'vendorName': 'Microsoft', 'productId': 'PRD-814-505-018',
        'additionalAttributes': [
            sub('tier1_mpn', '5068860'),
            sub('tenant_preference', 'new,existing', choices=[
                {'attributeValue': 'new', 'choices': [
                    sub('customer_culture', 'en-US,en-IN,hi-IN'),
                    sub('microsoft_domain', 'onmicrosoft.com'),
                    sub('effective_address'), sub('effective_city'), sub('effective_state'),
                    sub('effective_postal_code'), sub('effective_country'),
                    sub('mca_acceptance', 'yes,no'), sub('first_name_agreement'),
                    sub('last_name_agreement'), sub('email_address_agreement'),
                    sub('agreement_date'), sub('customer_tax_id'),
                    sub('effective_phonenumber'),
                    sub('partner_on_record_attestation_accepted', 'attestation_accepted'),
                    sub('special_qualifications', 'None,StateOwnedEntity'),
                    sub('address_approved_by_user', 'approved'),
                ]},
                {'attributeValue': 'existing', 'choices': [
                    sub('microsoft_domain', 'onmicrosoft.com'), sub('relationship_url', 'yes,no'),
                ]},
            ]),
            sub('indirect_reseller_domain', 'bxitech.onmicrosoft.com'),
            sub('MCA_Agreement_Acceptance', 'Yes,No'),
        ],
    }],
}]

EXPECTED_ATTRIBUTES = {
    'tier1_mpn': '5068860',
    'tenant_preference': 'new',
    'customer_culture': 'en-IN',
    'microsoft_domain': 'fabrikam',
    'effective_address': '2 Residency Road',
    'effective_city': 'Bengaluru',
    'effective_state': 'KA',
    'effective_postal_code': '560025',
    'effective_country': 'IN',
    'mca_acceptance': 'yes',
    'first_name_agreement': 'Alex',
    'last_name_agreement': 'Wilber',
    'email_address_agreement': 'alex@fabrikam.com',
    'agreement_date': '11-10-2026',
    'customer_tax_id': '29AAACF1234A1Z5',
    'effective_phonenumber': '8055550100',  # national number, digits only
    'partner_on_record_attestation_accepted': 'attestation_accepted',
    'special_qualifications': 'None',
    'address_approved_by_user': 'approved',
    'indirect_reseller_domain': 'bxitech.onmicrosoft.com',
    'MCA_Agreement_Acceptance': 'Yes',
}


def attributes(body):
    """{name: value} of the vendor required info of the first line of an order body."""
    group = body['lines'][0]['vriAdditionalAttributes'][0]
    return {a['attributeName']: a['attributeValue'] for a in group['additionalAttributes']}


@tagged('post_install', '-at_install')
class TestM365IngramTenant(IngramCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.new = cls.env['m365.tenant'].create({
            'name': 'Fabrikam', 'tenant_type': 'new', 'domain': 'fabrikam',
            'contact_first_name': 'Alex', 'contact_last_name': 'Wilber',
            'contact_email': 'alex@fabrikam.com', 'contact_phone': '+91 80 5555 0100',
            'address_line1': '2 Residency Road', 'city': 'Bengaluru', 'address_state': 'KA',
            'postal_code': '560025', 'country_id': cls.env.ref('base.in').id,
            'mca_accepted': True, 'mca_first_name': 'Alex', 'mca_last_name': 'Wilber',
            'mca_email': 'alex@fabrikam.com', 'mca_date': fields.Date.to_date('2026-11-10'),
            'requested_subscriptions': 'Microsoft 365 E3 (NCE COM MTH) = 5',
            'organization_registration_number': '29AAACF1234A1Z5',
        })

    def _fake(self, **routes):
        return FakeIngram(dict({('POST', VRI): copy.deepcopy(REQUIRED_INFO),
                                ('POST', ORDERS): {'confirmationNumber': 'C-1001'}},
                               **routes))

    def _check(self, tenant=None, used=False, fake=None):
        """Check, Ingram Micro answering the vendor required info (``fake``)."""
        tenant = (tenant or self.new).with_user(self.admin)
        with patch(LOOKUP, return_value=used) as lookup, \
                patch(IM_PATH, side_effect=fake or self._fake()):
            tenant.action_check()
        return lookup

    def _create(self, fake=None):
        fake = fake or self._fake()
        with patch(IM_PATH, side_effect=fake):
            action = self.new.with_user(self.admin).action_create()
        return fake, action

    # ------------------------------------------------------------------
    # Channel and check
    # ------------------------------------------------------------------
    def test_channel(self):
        """Partner Center is disabled: every new tenant is created through Ingram Micro,
        in its portal by default (system parameter m365.tenant_creation_channel)."""
        self.assertEqual(self.new.creation_channel, 'ingram')  # parameter of the tests
        self.assertEqual(self.new._purchase_channel(), 'ingram')
        Tenant = self.env['m365.tenant']
        self.assertEqual(Tenant.default_get(['creation_channel'])['creation_channel'], 'ingram')
        self.assertEqual([key for key, _label in Tenant._fields['creation_channel'].selection],
                         ['ingram_portal', 'ingram'])
        Param = self.env['ir.config_parameter']
        for value, expected in (('ingram_portal', 'ingram_portal'), ('', 'ingram_portal'),
                                ('unknown', 'ingram_portal'), ('ingram', 'ingram')):
            Param.set_param('m365.tenant_creation_channel', value)
            self.assertEqual(Tenant._default_creation_channel(), expected, value)
        # Neither culture / language nor a Partner Center account are needed
        self.assertFalse(self.new.culture or self.new.partner_account_id)
        # Even with a Partner Center account buying through Partner Center
        account = self.env['m365.partner.account'].with_context(active_test=False).search(
            [], limit=1)
        if account:
            account.write({'active': True, 'purchase_channel': 'partner_center'})
            self.assertEqual(self.new._purchase_channel(), 'ingram')

    def test_check(self):
        lookup = self._check()
        self.assertEqual((self.new.provision_state, self.new.provision_error), ('ready', False))
        # The domain is looked up in Microsoft 365; no registration number for Ingram Micro
        self.assertEqual(lookup.call_args.args, ('fabrikam.onmicrosoft.com',))

        self.new.contact_phone = False
        self.assertEqual(self.new.provision_state, 'draft')  # checked again
        self._check()
        self.assertEqual(self.new.provision_error, 'Contact Phone is required.')
        # What Ingram Micro needs: checked once the data is valid
        self.new.write({'contact_phone': '+91 80 5555 0100', 'mca_accepted': False,
                        'requested_subscriptions': 'Unknown Plan = 2', 'address_state': False,
                        'organization_registration_number': False})
        lookup = self._check()
        error = self.new.provision_error
        self.assertEqual(self.new.provision_state, 'draft')
        self.assertIn('State / Region is required', error)  # India has states
        self.assertIn('Microsoft Customer Agreement', error)
        self.assertIn('Plan "Unknown Plan" not found', error)
        self.assertFalse(lookup.called)

        # The Tax ID: Ingram Micro requires customer_tax_id for India
        self.new.write({'mca_accepted': True, 'address_state': 'KA',
                        'requested_subscriptions': 'Microsoft 365 E3 (NCE COM MTH) = 5'})
        lookup = self._check()
        self.assertEqual(self.new.provision_state, 'draft')
        self.assertIn('Customer Tax ID is required (e.g. the GSTIN in India)',
                      self.new.provision_error)
        self.assertFalse(lookup.called)

        self.new.write({'organization_registration_number': '29AAACF1234A1Z5',
                        'domain': 'fabrikam-international-holdings-ltd'})
        self._check()
        self.assertIn('27 characters at most', self.new.provision_error)

        self.new.domain = 'fabrikam'
        self._check(used=GUID_NEW)
        self.assertIn('already used in Microsoft 365', self.new.provision_error)
        self._check(used=None)
        self.assertIn('did not tell whether', self.new.provision_error)

        self.new.requested_subscriptions = False
        self._check()
        self.assertIn('Enter the Subscriptions to Buy', self.new.provision_error)

    def test_lookup_tenant_id(self):
        found = http_response(200, {'issuer': 'https://login.microsoftonline.com/%s/v2.0'
                                              % GUID_NEW.upper()})
        with patch(HTTP_GET, return_value=found) as get:
            self.assertEqual(self.new._lookup_tenant_id('fabrikam.onmicrosoft.com'), GUID_NEW)
        self.assertEqual(get.call_args.args, (
            'https://login.microsoftonline.com/fabrikam.onmicrosoft.com/v2.0/'
            '.well-known/openid-configuration',))
        with patch(HTTP_GET, return_value=http_response(400, {'error': 'invalid_tenant'})):
            self.assertIs(self.new._lookup_tenant_id('fabrikam.onmicrosoft.com'), False)
        with patch(HTTP_GET, return_value=http_response(503, {})):
            self.assertIsNone(self.new._lookup_tenant_id('fabrikam.onmicrosoft.com'))
        with patch(HTTP_GET, side_effect=requests.ConnectionError('down')):
            self.assertIsNone(self.new._lookup_tenant_id('fabrikam.onmicrosoft.com'))

    # ------------------------------------------------------------------
    # Order creating the tenant
    # ------------------------------------------------------------------
    def test_create(self):
        # Ingram Micro refuses a line without them (UAT, HTTP 400): from the plan details
        self.plan.write({'resource_id': '2291651', 'billing_period': '1 month'})
        self._check()
        fake, action = self._create()
        order = self.new.ingram_creation_order_id
        self.assertEqual(action['params']['type'], 'success')
        self.assertTrue(order.create_tenant)
        self.assertEqual((order.state, order.confirmation_number), ('sent', 'C-1001'))
        self.assertEqual(order.approver_id, self.admin)
        self.assertEqual((self.new.provision_state, self.new.queued_by),
                         ('queued', self.admin))
        self.assertEqual(fake.bodies('POST', VRI), [{'products': [{'planID': '438292'}]}])
        body = fake.bodies('POST', ORDERS)[0]
        line = body['lines'][0]
        self.assertEqual((line['planid'], line['quantity'], line['ingramPartNumber']),
                         ('438292', 5, 'MS-E3-M'))
        self.assertNotIn('subscriptionPeriod', line)  # the plan has no period
        self.assertEqual((line['resourceId'], line['billingPeriod']),
                         ('2291651', {'type': 'MONTHS', 'duration': 1}))
        group = line['vriAdditionalAttributes'][0]
        self.assertEqual((group['vendorName'], group['productId']),
                         ('Microsoft', 'PRD-814-505-018'))
        self.assertEqual(attributes(body), EXPECTED_ATTRIBUTES)
        self.assertNotIn('relationship_url', attributes(body))  # choice "existing"
        self.assertEqual(body['endUserInfo']['companyName'], 'Fabrikam')

        # Created once the domain exists in Microsoft 365
        with patch(LOOKUP, return_value=False):
            self.env['m365.tenant']._cron_provision_tenants()
        self.assertEqual(self.new.provision_state, 'queued')
        with patch(LOOKUP, return_value=GUID_NEW):
            self.env['m365.tenant']._cron_provision_tenants()
        self.assertEqual((self.new.provision_state, self.new.tenant_id), ('done', GUID_NEW))
        self.assertTrue(self.new.ingram_relationship and self.new.ingram_relationship_date)
        self.assertTrue(self.new.created_date)
        self.assertEqual(self._logs('provision_tenant', self.new).status, 'success')
        # A tenant created stays created, whatever happens to its order
        order.write({'state': 'cancelled'})
        self.assertEqual(self.new.provision_state, 'done')

    def test_sandbox_and_not_found_after_a_day(self):
        """A sandbox account of Ingram Micro creates no real tenant: the tenant form,
        Create and the to-do of a tenant not found in Microsoft 365 a day after the
        order was accepted say so."""
        self.assertFalse(self.account.is_sandbox or self.new.ingram_sandbox)
        self.account.api_url = 'https://api.ingrammicro.com:443/sandbox/'
        self.assertTrue(self.account.is_sandbox)
        self.new.invalidate_recordset(['ingram_sandbox'])
        self.assertTrue(self.new.ingram_sandbox)
        self._check()
        _fake, action = self._create()
        self.assertEqual(action['params']['type'], 'warning')
        self.assertIn('Ingram Micro India is a sandbox', action['params']['message'])
        order = self.new.ingram_creation_order_id
        self.assertEqual((order.state, self.new.provision_state), ('sent', 'queued'))

        summary = 'Fabrikam not found in Microsoft 365'
        order.sent_date = fields.Datetime.now() - timedelta(hours=30)
        with patch(LOOKUP, return_value=False):
            self.env['m365.tenant']._cron_provision_tenants()
        todos = self.new.activity_ids.filtered(lambda a: a.summary == summary)
        self.assertTrue(todos)
        self.assertIn('30 hours after Ingram Micro accepted order %s (confirmation C-1001)'
                      % order.name, todos[0].note)
        self.assertIn('Ingram Micro India is a sandbox', todos[0].note)
        # Created after all: the to-do goes
        with patch(LOOKUP, return_value=GUID_NEW):
            self.env['m365.tenant']._cron_provision_tenants()
        self.assertEqual(self.new.provision_state, 'done')
        self.assertFalse(self.new.activity_ids.filtered(lambda a: a.summary == summary))

    def test_period_and_vendor_field(self):
        self.plan._set_terms([{'subscriptionPeriod': '1', 'subscriptionPeriodUnit': 'YEARS'}])
        self.env['m365.ingram.vmf.attribute'].create({
            'account_id': self.account.id, 'level': 'header', 'name': 'special_qualifications',
            'source': 'fixed', 'value': 'StateOwnedEntity'})
        self._check()
        fake, _action = self._create()
        body = fake.bodies('POST', ORDERS)[0]
        self.assertEqual(body['lines'][0]['subscriptionPeriod'], {'type': 'YEARS', 'duration': 1})
        self.assertEqual(attributes(body)['special_qualifications'], 'StateOwnedEntity')

    def test_existing_tenant_order(self):
        """An order for an existing tenant tells Ingram Micro which tenant gets the
        licenses: tenant_preference existing and its .onmicrosoft.com domain."""
        self.plan._set_terms([{'subscriptionPeriod': '1', 'subscriptionPeriodUnit': 'YEARS'}])
        self.tenant.write({'mca_accepted': True, 'mca_first_name': 'Megan',
                           'mca_email': 'megan@contoso.com',
                           'mca_date': fields.Date.to_date('2026-11-01')})
        order = self._submitted()
        fake = self._fake()
        with patch(IM_PATH, side_effect=fake):
            order.with_user(self.admin).action_approve()
        self.assertEqual(order.state, 'sent', order.error_message)
        self.assertEqual(fake.bodies('POST', VRI), [{'products': [{'planID': '438292'}]}])
        line = fake.bodies('POST', ORDERS)[0]['lines'][0]
        self.assertEqual((line['planid'], line['subscriptionPeriod']),
                         ('438292', {'type': 'YEARS', 'duration': 1}))
        self.assertEqual(attributes({'lines': [line]}), {
            'tier1_mpn': '5068860', 'tenant_preference': 'existing',
            'microsoft_domain': 'contoso', 'relationship_url': 'no',
            'indirect_reseller_domain': 'bxitech.onmicrosoft.com',
            'MCA_Agreement_Acceptance': 'Yes'})

    def test_existing_tenant_without_domain(self):
        """Without its .onmicrosoft.com domain, Ingram Micro cannot find the tenant: the
        order is not submitted."""
        self.tenant.domain_ids.unlink()
        self.tenant.state = 'error'  # domains not read again from Microsoft 365
        with self.assertRaisesRegex(UserError, 'onmicrosoft.com domain of tenant Contoso'):
            self._submitted()
        # A vendor field gives it
        self.env['m365.ingram.vmf.attribute'].create({
            'account_id': self.account.id, 'level': 'header', 'name': 'microsoft_domain',
            'source': 'fixed', 'value': 'contoso'})
        self.assertEqual(self._submitted().state, 'submitted')

    def test_missing_required_field(self):
        info = copy.deepcopy(REQUIRED_INFO)
        info[0]['vriAdditionalAttributes'][0]['additionalAttributes'].append(
            sub('customer_po_ref'))
        self._check()
        fake = self._fake()
        fake.routes[('POST', VRI)] = info
        _fake, action = self._create(fake)
        order = self.new.ingram_creation_order_id
        self.assertEqual(action['params']['type'], 'warning')
        self.assertEqual(order.state, 'failed')
        self.assertFalse(fake.bodies('POST', ORDERS))  # nothing sent
        self.assertEqual(self.new.provision_state, 'failed')
        self.assertIn('customer_po_ref', self.new.provision_error)

        # Given as a vendor field of the account: Retry sends the same order
        self.env['m365.ingram.vmf.attribute'].create({
            'account_id': self.account.id, 'level': 'line', 'name': 'customer_po_ref',
            'source': 'fixed', 'value': 'PO-77'})
        self._create(fake)
        self.assertEqual(self.new.ingram_creation_order_id, order)
        self.assertEqual((order.state, self.new.provision_state), ('sent', 'queued'))
        self.assertEqual(attributes(fake.bodies('POST', ORDERS)[0])['customer_po_ref'], 'PO-77')

    def test_check_reports_vendor_fields(self):
        """A field Ingram Micro requires and Odoo cannot fill (UAT: tier1_mpn empty in the
        sandbox) is reported by Check, before any order, with Ingram Micro's description;
        a vendor field of the account gives it."""
        info = copy.deepcopy(REQUIRED_INFO)
        info[0]['vriAdditionalAttributes'][0]['additionalAttributes'][0] = sub(
            'tier1_mpn', '', attributeDescription='Microsoft Partner Number')
        fake = self._fake()
        fake.routes[('POST', VRI)] = info
        self._check(fake=fake)
        self.assertEqual(self.new.provision_state, 'draft')
        self.assertIn('tier1_mpn (Microsoft Partner Number)', self.new.provision_error)
        self.assertIn('Microsoft Partner ID (MPN) on Ingram Micro account',
                      self.new.provision_error)
        self.assertFalse(self.new.ingram_order_ids)  # no order created
        self.assertFalse(fake.bodies('POST', ORDERS))
        # The Microsoft Partner ID of the account gives it
        self.account.mpn_id = ' 5068860 '
        self._check(fake=fake)
        self.assertEqual((self.new.provision_state, self.new.provision_error), ('ready', False))
        fake, _action = self._create(fake)
        self.assertEqual(attributes(fake.bodies('POST', ORDERS)[0])['tier1_mpn'], '5068860')
        # A vendor field overrides it
        self.env['m365.ingram.vmf.attribute'].create({
            'account_id': self.account.id, 'level': 'line', 'name': 'tier1_mpn',
            'source': 'fixed', 'value': '1234567'})
        order = self.new.ingram_creation_order_id
        with patch(IM_PATH, side_effect=fake):
            body = order._order_body()
        self.assertEqual(attributes(body)['tier1_mpn'], '1234567')
        order.sudo().write({'state': 'cancelled', 'send_attempted': False})
        self.env['m365.ingram.vmf.attribute'].search([('name', '=', 'tier1_mpn')]).unlink()
        # Ingram Micro unreachable or login refused (UAT): not Ready, the order would fail
        self.new.action_reset_creation()
        self.new.provision_state = 'draft'
        fake.routes[('POST', VRI)] = M365IngramError(
            'Ingram Micro authentication failed. HTTP 500: Invalid client identifier', 500)
        self._check(fake=fake)
        self.assertEqual(self.new.provision_state, 'draft')
        self.assertIn('could not tell which fields', self.new.provision_error)
        # No vendor required info for the plan (404): the fields known to Odoo are sent
        fake.routes[('POST', VRI)] = M365IngramError('HTTP 404: not found', 404)
        self._check(fake=fake)
        self.assertEqual(self.new.provision_state, 'ready')

    def test_login_refused(self):
        """Ingram Micro refusing the login (UAT: production credentials, HTTP 500 Invalid
        client identifier): the order is not sent with guessed fields, and it is not taken
        for an order Ingram Micro may have received: it can be cancelled."""
        self._check()
        refused = M365IngramAuthError(
            'Ingram Micro authentication failed. HTTP 500: Invalid client identifier', 500)
        fake = self._fake()
        fake.routes[('POST', VRI)] = refused
        self._create(fake)
        order = self.new.ingram_creation_order_id
        self.assertEqual((order.state, order.send_attempted), ('failed', False))
        self.assertIn('Invalid client identifier', order.error_message)
        self.assertFalse(fake.bodies('POST', ORDERS))
        # Refused at the order call itself (token renewed then refused): not sent either
        fake = self._fake()
        fake.routes[('POST', ORDERS)] = refused
        with patch(IM_PATH, side_effect=fake):
            order.with_user(self.admin).action_retry()
        self.assertEqual((order.state, order.send_attempted), ('failed', False))
        order.with_user(self.admin).action_cancel()
        self.assertEqual(order.state, 'cancelled')

    def test_billing_period(self):
        Order = self.env['m365.ingram.order']
        self.assertEqual(Order._billing_period('1 month'), {'type': 'MONTHS', 'duration': 1})
        self.assertEqual(Order._billing_period('1 YEARS'), {'type': 'YEARS', 'duration': 1})
        self.assertEqual(Order._billing_period('12 Months'), {'type': 'MONTHS', 'duration': 12})
        self.assertFalse(Order._billing_period('P1M'))
        self.assertFalse(Order._billing_period(False))

    def test_culture_and_tax_id(self):
        """customer_culture: the culture of the tenant if Ingram Micro offers it, else
        English of its country, else en-US; customer_tax_id: the tenant's, else the Tax ID
        of its customer (UAT: both were missing)."""
        self.assertEqual(self.new._ingram_culture(), 'en-IN')  # no culture: the country
        customer = self.env['customer.customer'].create({'name': 'Fabrikam Group',
                                                         'vat': '29AAAFG0000A1Z1'})
        self.new.write({'organization_registration_number': False,
                        'tenant_customer_id': customer.id, 'culture': 'en-GB'})
        self._check()
        self.assertEqual(self.new.provision_state, 'ready', self.new.provision_error)
        fake, _action = self._create()
        values = attributes(fake.bodies('POST', ORDERS)[0])
        self.assertEqual((values['customer_tax_id'], values['customer_culture']),
                         ('29AAAFG0000A1Z1', 'en-US'))

    def test_date_hint(self):
        """attributeHint of a field: a date is written in the format it gives (else
        MM-DD-YYYY), and it is told with the field when the field is missing."""
        Order = self.env['m365.ingram.order']
        self.assertEqual(Order._hint_date_format('DD.MM.YYYY'), '%d.%m.%Y')
        self.assertEqual(Order._hint_date_format('', 'Agreement date (yyyy-mm-dd)'),
                         '%Y-%m-%d')
        self.assertEqual(Order._hint_date_format('Date of acceptance', None), '%m-%d-%Y')
        self.assertEqual(Order._hint_date_format('MM-MM-YYYY'), '%m-%d-%Y')
        info = copy.deepcopy(REQUIRED_INFO)
        group = info[0]['vriAdditionalAttributes'][0]['additionalAttributes']
        new_fields = group[1]['choices'][0]['choices']
        next(a for a in new_fields if a['attributeName'] == 'agreement_date')[
            'attributeHint'] = 'Date of acceptance, YYYY/MM/DD'
        new_fields.append(sub('customer_po_ref', attributeDescription='PO reference',
                              attributeHint='Up to 20 characters'))
        fake = self._fake()
        fake.routes[('POST', VRI)] = info
        self._check(fake=fake)
        self.assertEqual(self.new.provision_state, 'draft')
        self.assertIn('customer_po_ref (PO reference; Up to 20 characters)',
                      self.new.provision_error)
        self.env['m365.ingram.vmf.attribute'].create({
            'account_id': self.account.id, 'level': 'line', 'name': 'customer_po_ref',
            'source': 'fixed', 'value': 'PO-77'})
        self._check(fake=fake)
        self.assertEqual(self.new.provision_state, 'ready', self.new.provision_error)
        self._create(fake)
        values = attributes(fake.bodies('POST', ORDERS)[0])
        self.assertEqual((values['agreement_date'], values['customer_po_ref']),
                         ('2026/11/10', 'PO-77'))

    def test_tax_id_only_when_required(self):
        """No Tax ID needed when Ingram Micro does not ask for customer_tax_id (US plans,
        sandbox Dec 2026): Check was refusing such a tenant."""
        info = copy.deepcopy(REQUIRED_INFO)
        new_fields = info[0]['vriAdditionalAttributes'][0]['additionalAttributes'][1][
            'choices'][0]['choices']
        new_fields[:] = [a for a in new_fields if a['attributeName'] != 'customer_tax_id']
        fake = self._fake()
        fake.routes[('POST', VRI)] = info
        self.new.organization_registration_number = False
        self._check(fake=fake)
        self.assertEqual((self.new.provision_state, self.new.provision_error), ('ready', False))
        self._create(fake)
        self.assertNotIn('customer_tax_id', attributes(fake.bodies('POST', ORDERS)[0]))

    def test_mpn_must_be_a_number(self):
        """The Microsoft Partner ID is a number: a part number (UAT: CFQ7TTC0LH18:0001) is
        refused on the account, and one saved before is reported by Check."""
        with self.assertRaises(ValidationError):
            self.account.mpn_id = 'CFQ7TTC0LH18:0001'
        self.account.mpn_id = ' 6975458 '
        self.env.flush_all()
        self.env.cr.execute("UPDATE m365_ingram_account SET mpn_id = %s WHERE id = %s",
                            ['CFQ7TTC0LH18:0001', self.account.id])
        self.account.invalidate_recordset(['mpn_id'])
        fake = self._fake()
        self._check(fake=fake)
        self.assertEqual(self.new.provision_state, 'draft')
        self.assertIn('a Microsoft Partner ID is a number', self.new.provision_error)
        self.assertFalse(fake.bodies('POST', ORDERS))

    def test_phone_for_microsoft(self):
        """effective_phonenumber: the national number, digits only (Microsoft refused
        "+1 425 555 0100" as an invalid format and accepted "4255550100")."""
        india, us, italy = (self.env.ref('base.%s' % c) for c in ('in', 'us', 'it'))
        for country, phone, expected in (
                (india, '+91 80 5555 0100', '8055550100'),
                (india, '0091-80-5555-0100', '8055550100'),
                (india, '080 5555 0100', '8055550100'),
                (india, '98450 12345', '9845012345'),
                (us, '+1 425 555 0100', '4255550100'),
                (us, '1 (425) 555-0100', '4255550100'),
                (us, '425.555.0100', '4255550100'),
                (italy, '+39 06 1234 5678', '0612345678'),
                (india, False, '')):
            self.new.write({'country_id': country.id, 'contact_phone': phone})
            self.assertEqual(self.new._ingram_phone(), expected, phone)

    def test_check_end_user_id_length(self):
        """An End User ID longer than Ingram Micro accepts (saved before the limit) is
        reported by Check, before any order."""
        customer = self.env['customer.customer'].create({'name': 'Fabrikam Group'})
        self.env.cr.execute("UPDATE customer_customer SET ingram_end_user_id = %s "
                            "WHERE id = %s", ['00123456789', customer.id])
        customer.invalidate_recordset(['ingram_end_user_id'])
        self.new.tenant_customer_id = customer
        self._check()
        self.assertEqual(self.new.provision_state, 'draft')
        self.assertIn('Ingram Micro accepts 10 at most', self.new.provision_error)
        self.assertFalse(self.new.ingram_order_ids)

    def test_without_required_info(self):
        self._check()
        fake = self._fake()
        fake.routes[('POST', VRI)] = M365IngramError('HTTP 404: not found', 404)
        self._create(fake)
        order = self.new.ingram_creation_order_id
        self.assertEqual(order.state, 'sent')
        group = fake.bodies('POST', ORDERS)[0]['lines'][0]['vriAdditionalAttributes'][0]
        self.assertEqual(group['vendorName'], 'Microsoft')
        self.assertNotIn('productId', group)
        expected = {k: v for k, v in EXPECTED_ATTRIBUTES.items()
                    if k not in ('tier1_mpn', 'indirect_reseller_domain')}
        expected['MCA_Agreement_Acceptance'] = 'yes'  # no choices to follow
        self.assertEqual({a['attributeName']: a['attributeValue']
                          for a in group['additionalAttributes']}, expected)
        self.assertIn('gave no vendor required info', ' '.join(order.message_ids.mapped('body')))

    def test_refused_then_cancelled(self):
        self._check()
        fake = self._fake()
        fake.routes[('POST', ORDERS)] = M365IngramError('HTTP 400: Invalid domain', 400)
        self._create(fake)
        order = self.new.ingram_creation_order_id
        self.assertEqual((order.state, order.send_attempted), ('failed', False))
        self.assertEqual(self.new.provision_state, 'failed')
        self.assertIn('Invalid domain', self.new.provision_error)

        order.with_user(self.admin).action_cancel()
        self.assertEqual(self.new.provision_state, 'failed')
        self.assertIn('was cancelled', self.new.provision_error)
        self.assertFalse(self.new.ingram_creation_order_id)
        # Retry: a new order of the Subscriptions to Buy
        self._create()
        second = self.new.ingram_creation_order_id
        self.assertNotEqual(second, order)
        self.assertEqual((second.state, self.new.provision_state), ('sent', 'queued'))

    def _refused_order(self):
        """Check, then the order creating the tenant refused by Ingram Micro (HTTP 400)."""
        self._check()
        fake = self._fake()
        fake.routes[('POST', ORDERS)] = M365IngramError('HTTP 400: endUserInfo', 400)
        self._create(fake)
        order = self.new.ingram_creation_order_id
        self.assertEqual((order.state, order.send_attempted), ('failed', False))
        return order

    def test_portal_channel_cancels_creation_order(self):
        """Moved to the Ingram Micro portal channel, the tenant's creation order refused by
        Ingram Micro is cancelled; one Ingram Micro may have received is not."""
        order = self._refused_order()
        self.assertEqual(self.new.ingram_active_order_count, 1)
        self.new.with_user(self.admin).creation_channel = 'ingram_portal'
        self.assertEqual(order.state, 'cancelled')
        self.assertIn('is created in the Ingram Micro portal, not by this order',
                      ' '.join(order.message_ids.mapped('body')))
        self.assertIn('%s cancelled' % order.name,
                      ' '.join(self.new.message_ids.mapped('body')))
        # Checked again, not set to Failed by the cancelled order
        self.assertEqual(self.new.provision_state, 'draft')
        self.assertFalse(self.new.ingram_creation_order_id)
        self.assertEqual((self.new.ingram_order_count, self.new.ingram_active_order_count),
                         (1, 0))
        # No order creates a tenant of the portal channel
        order.with_user(self.admin).action_reset_draft()
        with self.assertRaisesRegex(UserError, 'not by an order'):
            order.with_user(self.admin).action_submit()

        # Ingram Micro may have received it (sending cut): kept, the portal refused
        order.write({'state': 'failed', 'send_attempted': True})
        with patch(LOOKUP, return_value=False), patch(IM_PATH, side_effect=FakeIngram()):
            self.new.with_user(self.admin).action_check()
        self.assertEqual(self.new.provision_state, 'ready')
        with self.assertRaisesRegex(UserError, 'may have received order %s' % order.name):
            self.new.with_user(self.admin).action_create_in_portal()
        self.new.with_user(self.admin).creation_channel = 'ingram'
        with self.assertRaisesRegex(UserError, 'may have received order %s' % order.name):
            self.new.with_user(self.admin).creation_channel = 'ingram_portal'
        self.assertEqual(order.state, 'failed')

    def test_order_left_by_the_api_channel(self):
        """As vijaytest on UAT: moved to the portal channel before 19.0.1.11.1 and created
        in the portal while its refused creation order stayed Failed. The order does not
        change the tenant, cannot be sent and does not stop the Subscriptions to Buy."""
        order = self._refused_order()
        self.env.flush_all()
        self.env.cr.execute("UPDATE m365_tenant SET creation_channel = 'ingram_portal' "
                            "WHERE id = %s", [self.new.id])
        self.env.invalidate_all()
        self.new.tenant_customer_id = self.env['customer.customer'].create(
            {'name': 'Fabrikam Group'})
        tenant = self.new.with_user(self.admin)
        tenant._portal_created(end_user_id='0012345678')
        self.assertEqual((self.new.provision_state, order.state), ('queued', 'failed'))
        with self.assertRaisesRegex(UserError, 'not by an order'):
            order.with_user(self.admin).action_retry()
        order.with_user(self.admin).action_cancel()
        self.assertEqual(self.new.provision_state, 'queued')  # not Failed by the order
        with patch(LOOKUP, return_value=GUID_NEW):
            self.env['m365.tenant']._cron_provision_tenants()
        self.assertEqual(self.new.provision_state, 'done')
        bodies = ' '.join(self.new.message_ids.mapped('body'))
        self.assertIn('Tenant created in Microsoft 365 in the Ingram Micro portal', bodies)
        self.assertNotIn('(order %s)' % order.name, bodies)
        # Then the Subscriptions to Buy: a new order, not the cancelled one
        self.assertEqual(self.new.ingram_active_order_count, 0)
        action = tenant.action_order_requested_subscriptions()
        new_order = self.env['m365.ingram.order'].browse(action['res_id'])
        self.assertNotEqual(new_order, order)
        self.assertEqual((new_order.state, new_order.create_tenant), ('submitted', False))

    def test_create_in_portal_cancels_creation_order(self):
        """Create in Ingram Micro Portal cancels a creation order left by the API channel."""
        order = self._refused_order()
        self.env.flush_all()
        self.env.cr.execute("UPDATE m365_tenant SET creation_channel = 'ingram_portal' "
                            "WHERE id = %s", [self.new.id])
        self.env.invalidate_all()
        action = self.new.with_user(self.admin).action_create_in_portal()
        self.assertEqual(action['res_model'], 'm365.tenant.portal.creation')
        self.assertEqual((order.state, self.new.provision_state), ('cancelled', 'failed'))

    def test_order_checks(self):
        Order = self.env['m365.ingram.order'].with_user(self.admin)
        line = [(0, 0, {'plan_id': self.plan.id, 'quantity': 1})]
        # Not a creation order: the tenant must exist
        with self.assertRaisesRegex(UserError, 'Create the tenant in Microsoft 365 first'):
            Order.create({'tenant_id': self.new.id, 'line_ids': line}).action_submit()
        first = Order.create({'tenant_id': self.new.id, 'line_ids': line,
                              'create_tenant': True})
        with self.assertRaisesRegex(UserError, 'Check tenant Fabrikam first'):
            first.action_submit()
        self._check()
        first.action_submit()
        self.assertEqual(self.new.provision_state, 'queued')
        with self.assertRaisesRegex(UserError, 'already creates tenant'):
            Order.create({'tenant_id': self.new.id, 'line_ids': line,
                          'create_tenant': True}).action_submit()
        with self.assertRaisesRegex(UserError, 'Only a new tenant'):
            Order.create({'tenant_id': self.tenant.id, 'line_ids': line,
                          'create_tenant': True}).action_submit()

    def test_same_tenant_id_in_odoo(self):
        self._check()
        self._create()
        with patch(LOOKUP, return_value='tid-contoso'):
            self.env['m365.tenant']._cron_provision_tenants()
        self.assertEqual(self.new.provision_state, 'failed')
        self.assertIn('already in Odoo as Contoso', self.new.provision_error)

    # ------------------------------------------------------------------
    # Provisioning
    # ------------------------------------------------------------------
    def test_provisioning_step(self):
        tenant = self.new.with_user(self.admin)
        with patch(LOOKUP, return_value=False), patch(IM_PATH, side_effect=self._fake()):
            status, message, _action = tenant._prov_handle('prov_tenant', interactive=True)
        order = self.new.ingram_creation_order_id
        self.assertEqual((status, order.state, self.new.provision_state),
                         ('action', 'submitted', 'queued'))
        self.assertIn('Approval of the order %s' % order.name, message)
        self.assertEqual(self.new.prov_tenant, 'action')

        self.new.prov_approve_orders = True
        self.assertEqual(self.new.prov_tenant, 'pending')
        fake = self._fake()
        with patch(LOOKUP, return_value=False), patch(IM_PATH, side_effect=fake):
            status, message, _action = tenant._prov_handle('prov_tenant')
        self.assertEqual((status, order.state), ('waiting', 'sent'))
        self.assertIn('Ingram Micro to create the tenant', message)
        with patch(LOOKUP, return_value=GUID_NEW):
            status, _message, _action = tenant._prov_handle('prov_tenant')
        self.assertEqual((status, self.new.prov_tenant), ('progress', 'done'))
        # The order is the subscription order of the provisioning as well
        self.assertEqual(self.new._purchase_orders(), order)
        self.assertEqual(self.new.prov_relationship, 'done')

    def test_provisioning_refused(self):
        self.new.prov_approve_orders = True
        fake = self._fake()
        fake.routes[('POST', ORDERS)] = M365IngramError('HTTP 400: Invalid domain', 400)
        tenant = self.new.with_user(self.admin)
        with patch(LOOKUP, return_value=False), patch(IM_PATH, side_effect=fake):
            status, message, _action = tenant._prov_handle('prov_tenant')
            self.assertEqual(status, 'action')
            self.assertIn('Invalid domain', message)
            # Refused: the automatic run does not send it again
            status, message, _action = tenant._prov_handle('prov_tenant')
        self.assertEqual(status, 'action')
        self.assertIn('Ingram Micro refused the order', message)
        self.assertEqual(len(fake.bodies('POST', ORDERS)), 1)


@tagged('post_install', '-at_install')
class TestM365IngramPortalCreation(IngramCommon):
    """New tenant created alone in the Ingram Micro portal, then its Subscriptions to Buy
    ordered for the existing tenant (19.0.1.11.0)."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.customer = cls.env['customer.customer'].create({
            'name': 'Fabrikam Group', 'vat': '29AAAFG0000A1Z1'})
        cls.new = cls.env['m365.tenant'].create({
            'name': 'Fabrikam', 'tenant_type': 'new', 'creation_channel': 'ingram_portal',
            'domain': 'fabrikam', 'tenant_customer_id': cls.customer.id,
            'contact_first_name': 'Alex', 'contact_last_name': 'Wilber',
            'contact_email': 'alex@fabrikam.com', 'contact_phone': '+91 80 5555 0100',
            'address_line1': '2 Residency Road', 'city': 'Bengaluru', 'address_state': 'KA',
            'postal_code': '560025', 'country_id': cls.env.ref('base.in').id,
            'mca_accepted': True, 'mca_first_name': 'Alex', 'mca_last_name': 'Wilber',
            'mca_email': 'alex@fabrikam.com', 'mca_date': fields.Date.to_date('2026-11-10'),
        })

    def _check(self, used=False):
        """Check; :return: the mock of the Ingram Micro API (never called)."""
        with patch(LOOKUP, return_value=used), \
                patch(IM_PATH, side_effect=FakeIngram()) as call:
            self.new.with_user(self.admin).action_check()
        return call

    def _wizard(self):
        action = self.new.with_user(self.admin).action_create()
        self.assertEqual(action['res_model'], 'm365.tenant.portal.creation')
        return self.env['m365.tenant.portal.creation'].with_user(self.admin).browse(
            action['res_id'])

    def test_default_channel(self):
        """Without the system parameter, new tenants are created in the Ingram Micro
        portal."""
        self.env['ir.config_parameter'].set_param('m365.tenant_creation_channel', False)
        tenant = self.env['m365.tenant'].create({'name': 'Northwind', 'tenant_type': 'new',
                                                 'domain': 'northwind'})
        self.assertEqual(tenant.creation_channel, 'ingram_portal')

    def test_check_without_subscriptions(self):
        """Check needs no Subscriptions to Buy and calls no Ingram Micro API; the Tax ID is
        required where Microsoft requires it (India); Subscriptions to Buy entered must be
        in the catalog."""
        call = self._check()
        self.assertEqual((self.new.provision_state, self.new.provision_error), ('ready', False))
        self.assertFalse(call.called)
        self.assertEqual(self.new.prov_tenant, 'action')  # a person creates it in the portal
        self.customer.vat = False
        self._check()
        self.assertEqual(self.new.provision_state, 'draft')
        self.assertIn('Customer Tax ID is required for India', self.new.provision_error)
        self.customer.vat = '29AAAFG0000A1Z1'
        self.new.requested_subscriptions = 'Unknown Plan = 2'
        self._check()
        self.assertIn('Plan "Unknown Plan" not found', self.new.provision_error)
        self.new.requested_subscriptions = 'Microsoft 365 E3 (NCE COM MTH) = 5'
        self._check(used=GUID_NEW)
        self.assertIn('already used in Microsoft 365', self.new.provision_error)

    def test_portal_creation_then_subscriptions(self):
        self.new.requested_subscriptions = 'Microsoft 365 E3 (NCE COM MTH) = 5'
        self._check()
        wizard = self._wizard()
        # What to enter in the portal, in the formats Microsoft accepts
        self.assertRecordValues(wizard, [{
            'company_name': 'Fabrikam Group', 'domain_prefix': 'fabrikam', 'culture': 'en-IN',
            'contact_phone': '8055550100', 'tax_id': '29AAAFG0000A1Z1', 'state': 'KA',
            'mca_date': '11-10-2026', 'country': 'India (IN)', 'created_domain': 'fabrikam',
            'end_user_id': False, 'confirmed': False,
        }])
        with self.assertRaisesRegex(UserError, 'tick Created in the Ingram Micro Portal'):
            wizard.action_confirm()
        # The End User ID the portal shows is required (UAT, Dec 2026: recorded as created
        # 36 seconds after Check, without being created)
        wizard.confirmed = True
        with self.assertRaisesRegex(UserError, 'Enter the Ingram Micro End User ID'):
            wizard.action_confirm()
        self.assertEqual(self.new.provision_state, 'ready')
        wizard.write({'confirmed': True, 'end_user_id': '00123456789'})
        with self.assertRaisesRegex(UserError, '10 characters at most'):
            wizard.action_confirm()
        # Created with another name; the portal shows the End User ID of the customer
        wizard.write({'created_domain': 'Fabrikam2', 'end_user_id': ' 0012345678 '})
        self.assertEqual(wizard.action_confirm(), {'type': 'ir.actions.act_window_close'})
        self.assertEqual((self.new.provision_state, self.new.domain),
                         ('queued', 'fabrikam2.onmicrosoft.com'))
        self.assertTrue(self.new.portal_created_date)
        self.assertEqual(self.customer.ingram_end_user_id, '0012345678')
        self.assertFalse(self.new.ingram_order_ids)  # no order to create it
        self.assertIn('Created in the Ingram Micro portal',
                      self._logs('provision_tenant', self.new)[0].message)

        # Not in Microsoft 365 yet, then found: Created, Ingram Micro its indirect provider
        with patch(LOOKUP, return_value=False):
            action = self.new.with_user(self.admin).action_check_ingram_creation()
        self.assertIn('does not exist in Microsoft 365 yet', action['params']['message'])
        with patch(LOOKUP, return_value=GUID_NEW) as lookup:
            self.env['m365.tenant']._cron_provision_tenants()
        self.assertEqual(lookup.call_args.args, ('fabrikam2.onmicrosoft.com',))
        self.assertRecordValues(self.new, [{'provision_state': 'done', 'tenant_id': GUID_NEW,
                                            'ingram_relationship': True}])
        self.assertIn('in the Ingram Micro portal', ' '.join(self.new.message_ids.mapped('body')))

        # Then the Subscriptions to Buy: an order for the existing tenant, approved
        action = self.new.with_user(self.admin).action_order_requested_subscriptions()
        order = self.env['m365.ingram.order'].browse(action['res_id'])
        self.assertEqual((order.state, order.create_tenant), ('submitted', False))
        info = copy.deepcopy(REQUIRED_INFO)  # existing tenant, as asked in India (Dec 2026)
        info[0]['vriAdditionalAttributes'][0]['additionalAttributes'][1]['choices'][1][
            'choices'] += [sub('partner_on_record_attestation_accepted', 'attestation_accepted'),
                           sub('special_qualifications', 'None,StateOwnedEntity')]
        fake = FakeIngram({('POST', VRI): info,
                           ('POST', ORDERS): {'confirmationNumber': 'C-2001'}})
        with patch(IM_PATH, side_effect=fake):
            order.with_user(self.admin).action_approve()
        self.assertEqual(order.state, 'sent', order.error_message)
        body = fake.bodies('POST', ORDERS)[0]
        self.assertEqual(body['endUserInfo']['endUserId'], '0012345678')
        values = attributes(body)
        self.assertEqual(
            {k: values[k] for k in ('tenant_preference', 'microsoft_domain', 'relationship_url',
                                    'partner_on_record_attestation_accepted',
                                    'special_qualifications')},
            {'tenant_preference': 'existing', 'microsoft_domain': 'fabrikam2',
             'relationship_url': 'no',
             'partner_on_record_attestation_accepted': 'attestation_accepted',
             'special_qualifications': 'None'})
        # Pressed again: the order, not a second one
        action = self.new.with_user(self.admin).action_order_requested_subscriptions()
        self.assertEqual(action['res_model'], 'm365.ingram.order')
        self.assertEqual(len(self.new.ingram_order_ids), 1)

    def test_back_to_ready_and_errors(self):
        self._check()
        with self.assertRaisesRegex(UserError, 'Create tenant Fabrikam first'):
            self.new.with_user(self.admin).action_order_requested_subscriptions()
        with self.assertRaisesRegex(UserError, 'is not valid'):
            self.new.with_user(self.admin)._portal_created('fab_rikam')
        self.new.tenant_customer_id = False
        with self.assertRaisesRegex(UserError, 'Link tenant Fabrikam to a tenant customer'):
            self.new.with_user(self.admin)._portal_created(end_user_id='0012345678')
        self.new.tenant_customer_id = self.customer
        self._check()
        with self.assertRaisesRegex(UserError, 'Enter the Ingram Micro End User ID'):
            self.new.with_user(self.admin)._portal_created()
        self.new.with_user(self.admin)._portal_created(end_user_id='0012345678')
        self.assertEqual(self.new.provision_state, 'queued')
        # Created again later: the End User ID already on the customer is enough
        self.new.with_user(self.admin).action_portal_back_to_ready()
        self.assertEqual((self.new.provision_state, self.new.portal_created_date),
                         ('ready', False))
        self.new.with_user(self.admin)._portal_created()
        self.assertEqual(self.new.provision_state, 'queued')
        self.assertEqual(len([body for body in self.new.message_ids.mapped('body')
                              if 'Ingram Micro End User ID: 0012345678' in body]), 2)

    def test_provisioning_step(self):
        """Next Step: Check, then a person creates the tenant in the portal (the wizard
        opens), then it is waited for in Microsoft 365."""
        self.new.requested_subscriptions = 'Microsoft 365 E3 (NCE COM MTH) = 5'
        tenant = self.new.with_user(self.admin)
        with patch(LOOKUP, return_value=False), patch(IM_PATH, side_effect=FakeIngram()):
            status, message, action = tenant._prov_run_tenant(interactive=True)
        self.assertEqual((status, action['res_model']), ('action', 'm365.tenant.portal.creation'))
        self.assertIn('in the Ingram Micro portal', message)
        self.assertEqual(tenant._prov_run_tenant(interactive=False)[0], 'action')
        tenant._portal_created(end_user_id='0012345678')
        with patch(LOOKUP, return_value=False):
            self.assertEqual(tenant._prov_run_tenant(interactive=False)[0], 'waiting')
        with patch(LOOKUP, return_value=GUID_NEW):
            self.assertEqual(tenant._prov_run_tenant(interactive=False)[0], 'progress')
        self.assertEqual(self.new.provision_state, 'done')
        self.assertFalse(self.new.ingram_order_ids)  # ordered by the Subscriptions step

    def test_auto_provisioning_waits_for_the_tenant(self):
        """The automatic run orders the Subscriptions to Buy once the tenant exists, not
        while it is created in the portal (refused: "Create the tenant in Microsoft 365
        first", which stopped the run); its to-dos follow the steps."""
        self.account.require_relationship = False  # the Subscriptions step needs only these
        self.new.requested_subscriptions = 'Microsoft 365 E3 (NCE COM MTH) = 5'
        self._check()
        self.new.sudo().write({'auto_provision': True, 'prov_user_id': self.admin.id})
        todo = 'Provisioning of Fabrikam: Tenant needs action'

        def run(found=False):
            with patch(LOOKUP, return_value=found), patch(IM_PATH, side_effect=FakeIngram()):
                self.new._auto_provision_run()
            self.assertTrue(self.new.auto_provision, self.new.prov_error)
            return self.new.activity_ids.mapped('summary')

        self.assertIn(todo, run())  # a person creates it in the portal
        self.assertFalse(self.new.ingram_order_ids)
        self.new.with_user(self.admin)._portal_created(end_user_id='0012345678')
        self.assertNotIn(todo, run())  # waiting for Microsoft 365: to-do removed
        self.assertFalse(self.new.ingram_order_ids)
        summaries = run(found=GUID_NEW)
        order = self.new.ingram_order_ids
        self.assertEqual((self.new.provision_state, order.state, order.create_tenant),
                         ('done', 'submitted', False))
        self.assertIn('Provisioning of Fabrikam: Subscriptions needs action', summaries)

    def test_wizard_links_a_customer(self):
        """A tenant without customer (e.g. added on the customer portal) gets the one chosen
        when it is recorded as created: its End User ID is saved there."""
        self.new.write({'tenant_customer_id': False,
                        'organization_registration_number': '29AAAFG0000A1Z1'})
        self._check()
        self.assertEqual(self.new.provision_state, 'ready', self.new.provision_error)
        wizard = self._wizard()
        self.assertFalse(wizard.has_customer or wizard.customer_id or wizard.end_user_id)
        wizard.write({'confirmed': True, 'end_user_id': '0012345678'})
        with self.assertRaisesRegex(UserError, 'Link tenant Fabrikam to a tenant customer'):
            wizard.action_confirm()
        wizard.customer_id = self.customer
        wizard.action_confirm()
        self.assertEqual((self.new.provision_state, self.new.tenant_customer_id),
                         ('queued', self.customer))
        self.assertEqual(self.customer.ingram_end_user_id, '0012345678')

    def test_channel_tracked(self):
        """A change of Create Through is kept in the history of the tenant (the default
        became the portal channel in 19.0.1.11.0 and nobody saw it)."""
        # Not tracked in the transaction creating the tenant: as if created before
        self.env.flush_all()
        self.env.cr.precommit.run()
        self.new.with_user(self.admin).creation_channel = 'ingram'
        self.env.flush_all()
        self.env.cr.precommit.run()  # tracking values are written before the commit
        self.env.invalidate_all()
        tracked = self.new.message_ids.tracking_value_ids.filtered(
            lambda v: v.field_id.name == 'creation_channel')
        self.assertEqual((tracked.old_value_char, tracked.new_value_char),
                         ('Ingram Micro Portal, then Subscriptions',
                          'Ingram Micro API, with the First Order'))

    def test_not_found_after_a_day(self):
        """Recorded as created in the portal, but not in Microsoft 365 24 hours later (UAT,
        Dec 2026: it stayed Creating, nobody told): the administrators get a to-do once,
        removed when the tenant is no longer Creating, and again for a new record."""
        self._check()
        tenant = self.new.with_user(self.admin)
        tenant._portal_created(end_user_id='0012345678')
        summary = 'Fabrikam not found in Microsoft 365'

        def hourly_check(hours_ago, found=False):
            self.new.portal_created_date = fields.Datetime.now() - timedelta(hours=hours_ago)
            with patch(LOOKUP, return_value=found):
                self.env['m365.tenant']._cron_provision_tenants()
            return self.new.activity_ids.filtered(lambda a: a.summary == summary)

        def told():
            return [body for body in self.new.message_ids.mapped('body')
                    if 'does not exist in Microsoft 365' in body]

        self.assertFalse(hourly_check(23))
        self.assertFalse(hourly_check(30, found=None))  # Microsoft 365 gave no answer
        todos = hourly_check(25)
        self.assertTrue(todos)
        self.assertIn('25 hours after Fabrikam was recorded as created in the Ingram Micro '
                      'portal', todos[0].note)
        self.assertIn('Back to Ready', todos[0].note)
        self.assertTrue(self._logs('provision_tenant', self.new).filtered(
            lambda log: log.status == 'failed' and 'does not exist' in log.message))
        self.assertEqual(hourly_check(26), todos)  # told once per record
        self.assertEqual(len(told()), 1)
        self.assertEqual(self.new.provision_state, 'queued')

        tenant.action_portal_back_to_ready()
        self.assertFalse(self.new.activity_ids.filtered(lambda a: a.summary == summary))
        tenant._portal_created()
        # Recorded again after the first to-do: told again a day later
        self.new.creation_alert_date = fields.Datetime.now() - timedelta(hours=48)
        self.assertTrue(hourly_check(25))
        self.assertEqual(len(told()), 2)
        # Found in Microsoft 365: Created, the to-do goes
        self.assertFalse(hourly_check(26, found=GUID_NEW))
        self.assertEqual(self.new.provision_state, 'done')
