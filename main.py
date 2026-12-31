import asyncio
import base64
import binascii
from contextlib import asynccontextmanager, contextmanager
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from email.message import EmailMessage
import hashlib
import hmac
import html
import json
import math
import os
import re
import secrets
import smtplib
import ssl
import time
from typing import Any, Dict, List, Optional, Tuple
import unicodedata
from urllib.parse import urlparse
import requests
from fastapi import FastAPI, Header, HTTPException, Query, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

from database import get_conn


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


def _env_float(name: str, default: float) -> float:
    raw = _env_str(name)
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def _env_bool(name: str, default: bool = False) -> bool:
    raw = _env_str(name)
    if not raw:
        return default
    return raw.lower() in ("1", "true", "yes", "on", "si", "sí")


API_VERSION = "2.5.0"
PULL_OVERLAP_MS = 2000
MAX_TARIFA_ENVIO_CENTAVOS = 100_000_000  # $1,000,000.00 MXN

MP_ACCESS_TOKEN = _env_str("MERCADOPAGO_ACCESS_TOKEN", "")
PRECIO_SUSCRIPCION_MXN = _env_float("PRECIO_SUSCRIPCION_MXN", 199.0)
# Esta clave NUNCA va en el APK; solo vive en las variables de entorno de Render
SERVER_SESSION_SECRET = _env_str("ADMIN_SECRET_KEY", "CAMBIA_ESTA_CLAVE_EN_RENDER_2026")
RENDER_PUBLIC_URL = _env_str("RENDER_EXTERNAL_URL", "https://fincco-api.onrender.com").rstrip("/")
DEFAULT_WHATSAPP_ADMIN = _env_str("DEFAULT_WHATSAPP_ADMIN", "524438744587")

# Configura REQUIRE_STRICT_AUTH=1 en Render en cuanto tu APK envíe Authorization: Bearer
# en /usuario/estado, /respaldo/*, /pagos/crear-preferencia, /reportes/* y /notificaciones/{id}.
REQUIRE_STRICT_AUTH = _env_bool("REQUIRE_STRICT_AUTH", False)

# Configuración SMTP para recuperación de contraseña (respaldo local o planes de pago)
SMTP_HOST = _env_str("SMTP_HOST", "smtp.gmail.com")
SMTP_PORT = _env_int("SMTP_PORT", 587)
SMTP_USER = _env_str("SMTP_USER", "fincco26@gmail.com")
SMTP_PASSWORD = (os.getenv("SMTP_PASSWORD") or "").replace(" ", "").strip()
SMTP_FROM = _env_str("SMTP_FROM", SMTP_USER)
RECUPERACION_EXPIRA_MINUTOS = max(5, _env_int("RECUPERACION_EXPIRA_MINUTOS", 15))

# Envío por API HTTPS de Brevo (puerto 443; evita el bloqueo SMTP en Render gratuito)
BREVO_API_KEY = _env_str("BREVO_API_KEY", "")
BREVO_SENDER_EMAIL = _env_str("BREVO_SENDER_EMAIL", "fincco26@gmail.com").lower()
BREVO_SENDER_NAME = _env_str("BREVO_SENDER_NAME", "Fincco")

MAX_IMAGEN_BYTES = max(256 * 1024, _env_int("MAX_IMAGEN_BYTES", 5 * 1024 * 1024))
MAX_RESPALDO_BYTES = max(1024 * 1024, _env_int("MAX_RESPALDO_BYTES", 25 * 1024 * 1024))

# CORS configurable desde Render (ej. "https://tu-panel.com,https://admin.fincco.com")
CORS_ORIGINS = [
    o.strip() for o in _env_str("CORS_ORIGINS", "*").split(",") if o.strip()
] or ["*"]

# Correos admin con permiso para entrar por correo/contraseña
ADMIN_EMAILS = {
    e.strip().lower()
    for e in _env_str("ADMIN_EMAILS", "admin@fincco.com,tony@fincco.com").split(",")
    if e.strip()
}

# Client ID(s) de OAuth de Google (separados por coma si hay varios: Web, Android, iOS)
GOOGLE_CLIENT_IDS = {
    c.strip()
    for c in _env_str("GOOGLE_CLIENT_IDS", _env_str("GOOGLE_CLIENT_ID", "")).split(",")
    if c.strip()
}

# OAuth 2.0 tipo "Aplicación de escritorio" para Windows (solo viven en Render)
GOOGLE_DESKTOP_CLIENT_ID = _env_str("GOOGLE_DESKTOP_CLIENT_ID", "")
GOOGLE_DESKTOP_CLIENT_SECRET = _env_str("GOOGLE_DESKTOP_CLIENT_SECRET", "")

TABLAS_SYNC_PERMITIDAS = {
    "almacen",
    "compras_insumos",
    "movimientos_inventario",
    "productos_venta",
    "producto_ingredientes",
    "combo_items",
    "ventas",
    "venta_detalles",
    "ordenes",
    "orden_detalles",
    "gastos",
    "gastos_fijos",
    "cierres_caja",
}

ESTADOS_SUSCRIPCION_VALIDOS = {
    "prueba",
    "activo",
    "vencido",
    "suspendido",
    "cancelado",
    "inactivo",
    "pendiente",
}

EMAIL_REGEX = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _email_esta_configurado() -> bool:
    return bool(BREVO_API_KEY or (SMTP_USER and SMTP_PASSWORD))


@contextmanager
def db_cursor(dictionary: bool = False):
    """Abre conexión/cursor MySQL, hace commit al terminar y rollback ante errores no controlados."""
    conn = get_conn()
    cur = None
    try:
        cur = conn.cursor(dictionary=dictionary)
        yield conn, cur
        conn.commit()
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
        raise
    finally:
        if cur is not None:
            try:
                cur.close()
            except Exception:
                pass
        try:
            conn.close()
        except Exception:
            pass


def _safe_int(val: Any, default: int) -> int:
    if val is None or isinstance(val, bool):
        return default
    if isinstance(val, int):
        return val if val > 0 else default
    try:
        raw = str(val).strip().replace(",", ".")
        if not raw:
            return default
        if re.fullmatch(r"-?\d+", raw):
            num = int(raw)
        else:
            num_f = float(raw)
            if not math.isfinite(num_f):
                return default
            num = int(round(num_f))
        return num if num > 0 else default
    except (ValueError, TypeError, OverflowError):
        return default


def _safe_int_signed(val: Any, default: int = 0) -> int:
    if val is None or isinstance(val, bool):
        return default
    if isinstance(val, int):
        return val
    try:
        raw = str(val).strip().replace(",", ".")
        if not raw:
            return default
        if re.fullmatch(r"-?\d+", raw):
            return int(raw)
        num_f = float(raw)
        if not math.isfinite(num_f):
            return default
        return int(round(num_f))
    except (ValueError, TypeError, OverflowError):
        return default


def _safe_float(val: Any, default: float = 0.0) -> float:
    if val is None or isinstance(val, bool):
        return default
    try:
        if isinstance(val, str):
            val = val.strip().replace(",", ".")
        num = float(val)
        return num if math.isfinite(num) else default
    except (ValueError, TypeError, OverflowError):
        return default


