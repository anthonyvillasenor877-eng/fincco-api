import os
import secrets
import unicodedata
from datetime import date, datetime, timedelta
from typing import List, Optional

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from database import get_db_connection

app = FastAPI(title="Fincco API", version="3.0.0")

# Permitir conexiones desde Flutter (Android, iOS, Web y Windows)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

CLAVE_MAESTRA_UNIVERSAL = "fincco2026"
CODIGO_INVITACION_BASE = os.getenv("FINCCO_CODIGO_INVITACION", "FINCCO2026").strip().upper()
LLAVE_ACTIVACION_PRO = os.getenv("FINCCO_LLAVE_PRO", "FINCCO-PRO-30").strip().upper()
ADMIN_PANEL_USER = os.getenv("FINCCO_ADMIN_USER", "anthonyvillasenor877@gmail.com").strip()
ADMIN_PANEL_PASS = os.getenv("FINCCO_ADMIN_PASS", "Fincco2026Tony").strip()
DIAS_PRUEBA_GRATIS = 14
PRECIO_PLAN_MENSUAL = 99.0


# --- VERIFICACIÓN AUTOMÁTICA DE ESQUEMA E ÍNDICES AL ARRANCAR ---


def _columna_existe(cursor, tabla: str, columna: str) -> bool:
    cursor.execute(
        """
        SELECT COUNT(*) AS total
        FROM INFORMATION_SCHEMA.COLUMNS
        WHERE TABLE_SCHEMA = DATABASE()
          AND TABLE_NAME = %s
          AND COLUMN_NAME = %s
        """,
        (tabla, columna),
    )
    fila = cursor.fetchone()
    return bool(fila and fila["total"] > 0)


def _asegurar_indice(cursor, nombre_indice: str, tabla: str, columnas: str):
    cursor.execute(
        """
        SELECT COUNT(*) AS total
        FROM INFORMATION_SCHEMA.STATISTICS
        WHERE TABLE_SCHEMA = DATABASE()
          AND TABLE_NAME = %s
          AND INDEX_NAME = %s
        """,
        (tabla, nombre_indice),
    )
    fila = cursor.fetchone()
    if not (fila and fila["total"] > 0):
        cursor.execute(f"CREATE INDEX {nombre_indice} ON {tabla} ({columnas})")


