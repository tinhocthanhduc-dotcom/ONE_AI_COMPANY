"""Read-only PostgreSQL source for the sync service (ONE-067, ADR-0003 D3).

For a customer whose own system keeps its data in PostgreSQL. The customer creates, in its database:
- a schema `one_export` with one view per entity ONE reads (products, customers, orders, order_lines,
  inventory, receivables), whose columns carry ONE's canonical field names (external_id, name, ...);
- a role that may only SELECT those views (no superuser, no write privilege anywhere).
ONE never takes SQL from the owner or a model: the only statement is SELECT * FROM one_export.<entity>,
with fixed identifiers, in a READ ONLY transaction with a statement timeout. Only canonical columns
are kept, so a view cannot smuggle extra fields (phone, e-mail, address) into ONE.

Where it may connect: the host:port must be on the operator's allowlist (ONE_PG_SOURCE_HOSTS of the
sync service, for example "thanhduc-db:5432"). An owner cannot point ONE at anything else, and an
allowlisted name is still refused when it is a ONE service name, a loopback or link-local address, or
resolves to the address of ONE's own database. The connection goes to the address that was checked
(hostaddr), so a DNS answer that changes in between cannot redirect it.

Proof of control: a working role and password of that database (sealed like every source secret).
"""
import ipaddress
import os
import re
import socket
from datetime import date, datetime
from decimal import Decimal

ENTITIES = ("products", "customers", "orders", "order_lines", "inventory", "receivables", "quotes")
SCHEMA = "one_export"
MAX_ROWS = 50_000
HOST = re.compile(r"^[a-z0-9](?:[a-z0-9._-]{0,251}[a-z0-9])?$")
DATABASE = re.compile(r"^[A-Za-z0-9_-]{1,63}$")
# role:password; the role is a plain identifier, the password any printable text without spaces.
CREDENTIALS = re.compile(r"^([a-z_][a-z0-9_]{0,62}):([\x21-\x7e]{8,200})$")
# Names of ONE's own services in compose: never a source, whatever the allowlist says.
RESERVED = frozenset({"localhost", "db", "api", "web", "worker", "sync", "migrate"})
CONNECT_TIMEOUT = 10
STATEMENT_TIMEOUT_MS = 30_000
MONEY_FIELDS = frozenset({"price", "cost", "total", "discount", "unit_price", "line_total", "amount", "paid"})