def _a_centavos(val: float) -> int:
    if not math.isfinite(val):
        return 0
    try:
        dec = Decimal(str(val)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        return int(dec * 100)
    except (InvalidOperation, ValueError, OverflowError):
        return 0


def _leer_centavos_sync(row: Dict[str, Any], col_cent: str, col_double: str) -> int:
    raw_double = _safe_float(row.get(col_double), 0.0)
    has_cent = col_cent in row and row.get(col_cent) is not None
    if has_cent:
        raw_cent = _safe_int_signed(row.get(col_cent), 0)
        if raw_cent != 0 or raw_double == 0.0:
            return raw_cent
    return _a_centavos(raw_double)


def _parsear_tarifa_envio_centavos(raw_cent: Any, raw_double: Any) -> int:
    trae_cent = raw_cent is not None and str(raw_cent).strip() != ""
    trae_double = raw_double is not None and str(raw_double).strip() != ""

    if trae_cent:
        val_cent = _safe_int_signed(raw_cent, -1)
        if val_cent < 0:
            raise HTTPException(
                status_code=400,
                detail="La tarifa de envío no puede ser negativa.",
            )
        if val_cent > MAX_TARIFA_ENVIO_CENTAVOS:
            raise HTTPException(
                status_code=400,
                detail="La tarifa de envío supera el límite permitido.",
            )
        if val_cent == 0 and trae_double:
            val_d = _safe_float(raw_double, -1.0)
            if not math.isfinite(val_d) or val_d < 0:
                raise HTTPException(
                    status_code=400,
                    detail="La tarifa de envío debe ser un monto válido mayor o igual a 0.",
                )
            if val_d > 0:
                cent_from_d = _a_centavos(val_d)
                if cent_from_d > MAX_TARIFA_ENVIO_CENTAVOS:
                    raise HTTPException(
                        status_code=400,
                        detail="La tarifa de envío supera el límite permitido.",
                    )
                return cent_from_d
        return val_cent

    if trae_double:
        val_d = _safe_float(raw_double, -1.0)
        if not math.isfinite(val_d) or val_d < 0:
            raise HTTPException(
                status_code=400,
                detail="La tarifa de envío debe ser un monto válido mayor o igual a 0.",
            )
        cent_from_d = _a_centavos(val_d)
        if cent_from_d > MAX_TARIFA_ENVIO_CENTAVOS:
            raise HTTPException(
                status_code=400,
                detail="La tarifa de envío supera el límite permitido.",
            )
        return cent_from_d

    return 0


def _normalizar_texto(raw: str) -> str:
    sin_acentos = "".join(
        ch for ch in unicodedata.normalize("NFKD", raw or "")
        if not unicodedata.combining(ch)
    )
    return sin_acentos.lower().strip()


def _es_gasto_fijo_unico(frecuencia: str) -> bool:
    return "unic" in _normalizar_texto(frecuencia)


def _equivalente_mensual_gasto_fijo(monto: float, frecuencia: str) -> float:
    f = _normalizar_texto(frecuencia)
    if not f or "mensual" in f or f == "mes" or "cada mes" in f:
        return monto
    if "diar" in f:
        return monto * 30.0
    if "seman" in f:
        return monto * (52.0 / 12.0)
    if "quinc" in f:
        return monto * 2.0
    if "bimest" in f:
        return monto / 2.0
    if "anual" in f or f == "ano":
        return monto / 12.0
    if "unic" in f:
        return 0.0
    return monto


def _sanitizar_json_valor(val: Any) -> Any:
    if isinstance(val, float):
        return val if math.isfinite(val) else None
    if isinstance(val, dict):
        return {str(k): _sanitizar_json_valor(v) for k, v in val.items()}
    if isinstance(val, list):
        return [_sanitizar_json_valor(item) for item in val]
    return val


def _es_url_imagen_valida(raw: str) -> bool:
    lower = (raw or "").strip().lower()
    return (
        lower.startswith("http://")
        or lower.startswith("https://")
        or lower.startswith("/media/")
    )


def _normalizar_gasto_fijo_sync(registro: Dict[str, Any]) -> None:
    if "concepto" in registro and registro.get("concepto") is not None:
        concepto = str(registro["concepto"]).strip()
        registro["concepto"] = concepto if concepto else "Gasto fijo"
    if "categoria" in registro and registro.get("categoria") is not None:
        registro["categoria"] = str(registro["categoria"]).strip() or "Otro"
    if "nota" in registro and registro.get("nota") is not None:
        registro["nota"] = str(registro["nota"]).strip()
    if "notas" in registro and registro.get("notas") is not None:
        registro["notas"] = str(registro["notas"]).strip()
    if "activo" in registro and registro.get("activo") is not None:
        registro["activo"] = _safe_bool_flag(registro.get("activo"))

    if "dia_pago" in registro:
        raw_dia = registro.get("dia_pago")
        if raw_dia is None or str(raw_dia).strip() == "":
            registro["dia_pago"] = None
        else:
            dia = _safe_int_signed(raw_dia, -1)
            registro["dia_pago"] = dia if 1 <= dia <= 31 else None

    trae_frec = (
        "frecuencia" in registro
        and registro.get("frecuencia") is not None
        and str(registro["frecuencia"]).strip() != ""
    )
    frec = str(registro["frecuencia"]).strip() if trae_frec else ""
    if trae_frec:
        registro["frecuencia"] = frec

    trae_base = (
        ("monto_centavos" in registro and registro.get("monto_centavos") is not None)
        or ("monto" in registro and registro.get("monto") is not None)
    )
    trae_mensual = (
        ("monto_mensual_centavos" in registro and registro.get("monto_mensual_centavos") is not None)
        or ("monto_mensual" in registro and registro.get("monto_mensual") is not None)
    )

    if trae_frec and _es_gasto_fijo_unico(frec):
        registro["monto_mensual_centavos"] = 0
        registro["monto_mensual"] = 0.0
        if trae_base:
            base_cent = _leer_centavos_sync(registro, "monto_centavos", "monto")
            registro["monto_centavos"] = max(0, base_cent)
            registro["monto"] = max(0, base_cent) / 100.0
        return

    if trae_base:
        base_cent = _leer_centavos_sync(registro, "monto_centavos", "monto")
        if base_cent > 0:
            base_val = base_cent / 100.0
            registro["monto_centavos"] = base_cent
            registro["monto"] = base_val
            if trae_frec:
                eq_cent = _a_centavos(_equivalente_mensual_gasto_fijo(base_val, frec))
                registro["monto_mensual_centavos"] = eq_cent
                registro["monto_mensual"] = eq_cent / 100.0
            elif trae_mensual:
                eq_cent = max(0, _leer_centavos_sync(registro, "monto_mensual_centavos", "monto_mensual"))
                registro["monto_mensual_centavos"] = eq_cent
                registro["monto_mensual"] = eq_cent / 100.0
        elif trae_mensual:
            eq_cent = max(0, _leer_centavos_sync(registro, "monto_mensual_centavos", "monto_mensual"))
            if eq_cent > 0:
                # Cliente legacy envió monto=0 junto con monto_mensual>0: conserva monto_mensual sin pisar base
                registro["monto_mensual_centavos"] = eq_cent
                registro["monto_mensual"] = eq_cent / 100.0
                registro.pop("monto", None)
                registro.pop("monto_centavos", None)
            else:
                registro["monto_centavos"] = 0
                registro["monto"] = 0.0
                registro["monto_mensual_centavos"] = 0
                registro["monto_mensual"] = 0.0
        else:
            registro["monto_centavos"] = 0
            registro["monto"] = 0.0
        return

    # Cliente/registro legacy sin `monto` ni `monto_centavos`: NO inventar esas columnas ni `frecuencia`
    if trae_mensual:
        eq_cent = max(0, _leer_centavos_sync(registro, "monto_mensual_centavos", "monto_mensual"))
        registro["monto_mensual_centavos"] = eq_cent
        registro["monto_mensual"] = eq_cent / 100.0


def _normalizar_registro_sync(tabla: str, registro: Dict[str, Any]) -> None:
    if tabla == "productos_venta":
        registro.pop("imagen_pendiente_sync", None)
        if "imagen_path" in registro:
            path_val = str(registro.get("imagen_path") or "").strip()
            if path_val and not _es_url_imagen_valida(path_val):
                registro.pop("imagen_path", None)
            elif not path_val:
                registro["imagen_path"] = ""
        if "es_combo" in registro and registro.get("es_combo") is not None:
            registro["es_combo"] = _safe_bool_flag(registro.get("es_combo"))
    elif tabla == "combo_items":
        if "cantidad" in registro and registro.get("cantidad") is not None:
            registro["cantidad"] = max(0.0, _safe_float(registro.get("cantidad"), 0.0))
        for uuid_col in ("combo_sync_uuid", "producto_sync_uuid"):
            if uuid_col in registro and registro.get(uuid_col) is not None:
                registro[uuid_col] = str(registro[uuid_col]).strip()[:64]
    elif tabla == "almacen":
        if "stock_minimo" in registro:
            raw_min = registro.get("stock_minimo")
            if raw_min is None or str(raw_min).strip() == "":
                registro["stock_minimo"] = None
            else:
                parsed_min = _safe_float(raw_min, -1.0)
                registro["stock_minimo"] = parsed_min if parsed_min > 0 else None
    elif tabla == "gastos_fijos":
        _normalizar_gasto_fijo_sync(registro)
    elif tabla in ("ordenes", "ventas"):
        if "tipo_entrega" in registro and registro.get("tipo_entrega") is not None:
            registro["tipo_entrega"] = str(registro["tipo_entrega"]).strip().lower()
        trae_envio_cent = (
            "costo_envio_centavos" in registro
            and registro.get("costo_envio_centavos") is not None
            and str(registro.get("costo_envio_centavos")).strip() != ""
        )
        trae_envio_double = (
            "costo_envio" in registro
            and registro.get("costo_envio") is not None
            and str(registro.get("costo_envio")).strip() != ""
        )
        if trae_envio_cent or trae_envio_double:
            envio_cent = max(
                0,
                _leer_centavos_sync(registro, "costo_envio_centavos", "costo_envio"),
            )
            registro["costo_envio_centavos"] = envio_cent
            registro["costo_envio"] = envio_cent / 100.0


def _safe_bool_flag(val: Any) -> int:
    if isinstance(val, bool):
        return 1 if val else 0
    if isinstance(val, int):
        return 1 if val == 1 else 0
    if isinstance(val, float):
        return 1 if math.isfinite(val) and int(val) == 1 else 0
    if isinstance(val, str):
        return 1 if val.strip().lower() in ("1", "true", "yes", "si", "sí") else 0
    return 0


def _es_duplicate_entry(exc: Exception) -> bool:
    return getattr(exc, "errno", None) == 1062 or "duplicate entry" in str(exc).lower()


def _validar_email(raw: str) -> str:
    email = (raw or "").strip().lower()
    if not email or len(email) > 160 or not EMAIL_REGEX.fullmatch(email):
        raise HTTPException(
            status_code=400,
            detail="Ingresa un correo electrónico válido.",
        )
    return email


def _formatear_fecha_corta(val: Any) -> str:
    if isinstance(val, datetime):
        return val.strftime("%Y-%m-%d")
    return str(val or "")


def hash_password(password: str, salt: Optional[str] = None) -> str:
    if salt is None:
        salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 120_000)
    return f"{salt}${dk.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    try:
        if not stored_hash or "$" not in stored_hash:
            return False
        salt, _ = stored_hash.split("$", 1)
        return hmac.compare_digest(hash_password(password, salt), stored_hash)
    except Exception:
        return False


_DUMMY_PASSWORD_HASH = hash_password(secrets.token_urlsafe(16))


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


def _etag_coincide(if_none_match: Optional[str], etag: str, sha256_hex: str) -> bool:
    if not if_none_match:
        return False
    for candidato in if_none_match.split(","):
        limpio = candidato.strip()
        if limpio == "*":
            return True
        if limpio.startswith("W/"):
            limpio = limpio[2:].strip()
        if limpio in (etag, sha256_hex):
            return True
    return False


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
    if not _email_esta_configurado():
        raise HTTPException(
            status_code=503,
            detail="Falta configurar BREVO_API_KEY (recomendado en Render) o SMTP_USER / SMTP_PASSWORD.",
        )

    nombre_limpio = (nombre or "Usuario").strip() or "Usuario"
    nombre_html = html.escape(nombre_limpio)
    codigo_html = html.escape(codigo)
    asunto = "Tu clave única para restablecer tu contraseña en Fincco"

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

    # Prioridad 1: API HTTPS de Brevo (puerto 443; funciona en Render gratuito)
    if BREVO_API_KEY:
        sender_email = (BREVO_SENDER_EMAIL or "fincco26@gmail.com").strip().lower()
        r = requests.post(
            "https://api.brevo.com/v3/smtp/email",
            headers={
                "accept": "application/json",
                "api-key": BREVO_API_KEY,
                "content-type": "application/json",
            },
            json={
                "sender": {
                    "name": BREVO_SENDER_NAME,
                    "email": sender_email,
                },
                "to": [{"email": destinatario, "name": nombre_limpio}],
                "subject": asunto,
                "htmlContent": cuerpo_html,
                "textContent": texto,
            },
            timeout=20,
        )
        if r.status_code not in (200, 201, 202):
            raise RuntimeError(f"Brevo API respondió {r.status_code}: {r.text}")
        return

    # Prioridad 2: SMTP tradicional (para pruebas locales o planes de pago)
    msg = EmailMessage()
    msg["Subject"] = asunto
    msg["From"] = f"{BREVO_SENDER_NAME} <{SMTP_FROM}>"
    msg["To"] = destinatario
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
    if not authorization:
        raise HTTPException(status_code=401, detail="Sesión requerida.")

    partes = authorization.strip().split(None, 1)
    if len(partes) != 2 or partes[0].lower() != "bearer":
        raise HTTPException(status_code=401, detail="Sesión requerida.")

    token = partes[1].strip()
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

    with db_cursor(dictionary=True) as (_, cur):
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


