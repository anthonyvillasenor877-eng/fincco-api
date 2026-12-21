import base64
import binascii
import hashlib
import hmac
import html
import json
import os
import re
import secrets
import smtplib
import ssl
import time
from datetime import datetime, timedelta
from email.message import EmailMessage
from typing import Any, Dict, List, Optional, Tuple

import requests
from fastapi import FastAPI, Header, HTTPException, Query, Response
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

from database import get_conn


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


API_VERSION = "2.2.0"
app = FastAPI(title="Fincco SaaS API", version=API_VERSION)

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
RENDER_PUBLIC_URL = os.getenv("RENDER_EXTERNAL_URL", "https://fincco-api.onrender.com").rstrip("/")
DEFAULT_WHATSAPP_ADMIN = os.getenv("DEFAULT_WHATSAPP_ADMIN", "524438744587")

# Configuración SMTP para recuperación de contraseña (sin contraseñas en el código)
SMTP_HOST = os.getenv("SMTP_HOST", "smtp.gmail.com").strip()
SMTP_PORT = _env_int("SMTP_PORT", 587)
SMTP_USER = os.getenv("SMTP_USER", "Fincco26@gmail.com").strip()
SMTP_PASSWORD = os.getenv("SMTP_PASSWORD", "").replace(" ", "").strip()
SMTP_FROM = os.getenv("SMTP_FROM", SMTP_USER).strip() or SMTP_USER
RECUPERACION_EXPIRA_MINUTOS = max(5, _env_int("RECUPERACION_EXPIRA_MINUTOS", 15))
MAX_IMAGEN_BYTES = max(256 * 1024, _env_int("MAX_IMAGEN_BYTES", 5 * 1024 * 1024))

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
    "gastos_fijos",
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


def generar_password_temporal(longitud: int = 8) -> str:
    alfabeto = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    return "".join(secrets.choice(alfabeto) for _ in range(longitud))


def generar_codigo_recuperacion() -> str:
    return f"{secrets.randbelow(1_000_000):06d}"


def normalizar_whatsapp(raw: str) -> str:
    digitos = re.sub(r"\D", "", raw or "")
    if len(digitos) == 10:
        return f"52{digitos}"
    return digitos


def _validar_sync_uuid(raw: str) -> str:
    limpio = (raw or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", limpio):
        raise HTTPException(
            status_code=400,
            detail="Identificador de producto inválido.",
        )
    return limpio


def _detectar_imagen(data: bytes) -> Tuple[str, str]:
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg", ".jpg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png", ".png"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp", ".webp"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif", ".gif"
    raise HTTPException(
        status_code=400,
        detail="Formato de imagen no soportado. Usa JPG, PNG, WEBP o GIF.",
    )


def _firmar_url_imagen(usuario_id: int, sync_uuid: str, version: str) -> str:
    msg = f"img:{usuario_id}:{sync_uuid}:{version}".encode("utf-8")
    return hmac.new(
        SERVER_SESSION_SECRET.encode("utf-8"),
        msg,
        hashlib.sha256,
    ).hexdigest()[:24]


def _construir_ruta_imagen(usuario_id: int, sync_uuid: str, sha256_hex: str) -> str:
    version = sha256_hex[:12]
    sig = _firmar_url_imagen(usuario_id, sync_uuid, version)
    return f"/media/productos/{usuario_id}/{sync_uuid}?v={version}&sig={sig}"


def enviar_correo_recuperacion(destinatario: str, nombre: str, codigo: str) -> None:
    if not SMTP_PASSWORD:
        raise HTTPException(
            status_code=503,
            detail="Falta configurar SMTP_PASSWORD (contraseña de aplicación de Gmail) en Render.",
        )

    nombre_limpio = (nombre or "Usuario").strip() or "Usuario"
    nombre_html = html.escape(nombre_limpio)
    codigo_html = html.escape(codigo)

    msg = EmailMessage()
    msg["Subject"] = "Tu clave única para restablecer tu contraseña en Fincco"
    msg["From"] = f"Fincco <{SMTP_FROM}>"
    msg["To"] = destinatario

    texto = (
        f"Hola {nombre_limpio},\n\n"
        f"Recibimos una solicitud para restablecer tu contraseña de Fincco.\n"
        f"Tu clave única temporal es: {codigo}\n\n"
        f"Esta clave vence en {RECUPERACION_EXPIRA_MINUTOS} minutos y solo sirve una vez.\n"
        f"Al usarla se reemplazará tu contraseña anterior por la nueva que elijas.\n\n"
        f"Si no solicitaste este cambio, puedes ignorar este correo.\n\n"
        f"— Equipo Fincco"
    )
    cuerpo_html = f"""
    <div style="font-family: Arial, sans-serif; max-width: 480px; margin: 0 auto; padding: 24px; border: 1px solid #e5e7eb; border-radius: 12px;">
      <h2 style="margin: 0 0 12px; color: #111827;">Recuperar contraseña de Fincco</h2>
      <p style="color: #374151; font-size: 14px; line-height: 1.5;">
        Hola <strong>{nombre_html}</strong>,<br>
        usa esta clave única temporal para crear una nueva contraseña en la aplicación:
      </p>
      <div style="margin: 20px 0; padding: 16px; background: #fef9c3; border: 1px solid #eab308; border-radius: 10px; text-align: center;">
        <span style="font-size: 28px; font-weight: 800; letter-spacing: 6px; color: #111827;">{codigo_html}</span>
      </div>
      <p style="color: #4b5563; font-size: 13px; line-height: 1.5;">
        Vence en <strong>{RECUPERACION_EXPIRA_MINUTOS} minutos</strong> y es de un solo uso.
        Al confirmar tu nueva contraseña, la anterior quedará eliminada.
      </p>
      <p style="color: #6b7280; font-size: 12px; margin-top: 20px;">
        Si no solicitaste este código, ignora este mensaje.
      </p>
    </div>
    """
    msg.set_content(texto)
    msg.add_alternative(cuerpo_html, subtype="html")

    context = ssl.create_default_context()
    if SMTP_PORT == 465:
        with smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, timeout=20, context=context) as smtp:
            smtp.login(SMTP_USER, SMTP_PASSWORD)
            smtp.send_message(msg)
    else:
        with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=20) as smtp:
            smtp.ehlo()
            smtp.starttls(context=context)
            smtp.ehlo()
            smtp.login(SMTP_USER, SMTP_PASSWORD)
            smtp.send_message(msg)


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


