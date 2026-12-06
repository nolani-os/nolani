# Odoo of a cell: login via Authentik, accounts created on first login.
#
#   docker compose exec -T -e ZELLE_DOMAIN -e ODOO_OIDC_SECRET -e ODOO_ADMIN_PASSWORD \
#     -e CLARAOS_PRODUCT_NAME odoo odoo shell -c /etc/odoo/odoo.conf -d odoo --no-http \
#     < provision_odoo.py
#
# Runs inside `odoo shell` (`env` is given). Idempotent. Prints no secrets.
#
# How accounts come about: a user clicks "Sign in with <product>" on Odoo's login
# page, Authentik confirms who they are, and auth_oauth creates the Odoo account from
# a template — that needs sign-up scope `b2c`. The template is an INTERNAL user (Odoo
# would otherwise create portal users, who see nothing of the backend). Password
# sign-up and reset stay closed: Caddy blocks /web/signup and /web/reset_password,
# and OIDC accounts have no password.
import os

DOM = os.environ["ZELLE_DOMAIN"]
PRODUCT = os.environ.get("CLARAOS_PRODUCT_NAME") or "NolaniOS"
SECRET = os.environ.get("ODOO_OIDC_SECRET")
ADMIN_PW = os.environ.get("ODOO_ADMIN_PASSWORD")
AUTH = f"https://auth.{DOM}/application/o"

ICP = env["ir.config_parameter"].sudo()  # noqa: F821 — given by odoo shell
Users = env["res.users"].sudo().with_context(active_test=False)  # noqa: F821

# 1. Public address — fixed, so a request with another Host cannot change links
ICP.set_param("web.base.url", f"https://odoo.{DOM}")
ICP.set_param("web.base.url.freeze", "True")

# 2. Administrator: password from .env, the cell's admin address
admin = env.ref("base.user_admin")  # noqa: F821
if ADMIN_PW:
    admin.sudo().write({"password": ADMIN_PW})
admin.sudo().partner_id.write({"email": f"admin@{DOM}"})
print("ODOO admin: Passwort gesetzt" if ADMIN_PW else "ODOO admin: ✗ kein ODOO_ADMIN_PASSWORD")

# 3. Template for accounts created on first login: internal user who may create
# contacts — "internal user" alone may not (Odoo's group "Contact Creation"); without it
# neither the user in Odoo nor Clara for them could add a customer. No admin rights.
GRUPPEN = [env.ref("base.group_user").id, env.ref("base.group_partner_manager").id]  # noqa: F821
# With CRM: "Sales / User: Own Documents Only" — own leads and opportunities, nobody
# else's; without it the pipeline (and Nolani's create_opportunity) is closed.
VERTRIEB = env.ref("sales_team.group_sale_salesman", raise_if_not_found=False)  # noqa: F821
if VERTRIEB:
    GRUPPEN.append(VERTRIEB.id)
# With OCA agreement_legal: "Agreement / User" — customer agreements from templates
# (the assistant's create_agreement); without it the Agreements menu stays closed.
VERTRAEGE = env.ref("agreement_legal.group_agreement_user", raise_if_not_found=False)  # noqa: F821
if VERTRAEGE:
    GRUPPEN.append(VERTRAEGE.id)
# With Inventory, Invoicing and Purchase: "Inventory / User", "Invoicing / Billing" and
# "Purchase / User" — the order process runs with the user's own rights from the quotation
# to the posted invoice (availability, delivery state, invoice) and reorders what is
# short. No accounting configuration, no admin rights.
WEITERE = [g for g in (env.ref(x, raise_if_not_found=False)  # noqa: F821
                       for x in ("stock.group_stock_user", "account.group_account_invoice",
                                 "purchase.group_purchase_user")) if g]
GRUPPEN.extend(g.id for g in WEITERE)
vorlage = Users.search([("login", "=", "vorlage-neue-konten")], limit=1)
if not vorlage:
    # Created active, archived afterwards: Odoo 18 refuses to create an archived user
    # (it would archive the contact first, which is still linked to an active user).
    vorlage = Users.create({
        "name": "Vorlage für neue Konten", "login": "vorlage-neue-konten",
        "groups_id": [(6, 0, GRUPPEN)],
    })
    vorlage.write({"active": False})
    print("ODOO Vorlage für neue Konten angelegt")
elif not set(GRUPPEN) <= set(vorlage.groups_id.ids):
    vorlage.write({"groups_id": [(4, g) for g in GRUPPEN]})
    print("ODOO Vorlage: Rechte ergänzt (Kontakte anlegen" + (", Vertrieb)" if VERTRIEB else ")"))
if VERTRIEB:
    # Accounts created from the template before CRM came: give them the same right.
    # Only accounts of the cell's login (oauth_uid) — never the admin or service users.
    alte = Users.search([("oauth_uid", "!=", False), ("share", "=", False),
                         ("groups_id", "not in", [VERTRIEB.id])])
    if alte:
        alte.write({"groups_id": [(4, VERTRIEB.id)]})
        print(f"ODOO Vertrieb für {len(alte)} bestehende Konten")
if VERTRAEGE:
    alte = Users.search([("oauth_uid", "!=", False), ("share", "=", False),
                         ("groups_id", "not in", [VERTRAEGE.id])])
    if alte:
        alte.write({"groups_id": [(4, VERTRAEGE.id)]})
        print(f"ODOO Verträge für {len(alte)} bestehende Konten")
for gruppe in WEITERE:
    alte = Users.search([("oauth_uid", "!=", False), ("share", "=", False),
                         ("groups_id", "not in", [gruppe.id])])
    if alte:
        alte.write({"groups_id": [(4, gruppe.id)]})
        print(f"ODOO {gruppe.full_name} für {len(alte)} bestehende Konten")
# No stored picture on the template: Odoo copies it into every new account, so all of
# them showed the template's initial ("V") instead of their own.
if vorlage.partner_id.image_1920:
    vorlage.partner_id.write({"image_1920": False})
ICP.set_param("base.template_portal_user_id", str(vorlage.id))
ICP.set_param("auth_signup.invitation_scope", "b2c")
ICP.set_param("auth_signup.reset_password", "False")

# 4. The cell's Authentik as the only login provider
Provider = env["auth.oauth.provider"].sudo().with_context(active_test=False)  # noqa: F821
werte = {
    "name": PRODUCT,
    "body": f"Mit {PRODUCT} anmelden",
    "flow": "id_token_code",
    "client_id": "odoo",
    "client_secret": SECRET,
    "enabled": bool(SECRET),
    "auth_endpoint": f"{AUTH}/authorize/",
    "token_endpoint": f"{AUTH}/token/",
    "jwks_uri": f"{AUTH}/odoo/jwks/",
    "validation_endpoint": f"{AUTH}/userinfo/",
    "end_session_endpoint": f"{AUTH}/odoo/end-session/",
    "scope": "openid email profile",
    "token_map": "sub:user_id email:email",
    "css_class": "fa fa-fw fa-sign-in text-primary",
}
eigener = Provider.search([("client_id", "=", "odoo")], limit=1)
if eigener:
    eigener.write(werte)
else:
    eigener = Provider.create(werte)
# The providers Odoo ships (odoo.com, Google, Facebook) and auth_oidc's samples stay off
andere = Provider.search([("id", "!=", eigener.id), ("enabled", "=", True)])
andere.write({"enabled": False})
print(f"ODOO Anmeldung über {AUTH}: {'an' if SECRET else '✗ kein ODOO_OIDC_SECRET'}"
      + (f" ({len(andere)} andere abgeschaltet)" if andere else ""))

env.cr.commit()  # noqa: F821
