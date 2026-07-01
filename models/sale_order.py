# -*- coding: utf-8 -*-
from odoo import models


class SaleOrder(models.Model):
    _name = "sale.order"
    _inherit = ["sale.order", "amber.indexable.mixin"]

    def _amber_doc_id(self):
        return f"sale_{self.id}"

    def _amber_sub(self):
        return "sales"

    def _amber_document(self):
        self.ensure_one()
        name = self.name or f"Order #{self.id}"
        partner = self.partner_id.display_name or ""
        salesperson = self.user_id
        parts = [
            name,
            f"Customer: {partner}" if partner else "",
            f"State: {self.state}" if self.state else "",
            f"Total: {self.amount_total}" if self.amount_total is not None else "",
            (self.note or "").strip(),
        ]

        permissions = self._amber_user_permissions(salesperson)

        title = f"{name} - {partner}" if partner else name
        return {
            "datasource": self._amber_settings()["datasource"],
            "id": self._amber_doc_id(),
            "title": title[:2048],
            "body": {"mime_type": "text/plain", "text_content": "\n".join(p for p in parts if p)},
            "file_type": "content",
            "path": f"Sales / {partner or 'Unassigned'} / {name}",
            "path_preview": f"{self._amber_base_url()}/web#id={self.id}&model=sale.order&view_type=form",
            "author": (salesperson.email or salesperson.name) if salesperson else None,
            "last_modified": self.write_date.isoformat(),
            "data_source_sub": self._amber_sub(),
            "permissions": permissions,
        }
