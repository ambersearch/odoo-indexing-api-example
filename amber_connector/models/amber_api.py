# -*- coding: utf-8 -*-
"""Stateless HTTP client for Amber's public indexing API.

Functions here take a ``settings`` dict (url/token/datasource) and do plain
``requests`` calls. They hold no ORM state so they are safe to invoke from a
post-commit callback, where the cursor is already committed.
"""
import logging

import requests

_logger = logging.getLogger(__name__)

LOG_TAG = "AMBER_CONNECTOR"
TIMEOUT_SECONDS = 30
# Process-scoped guard so we only create the datasource once per worker.
_ENSURED_DATASOURCES = set()


def settings_from_params(get_param):
    """Build a settings dict from a config-parameter getter, or None if unconfigured.

    ``get_param`` is ``env['ir.config_parameter'].sudo().get_param``. Kept here
    (not in a model) so both the mixin and the ir.attachment hook share one
    source of truth without duplicating the key names.
    """
    url = (get_param("amber_connector.url") or "").rstrip("/")
    token = get_param("amber_connector.token") or ""
    datasource = get_param("amber_connector.datasource") or ""
    if not (url and token and datasource):
        return None
    return {
        "url": url,
        "token": token,
        "datasource": datasource,
        "display_name": get_param("amber_connector.display_name") or datasource,
    }


def _post(settings, path, json_body, ok_extra=()):
    """POST to ``{url}/api/indexing{path}``; return True on 2xx or an accepted code."""
    url = f"{settings['url']}/api/indexing{path}"
    try:
        resp = requests.post(
            url,
            json=json_body,
            headers={"Authorization": f"Bearer {settings['token']}"},
            timeout=TIMEOUT_SECONDS,
        )
    except requests.RequestException as exc:
        _logger.error("%s: POST %s unreachable: %s", LOG_TAG, path, exc)
        return False
    if resp.status_code < 300 or resp.status_code in ok_extra:
        return True
    _logger.error("%s: POST %s -> HTTP %s: %s", LOG_TAG, path, resp.status_code, resp.text[:500])
    return False


def _delete(settings, path):
    url = f"{settings['url']}/api/indexing{path}"
    try:
        resp = requests.delete(
            url,
            headers={"Authorization": f"Bearer {settings['token']}"},
            timeout=TIMEOUT_SECONDS,
        )
    except requests.RequestException as exc:
        _logger.error("%s: DELETE %s unreachable: %s", LOG_TAG, path, exc)
        return False
    # 404 is fine for deletes: the document was never indexed.
    if resp.status_code < 300 or resp.status_code == 404:
        return True
    _logger.error("%s: DELETE %s -> HTTP %s: %s", LOG_TAG, path, resp.status_code, resp.text[:500])
    return False


def ensure_datasource(settings, subs):
    """Idempotently create the datasource (+ its subs). Cached per worker."""
    name = settings["datasource"]
    if name in _ENSURED_DATASOURCES:
        return
    payload = {
        "name": name,
        "display_name": settings.get("display_name") or name,
        "subs": [{"key": key, "name": display} for key, display in subs],
    }
    # 409 == already exists, which is success for our purposes.
    if _post(settings, "/datasources", payload, ok_extra=(409,)):
        _ENSURED_DATASOURCES.add(name)


def ensure_user(settings, email, name):
    _post(
        settings,
        "/users",
        {"datasource": settings["datasource"], "user": {"email": email, "name": name or email}},
        ok_extra=(409,),
    )


def index_document(settings, document, users):
    for user in users:
        if user.get("email"):
            ensure_user(settings, user["email"], user.get("name"))
    _post(settings, "/documents", {"documents": document})


def delete_document(settings, document_id):
    _delete(settings, f"/documents/{settings['datasource']}/{document_id}")
