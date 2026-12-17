import hashlib
import hmac
import json
import os
import secrets
import time
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

import requests
from fastapi import FastAPI, Header, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

from database import get_conn

app = FastAPI(title="Fincco SaaS API", version="2.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

MP_ACCESS_TOKEN = os.getenv("MERCADOPAGO_ACCESS_TOKEN", "")
PRECIO_SUSCRIPCION_MXN = float(os.getenv("PRECIO_SUSCRIPCION_MXN", "199.0"))
# Esta clave NUNCA va en el APK; solo vive en las variables de entorno de Render
SERVER_SESSION_SECRET = os.getenv("ADMIN_SECRET_KEY", "CAMBIA_ESTA_CLAVE_EN_RENDER_2026")
RENDER_PUBLIC_URL = os.getenv("RENDER_EXTERNAL_URL", "https://fincco-api.onrender.com")

# Correos admin con permiso para entrar por correo/contraseña
ADMIN_EMAILS = {
    e.strip().lower()
    for e in os.getenv("ADMIN_EMAILS", "admin@fincco.com,tony@fincco.com").split(",")
    if e.strip()
}

# Client ID(s) de OAuth de Google (separados por coma si hay varios: Web, Android, iOS)
GOOGLE_CLIENT_IDS = {
    c.strip()
    for c in os.getenv("GOOGLE_CLIENT_IDS", os.getenv("GOOGLE_CLIENT_ID", "")).split(",")
    if c.strip()
}

TABLAS_SYNC_PERMITIDAS = {
    "almacen",
    "compras_insumos",
    "movimientos_inventario",
    "productos_venta",
    "producto_ingredientes",
    "ventas",
    "venta_detalles",
    "ordenes",
    "orden_detalles",
    "gastos",
    "cierres_caja",
}


def hash_password(password: str, salt: Optional[str] = None) -> str:
    if salt is None:
        salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 120_000)
    return f"{salt}${dk.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    try:
        salt, _ = stored_hash.split("$", 1)
        return hmac.compare_digest(hash_password(password, salt), stored_hash)
    except Exception:
        return False