def _autorizar_usuario_legacy(usuario_id: int, authorization: Optional[str]) -> None:
    """Si llega Bearer lo valida estrictamente. Si falta, solo bloquea cuando REQUIRE_STRICT_AUTH=1."""
    if authorization:
        sesion = verificar_usuario(authorization)
        if sesion["usuario_id"] != usuario_id and not sesion["es_admin"]:
            raise HTTPException(status_code=403, detail="No tienes permiso para acceder a esta cuenta.")
    elif REQUIRE_STRICT_AUTH:
        raise HTTPException(status_code=401, detail="Sesión requerida.")


def verificar_admin(authorization: Optional[str]) -> int:
    info = _decodificar_token(authorization)
    if not info["es_admin_token"]:
        raise HTTPException(status_code=403, detail="No tienes permisos de administrador.")

    user_id = info["usuario_id"]
    with db_cursor(dictionary=True) as (_, cur):
        cur.execute("SELECT es_admin FROM fincco_usuarios WHERE id = %s", (user_id,))
        row = cur.fetchone()
        if not row or not row["es_admin"]:
            raise HTTPException(
                status_code=403,
                detail="Permisos de administrador revocados en base de datos.",
            )
        return user_id


def agregar_columna_si_no_existe(cur, tabla: str, columna: str, definicion: str) -> bool:
    cur.execute(
        """
        SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS
        WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s AND COLUMN_NAME = %s
        """,
        (tabla, columna),
    )
    row = cur.fetchone()
    if (row[0] if row else 0) == 0:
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
    no_leidas = int((cur.fetchone() or {}).get("total") or 0)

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
    reportes_no_leidos = int((cur.fetchone() or {}).get("total") or 0)

    return {
        "ultimo_notif_visto_id": ultimo_visto,
        "notificaciones_no_leidas": no_leidas,
        "reportes_respondidos_no_leidos": reportes_no_leidos,
        "total_no_leidos": max(no_leidas, reportes_no_leidos),
    }


def _sincronizar_estado_vencidos(cur, ahora: datetime) -> None:
    cur.execute(
        """
        UPDATE fincco_usuarios
        SET estado_suscripcion = 'vencido'
        WHERE es_admin = 0
          AND estado_suscripcion IN ('prueba', 'activo')
          AND vence_el < %s
        """,
        (ahora,),
    )


