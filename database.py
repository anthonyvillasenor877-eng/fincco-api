import os
import mysql.connector
from mysql.connector import Error


def _env_str(name: str, default: str = "") -> str:
    raw = os.getenv(name)
    if raw is None:
        return default
    limpio = raw.strip()
    return limpio if limpio else default


def _env_int(name: str, default: int) -> int:
    raw = _env_str(name)
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def get_db_connection(autocommit: bool = True):
    host = _env_str("DB_HOST", "localhost")
    port_raw = _env_int("DB_PORT", 3306)
    port = port_raw if 1 <= port_raw <= 65535 else 3306
    user = _env_str("DB_USER", "root")
    password = (os.getenv("DB_PASSWORD") or "").strip()
    database = _env_str("DB_NAME", "fincco_db")
    use_ssl = _env_str("DB_SSL", "false").lower() in ("1", "true", "yes", "on", "si", "sí")
    ssl_ca = _env_str("DB_SSL_CA", "")
    connect_timeout = max(1, _env_int("DB_CONNECT_TIMEOUT", 15))

    try:
        kwargs = {
            "host": host,
            "port": port,
            "user": user,
            "password": password,
            "database": database,
            "charset": "utf8mb4",
            "use_unicode": True,
            "autocommit": autocommit,
            "connection_timeout": connect_timeout,
        }
        if use_ssl:
            kwargs["ssl_verify_cert"] = True
            if ssl_ca:
                kwargs["ssl_ca"] = ssl_ca
        return mysql.connector.connect(**kwargs)
    except Error as e:
        print(f"[Error conexión MySQL]: {e}")
        return None


def get_conn():
    conn = get_db_connection(autocommit=False)
    if conn is None:
        raise RuntimeError(
            "No se pudo establecer conexión con la base de datos MySQL."
        )
    return conn