def crear_token_sesion(usuario_id: int, es_admin: bool, dias_validez: int = 30) -> str:
    exp = int(time.time()) + (dias_validez * 86400)
    payload = f"{usuario_id}:{1 if es_admin else 0}:{exp}"
    firma = hmac.new(
        SERVER_SESSION_SECRET.encode("utf-8"),
        payload.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return f"{payload}.{firma}"


def _decodificar_token(authorization: Optional[str]) -> Dict[str, Any]:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Sesión requerida.")

    token = authorization.removeprefix("Bearer ").strip()
    try:
        payload, firma_recibida = token.rsplit(".", 1)
        firma_esperada = hmac.new(
            SERVER_SESSION_SECRET.encode("utf-8"),
            payload.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()

        if not hmac.compare_digest(firma_recibida, firma_esperada):
            raise HTTPException(status_code=403, detail="Token inválido o alterado.")

        user_id_str, es_admin_str, exp_str = payload.split(":")
        if int(exp_str) < int(time.time()):
            raise HTTPException(status_code=401, detail="Tu sesión expiró. Vuelve a iniciar sesión.")

        return {
            "usuario_id": int(user_id_str),
            "es_admin_token": es_admin_str == "1",
        }
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=403, detail="Token de autorización malformado.")


def verificar_usuario(authorization: Optional[str]) -> Dict[str, Any]:
    info = _decodificar_token(authorization)
    user_id = info["usuario_id"]

    conn = get_conn()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute(
            "SELECT id, es_admin, estado_suscripcion FROM fincco_usuarios WHERE id = %s",
            (user_id,),
        )
        row = cur.fetchone()
        if not row:
            raise HTTPException(status_code=401, detail="Usuario no existe o fue eliminado.")
        return {
            "usuario_id": row["id"],
            "es_admin": bool(row["es_admin"]),
            "estado_suscripcion": row["estado_suscripcion"],
        }
    finally:
        cur.close()
        conn.close()


def verificar_admin(authorization: Optional[str]) -> int:
    info = _decodificar_token(authorization)
    if not info["es_admin_token"]:
        raise HTTPException(status_code=403, detail="No tienes permisos de administrador.")

    user_id = info["usuario_id"]
    conn = get_conn()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute("SELECT es_admin FROM fincco_usuarios WHERE id = %s", (user_id,))
        row = cur.fetchone()
        if not row or not row["es_admin"]:
            raise HTTPException(
                status_code=403,
                detail="Permisos de administrador revocados en base de datos.",
            )
        return user_id
    finally:
        cur.close()
        conn.close()


def agregar_columna_si_no_existe(cur, tabla: str, columna: str, definicion: str):
    cur.execute(
        """
        SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS
        WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s AND COLUMN_NAME = %s
        """,
        (tabla, columna),
    )
    if cur.fetchone()[0] == 0:
        cur.execute(f"ALTER TABLE {tabla} ADD COLUMN {columna} {definicion}")


def init_db():
    conn = get_conn()
    cur = conn.cursor()
    try:
        cur.execute("""
            CREATE TABLE IF NOT EXISTS fincco_usuarios (
                id INT AUTO_INCREMENT PRIMARY KEY,
                nombre VARCHAR(120) NOT NULL,
                negocio VARCHAR(150) NOT NULL,
                email VARCHAR(160) NOT NULL UNIQUE,
                password_hash VARCHAR(255) NOT NULL,
                es_admin TINYINT(1) NOT NULL DEFAULT 0,
                estado_suscripcion VARCHAR(30) NOT NULL DEFAULT 'prueba',
                vence_el DATETIME NOT NULL,
                creado_en DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
        """)

        # Columnas nuevas compatibles con usuarios existentes
        agregar_columna_si_no_existe(cur, "fincco_usuarios", "google_sub", "VARCHAR(128) NULL")
        agregar_columna_si_no_existe(
            cur,
            "fincco_usuarios",
            "auth_provider",
            "VARCHAR(20) NOT NULL DEFAULT 'password'",
        )

        cur.execute("""
            CREATE TABLE IF NOT EXISTS fincco_respaldos (
                usuario_id INT PRIMARY KEY,
                datos_json LONGTEXT NOT NULL,
                actualizado_en VARCHAR(40) NOT NULL,
                FOREIGN KEY (usuario_id) REFERENCES fincco_usuarios(id) ON DELETE CASCADE
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
        """)

        # Tabla nueva para fusión y sincronización multi-dispositivo (Punto 8)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS fincco_sync_registros (
                id BIGINT AUTO_INCREMENT PRIMARY KEY,
                usuario_id INT NOT NULL,
                tabla VARCHAR(64) NOT NULL,
                sync_uuid VARCHAR(64) NOT NULL,
                datos_json LONGTEXT NOT NULL,
                eliminado TINYINT(1) NOT NULL DEFAULT 0,
                actualizado_en_ms BIGINT NOT NULL,
                servidor_en_ms BIGINT NOT NULL,
                device_id VARCHAR(64) NOT NULL DEFAULT '',
                UNIQUE KEY uq_usuario_tabla_uuid (usuario_id, tabla, sync_uuid),
                KEY idx_sync_pull (usuario_id, servidor_en_ms),
                FOREIGN KEY (usuario_id) REFERENCES fincco_usuarios(id) ON DELETE CASCADE
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
        """)

        cur.execute("""
            CREATE TABLE IF NOT EXISTS fincco_reportes (
                id INT AUTO_INCREMENT PRIMARY KEY,
                usuario_id INT NOT NULL,
                asunto VARCHAR(180) NOT NULL,
                mensaje TEXT NOT NULL,
                respuesta_admin TEXT NULL,
                estado VARCHAR(30) NOT NULL DEFAULT 'abierto',
                creado_en VARCHAR(40) NOT NULL,
                FOREIGN KEY (usuario_id) REFERENCES fincco_usuarios(id) ON DELETE CASCADE
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
        """)

        cur.execute("""
            CREATE TABLE IF NOT EXISTS fincco_notificaciones (
                id INT AUTO_INCREMENT PRIMARY KEY,
                usuario_id INT NULL,
                titulo VARCHAR(160) NOT NULL,
                mensaje TEXT NOT NULL,
                creado_en VARCHAR(40) NOT NULL
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
        """)

        cur.execute("""
            CREATE TABLE IF NOT EXISTS fincco_pagos (
                id INT AUTO_INCREMENT PRIMARY KEY,
                usuario_id INT NOT NULL,
                referencia_externa VARCHAR(120) NOT NULL,
                mp_payment_id VARCHAR(120) DEFAULT '',
                monto DECIMAL(10,2) NOT NULL,
                estado VARCHAR(40) NOT NULL DEFAULT 'pendiente',
                creado_en VARCHAR(40) NOT NULL,
                FOREIGN KEY (usuario_id) REFERENCES fincco_usuarios(id) ON DELETE CASCADE
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
        """)
    finally:
        cur.close()
        conn.close()


@app.on_event("startup")
def startup_event():
    try:
        init_db()
    except Exception as e:
        print("Aviso al iniciar tablas MySQL:", e)


# --- MODELOS ---
class RegistroReq(BaseModel):
    nombre: str
    negocio: str
    email: str
    password: str


class LoginReq(BaseModel):
    email: str
    password: str


class GoogleAuthReq(BaseModel):
    id_token: str
    negocio: Optional[str] = None


class RespaldoReq(BaseModel):
    usuario_id: int
    datos_json: str
    fecha_local: str


class SyncPushReq(BaseModel):
    device_id: str = ""
    cambios: Dict[str, List[Dict[str, Any]]] = Field(default_factory=dict)


class ReporteReq(BaseModel):
    usuario_id: int
    asunto: str
    mensaje: str


class ResponderReporteReq(BaseModel):
    reporte_id: int
    respuesta_admin: str


class NotificacionAdminReq(BaseModel):
    usuario_id: Optional[int] = None
    titulo: str
    mensaje: str


class EstadoUsuarioReq(BaseModel):
    usuario_id: int
    estado_suscripcion: str
    dias_extra: int = 0


class EliminarUsuarioReq(BaseModel):
    usuario_id: int


class CrearPagoReq(BaseModel):
    usuario_id: int


# --- RUTAS GENERALES ---
@app.get("/")
def root():
    return {"status": "ok", "servicio": "Fincco SaaS API", "version": "2.0.0"}


@app.get("/health")
def health():
    try:
        conn = get_conn()
        cur = conn.cursor()
        cur.execute("SELECT 1")
        cur.fetchone()
        cur.close()
        conn.close()
        return {"status": "healthy", "mysql": "conectado"}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error MySQL: {str(e)}")


# --- AUTENTICACIÓN (SOLO GOOGLE PARA CLIENTES; CONTRASEÑA SOLO ADMIN) ---
@app.post("/auth/registro")
def registrar_usuario(req: RegistroReq):
    raise HTTPException(
        status_code=403,
        detail="El registro manual está deshabilitado. Regístrate con tu cuenta de Google.",
    )


@app.post("/auth/google")
def auth_google(req: GoogleAuthReq):
    id_token = req.id_token.strip()
    if not id_token:
        raise HTTPException(status_code=400, detail="Token de Google vacío.")

    if not GOOGLE_CLIENT_IDS:
        raise HTTPException(
            status_code=503,
            detail="Falta configurar GOOGLE_CLIENT_IDS en las variables de entorno del servidor.",
        )

    try:
        r = requests.get(
            "https://oauth2.googleapis.com/tokeninfo",
            params={"id_token": id_token},
            timeout=10,
        )
    except Exception:
        raise HTTPException(status_code=502, detail="No se pudo validar el token con Google.")

    if r.status_code != 200:
        raise HTTPException(status_code=401, detail="Token de Google inválido o expirado.")

    info = r.json()
    iss = info.get("iss", "")
    aud = info.get("aud", "")
    email_verified = str(info.get("email_verified", "")).lower() == "true"
    email = (info.get("email") or "").strip().lower()
    google_sub = (info.get("sub") or "").strip()
    nombre = (info.get("name") or (email.split("@")[0] if email else "Cliente")).strip()[:120]

    if iss not in ("https://accounts.google.com", "accounts.google.com"):
        raise HTTPException(status_code=401, detail="Emisor de token inválido.")
    if aud not in GOOGLE_CLIENT_IDS:
        raise HTTPException(status_code=401, detail="El token de Google no corresponde a esta app.")
    if not email or not email_verified:
        raise HTTPException(status_code=401, detail="Tu cuenta de Google debe tener un correo verificado.")

    negocio_sugerido = (req.negocio or "").strip()[:150] or "Mi Negocio"

    conn = get_conn()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute("SELECT * FROM fincco_usuarios WHERE email = %s", (email,))
        user = cur.fetchone()
        es_nuevo = False

        if not user:
            es_nuevo = True
            es_admin = 1 if email in ADMIN_EMAILS else 0
            vence_el = datetime.now() + timedelta(days=15)
            pwd_random = hash_password(secrets.token_urlsafe(32))

            cur.execute(
                """
                INSERT INTO fincco_usuarios
                  (nombre, negocio, email, password_hash, es_admin, estado_suscripcion, vence_el, google_sub, auth_provider)
                VALUES (%s, %s, %s, %s, %s, 'prueba', %s, %s, 'google')
                """,
                (nombre, negocio_sugerido, email, pwd_random, es_admin, vence_el, google_sub),
            )
            user_id = cur.lastrowid

            ahora = datetime.now().strftime("%d/%m/%Y %H:%M")
            cur.execute(
                "INSERT INTO fincco_notificaciones (usuario_id, titulo, mensaje, creado_en) VALUES (%s, %s, %s, %s)",
                (
                    user_id,
                    "¡Bienvenido a Fincco!",
                    "Tienes 15 días de prueba activa. Tus ventas y órdenes se sincronizan automáticamente entre tus dispositivos.",
                    ahora,
                ),
            )

            estado = "prueba"
            negocio_final = negocio_sugerido
            nombre_final = nombre
            es_admin_bool = bool(es_admin)
            ultimo_respaldo = "Sin respaldo aún"
        else:
            user_id = user["id"]
            if not user.get("google_sub") and google_sub:
                cur.execute(
                    "UPDATE fincco_usuarios SET google_sub = %s WHERE id = %s",
                    (google_sub, user_id),
                )
            vence_el = user["vence_el"]
            estado = user["estado_suscripcion"]
            es_admin_bool = bool(user["es_admin"])
            if not es_admin_bool and vence_el < datetime.now() and estado != "vencido":
                estado = "vencido"
                cur.execute(
                    "UPDATE fincco_usuarios SET estado_suscripcion = 'vencido' WHERE id = %s",
                    (user_id,),
                )
            negocio_final = user["negocio"]
            nombre_final = user["nombre"]

            cur.execute("SELECT actualizado_en FROM fincco_respaldos WHERE usuario_id = %s", (user_id,))
            resp = cur.fetchone()
            ultimo_respaldo = resp["actualizado_en"] if resp else "Sin respaldo aún"

        token = crear_token_sesion(user_id, es_admin_bool)
        return {
            "token": token,
            "es_nuevo": es_nuevo,
            "usuario": {
                "id": user_id,
                "nombre": nombre_final,
                "negocio": negocio_final,
                "email": email,
                "es_admin": es_admin_bool,
                "estado_suscripcion": estado,
                "vence_el": vence_el.strftime("%Y-%m-%d"),
                "ultimo_respaldo": ultimo_respaldo,
            },
        }
    finally:
        cur.close()
        conn.close()


@app.post("/auth/login")
def login_usuario(req: LoginReq):
    email = req.email.strip().lower()
    conn = get_conn()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute("SELECT * FROM fincco_usuarios WHERE email = %s", (email,))
        user = cur.fetchone()

        if not user or not verify_password(req.password.strip(), user["password_hash"]):
            raise HTTPException(status_code=401, detail="Correo o contraseña incorrectos.")

        # Solo el administrador puede iniciar sesión escribiendo correo y contraseña
        if not user["es_admin"]:
            raise HTTPException(
                status_code=403,
                detail="Las cuentas de cliente deben iniciar sesión usando el botón de Google.",
            )

        vence_dt: datetime = user["vence_el"]
        estado = user["estado_suscripcion"]
        cur.execute("SELECT actualizado_en FROM fincco_respaldos WHERE usuario_id = %s", (user["id"],))
        resp = cur.fetchone()

        token = crear_token_sesion(user["id"], True)
        return {
            "token": token,
            "usuario": {
                "id": user["id"],
                "nombre": user["nombre"],
                "negocio": user["negocio"],
                "email": user["email"],
                "es_admin": True,
                "estado_suscripcion": estado,
                "vence_el": vence_dt.strftime("%Y-%m-%d"),
                "ultimo_respaldo": resp["actualizado_en"] if resp else "Sin respaldo aún",
            },
        }
    finally:
        cur.close()
        conn.close()


@app.get("/usuario/estado/{usuario_id}")
def obtener_estado_usuario(usuario_id: int):
    conn = get_conn()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute(
            "SELECT id, es_admin, estado_suscripcion, vence_el FROM fincco_usuarios WHERE id = %s",
            (usuario_id,),
        )
        user = cur.fetchone()
        if not user:
            raise HTTPException(status_code=404, detail="Usuario no encontrado.")

        vence_dt: datetime = user["vence_el"]
        estado = user["estado_suscripcion"]
        if not user["es_admin"] and vence_dt < datetime.now() and estado != "vencido":
            estado = "vencido"
            cur.execute(
                "UPDATE fincco_usuarios SET estado_suscripcion = 'vencido' WHERE id = %s",
                (usuario_id,),
            )

        return {
            "id": user["id"],
            "es_admin": bool(user["es_admin"]),
            "estado_suscripcion": estado,
            "vence_el": vence_dt.strftime("%Y-%m-%d"),
        }
    finally:
        cur.close()
        conn.close()


# --- SINCRONIZACIÓN MULTI-DISPOSITIVO (PUNTO 8) ---
@app.get("/sync/resumen")
def sync_resumen(authorization: Optional[str] = Header(None)):
    sesion = verificar_usuario(authorization)
    uid = sesion["usuario_id"]

    conn = get_conn()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute(
            """
            SELECT COALESCE(MAX(servidor_en_ms), 0) AS ultimo_servidor_en_ms,
                   COUNT(*) AS total_registros
            FROM fincco_sync_registros
            WHERE usuario_id = %s
            """,
            (uid,),
        )
        row = cur.fetchone()
        return {
            "ok": True,
            "usuario_id": uid,
            "ultimo_servidor_en_ms": int(row["ultimo_servidor_en_ms"] or 0),
            "total_registros": int(row["total_registros"] or 0),
            "servidor_en_ms": int(time.time() * 1000),
        }
    finally:
        cur.close()
        conn.close()


@app.post("/sync/push")
def sync_push(req: SyncPushReq, authorization: Optional[str] = Header(None)):
    sesion = verificar_usuario(authorization)
    uid = sesion["usuario_id"]
    device_id = (req.device_id or "").strip()[:64]
    servidor_ms = int(time.time() * 1000)

    aceptados: Dict[str, List[str]] = {}
    omitidos_por_conflicto: Dict[str, List[str]] = {}

    conn = get_conn()
    cur = conn.cursor(dictionary=True)
    try:
        for tabla, filas in req.cambios.items():
            if tabla not in TABLAS_SYNC_PERMITIDAS or not filas:
                continue

            aceptados[tabla] = []
            omitidos_por_conflicto[tabla] = []

            for raw in filas:
                sync_uuid = str(raw.get("sync_uuid") or "").strip()[:64]
                if not sync_uuid:
                    continue

                actualizado_ms = int(raw.get("actualizado_en_ms") or servidor_ms)
                eliminado = 1 if int(raw.get("eliminado") or 0) == 1 else 0

                registro = dict(raw)
                registro["usuario_id"] = uid
                registro["sync_uuid"] = sync_uuid
                registro["eliminado"] = eliminado
                registro["actualizado_en_ms"] = actualizado_ms
                registro["pendiente_sync"] = 0

                datos_json = json.dumps(registro, ensure_ascii=False, default=str)

                cur.execute(
                    """
                    SELECT actualizado_en_ms FROM fincco_sync_registros
                    WHERE usuario_id = %s AND tabla = %s AND sync_uuid = %s
                    """,
                    (uid, tabla, sync_uuid),
                )
                existente = cur.fetchone()

                if not existente:
                    cur.execute(
                        """
                        INSERT INTO fincco_sync_registros
                          (usuario_id, tabla, sync_uuid, datos_json, eliminado, actualizado_en_ms, servidor_en_ms, device_id)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                        """,
                        (uid, tabla, sync_uuid, datos_json, eliminado, actualizado_ms, servidor_ms, device_id),
                    )
                    aceptados[tabla].append(sync_uuid)
                elif actualizado_ms >= int(existente["actualizado_en_ms"] or 0):
                    cur.execute(
                        """
                        UPDATE fincco_sync_registros
                        SET datos_json = %s,
                            eliminado = %s,
                            actualizado_en_ms = %s,
                            servidor_en_ms = %s,
                            device_id = %s
                        WHERE usuario_id = %s AND tabla = %s AND sync_uuid = %s
                        """,
                        (datos_json, eliminado, actualizado_ms, servidor_ms, device_id, uid, tabla, sync_uuid),
                    )
                    aceptados[tabla].append(sync_uuid)
                else:
                    # El servidor ya tiene una versión más reciente; el cliente la bajará en /sync/pull
                    omitidos_por_conflicto[tabla].append(sync_uuid)

        return {
            "ok": True,
            "servidor_en_ms": servidor_ms,
            "aceptados": aceptados,
            "omitidos_por_conflicto": omitidos_por_conflicto,
        }
    finally:
        cur.close()
        conn.close()


@app.get("/sync/pull")
def sync_pull(
    since_ms: int = Query(default=0, ge=0),
    exclude_device: str = Query(default=""),
    limit: int = Query(default=500, ge=1, le=2000),
    authorization: Optional[str] = Header(None),
):
    sesion = verificar_usuario(authorization)
    uid = sesion["usuario_id"]
    exclude = exclude_device.strip()[:64]
    # Solapamiento de 2 s para no perder escrituras concurrentes del mismo milisegundo
    query_since = max(0, since_ms - 2000) if since_ms > 0 else 0

    conn = get_conn()
    cur = conn.cursor(dictionary=True)
    try:
        if exclude:
            cur.execute(
                """
                SELECT tabla, sync_uuid, datos_json, eliminado, actualizado_en_ms, servidor_en_ms
                FROM fincco_sync_registros
                WHERE usuario_id = %s AND servidor_en_ms >= %s AND device_id != %s
                ORDER BY servidor_en_ms ASC, id ASC
                LIMIT %s
                """,
                (uid, query_since, exclude, limit + 1),
            )
        else:
            cur.execute(
                """
                SELECT tabla, sync_uuid, datos_json, eliminado, actualizado_en_ms, servidor_en_ms
                FROM fincco_sync_registros
                WHERE usuario_id = %s AND servidor_en_ms >= %s
                ORDER BY servidor_en_ms ASC, id ASC
                LIMIT %s
                """,
                (uid, query_since, limit + 1),
            )

        filas = cur.fetchall()
        hay_mas = len(filas) > limit
        if hay_mas:
            filas = filas[:limit]

        cambios: Dict[str, List[Dict[str, Any]]] = {}
        max_servidor_ms = since_ms

        for f in filas:
            tabla = f["tabla"]
            if tabla not in TABLAS_SYNC_PERMITIDAS:
                continue
            try:
                datos = json.loads(f["datos_json"])
            except Exception:
                continue
            datos["sync_uuid"] = f["sync_uuid"]
            datos["eliminado"] = int(f["eliminado"] or 0)
            datos["actualizado_en_ms"] = int(f["actualizado_en_ms"] or 0)
            datos["servidor_en_ms"] = int(f["servidor_en_ms"] or 0)
            cambios.setdefault(tabla, []).append(datos)
            if int(f["servidor_en_ms"] or 0) > max_servidor_ms:
                max_servidor_ms = int(f["servidor_en_ms"])

        cursor_ms = max_servidor_ms if hay_mas else max(int(time.time() * 1000), max_servidor_ms)
        return {
            "ok": True,
            "servidor_en_ms": cursor_ms,
            "hay_mas": hay_mas,
            "cambios": cambios,
        }
    finally:
        cur.close()
        conn.close()


# --- RESPALDO EN LA NUBE (MYSQL) ---
@app.post("/respaldo/guardar")
def guardar_respaldo(req: RespaldoReq):
    conn = get_conn()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            INSERT INTO fincco_respaldos (usuario_id, datos_json, actualizado_en)
            VALUES (%s, %s, %s)
            ON DUPLICATE KEY UPDATE datos_json = VALUES(datos_json), actualizado_en = VALUES(actualizado_en)
            """,
            (req.usuario_id, req.datos_json, req.fecha_local),
        )
        return {"ok": True, "actualizado_en": req.fecha_local}
    finally:
        cur.close()
        conn.close()


@app.get("/respaldo/obtener/{usuario_id}")
def obtener_respaldo(usuario_id: int):
    conn = get_conn()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute("SELECT datos_json, actualizado_en FROM fincco_respaldos WHERE usuario_id = %s", (usuario_id,))
        row = cur.fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="No hay respaldo guardado en la nube para esta cuenta.")
        return row
    finally:
        cur.close()
        conn.close()


# --- MERCADO PAGO ---
@app.post("/pagos/crear-preferencia")
def crear_preferencia_mp(req: CrearPagoReq):
    if not MP_ACCESS_TOKEN:
        raise HTTPException(
            status_code=503,
            detail="Falta configurar MERCADOPAGO_ACCESS_TOKEN en las variables de entorno de Render.",
        )

    conn = get_conn()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute("SELECT id, email, negocio FROM fincco_usuarios WHERE id = %s", (req.usuario_id,))
        user = cur.fetchone()
        if not user:
            raise HTTPException(status_code=404, detail="Usuario no encontrado.")

        ref = f"FINCCO-U{req.usuario_id}-{int(datetime.now().timestamp())}"
        ahora = datetime.now().strftime("%d/%m/%Y %H:%M")

        cur.execute(
            "INSERT INTO fincco_pagos (usuario_id, referencia_externa, monto, estado, creado_en) VALUES (%s, %s, %s, 'pendiente', %s)",
            (req.usuario_id, ref, PRECIO_SUSCRIPCION_MXN, ahora),
        )
    finally:
        cur.close()
        conn.close()

    payload = {
        "items": [
            {
                "title": "Suscripción Mensual Fincco POS",
                "quantity": 1,
                "currency_id": "MXN",
                "unit_price": PRECIO_SUSCRIPCION_MXN,
            }
        ],
        "payer": {"email": user["email"]},
        "external_reference": ref,
        "notification_url": f"{RENDER_PUBLIC_URL}/pagos/webhook",
    }

    r = requests.post(
        "https://api.mercadopago.com/checkout/preferences",
        headers={
            "Authorization": f"Bearer {MP_ACCESS_TOKEN}",
            "Content-Type": "application/json",
        },
        json=payload,
        timeout=15,
    )

    if r.status_code not in (200, 201):
        raise HTTPException(status_code=502, detail=f"Error Mercado Pago: {r.text}")

    data = r.json()
    return {
        "init_point": data.get("init_point"),
        "referencia": ref,
        "monto": PRECIO_SUSCRIPCION_MXN,
    }


@app.post("/pagos/webhook")
def webhook_mercadopago(body: dict):
    payment_id = body.get("data", {}).get("id") if isinstance(body.get("data"), dict) else None
    if not payment_id or not MP_ACCESS_TOKEN:
        return {"received": True}

    r = requests.get(
        f"https://api.mercadopago.com/v1/payments/{payment_id}",
        headers={"Authorization": f"Bearer {MP_ACCESS_TOKEN}"},
        timeout=15,
    )
    if r.status_code == 200:
        pago = r.json()
        if pago.get("status") == "approved":
            ref = pago.get("external_reference", "")
            conn = get_conn()
            cur = conn.cursor(dictionary=True)
            try:
                cur.execute("SELECT * FROM fincco_pagos WHERE referencia_externa = %s", (ref,))
                reg = cur.fetchone()
                if reg and reg["estado"] != "aprobado":
                    cur.execute(
                        "UPDATE fincco_pagos SET estado = 'aprobado', mp_payment_id = %s WHERE id = %s",
                        (str(payment_id), reg["id"]),
                    )
                    cur.execute("SELECT vence_el FROM fincco_usuarios WHERE id = %s", (reg["usuario_id"],))
                    u = cur.fetchone()
                    base = u["vence_el"] if u and u["vence_el"] > datetime.now() else datetime.now()
                    nueva_fecha = base + timedelta(days=30)
                    cur.execute(
                        "UPDATE fincco_usuarios SET estado_suscripcion = 'activo', vence_el = %s WHERE id = %s",
                        (nueva_fecha, reg["usuario_id"]),
                    )
            finally:
                cur.close()
                conn.close()

    return {"received": True}


# --- REPORTES Y NOTIFICACIONES ---
@app.post("/reportes/crear")
def crear_reporte(req: ReporteReq):
    conn = get_conn()
    cur = conn.cursor()
    try:
        ahora = datetime.now().strftime("%d/%m/%Y %H:%M")
        cur.execute(
            "INSERT INTO fincco_reportes (usuario_id, asunto, mensaje, creado_en) VALUES (%s, %s, %s, %s)",
            (req.usuario_id, req.asunto.strip(), req.mensaje.strip(), ahora),
        )
        return {"ok": True}
    finally:
        cur.close()
        conn.close()


@app.get("/reportes/usuario/{usuario_id}")
def listar_reportes_usuario(usuario_id: int):
    conn = get_conn()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute("SELECT * FROM fincco_reportes WHERE usuario_id = %s ORDER BY id DESC", (usuario_id,))
        return {"reportes": cur.fetchall()}
    finally:
        cur.close()
        conn.close()


@app.get("/notificaciones/{usuario_id}")
def listar_notificaciones(usuario_id: int):
    conn = get_conn()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute(
            "SELECT * FROM fincco_notificaciones WHERE usuario_id IS NULL OR usuario_id = %s ORDER BY id DESC LIMIT 30",
            (usuario_id,),
        )
        return {"notificaciones": cur.fetchall()}
    finally:
        cur.close()
        conn.close()


# --- PANEL ADMIN SAAS (PROTEGIDO POR SESIÓN DE ADMINISTRADOR) ---
@app.get("/admin/dashboard")
def admin_dashboard(authorization: Optional[str] = Header(None)):
    verificar_admin(authorization)
    conn = get_conn()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute("""
            SELECT u.id, u.nombre, u.negocio, u.email, u.es_admin, u.estado_suscripcion, u.vence_el,
                   r.actualizado_en AS ultimo_respaldo
            FROM fincco_usuarios u
            LEFT JOIN fincco_respaldos r ON r.usuario_id = u.id
            ORDER BY u.id DESC
        """)
        usuarios = cur.fetchall()
        for u in usuarios:
            if isinstance(u["vence_el"], datetime):
                u["vence_el"] = u["vence_el"].strftime("%Y-%m-%d")
            u["ultimo_respaldo"] = u["ultimo_respaldo"] or "Sin respaldo"

        cur.execute("SELECT COALESCE(SUM(monto), 0) AS total FROM fincco_pagos WHERE estado = 'aprobado'")
        ingresos = float(cur.fetchone()["total"])

        cur.execute("""
            SELECT rep.*, u.nombre AS cliente_nombre, u.negocio AS cliente_negocio, u.email AS cliente_email
            FROM fincco_reportes rep
            JOIN fincco_usuarios u ON u.id = rep.usuario_id
            ORDER BY rep.id DESC
        """)
        reportes = cur.fetchall()

        activos = sum(1 for u in usuarios if u["estado_suscripcion"] in ("activo", "prueba"))
        vencidos = sum(1 for u in usuarios if u["estado_suscripcion"] == "vencido")

        return {
            "kpis": {
                "total_clientes": len(usuarios),
                "activos": activos,
                "vencidos": vencidos,
                "ingresos_totales": ingresos,
            },
            "usuarios": usuarios,
            "reportes": reportes,
        }
    finally:
        cur.close()
        conn.close()


@app.post("/admin/usuario/estado")
def admin_actualizar_usuario(req: EstadoUsuarioReq, authorization: Optional[str] = Header(None)):
    verificar_admin(authorization)
    conn = get_conn()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute(
            "SELECT vence_el, estado_suscripcion, es_admin FROM fincco_usuarios WHERE id = %s",
            (req.usuario_id,),
        )
        u = cur.fetchone()
        if not u:
            raise HTTPException(status_code=404, detail="Usuario no encontrado.")

        ahora = datetime.now()
        if req.dias_extra > 0:
            base = u["vence_el"] if u["vence_el"] > ahora else ahora
            nueva_fecha = base + timedelta(days=req.dias_extra)
            nuevo_estado = req.estado_suscripcion or "activo"
        elif req.dias_extra < 0:
            nueva_fecha = u["vence_el"] + timedelta(days=req.dias_extra)
            if not u["es_admin"] and nueva_fecha <= ahora:
                nuevo_estado = "vencido"
            else:
                nuevo_estado = req.estado_suscripcion or u["estado_suscripcion"]
        else:
            nueva_fecha = u["vence_el"]
            nuevo_estado = req.estado_suscripcion

        cur.execute(
            "UPDATE fincco_usuarios SET estado_suscripcion = %s, vence_el = %s WHERE id = %s",
            (nuevo_estado, nueva_fecha, req.usuario_id),
        )
        return {
            "ok": True,
            "vence_el": nueva_fecha.strftime("%Y-%m-%d"),
            "estado_suscripcion": nuevo_estado,
        }
    finally:
        cur.close()
        conn.close()


@app.post("/admin/usuario/eliminar")
def admin_eliminar_usuario(req: EliminarUsuarioReq, authorization: Optional[str] = Header(None)):
    verificar_admin(authorization)
    conn = get_conn()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute("SELECT id, es_admin FROM fincco_usuarios WHERE id = %s", (req.usuario_id,))
        user = cur.fetchone()
        if not user:
            raise HTTPException(status_code=404, detail="Usuario no encontrado.")

        if user["es_admin"]:
            raise HTTPException(status_code=400, detail="No se puede eliminar una cuenta de administrador.")

        cur.execute("DELETE FROM fincco_sync_registros WHERE usuario_id = %s", (req.usuario_id,))
        cur.execute("DELETE FROM fincco_notificaciones WHERE usuario_id = %s", (req.usuario_id,))
        cur.execute("DELETE FROM fincco_respaldos WHERE usuario_id = %s", (req.usuario_id,))
        cur.execute("DELETE FROM fincco_reportes WHERE usuario_id = %s", (req.usuario_id,))
        cur.execute("DELETE FROM fincco_pagos WHERE usuario_id = %s", (req.usuario_id,))
        cur.execute("DELETE FROM fincco_usuarios WHERE id = %s", (req.usuario_id,))

        return {"ok": True, "mensaje": f"Usuario #{req.usuario_id} eliminado correctamente."}
    finally:
        cur.close()
        conn.close()


@app.post("/admin/reportes/responder")
def admin_responder_reporte(req: ResponderReporteReq, authorization: Optional[str] = Header(None)):
    verificar_admin(authorization)
    conn = get_conn()
    cur = conn.cursor()
    try:
        cur.execute(
            "UPDATE fincco_reportes SET respuesta_admin = %s, estado = 'resuelto' WHERE id = %s",
            (req.respuesta_admin.strip(), req.reporte_id),
        )
        return {"ok": True}
    finally:
        cur.close()
        conn.close()


@app.post("/admin/notificaciones/enviar")
def admin_enviar_notificacion(req: NotificacionAdminReq, authorization: Optional[str] = Header(None)):
    verificar_admin(authorization)
    conn = get_conn()
    cur = conn.cursor()
    try:
        ahora = datetime.now().strftime("%d/%m/%Y %H:%M")
        cur.execute(
            "INSERT INTO fincco_notificaciones (usuario_id, titulo, mensaje, creado_en) VALUES (%s, %s, %s, %s)",
            (req.usuario_id, req.titulo.strip(), req.mensaje.strip(), ahora),
        )
        return {"ok": True}
    finally:
        cur.close()
        conn.close()