def init_db() -> None:
    with db_cursor(dictionary=False) as (_, cur):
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
            CREATE TABLE IF NOT EXISTS fincco_config_negocio (
                usuario_id INT PRIMARY KEY,
                envio_activo TINYINT(1) NOT NULL DEFAULT 0,
                tarifa_envio DECIMAL(10,2) NOT NULL DEFAULT 0.00,
                tarifa_envio_centavos BIGINT NOT NULL DEFAULT 0,
                actualizado_en_ms BIGINT NOT NULL DEFAULT 0,
                actualizado_en VARCHAR(40) NOT NULL DEFAULT '',
                FOREIGN KEY (usuario_id) REFERENCES fincco_usuarios(id) ON DELETE CASCADE
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
        """)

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


@asynccontextmanager
async def lifespan(_app: FastAPI):
    if SERVER_SESSION_SECRET == "CAMBIA_ESTA_CLAVE_EN_RENDER_2026":
        print("AVISO DE SEGURIDAD: Configura ADMIN_SECRET_KEY en Render.", flush=True)
    if not REQUIRE_STRICT_AUTH:
        print(
            "AVISO: REQUIRE_STRICT_AUTH=0 (modo compatible). Actívalo en 1 cuando el APK envíe Bearer en todas las rutas.",
            flush=True,
        )
    if BREVO_API_KEY:
        print(
            f"Correo recuperación: Brevo HTTPS API activo (remitente: {BREVO_SENDER_EMAIL}).",
            flush=True,
        )
    elif SMTP_USER and SMTP_PASSWORD:
        print(
            "Correo recuperación: SMTP configurado (en plan gratuito de Render el puerto SMTP suele estar bloqueado).",
            flush=True,
        )
    else:
        print(
            "AVISO: Sin correo configurado (agrega BREVO_API_KEY o SMTP_USER/SMTP_PASSWORD en Render).",
            flush=True,
        )
    try:
        init_db()
    except Exception as e:
        print(f"Aviso al iniciar tablas MySQL: {e}", flush=True)
    yield


app = FastAPI(title="Fincco SaaS API", version=API_VERSION, lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    allow_credentials="*" not in CORS_ORIGINS,
    allow_methods=["*"],
    allow_headers=["*"],
)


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


class GoogleDesktopAuthReq(BaseModel):
    code: str
    redirect_uri: str
    code_verifier: str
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


class ConfigEnvioReq(BaseModel):
    envio_activo: Any = False
    tarifa_envio: Optional[Any] = None
    tarifa_envio_centavos: Optional[Any] = None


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
        with db_cursor(dictionary=False) as (_, cur):
            cur.execute("SELECT 1")
            cur.fetchone()
        correo_mode = (
            "brevo"
            if BREVO_API_KEY
            else ("smtp" if (SMTP_USER and SMTP_PASSWORD) else "no_configurado")
        )
        return {
            "status": "healthy",
            "mysql": "conectado",
            "version": API_VERSION,
            "correo": correo_mode,
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error MySQL: {str(e)}")


@app.get("/config/publica")
def obtener_config_publica():
    with db_cursor(dictionary=True) as (_, cur):
        wa = obtener_whatsapp_admin(cur)
        return {
            "whatsapp_admin": wa,
            "whatsapp_url": f"https://wa.me/{wa}",
            "google_desktop_client_id": GOOGLE_DESKTOP_CLIENT_ID,
        }


# --- AUTENTICACIÓN (SOLO GOOGLE PARA CLIENTES; CONTRASEÑA SOLO ADMIN) ---
def _validar_redirect_uri_desktop(raw_uri: str) -> str:
    uri = (raw_uri or "").strip()
    if not uri or any(ch.isspace() for ch in uri):
        raise HTTPException(status_code=400, detail="redirect_uri inválido.")
    try:
        parsed = urlparse(uri)
        port = parsed.port
    except ValueError:
        raise HTTPException(status_code=400, detail="Puerto inválido en redirect_uri.")

    if parsed.scheme.lower() != "http":
        raise HTTPException(
            status_code=400,
            detail="redirect_uri de escritorio debe usar http en loopback local.",
        )
    host = (parsed.hostname or "").lower()
    if host not in ("127.0.0.1", "localhost", "::1"):
        raise HTTPException(
            status_code=400,
            detail="redirect_uri de escritorio debe apuntar a 127.0.0.1, localhost o ::1.",
        )
    if parsed.username is not None or parsed.password is not None:
        raise HTTPException(
            status_code=400,
            detail="redirect_uri no puede incluir credenciales.",
        )
    if parsed.fragment:
        raise HTTPException(
            status_code=400,
            detail="redirect_uri no puede incluir fragmentos.",
        )
    if port is None or port < 1 or port > 65535:
        raise HTTPException(
            status_code=400,
            detail="redirect_uri de escritorio debe incluir un puerto válido (1-65535).",
        )
    return uri


def _validar_id_token_google(id_token: str, allowed_client_ids: set) -> Dict[str, str]:
    try:
        r = requests.get(
            "https://oauth2.googleapis.com/tokeninfo",
            params={"id_token": id_token},
            timeout=10,
        )
    except requests.RequestException:
        raise HTTPException(status_code=502, detail="No se pudo validar el token con Google.")

    if r.status_code != 200:
        raise HTTPException(status_code=401, detail="Token de Google inválido o expirado.")

    try:
        info = r.json()
    except ValueError:
        raise HTTPException(status_code=502, detail="Respuesta inválida de Google.")

    iss = info.get("iss", "")
    aud = info.get("aud", "")
    email_verified = str(info.get("email_verified", "")).lower() == "true"
    email = (info.get("email") or "").strip().lower()
    google_sub = (info.get("sub") or "").strip()
    nombre = (info.get("name") or "").strip()[:120] or (
        email.split("@")[0][:120] if email else "Cliente"
    )

    try:
        exp_ts = int(info.get("exp") or 0)
    except (ValueError, TypeError):
        exp_ts = 0

    if iss not in ("https://accounts.google.com", "accounts.google.com"):
        raise HTTPException(status_code=401, detail="Emisor de token inválido.")
    if aud not in allowed_client_ids:
        raise HTTPException(status_code=401, detail="El token de Google no corresponde a esta app.")
    if not exp_ts or exp_ts < int(time.time()):
        raise HTTPException(status_code=401, detail="Token de Google expirado.")
    if not email or len(email) > 160 or not email_verified:
        raise HTTPException(
            status_code=401,
            detail="Tu cuenta de Google debe tener un correo verificado.",
        )

    return {
        "email": email,
        "google_sub": google_sub,
        "nombre": nombre,
    }


def _iniciar_o_registrar_usuario_google(
    email: str,
    google_sub: str,
    nombre: str,
    negocio_opcional: Optional[str] = None,
) -> Dict[str, Any]:
    negocio_sugerido = (negocio_opcional or "").strip()[:150] or "Mi Negocio"

    with db_cursor(dictionary=True) as (_, cur):
        cur.execute("SELECT * FROM fincco_usuarios WHERE email = %s", (email,))
        user = cur.fetchone()
        es_nuevo = False

        if not user:
            es_admin = 1 if email in ADMIN_EMAILS else 0
            vence_el = datetime.now() + timedelta(days=15)
            pwd_random = hash_password(secrets.token_urlsafe(32))

            try:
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
                es_nuevo = True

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
            except Exception as exc:
                if not _es_duplicate_entry(exc):
                    raise
                # FOR UPDATE evita leer un snapshot viejo bajo REPEATABLE READ en MySQL InnoDB
                cur.execute("SELECT * FROM fincco_usuarios WHERE email = %s FOR UPDATE", (email,))
                user = cur.fetchone()
                if not user:
                    raise

        if user:
            user_id = user["id"]
            if not user.get("google_sub") and google_sub:
                cur.execute(
                    "UPDATE fincco_usuarios SET google_sub = %s WHERE id = %s",
                    (google_sub, user_id),
                )
            vence_el = user["vence_el"]
            estado = user["estado_suscripcion"]
            es_admin_bool = bool(user["es_admin"])
            if (
                not es_admin_bool
                and isinstance(vence_el, datetime)
                and vence_el < datetime.now()
                and estado in ("prueba", "activo")
            ):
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
                "vence_el": _formatear_fecha_corta(vence_el),
                "ultimo_respaldo": ultimo_respaldo,
                "password_configurada": password_configurada,
                "password_temporal": password_temporal,
                "whatsapp_admin": whatsapp_admin,
                "notificaciones_no_leidas": alertas["notificaciones_no_leidas"],
                "reportes_respondidos_no_leidos": alertas["reportes_respondidos_no_leidos"],
                "total_no_leidos": alertas["total_no_leidos"],
            },
        }


@app.post("/auth/registro")
def registrar_usuario(req: RegistroReq):
    raise HTTPException(
        status_code=403,
        detail="El registro manual está deshabilitado. Regístrate con tu cuenta de Google.",
    )


@app.post("/auth/google")
def auth_google(req: GoogleAuthReq):
    id_token = (req.id_token or "").strip()
    if not id_token:
        raise HTTPException(status_code=400, detail="Token de Google vacío.")

    if not GOOGLE_CLIENT_IDS:
        raise HTTPException(
            status_code=503,
            detail="Falta configurar GOOGLE_CLIENT_IDS en las variables de entorno del servidor.",
        )

    datos_google = _validar_id_token_google(id_token, GOOGLE_CLIENT_IDS)
    return _iniciar_o_registrar_usuario_google(
        email=datos_google["email"],
        google_sub=datos_google["google_sub"],
        nombre=datos_google["nombre"],
        negocio_opcional=req.negocio,
    )


@app.post("/auth/google/desktop")
def auth_google_desktop(req: GoogleDesktopAuthReq):
    if not GOOGLE_DESKTOP_CLIENT_ID or not GOOGLE_DESKTOP_CLIENT_SECRET:
        raise HTTPException(
            status_code=503,
            detail="Falta configurar GOOGLE_DESKTOP_CLIENT_ID / GOOGLE_DESKTOP_CLIENT_SECRET en las variables de entorno del servidor.",
        )

    code = (req.code or "").strip()
    code_verifier = (req.code_verifier or "").strip()
    if not code:
        raise HTTPException(status_code=400, detail="Código de autorización de Google vacío.")
    if not code_verifier:
        raise HTTPException(status_code=400, detail="code_verifier vacío.")

    redirect_uri = _validar_redirect_uri_desktop(req.redirect_uri)

    try:
        r = requests.post(
            "https://oauth2.googleapis.com/token",
            data={
                "code": code,
                "client_id": GOOGLE_DESKTOP_CLIENT_ID,
                "client_secret": GOOGLE_DESKTOP_CLIENT_SECRET,
                "redirect_uri": redirect_uri,
                "grant_type": "authorization_code",
                "code_verifier": code_verifier,
            },
            timeout=15,
        )
    except requests.RequestException:
        raise HTTPException(
            status_code=502,
            detail="No se pudo conectar con Google para intercambiar el código de acceso.",
        )

    if r.status_code != 200:
        detalle_google = ""
        try:
            err_json = r.json()
            if isinstance(err_json, dict):
                detalle_google = str(
                    err_json.get("error_description") or err_json.get("error") or ""
                ).strip()[:160]
        except ValueError:
            detalle_google = ""
        print(
            f"[Google Desktop OAuth] Error token exchange ({r.status_code}): {detalle_google or r.text[:200]}",
            flush=True,
        )
        raise HTTPException(
            status_code=401,
            detail="No se pudo validar el código de inicio de sesión con Google. Intenta de nuevo.",
        )

    try:
        token_data = r.json()
    except ValueError:
        raise HTTPException(status_code=502, detail="Respuesta inválida de Google.")

    id_token = (token_data.get("id_token") or "").strip()
    if not id_token:
        raise HTTPException(status_code=502, detail="Google no devolvió un id_token válido.")

    datos_google = _validar_id_token_google(id_token, {GOOGLE_DESKTOP_CLIENT_ID})
    return _iniciar_o_registrar_usuario_google(
        email=datos_google["email"],
        google_sub=datos_google["google_sub"],
        nombre=datos_google["nombre"],
        negocio_opcional=req.negocio,
    )


@app.post("/auth/login")
def login_usuario(req: LoginReq):
    email = (req.email or "").strip().lower()
    password = (req.password or "").strip()
    if not email or not password:
        raise HTTPException(status_code=401, detail="Correo o contraseña incorrectos.")

    with db_cursor(dictionary=True) as (_, cur):
        cur.execute("SELECT * FROM fincco_usuarios WHERE email = %s", (email,))
        user = cur.fetchone()

        if not user:
            verify_password(password, _DUMMY_PASSWORD_HASH)
            raise HTTPException(status_code=401, detail="Correo o contraseña incorrectos.")

        if not verify_password(password, user["password_hash"]):
            raise HTTPException(status_code=401, detail="Correo o contraseña incorrectos.")

        # Solo el administrador puede iniciar sesión escribiendo correo y contraseña
        if not user["es_admin"]:
            raise HTTPException(
                status_code=403,
                detail="Las cuentas de cliente deben iniciar sesión usando el botón de Google.",
            )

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
                "estado_suscripcion": user["estado_suscripcion"],
                "vence_el": _formatear_fecha_corta(user["vence_el"]),
                "ultimo_respaldo": resp["actualizado_en"] if resp else "Sin respaldo aún",
                "password_configurada": True,
                "password_temporal": bool(user.get("password_temporal") or 0),
                "whatsapp_admin": whatsapp_admin,
                "notificaciones_no_leidas": alertas["notificaciones_no_leidas"],
                "reportes_respondidos_no_leidos": alertas["reportes_respondidos_no_leidos"],
                "total_no_leidos": alertas["total_no_leidos"],
            },
        }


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

    with db_cursor(dictionary=True) as (_, cur):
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


@app.post("/auth/password/verificar")
def verificar_password_usuario(
    req: VerificarPasswordReq,
    authorization: Optional[str] = Header(None),
):
    sesion = verificar_usuario(authorization)
    uid = sesion["usuario_id"]
    clave = (req.password or "").strip()

    with db_cursor(dictionary=True) as (_, cur):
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


# --- RECUPERACIÓN DE CONTRASEÑA POR CÓDIGO DE CORREO ---
@app.post("/auth/password/recuperar/solicitar")
def solicitar_recuperacion_password(req: SolicitarRecuperacionReq):
    email = _validar_email(req.email)

    if not _email_esta_configurado():
        raise HTTPException(
            status_code=503,
            detail="Falta configurar BREVO_API_KEY (o SMTP_USER / SMTP_PASSWORD) en las variables de entorno de Render.",
        )

    remitente_visible = (BREVO_SENDER_EMAIL if BREVO_API_KEY else SMTP_FROM) or "fincco26@gmail.com"
    mensaje_seguro = (
        f"Si el correo está registrado en Fincco, te enviamos una clave única desde {remitente_visible}. "
        "Revisa tu bandeja de entrada y spam."
    )

    user_id: Optional[int] = None
    nombre_usuario = "Usuario"
    codigo = generar_codigo_recuperacion()
    codigo_id: Optional[int] = None

    with db_cursor(dictionary=True) as (_, cur):
        # FOR UPDATE evita que peticiones simultáneas salten el límite de 60 segundos
        cur.execute(
            "SELECT id, nombre, email FROM fincco_usuarios WHERE email = %s FOR UPDATE",
            (email,),
        )
        user = cur.fetchone()
        if not user:
            return {
                "ok": True,
                "mensaje": mensaje_seguro,
                "expira_minutos": RECUPERACION_EXPIRA_MINUTOS,
            }

        user_id = int(user["id"])
        nombre_usuario = user.get("nombre") or "Usuario"
        ahora_dt = datetime.now()

        cur.execute(
            """
            SELECT creado_en
            FROM fincco_codigos_recuperacion
            WHERE usuario_id = %s
            ORDER BY id DESC
            LIMIT 1
            """,
            (user_id,),
        )
        ultimo = cur.fetchone()
        if ultimo and isinstance(ultimo.get("creado_en"), datetime):
            if (ahora_dt - ultimo["creado_en"]).total_seconds() < 60:
                raise HTTPException(
                    status_code=429,
                    detail="Espera un minuto antes de solicitar otra clave única.",
                )

        # Se guarda inicialmente como usado=1 y solo se activa tras confirmar el envío del correo.
        codigo_hash = hash_password(codigo)
        expira_en = ahora_dt + timedelta(minutes=RECUPERACION_EXPIRA_MINUTOS)
        cur.execute(
            """
            INSERT INTO fincco_codigos_recuperacion
              (usuario_id, email, codigo_hash, expira_en, usado, intentos, creado_en)
            VALUES (%s, %s, %s, %s, 1, 0, %s)
            """,
            (user_id, email, codigo_hash, expira_en, ahora_dt),
        )
        codigo_id = cur.lastrowid

    # Envío del correo fuera de la conexión MySQL para no bloquear el pool
    try:
        enviar_correo_recuperacion(email, nombre_usuario, codigo)
    except HTTPException:
        if codigo_id is not None:
            try:
                with db_cursor(dictionary=False) as (_, cur):
                    cur.execute("DELETE FROM fincco_codigos_recuperacion WHERE id = %s", (codigo_id,))
            except Exception:
                pass
        raise
    except Exception as e:
        if codigo_id is not None:
            try:
                with db_cursor(dictionary=False) as (_, cur):
                    cur.execute("DELETE FROM fincco_codigos_recuperacion WHERE id = %s", (codigo_id,))
            except Exception:
                pass
        print(f"[Error envío correo recuperación]: {e}", flush=True)
        raise HTTPException(
            status_code=502,
            detail="No se pudo enviar el correo de recuperación. Revisa BREVO_API_KEY / BREVO_SENDER_EMAIL (o SMTP) en Render.",
        )

    # Ahora que el correo sí salió, se invalidan códigos anteriores y se activa el nuevo
    with db_cursor(dictionary=False) as (_, cur):
        cur.execute(
            "UPDATE fincco_codigos_recuperacion SET usado = 1 WHERE usuario_id = %s AND id != %s AND usado = 0",
            (user_id, codigo_id),
        )
        cur.execute(
            "UPDATE fincco_codigos_recuperacion SET usado = 0 WHERE id = %s",
            (codigo_id,),
        )

    return {
        "ok": True,
        "mensaje": mensaje_seguro,
        "expira_minutos": RECUPERACION_EXPIRA_MINUTOS,
    }


@app.post("/auth/password/recuperar/confirmar")
def confirmar_recuperacion_password(req: ConfirmarRecuperacionReq):
    email = _validar_email(req.email)
    codigo = re.sub(r"\s+", "", req.codigo or "")
    nueva = (req.nueva_password or "").strip()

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

    with db_cursor(dictionary=True) as (conn, cur):
        cur.execute("SELECT id FROM fincco_usuarios WHERE email = %s", (email,))
        user = cur.fetchone()
        if not user:
            raise HTTPException(status_code=400, detail="Clave única inválida o expirada.")

        # FOR UPDATE evita que peticiones simultáneas evadan el límite de 5 intentos
        cur.execute(
            """
            SELECT id, codigo_hash, expira_en, intentos
            FROM fincco_codigos_recuperacion
            WHERE usuario_id = %s AND usado = 0
            ORDER BY id DESC
            LIMIT 1
            FOR UPDATE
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
            conn.commit()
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
            conn.commit()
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
                conn.commit()
                raise HTTPException(
                    status_code=429,
                    detail="Demasiados intentos incorrectos. Solicita una nueva clave única.",
                )
            cur.execute(
                "UPDATE fincco_codigos_recuperacion SET intentos = %s WHERE id = %s",
                (nuevo_intento, reg["id"]),
            )
            conn.commit()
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


@app.get("/usuario/estado/{usuario_id}")
def obtener_estado_usuario(
    usuario_id: int,
    authorization: Optional[str] = Header(None),
):
    _autorizar_usuario_legacy(usuario_id, authorization)

    with db_cursor(dictionary=True) as (_, cur):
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

        vence_dt = user["vence_el"]
        estado = user["estado_suscripcion"]
        if (
            not user["es_admin"]
            and isinstance(vence_dt, datetime)
            and vence_dt < datetime.now()
            and estado in ("prueba", "activo")
        ):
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
            "vence_el": _formatear_fecha_corta(vence_dt),
            "password_configurada": bool(user.get("password_configurada") or 0),
            "password_temporal": bool(user.get("password_temporal") or 0),
            "whatsapp_admin": whatsapp_admin,
            "notificaciones_no_leidas": alertas["notificaciones_no_leidas"],
            "reportes_respondidos_no_leidos": alertas["reportes_respondidos_no_leidos"],
            "total_no_leidos": alertas["total_no_leidos"],
        }


