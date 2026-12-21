import os
import mysql.connector
from mysql.connector import Error


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def get_db_connection():
    host = os.getenv("DB_HOST", "localhost").strip()
    port = _env_int("DB_PORT", 3306)
    user = os.getenv("DB_USER", "root").strip()
    password = os.getenv("DB_PASSWORD", "").strip()
    database = os.getenv("DB_NAME", "fincco_db").strip()
    use_ssl = os.getenv("DB_SSL", "false").strip().lower() in ("1", "true", "yes")
    ssl_ca = os.getenv("DB_SSL_CA", "").strip()
    connect_timeout = _env_int("DB_CONNECT_TIMEOUT", 15)

    try:
        kwargs = {
            "host": host,
            "port": port,
            "user": user,
            "password": password,
            "database": database,
            "charset": "utf8mb4",
            "use_unicode": True,
            "autocommit": True,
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
    conn = get_db_connection()
    if conn is None:
        raise RuntimeError(
            "No se pudo establecer conexión con la base de datos MySQL."
        )
    return conn