def asegurar_esquema_bd():
    conn = get_db_connection()
    if not conn:
        return
    cursor = conn.cursor(dictionary=True)
    try:
        columnas_cierres = {
            "ganancia_bruta": "DECIMAL(10,2) DEFAULT 0.00",
            "efectivo_esperado": "DECIMAL(10,2) DEFAULT 0.00",
            "efectivo_fisico_contado": "DECIMAL(10,2) DEFAULT 0.00",
            "perdida_caja": "DECIMAL(10,2) DEFAULT 0.00",
            "created_at": "TIMESTAMP DEFAULT CURRENT_TIMESTAMP",
        }
        for col, definicion in columnas_cierres.items():
            if not _columna_existe(cursor, "cierres_diarios", col):
                cursor.execute(
                    f"ALTER TABLE cierres_diarios ADD COLUMN {col} {definicion}"
                )

        columnas_negocios = {
            "fecha_reinicio": "DATETIME NULL",
            "device_id": "VARCHAR(190) NULL",
            "plan_tipo": "VARCHAR(40) DEFAULT 'prueba_gratis'",
            "precio_mensual": "DECIMAL(10,2) DEFAULT 99.00",
            "prueba_usada": "BOOLEAN DEFAULT TRUE",
            "suscripcion_hasta": "DATETIME NULL",
            "tipo_cuenta": "VARCHAR(30) DEFAULT 'comercio'",
            "telefono": "VARCHAR(40) DEFAULT ''",
            "direccion": "VARCHAR(255) DEFAULT ''",
            "envio_domicilio": "BOOLEAN DEFAULT FALSE",
            "calificacion_promedio": "DECIMAL(3,2) DEFAULT 0.00",
            "total_resenas": "INT DEFAULT 0",
        }
        for col, definicion in columnas_negocios.items():
            if not _columna_existe(cursor, "negocios", col):
                cursor.execute(
                    f"ALTER TABLE negocios ADD COLUMN {col} {definicion}"
                )

        columnas_proveedores = {
            "categoria_principal": "VARCHAR(80) DEFAULT 'General'",
            "direccion": "VARCHAR(255) DEFAULT ''",
            "envio_domicilio": "BOOLEAN DEFAULT FALSE",
            "calificacion_promedio": "DECIMAL(3,2) DEFAULT 0.00",
            "total_resenas": "INT DEFAULT 0",
        }
        for col, definicion in columnas_proveedores.items():
            if not _columna_existe(cursor, "proveedores", col):
                cursor.execute(
                    f"ALTER TABLE proveedores ADD COLUMN {col} {definicion}"
                )

        columnas_catalogo = {
            "categoria": "VARCHAR(80) DEFAULT 'General'",
            "stock_disponible": "DECIMAL(10,3) DEFAULT 0.000",
            "costo_unitario": "DECIMAL(10,2) DEFAULT 0.00",
        }
        for col, definicion in columnas_catalogo.items():
            if not _columna_existe(cursor, "catalogo_proveedores", col):
                cursor.execute(
                    f"ALTER TABLE catalogo_proveedores ADD COLUMN {col} {definicion}"
                )

        columnas_ventas = {
            "numero_ticket_turno": "INT DEFAULT 1",
            "nota": "VARCHAR(255) DEFAULT ''",
            "origen": "VARCHAR(40) DEFAULT 'pos'",
        }
        for col, definicion in columnas_ventas.items():
            if not _columna_existe(cursor, "ventas_pos_dia", col):
                cursor.execute(
                    f"ALTER TABLE ventas_pos_dia ADD COLUMN {col} {definicion}"
                )

        if not _columna_existe(cursor, "detalle_ventas_pos", "producto_nombre"):
            cursor.execute(
                "ALTER TABLE detalle_ventas_pos ADD COLUMN producto_nombre VARCHAR(150) DEFAULT ''"
            )

        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS dispositivos_prueba (
                id INT AUTO_INCREMENT PRIMARY KEY,
                device_id VARCHAR(190) NOT NULL UNIQUE,
                primer_negocio_id INT NULL,
                fecha_registro DATETIME DEFAULT CURRENT_TIMESTAMP
            )
            """
        )

        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS codigos_invitacion (
                id INT AUTO_INCREMENT PRIMARY KEY,
                codigo VARCHAR(80) NOT NULL UNIQUE,
                usado BOOLEAN DEFAULT FALSE,
                usado_por_negocio_id INT NULL,
                fecha_uso DATETIME NULL
            )
            """
        )

        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS llaves_activacion_pro (
                id INT AUTO_INCREMENT PRIMARY KEY,
                negocio_id INT NOT NULL,
                codigo_llave VARCHAR(40) NOT NULL UNIQUE,
                dias_otorgados INT NOT NULL DEFAULT 30,
                usada BOOLEAN DEFAULT FALSE,
                fecha_creacion DATETIME DEFAULT CURRENT_TIMESTAMP,
                fecha_uso DATETIME NULL
            )
            """
        )

        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS historial_reabastecimientos (
                id INT AUTO_INCREMENT PRIMARY KEY,
                negocio_id INT NOT NULL,
                insumo_id INT NOT NULL,
                insumo_nombre VARCHAR(150) NOT NULL,
                unidad_medida VARCHAR(50) NOT NULL,
                cantidad DECIMAL(10,3) NOT NULL,
                precio_unitario DECIMAL(10,2) NOT NULL,
                gasto_total DECIMAL(10,2) NOT NULL,
                fecha_hora TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
            """
        )

        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS mensajes_proveedores (
                id INT AUTO_INCREMENT PRIMARY KEY,
                proveedor_id INT NOT NULL,
                proveedor_nombre VARCHAR(150) NOT NULL,
                cliente_negocio_id INT NOT NULL,
                cliente_nombre VARCHAR(150) NOT NULL,
                remitente_usuario_id INT NOT NULL,
                remitente_negocio_id INT NOT NULL,
                remitente_nombre VARCHAR(150) NOT NULL,
                destinatario_negocio_id INT NOT NULL,
                mensaje TEXT NOT NULL,
                leido BOOLEAN DEFAULT FALSE,
                fecha_hora TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
            """
        )

        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS pedidos_proveedores (
                id INT AUTO_INCREMENT PRIMARY KEY,
                catalogo_id INT NOT NULL,
                proveedor_id INT NOT NULL,
                proveedor_negocio_id INT NOT NULL,
                proveedor_nombre VARCHAR(150) NOT NULL,
                comprador_negocio_id INT NOT NULL,
                comprador_usuario_id INT NOT NULL,
                comprador_nombre VARCHAR(150) NOT NULL,
                comprador_telefono VARCHAR(40) DEFAULT '',
                comprador_direccion VARCHAR(255) DEFAULT '',
                insumo_nombre VARCHAR(150) NOT NULL,
                unidad_medida VARCHAR(50) NOT NULL,
                cantidad DECIMAL(10,3) NOT NULL,
                precio_unitario DECIMAL(10,2) NOT NULL,
                costo_unitario DECIMAL(10,2) DEFAULT 0.00,
                total_pedido DECIMAL(10,2) NOT NULL,
                modalidad_entrega VARCHAR(30) DEFAULT 'recoger',
                estado VARCHAR(30) DEFAULT 'pendiente',
                venta_pos_id INT NULL,
                nota_estado VARCHAR(255) DEFAULT '',
                fecha_hora TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
            """
        )

        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS resenas_proveedores (
                id INT AUTO_INCREMENT PRIMARY KEY,
                proveedor_id INT NOT NULL,
                proveedor_negocio_id INT NOT NULL,
                autor_negocio_id INT NOT NULL,
                autor_nombre VARCHAR(150) NOT NULL,
                estrellas INT NOT NULL,
                comentario VARCHAR(255) DEFAULT '',
                fecha_hora TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                UNIQUE KEY uq_resena_prov_autor (proveedor_id, autor_negocio_id)
            )
            """
        )

        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS reportes_proveedores (
                id INT AUTO_INCREMENT PRIMARY KEY,
                proveedor_id INT NOT NULL,
                proveedor_negocio_id INT NOT NULL,
                proveedor_nombre VARCHAR(150) NOT NULL,
                catalogo_id INT NULL,
                reportante_negocio_id INT NOT NULL,
                reportante_nombre VARCHAR(150) NOT NULL,
                motivo VARCHAR(80) NOT NULL,
                detalle TEXT,
                estado VARCHAR(30) DEFAULT 'pendiente',
                fecha_hora TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
            """
        )

        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS notificaciones_sistema (
                id INT AUTO_INCREMENT PRIMARY KEY,
                destinatario_negocio_id INT NOT NULL,
                titulo VARCHAR(120) NOT NULL,
                mensaje TEXT NOT NULL,
                tipo VARCHAR(40) DEFAULT 'admin',
                leido BOOLEAN DEFAULT FALSE,
                fecha_hora TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
            """
        )

        # Índices de alto rendimiento
        _asegurar_indice(
            cursor,
            "idx_msg_hilo_id",
            "mensajes_proveedores",
            "proveedor_id, cliente_negocio_id, id",
        )
        _asegurar_indice(
            cursor,
            "idx_msg_dest_leido",
            "mensajes_proveedores",
            "destinatario_negocio_id, leido, id",
        )
        _asegurar_indice(
            cursor,
            "idx_cat_activo_raiz",
            "catalogo_proveedores",
            "activo, insumo_raiz, precio_unitario",
        )
        _asegurar_indice(
            cursor,
            "idx_cat_categoria",
            "catalogo_proveedores",
            "activo, categoria, precio_unitario",
        )
        _asegurar_indice(
            cursor,
            "idx_usr_negocio",
            "usuarios",
            "negocio_id",
        )
        _asegurar_indice(
            cursor,
            "idx_ventas_neg_cerrado",
            "ventas_pos_dia",
            "negocio_id, cerrado, id",
        )
        _asegurar_indice(
            cursor,
            "idx_ventas_neg_cierre",
            "ventas_pos_dia",
            "negocio_id, cierre_id, id",
        )
        _asegurar_indice(
            cursor,
            "idx_det_venta_id",
            "detalle_ventas_pos",
            "venta_id",
        )
        _asegurar_indice(
            cursor,
            "idx_cierres_neg_fecha",
            "cierres_diarios",
            "negocio_id, fecha, id",
        )
        _asegurar_indice(
            cursor,
            "idx_ped_prov",
            "pedidos_proveedores",
            "proveedor_negocio_id, estado, id",
        )
        _asegurar_indice(
            cursor,
            "idx_ped_comp",
            "pedidos_proveedores",
            "comprador_negocio_id, id",
        )
        _asegurar_indice(
            cursor,
            "idx_notif_dest",
            "notificaciones_sistema",
            "destinatario_negocio_id, leido, id",
        )

        conn.commit()
    except Exception as e:
        conn.rollback()
        print(f"[Aviso esquema BD]: {e}")
    finally:
        cursor.close()
        conn.close()


@app.on_event("startup")
def evento_inicio():
    asegurar_esquema_bd()


# --- FUNCIONES AUXILIARES DE NORMALIZACIÓN, SUSCRIPCIÓN Y CONVERSIÓN ---


def limpiar_texto(texto: str) -> str:
    if not texto:
        return ""
    sin_acentos = "".join(
        c
        for c in unicodedata.normalize("NFD", texto.strip().upper())
        if unicodedata.category(c) != "Mn"
    )
    return " ".join(sin_acentos.split())


def construir_estado_suscripcion(fila_negocio: dict) -> dict:
    ahora = datetime.now()
    hasta_raw = fila_negocio.get("suscripcion_hasta")
    plan_tipo = (fila_negocio.get("plan_tipo") or "prueba_gratis").strip()

    fecha_fin = None
    if isinstance(hasta_raw, datetime):
        fecha_fin = hasta_raw
    elif isinstance(hasta_raw, date):
        fecha_fin = datetime.combine(hasta_raw, datetime.min.time())
    elif isinstance(hasta_raw, str) and hasta_raw.strip():
        try:
            fecha_fin = datetime.fromisoformat(hasta_raw.strip())
        except ValueError:
            fecha_fin = None

    if fecha_fin is None:
        return {
            "plan": "activo",
            "etiqueta_plan": "Plan Estándar",
            "dias_restantes": 30,
            "activa": True,
            "bloqueada": False,
            "precio_mensual": PRECIO_PLAN_MENSUAL,
            "prueba_consumida_en_equipo": bool(fila_negocio.get("prueba_usada")),
        }

    segundos_restantes = (fecha_fin - ahora).total_seconds()
    activa = segundos_restantes > 0
    dias_restantes = max(0, int((segundos_restantes + 86399) // 86400)) if activa else 0

    if plan_tipo == "pro_mensual" and activa:
        etiqueta = "Plan Pro Mensual"
    elif activa:
        etiqueta = "Prueba Gratis"
    else:
        etiqueta = "Prueba Finalizada"

    return {
        "plan": plan_tipo,
        "etiqueta_plan": etiqueta,
        "dias_restantes": dias_restantes,
        "activa": activa,
        "bloqueada": not activa,
        "precio_mensual": float(fila_negocio.get("precio_mensual") or PRECIO_PLAN_MENSUAL),
        "prueba_consumida_en_equipo": bool(fila_negocio.get("prueba_usada")),
    }


def verificar_suscripcion_operativa(cursor, negocio_id: int):
    cursor.execute(
        """
        SELECT plan_tipo, precio_mensual, prueba_usada, suscripcion_hasta
        FROM negocios
        WHERE id = %s
        """,
        (negocio_id,),
    )
    fila = cursor.fetchone()
    if not fila:
        return
    estado = construir_estado_suscripcion(fila)
    if estado["bloqueada"]:
        raise HTTPException(
            status_code=402,
            detail=(
                f"Tu prueba gratuita de {DIAS_PRUEBA_GRATIS} días ha finalizado. "
                f"Activa el Plan Pro (${PRECIO_PLAN_MENSUAL:.0f} MXN/mes) para registrar nuevas operaciones."
            ),
        )


def obtener_raiz_insumo(texto: str, cursor) -> str:
    limpio = limpiar_texto(texto)
    if not limpio:
        return ""
    cursor.execute(
        "SELECT raiz_equivalente FROM sinonimos_insumos WHERE palabra_clave = %s",
        (limpio,),
    )
    fila = cursor.fetchone()
    if fila:
        return fila["raiz_equivalente"]

    if len(limpio) > 4 and limpio.endswith(
        (
            "ONES",
            "ANES",
            "ENES",
            "INES",
            "UNES",
            "ORES",
            "ALES",
            "ELES",
            "ILES",
            "OLES",
            "ULES",
        )
    ):
        return limpio[:-2]
    if len(limpio) > 3 and limpio.endswith("S") and not limpio.endswith("SS"):
        return limpio[:-1]
    return limpio


def calcular_costo_ingrediente(
    cantidad_receta: float,
    unidad_receta: str,
    costo_insumo: float,
    unidad_insumo: str,
) -> float:
    u_rec = limpiar_texto(unidad_receta)
    u_ins = limpiar_texto(unidad_insumo)
    cant = float(cantidad_receta)
    costo = float(costo_insumo)

    if u_ins in ("KILO", "KG") and u_rec in ("G", "GR", "GRAMO", "GRAMOS"):
        return (cant / 1000.0) * costo
    if u_ins in ("LITRO", "L", "LT") and u_rec in ("ML", "MILILITRO", "MILILITROS"):
        return (cant / 1000.0) * costo
    return cant * costo


def convertir_descuento_stock(
    cantidad_receta: float, unidad_receta: str, unidad_insumo: str
) -> float:
    u_rec = limpiar_texto(unidad_receta)
    u_ins = limpiar_texto(unidad_insumo)
    cant = float(cantidad_receta)

    if u_ins in ("KILO", "KG") and u_rec in ("G", "GR", "GRAMO", "GRAMOS"):
        return cant / 1000.0
    if u_ins in ("LITRO", "L", "LT") and u_rec in ("ML", "MILILITRO", "MILILITROS"):
        return cant / 1000.0
    return cant


def _verificar_dueno_catalogo(cursor, catalogo_id: int, usuario_id: Optional[int]):
    cursor.execute(
        """
        SELECT c.id, p.negocio_id, UPPER(p.nombre) AS proveedor_nombre
        FROM catalogo_proveedores c
        JOIN proveedores p ON c.proveedor_id = p.id
        WHERE c.id = %s AND c.activo = TRUE
        """,
        (catalogo_id,),
    )
    fila = cursor.fetchone()
    if not fila:
        raise HTTPException(
            status_code=404, detail="Producto de proveedor no encontrado"
        )

    if usuario_id is not None:
        cursor.execute(
            """
            SELECT u.negocio_id, UPPER(n.nombre) AS nombre_negocio
            FROM usuarios u
            JOIN negocios n ON u.negocio_id = n.id
            WHERE u.id = %s
            """,
            (usuario_id,),
        )
        usr = cursor.fetchone()
        if not usr:
            raise HTTPException(status_code=403, detail="Usuario no autorizado")

        es_mismo_negocio = fila["negocio_id"] == usr["negocio_id"]
        es_mismo_nombre = (
            fila["proveedor_nombre"] or ""
        ).strip() == (usr["nombre_negocio"] or "").strip()
        if not (es_mismo_negocio or es_mismo_nombre):
            raise HTTPException(
                status_code=403,
                detail="Solo el proveedor que publicó este producto puede modificarlo o eliminarlo",
            )


def _validar_credenciales_admin(usuario: str, password: str):
    if (
        usuario.strip() != ADMIN_PANEL_USER
        or password.strip() != ADMIN_PANEL_PASS
    ):
        raise HTTPException(
            status_code=401,
            detail="Usuario o contraseña de administrador incorrectos",
        )


def _crear_codigo_llave_unico() -> str:
    alfabeto = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    bloque1 = "".join(secrets.choice(alfabeto) for _ in range(4))
    bloque2 = "".join(secrets.choice(alfabeto) for _ in range(4))
    return f"PRO-{bloque1}-{bloque2}"


def _obtener_siguiente_ticket_turno(cursor, negocio_id: int) -> int:
    cursor.execute(
        """
        SELECT COALESCE(MAX(numero_ticket_turno), 0) AS max_t
        FROM ventas_pos_dia
        WHERE negocio_id = %s AND cerrado = FALSE
        """,
        (negocio_id,),
    )
    fila = cursor.fetchone()
    return int((fila["max_t"] if fila else 0) or 0) + 1


def _adjuntar_items_a_tickets(cursor, tickets: list):
    if not tickets:
        return
    ids = [int(t["id"]) for t in tickets]
    placeholders = ",".join(["%s"] * len(ids))
    cursor.execute(
        f"""
        SELECT d.venta_id,
               d.producto_id,
               COALESCE(NULLIF(d.producto_nombre, ''), p.nombre, 'Producto') AS producto_nombre,
               d.cantidad,
               d.precio_unitario,
               d.costo_unitario
        FROM detalle_ventas_pos d
        LEFT JOIN productos p ON d.producto_id = p.id
        WHERE d.venta_id IN ({placeholders})
        ORDER BY d.id ASC
        """,
        tuple(ids),
    )
    detalles = cursor.fetchall()
    mapa_items = {tid: [] for tid in ids}
    for det in detalles:
        vid = int(det["venta_id"])
        cant = int(det["cantidad"] or 1)
        pu = float(det["precio_unitario"] or 0)
        cu = float(det["costo_unitario"] or 0)
        mapa_items.setdefault(vid, []).append(
            {
                "producto_id": det["producto_id"],
                "producto_nombre": det["producto_nombre"],
                "cantidad": cant,
                "precio_unitario": pu,
                "costo_unitario": cu,
                "subtotal": round(cant * pu, 2),
            }
        )

    for t in tickets:
        tv = float(t.get("total_venta") or 0)
        tc = float(t.get("costo_receta_total") or 0)
        util = round(tv - tc, 2)
        margen = round((util / tv * 100), 1) if tv > 0 else 0.0
        t["total_venta"] = tv
        t["costo_receta_total"] = tc
        t["utilidad"] = util
        t["margen"] = margen
        t["numero_ticket"] = int(t.get("numero_ticket_turno") or t["id"])
        t["nota"] = (t.get("nota") or "").strip()
        t["items"] = mapa_items.get(int(t["id"]), [])


# --- MODELOS DE DATOS ---


class LoginRequest(BaseModel):
    email: str
    password: str
    device_id: Optional[str] = None


class RegistroRequest(BaseModel):
    nombre: str
    nombre_negocio: Optional[str] = ""
    email: str
    password: str
    codigo_acceso: Optional[str] = ""
    device_id: Optional[str] = None
    tipo_cuenta: Optional[str] = "comercio"
    telefono: Optional[str] = ""
    direccion: Optional[str] = ""


class ActualizarPerfilRequest(BaseModel):
    negocio_id: Optional[int] = None
    usuario_id: Optional[int] = None
    nombre: Optional[str] = None
    nombre_negocio: Optional[str] = None
    telefono: str = ""
    direccion: str = ""
    ciudad: Optional[str] = ""
    tipo_cuenta: Optional[str] = None
    es_proveedor: Optional[bool] = None
    envio_domicilio: Optional[bool] = None
    ofrece_domicilio: Optional[bool] = None


class ActivarSuscripcionRequest(BaseModel):
    negocio_id: int
    llave_activacion: str


class AdminLoginRequest(BaseModel):
    usuario: str
    password: str


class GenerarLlaveAdminRequest(BaseModel):
    admin_usuario: str
    admin_password: str
    negocio_id: int


class AjustarDiasAdminRequest(BaseModel):
    admin_usuario: str
    admin_password: str
    negocio_id: int
    dias_delta: int = 0
    expirar_ahora: bool = False


class NotificarAdminRequest(BaseModel):
    admin_usuario: str
    admin_password: str
    negocio_id: int
    titulo: str = "Aviso del Administrador"
    mensaje: str
    reporte_id: Optional[int] = None


class RecuperarMasterRequest(BaseModel):
    email: str
    clave_maestra: str
    nueva_password: str


class CambiarPasswordRequest(BaseModel):
    usuario_id: int
    password_actual: str
    nueva_password: str


class ReinicioMensualRequest(BaseModel):
    usuario_id: int
    password: str


class NuevoInsumoRequest(BaseModel):
    negocio_id: int
    nombre: str
    unidad_medida: str
    proveedor_id: Optional[int] = None
    costo_unitario_actual: float
    stock_actual: float = 0.0
    stock_minimo: float = 5.0


class ReabastecerInsumoRequest(BaseModel):
    cantidad: float
    nuevo_precio: Optional[float] = None


class IngredienteRecetaInput(BaseModel):
    insumo_id: int
    cantidad_requerida: float
    unidad_receta: str


class NuevoProductoRequest(BaseModel):
    negocio_id: int
    nombre: str
    precio_venta: float
    costo_unitario: float = 0.0
    margen_objetivo: float = 35.0
    ingredientes: List[IngredienteRecetaInput] = []


class EditarProductoRequest(BaseModel):
    nombre: str
    precio_venta: float
    costo_unitario: float = 0.0
    margen_objetivo: float = 35.0
    ingredientes: List[IngredienteRecetaInput] = []


class ItemVentaPOS(BaseModel):
    producto_id: Optional[int] = None
    cantidad: int = 1
    nombre_libre: Optional[str] = None
    precio_libre: Optional[float] = None
    costo_libre: Optional[float] = 0.0


class RegistrarVentaPOSRequest(BaseModel):
    negocio_id: int
    usuario_id: int
    items: List[ItemVentaPOS]
    monto_recibido: float
    nota: Optional[str] = ""


class CierreDiaPOSRequest(BaseModel):
    negocio_id: int
    usuario_id: int
    efectivo_fisico_contado: float
    gastos_operativos_dia: float = 0.0
    notas: Optional[str] = ""


class PublicarProveedorRequest(BaseModel):
    usuario_id: Optional[int] = None
    negocio_id: Optional[int] = None
    nombre_negocio: Optional[str] = ""
    insumo_nombre: str
    categoria: str = "General"
    precio_unitario: float
    costo_unitario: float = 0.0
    stock_disponible: float = 1.0
    unidad_medida: str
    telefono: Optional[str] = ""
    direccion: Optional[str] = ""
    ciudad: Optional[str] = ""
    colonia: Optional[str] = ""
    calle: Optional[str] = ""
    numero_casa: Optional[str] = ""
    codigo_postal: Optional[str] = ""
    horario_venta: Optional[str] = "Todo el día"


class EditarPrecioProveedorRequest(BaseModel):
    precio_unitario: float
    stock_disponible: Optional[float] = None
    costo_unitario: Optional[float] = None
    usuario_id: Optional[int] = None


class FavoritoProveedorRequest(BaseModel):
    negocio_id: int
    catalogo_id: int


class NuevoProveedor(BaseModel):
    negocio_id: int
    nombre: str
    telefono: Optional[str] = ""
    categoria: Optional[str] = ""
    ciudad: Optional[str] = ""


class EnviarMensajeProveedorRequest(BaseModel):
    proveedor_id: int
    cliente_negocio_id: int
    remitente_usuario_id: int
    remitente_negocio_id: int
    mensaje: str


class CrearPedidoProveedorRequest(BaseModel):
    catalogo_id: int
    comprador_negocio_id: int
    comprador_usuario_id: int
    cantidad: float
    modalidad_entrega: str = "recoger"  # 'domicilio' o 'recoger'


class ResponderPedidoProveedorRequest(BaseModel):
    negocio_id: int
    accion: str  # 'aceptar', 'cancelar', 'sin_respuesta', 'concretar_ticket'


class CrearResenaProveedorRequest(BaseModel):
    proveedor_id: int
    autor_negocio_id: int
    estrellas: int
    comentario: str = ""


class CrearReporteProveedorRequest(BaseModel):
    proveedor_id: int
    catalogo_id: Optional[int] = None
    reportante_negocio_id: int
    motivo: str
    detalle: str = ""


# --- ENDPOINTS GENERALES, PERFIL, SEGURIDAD Y PANEL ADMIN ---


@app.get("/")
def inicio():
    return {"estado": "ok", "sistema": "Fincco API v3.0 operando"}


@app.post("/login")
def iniciar_sesion(datos: LoginRequest):
    conn = get_db_connection()
    if not conn:
        raise HTTPException(status_code=500, detail="Sin conexión a la base de datos")
    cursor = conn.cursor(dictionary=True)
    try:
        correo = datos.email.strip().lower()
        clave = datos.password.strip()

        if clave == CLAVE_MAESTRA_UNIVERSAL:
            cursor.execute(
                """
                SELECT id, negocio_id, nombre, email
                FROM usuarios
                WHERE LOWER(email) = %s
                """,
                (correo,),
            )
            usuario_exist = cursor.fetchone()
            if not usuario_exist:
                raise HTTPException(
                    status_code=404,
                    detail="No existe una cuenta registrada con ese correo",
                )
            return {
                "status": "master_reset",
                "email": usuario_exist["email"],
                "nombre": usuario_exist["nombre"],
                "mensaje": "Clave maestra aceptada. Crea una nueva contraseña para este correo.",
            }

        cursor.execute(
            """
            SELECT u.id, u.negocio_id, u.nombre, u.email, u.rol,
                   n.nombre AS nombre_negocio, n.plan_tipo, n.precio_mensual,
                   n.prueba_usada, n.suscripcion_hasta, n.device_id,
                   COALESCE(n.tipo_cuenta, 'comercio') AS tipo_cuenta,
                   COALESCE(n.telefono, '') AS telefono,
                   COALESCE(n.direccion, '') AS direccion,
                   COALESCE(n.envio_domicilio, FALSE) AS envio_domicilio,
                   COALESCE(n.calificacion_promedio, 0) AS calificacion_promedio,
                   COALESCE(n.total_resenas, 0) AS total_resenas
            FROM usuarios u
            JOIN negocios n ON u.negocio_id = n.id
            WHERE LOWER(u.email) = %s AND u.password_hash = %s
            """,
            (correo, clave),
        )
        usuario = cursor.fetchone()
        if not usuario:
            raise HTTPException(
                status_code=401, detail="Correo o contraseña incorrectos"
            )

        device_clean = (datos.device_id or "").strip()[:190]
        if device_clean and not usuario.get("device_id"):
            cursor.execute(
                "UPDATE negocios SET device_id = %s WHERE id = %s",
                (device_clean, usuario["negocio_id"]),
            )
            conn.commit()

        suscripcion = construir_estado_suscripcion(usuario)
        usuario["status"] = "ok"
        usuario["envio_domicilio"] = bool(usuario.get("envio_domicilio"))
        usuario["ofrece_domicilio"] = usuario["envio_domicilio"]
        usuario["es_proveedor"] = (usuario.get("tipo_cuenta") or "").strip().lower() == "proveedor"
        usuario["calificacion_promedio"] = float(usuario.get("calificacion_promedio") or 0)
        usuario["total_resenas"] = int(usuario.get("total_resenas") or 0)
        usuario["suscripcion"] = suscripcion
        usuario["dias_prueba_restantes"] = suscripcion["dias_restantes"]
        return usuario
    finally:
        cursor.close()
        conn.close()


@app.post("/registro")
def registrar_usuario(datos: RegistroRequest):
    conn = get_db_connection()
    if not conn:
        raise HTTPException(status_code=500, detail="Sin conexión a la base de datos")
    cursor = conn.cursor(dictionary=True)
    try:
        correo = datos.email.strip().lower()
        if not correo or not datos.password.strip():
            raise HTTPException(
                status_code=400, detail="Debes ingresar correo y contraseña"
            )

        codigo_ingresado = (datos.codigo_acceso or "").strip().upper()
        if not codigo_ingresado:
            raise HTTPException(
                status_code=400,
                detail="Ingresa tu código de acceso para crear la cuenta",
            )

        codigo_unico_id = None
        if codigo_ingresado != CODIGO_INVITACION_BASE:
            cursor.execute(
                """
                SELECT id, usado
                FROM codigos_invitacion
                WHERE UPPER(codigo) = %s
                """,
                (codigo_ingresado,),
            )
            fila_cod = cursor.fetchone()
            if not fila_cod:
                raise HTTPException(
                    status_code=403, detail="Código de acceso inválido"
                )
            if fila_cod["usado"]:
                raise HTTPException(
                    status_code=403, detail="Este código de acceso ya fue utilizado"
                )
            codigo_unico_id = fila_cod["id"]

        cursor.execute("SELECT id FROM usuarios WHERE LOWER(email) = %s", (correo,))
        if cursor.fetchone():
            raise HTTPException(
                status_code=400, detail="Este correo ya está registrado"
            )

        device_clean = (datos.device_id or "").strip()[:190]
        ya_tuvo_prueba = False
        if device_clean:
            cursor.execute(
                "SELECT id FROM dispositivos_prueba WHERE device_id = %s",
                (device_clean,),
            )
            if cursor.fetchone():
                ya_tuvo_prueba = True

        ahora = datetime.now()
        if ya_tuvo_prueba:
            fecha_fin_prueba = ahora - timedelta(seconds=1)
            plan_inicial = "prueba_vencida"
        else:
            fecha_fin_prueba = ahora + timedelta(days=DIAS_PRUEBA_GRATIS)
            plan_inicial = "prueba_gratis"

        nombre_usr = datos.nombre.strip() or correo.split("@")[0].capitalize()
        nombre_neg = (datos.nombre_negocio or "").strip() or f"Negocio de {nombre_usr}"
        tipo_cta = (
            "proveedor"
            if (datos.tipo_cuenta or "").strip().lower() == "proveedor"
            else "comercio"
        )
        tel_clean = (datos.telefono or "").strip()
        dir_clean = (datos.direccion or "").strip()

        cursor.execute(
            """
            INSERT INTO negocios
            (nombre, porcentaje_sat, device_id, plan_tipo, precio_mensual, prueba_usada, suscripcion_hasta,
             tipo_cuenta, telefono, direccion, envio_domicilio)
            VALUES (%s, %s, %s, %s, %s, TRUE, %s, %s, %s, %s, FALSE)
            """,
            (
                nombre_neg,
                1.50,
                device_clean or None,
                plan_inicial,
                PRECIO_PLAN_MENSUAL,
                fecha_fin_prueba,
                tipo_cta,
                tel_clean,
                dir_clean,
            ),
        )
        negocio_id = cursor.lastrowid

        if device_clean and not ya_tuvo_prueba:
            cursor.execute(
                """
                INSERT IGNORE INTO dispositivos_prueba (device_id, primer_negocio_id)
                VALUES (%s, %s)
                """,
                (device_clean, negocio_id),
            )

        if codigo_unico_id is not None:
            cursor.execute(
                """
                UPDATE codigos_invitacion
                SET usado = TRUE, usado_por_negocio_id = %s, fecha_uso = NOW()
                WHERE id = %s
                """,
                (negocio_id, codigo_unico_id),
            )

        cursor.execute(
            """
            INSERT INTO usuarios (negocio_id, nombre, email, password_hash, rol)
            VALUES (%s, %s, %s, %s, 'dueno')
            """,
            (negocio_id, nombre_usr, correo, datos.password.strip()),
        )
        usuario_id = cursor.lastrowid

        conn.commit()
        suscripcion = construir_estado_suscripcion(
            {
                "plan_tipo": plan_inicial,
                "precio_mensual": PRECIO_PLAN_MENSUAL,
                "prueba_usada": True,
                "suscripcion_hasta": fecha_fin_prueba,
            }
        )
        return {
            "status": "ok",
            "id": usuario_id,
            "negocio_id": negocio_id,
            "nombre": nombre_usr,
            "email": correo,
            "rol": "dueno",
            "nombre_negocio": nombre_neg,
            "tipo_cuenta": tipo_cta,
            "es_proveedor": tipo_cta == "proveedor",
            "telefono": tel_clean,
            "direccion": dir_clean,
            "envio_domicilio": False,
            "ofrece_domicilio": False,
            "suscripcion": suscripcion,
            "dias_prueba_restantes": suscripcion["dias_restantes"],
        }
    except HTTPException:
        conn.rollback()
        raise
    except Exception as e:
        conn.rollback()
        raise HTTPException(status_code=400, detail=str(e))
    finally:
        cursor.close()
        conn.close()


@app.get("/perfil/{negocio_id}")
def obtener_perfil_negocio(negocio_id: int):
    conn = get_db_connection()
    if not conn:
        raise HTTPException(status_code=500, detail="Sin conexión a la base de datos")
    cursor = conn.cursor(dictionary=True)
    try:
        cursor.execute(
            """
            SELECT n.id AS negocio_id,
                   n.nombre AS nombre_negocio,
                   COALESCE(n.tipo_cuenta, 'comercio') AS tipo_cuenta,
                   COALESCE(n.telefono, '') AS telefono,
                   COALESCE(n.direccion, '') AS direccion,
                   COALESCE(n.envio_domicilio, FALSE) AS envio_domicilio,
                   COALESCE(n.calificacion_promedio, 0) AS calificacion_promedio,
                   COALESCE(n.total_resenas, 0) AS total_resenas,
                   (SELECT u.nombre FROM usuarios u WHERE u.negocio_id = n.id ORDER BY u.id ASC LIMIT 1) AS nombre_usuario
            FROM negocios n
            WHERE n.id = %s
            """,
            (negocio_id,),
        )
        perfil = cursor.fetchone()
        if not perfil:
            raise HTTPException(status_code=404, detail="Perfil no encontrado")
        envio_bool = bool(perfil["envio_domicilio"])
        es_prov = (perfil.get("tipo_cuenta") or "").strip().lower() == "proveedor"
        perfil["envio_domicilio"] = envio_bool
        perfil["ofrece_domicilio"] = envio_bool
        perfil["es_proveedor"] = es_prov
        perfil["ciudad"] = perfil.get("direccion") or ""
        perfil["calificacion_promedio"] = float(perfil["calificacion_promedio"] or 0)
        perfil["total_resenas"] = int(perfil["total_resenas"] or 0)
        return perfil
    finally:
        cursor.close()
        conn.close()


@app.put("/perfil/{negocio_id}")
def actualizar_perfil_negocio(negocio_id: int, datos: ActualizarPerfilRequest):
    conn = get_db_connection()
    if not conn:
        raise HTTPException(status_code=500, detail="Sin conexión a la base de datos")
    cursor = conn.cursor(dictionary=True)
    try:
        cursor.execute(
            """
            SELECT id, nombre,
                   COALESCE(tipo_cuenta, 'comercio') AS tipo_cuenta,
                   COALESCE(envio_domicilio, FALSE) AS envio_domicilio
            FROM negocios
            WHERE id = %s
            """,
            (negocio_id,),
        )
        neg = cursor.fetchone()
        if not neg:
            raise HTTPException(status_code=404, detail="Negocio no encontrado")

        nombre_final = (
            datos.nombre_negocio.strip()
            if (datos.nombre_negocio and datos.nombre_negocio.strip())
            else neg["nombre"]
        )

        if datos.es_proveedor is not None:
            tipo_cta = "proveedor" if datos.es_proveedor else "comercio"
        elif datos.tipo_cuenta is not None:
            tipo_cta = (
                "proveedor"
                if datos.tipo_cuenta.strip().lower() == "proveedor"
                else "comercio"
            )
        else:
            tipo_cta = (neg.get("tipo_cuenta") or "comercio").strip().lower()

        if datos.ofrece_domicilio is not None:
            envio_bool = bool(datos.ofrece_domicilio)
        elif datos.envio_domicilio is not None:
            envio_bool = bool(datos.envio_domicilio)
        else:
            envio_bool = bool(neg.get("envio_domicilio"))

        tel_clean = datos.telefono.strip()
        dir_clean = datos.direccion.strip() or (datos.ciudad or "").strip()
        ciudad_clean = (datos.ciudad or "").strip() or dir_clean

        cursor.execute(
            """
            UPDATE negocios
            SET nombre = %s,
                tipo_cuenta = %s,
                telefono = %s,
                direccion = %s,
                envio_domicilio = %s
            WHERE id = %s
            """,
            (nombre_final, tipo_cta, tel_clean, dir_clean, envio_bool, negocio_id),
        )

        if datos.nombre and datos.nombre.strip():
            if datos.usuario_id is not None:
                cursor.execute(
                    "UPDATE usuarios SET nombre = %s WHERE id = %s AND negocio_id = %s",
                    (datos.nombre.strip(), datos.usuario_id, negocio_id),
                )
            else:
                cursor.execute(
                    """
                    UPDATE usuarios
                    SET nombre = %s
                    WHERE negocio_id = %s
                    ORDER BY id ASC
                    LIMIT 1
                    """,
                    (datos.nombre.strip(), negocio_id),
                )

        # Sincronizar datos predeterminados en tabla proveedores si tiene ficha activa
        cursor.execute(
            """
            UPDATE proveedores
            SET nombre = %s,
                telefono = %s,
                direccion = %s,
                ciudad = %s,
                envio_domicilio = %s
            WHERE negocio_id = %s
            """,
            (
                nombre_final.upper(),
                tel_clean,
                dir_clean,
                ciudad_clean,
                envio_bool,
                negocio_id,
            ),
        )

        conn.commit()
        return {
            "status": "ok",
            "mensaje": "Perfil actualizado correctamente",
            "perfil": {
                "negocio_id": negocio_id,
                "nombre_usuario": (datos.nombre or "").strip(),
                "nombre_negocio": nombre_final,
                "tipo_cuenta": tipo_cta,
                "es_proveedor": tipo_cta == "proveedor",
                "telefono": tel_clean,
                "direccion": dir_clean,
                "ciudad": ciudad_clean,
                "envio_domicilio": envio_bool,
                "ofrece_domicilio": envio_bool,
            },
        }
    except HTTPException:
        conn.rollback()
        raise
    except Exception as e:
        conn.rollback()
        raise HTTPException(status_code=400, detail=str(e))
    finally:
        cursor.close()
        conn.close()


@app.get("/suscripcion/{negocio_id}")
def consultar_suscripcion(negocio_id: int):
    conn = get_db_connection()
    if not conn:
        raise HTTPException(status_code=500, detail="Sin conexión a la base de datos")
    cursor = conn.cursor(dictionary=True)
    try:
        cursor.execute(
            """
            SELECT plan_tipo, precio_mensual, prueba_usada, suscripcion_hasta
            FROM negocios
            WHERE id = %s
            """,
            (negocio_id,),
        )
        fila = cursor.fetchone()
        if not fila:
            raise HTTPException(status_code=404, detail="Negocio no encontrado")
        return construir_estado_suscripcion(fila)
    finally:
        cursor.close()
        conn.close()


@app.post("/admin/login")
def login_administrador(datos: AdminLoginRequest):
    _validar_credenciales_admin(datos.usuario, datos.password)
    return {"status": "ok", "mensaje": "Acceso de administrador autorizado"}


@app.get("/admin/cuentas")
def listar_cuentas_admin(
    admin_usuario: str = Query(...),
    admin_password: str = Query(...),
    q: str = Query(default=""),
):
    _validar_credenciales_admin(admin_usuario, admin_password)
    conn = get_db_connection()
    if not conn:
        raise HTTPException(status_code=500, detail="Sin conexión a la base de datos")
    cursor = conn.cursor(dictionary=True)
    try:
        termino = q.strip().lower()
        if termino:
            cursor.execute(
                """
                SELECT u.id AS usuario_id, u.negocio_id, u.nombre AS nombre_usuario,
                       u.email, u.rol, n.nombre AS nombre_negocio,
                       COALESCE(n.tipo_cuenta, 'comercio') AS tipo_cuenta,
                       COALESCE(n.telefono, '') AS telefono,
                       n.plan_tipo, n.precio_mensual, n.prueba_usada, n.suscripcion_hasta
                FROM usuarios u
                JOIN negocios n ON u.negocio_id = n.id
                WHERE LOWER(u.email) LIKE %s OR LOWER(n.nombre) LIKE %s
                ORDER BY n.suscripcion_hasta ASC, u.id DESC
                """,
                (f"%{termino}%", f"%{termino}%"),
            )
        else:
            cursor.execute(
                """
                SELECT u.id AS usuario_id, u.negocio_id, u.nombre AS nombre_usuario,
                       u.email, u.rol, n.nombre AS nombre_negocio,
                       COALESCE(n.tipo_cuenta, 'comercio') AS tipo_cuenta,
                       COALESCE(n.telefono, '') AS telefono,
                       n.plan_tipo, n.precio_mensual, n.prueba_usada, n.suscripcion_hasta
                FROM usuarios u
                JOIN negocios n ON u.negocio_id = n.id
                ORDER BY n.suscripcion_hasta ASC, u.id DESC
                """
            )

        filas = cursor.fetchall()
        cuentas = []
        for f in filas:
            estado = construir_estado_suscripcion(f)
            hasta = f.get("suscripcion_hasta")
            vence_str = (
                hasta.strftime("%d/%m/%Y %H:%M")
                if isinstance(hasta, datetime)
                else "Sin fecha límite"
            )

            cursor.execute(
                """
                SELECT codigo_llave, DATE_FORMAT(fecha_creacion, '%d/%m/%Y %H:%i') AS creada
                FROM llaves_activacion_pro
                WHERE negocio_id = %s AND usada = FALSE
                ORDER BY id DESC
                LIMIT 1
                """,
                (f["negocio_id"],),
            )
            llave_pend = cursor.fetchone()

            cuentas.append(
                {
                    "usuario_id": f["usuario_id"],
                    "negocio_id": f["negocio_id"],
                    "nombre_usuario": f["nombre_usuario"],
                    "email": f["email"],
                    "nombre_negocio": f["nombre_negocio"],
                    "tipo_cuenta": f["tipo_cuenta"],
                    "telefono": f["telefono"],
                    "plan": estado["plan"],
                    "etiqueta_plan": estado["etiqueta_plan"],
                    "dias_restantes": estado["dias_restantes"],
                    "activa": estado["activa"],
                    "bloqueada": estado["bloqueada"],
                    "vence_el": vence_str,
                    "llave_pendiente": llave_pend["codigo_llave"] if llave_pend else None,
                    "llave_creada_el": llave_pend["creada"] if llave_pend else None,
                }
            )
        return cuentas
    finally:
        cursor.close()
        conn.close()


@app.post("/admin/generar-llave")
def generar_llave_unica_cliente(datos: GenerarLlaveAdminRequest):
    _validar_credenciales_admin(datos.admin_usuario, datos.admin_password)
    conn = get_db_connection()
    if not conn:
        raise HTTPException(status_code=500, detail="Sin conexión a la base de datos")
    cursor = conn.cursor(dictionary=True)
    try:
        cursor.execute(
            "SELECT id, nombre FROM negocios WHERE id = %s", (datos.negocio_id,)
        )
        neg = cursor.fetchone()
        if not neg:
            raise HTTPException(status_code=404, detail="Negocio no encontrado")

        codigo = _crear_codigo_llave_unico()
        cursor.execute(
            """
            INSERT INTO llaves_activacion_pro (negocio_id, codigo_llave, dias_otorgados, usada)
            VALUES (%s, %s, 30, FALSE)
            """,
            (datos.negocio_id, codigo),
        )
        conn.commit()
        return {
            "codigo_llave": codigo,
            "negocio_nombre": neg["nombre"],
            "mensaje": "Llave única de 30 días creada correctamente",
        }
    finally:
        cursor.close()
        conn.close()


@app.post("/admin/ajustar-dias")
def ajustar_dias_cuenta_admin(datos: AjustarDiasAdminRequest):
    _validar_credenciales_admin(datos.admin_usuario, datos.admin_password)
    conn = get_db_connection()
    if not conn:
        raise HTTPException(status_code=500, detail="Sin conexión a la base de datos")
    cursor = conn.cursor(dictionary=True)
    try:
        cursor.execute(
            """
            SELECT id, nombre, plan_tipo, precio_mensual, prueba_usada, suscripcion_hasta
            FROM negocios
            WHERE id = %s
            """,
            (datos.negocio_id,),
        )
        neg = cursor.fetchone()
        if not neg:
            raise HTTPException(status_code=404, detail="Negocio no encontrado")

        ahora = datetime.now()
        if datos.expirar_ahora:
            nueva_fecha = ahora - timedelta(seconds=1)
            nuevo_plan = "prueba_vencida"
            msg = f"Suscripción de {neg['nombre']} marcada como vencida (0 días)"
        else:
            hasta_actual = neg.get("suscripcion_hasta")
            base_fecha = (
                hasta_actual
                if isinstance(hasta_actual, datetime)
                else ahora
            )
            nueva_fecha = base_fecha + timedelta(days=int(datos.dias_delta))
            if nueva_fecha <= ahora:
                nuevo_plan = "prueba_vencida"
            else:
                plan_previo = (neg.get("plan_tipo") or "prueba_gratis").strip()
                nuevo_plan = (
                    "pro_mensual" if plan_previo == "pro_mensual" else "prueba_gratis"
                )
            accion = "sumaron" if datos.dias_delta >= 0 else "restaron"
            msg = f"Se {accion} {abs(datos.dias_delta)} días a {neg['nombre']}"

        cursor.execute(
            """
            UPDATE negocios
            SET plan_tipo = %s, suscripcion_hasta = %s
            WHERE id = %s
            """,
            (nuevo_plan, nueva_fecha, datos.negocio_id),
        )
        conn.commit()

        estado = construir_estado_suscripcion(
            {
                "plan_tipo": nuevo_plan,
                "precio_mensual": neg.get("precio_mensual") or PRECIO_PLAN_MENSUAL,
                "prueba_usada": True,
                "suscripcion_hasta": nueva_fecha,
            }
        )
        return {"mensaje": msg, "suscripcion": estado}
    except HTTPException:
        conn.rollback()
        raise
    except Exception as e:
        conn.rollback()
        raise HTTPException(status_code=400, detail=str(e))
    finally:
        cursor.close()
        conn.close()


@app.delete("/admin/cuentas/{negocio_id}")
def eliminar_cuenta_admin(
    negocio_id: int,
    admin_usuario: str = Query(...),
    admin_password: str = Query(...),
):
    _validar_credenciales_admin(admin_usuario, admin_password)
    if negocio_id == 1:
        raise HTTPException(
            status_code=400,
            detail="No se puede eliminar la cuenta principal del sistema (ID 1)",
        )

    conn = get_db_connection()
    if not conn:
        raise HTTPException(status_code=500, detail="Sin conexión a la base de datos")
    cursor = conn.cursor(dictionary=True)
    try:
        cursor.execute("SELECT id, nombre FROM negocios WHERE id = %s", (negocio_id,))
        neg = cursor.fetchone()
        if not neg:
            raise HTTPException(status_code=404, detail="Cuenta no encontrada")

        cursor.execute(
            "SELECT id FROM proveedores WHERE negocio_id = %s", (negocio_id,)
        )
        provs = cursor.fetchall()
        for p in provs:
            cursor.execute(
                """
                DELETE f FROM proveedores_favoritos f
                JOIN catalogo_proveedores c ON f.catalogo_id = c.id
                WHERE c.proveedor_id = %s
                """,
                (p["id"],),
            )
            cursor.execute(
                "DELETE FROM catalogo_proveedores WHERE proveedor_id = %s",
                (p["id"],),
            )
        cursor.execute("DELETE FROM proveedores WHERE negocio_id = %s", (negocio_id,))
        cursor.execute(
            "DELETE FROM proveedores_favoritos WHERE negocio_id = %s", (negocio_id,)
        )
        cursor.execute(
            "DELETE FROM resenas_proveedores WHERE proveedor_negocio_id = %s OR autor_negocio_id = %s",
            (negocio_id, negocio_id),
        )
        cursor.execute(
            "DELETE FROM reportes_proveedores WHERE proveedor_negocio_id = %s OR reportante_negocio_id = %s",
            (negocio_id, negocio_id),
        )
        cursor.execute(
            "DELETE FROM pedidos_proveedores WHERE proveedor_negocio_id = %s OR comprador_negocio_id = %s",
            (negocio_id, negocio_id),
        )
        cursor.execute(
            "DELETE FROM notificaciones_sistema WHERE destinatario_negocio_id = %s",
            (negocio_id,),
        )
        cursor.execute(
            """
            DELETE FROM mensajes_proveedores
            WHERE cliente_negocio_id = %s
               OR remitente_negocio_id = %s
               OR destinatario_negocio_id = %s
            """,
            (negocio_id, negocio_id, negocio_id),
        )
        cursor.execute(
            "DELETE FROM llaves_activacion_pro WHERE negocio_id = %s", (negocio_id,)
        )
        cursor.execute(
            "DELETE FROM historial_reabastecimientos WHERE negocio_id = %s",
            (negocio_id,),
        )
        cursor.execute(
            """
            DELETE d FROM detalle_ventas_pos d
            JOIN ventas_pos_dia v ON d.venta_id = v.id
            WHERE v.negocio_id = %s
            """,
            (negocio_id,),
        )
        cursor.execute(
            "DELETE FROM ventas_pos_dia WHERE negocio_id = %s", (negocio_id,)
        )
        cursor.execute(
            "DELETE FROM cierres_diarios WHERE negocio_id = %s", (negocio_id,)
        )
        cursor.execute(
            """
            DELETE r FROM recetas_productos r
            JOIN productos p ON r.producto_id = p.id
            WHERE p.negocio_id = %s
            """,
            (negocio_id,),
        )
        cursor.execute("DELETE FROM productos WHERE negocio_id = %s", (negocio_id,))
        cursor.execute("DELETE FROM insumos WHERE negocio_id = %s", (negocio_id,))
        cursor.execute(
            "UPDATE dispositivos_prueba SET primer_negocio_id = NULL WHERE primer_negocio_id = %s",
            (negocio_id,),
        )
        cursor.execute("DELETE FROM usuarios WHERE negocio_id = %s", (negocio_id,))
        cursor.execute("DELETE FROM negocios WHERE id = %s", (negocio_id,))

        conn.commit()
        return {"mensaje": f"Cuenta '{neg['nombre']}' eliminada permanentemente"}
    except HTTPException:
        conn.rollback()
        raise
    except Exception as e:
        conn.rollback()
        raise HTTPException(status_code=400, detail=str(e))
    finally:
        cursor.close()
        conn.close()


@app.get("/admin/publicaciones")
def listar_publicaciones_proveedores_admin(
    admin_usuario: str = Query(...),
    admin_password: str = Query(...),
    q: str = Query(default=""),
):
    _validar_credenciales_admin(admin_usuario, admin_password)
    conn = get_db_connection()
    if not conn:
        raise HTTPException(status_code=500, detail="Sin conexión a la base de datos")
    cursor = conn.cursor(dictionary=True)
    try:
        termino = limpiar_texto(q)
        if termino:
            cursor.execute(
                """
                SELECT c.id AS catalogo_id, c.insumo_nombre, COALESCE(c.categoria, 'General') AS categoria,
                       c.precio_unitario, c.unidad_medida, COALESCE(c.stock_disponible, 0) AS stock_disponible,
                       p.id AS proveedor_id, p.negocio_id, UPPER(p.nombre) AS proveedor_nombre,
                       p.telefono, COALESCE(p.direccion, p.ciudad, '') AS direccion,
                       n.plan_tipo, n.precio_mensual, n.prueba_usada, n.suscripcion_hasta
                FROM catalogo_proveedores c
                JOIN proveedores p ON c.proveedor_id = p.id
                LEFT JOIN negocios n ON p.negocio_id = n.id
                WHERE c.activo = TRUE
                  AND (UPPER(c.insumo_nombre) LIKE %s OR UPPER(p.nombre) LIKE %s OR UPPER(c.categoria) LIKE %s)
                ORDER BY c.id DESC
                """,
                (f"%{termino}%", f"%{termino}%", f"%{termino}%"),
            )
        else:
            cursor.execute(
                """
                SELECT c.id AS catalogo_id, c.insumo_nombre, COALESCE(c.categoria, 'General') AS categoria,
                       c.precio_unitario, c.unidad_medida, COALESCE(c.stock_disponible, 0) AS stock_disponible,
                       p.id AS proveedor_id, p.negocio_id, UPPER(p.nombre) AS proveedor_nombre,
                       p.telefono, COALESCE(p.direccion, p.ciudad, '') AS direccion,
                       n.plan_tipo, n.precio_mensual, n.prueba_usada, n.suscripcion_hasta
                FROM catalogo_proveedores c
                JOIN proveedores p ON c.proveedor_id = p.id
                LEFT JOIN negocios n ON p.negocio_id = n.id
                WHERE c.activo = TRUE
                ORDER BY c.id DESC
                """
            )

        filas = cursor.fetchall()
        salida = []
        for f in filas:
            estado = construir_estado_suscripcion(f)
            salida.append(
                {
                    "catalogo_id": f["catalogo_id"],
                    "proveedor_id": f["proveedor_id"],
                    "negocio_id": f["negocio_id"],
                    "proveedor_nombre": f["proveedor_nombre"],
                    "telefono": f["telefono"] or "",
                    "ciudad": f["direccion"] or "",
                    "categoria": f["categoria"],
                    "insumo_nombre": f["insumo_nombre"],
                    "precio_unitario": float(f["precio_unitario"] or 0),
                    "stock_disponible": float(f["stock_disponible"] or 0),
                    "unidad_medida": f["unidad_medida"],
                    "suscripcion_activa": estado["activa"],
                    "dias_restantes": estado["dias_restantes"],
                    "etiqueta_plan": estado["etiqueta_plan"],
                }
            )
        salida.sort(key=lambda x: (x["suscripcion_activa"], -x["catalogo_id"]))
        return salida
    finally:
        cursor.close()
        conn.close()


@app.delete("/admin/publicaciones/{catalogo_id}")
def eliminar_publicacion_admin(
    catalogo_id: int,
    admin_usuario: str = Query(...),
    admin_password: str = Query(...),
):
    _validar_credenciales_admin(admin_usuario, admin_password)
    conn = get_db_connection()
    if not conn:
        raise HTTPException(status_code=500, detail="Sin conexión a la base de datos")
    cursor = conn.cursor(dictionary=True)
    try:
        cursor.execute(
            """
            SELECT c.id, c.insumo_nombre, UPPER(p.nombre) AS proveedor_nombre
            FROM catalogo_proveedores c
            JOIN proveedores p ON c.proveedor_id = p.id
            WHERE c.id = %s AND c.activo = TRUE
            """,
            (catalogo_id,),
        )
        pub = cursor.fetchone()
        if not pub:
            raise HTTPException(
                status_code=404, detail="Publicación no encontrada o ya eliminada"
            )

        cursor.execute(
            "DELETE FROM proveedores_favoritos WHERE catalogo_id = %s",
            (catalogo_id,),
        )
        cursor.execute(
            "UPDATE catalogo_proveedores SET activo = FALSE WHERE id = %s",
            (catalogo_id,),
        )
        conn.commit()
        return {
            "mensaje": (
                f"Publicación '{pub['insumo_nombre']}' de {pub['proveedor_nombre']} "
                "retirada del catálogo"
            )
        }
    except HTTPException:
        conn.rollback()
        raise
    except Exception as e:
        conn.rollback()
        raise HTTPException(status_code=400, detail=str(e))
    finally:
        cursor.close()
        conn.close()


@app.get("/admin/reportes")
def listar_reportes_admin(
    admin_usuario: str = Query(...),
    admin_password: str = Query(...),
):
    _validar_credenciales_admin(admin_usuario, admin_password)
    conn = get_db_connection()
    if not conn:
        raise HTTPException(status_code=500, detail="Sin conexión a la base de datos")
    cursor = conn.cursor(dictionary=True)
    try:
        cursor.execute(
            """
            SELECT r.id, r.proveedor_id, r.proveedor_negocio_id, r.proveedor_nombre,
                   r.catalogo_id, r.reportante_negocio_id, r.reportante_nombre,
                   r.motivo, COALESCE(r.detalle, '') AS detalle,
                   COALESCE(r.estado, 'pendiente') AS estado,
                   DATE_FORMAT(r.fecha_hora, '%d/%m/%Y %H:%i') AS fecha_hora,
                   c.insumo_nombre AS producto_reportado,
                   COALESCE(c.activo, FALSE) AS producto_activo
            FROM reportes_proveedores r
            LEFT JOIN catalogo_proveedores c ON r.catalogo_id = c.id
            ORDER BY CASE WHEN r.estado = 'pendiente' THEN 0 ELSE 1 END, r.id DESC
            LIMIT 100
            """
        )
        filas = cursor.fetchall()
        for f in filas:
            f["producto_activo"] = bool(f.get("producto_activo"))
        return filas
    finally:
        cursor.close()
        conn.close()


@app.post("/admin/notificar")
def enviar_notificacion_admin(datos: NotificarAdminRequest):
    _validar_credenciales_admin(datos.admin_usuario, datos.admin_password)
    texto = datos.mensaje.strip()
    if not texto:
        raise HTTPException(status_code=400, detail="Escribe el mensaje de notificación")

    conn = get_db_connection()
    if not conn:
        raise HTTPException(status_code=500, detail="Sin conexión a la base de datos")
    cursor = conn.cursor(dictionary=True)
    try:
        cursor.execute(
            """
            INSERT INTO notificaciones_sistema (destinatario_negocio_id, titulo, mensaje, tipo, leido)
            VALUES (%s, %s, %s, 'admin', FALSE)
            """,
            (
                datos.negocio_id,
                datos.titulo.strip() or "Aviso del Administrador",
                texto,
            ),
        )
        if datos.reporte_id:
            cursor.execute(
                "UPDATE reportes_proveedores SET estado = 'atendido' WHERE id = %s",
                (datos.reporte_id,),
            )
        conn.commit()
        return {"mensaje": "Notificación enviada al proveedor correctamente"}
    except Exception as e:
        conn.rollback()
        raise HTTPException(status_code=400, detail=str(e))
    finally:
        cursor.close()
        conn.close()


@app.post("/suscripcion/activar")
def activar_suscripcion_mensual(datos: ActivarSuscripcionRequest):
    llave = datos.llave_activacion.strip().upper()
    if not llave:
        raise HTTPException(status_code=400, detail="Ingresa tu llave de activación")

    conn = get_db_connection()
    if not conn:
        raise HTTPException(status_code=500, detail="Sin conexión a la base de datos")
    cursor = conn.cursor(dictionary=True)
    try:
        cursor.execute(
            """
            SELECT id, negocio_id, dias_otorgados, usada
            FROM llaves_activacion_pro
            WHERE UPPER(codigo_llave) = %s
            """,
            (llave,),
        )
        registro_llave = cursor.fetchone()

        if not registro_llave:
            raise HTTPException(
                status_code=403, detail="Llave de activación inválida"
            )
        if registro_llave["usada"]:
            raise HTTPException(
                status_code=403,
                detail="Esta llave ya fue utilizada. Solicita una nueva llave de renovación.",
            )
        if int(registro_llave["negocio_id"]) != int(datos.negocio_id):
            raise HTTPException(
                status_code=403,
                detail="Esta llave fue generada para otra cuenta",
            )

        cursor.execute(
            "SELECT id, suscripcion_hasta FROM negocios WHERE id = %s",
            (datos.negocio_id,),
        )
        neg = cursor.fetchone()
        if not neg:
            raise HTTPException(status_code=404, detail="Negocio no encontrado")

        ahora = datetime.now()
        base_fecha = ahora
        hasta_actual = neg.get("suscripcion_hasta")
        if isinstance(hasta_actual, datetime) and hasta_actual > ahora:
            base_fecha = hasta_actual

        dias = int(registro_llave["dias_otorgados"] or 30)
        nueva_fecha = base_fecha + timedelta(days=dias)

        cursor.execute(
            """
            UPDATE negocios
            SET plan_tipo = 'pro_mensual', suscripcion_hasta = %s
            WHERE id = %s
            """,
            (nueva_fecha, datos.negocio_id),
        )
        cursor.execute(
            """
            UPDATE llaves_activacion_pro
            SET usada = TRUE, fecha_uso = NOW()
            WHERE id = %s
            """,
            (registro_llave["id"],),
        )
        conn.commit()

        estado = construir_estado_suscripcion(
            {
                "plan_tipo": "pro_mensual",
                "precio_mensual": PRECIO_PLAN_MENSUAL,
                "prueba_usada": True,
                "suscripcion_hasta": nueva_fecha,
            }
        )
        return {
            "mensaje": f"Plan Pro ($99 MXN) activado por {dias} días",
            "suscripcion": estado,
        }
    except HTTPException:
        conn.rollback()
        raise
    finally:
        cursor.close()
        conn.close()


@app.post("/recuperar-master")
def restablecer_con_clave_maestra(datos: RecuperarMasterRequest):
    if datos.clave_maestra.strip() != CLAVE_MAESTRA_UNIVERSAL:
        raise HTTPException(status_code=403, detail="Clave maestra inválida")
    if len(datos.nueva_password.strip()) < 4:
        raise HTTPException(
            status_code=400,
            detail="La nueva contraseña debe tener al menos 4 caracteres",
        )

    conn = get_db_connection()
    if not conn:
        raise HTTPException(status_code=500, detail="Sin conexión a la base de datos")
    cursor = conn.cursor(dictionary=True)
    try:
        correo = datos.email.strip().lower()
        cursor.execute("SELECT id FROM usuarios WHERE LOWER(email) = %s", (correo,))
        usr = cursor.fetchone()
        if not usr:
            raise HTTPException(status_code=404, detail="Correo no encontrado")

        cursor.execute(
            "UPDATE usuarios SET password_hash = %s WHERE id = %s",
            (datos.nueva_password.strip(), usr["id"]),
        )
        conn.commit()
        return {
            "mensaje": "Contraseña actualizada y clave anterior eliminada correctamente"
        }
    finally:
        cursor.close()
        conn.close()


@app.post("/cambiar-password")
def cambiar_password_interno(datos: CambiarPasswordRequest):
    if len(datos.nueva_password.strip()) < 4:
        raise HTTPException(
            status_code=400,
            detail="La nueva contraseña debe tener al menos 4 caracteres",
        )

    conn = get_db_connection()
    if not conn:
        raise HTTPException(status_code=500, detail="Sin conexión a la base de datos")
    cursor = conn.cursor(dictionary=True)
    try:
        cursor.execute(
            "SELECT id FROM usuarios WHERE id = %s AND password_hash = %s",
            (datos.usuario_id, datos.password_actual.strip()),
        )
        if not cursor.fetchone():
            raise HTTPException(
                status_code=401, detail="La contraseña actual es incorrecta"
            )

        cursor.execute(
            "UPDATE usuarios SET password_hash = %s WHERE id = %s",
            (datos.nueva_password.strip(), datos.usuario_id),
        )
        conn.commit()
        return {"mensaje": "Contraseña actualizada correctamente"}
    finally:
        cursor.close()
        conn.close()


# --- ENDPOINTS DE INSUMOS E HISTORIAL DE REABASTECIMIENTO ---


@app.get("/insumos/{negocio_id}")
def listar_insumos(negocio_id: int):
    conn = get_db_connection()
    if not conn:
        raise HTTPException(status_code=500, detail="Sin conexión a la base de datos")
    cursor = conn.cursor(dictionary=True)
    try:
        cursor.execute(
            """
            SELECT i.id, UPPER(i.nombre) AS nombre, i.unidad_medida, i.stock_actual,
                   COALESCE(i.stock_minimo, 5.0) AS stock_minimo,
                   i.costo_unitario_actual, COALESCE(p.nombre, 'Ninguno') AS proveedor
            FROM insumos i
            LEFT JOIN proveedores p ON i.proveedor_preferido_id = p.id
            WHERE i.negocio_id = %s AND COALESCE(i.activo, TRUE) = TRUE
            ORDER BY i.nombre ASC
            """,
            (negocio_id,),
        )
        filas = cursor.fetchall()
        for f in filas:
            stock = float(f["stock_actual"] or 0)
            minimo = float(f["stock_minimo"] or 5)
            f["stock_actual"] = stock
            f["stock_minimo"] = minimo
            f["costo_unitario_actual"] = float(f["costo_unitario_actual"] or 0)
            if stock < 1:
                f["estado_alerta"] = "agotado"
                f["mensaje_alerta"] = "El insumo ha sido agotado, reabastecer"
            elif stock <= minimo:
                f["estado_alerta"] = "bajo"
                f["mensaje_alerta"] = "Se recomienda reabastecer insumo"
            else:
                f["estado_alerta"] = "ok"
                f["mensaje_alerta"] = "Disponible"
        return filas
    finally:
        cursor.close()
        conn.close()


@app.post("/insumos")
def crear_insumo(datos: NuevoInsumoRequest):
    conn = get_db_connection()
    if not conn:
        raise HTTPException(status_code=500, detail="Sin conexión a la base de datos")
    cursor = conn.cursor(dictionary=True)
    try:
        verificar_suscripcion_operativa(cursor, datos.negocio_id)
        nombre_mayus = datos.nombre.strip().upper()
        if not nombre_mayus:
            raise HTTPException(
                status_code=400, detail="El nombre del insumo es obligatorio"
            )

        cursor.execute(
            """
            INSERT INTO insumos (negocio_id, nombre, unidad_medida, stock_actual, stock_minimo, costo_unitario_actual, proveedor_preferido_id, activo)
            VALUES (%s, %s, %s, %s, %s, %s, %s, TRUE)
            """,
            (
                datos.negocio_id,
                nombre_mayus,
                datos.unidad_medida,
                datos.stock_actual,
                datos.stock_minimo,
                datos.costo_unitario_actual,
                datos.proveedor_id,
            ),
        )
        insumo_id = cursor.lastrowid

        if datos.stock_actual > 0 and datos.costo_unitario_actual > 0:
            gasto_inicial = round(datos.stock_actual * datos.costo_unitario_actual, 2)
            cursor.execute(
                """
                INSERT INTO historial_reabastecimientos
                (negocio_id, insumo_id, insumo_nombre, unidad_medida, cantidad, precio_unitario, gasto_total)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    datos.negocio_id,
                    insumo_id,
                    nombre_mayus,
                    datos.unidad_medida,
                    datos.stock_actual,
                    datos.costo_unitario_actual,
                    gasto_inicial,
                ),
            )

        conn.commit()
        return {"id": insumo_id, "mensaje": f"Insumo {nombre_mayus} guardado"}
    except HTTPException:
        conn.rollback()
        raise
    except Exception as e:
        conn.rollback()
        raise HTTPException(status_code=400, detail=str(e))
    finally:
        cursor.close()
        conn.close()


