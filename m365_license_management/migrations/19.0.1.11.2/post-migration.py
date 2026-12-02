# -*- coding: utf-8 -*-
"""19.0.1.11.2: tenants waiting for Microsoft 365 after being recorded as created in the
Ingram Micro portal get the date of that record (``portal_created_date``), so that the
administrators are told when they still do not exist 24 hours later. The date is the last
change of their creation status (to Creating) in their history, else their last change."""
import logging

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    cr.execute("""
        UPDATE m365_tenant t
           SET portal_created_date = COALESCE((
                   SELECT max(m.date)
                     FROM mail_message m
                     JOIN mail_tracking_value v ON v.mail_message_id = m.id
                     JOIN ir_model_fields f ON f.id = v.field_id
                    WHERE m.model = 'm365.tenant' AND m.res_id = t.id
                      AND f.model = 'm365.tenant' AND f.name = 'provision_state'),
                   t.write_date)
         WHERE t.tenant_type = 'new' AND t.creation_channel = 'ingram_portal'
           AND t.provision_state = 'queued' AND t.portal_created_date IS NULL
    """)
    _logger.info("Microsoft 365 19.0.1.11.2: creation date in the Ingram Micro portal set "
                 "on %s tenant(s) waiting for Microsoft 365", cr.rowcount)
