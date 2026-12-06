-- 048: Business processes ("Vorgänge") — a case that runs over several steps and
-- waits for a human only where a decision is needed (services/vorgaenge.py).
--
--   claraos_vorgaenge          one case: what started it, the standing instruction,
--                              where it stands
--   claraos_vorgang_schritte   the process log: one row per step with time, actor
--                              (assistant | human | system) and outcome — the source
--                              for cycle time and the share of cases without a touch
--   claraos_ereignis_eingaenge event inlets: an address with a secret through which
--                              an outside system (web form, ERP, mail rule) starts or
--                              continues a case
--   claraos_prozess_grenzen    the user's limits ("confirm orders up to 500 on your
--                              own") — set by a human only, read by the runner
--
-- A proposal of a case is stored where all proposals live (claraos_routine_laeufe,
-- 044/045); the new columns tie it to its case and give it a deadline.
--
-- Row-level security like 044: permissive base policy plus the RESTRICTIVE owner
-- policy. The runner and the deadline watch read across users through the plain pool.
-- Idempotent.

CREATE TABLE IF NOT EXISTS claraos_vorgaenge (
    id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    username    TEXT NOT NULL,
    art         TEXT NOT NULL DEFAULT 'allgemein',
    titel       TEXT NOT NULL,
    auftrag     TEXT NOT NULL,
    module      TEXT[] NOT NULL DEFAULT '{}',
    status      TEXT NOT NULL DEFAULT 'neu'
                CHECK (status IN ('neu', 'laeuft', 'wartet', 'fertig', 'fehler', 'abgebrochen')),
    schluessel  TEXT NOT NULL,           -- idempotency key of the triggering event
    -- business references the case produced (order number …); a later event that
    -- names one of them continues this case
    referenzen  TEXT[] NOT NULL DEFAULT '{}',
    quelle      TEXT,
    eingang_id  UUID,
    ergebnis    TEXT,
    runden      INTEGER NOT NULL DEFAULT 0,
    erstellt    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    geaendert   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    beendet     TIMESTAMPTZ,
    UNIQUE (username, schluessel)
);
ALTER TABLE claraos_vorgaenge ADD COLUMN IF NOT EXISTS referenzen TEXT[] NOT NULL DEFAULT '{}';
-- what the case watches while it waits: [{"modul", "werkzeug", "argumente", "abdruck", "geprueft"}]
-- (a read tool whose answer is compared with its last fingerprint; a change wakes the case)
ALTER TABLE claraos_vorgaenge ADD COLUMN IF NOT EXISTS beobachten JSONB NOT NULL DEFAULT '[]'::jsonb;
CREATE INDEX IF NOT EXISTS idx_claraos_vorgaenge_user ON claraos_vorgaenge (username, erstellt DESC);

CREATE TABLE IF NOT EXISTS claraos_vorgang_schritte (
    id          BIGSERIAL PRIMARY KEY,
    vorgang_id  UUID NOT NULL REFERENCES claraos_vorgaenge(id) ON DELETE CASCADE,
    username    TEXT NOT NULL,
    zeit        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    akteur      TEXT NOT NULL CHECK (akteur IN ('assistent', 'mensch', 'system')),
    -- ereignis | lesen | entwurf | automatisch | vorschlag | freigabe | ablehnung
    -- | erinnerung | fehler | abschluss
    art         TEXT NOT NULL,
    modul       TEXT,
    werkzeug    TEXT,
    argumente   JSONB,
    ergebnis    TEXT,
    ok          BOOLEAN
);
CREATE INDEX IF NOT EXISTS idx_claraos_vorgang_schritte_vorgang ON claraos_vorgang_schritte (vorgang_id, id);

CREATE TABLE IF NOT EXISTS claraos_ereignis_eingaenge (
    id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    username    TEXT NOT NULL,
    name        TEXT NOT NULL,
    art         TEXT NOT NULL DEFAULT 'allgemein',
    auftrag     TEXT NOT NULL,
    module      TEXT[] NOT NULL DEFAULT '{}',
    geheimnis   TEXT NOT NULL,           -- SHA-256 of the secret, never the secret
    aktiv       BOOLEAN NOT NULL DEFAULT TRUE,
    erstellt    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    letzter_eingang TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_claraos_ereignis_eingaenge_user ON claraos_ereignis_eingaenge (username);

CREATE TABLE IF NOT EXISTS claraos_prozess_grenzen (
    username    TEXT NOT NULL,
    schluessel  TEXT NOT NULL,
    wert        NUMERIC NOT NULL CHECK (wert >= 0),
    geaendert   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (username, schluessel)
);

-- an inlet that reads a mail folder of its owner: every unread message becomes an event
ALTER TABLE claraos_ereignis_eingaenge ADD COLUMN IF NOT EXISTS postfach TEXT;
ALTER TABLE claraos_routine_laeufe ADD COLUMN IF NOT EXISTS vorgang_id UUID;
ALTER TABLE claraos_routine_laeufe ADD COLUMN IF NOT EXISTS frist TIMESTAMPTZ;
ALTER TABLE claraos_routine_laeufe ADD COLUMN IF NOT EXISTS erinnert TIMESTAMPTZ;
CREATE INDEX IF NOT EXISTS idx_claraos_routine_laeufe_vorgang
    ON claraos_routine_laeufe (vorgang_id) WHERE vorgang_id IS NOT NULL;

DO $$
DECLARE
    t TEXT;
    ausdruck CONSTANT TEXT := 'username = current_setting(''app.user'', true)';
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'claraos_app') THEN
        RAISE NOTICE '048: role claraos_app missing (041 not applied) — policies skipped';
        RETURN;
    END IF;
    FOREACH t IN ARRAY ARRAY['claraos_vorgaenge', 'claraos_vorgang_schritte',
                             'claraos_ereignis_eingaenge', 'claraos_prozess_grenzen']
    LOOP
        EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
        EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', t);
        EXECUTE format('DROP POLICY IF EXISTS basis ON %I', t);
        EXECUTE format('CREATE POLICY basis ON %I USING (true) WITH CHECK (true)', t);
        EXECUTE format('DROP POLICY IF EXISTS nutzer_eigen ON %I', t);
        EXECUTE format('CREATE POLICY nutzer_eigen ON %I AS RESTRICTIVE USING (%s) WITH CHECK (%s)',
                       t, ausdruck, ausdruck);
        EXECUTE format('GRANT SELECT, INSERT, UPDATE, DELETE ON %I TO claraos_app', t);
    END LOOP;
    GRANT USAGE, SELECT ON SEQUENCE claraos_vorgang_schritte_id_seq TO claraos_app;
END $$;