@app.post("/insumos/{insumo_id}/reabastecer")
def reabastecer_insumo(insumo_id: int, datos: ReabastecerInsumoRequest):
    if datos.cantidad <= 0:
        raise HTTPException(
            status_code=400, detail="La cantidad a reabastecer debe ser mayor a 0"
        )

    conn = get_db_connection()
    if not conn:
        raise HTTPException(status_code=500, detail="Sin conexión a la base de datos")
    cursor = conn.cursor(dictionary=True)
    try:
        cursor.execute(
            """
            SELECT negocio_id, UPPER(nombre) AS nombre, unidad_medida, costo_unitario_actual
            FROM insumos
            WHERE id = %s
            """,
            (insumo_id,),
        )
        insumo = cursor.fetchone()
        if not insumo:
            raise HTTPException(status_code=404, detail="Insumo no encontrado")

        verificar_suscripcion_operativa(cursor, int(insumo["negocio_id"]))

        precio_aplicado = (
            float(datos.nuevo_precio)
            if (datos.nuevo_precio is not None and datos.nuevo_precio > 0)
            else float(insumo["costo_unitario_actual"] or 0)
        )
        gasto_total = round(float(datos.cantidad) * precio_aplicado, 2)

        if datos.nuevo_precio is not None and datos.nuevo_precio > 0:
            cursor.execute(
                """
                UPDATE insumos
                SET stock_actual = stock_actual + %s, costo_unitario_actual = %s
                WHERE id = %s
                """,
                (datos.cantidad, datos.nuevo_precio, insumo_id),
            )
        else:
            cursor.execute(
                """
                UPDATE insumos
                SET stock_actual = stock_actual + %s
                WHERE id = %s
                """,
                (datos.cantidad, insumo_id),
            )

        cursor.execute(
            """
            INSERT INTO historial_reabastecimientos
            (negocio_id, insumo_id, insumo_nombre, unidad_medida, cantidad, precio_unitario, gasto_total)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            """,
            (
                insumo["negocio_id"],
                insumo_id,
                insumo["nombre"],
                insumo["unidad_medida"],
                datos.cantidad,
                precio_aplicado,
                gasto_total,
            ),
        )

        conn.commit()
        return {
            "mensaje": f"Reabastecido (+{datos.cantidad} {insumo['unidad_medida']}) · Gasto: ${gasto_total:.2f}",
            "gasto_total": gasto_total,
        }
    except HTTPException:
        conn.rollback()
        raise
    except Exception as e:
        conn.rollback()
        raise HTTPException(status_code=400, detail=str(e))
    finally:
        cursor.close()
        conn.close()


