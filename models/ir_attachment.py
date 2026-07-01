# -*- coding: utf-8 -*-
"""Index attachments of indexable records in real time.

Attachments are often created without writing their parent record (e.g. the
invoice PDF is generated when the move is *sent*), so the parent's
create/write hook alone would miss them. This hooks ir.attachment directly and
delegates the actual document build to the parent record's mixin.
"""
import logging

from odoo import api, models

from . import amber_api

_logger = logging.getLogger(__name__)

# Models that carry the amber.indexable.mixin.
_PARENT_MODELS = ("account.move", "sale.order")


class IrAttachment(models.Model):
    _inherit = "ir.attachment"

    def _amber_parent(self):
        self.ensure_one()
        if self.res_model not in _PARENT_MODELS or not self.res_id:
            return None
        return self.env[self.res_model].browse(self.res_id).exists()

    def _amber_sync_index(self):
        for attachment in self:
            parent = attachment._amber_parent()
            if not parent:
                continue
            _logger.info(
                "%s: hook fired for attachment %s (res_model=%s res_id=%s mimetype=%s) -> indexing",
                amber_api.LOG_TAG, attachment.id, attachment.res_model, attachment.res_id, attachment.mimetype,
            )
            parent._amber_index_attachment(attachment)

    def _amber_enqueue_delete(self, doc_ids):
        if not doc_ids:
            return
        settings = amber_api.settings_from_params(
            self.env["ir.config_parameter"].sudo().get_param
        )
        if not settings:
            return

        def _push():
            for doc_id in doc_ids:
                try:
                    amber_api.delete_document(settings, doc_id)
                except Exception:
                    _logger.exception("%s: attachment delete failed for %s", amber_api.LOG_TAG, doc_id)

        self.env.cr.postcommit.add(_push)

    @api.model_create_multi
    def create(self, vals_list):
        records = super().create(vals_list)
        records._amber_sync_index()
        return records

    def write(self, vals):
        res = super().write(vals)
        self._amber_sync_index()
        return res

    def unlink(self):
        doc_ids = []
        for attachment in self:
            parent = attachment._amber_parent()
            if parent:
                doc_ids.append(f"{parent._amber_doc_id()}_att_{attachment.id}")
        res = super().unlink()
        self._amber_enqueue_delete(doc_ids)
        return res
