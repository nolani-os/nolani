# Removes the Odoo account(s) of the throwaway test user — runs inside `odoo shell`
# (`env` is given), called by run_tests.sh after every run.
#
# Odoo creates the account on the test user's first login; its login is the email,
# which changes per run (testkonto.py, ZELLE_MAIL). So: every account that came
# through the cell's login with a test address. Odoo refuses to delete users that
# own records (messages, activities) — those are archived instead, which frees
# nothing that a later run needs (the next run brings a new address).
Users = env["res.users"].sudo().with_context(active_test=False)  # noqa: F821
konten = Users.search([("login", "=like", "zelle-test%@invalid.example"), ("oauth_uid", "!=", False)])
# orders of vorgang_test.py (the test account is their salesperson) — before the accounts;
# a confirmed one is cancelled first, which also frees the stock it reserved
if "sale.order" in env:  # noqa: F821
    auftraege = env["sale.order"].sudo().search([("user_id", "in", konten.ids)])  # noqa: F821
    auftraege.filtered(lambda a: a.state == "sale")._action_cancel()
    auftraege.unlink()
# …and purchase orders the test account created (drafts; a placed one is cancelled first)
if "purchase.order" in env:  # noqa: F821
    bestellungen = env["purchase.order"].sudo().search([("user_id", "in", konten.ids)])  # noqa: F821
    # Odoo deletes a purchase order only once it is cancelled — drafts included
    bestellungen.filtered(lambda b: b.state != "cancel").button_cancel()
    bestellungen.unlink()
# …and the tests' vendor bills, so that the seeded order's line is billable again:
# drafts of vorgang_test.py, and the bill vorgang_freigabe_test.py posted by approval —
# that one is set back to draft first; Odoo then still refuses to delete an entry that
# was posted once unless told so explicitly.
if "account.move" in env:  # noqa: F821
    belege = env["account.move"].sudo().search([("move_type", "=", "in_invoice"),  # noqa: F821
                                                ("ref", "=like", "Nolani-Test %")])
    belege.filtered(lambda r: r.state == "posted").button_draft()
    belege.with_context(force_delete=True).unlink()
weg = archiviert = 0
for u in konten:
    try:
        with env.cr.savepoint():  # noqa: F821
            u.unlink()
        weg += 1
    except Exception:
        u.write({"active": False})
        # …and its contact card: otherwise every run leaves one more "Zelle Test" in the
        # contact list (the showcase pictures showed three).
        u.partner_id.write({"active": False})
        archiviert += 1
# Deleting an account leaves its contact card behind (Odoo keeps the partner), so every
# run added one more "zelle-test+…@invalid.example" contact for all users of the cell to
# see. Remove the cards of test addresses that no account uses any more.
karten = env["res.partner"].sudo().with_context(active_test=False).search(  # noqa: F821
    [("email", "=like", "zelle-test%@invalid.example"), ("user_ids", "=", False)])
for karte in karten:
    try:
        with env.cr.savepoint():  # noqa: F821
            karte.unlink()
    except Exception:
        karte.write({"active": False})
# agreements and templates of odoo_clara_test.py (OCA agreement_legal, if installed)
if "agreement" in env:  # noqa: F821
    env["agreement"].sudo().with_context(active_test=False).search([("name", "=like", "Nolani-Test %")]).unlink()  # noqa: F821
# quotations, activities and the test product of odoo_clara_test.py (before the contacts)
if "sale.order" in env:  # noqa: F821
    env["sale.order"].sudo().search([("partner_id.name", "=like", "Nolani-Test %")]).unlink()  # noqa: F821
    env["product.template"].sudo().with_context(active_test=False).search(  # noqa: F821
        [("name", "=like", "Nolani-Test %")]).unlink()
env["mail.activity"].sudo().search([("summary", "=like", "Nolani-Test %")]).unlink()  # noqa: F821
# Opportunities Clara created during odoo_clara_test.py (before their contacts)
if "crm.lead" in env:  # noqa: F821
    chancen = env["crm.lead"].sudo().with_context(active_test=False).search(  # noqa: F821
        [("name", "=like", "Nolani-Test %")])
    chancen.unlink()
# Contacts Clara created during odoo_clara_test.py
Partner = env["res.partner"].sudo().with_context(active_test=False)  # noqa: F821
kontakte = Partner.search([("name", "=like", "Nolani-Test %")])
k_weg = len(kontakte)
try:
    with env.cr.savepoint():  # noqa: F821
        kontakte.unlink()
except Exception:
    kontakte.write({"active": False})
env.cr.commit()  # noqa: F821
print(f"ODOO_TEST_GELOESCHT {weg} (archiviert {archiviert}), Kontaktkarten {len(karten)}, Testkontakte {k_weg}")