def agregar_columna_si_no_existe(cur, tabla: str, columna: str, definicion: str) -> bool:
    cur.execute(
        """
        SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS
        WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s AND COLUMN_NAME = %s
        """,
        (tabla, columna),
    )
    if cur.fetchone()[0] == 0:
        cur.execute(f"ALTER TABLE {tabla} ADD COLUMN {columna} {definicion}")
        return True
    return False


def obtener_whatsapp_admin(cur) -> str:
    cur.execute(
        "SELECT valor FROM fincco_config_global WHERE clave = 'whatsapp_admin'",
    )
    row = cur.fetchone()
    if row:
        valor = row["valor"] if isinstance(row, dict) else row[0]
        limpio = normalizar_whatsapp(str(valor))
        if len(limpio) >= 10:
            return limpio
    return normalizar_whatsapp(DEFAULT_WHATSAPP_ADMIN)


def contar_alertas_usuario(cur, usuario_id: int) -> Dict[str, Any]:
    cur.execute(
        "SELECT COALESCE(ultimo_notif_visto_id, 0) AS ultimo_notif_visto_id FROM fincco_usuarios WHERE id = %s",
        (usuario_id,),
    )
    u = cur.fetchone()
    ultimo_visto = int((u or {}).get("ultimo_notif_visto_id") or 0)

    cur.execute(
        """
        SELECT COUNT(*) AS total
        FROM fincco_notificaciones
        WHERE (usuario_id IS NULL OR usuario_id = %s) AND id > %s
        """,
        (usuario_id, ultimo_visto),
    )
    no_leidas = int(cur.fetchone()["total"] or 0)

    cur.execute(
        """
        SELECT COUNT(*) AS total
        FROM fincco_reportes
        WHERE usuario_id = %s
          AND respuesta_admin IS NOT NULL
          AND TRIM(respuesta_admin) != ''
          AND COALESCE(respuesta_leida, 0) = 0
        """,
        (usuario_id,),
    )
    reportes_no_leidos = int(cur.fetchone()["total"] or 0)

    return {
        "ultimo_notif_visto_id": ultimo_visto,
        "notificaciones_no_leidas": no_leidas,
        "reportes_respondidos_no_leidos": reportes_no_leidos,
        "total_no_leidos": max(no_leidas, reportes_no_leidos),
    }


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

        # Columnas compatibles con usuarios existentes
        agregar_columna_si_no_existe(cur, "fincco_usuarios", "google_sub", "VARCHAR(128) NULL")
        agregar_columna_si_no_existe(
            cur,
            "fincco_usuarios",
            "auth_provider",
            "VARCHAR(20) NOT NULL DEFAULT 'password'",
        )
        col_pwd_cfg = agregar_columna_si_no_existe(
            cur,
            "fincco_usuarios",
            "password_configurada",
            "TINYINT(1) NOT NULL DEFAULT 0",
        )
        agregar_columna_si_no_existe(
            cur,
            "fincco_usuarios",
            "password_temporal",
            "TINYINT(1) NOT NULL DEFAULT 0",
        )
        agregar_columna_si_no_existe(
            cur,
            "fincco_usuarios",
            "password_actualizada_en",
            "VARCHAR(40) NULL",
        )
        agregar_columna_si_no_existe(
            cur,
            "fincco_usuarios",
            "ultimo_notif_visto_id",
            "INT NOT NULL DEFAULT 0",
        )

        # Solo se ejecuta la primera vez que se crea la columna:
        # cuentas admin o de contraseña ya tienen clave real; cuentas Google previas quedan en 0.
        if col_pwd_cfg:
            cur.execute(
                "UPDATE fincco_usuarios SET password_configurada = 1 WHERE auth_provider = 'password' OR es_admin = 1"
            )

        cur.execute("""
            CREATE TABLE IF NOT EXISTS fincco_config_global (
                clave VARCHAR(64) PRIMARY KEY,
                valor VARCHAR(255) NOT NULL,
                actualizado_en VARCHAR(40) NOT NULL
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
        """)
        ahora_init = datetime.now().strftime("%d/%m/%Y %H:%M")
        cur.execute(
            """
            INSERT IGNORE INTO fincco_config_global (clave, valor, actualizado_en)
            VALUES ('whatsapp_admin', %s, %s)
            """,
            (normalizar_whatsapp(DEFAULT_WHATSAPP_ADMIN), ahora_init),
        )

        cur.execute("""
            CREATE TABLE IF NOT EXISTS fincco_respaldos (
                usuario_id INT PRIMARY KEY,
                datos_json LONGTEXT NOT NULL,
                actualizado_en VARCHAR(40) NOT NULL,
                FOREIGN KEY (usuario_id) REFERENCES fincco_usuarios(id) ON DELETE CASCADE
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
        """)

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
            CREATE TABLE IF NOT EXISTS fincco_producto_imagenes (
                id BIGINT AUTO_INCREMENT PRIMARY KEY,
                usuario_id INT NOT NULL,
                producto_sync_uuid VARCHAR(64) NOT NULL,
                nombre_archivo VARCHAR(180) NOT NULL DEFAULT 'imagen.jpg',
                mime_type VARCHAR(64) NOT NULL DEFAULT 'image/jpeg',
                contenido LONGBLOB NOT NULL,
                tamano_bytes INT NOT NULL DEFAULT 0,
                sha256 VARCHAR(64) NOT NULL,
                actualizado_en_ms BIGINT NOT NULL,
                UNIQUE KEY uq_usuario_prod_img (usuario_id, producto_sync_uuid),
                KEY idx_prod_img_usuario (usuario_id),
                FOREIGN KEY (usuario_id) REFERENCES fincco_usuarios(id) ON DELETE CASCADE
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
        """)

        cur.execute("""
            CREATE TABLE IF NOT EXISTS fincco_codigos_recuperacion (
                id INT AUTO_INCREMENT PRIMARY KEY,
                usuario_id INT NOT NULL,
                email VARCHAR(160) NOT NULL,
                codigo_hash VARCHAR(255) NOT NULL,
                expira_en DATETIME NOT NULL,
                usado TINYINT(1) NOT NULL DEFAULT 0,
                intentos INT NOT NULL DEFAULT 0,
                creado_en DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                KEY idx_recup_email (email, usado, expira_en),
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
        agregar_columna_si_no_existe(
            cur,
            "fincco_reportes",
            "respuesta_leida",
            "TINYINT(1) NOT NULL DEFAULT 0",
        )
        agregar_columna_si_no_existe(
            cur,
            "fincco_reportes",
            "respondido_en",
            "VARCHAR(40) NULL",
        )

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


class ConfigurarPasswordReq(BaseModel):
    nueva_password: str
    password_actual: Optional[str] = None


class VerificarPasswordReq(BaseModel):
    password: str


class SolicitarRecuperacionReq(BaseModel):
    email: str


class ConfirmarRecuperacionReq(BaseModel):
    email: str
    codigo: str
    nueva_password: str


class SubirImagenProductoReq(BaseModel):
    producto_sync_uuid: str
    nombre_archivo: str = "imagen.jpg"
    mime_type: str = "image/jpeg"
    contenido_base64: str


class EliminarImagenProductoReq(BaseModel):
    producto_sync_uuid: str


class AdminPasswordUsuarioReq(BaseModel):
    usuario_id: int
    nueva_password: Optional[str] = None
    generar_temporal: bool = False
    es_temporal: bool = False


class AdminWhatsappReq(BaseModel):
    whatsapp_admin: str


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
    return {"status": "ok", "servicio": "Fincco SaaS API", "version": API_VERSION}


@app.get("/health")
def health():
    try:
        conn = get_conn()
        cur = conn.cursor()
        cur.execute("SELECT 1")
        cur.fetchone()
        cur.close()
        conn.close()
        return {"status": "healthy", "mysql": "conectado", "version": API_VERSION}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error MySQL: {str(e)}")


@app.get("/config/publica")
def obtener_config_publica():
    conn = get_conn()
    cur = conn.cursor(dictionary=True)
    try:
        wa = obtener_whatsapp_admin(cur)
        return {
            "whatsapp_admin": wa,
            "whatsapp_url": f"https://wa.me/{wa}",
        }
    finally:
        cur.close()
        conn.close()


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
                  (nombre, negocio, email, password_hash, es_admin, estado_suscripcion, vence_el,
                   google_sub, auth_provider, password_configurada, password_temporal, ultimo_notif_visto_id)
                VALUES (%s, %s, %s, %s, %s, 'prueba', %s, %s, 'google', 0, 0, 0)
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
            password_configurada = False
            password_temporal = False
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
            password_configurada = bool(user.get("password_configurada") or 0)
            password_temporal = bool(user.get("password_temporal") or 0)

            cur.execute("SELECT actualizado_en FROM fincco_respaldos WHERE usuario_id = %s", (user_id,))
            resp = cur.fetchone()
            ultimo_respaldo = resp["actualizado_en"] if resp else "Sin respaldo aún"

        alertas = contar_alertas_usuario(cur, user_id)
        whatsapp_admin = obtener_whatsapp_admin(cur)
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
                "password_configurada": password_configurada,
                "password_temporal": password_temporal,
                "whatsapp_admin": whatsapp_admin,
                "notificaciones_no_leidas": alertas["notificaciones_no_leidas"],
                "reportes_respondidos_no_leidos": alertas["reportes_respondidos_no_leidos"],
                "total_no_leidos": alertas["total_no_leidos"],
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
        alertas = contar_alertas_usuario(cur, user["id"])
        whatsapp_admin = obtener_whatsapp_admin(cur)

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
                "password_configurada": True,
                "password_temporal": bool(user.get("password_temporal") or 0),
                "whatsapp_admin": whatsapp_admin,
                "notificaciones_no_leidas": alertas["notificaciones_no_leidas"],
                "reportes_respondidos_no_leidos": alertas["reportes_respondidos_no_leidos"],
                "total_no_leidos": alertas["total_no_leidos"],
            },
        }
    finally:
        cur.close()
        conn.close()