@app.get("/insumos/reabastecimientos/{negocio_id}")
def listar_historial_reabastecimientos(negocio_id: int):
    conn = get_db_connection()
    if not conn:
        raise HTTPException(status_code=500, detail="Sin conexión a la base de datos")
    cursor = conn.cursor(dictionary=True)
    try:
        cursor.execute(
            """
            SELECT id, insumo_id, UPPER(insumo_nombre) AS insumo_nombre, unidad_medida,
                   cantidad, precio_unitario, gasto_total,
                   DATE_FORMAT(fecha_hora, '%d/%m/%Y %H:%i') AS fecha_hora
            FROM historial_reabastecimientos
            WHERE negocio_id = %s
            ORDER BY id DESC
            LIMIT 100
            """,
            (negocio_id,),
        )
        filas = cursor.fetchall()
        total_gastado = 0.0
        for f in filas:
            f["cantidad"] = float(f["cantidad"] or 0)
            f["precio_unitario"] = float(f["precio_unitario"] or 0)
            f["gasto_total"] = float(f["gasto_total"] or 0)
            total_gastado += f["gasto_total"]

        return {
            "total_gastado": round(total_gastado, 2),
            "historial": filas,
        }
    finally:
        cursor.close()
        conn.close()


@app.delete("/insumos/reabastecimientos/{negocio_id}")
def eliminar_todo_historial_reabastecimientos(negocio_id: int):
    conn = get_db_connection()
    if not conn:
        raise HTTPException(status_code=500, detail="Sin conexión a la base de datos")
    cursor = conn.cursor()
    try:
        cursor.execute(
            "DELETE FROM historial_reabastecimientos WHERE negocio_id = %s",
            (negocio_id,),
        )
        conn.commit()
        return {"mensaje": "Historial de gastos de reabastecimiento eliminado"}
    finally:
        cursor.close()
        conn.close()


@app.delete("/insumos/reabastecimientos/item/{registro_id}")
def eliminar_item_reabastecimiento(registro_id: int):
    conn = get_db_connection()
    if not conn:
        raise HTTPException(status_code=500, detail="Sin conexión a la base de datos")
    cursor = conn.cursor()
    try:
        cursor.execute(
            "DELETE FROM historial_reabastecimientos WHERE id = %s",
            (registro_id,),
        )
        conn.commit()
        return {"mensaje": "Registro eliminado del historial"}
    finally:
        cursor.close()
        conn.close()


@app.delete("/insumos/{insumo_id}")
def eliminar_insumo(insumo_id: int):
    conn = get_db_connection()
    if not conn:
        raise HTTPException(status_code=500, detail="Sin conexión a la base de datos")
    cursor = conn.cursor()
    try:
        cursor.execute("UPDATE insumos SET activo = FALSE WHERE id = %s", (insumo_id,))
        conn.commit()
        return {"mensaje": "Insumo eliminado"}
    finally:
        cursor.close()
        conn.close()


# --- ENDPOINTS DE PRODUCTOS Y RECETAS (CON O SIN INVENTARIO Y EDICIÓN) ---


@app.get("/productos/{negocio_id}")
def listar_productos(negocio_id: int):
    conn = get_db_connection()
    if not conn:
        raise HTTPException(status_code=500, detail="Sin conexión a la base de datos")
    cursor = conn.cursor(dictionary=True)
    try:
        cursor.execute(
            """
            SELECT id, nombre, precio_venta, costo_calculado, margen_objetivo
            FROM productos
            WHERE negocio_id = %s AND activo = TRUE
            ORDER BY id DESC
            """,
            (negocio_id,),
        )
        productos = cursor.fetchall()
        for p in productos:
            pv = float(p["precio_venta"] or 0)
            cc = float(p["costo_calculado"] or 0)
            p["precio_venta"] = pv
            p["costo_calculado"] = cc
            p["margen_objetivo"] = float(p["margen_objetivo"] or 35)
            p["margen_actual"] = round(((pv - cc) / pv * 100), 1) if pv > 0 else 0.0

            cursor.execute(
                """
                SELECT r.insumo_id, UPPER(i.nombre) AS insumo_nombre,
                       r.cantidad_requerida, COALESCE(r.unidad_receta, i.unidad_medida) AS unidad_receta,
                       i.costo_unitario_actual, i.unidad_medida AS unidad_insumo
                FROM recetas_productos r
                JOIN insumos i ON r.insumo_id = i.id
                WHERE r.producto_id = %s
                """,
                (p["id"],),
            )
            ings = cursor.fetchall()
            for ing in ings:
                ing["cantidad_requerida"] = float(ing["cantidad_requerida"])
                ing["costo_unitario_actual"] = float(ing["costo_unitario_actual"])
                ing["costo_en_receta"] = round(
                    calcular_costo_ingrediente(
                        ing["cantidad_requerida"],
                        ing["unidad_receta"],
                        ing["costo_unitario_actual"],
                        ing["unidad_insumo"],
                    ),
                    2,
                )
            p["ingredientes"] = ings
        return productos
    finally:
        cursor.close()
        conn.close()


def _calcular_receta_producto(cursor, ingredientes: List[IngredienteRecetaInput], costo_manual: float):
    if not ingredientes:
        return round(max(0.0, float(costo_manual or 0.0)), 2), []

    costo_total = 0.0
    detalles = []
    for item in ingredientes:
        if item.cantidad_requerida <= 0:
            raise HTTPException(
                status_code=400,
                detail="La cantidad de cada ingrediente debe ser mayor a 0",
            )
        cursor.execute(
            "SELECT costo_unitario_actual, unidad_medida FROM insumos WHERE id = %s",
            (item.insumo_id,),
        )
        ins = cursor.fetchone()
        if not ins:
            raise HTTPException(
                status_code=404, detail=f"Insumo ID {item.insumo_id} no encontrado"
            )
        costo_ing = calcular_costo_ingrediente(
            item.cantidad_requerida,
            item.unidad_receta,
            float(ins["costo_unitario_actual"]),
            ins["unidad_medida"],
        )
        costo_total += costo_ing
        detalles.append((item.insumo_id, item.cantidad_requerida, item.unidad_receta))
    return round(costo_total, 2), detalles


@app.post("/productos")
def crear_producto_con_receta(datos: NuevoProductoRequest):
    if not datos.nombre.strip():
        raise HTTPException(
            status_code=400, detail="El nombre del producto es obligatorio"
        )

    conn = get_db_connection()
    if not conn:
        raise HTTPException(status_code=500, detail="Sin conexión a la base de datos")
    cursor = conn.cursor(dictionary=True)
    try:
        verificar_suscripcion_operativa(cursor, datos.negocio_id)
        costo_total_receta, detalles_calculados = _calcular_receta_producto(
            cursor, datos.ingredientes, datos.costo_unitario
        )

        cursor.execute(
            """
            INSERT INTO productos (negocio_id, nombre, precio_venta, costo_calculado, margen_objetivo, activo)
            VALUES (%s, %s, %s, %s, %s, TRUE)
            """,
            (
                datos.negocio_id,
                datos.nombre.strip(),
                datos.precio_venta,
                costo_total_receta,
                datos.margen_objetivo,
            ),
        )
        producto_id = cursor.lastrowid

        for ins_id, cant, u_rec in detalles_calculados:
            cursor.execute(
                """
                INSERT INTO recetas_productos (producto_id, insumo_id, cantidad_requerida, unidad_receta)
                VALUES (%s, %s, %s, %s)
                """,
                (producto_id, ins_id, cant, u_rec),
            )

        conn.commit()
        margen = (
            round(
                ((datos.precio_venta - costo_total_receta) / datos.precio_venta * 100),
                1,
            )
            if datos.precio_venta > 0
            else 0.0
        )
        return {
            "id": producto_id,
            "nombre": datos.nombre.strip(),
            "costo_calculado": costo_total_receta,
            "precio_venta": datos.precio_venta,
            "margen_actual": margen,
            "mensaje": "Producto guardado correctamente",
        }
    except HTTPException:
        conn.rollback()
        raise
    except Exception as e:
        conn.rollback()
        raise HTTPException(status_code=400, detail=str(e))
    finally:
        cursor.close()
        conn.close()


@app.put("/productos/{producto_id}")
def editar_producto_y_receta(producto_id: int, datos: EditarProductoRequest):
    if not datos.nombre.strip():
        raise HTTPException(
            status_code=400, detail="El nombre del producto es obligatorio"
        )

    conn = get_db_connection()
    if not conn:
        raise HTTPException(status_code=500, detail="Sin conexión a la base de datos")
    cursor = conn.cursor(dictionary=True)
    try:
        cursor.execute(
            "SELECT negocio_id FROM productos WHERE id = %s AND activo = TRUE",
            (producto_id,),
        )
        prod = cursor.fetchone()
        if not prod:
            raise HTTPException(status_code=404, detail="Producto no encontrado")

        verificar_suscripcion_operativa(cursor, int(prod["negocio_id"]))
        costo_total_receta, detalles_calculados = _calcular_receta_producto(
            cursor, datos.ingredientes, datos.costo_unitario
        )

        cursor.execute(
            """
            UPDATE productos
            SET nombre = %s,
                precio_venta = %s,
                costo_calculado = %s,
                margen_objetivo = %s
            WHERE id = %s
            """,
            (
                datos.nombre.strip(),
                datos.precio_venta,
                costo_total_receta,
                datos.margen_objetivo,
                producto_id,
            ),
        )

        cursor.execute(
            "DELETE FROM recetas_productos WHERE producto_id = %s",
            (producto_id,),
        )
        for ins_id, cant, u_rec in detalles_calculados:
            cursor.execute(
                """
                INSERT INTO recetas_productos (producto_id, insumo_id, cantidad_requerida, unidad_receta)
                VALUES (%s, %s, %s, %s)
                """,
                (producto_id, ins_id, cant, u_rec),
            )

        conn.commit()
        margen = (
            round(
                ((datos.precio_venta - costo_total_receta) / datos.precio_venta * 100),
                1,
            )
            if datos.precio_venta > 0
            else 0.0
        )
        return {
            "id": producto_id,
            "nombre": datos.nombre.strip(),
            "costo_calculado": costo_total_receta,
            "precio_venta": datos.precio_venta,
            "margen_actual": margen,
            "mensaje": "Producto e ingredientes actualizados",
        }
    except HTTPException:
        conn.rollback()
        raise
    except Exception as e:
        conn.rollback()
        raise HTTPException(status_code=400, detail=str(e))
    finally:
        cursor.close()
        conn.close()


@app.delete("/productos/{producto_id}")
def eliminar_producto(producto_id: int):
    conn = get_db_connection()
    if not conn:
        raise HTTPException(status_code=500, detail="Sin conexión a la base de datos")
    cursor = conn.cursor()
    try:
        cursor.execute(
            "UPDATE productos SET activo = FALSE WHERE id = %s", (producto_id,)
        )
        conn.commit()
        return {"mensaje": "Producto eliminado del menú"}
    finally:
        cursor.close()
        conn.close()


# --- ENDPOINTS DE PUNTO DE VENTA (POS POR TICKETS) Y CIERRE DE DÍA ---