class PgSourceError(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def check_host(value):
    """Lower-case host name, or None."""
    if not isinstance(value, str):
        return None
    value = value.strip().lower().rstrip(".")
    return value if HOST.fullmatch(value) and ".." not in value else None


def check_port(value):
    return value if type(value) is int and 1 <= value <= 65535 else None


def check_database(value):
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value if DATABASE.fullmatch(value) else None


def allowlist(raw=None):
    """{(host, port)} the operator allows (ONE_PG_SOURCE_HOSTS="host:port,host:port"); bad entries are ignored."""
    raw = os.environ.get("ONE_PG_SOURCE_HOSTS", "") if raw is None else raw
    allowed = set()
    for entry in raw.split(","):
        host, sep, port = entry.strip().rpartition(":")
        host = check_host(host)
        if not sep or host is None or host in RESERVED or not port.isdigit():
            continue
        port = check_port(int(port))
        if port is not None:
            allowed.add((host, port))
    return allowed


def _addresses(host, port):
    try:
        answers = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError:
        return []
    return sorted({a[4][0] for a in answers})


def sync_database_url(raw=None):
    """SYNC_DATABASE_URL, with its host replaced by SYNC_DATABASE_HOST when set. When sync also joins a
    customer's Docker network (infra/pg-source.compose.yaml), the name "db" can answer for either
    database; the override gives ONE's database the unambiguous alias one-db."""
    from sqlalchemy.engine import make_url
    url = make_url(os.environ.get("SYNC_DATABASE_URL", "") if raw is None else raw)
    host = os.environ.get("SYNC_DATABASE_HOST", "").strip()
    return url.set(host=host) if host else url


def own_database_addresses():
    """Addresses of ONE's own database (from SYNC_DATABASE_URL); a source may never be one of them."""
    try:
        url = sync_database_url()
    except Exception:  # noqa: BLE001 - no usable URL: nothing extra to exclude
        return set()
    if not url.host:
        return set()
    return set(_addresses(url.host, url.port or 5432))


def _usable(address, own):
    ip = ipaddress.ip_address(address)
    if ip.version == 6 and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return not (ip.is_loopback or ip.is_link_local or ip.is_unspecified or ip.is_multicast
                or ip.is_reserved) and address not in own


def resolve_target(host, port, allowed=None, own=None):
    """The checked address to connect to, or PgSourceError."""
    host, port = check_host(host), check_port(port)
    if host is None or port is None:
        raise PgSourceError("bad_config")
    if host in RESERVED or (host, port) not in (allowlist() if allowed is None else allowed):
        raise PgSourceError("host_not_allowed")
    try:
        addresses = [str(ipaddress.ip_address(host))]  # an address the operator allowlisted as such
    except ValueError:
        addresses = _addresses(host, port)
    own = own_database_addresses() if own is None else own
    if not addresses:
        raise PgSourceError("provider_unavailable")
    if not all(_usable(a, own) for a in addresses):
        raise PgSourceError("host_not_allowed")
    return addresses[0]


def split_credentials(secret):
    match = CREDENTIALS.fullmatch(secret or "")
    if match is None:
        raise PgSourceError("secret_error")
    return match.group(1), match.group(2)


def local_networks(route_file="/proc/net/route"):
    """IPv4 networks this container is directly attached to (its Docker networks), from the kernel's
    routing table: routes without a gateway, except the default route."""
    networks = []
    try:
        with open(route_file) as fh:
            lines = fh.read().splitlines()[1:]
    except OSError:
        return networks
    for line in lines:
        parts = line.split()
        if len(parts) < 8 or parts[2] != "00000000" or parts[1] == "00000000":
            continue
        try:
            dest = ipaddress.IPv4Address(int(parts[1], 16).to_bytes(4, "little"))
            mask = ipaddress.IPv4Address(int(parts[7], 16).to_bytes(4, "little"))
            networks.append(ipaddress.IPv4Network(f"{dest}/{mask}", strict=False))
        except ValueError:
            continue
    return networks


def sslmode(address, networks=None):
    """ONE_PG_SOURCE_SSLMODE when the operator set it; otherwise TLS is required, except for a database on
    a network sync is directly attached to (a Docker network on the same server), where prefer is used."""
    configured = os.environ.get("ONE_PG_SOURCE_SSLMODE", "").strip()
    if configured in ("prefer", "require", "verify-ca", "verify-full"):
        return configured
    ip = ipaddress.ip_address(address)
    networks = local_networks() if networks is None else networks
    return "prefer" if ip.version == 4 and any(ip in n for n in networks) else "require"


def connect(host, address, port, database, role, password):
    """A libpq connection pinned to the checked address; sessions default to read only."""
    import psycopg
    return psycopg.connect(
        host=host, hostaddr=address, port=port, dbname=database, user=role, password=password,
        connect_timeout=CONNECT_TIMEOUT, application_name="one-sync",
        sslmode=sslmode(address),
        options=f"-c default_transaction_read_only=on -c statement_timeout={STATEMENT_TIMEOUT_MS} "
                "-c idle_in_transaction_session_timeout=60000",
        autocommit=False)


def _value(field, value):
    """Database values as sync.map_row expects them: whole-number money as int, other numbers as text."""
    if value is None or isinstance(value, (bool, int, str, datetime, date)):
        return value
    if isinstance(value, Decimal):
        if field in MONEY_FIELDS and value == value.to_integral_value():
            return int(value)
        return format(value, "f")
    return str(value)


def read(conn, entity, fields):
    """Rows of one_export.<entity>, canonical columns only."""
    from psycopg import sql
    conn.read_only = True
    with conn.cursor() as cur:
        # The role must not be able to change anything: refuse a superuser or any write grant.
        cur.execute("""SELECT rolsuper OR rolcreaterole OR rolcreatedb OR rolbypassrls OR rolreplication
          FROM pg_roles WHERE rolname = current_user""")
        if cur.fetchone()[0]:
            raise PgSourceError("role_too_powerful")
        cur.execute("""SELECT EXISTS (SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
          WHERE c.relkind IN ('r', 'p', 'v', 'm', 'f') AND n.nspname NOT IN ('pg_catalog', 'information_schema')
            AND n.nspname NOT LIKE 'pg_toast%'
            AND (pg_has_role(current_user, c.relowner, 'USAGE')
                 OR has_table_privilege(c.oid, 'INSERT, UPDATE, DELETE, TRUNCATE')))""")
        if cur.fetchone()[0]:
            raise PgSourceError("role_can_write")
        # Review #160 L1: no CREATE (or ownership) on a schema, no sequence it may advance or set,
        # and no membership in the predefined roles that reach files, programs or other sessions.
        cur.execute("""SELECT EXISTS (SELECT 1 FROM pg_namespace n
            WHERE n.nspname NOT IN ('pg_catalog', 'information_schema') AND n.nspname NOT LIKE 'pg_toast%'
              AND n.nspname NOT LIKE 'pg_temp%'
              AND (has_schema_privilege(n.oid, 'CREATE') OR pg_has_role(current_user, n.nspowner, 'USAGE')))
          OR EXISTS (SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE c.relkind = 'S' AND n.nspname NOT IN ('pg_catalog', 'information_schema')
              -- CASE: the planner may test the privilege before the relkind filter.
              AND CASE WHEN c.relkind = 'S' THEN has_sequence_privilege(c.oid, 'USAGE, UPDATE') ELSE false END)
          OR EXISTS (SELECT 1 FROM pg_roles r WHERE r.rolname IN ('pg_write_server_files', 'pg_execute_server_program',
              'pg_read_server_files', 'pg_signal_backend', 'pg_write_all_data', 'pg_checkpoint')
              AND pg_has_role(current_user, r.oid, 'MEMBER'))""")
        if cur.fetchone()[0]:
            raise PgSourceError("role_can_write")
        cur.execute(sql.SQL("SELECT * FROM {}.{} LIMIT %s").format(sql.Identifier(SCHEMA), sql.Identifier(entity)),
                    (MAX_ROWS + 1,))
        names = [d.name for d in cur.description]
        keep = [(i, n) for i, n in enumerate(names) if n in fields]
        rows = []
        for record in cur:
            if len(rows) >= MAX_ROWS:
                raise PgSourceError("too_many_rows")
            rows.append({n: _value(n, record[i]) for i, n in keep})
    conn.rollback()
    return rows


ERRORS = {"28P01": "provider_auth_failed", "28000": "provider_auth_failed", "3D000": "no_database",
          "42P01": "no_view", "3F000": "no_view", "42501": "no_access", "57014": "provider_timeout",
          "25006": "no_access"}
CONNECT_ERRORS = (("authentication failed", "provider_auth_failed"), ("no pg_hba.conf entry", "no_access"),
                  ('role "', "provider_auth_failed"), ("does not exist", "no_database"))


def make_connector(connect_factory=None, allowed=None, own=None):
    """Connector for sync.CONNECTORS; connect_factory/allowed/own are for tests."""
    def connector(source, secret):
        import data_sources
        import psycopg
        from sync import SourceData, SyncFailed
        if secret is None:
            raise SyncFailed("secret_error")
        entity, config = source.get("entity"), source.get("config") or {}
        if entity not in ENTITIES:
            raise SyncFailed("bad_config")
        required, optional = data_sources.FIELDS[entity]
        try:
            role, password = split_credentials(secret)
            host, port, database = check_host(config.get("host")), check_port(config.get("port")), check_database(config.get("database"))
            if database is None:
                raise PgSourceError("bad_config")
            address = resolve_target(host, port, allowed, own)
            with (connect_factory or connect)(host, address, port, database, role, password) as conn:
                rows = read(conn, entity, required | optional)
        except PgSourceError as exc:
            raise SyncFailed(exc.code) from None
        except psycopg.Error as exc:
            state = getattr(exc, "sqlstate", None)
            if state in ERRORS:
                raise SyncFailed(ERRORS[state]) from None
            if isinstance(exc, psycopg.OperationalError):
                # libpq reports connection-time failures without SQLSTATE: classify by its (English) text.
                message = str(exc).lower()
                for needle, code in CONNECT_ERRORS:
                    if needle in message:
                        raise SyncFailed(code) from None
                raise SyncFailed("provider_unavailable") from None
            raise SyncFailed("provider_error") from None
        return SourceData(verify_value=source["verify_code"], rows=rows)
    return connector