# --- CONTRASEÑA ÚNICA (CUENTA + CLAVE DE ENCARGADO) ---
@app.post("/auth/password/configurar")
def configurar_password_usuario(
    req: ConfigurarPasswordReq,
    authorization: Optional[str] = Header(None),
):
    sesion = verificar_usuario(authorization)
    uid = sesion["usuario_id"]

    nueva = (req.nueva_password or "").strip()
    if len(nueva) < 4:
        raise HTTPException(
            status_code=400,
            detail="La contraseña debe tener al menos 4 caracteres.",
        )
    if len(nueva) > 64:
        raise HTTPException(
            status_code=400,
            detail="La contraseña no puede superar los 64 caracteres.",
        )

    conn = get_conn()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute(
            "SELECT password_hash, password_configurada FROM fincco_usuarios WHERE id = %s",
            (uid,),
        )
        row = cur.fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Usuario no encontrado.")

        ya_configurada = bool(row.get("password_configurada") or 0)
        if ya_configurada:
            actual = (req.password_actual or "").strip()
            if not actual:
                raise HTTPException(
                    status_code=400,
                    detail="Ingresa tu contraseña actual para poder cambiarla.",
                )
            if not verify_password(actual, row["password_hash"]):
                raise HTTPException(
                    status_code=403,
                    detail="La contraseña actual es incorrecta.",
                )

        ahora = datetime.now().strftime("%d/%m/%Y %H:%M")
        nuevo_hash = hash_password(nueva)
        cur.execute(
            """
            UPDATE fincco_usuarios
            SET password_hash = %s,
                password_configurada = 1,
                password_temporal = 0,
                password_actualizada_en = %s
            WHERE id = %s
            """,
            (nuevo_hash, ahora, uid),
        )
        cur.execute(
            "UPDATE fincco_codigos_recuperacion SET usado = 1 WHERE usuario_id = %s AND usado = 0",
            (uid,),
        )
        return {
            "ok": True,
            "password_configurada": True,
            "password_temporal": False,
            "password_actualizada_en": ahora,
        }
    finally:
        cur.close()
        conn.close()


