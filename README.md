# Amber Connector

> **This is a sample integration.** It is not a production-grade connector — it
> exists only to demonstrate what an Amber integration inside Odoo can look like.

Amber Connector is an Odoo addon that pushes Odoo records into
[Amber](https://amberoad.ai) in real time via Amber's public indexing API
(`/api/indexing/*`), so they become searchable in Amber. It hooks into Odoo's
ORM to index **customer invoices** and **sales orders** (plus their
user-uploaded attachments) as they are created or edited, and also exposes a
manual "Send to Amber" button and a bulk backfill trigger.

## Installation

1. Place the `amber_connector` module folder in Odoo's addons path (the
   directory Odoo scans for addons).
2. Update the app list and install **Amber Connector** (it's a technical addon —
   remove the "Apps" filter to see it), or via CLI:
   ```bash
   docker compose run --rm odoo odoo -d <db> -i amber_connector --stop-after-init
   docker compose up -d odoo
   ```
3. Set `amber_connector.token` (and adjust `url`/`datasource`).

### Updating

- Python-only changes → restart the Odoo process.
- XML/manifest/field changes → upgrade:
  ```bash
  docker compose run --rm odoo odoo -d <db> -u amber_connector --stop-after-init
  docker compose up -d odoo
  ```

## Configuration

Set under **Settings → Technical → System Parameters** (the connector stays
inert until `url`, `token`, and `datasource` are all set):

| Key | Default | Purpose |
|---|---|---|
| `amber_connector.url` | `http://amberise:8000` | Amber base URL, reachable **from inside the Odoo container** |
| `amber_connector.token` | *(empty)* | Amber service-account token (`POST /api/dashboard/service_accounts`) |
| `amber_connector.datasource` | `odoo` | Target datasource slug |
| `amber_connector.display_name` | `Odoo` | Datasource display name |

## What it indexes

| Odoo model | Records | Amber document id | `data_source_sub` | `file_type` |
|---|---|---|---|---|
| `account.move` | Customer invoices/credit notes (`out_invoice`, `out_refund`) | `invoice_<id>` | `invoices` | `content` |
| `sale.order` | All sales orders | `sale_<id>` | `sales` | `content` |
| `ir.attachment` | User-uploaded PDFs/images on the above | `invoice_<id>_att_<attId>` / `sale_<id>_att_<attId>` | inherits parent | `file` |

- Invoices/orders are indexed as **text** (`content`) documents.
- Only attachments with mimetype `application/pdf` or `image/*` (≤ 100 MB) are indexed.
- Odoo's **own generated invoice PDF** (tracked by `account.move.invoice_pdf_report_id`)
  is explicitly skipped — only genuine user uploads are sent.

## How it works

The addon is event-driven. It hooks ORM `create`/`write`/`unlink` on the
indexed models and **defers the actual HTTP push to a post-commit callback**, so
a slow or unavailable Amber never blocks or rolls back a user's save (failures
are logged, not raised).

Triggers:
- **Invoice/order create or write** → pushes the record + its current attachments.
- **`ir.attachment` create/write/unlink** → indexes/removes a single attachment
  in real time (catches files added after the record was saved, e.g. via chatter).
- **"Send to Amber" button** (invoice & sales-order form header) → manual push of
  the record + attachments on demand.
- **"Push all to Amber"** (Settings → Technical) → bulk, synchronous backfill /
  stress-test trigger that indexes **every** customer invoice and sales order
  (plus attachments). Processed in batches of `AMBER_BULK_BATCH_SIZE` with the ORM
  cache flushed between batches to keep memory flat; reports the document count.

The datasource (and its `invoices`/`sales` subs) is created lazily on first push
(idempotent; an existing datasource returns `409`, treated as success) and cached
per worker process.

Permissions: the record's salesperson email becomes `allowed_users` (registered
on Amber first); if absent, the document is marked `allow_anonymous_access`.

## File layout

```
amber_connector/
├── __manifest__.py                     # deps: account, sale; python: requests
├── data/config_params.xml              # connector settings (ir.config_parameter)
├── data/bulk_index_action.xml          # "Push all to Amber" server action + menu
├── models/
│   ├── amber_api.py                    # stateless requests client for /api/indexing/*
│   ├── amber_mixin.py                  # amber.indexable.mixin: hooks + post-commit push
│   ├── account_move.py                 # invoice document builder + generated-PDF exclusion
│   ├── sale_order.py                   # sales-order document builder
│   └── ir_attachment.py                # real-time attachment sync
├── views/                              # "Send to Amber" buttons
│   ├── account_move_views.xml
│   └── sale_order_views.xml
└── static/description/icon.svg         # app icon
```

## Troubleshooting

All connector logs use the `AMBER_CONNECTOR` tag:
```bash
docker logs <odoo_container> 2>&1 | grep AMBER_CONNECTOR
```
- `unreachable` → `amber_connector.url` wrong / network issue.
- `HTTP 401/403` → bad/missing token.
- `HTTP 422` → payload/contract mismatch.
- `attachment … skipped` → filtered by mimetype/size or excluded (generated PDF).

Verify documents landed (Solr-side helper, datasource `odoo`):
```bash
python find_docs.py odoo
```

## Limitations / notes

- Real-time but **not queued**: post-commit runs inline in the worker. High write
  volume with a down Amber means lost/retried pushes with no retry queue.
- Deleting an invoice removes its own document; attachment documents are removed
  when the attachments themselves are unlinked (Odoo usually cascades these).
- Targets Odoo 17/18 (`invoice_pdf_report_id`, `project.task`-style m2m, etc.).
- Requires the backend indexing endpoints to be healthy (see the `_SafeRateLimiter`
  fix in `public_indexing.py` for FastAPI ≥ 0.13x).
