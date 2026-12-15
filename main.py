import hashlib
import hmac
import os
import secrets
import time
from datetime import datetime, timedelta
from typing import Optional

import requests
from fastapi import FastAPI, Header, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from database import get_conn

app = FastAPI(title="Fincco SaaS API", version="1.2.0")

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


def verificar_admin(authorization: Optional[str]) -> int:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Sesión administrativa requerida.")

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
        if es_admin_str != "1":
            raise HTTPException(status_code=403, detail="No tienes permisos de administrador.")

        user_id = int(user_id_str)
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=403, detail="Token de autorización malformado.")

    # Validación directa contra MySQL
    conn = get_conn()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute("SELECT es_admin FROM fincco_usuarios WHERE id = %s", (user_id,))
        row = cur.fetchone()
        if not row or not row["es_admin"]:
            raise HTTPException(status_code=403, detail="Permisos de administrador revocados en base de datos.")
        return user_id
    finally:
        cur.close()
        conn.close()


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

        cur.execute("""
            CREATE TABLE IF NOT EXISTS fincco_respaldos (
                usuario_id INT PRIMARY KEY,
                datos_json LONGTEXT NOT NULL,
                actualizado_en VARCHAR(40) NOT NULL,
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


class RespaldoReq(BaseModel):
    usuario_id: int
    datos_json: str
    fecha_local: str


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
    return {"status": "ok", "servicio": "Fincco SaaS API"}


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


# --- AUTENTICACIÓN Y VIGENCIA ---
@app.post("/auth/registro")
def registrar_usuario(req: RegistroReq):
    email = req.email.strip().lower()
    if not email or not req.password.strip():
        raise HTTPException(status_code=400, detail="Correo y contraseña obligatorios.")

    conn = get_conn()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute("SELECT id FROM fincco_usuarios WHERE email = %s", (email,))
        if cur.fetchone():
            raise HTTPException(status_code=409, detail="Ese correo ya está registrado.")

        es_admin = 1 if email in ("admin@fincco.com", "tony@fincco.com") else 0
        vence_el = datetime.now() + timedelta(days=15)
        pwd_hash = hash_password(req.password.strip())

        cur.execute(
            """
            INSERT INTO fincco_usuarios (nombre, negocio, email, password_hash, es_admin, estado_suscripcion, vence_el)
            VALUES (%s, %s, %s, %s, %s, 'prueba', %s)
            """,
            (req.nombre.strip() or "Cliente", req.negocio.strip() or "Mi Negocio", email, pwd_hash, es_admin, vence_el),
        )
        user_id = cur.lastrowid

        ahora = datetime.now().strftime("%d/%m/%Y %H:%M")
        cur.execute(
            "INSERT INTO fincco_notificaciones (usuario_id, titulo, mensaje, creado_en) VALUES (%s, %s, %s, %s)",
            (
                user_id,
                "¡Bienvenido a Fincco!",
                "Tienes 15 días de prueba activa. Usa el botón 'Guardar datos actuales en la nube' para respaldar tu negocio.",
                ahora,
            ),
        )

        token = crear_token_sesion(user_id, bool(es_admin))
        return {
            "token": token,
            "usuario": {
                "id": user_id,
                "nombre": req.nombre.strip() or "Cliente",
                "negocio": req.negocio.strip() or "Mi Negocio",
                "email": email,
                "es_admin": bool(es_admin),
                "estado_suscripcion": "prueba",
                "vence_el": vence_el.strftime("%Y-%m-%d"),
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

        vence_dt: datetime = user["vence_el"]
        estado = user["estado_suscripcion"]
        if not user["es_admin"] and vence_dt < datetime.now() and estado != "vencido":
            estado = "vencido"
            cur.execute("UPDATE fincco_usuarios SET estado_suscripcion = 'vencido' WHERE id = %s", (user["id"],))

        cur.execute("SELECT actualizado_en FROM fincco_respaldos WHERE usuario_id = %s", (user["id"],))
        resp = cur.fetchone()

        token = crear_token_sesion(user["id"], bool(user["es_admin"]))
        return {
            "token": token,
            "usuario": {
                "id": user["id"],
                "nombre": user["nombre"],
                "negocio": user["negocio"],
                "email": user["email"],
                "es_admin": bool(user["es_admin"]),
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