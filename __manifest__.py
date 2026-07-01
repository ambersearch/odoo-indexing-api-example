# -*- coding: utf-8 -*-
{
    "name": "Amber Connector",
    "summary": "Index Odoo invoices and sales orders into Amber on create/write/delete.",
    "version": "17.0.1.0.0",
    "license": "LGPL-3",
    "author": "Amberoad",
    "category": "Productivity",
    "icon": "/amber_connector/static/description/icon.svg",
    "depends": ["account", "sale"],
    "external_dependencies": {"python": ["requests"]},
    "data": [
        "data/config_params.xml",
        "data/bulk_index_action.xml",
        "views/account_move_views.xml",
        "views/sale_order_views.xml",
    ],
    "installable": True,
    "application": False,
}