@app.post("/auth/password/verificar")
def verificar_password_usuario(
    req: VerificarPasswordReq,
    authorization: Optional[str] = Header(None),
):
    sesion = verificar_usuario(authorization)
    uid = sesion["usuario_id"]
    clave = (req.password or "").strip()

    conn = get_conn()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute(
            "SELECT password_hash, password_configurada FROM fincco_usuarios WHERE id = %s",
            (uid,),
        )
        row = cur.fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Usuario no encontrado.")

        configurada = bool(row.get("password_configurada") or 0)
        if not configurada:
            return {
                "ok": True,
                "valida": False,
                "password_configurada": False,
                "detail": "Aún no has configurado tu contraseña de encargado.",
            }

        valida = bool(clave) and verify_password(clave, row["password_hash"])
        return {
            "ok": True,
            "valida": valida,
            "password_configurada": True,
            "detail": "" if valida else "Contraseña incorrecta.",
        }
    finally:
        cur.close()
        conn.close()


# --- RECUPERACIÓN DE CONTRASEÑA POR CÓDIGO DE CORREO ---
@app.post("/auth/password/recuperar/solicitar")
def solicitar_recuperacion_password(req: SolicitarRecuperacionReq):
    email = (req.email or "").strip().lower()
    if not email or "@" not in email or "." not in email.split("@")[-1]:
        raise HTTPException(
            status_code=400,
            detail="Ingresa un correo electrónico válido.",
        )

    if not SMTP_PASSWORD:
        raise HTTPException(
            status_code=503,
            detail="Falta configurar SMTP_PASSWORD en las variables de entorno de Render para enviar correos.",
        )

    mensaje_seguro = (
        f"Si el correo está registrado en Fincco, te enviamos una clave única desde {SMTP_FROM}. "
        "Revisa tu bandeja de entrada y spam."
    )

    conn = get_conn()
    cur = conn.cursor(dictionary=True)
    codigo_id = None
    try:
        cur.execute(
            "SELECT id, nombre, email FROM fincco_usuarios WHERE email = %s",
            (email,),
        )
        user = cur.fetchone()
        if not user:
            return {
                "ok": True,
                "mensaje": mensaje_seguro,
                "expira_minutos": RECUPERACION_EXPIRA_MINUTOS,
            }

        ahora_dt = datetime.now()
        cur.execute(
            """
            SELECT creado_en
            FROM fincco_codigos_recuperacion
            WHERE usuario_id = %s
            ORDER BY id DESC
            LIMIT 1
            """,
            (user["id"],),
        )
        ultimo = cur.fetchone()
        if ultimo and isinstance(ultimo.get("creado_en"), datetime):
            if (ahora_dt - ultimo["creado_en"]).total_seconds() < 60:
                raise HTTPException(
                    status_code=429,
                    detail="Espera un minuto antes de solicitar otra clave única.",
                )

        # Invalida códigos previos pendientes antes de generar uno nuevo
        cur.execute(
            "UPDATE fincco_codigos_recuperacion SET usado = 1 WHERE usuario_id = %s AND usado = 0",
            (user["id"],),
        )

        codigo = generar_codigo_recuperacion()
        codigo_hash = hash_password(codigo)
        expira_en = ahora_dt + timedelta(minutes=RECUPERACION_EXPIRA_MINUTOS)

        cur.execute(
            """
            INSERT INTO fincco_codigos_recuperacion
              (usuario_id, email, codigo_hash, expira_en, usado, intentos, creado_en)
            VALUES (%s, %s, %s, %s, 0, 0, %s)
            """,
            (user["id"], email, codigo_hash, expira_en, ahora_dt),
        )
        codigo_id = cur.lastrowid

        enviar_correo_recuperacion(email, user.get("nombre") or "Usuario", codigo)
        return {
            "ok": True,
            "mensaje": mensaje_seguro,
            "expira_minutos": RECUPERACION_EXPIRA_MINUTOS,
        }
    except HTTPException:
        if codigo_id is not None:
            try:
                cur.execute("DELETE FROM fincco_codigos_recuperacion WHERE id = %s", (codigo_id,))
            except Exception:
                pass
        raise
    except Exception as e:
        if codigo_id is not None:
            try:
                cur.execute("DELETE FROM fincco_codigos_recuperacion WHERE id = %s", (codigo_id,))
            except Exception:
                pass
        print(f"[Error SMTP recuperación]: {e}")
        raise HTTPException(
            status_code=502,
            detail="No se pudo enviar el correo de recuperación. Revisa SMTP_HOST, SMTP_PORT, SMTP_USER y SMTP_PASSWORD en Render.",
        )
    finally:
        cur.close()
        conn.close()