def _procesar_venta_ticket_interno(venta: RegistrarVentaPOSRequest):
    if not venta.items:
        raise HTTPException(
            status_code=400, detail="Selecciona al menos un producto para cobrar"
        )

    conn = get_db_connection()
    if not conn:
        raise HTTPException(status_code=500, detail="Sin conexión a la base de datos")
    cursor = conn.cursor(dictionary=True)
    try:
        verificar_suscripcion_operativa(cursor, venta.negocio_id)
        total_venta = 0.0
        costo_receta_total = 0.0
        lineas = []

        for item in venta.items:
            if item.cantidad <= 0:
                continue
            if item.producto_id:
                cursor.execute(
                    "SELECT id, nombre, precio_venta, costo_calculado FROM productos WHERE id = %s",
                    (item.producto_id,),
                )
                prod = cursor.fetchone()
                if not prod:
                    continue
                pv = (
                    float(item.precio_libre)
                    if item.precio_libre is not None
                    else float(prod["precio_venta"])
                )
                cc = float(prod["costo_calculado"])
                nombre_item = prod["nombre"]
                total_venta += pv * item.cantidad
                costo_receta_total += cc * item.cantidad
                lineas.append((prod["id"], nombre_item, item.cantidad, pv, cc))
            elif item.nombre_libre and item.precio_libre is not None:
                pv = float(item.precio_libre)
                cc = float(item.costo_libre or 0.0)
                nombre_item = item.nombre_libre.strip()
                total_venta += pv * item.cantidad
                costo_receta_total += cc * item.cantidad
                lineas.append((0, nombre_item, item.cantidad, pv, cc))

        if not lineas:
            raise HTTPException(
                status_code=400, detail="No hay productos válidos para cobrar"
            )

        total_venta = round(total_venta, 2)
        costo_receta_total = round(costo_receta_total, 2)

        if venta.monto_recibido < total_venta:
            raise HTTPException(
                status_code=400,
                detail=f"El monto recibido (${venta.monto_recibido:.2f}) es menor al total (${total_venta:.2f})",
            )

        cambio = round(venta.monto_recibido - total_venta, 2)
        num_ticket = _obtener_siguiente_ticket_turno(cursor, venta.negocio_id)
        nota_clean = (venta.nota or "").strip()[:255]

        cursor.execute(
            """
            INSERT INTO ventas_pos_dia
            (negocio_id, usuario_id, total_venta, monto_recibido, cambio_entregado,
             costo_receta_total, cerrado, numero_ticket_turno, nota, origen)
            VALUES (%s, %s, %s, %s, %s, %s, FALSE, %s, %s, 'pos')
            """,
            (
                venta.negocio_id,
                venta.usuario_id,
                total_venta,
                venta.monto_recibido,
                cambio,
                costo_receta_total,
                num_ticket,
                nota_clean,
            ),
        )
        venta_id = cursor.lastrowid

        items_respuesta = []
        for prod_id, nombre_item, cant_vendida, pv, cc in lineas:
            cursor.execute(
                """
                INSERT INTO detalle_ventas_pos
                (venta_id, producto_id, producto_nombre, cantidad, precio_unitario, costo_unitario)
                VALUES (%s, %s, %s, %s, %s, %s)
                """,
                (venta_id, prod_id, nombre_item, cant_vendida, pv, cc),
            )
            items_respuesta.append(
                {
                    "producto_id": prod_id,
                    "producto_nombre": nombre_item,
                    "cantidad": cant_vendida,
                    "precio_unitario": pv,
                    "subtotal": round(cant_vendida * pv, 2),
                }
            )

            if prod_id > 0:
                cursor.execute(
                    """
                    SELECT r.insumo_id, r.cantidad_requerida, COALESCE(r.unidad_receta, i.unidad_medida) AS unidad_receta,
                           i.unidad_medida AS unidad_insumo
                    FROM recetas_productos r
                    JOIN insumos i ON r.insumo_id = i.id
                    WHERE r.producto_id = %s
                    """,
                    (prod_id,),
                )
                receta = cursor.fetchall()
                for ing in receta:
                    descuento = convertir_descuento_stock(
                        float(ing["cantidad_requerida"]) * cant_vendida,
                        ing["unidad_receta"],
                        ing["unidad_insumo"],
                    )
                    cursor.execute(
                        "UPDATE insumos SET stock_actual = GREATEST(0, stock_actual - %s) WHERE id = %s",
                        (descuento, ing["insumo_id"]),
                    )

        conn.commit()
        utilidad = round(total_venta - costo_receta_total, 2)
        margen = round((utilidad / total_venta * 100), 1) if total_venta > 0 else 0.0
        return {
            "venta_id": venta_id,
            "numero_ticket": num_ticket,
            "nota": nota_clean,
            "total_venta": total_venta,
            "costo_receta_total": costo_receta_total,
            "utilidad": utilidad,
            "margen": margen,
            "monto_recibido": venta.monto_recibido,
            "cambio": cambio,
            "items": items_respuesta,
            "mensaje": f"Ticket #{num_ticket} cobrado correctamente",
        }
    except HTTPException:
        conn.rollback()
        raise
    except Exception as e:
        conn.rollback()
        raise HTTPException(status_code=400, detail=str(e))
    finally:
        cursor.close()
        conn.close()


@app.post("/ventas-pos")
def registrar_venta_pos(venta: RegistrarVentaPOSRequest):
    return _procesar_venta_ticket_interno(venta)


@app.post("/ventas/ticket")
def registrar_venta_ticket_agrupado(venta: RegistrarVentaPOSRequest):
    return _procesar_venta_ticket_interno(venta)


@app.get("/ventas-pos/hoy/{negocio_id}")
def obtener_ventas_abiertas_hoy(negocio_id: int):
    conn = get_db_connection()
    if not conn:
        raise HTTPException(status_code=500, detail="Sin conexión a la base de datos")
    cursor = conn.cursor(dictionary=True)
    try:
        cursor.execute(
            """
            SELECT id, DATE_FORMAT(fecha_hora, '%H:%i') AS hora,
                   total_venta, monto_recibido, cambio_entregado, costo_receta_total,
                   COALESCE(numero_ticket_turno, id) AS numero_ticket_turno,
                   COALESCE(nota, '') AS nota,
                   COALESCE(origen, 'pos') AS origen
            FROM ventas_pos_dia
            WHERE negocio_id = %s AND cerrado = FALSE
            ORDER BY id DESC
            """,
            (negocio_id,),
        )
        ventas = cursor.fetchall()
        _adjuntar_items_a_tickets(cursor, ventas)

        total_ventas = round(sum(float(v["total_venta"]) for v in ventas), 2)
        total_costo = round(sum(float(v["costo_receta_total"]) for v in ventas), 2)
        utilidad_turno = round(total_ventas - total_costo, 2)
        margen_turno = (
            round((utilidad_turno / total_ventas * 100), 1) if total_ventas > 0 else 0.0
        )

        for v in ventas:
            v["monto_recibido"] = float(v["monto_recibido"] or 0)
            v["cambio_entregado"] = float(v["cambio_entregado"] or 0)

        return {
            "cantidad_tickets": len(ventas),
            "total_ventas": total_ventas,
            "costo_receta_total": total_costo,
            "utilidad": utilidad_turno,
            "margen": margen_turno,
            "ganancia_neta": utilidad_turno,
            "ganancia_bruta": utilidad_turno,
            "tickets": ventas,
        }
    finally:
        cursor.close()
        conn.close()


@app.get("/ventas/historial/{negocio_id}")
def listar_historial_ventas_paginado(
    negocio_id: int,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=30, ge=1, le=100),
    after_id: int = Query(default=0, ge=0),
):
    conn = get_db_connection()
    if not conn:
        raise HTTPException(status_code=500, detail="Sin conexión a la base de datos")
    cursor = conn.cursor(dictionary=True)
    try:
        if after_id > 0:
            cursor.execute(
                """
                SELECT id, DATE_FORMAT(fecha_hora, '%d/%m/%Y') AS fecha,
                       DATE_FORMAT(fecha_hora, '%H:%i') AS hora,
                       total_venta, monto_recibido, cambio_entregado, costo_receta_total,
                       cerrado, cierre_id,
                       COALESCE(numero_ticket_turno, id) AS numero_ticket_turno,
                       COALESCE(nota, '') AS nota,
                       COALESCE(origen, 'pos') AS origen
                FROM ventas_pos_dia
                WHERE negocio_id = %s AND id > %s
                ORDER BY id DESC
                LIMIT %s
                """,
                (negocio_id, after_id, limit),
            )
        else:
            cursor.execute(
                """
                SELECT id, DATE_FORMAT(fecha_hora, '%d/%m/%Y') AS fecha,
                       DATE_FORMAT(fecha_hora, '%H:%i') AS hora,
                       total_venta, monto_recibido, cambio_entregado, costo_receta_total,
                       cerrado, cierre_id,
                       COALESCE(numero_ticket_turno, id) AS numero_ticket_turno,
                       COALESCE(nota, '') AS nota,
                       COALESCE(origen, 'pos') AS origen
                FROM ventas_pos_dia
                WHERE negocio_id = %s
                ORDER BY id DESC
                LIMIT %s OFFSET %s
                """,
                (negocio_id, limit, offset),
            )
        ventas = cursor.fetchall()
        _adjuntar_items_a_tickets(cursor, ventas)
        for v in ventas:
            v["cerrado"] = bool(v["cerrado"])
            v["monto_recibido"] = float(v["monto_recibido"] or 0)
            v["cambio_entregado"] = float(v["cambio_entregado"] or 0)
        return ventas
    finally:
        cursor.close()
        conn.close()