# --- CONFIGURACIÓN DE ENVÍOS A DOMICILIO ---
@app.get("/negocio/envio")
def obtener_config_envio(authorization: Optional[str] = Header(None)):
    sesion = verificar_usuario(authorization)
    uid = sesion["usuario_id"]

    with db_cursor(dictionary=True) as (_, cur):
        cur.execute(
            """
            SELECT envio_activo, tarifa_envio, tarifa_envio_centavos, actualizado_en_ms, actualizado_en
            FROM fincco_config_negocio
            WHERE usuario_id = %s
            """,
            (uid,),
        )
        row = cur.fetchone()
        if not row:
            return {
                "ok": True,
                "usuario_id": uid,
                "envio_activo": False,
                "tarifa_envio": 0.0,
                "tarifa_envio_centavos": 0,
                "actualizado_en_ms": 0,
                "actualizado_en": "",
            }

        activo = bool(_safe_bool_flag(row.get("envio_activo")))
        centavos = max(0, _safe_int_signed(row.get("tarifa_envio_centavos"), 0))
        tarifa_raw = _safe_float(row.get("tarifa_envio"), 0.0)
        if centavos == 0 and tarifa_raw > 0:
            centavos = _a_centavos(tarifa_raw)

        return {
            "ok": True,
            "usuario_id": uid,
            "envio_activo": activo,
            "tarifa_envio": centavos / 100.0,
            "tarifa_envio_centavos": centavos,
            "actualizado_en_ms": int(row.get("actualizado_en_ms") or 0),
            "actualizado_en": str(row.get("actualizado_en") or ""),
        }


