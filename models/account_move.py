# -*- coding: utf-8 -*-
import logging

from odoo import models

from . import amber_api

_logger = logging.getLogger(__name__)

# Only customer-facing documents; account.move also stores vendor bills and
# journal entries in the same table.
_CUSTOMER_TYPES = ("out_invoice", "out_refund")
_TYPE_LABELS = {"out_invoice": "Invoice", "out_refund": "Credit Note"}


class AccountMove(models.Model):
    _name = "account.move"
    _inherit = ["account.move", "amber.indexable.mixin"]

    def _amber_doc_id(self):
        return f"invoice_{self.id}"

    def _amber_sub(self):
        return "invoices"

    def _amber_attachment_excluded(self, attachment):
        # Skip Odoo's own generated invoice PDF; index only user-uploaded files.
        official = self.invoice_pdf_report_id
        main = self.message_main_attachment_id
        excluded = bool(official) and attachment.id == official.id
        _logger.info(
            "%s: exclusion check att=%s name=%s mimetype=%s "
            "invoice_pdf_report_id=%s message_main_attachment_id=%s -> excluded=%s",
            amber_api.LOG_TAG, attachment.id, attachment.name, attachment.mimetype,
            official.id if official else None, main.id if main else None, excluded,
        )
        return excluded

    def _amber_document(self):
        self.ensure_one()
        if self.move_type not in _CUSTOMER_TYPES:
            return None

        label = _TYPE_LABELS.get(self.move_type, "Invoice")
        name = self.name or f"{label} #{self.id}"
        partner = self.partner_id.display_name or ""
        salesperson = self.invoice_user_id or self.user_id
        parts = [
            name,
            f"Type: {label}",
            f"Customer: {partner}" if partner else "",
            f"Salesperson: {salesperson.name}" if salesperson else "",
            f"State: {self.state}" if self.state else "",
            f"Payment: {self.payment_state}" if self.payment_state else "",
            f"Total: {self.amount_total}" if self.amount_total is not None else "",
            (self.narration or "").strip(),
        ]

        permissions = self._amber_user_permissions(salesperson)

        title = f"{name} - {partner}" if partner else name
        return {
            "datasource": self._amber_settings()["datasource"],
            "id": self._amber_doc_id(),
            "title": title[:2048],
            "body": {"mime_type": "text/plain", "text_content": "\n".join(p for p in parts if p)},
            "file_type": "content",
            "path": f"Invoices / {partner or 'Unassigned'} / {name}",
            "path_preview": f"{self._amber_base_url()}/web#id={self.id}&model=account.move&view_type=form",
            "author": (salesperson.email or salesperson.name) if salesperson else None,
            "last_modified": self.write_date.isoformat(),
            "data_source_sub": self._amber_sub(),
            "permissions": permissions,
        }
