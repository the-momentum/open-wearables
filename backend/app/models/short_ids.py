from sqlalchemy import DDL, event

from app.database import BaseDbModel

USER_SHORT_ID_MAX = 2**31 - 1
SOURCE_SHORT_ID_MAX = 2**15 - 1

# Numbers count up from 0 to the maximum, then down from -1. The counter moves in the inserting
# transaction, so a rollback returns the number and no number is skipped. A given short_id is kept.
SHORT_ID_SQL = (
    """
CREATE OR REPLACE FUNCTION next_short_id(assigned bigint, max_value bigint) RETURNS bigint
LANGUAGE sql IMMUTABLE AS $$
    SELECT CASE WHEN assigned = max_value THEN -1 WHEN assigned < 0 THEN assigned - 1 ELSE assigned + 1 END
$$
""",
    f"""
CREATE OR REPLACE FUNCTION assign_user_short_id() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    assigned bigint;
BEGIN
    IF NEW.short_id IS NULL THEN
        INSERT INTO instance_settings (id) VALUES (1) ON CONFLICT (id) DO NOTHING;
        SELECT next_user_short_id INTO assigned FROM instance_settings WHERE id = 1 FOR NO KEY UPDATE;
        IF assigned < -{USER_SHORT_ID_MAX} - 1 THEN
            RAISE EXCEPTION 'user short ids are exhausted';
        END IF;
        UPDATE instance_settings SET next_user_short_id = next_short_id(assigned, {USER_SHORT_ID_MAX}) WHERE id = 1;
        NEW.short_id := assigned;
    END IF;
    RETURN NEW;
END
$$
""",
    f"""
CREATE OR REPLACE FUNCTION assign_data_source_short_id() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    assigned bigint;
BEGIN
    IF NEW.short_id IS NULL THEN
        SELECT next_source_short_id INTO assigned FROM "user" WHERE id = NEW.user_id FOR NO KEY UPDATE;
        IF assigned < -{SOURCE_SHORT_ID_MAX} - 1 THEN
            RAISE EXCEPTION USING MESSAGE = 'data source short ids are exhausted for user ' || NEW.user_id;
        END IF;
        UPDATE "user" SET next_source_short_id = next_short_id(assigned, {SOURCE_SHORT_ID_MAX}) WHERE id = NEW.user_id;
        NEW.short_id := assigned;
    END IF;
    RETURN NEW;
END
$$
""",
    """
CREATE OR REPLACE TRIGGER assign_short_id BEFORE INSERT ON "user"
FOR EACH ROW EXECUTE FUNCTION assign_user_short_id()
""",
    """
CREATE OR REPLACE TRIGGER assign_short_id BEFORE INSERT ON data_source
FOR EACH ROW EXECUTE FUNCTION assign_data_source_short_id()
""",
)

for _statement in SHORT_ID_SQL:
    event.listen(BaseDbModel.metadata, "after_create", DDL(_statement))
