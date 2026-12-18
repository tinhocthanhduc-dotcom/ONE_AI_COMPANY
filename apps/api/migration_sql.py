"""SQL helpers shared by migrations (review #376 Info: one place, table names checked before they reach SQL)."""
import re

from sqlalchemy import text

TABLE_NAME = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")


def text_array(names):
    """ARRAY['a', 'b']::text[] of plain lower-case identifiers; anything else is refused, never quoted around."""
    names = sorted(set(names))
    for name in names:
        if not isinstance(name, str) or not TABLE_NAME.match(name):
            raise ValueError(f"not a table name: {name!r}")
    return "ARRAY[" + ", ".join(f"'{n}'" for n in names) + "]::text[]"


def reset_tables_function(names):
    """platform_reset_tables() (migration 102): the tables a platform reset empties."""
    return f"""CREATE OR REPLACE FUNCTION platform_reset_tables() RETURNS text[] LANGUAGE sql IMMUTABLE
      AS $$ SELECT {text_array(names)} $$;
    REVOKE ALL ON FUNCTION platform_reset_tables() FROM PUBLIC;"""


def change_reset_tables(op, add=(), drop=()):
    """Add or drop tables of platform_reset_tables(), keeping the rest as the database has them."""
    current = set(op.get_bind().scalar(text("SELECT platform_reset_tables()")))
    op.execute(reset_tables_function((current | set(add)) - set(drop)))
