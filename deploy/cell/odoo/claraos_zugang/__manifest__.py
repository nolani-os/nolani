# Part of the cell's Odoo image (deploy/cell/odoo/Dockerfile). LGPL-3, like Odoo Community.
{
    "name": "Assistant access for the cell",
    "summary": "Lets the cell's admin issue an API key for one ordinary user, for the assistant's tools",
    "version": "18.0.1.1.0",
    "license": "LGPL-3",
    "depends": ["base"],
    "data": ["security/gruppen.xml"],
    "installable": True,
    "application": False,
}
