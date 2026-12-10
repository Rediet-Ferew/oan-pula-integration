"""The Gen 2 route: Pula farmers into the OAN farmer registry.

New farmers go in as intake form submissions, and changes to registered farmers as change
requests, both through the registry's Staff API, so an approver decides every one of them.
Switched on with MAVUNO_IMPORT_WRITE_TARGET=gen2_intake; the Odoo route is not touched.
"""