@app.post("/cierres/pos")
def ejecutar_cierre_dia_pos(datos: CierreDiaPOSRequest):
    conn = get_db_connection()
    if not conn:
        raise HTTPException(status_code=500, detail="Sin conexión a la base de datos")
    cursor = conn.cursor(dictionary=True)
    try:
        verificar_suscripcion_operativa(cursor, datos.negocio_id)
        cursor.execute(
            "SELECT porcentaje_sat FROM negocios WHERE id = %s", (datos.negocio_id,)
        )
        neg = cursor.fetchone()
        if not neg:
            raise HTTPException(status_code=404, detail="Negocio no encontrado")
        porcentaje_sat = float(neg["porcentaje_sat"] or 1.5)

        cursor.execute(
            """
            SELECT id, total_venta, costo_receta_total
            FROM ventas_pos_dia
            WHERE negocio_id = %s AND cerrado = FALSE
            """,
            (datos.negocio_id,),
        )
        abiertas = cursor.fetchall()

        total_ventas = round(sum(float(v["total_venta"]) for v in abiertas), 2)
        costo_mercancia = round(
            sum(float(v["costo_receta_total"]) for v in abiertas), 2
        )
        ganancia_despues_insumos = round(total_ventas - costo_mercancia, 2)
        utilidad_neta = round(
            ganancia_despues_insumos - datos.gastos_operativos_dia, 2
        )
        apartado_sat = round(total_ventas * (porcentaje_sat / 100.0), 2)

        efectivo_esperado = round(total_ventas - datos.gastos_operativos_dia, 2)
        perdida_caja = round(
            max(0.0, efectivo_esperado - datos.efectivo_fisico_contado), 2
        )

        cursor.execute(
            """
            INSERT INTO cierres_diarios
            (negocio_id, usuario_id, fecha, ingreso_efectivo, ingreso_tarjeta, costo_mercancia_total,
             gastos_operativos_dia, merma_total, autoconsumo_dueno, apartado_sat, utilidad_neta,
             ganancia_bruta, efectivo_esperado, efectivo_fisico_contado, perdida_caja, notas)
            VALUES (%s, %s, CURDATE(), %s, 0, %s, %s, 0, 0, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                datos.negocio_id,
                datos.usuario_id,
                total_ventas,
                costo_mercancia,
                datos.gastos_operativos_dia,
                apartado_sat,
                utilidad_neta,
                ganancia_despues_insumos,
                efectivo_esperado,
                datos.efectivo_fisico_contado,
                perdida_caja,
                datos.notas,
            ),
        )
        cierre_id = cursor.lastrowid

        if abiertas:
            cursor.execute(
                """
                UPDATE ventas_pos_dia
                SET cerrado = TRUE, cierre_id = %s
                WHERE negocio_id = %s AND cerrado = FALSE
                """,
                (cierre_id, datos.negocio_id),
            )

        conn.commit()
        margen = (
            round((utilidad_neta / total_ventas * 100), 1) if total_ventas > 0 else 0.0
        )
        return {
            "cierre_id": cierre_id,
            "total_ventas": total_ventas,
            "costo_fabricacion": costo_mercancia,
            "utilidad": utilidad_neta,
            "margen": margen,
            "ganancia_neta": ganancia_despues_insumos,
            "utilidad_neta": utilidad_neta,
            "efectivo_esperado": efectivo_esperado,
            "efectivo_fisico_contado": datos.efectivo_fisico_contado,
            "perdida_caja": perdida_caja,
            "apartado_sat": apartado_sat,
        }
    except HTTPException:
        conn.rollback()
        raise
    except Exception as e:
        conn.rollback()
        raise HTTPException(status_code=400, detail=str(e))
    finally:
        cursor.close()
        conn.close()


# --- ENDPOINTS DE RESUMEN EJECUTIVO, HISTORIAL CON TICKETS Y REINICIO ---


def _adjuntar_tickets_a_cierres(cursor, negocio_id: int, historial: list):
    if not historial:
        return
    cierre_ids = [int(h["id"]) for h in historial]
    placeholders = ",".join(["%s"] * len(cierre_ids))
    cursor.execute(
        f"""
        SELECT id, cierre_id, DATE_FORMAT(fecha_hora, '%H:%i') AS hora,
               total_venta, costo_receta_total,
               COALESCE(numero_ticket_turno, id) AS numero_ticket_turno,
               COALESCE(nota, '') AS nota
        FROM ventas_pos_dia
        WHERE negocio_id = %s AND cierre_id IN ({placeholders})
        ORDER BY id ASC
        """,
        tuple([negocio_id] + cierre_ids),
    )
    tickets = cursor.fetchall()
    _adjuntar_items_a_tickets(cursor, tickets)

    mapa_por_cierre = {cid: [] for cid in cierre_ids}
    for t in tickets:
        cid = int(t["cierre_id"])
        mapa_por_cierre.setdefault(cid, []).append(t)

    for h in historial:
        ing = float(h["ingreso_total"] or 0)
        util = float(h["utilidad_neta"] or 0)
        h["margen"] = round((util / ing * 100), 1) if ing > 0 else 0.0
        h["tickets"] = mapa_por_cierre.get(int(h["id"]), [])


@app.get("/cierres/historial/{negocio_id}")
def listar_historial_cierres_paginado(
    negocio_id: int,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=30, ge=1, le=100),
):
    conn = get_db_connection()
    if not conn:
        raise HTTPException(status_code=500, detail="Sin conexión a la base de datos")
    cursor = conn.cursor(dictionary=True)
    try:
        cursor.execute(
            """
            SELECT id, DATE_FORMAT(fecha, '%d/%m/%Y') AS fecha,
                   (ingreso_efectivo + ingreso_tarjeta) AS ingreso_total,
                   COALESCE(costo_mercancia_total, 0) AS costo_fabricacion,
                   COALESCE(ganancia_bruta, utilidad_neta) AS ganancia_neta_turno,
                   utilidad_neta,
                   COALESCE(perdida_caja, 0) AS perdida_caja,
                   apartado_sat,
                   COALESCE(notas, '') AS notas
            FROM cierres_diarios
            WHERE negocio_id = %s
            ORDER BY fecha DESC, id DESC
            LIMIT %s OFFSET %s
            """,
            (negocio_id, limit, offset),
        )
        historial = cursor.fetchall()
        for h in historial:
            h["ingreso_total"] = float(h["ingreso_total"] or 0)
            h["costo_fabricacion"] = float(h["costo_fabricacion"] or 0)
            h["ganancia_neta_turno"] = float(h["ganancia_neta_turno"] or 0)
            h["utilidad_neta"] = float(h["utilidad_neta"] or 0)
            h["perdida_caja"] = float(h["perdida_caja"] or 0)
            h["apartado_sat"] = float(h["apartado_sat"] or 0)
        _adjuntar_tickets_a_cierres(cursor, negocio_id, historial)
        return historial
    finally:
        cursor.close()
        conn.close()


@app.get("/resumen/{negocio_id}")
def obtener_resumen_ejecutivo(negocio_id: int):
    conn = get_db_connection()
    if not conn:
        raise HTTPException(status_code=500, detail="Sin conexión a la base de datos")
    cursor = conn.cursor(dictionary=True)
    try:
        cursor.execute(
            """
            SELECT fecha_reinicio, plan_tipo, precio_mensual, prueba_usada, suscripcion_hasta
            FROM negocios
            WHERE id = %s
            """,
            (negocio_id,),
        )
        neg = cursor.fetchone() or {}
        fecha_reinicio = neg.get("fecha_reinicio")
        suscripcion = construir_estado_suscripcion(neg)

        cursor.execute(
            """
            SELECT COALESCE(SUM(total_venta - costo_receta_total), 0) AS neta_abierta,
                   COALESCE(SUM(total_venta), 0) AS ingreso_abierto,
                   COALESCE(SUM(costo_receta_total), 0) AS costo_abierto
            FROM ventas_pos_dia
            WHERE negocio_id = %s AND cerrado = FALSE AND DATE(fecha_hora) = CURDATE()
            """,
            (negocio_id,),
        )
        abierto_hoy = cursor.fetchone()
        neta_abierta = float(abierto_hoy["neta_abierta"] or 0)
        ingreso_abierto = float(abierto_hoy["ingreso_abierto"] or 0)
        costo_abierto_hoy = float(abierto_hoy["costo_abierto"] or 0)

        if fecha_reinicio:
            cursor.execute(
                """
                SELECT COALESCE(SUM(utilidad_neta), 0) AS neta_cerrada,
                       COALESCE(SUM(ingreso_efectivo + ingreso_tarjeta), 0) AS venta_cerrada_hoy
                FROM cierres_diarios
                WHERE negocio_id = %s AND fecha = CURDATE() AND created_at >= %s
                """,
                (negocio_id, fecha_reinicio),
            )
        else:
            cursor.execute(
                """
                SELECT COALESCE(SUM(utilidad_neta), 0) AS neta_cerrada,
                       COALESCE(SUM(ingreso_efectivo + ingreso_tarjeta), 0) AS venta_cerrada_hoy
                FROM cierres_diarios
                WHERE negocio_id = %s AND fecha = CURDATE()
                """,
                (negocio_id,),
            )
        hoy_cerrado_row = cursor.fetchone()
        neta_cerrada_hoy = float(hoy_cerrado_row["neta_cerrada"] or 0)
        venta_cerrada_hoy = float(hoy_cerrado_row["venta_cerrada_hoy"] or 0)
        ganado_hoy = round(neta_cerrada_hoy + neta_abierta, 2)
        ventas_hoy = round(venta_cerrada_hoy + ingreso_abierto, 2)
        margen_hoy = (
            round((ganado_hoy / ventas_hoy * 100), 1) if ventas_hoy > 0 else 0.0
        )

        cursor.execute(
            """
            SELECT COALESCE(SUM(stock_actual * costo_unitario_actual), 0) AS valor_inventario
            FROM insumos
            WHERE negocio_id = %s AND COALESCE(activo, TRUE) = TRUE
            """,
            (negocio_id,),
        )
        valor_inventario = round(
            float(cursor.fetchone()["valor_inventario"] or 0), 2
        )

        if fecha_reinicio:
            cursor.execute(
                """
                SELECT COALESCE(SUM(utilidad_neta), 0) AS balance_30,
                       COALESCE(SUM(ingreso_efectivo + ingreso_tarjeta), 0) AS ingresos_30,
                       COALESCE(SUM(perdida_caja), 0) AS perdidas_caja
                FROM cierres_diarios
                WHERE negocio_id = %s
                  AND fecha >= DATE_SUB(CURDATE(), INTERVAL 30 DAY)
                  AND created_at >= %s
                """,
                (negocio_id, fecha_reinicio),
            )
        else:
            cursor.execute(
                """
                SELECT COALESCE(SUM(utilidad_neta), 0) AS balance_30,
                       COALESCE(SUM(ingreso_efectivo + ingreso_tarjeta), 0) AS ingresos_30,
                       COALESCE(SUM(perdida_caja), 0) AS perdidas_caja
                FROM cierres_diarios
                WHERE negocio_id = %s
                  AND fecha >= DATE_SUB(CURDATE(), INTERVAL 30 DAY)
                """,
                (negocio_id,),
            )
        res_30 = cursor.fetchone()
        balance_30_dias = round(float(res_30["balance_30"] or 0) + neta_abierta, 2)
        ingresos_30_dias = round(float(res_30["ingresos_30"] or 0) + ingreso_abierto, 2)
        perdidas_caja = round(float(res_30["perdidas_caja"] or 0), 2)
        margen_30_dias = (
            round((balance_30_dias / ingresos_30_dias * 100), 1)
            if ingresos_30_dias > 0
            else 0.0
        )

        if fecha_reinicio:
            cursor.execute(
                """
                SELECT DATE_FORMAT(fecha, '%d/%m/%Y') AS fecha_str,
                       fecha,
                       COALESCE(SUM(costo_mercancia_total), 0) AS gasto_dia
                FROM cierres_diarios
                WHERE negocio_id = %s
                  AND YEAR(fecha) = YEAR(CURDATE())
                  AND MONTH(fecha) = MONTH(CURDATE())
                  AND created_at >= %s
                GROUP BY fecha
                ORDER BY fecha ASC
                """,
                (negocio_id, fecha_reinicio),
            )
        else:
            cursor.execute(
                """
                SELECT DATE_FORMAT(fecha, '%d/%m/%Y') AS fecha_str,
                       fecha,
                       COALESCE(SUM(costo_mercancia_total), 0) AS gasto_dia
                FROM cierres_diarios
                WHERE negocio_id = %s
                  AND YEAR(fecha) = YEAR(CURDATE())
                  AND MONTH(fecha) = MONTH(CURDATE())
                GROUP BY fecha
                ORDER BY fecha ASC
                """,
                (negocio_id,),
            )
        filas_fab = cursor.fetchall()
        hoy_str = date.today().strftime("%d/%m/%Y")
        mapa_dias = {}
        for rf in filas_fab:
            f_key = rf["fecha_str"]
            mapa_dias[f_key] = round(float(rf["gasto_dia"] or 0), 2)

        if costo_abierto_hoy > 0:
            mapa_dias[hoy_str] = round(
                mapa_dias.get(hoy_str, 0.0) + costo_abierto_hoy, 2
            )

        gastos_fabricacion_dias = []
        acumulado_mes = 0.0
        for f_str, monto_dia in mapa_dias.items():
            acumulado_mes = round(acumulado_mes + monto_dia, 2)
            gastos_fabricacion_dias.append(
                {
                    "fecha": f_str,
                    "gasto_dia": monto_dia,
                    "acumulado": acumulado_mes,
                }
            )

        flujo_ventas = []
        for offset in range(6, -1, -1):
            dia_obj = date.today() - timedelta(days=offset)
            dia_iso = dia_obj.isoformat()
            dia_etiqueta = dia_obj.strftime("%d %b")

            cursor.execute(
                """
                SELECT COALESCE(SUM(ingreso_efectivo + ingreso_tarjeta), 0) AS ventas_c,
                       COALESCE(SUM(utilidad_neta), 0) AS util_c
                FROM cierres_diarios
                WHERE negocio_id = %s AND fecha = %s
                """,
                (negocio_id, dia_iso),
            )
            c_row = cursor.fetchone()

            cursor.execute(
                """
                SELECT COALESCE(SUM(total_venta), 0) AS ventas_a,
                       COALESCE(SUM(total_venta - costo_receta_total), 0) AS util_a
                FROM ventas_pos_dia
                WHERE negocio_id = %s AND cerrado = FALSE AND DATE(fecha_hora) = %s
                """,
                (negocio_id, dia_iso),
            )
            a_row = cursor.fetchone()

            v_dia = round(
                float(c_row["ventas_c"] or 0) + float(a_row["ventas_a"] or 0), 2
            )
            u_dia = round(
                float(c_row["util_c"] or 0) + float(a_row["util_a"] or 0), 2
            )
            flujo_ventas.append(
                {
                    "etiqueta": dia_etiqueta,
                    "ventas": v_dia,
                    "utilidad": u_dia,
                }
            )

        cursor.execute(
            """
            SELECT COALESCE(NULLIF(d.producto_nombre, ''), p.nombre, 'Producto') AS nombre,
                   COALESCE(SUM(d.cantidad), 0) AS unidades
            FROM detalle_ventas_pos d
            JOIN ventas_pos_dia v ON d.venta_id = v.id
            LEFT JOIN productos p ON d.producto_id = p.id
            WHERE v.negocio_id = %s
            GROUP BY nombre
            ORDER BY unidades DESC
            LIMIT 6
            """,
            (negocio_id,),
        )
        top_productos = [
            {"nombre": row["nombre"], "unidades": int(row["unidades"] or 0)}
            for row in cursor.fetchall()
        ]

        # Ventas recientes de caja con lista de productos y nota
        cursor.execute(
            """
            SELECT id,
                   COALESCE(numero_ticket_turno, id) AS numero_ticket_turno,
                   DATE_FORMAT(fecha_hora, '%d/%m %H:%i') AS hora,
                   total_venta,
                   costo_receta_total,
                   COALESCE(nota, '') AS nota
            FROM ventas_pos_dia
            WHERE negocio_id = %s
            ORDER BY id DESC
            LIMIT 10
            """,
            (negocio_id,),
        )
        ventas_recientes = cursor.fetchall()
        _adjuntar_items_a_tickets(cursor, ventas_recientes)

        actividad = []
        for vr in ventas_recientes:
            actividad.append(
                {
                    "id": vr["id"],
                    "numero_ticket": vr["numero_ticket"],
                    "titulo": f"Ticket #{vr['numero_ticket']}",
                    "hora": vr["hora"],
                    "monto": vr["total_venta"],
                    "utilidad": vr["utilidad"],
                    "margen": vr["margen"],
                    "nota": vr["nota"],
                    "items": vr["items"],
                    "tipo": "ingreso",
                }
            )

        if fecha_reinicio:
            cursor.execute(
                """
                SELECT id, DATE_FORMAT(fecha, '%d/%m/%Y') AS fecha,
                       (ingreso_efectivo + ingreso_tarjeta) AS ingreso_total,
                       COALESCE(costo_mercancia_total, 0) AS costo_fabricacion,
                       COALESCE(ganancia_bruta, utilidad_neta) AS ganancia_neta_turno,
                       utilidad_neta,
                       COALESCE(perdida_caja, 0) AS perdida_caja,
                       apartado_sat,
                       COALESCE(notas, '') AS notas
                FROM cierres_diarios
                WHERE negocio_id = %s AND created_at >= %s
                ORDER BY fecha DESC, id DESC
                LIMIT 30
                """,
                (negocio_id, fecha_reinicio),
            )
        else:
            cursor.execute(
                """
                SELECT id, DATE_FORMAT(fecha, '%d/%m/%Y') AS fecha,
                       (ingreso_efectivo + ingreso_tarjeta) AS ingreso_total,
                       COALESCE(costo_mercancia_total, 0) AS costo_fabricacion,
                       COALESCE(ganancia_bruta, utilidad_neta) AS ganancia_neta_turno,
                       utilidad_neta,
                       COALESCE(perdida_caja, 0) AS perdida_caja,
                       apartado_sat,
                       COALESCE(notas, '') AS notas
                FROM cierres_diarios
                WHERE negocio_id = %s
                ORDER BY fecha DESC, id DESC
                LIMIT 30
                """,
                (negocio_id,),
            )
        historial = cursor.fetchall()
        for h in historial:
            h["ingreso_total"] = float(h["ingreso_total"] or 0)
            h["costo_fabricacion"] = float(h["costo_fabricacion"] or 0)
            h["ganancia_neta_turno"] = float(h["ganancia_neta_turno"] or 0)
            h["ganancia_bruta"] = h["ganancia_neta_turno"]
            h["utilidad_neta"] = float(h["utilidad_neta"] or 0)
            h["perdida_caja"] = float(h["perdida_caja"] or 0)
            h["apartado_sat"] = float(h["apartado_sat"] or 0)
        _adjuntar_tickets_a_cierres(cursor, negocio_id, historial)

        cursor.execute(
            """
            SELECT id, nombre, costo_calculado, precio_venta
            FROM productos
            WHERE negocio_id = %s AND activo = TRUE
            ORDER BY nombre ASC
            """,
            (negocio_id,),
        )
        platillos = cursor.fetchall()
        for p in platillos:
            cc = float(p["costo_calculado"] or 0)
            pv = float(p["precio_venta"] or 0)
            p["costo_calculado"] = cc
            p["precio_venta"] = pv
            p["margen"] = round(((pv - cc) / pv * 100), 1) if pv > 0 else 0.0

        return {
            "utilidad_hoy": ganado_hoy,
            "ganado_hoy": ganado_hoy,
            "ventas_hoy": ventas_hoy,
            "margen_hoy": margen_hoy,
            "valor_inventario": valor_inventario,
            "utilidad_30_dias": balance_30_dias,
            "balance_30_dias": balance_30_dias,
            "ingresos_30_dias": ingresos_30_dias,
            "margen_30_dias": margen_30_dias,
            "perdidas_caja_acumuladas": perdidas_caja,
            "gastos_fabricacion_mes": acumulado_mes,
            "gastos_fabricacion_dias": gastos_fabricacion_dias,
            "flujo_ventas": flujo_ventas,
            "productos_mas_vendidos": top_productos,
            "actividad_reciente": actividad,
            "suscripcion": suscripcion,
            "historial_cierres": historial,
            "platillos": platillos,
        }
    finally:
        cursor.close()
        conn.close()


@app.post("/negocios/{negocio_id}/reiniciar")
def reiniciar_mes_negocio(negocio_id: int, datos: ReinicioMensualRequest):
    conn = get_db_connection()
    if not conn:
        raise HTTPException(status_code=500, detail="Sin conexión a la base de datos")
    cursor = conn.cursor(dictionary=True)
    try:
        cursor.execute(
            "SELECT id FROM usuarios WHERE id = %s AND negocio_id = %s AND password_hash = %s",
            (datos.usuario_id, negocio_id, datos.password.strip()),
        )
        if not cursor.fetchone():
            raise HTTPException(
                status_code=401,
                detail="Contraseña incorrecta. No se reinició el periodo.",
            )

        cursor.execute(
            "UPDATE negocios SET fecha_reinicio = NOW() WHERE id = %s", (negocio_id,)
        )
        cursor.execute(
            "UPDATE ventas_pos_dia SET cerrado = TRUE WHERE negocio_id = %s AND cerrado = FALSE",
            (negocio_id,),
        )
        conn.commit()
        return {"mensaje": "Periodo reiniciado en ceros correctamente"}
    finally:
        cursor.close()
        conn.close()


# --- ENDPOINTS DE PROVEEDORES, CATEGORÍAS, PEDIDOS B2B, RESEÑAS Y REPORTES ---


@app.post("/proveedores/publicar")
def publicar_producto_proveedor(datos: PublicarProveedorRequest):
    conn = get_db_connection()
    if not conn:
        raise HTTPException(status_code=500, detail="Sin conexión a la base de datos")
    cursor = conn.cursor(dictionary=True)
    try:
        negocio_dueno_id = datos.negocio_id or 1
        if datos.usuario_id is not None:
            cursor.execute(
                "SELECT negocio_id FROM usuarios WHERE id = %s", (datos.usuario_id,)
            )
            usr = cursor.fetchone()
            if usr:
                negocio_dueno_id = usr["negocio_id"]

        cursor.execute(
            """
            SELECT nombre,
                   COALESCE(tipo_cuenta, 'comercio') AS tipo_cuenta,
                   COALESCE(telefono, '') AS telefono,
                   COALESCE(direccion, '') AS direccion,
                   COALESCE(envio_domicilio, FALSE) AS envio_domicilio
            FROM negocios
            WHERE id = %s
            """,
            (negocio_dueno_id,),
        )
        neg = cursor.fetchone()
        if not neg:
            raise HTTPException(status_code=404, detail="Negocio no encontrado")

        if (neg["tipo_cuenta"] or "").strip().lower() != "proveedor":
            raise HTTPException(
                status_code=403,
                detail="Tu cuenta está configurada como Comercio. Cambia tu tipo de cuenta a Proveedor en tu Perfil para publicar productos.",
            )

        verificar_suscripcion_operativa(cursor, negocio_dueno_id)

        ins_mayus = datos.insumo_nombre.strip().upper()
        if not ins_mayus:
            raise HTTPException(
                status_code=400, detail="El nombre del producto es obligatorio"
            )
        if datos.precio_unitario <= 0:
            raise HTTPException(
                status_code=400, detail="El precio de venta debe ser mayor a 0"
            )
        if datos.stock_disponible <= 0:
            raise HTTPException(
                status_code=400,
                detail="Indica la cantidad disponible en almacén (mayor a 0)",
            )

        # Datos automáticos desde el perfil del proveedor
        neg_mayus = (
            neg["nombre"].strip().upper()
            or (datos.nombre_negocio or "").strip().upper()
        )
        tel_perfil = (neg["telefono"] or datos.telefono or "").strip()
        dir_perfil = (neg["direccion"] or datos.direccion or datos.ciudad or "").strip()
        envio_perfil = bool(neg["envio_domicilio"])
        cat_clean = (datos.categoria or "General").strip() or "General"

        if not tel_perfil or not dir_perfil:
            raise HTTPException(
                status_code=400,
                detail="Completa tu teléfono y dirección en el ícono de tu Perfil antes de publicar.",
            )

        raiz = obtener_raiz_insumo(ins_mayus, cursor)

        cursor.execute(
            "SELECT id FROM proveedores WHERE negocio_id = %s LIMIT 1",
            (negocio_dueno_id,),
        )
        prov = cursor.fetchone()
        if prov:
            proveedor_id = prov["id"]
            cursor.execute(
                """
                UPDATE proveedores
                SET nombre = %s,
                    telefono = %s,
                    categoria = %s,
                    categoria_principal = %s,
                    direccion = %s,
                    ciudad = %s,
                    envio_domicilio = %s,
                    horario_venta = %s
                WHERE id = %s
                """,
                (
                    neg_mayus,
                    tel_perfil,
                    cat_clean,
                    cat_clean,
                    dir_perfil,
                    dir_perfil,
                    envio_perfil,
                    (datos.horario_venta or "Todo el día").strip(),
                    proveedor_id,
                ),
            )
        else:
            cursor.execute(
                """
                INSERT INTO proveedores
                (negocio_id, nombre, telefono, categoria, categoria_principal, direccion, ciudad,
                 colonia, calle, numero_casa, codigo_postal, horario_venta, envio_domicilio)
                VALUES (%s, %s, %s, %s, %s, %s, %s, '', '', '', '', %s, %s)
                """,
                (
                    negocio_dueno_id,
                    neg_mayus,
                    tel_perfil,
                    cat_clean,
                    cat_clean,
                    dir_perfil,
                    dir_perfil,
                    (datos.horario_venta or "Todo el día").strip(),
                    envio_perfil,
                ),
            )
            proveedor_id = cursor.lastrowid

        cursor.execute(
            """
            INSERT INTO catalogo_proveedores
            (proveedor_id, insumo_nombre, insumo_raiz, categoria, precio_unitario, costo_unitario, stock_disponible, unidad_medida, activo)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, TRUE)
            """,
            (
                proveedor_id,
                ins_mayus,
                raiz,
                cat_clean,
                datos.precio_unitario,
                max(0.0, float(datos.costo_unitario or 0.0)),
                datos.stock_disponible,
                datos.unidad_medida.strip(),
            ),
        )

        conn.commit()
        return {
            "id": cursor.lastrowid,
            "mensaje": f"Producto {ins_mayus} publicado en {cat_clean}",
        }
    except HTTPException:
        conn.rollback()
        raise
    except Exception as e:
        conn.rollback()
        raise HTTPException(status_code=400, detail=str(e))
    finally:
        cursor.close()
        conn.close()


@app.put("/proveedores/catalogo/{catalogo_id}")
def actualizar_precio_proveedor(catalogo_id: int, datos: EditarPrecioProveedorRequest):
    if datos.precio_unitario <= 0:
        raise HTTPException(status_code=400, detail="El precio debe ser mayor a 0")

    conn = get_db_connection()
    if not conn:
        raise HTTPException(status_code=500, detail="Sin conexión a la base de datos")
    cursor = conn.cursor(dictionary=True)
    try:
        _verificar_dueno_catalogo(cursor, catalogo_id, datos.usuario_id)
        if datos.stock_disponible is not None and datos.costo_unitario is not None:
            cursor.execute(
                """
                UPDATE catalogo_proveedores
                SET precio_unitario = %s, stock_disponible = %s, costo_unitario = %s
                WHERE id = %s
                """,
                (
                    datos.precio_unitario,
                    max(0.0, float(datos.stock_disponible)),
                    max(0.0, float(datos.costo_unitario)),
                    catalogo_id,
                ),
            )
        elif datos.stock_disponible is not None:
            cursor.execute(
                """
                UPDATE catalogo_proveedores
                SET precio_unitario = %s, stock_disponible = %s
                WHERE id = %s
                """,
                (
                    datos.precio_unitario,
                    max(0.0, float(datos.stock_disponible)),
                    catalogo_id,
                ),
            )
        else:
            cursor.execute(
                "UPDATE catalogo_proveedores SET precio_unitario = %s WHERE id = %s",
                (datos.precio_unitario, catalogo_id),
            )
        conn.commit()
        return {"mensaje": "Producto actualizado correctamente"}
    except HTTPException:
        conn.rollback()
        raise
    except Exception as e:
        conn.rollback()
        raise HTTPException(status_code=400, detail=str(e))
    finally:
        cursor.close()
        conn.close()


@app.delete("/proveedores/catalogo/{catalogo_id}")
def eliminar_producto_proveedor(
    catalogo_id: int, usuario_id: Optional[int] = Query(default=None)
):
    conn = get_db_connection()
    if not conn:
        raise HTTPException(status_code=500, detail="Sin conexión a la base de datos")
    cursor = conn.cursor(dictionary=True)
    try:
        _verificar_dueno_catalogo(cursor, catalogo_id, usuario_id)
        cursor.execute(
            "DELETE FROM proveedores_favoritos WHERE catalogo_id = %s",
            (catalogo_id,),
        )
        cursor.execute(
            "UPDATE catalogo_proveedores SET activo = FALSE WHERE id = %s",
            (catalogo_id,),
        )
        conn.commit()
        return {"mensaje": "Producto eliminado de tu catálogo de proveedor"}
    except HTTPException:
        conn.rollback()
        raise
    except Exception as e:
        conn.rollback()
        raise HTTPException(status_code=400, detail=str(e))
    finally:
        cursor.close()
        conn.close()


@app.get("/proveedores/buscar/{negocio_id}")
def buscar_proveedores_marketplace(
    negocio_id: int,
    q: str = Query(default=""),
    categoria: str = Query(default=""),
    usuario_id: Optional[int] = Query(default=None),
):
    conn = get_db_connection()
    if not conn:
        raise HTTPException(status_code=500, detail="Sin conexión a la base de datos")
    cursor = conn.cursor(dictionary=True)
    try:
        cursor.execute(
            "SELECT UPPER(nombre) AS nombre FROM negocios WHERE id = %s", (negocio_id,)
        )
        neg_actual = cursor.fetchone()
        nombre_negocio_actual = (neg_actual["nombre"] or "").strip() if neg_actual else ""

        termino = limpiar_texto(q)
        raiz = obtener_raiz_insumo(termino, cursor)
        cat_clean = categoria.strip()
        filtrar_cat = bool(cat_clean) and cat_clean.lower() not in ("todas", "todo", "all")

        sql = """
            SELECT c.id AS catalogo_id,
                   c.insumo_nombre,
                   c.insumo_raiz,
                   COALESCE(NULLIF(c.categoria, ''), 'General') AS categoria,
                   c.precio_unitario,
                   COALESCE(c.costo_unitario, 0) AS costo_unitario,
                   COALESCE(c.stock_disponible, 0) AS stock_disponible,
                   c.unidad_medida,
                   p.id AS proveedor_id,
                   p.negocio_id AS proveedor_negocio_id,
                   UPPER(p.nombre) AS proveedor_nombre,
                   COALESCE(NULLIF(n.telefono, ''), p.telefono, '') AS telefono,
                   COALESCE(NULLIF(n.direccion, ''), NULLIF(p.direccion, ''), p.ciudad, '') AS direccion,
                   COALESCE(n.envio_domicilio, p.envio_domicilio, FALSE) AS envio_domicilio,
                   COALESCE(n.calificacion_promedio, p.calificacion_promedio, 0) AS calificacion_promedio,
                   COALESCE(n.total_resenas, p.total_resenas, 0) AS total_resenas,
                   p.horario_venta,
                   CASE WHEN f.id IS NOT NULL THEN 1 ELSE 0 END AS es_favorito
            FROM catalogo_proveedores c
            JOIN proveedores p ON c.proveedor_id = p.id
            LEFT JOIN negocios n ON p.negocio_id = n.id
            LEFT JOIN proveedores_favoritos f ON f.catalogo_id = c.id AND f.negocio_id = %s
            WHERE c.activo = TRUE
        """
        params = [negocio_id]

        if filtrar_cat:
            sql += " AND LOWER(COALESCE(NULLIF(c.categoria, ''), 'General')) = %s"
            params.append(cat_clean.lower())

        if termino:
            sql += " AND (c.insumo_raiz = %s OR c.insumo_nombre LIKE %s OR c.insumo_raiz LIKE %s)"
            params.extend([raiz, f"%{termino}%", f"%{raiz}%"])
            sql += " ORDER BY c.precio_unitario ASC"
        else:
            sql += " ORDER BY c.insumo_nombre ASC, c.precio_unitario ASC"

        cursor.execute(sql, tuple(params))
        resultados = cursor.fetchall()
        for idx, r in enumerate(resultados):
            r["precio_unitario"] = float(r["precio_unitario"] or 0)
            r["costo_unitario"] = float(r["costo_unitario"] or 0)
            r["stock_disponible"] = float(r["stock_disponible"] or 0)
            r["envio_domicilio"] = bool(r["envio_domicilio"])
            r["calificacion_promedio"] = float(r["calificacion_promedio"] or 0)
            r["total_resenas"] = int(r["total_resenas"] or 0)
            r["ciudad"] = r["direccion"]
            r["es_favorito"] = bool(r["es_favorito"])
            r["es_mas_barato"] = idx == 0 and len(resultados) > 0 and bool(termino)
            es_mismo_neg = r.get("proveedor_negocio_id") == negocio_id and negocio_id != 1
            es_mismo_nombre = (
                bool(nombre_negocio_actual)
                and (r["proveedor_nombre"] or "").strip() == nombre_negocio_actual
            )
            r["es_mio"] = bool(es_mismo_neg or es_mismo_nombre)
        return resultados
    finally:
        cursor.close()
        conn.close()


# --- FLUJO DE PEDIDOS B2B (COMERCIO -> PROVEEDOR -> CAJA DEL PROVEEDOR) ---


@app.post("/pedidos/crear")
def crear_pedido_proveedor(datos: CrearPedidoProveedorRequest):
    if datos.cantidad <= 0:
        raise HTTPException(
            status_code=400, detail="La cantidad solicitada debe ser mayor a 0"
        )

    conn = get_db_connection()
    if not conn:
        raise HTTPException(status_code=500, detail="Sin conexión a la base de datos")
    cursor = conn.cursor(dictionary=True)
    try:
        verificar_suscripcion_operativa(cursor, datos.comprador_negocio_id)

        cursor.execute(
            """
            SELECT c.id AS catalogo_id, c.insumo_nombre, c.precio_unitario,
                   COALESCE(c.costo_unitario, 0) AS costo_unitario,
                   COALESCE(c.stock_disponible, 0) AS stock_disponible,
                   c.unidad_medida,
                   p.id AS proveedor_id, p.negocio_id AS proveedor_negocio_id,
                   UPPER(p.nombre) AS proveedor_nombre,
                   COALESCE(n.envio_domicilio, p.envio_domicilio, FALSE) AS envio_domicilio
            FROM catalogo_proveedores c
            JOIN proveedores p ON c.proveedor_id = p.id
            LEFT JOIN negocios n ON p.negocio_id = n.id
            WHERE c.id = %s AND c.activo = TRUE
            """,
            (datos.catalogo_id,),
        )
        prod = cursor.fetchone()
        if not prod:
            raise HTTPException(
                status_code=404, detail="Producto de proveedor no disponible"
            )

        prov_neg_id = int(prod["proveedor_negocio_id"] or 1)
        if prov_neg_id == int(datos.comprador_negocio_id):
            raise HTTPException(
                status_code=400, detail="No puedes hacerte un pedido a ti mismo"
            )

        stock_disp = float(prod["stock_disponible"] or 0)
        if stock_disp > 0 and datos.cantidad > stock_disp:
            raise HTTPException(
                status_code=400,
                detail=f"Solo hay {stock_disp} {prod['unidad_medida']} disponibles en almacén",
            )

        modalidad = (
            "domicilio"
            if datos.modalidad_entrega.strip().lower() == "domicilio"
            else "recoger"
        )
        if modalidad == "domicilio" and not bool(prod["envio_domicilio"]):
            raise HTTPException(
                status_code=400,
                detail="Este proveedor no ofrece envío a domicilio; elige recoger directamente",
            )

        cursor.execute(
            """
            SELECT nombre, COALESCE(telefono, '') AS telefono, COALESCE(direccion, '') AS direccion
            FROM negocios
            WHERE id = %s
            """,
            (datos.comprador_negocio_id,),
        )
        comp = cursor.fetchone() or {}
        comp_nombre = comp.get("nombre") or f"Comercio #{datos.comprador_negocio_id}"
        comp_tel = comp.get("telefono") or ""
        comp_dir = comp.get("direccion") or ""

        cursor.execute(
            "SELECT nombre FROM usuarios WHERE id = %s", (datos.comprador_usuario_id,)
        )
        usr = cursor.fetchone()
        remitente_nombre = usr["nombre"] if usr else comp_nombre

        pu = float(prod["precio_unitario"] or 0)
        cu = float(prod["costo_unitario"] or 0)
        total_ped = round(datos.cantidad * pu, 2)

        cursor.execute(
            """
            INSERT INTO pedidos_proveedores
            (catalogo_id, proveedor_id, proveedor_negocio_id, proveedor_nombre,
             comprador_negocio_id, comprador_usuario_id, comprador_nombre,
             comprador_telefono, comprador_direccion,
             insumo_nombre, unidad_medida, cantidad, precio_unitario, costo_unitario,
             total_pedido, modalidad_entrega, estado)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'pendiente')
            """,
            (
                prod["catalogo_id"],
                prod["proveedor_id"],
                prov_neg_id,
                prod["proveedor_nombre"],
                datos.comprador_negocio_id,
                datos.comprador_usuario_id,
                comp_nombre,
                comp_tel,
                comp_dir,
                prod["insumo_nombre"],
                prod["unidad_medida"],
                datos.cantidad,
                pu,
                cu,
                total_ped,
                modalidad,
            ),
        )
        pedido_id = cursor.lastrowid

        entrega_txt = (
            f"Envío a domicilio ({comp_dir or 'ver perfil'})"
            if modalidad == "domicilio"
            else "Recoger directamente"
        )
        msg_notif = (
            f"NUEVO PEDIDO #{pedido_id}: {comp_nombre} quiere {datos.cantidad:g} "
            f"{prod['unidad_medida']} de {prod['insumo_nombre']} (${total_ped:.2f}) · {entrega_txt}"
        )
        cursor.execute(
            """
            INSERT INTO mensajes_proveedores
            (proveedor_id, proveedor_nombre, cliente_negocio_id, cliente_nombre,
             remitente_usuario_id, remitente_negocio_id, remitente_nombre,
             destinatario_negocio_id, mensaje, leido)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, FALSE)
            """,
            (
                prod["proveedor_id"],
                prod["proveedor_nombre"],
                datos.comprador_negocio_id,
                comp_nombre,
                datos.comprador_usuario_id,
                datos.comprador_negocio_id,
                remitente_nombre,
                prov_neg_id,
                msg_notif,
            ),
        )

        conn.commit()
        return {
            "pedido_id": pedido_id,
            "total_pedido": total_ped,
            "mensaje": f"Pedido enviado a {prod['proveedor_nombre']}. Te avisaremos cuando acepte.",
        }
    except HTTPException:
        conn.rollback()
        raise
    except Exception as e:
        conn.rollback()
        raise HTTPException(status_code=400, detail=str(e))
    finally:
        cursor.close()
        conn.close()


@app.get("/pedidos/listar/{negocio_id}")
def listar_pedidos_b2b(negocio_id: int):
    conn = get_db_connection()
    if not conn:
        raise HTTPException(status_code=500, detail="Sin conexión a la base de datos")
    cursor = conn.cursor(dictionary=True)
    try:
        cursor.execute(
            """
            SELECT id, catalogo_id, proveedor_id, proveedor_negocio_id, proveedor_nombre,
                   comprador_negocio_id, comprador_nombre, comprador_telefono, comprador_direccion,
                   insumo_nombre, unidad_medida, cantidad, precio_unitario, costo_unitario,
                   total_pedido, modalidad_entrega, estado, venta_pos_id,
                   COALESCE(nota_estado, '') AS nota_estado,
                   DATE_FORMAT(fecha_hora, '%d/%m %H:%i') AS fecha_hora
            FROM pedidos_proveedores
            WHERE proveedor_negocio_id = %s
            ORDER BY CASE WHEN estado = 'pendiente' THEN 0 ELSE 1 END, id DESC
            LIMIT 60
            """,
            (negocio_id,),
        )
        recibidos = cursor.fetchall()

        cursor.execute(
            """
            SELECT id, catalogo_id, proveedor_id, proveedor_negocio_id, proveedor_nombre,
                   comprador_negocio_id, comprador_nombre, comprador_telefono, comprador_direccion,
                   insumo_nombre, unidad_medida, cantidad, precio_unitario, costo_unitario,
                   total_pedido, modalidad_entrega, estado, venta_pos_id,
                   COALESCE(nota_estado, '') AS nota_estado,
                   DATE_FORMAT(fecha_hora, '%d/%m %H:%i') AS fecha_hora
            FROM pedidos_proveedores
            WHERE comprador_negocio_id = %s
            ORDER BY id DESC
            LIMIT 60
            """,
            (negocio_id,),
        )
        realizados = cursor.fetchall()

        for lista in (recibidos, realizados):
            for p in lista:
                cant = float(p["cantidad"] or 0)
                pu = float(p["precio_unitario"] or 0)
                cu = float(p["costo_unitario"] or 0)
                tot = float(p["total_pedido"] or 0)
                costo_tot = round(cant * cu, 2)
                util = round(tot - costo_tot, 2)
                p["cantidad"] = cant
                p["precio_unitario"] = pu
                p["costo_unitario"] = cu
                p["total_pedido"] = tot
                p["costo_total"] = costo_tot
                p["utilidad"] = util
                p["margen"] = round((util / tot * 100), 1) if tot > 0 else 0.0

        return {"recibidos": recibidos, "realizados": realizados}
    finally:
        cursor.close()
        conn.close()


def _registrar_ticket_desde_pedido(cursor, ped: dict) -> int:
    prov_neg_id = int(ped["proveedor_negocio_id"])
    cursor.execute(
        "SELECT id FROM usuarios WHERE negocio_id = %s ORDER BY id ASC LIMIT 1",
        (prov_neg_id,),
    )
    usr = cursor.fetchone()
    usr_id = int(usr["id"]) if usr else 1

    cant = float(ped["cantidad"] or 1)
    pu = float(ped["precio_unitario"] or 0)
    cu = float(ped["costo_unitario"] or 0)
    total_venta = round(float(ped["total_pedido"] or (cant * pu)), 2)
    costo_total = round(cant * cu, 2)
    num_ticket = _obtener_siguiente_ticket_turno(cursor, prov_neg_id)
    nota = f"Pedido #{ped['id']} · {ped['comprador_nombre']} ({ped['modalidad_entrega']})"

    cursor.execute(
        """
        INSERT INTO ventas_pos_dia
        (negocio_id, usuario_id, total_venta, monto_recibido, cambio_entregado,
         costo_receta_total, cerrado, numero_ticket_turno, nota, origen)
        VALUES (%s, %s, %s, %s, 0, %s, FALSE, %s, %s, 'pedido_b2b')
        """,
        (
            prov_neg_id,
            usr_id,
            total_venta,
            total_venta,
            costo_total,
            num_ticket,
            nota[:255],
        ),
    )
    venta_id = cursor.lastrowid
    desc_item = f"{cant:g} {ped['unidad_medida']} {ped['insumo_nombre']}"
    cursor.execute(
        """
        INSERT INTO detalle_ventas_pos
        (venta_id, producto_id, producto_nombre, cantidad, precio_unitario, costo_unitario)
        VALUES (%s, 0, %s, 1, %s, %s)
        """,
        (venta_id, desc_item[:150], total_venta, costo_total),
    )
    return venta_id


@app.post("/pedidos/{pedido_id}/responder")
def responder_pedido_proveedor(pedido_id: int, datos: ResponderPedidoProveedorRequest):
    conn = get_db_connection()
    if not conn:
        raise HTTPException(status_code=500, detail="Sin conexión a la base de datos")
    cursor = conn.cursor(dictionary=True)
    try:
        cursor.execute(
            "SELECT * FROM pedidos_proveedores WHERE id = %s", (pedido_id,)
        )
        ped = cursor.fetchone()
        if not ped:
            raise HTTPException(status_code=404, detail="Pedido no encontrado")

        es_proveedor = int(ped["proveedor_negocio_id"]) == int(datos.negocio_id)
        es_comprador = int(ped["comprador_negocio_id"]) == int(datos.negocio_id)
        if not (es_proveedor or es_comprador):
            raise HTTPException(
                status_code=403, detail="No tienes permiso para gestionar este pedido"
            )

        accion = datos.accion.strip().lower()
        cursor.execute(
            "SELECT id FROM usuarios WHERE negocio_id = %s ORDER BY id ASC LIMIT 1",
            (datos.negocio_id,),
        )
        usr_act = cursor.fetchone()
        rem_usr_id = int(usr_act["id"]) if usr_act else 1

        if accion == "aceptar":
            if not es_proveedor:
                raise HTTPException(
                    status_code=403, detail="Solo el proveedor puede aceptar el pedido"
                )
            if ped["estado"] == "aceptado":
                return {"mensaje": "Este pedido ya fue aceptado anteriormente"}

            # Descontar del almacén del proveedor
            cursor.execute(
                """
                UPDATE catalogo_proveedores
                SET stock_disponible = GREATEST(0, stock_disponible - %s)
                WHERE id = %s
                """,
                (ped["cantidad"], ped["catalogo_id"]),
            )

            # Registrar venta y ticket en la caja del proveedor con costo, venta y margen
            venta_id = _registrar_ticket_desde_pedido(cursor, ped)

            cursor.execute(
                """
                UPDATE pedidos_proveedores
                SET estado = 'aceptado', venta_pos_id = %s,
                    nota_estado = 'Pedido aceptado y registrado en caja'
                WHERE id = %s
                """,
                (venta_id, pedido_id),
            )

            msg_chat = (
                f"PEDIDO #{pedido_id} ACEPTADO por {ped['proveedor_nombre']}: "
                f"{float(ped['cantidad']):g} {ped['unidad_medida']} de {ped['insumo_nombre']} "
                f"(${float(ped['total_pedido']):.2f}). Modalidad: {ped['modalidad_entrega']}."
            )
            cursor.execute(
                """
                INSERT INTO mensajes_proveedores
                (proveedor_id, proveedor_nombre, cliente_negocio_id, cliente_nombre,
                 remitente_usuario_id, remitente_negocio_id, remitente_nombre,
                 destinatario_negocio_id, mensaje, leido)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, FALSE)
                """,
                (
                    ped["proveedor_id"],
                    ped["proveedor_nombre"],
                    ped["comprador_negocio_id"],
                    ped["comprador_nombre"],
                    rem_usr_id,
                    ped["proveedor_negocio_id"],
                    ped["proveedor_nombre"],
                    ped["comprador_negocio_id"],
                    msg_chat,
                ),
            )
            conn.commit()
            return {
                "mensaje": "Pedido aceptado, descontado de tu almacén y registrado en tu caja",
                "venta_pos_id": venta_id,
            }

        elif accion == "cancelar":
            if ped["estado"] == "cancelado":
                return {"mensaje": "El pedido ya estaba cancelado"}

            # Si ya había sido aceptado, revertir stock y ticket abierto en caja
            if ped["estado"] == "aceptado":
                cursor.execute(
                    """
                    UPDATE catalogo_proveedores
                    SET stock_disponible = stock_disponible + %s
                    WHERE id = %s
                    """,
                    (ped["cantidad"], ped["catalogo_id"]),
                )
                if ped.get("venta_pos_id"):
                    cursor.execute(
                        "DELETE FROM detalle_ventas_pos WHERE venta_id = %s",
                        (ped["venta_pos_id"],),
                    )
                    cursor.execute(
                        "DELETE FROM ventas_pos_dia WHERE id = %s AND cerrado = FALSE",
                        (ped["venta_pos_id"],),
                    )

            quien = ped["proveedor_nombre"] if es_proveedor else ped["comprador_nombre"]
            dest = (
                ped["comprador_negocio_id"]
                if es_proveedor
                else ped["proveedor_negocio_id"]
            )
            cursor.execute(
                """
                UPDATE pedidos_proveedores
                SET estado = 'cancelado',
                    nota_estado = %s
                WHERE id = %s
                """,
                (f"Cancelado por {quien}", pedido_id),
            )
            cursor.execute(
                """
                INSERT INTO mensajes_proveedores
                (proveedor_id, proveedor_nombre, cliente_negocio_id, cliente_nombre,
                 remitente_usuario_id, remitente_negocio_id, remitente_nombre,
                 destinatario_negocio_id, mensaje, leido)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, FALSE)
                """,
                (
                    ped["proveedor_id"],
                    ped["proveedor_nombre"],
                    ped["comprador_negocio_id"],
                    ped["comprador_nombre"],
                    rem_usr_id,
                    datos.negocio_id,
                    quien,
                    dest,
                    f"PEDIDO #{pedido_id} CANCELADO por {quien} ({ped['insumo_nombre']}).",
                ),
            )
            conn.commit()
            return {"mensaje": "Venta/pedido cancelado correctamente"}

        elif accion == "sin_respuesta":
            auto_msg = (
                f"AVISO AUTOMÁTICO (Pedido #{pedido_id}): {ped['proveedor_nombre']} "
                "aún no ha seleccionado una opción para tu pedido. Te notificaremos en cuanto confirme."
            )
            cursor.execute(
                """
                UPDATE pedidos_proveedores
                SET nota_estado = 'Mensaje automático enviado al comprador'
                WHERE id = %s
                """,
                (pedido_id,),
            )
            cursor.execute(
                """
                INSERT INTO mensajes_proveedores
                (proveedor_id, proveedor_nombre, cliente_negocio_id, cliente_nombre,
                 remitente_usuario_id, remitente_negocio_id, remitente_nombre,
                 destinatario_negocio_id, mensaje, leido)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, FALSE)
                """,
                (
                    ped["proveedor_id"],
                    ped["proveedor_nombre"],
                    ped["comprador_negocio_id"],
                    ped["comprador_nombre"],
                    rem_usr_id,
                    ped["proveedor_negocio_id"],
                    ped["proveedor_nombre"],
                    ped["comprador_negocio_id"],
                    auto_msg,
                ),
            )
            conn.commit()
            return {"mensaje": "Mensaje automático enviado al comprador"}

        elif accion == "concretar_ticket":
            if not es_proveedor:
                raise HTTPException(
                    status_code=403, detail="Solo el proveedor puede generar el ticket en su turno"
                )
            if ped.get("venta_pos_id"):
                return {
                    "mensaje": "Este pedido ya tiene un ticket generado en tu turno",
                    "venta_pos_id": ped["venta_pos_id"],
                }

            if ped["estado"] != "aceptado":
                cursor.execute(
                    """
                    UPDATE catalogo_proveedores
                    SET stock_disponible = GREATEST(0, stock_disponible - %s)
                    WHERE id = %s
                    """,
                    (ped["cantidad"], ped["catalogo_id"]),
                )

            venta_id = _registrar_ticket_desde_pedido(cursor, ped)
            cursor.execute(
                """
                UPDATE pedidos_proveedores
                SET estado = 'aceptado', venta_pos_id = %s,
                    nota_estado = 'Venta concretada y ticket generado en turno'
                WHERE id = %s
                """,
                (venta_id, pedido_id),
            )
            conn.commit()
            return {
                "mensaje": "Ticket generado y agregado a la actividad del turno",
                "venta_pos_id": venta_id,
            }
        else:
            raise HTTPException(status_code=400, detail="Acción de pedido no válida")
    except HTTPException:
        conn.rollback()
        raise
    except Exception as e:
        conn.rollback()
        raise HTTPException(status_code=400, detail=str(e))
    finally:
        cursor.close()
        conn.close()


# --- RESEÑAS (1 A 5 ESTRELLAS) Y REPORTES DE PROVEEDORES ---


@app.post("/proveedores/resenas")
def calificar_proveedor(datos: CrearResenaProveedorRequest):
    if datos.estrellas < 1 or datos.estrellas > 5:
        raise HTTPException(
            status_code=400, detail="La calificación debe ser de 1 a 5 estrellas"
        )

    conn = get_db_connection()
    if not conn:
        raise HTTPException(status_code=500, detail="Sin conexión a la base de datos")
    cursor = conn.cursor(dictionary=True)
    try:
        cursor.execute(
            "SELECT id, negocio_id FROM proveedores WHERE id = %s",
            (datos.proveedor_id,),
        )
        prov = cursor.fetchone()
        if not prov:
            raise HTTPException(status_code=404, detail="Proveedor no encontrado")

        prov_neg_id = int(prov["negocio_id"] or 1)
        if prov_neg_id == int(datos.autor_negocio_id):
            raise HTTPException(
                status_code=400, detail="No puedes calificar tu propio negocio"
            )

        cursor.execute(
            "SELECT nombre FROM negocios WHERE id = %s", (datos.autor_negocio_id,)
        )
        autor = cursor.fetchone()
        autor_nombre = autor["nombre"] if autor else f"Usuario #{datos.autor_negocio_id}"

        cursor.execute(
            """
            INSERT INTO resenas_proveedores
            (proveedor_id, proveedor_negocio_id, autor_negocio_id, autor_nombre, estrellas, comentario)
            VALUES (%s, %s, %s, %s, %s, %s)
            ON DUPLICATE KEY UPDATE
                estrellas = VALUES(estrellas),
                comentario = VALUES(comentario),
                autor_nombre = VALUES(autor_nombre),
                fecha_hora = CURRENT_TIMESTAMP
            """,
            (
                datos.proveedor_id,
                prov_neg_id,
                datos.autor_negocio_id,
                autor_nombre,
                datos.estrellas,
                datos.comentario.strip()[:255],
            ),
        )

        cursor.execute(
            """
            SELECT ROUND(AVG(estrellas), 2) AS prom, COUNT(*) AS tot
            FROM resenas_proveedores
            WHERE proveedor_id = %s
            """,
            (datos.proveedor_id,),
        )
        stats = cursor.fetchone()
        prom = float(stats["prom"] or 0.0)
        tot = int(stats["tot"] or 0)

        cursor.execute(
            """
            UPDATE proveedores
            SET calificacion_promedio = %s, total_resenas = %s
            WHERE id = %s
            """,
            (prom, tot, datos.proveedor_id),
        )
        cursor.execute(
            """
            UPDATE negocios
            SET calificacion_promedio = %s, total_resenas = %s
            WHERE id = %s
            """,
            (prom, tot, prov_neg_id),
        )

        conn.commit()
        return {
            "mensaje": "Reseña guardada correctamente",
            "promedio": prom,
            "total_resenas": tot,
        }
    except HTTPException:
        conn.rollback()
        raise
    except Exception as e:
        conn.rollback()
        raise HTTPException(status_code=400, detail=str(e))
    finally:
        cursor.close()
        conn.close()


@app.get("/proveedores/resenas/{proveedor_id}")
def listar_resenas_proveedor(proveedor_id: int):
    conn = get_db_connection()
    if not conn:
        raise HTTPException(status_code=500, detail="Sin conexión a la base de datos")
    cursor = conn.cursor(dictionary=True)
    try:
        cursor.execute(
            """
            SELECT id, autor_negocio_id, autor_nombre, estrellas,
                   COALESCE(comentario, '') AS comentario,
                   DATE_FORMAT(fecha_hora, '%d/%m/%Y') AS fecha
            FROM resenas_proveedores
            WHERE proveedor_id = %s
            ORDER BY id DESC
            LIMIT 50
            """,
            (proveedor_id,),
        )
        resenas = cursor.fetchall()
        tot = len(resenas)
        prom = (
            round(sum(int(r["estrellas"]) for r in resenas) / tot, 2) if tot > 0 else 0.0
        )
        return {"promedio": prom, "total_resenas": tot, "resenas": resenas}
    finally:
        cursor.close()
        conn.close()


@app.post("/proveedores/reportar")
def reportar_proveedor(datos: CrearReporteProveedorRequest):
    if not datos.motivo.strip():
        raise HTTPException(
            status_code=400, detail="Selecciona un motivo para el reporte"
        )

    conn = get_db_connection()
    if not conn:
        raise HTTPException(status_code=500, detail="Sin conexión a la base de datos")
    cursor = conn.cursor(dictionary=True)
    try:
        cursor.execute(
            "SELECT id, negocio_id, UPPER(nombre) AS nombre FROM proveedores WHERE id = %s",
            (datos.proveedor_id,),
        )
        prov = cursor.fetchone()
        if not prov:
            raise HTTPException(status_code=404, detail="Proveedor no encontrado")

        cursor.execute(
            "SELECT nombre FROM negocios WHERE id = %s", (datos.reportante_negocio_id,)
        )
        rep = cursor.fetchone()
        rep_nombre = rep["nombre"] if rep else f"Usuario #{datos.reportante_negocio_id}"

        cursor.execute(
            """
            INSERT INTO reportes_proveedores
            (proveedor_id, proveedor_negocio_id, proveedor_nombre, catalogo_id,
             reportante_negocio_id, reportante_nombre, motivo, detalle, estado)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'pendiente')
            """,
            (
                prov["id"],
                int(prov["negocio_id"] or 1),
                prov["nombre"],
                datos.catalogo_id,
                datos.reportante_negocio_id,
                rep_nombre,
                datos.motivo.strip(),
                datos.detalle.strip(),
            ),
        )
        conn.commit()
        return {
            "id": cursor.lastrowid,
            "mensaje": "Reporte enviado al administrador para revisión",
        }
    except HTTPException:
        conn.rollback()
        raise
    except Exception as e:
        conn.rollback()
        raise HTTPException(status_code=400, detail=str(e))
    finally:
        cursor.close()
        conn.close()


# --- FAVORITOS Y OPCIONES DE INSUMO ---


@app.post("/proveedores/favoritos")
def agregar_proveedor_favorito(datos: FavoritoProveedorRequest):
    conn = get_db_connection()
    if not conn:
        raise HTTPException(status_code=500, detail="Sin conexión a la base de datos")
    cursor = conn.cursor()
    try:
        cursor.execute(
            """
            INSERT IGNORE INTO proveedores_favoritos (negocio_id, catalogo_id)
            VALUES (%s, %s)
            """,
            (datos.negocio_id, datos.catalogo_id),
        )
        conn.commit()
        return {"mensaje": "Agregado a favoritos"}
    finally:
        cursor.close()
        conn.close()


@app.delete("/proveedores/favoritos/{negocio_id}/{catalogo_id}")
def quitar_proveedor_favorito(negocio_id: int, catalogo_id: int):
    conn = get_db_connection()
    if not conn:
        raise HTTPException(status_code=500, detail="Sin conexión a la base de datos")
    cursor = conn.cursor()
    try:
        cursor.execute(
            "DELETE FROM proveedores_favoritos WHERE negocio_id = %s AND catalogo_id = %s",
            (negocio_id, catalogo_id),
        )
        conn.commit()
        return {"mensaje": "Eliminado de favoritos"}
    finally:
        cursor.close()
        conn.close()


@app.get("/proveedores/favoritos/{negocio_id}")
def listar_proveedores_favoritos_con_ranking(negocio_id: int):
    conn = get_db_connection()
    if not conn:
        raise HTTPException(status_code=500, detail="Sin conexión a la base de datos")
    cursor = conn.cursor(dictionary=True)
    try:
        cursor.execute(
            """
            SELECT c.id AS catalogo_id, c.insumo_nombre, c.insumo_raiz,
                   COALESCE(NULLIF(c.categoria, ''), 'General') AS categoria,
                   c.precio_unitario, COALESCE(c.stock_disponible, 0) AS stock_disponible,
                   c.unidad_medida,
                   p.id AS proveedor_id, UPPER(p.nombre) AS proveedor_nombre, p.telefono,
                   COALESCE(NULLIF(p.direccion, ''), p.ciudad, '') AS direccion,
                   COALESCE(p.envio_domicilio, FALSE) AS envio_domicilio,
                   COALESCE(p.calificacion_promedio, 0) AS calificacion_promedio,
                   COALESCE(p.total_resenas, 0) AS total_resenas,
                   p.horario_venta
            FROM proveedores_favoritos f
            JOIN catalogo_proveedores c ON f.catalogo_id = c.id
            JOIN proveedores p ON c.proveedor_id = p.id
            WHERE f.negocio_id = %s AND c.activo = TRUE
            ORDER BY c.insumo_nombre ASC, c.precio_unitario ASC
            """,
            (negocio_id,),
        )
        favoritos = cursor.fetchall()

        for fav in favoritos:
            precio_fav = float(fav["precio_unitario"])
            fav["precio_unitario"] = precio_fav
            fav["stock_disponible"] = float(fav["stock_disponible"] or 0)
            fav["envio_domicilio"] = bool(fav["envio_domicilio"])
            fav["calificacion_promedio"] = float(fav["calificacion_promedio"] or 0)
            fav["total_resenas"] = int(fav["total_resenas"] or 0)
            fav["ciudad"] = fav["direccion"]

            cursor.execute(
                """
                SELECT COUNT(*) + 1 AS posicion,
                       COALESCE(MIN(precio_unitario), %s) AS mejor_precio
                FROM catalogo_proveedores
                WHERE activo = TRUE AND insumo_raiz = %s AND precio_unitario < %s
                """,
                (precio_fav, fav["insumo_raiz"], precio_fav),
            )
            rank_info = cursor.fetchone()
            pos = int(rank_info["posicion"])
            fav["ranking_precio"] = pos
            fav["tiene_trofeo"] = pos == 1
            fav["mejor_precio_mercado"] = float(rank_info["mejor_precio"])

        return favoritos
    finally:
        cursor.close()
        conn.close()


@app.get("/proveedores/opciones-insumo/{negocio_id}")
def opciones_proveedor_para_insumo(negocio_id: int, nombre: str = Query(default="")):
    conn = get_db_connection()
    if not conn:
        raise HTTPException(status_code=500, detail="Sin conexión a la base de datos")
    cursor = conn.cursor(dictionary=True)
    try:
        termino = limpiar_texto(nombre)
        raiz = obtener_raiz_insumo(termino, cursor)

        if termino:
            cursor.execute(
                """
                SELECT c.id AS catalogo_id, p.id AS proveedor_id,
                       UPPER(p.nombre) AS proveedor_nombre, c.insumo_nombre,
                       c.precio_unitario, c.unidad_medida,
                       CASE WHEN f.id IS NOT NULL THEN 1 ELSE 0 END AS es_favorito
                FROM catalogo_proveedores c
                JOIN proveedores p ON c.proveedor_id = p.id
                LEFT JOIN proveedores_favoritos f ON f.catalogo_id = c.id AND f.negocio_id = %s
                WHERE c.activo = TRUE
                  AND (c.insumo_raiz = %s OR c.insumo_nombre LIKE %s)
                ORDER BY c.precio_unitario ASC
                """,
                (negocio_id, raiz, f"%{termino}%"),
            )
        else:
            cursor.execute(
                """
                SELECT c.id AS catalogo_id, p.id AS proveedor_id,
                       UPPER(p.nombre) AS proveedor_nombre, c.insumo_nombre,
                       c.precio_unitario, c.unidad_medida,
                       CASE WHEN f.id IS NOT NULL THEN 1 ELSE 0 END AS es_favorito
                FROM catalogo_proveedores c
                JOIN proveedores p ON c.proveedor_id = p.id
                LEFT JOIN proveedores_favoritos f ON f.catalogo_id = c.id AND f.negocio_id = %s
                WHERE c.activo = TRUE
                ORDER BY c.insumo_nombre ASC, c.precio_unitario ASC
                """,
                (negocio_id,),
            )

        opciones = cursor.fetchall()
        for idx, op in enumerate(opciones):
            op["precio_unitario"] = float(op["precio_unitario"])
            op["es_favorito"] = bool(op["es_favorito"])
            op["es_mejor_precio"] = idx == 0 and len(opciones) > 0
        return opciones
    finally:
        cursor.close()
        conn.close()


# --- CHAT EN TIEMPO REAL, BORRADO DE HISTORIAL Y NOTIFICACIONES UNIFICADAS ---


@app.post("/proveedores/chat/enviar")
def enviar_mensaje_proveedor(datos: EnviarMensajeProveedorRequest):
    texto = datos.mensaje.strip()
    if not texto:
        raise HTTPException(status_code=400, detail="Escribe un mensaje antes de enviar")

    conn = get_db_connection()
    if not conn:
        raise HTTPException(status_code=500, detail="Sin conexión a la base de datos")
    cursor = conn.cursor(dictionary=True)
    try:
        cursor.execute(
            """
            SELECT p.id AS prov_id, p.negocio_id AS prov_neg_id, UPPER(p.nombre) AS prov_nombre,
                   n.nombre AS cliente_nombre,
                   u.nombre AS remitente_nombre
            FROM proveedores p
            LEFT JOIN negocios n ON n.id = %s
            LEFT JOIN usuarios u ON u.id = %s
            WHERE p.id = %s
            """,
            (datos.cliente_negocio_id, datos.remitente_usuario_id, datos.proveedor_id),
        )
        info = cursor.fetchone()
        if not info:
            raise HTTPException(status_code=404, detail="Proveedor no encontrado")

        cliente_nombre = info["cliente_nombre"] or f"Cliente #{datos.cliente_negocio_id}"
        remitente_nombre = info["remitente_nombre"] or "Usuario"
        prov_negocio_id = int(info["prov_neg_id"] or 1)

        if (
            datos.remitente_negocio_id == prov_negocio_id
            and prov_negocio_id != datos.cliente_negocio_id
        ):
            destinatario_negocio_id = datos.cliente_negocio_id
        else:
            destinatario_negocio_id = prov_negocio_id

        cursor.execute(
            """
            INSERT INTO mensajes_proveedores
            (proveedor_id, proveedor_nombre, cliente_negocio_id, cliente_nombre,
             remitente_usuario_id, remitente_negocio_id, remitente_nombre,
             destinatario_negocio_id, mensaje, leido)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, FALSE)
            """,
            (
                datos.proveedor_id,
                info["prov_nombre"],
                datos.cliente_negocio_id,
                cliente_nombre,
                datos.remitente_usuario_id,
                datos.remitente_negocio_id,
                remitente_nombre,
                destinatario_negocio_id,
                texto,
            ),
        )
        nuevo_id = cursor.lastrowid
        conn.commit()

        hora_actual = datetime.now().strftime("%d/%m %H:%M")
        return {
            "id": nuevo_id,
            "proveedor_id": datos.proveedor_id,
            "proveedor_nombre": info["prov_nombre"],
            "cliente_negocio_id": datos.cliente_negocio_id,
            "cliente_nombre": cliente_nombre,
            "remitente_usuario_id": datos.remitente_usuario_id,
            "remitente_negocio_id": datos.remitente_negocio_id,
            "remitente_nombre": remitente_nombre,
            "mensaje": texto,
            "leido": False,
            "hora": hora_actual,
        }
    except HTTPException:
        conn.rollback()
        raise
    except Exception as e:
        conn.rollback()
        raise HTTPException(status_code=400, detail=str(e))
    finally:
        cursor.close()
        conn.close()


@app.get("/proveedores/chat/{proveedor_id}/{cliente_negocio_id}")
def obtener_historial_chat_proveedor(
    proveedor_id: int,
    cliente_negocio_id: int,
    lector_negocio_id: int = Query(default=0),
    after_id: int = Query(default=0),
):
    conn = get_db_connection()
    if not conn:
        raise HTTPException(status_code=500, detail="Sin conexión a la base de datos")
    cursor = conn.cursor(dictionary=True)
    try:
        if after_id > 0:
            cursor.execute(
                """
                SELECT id, proveedor_id, proveedor_nombre, cliente_negocio_id, cliente_nombre,
                       remitente_usuario_id, remitente_negocio_id, remitente_nombre,
                       destinatario_negocio_id, mensaje, leido,
                       DATE_FORMAT(fecha_hora, '%d/%m %H:%i') AS hora
                FROM mensajes_proveedores
                WHERE proveedor_id = %s AND cliente_negocio_id = %s AND id > %s
                ORDER BY id ASC
                LIMIT 100
                """,
                (proveedor_id, cliente_negocio_id, after_id),
            )
        else:
            cursor.execute(
                """
                SELECT id, proveedor_id, proveedor_nombre, cliente_negocio_id, cliente_nombre,
                       remitente_usuario_id, remitente_negocio_id, remitente_nombre,
                       destinatario_negocio_id, mensaje, leido,
                       DATE_FORMAT(fecha_hora, '%d/%m %H:%i') AS hora
                FROM mensajes_proveedores
                WHERE proveedor_id = %s AND cliente_negocio_id = %s
                ORDER BY id ASC
                LIMIT 200
                """,
                (proveedor_id, cliente_negocio_id),
            )

        mensajes = cursor.fetchall()

        hay_no_leidos = lector_negocio_id > 0 and any(
            not bool(m["leido"])
            and int(m.get("destinatario_negocio_id") or 0) == lector_negocio_id
            for m in mensajes
        )
        if hay_no_leidos:
            cursor.execute(
                """
                UPDATE mensajes_proveedores
                SET leido = TRUE
                WHERE proveedor_id = %s
                  AND cliente_negocio_id = %s
                  AND destinatario_negocio_id = %s
                  AND leido = FALSE
                """,
                (proveedor_id, cliente_negocio_id, lector_negocio_id),
            )
            conn.commit()

        for m in mensajes:
            m["leido"] = True if hay_no_leidos else bool(m["leido"])
        return mensajes
    finally:
        cursor.close()
        conn.close()


@app.delete("/proveedores/chat/{proveedor_id}/{cliente_negocio_id}")
def eliminar_historial_chat_proveedor(proveedor_id: int, cliente_negocio_id: int):
    conn = get_db_connection()
    if not conn:
        raise HTTPException(status_code=500, detail="Sin conexión a la base de datos")
    cursor = conn.cursor()
    try:
        cursor.execute(
            """
            DELETE FROM mensajes_proveedores
            WHERE proveedor_id = %s AND cliente_negocio_id = %s
            """,
            (proveedor_id, cliente_negocio_id),
        )
        conn.commit()
        return {"mensaje": "Historial del chat eliminado correctamente"}
    finally:
        cursor.close()
        conn.close()


def _consultar_conversaciones_rapido(cursor, negocio_id: int) -> list:
    cursor.execute(
        """
        SELECT t.proveedor_id,
               ult.proveedor_nombre,
               t.cliente_negocio_id,
               ult.cliente_nombre,
               t.ultimo_id,
               t.no_leidos,
               ult.mensaje AS ultimo_mensaje,
               DATE_FORMAT(ult.fecha_hora, '%d/%m %H:%i') AS ultima_hora
        FROM (
            SELECT m.proveedor_id,
                   m.cliente_negocio_id,
                   MAX(m.id) AS ultimo_id,
                   SUM(CASE WHEN m.destinatario_negocio_id = %s AND m.leido = FALSE THEN 1 ELSE 0 END) AS no_leidos
            FROM mensajes_proveedores m
            LEFT JOIN proveedores p ON m.proveedor_id = p.id
            WHERE m.cliente_negocio_id = %s OR p.negocio_id = %s
            GROUP BY m.proveedor_id, m.cliente_negocio_id
        ) t
        JOIN mensajes_proveedores ult ON ult.id = t.ultimo_id
        ORDER BY t.ultimo_id DESC
        """,
        (negocio_id, negocio_id, negocio_id),
    )
    hilos = cursor.fetchall()
    for h in hilos:
        h["no_leidos"] = int(h["no_leidos"] or 0)
        h["es_soy_proveedor"] = int(h["cliente_negocio_id"]) != int(negocio_id)
    return hilos


@app.get("/proveedores/bandeja/{negocio_id}")
def obtener_bandeja_completa(negocio_id: int):
    conn = get_db_connection()
    if not conn:
        raise HTTPException(status_code=500, detail="Sin conexión a la base de datos")
    cursor = conn.cursor(dictionary=True)
    try:
        hilos = _consultar_conversaciones_rapido(cursor, negocio_id)
        total_no_leidos = sum(h["no_leidos"] for h in hilos)
        return {
            "total_no_leidos": total_no_leidos,
            "conversaciones": hilos,
        }
    finally:
        cursor.close()
        conn.close()


@app.get("/proveedores/conversaciones/{negocio_id}")
def listar_conversaciones_proveedor(negocio_id: int):
    conn = get_db_connection()
    if not conn:
        raise HTTPException(status_code=500, detail="Sin conexión a la base de datos")
    cursor = conn.cursor(dictionary=True)
    try:
        return _consultar_conversaciones_rapido(cursor, negocio_id)
    finally:
        cursor.close()
        conn.close()


@app.get("/proveedores/notificaciones/{negocio_id}")
def obtener_notificaciones_mensajes(negocio_id: int):
    conn = get_db_connection()
    if not conn:
        raise HTTPException(status_code=500, detail="Sin conexión a la base de datos")
    cursor = conn.cursor(dictionary=True)
    try:
        cursor.execute(
            """
            SELECT id, proveedor_id, proveedor_nombre, cliente_negocio_id, cliente_nombre,
                   remitente_nombre, mensaje, DATE_FORMAT(fecha_hora, '%H:%i') AS hora
            FROM mensajes_proveedores
            WHERE destinatario_negocio_id = %s AND leido = FALSE
            ORDER BY id DESC
            LIMIT 10
            """,
            (negocio_id,),
        )
        pendientes = cursor.fetchall()

        cursor.execute(
            """
            SELECT COUNT(*) AS total
            FROM pedidos_proveedores
            WHERE proveedor_negocio_id = %s AND estado = 'pendiente'
            """,
            (negocio_id,),
        )
        pedidos_pend = int((cursor.fetchone() or {}).get("total") or 0)

        cursor.execute(
            """
            SELECT id, titulo, mensaje, tipo, DATE_FORMAT(fecha_hora, '%d/%m %H:%i') AS hora
            FROM notificaciones_sistema
            WHERE destinatario_negocio_id = %s AND leido = FALSE
            ORDER BY id DESC
            LIMIT 10
            """,
            (negocio_id,),
        )
        avisos_admin = cursor.fetchall()

        return {
            "total_no_leidos": len(pendientes) + pedidos_pend + len(avisos_admin),
            "mensajes_no_leidos": len(pendientes),
            "pedidos_pendientes": pedidos_pend,
            "mensajes": pendientes,
            "avisos_admin": avisos_admin,
        }
    finally:
        cursor.close()
        conn.close()


@app.post("/notificaciones/leer/{negocio_id}")
def marcar_notificaciones_admin_leidas(negocio_id: int):
    conn = get_db_connection()
    if not conn:
        raise HTTPException(status_code=500, detail="Sin conexión a la base de datos")
    cursor = conn.cursor()
    try:
        cursor.execute(
            "UPDATE notificaciones_sistema SET leido = TRUE WHERE destinatario_negocio_id = %s",
            (negocio_id,),
        )
        conn.commit()
        return {"mensaje": "Notificaciones marcadas como leídas"}
    finally:
        cursor.close()
        conn.close()


@app.get("/proveedores/{negocio_id}")
def listar_proveedores(negocio_id: int):
    conn = get_db_connection()
    if not conn:
        raise HTTPException(status_code=500, detail="Sin conexión a la base de datos")
    cursor = conn.cursor(dictionary=True)
    try:
        cursor.execute(
            """
            SELECT id, nombre, telefono, categoria,
                   COALESCE(NULLIF(direccion, ''), ciudad, '') AS ciudad,
                   COALESCE(envio_domicilio, FALSE) AS envio_domicilio,
                   COALESCE(calificacion_promedio, 0) AS calificacion_promedio,
                   COALESCE(total_resenas, 0) AS total_resenas,
                   colonia, calle, numero_casa, codigo_postal, horario_venta
            FROM proveedores
            ORDER BY nombre ASC
            """
        )
        return cursor.fetchall()
    finally:
        cursor.close()
        conn.close()


@app.post("/proveedores")
def crear_proveedor(prov: NuevoProveedor):
    conn = get_db_connection()
    if not conn:
        raise HTTPException(status_code=500, detail="Sin conexión a la base de datos")
    cursor = conn.cursor(dictionary=True)
    try:
        verificar_suscripcion_operativa(cursor, prov.negocio_id)
        cursor.execute(
            """
            INSERT INTO proveedores (negocio_id, nombre, telefono, categoria, ciudad, direccion)
            VALUES (%s, %s, %s, %s, %s, %s)
            """,
            (
                prov.negocio_id,
                prov.nombre.strip().upper(),
                prov.telefono,
                prov.categoria,
                prov.ciudad,
                prov.ciudad,
            ),
        )
        conn.commit()
        return {"id": cursor.lastrowid, "mensaje": "Proveedor registrado correctamente"}
    except HTTPException:
        conn.rollback()
        raise
    except Exception as e:
        conn.rollback()
        raise HTTPException(status_code=400, detail=str(e))
    finally:
        cursor.close()
        conn.close()


if __name__ == "__main__":
    import uvicorn

    puerto = int(os.getenv("PORT", "8000"))
    uvicorn.run(app, host="0.0.0.0", port=puerto)
