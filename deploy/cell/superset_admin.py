# a local Superset administrator for the cell — the account through which the
# cell issues the assistant's per-user access (services/zellen_zugaenge._superset: it sets a
# random password on the user's OIDC account via Superset's security API and signs in as
# that user). Runs inside the superset container, called by setup.sh:
#
#   docker compose exec -T -e SUPERSET_ADMIN_PASSWORD superset python - < superset_admin.py
#
# Idempotent: creates the account once, afterwards only re-sets the password from .env
# (so a rotated .env value takes effect). Prints no secrets.
import os

from superset.app import create_app

PW = os.environ.get("SUPERSET_ADMIN_PASSWORD", "")
NAME = "nolani-admin"
if not PW:
    raise SystemExit("SUPERSET_ADMIN FEHLER: SUPERSET_ADMIN_PASSWORD fehlt")

app = create_app()
with app.app_context():
    from superset import db, security_manager

    admin_rolle = security_manager.find_role("Admin")
    konto = security_manager.find_user(username=NAME)
    if konto is None:
        konto = security_manager.add_user(NAME, "Nolani", "Admin", f"{NAME}@localhost", admin_rolle, password=PW)
        if konto is None:
            raise SystemExit("SUPERSET_ADMIN FEHLER: Konto nicht angelegt")
        print("SUPERSET_ADMIN angelegt")
    else:
        security_manager.reset_password(konto.id, PW)
        if admin_rolle not in konto.roles:
            konto.roles.append(admin_rolle)
        konto.active = True
        db.session.commit()
        print("SUPERSET_ADMIN aktuell")