@app.post("/auth/password/recuperar/confirmar")
def confirmar_recuperacion_password(req: ConfirmarRecuperacionReq):
    email = (req.email or "").strip().lower()
    codigo = re.sub(r"\s+", "", req.codigo or "")
    nueva = (req.nueva_password or "").strip()

    if not email or "@" not in email:
        raise HTTPException(status_code=400, detail="Correo electrónico inválido.")
    if not codigo:
        raise HTTPException(status_code=400, detail="Ingresa la clave única que llegó a tu correo.")
    if len(nueva) < 4:
        raise HTTPException(
            status_code=400,
            detail="La nueva contraseña debe tener al menos 4 caracteres.",
        )
    if len(nueva) > 64:
        raise HTTPException(
            status_code=400,
            detail="La nueva contraseña no puede superar los 64 caracteres.",
        )

    conn = get_conn()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute("SELECT id FROM fincco_usuarios WHERE email = %s", (email,))
        user = cur.fetchone()
        if not user:
            raise HTTPException(status_code=400, detail="Clave única inválida o expirada.")

        cur.execute(
            """
            SELECT id, codigo_hash, expira_en, intentos
            FROM fincco_codigos_recuperacion
            WHERE usuario_id = %s AND usado = 0
            ORDER BY id DESC
            LIMIT 1
            """,
            (user["id"],),
        )
        reg = cur.fetchone()
        if not reg:
            raise HTTPException(
                status_code=400,
                detail="No hay ninguna clave única activa para este correo. Solicita una nueva.",
            )

        expira_en = reg.get("expira_en")
        if isinstance(expira_en, datetime) and expira_en < datetime.now():
            cur.execute(
                "UPDATE fincco_codigos_recuperacion SET usado = 1 WHERE id = %s",
                (reg["id"],),
            )
            raise HTTPException(
                status_code=400,
                detail="La clave única expiró. Solicita una nueva.",
            )

        intentos = int(reg.get("intentos") or 0)
        if intentos >= 5:
            cur.execute(
                "UPDATE fincco_codigos_recuperacion SET usado = 1 WHERE id = %s",
                (reg["id"],),
            )
            raise HTTPException(
                status_code=429,
                detail="Demasiados intentos incorrectos. Solicita una nueva clave única.",
            )

        if not verify_password(codigo, reg["codigo_hash"]):
            nuevo_intento = intentos + 1
            if nuevo_intento >= 5:
                cur.execute(
                    "UPDATE fincco_codigos_recuperacion SET intentos = %s, usado = 1 WHERE id = %s",
                    (nuevo_intento, reg["id"]),
                )
                raise HTTPException(
                    status_code=429,
                    detail="Demasiados intentos incorrectos. Solicita una nueva clave única.",
                )
            cur.execute(
                "UPDATE fincco_codigos_recuperacion SET intentos = %s WHERE id = %s",
                (nuevo_intento, reg["id"]),
            )
            raise HTTPException(status_code=400, detail="Clave única incorrecta.")

        ahora = datetime.now().strftime("%d/%m/%Y %H:%M")
        nuevo_hash = hash_password(nueva)
        cur.execute(
            """
            UPDATE fincco_usuarios
            SET password_hash = %s,
                password_configurada = 1,
                password_temporal = 0,
                password_actualizada_en = %s
            WHERE id = %s
            """,
            (nuevo_hash, ahora, user["id"]),
        )
        cur.execute(
            "UPDATE fincco_codigos_recuperacion SET usado = 1 WHERE usuario_id = %s AND usado = 0",
            (user["id"],),
        )
        cur.execute(
            """
            INSERT INTO fincco_notificaciones (usuario_id, titulo, mensaje, creado_en)
            VALUES (%s, %s, %s, %s)
            """,
            (
                user["id"],
                "Contraseña restablecida",
                "Tu contraseña se actualizó con éxito usando una clave única enviada a tu correo. La contraseña anterior quedó deshabilitada.",
                ahora,
            ),
        )
        return {
            "ok": True,
            "mensaje": "Contraseña actualizada correctamente.",
            "password_configurada": True,
            "password_temporal": False,
            "password_actualizada_en": ahora,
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
            """
            SELECT id, es_admin, estado_suscripcion, vence_el,
                   password_configurada, password_temporal
            FROM fincco_usuarios
            WHERE id = %s
            """,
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

        alertas = contar_alertas_usuario(cur, usuario_id)
        whatsapp_admin = obtener_whatsapp_admin(cur)

        return {
            "id": user["id"],
            "es_admin": bool(user["es_admin"]),
            "estado_suscripcion": estado,
            "vence_el": vence_dt.strftime("%Y-%m-%d"),
            "password_configurada": bool(user.get("password_configurada") or 0),
            "password_temporal": bool(user.get("password_temporal") or 0),
            "whatsapp_admin": whatsapp_admin,
            "notificaciones_no_leidas": alertas["notificaciones_no_leidas"],
            "reportes_respondidos_no_leidos": alertas["reportes_respondidos_no_leidos"],
            "total_no_leidos": alertas["total_no_leidos"],
        }
    finally:
        cur.close()
        conn.close()


# --- IMÁGENES DE PRODUCTOS EN LA NUBE (MYSQL POR CUENTA) ---
@app.post("/productos/imagen/subir")
def subir_imagen_producto(
    req: SubirImagenProductoReq,
    authorization: Optional[str] = Header(None),
):
    sesion = verificar_usuario(authorization)
    uid = sesion["usuario_id"]
    sync_uuid = _validar_sync_uuid(req.producto_sync_uuid)

    raw_b64 = (req.contenido_base64 or "").strip()
    if not raw_b64:
        raise HTTPException(status_code=400, detail="La imagen está vacía.")
    if "," in raw_b64 and raw_b64.lower().startswith("data:"):
        raw_b64 = raw_b64.split(",", 1)[1]
    raw_b64 = re.sub(r"\s+", "", raw_b64)

    try:
        img_bytes = base64.b64decode(raw_b64, validate=True)
    except (binascii.Error, ValueError):
        raise HTTPException(status_code=400, detail="Contenido Base64 de imagen inválido.")

    if not img_bytes:
        raise HTTPException(status_code=400, detail="La imagen está vacía.")
    if len(img_bytes) > MAX_IMAGEN_BYTES:
        mb_max = round(MAX_IMAGEN_BYTES / (1024 * 1024), 1)
        raise HTTPException(
            status_code=413,
            detail=f"La imagen supera el tamaño máximo permitido ({mb_max} MB).",
        )

    mime_real, ext = _detectar_imagen(img_bytes)
    nombre_limpio = os.path.basename((req.nombre_archivo or "").strip()) or f"producto{ext}"
    nombre_limpio = nombre_limpio[:180]
    sha256_hex = hashlib.sha256(img_bytes).hexdigest()
    ahora_ms = int(time.time() * 1000)

    conn = get_conn()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            INSERT INTO fincco_producto_imagenes
              (usuario_id, producto_sync_uuid, nombre_archivo, mime_type, contenido, tamano_bytes, sha256, actualizado_en_ms)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            ON DUPLICATE KEY UPDATE
              nombre_archivo = VALUES(nombre_archivo),
              mime_type = VALUES(mime_type),
              contenido = VALUES(contenido),
              tamano_bytes = VALUES(tamano_bytes),
              sha256 = VALUES(sha256),
              actualizado_en_ms = VALUES(actualizado_en_ms)
            """,
            (uid, sync_uuid, nombre_limpio, mime_real, img_bytes, len(img_bytes), sha256_hex, ahora_ms),
        )
    finally:
        cur.close()
        conn.close()

    ruta_relativa = _construir_ruta_imagen(uid, sync_uuid, sha256_hex)
    return {
        "ok": True,
        "usuario_id": uid,
        "producto_sync_uuid": sync_uuid,
        "imagen_url": ruta_relativa,
        "url_completa": f"{RENDER_PUBLIC_URL}{ruta_relativa}",
        "mime_type": mime_real,
        "tamano_bytes": len(img_bytes),
        "sha256": sha256_hex,
        "actualizado_en_ms": ahora_ms,
    }


@app.post("/productos/imagen/eliminar")
def eliminar_imagen_producto(
    req: EliminarImagenProductoReq,
    authorization: Optional[str] = Header(None),
):
    sesion = verificar_usuario(authorization)
    uid = sesion["usuario_id"]
    sync_uuid = _validar_sync_uuid(req.producto_sync_uuid)

    conn = get_conn()
    cur = conn.cursor()
    try:
        cur.execute(
            "DELETE FROM fincco_producto_imagenes WHERE usuario_id = %s AND producto_sync_uuid = %s",
            (uid, sync_uuid),
        )
        eliminada = cur.rowcount > 0
        return {
            "ok": True,
            "producto_sync_uuid": sync_uuid,
            "eliminada": eliminada,
        }
    finally:
        cur.close()
        conn.close()


@app.get("/media/productos/{usuario_id}/{producto_sync_uuid}")
def obtener_imagen_producto(
    usuario_id: int,
    producto_sync_uuid: str,
    v: str = Query(default=""),
    sig: str = Query(default=""),
    if_none_match: Optional[str] = Header(None),
):
    sync_uuid = _validar_sync_uuid(producto_sync_uuid)
    v_limpia = (v or "").strip()
    sig_limpia = (sig or "").strip()
    if not v_limpia or not sig_limpia:
        raise HTTPException(status_code=403, detail="Enlace de imagen inválido.")

    sig_esperada = _firmar_url_imagen(usuario_id, sync_uuid, v_limpia)
    if not hmac.compare_digest(sig_limpia, sig_esperada):
        raise HTTPException(status_code=403, detail="Firma de imagen inválida.")

    conn = get_conn()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute(
            """
            SELECT mime_type, contenido, sha256
            FROM fincco_producto_imagenes
            WHERE usuario_id = %s AND producto_sync_uuid = %s
            """,
            (usuario_id, sync_uuid),
        )
        row = cur.fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Imagen no encontrada.")

        sha256_hex = str(row["sha256"])
        etag = f'"{sha256_hex}"'
        if if_none_match and if_none_match.strip() in (etag, sha256_hex):
            return Response(status_code=304, headers={"ETag": etag})

        cache_control = (
            "public, max-age=31536000, immutable"
            if sha256_hex.startswith(v_limpia)
            else "public, max-age=300"
        )
        contenido = bytes(row["contenido"])
        return Response(
            content=contenido,
            media_type=str(row["mime_type"] or "image/jpeg"),
            headers={
                "ETag": etag,
                "Cache-Control": cache_control,
                "Content-Disposition": "inline",
                "X-Content-Type-Options": "nosniff",
            },
        )
    finally:
        cur.close()
        conn.close()


# --- SINCRONIZACIÓN MULTI-DISPOSITIVO ---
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
    asunto = req.asunto.strip()
    mensaje = req.mensaje.strip()
    if not asunto or not mensaje:
        raise HTTPException(status_code=400, detail="Escribe el asunto y el mensaje.")

    conn = get_conn()
    cur = conn.cursor()
    try:
        ahora = datetime.now().strftime("%d/%m/%Y %H:%M")
        cur.execute(
            "INSERT INTO fincco_reportes (usuario_id, asunto, mensaje, creado_en, respuesta_leida) VALUES (%s, %s, %s, %s, 0)",
            (req.usuario_id, asunto, mensaje, ahora),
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
        alertas = contar_alertas_usuario(cur, usuario_id)
        ultimo_visto = alertas["ultimo_notif_visto_id"]

        cur.execute(
            "SELECT * FROM fincco_notificaciones WHERE usuario_id IS NULL OR usuario_id = %s ORDER BY id DESC LIMIT 30",
            (usuario_id,),
        )
        notificaciones = cur.fetchall()
        for n in notificaciones:
            n["no_leida"] = int(n["id"]) > ultimo_visto

        whatsapp_admin = obtener_whatsapp_admin(cur)
        return {
            "notificaciones": notificaciones,
            "ultimo_notif_visto_id": ultimo_visto,
            "no_leidas": alertas["notificaciones_no_leidas"],
            "reportes_respondidos_no_leidos": alertas["reportes_respondidos_no_leidos"],
            "total_no_leidos": alertas["total_no_leidos"],
            "whatsapp_admin": whatsapp_admin,
        }
    finally:
        cur.close()
        conn.close()


@app.post("/notificaciones/marcar-leidas")
def marcar_notificaciones_leidas(authorization: Optional[str] = Header(None)):
    sesion = verificar_usuario(authorization)
    uid = sesion["usuario_id"]

    conn = get_conn()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute(
            """
            SELECT COALESCE(MAX(id), 0) AS max_id
            FROM fincco_notificaciones
            WHERE usuario_id IS NULL OR usuario_id = %s
            """,
            (uid,),
        )
        max_id = int(cur.fetchone()["max_id"] or 0)

        cur.execute(
            """
            UPDATE fincco_usuarios
            SET ultimo_notif_visto_id = GREATEST(COALESCE(ultimo_notif_visto_id, 0), %s)
            WHERE id = %s
            """,
            (max_id, uid),
        )
        cur.execute(
            """
            UPDATE fincco_reportes
            SET respuesta_leida = 1
            WHERE usuario_id = %s
              AND respuesta_admin IS NOT NULL
              AND TRIM(respuesta_admin) != ''
            """,
            (uid,),
        )

        return {
            "ok": True,
            "ultimo_notif_visto_id": max_id,
            "notificaciones_no_leidas": 0,
            "reportes_respondidos_no_leidos": 0,
            "total_no_leidos": 0,
        }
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
                   u.auth_provider, u.password_configurada, u.password_temporal, u.password_actualizada_en,
                   r.actualizado_en AS ultimo_respaldo
            FROM fincco_usuarios u
            LEFT JOIN fincco_respaldos r ON r.usuario_id = u.id
            ORDER BY u.id DESC
        """)
        usuarios = cur.fetchall()
        for u in usuarios:
            if isinstance(u["vence_el"], datetime):
                u["vence_el"] = u["vence_el"].strftime("%Y-%m-%d")
            u["es_admin"] = bool(u["es_admin"])
            u["password_configurada"] = bool(u.get("password_configurada") or 0)
            u["password_temporal"] = bool(u.get("password_temporal") or 0)
            u["password_actualizada_en"] = u.get("password_actualizada_en") or ""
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

        whatsapp_admin = obtener_whatsapp_admin(cur)
        activos = sum(1 for u in usuarios if u["estado_suscripcion"] in ("activo", "prueba"))
        vencidos = sum(1 for u in usuarios if u["estado_suscripcion"] == "vencido")

        return {
            "kpis": {
                "total_clientes": len(usuarios),
                "activos": activos,
                "vencidos": vencidos,
                "ingresos_totales": ingresos,
            },
            "whatsapp_admin": whatsapp_admin,
            "config": {
                "whatsapp_admin": whatsapp_admin,
                "whatsapp_url": f"https://wa.me/{whatsapp_admin}",
            },
            "usuarios": usuarios,
            "reportes": reportes,
        }
    finally:
        cur.close()
        conn.close()