@app.post("/negocio/envio")
def guardar_config_envio(
    req: ConfigEnvioReq,
    authorization: Optional[str] = Header(None),
):
    sesion = verificar_usuario(authorization)
    uid = sesion["usuario_id"]
    activo = bool(_safe_bool_flag(req.envio_activo))
    trae_tarifa = (
        (req.tarifa_envio_centavos is not None and str(req.tarifa_envio_centavos).strip() != "")
        or (req.tarifa_envio is not None and str(req.tarifa_envio).strip() != "")
    )
    centavos_req = (
        _parsear_tarifa_envio_centavos(req.tarifa_envio_centavos, req.tarifa_envio)
        if trae_tarifa
        else None
    )

    with db_cursor(dictionary=True) as (_, cur):
        cur.execute(
            "SELECT id FROM fincco_usuarios WHERE id = %s FOR UPDATE",
            (uid,),
        )
        if not cur.fetchone():
            raise HTTPException(status_code=401, detail="Usuario no existe o fue eliminado.")

        cur.execute(
            """
            SELECT tarifa_envio, tarifa_envio_centavos, actualizado_en_ms
            FROM fincco_config_negocio
            WHERE usuario_id = %s
            FOR UPDATE
            """,
            (uid,),
        )
        existente = cur.fetchone()
        prev_ms = int((existente or {}).get("actualizado_en_ms") or 0)
        if centavos_req is not None:
            centavos = centavos_req
        elif existente:
            centavos = max(0, _safe_int_signed(existente.get("tarifa_envio_centavos"), 0))
            tarifa_prev = _safe_float(existente.get("tarifa_envio"), 0.0)
            if centavos == 0 and tarifa_prev > 0:
                centavos = _a_centavos(tarifa_prev)
        else:
            centavos = 0

        tarifa_dec = centavos / 100.0
        ahora_ms = max(int(time.time() * 1000), prev_ms + 1)
        ahora_str = datetime.now().strftime("%d/%m/%Y %H:%M")

        cur.execute(
            """
            INSERT INTO fincco_config_negocio
              (usuario_id, envio_activo, tarifa_envio, tarifa_envio_centavos, actualizado_en_ms, actualizado_en)
            VALUES (%s, %s, %s, %s, %s, %s)
            ON DUPLICATE KEY UPDATE
              envio_activo = VALUES(envio_activo),
              tarifa_envio = VALUES(tarifa_envio),
              tarifa_envio_centavos = VALUES(tarifa_envio_centavos),
              actualizado_en_ms = VALUES(actualizado_en_ms),
              actualizado_en = VALUES(actualizado_en)
            """,
            (uid, 1 if activo else 0, tarifa_dec, centavos, ahora_ms, ahora_str),
        )

        return {
            "ok": True,
            "usuario_id": uid,
            "envio_activo": activo,
            "tarifa_envio": tarifa_dec,
            "tarifa_envio_centavos": centavos,
            "actualizado_en_ms": ahora_ms,
            "actualizado_en": ahora_str,
        }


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
    if len(raw_b64) > (MAX_IMAGEN_BYTES * 2) + 256:
        mb_max = round(MAX_IMAGEN_BYTES / (1024 * 1024), 1)
        raise HTTPException(
            status_code=413,
            detail=f"La imagen supera el tamaño máximo permitido ({mb_max} MB).",
        )
    if "," in raw_b64 and raw_b64.lower().startswith("data:"):
        raw_b64 = raw_b64.split(",", 1)[1]
    raw_b64 = re.sub(r"\s+", "", raw_b64)

    if len(raw_b64) > (MAX_IMAGEN_BYTES * 4 // 3) + 16:
        mb_max = round(MAX_IMAGEN_BYTES / (1024 * 1024), 1)
        raise HTTPException(
            status_code=413,
            detail=f"La imagen supera el tamaño máximo permitido ({mb_max} MB).",
        )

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
    nombre_raw = (req.nombre_archivo or "").strip()
    nombre_limpio = (re.split(r"[/\\]", nombre_raw)[-1].strip() if nombre_raw else "") or f"producto{ext}"
    nombre_limpio = nombre_limpio[:180]
    sha256_hex = hashlib.sha256(img_bytes).hexdigest()
    ahora_ms = int(time.time() * 1000)

    with db_cursor(dictionary=False) as (_, cur):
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

    with db_cursor(dictionary=False) as (_, cur):
        cur.execute(
            "DELETE FROM fincco_producto_imagenes WHERE usuario_id = %s AND producto_sync_uuid = %s",
            (uid, sync_uuid),
        )
        eliminada = cur.rowcount > 0
        payload: Dict[str, Any] = {
            "ok": True,
            "producto_sync_uuid": sync_uuid,
            "eliminada": eliminada,
        }
        if eliminada:
            payload["actualizado_en_ms"] = int(time.time() * 1000)
        return payload


@app.get("/media/productos/{usuario_id}/{producto_sync_uuid}")
def obtener_imagen_producto(
    usuario_id: int,
    producto_sync_uuid: str,
    v: str = Query(default=""),
    sig: str = Query(default=""),
    if_none_match: Optional[str] = Header(None),
):
    if usuario_id <= 0:
        raise HTTPException(status_code=403, detail="Enlace de imagen inválido.")

    sync_uuid = _validar_sync_uuid(producto_sync_uuid)
    v_limpia = (v or "").strip()
    sig_limpia = (sig or "").strip()
    if not v_limpia or not sig_limpia:
        raise HTTPException(status_code=403, detail="Enlace de imagen inválido.")

    sig_esperada = _firmar_url_imagen(usuario_id, sync_uuid, v_limpia)
    if not hmac.compare_digest(sig_limpia, sig_esperada):
        raise HTTPException(status_code=403, detail="Firma de imagen inválida.")

    with db_cursor(dictionary=True) as (_, cur):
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
        cache_control = (
            "public, max-age=31536000, immutable"
            if len(v_limpia) >= 8 and sha256_hex.startswith(v_limpia)
            else "public, max-age=300"
        )
        if _etag_coincide(if_none_match, etag, sha256_hex):
            return Response(
                status_code=304,
                headers={"ETag": etag, "Cache-Control": cache_control},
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


# --- SINCRONIZACIÓN MULTI-DISPOSITIVO ---
@app.get("/sync/resumen")
def sync_resumen(authorization: Optional[str] = Header(None)):
    sesion = verificar_usuario(authorization)
    uid = sesion["usuario_id"]

    with db_cursor(dictionary=True) as (_, cur):
        cur.execute(
            """
            SELECT COALESCE(MAX(servidor_en_ms), 0) AS ultimo_servidor_en_ms,
                   COUNT(*) AS total_registros
            FROM fincco_sync_registros
            WHERE usuario_id = %s
            """,
            (uid,),
        )
        row = cur.fetchone() or {}
        return {
            "ok": True,
            "usuario_id": uid,
            "ultimo_servidor_en_ms": int(row.get("ultimo_servidor_en_ms") or 0),
            "total_registros": int(row.get("total_registros") or 0),
            "servidor_en_ms": int(time.time() * 1000),
        }


@app.post("/sync/push")
def sync_push(req: SyncPushReq, authorization: Optional[str] = Header(None)):
    sesion = verificar_usuario(authorization)
    uid = sesion["usuario_id"]
    device_id = (req.device_id or "").strip()[:64]

    aceptados: Dict[str, List[str]] = {}
    omitidos_por_conflicto: Dict[str, List[str]] = {}

    with db_cursor(dictionary=True) as (_, cur):
        # Serializa los push concurrentes de una misma cuenta para asegurar orden monótono (servidor_en_ms, id)
        cur.execute(
            "SELECT id FROM fincco_usuarios WHERE id = %s FOR UPDATE",
            (uid,),
        )
        if not cur.fetchone():
            raise HTTPException(status_code=401, detail="Usuario no existe o fue eliminado.")

        cur.execute(
            "SELECT COALESCE(MAX(servidor_en_ms), 0) AS max_srv FROM fincco_sync_registros WHERE usuario_id = %s",
            (uid,),
        )
        prev_max_srv = int((cur.fetchone() or {}).get("max_srv") or 0)
        servidor_ms = max(int(time.time() * 1000), prev_max_srv + 1)

        for tabla, filas in req.cambios.items():
            if tabla not in TABLAS_SYNC_PERMITIDAS or not isinstance(filas, list) or not filas:
                continue

            aceptados[tabla] = []
            omitidos_por_conflicto[tabla] = []

            for raw in filas:
                if not isinstance(raw, dict):
                    continue
                raw_uuid = raw.get("sync_uuid")
                if raw_uuid is None or isinstance(raw_uuid, (bool, list, dict)):
                    continue
                sync_uuid = str(raw_uuid).strip()[:64]
                if not sync_uuid:
                    continue

                actualizado_ms = _safe_int(raw.get("actualizado_en_ms"), servidor_ms)
                eliminado = _safe_bool_flag(raw.get("eliminado"))

                registro = _sanitizar_json_valor(dict(raw))
                registro["usuario_id"] = uid
                registro["sync_uuid"] = sync_uuid
                registro["eliminado"] = eliminado
                registro["actualizado_en_ms"] = actualizado_ms
                registro["pendiente_sync"] = 0
                _normalizar_registro_sync(tabla, registro)

                datos_json = json.dumps(
                    registro,
                    ensure_ascii=False,
                    allow_nan=False,
                    default=str,
                )

                cur.execute(
                    """
                    SELECT actualizado_en_ms FROM fincco_sync_registros
                    WHERE usuario_id = %s AND tabla = %s AND sync_uuid = %s
                    """,
                    (uid, tabla, sync_uuid),
                )
                existente = cur.fetchone()

                if not existente:
                    try:
                        cur.execute(
                            """
                            INSERT INTO fincco_sync_registros
                              (usuario_id, tabla, sync_uuid, datos_json, eliminado, actualizado_en_ms, servidor_en_ms, device_id)
                            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                            """,
                            (uid, tabla, sync_uuid, datos_json, eliminado, actualizado_ms, servidor_ms, device_id),
                        )
                        aceptados[tabla].append(sync_uuid)
                    except Exception as exc:
                        if not _es_duplicate_entry(exc):
                            raise
                        cur.execute(
                            """
                            UPDATE fincco_sync_registros
                            SET datos_json = %s,
                                eliminado = %s,
                                actualizado_en_ms = %s,
                                servidor_en_ms = %s,
                                device_id = %s
                            WHERE usuario_id = %s
                              AND tabla = %s
                              AND sync_uuid = %s
                              AND actualizado_en_ms <= %s
                            """,
                            (
                                datos_json,
                                eliminado,
                                actualizado_ms,
                                servidor_ms,
                                device_id,
                                uid,
                                tabla,
                                sync_uuid,
                                actualizado_ms,
                            ),
                        )
                        if cur.rowcount > 0:
                            aceptados[tabla].append(sync_uuid)
                        else:
                            omitidos_por_conflicto[tabla].append(sync_uuid)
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


@app.get("/sync/pull")
def sync_pull(
    since_ms: int = Query(default=0, ge=0),
    after_id: int = Query(default=0, ge=0),
    exclude_device: str = Query(default=""),
    limit: int = Query(default=500, ge=1, le=2000),
    authorization: Optional[str] = Header(None),
):
    sesion = verificar_usuario(authorization)
    uid = sesion["usuario_id"]
    exclude = exclude_device.strip()[:64]
    query_since = max(0, since_ms - PULL_OVERLAP_MS) if since_ms > 0 else 0

    with db_cursor(dictionary=True) as (_, cur):
        # Leer MAX(servidor_en_ms) antes de la consulta para evitar adelantar el cursor más allá de los datos confirmados
        cur.execute(
            "SELECT COALESCE(MAX(servidor_en_ms), 0) AS max_srv FROM fincco_sync_registros WHERE usuario_id = %s",
            (uid,),
        )
        max_srv_db = int((cur.fetchone() or {}).get("max_srv") or 0)

        if after_id > 0:
            if exclude:
                cur.execute(
                    """
                    SELECT id, tabla, sync_uuid, datos_json, eliminado, actualizado_en_ms, servidor_en_ms
                    FROM fincco_sync_registros
                    WHERE usuario_id = %s
                      AND (servidor_en_ms > %s OR (servidor_en_ms = %s AND id > %s))
                      AND device_id != %s
                    ORDER BY servidor_en_ms ASC, id ASC
                    LIMIT %s
                    """,
                    (uid, since_ms, since_ms, after_id, exclude, limit + 1),
                )
            else:
                cur.execute(
                    """
                    SELECT id, tabla, sync_uuid, datos_json, eliminado, actualizado_en_ms, servidor_en_ms
                    FROM fincco_sync_registros
                    WHERE usuario_id = %s
                      AND (servidor_en_ms > %s OR (servidor_en_ms = %s AND id > %s))
                    ORDER BY servidor_en_ms ASC, id ASC
                    LIMIT %s
                    """,
                    (uid, since_ms, since_ms, after_id, limit + 1),
                )
        elif exclude:
            cur.execute(
                """
                SELECT id, tabla, sync_uuid, datos_json, eliminado, actualizado_en_ms, servidor_en_ms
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
                SELECT id, tabla, sync_uuid, datos_json, eliminado, actualizado_en_ms, servidor_en_ms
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

        cursor_override_ms: Optional[int] = None

        # Evita bucles infinitos en clientes que solo envían since_ms (sin after_id)
        # cuando hay >limit registros dentro de una ventana de PULL_OVERLAP_MS.
        if after_id == 0 and hay_mas and filas:
            orig_last_ts = int(filas[-1]["servidor_en_ms"] or 0)
            orig_last_id = int(filas[-1]["id"])
            cutoff_ms = orig_last_ts + PULL_OVERLAP_MS
            extra_limit = 2500

            if exclude:
                cur.execute(
                    """
                    SELECT id, tabla, sync_uuid, datos_json, eliminado, actualizado_en_ms, servidor_en_ms
                    FROM fincco_sync_registros
                    WHERE usuario_id = %s
                      AND ((servidor_en_ms = %s AND id > %s) OR (servidor_en_ms > %s AND servidor_en_ms <= %s))
                      AND device_id != %s
                    ORDER BY servidor_en_ms ASC, id ASC
                    LIMIT %s
                    """,
                    (uid, orig_last_ts, orig_last_id, orig_last_ts, cutoff_ms, exclude, extra_limit + 1),
                )
            else:
                cur.execute(
                    """
                    SELECT id, tabla, sync_uuid, datos_json, eliminado, actualizado_en_ms, servidor_en_ms
                    FROM fincco_sync_registros
                    WHERE usuario_id = %s
                      AND ((servidor_en_ms = %s AND id > %s) OR (servidor_en_ms > %s AND servidor_en_ms <= %s))
                    ORDER BY servidor_en_ms ASC, id ASC
                    LIMIT %s
                    """,
                    (uid, orig_last_ts, orig_last_id, orig_last_ts, cutoff_ms, extra_limit + 1),
                )
            extra = cur.fetchall()
            if len(extra) <= extra_limit:
                filas.extend(extra)
                if exclude:
                    cur.execute(
                        """
                        SELECT 1 FROM fincco_sync_registros
                        WHERE usuario_id = %s AND servidor_en_ms > %s AND device_id != %s
                        LIMIT 1
                        """,
                        (uid, cutoff_ms, exclude),
                    )
                else:
                    cur.execute(
                        """
                        SELECT 1 FROM fincco_sync_registros
                        WHERE usuario_id = %s AND servidor_en_ms > %s
                        LIMIT 1
                        """,
                        (uid, cutoff_ms),
                    )
                hay_mas = cur.fetchone() is not None
                if hay_mas:
                    cursor_override_ms = cutoff_ms + 1
            else:
                filas.extend(extra[:extra_limit])
                hay_mas = True

        cambios: Dict[str, List[Dict[str, Any]]] = {}
        max_servidor_ms = since_ms
        last_id = 0

        for f in filas:
            last_id = int(f["id"])
            srv_ms = int(f["servidor_en_ms"] or 0)
            if srv_ms > max_servidor_ms:
                max_servidor_ms = srv_ms

            tabla = f["tabla"]
            if tabla not in TABLAS_SYNC_PERMITIDAS:
                continue
            try:
                datos = json.loads(f["datos_json"])
                if not isinstance(datos, dict):
                    continue
            except Exception:
                continue

            datos["sync_uuid"] = f["sync_uuid"]
            datos["eliminado"] = int(f["eliminado"] or 0)
            datos["actualizado_en_ms"] = int(f["actualizado_en_ms"] or 0)
            datos["servidor_en_ms"] = srv_ms
            cambios.setdefault(tabla, []).append(datos)

        if cursor_override_ms is not None:
            cursor_ms = cursor_override_ms
        elif hay_mas:
            cursor_ms = max_servidor_ms
        else:
            cursor_ms = max(max_servidor_ms, max_srv_db)

        return {
            "ok": True,
            "servidor_en_ms": cursor_ms,
            "hay_mas": hay_mas,
            "next_after_id": last_id if (hay_mas and cursor_override_ms is None) else 0,
            "cambios": cambios,
        }


# --- RESPALDO EN LA NUBE (MYSQL) ---
@app.post("/respaldo/guardar")
def guardar_respaldo(
    req: RespaldoReq,
    authorization: Optional[str] = Header(None),
):
    _autorizar_usuario_legacy(req.usuario_id, authorization)
    datos_json = req.datos_json or ""
    if not datos_json.strip():
        raise HTTPException(status_code=400, detail="El respaldo está vacío.")
    if len(datos_json.encode("utf-8")) > MAX_RESPALDO_BYTES:
        mb_max = round(MAX_RESPALDO_BYTES / (1024 * 1024), 1)
        raise HTTPException(
            status_code=413,
            detail=f"El respaldo supera el tamaño máximo permitido ({mb_max} MB).",
        )
    try:
        decoded = json.loads(datos_json)
    except ValueError:
        raise HTTPException(status_code=400, detail="El respaldo no contiene un JSON válido.")
    if not isinstance(decoded, dict):
        raise HTTPException(status_code=400, detail="Formato de respaldo JSON inválido.")

    fecha_local = (req.fecha_local or "").strip()[:40] or datetime.now().strftime("%d/%m/%Y %H:%M")

    with db_cursor(dictionary=False) as (_, cur):
        cur.execute("SELECT id FROM fincco_usuarios WHERE id = %s", (req.usuario_id,))
        if not cur.fetchone():
            raise HTTPException(status_code=404, detail="Usuario no encontrado.")

        cur.execute(
            """
            INSERT INTO fincco_respaldos (usuario_id, datos_json, actualizado_en)
            VALUES (%s, %s, %s)
            ON DUPLICATE KEY UPDATE datos_json = VALUES(datos_json), actualizado_en = VALUES(actualizado_en)
            """,
            (req.usuario_id, datos_json, fecha_local),
        )
        return {"ok": True, "actualizado_en": fecha_local}


@app.get("/respaldo/obtener/{usuario_id}")
def obtener_respaldo(
    usuario_id: int,
    authorization: Optional[str] = Header(None),
):
    _autorizar_usuario_legacy(usuario_id, authorization)

    with db_cursor(dictionary=True) as (_, cur):
        cur.execute("SELECT datos_json, actualizado_en FROM fincco_respaldos WHERE usuario_id = %s", (usuario_id,))
        row = cur.fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="No hay respaldo guardado en la nube para esta cuenta.")
        return row


# --- MERCADO PAGO ---
@app.post("/pagos/crear-preferencia")
def crear_preferencia_mp(
    req: CrearPagoReq,
    authorization: Optional[str] = Header(None),
):
    _autorizar_usuario_legacy(req.usuario_id, authorization)

    if not MP_ACCESS_TOKEN:
        raise HTTPException(
            status_code=503,
            detail="Falta configurar MERCADOPAGO_ACCESS_TOKEN en las variables de entorno de Render.",
        )
    if not math.isfinite(PRECIO_SUSCRIPCION_MXN) or PRECIO_SUSCRIPCION_MXN <= 0:
        raise HTTPException(
            status_code=500,
            detail="PRECIO_SUSCRIPCION_MXN debe ser un número finito mayor a 0.",
        )

    precio_limpio = round(PRECIO_SUSCRIPCION_MXN, 2)

    with db_cursor(dictionary=True) as (_, cur):
        cur.execute("SELECT id, email, negocio FROM fincco_usuarios WHERE id = %s", (req.usuario_id,))
        user = cur.fetchone()
        if not user:
            raise HTTPException(status_code=404, detail="Usuario no encontrado.")

        ref = f"FINCCO-U{req.usuario_id}-{int(time.time())}-{secrets.token_hex(3).upper()}"
        ahora = datetime.now().strftime("%d/%m/%Y %H:%M")

        cur.execute(
            "INSERT INTO fincco_pagos (usuario_id, referencia_externa, monto, estado, creado_en) VALUES (%s, %s, %s, 'pendiente', %s)",
            (req.usuario_id, ref, precio_limpio, ahora),
        )

    payload = {
        "items": [
            {
                "title": "Suscripción Mensual Fincco POS",
                "quantity": 1,
                "currency_id": "MXN",
                "unit_price": precio_limpio,
            }
        ],
        "payer": {"email": user["email"]},
        "external_reference": ref,
        "notification_url": f"{RENDER_PUBLIC_URL}/pagos/webhook",
    }

    try:
        r = requests.post(
            "https://api.mercadopago.com/checkout/preferences",
            headers={
                "Authorization": f"Bearer {MP_ACCESS_TOKEN}",
                "Content-Type": "application/json",
            },
            json=payload,
            timeout=15,
        )
    except requests.RequestException:
        raise HTTPException(status_code=502, detail="No se pudo conectar con Mercado Pago.")

    if r.status_code not in (200, 201):
        raise HTTPException(status_code=502, detail=f"Error Mercado Pago: {r.text}")

    try:
        data = r.json()
    except ValueError:
        raise HTTPException(status_code=502, detail="Respuesta inválida de Mercado Pago.")

    init_point = data.get("init_point")
    if not init_point:
        raise HTTPException(status_code=502, detail="Mercado Pago no devolvió enlace de pago.")

    return {
        "init_point": init_point,
        "referencia": ref,
        "monto": precio_limpio,
    }


def _procesar_webhook_mp(payment_id_str: str) -> Dict[str, Any]:
    try:
        r = requests.get(
            f"https://api.mercadopago.com/v1/payments/{payment_id_str}",
            headers={"Authorization": f"Bearer {MP_ACCESS_TOKEN}"},
            timeout=15,
        )
    except requests.RequestException:
        raise HTTPException(status_code=502, detail="Error temporal al consultar pago en Mercado Pago.")

    if r.status_code != 200:
        return {"received": True}

    try:
        pago = r.json()
    except ValueError:
        return {"received": True}

    if pago.get("status") != "approved":
        return {"received": True}

    currency = str(pago.get("currency_id") or "MXN").upper()
    if currency != "MXN":
        return {"received": True}

    ref = str(pago.get("external_reference") or "").strip()
    if not ref:
        return {"received": True}

    try:
        monto_pagado = Decimal(str(pago.get("transaction_amount") or 0))
        if not monto_pagado.is_finite():
            monto_pagado = Decimal("0")
    except (InvalidOperation, ValueError, TypeError):
        monto_pagado = Decimal("0")

    with db_cursor(dictionary=True) as (_, cur):
        cur.execute("SELECT * FROM fincco_pagos WHERE referencia_externa = %s", (ref,))
        reg = cur.fetchone()
        if not reg:
            return {"received": True}

        try:
            monto_esperado = Decimal(str(reg["monto"]))
        except (InvalidOperation, ValueError, TypeError):
            monto_esperado = Decimal("0")

        if monto_pagado + Decimal("0.01") < monto_esperado:
            print(
                f"[MP Webhook] Monto insuficiente para {ref}: pagado={monto_pagado}, esperado={monto_esperado}",
                flush=True,
            )
            return {"received": True}

        # Evita acreditar dos veces si el mismo mp_payment_id ya aprobó otro registro
        cur.execute(
            """
            SELECT id FROM fincco_pagos
            WHERE mp_payment_id = %s AND estado = 'aprobado' AND id != %s
            LIMIT 1
            """,
            (payment_id_str, reg["id"]),
        )
        if cur.fetchone():
            print(
                f"[MP Webhook] payment_id {payment_id_str} ya acreditado en otro registro.",
                flush=True,
            )
            return {"received": True}

        # Update atómico para evitar acreditar +30 días dos veces ante webhooks duplicados
        cur.execute(
            """
            UPDATE fincco_pagos
            SET estado = 'aprobado', mp_payment_id = %s
            WHERE id = %s AND estado != 'aprobado'
            """,
            (payment_id_str, reg["id"]),
        )
        if cur.rowcount == 1:
            cur.execute(
                "SELECT vence_el FROM fincco_usuarios WHERE id = %s FOR UPDATE",
                (reg["usuario_id"],),
            )
            u = cur.fetchone()
            ahora = datetime.now()
            base = (
                u["vence_el"]
                if u and isinstance(u.get("vence_el"), datetime) and u["vence_el"] > ahora
                else ahora
            )
            nueva_fecha = base + timedelta(days=30)
            cur.execute(
                "UPDATE fincco_usuarios SET estado_suscripcion = 'activo', vence_el = %s WHERE id = %s",
                (nueva_fecha, reg["usuario_id"]),
            )

    return {"received": True}


@app.post("/pagos/webhook")
async def webhook_mercadopago(request: Request):
    try:
        body = await request.json()
        if not isinstance(body, dict):
            body = {}
    except Exception:
        body = {}

    qp = request.query_params
    evento_tipo = str(
        body.get("type")
        or body.get("topic")
        or qp.get("type")
        or qp.get("topic")
        or ""
    ).strip().lower()

    if evento_tipo and evento_tipo not in ("payment", "payments"):
        return {"received": True}

    data_obj = body.get("data")
    payment_id = (
        (data_obj.get("id") if isinstance(data_obj, dict) else None)
        or qp.get("data.id")
        or qp.get("id")
        or body.get("resource")
    )
    if isinstance(payment_id, str) and "/payments/" in payment_id:
        payment_id = payment_id.rstrip("/").split("/")[-1]

    payment_id_str = str(payment_id).strip() if payment_id is not None else ""
    if not payment_id_str or not re.fullmatch(r"\d+", payment_id_str) or not MP_ACCESS_TOKEN:
        return {"received": True}

    return await asyncio.to_thread(_procesar_webhook_mp, payment_id_str)


# --- REPORTES Y NOTIFICACIONES ---
@app.post("/reportes/crear")
def crear_reporte(
    req: ReporteReq,
    authorization: Optional[str] = Header(None),
):
    _autorizar_usuario_legacy(req.usuario_id, authorization)

    asunto = (req.asunto or "").strip()[:180]
    mensaje = (req.mensaje or "").strip()
    if not asunto or not mensaje:
        raise HTTPException(status_code=400, detail="Escribe el asunto y el mensaje.")

    with db_cursor(dictionary=False) as (_, cur):
        cur.execute("SELECT id FROM fincco_usuarios WHERE id = %s", (req.usuario_id,))
        if not cur.fetchone():
            raise HTTPException(status_code=404, detail="Usuario no encontrado.")

        ahora = datetime.now().strftime("%d/%m/%Y %H:%M")
        cur.execute(
            "INSERT INTO fincco_reportes (usuario_id, asunto, mensaje, creado_en, respuesta_leida) VALUES (%s, %s, %s, %s, 0)",
            (req.usuario_id, asunto, mensaje, ahora),
        )
        return {"ok": True}


@app.get("/reportes/usuario/{usuario_id}")
def listar_reportes_usuario(
    usuario_id: int,
    authorization: Optional[str] = Header(None),
):
    _autorizar_usuario_legacy(usuario_id, authorization)

    with db_cursor(dictionary=True) as (_, cur):
        cur.execute("SELECT * FROM fincco_reportes WHERE usuario_id = %s ORDER BY id DESC", (usuario_id,))
        return {"reportes": cur.fetchall()}


@app.get("/notificaciones/{usuario_id}")
def listar_notificaciones(
    usuario_id: int,
    authorization: Optional[str] = Header(None),
):
    _autorizar_usuario_legacy(usuario_id, authorization)

    with db_cursor(dictionary=True) as (_, cur):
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


@app.post("/notificaciones/marcar-leidas")
def marcar_notificaciones_leidas(authorization: Optional[str] = Header(None)):
    sesion = verificar_usuario(authorization)
    uid = sesion["usuario_id"]

    with db_cursor(dictionary=True) as (_, cur):
        cur.execute(
            """
            SELECT COALESCE(MAX(id), 0) AS max_id
            FROM fincco_notificaciones
            WHERE usuario_id IS NULL OR usuario_id = %s
            """,
            (uid,),
        )
        max_id = int((cur.fetchone() or {}).get("max_id") or 0)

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


# --- PANEL ADMIN SAAS (PROTEGIDO POR SESIÓN DE ADMINISTRADOR) ---
@app.get("/admin/dashboard")
def admin_dashboard(authorization: Optional[str] = Header(None)):
    verificar_admin(authorization)

    with db_cursor(dictionary=True) as (_, cur):
        _sincronizar_estado_vencidos(cur, datetime.now())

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
            u["vence_el"] = _formatear_fecha_corta(u["vence_el"])
            u["es_admin"] = bool(u["es_admin"])
            u["password_configurada"] = bool(u.get("password_configurada") or 0)
            u["password_temporal"] = bool(u.get("password_temporal") or 0)
            u["password_actualizada_en"] = u.get("password_actualizada_en") or ""
            u["ultimo_respaldo"] = u["ultimo_respaldo"] or "Sin respaldo"

        cur.execute("SELECT COALESCE(SUM(monto), 0) AS total FROM fincco_pagos WHERE estado = 'aprobado'")
        ingresos = float((cur.fetchone() or {}).get("total") or 0)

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
    with db_cursor(dictionary=False) as (_, cur):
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

    with db_cursor(dictionary=True) as (_, cur):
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


@app.post("/admin/usuario/estado")
def admin_actualizar_usuario(req: EstadoUsuarioReq, authorization: Optional[str] = Header(None)):
    verificar_admin(authorization)
    estado_req = (req.estado_suscripcion or "").strip().lower()
    if estado_req and estado_req not in ESTADOS_SUSCRIPCION_VALIDOS:
        raise HTTPException(status_code=400, detail="Estado de suscripción inválido.")
    if abs(req.dias_extra) > 3650:
        raise HTTPException(status_code=400, detail="El ajuste de días debe estar entre -3650 y 3650.")

    with db_cursor(dictionary=True) as (_, cur):
        cur.execute(
            "SELECT vence_el, estado_suscripcion, es_admin FROM fincco_usuarios WHERE id = %s FOR UPDATE",
            (req.usuario_id,),
        )
        u = cur.fetchone()
        if not u:
            raise HTTPException(status_code=404, detail="Usuario no encontrado.")

        ahora = datetime.now()
        vence_actual = u["vence_el"] if isinstance(u["vence_el"], datetime) else ahora

        if req.dias_extra > 0:
            base = vence_actual if vence_actual > ahora else ahora
            nueva_fecha = base + timedelta(days=req.dias_extra)
            nuevo_estado = estado_req or "activo"
        elif req.dias_extra < 0:
            nueva_fecha = vence_actual + timedelta(days=req.dias_extra)
            if not u["es_admin"] and nueva_fecha <= ahora:
                nuevo_estado = "vencido"
            else:
                nuevo_estado = estado_req or u["estado_suscripcion"]
        else:
            nueva_fecha = vence_actual
            nuevo_estado = estado_req or u["estado_suscripcion"]

        cur.execute(
            "UPDATE fincco_usuarios SET estado_suscripcion = %s, vence_el = %s WHERE id = %s",
            (nuevo_estado, nueva_fecha, req.usuario_id),
        )
        return {
            "ok": True,
            "vence_el": nueva_fecha.strftime("%Y-%m-%d"),
            "estado_suscripcion": nuevo_estado,
        }


@app.post("/admin/usuario/eliminar")
def admin_eliminar_usuario(req: EliminarUsuarioReq, authorization: Optional[str] = Header(None)):
    verificar_admin(authorization)

    with db_cursor(dictionary=True) as (_, cur):
        cur.execute("SELECT id, es_admin FROM fincco_usuarios WHERE id = %s", (req.usuario_id,))
        user = cur.fetchone()
        if not user:
            raise HTTPException(status_code=404, detail="Usuario no encontrado.")

        if user["es_admin"]:
            raise HTTPException(status_code=400, detail="No se puede eliminar una cuenta de administrador.")

        cur.execute("DELETE FROM fincco_config_negocio WHERE usuario_id = %s", (req.usuario_id,))
        cur.execute("DELETE FROM fincco_producto_imagenes WHERE usuario_id = %s", (req.usuario_id,))
        cur.execute("DELETE FROM fincco_codigos_recuperacion WHERE usuario_id = %s", (req.usuario_id,))
        cur.execute("DELETE FROM fincco_sync_registros WHERE usuario_id = %s", (req.usuario_id,))
        cur.execute("DELETE FROM fincco_notificaciones WHERE usuario_id = %s", (req.usuario_id,))
        cur.execute("DELETE FROM fincco_respaldos WHERE usuario_id = %s", (req.usuario_id,))
        cur.execute("DELETE FROM fincco_reportes WHERE usuario_id = %s", (req.usuario_id,))
        cur.execute("DELETE FROM fincco_pagos WHERE usuario_id = %s", (req.usuario_id,))
        cur.execute("DELETE FROM fincco_usuarios WHERE id = %s", (req.usuario_id,))

        return {"ok": True, "mensaje": f"Usuario #{req.usuario_id} eliminado correctamente."}


@app.post("/admin/reportes/responder")
def admin_responder_reporte(req: ResponderReporteReq, authorization: Optional[str] = Header(None)):
    verificar_admin(authorization)
    respuesta = (req.respuesta_admin or "").strip()
    if not respuesta:
        raise HTTPException(status_code=400, detail="La respuesta no puede estar vacía.")

    with db_cursor(dictionary=True) as (_, cur):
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


@app.post("/admin/notificaciones/enviar")
def admin_enviar_notificacion(req: NotificacionAdminReq, authorization: Optional[str] = Header(None)):
    verificar_admin(authorization)
    titulo = (req.titulo or "").strip()[:160]
    mensaje = (req.mensaje or "").strip()
    if not titulo or not mensaje:
        raise HTTPException(status_code=400, detail="El título y el mensaje son obligatorios.")
    if req.usuario_id is not None and req.usuario_id < 0:
        raise HTTPException(status_code=400, detail="Usuario destino inválido.")

    destino_id = None if not req.usuario_id else req.usuario_id
    with db_cursor(dictionary=False) as (_, cur):
        if destino_id is not None:
            cur.execute("SELECT id FROM fincco_usuarios WHERE id = %s", (destino_id,))
            if not cur.fetchone():
                raise HTTPException(status_code=404, detail="Usuario destino no encontrado.")

        ahora = datetime.now().strftime("%d/%m/%Y %H:%M")
        cur.execute(
            "INSERT INTO fincco_notificaciones (usuario_id, titulo, mensaje, creado_en) VALUES (%s, %s, %s, %s)",
            (destino_id, titulo, mensaje, ahora),
        )
        return {"ok": True}