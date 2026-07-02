# -*- coding: utf-8 -*-
"""Reusable mixin that indexes a model's records into Amber.

Concrete models inherit this alongside their base model and implement
``_amber_document`` / ``_amber_doc_id`` / ``_amber_sub``. The mixin overrides
``create``/``write``/``unlink`` and defers the actual HTTP push to a
post-commit callback, so a slow or unavailable Amber never blocks (or rolls
back) the user's save.
"""
import logging

from odoo import SUPERUSER_ID, api, models

from . import amber_api

_logger = logging.getLogger(__name__)

# (sub_key, display_name) pairs created on the datasource. Kept here so a single
# ensure_datasource call registers every sub this addon writes to.
_SUBS = [("invoices", "Invoices"), ("sales", "Sales Orders")]

# Attachment mimetypes we index as binary documents, and the decoded-size cap
# the indexing API enforces (100 MB).
MAX_ATTACHMENT_BYTES = 100 * 1024 * 1024

# Batch size for the manual "index everything" action. Records are processed in
# chunks (with the ORM cache flushed between them) so a large dataset doesn't
# pin every base64-encoded attachment in memory at once.
AMBER_BULK_BATCH_SIZE = 50


def _is_indexable_attachment(attachment):
    mimetype = (attachment.mimetype or "").lower()
    if not (mimetype == "application/pdf" or mimetype.startswith("image/")):
        return False
    if attachment.file_size and attachment.file_size > MAX_ATTACHMENT_BYTES:
        _logger.warning(
            "%s: skipping attachment %s (%s bytes exceeds %s cap)",
            amber_api.LOG_TAG, attachment.id, attachment.file_size, MAX_ATTACHMENT_BYTES,
        )
        return False
    return True


