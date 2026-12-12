import os
import mysql.connector
from mysql.connector import Error


def get_db_connection():
    host = os.getenv("DB_HOST", "localhost").strip()
    port = int(os.getenv("DB_PORT", "3306").strip())
    user = os.getenv("DB_USER", "root").strip()
    password = os.getenv("DB_PASSWORD", "").strip()
    database = os.getenv("DB_NAME", "fincco_db").strip()
    use_ssl = os.getenv("DB_SSL", "false").strip().lower() in ("1", "true", "yes")

    try:
        kwargs = {
            "host": host,
            "port": port,
            "user": user,
            "password": password,
            "database": database,
            "charset": "utf8mb4",
            "autocommit": True,
        }
        if use_ssl:
            kwargs["ssl_verify_cert"] = True
        return mysql.connector.connect(**kwargs)
    except Error as e:
        print(f"[Error conexión MySQL]: {e}")
        return None


def get_conn():
    conn = get_db_connection()
    if conn is None:
        raise RuntimeError("No se pudo establecer conexión con la base de datos MySQL.")
    return conn