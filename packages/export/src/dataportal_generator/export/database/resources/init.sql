CREATE TABLE IF NOT EXISTS termcode
(
    id      SERIAL PRIMARY KEY,
    system  TEXT NOT NULL,
    code    TEXT NOT NULL,
    version TEXT,
    unique nulls not DISTINCT (system, code, version),
    display TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ui_profile
(
    id         SERIAL PRIMARY KEY,
    name       TEXT UNIQUE NOT NULL,
    ui_profile JSON NOT NULL
);

CREATE TABLE IF NOT EXISTS context
(
    id      SERIAL PRIMARY KEY,
    system  TEXT NOT NULL,
    code    TEXT NOT NULL,
    version TEXT,
    UNIQUE NULLS NOT DISTINCT (system, code, version),
    display TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS contextualized_termcode
(
    context_termcode_hash TEXT PRIMARY KEY,
    context_id            INTEGER NOT NULL,
    termcode_id           INTEGER NOT NULL,
    ui_profile_id         INTEGER NOT NULL,
    CONSTRAINT CONTEXT_ID_FK FOREIGN KEY (context_id)
        REFERENCES CONTEXT (id) ON DELETE CASCADE,
    CONSTRAINT CONCEPT_ID_FK FOREIGN KEY (termcode_id)
        REFERENCES termcode (id) ON DELETE CASCADE,
    CONSTRAINT ui_profile_id_fk FOREIGN KEY (ui_profile_id)
        REFERENCES ui_profile (id),
    UNIQUE (context_id, termcode_id)
);

--CREATE TABLE IF NOT EXISTS criteria_set
--(
--    id  SERIAL PRIMARY KEY,
--    url TEXT UNIQUE NOT NULL
--);

CREATE INDEX idx_contextualized_termcode_termcode_fk ON contextualized_termcode (termcode_id);

COMMENT ON COLUMN contextualized_termcode.context_termcode_hash IS 'This value is hashed using UUID-V3 (MD5) from the concatenated string of (context.system, context.code, context.version, termcode.system, termcode.code, termcode.version), omitting null values for version and without any delimiters. The mandatory namespace UUID will be predefined and shared along all components. The conversion between chars and bytes for hashing is using UTF-8 encoding.';

-- Functions
CREATE OR REPLACE FUNCTION insert_termcode(
    p_system  TEXT,
    p_code    TEXT,
    p_version TEXT,
    p_display TEXT
) RETURNS INTEGER AS $$
DECLARE
    termcode_id INTEGER;
BEGIN
    -- Attempt to insert the new record
    INSERT INTO termcode (system, code, version, display)
    VALUES (p_system, p_code, p_version, p_display)
    RETURNING id INTO termcode_id;

    -- If insertion is successful, return the new termcode ID
    RETURN termcode_id;
EXCEPTION
    WHEN unique_violation THEN
        -- Handle the unique constraint violation
        -- Find the conflicting record's ID
        SELECT id INTO termcode_id
        FROM termcode
        WHERE system = p_system
          AND code = p_code
          AND (version IS NOT DISTINCT FROM p_version);

        -- Return the existing termcode ID
        RETURN termcode_id;
END;
$$ LANGUAGE plpgsql;

CREATE OR REPLACE FUNCTION insert_context(
    p_system  TEXT,
    p_code    TEXT,
    p_version TEXT,
    p_display TEXT
) RETURNS INTEGER AS $$
DECLARE
    context_id INTEGER;
BEGIN
    -- Attempt to insert the new record
    INSERT INTO context (system, code, version, display)
    VALUES (p_system, p_code, p_version, p_display)
    RETURNING id INTO context_id;

    -- If insertion is successful, return the new context ID
    RETURN context_id;
EXCEPTION
    WHEN unique_violation THEN
        -- Handle the unique constraint violation
        -- Find the conflicting record's ID
        SELECT id INTO context_id
        FROM context
        WHERE system = p_system
          AND code = p_code
          AND (version IS NOT DISTINCT FROM p_version);

        -- Return the existing termcode ID
        RETURN context_id;
END;
$$ LANGUAGE plpgsql;

CREATE OR REPLACE FUNCTION insert_uiprofile(
    p_name  TEXT,
    p_ui_profile    JSON
) RETURNS INTEGER AS $$
DECLARE
    uiprofile_id INTEGER;
BEGIN
    -- Attempt to insert the new record
    INSERT INTO ui_profile (name, ui_profile)
    VALUES (p_name, p_ui_profile)
    RETURNING id INTO uiprofile_id;

    -- If insertion is successful, return the new ui profile ID
    RETURN uiprofile_id;
EXCEPTION
    WHEN unique_violation THEN
        -- Handle the unique constraint violation
        -- Find the conflicting record's ID
        SELECT id INTO uiprofile_id
        FROM ui_profile
        WHERE name = p_name;

        -- Return the existing termcode ID
        RETURN uiprofile_id;
END;
$$ LANGUAGE plpgsql;