class AmberIndexableMixin(models.AbstractModel):
    _name = "amber.indexable.mixin"
    _description = "Amber Indexable Mixin"

    # --- to be implemented by concrete models ---

    def _amber_doc_id(self):
        """Stable, API-valid document id for this record (alphanumeric + -_.)."""
        raise NotImplementedError

    def _amber_sub(self):
        """data_source_sub slug for this record (e.g. 'invoices')."""
        raise NotImplementedError

    def _amber_document(self):
        """Return the DocumentDefinition dict, or None to skip this record."""
        raise NotImplementedError

    # --- shared helpers ---

    def _amber_settings(self):
        """Read connector config; return None (and skip) if not configured."""
        return amber_api.settings_from_params(self.env["ir.config_parameter"].sudo().get_param)

    def _amber_base_url(self):
        return (self.env["ir.config_parameter"].sudo().get_param("web.base.url") or "").rstrip("/")

    def _amber_users(self, document):
        """Users to register before referencing them in permissions."""
        perms = document.get("permissions") or {}
        return perms.get("allowed_users") or []

    def _amber_user_permissions(self, user):
        """Permissions granting a single responsible user, else anonymous.

        Skips Odoo's system user (OdooBot, ``SUPERUSER_ID``): its placeholder
        ``odoobot@example.com`` address is not a real recipient and must not
        gate document access. Records with no real salesperson default their
        responsible user to OdooBot, which is how that address leaked in.
        """
        if user and user.id != SUPERUSER_ID and user.email:
            return {
                "allow_anonymous_access": False,
                "allowed_users": [{"email": user.email, "name": user.name}],
            }
        return {"allow_anonymous_access": True}

    # --- attachments ---

    def _amber_record_attachments(self):
        return self.env["ir.attachment"].sudo().search(
            [("res_model", "=", self._name), ("res_id", "=", self.id)]
        )

    def _amber_attachment_excluded(self, attachment):
        """Hook: return True to skip an attachment (e.g. Odoo-generated PDFs).

        Default indexes everything indexable; concrete models override to drop
        system-generated files so only user uploads are sent.
        """
        return False

    def _amber_attachment_document(self, attachment, parent_doc):
        """Build a binary DocumentDefinition for one attachment, inheriting the
        parent's permissions/sub, or None to skip it."""
        if self._amber_attachment_excluded(attachment):
            return None
        if not _is_indexable_attachment(attachment):
            return None
        data = attachment.datas  # base64; empty for url-type attachments
        if not data:
            return None
        if isinstance(data, bytes):
            data = data.decode()
        name = attachment.name or f"Attachment {attachment.id}"
        doc_id = f"{self._amber_doc_id()}_att_{attachment.id}"
        if attachment.mimetype == "application/pdf":
            doc_id += ".pdf"
        return {
            "datasource": parent_doc["datasource"],
            "id": doc_id,
            "title": name[:2048],
            "body": {"mime_type": attachment.mimetype or "application/octet-stream", "binary_base64": data},
            "file_type": "file",
            "path": f"{(parent_doc.get('path') or '').rstrip(' /')} / {name}".strip(" /"),
            "path_preview": f"{self._amber_base_url()}/web/content/{attachment.id}?download=true",
            "author": parent_doc.get("author"),
            "last_modified": (attachment.write_date or attachment.create_date).isoformat(),
            "data_source_sub": parent_doc.get("data_source_sub"),
            "permissions": parent_doc.get("permissions"),
        }

    def _amber_attachment_documents(self, parent_doc):
        docs = []
        for attachment in self._amber_record_attachments():
            doc = self._amber_attachment_document(attachment, parent_doc)
            if doc:
                docs.append(doc)
        return docs

    def _amber_index_attachment(self, attachment):
        """Index a single attachment in real time (called from the ir.attachment hook).

        The document (and the exclusion check) is built inside the post-commit
        callback, not now: Odoo links its generated invoice PDF to
        ``invoice_pdf_report_id`` *after* creating the attachment, so evaluating
        the exclusion at create time would miss it and index the system PDF.
        Deferring the build lets the exclusion see the fully-populated record.
        """
        settings = self._amber_settings()
        if not settings:
            return
        record = self

        def _push():
            parent_doc = record._amber_document()
            if not parent_doc:
                return
            att_doc = record._amber_attachment_document(attachment, parent_doc)
            if not att_doc:
                _logger.info(
                    "%s: attachment %s skipped (mimetype=%s, type=%s, excluded or not indexable)",
                    amber_api.LOG_TAG, attachment.id, attachment.mimetype, attachment.type,
                )
                return
            amber_api.ensure_datasource(settings, _SUBS)
            try:
                amber_api.index_document(settings, att_doc, record._amber_users(att_doc))
            except Exception:
                _logger.exception("%s: attachment push failed for %s", amber_api.LOG_TAG, att_doc.get("id"))

        self.env.cr.postcommit.add(_push)

    def _amber_enqueue_index(self):
        settings = self._amber_settings()
        if not settings:
            return
        # Build payloads now (needs the ORM); push later (post-commit) so a slow
        # or down Amber never delays or rolls back the save.
        jobs = []
        for record in self:
            document = record._amber_document()
            if not document:
                continue
            jobs.append((document, record._amber_users(document)))
            for att_doc in record._amber_attachment_documents(document):
                jobs.append((att_doc, record._amber_users(att_doc)))
        if not jobs:
            return

        def _push():
            amber_api.ensure_datasource(settings, _SUBS)
            for document, users in jobs:
                try:
                    amber_api.index_document(settings, document, users)
                except Exception:
                    _logger.exception("%s: index push failed for %s", amber_api.LOG_TAG, document.get("id"))

        self.env.cr.postcommit.add(_push)

    def _amber_enqueue_delete(self, doc_ids):
        settings = self._amber_settings()
        if not settings or not doc_ids:
            return

        def _push():
            for doc_id in doc_ids:
                try:
                    amber_api.delete_document(settings, doc_id)
                except Exception:
                    _logger.exception("%s: delete push failed for %s", amber_api.LOG_TAG, doc_id)

        self.env.cr.postcommit.add(_push)

    # --- manual trigger (form button) ---

    def action_amber_index(self):
        """Push these records (+ their attachments) to Amber on demand."""
        self._amber_enqueue_index()
        return True

    @api.model
    def action_amber_index_all(self):
        """Push every record of this model (+ attachments) to Amber now.

        Manual, admin-triggered bulk reindex for backfilling or stress testing.
        Unlike the create/write hooks (which defer to post-commit to never block
        a save) this runs synchronously and in batches so a large dataset can be
        pushed in one click without holding every payload in memory at once.
        Returns the number of documents pushed.
        """
        settings = self._amber_settings()
        if not settings:
            _logger.warning("%s: bulk index requested but connector is not configured", amber_api.LOG_TAG)
            return 0
        records = self.search([])
        amber_api.ensure_datasource(settings, _SUBS)
        _logger.info("%s: bulk index starting for %s (%s records)", amber_api.LOG_TAG, self._name, len(records))
        pushed = 0
        for start in range(0, len(records), AMBER_BULK_BATCH_SIZE):
            batch = records[start:start + AMBER_BULK_BATCH_SIZE]
            for record in batch:
                document = record._amber_document()
                if not document:
                    continue
                jobs = [(document, record._amber_users(document))]
                jobs += [(att, record._amber_users(att)) for att in record._amber_attachment_documents(document)]
                for doc, users in jobs:
                    try:
                        amber_api.index_document(settings, doc, users)
                        pushed += 1
                    except Exception:
                        _logger.exception("%s: bulk index push failed for %s", amber_api.LOG_TAG, doc.get("id"))
            # Drop cached attachment binaries so memory stays flat across batches.
            self.env.invalidate_all()
        _logger.info("%s: bulk index complete for %s, %s documents pushed", amber_api.LOG_TAG, self._name, pushed)
        return pushed

    # --- ORM overrides ---

    @api.model_create_multi
    def create(self, vals_list):
        records = super().create(vals_list)
        records._amber_enqueue_index()
        return records

    def write(self, vals):
        res = super().write(vals)
        self._amber_enqueue_index()
        return res

    def unlink(self):
        # Capture document ids before the rows disappear.
        doc_ids = [rec._amber_doc_id() for rec in self if rec._amber_document() is not None]
        res = super().unlink()
        self._amber_enqueue_delete(doc_ids)
        return res