@app.post("/admin/config/whatsapp")
def admin_actualizar_whatsapp(
    req: AdminWhatsappReq,
    authorization: Optional[str] = Header(None),
):
    verificar_admin(authorization)
    limpio = normalizar_whatsapp(req.whatsapp_admin)
    if len(limpio) < 10 or len(limpio) > 15:
        raise HTTPException(
            status_code=400,
            detail="Ingresa un número válido de WhatsApp (10 dígitos para México o de 10 a 15 con código de país).",
        )

    ahora = datetime.now().strftime("%d/%m/%Y %H:%M")
    conn = get_conn()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            INSERT INTO fincco_config_global (clave, valor, actualizado_en)
            VALUES ('whatsapp_admin', %s, %s)
            ON DUPLICATE KEY UPDATE valor = VALUES(valor), actualizado_en = VALUES(actualizado_en)
            """,
            (limpio, ahora),
        )
        return {
            "ok": True,
            "whatsapp_admin": limpio,
            "whatsapp_url": f"https://wa.me/{limpio}",
            "actualizado_en": ahora,
        }
    finally:
        cur.close()
        conn.close()


@app.post("/admin/usuario/password")
def admin_restablecer_password_usuario(
    req: AdminPasswordUsuarioReq,
    authorization: Optional[str] = Header(None),
):
    verificar_admin(authorization)
    manual = (req.nueva_password or "").strip()
    es_generada = req.generar_temporal or not manual

    if es_generada:
        pwd_final = generar_password_temporal(8)
        es_temp = True
    else:
        if len(manual) < 4:
            raise HTTPException(
                status_code=400,
                detail="La nueva contraseña debe tener al menos 4 caracteres.",
            )
        if len(manual) > 64:
            raise HTTPException(
                status_code=400,
                detail="La nueva contraseña no puede superar los 64 caracteres.",
            )
        pwd_final = manual
        es_temp = bool(req.es_temporal)

    conn = get_conn()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute(
            "SELECT id, email FROM fincco_usuarios WHERE id = %s",
            (req.usuario_id,),
        )
        user = cur.fetchone()
        if not user:
            raise HTTPException(status_code=404, detail="Usuario no encontrado.")

        ahora = datetime.now().strftime("%d/%m/%Y %H:%M")
        nuevo_hash = hash_password(pwd_final)
        cur.execute(
            """
            UPDATE fincco_usuarios
            SET password_hash = %s,
                password_configurada = 1,
                password_temporal = %s,
                password_actualizada_en = %s
            WHERE id = %s
            """,
            (nuevo_hash, 1 if es_temp else 0, ahora, req.usuario_id),
        )
        cur.execute(
            "UPDATE fincco_codigos_recuperacion SET usado = 1 WHERE usuario_id = %s AND usado = 0",
            (req.usuario_id,),
        )
        cur.execute(
            """
            INSERT INTO fincco_notificaciones (usuario_id, titulo, mensaje, creado_en)
            VALUES (%s, %s, %s, %s)
            """,
            (
                req.usuario_id,
                "Contraseña / clave de encargado actualizada",
                "El administrador actualizó tu contraseña de encargado. Si solicitaste el cambio, utiliza la nueva clave asignada para modificar Almacén o eliminar registros del Historial.",
                ahora,
            ),
        )
        return {
            "ok": True,
            "usuario_id": req.usuario_id,
            "password_asignada": pwd_final,
            "generada": es_generada,
            "password_configurada": True,
            "password_temporal": es_temp,
            "password_actualizada_en": ahora,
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

        cur.execute("DELETE FROM fincco_producto_imagenes WHERE usuario_id = %s", (req.usuario_id,))
        cur.execute("DELETE FROM fincco_codigos_recuperacion WHERE usuario_id = %s", (req.usuario_id,))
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
    respuesta = req.respuesta_admin.strip()
    if not respuesta:
        raise HTTPException(status_code=400, detail="La respuesta no puede estar vacía.")

    conn = get_conn()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute(
            "SELECT id, usuario_id, asunto FROM fincco_reportes WHERE id = %s",
            (req.reporte_id,),
        )
        rep = cur.fetchone()
        if not rep:
            raise HTTPException(status_code=404, detail="Reporte no encontrado.")

        ahora = datetime.now().strftime("%d/%m/%Y %H:%M")
        cur.execute(
            """
            UPDATE fincco_reportes
            SET respuesta_admin = %s,
                estado = 'resuelto',
                respuesta_leida = 0,
                respondido_en = %s
            WHERE id = %s
            """,
            (respuesta, ahora, req.reporte_id),
        )
        cur.execute(
            """
            INSERT INTO fincco_notificaciones (usuario_id, titulo, mensaje, creado_en)
            VALUES (%s, %s, %s, %s)
            """,
            (
                rep["usuario_id"],
                f"Respuesta a tu reporte: {str(rep['asunto'])[:120]}",
                respuesta,
                ahora,
            ),
        )
        return {"ok": True}
    finally:
        cur.close()
        conn.close()


@app.post("/admin/notificaciones/enviar")
def admin_enviar_notificacion(req: NotificacionAdminReq, authorization: Optional[str] = Header(None)):
    verificar_admin(authorization)
    titulo = req.titulo.strip()
    mensaje = req.mensaje.strip()
    if not titulo or not mensaje:
        raise HTTPException(status_code=400, detail="El título y el mensaje son obligatorios.")

    destino_id = None if not req.usuario_id else req.usuario_id
    conn = get_conn()
    cur = conn.cursor()
    try:
        ahora = datetime.now().strftime("%d/%m/%Y %H:%M")
        cur.execute(
            "INSERT INTO fincco_notificaciones (usuario_id, titulo, mensaje, creado_en) VALUES (%s, %s, %s, %s)",
            (destino_id, titulo, mensaje, ahora),
        )
        return {"ok": True}
    finally:
        cur.close()
        conn.close()