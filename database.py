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


def _env_bool(name: str, default: bool = False) -> bool:
    raw = _env_str(name)
    if not raw:
        return default
    val = raw.lower()
    if val in ("1", "true", "yes", "on", "si", "sí"):
        return True
    if val in ("0", "false", "no", "off"):
        return False
    return default


def get_db_connection(autocommit: bool = True):
    host = _env_str("DB_HOST", "localhost")
    port_raw = _env_int("DB_PORT", 3306)
    port = port_raw if 1 <= port_raw <= 65535 else 3306
    user = _env_str("DB_USER", "root")
    # Sin .strip() para respetar contraseñas con espacios al inicio o al final
    password = os.getenv("DB_PASSWORD") or ""
    database = _env_str("DB_NAME", "fincco_db")
    use_ssl = _env_bool("DB_SSL", False)
    ssl_ca = _env_str("DB_SSL_CA", "")
    ssl_verify_cert = _env_bool("DB_SSL_VERIFY_CERT", True)
    ssl_verify_identity = _env_bool("DB_SSL_VERIFY_IDENTITY", False)
    connect_timeout = max(1, _env_int("DB_CONNECT_TIMEOUT", 15))

    kwargs = {
        "host": host,
        "port": port,
        "user": user,
        "password": password,
        "database": database,
        "charset": "utf8mb4",
        "use_unicode": True,
        "autocommit": bool(autocommit),
        "connection_timeout": connect_timeout,
    }

    if use_ssl:
        if ssl_ca:
            if not os.path.isfile(ssl_ca):
                print(
                    f"[Error conexión MySQL]: DB_SSL_CA no existe o no es un archivo válido: {ssl_ca}",
                    flush=True,
                )
                return None
            kwargs["ssl_ca"] = ssl_ca
        kwargs["ssl_verify_cert"] = ssl_verify_cert
        if ssl_verify_cert and ssl_verify_identity:
            kwargs["ssl_verify_identity"] = True

    try:
        return mysql.connector.connect(**kwargs)
    except (Error, OSError, ValueError) as e:
        print(f"[Error conexión MySQL]: {e}", flush=True)
        return None


def get_conn():
    conn = get_db_connection(autocommit=False)
    if conn is None:
        raise RuntimeError(
            "No se pudo establecer conexión con la base de datos MySQL."
        )
    return conn