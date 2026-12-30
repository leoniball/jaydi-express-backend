# Jaydi Express Backend — T&C v1.1 + Envíos AWS S3 + Negociación Libre + Auditoría Admin
import os
import re
import csv
import io
import math
import hmac
import hashlib
import json
import ssl
import shutil
import urllib.request
import urllib.error
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
import traceback
import smtplib
import random
import uuid
import mimetypes
import boto3
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from flask import Flask, jsonify, request, render_template, send_from_directory, session, redirect, Response
from flask_sqlalchemy import SQLAlchemy
from flask_cors import CORS
from werkzeug.security import generate_password_hash, check_password_hash
from datetime import datetime, timedelta
from sqlalchemy import text, or_, func, UniqueConstraint
from sqlalchemy.exc import IntegrityError
from werkzeug.utils import secure_filename
from flask_socketio import SocketIO, emit, join_room, leave_room
from dotenv import load_dotenv

try:
    import firebase_admin
    from firebase_admin import credentials as fb_credentials
    from firebase_admin import messaging as fb_messaging
except ImportError:
    firebase_admin = None
    fb_credentials = None
    fb_messaging = None

load_dotenv()

app = Flask(__name__)
CORS(app)
socketio = SocketIO(app, cors_allowed_origins="*")

# --- INICIALIZACIÓN DE FIREBASE ADMIN SDK (FCM PUSH NATIVO ANDROID & IOS) ---
FCM_ACTIVO = False


def inicializar_firebase_admin():
    global FCM_ACTIVO
    if firebase_admin is None:
        print("⚠️ firebase-admin no está instalado. Revisa requirements.txt.", flush=True)
        return
    if firebase_admin._apps:
        FCM_ACTIVO = True
        return
    raw_cred = (os.environ.get('FIREBASE_CREDENTIALS_JSON') or '').strip()
    if not raw_cred:
        print("⚠️ FIREBASE_CREDENTIALS_JSON no está configurada en Render. Push FCM desactivado.", flush=True)
        return
    try:
        cred_dict = json.loads(raw_cred, strict=False)
        if isinstance(cred_dict, dict) and isinstance(cred_dict.get('private_key'), str):
            cred_dict['private_key'] = cred_dict['private_key'].replace('\\n', '\n')
        cred = fb_credentials.Certificate(cred_dict)
        firebase_admin.initialize_app(cred)
        FCM_ACTIVO = True
        print("✅ Firebase Admin SDK (FCM) inicializado correctamente.", flush=True)
    except Exception as e:
        print(f"⚠️ Error inicializando Firebase Admin SDK: {e}", flush=True)


inicializar_firebase_admin()

# --- REGLAS FINANCIERAS Y OPERATIVAS GLOBALES ---
COMISION_PLATAFORMA_PCT = float(os.environ.get('JAYDI_COMISION_PCT', '15.0'))
MONTO_MINIMO_RETIRO_USD = float(os.environ.get('JAYDI_MIN_RETIRO_USD', '1.0'))
TOPE_DEUDA_EFECTIVO_USD = float(os.environ.get('JAYDI_TOPE_DEUDA_EFECTIVO_USD', '10.0'))
MINUTOS_EXPIRACION_PAGO_BNC = int(os.environ.get('JAYDI_PAGO_EXPIRACION_MIN', '10'))
MINUTOS_EXPIRACION_PENDIENTE = int(os.environ.get('JAYDI_PENDIENTE_EXPIRACION_MIN', '45'))
MINUTOS_EXPIRACION_AGENDADO = int(os.environ.get('JAYDI_AGENDADO_EXPIRACION_MIN', '60'))
HORAS_EXPIRACION_AGENDADO = max(1, int(round(MINUTOS_EXPIRACION_AGENDADO / 60.0)))
BNC_TOLERANCIA_VES = float(os.environ.get('BNC_TOLERANCIA_VES', '0.50'))
BNC_API_C2P_ENABLED = os.environ.get('BNC_API_C2P_ENABLED', 'false').strip().lower() == 'true'
BNC_API_POS_ENABLED = os.environ.get('BNC_API_POS_ENABLED', 'false').strip().lower() == 'true'
ALLOW_DEV_SNP_CONCILIATION = os.environ.get('ALLOW_DEV_SNP_CONCILIATION', 'false').strip().lower() == 'true'
TARIFA_MOTO_KM_USD = 0.65
TARIFA_CARRO_KM_USD = 1.20
TARIFA_MINIMA_MOTO_USD = 2.00
KM_TARIFA_MINIMA_MOTO = 3.0
TARIFA_MINIMA_CARRO_USD = 3.50
KM_TARIFA_MINIMA_CARRO = 3.0
KM_MINIMO_MOTO = 0.0
KM_MINIMO_CARRO = 0.0
MAX_PASAJEROS_CARRO = 4
RECARGO_EQUIPAJE_SOLO_USD = 1.50
RECARGO_EQUIPAJE_GRUPO_USD = 3.00
HORARIO_NOCTURNO_INICIO_HORA = int(os.environ.get('JAYDI_NOCTURNO_INICIO_H', '18'))
HORARIO_NOCTURNO_FIN_HORA = int(os.environ.get('JAYDI_NOCTURNO_FIN_H', '6'))
JAYDI_REQUIRE_CLIENT_KYC = os.environ.get('JAYDI_REQUIRE_CLIENT_KYC', 'false').strip().lower() == 'true'
AVISO_PRIVACIDAD_KYC_CLIENTE = "Estos datos son recopilados únicamente en Jaydi para la protección del usuario y del conductor, no serán compartidos."
EMPRESA_RAZON_SOCIAL = "THE JAYDI'S C.A."
EMPRESA_RIF = os.environ.get('BNC_RIF_COMERCIO', 'J-50836065-6')
EMPRESA_TELEFONO_BNC = os.environ.get('BNC_TELEFONO_COMERCIO', '0422-3344991')
EMPRESA_TELEFONO_SOPORTE = os.environ.get('JAYDI_TELEFONO_SOPORTE', '0412-5776056')
EMPRESA_CORREO_SOPORTE = os.environ.get('JAYDI_CORREO_SOPORTE', 'thejaydis2026@gmail.com')
EMPRESA_DOMICILIO = "Los Teques, Estado Miranda, República Bolivariana de Venezuela"
TERMINOS_VERSION_ACTUAL = "1.1"
JAYDI_STRICT_COMPLIANCE = os.environ.get('JAYDI_STRICT_COMPLIANCE', 'false').strip().lower() == 'true'

_BCV_CACHE = {
    "tasa": 0.0,
    "actualizado_en": None,
    "fuente": "sin_consultar"
}

# --- CONFIGURACIÓN DE BASE DE DATOS (NEON / FALLBACK LOCAL) ---
DATABASE_URL = os.environ.get('DATABASE_URL', '').strip()

if not DATABASE_URL:
    DATABASE_URL = 'sqlite:///jaydi_local.db'
elif DATABASE_URL.startswith("postgres://"):
    DATABASE_URL = DATABASE_URL.replace("postgres://", "postgresql://", 1)

app.config['SQLALCHEMY_DATABASE_URI'] = DATABASE_URL
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False

if DATABASE_URL.startswith("postgresql://"):
    app.config['SQLALCHEMY_ENGINE_OPTIONS'] = {
        "pool_pre_ping": True,
        "pool_recycle": 300,
    }

# --- CONFIGURACIÓN DE SESIÓN SEGURA Y ACCESO ADMIN SUPREMO ---
app.secret_key = (
    os.environ.get('ADMIN_SECRET_KEY')
    or os.environ.get('SECRET_KEY')
    or hashlib.sha256(f"jaydi_admin_rbac_v1::{DATABASE_URL}::{EMPRESA_RIF}".encode('utf-8')).hexdigest()
)
app.config['SESSION_COOKIE_HTTPONLY'] = True
app.config['SESSION_COOKIE_SAMESITE'] = 'Lax'
app.config['SESSION_COOKIE_SECURE'] = (
    os.environ.get('RENDER', '').strip().lower() == 'true'
    or os.environ.get('FORCE_SECURE_COOKIES', 'false').strip().lower() == 'true'
)
app.config['PERMANENT_SESSION_LIFETIME'] = timedelta(hours=12)

_RAW_SUPREMO_ENV = (os.environ.get('ADMIN_SUPREMO_EMAIL') or 'lodavidver@gmail.com').strip().lower()
# Corrección automática del correo maestro real del dueño (lodavidver@gmail.com)
ADMIN_SUPREMO_EMAIL = 'lodavidver@gmail.com' if _RAW_SUPREMO_ENV == 'lodavidvera@gmail.com' else _RAW_SUPREMO_ENV
ADMIN_SUPREMO_PASSWORD = (os.environ.get('ADMIN_SUPREMO_PASSWORD') or '30328203').strip()

ADMIN_PERMISOS_CATALOGO = [
    {"key": "carreras", "label": "📡 Carreras en Vivo", "desc": "Ver carreras activas/históricas y forzar cancelación"},
    {"key": "conductores", "label": "🏍️ Conductores (KYC)", "desc": "Revisar documentos S3, aprobar/revocar vehículos y suspender"},
    {"key": "apelaciones", "label": "⚖️ Apelaciones y Reembolsos", "desc": "Resolver disputas, descontar chofer y marcar reembolsos pagados"},
    {"key": "bnc", "label": "💳 Conciliación BNC", "desc": "Ver pagos SNP, conciliar manualmente, verificar IP y pagos Express"},
    {"key": "retiros", "label": "🏦 Retiros de Conductores", "desc": "Aprobar o rechazar solicitudes de retiro Pago Móvil"},
    {"key": "envios", "label": "📦 Envíos (Fotos S3)", "desc": "Auditar objetos declarados y fotos de paquetes"},
    {"key": "usuarios", "label": "👥 Usuarios y Bloqueos", "desc": "Ver clientes/choferes, bloqueos mutuos y suspender/reactivar"},
    {"key": "legal", "label": "📜 Auditoría Legal (T&C)", "desc": "Consultar registro de aceptación de Términos y Condiciones"},
    {"key": "mapa_productos", "label": "🗺️ Mapa & Express", "desc": "Aprobar sectores del mapa, limpiar caché y subir productos"},
    {"key": "mantenimiento", "label": "🧹 Mantenimiento BD", "desc": "Sincronizar BD y limpiar carreras viejas de prueba"},
]
ADMIN_PERMISOS_KEYS = [p["key"] for p in ADMIN_PERMISOS_CATALOGO]
_ADMIN_LOGIN_INTENTOS = {}

db = SQLAlchemy(app)

# --- CONFIGURACIÓN DE SUBIDA DE ARCHIVOS ---
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
UPLOAD_FOLDER = os.path.join(BASE_DIR, 'uploads', 'documentos')
app.config['MAX_CONTENT_LENGTH'] = 150 * 1024 * 1024  # 150MB

if not os.path.exists(UPLOAD_FOLDER):
    os.makedirs(UPLOAD_FOLDER)

UPLOAD_FOLDER_PRODUCTOS = os.path.join(BASE_DIR, 'uploads', 'productos')
if not os.path.exists(UPLOAD_FOLDER_PRODUCTOS):
    os.makedirs(UPLOAD_FOLDER_PRODUCTOS)

# --- CONFIGURACIÓN AWS S3 ---
BUCKET_NAME = 'jaydi-drivers-kyc'
s3_client = boto3.client(
    's3',
    aws_access_key_id=os.environ.get('AWS_ACCESS_KEY_ID'),
    aws_secret_access_key=os.environ.get('AWS_SECRET_ACCESS_KEY'),
    region_name='us-east-2'
)


def _get_by_id(model, pk):
    """Reemplazo compatible con SQLAlchemy 2.0 para evitar LegacyAPIWarning."""
    if pk is None or str(pk).strip() == '':
        return None
    try:
        return db.session.get(model, int(pk))
    except (ValueError, TypeError):
        return None


def _normalizar_tipo_vehiculo(raw, default='moto'):
    texto = str(raw or '').strip().lower()
    if 'carro' in texto or 'auto' in texto or 'sedan' in texto:
        return 'carro'
    if 'moto' in texto:
        return 'moto'
    return default


def _formatear_nombre_con_genero(nombre, sexo):
    limpio = str(nombre or 'Usuario').strip() or 'Usuario'
    lower_n = limpio.lower()
    if lower_n.startswith(('señor ', 'señora ', 'sr. ', 'sra. ')):
        return limpio
    g = str(sexo or '').strip().lower()
    if g in ('mujer', 'femenino', 'femenina', 'f', 'señora'):
        return f"Señora {limpio}"
    if g in ('hombre', 'masculino', 'm', 'señor'):
        return f"Señor {limpio}"
    return limpio


def _calcular_distancia_vial_aprox_km(lat1, lng1, lat2, lng2):
    try:
        if None in (lat1, lng1, lat2, lng2):
            return None
        la1, lo1, la2, lo2 = float(lat1), float(lng1), float(lat2), float(lng2)
        r = 6371.0
        dlat = math.radians(la2 - la1)
        dlon = math.radians(lo2 - lo1)
        a = (
            math.sin(dlat / 2.0) ** 2
            + math.cos(math.radians(la1)) * math.cos(math.radians(la2)) * (math.sin(dlon / 2.0) ** 2)
        )
        c = 2.0 * math.atan2(math.sqrt(a), math.sqrt(1.0 - a))
        return round(max(0.2, r * c * 1.40), 2)
    except (ValueError, TypeError):
        return None



def _calcular_tarifa_tabulador_usd(tipo_vehiculo, distancia_km):
    """
    Tarifas oficiales Jaydi:
      - Moto (Viajes y Envíos Priority): mínimo $2.00 de 0 a 3 km; > 3 km -> $0.65/km
      - Carro: mínimo $3.50 de 0 a 3 km; > 3 km -> $1.20/km
    """
    km = max(0.1, float(distancia_km or 1.0))
    if _normalizar_tipo_vehiculo(tipo_vehiculo) == 'carro':
        if km <= KM_TARIFA_MINIMA_CARRO:
            return round(TARIFA_MINIMA_CARRO_USD, 2)
        return round(max(TARIFA_MINIMA_CARRO_USD, km * TARIFA_CARRO_KM_USD), 2)
    if km <= KM_TARIFA_MINIMA_MOTO:
        return round(TARIFA_MINIMA_MOTO_USD, 2)
    return round(max(TARIFA_MINIMA_MOTO_USD, km * TARIFA_MOTO_KM_USD), 2)


def _calcular_recargo_equipaje_carro(tipo_vehiculo, cantidad_pasajeros=1, equipaje_pesado=False):
    """
    Regla oficial de equipaje en Carro:
      - Equipaje ligero / sin equipaje: $0.00
      - 1 pasajero + equipaje pesado: +$1.50
      - 2 a 4 pasajeros + equipaje pesado: +$3.00
    """
    if _normalizar_tipo_vehiculo(tipo_vehiculo) != 'carro' or not equipaje_pesado:
        return 0.0
    try:
        pax = max(1, int(cantidad_pasajeros or 1))
    except (ValueError, TypeError):
        pax = 1
    return RECARGO_EQUIPAJE_SOLO_USD if pax <= 1 else RECARGO_EQUIPAJE_GRUPO_USD


def _estado_horario_nocturno():
    """Determina si Venezuela (UTC-4) está en horario nocturno (6:00 PM a 6:00 AM)."""
    ahora_ve = ahora_venezuela()
    h = ahora_ve.hour
    es_nocturno = (h >= HORARIO_NOCTURNO_INICIO_HORA) or (h < HORARIO_NOCTURNO_FIN_HORA)
    return {
        "es_horario_nocturno": es_nocturno,
        "hora_ve": ahora_ve.strftime("%d/%m/%Y %I:%M:%S %p"),
        "rango_texto": "6:00 PM a 6:00 AM (Hora Venezuela)",
        "mensaje_conductor": (
            "🛡️ Horario Nocturno Activo • Tu ubicación está siendo compartida y auditada en tiempo real por Jaydi GPS."
            if es_nocturno
            else "📍 Monitoreo GPS Jaydi activo durante todo tu servicio."
        ),
        "mensaje_cliente": (
            "🛡️ Horario Nocturno Jaydi GPS • Este conductor y su recorrido están siendo auditados y rastreados permanentemente en tiempo real por nuestra central."
            if es_nocturno
            else "📍 Recorrido auditado por Jaydi GPS en tiempo real."
        ),
    }


def _estado_requisitos_cliente(usuario, incluir_urls=False):
    if not usuario:
        return {
            "kyc_cliente_completo": False,
            "cedula_cliente": "",
            "direccion_casa_cliente": "",
            "lat_casa_cliente": None,
            "lng_casa_cliente": None,
            "direccion_trabajo_cliente": "",
            "lat_trabajo_cliente": None,
            "lng_trabajo_cliente": None,
            "tiene_foto_cedula": False,
            "tiene_selfie_cedula": False,
            "kyc_cliente_completado_at": "",
            "aviso_privacidad": AVISO_PRIVACIDAD_KYC_CLIENTE,
        }
    dir_casa = (getattr(usuario, 'direccion_casa_cliente', None) or '').strip()
    ced_key = (getattr(usuario, 'cedula_foto_cliente_key', None) or '').strip()
    selfie_key = (getattr(usuario, 'selfie_cedula_cliente_key', None) or '').strip()
    completo = bool(dir_casa and ced_key and selfie_key) or bool(getattr(usuario, 'kyc_cliente_completo', False))
    res = {
        "kyc_cliente_completo": completo,
        "cedula_cliente": (getattr(usuario, 'cedula_cliente', None) or '').strip(),
        "direccion_casa_cliente": dir_casa,
        "lat_casa_cliente": getattr(usuario, 'lat_casa_cliente', None),
        "lng_casa_cliente": getattr(usuario, 'lng_casa_cliente', None),
        "direccion_trabajo_cliente": (getattr(usuario, 'direccion_trabajo_cliente', None) or '').strip(),
        "lat_trabajo_cliente": getattr(usuario, 'lat_trabajo_cliente', None),
        "lng_trabajo_cliente": getattr(usuario, 'lng_trabajo_cliente', None),
        "tiene_foto_cedula": bool(ced_key),
        "tiene_selfie_cedula": bool(selfie_key),
        "kyc_cliente_completado_at": (
            utc_a_venezuela_str(usuario.kyc_cliente_completado_at)
            if getattr(usuario, 'kyc_cliente_completado_at', None) else ""
        ),
        "aviso_privacidad": AVISO_PRIVACIDAD_KYC_CLIENTE,
    }
    if incluir_urls:
        res["cedula_foto_url"] = get_presigned_url(ced_key, expiration=3600) if ced_key else ""
        res["selfie_cedula_url"] = get_presigned_url(selfie_key, expiration=3600) if selfie_key else ""
    return res


def _limites_negociacion_usd(tarifa_tabulador):
    """Piso: tarifa oficial del tabulador (protege mínimo $2 Moto / $3.50 Carro + equipaje). Sin techo artificial."""
    base = max(TARIFA_MINIMA_MOTO_USD, round(float(tarifa_tabulador or TARIFA_MINIMA_MOTO_USD), 2))
    return base, None


def _serializar_oferta_precio(o):
    cond = _get_by_id(Usuario, o.conductor_id)
    cond_perfil = Conductor.query.filter_by(user_id=o.conductor_id).first() if o.conductor_id else None
    califs = [
        int(p.calificacion_conductor)
        for p in Pedido.query.filter_by(repartidor_id=o.conductor_id, estado='entregado').all()
        if p.calificacion_conductor is not None
    ] if o.conductor_id else []
    promedio = round(sum(califs) / len(califs), 2) if califs else 5.0
    veh_estado = _estado_vehiculos_conductor(cond_perfil, cond) if cond else {"vehiculo_activo": "moto", "placa_moto": "", "placa_carro": ""}
    veh_activo = veh_estado.get("vehiculo_activo", "moto")
    placa = veh_estado.get("placa_carro") if veh_activo == "carro" else veh_estado.get("placa_moto")
    tasa_actual, _ = obtener_tasa_bcv_actual()
    monto_ves = round(float(o.monto_ofertado_usd or 0.0) * tasa_actual, 2) if tasa_actual > 0 else 0.0
    return {
        "id": o.id,
        "pedido_id": o.pedido_id,
        "cliente_id": (_get_by_id(Pedido, o.pedido_id).id_usuario if _get_by_id(Pedido, o.pedido_id) else None),
        "conductor_id": o.conductor_id,
        "conductor_nombre": cond.nombre if cond else "Conductor",
        "conductor_promedio": promedio,
        "conductor_viajes": int(cond.viajes_completados or 0) if cond else 0,
        "vehiculo": "Carro" if veh_activo == "carro" else "Moto",
        "placa": placa or (cond.placa if cond else "") or "",
        "monto_ofertado_usd": round(float(o.monto_ofertado_usd or 0.0), 2),
        "monto_ofertado_ves": monto_ves,
        "monto_tabulador_usd": round(float(o.monto_tabulador_usd or 0.0), 2),
        "tipo_propuesta": o.tipo_propuesta or "nuevo_precio",
        "distancia_conductor_km": round(float(o.distancia_conductor_km), 2) if o.distancia_conductor_km is not None else None,
        "eta_conductor_min": int(o.eta_conductor_min) if o.eta_conductor_min is not None else None,
        "estado": o.estado or "pendiente",
        "fecha_ve": utc_a_venezuela_str(o.created_at, "%I:%M %p"),
    }


def _obtener_ofertas_pendientes_pedido(pedido_id):
    try:
        ofertas = OfertaPrecio.query.filter_by(
            pedido_id=int(pedido_id),
            estado='pendiente'
        ).order_by(OfertaPrecio.created_at.desc()).limit(10).all()
        return [_serializar_oferta_precio(o) for o in ofertas]
    except Exception:
        return []


def _extraer_tipo_vehiculo_pedido(pedido):
    meta = pedido.datos_pago if isinstance(pedido.datos_pago, dict) else {}
    tv = str(meta.get('tipo_vehiculo') or '').strip().lower()
    if 'carro' in tv or 'auto' in tv:
        return 'carro'
    if 'moto' in tv:
        return 'moto'
    ts = str(meta.get('tipo_servicio') or '').lower()
    dir_txt = str(pedido.direccion_entrega or '').lower()
    if 'carro' in ts or '[carro]' in dir_txt or ' - carro' in dir_txt:
        return 'carro'
    return 'moto'


def _es_servicio_envio(tipo_servicio, direccion=''):
    ts = str(tipo_servicio or '').strip().lower()
    dir_txt = str(direccion or '').strip().lower()
    claves = ('envio', 'envío', 'paquete', 'encomienda', 'delivery')
    return any(k in ts for k in claves) or '[envío]' in dir_txt or '[envio]' in dir_txt


def _extraer_datos_envio_pedido(pedido):
    meta = pedido.datos_pago if isinstance(pedido.datos_pago, dict) else {}
    tipo_srv = str(meta.get('tipo_servicio') or 'Viajes')
    obj_desc = str(getattr(pedido, 'objeto_descripcion', None) or meta.get('objeto_descripcion') or '').strip()
    foto_key = str(getattr(pedido, 'foto_paquete_key', None) or meta.get('foto_paquete_key') or '').strip()
    es_envio = _es_servicio_envio(tipo_srv, pedido.direccion_entrega) or bool(obj_desc) or bool(foto_key)
    foto_url = get_presigned_url(foto_key, expiration=3600) if foto_key else ''
    verif = bool(getattr(pedido, 'paquete_verificado_conductor', False) or meta.get('paquete_verificado_conductor', False))
    verif_dt = getattr(pedido, 'paquete_verificado_at', None)
    verif_str = utc_a_venezuela_str(verif_dt) if verif_dt else str(meta.get('paquete_verificado_at') or '')
    return {
        "es_envio": es_envio,
        "objeto_descripcion": obj_desc,
        "foto_paquete_key": foto_key,
        "foto_paquete_url": foto_url or "",
        "paquete_verificado_conductor": verif,
        "paquete_verificado_at": verif_str,
    }


def _parsear_bool_estricto(valor):
    if isinstance(valor, bool):
        return valor
    if valor is None:
        return None
    s = str(valor).strip().lower()
    if s in ('true', '1', 'si', 'sí', 'yes', 'on'):
        return True
    if s in ('false', '0', 'no', 'off'):
        return False
    return None


def _extraer_distancia_km_pedido(pedido):
    meta = pedido.datos_pago if isinstance(pedido.datos_pago, dict) else {}
    raw_dist = meta.get('distancia_km')
    if raw_dist is not None:
        try:
            val = float(str(raw_dist).replace(',', '.').strip())
            if val > 0:
                return round(val, 2)
        except (ValueError, TypeError):
            pass
    lat_o = meta.get('latitud_origen') or pedido.latitud_actual
    lng_o = meta.get('longitud_origen') or pedido.longitud_actual
    lat_d = meta.get('latitud_destino') or pedido.latitud_destino
    lng_d = meta.get('longitud_destino') or pedido.longitud_destino
    return _calcular_distancia_vial_aprox_km(lat_o, lng_o, lat_d, lng_d)


def _segundos_restantes_pago(meta):
    if not isinstance(meta, dict):
        return 0
    exp_ts = meta.get('pago_expira_ts')
    if not exp_ts:
        return 0
    try:
        return max(0, int(float(exp_ts) - datetime.utcnow().timestamp()))
    except (ValueError, TypeError):
        return 0


_ULTIMA_EXPIRACION_TS = 0.0
_EXPIRACION_THROTTLE_SEG = 30.0


def _expirar_pagos_bnc_vencidos(forzar=False):
    """Libera automáticamente carreras en esperando_pago/pendiente/agendado vencidas (con throttle de 30s para no saturar Neon)."""
    global _ULTIMA_EXPIRACION_TS
    try:
        ahora_ts = datetime.utcnow().timestamp()
        if not forzar and (ahora_ts - _ULTIMA_EXPIRACION_TS) < _EXPIRACION_THROTTLE_SEG:
            return
        _ULTIMA_EXPIRACION_TS = ahora_ts
        pendientes = Pedido.query.filter_by(estado='esperando_pago').all()
        expirados = []
        for p in pendientes:
            meta = dict(p.datos_pago) if isinstance(p.datos_pago, dict) else {}
            exp_ts = meta.get('pago_expira_ts')
            if not exp_ts:
                continue
            try:
                if ahora_ts >= float(exp_ts):
                    rep_prev = p.repartidor_id
                    p.estado = 'cancelado'
                    p.repartidor_id = None
                    p.razon_cancelacion = f"Tiempo límite de Pago Móvil BNC ({MINUTOS_EXPIRACION_PAGO_BNC} min) vencido."
                    meta['pago_estado'] = 'expirado'
                    p.datos_pago = dict(meta)
                    expirados.append((p.id, p.id_usuario, rep_prev))
            except (ValueError, TypeError):
                continue

        if expirados:
            db.session.commit()
            for pid, cli_id, rep_id in expirados:
                socketio.emit('viaje_cancelado', {
                    'pedido_id': pid,
                    'rol': 'sistema',
                    'razon': f"Tiempo límite de Pago Móvil BNC ({MINUTOS_EXPIRACION_PAGO_BNC} min) vencido.",
                    'repartidor_id': rep_id,
                    'cliente_id': cli_id,
                    'estado': 'cancelado',
                })
                if rep_id:
                    cond_u = _get_by_id(Usuario, rep_id)
                    if cond_u:
                        _enviar_push_a_usuario(
                            cond_u,
                            titulo="⏱️ Pago BNC expirado • Radar liberado",
                            cuerpo=f"El cliente no completó el pago del viaje #{pid} a tiempo. Ya puedes aceptar otra carrera.",
                            tipo="viaje_cancelado",
                            data_extra={'pedido_id': pid},
                        )
                cli_u = _get_by_id(Usuario, cli_id)
                if cli_u:
                    _enviar_push_a_usuario(
                        cli_u,
                        titulo="⏱️ Tiempo de pago vencido",
                        cuerpo=f"Tu viaje #{pid} fue cancelado tras {MINUTOS_EXPIRACION_PAGO_BNC} minutos sin confirmación de Pago Móvil BNC.",
                        tipo="viaje_cancelado",
                        data_extra={'pedido_id': pid},
                        rol_destino="cliente",
                    )
        # Expirar solicitudes inmediatas 'pendiente' (>45 min sin conductor)
        # y carreras 'agendado' tras >1 hora sin ser aceptadas o >1 hora tras su hora programada,
        # notificando por Push FCM + Socket.IO al cliente para que pida otro viaje.
        ahora_utc = datetime.utcnow()
        limite_pendiente = ahora_utc - timedelta(minutes=MINUTOS_EXPIRACION_PENDIENTE)
        pendientes_viejos = Pedido.query.filter(
            Pedido.estado.in_(['pendiente', 'listo_para_entrega']),
            Pedido.repartidor_id.is_(None),
            Pedido.fecha_creacion < limite_pendiente
        ).all()

        cancelados_notif = []
        for pv in pendientes_viejos:
            meta_pv = dict(pv.datos_pago) if isinstance(pv.datos_pago, dict) else {}
            if str(meta_pv.get('fecha_programada') or '').strip():
                continue
            pv.estado = 'cancelado'
            pv.razon_cancelacion = f"Solicitud cancelada automáticamente ({MINUTOS_EXPIRACION_PENDIENTE} min sin conductor). Por favor solicita otro viaje."
            meta_pv['pago_estado'] = 'expirado'
            pv.datos_pago = dict(meta_pv)
            cancelados_notif.append((pv.id, pv.id_usuario, None, False, pv.razon_cancelacion))

        ahora_ve_dt = ahora_venezuela()
        limite_agendado_creacion = ahora_utc - timedelta(minutes=MINUTOS_EXPIRACION_AGENDADO)
        agendados_abiertos = Pedido.query.filter(
            Pedido.estado == 'agendado'
        ).all()
        for ag in agendados_abiertos:
            meta_ag = dict(ag.datos_pago) if isinstance(ag.datos_pago, dict) else {}
            f_str = str(meta_ag.get('fecha_programada') or '').strip()
            h_str = str(meta_ag.get('hora_programada') or '23:59:00').strip()
            dt_prog_ve = None
            if f_str:
                for fmt in ('%Y-%m-%d %H:%M:%S', '%Y-%m-%d %H:%M'):
                    try:
                        dt_prog_ve = datetime.strptime(f"{f_str} {h_str}", fmt)
                        break
                    except ValueError:
                        continue

            vencido_ag = False
            razon_ag = "Tu viaje agendado fue cancelado porque nadie lo aceptó tras 1 hora. Por favor solicita otro viaje."
            if ag.repartidor_id is None and ag.fecha_creacion and ag.fecha_creacion <= limite_agendado_creacion:
                vencido_ag = True
            elif dt_prog_ve is not None and ahora_ve_dt > (dt_prog_ve + timedelta(minutes=MINUTOS_EXPIRACION_AGENDADO)):
                vencido_ag = True
                razon_ag = "Tu viaje agendado expiró tras pasar 1 hora de la hora programada. Por favor solicita un nuevo viaje."
            elif ag.fecha_creacion and ag.fecha_creacion < (ahora_utc - timedelta(days=1)):
                vencido_ag = True

            if vencido_ag:
                rep_ag_prev = ag.repartidor_id
                ag.estado = 'cancelado'
                ag.repartidor_id = None
                ag.razon_cancelacion = razon_ag
                meta_ag['pago_estado'] = 'expirado'
                ag.datos_pago = dict(meta_ag)
                cancelados_notif.append((ag.id, ag.id_usuario, rep_ag_prev, True, razon_ag))

        if cancelados_notif:
            db.session.commit()
            for pid, cli_id, rep_id, es_ag, razon_txt in cancelados_notif:
                socketio.emit('viaje_cancelado', {
                    'pedido_id': pid,
                    'rol': 'sistema',
                    'razon': razon_txt,
                    'repartidor_id': rep_id,
                    'cliente_id': cli_id,
                    'estado': 'cancelado',
                })
                if cli_id:
                    _despachar_push_async(
                        cli_id,
                        titulo="⏱️ Viaje agendado cancelado" if es_ag else "⏱️ Solicitud cancelada sin conductor",
                        cuerpo=f"Tu viaje #{pid} fue cancelado porque ningún conductor lo aceptó a tiempo. Por favor pide otro viaje.",
                        tipo="viaje_cancelado",
                        data_extra={'pedido_id': pid},
                        rol_destino="cliente",
                    )
    except Exception as e:
        db.session.rollback()
        print(f"⚠️ Aviso expirando pagos BNC vencidos: {e}", flush=True)


def _obtener_carrera_activa_conductor(conductor_user_id):
    """Devuelve el pedido en curso ('aceptado', 'esperando_pago' o 'en camino') del conductor, o None si está libre."""
    if not conductor_user_id:
        return None
    _expirar_pagos_bnc_vencidos()
    try:
        return Pedido.query.filter(
            Pedido.repartidor_id == int(conductor_user_id),
            Pedido.estado.in_(['aceptado', 'esperando_pago', 'en camino'])
        ).order_by(Pedido.fecha_creacion.desc()).first()
    except (ValueError, TypeError):
        return None


def _estado_vehiculos_conductor(conductor, usuario=None):
    if not conductor:
        veh_u = _normalizar_tipo_vehiculo(usuario.vehiculo if usuario else 'moto', default='moto')
        verif = bool(usuario.verificado) if usuario else False
        moto_ok = verif and veh_u == 'moto'
        carro_ok = verif and veh_u == 'carro'
        aprobados = []
        if moto_ok:
            aprobados.append('moto')
        if carro_ok:
            aprobados.append('carro')
        return {
            "moto_aprobada": moto_ok,
            "carro_aprobado": carro_ok,
            "moto_pendiente": False,
            "carro_pendiente": False,
            "vehiculo_activo": veh_u,
            "vehiculos_aprobados": aprobados,
            "placa_moto": (usuario.placa or "").strip() if (usuario and veh_u == 'moto') else "",
            "placa_carro": (usuario.placa or "").strip() if (usuario and veh_u == 'carro') else "",
        }

    moto_ok = bool(conductor.moto_aprobada)
    carro_ok = bool(conductor.carro_aprobado)

    if conductor.estado == 'approved' and not moto_ok and not carro_ok:
        tipo_base = _normalizar_tipo_vehiculo(conductor.tipo_vehiculo or (usuario.vehiculo if usuario else 'moto'))
        if tipo_base == 'carro':
            carro_ok = True
        else:
            moto_ok = True

    activo = _normalizar_tipo_vehiculo(conductor.vehiculo_activo or conductor.tipo_vehiculo or 'moto')
    if activo == 'carro' and not carro_ok and moto_ok:
        activo = 'moto'
    elif activo == 'moto' and not moto_ok and carro_ok:
        activo = 'carro'

    aprobados = []
    if moto_ok:
        aprobados.append('moto')
    if carro_ok:
        aprobados.append('carro')

    return {
        "moto_aprobada": moto_ok,
        "carro_aprobado": carro_ok,
        "moto_pendiente": bool(conductor.moto_pendiente),
        "carro_pendiente": bool(conductor.carro_pendiente),
        "vehiculo_activo": activo,
        "vehiculos_aprobados": aprobados,
        "placa_moto": (conductor.placa_moto or "").strip(),
        "placa_carro": (conductor.placa_carro or "").strip(),
    }


# --- MOTOR DE ENVÍO PUSH FCM (ANDROID DATA-ONLY CON ACCIÓN + IOS APNS CON SONIDO) ---

def _enviar_push_a_usuario_detallado(usuario, titulo, cuerpo, tipo='aviso', data_extra=None, rol_destino='conductor'):
    """Envía notificación push FCM al teléfono del usuario (Android o iOS) y retorna (ok, detalle)."""
    if not FCM_ACTIVO or fb_messaging is None:
        return False, "FCM no está activo en Render (revisa FIREBASE_CREDENTIALS_JSON)"
    if not usuario:
        return False, "Usuario no encontrado"

    rol_norm = str(rol_destino or 'conductor').strip().lower()
    # Si el conductor está Fuera de línea, silencia SOLO notificaciones del rol conductor.
    # Si usa la app como cliente (o es un aviso crítico de cuenta), sí las recibe.
    if rol_norm == 'conductor' and getattr(usuario, 'en_linea', True) is False:
        return False, f"El conductor #{usuario.id} está Fuera de línea (notificaciones de conductor silenciadas)"

    token = str(getattr(usuario, 'fcm_token', '') or '').strip()
    if not token:
        return False, f"El usuario #{usuario.id} no tiene fcm_token guardado en Neon"

    plataforma = str(getattr(usuario, 'fcm_plataforma', 'android') or 'android').strip().lower()
    payload_data = {
        'tipo': str(tipo),
        'rol_destino': rol_norm,
        'titulo': str(titulo),
        'cuerpo': str(cuerpo),
    }
    if isinstance(data_extra, dict):
        for k, v in data_extra.items():
            if v is not None:
                payload_data[str(k)] = str(v)

    # Para iOS: incluir clave 'payload' con JSON compatible con flutter_local_notifications
    # para que el botón "Aceptar carrera" desde la notificación remota reciba pedido_id.
    if 'payload' not in payload_data and tipo == 'nueva_carrera' and payload_data.get('pedido_id'):
        try:
            payload_data['payload'] = json.dumps({
                'accion': 'aceptar_carrera',
                'pedido_id': int(payload_data['pedido_id']),
                'ruta': payload_data.get('ruta', str(cuerpo)),
            }, ensure_ascii=False)
        except Exception:
            pass
    elif 'payload' not in payload_data and tipo == 'nuevo_mensaje_chat' and payload_data.get('pedido_id'):
        try:
            payload_data['payload'] = json.dumps({
                'accion': 'abrir_chat',
                'pedido_id': int(payload_data['pedido_id']),
            }, ensure_ascii=False)
        except Exception:
            pass

    try:
        if plataforma == 'ios':
            categoria_ios = 'jaydi_nueva_carrera' if tipo == 'nueva_carrera' else None
            msg = fb_messaging.Message(
                token=token,
                notification=fb_messaging.Notification(
                    title=str(titulo),
                    body=str(cuerpo),
                ),
                data=payload_data,
                apns=fb_messaging.APNSConfig(
                    headers={
                        'apns-push-type': 'alert',
                        'apns-priority': '10',
                    },
                    payload=fb_messaging.APNSPayload(
                        aps=fb_messaging.Aps(
                            sound='default',
                            badge=1,
                            category=categoria_ios,
                            thread_id=f"jaydi_{tipo}",
                            mutable_content=True,
                            content_available=True,
                        )
                    ),
                ),
            )
        else:
            # Android: data-only en prioridad alta para que FcmService pinte logo de Jaydi,
            # sonido nativo en canal v2 y botón ACEPTAR CARRERA fuera de la app.
            msg = fb_messaging.Message(
                token=token,
                data=payload_data,
                android=fb_messaging.AndroidConfig(
                    priority='high',
                    ttl=timedelta(minutes=5),
                ),
            )

        msg_id = fb_messaging.send(msg)
        print(f"📲 Push FCM ({plataforma}) enviado a usuario #{usuario.id} [{tipo}] -> {msg_id}", flush=True)
        return True, str(msg_id)
    except Exception as e:
        err_str = str(e)
        err_low = err_str.lower()
        if 'unregistered' in err_low or 'not found' in err_low or 'invalid-registration-token' in err_low:
            try:
                usuario.fcm_token = None
                db.session.commit()
            except Exception:
                db.session.rollback()
        print(f"⚠️ Error enviando push FCM ({plataforma}) a usuario #{usuario.id}: {err_str}", flush=True)
        return False, err_str


def _enviar_push_a_usuario(usuario, titulo, cuerpo, tipo='aviso', data_extra=None, rol_destino='conductor'):
    """Envía notificación push FCM al teléfono del usuario (Android o iOS)."""
    ok, _ = _enviar_push_a_usuario_detallado(
        usuario,
        titulo=titulo,
        cuerpo=cuerpo,
        tipo=tipo,
        data_extra=data_extra,
        rol_destino=rol_destino,
    )
    return ok

def _despachar_push_async(user_id, titulo, cuerpo, tipo='aviso', data_extra=None, rol_destino='conductor'):
    """Envía Push FCM en segundo plano para nunca bloquear la respuesta HTTP al teléfono."""
    if not FCM_ACTIVO or not user_id:
        return
    try:
        uid = int(user_id)
    except (ValueError, TypeError):
        return
    extra_copia = dict(data_extra) if isinstance(data_extra, dict) else None

    def _tarea():
        with app.app_context():
            try:
                u = _get_by_id(Usuario, uid)
                if u:
                    _enviar_push_a_usuario(
                        u,
                        titulo=titulo,
                        cuerpo=cuerpo,
                        tipo=tipo,
                        data_extra=extra_copia,
                        rol_destino=rol_destino,
                    )
            except Exception as exc:
                print(f"⚠️ Error en push async a usuario #{uid}: {exc}", flush=True)
            finally:
                db.session.remove()

    try:
        socketio.start_background_task(_tarea)
    except Exception:
        pass


def _despachar_nueva_carrera_fcm_async(
    pedido_id, tipo_vehiculo, distancia_km, origen, destino, total_usd,
    es_agendado=False, fecha_programada='', hora_programada=''
):
    """Despacha notificaciones Push FCM de nueva carrera (inmediata o agendada) en segundo plano."""
    if not FCM_ACTIVO or not pedido_id:
        return

    def _tarea():
        with app.app_context():
            try:
                p = _get_by_id(Pedido, pedido_id)
                if p:
                    _notificar_conductores_nueva_carrera(
                        p,
                        tipo_vehiculo=tipo_vehiculo,
                        distancia_km=distancia_km,
                        origen=origen,
                        destino=destino,
                        total_usd=total_usd,
                        es_agendado=es_agendado,
                        fecha_programada=fecha_programada,
                        hora_programada=hora_programada,
                    )
            except Exception as exc:
                print(f"⚠️ Error en push async nueva carrera #{pedido_id}: {exc}", flush=True)
            finally:
                db.session.remove()

    try:
        socketio.start_background_task(_tarea)
    except Exception:
        pass




# ==============================================================================
# RADAR INTELIGENTE POR RADIO GEOGRAFICO (HAVERSINE $0 EN APIS)
# ==============================================================================
RADIO_RADAR_DEFAULT_KM = 10.0
RADIO_RADAR_MIN_KM = 3.0
RADIO_RADAR_MAX_NORMAL_KM = 10.0
RADIO_RADAR_MAX_EXTENDIDO_KM = 25.0
RADIO_AGENDADOS_MAX_KM = 120.0
FACTOR_VIAL_HAVERSINE = 1.32
VELOCIDAD_PROMEDIO_URBANA_KMH = 26.0


def _coord_valida(lat, lng):
    try:
        la = float(lat)
        lo = float(lng)
        if not math.isfinite(la) or not math.isfinite(lo):
            return False
        if abs(la) < 0.0001 and abs(lo) < 0.0001:
            return False
        return -90.0 <= la <= 90.0 and -180.0 <= lo <= 180.0
    except (ValueError, TypeError):
        return False


def _calcular_haversine_km(lat1, lng1, lat2, lng2):
    """Distancia geodésica real en kilómetros entre dos puntos (lat, lng)."""
    r_tierra = 6371.0
    phi1 = math.radians(float(lat1))
    phi2 = math.radians(float(lat2))
    dphi = math.radians(float(lat2) - float(lat1))
    dlambda = math.radians(float(lng2) - float(lng1))
    a = (
        math.sin(dphi / 2.0) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2.0) ** 2
    )
    c = 2.0 * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))
    return r_tierra * c


def _estimar_recogida_conductor(lat_cond, lng_cond, lat_orig, lng_orig):
    """
    Calcula distancia lineal (para el círculo exacto en el mapa),
    distancia vial estimada (×1.32) y tiempo estimado en minutos.
    """
    if not (_coord_valida(lat_cond, lng_cond) and _coord_valida(lat_orig, lng_orig)):
        return None
    lineal_km = _calcular_haversine_km(lat_cond, lng_cond, lat_orig, lng_orig)
    vial_km = round(lineal_km * FACTOR_VIAL_HAVERSINE, 2)
    eta_min = max(2, int(math.ceil((vial_km / VELOCIDAD_PROMEDIO_URBANA_KMH) * 60.0)))
    return {
        "distancia_lineal_km": round(lineal_km, 2),
        "distancia_vial_km": vial_km,
        "eta_min": eta_min,
    }


def _normalizar_radio_radar_km(valor, default=RADIO_RADAR_DEFAULT_KM):
    try:
        v = float(valor)
        if not math.isfinite(v):
            return default
        return round(max(RADIO_RADAR_MIN_KM, min(RADIO_RADAR_MAX_NORMAL_KM, v)), 1)
    except (ValueError, TypeError):
        return default


def _obtener_coords_origen_pedido(pedido):
    meta = pedido.datos_pago if isinstance(pedido.datos_pago, dict) else {}
    lat_o = meta.get("latitud_origen")
    lng_o = meta.get("longitud_origen")
    if _coord_valida(lat_o, lng_o):
        return float(lat_o), float(lng_o)
    if _coord_valida(pedido.latitud_actual, pedido.longitud_actual):
        return float(pedido.latitud_actual), float(pedido.longitud_actual)
    return None, None


def _extraer_info_cercania_conductor_pedido(pedido, repartidor=None):
    """Devuelve distancia y ETA del conductor asignado respecto al punto de recogida."""
    meta = pedido.datos_pago if isinstance(pedido.datos_pago, dict) else {}
    dist_guardada = meta.get("distancia_conductor_km")
    eta_guardada = meta.get("eta_conductor_min")
    zona_ext = bool(meta.get("aceptado_zona_extendida", False))

    lat_o, lng_o = _obtener_coords_origen_pedido(pedido)
    lat_c = None
    lng_c = None
    if repartidor is not None and _coord_valida(repartidor.latitud, repartidor.longitud):
        lat_c, lng_c = float(repartidor.latitud), float(repartidor.longitud)
    elif _coord_valida(pedido.latitud_actual, pedido.longitud_actual):
        lat_c, lng_c = float(pedido.latitud_actual), float(pedido.longitud_actual)

    if lat_c is not None and lat_o is not None:
        est = _estimar_recogida_conductor(lat_c, lng_c, lat_o, lng_o)
        if est:
            return {
                "distancia_conductor_km": est["distancia_vial_km"],
                "distancia_conductor_lineal_km": est["distancia_lineal_km"],
                "eta_conductor_min": est["eta_min"],
                "aceptado_zona_extendida": zona_ext or (est["distancia_lineal_km"] > RADIO_RADAR_MAX_NORMAL_KM),
            }

    return {
        "distancia_conductor_km": float(dist_guardada) if dist_guardada is not None else None,
        "distancia_conductor_lineal_km": float(dist_guardada) if dist_guardada is not None else None,
        "eta_conductor_min": int(eta_guardada) if eta_guardada is not None else None,
        "aceptado_zona_extendida": zona_ext,
    }


def _notificar_conductores_nueva_carrera(
    pedido, tipo_vehiculo, distancia_km, origen, destino, total_usd,
    es_agendado=False, fecha_programada='', hora_programada=''
):
    """Notifica por FCM a conductores verificados con vehículo compatible (inmediatas y agendadas)."""
    if not FCM_ACTIVO:
        return
    try:
        conductores_usuarios = Usuario.query.filter(
            Usuario.verificado.is_(True),
            Usuario.fcm_token.isnot(None),
            Usuario.fcm_token != ''
        ).all()

        meta_p = pedido.datos_pago if isinstance(pedido.datos_pago, dict) else {}
        es_efectivo_viaje = es_metodo_efectivo(meta_p.get('metodo') or meta_p.get('metodo_pago'))
        etiqueta = 'CARRO' if tipo_vehiculo == 'carro' else 'MOTO'
        metodo_tag = 'EFECTIVO' if es_efectivo_viaje else 'PAGO MÓVIL BNC'
        pax = int(meta_p.get('cantidad_pasajeros') or 1)
        eq_pesado = bool(meta_p.get('equipaje_pesado', False))
        extra_carro = ""
        if tipo_vehiculo == 'carro':
            extra_carro = f" | {pax} pasaj." + (" + Equip. pesado" if eq_pesado else "")

        envio_info = _extraer_datos_envio_pedido(pedido)
        if es_agendado:
            fh = f"{fecha_programada} {hora_programada}".strip()
            titulo = f"📅 ¡Viaje Agendado {etiqueta} • ${float(total_usd):.2f}!"
            cuerpo = f"Hora: {fh}{extra_carro} | Ruta: {origen} -> {destino}"
        elif envio_info["es_envio"]:
            titulo = f"📦 ¡Nuevo Envío {etiqueta} • ${float(total_usd):.2f} ({metodo_tag})!"
            desc_corta = (envio_info["objeto_descripcion"] or "Paquete con foto")[:60]
            cuerpo = f"Objeto: {desc_corta} | Ruta: {origen} -> {destino}"
        else:
            titulo = f"¡Nueva carrera {etiqueta} • ${float(total_usd):.2f} ({metodo_tag})!"
            cuerpo = f"Ruta: {origen} -> {destino}{extra_carro}"

        lat_orig_ped, lng_orig_ped = _obtener_coords_origen_pedido(pedido)
        enviados = 0
        omitidos_radio = 0
        for u in conductores_usuarios:
            if u.id == pedido.id_usuario:
                continue
            if getattr(u, 'cuenta_suspendida', False):
                continue
            if getattr(u, 'en_linea', True) is False:
                continue
            if _usuarios_bloqueados_mutuamente(pedido.id_usuario, u.id):
                continue
            if _obtener_carrera_activa_conductor(u.id) is not None:
                continue
            if es_efectivo_viaje and _calcular_saldo_contable_conductor(u.id) <= -TOPE_DEUDA_EFECTIVO_USD:
                continue

            cond = Conductor.query.filter_by(user_id=u.id).first()
            veh_estado = _estado_vehiculos_conductor(cond, u)

            if tipo_vehiculo == 'carro':
                if not (veh_estado["carro_aprobado"] and veh_estado["vehiculo_activo"] == 'carro'):
                    continue
            else:
                if not (veh_estado["moto_aprobada"] and veh_estado["vehiculo_activo"] == 'moto'):
                    continue

            # Filtro geográfico estricto para Push FCM (evita spam de otros estados/países)
            cuerpo_personalizado = cuerpo
            radio_pref_u = _normalizar_radio_radar_km(
                getattr(u, 'radio_radar_km', RADIO_RADAR_DEFAULT_KM)
            )
            dist_txt_extra = ""
            if lat_orig_ped is not None and _coord_valida(u.latitud, u.longitud):
                est_rec = _estimar_recogida_conductor(
                    u.latitud, u.longitud, lat_orig_ped, lng_orig_ped
                )
                if est_rec:
                    radio_limite_push = RADIO_AGENDADOS_MAX_KM if es_agendado else radio_pref_u
                    if est_rec["distancia_lineal_km"] > radio_limite_push:
                        omitidos_radio += 1
                        continue
                    dist_txt_extra = f"{est_rec['distancia_vial_km']:.1f}"
                    cuerpo_personalizado = (
                        f"📍 A {est_rec['distancia_vial_km']:.1f} km (~{est_rec['eta_min']} min) | {cuerpo}"
                    )

            ok = _enviar_push_a_usuario(
                u,
                titulo=titulo,
                cuerpo=cuerpo_personalizado,
                tipo='nueva_carrera',
                data_extra={
                    'pedido_id': pedido.id,
                    'tipo_vehiculo': tipo_vehiculo,
                    'ruta': f"{origen} -> {destino}",
                    'tarifa': f"{float(total_usd):.2f}",
                    'distancia_recogida_km': dist_txt_extra,
                },
            )
            if ok:
                enviados += 1

        if enviados > 0:
            print(f"📲 Push FCM nueva carrera #{pedido.id} ({etiqueta}) enviado a {enviados} conductor(es).", flush=True)
    except Exception as e:
        print(f"⚠️ Error notificando nueva carrera por FCM: {e}", flush=True)


def _notificar_mensaje_chat_fcm(pedido_id, remitente_tipo, texto, mensaje_id):
    """Dispara push FCM con sonido al destinatario del chat (cliente o conductor)."""
    if not FCM_ACTIVO:
        return
    try:
        pedido = _get_by_id(Pedido, pedido_id)
        if not pedido or not pedido.repartidor_id:
            return

        es_cliente_envia = str(remitente_tipo or '').strip().lower() == 'cliente'
        if es_cliente_envia:
            remitente = _get_by_id(Usuario, pedido.id_usuario)
            destinatario = _get_by_id(Usuario, pedido.repartidor_id)
        else:
            remitente = _get_by_id(Usuario, pedido.repartidor_id)
            destinatario = _get_by_id(Usuario, pedido.id_usuario)

        if not destinatario:
            return

        nombre_formal = _formatear_nombre_con_genero(
            remitente.nombre if remitente else ('Cliente' if es_cliente_envia else 'Conductor'),
            remitente.sexo if remitente else '',
        )

        _enviar_push_a_usuario(
            destinatario,
            titulo=nombre_formal,
            cuerpo=str(texto or '').strip()[:240],
            tipo='nuevo_mensaje_chat',
            data_extra={
                'pedido_id': pedido.id,
                'mensaje_id': mensaje_id,
                'remitente_tipo': remitente_tipo,
            },
            rol_destino='conductor' if es_cliente_envia else 'cliente',
        )
    except Exception as e:
        print(f"⚠️ Error notificando mensaje de chat por FCM: {e}", flush=True)


def upload_document_to_s3(file_obj, filename):
    ext = filename.rsplit('.', 1)[1].lower() if '.' in filename else 'jpg'
    unique_filename = f"{uuid.uuid4().hex}.{ext}"
    content_type, _ = mimetypes.guess_type(filename)
    if not content_type:
        content_type = 'video/mp4' if ext in ('mp4', 'mov', 'avi', 'mkv', 'webm', '3gp') else 'application/octet-stream'
    try:
        s3_client.upload_fileobj(
            file_obj,
            BUCKET_NAME,
            unique_filename,
            ExtraArgs={'ContentType': content_type}
        )
        return unique_filename
    except Exception as e:
        print(f"Error subiendo a S3: {e}", flush=True)
        return None


def get_presigned_url(object_key, expiration=3600):
    if not object_key:
        return None
    try:
        return s3_client.generate_presigned_url(
            'get_object',
            Params={'Bucket': BUCKET_NAME, 'Key': object_key},
            ExpiresIn=expiration
        )
    except Exception as e:
        print(f"Error generando Presigned URL: {e}", flush=True)
        return None


def delete_document_from_s3(object_key):
    if not object_key:
        return
    try:
        if os.environ.get('AWS_ACCESS_KEY_ID') and os.environ.get('AWS_SECRET_ACCESS_KEY'):
            s3_client.delete_object(Bucket=BUCKET_NAME, Key=object_key)
    except Exception as e:
        print(f"⚠️ Aviso eliminando objeto S3 ({object_key}): {e}", flush=True)


# --- UTILIDADES DE TIEMPO (VENEZUELA UTC-4) Y TASA BCV ---

def ahora_venezuela():
    return datetime.utcnow() - timedelta(hours=4)


def utc_a_venezuela_str(dt_utc, formato="%d/%m/%Y %H:%M:%S"):
    if not dt_utc:
        return ahora_venezuela().strftime(formato)
    return (dt_utc - timedelta(hours=4)).strftime(formato)


def obtener_tasa_bcv_actual(forzar=False):
    ahora = datetime.utcnow()
    if (
        not forzar
        and _BCV_CACHE["tasa"] > 0
        and _BCV_CACHE["actualizado_en"]
        and (ahora - _BCV_CACHE["actualizado_en"]).total_seconds() < 1800
    ):
        return _BCV_CACHE["tasa"], _BCV_CACHE["fuente"]

    urls_bcv = [
        ("https://ve.dolarapi.com/v1/dolares/oficial", "dolarapi_bcv"),
        ("https://pydolarve.org/api/v1/dollar?page=bcv", "pydolarve_bcv"),
    ]
    contexto_ssl = ssl.create_default_context()

    for url, fuente in urls_bcv:
        try:
            req = urllib.request.Request(
                url,
                headers={"User-Agent": "JaydiExpressServer/1.0", "Accept": "application/json"},
                method="GET"
            )
            with urllib.request.urlopen(req, timeout=5, context=contexto_ssl) as resp:
                if resp.status == 200:
                    data = json.loads(resp.read().decode("utf-8"))
                    tasa_detectada = 0.0
                    if isinstance(data, dict):
                        if data.get("promedio"):
                            tasa_detectada = float(data["promedio"])
                        elif data.get("price"):
                            tasa_detectada = float(data["price"])
                        elif isinstance(data.get("monitors"), dict):
                            usd = data["monitors"].get("usd") or {}
                            if usd.get("price"):
                                tasa_detectada = float(usd["price"])
                    if tasa_detectada > 0:
                        _BCV_CACHE["tasa"] = round(tasa_detectada, 4)
                        _BCV_CACHE["actualizado_en"] = ahora
                        _BCV_CACHE["fuente"] = fuente
                        return _BCV_CACHE["tasa"], fuente
        except Exception as e:
            print(f"⚠️ Aviso consultando tasa BCV ({fuente}): {e}", flush=True)

    if _BCV_CACHE["tasa"] > 0:
        return _BCV_CACHE["tasa"], "cache_previo"

    try:
        ultima_tx = WalletTransaccion.query.filter(
            WalletTransaccion.tasa_bcv > 0
        ).order_by(WalletTransaccion.created_at.desc()).first()
        if ultima_tx and ultima_tx.tasa_bcv > 0:
            _BCV_CACHE["tasa"] = round(float(ultima_tx.tasa_bcv), 4)
            _BCV_CACHE["actualizado_en"] = ahora
            _BCV_CACHE["fuente"] = "bd_reciente"
            return _BCV_CACHE["tasa"], "bd_reciente"
    except Exception:
        pass

    try:
        fallback_env = float(os.environ.get('TASA_BCV_FALLBACK', '0') or 0)
        if fallback_env > 0:
            return round(fallback_env, 4), "env_fallback"
    except ValueError:
        pass

    return 0.0, "no_disponible"


def es_metodo_efectivo(metodo_texto):
    m = str(metodo_texto or '').strip().lower()
    return any(k in m for k in ('efectivo', 'cash', 'mano', 'divisa fisica', 'divisa física'))


def es_metodo_c2p(metodo_texto):
    return 'c2p' in str(metodo_texto or '').strip().lower()


def es_metodo_pos(metodo_texto):
    m = str(metodo_texto or '').strip().lower()
    return any(k in m for k in ('tarjeta', 'pos', 'punto de venta', 'crédito', 'credito'))


def normalizar_telefono_ve(valor):
    """Normaliza teléfonos VE (00584221233696, +584221233696, 0422-123-3696) a los últimos 10 dígitos (4221233696)."""
    digitos = ''.join(filter(str.isdigit, str(valor or '')))
    if len(digitos) >= 10:
        return digitos[-10:]
    return digitos


def normalizar_cedula_ve(valor):
    """Normaliza cédulas/RIF quitando letras y ceros a la izquierda (V020123456 -> 20123456)."""
    digitos = ''.join(filter(str.isdigit, str(valor or '')))
    return digitos.lstrip('0') or digitos


def calcular_nivel_conductor(viajes_completados, promedio_estrellas):
    viajes = int(viajes_completados or 0)
    rating = float(promedio_estrellas or 5.0)

    if viajes >= 150 and rating >= 4.8:
        return {
            "nivel": "Diamante",
            "nivel_color": "#00B4D8",
            "siguiente_nivel": None,
            "viajes_objetivo": 150,
            "viajes_faltantes": 0,
            "rating_requerido": 4.8,
            "progreso": 1.0,
            "beneficio": "Nivel máximo alcanzado: prioridad en solicitudes y soporte VIP."
        }
    elif viajes >= 50 and rating >= 4.6:
        progreso = min(1.0, max(0.0, (viajes - 50) / 100.0))
        return {
            "nivel": "Oro",
            "nivel_color": "#F59E0B",
            "siguiente_nivel": "Diamante",
            "viajes_objetivo": 150,
            "viajes_faltantes": max(0, 150 - viajes),
            "rating_requerido": 4.8,
            "progreso": round(progreso, 2),
            "beneficio": "Alcanza 150 viajes y 4.8★ para subir a Diamante."
        }
    elif viajes >= 20 and rating >= 4.3:
        progreso = min(1.0, max(0.0, (viajes - 20) / 30.0))
        return {
            "nivel": "Plata",
            "nivel_color": "#94A3B8",
            "siguiente_nivel": "Oro",
            "viajes_objetivo": 50,
            "viajes_faltantes": max(0, 50 - viajes),
            "rating_requerido": 4.6,
            "progreso": round(progreso, 2),
            "beneficio": "Alcanza 50 viajes y 4.6★ para subir a Oro."
        }
    else:
        progreso = min(1.0, max(0.0, viajes / 20.0))
        return {
            "nivel": "Bronce",
            "nivel_color": "#CD7F32",
            "siguiente_nivel": "Plata",
            "viajes_objetivo": 20,
            "viajes_faltantes": max(0, 20 - viajes),
            "rating_requerido": 4.3,
            "progreso": round(progreso, 2),
            "beneficio": "Completa 20 viajes con 4.3★ o más para ascender a Plata."
        }


def obtener_estado_ventana_retiro():
    ahora_ve = ahora_venezuela()
    modo_pruebas_retiro = os.environ.get('ALLOW_TEST_WITHDRAWAL', 'false').strip().lower() == 'true'
    en_horario_real = (ahora_ve.weekday() == 5 and 18 <= ahora_ve.hour <= 23)
    en_ventana = en_horario_real or modo_pruebas_retiro

    if en_horario_real:
        cierre = ahora_ve.replace(hour=23, minute=59, second=59, microsecond=0)
        segundos_para_cierre = max(0, int((cierre - ahora_ve).total_seconds()))
        proxima_dt = ahora_ve
        segundos_para_ventana = 0
    else:
        dias_hasta_sabado = (5 - ahora_ve.weekday()) % 7
        proxima_dt = (ahora_ve + timedelta(days=dias_hasta_sabado)).replace(
            hour=18, minute=0, second=0, microsecond=0
        )
        if proxima_dt <= ahora_ve:
            proxima_dt = proxima_dt + timedelta(days=7)
        segundos_para_ventana = max(0, int((proxima_dt - ahora_ve).total_seconds()))
        segundos_para_cierre = 0

    return {
        "en_ventana_retiro": en_ventana,
        "en_horario_real_sabado": en_horario_real,
        "modo_pruebas_retiro": modo_pruebas_retiro,
        "ventana_texto": "Sábados de 6:00 PM a 11:59 PM (Hora Venezuela)",
        "hora_servidor_ve": ahora_ve.strftime("%d/%m/%Y %I:%M:%S %p"),
        "proxima_ventana": proxima_dt.strftime("%d/%m/%Y 06:00 PM"),
        "segundos_para_ventana": 0 if en_ventana else segundos_para_ventana,
        "segundos_para_cierre": segundos_para_cierre,
    }


# --- MODELOS DE DATOS ---

class Usuario(db.Model):
    __tablename__ = 'usuario'
    id = db.Column(db.Integer, primary_key=True)
    nombre = db.Column(db.String(100), nullable=False)
    apellido = db.Column(db.String(100))
    telefono = db.Column(db.String(20))
    email = db.Column(db.String(120), unique=True, nullable=False)
    password = db.Column(db.String(255), nullable=False)
    sexo = db.Column(db.String(50), default='Prefiero no decir')
    rol = db.Column(db.String(20), default='cliente')
    verificado = db.Column(db.Boolean, default=False)
    saldo = db.Column(db.Float, default=0.0)
    foto_perfil = db.Column(db.Text, nullable=True)
    vehiculo = db.Column(db.String(50), nullable=True)
    placa = db.Column(db.String(20), nullable=True)
    viajes_completados = db.Column(db.Integer, default=0)
    latitud = db.Column(db.Float, nullable=True)
    longitud = db.Column(db.Float, nullable=True)
    ultima_conexion = db.Column(db.DateTime, default=datetime.utcnow)
    fcm_token = db.Column(db.String(500), nullable=True)
    fcm_plataforma = db.Column(db.String(20), nullable=True)
    en_linea = db.Column(db.Boolean, default=True)
    radio_radar_km = db.Column(db.Float, default=10.0)
    cuenta_suspendida = db.Column(db.Boolean, default=False)
    motivo_suspension = db.Column(db.Text, nullable=True)
    banco_pago_cliente = db.Column(db.String(100), nullable=True)
    cedula_pago_cliente = db.Column(db.String(50), nullable=True)
    telefono_pago_cliente = db.Column(db.String(50), nullable=True)
    acepto_terminos_cliente = db.Column(db.Boolean, default=False)
    terminos_cliente_version = db.Column(db.String(20), nullable=True)
    terminos_cliente_aceptados_at = db.Column(db.DateTime, nullable=True)
    cedula_cliente = db.Column(db.String(30), nullable=True)
    direccion_casa_cliente = db.Column(db.Text, nullable=True)
    lat_casa_cliente = db.Column(db.Float, nullable=True)
    lng_casa_cliente = db.Column(db.Float, nullable=True)
    cedula_foto_cliente_key = db.Column(db.String(255), nullable=True)
    selfie_cedula_cliente_key = db.Column(db.String(255), nullable=True)
    kyc_cliente_completo = db.Column(db.Boolean, default=False)
    kyc_cliente_completado_at = db.Column(db.DateTime, nullable=True)
    direccion_trabajo_cliente = db.Column(db.Text, nullable=True)
    lat_trabajo_cliente = db.Column(db.Float, nullable=True)
    lng_trabajo_cliente = db.Column(db.Float, nullable=True)
    perfil_conductor = db.relationship('Conductor', backref='usuario_relacion', uselist=False, lazy=True)


class Conductor(db.Model):
    __tablename__ = 'conductores'
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('usuario.id'), unique=True, nullable=False)
    nombres = db.Column(db.String(100), nullable=False)
    apellidos = db.Column(db.String(100), nullable=False)
    cedula_texto = db.Column(db.String(20), unique=True, nullable=False)
    telefono = db.Column(db.String(20), nullable=False)
    direccion = db.Column(db.Text, nullable=False)
    anio_vehiculo = db.Column(db.Integer, nullable=True)
    cert_medico_key = db.Column(db.String(255), nullable=False)
    licencia_key = db.Column(db.String(255), nullable=False)
    cedula_img_key = db.Column(db.String(255), nullable=False)
    seguro_key = db.Column(db.String(255), nullable=False)
    carnet_circulacion_key = db.Column(db.String(255), nullable=False)
    video_vehiculo_key = db.Column(db.String(255), nullable=True)
    estado = db.Column(db.String(20), default='pending')

    # Vehículos Moto/Carro y Cascos (AWS S3)
    tipo_vehiculo = db.Column(db.String(20), default='moto')
    vehiculo_activo = db.Column(db.String(20), default='moto')
    placa_moto = db.Column(db.String(20), nullable=True)
    placa_carro = db.Column(db.String(20), nullable=True)
    moto_aprobada = db.Column(db.Boolean, default=False)
    carro_aprobado = db.Column(db.Boolean, default=False)
    moto_pendiente = db.Column(db.Boolean, default=False)
    carro_pendiente = db.Column(db.Boolean, default=False)
    tipo_casco = db.Column(db.String(40), nullable=True)
    cascos_buen_estado = db.Column(db.Boolean, default=False)
    casco_conductor_key = db.Column(db.String(255), nullable=True)
    casco_pasajero_key = db.Column(db.String(255), nullable=True)
    # Documentos independientes de Carro (nunca sobrescriben los de Moto)
    licencia_carro_key = db.Column(db.String(255), nullable=True)
    seguro_carro_key = db.Column(db.String(255), nullable=True)
    carnet_circulacion_carro_key = db.Column(db.String(255), nullable=True)
    video_carro_key = db.Column(db.String(255), nullable=True)
    anio_carro = db.Column(db.Integer, nullable=True)
    modelo_carro = db.Column(db.String(80), nullable=True)
    color_carro = db.Column(db.String(40), nullable=True)
    estado_carro_observaciones = db.Column(db.Text, nullable=True)

    banco_pago = db.Column(db.String(100), nullable=True)
    cedula_pago = db.Column(db.String(50), nullable=True)
    telefono_pago = db.Column(db.String(50), nullable=True)
    acepto_terminos_conductor = db.Column(db.Boolean, default=False)
    terminos_conductor_version = db.Column(db.String(20), nullable=True)
    terminos_conductor_aceptados_at = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)


class Comercio(db.Model):
    __tablename__ = 'comercio'
    id = db.Column(db.Integer, primary_key=True)
    nombre = db.Column(db.String(100), nullable=False)
    rif = db.Column(db.String(20), unique=True)
    direccion = db.Column(db.String(255))
    categoria = db.Column(db.String(50))
    productos = db.relationship('Producto', backref='comercio', lazy=True)


class Producto(db.Model):
    __tablename__ = 'producto'
    id = db.Column(db.Integer, primary_key=True)
    nombre = db.Column(db.String(150), nullable=False)
    descripcion = db.Column(db.Text)
    precio = db.Column(db.Float, nullable=False)
    stock = db.Column(db.Integer, default=0)
    imagen_url = db.Column(db.String(500))
    comercio_id = db.Column(db.Integer, db.ForeignKey('comercio.id'), nullable=False)


class Pedido(db.Model):
    __tablename__ = 'pedidos'
    id = db.Column(db.Integer, primary_key=True)
    id_usuario = db.Column(db.Integer, db.ForeignKey('usuario.id'), nullable=False)
    direccion_entrega = db.Column(db.Text, nullable=False)
    total = db.Column(db.Float, nullable=False)
    estado = db.Column(db.String(50), default='pendiente')
    repartidor_id = db.Column(db.Integer, db.ForeignKey('usuario.id'), nullable=True)
    fecha_creacion = db.Column(db.DateTime, default=datetime.utcnow)
    latitud_actual = db.Column(db.Float, nullable=True)
    longitud_actual = db.Column(db.Float, nullable=True)
    latitud_destino = db.Column(db.Float, nullable=True)
    longitud_destino = db.Column(db.Float, nullable=True)
    datos_pago = db.Column(db.JSON, nullable=True)
    razon_cancelacion = db.Column(db.Text, nullable=True)
    calificacion_conductor = db.Column(db.Integer, nullable=True)
    resena_conductor = db.Column(db.Text, nullable=True)
    calificacion_cliente = db.Column(db.Integer, nullable=True)
    resena_cliente = db.Column(db.Text, nullable=True)
    notificado_conductor_fin = db.Column(db.Boolean, default=False)
    propina_usd = db.Column(db.Float, default=0.0)
    comision_porcentaje = db.Column(db.Float, default=15.0)
    comision_usd = db.Column(db.Float, default=0.0)
    neto_conductor_usd = db.Column(db.Float, default=0.0)
    tasa_bcv_cierre = db.Column(db.Float, default=0.0)
    fecha_culminacion = db.Column(db.DateTime, nullable=True)
    objeto_descripcion = db.Column(db.Text, nullable=True)
    foto_paquete_key = db.Column(db.String(255), nullable=True)
    paquete_verificado_conductor = db.Column(db.Boolean, default=False)
    paquete_verificado_at = db.Column(db.DateTime, nullable=True)


class Mensaje(db.Model):
    __tablename__ = 'mensajes'
    id = db.Column(db.Integer, primary_key=True)
    pedido_id = db.Column(db.Integer, db.ForeignKey('pedidos.id'), nullable=False)
    remitente_tipo = db.Column(db.String(20), nullable=False)
    texto = db.Column(db.Text, nullable=False)
    tipo_mensaje = db.Column(db.String(20), default='texto')
    imagen_key = db.Column(db.String(255), nullable=True)
    fecha = db.Column(db.DateTime, default=datetime.utcnow)


class OfertaPrecio(db.Model):
    """Contraofertas de precio en tiempo real antes de asignar conductor y congelar pago BNC."""
    __tablename__ = 'ofertas_precio'
    id = db.Column(db.Integer, primary_key=True)
    pedido_id = db.Column(db.Integer, db.ForeignKey('pedidos.id'), nullable=False, index=True)
    conductor_id = db.Column(db.Integer, db.ForeignKey('usuario.id'), nullable=False, index=True)
    monto_ofertado_usd = db.Column(db.Float, nullable=False)
    monto_tabulador_usd = db.Column(db.Float, nullable=False)
    tipo_propuesta = db.Column(db.String(30), default='nuevo_precio')  # nuevo_precio | mantener_tabulador
    distancia_conductor_km = db.Column(db.Float, nullable=True)
    eta_conductor_min = db.Column(db.Integer, nullable=True)
    estado = db.Column(db.String(20), default='pendiente', index=True)  # pendiente | aceptada | rechazada | expirada
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    resuelto_at = db.Column(db.DateTime, nullable=True)


class BloqueoUsuario(db.Model):
    __tablename__ = 'bloqueos_usuario'
    id = db.Column(db.Integer, primary_key=True)
    bloqueador_id = db.Column(db.Integer, db.ForeignKey('usuario.id'), nullable=False, index=True)
    bloqueado_id = db.Column(db.Integer, db.ForeignKey('usuario.id'), nullable=False, index=True)
    rol_bloqueador = db.Column(db.String(20), default='cliente')
    pedido_id = db.Column(db.Integer, db.ForeignKey('pedidos.id'), nullable=True)
    motivo = db.Column(db.Text, nullable=False)
    activo = db.Column(db.Boolean, default=True, index=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    desbloqueado_at = db.Column(db.DateTime, nullable=True)


class Apelacion(db.Model):
    __tablename__ = 'apelaciones'
    id = db.Column(db.Integer, primary_key=True)
    pedido_id = db.Column(db.Integer, db.ForeignKey('pedidos.id'), nullable=False, index=True)
    cliente_id = db.Column(db.Integer, db.ForeignKey('usuario.id'), nullable=False, index=True)
    conductor_id = db.Column(db.Integer, db.ForeignKey('usuario.id'), nullable=True, index=True)
    iniciado_por_id = db.Column(db.Integer, db.ForeignKey('usuario.id'), nullable=False)
    rol_iniciador = db.Column(db.String(20), nullable=False)  # 'cliente' | 'conductor'
    tipo_evento = db.Column(db.String(40), nullable=False)    # 'cancelacion_conductor' | 'cancelacion_cliente' | 'reclamo_post_viaje'
    motivo = db.Column(db.Text, nullable=False)
    estrellas_otorgadas = db.Column(db.Integer, nullable=True)
    estado_pedido_al_apelar = db.Column(db.String(40), default='')
    ultima_lat = db.Column(db.Float, nullable=True)
    ultima_lng = db.Column(db.Float, nullable=True)
    destino_lat = db.Column(db.Float, nullable=True)
    destino_lng = db.Column(db.Float, nullable=True)
    distancia_al_destino_m = db.Column(db.Float, nullable=True)
    monto_viaje_usd = db.Column(db.Float, default=0.0)
    monto_reembolso_usd = db.Column(db.Float, default=0.0)
    monto_descontado_conductor_usd = db.Column(db.Float, default=0.0)
    tasa_bcv = db.Column(db.Float, default=0.0)
    monto_reembolso_ves = db.Column(db.Float, default=0.0)
    banco_reembolso = db.Column(db.String(100), nullable=True)
    cedula_reembolso = db.Column(db.String(50), nullable=True)
    telefono_reembolso = db.Column(db.String(50), nullable=True)
    estado = db.Column(db.String(30), default='pendiente', index=True)  # pendiente | aprobada_por_pagar | reembolso_pagado | rechazada
    referencia_reembolso = db.Column(db.String(100), nullable=True)
    nota_admin = db.Column(db.Text, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, index=True)
    resuelto_at = db.Column(db.DateTime, nullable=True)
    pagado_at = db.Column(db.DateTime, nullable=True)


class DocumentoRepartidor(db.Model):
    __tablename__ = 'documentos_repartidor'
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('usuario.id'), nullable=False)
    tipo_documento = db.Column(db.String(50), nullable=False)
    ruta_archivo_servidor = db.Column(db.String(255), nullable=False)


class CodigoOTP(db.Model):
    __tablename__ = 'codigos_otp'
    id = db.Column(db.Integer, primary_key=True)
    email = db.Column(db.String(120), nullable=False)
    codigo = db.Column(db.String(6), nullable=False)
    proposito = db.Column(db.String(50), nullable=False)
    fecha_expiracion = db.Column(db.DateTime, nullable=False)


class TransaccionBNC(db.Model):
    __tablename__ = 'transacciones_bnc'
    id = db.Column(db.Integer, primary_key=True)
    referencia = db.Column(db.String(100), unique=True, nullable=False)
    ambiente = db.Column(db.String(10), default='PROD', nullable=False)
    tipo_operacion = db.Column(db.String(50), default='SNP_P2C')
    monto = db.Column(db.Float, nullable=False)
    moneda = db.Column(db.String(10), default='VES')
    telefono_emisor = db.Column(db.String(50), nullable=True)
    banco_emisor = db.Column(db.String(50), nullable=True)
    pedido_id = db.Column(db.Integer, db.ForeignKey('pedidos.id'), nullable=True)
    nota_consumo = db.Column(db.JSON, nullable=True)
    datos_completos = db.Column(db.JSON, nullable=True)
    procesado_en = db.Column(db.DateTime, default=datetime.utcnow)


class SolicitudRetiro(db.Model):
    __tablename__ = 'solicitudes_retiro'
    id = db.Column(db.Integer, primary_key=True)
    conductor_user_id = db.Column(db.Integer, db.ForeignKey('usuario.id'), nullable=False, index=True)
    monto_usd = db.Column(db.Float, nullable=False)
    tasa_bcv = db.Column(db.Float, default=0.0, nullable=False)
    monto_ves = db.Column(db.Float, default=0.0, nullable=False)
    banco_pago = db.Column(db.String(100), nullable=False)
    cedula_pago = db.Column(db.String(50), nullable=False)
    telefono_pago = db.Column(db.String(50), nullable=False)
    conductor_nombre_completo = db.Column(db.String(150), nullable=True)
    conductor_cedula = db.Column(db.String(50), nullable=True)
    estado = db.Column(db.String(30), default='pendiente', nullable=False)
    referencia_pago = db.Column(db.String(100), nullable=True)
    nota_admin = db.Column(db.Text, nullable=True)
    numero_recibo = db.Column(db.String(60), unique=True, nullable=False)
    modo_simulacion = db.Column(db.Boolean, default=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    procesado_at = db.Column(db.DateTime, nullable=True)


class WalletTransaccion(db.Model):
    __tablename__ = 'wallet_transacciones'
    __table_args__ = (
        UniqueConstraint('user_id', 'pedido_id', 'tipo', name='uq_wallet_user_pedido_tipo'),
    )
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('usuario.id'), nullable=False, index=True)
    rol_cuenta = db.Column(db.String(20), nullable=False, default='conductor')
    pedido_id = db.Column(db.Integer, db.ForeignKey('pedidos.id'), nullable=True, index=True)
    retiro_id = db.Column(db.Integer, db.ForeignKey('solicitudes_retiro.id'), nullable=True)
    contraparte_nombre = db.Column(db.String(120), nullable=True)
    tipo = db.Column(db.String(40), nullable=False)
    es_efectivo = db.Column(db.Boolean, default=False)
    afecta_saldo = db.Column(db.Boolean, default=True)
    monto_bruto_usd = db.Column(db.Float, default=0.0)
    comision_porcentaje = db.Column(db.Float, default=0.0)
    comision_usd = db.Column(db.Float, default=0.0)
    monto_neto_usd = db.Column(db.Float, default=0.0)
    tasa_bcv = db.Column(db.Float, default=0.0)
    monto_bruto_ves = db.Column(db.Float, default=0.0)
    comision_ves = db.Column(db.Float, default=0.0)
    monto_neto_ves = db.Column(db.Float, default=0.0)
    metodo_pago = db.Column(db.String(60), default='Pago Móvil')
    numero_recibo = db.Column(db.String(60), unique=True, nullable=False)
    descripcion = db.Column(db.Text, nullable=True)
    estado = db.Column(db.String(30), default='confirmado')
    datos_recibo = db.Column(db.JSON, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, index=True)


class UbicacionCache(db.Model):
    """Caché persistente en Neon por cuadrícula (~11 m) para reducir costos de Google + Mapbox."""
    __tablename__ = 'ubicaciones_cache'
    id = db.Column(db.Integer, primary_key=True)
    celda_key = db.Column(db.String(60), unique=True, nullable=False, index=True)
    lat = db.Column(db.Float, nullable=False)
    lng = db.Column(db.Float, nullable=False)
    titulo = db.Column(db.String(200), default='')
    subtitulo = db.Column(db.String(255), default='')
    direccion_completa = db.Column(db.String(350), default='')
    nombre_lugar = db.Column(db.String(200), default='')
    calle = db.Column(db.String(200), default='')
    sector = db.Column(db.String(150), default='')
    ciudad = db.Column(db.String(120), default='')
    estado = db.Column(db.String(120), default='')
    fuente = db.Column(db.String(100), default='doble_motor')
    hits = db.Column(db.Integer, default=1)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, index=True)


class LugarVerificado(db.Model):
    """Memoria Viva: correcciones verificadas de sectores/lugares en cualquier parte de Venezuela."""
    __tablename__ = 'lugares_verificados'
    id = db.Column(db.Integer, primary_key=True)
    lat = db.Column(db.Float, nullable=False, index=True)
    lng = db.Column(db.Float, nullable=False, index=True)
    radio_metros = db.Column(db.Float, default=45.0)
    nombre_lugar = db.Column(db.String(200), default='')
    calle = db.Column(db.String(200), default='')
    sector = db.Column(db.String(150), nullable=False)
    ciudad = db.Column(db.String(120), default='')
    estado = db.Column(db.String(120), default='')
    confirmaciones = db.Column(db.Integer, default=1)
    aprobado = db.Column(db.Boolean, default=False, index=True)
    reportado_por_id = db.Column(db.Integer, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow)


class AdminUsuario(db.Model):
    """Cuentas administrativas del Panel de Jaydi's Express con control RBAC estricto."""
    __tablename__ = 'admin_usuarios'
    id = db.Column(db.Integer, primary_key=True)
    email = db.Column(db.String(120), unique=True, nullable=False, index=True)
    nombre = db.Column(db.String(120), nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)
    es_supremo = db.Column(db.Boolean, default=False, nullable=False)
    activo = db.Column(db.Boolean, default=True, nullable=False)
    permisos = db.Column(db.JSON, nullable=False, default=dict)
    creado_por = db.Column(db.String(120), nullable=True)
    ultimo_acceso = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)


def _permisos_todos_activos():
    return {k: True for k in ADMIN_PERMISOS_KEYS}


def _sanear_permisos_admin(raw_permisos):
    limpios = {k: False for k in ADMIN_PERMISOS_KEYS}
    if isinstance(raw_permisos, dict):
        for k in ADMIN_PERMISOS_KEYS:
            if k in raw_permisos:
                limpios[k] = bool(raw_permisos.get(k))
    return limpios


def asegurar_admin_supremo():
    """Garantiza que únicamente ADMIN_SUPREMO_EMAIL exista como Admin General Supremo en Neon."""
    try:
        otros_supremos = AdminUsuario.query.filter(
            AdminUsuario.es_supremo.is_(True),
            func.lower(AdminUsuario.email) != ADMIN_SUPREMO_EMAIL
        ).all()
        for o in otros_supremos:
            o.es_supremo = False
            # Si fue creado por el typo anterior sin haber entrado nunca, lo eliminamos limpio
            if (o.email or '').strip().lower() == 'lodavidvera@gmail.com' and o.creado_por == 'sistema' and o.ultimo_acceso is None:
                db.session.delete(o)

        supremo = AdminUsuario.query.filter(
            func.lower(AdminUsuario.email) == ADMIN_SUPREMO_EMAIL
        ).first()

        if not supremo:
            supremo = AdminUsuario(
                email=ADMIN_SUPREMO_EMAIL,
                nombre="Admin General Supremo",
                password_hash=generate_password_hash(ADMIN_SUPREMO_PASSWORD),
                es_supremo=True,
                activo=True,
                permisos=_permisos_todos_activos(),
                creado_por="sistema",
                created_at=datetime.utcnow(),
            )
            db.session.add(supremo)
        else:
            supremo.email = ADMIN_SUPREMO_EMAIL
            supremo.es_supremo = True
            supremo.activo = True
            supremo.permisos = _permisos_todos_activos()
            env_pwd = (os.environ.get('ADMIN_SUPREMO_PASSWORD') or '').strip()
            if env_pwd and not check_password_hash(supremo.password_hash, env_pwd):
                supremo.password_hash = generate_password_hash(env_pwd)

        db.session.commit()
    except Exception as e:
        db.session.rollback()
        print(f"⚠️ Aviso asegurando Admin Supremo: {e}", flush=True)


def _obtener_admin_actual():
    admin_id = session.get('admin_id')
    if not admin_id:
        return None
    adm = _get_by_id(AdminUsuario, admin_id)
    if not adm or not adm.activo:
        session.pop('admin_id', None)
        session.pop('admin_email', None)
        return None
    return adm


def _admin_es_supremo_real(adm):
    return bool(
        adm
        and adm.activo
        and adm.es_supremo
        and (adm.email or '').strip().lower() == ADMIN_SUPREMO_EMAIL
    )


def _admin_tiene_permiso(adm, permiso_requerido):
    if not adm or not adm.activo:
        return False
    if _admin_es_supremo_real(adm):
        return True
    if permiso_requerido == 'SOLO_SUPREMO':
        return False
    if permiso_requerido == 'CUALQUIER_ADMIN':
        return True
    perms = adm.permisos if isinstance(adm.permisos, dict) else {}
    if isinstance(permiso_requerido, (list, tuple, set)):
        return any(bool(perms.get(p)) for p in permiso_requerido)
    return bool(perms.get(permiso_requerido))


def _serializar_admin_usuario(adm):
    sup = _admin_es_supremo_real(adm)
    return {
        "id": adm.id,
        "email": adm.email,
        "nombre": adm.nombre,
        "es_supremo": sup,
        "activo": bool(adm.activo),
        "permisos": _permisos_todos_activos() if sup else _sanear_permisos_admin(adm.permisos),
        "creado_por": adm.creado_por or "",
        "ultimo_acceso_ve": utc_a_venezuela_str(adm.ultimo_acceso) if adm.ultimo_acceso else "Nunca",
        "created_at_ve": utc_a_venezuela_str(adm.created_at) if adm.created_at else "",
    }


def _resolver_permiso_ruta_admin(path):
    """Mapea cada ruta administrativa a su permiso obligatorio (None = ruta pública / app móvil)."""
    p = (path or '').rstrip('/') or '/'

    if p in ('/admin/login', '/api/admin/auth/login', '/api/admin/auth/logout', '/api/admin/auth/me'):
        return None

    if p == '/api/admin/auth/cambiar_clave':
        return 'CUALQUIER_ADMIN'

    if p == '/admin':
        return 'CUALQUIER_ADMIN'

    if p == '/api/admin/equipo' or p.startswith('/api/admin/equipo/'):
        return 'SOLO_SUPREMO'

    if p == '/api/admin/dashboard/resumen':
        return 'CUALQUIER_ADMIN'

    if (
        p == '/api/admin/carreras'
        or p.startswith('/api/admin/carreras/')
        or p.startswith('/api/admin/carrera_detalle/')
        or p.startswith('/api/admin/monitoreo/')
    ):
        return 'carreras'

    if p.startswith('/api/admin/pedido_chat/'):
        return ('carreras', 'conductores', 'apelaciones', 'envios', 'usuarios', 'bnc')

    if (
        p == '/api/admin/conductores'
        or p.startswith('/api/admin/aprobar_conductor/')
        or p.startswith('/api/admin/aprobar_vehiculo/')
        or p.startswith('/api/admin/revocar_vehiculo/')
        or p.startswith('/api/admin/suspender_conductor/')
        or p.startswith('/api/admin/conductor_chats/')
        or p == '/admin/api/repartidores'
        or p.startswith('/admin/aprobar/')
    ):
        return 'conductores'

    if p == '/api/admin/apelaciones' or p.startswith('/api/admin/apelaciones/'):
        return 'apelaciones'

    if (
        p.startswith('/api/admin/bnc/')
        or p == '/admin/api/pagos_pendientes'
        or p.startswith('/admin/aprobar_pago/')
        or p == '/api/bnc/verificar_ip_salida'
    ):
        return 'bnc'

    if p == '/api/admin/retiros' or p.startswith('/api/admin/retiros/'):
        return 'retiros'

    if p == '/api/admin/envios' or p.startswith('/api/admin/envios/'):
        return 'envios'

    if p.startswith('/api/admin/usuario/'):
        return ('usuarios', 'conductores')
    if p == '/api/admin/usuarios' or p == '/api/admin/bloqueos':
        return 'usuarios'

    if p.startswith('/api/admin/legal/'):
        return 'legal'

    if p.startswith('/api/admin/mapa/') or p == '/api/admin/productos':
        return 'mapa_productos'

    if p in ('/api/admin/pedidos/limpiar_viejos', '/actualizar_bd_perfil'):
        return 'mantenimiento'

    if p.startswith('/api/admin') or p.startswith('/admin'):
        return 'SOLO_SUPREMO'

    return None


@app.before_request
def _proteger_rutas_admin():
    if request.method == 'OPTIONS':
        return None
    permiso_req = _resolver_permiso_ruta_admin(request.path)
    if permiso_req is None:
        return None

    adm = _obtener_admin_actual()
    if not adm:
        if request.path.rstrip('/') == '/admin':
            return redirect('/admin/login')
        return jsonify({
            "status": "unauthorized",
            "codigo": "ADMIN_NO_AUTENTICADO",
            "mensaje": "Sesión administrativa requerida. Inicia sesión en /admin/login."
        }), 401

    if not _admin_tiene_permiso(adm, permiso_req):
        if request.path.rstrip('/') == '/admin':
            return redirect('/admin/login')
        return jsonify({
            "status": "forbidden",
            "codigo": "PERMISO_DENEGADO",
            "mensaje": "No tienes permisos para acceder a esta sección o realizar esta acción."
        }), 403
    return None


def sincronizar_columnas_bd():
    comandos_sql = [
        "ALTER TABLE usuario ADD COLUMN IF NOT EXISTS sexo VARCHAR(50) DEFAULT 'Prefiero no decir';",
        "ALTER TABLE usuario ADD COLUMN IF NOT EXISTS foto_perfil TEXT;",
        "ALTER TABLE usuario ADD COLUMN IF NOT EXISTS vehiculo VARCHAR(50);",
        "ALTER TABLE usuario ADD COLUMN IF NOT EXISTS placa VARCHAR(20);",
        "ALTER TABLE usuario ADD COLUMN IF NOT EXISTS viajes_completados INTEGER DEFAULT 0;",
        "ALTER TABLE usuario ADD COLUMN IF NOT EXISTS latitud FLOAT;",
        "ALTER TABLE usuario ADD COLUMN IF NOT EXISTS longitud FLOAT;",
        "ALTER TABLE usuario ADD COLUMN IF NOT EXISTS ultima_conexion TIMESTAMP;",
        "ALTER TABLE usuario ADD COLUMN IF NOT EXISTS fcm_token VARCHAR(500);",
        "ALTER TABLE usuario ADD COLUMN IF NOT EXISTS fcm_plataforma VARCHAR(20);",
        "ALTER TABLE usuario ADD COLUMN IF NOT EXISTS en_linea BOOLEAN DEFAULT TRUE;",
        "ALTER TABLE usuario ADD COLUMN IF NOT EXISTS radio_radar_km FLOAT DEFAULT 10.0;",
        "ALTER TABLE usuario ADD COLUMN IF NOT EXISTS cuenta_suspendida BOOLEAN DEFAULT FALSE;",
        "ALTER TABLE usuario ADD COLUMN IF NOT EXISTS motivo_suspension TEXT;",
        "ALTER TABLE usuario ADD COLUMN IF NOT EXISTS banco_pago_cliente VARCHAR(100);",
        "ALTER TABLE usuario ADD COLUMN IF NOT EXISTS cedula_pago_cliente VARCHAR(50);",
        "ALTER TABLE usuario ADD COLUMN IF NOT EXISTS telefono_pago_cliente VARCHAR(50);",
        "ALTER TABLE usuario ADD COLUMN IF NOT EXISTS acepto_terminos_cliente BOOLEAN DEFAULT FALSE;",
        "ALTER TABLE usuario ADD COLUMN IF NOT EXISTS terminos_cliente_version VARCHAR(20);",
        "ALTER TABLE usuario ADD COLUMN IF NOT EXISTS terminos_cliente_aceptados_at TIMESTAMP;",
        "ALTER TABLE mensajes ADD COLUMN IF NOT EXISTS tipo_mensaje VARCHAR(20) DEFAULT 'texto';",
        "ALTER TABLE mensajes ADD COLUMN IF NOT EXISTS imagen_key VARCHAR(255);",
        "ALTER TABLE pedidos ADD COLUMN IF NOT EXISTS latitud_actual FLOAT;",
        "ALTER TABLE pedidos ADD COLUMN IF NOT EXISTS longitud_actual FLOAT;",
        "ALTER TABLE pedidos ADD COLUMN IF NOT EXISTS latitud_destino FLOAT;",
        "ALTER TABLE pedidos ADD COLUMN IF NOT EXISTS longitud_destino FLOAT;",
        "ALTER TABLE pedidos ADD COLUMN IF NOT EXISTS datos_pago JSON;",
        "ALTER TABLE pedidos ADD COLUMN IF NOT EXISTS razon_cancelacion TEXT;",
        "ALTER TABLE pedidos ADD COLUMN IF NOT EXISTS calificacion_conductor INTEGER;",
        "ALTER TABLE pedidos ADD COLUMN IF NOT EXISTS resena_conductor TEXT;",
        "ALTER TABLE pedidos ADD COLUMN IF NOT EXISTS calificacion_cliente INTEGER;",
        "ALTER TABLE pedidos ADD COLUMN IF NOT EXISTS resena_cliente TEXT;",
        "ALTER TABLE pedidos ADD COLUMN IF NOT EXISTS notificado_conductor_fin BOOLEAN DEFAULT FALSE;",
        "ALTER TABLE pedidos ADD COLUMN IF NOT EXISTS propina_usd FLOAT DEFAULT 0.0;",
        "ALTER TABLE pedidos ADD COLUMN IF NOT EXISTS comision_porcentaje FLOAT DEFAULT 15.0;",
        "ALTER TABLE pedidos ADD COLUMN IF NOT EXISTS comision_usd FLOAT DEFAULT 0.0;",
        "ALTER TABLE pedidos ADD COLUMN IF NOT EXISTS neto_conductor_usd FLOAT DEFAULT 0.0;",
        "ALTER TABLE pedidos ADD COLUMN IF NOT EXISTS tasa_bcv_cierre FLOAT DEFAULT 0.0;",
        "ALTER TABLE pedidos ADD COLUMN IF NOT EXISTS fecha_culminacion TIMESTAMP;",
        "ALTER TABLE pedidos ADD COLUMN IF NOT EXISTS objeto_descripcion TEXT;",
        "ALTER TABLE pedidos ADD COLUMN IF NOT EXISTS foto_paquete_key VARCHAR(255);",
        "ALTER TABLE pedidos ADD COLUMN IF NOT EXISTS paquete_verificado_conductor BOOLEAN DEFAULT FALSE;",
        "ALTER TABLE pedidos ADD COLUMN IF NOT EXISTS paquete_verificado_at TIMESTAMP;",
        "ALTER TABLE conductores ADD COLUMN IF NOT EXISTS banco_pago VARCHAR(100);",
        "ALTER TABLE conductores ADD COLUMN IF NOT EXISTS acepto_terminos_conductor BOOLEAN DEFAULT FALSE;",
        "ALTER TABLE conductores ADD COLUMN IF NOT EXISTS terminos_conductor_version VARCHAR(20);",
        "ALTER TABLE conductores ADD COLUMN IF NOT EXISTS terminos_conductor_aceptados_at TIMESTAMP;",
        "ALTER TABLE conductores ADD COLUMN IF NOT EXISTS cedula_pago VARCHAR(50);",
        "ALTER TABLE conductores ADD COLUMN IF NOT EXISTS telefono_pago VARCHAR(50);",
        "ALTER TABLE conductores ADD COLUMN IF NOT EXISTS video_vehiculo_key VARCHAR(255);",
        "ALTER TABLE conductores ADD COLUMN IF NOT EXISTS anio_vehiculo INTEGER;",
        "ALTER TABLE conductores ADD COLUMN IF NOT EXISTS tipo_vehiculo VARCHAR(20) DEFAULT 'moto';",
        "ALTER TABLE conductores ADD COLUMN IF NOT EXISTS vehiculo_activo VARCHAR(20) DEFAULT 'moto';",
        "ALTER TABLE conductores ADD COLUMN IF NOT EXISTS placa_moto VARCHAR(20);",
        "ALTER TABLE conductores ADD COLUMN IF NOT EXISTS placa_carro VARCHAR(20);",
        "ALTER TABLE conductores ADD COLUMN IF NOT EXISTS moto_aprobada BOOLEAN DEFAULT FALSE;",
        "ALTER TABLE conductores ADD COLUMN IF NOT EXISTS carro_aprobado BOOLEAN DEFAULT FALSE;",
        "ALTER TABLE conductores ADD COLUMN IF NOT EXISTS moto_pendiente BOOLEAN DEFAULT FALSE;",
        "ALTER TABLE conductores ADD COLUMN IF NOT EXISTS carro_pendiente BOOLEAN DEFAULT FALSE;",
        "ALTER TABLE conductores ADD COLUMN IF NOT EXISTS tipo_casco VARCHAR(40);",
        "ALTER TABLE conductores ADD COLUMN IF NOT EXISTS cascos_buen_estado BOOLEAN DEFAULT FALSE;",
        "ALTER TABLE conductores ADD COLUMN IF NOT EXISTS casco_conductor_key VARCHAR(255);",
        "ALTER TABLE conductores ADD COLUMN IF NOT EXISTS casco_pasajero_key VARCHAR(255);",
        "UPDATE conductores SET tipo_vehiculo = 'moto' WHERE tipo_vehiculo IS NULL;",
        "UPDATE conductores SET vehiculo_activo = 'moto' WHERE vehiculo_activo IS NULL;",
        "UPDATE conductores SET moto_aprobada = TRUE WHERE estado = 'approved' AND (moto_aprobada IS NULL OR moto_aprobada = FALSE) AND (carro_aprobado IS NULL OR carro_aprobado = FALSE);",
        "ALTER TABLE transacciones_bnc ADD COLUMN IF NOT EXISTS ambiente VARCHAR(10) DEFAULT 'PROD';",
        "ALTER TABLE transacciones_bnc ADD COLUMN IF NOT EXISTS tipo_operacion VARCHAR(50) DEFAULT 'SNP_P2C';",
        "ALTER TABLE transacciones_bnc ADD COLUMN IF NOT EXISTS moneda VARCHAR(10) DEFAULT 'VES';",
        "ALTER TABLE transacciones_bnc ADD COLUMN IF NOT EXISTS telefono_emisor VARCHAR(50);",
        "ALTER TABLE transacciones_bnc ADD COLUMN IF NOT EXISTS banco_emisor VARCHAR(50);",
        "ALTER TABLE transacciones_bnc ADD COLUMN IF NOT EXISTS pedido_id INTEGER;",
        "ALTER TABLE transacciones_bnc ADD COLUMN IF NOT EXISTS nota_consumo JSON;",
        "UPDATE transacciones_bnc SET ambiente = 'PROD' WHERE ambiente IS NULL;",
        "DELETE FROM mensajes WHERE pedido_id IN (SELECT id FROM pedidos WHERE direccion_entrega ILIKE '%Dirección no registrada%' OR direccion_entrega ILIKE '%Direccion no registrada%');",
        "ALTER TABLE usuario ADD COLUMN IF NOT EXISTS cedula_cliente VARCHAR(30);",
        "ALTER TABLE usuario ADD COLUMN IF NOT EXISTS direccion_casa_cliente TEXT;",
        "ALTER TABLE usuario ADD COLUMN IF NOT EXISTS lat_casa_cliente FLOAT;",
        "ALTER TABLE usuario ADD COLUMN IF NOT EXISTS lng_casa_cliente FLOAT;",
        "ALTER TABLE usuario ADD COLUMN IF NOT EXISTS cedula_foto_cliente_key VARCHAR(255);",
        "ALTER TABLE usuario ADD COLUMN IF NOT EXISTS selfie_cedula_cliente_key VARCHAR(255);",
        "ALTER TABLE usuario ADD COLUMN IF NOT EXISTS kyc_cliente_completo BOOLEAN DEFAULT FALSE;",
        "ALTER TABLE usuario ADD COLUMN IF NOT EXISTS kyc_cliente_completado_at TIMESTAMP;",
        "ALTER TABLE usuario ADD COLUMN IF NOT EXISTS direccion_trabajo_cliente TEXT;",
        "ALTER TABLE usuario ADD COLUMN IF NOT EXISTS lat_trabajo_cliente FLOAT;",
        "ALTER TABLE usuario ADD COLUMN IF NOT EXISTS lng_trabajo_cliente FLOAT;",
        "ALTER TABLE conductores ADD COLUMN IF NOT EXISTS licencia_carro_key VARCHAR(255);",
        "ALTER TABLE conductores ADD COLUMN IF NOT EXISTS seguro_carro_key VARCHAR(255);",
        "ALTER TABLE conductores ADD COLUMN IF NOT EXISTS carnet_circulacion_carro_key VARCHAR(255);",
        "ALTER TABLE conductores ADD COLUMN IF NOT EXISTS video_carro_key VARCHAR(255);",
        "ALTER TABLE conductores ADD COLUMN IF NOT EXISTS anio_carro INTEGER;",
        "ALTER TABLE conductores ADD COLUMN IF NOT EXISTS modelo_carro VARCHAR(80);",
        "ALTER TABLE conductores ADD COLUMN IF NOT EXISTS color_carro VARCHAR(40);",
        "ALTER TABLE conductores ADD COLUMN IF NOT EXISTS estado_carro_observaciones TEXT;",
        "DELETE FROM pedidos WHERE direccion_entrega ILIKE '%Dirección no registrada%' OR direccion_entrega ILIKE '%Direccion no registrada%';"
    ]
    for cmd in comandos_sql:
        try:
            db.session.execute(text(cmd))
            db.session.commit()
        except Exception:
            db.session.rollback()


with app.app_context():
    db.create_all()
    sincronizar_columnas_bd()
    asegurar_admin_supremo()
    print("¡Base de Datos Sincronizada con RBAC Admin Supremo + FCM Push + Bloqueo Carrera Activa + Moto/Carro + Cascos S3 + BNC + Wallet Ledger!", flush=True)


# --- MOTOR CONTABLE (LEDGER REAL PARA CONDUCTORES Y CLIENTES) ---

def _obtener_snapshot_conductor(conductor_user_id):
    u = _get_by_id(Usuario, conductor_user_id) if conductor_user_id else None
    c = Conductor.query.filter_by(user_id=conductor_user_id).first() if conductor_user_id else None

    if c:
        nombre_completo = f"{(c.nombres or '').strip()} {(c.apellidos or '').strip()}".strip()
        if not nombre_completo and u:
            nombre_completo = f"{u.nombre} {u.apellido or ''}".strip()
        cedula = c.cedula_texto or c.cedula_pago or "No registrada"
        telefono = c.telefono or (u.telefono if u else "") or "No registrado"
        banco_pago = c.banco_pago or ""
        cedula_pago = c.cedula_pago or ""
        telefono_pago = c.telefono_pago or ""
        veh_estado = _estado_vehiculos_conductor(c, u)
        vehiculo_label = "Carro" if veh_estado["vehiculo_activo"] == "carro" else "Moto"
        placa_activa = veh_estado["placa_carro"] if veh_estado["vehiculo_activo"] == "carro" else veh_estado["placa_moto"]
    elif u:
        nombre_completo = f"{u.nombre} {u.apellido or ''}".strip()
        cedula = "No registrada"
        telefono = u.telefono or "No registrado"
        banco_pago = ""
        cedula_pago = ""
        telefono_pago = ""
        vehiculo_label = u.vehiculo or "Vehículo registrado"
        placa_activa = u.placa or ""
    else:
        nombre_completo = "Conductor Jaydi"
        cedula = "No registrada"
        telefono = "No registrado"
        banco_pago = ""
        cedula_pago = ""
        telefono_pago = ""
        vehiculo_label = "Vehículo registrado"
        placa_activa = ""

    return {
        "conductor_id": conductor_user_id,
        "nombre_completo": nombre_completo,
        "usuario_alias": u.nombre if u else nombre_completo,
        "cedula": cedula,
        "telefono": telefono,
        "vehiculo": vehiculo_label,
        "placa": placa_activa or ((u.placa if u else "") or "N/A"),
        "banco_pago": banco_pago,
        "cedula_pago": cedula_pago,
        "telefono_pago": telefono_pago,
        "pago_movil_completo": bool(banco_pago.strip() and cedula_pago.strip() and telefono_pago.strip()),
    }


def _calcular_saldo_contable_conductor(conductor_user_id):
    """Suma contable exacta (permite negativo si un descuento por apelación supera el saldo actual)."""
    total = db.session.query(
        func.coalesce(func.sum(WalletTransaccion.monto_neto_usd), 0.0)
    ).filter(
        WalletTransaccion.user_id == conductor_user_id,
        WalletTransaccion.rol_cuenta == 'conductor',
        WalletTransaccion.afecta_saldo.is_(True),
        WalletTransaccion.estado.in_(['confirmado', 'pendiente', 'pagado'])
    ).scalar()
    return round(float(total or 0.0), 2)


def _recalcular_saldo_conductor(conductor_user_id):
    saldo_contable = _calcular_saldo_contable_conductor(conductor_user_id)
    saldo_disponible = round(max(0.0, saldo_contable), 2)

    u = _get_by_id(Usuario, conductor_user_id)
    if u:
        u.saldo = saldo_contable
    return saldo_disponible


def _usuarios_bloqueados_mutuamente(uid1, uid2):
    if not uid1 or not uid2:
        return False
    try:
        a, b = int(uid1), int(uid2)
        if a == b:
            return False
        existe = BloqueoUsuario.query.filter(
            BloqueoUsuario.activo.is_(True),
            or_(
                db.and_(BloqueoUsuario.bloqueador_id == a, BloqueoUsuario.bloqueado_id == b),
                db.and_(BloqueoUsuario.bloqueador_id == b, BloqueoUsuario.bloqueado_id == a),
            )
        ).first()
        return existe is not None
    except Exception:
        return False


def _serializar_mensaje_chat(m, formato_flutter=True):
    tipo = str(getattr(m, 'tipo_mensaje', 'texto') or 'texto').strip().lower()
    imagen_key = getattr(m, 'imagen_key', None)
    imagen_url = get_presigned_url(imagen_key, expiration=3600) if (tipo == 'imagen' and imagen_key) else ''
    texto_limpio = str(m.texto or '').strip()

    if tipo == 'imagen' and imagen_url and formato_flutter:
        caption = '' if texto_limpio.lower() in ('foto de referencia', '📷 foto de referencia') else texto_limpio
        texto_out = f"[FOTO_JAYDI]|{imagen_url}|{caption}"
    else:
        texto_out = texto_limpio

    return {
        'id': m.id,
        'pedido_id': m.pedido_id,
        'remitente_tipo': m.remitente_tipo,
        'remitente': m.remitente_tipo,
        'tipo_mensaje': tipo,
        'imagen_url': imagen_url,
        'texto': texto_out,
        'texto_limpio': texto_limpio,
        'fecha': m.fecha.strftime('%Y-%m-%d %H:%M:%S') if m.fecha else '',
        'fecha_ve': utc_a_venezuela_str(m.fecha, '%d/%m/%Y %H:%M:%S') if m.fecha else '',
        'hora': utc_a_venezuela_str(m.fecha, '%H:%M:%S') if m.fecha else '',
    }


def _guardar_pago_movil_cliente(usuario, banco, cedula, telefono):
    if not usuario:
        return
    b = str(banco or '').strip()
    c = str(cedula or '').strip()
    t = str(telefono or '').strip()
    if b and c and t:
        usuario.banco_pago_cliente = b[:100]
        usuario.cedula_pago_cliente = c[:50]
        usuario.telefono_pago_cliente = t[:50]
        # Actualizar apelaciones abiertas del cliente que aún no tenían Pago Móvil
        Apelacion.query.filter(
            Apelacion.cliente_id == usuario.id,
            Apelacion.estado.in_(['pendiente', 'aprobada_por_pagar'])
        ).update({
            'banco_reembolso': usuario.banco_pago_cliente,
            'cedula_reembolso': usuario.cedula_pago_cliente,
            'telefono_reembolso': usuario.telefono_pago_cliente,
        }, synchronize_session=False)


def _crear_apelacion_desde_pedido(
    pedido,
    iniciado_por_id,
    rol_iniciador,
    tipo_evento,
    motivo,
    estrellas=None,
    conductor_id_override=None,
    banco_pago='',
    cedula_pago='',
    telefono_pago='',
    guardar_pago_movil=True,
):
    cliente = _get_by_id(Usuario, pedido.id_usuario)
    if cliente and guardar_pago_movil and banco_pago and cedula_pago and telefono_pago:
        _guardar_pago_movil_cliente(cliente, banco_pago, cedula_pago, telefono_pago)

    banco_final = str(banco_pago or (cliente.banco_pago_cliente if cliente else '') or '').strip()
    cedula_final = str(cedula_pago or (cliente.cedula_pago_cliente if cliente else '') or '').strip()
    telefono_final = str(telefono_pago or (cliente.telefono_pago_cliente if cliente else '') or '').strip()

    conductor_id_final = conductor_id_override if conductor_id_override is not None else pedido.repartidor_id

    ultima_lat = pedido.latitud_actual
    ultima_lng = pedido.longitud_actual
    dest_lat = pedido.latitud_destino
    dest_lng = pedido.longitud_destino
    distancia_m = None
    try:
        if None not in (ultima_lat, ultima_lng, dest_lat, dest_lng):
            distancia_m = round(_distancia_metros_haversine(ultima_lat, ultima_lng, dest_lat, dest_lng), 1)
    except Exception:
        distancia_m = None

    monto_viaje = round(float(pedido.total or 0.0), 2)
    meta = pedido.datos_pago if isinstance(pedido.datos_pago, dict) else {}
    tasa = float(pedido.tasa_bcv_cierre or meta.get('tasa_bcv') or 0.0)
    if tasa <= 0:
        tasa, _ = obtener_tasa_bcv_actual()
    tasa = round(float(tasa or 0.0), 4)
    monto_ves = round(monto_viaje * tasa, 2) if tasa > 0 else round(float(meta.get('monto_ves') or 0.0), 2)

    estrellas_clean = None
    if estrellas is not None:
        try:
            estrellas_clean = max(1, min(5, int(estrellas)))
        except (ValueError, TypeError):
            estrellas_clean = None

    nueva_ap = Apelacion(
        pedido_id=pedido.id,
        cliente_id=pedido.id_usuario,
        conductor_id=conductor_id_final,
        iniciado_por_id=int(iniciado_por_id),
        rol_iniciador=str(rol_iniciador).strip().lower(),
        tipo_evento=tipo_evento,
        motivo=str(motivo or 'Sin especificar').strip(),
        estrellas_otorgadas=estrellas_clean,
        estado_pedido_al_apelar=str(pedido.estado or ''),
        ultima_lat=ultima_lat,
        ultima_lng=ultima_lng,
        destino_lat=dest_lat,
        destino_lng=dest_lng,
        distancia_al_destino_m=distancia_m,
        monto_viaje_usd=monto_viaje,
        monto_reembolso_usd=0.0,
        monto_descontado_conductor_usd=0.0,
        tasa_bcv=tasa,
        monto_reembolso_ves=monto_ves,
        banco_reembolso=banco_final or None,
        cedula_reembolso=cedula_final or None,
        telefono_reembolso=telefono_final or None,
        estado='pendiente',
        created_at=datetime.utcnow(),
    )
    db.session.add(nueva_ap)
    return nueva_ap


def _registrar_asientos_de_viaje_entregado(pedido, tasa_override=0.0):
    if not pedido or pedido.estado != 'entregado':
        return None

    texto_dir = (pedido.direccion_entrega or "").lower()
    if "dirección no registrada" in texto_dir or "direccion no registrada" in texto_dir:
        return None

    meta = pedido.datos_pago if isinstance(pedido.datos_pago, dict) else {}
    metodo_pago = str(meta.get('metodo') or meta.get('metodo_pago') or 'Pago Móvil').strip()
    efectivo = es_metodo_efectivo(metodo_pago)

    monto_bruto = round(float(pedido.total or 0.0), 2)
    tasa = float(tasa_override or pedido.tasa_bcv_cierre or meta.get('tasa_bcv') or 0.0)
    if tasa <= 0:
        tasa, _ = obtener_tasa_bcv_actual()
    tasa = round(float(tasa or 0.0), 4)

    comision_pct = round(float(pedido.comision_porcentaje or COMISION_PLATAFORMA_PCT), 2)
    comision_usd = round(monto_bruto * (comision_pct / 100.0), 2)
    neto_conductor_usd = round(monto_bruto - comision_usd, 2)

    monto_bruto_ves = round(monto_bruto * tasa, 2) if tasa > 0 else round(float(meta.get('monto_ves') or 0.0), 2)
    comision_ves = round(comision_usd * tasa, 2) if tasa > 0 else round(monto_bruto_ves * (comision_pct / 100.0), 2)
    neto_conductor_ves = round(monto_bruto_ves - comision_ves, 2)

    pedido.comision_porcentaje = comision_pct
    pedido.comision_usd = comision_usd
    pedido.neto_conductor_usd = neto_conductor_usd
    if tasa > 0 and not pedido.tasa_bcv_cierre:
        pedido.tasa_bcv_cierre = tasa
    if not pedido.fecha_culminacion:
        pedido.fecha_culminacion = pedido.fecha_creacion or datetime.utcnow()

    cliente = _get_by_id(Usuario, pedido.id_usuario)
    cliente_nombre = f"{cliente.nombre} {cliente.apellido or ''}".strip() if cliente else "Cliente Jaydi"
    conductor_snap = _obtener_snapshot_conductor(pedido.repartidor_id)
    fecha_ve = utc_a_venezuela_str(pedido.fecha_culminacion or pedido.fecha_creacion)
    fecha_solo_dia = utc_a_venezuela_str(pedido.fecha_culminacion or pedido.fecha_creacion, "%d/%m/%Y")

    origen = str(meta.get('origen') or 'Ubicación del cliente')
    destino = str(meta.get('destino') or pedido.direccion_entrega or '')
    tipo_servicio = str(meta.get('tipo_servicio') or 'Viajes')
    distancia_km = str(meta.get('distancia_km') or '--')

    tx_conductor = None

    if pedido.repartidor_id:
        tipo_tx_cond = 'carrera_efectivo' if efectivo else 'carrera_digital'
        tx_existente_cond = WalletTransaccion.query.filter_by(
            user_id=pedido.repartidor_id,
            pedido_id=pedido.id,
            tipo=tipo_tx_cond
        ).first()

        if not tx_existente_cond:
            num_recibo_cond = f"JAYDI-DRV-{pedido.id}-{uuid.uuid4().hex[:6].upper()}"
            # En efectivo: el conductor cobró el 100% en mano y se debita -15% de comisión de su monedero.
            # En digital (BNC): THE JAYDI'S C.A. cobró 100% y acredita +85% al monedero del conductor.
            impacto_wallet_usd = -comision_usd if efectivo else neto_conductor_usd
            impacto_wallet_ves = -comision_ves if efectivo else neto_conductor_ves

            recibo_conductor = {
                "tipo_documento": "RECIBO DE LIQUIDACIÓN DE CARRERA (CONDUCTOR)",
                "numero_recibo": num_recibo_cond,
                "empresa": EMPRESA_RAZON_SOCIAL,
                "rif_empresa": EMPRESA_RIF,
                "pedido_id": pedido.id,
                "fecha_hora_ve": fecha_ve,
                "fecha_tasa_bcv": fecha_solo_dia,
                "tasa_bcv": tasa,
                "tipo_servicio": tipo_servicio,
                "origen": origen,
                "destino": destino,
                "distancia_km": distancia_km,
                "metodo_pago": metodo_pago,
                "es_efectivo": efectivo,
                "referencia_bnc": meta.get('referencia') or '',
                "cliente_nombre": cliente_nombre,
                "conductor": conductor_snap,
                "monto_bruto_usd": monto_bruto,
                "comision_porcentaje": comision_pct,
                "comision_usd": comision_usd,
                "monto_neto_usd": neto_conductor_usd,
                "acreditado_a_monedero_usd": impacto_wallet_usd,
                "monto_bruto_ves": monto_bruto_ves,
                "comision_ves": comision_ves,
                "monto_neto_ves": neto_conductor_ves,
                "nota_contable": (
                    f"Cobrado en efectivo (${monto_bruto:.2f} en mano). Se descuenta -{comision_pct:.0f}% (-${comision_usd:.2f}) de comisión de plataforma de tu monedero."
                    if efectivo
                    else f"Pago digital BNC verificado. Acreditado +${neto_conductor_usd:.2f} al monedero tras -{comision_pct:.0f}% por uso de plataforma."
                )
            }

            tx_conductor = WalletTransaccion(
                user_id=pedido.repartidor_id,
                rol_cuenta='conductor',
                pedido_id=pedido.id,
                contraparte_nombre=cliente_nombre,
                tipo=tipo_tx_cond,
                es_efectivo=efectivo,
                afecta_saldo=True,
                monto_bruto_usd=monto_bruto,
                comision_porcentaje=comision_pct,
                comision_usd=comision_usd,
                monto_neto_usd=impacto_wallet_usd,
                tasa_bcv=tasa,
                monto_bruto_ves=monto_bruto_ves,
                comision_ves=comision_ves,
                monto_neto_ves=impacto_wallet_ves,
                metodo_pago=metodo_pago,
                numero_recibo=num_recibo_cond,
                descripcion=(
                    f"Efectivo en mano ${monto_bruto:.2f} ({cliente_nombre}) • Comisión -{comision_pct:.0f}% (-${comision_usd:.2f})"
                    if efectivo
                    else f"{cliente_nombre} pagó ${monto_bruto:.2f} por {tipo_servicio} ({destino})"
                ),
                estado='confirmado',
                datos_recibo=recibo_conductor,
                created_at=pedido.fecha_culminacion or pedido.fecha_creacion or datetime.utcnow()
            )
            db.session.add(tx_conductor)
        else:
            tx_conductor = tx_existente_cond

    tx_existente_cli = WalletTransaccion.query.filter_by(
        user_id=pedido.id_usuario,
        pedido_id=pedido.id,
        tipo='pago_carrera_cliente'
    ).first()

    if not tx_existente_cli:
        num_recibo_cli = f"JAYDI-CLI-{pedido.id}-{uuid.uuid4().hex[:6].upper()}"
        recibo_cliente = {
            "tipo_documento": "COMPROBANTE DE PAGO DE SERVICIO (CLIENTE)",
            "numero_recibo": num_recibo_cli,
            "empresa": EMPRESA_RAZON_SOCIAL,
            "rif_empresa": EMPRESA_RIF,
            "pedido_id": pedido.id,
            "fecha_hora_ve": fecha_ve,
            "fecha_tasa_bcv": fecha_solo_dia,
            "tasa_bcv": tasa,
            "tipo_servicio": tipo_servicio,
            "origen": origen,
            "destino": destino,
            "distancia_km": distancia_km,
            "metodo_pago": metodo_pago,
            "es_efectivo": efectivo,
            "cliente_nombre": cliente_nombre,
            "conductor": conductor_snap,
            "monto_bruto_usd": monto_bruto,
            "comision_porcentaje": 0.0,
            "comision_usd": 0.0,
            "monto_neto_usd": monto_bruto,
            "monto_bruto_ves": monto_bruto_ves,
            "comision_ves": 0.0,
            "monto_neto_ves": monto_bruto_ves,
            "nota_contable": f"Pago por {tipo_servicio} realizado a través de Jaydi Express."
        }

        tx_cliente = WalletTransaccion(
            user_id=pedido.id_usuario,
            rol_cuenta='cliente',
            pedido_id=pedido.id,
            contraparte_nombre=conductor_snap["nombre_completo"],
            tipo='pago_carrera_cliente',
            es_efectivo=efectivo,
            afecta_saldo=False,
            monto_bruto_usd=monto_bruto,
            comision_porcentaje=0.0,
            comision_usd=0.0,
            monto_neto_usd=monto_bruto,
            tasa_bcv=tasa,
            monto_bruto_ves=monto_bruto_ves,
            comision_ves=0.0,
            monto_neto_ves=monto_bruto_ves,
            metodo_pago=metodo_pago,
            numero_recibo=num_recibo_cli,
            descripcion=f"Pago de {tipo_servicio} a {conductor_snap['nombre_completo']} ({destino})",
            estado='confirmado',
            datos_recibo=recibo_cliente,
            created_at=pedido.fecha_culminacion or pedido.fecha_creacion or datetime.utcnow()
        )
        db.session.add(tx_cliente)

    return tx_conductor


def _registrar_propina_en_ledger(pedido, propina_usd, metodo_pago_propina="Efectivo", tasa_override=0.0, tx_bnc_verificada=None):
    """ANTI-FRAUDE: solo acredita saldo retirable si existe un pago BNC real verificado; de lo contrario registra propina directa en efectivo."""
    monto_propina = round(float(propina_usd or 0.0), 2)
    if monto_propina <= 0:
        return False, "El monto de la propina debe ser mayor a $0.00", None

    if not pedido.repartidor_id:
        return False, "Este viaje no tiene conductor asignado para recibir propina", None

    ya_existe = WalletTransaccion.query.filter_by(
        user_id=pedido.repartidor_id,
        pedido_id=pedido.id,
        tipo='propina_recibida'
    ).first()
    if ya_existe:
        return False, "Esta carrera ya tiene una propina registrada", ya_existe

    acreditable_wallet = tx_bnc_verificada is not None
    es_efectivo_tip = not acreditable_wallet
    metodo_final = metodo_pago_propina if acreditable_wallet else "Efectivo (directo al conductor)"

    tasa = float(tasa_override or 0.0)
    if tasa <= 0:
        tasa, _ = obtener_tasa_bcv_actual()
    if tasa <= 0:
        meta = pedido.datos_pago if isinstance(pedido.datos_pago, dict) else {}
        tasa = float(pedido.tasa_bcv_cierre or meta.get('tasa_bcv') or 0.0)
    tasa = round(float(tasa or 0.0), 4)

    monto_ves = round(monto_propina * tasa, 2) if tasa > 0 else 0.0
    ahora_utc = datetime.utcnow()
    fecha_ve = utc_a_venezuela_str(ahora_utc)
    fecha_solo_dia = utc_a_venezuela_str(ahora_utc, "%d/%m/%Y")

    meta = pedido.datos_pago if isinstance(pedido.datos_pago, dict) else {}
    destino = str(meta.get('destino') or pedido.direccion_entrega or '')
    origen = str(meta.get('origen') or 'Ubicación del cliente')
    cliente = _get_by_id(Usuario, pedido.id_usuario)
    cliente_nombre = f"{cliente.nombre} {cliente.apellido or ''}".strip() if cliente else "Cliente Jaydi"
    conductor_snap = _obtener_snapshot_conductor(pedido.repartidor_id)

    pedido.propina_usd = monto_propina

    num_recibo_drv = f"JAYDI-TIP-D-{pedido.id}-{uuid.uuid4().hex[:5].upper()}"
    recibo_tip_conductor = {
        "tipo_documento": "RECIBO DE PROPINA (100% CONDUCTOR)",
        "numero_recibo": num_recibo_drv,
        "empresa": EMPRESA_RAZON_SOCIAL,
        "rif_empresa": EMPRESA_RIF,
        "pedido_id": pedido.id,
        "fecha_hora_ve": fecha_ve,
        "fecha_tasa_bcv": fecha_solo_dia,
        "tasa_bcv": tasa,
        "tipo_servicio": "Propina de Cliente",
        "origen": origen,
        "destino": destino,
        "metodo_pago": metodo_final,
        "es_efectivo": es_efectivo_tip,
        "cliente_nombre": cliente_nombre,
        "conductor": conductor_snap,
        "monto_bruto_usd": monto_propina,
        "comision_porcentaje": 0.0,
        "comision_usd": 0.0,
        "monto_neto_usd": monto_propina,
        "acreditado_a_monedero_usd": monto_propina if acreditable_wallet else 0.0,
        "monto_bruto_ves": monto_ves,
        "comision_ves": 0.0,
        "monto_neto_ves": monto_ves,
        "nota_contable": (
            "Propina BNC verificada y acreditada al 100% en tu monedero (0% comisión)."
            if acreditable_wallet
            else "Propina directa en efectivo al conductor (100% en mano; no modifica el saldo retirable)."
        )
    }

    tx_drv = WalletTransaccion(
        user_id=pedido.repartidor_id,
        rol_cuenta='conductor',
        pedido_id=pedido.id,
        contraparte_nombre=cliente_nombre,
        tipo='propina_recibida',
        es_efectivo=es_efectivo_tip,
        afecta_saldo=acreditable_wallet,
        monto_bruto_usd=monto_propina,
        comision_porcentaje=0.0,
        comision_usd=0.0,
        monto_neto_usd=monto_propina if acreditable_wallet else 0.0,
        tasa_bcv=tasa,
        monto_bruto_ves=monto_ves,
        comision_ves=0.0,
        monto_neto_ves=monto_ves if acreditable_wallet else 0.0,
        metodo_pago=metodo_final,
        numero_recibo=num_recibo_drv,
        descripcion=f"{cliente_nombre} te dejó una propina de ${monto_propina:.2f} ({metodo_final})",
        estado='confirmado',
        datos_recibo=recibo_tip_conductor,
        created_at=ahora_utc
    )
    db.session.add(tx_drv)

    num_recibo_cli = f"JAYDI-TIP-C-{pedido.id}-{uuid.uuid4().hex[:5].upper()}"
    recibo_tip_cliente = dict(recibo_tip_conductor)
    recibo_tip_cliente["tipo_documento"] = "COMPROBANTE DE PROPINA ENVIADA (CLIENTE)"
    recibo_tip_cliente["numero_recibo"] = num_recibo_cli
    recibo_tip_cliente["nota_contable"] = f"Propina entregada al conductor {conductor_snap['nombre_completo']} ({metodo_final})."

    tx_cli = WalletTransaccion(
        user_id=pedido.id_usuario,
        rol_cuenta='cliente',
        pedido_id=pedido.id,
        contraparte_nombre=conductor_snap["nombre_completo"],
        tipo='propina_enviada_cliente',
        es_efectivo=es_efectivo_tip,
        afecta_saldo=False,
        monto_bruto_usd=monto_propina,
        comision_porcentaje=0.0,
        comision_usd=0.0,
        monto_neto_usd=monto_propina,
        tasa_bcv=tasa,
        monto_bruto_ves=monto_ves,
        comision_ves=0.0,
        monto_neto_ves=monto_ves,
        metodo_pago=metodo_final,
        numero_recibo=num_recibo_cli,
        descripcion=f"Propina para {conductor_snap['nombre_completo']} (Viaje #{pedido.id})",
        estado='confirmado',
        datos_recibo=recibo_tip_cliente,
        created_at=ahora_utc
    )
    db.session.add(tx_cli)

    return True, "Propina registrada correctamente", tx_drv


def _sincronizar_historial_previo_usuario(user_id, rol='conductor'):
    try:
        if rol == 'conductor':
            viajes = Pedido.query.filter_by(repartidor_id=user_id, estado='entregado').all()
        else:
            viajes = Pedido.query.filter_by(id_usuario=user_id, estado='entregado').all()

        hubo_cambios = False
        for p in viajes:
            existe = WalletTransaccion.query.filter(
                WalletTransaccion.user_id == user_id,
                WalletTransaccion.pedido_id == p.id,
                WalletTransaccion.rol_cuenta == rol
            ).first()
            if not existe:
                _registrar_asientos_de_viaje_entregado(p)
                hubo_cambios = True

        if hubo_cambios:
            if rol == 'conductor':
                _recalcular_saldo_conductor(user_id)
            db.session.commit()
    except Exception as e:
        db.session.rollback()
        print(f"⚠️ Aviso sincronizando historial previo ({rol} #{user_id}): {e}", flush=True)


def _serializar_transaccion_wallet(tx):
    return {
        "id": tx.id,
        "pedido_id": tx.pedido_id,
        "retiro_id": tx.retiro_id,
        "rol_cuenta": tx.rol_cuenta,
        "tipo": tx.tipo,
        "contraparte_nombre": tx.contraparte_nombre or "",
        "es_efectivo": bool(tx.es_efectivo),
        "afecta_saldo": bool(tx.afecta_saldo),
        "monto_bruto_usd": round(float(tx.monto_bruto_usd or 0.0), 2),
        "comision_porcentaje": round(float(tx.comision_porcentaje or 0.0), 2),
        "comision_usd": round(float(tx.comision_usd or 0.0), 2),
        "monto_neto_usd": round(float(tx.monto_neto_usd or 0.0), 2),
        "tasa_bcv": round(float(tx.tasa_bcv or 0.0), 4),
        "monto_bruto_ves": round(float(tx.monto_bruto_ves or 0.0), 2),
        "comision_ves": round(float(tx.comision_ves or 0.0), 2),
        "monto_neto_ves": round(float(tx.monto_neto_ves or 0.0), 2),
        "metodo_pago": tx.metodo_pago or "Pago Móvil",
        "numero_recibo": tx.numero_recibo,
        "descripcion": tx.descripcion or "",
        "estado": tx.estado or "confirmado",
        "fecha_ve": utc_a_venezuela_str(tx.created_at),
        "fecha_corta": utc_a_venezuela_str(tx.created_at, "%d/%m/%Y %I:%M %p"),
        "recibo_pdf": tx.datos_recibo or {}
    }


# --- MOTOR DE ENVÍO DE CORREOS MULTICANAL ---
def enviar_correo_otp(destinatario, codigo, proposito):
    print(f"🔑 >>> [OTP JAYDI] Correo: {destinatario} | Código: {codigo} | Propósito: {proposito} <<<", flush=True)

    remitente = (os.environ.get('SMTP_USER') or os.environ.get('MAIL_USERNAME') or '').strip()
    password = (os.environ.get('SMTP_PASSWORD') or os.environ.get('MAIL_PASSWORD') or '').replace(' ', '').strip()
    url_script = os.environ.get('GOOGLE_SCRIPT_URL', '').strip()
    brevo_key = os.environ.get('BREVO_API_KEY', '').strip()
    resend_key = os.environ.get('RESEND_API_KEY', '').strip()
    resend_from = (os.environ.get('RESEND_FROM_EMAIL') or remitente or 'onboarding@resend.dev').strip()

    if proposito == 'registro':
        asunto = "Tu código de verificación - Jaydi Express"
        cuerpo = f"Bienvenido a Jaydi Express.\n\nTu código de verificación es: {codigo}\n\nEste código expira en 10 minutos."
    else:
        asunto = "Recuperación de contraseña - Jaydi Express"
        cuerpo = f"Has solicitado recuperar tu contraseña.\n\nTu código de seguridad es: {codigo}\n\nSi no fuiste tú, ignora este mensaje."

    if brevo_key and remitente:
        try:
            payload = json.dumps({
                "sender": {"name": "Jaydi Express", "email": remitente},
                "to": [{"email": destinatario}],
                "subject": asunto,
                "textContent": cuerpo
            }).encode('utf-8')
            req = urllib.request.Request(
                "https://api.brevo.com/v3/smtp/email",
                data=payload,
                headers={'accept': 'application/json', 'api-key': brevo_key, 'content-type': 'application/json'},
                method='POST'
            )
            with urllib.request.urlopen(req, timeout=10) as resp:
                if resp.status in (200, 201, 202):
                    print(f"✅ Correo OTP enviado vía HTTPS (Brevo) a {destinatario}", flush=True)
                    return True
        except urllib.error.HTTPError as e_http:
            detalle = e_http.read().decode('utf-8', errors='ignore')
            print(f"⚠️ Aviso API Brevo (HTTP {e_http.code}): {detalle}. Probando siguiente canal...", flush=True)
        except Exception as e_api:
            print(f"⚠️ Aviso API Brevo ({e_api}). Probando siguiente canal...", flush=True)

    if resend_key:
        try:
            payload = json.dumps({
                "from": f"Jaydi Express <{resend_from}>",
                "to": [destinatario],
                "subject": asunto,
                "text": cuerpo
            }).encode('utf-8')
            req = urllib.request.Request(
                "https://api.resend.com/emails",
                data=payload,
                headers={'Authorization': f'Bearer {resend_key}', 'Content-Type': 'application/json'},
                method='POST'
            )
            with urllib.request.urlopen(req, timeout=10) as resp:
                if resp.status in (200, 201, 202):
                    print(f"✅ Correo OTP enviado vía HTTPS (Resend) a {destinatario}", flush=True)
                    return True
        except urllib.error.HTTPError as e_http:
            detalle = e_http.read().decode('utf-8', errors='ignore')
            print(f"⚠️ Aviso API Resend (HTTP {e_http.code}): {detalle}. Probando siguiente canal...", flush=True)
        except Exception as e_rs:
            print(f"⚠️ Aviso API Resend ({e_rs}). Probando siguiente canal...", flush=True)

    if url_script:
        try:
            payload = json.dumps({"destinatario": destinatario, "asunto": asunto, "cuerpo": cuerpo}).encode('utf-8')
            req = urllib.request.Request(url_script, data=payload, headers={'Content-Type': 'application/json'}, method='POST')
            with urllib.request.urlopen(req, timeout=12) as resp:
                if resp.status in (200, 302):
                    print(f"✅ Correo OTP enviado vía HTTPS (Google Script) a {destinatario}", flush=True)
                    return True
        except Exception as e_gs:
            print(f"⚠️ Aviso Google Script ({e_gs}).", flush=True)

    if os.environ.get('ENABLE_SMTP_FALLBACK', 'false').strip().lower() == 'true' and remitente and password:
        msg = MIMEMultipart()
        msg['From'] = f"Jaydi Express <{remitente}>"
        msg['To'] = destinatario
        msg['Subject'] = asunto
        msg.attach(MIMEText(cuerpo, 'plain', 'utf-8'))
        contexto_ssl = ssl.create_default_context()

        try:
            with smtplib.SMTP_SSL('smtp.gmail.com', 465, timeout=10, context=contexto_ssl) as server:
                server.login(remitente, password)
                server.send_message(msg)
            print(f"✅ Correo OTP enviado por puerto 465 (SSL) a {destinatario}", flush=True)
            return True
        except Exception as e_ssl:
            print(f"⚠️ Falló puerto 465 ({e_ssl}). Probando puerto 587...", flush=True)

        try:
            with smtplib.SMTP('smtp.gmail.com', 587, timeout=10) as server:
                server.ehlo()
                server.starttls(context=contexto_ssl)
                server.ehlo()
                server.login(remitente, password)
                server.send_message(msg)
            print(f"✅ Correo OTP enviado por puerto 587 (TLS) a {destinatario}", flush=True)
            return True
        except Exception as e_tls:
            print(f"⚠️ Aviso SMTP ({e_tls}). Usa el código {codigo} mostrado en los Logs de Render.", flush=True)
            return True

    print(f"⚠️ Ningún canal de correo respondió OK. Usa el código {codigo} mostrado en los Logs de Render.", flush=True)
    return True


# --- EVENTOS WEBSOCKET PARA EL CHAT EN VIVO ---

@socketio.on('unirse_sala_pedido')
def handle_join_room(data):
    pedido_id = data.get('pedido_id')
    if pedido_id:
        room = f"pedido_{pedido_id}"
        join_room(room)
        print(f"Usuario se unió a la sala del chat: {room}", flush=True)


@socketio.on('salir_sala_pedido')
def handle_leave_room(data):
    pedido_id = data.get('pedido_id')
    if pedido_id:
        room = f"pedido_{pedido_id}"
        leave_room(room)
        print(f"Usuario abandonó la sala del chat: {room}", flush=True)


@socketio.on('enviar_mensaje_pedido')
def handle_send_message(data):
    if not isinstance(data, dict):
        return
    pedido_id = data.get('pedido_id')
    remitente_tipo = str(data.get('remitente_tipo') or '').strip().lower()
    texto = str(data.get('texto') or '').strip()

    if remitente_tipo == 'conductor':
        remitente_tipo = 'repartidor'

    if not pedido_id or remitente_tipo not in ('cliente', 'repartidor') or not texto:
        return

    try:
        pedido = _get_by_id(Pedido, pedido_id)
        if not pedido or not pedido.repartidor_id or pedido.estado in ('pendiente', 'entregado', 'cancelado'):
            emit('chat_error', {'mensaje': 'Este chat ya finalizó o fue cancelado. No se admiten nuevos mensajes.'})
            return

        remitente_uid = pedido.id_usuario if remitente_tipo == 'cliente' else pedido.repartidor_id
        remitente_u = _get_by_id(Usuario, remitente_uid)
        if remitente_u and getattr(remitente_u, 'cuenta_suspendida', False):
            emit('chat_error', {'mensaje': 'Tu cuenta está suspendida. No puedes enviar mensajes.'})
            return

        nuevo_mensaje = Mensaje(pedido_id=pedido.id, remitente_tipo=remitente_tipo, texto=texto)
        db.session.add(nuevo_mensaje)
        db.session.commit()

        mensaje_formateado = {
            'id': nuevo_mensaje.id,
            'pedido_id': nuevo_mensaje.pedido_id,
            'remitente_tipo': nuevo_mensaje.remitente_tipo,
            'texto': nuevo_mensaje.texto,
            'fecha': nuevo_mensaje.fecha.strftime('%Y-%m-%d %H:%M:%S')
        }

        room = f"pedido_{pedido.id}"
        emit('nuevo_mensaje_pedido', mensaje_formateado, room=room)
        _notificar_mensaje_chat_fcm(pedido.id, remitente_tipo, texto, nuevo_mensaje.id)
        print(f"Mensaje enviado a la sala {room}: {texto}", flush=True)
    except Exception as e:
        db.session.rollback()
        print(f"Error al guardar o emitir mensaje vía socket: {e}", flush=True)


# --- ENDPOINT DE SINCRONIZACIÓN DE TOKEN PUSH FCM ---

@app.route('/api/usuario/fcm_token', methods=['POST'])
def guardar_fcm_token_usuario():
    try:
        datos = request.get_json() or {}
        raw_uid = datos.get('user_id')
        if not raw_uid:
            return jsonify({"status": "error", "mensaje": "user_id requerido"}), 400

        usuario = _get_by_id(Usuario, raw_uid)
        if not usuario:
            return jsonify({"status": "error", "mensaje": "Usuario no encontrado"}), 404
        if getattr(usuario, 'cuenta_suspendida', False):
            return jsonify({
                "status": "error",
                "codigo": "CUENTA_SUSPENDIDA",
                "mensaje": f"Tu cuenta está suspendida: {usuario.motivo_suspension or 'Contacta a soporte Jaydi.'}"
            }), 403

        token = str(datos.get('fcm_token') or '').strip()
        plataforma = str(datos.get('plataforma') or 'android').strip().lower()
        if plataforma not in ('android', 'ios'):
            plataforma = 'android'

        # Evita notificaciones cruzadas si se cambia de cuenta en el mismo teléfono
        if token:
            Usuario.query.filter(
                Usuario.id != usuario.id,
                Usuario.fcm_token == token
            ).update({'fcm_token': None}, synchronize_session=False)

        usuario.fcm_token = token if token else None
        usuario.fcm_plataforma = plataforma
        db.session.commit()

        return jsonify({
            "status": "success",
            "fcm_activo_servidor": FCM_ACTIVO,
            "mensaje": "Token FCM actualizado correctamente"
        }), 200
    except Exception as e:
        db.session.rollback()
        print("ERROR GUARDANDO FCM TOKEN:\n", traceback.format_exc(), flush=True)
        return jsonify({"status": "error", "mensaje": str(e)}), 500


@app.route('/api/usuario/fcm_estado/<int:user_id>', methods=['GET'])
def consultar_estado_fcm_usuario(user_id):
    """Diagnóstico rápido para confirmar si el iPhone/Android guardó su token FCM en Neon."""
    usuario = _get_by_id(Usuario, user_id)
    if not usuario:
        return jsonify({"status": "error", "mensaje": "Usuario no encontrado"}), 404
    token = str(getattr(usuario, 'fcm_token', '') or '').strip()
    return jsonify({
        "status": "success",
        "user_id": usuario.id,
        "nombre": usuario.nombre,
        "verificado_conductor": bool(usuario.verificado),
        "fcm_activo_servidor": FCM_ACTIVO,
        "tiene_token": bool(token),
        "plataforma": usuario.fcm_plataforma or "",
        "token_preview": f"{token[:14]}...{token[-8:]}" if len(token) > 24 else token,
    }), 200


@app.route('/api/usuario/test_push', methods=['POST'])
def probar_push_usuario():
    """Envía una notificación push real de prueba a un user_id y devuelve la respuesta exacta de Firebase/APNs."""
    try:
        datos = request.get_json(silent=True) or {}
        raw_uid = datos.get('user_id')
        if not raw_uid:
            return jsonify({"status": "error", "mensaje": "user_id requerido"}), 400
        usuario = _get_by_id(Usuario, raw_uid)
        if not usuario:
            return jsonify({"status": "error", "mensaje": "Usuario no encontrado"}), 404

        titulo = str(datos.get('titulo') or '🔔 Prueba Jaydi Push iOS/Android').strip()
        cuerpo = str(datos.get('cuerpo') or 'Si ves esto con sonido, tus notificaciones funcionan al 100%.').strip()
        tipo = str(datos.get('tipo') or 'aviso').strip()

        ok, detalle = _enviar_push_a_usuario_detallado(
            usuario,
            titulo=titulo,
            cuerpo=cuerpo,
            tipo=tipo,
            data_extra={'pedido_id': datos.get('pedido_id') or 9999, 'ruta': 'Prueba de notificación Jaydi'},
            rol_destino='sistema',
        )
        return jsonify({
            "status": "success" if ok else "error",
            "exito": ok,
            "user_id": usuario.id,
            "plataforma": usuario.fcm_plataforma or "",
            "fcm_activo_servidor": FCM_ACTIVO,
            "detalle": detalle,
        }), 200 if ok else 400
    except Exception as e:
        return jsonify({"status": "error", "exito": False, "mensaje": str(e)}), 500


# ==============================================================================
# --- MÓDULO MONEDERO, PROPINAS, HISTORIAL FINANCIERO, NIVELES Y RETIROS ---
# ==============================================================================

@app.route('/api/tasa_bcv', methods=['GET'])
def endpoint_tasa_bcv():
    tasa, fuente = obtener_tasa_bcv_actual(forzar=(request.args.get('forzar') == '1'))
    ahora_ve = ahora_venezuela()
    return jsonify({
        "status": "success",
        "tasa_bcv": tasa,
        "fuente": fuente,
        "fecha_ve": ahora_ve.strftime("%d/%m/%Y"),
        "hora_ve": ahora_ve.strftime("%I:%M %p")
    }), 200


@app.route('/api/wallet/conductor/<int:user_id>', methods=['GET'])
def obtener_wallet_conductor(user_id):
    try:
        usuario = _get_by_id(Usuario, user_id)
        if not usuario:
            return jsonify({"status": "error", "mensaje": "Conductor no encontrado"}), 404

        _sincronizar_historial_previo_usuario(user_id, rol='conductor')

        tasa_bcv, fuente_bcv = obtener_tasa_bcv_actual()
        saldo_disponible = _recalcular_saldo_conductor(user_id)
        db.session.commit()

        viajes_entregados = Pedido.query.filter_by(repartidor_id=user_id, estado='entregado').all()
        viajes_validos = [
            p for p in viajes_entregados
            if "dirección no registrada" not in (p.direccion_entrega or "").lower()
            and "direccion no registrada" not in (p.direccion_entrega or "").lower()
        ]
        total_viajes_reales = max(len(viajes_validos), int(usuario.viajes_completados or 0))
        if usuario.viajes_completados != total_viajes_reales:
            usuario.viajes_completados = total_viajes_reales
            db.session.commit()

        califs = [int(p.calificacion_conductor) for p in viajes_validos if p.calificacion_conductor is not None]
        promedio_estrellas = round(sum(califs) / len(califs), 2) if califs else 5.0
        nivel_info = calcular_nivel_conductor(total_viajes_reales, promedio_estrellas)

        transacciones = WalletTransaccion.query.filter_by(
            user_id=user_id,
            rol_cuenta='conductor'
        ).order_by(WalletTransaccion.created_at.desc()).limit(100).all()

        ahora_ve = ahora_venezuela()
        inicio_semana_ve = (ahora_ve - timedelta(days=ahora_ve.weekday())).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        inicio_semana_utc = inicio_semana_ve + timedelta(hours=4)

        saldo_contable = _calcular_saldo_contable_conductor(user_id)
        deuda_apelaciones = round(abs(saldo_contable), 2) if saldo_contable < 0 else 0.0
        bloqueado_efectivo = saldo_contable <= -TOPE_DEUDA_EFECTIVO_USD

        total_ganado_historico = 0.0
        total_ganado_semana = 0.0
        total_propinas = 0.0
        total_comisiones = 0.0
        total_comisiones_efectivo = 0.0
        total_efectivo_cobrado = 0.0
        total_descuentos_apelacion = 0.0

        for tx in transacciones:
            if tx.tipo == 'carrera_digital':
                total_ganado_historico += float(tx.monto_neto_usd or 0.0)
                total_comisiones += float(tx.comision_usd or 0.0)
                if tx.created_at and tx.created_at >= inicio_semana_utc:
                    total_ganado_semana += float(tx.monto_neto_usd or 0.0)
            elif tx.tipo == 'propina_recibida':
                total_propinas += float(tx.monto_bruto_usd or 0.0)
                if tx.afecta_saldo:
                    total_ganado_historico += float(tx.monto_neto_usd or 0.0)
                    if tx.created_at and tx.created_at >= inicio_semana_utc:
                        total_ganado_semana += float(tx.monto_neto_usd or 0.0)
            elif tx.tipo == 'carrera_efectivo':
                total_efectivo_cobrado += float(tx.monto_bruto_usd or 0.0)
                total_comisiones += float(tx.comision_usd or 0.0)
                total_comisiones_efectivo += float(tx.comision_usd or 0.0)
            elif tx.tipo == 'descuento_apelacion':
                total_descuentos_apelacion += abs(float(tx.monto_neto_usd or 0.0))

        retiros = SolicitudRetiro.query.filter_by(
            conductor_user_id=user_id
        ).order_by(SolicitudRetiro.created_at.desc()).limit(30).all()

        retiro_pendiente = next((r for r in retiros if r.estado == 'pendiente'), None)
        saldo_pendiente_retiro = round(sum(float(r.monto_usd or 0.0) for r in retiros if r.estado == 'pendiente'), 2)

        conductor_snap = _obtener_snapshot_conductor(user_id)
        ventana = obtener_estado_ventana_retiro()

        motivo_bloqueo = ""
        puede_retirar = True
        if not ventana["en_ventana_retiro"]:
            puede_retirar = False
            motivo_bloqueo = f"Los retiros solo se habilitan los sábados de 6:00 PM a 11:59 PM (Próxima ventana: {ventana['proxima_ventana']})."
        elif not conductor_snap["pago_movil_completo"]:
            puede_retirar = False
            motivo_bloqueo = "Completa tus datos de Pago Móvil (banco, cédula y teléfono) antes de retirar."
        elif retiro_pendiente is not None:
            puede_retirar = False
            motivo_bloqueo = f"Ya tienes una solicitud de retiro pendiente por ${retiro_pendiente.monto_usd:.2f}."
        elif deuda_apelaciones > 0:
            puede_retirar = False
            motivo_bloqueo = f"Tienes un descuento pendiente por apelación de -${deuda_apelaciones:.2f} USD que se descontará de tus próximas carreras."
        elif saldo_disponible < MONTO_MINIMO_RETIRO_USD:
            puede_retirar = False
            motivo_bloqueo = f"Saldo insuficiente. El mínimo de retiro es ${MONTO_MINIMO_RETIRO_USD:.2f} USD."

        ventana["puede_retirar"] = puede_retirar
        ventana["motivo_bloqueo"] = motivo_bloqueo
        ventana["monto_minimo_usd"] = MONTO_MINIMO_RETIRO_USD
        ventana["retiro_pendiente_activo"] = retiro_pendiente is not None

        # --- DIAGRAMA DE ACTIVIDAD DE LOS ÚLTIMOS 7 DÍAS (ALTOS Y BAJOS EN HORA VENEZUELA) ---
        dias_semana_es = ['Lun', 'Mar', 'Mié', 'Jue', 'Vie', 'Sáb', 'Dom']
        hoy_ve_date = ahora_ve.date()
        mapa_dias_7d = {}
        claves_ordenadas_7d = []
        for offset in range(6, -1, -1):
            d_obj = hoy_ve_date - timedelta(days=offset)
            k_iso = d_obj.isoformat()
            claves_ordenadas_7d.append(k_iso)
            mapa_dias_7d[k_iso] = {
                "fecha_iso": k_iso,
                "fecha_corta": d_obj.strftime("%d/%m"),
                "dia_corto": dias_semana_es[d_obj.weekday()],
                "es_hoy": (d_obj == hoy_ve_date),
                "viajes": 0,
                "ganancias_usd": 0.0,
            }

        for p in viajes_validos:
            dt_ref = p.fecha_culminacion or p.fecha_creacion
            if not dt_ref:
                continue
            fecha_p_ve = (dt_ref - timedelta(hours=4)).date().isoformat()
            if fecha_p_ve not in mapa_dias_7d:
                continue
            meta_p = p.datos_pago if isinstance(p.datos_pago, dict) else {}
            es_efec_p = es_metodo_efectivo(meta_p.get('metodo') or meta_p.get('metodo_pago'))
            bruto_p = float(p.total or 0.0)
            neto_p = float(p.neto_conductor_usd or 0.0)
            if neto_p <= 0 and bruto_p > 0:
                neto_p = round(bruto_p * (1.0 - (COMISION_PLATAFORMA_PCT / 100.0)), 2)
            ganancia_p = bruto_p if es_efec_p else neto_p
            prop_p = float(p.propina_usd or 0.0)

            mapa_dias_7d[fecha_p_ve]["viajes"] += 1
            mapa_dias_7d[fecha_p_ve]["ganancias_usd"] = round(
                mapa_dias_7d[fecha_p_ve]["ganancias_usd"] + ganancia_p + prop_p, 2
            )

        lista_dias_7d = [mapa_dias_7d[k] for k in claves_ordenadas_7d]
        total_viajes_7d = sum(d["viajes"] for d in lista_dias_7d)
        total_ganancias_7d = round(sum(d["ganancias_usd"] for d in lista_dias_7d), 2)
        dias_trabajados_7d = sum(1 for d in lista_dias_7d if d["viajes"] > 0)

        pico_viajes_obj = max(lista_dias_7d, key=lambda x: x["viajes"]) if lista_dias_7d else None
        pico_ganancias_obj = max(lista_dias_7d, key=lambda x: x["ganancias_usd"]) if lista_dias_7d else None

        actividad_semanal = {
            "dias": lista_dias_7d,
            "total_viajes_7d": total_viajes_7d,
            "total_ganancias_7d": total_ganancias_7d,
            "dias_trabajados_7d": dias_trabajados_7d,
            "dia_pico_viajes": (
                f"{pico_viajes_obj['dia_corto']} ({pico_viajes_obj['viajes']})"
                if pico_viajes_obj and pico_viajes_obj["viajes"] > 0
                else "Sin viajes"
            ),
            "dia_pico_ganancias": (
                f"{pico_ganancias_obj['dia_corto']} (${pico_ganancias_obj['ganancias_usd']:.2f})"
                if pico_ganancias_obj and pico_ganancias_obj["ganancias_usd"] > 0
                else "Sin ganancias"
            ),
        }

        return jsonify({
            "status": "success",
            "empresa": EMPRESA_RAZON_SOCIAL,
            "en_linea": bool(getattr(usuario, 'en_linea', True)),
            "actividad_semanal": actividad_semanal,
            "rif_empresa": EMPRESA_RIF,
            "comision_porcentaje": COMISION_PLATAFORMA_PCT,
            "tope_deuda_efectivo_usd": TOPE_DEUDA_EFECTIVO_USD,
            "bloqueado_efectivo": bloqueado_efectivo,
            "total_comisiones_efectivo_usd": round(total_comisiones_efectivo, 2),
            "tasa_bcv": tasa_bcv,
            "fuente_bcv": fuente_bcv,
            "fecha_tasa_bcv": ahora_ve.strftime("%d/%m/%Y"),
            "saldo_disponible_usd": saldo_disponible,
            "saldo_contable_usd": saldo_contable,
            "deuda_apelaciones_usd": deuda_apelaciones,
            "total_descuentos_apelacion_usd": round(total_descuentos_apelacion, 2),
            "saldo_disponible_ves": round(saldo_disponible * tasa_bcv, 2) if tasa_bcv > 0 else 0.0,
            "saldo_pendiente_retiro_usd": saldo_pendiente_retiro,
            "total_ganado_historico_usd": round(total_ganado_historico, 2),
            "total_ganado_semana_usd": round(total_ganado_semana, 2),
            "total_propinas_usd": round(total_propinas, 2),
            "total_comisiones_usd": round(total_comisiones, 2),
            "total_efectivo_cobrado_usd": round(total_efectivo_cobrado, 2),
            "estadisticas_reales": {
                "promedio_estrellas": promedio_estrellas,
                "total_resenas": len(califs),
                "viajes_completados": total_viajes_reales,
                **nivel_info
            },
            "datos_conductor": conductor_snap,
            "retiro": ventana,
            "historial": [_serializar_transaccion_wallet(tx) for tx in transacciones],
            "solicitudes_retiro": [{
                "id": r.id,
                "numero_recibo": r.numero_recibo,
                "monto_usd": round(float(r.monto_usd or 0.0), 2),
                "tasa_bcv": round(float(r.tasa_bcv or 0.0), 4),
                "monto_ves": round(float(r.monto_ves or 0.0), 2),
                "banco_pago": r.banco_pago,
                "cedula_pago": r.cedula_pago,
                "telefono_pago": r.telefono_pago,
                "estado": r.estado,
                "referencia_pago": r.referencia_pago or "",
                "nota_admin": r.nota_admin or "",
                "modo_simulacion": bool(r.modo_simulacion),
                "fecha_ve": utc_a_venezuela_str(r.created_at)
            } for r in retiros]
        }), 200
    except Exception as e:
        db.session.rollback()
        print("ERROR EN WALLET CONDUCTOR:\n", traceback.format_exc(), flush=True)
        return jsonify({"status": "error", "mensaje": str(e)}), 500


@app.route('/api/wallet/retiro', methods=['POST'])
def solicitar_retiro_conductor():
    try:
        datos = request.get_json() or {}
        raw_uid = datos.get('user_id') or datos.get('conductor_id')
        if not raw_uid:
            return jsonify({"status": "error", "exito": False, "mensaje": "ID de conductor requerido"}), 400

        user_id = int(raw_uid)
        usuario = _get_by_id(Usuario, user_id)
        if not usuario:
            return jsonify({"status": "error", "exito": False, "mensaje": "Conductor no encontrado"}), 404
        if getattr(usuario, 'cuenta_suspendida', False):
            return jsonify({
                "status": "error",
                "exito": False,
                "codigo": "CUENTA_SUSPENDIDA",
                "mensaje": f"Tu cuenta está suspendida: {usuario.motivo_suspension or 'Contacta a soporte Jaydi.'}"
            }), 403

        ventana = obtener_estado_ventana_retiro()
        if not ventana["en_ventana_retiro"]:
            return jsonify({
                "status": "error",
                "exito": False,
                "mensaje": f"Fuera de horario. Los retiros solo se permiten los sábados de 6:00 PM a 11:59 PM hora Venezuela. Próxima apertura: {ventana['proxima_ventana']}."
            }), 403

        conductor_snap = _obtener_snapshot_conductor(user_id)
        if not conductor_snap["pago_movil_completo"]:
            return jsonify({
                "status": "error",
                "exito": False,
                "mensaje": "Debes registrar tus datos completos de Pago Móvil (banco, cédula y teléfono) antes de solicitar un retiro."
            }), 400

        pendiente = SolicitudRetiro.query.filter_by(conductor_user_id=user_id, estado='pendiente').first()
        if pendiente:
            return jsonify({
                "status": "error",
                "exito": False,
                "mensaje": f"Ya tienes un retiro pendiente (#{pendiente.numero_recibo}) por ${pendiente.monto_usd:.2f}."
            }), 409

        _sincronizar_historial_previo_usuario(user_id, rol='conductor')
        saldo_actual = _recalcular_saldo_conductor(user_id)

        monto_solicitado_raw = datos.get('monto_usd')
        if monto_solicitado_raw is None or str(monto_solicitado_raw).strip() == '':
            monto_usd = saldo_actual
        else:
            try:
                monto_usd = round(float(monto_solicitado_raw), 2)
            except (ValueError, TypeError):
                return jsonify({"status": "error", "exito": False, "mensaje": "Monto de retiro inválido"}), 400

        if monto_usd < MONTO_MINIMO_RETIRO_USD:
            return jsonify({
                "status": "error",
                "exito": False,
                "mensaje": f"El monto mínimo de retiro es ${MONTO_MINIMO_RETIRO_USD:.2f} USD."
            }), 400

        if monto_usd > saldo_actual:
            return jsonify({
                "status": "error",
                "exito": False,
                "mensaje": f"Saldo insuficiente. Disponible actual: ${saldo_actual:.2f} USD."
            }), 400

        tasa_bcv, _ = obtener_tasa_bcv_actual()
        monto_ves = round(monto_usd * tasa_bcv, 2) if tasa_bcv > 0 else 0.0
        ahora_utc = datetime.utcnow()
        fecha_ve = utc_a_venezuela_str(ahora_utc)
        fecha_solo_dia = utc_a_venezuela_str(ahora_utc, "%d/%m/%Y")
        num_recibo = f"JAYDI-RET-{user_id}-{uuid.uuid4().hex[:6].upper()}"

        nueva_solicitud = SolicitudRetiro(
            conductor_user_id=user_id,
            monto_usd=monto_usd,
            tasa_bcv=tasa_bcv,
            monto_ves=monto_ves,
            banco_pago=conductor_snap["banco_pago"],
            cedula_pago=conductor_snap["cedula_pago"],
            telefono_pago=conductor_snap["telefono_pago"],
            conductor_nombre_completo=conductor_snap["nombre_completo"],
            conductor_cedula=conductor_snap["cedula"],
            estado='pendiente',
            numero_recibo=num_recibo,
            modo_simulacion=True,
            created_at=ahora_utc
        )
        db.session.add(nueva_solicitud)
        db.session.flush()

        recibo_retiro = {
            "tipo_documento": "COMPROBANTE DE SOLICITUD DE RETIRO (PAGO MÓVIL)",
            "numero_recibo": num_recibo,
            "empresa": EMPRESA_RAZON_SOCIAL,
            "rif_empresa": EMPRESA_RIF,
            "retiro_id": nueva_solicitud.id,
            "fecha_hora_ve": fecha_ve,
            "fecha_tasa_bcv": fecha_solo_dia,
            "tasa_bcv": tasa_bcv,
            "metodo_pago": "Pago Móvil",
            "conductor": conductor_snap,
            "banco_destino": conductor_snap["banco_pago"],
            "cedula_destino": conductor_snap["cedula_pago"],
            "telefono_destino": conductor_snap["telefono_pago"],
            "monto_bruto_usd": monto_usd,
            "comision_porcentaje": 0.0,
            "comision_usd": 0.0,
            "monto_neto_usd": monto_usd,
            "monto_bruto_ves": monto_ves,
            "comision_ves": 0.0,
            "monto_neto_ves": monto_ves,
            "estado": "PENDIENTE DE LIQUIDACIÓN",
            "nota_contable": "Solicitud registrada en ventana oficial de retiro (Sábado 6:00 PM - 11:59 PM). Liquidación vía Pago Móvil."
        }

        tx_retiro = WalletTransaccion(
            user_id=user_id,
            rol_cuenta='conductor',
            retiro_id=nueva_solicitud.id,
            contraparte_nombre=EMPRESA_RAZON_SOCIAL,
            tipo='retiro',
            es_efectivo=False,
            afecta_saldo=True,
            monto_bruto_usd=monto_usd,
            comision_porcentaje=0.0,
            comision_usd=0.0,
            monto_neto_usd=-monto_usd,
            tasa_bcv=tasa_bcv,
            monto_bruto_ves=monto_ves,
            comision_ves=0.0,
            monto_neto_ves=-monto_ves,
            metodo_pago=f"Pago Móvil ({conductor_snap['banco_pago']})",
            numero_recibo=num_recibo,
            descripcion=f"Retiro Pago Móvil a {conductor_snap['banco_pago']} ({conductor_snap['telefono_pago']})",
            estado='pendiente',
            datos_recibo=recibo_retiro,
            created_at=ahora_utc
        )
        db.session.add(tx_retiro)

        nuevo_saldo = _recalcular_saldo_conductor(user_id)
        db.session.commit()

        return jsonify({
            "status": "success",
            "exito": True,
            "mensaje": f"Solicitud de retiro por ${monto_usd:.2f} (Bs. {monto_ves:,.2f}) registrada correctamente.",
            "nuevo_saldo_usd": nuevo_saldo,
            "retiro": {
                "id": nueva_solicitud.id,
                "numero_recibo": num_recibo,
                "monto_usd": monto_usd,
                "tasa_bcv": tasa_bcv,
                "monto_ves": monto_ves,
                "estado": nueva_solicitud.estado,
                "fecha_ve": fecha_ve,
                "recibo_pdf": recibo_retiro
            }
        }), 201
    except Exception as e:
        db.session.rollback()
        print("ERROR EN SOLICITAR RETIRO:\n", traceback.format_exc(), flush=True)
        return jsonify({"status": "error", "exito": False, "mensaje": str(e)}), 500


@app.route('/api/rides/propina', methods=['POST'])
def agregar_propina_carrera():
    try:
        datos = request.get_json() or {}
        pedido_id = datos.get('pedido_id')
        propina_usd = datos.get('propina_usd') or datos.get('monto_usd')
        metodo_pago = str(datos.get('metodo_pago') or 'Pago Móvil').strip()
        usuario_id = datos.get('usuario_id')

        if not pedido_id or propina_usd is None:
            return jsonify({"status": "error", "exito": False, "mensaje": "Falta pedido_id o monto de propina"}), 400

        try:
            monto = round(float(propina_usd), 2)
        except (ValueError, TypeError):
            return jsonify({"status": "error", "exito": False, "mensaje": "Monto de propina inválido"}), 400

        if monto <= 0 or monto > 500:
            return jsonify({"status": "error", "exito": False, "mensaje": "La propina debe ser mayor a $0.00 y menor a $500.00"}), 400

        pedido = _get_by_id(Pedido, pedido_id)
        if not pedido:
            return jsonify({"status": "error", "exito": False, "mensaje": "Viaje no encontrado"}), 404

        if usuario_id and int(usuario_id) != int(pedido.id_usuario):
            return jsonify({"status": "error", "exito": False, "mensaje": "No autorizado para agregar propina a este viaje"}), 403

        if pedido.estado != 'entregado':
            return jsonify({"status": "error", "exito": False, "mensaje": "Solo puedes agregar propina a carreras finalizadas"}), 400

        ok, msg, tx_drv = _registrar_propina_en_ledger(pedido, monto, metodo_pago_propina=metodo_pago)
        if not ok:
            return jsonify({"status": "error", "exito": False, "mensaje": msg}), 409

        nuevo_saldo = _recalcular_saldo_conductor(pedido.repartidor_id)
        db.session.commit()

        socketio.emit('propina_recibida', {
            'pedido_id': pedido.id,
            'repartidor_id': pedido.repartidor_id,
            'propina_usd': monto,
            'nuevo_saldo_usd': nuevo_saldo,
            'numero_recibo': tx_drv.numero_recibo if tx_drv else ''
        })

        conductor_u = _get_by_id(Usuario, pedido.repartidor_id)
        if conductor_u:
            _enviar_push_a_usuario(
                conductor_u,
                titulo="🎁 ¡Recibiste una propina!",
                cuerpo=f"Se acreditaron ${monto:.2f} (100%) a tu monedero por el viaje #{pedido.id}.",
                tipo="propina_recibida",
                data_extra={'pedido_id': pedido.id, 'propina_usd': f"{monto:.2f}"},
            )

        return jsonify({
            "status": "success",
            "exito": True,
            "mensaje": f"¡Gracias! Propina de ${monto:.2f} sumada al monedero del conductor.",
            "propina_usd": monto,
            "nuevo_saldo_conductor_usd": nuevo_saldo,
            "transaccion": _serializar_transaccion_wallet(tx_drv) if tx_drv else {}
        }), 200
    except IntegrityError:
        db.session.rollback()
        return jsonify({"status": "error", "exito": False, "mensaje": "Esta carrera ya tiene una propina registrada"}), 409
    except Exception as e:
        db.session.rollback()
        print("ERROR AGREGANDO PROPINA:\n", traceback.format_exc(), flush=True)
        return jsonify({"status": "error", "exito": False, "mensaje": str(e)}), 500


@app.route('/api/wallet/cliente/<int:user_id>', methods=['GET'])
def obtener_historial_pagos_cliente(user_id):
    try:
        usuario = _get_by_id(Usuario, user_id)
        if not usuario:
            return jsonify({"status": "error", "mensaje": "Usuario no encontrado"}), 404

        _sincronizar_historial_previo_usuario(user_id, rol='cliente')

        tasa_bcv, fuente_bcv = obtener_tasa_bcv_actual()
        transacciones = WalletTransaccion.query.filter_by(
            user_id=user_id,
            rol_cuenta='cliente'
        ).order_by(WalletTransaccion.created_at.desc()).limit(100).all()

        total_carreras_usd = 0.0
        total_propinas_usd = 0.0
        total_ves_historico = 0.0

        for tx in transacciones:
            if tx.tipo == 'pago_carrera_cliente':
                total_carreras_usd += float(tx.monto_bruto_usd or 0.0)
            elif tx.tipo == 'propina_enviada_cliente':
                total_propinas_usd += float(tx.monto_bruto_usd or 0.0)
            total_ves_historico += float(tx.monto_neto_ves or 0.0)

        total_gastado_usd = round(total_carreras_usd + total_propinas_usd, 2)

        return jsonify({
            "status": "success",
            "cliente_nombre": f"{usuario.nombre} {usuario.apellido or ''}".strip(),
            "tasa_bcv": tasa_bcv,
            "fuente_bcv": fuente_bcv,
            "fecha_tasa_bcv": ahora_venezuela().strftime("%d/%m/%Y"),
            "resumen": {
                "total_gastado_usd": total_gastado_usd,
                "total_gastado_ves_actual": round(total_gastado_usd * tasa_bcv, 2) if tasa_bcv > 0 else round(total_ves_historico, 2),
                "total_carreras_usd": round(total_carreras_usd, 2),
                "total_propinas_usd": round(total_propinas_usd, 2),
                "cantidad_operaciones": len(transacciones)
            },
            "historial": [_serializar_transaccion_wallet(tx) for tx in transacciones]
        }), 200
    except Exception as e:
        db.session.rollback()
        print("ERROR EN HISTORIAL PAGOS CLIENTE:\n", traceback.format_exc(), flush=True)
        return jsonify({"status": "error", "mensaje": str(e)}), 500


@app.route('/api/wallet/recibo/<string:numero_recibo>', methods=['GET'])
def obtener_recibo_wallet_por_numero(numero_recibo):
    tx = WalletTransaccion.query.filter_by(numero_recibo=numero_recibo).first()
    if not tx:
        return jsonify({"status": "error", "mensaje": "Recibo no encontrado"}), 404
    return jsonify({"status": "success", "transaccion": _serializar_transaccion_wallet(tx)}), 200


# --- ENDPOINTS ADMIN PARA GESTIONAR RETIROS DE CONDUCTORES ---

@app.route('/api/admin/retiros', methods=['GET'])
def admin_listar_retiros():
    try:
        estado = request.args.get('estado', '').strip().lower()
        query = SolicitudRetiro.query
        if estado in ('pendiente', 'pagado', 'rechazado'):
            query = query.filter_by(estado=estado)
        retiros = query.order_by(SolicitudRetiro.created_at.desc()).limit(100).all()

        return jsonify([{
            "id": r.id,
            "numero_recibo": r.numero_recibo,
            "conductor_user_id": r.conductor_user_id,
            "conductor_nombre": r.conductor_nombre_completo or "",
            "conductor_cedula": r.conductor_cedula or "",
            "monto_usd": round(float(r.monto_usd or 0.0), 2),
            "tasa_bcv": round(float(r.tasa_bcv or 0.0), 4),
            "monto_ves": round(float(r.monto_ves or 0.0), 2),
            "banco_pago": r.banco_pago,
            "cedula_pago": r.cedula_pago,
            "telefono_pago": r.telefono_pago,
            "estado": r.estado,
            "referencia_pago": r.referencia_pago or "",
            "nota_admin": r.nota_admin or "",
            "modo_simulacion": bool(r.modo_simulacion),
            "fecha_ve": utc_a_venezuela_str(r.created_at),
            "procesado_ve": utc_a_venezuela_str(r.procesado_at) if r.procesado_at else ""
        } for r in retiros]), 200
    except Exception as e:
        return jsonify({"status": "error", "mensaje": str(e)}), 500


@app.route('/api/admin/retiros/<int:retiro_id>/aprobar', methods=['POST'])
def admin_aprobar_retiro(retiro_id):
    try:
        datos = request.get_json(silent=True) or {}
        retiro = _get_by_id(SolicitudRetiro, retiro_id)
        if not retiro:
            return jsonify({"status": "error", "mensaje": "Retiro no encontrado"}), 404
        if retiro.estado != 'pendiente':
            return jsonify({"status": "error", "mensaje": f"El retiro ya está en estado {retiro.estado}"}), 400

        referencia = str(datos.get('referencia_pago') or f"SIM-{random.randint(100000, 999999)}").strip()
        retiro.estado = 'pagado'
        retiro.referencia_pago = referencia
        retiro.nota_admin = str(datos.get('nota_admin') or 'Liquidado vía Pago Móvil').strip()
        retiro.procesado_at = datetime.utcnow()

        tx = WalletTransaccion.query.filter_by(retiro_id=retiro.id, tipo='retiro').first()
        if tx:
            tx.estado = 'pagado'
            recibo_actualizado = dict(tx.datos_recibo or {})
            recibo_actualizado["estado"] = "PAGADO"
            recibo_actualizado["referencia_pago"] = referencia
            tx.datos_recibo = recibo_actualizado

        db.session.commit()
        return jsonify({"status": "success", "mensaje": "Retiro marcado como pagado", "referencia_pago": referencia}), 200
    except Exception as e:
        db.session.rollback()
        return jsonify({"status": "error", "mensaje": str(e)}), 500


@app.route('/api/admin/retiros/<int:retiro_id>/rechazar', methods=['POST'])
def admin_rechazar_retiro(retiro_id):
    try:
        datos = request.get_json(silent=True) or {}
        retiro = _get_by_id(SolicitudRetiro, retiro_id)
        if not retiro:
            return jsonify({"status": "error", "mensaje": "Retiro no encontrado"}), 404
        if retiro.estado != 'pendiente':
            return jsonify({"status": "error", "mensaje": f"El retiro ya está en estado {retiro.estado}"}), 400

        motivo = str(datos.get('nota_admin') or 'Datos bancarios rechazados; fondos devueltos al monedero.').strip()
        retiro.estado = 'rechazado'
        retiro.nota_admin = motivo
        retiro.procesado_at = datetime.utcnow()

        tx = WalletTransaccion.query.filter_by(retiro_id=retiro.id, tipo='retiro').first()
        if tx:
            tx.estado = 'rechazado'
            recibo_actualizado = dict(tx.datos_recibo or {})
            recibo_actualizado["estado"] = "RECHAZADO (REVERTIDO)"
            recibo_actualizado["nota_contable"] = motivo
            tx.datos_recibo = recibo_actualizado

        nuevo_saldo = _recalcular_saldo_conductor(retiro.conductor_user_id)
        db.session.commit()
        return jsonify({
            "status": "success",
            "mensaje": "Retiro rechazado y fondos restaurados al monedero",
            "nuevo_saldo_usd": nuevo_saldo
        }), 200
    except Exception as e:
        db.session.rollback()
        return jsonify({"status": "error", "mensaje": str(e)}), 500


# --- ENDPOINTS: REGISTRO Y VALIDACIÓN DE CONDUCTORES (MOTO / CARRO + CASCOS EN AWS S3) ---

@app.route('/api/drivers/register', methods=['POST'])
def registrar_conductor_s3():
    try:
        user_id_raw = request.form.get('user_id')
        if not user_id_raw:
            return jsonify({"status": "error", "mensaje": "Falta el ID de usuario"}), 400

        try:
            user_id = int(user_id_raw)
        except ValueError:
            return jsonify({"status": "error", "mensaje": "El formato del ID de usuario es inválido"}), 400

        usuario = _get_by_id(Usuario, user_id)
        if not usuario:
            return jsonify({"status": "error", "mensaje": "Usuario principal no encontrado"}), 404

        acepto_tc_cond = _parsear_bool_estricto(
            request.form.get('acepto_terminos_conductor')
            if 'acepto_terminos_conductor' in request.form
            else request.form.get('acepto_terminos')
        )
        tc_cond_version = str(request.form.get('terminos_version') or TERMINOS_VERSION_ACTUAL).strip()[:20]
        if acepto_tc_cond is False or (JAYDI_STRICT_COMPLIANCE and acepto_tc_cond is not True):
            return jsonify({
                "status": "error",
                "codigo": "TERMINOS_CONDUCTOR_NO_ACEPTADOS",
                "mensaje": "Debes leer hasta el final y aceptar los Términos y Condiciones para Conductores Independientes antes de continuar."
            }), 400

        conductor_existente = Conductor.query.filter_by(user_id=user_id).first()

        tipo_vehiculo_enviado = request.form.get('tipo_vehiculo')
        es_cliente_nuevo = tipo_vehiculo_enviado is not None and str(tipo_vehiculo_enviado).strip() != ''
        tipo_vehiculo = _normalizar_tipo_vehiculo(tipo_vehiculo_enviado, default='moto')
        placa_vehiculo = str(request.form.get('placa_vehiculo') or '').strip().upper()[:20]
        modelo_carro_in = str(request.form.get('modelo_carro') or request.form.get('modelo_vehiculo') or '').strip()[:80]
        color_carro_in = str(request.form.get('color_carro') or request.form.get('color_vehiculo') or '').strip()[:40]
        obs_carro_in = str(request.form.get('estado_carro_observaciones') or '').strip()

        es_segundo_vehiculo = conductor_existente is not None and (
            (tipo_vehiculo == 'carro' and conductor_existente.moto_aprobada)
            or (tipo_vehiculo == 'moto' and conductor_existente.carro_aprobado)
        )
        archivos_obligatorios = (
            ['licencia', 'seguro', 'carnet_circulacion']
            if es_segundo_vehiculo
            else ['cert_medico', 'licencia', 'cedula_img', 'seguro', 'carnet_circulacion']
        )
        for doc in archivos_obligatorios:
            if doc not in request.files or request.files[doc].filename == '':
                return jsonify({"status": "error", "mensaje": f"Falta el documento obligatorio del vehículo: {doc}"}), 400

        tipo_casco = str(request.form.get('tipo_casco') or '').strip()
        cascos_buen_estado_raw = str(request.form.get('cascos_buen_estado') or '').strip().lower()
        cascos_buen_estado = cascos_buen_estado_raw in ('true', '1', 'si', 'sí', 'yes')

        casco_cond_file = request.files.get('casco_conductor')
        casco_pas_file = request.files.get('casco_pasajero')

        if tipo_vehiculo == 'moto' and es_cliente_nuevo:
            if not casco_cond_file or casco_cond_file.filename == '':
                return jsonify({"status": "error", "mensaje": "Debes adjuntar la foto del casco del conductor"}), 400
            if not casco_pas_file or casco_pas_file.filename == '':
                return jsonify({"status": "error", "mensaje": "Debes adjuntar la foto del casco del pasajero"}), 400
            if not cascos_buen_estado:
                return jsonify({"status": "error", "mensaje": "Debes confirmar que ambos cascos están en buenas condiciones"}), 400
            if tipo_casco not in ('Semi-integral', 'Integral'):
                tipo_casco = 'Integral'

        keys = {}
        for doc in ['cert_medico', 'licencia', 'cedula_img', 'seguro', 'carnet_circulacion']:
            if doc in request.files and request.files[doc].filename != '':
                file_obj = request.files[doc]
                s3_key = upload_document_to_s3(file_obj, file_obj.filename)
                if not s3_key:
                    return jsonify({"status": "error", "mensaje": f"Error subiendo {doc} a la nube AWS S3"}), 500
                keys[doc] = s3_key

        video_obj = request.files.get('video_vehiculo') or request.files.get('videoVehiculo')
        if not video_obj or video_obj.filename == '':
            return jsonify({"status": "error", "mensaje": "Falta el video de inspección del estado del vehículo"}), 400

        video_s3_key = upload_document_to_s3(video_obj, video_obj.filename)
        if not video_s3_key:
            return jsonify({"status": "error", "mensaje": "Error subiendo el video a AWS S3"}), 500

        casco_conductor_s3_key = None
        casco_pasajero_s3_key = None
        if tipo_vehiculo == 'moto':
            if casco_cond_file and casco_cond_file.filename != '':
                casco_conductor_s3_key = upload_document_to_s3(casco_cond_file, casco_cond_file.filename)
                if not casco_conductor_s3_key:
                    return jsonify({"status": "error", "mensaje": "Error subiendo la foto del casco del conductor a AWS S3"}), 500
            if casco_pas_file and casco_pas_file.filename != '':
                casco_pasajero_s3_key = upload_document_to_s3(casco_pas_file, casco_pas_file.filename)
                if not casco_pasajero_s3_key:
                    return jsonify({"status": "error", "mensaje": "Error subiendo la foto del casco del pasajero a AWS S3"}), 500

        anio_vehiculo_raw = request.form.get('anio_vehiculo') or request.form.get('anioVehiculo')
        anio_vehiculo = int(anio_vehiculo_raw) if (anio_vehiculo_raw and str(anio_vehiculo_raw).isdigit()) else None

        if conductor_existente:
            conductor_existente.nombres = request.form.get('nombres') or conductor_existente.nombres
            conductor_existente.apellidos = request.form.get('apellidos') or conductor_existente.apellidos
            conductor_existente.cedula_texto = request.form.get('cedula_texto') or conductor_existente.cedula_texto
            conductor_existente.telefono = request.form.get('telefono') or conductor_existente.telefono
            conductor_existente.direccion = request.form.get('direccion') or conductor_existente.direccion
            if keys.get('cert_medico'):
                conductor_existente.cert_medico_key = keys['cert_medico']
            if keys.get('cedula_img'):
                conductor_existente.cedula_img_key = keys['cedula_img']

            if tipo_vehiculo == 'carro':
                if keys.get('licencia'):
                    conductor_existente.licencia_carro_key = keys['licencia']
                if keys.get('seguro'):
                    conductor_existente.seguro_carro_key = keys['seguro']
                if keys.get('carnet_circulacion'):
                    conductor_existente.carnet_circulacion_carro_key = keys['carnet_circulacion']
                conductor_existente.video_carro_key = video_s3_key
                conductor_existente.anio_carro = anio_vehiculo or conductor_existente.anio_carro
                if modelo_carro_in:
                    conductor_existente.modelo_carro = modelo_carro_in
                if color_carro_in:
                    conductor_existente.color_carro = color_carro_in
                if obs_carro_in:
                    conductor_existente.estado_carro_observaciones = obs_carro_in
                if placa_vehiculo:
                    conductor_existente.placa_carro = placa_vehiculo
                conductor_existente.carro_aprobado = False
                conductor_existente.carro_pendiente = True
                if not conductor_existente.moto_aprobada:
                    conductor_existente.tipo_vehiculo = 'carro'
                    conductor_existente.anio_vehiculo = anio_vehiculo or conductor_existente.anio_vehiculo
                    if keys.get('licencia'):
                        conductor_existente.licencia_key = keys['licencia']
                    if keys.get('seguro'):
                        conductor_existente.seguro_key = keys['seguro']
                    if keys.get('carnet_circulacion'):
                        conductor_existente.carnet_circulacion_key = keys['carnet_circulacion']
                    conductor_existente.video_vehiculo_key = video_s3_key
            else:
                conductor_existente.anio_vehiculo = anio_vehiculo or conductor_existente.anio_vehiculo
                if keys.get('licencia'):
                    conductor_existente.licencia_key = keys['licencia']
                if keys.get('seguro'):
                    conductor_existente.seguro_key = keys['seguro']
                if keys.get('carnet_circulacion'):
                    conductor_existente.carnet_circulacion_key = keys['carnet_circulacion']
                conductor_existente.video_vehiculo_key = video_s3_key
                if placa_vehiculo:
                    conductor_existente.placa_moto = placa_vehiculo
                if casco_conductor_s3_key:
                    conductor_existente.casco_conductor_key = casco_conductor_s3_key
                if casco_pasajero_s3_key:
                    conductor_existente.casco_pasajero_key = casco_pasajero_s3_key
                if tipo_casco:
                    conductor_existente.tipo_casco = tipo_casco
                conductor_existente.cascos_buen_estado = cascos_buen_estado
                conductor_existente.moto_aprobada = False
                conductor_existente.moto_pendiente = True

            if acepto_tc_cond is True:
                conductor_existente.acepto_terminos_conductor = True
                conductor_existente.terminos_conductor_version = tc_cond_version
                conductor_existente.terminos_conductor_aceptados_at = datetime.utcnow()

            if not (conductor_existente.moto_aprobada or conductor_existente.carro_aprobado):
                conductor_existente.estado = 'pending'
        else:
            nuevo_conductor = Conductor(
                user_id=user_id,
                nombres=request.form.get('nombres'),
                apellidos=request.form.get('apellidos'),
                cedula_texto=request.form.get('cedula_texto'),
                telefono=request.form.get('telefono'),
                direccion=request.form.get('direccion'),
                anio_vehiculo=anio_vehiculo,
                cert_medico_key=keys['cert_medico'],
                licencia_key=keys['licencia'],
                cedula_img_key=keys['cedula_img'],
                seguro_key=keys['seguro'],
                carnet_circulacion_key=keys['carnet_circulacion'],
                video_vehiculo_key=video_s3_key,
                licencia_carro_key=keys['licencia'] if tipo_vehiculo == 'carro' else None,
                seguro_carro_key=keys['seguro'] if tipo_vehiculo == 'carro' else None,
                carnet_circulacion_carro_key=keys['carnet_circulacion'] if tipo_vehiculo == 'carro' else None,
                video_carro_key=video_s3_key if tipo_vehiculo == 'carro' else None,
                anio_carro=anio_vehiculo if tipo_vehiculo == 'carro' else None,
                modelo_carro=modelo_carro_in if tipo_vehiculo == 'carro' else None,
                color_carro=color_carro_in if tipo_vehiculo == 'carro' else None,
                estado_carro_observaciones=obs_carro_in if tipo_vehiculo == 'carro' else None,
                tipo_vehiculo=tipo_vehiculo,
                vehiculo_activo=tipo_vehiculo,
                placa_moto=placa_vehiculo if tipo_vehiculo == 'moto' else None,
                placa_carro=placa_vehiculo if tipo_vehiculo == 'carro' else None,
                moto_aprobada=False,
                carro_aprobado=False,
                moto_pendiente=(tipo_vehiculo == 'moto'),
                carro_pendiente=(tipo_vehiculo == 'carro'),
                tipo_casco=tipo_casco if tipo_vehiculo == 'moto' else None,
                cascos_buen_estado=cascos_buen_estado if tipo_vehiculo == 'moto' else False,
                casco_conductor_key=casco_conductor_s3_key,
                casco_pasajero_key=casco_pasajero_s3_key,
                acepto_terminos_conductor=bool(acepto_tc_cond is True),
                terminos_conductor_version=tc_cond_version if acepto_tc_cond is True else None,
                terminos_conductor_aceptados_at=datetime.utcnow() if acepto_tc_cond is True else None,
                estado='pending'
            )
            db.session.add(nuevo_conductor)

        usuario.rol = 'repartidor_s3'
        if not usuario.vehiculo:
            usuario.vehiculo = 'Carro' if tipo_vehiculo == 'carro' else 'Moto'
        if placa_vehiculo and not usuario.placa:
            usuario.placa = placa_vehiculo

        db.session.commit()
        return jsonify({
            "status": "success",
            "mensaje": f"Solicitud de {tipo_vehiculo.capitalize()} enviada y archivos seguros en AWS S3"
        }), 201

    except Exception as e:
        db.session.rollback()
        print("ERROR EN REGISTRO CONDUCTOR:\n", traceback.format_exc(), flush=True)
        return jsonify({"status": "error", "mensaje": str(e)}), 500


@app.route('/api/drivers/payment_info', methods=['POST'])
def guardar_datos_pago_conductor():
    try:
        datos = request.get_json()
        if not datos:
            return jsonify({"status": "error", "mensaje": "Sin datos JSON"}), 400

        user_id = datos.get('user_id')
        banco = datos.get('banco')
        cedula = datos.get('cedula')
        telefono = datos.get('telefono')

        if not all([user_id, banco, cedula, telefono]):
            return jsonify({"status": "error", "mensaje": "Faltan datos bancarios"}), 400

        conductor = Conductor.query.filter_by(user_id=user_id).first()
        if not conductor:
            return jsonify({"status": "error", "mensaje": "Conductor no encontrado"}), 404

        conductor.banco_pago = banco
        conductor.cedula_pago = cedula
        conductor.telefono_pago = telefono
        db.session.commit()

        return jsonify({"status": "success", "mensaje": "Datos de pago actualizados en Neon"}), 200

    except Exception as e:
        db.session.rollback()
        print("ERROR EN DATOS PAGO CONDUCTOR:\n", traceback.format_exc(), flush=True)
        return jsonify({"status": "error", "mensaje": str(e)}), 500


@app.route('/api/drivers/payment_info/<int:user_id>', methods=['GET'])
def obtener_datos_pago_conductor(user_id):
    try:
        conductor = Conductor.query.filter_by(user_id=user_id).first()
        if not conductor:
            return jsonify({"status": "error", "mensaje": "Conductor no encontrado"}), 404

        return jsonify({
            "status": "success",
            "banco": conductor.banco_pago or "",
            "cedula": conductor.cedula_pago or "",
            "telefono": conductor.telefono_pago or ""
        }), 200
    except Exception as e:
        print("ERROR GET DATOS PAGO:\n", traceback.format_exc(), flush=True)
        return jsonify({"status": "error", "mensaje": str(e)}), 500


@app.route('/api/conductor/estado_linea', methods=['POST'])
def actualizar_estado_linea_conductor():
    """Alterna el estado En línea / Fuera de línea del conductor (controla Radar y Push FCM)."""
    try:
        datos = request.get_json() or {}
        raw_uid = datos.get('user_id') or datos.get('conductor_id')
        if not raw_uid or 'en_linea' not in datos:
            return jsonify({
                "status": "error",
                "exito": False,
                "mensaje": "Debes indicar user_id y en_linea (true/false)."
            }), 400

        usuario = _get_by_id(Usuario, raw_uid)
        if not usuario:
            return jsonify({"status": "error", "exito": False, "mensaje": "Conductor no encontrado"}), 404

        if getattr(usuario, 'cuenta_suspendida', False):
            return jsonify({
                "status": "error",
                "exito": False,
                "codigo": "CUENTA_SUSPENDIDA",
                "mensaje": f"Tu cuenta está suspendida: {usuario.motivo_suspension or 'Contacta a soporte Jaydi.'}"
            }), 403

        raw_val = datos.get('en_linea')
        if isinstance(raw_val, bool):
            nuevo_estado = raw_val
        else:
            nuevo_estado = str(raw_val).strip().lower() in ('true', '1', 'si', 'sí', 'yes', 'on')

        if not nuevo_estado:
            carrera_activa = _obtener_carrera_activa_conductor(usuario.id)
            if carrera_activa is not None:
                return jsonify({
                    "status": "error",
                    "exito": False,
                    "codigo": "CARRERA_EN_CURSO",
                    "carrera_activa_id": carrera_activa.id,
                    "en_linea": True,
                    "mensaje": f"Tienes la carrera #{carrera_activa.id} en curso. Finalízala o cancélala antes de pasar a Fuera de línea."
                }), 409

        if _coord_valida(datos.get('latitud'), datos.get('longitud')):
            usuario.latitud = float(datos.get('latitud'))
            usuario.longitud = float(datos.get('longitud'))
        if datos.get('radio_radar_km') is not None:
            usuario.radio_radar_km = _normalizar_radio_radar_km(datos.get('radio_radar_km'))

        usuario.en_linea = nuevo_estado
        usuario.ultima_conexion = datetime.utcnow()
        db.session.commit()

        return jsonify({
            "status": "success",
            "exito": True,
            "en_linea": bool(usuario.en_linea),
            "radio_radar_km": _normalizar_radio_radar_km(getattr(usuario, 'radio_radar_km', RADIO_RADAR_DEFAULT_KM)),
            "mensaje": (
                "Estás En línea. Recibirás carreras y notificaciones en tiempo real."
                if usuario.en_linea
                else "Estás Fuera de línea. No recibirás notificaciones ni carreras hasta volver a conectarte."
            )
        }), 200
    except Exception as e:
        db.session.rollback()
        print("ERROR EN /api/conductor/estado_linea:\n", traceback.format_exc(), flush=True)
        return jsonify({"status": "error", "exito": False, "mensaje": str(e)}), 500




@app.route('/api/conductor/preferencias_radar', methods=['POST'])
def actualizar_preferencias_radar_conductor():
    """Guarda el radio de cobertura preferido (3–10 km) y/o ubicación GPS pasiva del conductor."""
    try:
        datos = request.get_json(silent=True) or {}
        raw_uid = datos.get('user_id') or datos.get('conductor_id') or datos.get('repartidor_id')
        if not raw_uid:
            return jsonify({"status": "error", "exito": False, "mensaje": "Falta user_id"}), 400

        usuario = _get_by_id(Usuario, raw_uid)
        if not usuario:
            return jsonify({"status": "error", "exito": False, "mensaje": "Conductor no encontrado"}), 404

        if datos.get('radio_radar_km') is not None:
            usuario.radio_radar_km = _normalizar_radio_radar_km(datos.get('radio_radar_km'))

        if _coord_valida(datos.get('latitud'), datos.get('longitud')):
            usuario.latitud = float(datos.get('latitud'))
            usuario.longitud = float(datos.get('longitud'))

        usuario.ultima_conexion = datetime.utcnow()
        db.session.commit()

        return jsonify({
            "status": "success",
            "exito": True,
            "radio_radar_km": _normalizar_radio_radar_km(getattr(usuario, 'radio_radar_km', RADIO_RADAR_DEFAULT_KM)),
            "latitud": usuario.latitud,
            "longitud": usuario.longitud,
        }), 200
    except Exception as e:
        db.session.rollback()
        print("ERROR EN /api/conductor/preferencias_radar:\n", traceback.format_exc(), flush=True)
        return jsonify({"status": "error", "exito": False, "mensaje": str(e)}), 500


@app.route('/cambiar_vehiculo_activo', methods=['POST'])
def cambiar_vehiculo_activo():
    try:
        datos = request.get_json() or {}
        user_id = datos.get('user_id')
        nuevo_vehiculo = _normalizar_tipo_vehiculo(datos.get('vehiculo_activo'), default='')

        if not user_id or nuevo_vehiculo not in ('moto', 'carro'):
            return jsonify({
                "status": "error",
                "exito": False,
                "mensaje": "Debes indicar user_id y vehiculo_activo ('moto' o 'carro')"
            }), 400

        usuario = _get_by_id(Usuario, user_id)
        conductor = Conductor.query.filter_by(user_id=int(user_id)).first()
        if not usuario or not conductor:
            return jsonify({"status": "error", "exito": False, "mensaje": "Perfil de conductor no encontrado"}), 404

        veh_estado = _estado_vehiculos_conductor(conductor, usuario)

        if nuevo_vehiculo == 'carro' and not veh_estado["carro_aprobado"]:
            en_rev = bool(veh_estado.get("carro_pendiente"))
            return jsonify({
                "status": "error",
                "exito": False,
                "codigo": "CARRO_EN_REVISION" if en_rev else "CARRO_NO_REGISTRADO",
                "carro_pendiente": en_rev,
                "mensaje": (
                    "Los documentos y estado de tu Carro están en revisión por Administración. Te avisaremos al aprobarse."
                    if en_rev
                    else "Para cambiar a Carro debes registrar los papeles y video del estado de tu vehículo y esperar aprobación en el panel."
                )
            }), 403

        if nuevo_vehiculo == 'moto' and not veh_estado["moto_aprobada"]:
            en_rev = bool(veh_estado.get("moto_pendiente"))
            return jsonify({
                "status": "error",
                "exito": False,
                "codigo": "MOTO_EN_REVISION" if en_rev else "MOTO_NO_REGISTRADA",
                "moto_pendiente": en_rev,
                "mensaje": (
                    "Los documentos de tu Moto están en revisión por Administración."
                    if en_rev
                    else "No puedes cambiar a Moto hasta registrar y aprobar tu Moto y cascos."
                )
            }), 403

        conductor.vehiculo_activo = nuevo_vehiculo
        usuario.vehiculo = 'Carro' if nuevo_vehiculo == 'carro' else 'Moto'
        placa_activa = veh_estado["placa_carro"] if nuevo_vehiculo == 'carro' else veh_estado["placa_moto"]
        if placa_activa:
            usuario.placa = placa_activa

        db.session.commit()
        return jsonify({
            "status": "success",
            "exito": True,
            "vehiculo_activo": nuevo_vehiculo,
            "placa": placa_activa,
            "mensaje": f"Vehículo activo cambiado a {'Carro' if nuevo_vehiculo == 'carro' else 'Moto'}."
        }), 200
    except Exception as e:
        db.session.rollback()
        print("ERROR EN CAMBIAR VEHICULO ACTIVO:\n", traceback.format_exc(), flush=True)
        return jsonify({"status": "error", "exito": False, "mensaje": str(e)}), 500


# --- PANEL ADMIN MAESTRO (CONDUCTORES, CASCOS S3, APROBACIÓN MOTO/CARRO Y CHATS) ---

@app.route('/api/admin/conductores', methods=['GET'])
def obtener_todos_conductores():
    try:
        estado = (request.args.get('estado') or '').strip().lower()
        q_txt = (request.args.get('q') or '').strip().lower()
        paginated = str(request.args.get('paginated', '')).strip().lower() in ('1', 'true', 'yes')
        page = max(1, int(request.args.get('page', 1) or 1))
        per_page = min(100, max(5, int(request.args.get('per_page', 18) or 18)))

        q = Conductor.query
        if estado == 'pending':
            q = q.filter(
                or_(
                    Conductor.estado == 'pending',
                    Conductor.moto_pendiente.is_(True),
                    Conductor.carro_pendiente.is_(True)
                )
            )
        elif estado in ('approved', 'suspended'):
            q = q.filter_by(estado=estado)

        conductores = q.order_by(Conductor.id.desc()).all()

        filtrados = []
        for c in conductores:
            u = _get_by_id(Usuario, c.user_id)
            en_linea_u = bool(getattr(u, 'en_linea', True)) if u else False
            carrera_act = _obtener_carrera_activa_conductor(c.user_id) if u else None

            if estado == 'en_linea' and not (c.estado == 'approved' and en_linea_u and not (u and getattr(u, 'cuenta_suspendida', False))):
                continue
            if estado == 'en_carrera' and not carrera_act:
                continue

            if q_txt:
                blob = " ".join([
                    str(c.id), str(c.user_id), c.nombres or "", c.apellidos or "",
                    c.cedula_texto or "", c.telefono or "", c.direccion or "",
                    (u.email or "") if u else "", c.placa_moto or "", c.placa_carro or "",
                    getattr(c, 'modelo_carro', None) or "", getattr(c, 'color_carro', None) or ""
                ]).lower()
                if q_txt not in blob:
                    continue

            filtrados.append((c, u, carrera_act))

        total_items = len(filtrados)
        total_pages = max(1, math.ceil(total_items / per_page))
        page = min(page, total_pages)
        slice_items = filtrados[(page - 1) * per_page : page * per_page] if paginated else filtrados

        resultado = []
        for c, u, carrera_act in slice_items:
            veh_estado = _estado_vehiculos_conductor(c, u)
            califs_c = [
                int(p.calificacion_conductor)
                for p in Pedido.query.filter_by(repartidor_id=c.user_id, estado='entregado').all()
                if p.calificacion_conductor is not None
            ] if u else []
            prom_estrellas = round(sum(califs_c) / len(califs_c), 2) if califs_c else 5.0
            docs_carro = {
                "licencia_carro": get_presigned_url(getattr(c, 'licencia_carro_key', None)) if getattr(c, 'licencia_carro_key', None) else None,
                "seguro_carro": get_presigned_url(getattr(c, 'seguro_carro_key', None)) if getattr(c, 'seguro_carro_key', None) else None,
                "carnet_circulacion_carro": get_presigned_url(getattr(c, 'carnet_circulacion_carro_key', None)) if getattr(c, 'carnet_circulacion_carro_key', None) else None,
                "video_carro": get_presigned_url(getattr(c, 'video_carro_key', None)) if getattr(c, 'video_carro_key', None) else None,
            }
            resultado.append({
                "conductor_id": c.id,
                "user_id": c.user_id,
                "email": (u.email or "") if u else "",
                "nombres": c.nombres,
                "apellidos": c.apellidos,
                "cedula_texto": c.cedula_texto,
                "telefono": c.telefono,
                "direccion": c.direccion,
                "anio_vehiculo": c.anio_vehiculo,
                "anio_carro": getattr(c, 'anio_carro', None),
                "modelo_carro": (getattr(c, 'modelo_carro', None) or "").strip(),
                "color_carro": (getattr(c, 'color_carro', None) or "").strip(),
                "estado_carro_observaciones": (getattr(c, 'estado_carro_observaciones', None) or "").strip(),
                "estado": c.estado,
                "en_linea": bool(getattr(u, 'en_linea', True)) if u else False,
                "latitud": u.latitud if (u and _coord_valida(u.latitud, u.longitud)) else None,
                "longitud": u.longitud if (u and _coord_valida(u.latitud, u.longitud)) else None,
                "ultima_conexion_ve": utc_a_venezuela_str(u.ultima_conexion) if (u and u.ultima_conexion) else "",
                "carrera_activa_id": carrera_act.id if carrera_act else None,
                "promedio_estrellas": prom_estrellas,
                "total_calificaciones": len(califs_c),
                "tipo_vehiculo": c.tipo_vehiculo or "moto",
                "vehiculo_activo": veh_estado["vehiculo_activo"],
                "placa_moto": veh_estado["placa_moto"],
                "placa_carro": veh_estado["placa_carro"],
                "moto_aprobada": veh_estado["moto_aprobada"],
                "carro_aprobado": veh_estado["carro_aprobado"],
                "moto_pendiente": veh_estado["moto_pendiente"],
                "carro_pendiente": veh_estado["carro_pendiente"],
                "tipo_casco": (c.tipo_casco or "").strip(),
                "cascos_buen_estado": bool(c.cascos_buen_estado),
                "viajes_completados": u.viajes_completados if u else 0,
                "saldo_wallet_usd": _calcular_saldo_contable_conductor(c.user_id) if u else 0.0,
                "cuenta_suspendida": bool(getattr(u, 'cuenta_suspendida', False)) if u else False,
                "motivo_suspension": (u.motivo_suspension or "") if u else "",
                "banco_pago": (c.banco_pago or "").strip(),
                "cedula_pago": (c.cedula_pago or "").strip(),
                "telefono_pago": (c.telefono_pago or "").strip(),
                "acepto_terminos_conductor": bool(getattr(c, 'acepto_terminos_conductor', False)),
                "terminos_conductor_version": getattr(c, 'terminos_conductor_version', None) or "",
                "terminos_conductor_aceptados_at": utc_a_venezuela_str(c.terminos_conductor_aceptados_at) if getattr(c, 'terminos_conductor_aceptados_at', None) else "",
                "acepto_terminos_cliente": bool(getattr(u, 'acepto_terminos_cliente', False)) if u else False,
                "documentos": {
                    "cert_medico": get_presigned_url(c.cert_medico_key),
                    "licencia": get_presigned_url(c.licencia_key),
                    "cedula_img": get_presigned_url(c.cedula_img_key),
                    "seguro": get_presigned_url(c.seguro_key),
                    "carnet_circulacion": get_presigned_url(c.carnet_circulacion_key),
                    "video_vehiculo": get_presigned_url(c.video_vehiculo_key) if c.video_vehiculo_key else None,
                    "casco_conductor": get_presigned_url(c.casco_conductor_key) if c.casco_conductor_key else None,
                    "casco_pasajero": get_presigned_url(c.casco_pasajero_key) if c.casco_pasajero_key else None,
                },
                "documentos_carro": docs_carro,
            })

        if paginated:
            return jsonify({
                "status": "success",
                "items": resultado,
                "total": total_items,
                "page": page,
                "per_page": per_page,
                "total_pages": total_pages,
                "has_next": page < total_pages,
                "has_prev": page > 1,
            }), 200
        return jsonify(resultado), 200
    except Exception as e:
        return jsonify({"status": "error", "mensaje": str(e)}), 500


def _aplicar_aprobacion_vehiculo(conductor, vehiculo_objetivo=None):
    usuario = _get_by_id(Usuario, conductor.user_id)
    objetivo = str(vehiculo_objetivo or '').strip().lower()

    if objetivo == 'moto':
        conductor.moto_aprobada = True
        conductor.moto_pendiente = False
    elif objetivo == 'carro':
        conductor.carro_aprobado = True
        conductor.carro_pendiente = False
    else:
        aprobado_alguno = False
        if conductor.moto_pendiente:
            conductor.moto_aprobada = True
            conductor.moto_pendiente = False
            aprobado_alguno = True
        if conductor.carro_pendiente:
            conductor.carro_aprobado = True
            conductor.carro_pendiente = False
            aprobado_alguno = True
        if not aprobado_alguno:
            tipo_base = _normalizar_tipo_vehiculo(conductor.tipo_vehiculo or 'moto')
            if tipo_base == 'carro':
                conductor.carro_aprobado = True
                conductor.carro_pendiente = False
            else:
                conductor.moto_aprobada = True
                conductor.moto_pendiente = False

    conductor.estado = 'approved'
    veh_estado = _estado_vehiculos_conductor(conductor, usuario)
    conductor.vehiculo_activo = veh_estado["vehiculo_activo"]

    if usuario:
        usuario.verificado = True
        usuario.vehiculo = 'Carro' if conductor.vehiculo_activo == 'carro' else 'Moto'
        placa_activa = conductor.placa_carro if conductor.vehiculo_activo == 'carro' else conductor.placa_moto
        if placa_activa:
            usuario.placa = placa_activa


@app.route('/api/admin/aprobar_conductor/<int:conductor_id>', methods=['POST'])
def aprobar_conductor_s3(conductor_id):
    try:
        conductor = _get_by_id(Conductor, conductor_id)
        if not conductor:
            return jsonify({"error": "Conductor no encontrado"}), 404

        datos = request.get_json(silent=True) or {}
        _aplicar_aprobacion_vehiculo(conductor, datos.get('vehiculo'))

        db.session.commit()
        return jsonify({
            "status": "success",
            "mensaje": "Conductor aprobado para recibir carreras",
            "moto_aprobada": bool(conductor.moto_aprobada),
            "carro_aprobado": bool(conductor.carro_aprobado),
            "vehiculo_activo": conductor.vehiculo_activo
        }), 200
    except Exception as e:
        db.session.rollback()
        return jsonify({"error": str(e)}), 500


@app.route('/api/admin/aprobar_vehiculo/<int:conductor_id>/<string:vehiculo>', methods=['POST'])
def aprobar_vehiculo_individual(conductor_id, vehiculo):
    try:
        conductor = _get_by_id(Conductor, conductor_id)
        if not conductor:
            return jsonify({"error": "Conductor no encontrado"}), 404

        veh_norm = _normalizar_tipo_vehiculo(vehiculo, default='')
        if veh_norm not in ('moto', 'carro'):
            return jsonify({"error": "Vehículo inválido (usa 'moto' o 'carro')"}), 400

        _aplicar_aprobacion_vehiculo(conductor, veh_norm)
        db.session.commit()
        return jsonify({
            "status": "success",
            "mensaje": f"{'Carro' if veh_norm == 'carro' else 'Moto'} aprobado correctamente",
            "moto_aprobada": bool(conductor.moto_aprobada),
            "carro_aprobado": bool(conductor.carro_aprobado),
            "vehiculo_activo": conductor.vehiculo_activo
        }), 200
    except Exception as e:
        db.session.rollback()
        return jsonify({"error": str(e)}), 500


@app.route('/api/admin/revocar_vehiculo/<int:conductor_id>/<string:vehiculo>', methods=['POST'])
def revocar_vehiculo_individual(conductor_id, vehiculo):
    try:
        conductor = _get_by_id(Conductor, conductor_id)
        if not conductor:
            return jsonify({"error": "Conductor no encontrado"}), 404

        veh_norm = _normalizar_tipo_vehiculo(vehiculo, default='')
        if veh_norm not in ('moto', 'carro'):
            return jsonify({"error": "Vehículo inválido (usa 'moto' o 'carro')"}), 400

        if veh_norm == 'moto':
            conductor.moto_aprobada = False
            conductor.moto_pendiente = False
        else:
            conductor.carro_aprobado = False
            conductor.carro_pendiente = False

        usuario = _get_by_id(Usuario, conductor.user_id)
        if not conductor.moto_aprobada and not conductor.carro_aprobado:
            conductor.estado = 'suspended'
            if usuario:
                usuario.verificado = False
        else:
            conductor.vehiculo_activo = 'moto' if conductor.moto_aprobada else 'carro'
            if usuario:
                usuario.vehiculo = 'Moto' if conductor.vehiculo_activo == 'moto' else 'Carro'

        db.session.commit()
        return jsonify({
            "status": "success",
            "mensaje": f"Aprobación de {'Carro' if veh_norm == 'carro' else 'Moto'} revocada",
            "moto_aprobada": bool(conductor.moto_aprobada),
            "carro_aprobado": bool(conductor.carro_aprobado),
            "vehiculo_activo": conductor.vehiculo_activo
        }), 200
    except Exception as e:
        db.session.rollback()
        return jsonify({"error": str(e)}), 500


@app.route('/api/admin/suspender_conductor/<int:conductor_id>', methods=['POST'])
def suspender_conductor(conductor_id):
    try:
        conductor = _get_by_id(Conductor, conductor_id)
        if not conductor:
            return jsonify({"error": "Conductor no encontrado"}), 404

        conductor.estado = 'suspended'
        usuario = _get_by_id(Usuario, conductor.user_id)
        if usuario:
            usuario.verificado = False

        db.session.commit()
        return jsonify({"status": "success", "mensaje": "Conductor suspendido correctamente"}), 200
    except Exception as e:
        db.session.rollback()
        return jsonify({"error": str(e)}), 500


@app.route('/api/admin/conductor_chats/<int:user_id>', methods=['GET'])
def obtener_chats_conductor(user_id):
    try:
        pedidos = Pedido.query.filter_by(repartidor_id=user_id).order_by(Pedido.fecha_creacion.desc()).all()
        historial_completo = []

        for p in pedidos:
            mensajes = Mensaje.query.filter_by(pedido_id=p.id).order_by(Mensaje.fecha.asc()).all()
            cli = _get_by_id(Usuario, p.id_usuario)
            envio_info = _extraer_datos_envio_pedido(p)

            historial_completo.append({
                "es_envio": envio_info["es_envio"],
                "objeto_descripcion": envio_info["objeto_descripcion"],
                "foto_paquete_url": envio_info["foto_paquete_url"],
                "paquete_verificado_conductor": envio_info["paquete_verificado_conductor"],
                "paquete_verificado_at": envio_info["paquete_verificado_at"],
                "pedido_id": p.id,
                "fecha": p.fecha_creacion.strftime('%Y-%m-%d %H:%M') if p.fecha_creacion else "Desconocida",
                "cliente_id": p.id_usuario,
                "cliente_nombre": cli.nombre if cli else "Cliente",
                "destino": p.direccion_entrega,
                "estado_carrera": p.estado,
                "total_usd": p.total,
                "propina_usd": round(float(p.propina_usd or 0.0), 2),
                "comision_usd": round(float(p.comision_usd or 0.0), 2),
                "neto_conductor_usd": round(float(p.neto_conductor_usd or 0.0), 2),
                "hubo_chat": len(mensajes) > 0,
                "razon_cancelacion": p.razon_cancelacion or "",
                "calificacion_conductor": p.calificacion_conductor,
                "resena_conductor": p.resena_conductor or "",
                "calificacion_cliente": p.calificacion_cliente,
                "resena_cliente": p.resena_cliente or "",
                "mensajes": [_serializar_mensaje_chat(m, formato_flutter=False) for m in mensajes]
            })

        return jsonify(historial_completo), 200
    except Exception as e:
        return jsonify({"status": "error", "mensaje": str(e)}), 500


# --- RUTAS DE NAVEGACIÓN Y ARCHIVOS ---

@app.route('/')
def index():
    return jsonify({
        "status": "online",
        "fcm_push_activo": FCM_ACTIVO,
        "terminos_version_vigente": TERMINOS_VERSION_ACTUAL,
        "strict_compliance_activo": JAYDI_STRICT_COMPLIANCE,
        "mensaje": "Servidor Único Jaydi (Express + Delivery + Rides Moto/Carro + Envíos S3 + Legal v1.1 + FCM Push + BNC SNP + Wallet Ledger) funcionando 24/7"
    })


@app.route('/uploads/documentos/user_<int:user_id>/<filename>')
def ver_archivo(user_id, filename):
    directorio_usuario = os.path.join(UPLOAD_FOLDER, f"user_{user_id}")
    return send_from_directory(directorio_usuario, filename)


@app.route('/uploads/productos/<filename>')
def ver_imagen_producto(filename):
    return send_from_directory(UPLOAD_FOLDER_PRODUCTOS, filename)


@app.route('/admin/login', methods=['GET'])
def admin_login_page():
    if _obtener_admin_actual():
        return redirect('/admin')
    return render_template('admin_login.html')


@app.route('/admin')
def admin_page():
    return render_template('admin.html')


@app.route('/api/admin/auth/login', methods=['POST'])
def api_admin_login():
    try:
        asegurar_admin_supremo()
        datos = request.get_json(silent=True) or {}
        email = str(datos.get('email') or '').strip().lower()
        password = str(datos.get('password') or '').strip()

        if not email or not password:
            return jsonify({"status": "error", "mensaje": "Ingresa tu correo y contraseña."}), 400

        ip_cli = (request.headers.get('X-Forwarded-For') or request.remote_addr or 'local').split(',')[0].strip()
        clave_rate = f"{ip_cli}:{email}"
        ahora_ts = datetime.utcnow().timestamp()
        rec_rate = _ADMIN_LOGIN_INTENTOS.get(clave_rate)
        if rec_rate and rec_rate.get('bloqueado_hasta', 0) > ahora_ts:
            mins = max(1, int((rec_rate['bloqueado_hasta'] - ahora_ts + 59) // 60))
            return jsonify({
                "status": "error",
                "mensaje": f"Demasiados intentos fallidos. Espera {mins} minuto(s) antes de volver a intentar."
            }), 429

        adm = AdminUsuario.query.filter(func.lower(AdminUsuario.email) == email).first()
        if not adm or not check_password_hash(adm.password_hash, password):
            fallos = (rec_rate.get('fallos', 0) if rec_rate else 0) + 1
            bloqueo = (ahora_ts + 600) if fallos >= 8 else 0
            _ADMIN_LOGIN_INTENTOS[clave_rate] = {'fallos': fallos, 'bloqueado_hasta': bloqueo}
            return jsonify({"status": "error", "mensaje": "Correo o contraseña incorrectos."}), 401

        if not adm.activo:
            return jsonify({"status": "error", "mensaje": "Tu acceso administrativo fue desactivado por el Admin Supremo."}), 403

        _ADMIN_LOGIN_INTENTOS.pop(clave_rate, None)
        adm.ultimo_acceso = datetime.utcnow()
        db.session.commit()

        session.clear()
        session['admin_id'] = adm.id
        session['admin_email'] = adm.email
        session.permanent = True

        return jsonify({
            "status": "success",
            "mensaje": f"Bienvenido, {adm.nombre}.",
            "admin": _serializar_admin_usuario(adm),
        }), 200
    except Exception as e:
        db.session.rollback()
        print("ERROR EN /api/admin/auth/login:\n", traceback.format_exc(), flush=True)
        return jsonify({"status": "error", "mensaje": str(e)}), 500


@app.route('/api/admin/auth/logout', methods=['POST'])
def api_admin_logout():
    session.pop('admin_id', None)
    session.pop('admin_email', None)
    return jsonify({"status": "success", "mensaje": "Sesión cerrada correctamente."}), 200


@app.route('/api/admin/auth/me', methods=['GET'])
def api_admin_me():
    adm = _obtener_admin_actual()
    if not adm:
        return jsonify({"status": "unauthorized", "autenticado": False}), 401
    return jsonify({
        "status": "success",
        "autenticado": True,
        "admin": _serializar_admin_usuario(adm),
        "catalogo_permisos": ADMIN_PERMISOS_CATALOGO,
    }), 200


@app.route('/api/admin/auth/cambiar_clave', methods=['POST'])
def api_admin_cambiar_clave_propia():
    try:
        adm = _obtener_admin_actual()
        if not adm:
            return jsonify({"status": "error", "mensaje": "No autenticado"}), 401
        datos = request.get_json(silent=True) or {}
        clave_actual = str(datos.get('password_actual') or '').strip()
        clave_nueva = str(datos.get('password_nueva') or '').strip()

        if not check_password_hash(adm.password_hash, clave_actual):
            return jsonify({"status": "error", "mensaje": "La contraseña actual es incorrecta."}), 400
        if len(clave_nueva) < 6:
            return jsonify({"status": "error", "mensaje": "La nueva contraseña debe tener al menos 6 caracteres."}), 400

        adm.password_hash = generate_password_hash(clave_nueva)
        db.session.commit()
        return jsonify({"status": "success", "mensaje": "Contraseña actualizada correctamente."}), 200
    except Exception as e:
        db.session.rollback()
        return jsonify({"status": "error", "mensaje": str(e)}), 500


@app.route('/api/admin/equipo', methods=['GET'])
def api_admin_listar_equipo():
    """Exclusivo Admin General Supremo: lista todas las cuentas con acceso al panel."""
    try:
        asegurar_admin_supremo()
        admins = AdminUsuario.query.order_by(AdminUsuario.es_supremo.desc(), AdminUsuario.created_at.asc()).all()
        return jsonify({
            "status": "success",
            "catalogo_permisos": ADMIN_PERMISOS_CATALOGO,
            "admins": [_serializar_admin_usuario(a) for a in admins],
        }), 200
    except Exception as e:
        return jsonify({"status": "error", "mensaje": str(e)}), 500


@app.route('/api/admin/equipo', methods=['POST'])
def api_admin_crear_usuario_equipo():
    """Exclusivo Admin General Supremo: crea un nuevo administrador delegado con permisos específicos."""
    try:
        supremo = _obtener_admin_actual()
        if not _admin_es_supremo_real(supremo):
            return jsonify({"status": "error", "mensaje": "Solo el Admin General Supremo puede agregar usuarios."}), 403

        datos = request.get_json(silent=True) or {}
        nombre = str(datos.get('nombre') or '').strip()
        email = str(datos.get('email') or '').strip().lower()
        password = str(datos.get('password') or '').strip()
        permisos = _sanear_permisos_admin(datos.get('permisos') or {})

        if not nombre or len(nombre) < 2:
            return jsonify({"status": "error", "mensaje": "El nombre es obligatorio (mínimo 2 caracteres)."}), 400
        if not email or '@' not in email or '.' not in email:
            return jsonify({"status": "error", "mensaje": "Ingresa un correo electrónico válido."}), 400
        if email == ADMIN_SUPREMO_EMAIL:
            return jsonify({"status": "error", "mensaje": "Ese correo ya pertenece al Admin General Supremo."}), 409
        if len(password) < 6:
            return jsonify({"status": "error", "mensaje": "La contraseña debe tener al menos 6 caracteres."}), 400

        if AdminUsuario.query.filter(func.lower(AdminUsuario.email) == email).first():
            return jsonify({"status": "error", "mensaje": "Ya existe un administrador registrado con ese correo."}), 409

        if not any(permisos.values()):
            return jsonify({"status": "error", "mensaje": "Selecciona al menos un permiso para el nuevo administrador."}), 400

        nuevo = AdminUsuario(
            email=email,
            nombre=nombre[:120],
            password_hash=generate_password_hash(password),
            es_supremo=False,
            activo=True,
            permisos=permisos,
            creado_por=supremo.email,
            created_at=datetime.utcnow(),
        )
        db.session.add(nuevo)
        db.session.commit()
        return jsonify({
            "status": "success",
            "mensaje": f"Administrador {nuevo.nombre} ({nuevo.email}) creado correctamente.",
            "admin": _serializar_admin_usuario(nuevo),
        }), 201
    except Exception as e:
        db.session.rollback()
        return jsonify({"status": "error", "mensaje": str(e)}), 500


@app.route('/api/admin/equipo/<int:target_id>', methods=['PUT'])
def api_admin_actualizar_usuario_equipo(target_id):
    """Exclusivo Admin General Supremo: edita permisos, estado o clave de otro administrador."""
    try:
        supremo = _obtener_admin_actual()
        if not _admin_es_supremo_real(supremo):
            return jsonify({"status": "error", "mensaje": "Solo el Admin General Supremo puede modificar permisos."}), 403

        target = _get_by_id(AdminUsuario, target_id)
        if not target:
            return jsonify({"status": "error", "mensaje": "Usuario administrador no encontrado."}), 404
        if _admin_es_supremo_real(target):
            return jsonify({"status": "error", "mensaje": "El Admin General Supremo no puede perder permisos ni desactivarse."}), 400

        datos = request.get_json(silent=True) or {}
        if 'nombre' in datos and str(datos['nombre']).strip():
            target.nombre = str(datos['nombre']).strip()[:120]
        if 'activo' in datos:
            target.activo = bool(datos['activo'])
        if 'permisos' in datos and isinstance(datos['permisos'], dict):
            target.permisos = _sanear_permisos_admin(datos['permisos'])
        nueva_pwd = str(datos.get('nueva_password') or '').strip()
        if nueva_pwd:
            if len(nueva_pwd) < 6:
                return jsonify({"status": "error", "mensaje": "La nueva contraseña debe tener al menos 6 caracteres."}), 400
            target.password_hash = generate_password_hash(nueva_pwd)

        target.es_supremo = False
        db.session.commit()
        return jsonify({
            "status": "success",
            "mensaje": f"Permisos de {target.nombre} actualizados correctamente.",
            "admin": _serializar_admin_usuario(target),
        }), 200
    except Exception as e:
        db.session.rollback()
        return jsonify({"status": "error", "mensaje": str(e)}), 500


@app.route('/api/admin/equipo/<int:target_id>', methods=['DELETE'])
def api_admin_eliminar_usuario_equipo(target_id):
    """Exclusivo Admin General Supremo: elimina permanentemente a otro usuario administrador."""
    try:
        supremo = _obtener_admin_actual()
        if not _admin_es_supremo_real(supremo):
            return jsonify({"status": "error", "mensaje": "Solo el Admin General Supremo puede eliminar usuarios."}), 403

        target = _get_by_id(AdminUsuario, target_id)
        if not target:
            return jsonify({"status": "error", "mensaje": "Usuario administrador no encontrado."}), 404
        if _admin_es_supremo_real(target):
            return jsonify({"status": "error", "mensaje": "No es posible eliminar la cuenta del Admin General Supremo."}), 400

        correo_del = target.email
        db.session.delete(target)
        db.session.commit()
        return jsonify({
            "status": "success",
            "mensaje": f"Cuenta administrativa {correo_del} eliminada permanentemente."
        }), 200
    except Exception as e:
        db.session.rollback()
        return jsonify({"status": "error", "mensaje": str(e)}), 500


@app.route('/actualizar_bd_perfil')
def actualizar_bd_perfil():
    try:
        db.create_all()
        sincronizar_columnas_bd()
        return jsonify({
            "mensaje": "¡Éxito! Base de Datos Neon actualizada y sincronizada (T&C v1.1 + Envíos S3).",
            "fcm_push_activo": FCM_ACTIVO,
            "terminos_version_vigente": TERMINOS_VERSION_ACTUAL,
            "strict_compliance_activo": JAYDI_STRICT_COMPLIANCE
        }), 200
    except Exception as e:
        db.session.rollback()
        return jsonify({"mensaje": "Aviso: " + str(e)}), 200


# --- LÓGICA DE REGISTRO Y LOGIN ---

@app.route('/registrar', methods=['POST'])
@app.route('/registro', methods=['POST'])
def registrar():
    try:
        datos = request.get_json()
        if not datos:
            return jsonify({"status": "error", "mensaje": "Datos JSON no recibidos", "error": "No JSON payload"}), 400

        email = datos.get('email', '').strip().lower()
        if not email:
            return jsonify({"status": "error", "mensaje": "El correo es obligatorio"}), 400

        if Usuario.query.filter_by(email=email).first():
            return jsonify({"status": "error", "mensaje": "Este correo ya está registrado", "error": "El email ya existe"}), 400

        nuevo_rol = datos.get('rol', 'cliente')
        sexo_ingresado = datos.get('sexo', 'Prefiero no decir')
        acepto_tc_cli = _parsear_bool_estricto(
            datos.get('acepto_terminos_cliente')
            if 'acepto_terminos_cliente' in datos
            else datos.get('acepto_terminos')
        )
        tc_cli_version = str(datos.get('terminos_version') or TERMINOS_VERSION_ACTUAL).strip()[:20]

        if acepto_tc_cli is False or (JAYDI_STRICT_COMPLIANCE and acepto_tc_cli is not True):
            return jsonify({
                "status": "error",
                "codigo": "TERMINOS_NO_ACEPTADOS",
                "mensaje": "Debes leer hasta el final y aceptar los Términos y Condiciones de Jaydi Express para registrarte."
            }), 400

        nuevo_usuario = Usuario(
            nombre=datos.get('nombre'),
            apellido=datos.get('apellido'),
            telefono=datos.get('telefono'),
            email=email,
            password=generate_password_hash(datos.get('password')),
            sexo=sexo_ingresado,
            rol=nuevo_rol,
            verificado=False,
            acepto_terminos_cliente=bool(acepto_tc_cli is True),
            terminos_cliente_version=tc_cli_version if acepto_tc_cli is True else None,
            terminos_cliente_aceptados_at=datetime.utcnow() if acepto_tc_cli is True else None,
        )
        db.session.add(nuevo_usuario)
        db.session.commit()

        user_data = {
            "id": str(nuevo_usuario.id),
            "nombre": nuevo_usuario.nombre,
            "apellido": nuevo_usuario.apellido,
            "email": nuevo_usuario.email,
            "sexo": nuevo_usuario.sexo,
            "status": "pendiente",
            "rol": nuevo_rol,
            "acepto_terminos_cliente": bool(nuevo_usuario.acepto_terminos_cliente),
            "terminos_cliente_version": nuevo_usuario.terminos_cliente_version or "",
        }
        print(f"✅ USUARIO REGISTRADO EN NEON: {email} (ID: {nuevo_usuario.id})", flush=True)
        return jsonify({"status": "success", "mensaje": "Usuario creado con éxito", "rol": nuevo_rol, "usuario": user_data, "userData": user_data}), 201
    except Exception as e:
        db.session.rollback()
        print("ERROR EN REGISTRO:\n", traceback.format_exc(), flush=True)
        return jsonify({"status": "error", "mensaje": f"Error en registro: {str(e)}", "error": str(e)}), 500


@app.route('/login', methods=['POST'])
def login():
    try:
        datos = request.get_json()
        if not datos:
            return jsonify({"status": "error", "mensaje": "Datos JSON vacíos"}), 400

        email = datos.get('email', '').strip().lower()
        usuario = Usuario.query.filter_by(email=email).first()

        if usuario and check_password_hash(usuario.password, datos.get('password', '')):
            if getattr(usuario, 'cuenta_suspendida', False):
                motivo_susp = (usuario.motivo_suspension or 'Tu cuenta fue suspendida por el equipo de administración de Jaydi.').strip()
                return jsonify({
                    "status": "suspended",
                    "codigo": "CUENTA_SUSPENDIDA",
                    "suspendido": True,
                    "motivo": motivo_susp,
                    "mensaje": f"Cuenta suspendida: {motivo_susp}",
                    "error": "CUENTA_SUSPENDIDA"
                }), 403

            usuario.ultima_conexion = datetime.utcnow()
            db.session.commit()

            user_data = {
                "id": str(usuario.id),
                "nombre": usuario.nombre,
                "apellido": usuario.apellido or "",
                "email": usuario.email,
                "sexo": usuario.sexo or "Prefiero no decir",
                "rol": usuario.rol,
                "status": "aprobado" if usuario.verificado else "pendiente",
                "es_verificado": usuario.verificado,
                "acepto_terminos_cliente": bool(getattr(usuario, 'acepto_terminos_cliente', False)),
                "terminos_cliente_version": getattr(usuario, 'terminos_cliente_version', None) or "",
                "terminos_version_vigente": TERMINOS_VERSION_ACTUAL,
                **_estado_requisitos_cliente(usuario, incluir_urls=False),
            }
            return jsonify({
                "status": "success",
                "mensaje": "Bienvenido",
                "usuario": user_data,
                "userData": user_data
            }), 200
        return jsonify({"status": "error", "mensaje": "Correo o contraseña incorrectos", "error": "Credenciales inválidas"}), 401
    except Exception as e:
        print("ERROR EN LOGIN:\n", traceback.format_exc(), flush=True)
        return jsonify({"status": "error", "mensaje": "Error en el servidor", "error": str(e)}), 500


# --- ELIMINACIÓN PERMANENTE DE CUENTA (APPLE GUIDELINE 5.1.1(v)) ---

def _eliminar_cuenta_usuario(user_id):
    try:
        usuario = _get_by_id(Usuario, user_id)
        if not usuario:
            return jsonify({"status": "error", "exito": False, "mensaje": "Usuario no encontrado"}), 404

        datos = request.get_json(silent=True) or {}
        password_ingresada = datos.get('password')

        if not password_ingresada or not isinstance(password_ingresada, str) or not password_ingresada.strip():
            return jsonify({
                "status": "error",
                "exito": False,
                "mensaje": "Debes ingresar tu contraseña actual para confirmar la eliminación de la cuenta."
            }), 400

        clave_valida = (
            check_password_hash(usuario.password, password_ingresada) or
            check_password_hash(usuario.password, password_ingresada.strip())
        )
        if not clave_valida:
            return jsonify({
                "status": "error",
                "exito": False,
                "mensaje": "Contraseña incorrecta. No se pudo eliminar la cuenta."
            }), 401

        email_usuario = usuario.email

        OfertaPrecio.query.filter_by(conductor_id=user_id).delete(synchronize_session=False)
        WalletTransaccion.query.filter_by(user_id=user_id).delete(synchronize_session=False)
        SolicitudRetiro.query.filter_by(conductor_user_id=user_id).delete(synchronize_session=False)
        BloqueoUsuario.query.filter(
            or_(BloqueoUsuario.bloqueador_id == user_id, BloqueoUsuario.bloqueado_id == user_id)
        ).delete(synchronize_session=False)
        Apelacion.query.filter(
            or_(
                Apelacion.cliente_id == user_id,
                Apelacion.conductor_id == user_id,
                Apelacion.iniciado_por_id == user_id,
            )
        ).delete(synchronize_session=False)

        conductor = Conductor.query.filter_by(user_id=user_id).first()
        if conductor:
            s3_keys = [
                conductor.cert_medico_key,
                conductor.licencia_key,
                conductor.cedula_img_key,
                conductor.seguro_key,
                conductor.carnet_circulacion_key,
                conductor.video_vehiculo_key,
                conductor.casco_conductor_key,
                conductor.casco_pasajero_key,
                getattr(conductor, 'licencia_carro_key', None),
                getattr(conductor, 'seguro_carro_key', None),
                getattr(conductor, 'carnet_circulacion_carro_key', None),
                getattr(conductor, 'video_carro_key', None),
            ]
            for key in s3_keys:
                delete_document_from_s3(key)
            db.session.delete(conductor)

        DocumentoRepartidor.query.filter_by(user_id=user_id).delete(synchronize_session=False)
        user_folder = os.path.join(UPLOAD_FOLDER, f"user_{user_id}")
        if os.path.exists(user_folder):
            shutil.rmtree(user_folder, ignore_errors=True)

        pedidos_repartidor = Pedido.query.filter_by(repartidor_id=user_id).all()
        for p in pedidos_repartidor:
            p.repartidor_id = None
            if p.estado in ('aceptado', 'en camino'):
                meta = p.datos_pago if isinstance(p.datos_pago, dict) else {}
                es_agendado = bool(meta.get('fecha_programada'))
                p.estado = 'agendado' if es_agendado else 'pendiente'
                p.razon_cancelacion = 'Conductor eliminó su cuenta'

        pedidos_cliente = Pedido.query.filter_by(id_usuario=user_id).all()
        for p_del in pedidos_cliente:
            if getattr(p_del, 'foto_paquete_key', None):
                delete_document_from_s3(p_del.foto_paquete_key)
        ids_pedidos_cliente = [p.id for p in pedidos_cliente]
        if ids_pedidos_cliente:
            TransaccionBNC.query.filter(
                TransaccionBNC.pedido_id.in_(ids_pedidos_cliente)
            ).update({'pedido_id': None}, synchronize_session=False)

            WalletTransaccion.query.filter(
                WalletTransaccion.pedido_id.in_(ids_pedidos_cliente)
            ).update({'pedido_id': None}, synchronize_session=False)

            OfertaPrecio.query.filter(
                OfertaPrecio.pedido_id.in_(ids_pedidos_cliente)
            ).delete(synchronize_session=False)

            Mensaje.query.filter(
                Mensaje.pedido_id.in_(ids_pedidos_cliente)
            ).delete(synchronize_session=False)

            Pedido.query.filter(
                Pedido.id.in_(ids_pedidos_cliente)
            ).delete(synchronize_session=False)

        CodigoOTP.query.filter_by(email=email_usuario).delete(synchronize_session=False)
        delete_document_from_s3(getattr(usuario, 'cedula_foto_cliente_key', None))
        delete_document_from_s3(getattr(usuario, 'selfie_cedula_cliente_key', None))

        db.session.flush()
        db.session.delete(usuario)
        db.session.commit()

        print(f"🗑️ CUENTA ELIMINADA PERMANENTEMENTE DE NEON: {email_usuario} (ID: {user_id})", flush=True)
        return jsonify({
            "status": "success",
            "exito": True,
            "mensaje": "Tu cuenta y todos tus datos asociados fueron eliminados permanentemente."
        }), 200

    except Exception as e:
        db.session.rollback()
        print("ERROR ELIMINANDO CUENTA:\n", traceback.format_exc(), flush=True)
        return jsonify({
            "status": "error",
            "exito": False,
            "mensaje": f"No se pudo completar la eliminación de la cuenta: {str(e)}"
        }), 500


@app.route('/api/usuario/eliminar/<int:user_id>', methods=['POST', 'DELETE'])
def eliminar_cuenta_endpoint(user_id):
    return _eliminar_cuenta_usuario(user_id)


# --- PERFIL Y DOCUMENTOS ---

@app.route('/api/perfil/<int:user_id>', methods=['GET', 'PUT', 'DELETE'])
@app.route('/perfil/<int:user_id>', methods=['GET', 'PUT', 'DELETE'])
def gestionar_perfil(user_id):
    if request.method == 'DELETE':
        return _eliminar_cuenta_usuario(user_id)

    try:
        usuario = _get_by_id(Usuario, user_id)
        if not usuario:
            return jsonify({"status": "error", "mensaje": "Usuario no encontrado", "error": "Usuario no encontrado"}), 404

        if request.method == 'GET':
            conductor = Conductor.query.filter_by(user_id=user_id).first()
            veh_estado = _estado_vehiculos_conductor(conductor, usuario)
            carrera_activa = _obtener_carrera_activa_conductor(user_id)
            return jsonify({
                "id": str(usuario.id),
                "nombre": usuario.nombre,
                "apellido": usuario.apellido or "",
                "email": usuario.email,
                "sexo": usuario.sexo or "Prefiero no decir",
                "telefono": usuario.telefono or "",
                "foto_perfil": usuario.foto_perfil or "",
                "vehiculo": usuario.vehiculo or "",
                "placa": usuario.placa or "",
                "vehiculo_activo": veh_estado["vehiculo_activo"],
                "moto_aprobada": veh_estado["moto_aprobada"],
                "carro_aprobado": veh_estado["carro_aprobado"],
                "tiene_carrera_activa": carrera_activa is not None,
                "carrera_activa_id": carrera_activa.id if carrera_activa else None,
                "viajes_completados": usuario.viajes_completados or 0,
                "saldo": round(float(usuario.saldo or 0.0), 2),
                "latitud": usuario.latitud or 10.3445,
                "longitud": usuario.longitud or -67.0432,
                "status": "aprobado" if usuario.verificado else "pendiente",
                "es_verificado": usuario.verificado,
                "en_linea": bool(getattr(usuario, 'en_linea', True)),
                "cuenta_suspendida": bool(getattr(usuario, 'cuenta_suspendida', False)),
                "motivo_suspension": usuario.motivo_suspension or "",
                "banco_pago_cliente": usuario.banco_pago_cliente or "",
                "cedula_pago_cliente": usuario.cedula_pago_cliente or "",
                "telefono_pago_cliente": usuario.telefono_pago_cliente or "",
                "acepto_terminos_cliente": bool(getattr(usuario, 'acepto_terminos_cliente', False)),
                "terminos_cliente_version": getattr(usuario, 'terminos_cliente_version', None) or "",
                "terminos_cliente_aceptados_at": utc_a_venezuela_str(usuario.terminos_cliente_aceptados_at) if getattr(usuario, 'terminos_cliente_aceptados_at', None) else "",
                "acepto_terminos_conductor": bool(getattr(conductor, 'acepto_terminos_conductor', False)) if conductor else False,
                "terminos_conductor_version": (getattr(conductor, 'terminos_conductor_version', None) or "") if conductor else "",
                "terminos_conductor_aceptados_at": utc_a_venezuela_str(conductor.terminos_conductor_aceptados_at) if (conductor and getattr(conductor, 'terminos_conductor_aceptados_at', None)) else "",
                "terminos_version_vigente": TERMINOS_VERSION_ACTUAL,
                **_estado_requisitos_cliente(usuario, incluir_urls=False),
            }), 200

        if request.method == 'PUT':
            datos = request.get_json()
            if 'foto_perfil' in datos: usuario.foto_perfil = datos['foto_perfil']
            if 'vehiculo' in datos: usuario.vehiculo = datos['vehiculo']
            if 'placa' in datos: usuario.placa = datos['placa']
            if 'telefono' in datos: usuario.telefono = datos['telefono']
            if 'nombre' in datos: usuario.nombre = datos['nombre']
            if 'apellido' in datos: usuario.apellido = datos['apellido']
            if 'sexo' in datos: usuario.sexo = datos['sexo']

            if 'password_actual' in datos and 'password_nuevo' in datos:
                if check_password_hash(usuario.password, datos['password_actual']):
                    usuario.password = generate_password_hash(datos['password_nuevo'])
                else:
                    return jsonify({"status": "error", "mensaje": "La contraseña actual es incorrecta"}), 400

            db.session.commit()
            return jsonify({"status": "success", "mensaje": "Perfil actualizado con éxito"}), 200

    except Exception as e:
        db.session.rollback()
        print("ERROR EN PERFIL:\n", traceback.format_exc(), flush=True)
        return jsonify({"status": "error", "mensaje": str(e)}), 500


@app.route('/subir_documento', methods=['POST'])
def subir_documento():
    if 'file' not in request.files:
        return jsonify({"error": "No hay archivo"}), 400

    file = request.files['file']
    user_id = request.form.get('user_id')
    tipo = request.form.get('tipo', 'documento')

    try:
        user_folder = os.path.join(UPLOAD_FOLDER, f"user_{user_id}")
        if not os.path.exists(user_folder):
            os.makedirs(user_folder)

        filename = f"{tipo}.jpg"
        path = os.path.join(user_folder, filename)
        file.save(path)
        ruta_publica = f"/uploads/documentos/user_{user_id}/{filename}"

        doc = DocumentoRepartidor.query.filter_by(user_id=user_id, tipo_documento=tipo).first()
        if doc:
            doc.ruta_archivo_servidor = ruta_publica
        else:
            nuevo_doc = DocumentoRepartidor(user_id=user_id, tipo_documento=tipo, ruta_archivo_servidor=ruta_publica)
            db.session.add(nuevo_doc)

        db.session.commit()
        return jsonify({"status": "success", "message": f"{tipo} guardado"}), 200
    except Exception as e:
        db.session.rollback()
        print("ERROR EN SUBIDA DOCUMENTO:\n", traceback.format_exc(), flush=True)
        return jsonify({"error": str(e)}), 500


# --- PRODUCTOS Y PEDIDOS ---

@app.route('/productos', methods=['GET'])
def obtener_productos():
    try:
        productos = Producto.query.all()
        return jsonify([{
            "id": p.id, "nombre": p.nombre, "precio": p.precio,
            "imagen": p.imagen_url, "comercio": p.comercio.nombre if p.comercio else "Jaydi"
        } for p in productos]), 200
    except Exception as e:
        print("ERROR EN OBTENER PRODUCTOS:\n", traceback.format_exc(), flush=True)
        return jsonify({"mensaje": str(e)}), 500


@app.route('/api/admin/productos', methods=['POST'])
def admin_subir_producto():
    try:
        if 'imagen' not in request.files:
            return jsonify({"status": "error", "mensaje": "No se incluyó el archivo de imagen"}), 400

        file = request.files['imagen']
        if file.filename == '':
            return jsonify({"status": "error", "mensaje": "Nombre de archivo de imagen vacío"}), 400

        nombre = request.form.get('nombre')
        descripcion = request.form.get('descripcion', '')
        precio_raw = request.form.get('precio')
        stock_raw = request.form.get('stock', '10')
        comercio_id_raw = request.form.get('comercio_id')

        if not nombre or not precio_raw:
            return jsonify({"status": "error", "mensaje": "El nombre y el precio son obligatorios"}), 400

        try:
            precio = float(precio_raw)
            stock = int(stock_raw)
        except ValueError:
            return jsonify({"status": "error", "mensaje": "Formato de precio o stock inválido numéricamente"}), 400

        if comercio_id_raw:
            comercio_id = int(comercio_id_raw)
            if not _get_by_id(Comercio, comercio_id):
                return jsonify({"status": "error", "mensaje": f"El comercio_id {comercio_id} asignado no existe"}), 404
        else:
            primer_comercio = Comercio.query.first()
            if not primer_comercio:
                nuevo_comercio = Comercio(
                    nombre="Tienda Principal Jaydi",
                    rif="J-00000000-0",
                    direccion="Sede Central Los Teques",
                    categoria="General"
                )
                db.session.add(nuevo_comercio)
                db.session.commit()
                comercio_id = nuevo_comercio.id
            else:
                comercio_id = primer_comercio.id

        extension = file.filename.rsplit('.', 1)[1].lower() if '.' in file.filename else 'jpg'
        timestamp_unico = int(datetime.utcnow().timestamp())
        nombre_seguro_archivo = secure_filename(f"prod_{timestamp_unico}_{random.randint(100, 999)}.{extension}")

        ruta_guardado_fisico = os.path.join(UPLOAD_FOLDER_PRODUCTOS, nombre_seguro_archivo)
        file.save(ruta_guardado_fisico)

        url_recurso_estatico = f"/uploads/productos/{nombre_seguro_archivo}"

        nuevo_producto = Producto(
            nombre=nombre,
            descripcion=descripcion,
            precio=precio,
            stock=stock,
            imagen_url=url_recurso_estatico,
            comercio_id=comercio_id
        )
        db.session.add(nuevo_producto)
        db.session.commit()

        return jsonify({
            "status": "success",
            "mensaje": "Artículo cargado y publicado en el ecosistema con éxito",
            "producto": {
                "id": nuevo_producto.id,
                "nombre": nuevo_producto.nombre,
                "precio": nuevo_producto.precio,
                "imagen_url": nuevo_producto.imagen_url,
                "comercio_id": nuevo_producto.comercio_id
            }
        }), 201

    except Exception as e:
        db.session.rollback()
        print("ERROR CRÍTICO EN OPERACIÓN ADMINISTRATIVA:\n", traceback.format_exc(), flush=True)
        return jsonify({"status": "error", "mensaje": f"Fallo interno del servidor: {str(e)}"}), 500


@app.route('/finalizar_pedido', methods=['POST'])
def finalizar_pedido():
    try:
        datos = request.get_json()
        if not datos or isinstance(datos, list):
            return jsonify({"mensaje": "Error: Cuerpo de la solicitud inválido"}), 400

        raw_uid = datos.get('usuario_id') or datos.get('id_usuario') or datos.get('id')
        if not raw_uid:
            return jsonify({"mensaje": "Usuario no identificado"}), 400

        usuario_existe = _get_by_id(Usuario, raw_uid)
        if not usuario_existe:
            return jsonify({"mensaje": "Usuario no existe en Neon"}), 404

        try:
            total_float = float(datos.get('total', 0.0))
        except (ValueError, TypeError):
            total_float = 0.0

        def sanear_coordenada(valor):
            try:
                return float(valor) if valor is not None and str(valor).strip() != "" else None
            except (ValueError, TypeError):
                return None

        nuevo_pedido = Pedido(
            id_usuario=usuario_existe.id,
            direccion_entrega=str(datos.get('direccion_entrega', 'Los Teques, Centro')),
            total=total_float,
            estado='verificando_pago',
            latitud_actual=sanear_coordenada(datos.get('latitud_origen')) or 10.3444,
            longitud_actual=sanear_coordenada(datos.get('longitud_origen')) or -67.0433,
            latitud_destino=sanear_coordenada(datos.get('latitud_destino')),
            longitud_destino=sanear_coordenada(datos.get('longitud_destino')),
            datos_pago=datos.get('pago')
        )
        db.session.add(nuevo_pedido)
        db.session.commit()

        return jsonify({"mensaje": "Pedido recibido", "id": nuevo_pedido.id}), 201

    except Exception as e:
        db.session.rollback()
        print(">>> ERROR CRÍTICO EN FINALIZAR PEDIDO:\n", traceback.format_exc(), flush=True)
        return jsonify({"mensaje": f"Error interno: {str(e)}"}), 500


# --- RUTAS REALES PARA JAYDI RIDES (SEPARACIÓN ESTRICTA MOTO VS CARRO > 4 KM + BLOQUEO ACTIVA + PUSH FCM) ---

@app.route('/api/rides/subir_foto_paquete', methods=['POST'])
def subir_foto_paquete_s3():
    """Sube a AWS S3 la fotografía obligatoria del objeto/paquete en modo Envíos."""
    try:
        foto = (
            request.files.get('foto_paquete')
            or request.files.get('foto')
            or request.files.get('imagen')
            or request.files.get('file')
        )
        if not foto or not foto.filename:
            return jsonify({
                "status": "error",
                "exito": False,
                "mensaje": "Debes adjuntar una fotografía clara del paquete u objeto a enviar."
            }), 400

        ext = foto.filename.rsplit('.', 1)[1].lower() if '.' in foto.filename else ''
        if ext and ext not in ('jpg', 'jpeg', 'png', 'webp', 'heic', 'heif'):
            return jsonify({
                "status": "error",
                "exito": False,
                "mensaje": "Formato de imagen no permitido. Usa JPG, PNG o WEBP."
            }), 400

        s3_key = upload_document_to_s3(foto, foto.filename)
        if not s3_key:
            return jsonify({
                "status": "error",
                "exito": False,
                "mensaje": "Error subiendo la foto del paquete a AWS S3. Intenta nuevamente."
            }), 500

        return jsonify({
            "status": "success",
            "exito": True,
            "foto_paquete_key": s3_key,
            "foto_paquete_url": get_presigned_url(s3_key, expiration=3600) or "",
            "mensaje": "Foto del paquete cargada de forma segura en AWS S3."
        }), 201
    except Exception as e:
        print("ERROR SUBIENDO FOTO PAQUETE S3:\n", traceback.format_exc(), flush=True)
        return jsonify({"status": "error", "exito": False, "mensaje": str(e)}), 500


@app.route('/api/rides/confirmar_paquete', methods=['POST'])
def confirmar_paquete_conductor():
    """Registra la confirmación visual del conductor de que el paquete físico coincide con la foto y descripción."""
    try:
        datos = request.get_json(silent=True) or {}
        pedido_id = datos.get('pedido_id')
        repartidor_id = datos.get('repartidor_id') or datos.get('conductor_id') or datos.get('user_id')

        if not pedido_id or not repartidor_id:
            return jsonify({"status": "error", "exito": False, "mensaje": "Falta pedido_id o repartidor_id"}), 400

        pedido = _get_by_id(Pedido, pedido_id)
        if not pedido:
            return jsonify({"status": "error", "exito": False, "mensaje": "Pedido no encontrado"}), 404
        if not pedido.repartidor_id or int(pedido.repartidor_id) != int(repartidor_id):
            return jsonify({"status": "error", "exito": False, "mensaje": "Solo el conductor asignado puede confirmar este paquete"}), 403
        if pedido.estado in ('entregado', 'cancelado'):
            return jsonify({"status": "error", "exito": False, "mensaje": "Este envío ya finalizó o fue cancelado"}), 400

        ahora_utc = datetime.utcnow()
        ahora_ve = utc_a_venezuela_str(ahora_utc)
        pedido.paquete_verificado_conductor = True
        pedido.paquete_verificado_at = ahora_utc

        meta = dict(pedido.datos_pago) if isinstance(pedido.datos_pago, dict) else {}
        meta['paquete_verificado_conductor'] = True
        meta['paquete_verificado_at'] = ahora_ve
        pedido.datos_pago = dict(meta)
        db.session.commit()

        payload_evt = {
            "pedido_id": pedido.id,
            "repartidor_id": pedido.repartidor_id,
            "cliente_id": pedido.id_usuario,
            "paquete_verificado_conductor": True,
            "paquete_verificado_at": ahora_ve,
        }
        socketio.emit('paquete_verificado', payload_evt, room=f"pedido_{pedido.id}")
        socketio.emit('paquete_verificado', payload_evt)

        cli_u = _get_by_id(Usuario, pedido.id_usuario)
        if cli_u:
            _enviar_push_a_usuario(
                cli_u,
                titulo="📦 Paquete verificado por el conductor",
                cuerpo=f"Tu conductor confirmó que el paquete del envío #{pedido.id} coincide con tu foto y descripción.",
                tipo="paquete_verificado",
                data_extra={"pedido_id": pedido.id},
                rol_destino="cliente",
            )

        return jsonify({
            "status": "success",
            "exito": True,
            "paquete_verificado_conductor": True,
            "paquete_verificado_at": ahora_ve,
            "mensaje": "Verificación visual del paquete registrada correctamente."
        }), 200
    except Exception as e:
        db.session.rollback()
        print("ERROR EN CONFIRMAR PAQUETE:\n", traceback.format_exc(), flush=True)
        return jsonify({"status": "error", "exito": False, "mensaje": str(e)}), 500


@app.route('/api/rides/solicitar', methods=['POST'])
def solicitar_viaje_o_envio():
    try:
        datos = request.get_json(silent=True)
        if not isinstance(datos, dict):
            datos = request.form.to_dict() if request.form else {}
        raw_uid = datos.get('usuario_id')
        if not raw_uid:
            return jsonify({"status": "error", "mensaje": "ID de usuario requerido"}), 400

        usuario = _get_by_id(Usuario, raw_uid)
        if not usuario:
            return jsonify({"status": "error", "mensaje": "Usuario no encontrado"}), 404
        if getattr(usuario, 'cuenta_suspendida', False):
            return jsonify({
                "status": "error",
                "codigo": "CUENTA_SUSPENDIDA",
                "mensaje": f"Tu cuenta está suspendida: {usuario.motivo_suspension or 'Contacta a soporte Jaydi.'}"
            }), 403

        tipo_servicio = str(datos.get('tipo_servicio', 'Viajes')).strip()
        tipo_vehiculo = _normalizar_tipo_vehiculo(
            datos.get('tipo_vehiculo') or tipo_servicio,
            default='moto'
        )
        origen_texto = str(datos.get('origen', 'Ubicación del cliente')).strip()
        destino_texto = str(datos.get('direccion_entrega', '')).strip()

        if not destino_texto or "dirección no registrada" in destino_texto.lower():
            return jsonify({"status": "error", "mensaje": "Debes ingresar una dirección de destino real"}), 400

        lat_origen = float(datos.get('latitud_origen', 10.3444))
        lon_origen = float(datos.get('longitud_origen', -67.0433))
        lat_destino = float(datos.get('latitud_destino', 10.3495))
        lon_destino = float(datos.get('longitud_destino', -67.0401))

        raw_dist = datos.get('distancia_km', '0.0')
        try:
            distancia_km_num = float(str(raw_dist).replace(',', '.').strip())
        except (ValueError, TypeError):
            distancia_km_num = 0.0

        if distancia_km_num <= 0:
            distancia_km_num = _calcular_distancia_vial_aprox_km(
                lat_origen, lon_origen, lat_destino, lon_destino
            ) or 1.0

        validar_kyc_app = bool(_parsear_bool_estricto(datos.get('app_kyc_v2'))) or JAYDI_REQUIRE_CLIENT_KYC
        req_cli_st = _estado_requisitos_cliente(usuario, incluir_urls=False)
        if validar_kyc_app and not req_cli_st["kyc_cliente_completo"]:
            return jsonify({
                "status": "error",
                "codigo": "REQUISITOS_CLIENTE_INCOMPLETOS",
                "mensaje": "Para pedir una carrera debes completar tus requisitos de seguridad (dirección de casa, foto de cédula y selfie con cédula)."
            }), 403

        raw_pax = datos.get('cantidad_pasajeros')
        try:
            cantidad_pasajeros = int(raw_pax) if raw_pax is not None and str(raw_pax).strip() != '' else 1
        except (ValueError, TypeError):
            cantidad_pasajeros = 1
        if cantidad_pasajeros < 1:
            cantidad_pasajeros = 1
        if tipo_vehiculo == 'carro' and cantidad_pasajeros > MAX_PASAJEROS_CARRO:
            return jsonify({
                "status": "error",
                "codigo": "EXCESO_PASAJEROS",
                "mensaje": f"El límite máximo en Carro es de {MAX_PASAJEROS_CARRO} pasajeros aparte del conductor. Para 5 o más personas deben solicitar otro vehículo."
            }), 400
        if tipo_vehiculo == 'moto':
            cantidad_pasajeros = 1

        equipaje_pesado = bool(_parsear_bool_estricto(datos.get('equipaje_pesado')))
        tipo_equipaje = str(datos.get('tipo_equipaje') or ('pesado' if equipaje_pesado else 'ligero')).strip().lower()
        if tipo_equipaje == 'pesado':
            equipaje_pesado = True

        tarifa_base_km_usd = _calcular_tarifa_tabulador_usd(tipo_vehiculo, distancia_km_num)
        recargo_equipaje_usd = _calcular_recargo_equipaje_carro(tipo_vehiculo, cantidad_pasajeros, equipaje_pesado)
        tarifa_tabulador_srv = round(tarifa_base_km_usd + recargo_equipaje_usd, 2)
        tarifa_tabulador_req = float(datos.get('tarifa_tabulador_usd', 0.0) or 0.0)
        tarifa_tabulador_usd = round(max(tarifa_tabulador_srv, tarifa_tabulador_req), 2)
        piso_neg_usd, _ = _limites_negociacion_usd(tarifa_tabulador_usd)

        total_req = float(datos.get('total', 0.0) or 0.0)
        if not math.isfinite(total_req) or total_req <= 0:
            total_usd = tarifa_tabulador_usd
        else:
            total_usd = round(max(piso_neg_usd, total_req), 2)

        es_oferta_cliente = bool(
            _parsear_bool_estricto(datos.get('es_oferta_cliente'))
            or (total_usd > tarifa_tabulador_usd + 0.01)
        )

        metodo_pago_req = str(datos.get('metodo_pago') or 'Pago Móvil BNC').strip()
        if es_metodo_c2p(metodo_pago_req) and not BNC_API_C2P_ENABLED:
            return jsonify({
                "status": "error",
                "codigo": "METODO_EN_ACTIVACION",
                "mensaje": "Débito Inmediato C2P está en activación oficial con BNC. Usa Pago Móvil BNC o Efectivo."
            }), 503
        if es_metodo_pos(metodo_pago_req) and not BNC_API_POS_ENABLED:
            return jsonify({
                "status": "error",
                "codigo": "METODO_EN_ACTIVACION",
                "mensaje": "Tarjetas (POS Virtual) está en activación oficial con BNC. Usa Pago Móvil BNC o Efectivo."
            }), 503

        # Siempre calcular tasa BCV y monto en Bs desde el servidor para evitar manipulación
        tasa_bcv_srv, _ = obtener_tasa_bcv_actual()
        tasa_bcv_req = tasa_bcv_srv if tasa_bcv_srv > 0 else float(datos.get('tasa_bcv', 0.0) or 0.0)
        monto_ves_req = round(total_usd * tasa_bcv_req, 2) if tasa_bcv_req > 0 else round(float(datos.get('monto_ves', 0.0) or 0.0), 2)

        fecha_programada = datos.get('fecha_programada')
        hora_programada = datos.get('hora_programada')
        es_efec = es_metodo_efectivo(metodo_pago_req)
        tel_pagador_inicial = str(
            datos.get('telefono_pagador')
            or usuario.telefono_pago_cliente
            or usuario.telefono
            or ''
        ).strip()

        es_envio_req = _es_servicio_envio(tipo_servicio)
        objeto_descripcion = str(
            datos.get('objeto_descripcion')
            or datos.get('descripcion_objeto')
            or datos.get('descripcion_paquete')
            or ''
        ).strip()
        foto_paquete_key = str(datos.get('foto_paquete_key') or '').strip()

        foto_directa = (
            request.files.get('foto_paquete')
            or request.files.get('foto')
            or request.files.get('imagen')
        )
        if foto_directa and foto_directa.filename:
            s3_key_paq = upload_document_to_s3(foto_directa, foto_directa.filename)
            if not s3_key_paq:
                return jsonify({"status": "error", "mensaje": "Error subiendo la foto del paquete a AWS S3"}), 500
            foto_paquete_key = s3_key_paq

        if es_envio_req:
            envio_campos_presentes = (
                'objeto_descripcion' in datos
                or 'descripcion_objeto' in datos
                or 'descripcion_paquete' in datos
                or 'foto_paquete_key' in datos
                or foto_directa is not None
            )
            if objeto_descripcion and len(objeto_descripcion) < 3:
                return jsonify({
                    "status": "error",
                    "codigo": "ENVIO_DESCRIPCION_INVALIDA",
                    "mensaje": "Describe brevemente qué objeto se va a buscar o enviar (mínimo 3 caracteres)."
                }), 400
            if JAYDI_STRICT_COMPLIANCE or envio_campos_presentes:
                if not objeto_descripcion:
                    return jsonify({
                        "status": "error",
                        "codigo": "ENVIO_SIN_DESCRIPCION",
                        "mensaje": "En modo Envíos es obligatorio describir el objeto o paquete antes de solicitar."
                    }), 400
                if not foto_paquete_key:
                    return jsonify({
                        "status": "error",
                        "codigo": "ENVIO_SIN_FOTO",
                        "mensaje": "En modo Envíos es obligatorio adjuntar una fotografía del paquete dentro de la aplicación."
                    }), 400

        foto_paquete_url = get_presigned_url(foto_paquete_key, expiration=3600) if foto_paquete_key else ""

        info_extra = {
            "tipo_servicio": tipo_servicio,
            "tipo_vehiculo": tipo_vehiculo,
            "es_envio": es_envio_req,
            "objeto_descripcion": objeto_descripcion,
            "foto_paquete_key": foto_paquete_key,
            "paquete_verificado_conductor": False,
            "origen": origen_texto,
            "destino": destino_texto,
            "latitud_origen": lat_origen,
            "longitud_origen": lon_origen,
            "latitud_destino": lat_destino,
            "longitud_destino": lon_destino,
            "metodo": metodo_pago_req,
            "es_efectivo": es_efec,
            "pago_estado": "efectivo_al_finalizar" if es_efec else "pendiente_conductor",
            "telefono_pagador": tel_pagador_inicial,
            "tasa_bcv": tasa_bcv_req,
            "monto_ves": monto_ves_req,
            "tarifa_base_km_usd": tarifa_base_km_usd,
            "recargo_equipaje_usd": recargo_equipaje_usd,
            "tarifa_tabulador_usd": tarifa_tabulador_usd,
            "es_oferta_cliente": es_oferta_cliente,
            "oferta_cliente_usd": total_usd if es_oferta_cliente else None,
            "cantidad_pasajeros": cantidad_pasajeros,
            "equipaje_pesado": equipaje_pesado,
            "tipo_equipaje": tipo_equipaje,
            "es_nocturno": _estado_horario_nocturno()["es_horario_nocturno"],
            "latitud_cliente_actual": lat_origen,
            "longitud_cliente_actual": lon_origen,
            "distancia_km": f"{distancia_km_num:.2f}",
            "duracion_min": int(datos.get('duracion_min', 5)),
            "pasajero": datos.get('pasajero', 'Para mí'),
            "fecha_programada": fecha_programada,
            "hora_programada": hora_programada
        }

        estado_inicial = 'agendado' if (fecha_programada and hora_programada) else 'pendiente'
        etiqueta_veh = 'CARRO' if tipo_vehiculo == 'carro' else 'MOTO'

        nuevo_viaje = Pedido(
            id_usuario=usuario.id,
            direccion_entrega=f"[{tipo_servicio.upper()}][{etiqueta_veh}] {origen_texto} -> {destino_texto}",
            total=total_usd,
            estado=estado_inicial,
            latitud_actual=lat_origen,
            longitud_actual=lon_origen,
            latitud_destino=lat_destino,
            longitud_destino=lon_destino,
            datos_pago=info_extra,
            comision_porcentaje=COMISION_PLATAFORMA_PCT,
            tasa_bcv_cierre=tasa_bcv_req,
            objeto_descripcion=objeto_descripcion or None,
            foto_paquete_key=foto_paquete_key or None,
            paquete_verificado_conductor=False,
        )
        db.session.add(nuevo_viaje)
        db.session.commit()

        if estado_inicial in ('pendiente', 'agendado'):
            es_ag_ini = (estado_inicial == 'agendado')
            socketio.emit('nuevo_viaje_disponible', {
                'id': nuevo_viaje.id,
                'tipo_servicio': tipo_servicio,
                'tipo_vehiculo': tipo_vehiculo,
                'es_agendado': es_ag_ini,
                'fecha_programada': fecha_programada or '',
                'hora_programada': hora_programada or '',
                'cantidad_pasajeros': cantidad_pasajeros,
                'equipaje_pesado': equipaje_pesado,
                'recargo_equipaje_usd': recargo_equipaje_usd,
                'es_envio': es_envio_req,
                'objeto_descripcion': objeto_descripcion,
                'foto_paquete_url': foto_paquete_url,
                'paquete_verificado_conductor': False,
                'distancia_km': f"{distancia_km_num:.2f}",
                'origen': origen_texto,
                'destino': destino_texto,
                'total_usd': total_usd,
                'cliente_nombre': usuario.nombre,
                'latitud_origen': lat_origen,
                'longitud_origen': lon_origen,
                'latitud_destino': lat_destino,
                'longitud_destino': lon_destino
            })
            _despachar_nueva_carrera_fcm_async(
                nuevo_viaje.id,
                tipo_vehiculo=tipo_vehiculo,
                distancia_km=distancia_km_num,
                origen=origen_texto,
                destino=destino_texto,
                total_usd=total_usd,
                es_agendado=es_ag_ini,
                fecha_programada=str(fecha_programada or ''),
                hora_programada=str(hora_programada or ''),
            )

        print(f"🚗 NUEVO {tipo_servicio.upper()} ({etiqueta_veh}) -> ID #{nuevo_viaje.id} | {distancia_km_num:.2f} km | {estado_inicial}", flush=True)
        return jsonify({
            "status": "success",
            "mensaje": f"{tipo_servicio} registrado correctamente",
            "id": nuevo_viaje.id,
            "usuario_id": usuario.id,
            "tipo_vehiculo": tipo_vehiculo,
            "es_envio": es_envio_req,
            "objeto_descripcion": objeto_descripcion,
            "foto_paquete_url": foto_paquete_url
        }), 201

    except Exception as e:
        db.session.rollback()
        print("ERROR EN SOLICITAR VIAJE:\n", traceback.format_exc(), flush=True)
        return jsonify({"status": "error", "mensaje": str(e)}), 500


@app.route('/api/rides/mis_viajes/<int:usuario_id>', methods=['GET'])
def obtener_mis_viajes_cliente(usuario_id):
    try:
        if usuario_id <= 0:
            return jsonify([]), 200

        rol = request.args.get('rol', '').strip().lower()

        _expirar_pagos_bnc_vencidos()

        if rol == 'conductor':
            viajes = Pedido.query.filter(
                Pedido.repartidor_id == usuario_id,
                Pedido.estado.in_(['aceptado', 'esperando_pago', 'en camino', 'agendado'])
            ).order_by(Pedido.fecha_creacion.desc()).all()
        elif rol == 'cliente':
            viajes = Pedido.query.filter(
                Pedido.id_usuario == usuario_id,
                Pedido.estado.in_(['pendiente', 'aceptado', 'esperando_pago', 'en camino', 'agendado'])
            ).order_by(Pedido.fecha_creacion.desc()).all()
        else:
            viajes = Pedido.query.filter(
                or_(Pedido.id_usuario == usuario_id, Pedido.repartidor_id == usuario_id),
                Pedido.estado.in_(['pendiente', 'aceptado', 'esperando_pago', 'en camino', 'agendado'])
            ).order_by(Pedido.fecha_creacion.desc()).all()

        resultado = []
        for v in viajes:
            texto_dir = (v.direccion_entrega or "").lower()
            if "dirección no registrada" in texto_dir or "direccion no registrada" in texto_dir:
                continue

            meta = v.datos_pago if isinstance(v.datos_pago, dict) else {}
            cliente = _get_by_id(Usuario, v.id_usuario)
            repartidor = _get_by_id(Usuario, v.repartidor_id) if v.repartidor_id else None
            envio_info = _extraer_datos_envio_pedido(v)
            cercania_cond = _extraer_info_cercania_conductor_pedido(v, repartidor) if v.repartidor_id else {
                "distancia_conductor_km": None,
                "eta_conductor_min": None,
                "aceptado_zona_extendida": False,
            }

            resultado.append({
                "id": v.id,
                "distancia_conductor_km": cercania_cond["distancia_conductor_km"],
                "eta_conductor_min": cercania_cond["eta_conductor_min"],
                "aceptado_zona_extendida": cercania_cond["aceptado_zona_extendida"],
                "es_envio": envio_info["es_envio"],
                "objeto_descripcion": envio_info["objeto_descripcion"],
                "foto_paquete_url": envio_info["foto_paquete_url"],
                "paquete_verificado_conductor": envio_info["paquete_verificado_conductor"],
                "paquete_verificado_at": envio_info["paquete_verificado_at"],
                "cliente_id": v.id_usuario,
                "repartidor_id": v.repartidor_id,
                "direccion_entrega": v.direccion_entrega,
                "origen": meta.get("origen", "Ubicación del cliente"),
                "destino": meta.get("destino", v.direccion_entrega),
                "tipo_servicio": meta.get("tipo_servicio", "Viajes"),
                "tipo_vehiculo": _extraer_tipo_vehiculo_pedido(v),
                "metodo_pago": meta.get("metodo", "Pago Móvil BNC"),
                "es_efectivo": es_metodo_efectivo(meta.get("metodo", "Pago Móvil BNC")),
                "pago_estado": meta.get("pago_estado", "pagado" if v.estado == 'en camino' else v.estado),
                "pago_confirmado": meta.get("pago_estado") == "pagado",
                "pago_segundos_restantes": _segundos_restantes_pago(meta) if v.estado == 'esperando_pago' else 0,
                "pago_referencia": str(meta.get("referencia") or ""),
                "telefono_pagador": str(meta.get("telefono_pagador") or ""),
                "tasa_bcv": float(v.tasa_bcv_cierre or meta.get("tasa_bcv") or 0.0),
                "tiene_conductor": v.repartidor_id is not None,
                "distancia_km": meta.get("distancia_km", "--"),
                "duracion_min": meta.get("duracion_min", 5),
                "total": float(v.total),
                "tarifa_tabulador_usd": round(float(meta.get("tarifa_tabulador_usd") or v.total or 0.0), 2),
                "recargo_equipaje_usd": round(float(meta.get("recargo_equipaje_usd") or 0.0), 2),
                "cantidad_pasajeros": int(meta.get("cantidad_pasajeros") or 1),
                "equipaje_pesado": bool(meta.get("equipaje_pesado", False)),
                "es_horario_nocturno": _estado_horario_nocturno()["es_horario_nocturno"],
                "es_oferta_cliente": bool(meta.get("es_oferta_cliente", False)),
                "ofertas_pendientes": _obtener_ofertas_pendientes_pedido(v.id) if v.estado == 'pendiente' else [],
                "monto_ves": float(meta.get("monto_ves", 0.0)),
                "estado": v.estado,
                "fecha": v.fecha_creacion.strftime("%d/%m/%Y %H:%M") if v.fecha_creacion else "",
                "fecha_programada": meta.get("fecha_programada") or "",
                "hora_programada": meta.get("hora_programada") or "",
                "razon_cancelacion": v.razon_cancelacion or "",
                "latitud_origen": float(meta.get("latitud_origen", v.latitud_actual or 10.3444)),
                "longitud_origen": float(meta.get("longitud_origen", v.longitud_actual or -67.0433)),
                "latitud_destino": float(meta.get("latitud_destino", v.latitud_destino or 10.3495)),
                "longitud_destino": float(meta.get("longitud_destino", v.longitud_destino or -67.0401)),
                "cliente_nombre": cliente.nombre if cliente else "Cliente",
                "cliente_sexo": (cliente.sexo or "Prefiero no decir") if cliente else "Prefiero no decir",
                "usuario_nombre": cliente.nombre if cliente else "Cliente",
                "repartidor_nombre": repartidor.nombre if repartidor else "Esperando conductor...",
                "repartidor_sexo": (repartidor.sexo or "Prefiero no decir") if repartidor else "Prefiero no decir",
                "calificacion_conductor": v.calificacion_conductor,
                "resena_conductor": v.resena_conductor or "",
                "calificacion_cliente": v.calificacion_cliente,
                "resena_cliente": v.resena_cliente or "",
                "notificado_conductor_fin": bool(v.notificado_conductor_fin)
            })
        return jsonify(resultado), 200
    except Exception as e:
        print("ERROR EN OBTENER MIS VIAJES:\n", traceback.format_exc(), flush=True)
        return jsonify({"status": "error", "mensaje": str(e)}), 500


@app.route('/api/rides/cancelar', methods=['POST'])
def cancelar_viaje():
    try:
        datos = request.get_json() or {}
        pedido_id = datos.get('pedido_id')
        rol = str(datos.get('rol') or '').strip().lower()
        razon = str(datos.get('razon') or '').strip()
        calificacion_cliente = datos.get('calificacion_cliente')
        banco_pago = str(datos.get('banco_pago') or '').strip()
        cedula_pago = str(datos.get('cedula_pago') or '').strip()
        telefono_pago = str(datos.get('telefono_pago') or '').strip()
        guardar_pago_movil = datos.get('guardar_pago_movil', True)

        pedido = _get_by_id(Pedido, pedido_id)
        if not pedido:
            return jsonify({"status": "error", "exito": False, "mensaje": "Viaje no encontrado"}), 404

        if pedido.estado == 'entregado':
            return jsonify({
                "status": "error",
                "exito": False,
                "mensaje": "Este viaje ya fue culminado. Si hubo un problema, usa la opción Apelar desde tu Historial de Pagos."
            }), 400
        if pedido.estado == 'cancelado':
            return jsonify({
                "status": "error",
                "exito": False,
                "mensaje": "Este viaje ya fue cancelado previamente."
            }), 409

        repartidor_previo_id = pedido.repartidor_id
        sin_compromiso_pago = (
            pedido.estado == 'pendiente'
            or pedido.repartidor_id is None
            or pedido.estado == 'esperando_pago'
        )

        # Cancelación limpia sin apelación cuando nadie ha aceptado o aún no se ha pagado
        if sin_compromiso_pago:
            razon_limpia = razon if len(razon) >= 3 else (
                'Cancelado antes de asignar conductor' if pedido.repartidor_id is None else 'Cancelado antes de completar el pago BNC'
            )
            pedido.estado = 'cancelado'
            pedido.repartidor_id = None
            pedido.razon_cancelacion = f"{rol.capitalize() or 'Usuario'}: {razon_limpia}"
            meta_c = dict(pedido.datos_pago) if isinstance(pedido.datos_pago, dict) else {}
            meta_c['pago_estado'] = 'cancelado'
            pedido.datos_pago = dict(meta_c)
            db.session.commit()

            socketio.emit('viaje_cancelado', {
                'pedido_id': pedido.id,
                'rol': rol,
                'razon': razon_limpia,
                'repartidor_id': repartidor_previo_id,
                'cliente_id': pedido.id_usuario,
                'estado': 'cancelado',
                'apelacion_id': None,
            })

            if rol == 'cliente' and repartidor_previo_id:
                cond_u = _get_by_id(Usuario, repartidor_previo_id)
                if cond_u:
                    _enviar_push_a_usuario(
                        cond_u,
                        titulo="ℹ️ Solicitud cancelada antes del pago",
                        cuerpo=f"El cliente canceló el viaje #{pedido.id} antes de pagar. Tu radar quedó libre.",
                        tipo="viaje_cancelado",
                        data_extra={'pedido_id': pedido.id},
                    )
            elif rol == 'conductor':
                cli_u = _get_by_id(Usuario, pedido.id_usuario)
                if cli_u:
                    _enviar_push_a_usuario(
                        cli_u,
                        titulo="ℹ️ Conductor liberó la solicitud",
                        cuerpo=f"El conductor canceló antes del pago del viaje #{pedido.id}. Puedes solicitar otro viaje sin cargos.",
                        tipo="viaje_cancelado",
                        data_extra={'pedido_id': pedido.id},
                        rol_destino="cliente",
                    )

            return jsonify({
                "status": "success",
                "exito": True,
                "apelacion_creada": False,
                "apelacion_id": None,
                "mensaje": "Solicitud cancelada correctamente (sin cargos ni apelación)."
            }), 200

        if not razon or len(razon) < 3:
            return jsonify({
                "status": "error",
                "exito": False,
                "mensaje": "Debes explicar el motivo de la cancelación para enviarlo a revisión/apelación."
            }), 400

        if rol == 'cliente':
            pedido.estado = 'cancelado'
            pedido.razon_cancelacion = f"Cliente: {razon}"
            iniciado_por_id = pedido.id_usuario
            tipo_evento = 'cancelacion_cliente'
        elif rol == 'conductor':
            # Cancelación definitiva para evitar conflicto de doble chofer / doble reembolso
            pedido.estado = 'cancelado'
            pedido.repartidor_id = None
            pedido.razon_cancelacion = f"Conductor canceló: {razon}"
            iniciado_por_id = repartidor_previo_id or pedido.id_usuario
            tipo_evento = 'cancelacion_conductor'
        else:
            pedido.estado = 'cancelado'
            pedido.razon_cancelacion = razon
            iniciado_por_id = pedido.id_usuario
            tipo_evento = 'cancelacion_cliente'

        # Registrar automáticamente en Apelaciones / Soporte Técnico
        apelacion = _crear_apelacion_desde_pedido(
            pedido=pedido,
            iniciado_por_id=iniciado_por_id,
            rol_iniciador=rol if rol in ('cliente', 'conductor') else 'cliente',
            tipo_evento=tipo_evento,
            motivo=razon,
            estrellas=calificacion_cliente if rol == 'conductor' else None,
            conductor_id_override=repartidor_previo_id,
            banco_pago=banco_pago,
            cedula_pago=cedula_pago,
            telefono_pago=telefono_pago,
            guardar_pago_movil=bool(guardar_pago_movil),
        )

        db.session.commit()

        socketio.emit('viaje_cancelado', {
            'pedido_id': pedido.id,
            'rol': rol,
            'razon': razon,
            'repartidor_id': repartidor_previo_id,
            'cliente_id': pedido.id_usuario,
            'estado': pedido.estado,
            'apelacion_id': apelacion.id,
        })

        # Notificar a la contraparte por FCM para que sepa de inmediato que la carrera se liberó/canceló
        if rol == 'cliente' and repartidor_previo_id:
            cond_u = _get_by_id(Usuario, repartidor_previo_id)
            if cond_u:
                _enviar_push_a_usuario(
                    cond_u,
                    titulo="⚠️ Carrera cancelada por el cliente",
                    cuerpo=f"El viaje #{pedido.id} fue cancelado ({razon}). Caso enviado a revisión de soporte.",
                    tipo="viaje_cancelado",
                    data_extra={'pedido_id': pedido.id, 'apelacion_id': apelacion.id},
                )
        elif rol == 'conductor':
            cli_u = _get_by_id(Usuario, pedido.id_usuario)
            if cli_u:
                _enviar_push_a_usuario(
                    cli_u,
                    titulo="🔄 Conductor canceló • Caso en apelación",
                    cuerpo=f"Motivo: {razon}. Tu caso #{apelacion.id} fue enviado a soporte para evaluar devolución.",
                    tipo="viaje_cancelado",
                    data_extra={'pedido_id': pedido.id, 'apelacion_id': apelacion.id},
                    rol_destino="cliente",
                )

        return jsonify({
            "status": "success",
            "exito": True,
            "apelacion_id": apelacion.id,
            "mensaje": "Cancelación registrada y enviada a revisión de soporte (apelación)."
        }), 200
    except Exception as e:
        db.session.rollback()
        print("ERROR CANCELANDO VIAJE:\n", traceback.format_exc(), flush=True)
        return jsonify({"status": "error", "mensaje": str(e)}), 500


@app.route('/api/rides/culminar', methods=['POST'])
@app.route('/api/rides/completar_viaje', methods=['POST'])
def completar_viaje_driver():
    try:
        datos = request.get_json() or {}
        pedido_id = datos.get('pedido_id')
        repartidor_id = datos.get('repartidor_id')
        calificacion_conductor = datos.get('calificacion_conductor')
        resena_conductor = datos.get('resena_conductor')
        propina_usd_raw = datos.get('propina_usd')
        metodo_propina = str(datos.get('metodo_pago_propina') or 'Pago Móvil').strip()

        pedido = _get_by_id(Pedido, pedido_id)
        if not pedido:
            return jsonify({"status": "error", "mensaje": "Viaje no encontrado"}), 404

        if pedido.estado == 'cancelado':
            return jsonify({"status": "error", "mensaje": "Este viaje fue cancelado y no se puede culminar."}), 400

        if not pedido.repartidor_id and not repartidor_id:
            return jsonify({
                "status": "error",
                "codigo": "SIN_CONDUCTOR",
                "mensaje": "Ningún conductor ha aceptado este viaje todavía. Si ya no lo necesitas, usa Cancelar búsqueda."
            }), 400

        if pedido.estado == 'pendiente':
            return jsonify({
                "status": "error",
                "codigo": "SIN_CONDUCTOR",
                "mensaje": "No puedes culminar una solicitud que sigue buscando conductor."
            }), 400

        if pedido.estado == 'esperando_pago':
            return jsonify({
                "status": "error",
                "codigo": "PAGO_PENDIENTE",
                "mensaje": "Este viaje todavía está esperando la confirmación de Pago Móvil BNC."
            }), 400

        ya_estaba_entregado = (pedido.estado == 'entregado')
        pedido.estado = 'entregado'
        if not pedido.fecha_culminacion:
            pedido.fecha_culminacion = datetime.utcnow()

        if repartidor_id and not pedido.repartidor_id:
            pedido.repartidor_id = int(repartidor_id)

        if calificacion_conductor is not None:
            try:
                estrellas = int(calificacion_conductor)
                pedido.calificacion_conductor = max(1, min(5, estrellas))
            except (ValueError, TypeError):
                pedido.calificacion_conductor = 5

        if resena_conductor is not None and str(resena_conductor).strip() != "":
            pedido.resena_conductor = str(resena_conductor).strip()

        pedido.notificado_conductor_fin = False

        id_cond = repartidor_id or pedido.repartidor_id
        conductor_u = _get_by_id(Usuario, id_cond) if id_cond else None
        if conductor_u and not ya_estaba_entregado:
            conductor_u.viajes_completados = (conductor_u.viajes_completados or 0) + 1

        tx_viaje = _registrar_asientos_de_viaje_entregado(pedido)

        propina_acreditada = 0.0
        if propina_usd_raw is not None:
            try:
                monto_prop = round(float(propina_usd_raw), 2)
            except (ValueError, TypeError):
                monto_prop = 0.0
            if 0 < monto_prop <= 500:
                ok_tip, _, _ = _registrar_propina_en_ledger(pedido, monto_prop, metodo_pago_propina=metodo_propina, tx_bnc_verificada=None)
                if ok_tip:
                    propina_acreditada = monto_prop

        nuevo_saldo = _recalcular_saldo_conductor(int(id_cond)) if id_cond else 0.0
        db.session.commit()

        meta = pedido.datos_pago if isinstance(pedido.datos_pago, dict) else {}
        destino_limpio = meta.get("destino", pedido.direccion_entrega)
        cliente = _get_by_id(Usuario, pedido.id_usuario)
        nombre_cliente = cliente.nombre if cliente else "Cliente"

        socketio.emit('viaje_culminado', {
            'pedido_id': pedido.id,
            'repartidor_id': pedido.repartidor_id,
            'cliente_id': pedido.id_usuario,
            'cliente_nombre': nombre_cliente,
            'destino': destino_limpio,
            'calificacion_conductor': pedido.calificacion_conductor or 5,
            'resena_conductor': pedido.resena_conductor or "",
            'propina_usd': propina_acreditada,
            'neto_conductor_usd': round(float(pedido.neto_conductor_usd or 0.0), 2),
            'nuevo_saldo_conductor_usd': nuevo_saldo
        })

        if conductor_u:
            cuerpo_fin = (
                f"Viaje a {destino_limpio} terminado. ¡Recibiste ${propina_acreditada:.2f} de propina! Ya puedes aceptar otra carrera."
                if propina_acreditada > 0
                else f"El viaje hacia {destino_limpio} con {nombre_cliente} ha terminado. Ya puedes aceptar otra carrera."
            )
            _despachar_push_async(
                conductor_u.id,
                titulo="🏁 ¡Viaje culminado!",
                cuerpo=cuerpo_fin,
                tipo="viaje_culminado",
                data_extra={'pedido_id': pedido.id},
            )

        return jsonify({
            "status": "success",
            "mensaje": "Viaje culminado y liquidado en el libro contable",
            "destino": destino_limpio,
            "cliente_nombre": nombre_cliente,
            "comision_porcentaje": COMISION_PLATAFORMA_PCT,
            "comision_usd": round(float(pedido.comision_usd or 0.0), 2),
            "neto_conductor_usd": round(float(pedido.neto_conductor_usd or 0.0), 2),
            "propina_usd": propina_acreditada,
            "nuevo_saldo_conductor_usd": nuevo_saldo,
            "recibo_conductor": tx_viaje.datos_recibo if tx_viaje else {}
        }), 200
    except Exception as e:
        db.session.rollback()
        print("ERROR EN COMPLETAR VIAJE:\n", traceback.format_exc(), flush=True)
        return jsonify({"status": "error", "mensaje": str(e)}), 500


@app.route('/api/rides/resena_cliente', methods=['POST'])
def guardar_resena_al_cliente():
    try:
        datos = request.get_json() or {}
        pedido_id = datos.get('pedido_id')
        calificacion_cliente = datos.get('calificacion_cliente')
        resena_cliente = datos.get('resena_cliente')

        pedido = _get_by_id(Pedido, pedido_id)
        if not pedido:
            return jsonify({"status": "error", "mensaje": "Viaje no encontrado"}), 404

        pedido.notificado_conductor_fin = True

        if calificacion_cliente is not None:
            try:
                estrellas = int(calificacion_cliente)
                pedido.calificacion_cliente = max(1, min(5, estrellas))
            except (ValueError, TypeError):
                pass

        if resena_cliente is not None and str(resena_cliente).strip() != "":
            pedido.resena_cliente = str(resena_cliente).strip()

        db.session.commit()
        return jsonify({
            "status": "success",
            "mensaje": "Confirmación y reseña del cliente guardadas en el historial"
        }), 200
    except Exception as e:
        db.session.rollback()
        print("ERROR GUARDANDO RESEÑA CLIENTE:\n", traceback.format_exc(), flush=True)
        return jsonify({"status": "error", "mensaje": str(e)}), 500


@app.route('/api/rides/resenas_usuario/<int:usuario_id>', methods=['GET'])
def obtener_resenas_y_alertas_usuario(usuario_id):
    try:
        viajes_como_conductor = Pedido.query.filter_by(repartidor_id=usuario_id, estado='entregado').order_by(Pedido.fecha_creacion.desc()).all()
        resenas_conductor = []
        suma_estrellas_cond = 0
        conteo_estrellas_cond = 0
        viajes_validos_cond = 0
        pendientes_aceptar_fin = []

        for p in viajes_como_conductor:
            texto_dir = (p.direccion_entrega or "").lower()
            if "dirección no registrada" in texto_dir or "direccion no registrada" in texto_dir:
                continue

            viajes_validos_cond += 1
            meta = p.datos_pago if isinstance(p.datos_pago, dict) else {}
            destino_limpio = meta.get("destino", p.direccion_entrega)
            cli = _get_by_id(Usuario, p.id_usuario)
            nombre_cli = cli.nombre if cli else "Cliente"

            if p.calificacion_conductor is not None:
                suma_estrellas_cond += int(p.calificacion_conductor)
                conteo_estrellas_cond += 1

            if p.calificacion_conductor is not None or (p.resena_conductor and p.resena_conductor.strip()):
                resenas_conductor.append({
                    "pedido_id": p.id,
                    "cliente_nombre": nombre_cli,
                    "destino": destino_limpio,
                    "estrellas": p.calificacion_conductor or 5,
                    "resena": p.resena_conductor or "",
                    "propina_usd": round(float(p.propina_usd or 0.0), 2),
                    "fecha": utc_a_venezuela_str(p.fecha_creacion, "%d/%m/%Y %H:%M") if p.fecha_creacion else ""
                })

            if not p.notificado_conductor_fin:
                pendientes_aceptar_fin.append({
                    "pedido_id": p.id,
                    "cliente_id": p.id_usuario,
                    "cliente_nombre": nombre_cli,
                    "destino": destino_limpio,
                    "total": float(p.total or 0.0),
                    "neto_conductor_usd": round(float(p.neto_conductor_usd or (float(p.total or 0.0) * (1 - COMISION_PLATAFORMA_PCT / 100.0))), 2),
                    "propina_usd": round(float(p.propina_usd or 0.0), 2),
                    "calificacion_recibida": p.calificacion_conductor or 5,
                    "resena_recibida": p.resena_conductor or ""
                })

        promedio_conductor = round(suma_estrellas_cond / conteo_estrellas_cond, 2) if conteo_estrellas_cond > 0 else 5.0
        nivel_info = calcular_nivel_conductor(viajes_validos_cond, promedio_conductor)

        viajes_como_cliente = Pedido.query.filter_by(id_usuario=usuario_id, estado='entregado').order_by(Pedido.fecha_creacion.desc()).all()
        resenas_cliente = []
        suma_estrellas_cli = 0
        conteo_estrellas_cli = 0

        for p in viajes_como_cliente:
            texto_dir = (p.direccion_entrega or "").lower()
            if "dirección no registrada" in texto_dir or "direccion no registrada" in texto_dir:
                continue

            meta = p.datos_pago if isinstance(p.datos_pago, dict) else {}
            destino_limpio = meta.get("destino", p.direccion_entrega)
            cond = _get_by_id(Usuario, p.repartidor_id) if p.repartidor_id else None
            nombre_cond = cond.nombre if cond else "Conductor"

            if p.calificacion_cliente is not None:
                suma_estrellas_cli += int(p.calificacion_cliente)
                conteo_estrellas_cli += 1

            if p.calificacion_cliente is not None or (p.resena_cliente and p.resena_cliente.strip()):
                resenas_cliente.append({
                    "pedido_id": p.id,
                    "conductor_nombre": nombre_cond,
                    "destino": destino_limpio,
                    "estrellas": p.calificacion_cliente or 5,
                    "resena": p.resena_cliente or "",
                    "fecha": utc_a_venezuela_str(p.fecha_creacion, "%d/%m/%Y %H:%M") if p.fecha_creacion else ""
                })

        promedio_cliente = round(suma_estrellas_cli / conteo_estrellas_cli, 2) if conteo_estrellas_cli > 0 else 5.0

        return jsonify({
            "status": "success",
            "promedio_conductor": promedio_conductor,
            "total_calificaciones_conductor": conteo_estrellas_cond,
            "viajes_completados_conductor": viajes_validos_cond,
            "nivel_conductor": nivel_info,
            "resenas_recibidas_conductor": resenas_conductor,
            "promedio_cliente": promedio_cliente,
            "total_calificaciones_cliente": conteo_estrellas_cli,
            "resenas_recibidas_cliente": resenas_cliente,
            "viajes_culminados_por_aceptar": pendientes_aceptar_fin
        }), 200
    except Exception as e:
        print("ERROR EN OBTENER RESEÑAS USUARIO:\n", traceback.format_exc(), flush=True)
        return jsonify({"status": "error", "mensaje": str(e)}), 500


@app.route('/obtener_pedido/<int:pedido_id>', methods=['GET'])
def obtener_pedido(pedido_id):
    try:
        pedido = _get_by_id(Pedido, pedido_id)
        _expirar_pagos_bnc_vencidos()
        pedido = _get_by_id(Pedido, pedido_id)
        if pedido:
            cliente = _get_by_id(Usuario, pedido.id_usuario)
            repartidor = _get_by_id(Usuario, pedido.repartidor_id) if pedido.repartidor_id else None
            meta = pedido.datos_pago if isinstance(pedido.datos_pago, dict) else {}
            metodo_p = str(meta.get("metodo") or "Pago Móvil BNC")
            envio_info = _extraer_datos_envio_pedido(pedido)
            cercania_cond = _extraer_info_cercania_conductor_pedido(pedido, repartidor) if pedido.repartidor_id else {
                "distancia_conductor_km": None,
                "eta_conductor_min": None,
                "aceptado_zona_extendida": False,
            }

            return jsonify({
                "id": pedido.id,
                "distancia_conductor_km": cercania_cond["distancia_conductor_km"],
                "eta_conductor_min": cercania_cond["eta_conductor_min"],
                "aceptado_zona_extendida": cercania_cond["aceptado_zona_extendida"],
                "es_envio": envio_info["es_envio"],
                "objeto_descripcion": envio_info["objeto_descripcion"],
                "foto_paquete_url": envio_info["foto_paquete_url"],
                "paquete_verificado_conductor": envio_info["paquete_verificado_conductor"],
                "paquete_verificado_at": envio_info["paquete_verificado_at"],
                "cliente_id": pedido.id_usuario,
                "repartidor_id": pedido.repartidor_id,
                "tiene_conductor": pedido.repartidor_id is not None,
                "direccion": pedido.direccion_entrega,
                "origen": meta.get("origen", "Ubicación del cliente"),
                "destino": meta.get("destino", pedido.direccion_entrega),
                "tipo_servicio": meta.get("tipo_servicio", "Viajes"),
                "tipo_vehiculo": _extraer_tipo_vehiculo_pedido(pedido),
                "metodo_pago": metodo_p,
                "es_efectivo": es_metodo_efectivo(metodo_p),
                "pago_estado": meta.get("pago_estado", "pagado" if pedido.estado == 'en camino' else pedido.estado),
                "pago_confirmado": meta.get("pago_estado") == "pagado",
                "pago_segundos_restantes": _segundos_restantes_pago(meta) if pedido.estado == 'esperando_pago' else 0,
                "pago_referencia": str(meta.get("referencia") or ""),
                "telefono_pagador": str(meta.get("telefono_pagador") or ""),
                "tasa_bcv": float(pedido.tasa_bcv_cierre or meta.get("tasa_bcv") or 0.0),
                "monto_ves": float(meta.get("monto_ves") or 0.0),
                "distancia_km": meta.get("distancia_km", "--"),
                "latitud_origen": float(meta.get("latitud_origen", pedido.latitud_actual or 10.3444)),
                "longitud_origen": float(meta.get("longitud_origen", pedido.longitud_actual or -67.0433)),
                "estado": pedido.estado,
                "total": pedido.total,
                "tarifa_tabulador_usd": round(float(meta.get("tarifa_tabulador_usd") or pedido.total or 0.0), 2),
                "recargo_equipaje_usd": round(float(meta.get("recargo_equipaje_usd") or 0.0), 2),
                "cantidad_pasajeros": int(meta.get("cantidad_pasajeros") or 1),
                "equipaje_pesado": bool(meta.get("equipaje_pesado", False)),
                "es_horario_nocturno": _estado_horario_nocturno()["es_horario_nocturno"],
                "latitud_cliente_actual": meta.get("latitud_cliente_actual"),
                "longitud_cliente_actual": meta.get("longitud_cliente_actual"),
                "es_oferta_cliente": bool(meta.get("es_oferta_cliente", False)),
                "ofertas_pendientes": _obtener_ofertas_pendientes_pedido(pedido.id) if pedido.estado == 'pendiente' else [],
                "propina_usd": round(float(pedido.propina_usd or 0.0), 2),
                "latitud_actual": pedido.latitud_actual or 10.3444,
                "longitud_actual": pedido.longitud_actual or -67.0433,
                "latitud_destino": pedido.latitud_destino or 10.3495,
                "longitud_destino": pedido.longitud_destino or -67.0401,
                "datos_pago": pedido.datos_pago,
                "usuario_nombre": cliente.nombre if cliente else "Cliente",
                "cliente_nombre": cliente.nombre if cliente else "Cliente",
                "cliente_sexo": (cliente.sexo or "Prefiero no decir") if cliente else "Prefiero no decir",
                "repartidor_nombre": repartidor.nombre if repartidor else "Conductor",
                "repartidor_sexo": (repartidor.sexo or "Prefiero no decir") if repartidor else "Prefiero no decir",
                "calificacion_conductor": pedido.calificacion_conductor,
                "resena_conductor": pedido.resena_conductor or "",
                "calificacion_cliente": pedido.calificacion_cliente,
                "resena_cliente": pedido.resena_cliente or "",
                "notificado_conductor_fin": bool(pedido.notificado_conductor_fin)
            }), 200
        return jsonify({"error": "Pedido no encontrado"}), 404
    except Exception as e:
        print("ERROR EN OBTENER PEDIDO:\n", traceback.format_exc(), flush=True)
        return jsonify({"error": str(e)}), 500


@app.route('/pedidos_disponibles', methods=['GET'])
@app.route('/api/delivery/pedidos_disponibles', methods=['GET'])
def pedidos_disponibles():
    try:
        tipo = request.args.get('tipo', 'inmediatos').strip().lower()
        filtro_vehiculo_raw = request.args.get('tipo_vehiculo', '').strip().lower()
        filtro_vehiculo = filtro_vehiculo_raw if filtro_vehiculo_raw in ('moto', 'carro') else ''
        repartidor_id_q = (
            request.args.get('repartidor_id')
            or request.args.get('conductor_id')
            or request.args.get('user_id')
            or ''
        ).strip()
        lat_q = request.args.get('lat') or request.args.get('latitud')
        lng_q = request.args.get('lng') or request.args.get('longitud')
        radio_q = request.args.get('radio_km')
        incluir_extendido = str(request.args.get('incluir_extendido', 'false')).strip().lower() in ('true', '1', 'si', 'yes')

        # Si el conductor consultando ya tiene una carrera en curso, no le devolvemos carreras nuevas inmediatas
        _expirar_pagos_bnc_vencidos()
        bloqueado_efectivo_rep = False
        if repartidor_id_q:
            try:
                bloqueado_efectivo_rep = _calcular_saldo_contable_conductor(int(repartidor_id_q)) <= -TOPE_DEUDA_EFECTIVO_USD
            except (ValueError, TypeError):
                bloqueado_efectivo_rep = False

        if repartidor_id_q and tipo != 'agendados':
            if _obtener_carrera_activa_conductor(repartidor_id_q) is not None:
                return jsonify([]), 200

        rep_check = _get_by_id(Usuario, repartidor_id_q) if repartidor_id_q else None
        if rep_check:
            if getattr(rep_check, 'cuenta_suspendida', False):
                return jsonify([]), 200
            if tipo != 'agendados' and getattr(rep_check, 'en_linea', True) is False:
                return jsonify([]), 200

        # Heartbeat pasivo de ubicación del conductor + preferencia de radio ($0 costo en APIs)
        lat_conductor = None
        lng_conductor = None
        radio_normal_km = RADIO_RADAR_DEFAULT_KM
        if rep_check:
            radio_normal_km = _normalizar_radio_radar_km(
                getattr(rep_check, 'radio_radar_km', RADIO_RADAR_DEFAULT_KM)
            )
        if radio_q is not None and str(radio_q).strip() != '':
            radio_normal_km = _normalizar_radio_radar_km(radio_q, default=radio_normal_km)

        if _coord_valida(lat_q, lng_q):
            lat_conductor = float(lat_q)
            lng_conductor = float(lng_q)
            if rep_check:
                try:
                    hubo_cambio = (
                        not _coord_valida(rep_check.latitud, rep_check.longitud)
                        or _calcular_haversine_km(rep_check.latitud, rep_check.longitud, lat_conductor, lng_conductor) >= 0.05
                        or abs(float(getattr(rep_check, 'radio_radar_km', RADIO_RADAR_DEFAULT_KM) or RADIO_RADAR_DEFAULT_KM) - radio_normal_km) >= 0.1
                    )
                    if hubo_cambio:
                        rep_check.latitud = lat_conductor
                        rep_check.longitud = lng_conductor
                        rep_check.radio_radar_km = radio_normal_km
                        rep_check.ultima_conexion = datetime.utcnow()
                        db.session.commit()
                except Exception:
                    db.session.rollback()
        elif rep_check and _coord_valida(rep_check.latitud, rep_check.longitud):
            lat_conductor = float(rep_check.latitud)
            lng_conductor = float(rep_check.longitud)

        radio_filtro_activo_km = (
            RADIO_RADAR_MAX_EXTENDIDO_KM if incluir_extendido else radio_normal_km
        )

        if tipo == 'agendados':
            pedidos = Pedido.query.filter(
                Pedido.estado == 'agendado',
                Pedido.repartidor_id.is_(None)
            ).order_by(Pedido.fecha_creacion.desc()).all()
        else:
            pedidos = Pedido.query.filter(
                Pedido.estado.in_(['pendiente', 'listo_para_entrega'])
            ).order_by(Pedido.fecha_creacion.desc()).all()

        resultado = []

        for p in pedidos:
            texto_dir = (p.direccion_entrega or "").lower()
            if "dirección no registrada" in texto_dir or "direccion no registrada" in texto_dir:
                continue
            if repartidor_id_q and _usuarios_bloqueados_mutuamente(p.id_usuario, repartidor_id_q):
                continue

            meta = p.datos_pago if isinstance(p.datos_pago, dict) else {}
            fecha_prog = str(meta.get("fecha_programada") or "").strip()
            hora_prog = str(meta.get("hora_programada") or "").strip()

            if tipo != 'agendados' and fecha_prog:
                continue

            vehiculo_pedido = _extraer_tipo_vehiculo_pedido(p)
            dist_km = _extraer_distancia_km_pedido(p)

            if filtro_vehiculo == 'carro':
                if vehiculo_pedido != 'carro':
                    continue
                if rep_check:
                    c_chk = Conductor.query.filter_by(user_id=rep_check.id).first()
                    if not _estado_vehiculos_conductor(c_chk, rep_check)["carro_aprobado"]:
                        continue
            elif filtro_vehiculo == 'moto':
                if vehiculo_pedido != 'moto':
                    continue

            metodo_p = str(meta.get("metodo") or "Pago Móvil BNC")
            es_efec_p = es_metodo_efectivo(metodo_p)
            if bloqueado_efectivo_rep and es_efec_p:
                continue

            lat_orig_p = float(meta.get("latitud_origen", p.latitud_actual or 10.3444))
            lng_orig_p = float(meta.get("longitud_origen", p.longitud_actual or -67.0433))

            dist_recogida_lineal_km = None
            dist_recogida_vial_km = None
            eta_recogida_min = None
            fuera_de_rango = False
            zona_radar = "sin_gps"

            if lat_conductor is not None and lng_conductor is not None:
                est_rec = _estimar_recogida_conductor(
                    lat_conductor, lng_conductor, lat_orig_p, lng_orig_p
                )
                if est_rec:
                    dist_recogida_lineal_km = est_rec["distancia_lineal_km"]
                    dist_recogida_vial_km = est_rec["distancia_vial_km"]
                    eta_recogida_min = est_rec["eta_min"]

                    if tipo == 'agendados':
                        # Agendados permiten más distancia pero filtran otros estados/países (>120 km)
                        if dist_recogida_lineal_km > RADIO_AGENDADOS_MAX_KM:
                            continue
                        fuera_de_rango = dist_recogida_lineal_km > radio_normal_km
                    else:
                        # Inmediatos: tope duro de 25 km (o radio seleccionado ≤ 10 km si no pidió zona extendida)
                        if dist_recogida_lineal_km > radio_filtro_activo_km:
                            continue
                        fuera_de_rango = dist_recogida_lineal_km > radio_normal_km

                    if dist_recogida_lineal_km <= 4.0:
                        zona_radar = "cerca"
                    elif dist_recogida_lineal_km <= radio_normal_km:
                        zona_radar = "media"
                    else:
                        zona_radar = "extendida"

            cliente = _get_by_id(Usuario, p.id_usuario)
            envio_info = _extraer_datos_envio_pedido(p)
            mi_oferta_pend = None
            if repartidor_id_q:
                try:
                    of_mia = OfertaPrecio.query.filter_by(
                        pedido_id=p.id,
                        conductor_id=int(repartidor_id_q),
                        estado='pendiente'
                    ).order_by(OfertaPrecio.created_at.desc()).first()
                    if of_mia:
                        mi_oferta_pend = {
                            "id": of_mia.id,
                            "monto_ofertado_usd": round(float(of_mia.monto_ofertado_usd or 0.0), 2),
                            "tipo_propuesta": of_mia.tipo_propuesta,
                        }
                except Exception:
                    mi_oferta_pend = None
            tarifa_tab_p = round(
                float(meta.get("tarifa_tabulador_usd") or _calcular_tarifa_tabulador_usd(vehiculo_pedido, dist_km or 1.0)),
                2,
            )
            resultado.append({
                "id": p.id,
                "es_envio": envio_info["es_envio"],
                "objeto_descripcion": envio_info["objeto_descripcion"],
                "foto_paquete_url": envio_info["foto_paquete_url"],
                "paquete_verificado_conductor": envio_info["paquete_verificado_conductor"],
                "paquete_verificado_at": envio_info["paquete_verificado_at"],
                "cliente": p.id_usuario,
                "direccion": p.direccion_entrega,
                "origen": meta.get("origen", "Ubicación del cliente"),
                "destino": meta.get("destino", p.direccion_entrega),
                "tipo_servicio": meta.get("tipo_servicio", "Viajes"),
                "tipo_vehiculo": vehiculo_pedido,
                "metodo_pago": metodo_p,
                "es_efectivo": es_efec_p,
                "monto_ves": float(meta.get("monto_ves") or 0.0),
                "distancia_km": f"{dist_km:.2f}" if dist_km is not None else str(meta.get("distancia_km", "--")),
                "distancia_recogida_lineal_km": dist_recogida_lineal_km,
                "distancia_recogida_km": dist_recogida_vial_km,
                "eta_recogida_min": eta_recogida_min,
                "fuera_de_rango": fuera_de_rango,
                "zona_radar": zona_radar,
                "radio_normal_km": radio_normal_km,
                "total": p.total,
                "tarifa_tabulador_usd": tarifa_tab_p,
                "tarifa_base_km_usd": round(float(meta.get("tarifa_base_km_usd") or tarifa_tab_p), 2),
                "recargo_equipaje_usd": round(float(meta.get("recargo_equipaje_usd") or 0.0), 2),
                "cantidad_pasajeros": int(meta.get("cantidad_pasajeros") or 1),
                "equipaje_pesado": bool(meta.get("equipaje_pesado", False)),
                "tipo_equipaje": str(meta.get("tipo_equipaje") or ("pesado" if meta.get("equipaje_pesado") else "ligero")),
                "es_horario_nocturno": _estado_horario_nocturno()["es_horario_nocturno"],
                "es_oferta_cliente": bool(meta.get("es_oferta_cliente", False)),
                "mi_oferta_pendiente": mi_oferta_pend,
                "estado": p.estado,
                "fecha_programada": fecha_prog,
                "hora_programada": hora_prog,
                "latitud_origen": lat_orig_p,
                "longitud_origen": lng_orig_p,
                "latitud_destino": p.latitud_destino or 10.3495,
                "longitud_destino": p.longitud_destino or -67.0401,
                "datos_pago": p.datos_pago,
                "usuario_nombre": cliente.nombre if cliente else "Cliente",
                "cliente_nombre": cliente.nombre if cliente else "Cliente",
                "cliente_sexo": (cliente.sexo or "Prefiero no decir") if cliente else "Prefiero no decir",
            })

        # Ordenar de más cercano a más lejano cuando hay GPS del conductor
        if lat_conductor is not None and lng_conductor is not None:
            resultado.sort(
                key=lambda item: (
                    item["distancia_recogida_lineal_km"]
                    if item["distancia_recogida_lineal_km"] is not None
                    else 999999.0
                )
            )
        return jsonify(resultado), 200
    except Exception as e:
        print("ERROR EN PEDIDOS DISPONIBLES:\n", traceback.format_exc(), flush=True)
        return jsonify({"mensaje": str(e)}), 500


@app.route('/aceptar_pedido/<int:pedido_id>', methods=['POST'])
@app.route('/aceptar_pedido', methods=['POST'])
def aceptar_pedido(pedido_id=None):
    try:
        datos = request.get_json()
        if not datos:
            return jsonify({"status": "error", "mensaje": "Datos vacíos"}), 400

        id_ped = pedido_id if pedido_id else datos.get('pedido_id')
        repartidor_id = datos.get('repartidor_id')

        repartidor = _get_by_id(Usuario, repartidor_id)
        if not repartidor or not repartidor.verificado:
            return jsonify({"status": "error", "error": "Cuenta de repartidor no verificada o inexistente"}), 403
        if getattr(repartidor, 'cuenta_suspendida', False):
            return jsonify({
                "status": "error",
                "codigo": "CUENTA_SUSPENDIDA",
                "mensaje": f"Tu cuenta está suspendida: {repartidor.motivo_suspension or 'Contacta a soporte.'}"
            }), 403
        if getattr(repartidor, 'en_linea', True) is False:
            return jsonify({
                "status": "error",
                "codigo": "CONDUCTOR_FUERA_DE_LINEA",
                "mensaje": "Estás Fuera de línea. Activa el botón 'En línea' en el Radar para aceptar carreras."
            }), 403

        # BLOQUEO ESTRICTO: impedir aceptar otra carrera si ya hay una en curso
        carrera_activa = _obtener_carrera_activa_conductor(repartidor.id)
        if carrera_activa and (not id_ped or int(carrera_activa.id) != int(id_ped)):
            return jsonify({
                "status": "error",
                "codigo": "CARRERA_EN_CURSO",
                "carrera_activa_id": carrera_activa.id,
                "mensaje": f"Ya tienes una carrera en curso (#{carrera_activa.id}). No puedes aceptar otra hasta que el cliente finalice o se cancele.",
                "error": "CARRERA_EN_CURSO"
            }), 409

        pedido = _get_by_id(Pedido, id_ped)
        if pedido and _usuarios_bloqueados_mutuamente(pedido.id_usuario, repartidor.id):
            return jsonify({
                "status": "error",
                "codigo": "USUARIO_BLOQUEADO",
                "mensaje": "No puedes aceptar esta carrera porque existe un bloqueo activo entre ambos usuarios."
            }), 403
        if pedido and pedido.estado in ['pendiente', 'listo_para_entrega', 'agendado']:
            if pedido.estado == 'agendado' and pedido.repartidor_id is not None:
                return jsonify({"status": "error", "mensaje": "Este viaje agendado ya fue aceptado por otro conductor"}), 404

            conductor = Conductor.query.filter_by(user_id=repartidor.id).first()
            if conductor:
                veh_estado = _estado_vehiculos_conductor(conductor, repartidor)
                vehiculo_pedido = _extraer_tipo_vehiculo_pedido(pedido)
                dist_km = _extraer_distancia_km_pedido(pedido)

                if vehiculo_pedido == 'carro':
                    if not veh_estado["carro_aprobado"] or veh_estado["vehiculo_activo"] != 'carro':
                        return jsonify({
                            "status": "error",
                            "mensaje": "Esta carrera es para Carro. Debes tener Carro aprobado y activo en tu perfil."
                        }), 403
                    # Carro habilitado desde cualquier distancia ($3.50 mín. 0-3 km; $1.20/km > 3 km)
                else:
                    if not veh_estado["moto_aprobada"] or veh_estado["vehiculo_activo"] != 'moto':
                        return jsonify({
                            "status": "error",
                            "mensaje": "Esta carrera es para Moto. Debes tener Moto aprobada y activa en tu perfil."
                        }), 403

            meta = dict(pedido.datos_pago) if isinstance(pedido.datos_pago, dict) else {}
            es_agendado = (pedido.estado == 'agendado') or bool(meta.get("fecha_programada"))
            metodo_p = str(meta.get("metodo") or meta.get("metodo_pago") or "Pago Móvil BNC").strip()
            es_efec = es_metodo_efectivo(metodo_p)

            if es_efec:
                saldo_cond = _calcular_saldo_contable_conductor(repartidor.id)
                if saldo_cond <= -TOPE_DEUDA_EFECTIVO_USD:
                    return jsonify({
                        "status": "error",
                        "codigo": "DEUDA_EFECTIVO_EXCEDIDA",
                        "mensaje": f"Tienes un saldo pendiente de ${saldo_cond:.2f} USD (tope -${TOPE_DEUDA_EFECTIVO_USD:.2f}). Acepta viajes con Pago Móvil BNC para cubrir tu saldo automáticamente."
                    }), 403

            # Actualizar ubicación del conductor al aceptar y calcular distancia/ETA al cliente
            lat_cond_acc = datos.get('latitud_conductor') or datos.get('latitud')
            lng_cond_acc = datos.get('longitud_conductor') or datos.get('longitud')
            if _coord_valida(lat_cond_acc, lng_cond_acc):
                repartidor.latitud = float(lat_cond_acc)
                repartidor.longitud = float(lng_cond_acc)
                repartidor.ultima_conexion = datetime.utcnow()
                pedido.latitud_actual = float(lat_cond_acc)
                pedido.longitud_actual = float(lng_cond_acc)
            elif _coord_valida(repartidor.latitud, repartidor.longitud):
                pedido.latitud_actual = float(repartidor.latitud)
                pedido.longitud_actual = float(repartidor.longitud)

            dist_cond_vial = None
            eta_cond_min = None
            aceptado_ext = False
            lat_o_ped, lng_o_ped = _obtener_coords_origen_pedido(pedido)
            if lat_o_ped is not None and _coord_valida(repartidor.latitud, repartidor.longitud):
                est_acc = _estimar_recogida_conductor(
                    repartidor.latitud, repartidor.longitud, lat_o_ped, lng_o_ped
                )
                if est_acc:
                    dist_cond_vial = est_acc["distancia_vial_km"]
                    eta_cond_min = est_acc["eta_min"]
                    aceptado_ext = est_acc["distancia_lineal_km"] > RADIO_RADAR_MAX_NORMAL_KM
                    meta["distancia_conductor_km"] = dist_cond_vial
                    meta["eta_conductor_min"] = eta_cond_min
                    meta["aceptado_zona_extendida"] = aceptado_ext

            requiere_pago_bnc = (not es_agendado) and (not es_efec) and (meta.get("pago_estado") != "pagado")
            monto_ves_congelado = float(meta.get("monto_ves") or 0.0)
            tasa_congelada = float(pedido.tasa_bcv_cierre or meta.get("tasa_bcv") or 0.0)

            if requiere_pago_bnc:
                tasa_actual, _ = obtener_tasa_bcv_actual()
                if tasa_actual > 0:
                    tasa_congelada = tasa_actual
                if tasa_congelada > 0:
                    monto_ves_congelado = round(float(pedido.total or 0.0) * tasa_congelada, 2)
                expira_dt = datetime.utcnow() + timedelta(minutes=MINUTOS_EXPIRACION_PAGO_BNC)
                meta["tasa_bcv"] = tasa_congelada
                meta["monto_ves"] = monto_ves_congelado
                meta["pago_estado"] = "esperando_pago"
                meta["pago_expira_ts"] = expira_dt.timestamp()
                meta["pago_expira_ve"] = utc_a_venezuela_str(expira_dt, "%I:%M %p")
                pedido.tasa_bcv_cierre = tasa_congelada
                pedido.datos_pago = dict(meta)
                nuevo_estado = 'esperando_pago'
            else:
                meta["pago_estado"] = "efectivo_al_finalizar" if es_efec else meta.get("pago_estado", "pagado")
                pedido.datos_pago = dict(meta)
                nuevo_estado = 'agendado' if es_agendado else 'en camino'

            pedido.repartidor_id = int(repartidor_id)
            pedido.estado = nuevo_estado
            OfertaPrecio.query.filter_by(pedido_id=pedido.id, estado='pendiente').update(
                {'estado': 'expirada', 'resuelto_at': datetime.utcnow()},
                synchronize_session=False
            )
            db.session.commit()

            cliente = _get_by_id(Usuario, pedido.id_usuario)
            nombre_cond_formal = _formatear_nombre_con_genero(repartidor.nombre, repartidor.sexo)

            texto_dist_cli = (
                f" (está a {dist_cond_vial:.1f} km • ~{eta_cond_min} min)"
                if (dist_cond_vial is not None and eta_cond_min is not None)
                else ""
            )

            socketio.emit('pedido_tomado', {
                'pedido_id': pedido.id,
                'repartidor_id': repartidor.id,
                'cliente_id': pedido.id_usuario,
                'estado': nuevo_estado,
            })

            if requiere_pago_bnc:
                payload_espera = {
                    'pedido_id': pedido.id,
                    'cliente_id': pedido.id_usuario,
                    'repartidor_id': repartidor.id,
                    'repartidor_nombre': repartidor.nombre,
                    'monto_usd': float(pedido.total or 0.0),
                    'monto_ves': monto_ves_congelado,
                    'tasa_bcv': tasa_congelada,
                    'segundos_restantes': MINUTOS_EXPIRACION_PAGO_BNC * 60,
                    'distancia_conductor_km': dist_cond_vial,
                    'eta_conductor_min': eta_cond_min,
                    'aceptado_zona_extendida': aceptado_ext,
                }
                socketio.emit('viaje_esperando_pago', payload_espera)
                socketio.emit('viaje_esperando_pago', payload_espera, room=f"pedido_{pedido.id}")
                if cliente:
                    _despachar_push_async(
                        cliente.id,
                        titulo="💳 ¡Conductor asignado! Completa tu Pago Móvil BNC",
                        cuerpo=f"{nombre_cond_formal} aceptó tu viaje #{pedido.id}{texto_dist_cli}. Transfiere Bs. {monto_ves_congelado:,.2f} al 0422-3344991 (BNC) en {MINUTOS_EXPIRACION_PAGO_BNC} min.",
                        tipo="viaje_esperando_pago",
                        data_extra={
                            'pedido_id': pedido.id,
                            'monto_ves': f"{monto_ves_congelado:.2f}",
                            'distancia_conductor_km': f"{dist_cond_vial:.1f}" if dist_cond_vial is not None else "",
                            'eta_conductor_min': str(eta_cond_min or ""),
                        },
                        rol_destino="cliente",
                    )
            else:
                payload_acept = {
                    'pedido_id': pedido.id,
                    'cliente_id': pedido.id_usuario,
                    'repartidor_id': repartidor.id,
                    'repartidor_nombre': repartidor.nombre,
                    'estado': nuevo_estado,
                }
                socketio.emit('viaje_aceptado', payload_acept)
                socketio.emit('viaje_aceptado', payload_acept, room=f"pedido_{pedido.id}")
                if cliente:
                    _despachar_push_async(
                        cliente.id,
                        titulo="🚗 ¡Conductor asignado en Jaydi!",
                        cuerpo=f"{nombre_cond_formal} aceptó tu viaje #{pedido.id} y ya va en camino.",
                        tipo="viaje_aceptado",
                        data_extra={'pedido_id': pedido.id},
                        rol_destino="cliente",
                    )

            return jsonify({
                "status": "success",
                "estado_nuevo": nuevo_estado,
                "requiere_pago": requiere_pago_bnc,
                "monto_ves": monto_ves_congelado,
                "segundos_restantes": MINUTOS_EXPIRACION_PAGO_BNC * 60 if requiere_pago_bnc else 0,
                "mensaje": (
                    f"Carrera aceptada. Esperando confirmación de Pago Móvil BNC (Bs. {monto_ves_congelado:,.2f}) antes de iniciar."
                    if requiere_pago_bnc
                    else "Pedido aceptado con éxito"
                ),
                "message": "¡Pedido aceptado!"
            }), 200
        return jsonify({"status": "error", "mensaje": "Pedido no encontrado o ya no disponible", "error": "Pedido ya no disponible"}), 404
    except Exception as e:
        db.session.rollback()
        print("ERROR EN ACEPTAR PEDIDO:\n", traceback.format_exc(), flush=True)
        return jsonify({"status": "error", "mensaje": str(e)}), 500


@app.route('/estado_pedido/<int:id_pedido>', methods=['GET'])
def estado_pedido(id_pedido):
    try:
        _expirar_pagos_bnc_vencidos()
        pedido = _get_by_id(Pedido, id_pedido)
        if pedido:
            cliente = _get_by_id(Usuario, pedido.id_usuario)
            repartidor = _get_by_id(Usuario, pedido.repartidor_id) if pedido.repartidor_id else None
            meta = pedido.datos_pago if isinstance(pedido.datos_pago, dict) else {}
            metodo_p = str(meta.get("metodo") or "Pago Móvil BNC")
            envio_info = _extraer_datos_envio_pedido(pedido)
            cercania_cond = _extraer_info_cercania_conductor_pedido(pedido, repartidor) if pedido.repartidor_id else {
                "distancia_conductor_km": None,
                "eta_conductor_min": None,
                "aceptado_zona_extendida": False,
            }

            return jsonify({
                "id": pedido.id,
                "distancia_conductor_km": cercania_cond["distancia_conductor_km"],
                "eta_conductor_min": cercania_cond["eta_conductor_min"],
                "aceptado_zona_extendida": cercania_cond["aceptado_zona_extendida"],
                "es_envio": envio_info["es_envio"],
                "objeto_descripcion": envio_info["objeto_descripcion"],
                "foto_paquete_url": envio_info["foto_paquete_url"],
                "paquete_verificado_conductor": envio_info["paquete_verificado_conductor"],
                "paquete_verificado_at": envio_info["paquete_verificado_at"],
                "estado": pedido.estado,
                "tiene_conductor": pedido.repartidor_id is not None,
                "metodo_pago": metodo_p,
                "es_efectivo": es_metodo_efectivo(metodo_p),
                "pago_estado": meta.get("pago_estado", "pagado" if pedido.estado == 'en camino' else pedido.estado),
                "pago_confirmado": meta.get("pago_estado") == "pagado",
                "pago_segundos_restantes": _segundos_restantes_pago(meta) if pedido.estado == 'esperando_pago' else 0,
                "pago_referencia": str(meta.get("referencia") or ""),
                "telefono_pagador": str(meta.get("telefono_pagador") or ""),
                "tasa_bcv": float(pedido.tasa_bcv_cierre or meta.get("tasa_bcv") or 0.0),
                "monto_ves": float(meta.get("monto_ves") or 0.0),
                "origen": meta.get("origen", "Ubicación del cliente"),
                "destino": meta.get("destino", pedido.direccion_entrega),
                "tipo_servicio": meta.get("tipo_servicio", "Viajes"),
                "tipo_vehiculo": _extraer_tipo_vehiculo_pedido(pedido),
                "repartidor_id": pedido.repartidor_id,
                "cliente_id": pedido.id_usuario,
                "latitud_origen": float(meta.get("latitud_origen", 10.3444)),
                "longitud_origen": float(meta.get("longitud_origen", -67.0433)),
                "latitud_actual": pedido.latitud_actual or 10.3444,
                "longitud_actual": pedido.longitud_actual or -67.0433,
                "latitud_destino": pedido.latitud_destino or 10.3495,
                "longitud_destino": pedido.longitud_destino or -67.0401,
                "usuario_nombre": cliente.nombre if cliente else "Cliente",
                "cliente_nombre": cliente.nombre if cliente else "Cliente",
                "cliente_sexo": (cliente.sexo or "Prefiero no decir") if cliente else "Prefiero no decir",
                "repartidor_nombre": repartidor.nombre if repartidor else "Conductor",
                "repartidor_sexo": (repartidor.sexo or "Prefiero no decir") if repartidor else "Prefiero no decir",
                "total": float(pedido.total or 0.0),
                "tarifa_tabulador_usd": round(float(meta.get("tarifa_tabulador_usd") or pedido.total or 0.0), 2),
                "recargo_equipaje_usd": round(float(meta.get("recargo_equipaje_usd") or 0.0), 2),
                "cantidad_pasajeros": int(meta.get("cantidad_pasajeros") or 1),
                "equipaje_pesado": bool(meta.get("equipaje_pesado", False)),
                "es_horario_nocturno": _estado_horario_nocturno()["es_horario_nocturno"],
                "latitud_cliente_actual": meta.get("latitud_cliente_actual"),
                "longitud_cliente_actual": meta.get("longitud_cliente_actual"),
                "es_oferta_cliente": bool(meta.get("es_oferta_cliente", False)),
                "ofertas_pendientes": _obtener_ofertas_pendientes_pedido(pedido.id) if pedido.estado == 'pendiente' else [],
                "propina_usd": round(float(pedido.propina_usd or 0.0), 2),
                "calificacion_conductor": pedido.calificacion_conductor,
                "resena_conductor": pedido.resena_conductor or "",
                "calificacion_cliente": pedido.calificacion_cliente,
                "resena_cliente": pedido.resena_cliente or "",
                "notificado_conductor_fin": bool(pedido.notificado_conductor_fin)
            }), 200
        return jsonify({"mensaje": "Pedido no encontrado"}), 404
    except Exception as e:
        print("ERROR EN ESTADO PEDIDO:\n", traceback.format_exc(), flush=True)
        return jsonify({"mensaje": str(e)}), 500


@app.route('/actualizar_ubicacion', methods=['POST'])
def actualizar_ubicacion_post():
    try:
        datos = request.get_json()
        if not datos:
            return jsonify({"mensaje": "Sin datos"}), 400

        lat = datos.get('latitud')
        lng = datos.get('longitud')
        rol = str(datos.get('rol') or 'conductor').strip().lower()
        ahora_utc = datetime.utcnow()
        nocturno = _estado_horario_nocturno()

        pedido = _get_by_id(Pedido, datos.get('id_pedido') or datos.get('pedido_id'))
        if pedido:
            meta = dict(pedido.datos_pago) if isinstance(pedido.datos_pago, dict) else {}
            if rol == 'cliente':
                cli_u = _get_by_id(Usuario, pedido.id_usuario)
                if cli_u and _coord_valida(lat, lng):
                    cli_u.latitud = float(lat)
                    cli_u.longitud = float(lng)
                    cli_u.ultima_conexion = ahora_utc
                if _coord_valida(lat, lng):
                    meta['latitud_cliente_actual'] = float(lat)
                    meta['longitud_cliente_actual'] = float(lng)
                    meta['ultima_ubicacion_cliente_ve'] = utc_a_venezuela_str(ahora_utc)
                    pedido.datos_pago = dict(meta)
                db.session.commit()

                payload_cli = {
                    'id_pedido': pedido.id,
                    'pedido_id': pedido.id,
                    'cliente_id': pedido.id_usuario,
                    'latitud': float(lat) if _coord_valida(lat, lng) else None,
                    'longitud': float(lng) if _coord_valida(lat, lng) else None,
                    'rol': 'cliente',
                    'es_horario_nocturno': nocturno['es_horario_nocturno'],
                }
                socketio.emit('ubicacion_cliente_tiempo_real', payload_cli, room=f"pedido_{pedido.id}")
                socketio.emit('admin_gps_actualizado', payload_cli)
                return jsonify({"status": "ok", "es_horario_nocturno": nocturno['es_horario_nocturno'], "mensaje": "Ubicación del cliente actualizada"}), 200

            if _coord_valida(lat, lng):
                pedido.latitud_actual = float(lat)
                pedido.longitud_actual = float(lng)
            usuario = _get_by_id(Usuario, pedido.repartidor_id) if pedido.repartidor_id else None
            if usuario and _coord_valida(lat, lng):
                usuario.latitud = float(lat)
                usuario.longitud = float(lng)
                usuario.ultima_conexion = ahora_utc
            meta['ultima_ubicacion_conductor_ve'] = utc_a_venezuela_str(ahora_utc)
            if nocturno['es_horario_nocturno']:
                meta['monitoreo_nocturno_activo'] = True
            pedido.datos_pago = dict(meta)
            db.session.commit()

            payload_ubi = {
                'id_pedido': pedido.id,
                'pedido_id': pedido.id,
                'repartidor_id': pedido.repartidor_id,
                'latitud': pedido.latitud_actual,
                'longitud': pedido.longitud_actual,
                'estado': pedido.estado,
                'rol': 'conductor',
                'es_horario_nocturno': nocturno['es_horario_nocturno'],
            }
            socketio.emit('ubicacion_tiempo_real', payload_ubi, room=f"pedido_{pedido.id}")
            socketio.emit('ubicacion_tiempo_real', payload_ubi)
            socketio.emit('admin_gps_actualizado', payload_ubi)
            return jsonify({"status": "ok", "es_horario_nocturno": nocturno['es_horario_nocturno'], "mensaje": "Ubicación actualizada"}), 200
        return jsonify({"mensaje": "Pedido no encontrado"}), 404
    except Exception as e:
        db.session.rollback()
        print("ERROR EN ACTUALIZAR UBICACION:\n", traceback.format_exc(), flush=True)
        return jsonify({"mensaje": str(e)}), 500


@app.route('/api/seguridad/horario_nocturno', methods=['GET'])
def api_estado_horario_nocturno():
    """Informa a la app (cliente y conductor) si aplica monitoreo nocturno (6 PM - 6 AM VE)."""
    return jsonify({"status": "success", **_estado_horario_nocturno()}), 200


@app.route('/api/conductor/gps_vivo', methods=['POST'])
def actualizar_gps_vivo_conductor():
    """Heartbeat GPS continuo del conductor en línea (especialmente en horario nocturno) para el mapa del panel admin."""
    try:
        datos = request.get_json(silent=True) or {}
        uid = datos.get('user_id') or datos.get('conductor_id') or datos.get('repartidor_id')
        lat = datos.get('latitud')
        lng = datos.get('longitud')
        if not uid or not _coord_valida(lat, lng):
            return jsonify({"status": "error", "mensaje": "user_id y coordenadas válidas requeridas"}), 400
        u = _get_by_id(Usuario, uid)
        if not u:
            return jsonify({"status": "error", "mensaje": "Conductor no encontrado"}), 404

        ahora_utc = datetime.utcnow()
        u.latitud = float(lat)
        u.longitud = float(lng)
        u.ultima_conexion = ahora_utc

        carrera = _obtener_carrera_activa_conductor(u.id)
        if carrera:
            carrera.latitud_actual = float(lat)
            carrera.longitud_actual = float(lng)
            meta = dict(carrera.datos_pago) if isinstance(carrera.datos_pago, dict) else {}
            meta['ultima_ubicacion_conductor_ve'] = utc_a_venezuela_str(ahora_utc)
            carrera.datos_pago = dict(meta)

        db.session.commit()
        nocturno = _estado_horario_nocturno()
        socketio.emit('admin_gps_actualizado', {
            'repartidor_id': u.id,
            'pedido_id': carrera.id if carrera else None,
            'latitud': u.latitud,
            'longitud': u.longitud,
            'rol': 'conductor',
            'es_horario_nocturno': nocturno['es_horario_nocturno'],
        })
        return jsonify({
            "status": "success",
            "exito": True,
            "es_horario_nocturno": nocturno['es_horario_nocturno'],
            "mensaje_nocturno": nocturno['mensaje_conductor'],
        }), 200
    except Exception as e:
        db.session.rollback()
        return jsonify({"status": "error", "mensaje": str(e)}), 500


@app.route('/api/cliente/requisitos', methods=['POST'])
def guardar_requisitos_cliente_s3():
    """
    Requisitos obligatorios de seguridad del cliente (dirección de casa + foto cédula + selfie con cédula en S3).
    NO requiere aprobación manual de admin: al completarlos queda habilitado de inmediato para pedir carreras.
    """
    try:
        raw_uid = request.form.get('user_id') or request.form.get('usuario_id')
        if not raw_uid:
            return jsonify({"status": "error", "exito": False, "mensaje": "Falta user_id"}), 400
        usuario = _get_by_id(Usuario, raw_uid)
        if not usuario:
            return jsonify({"status": "error", "exito": False, "mensaje": "Usuario no encontrado"}), 404

        direccion_casa = str(request.form.get('direccion_casa') or '').strip()
        cedula_texto = str(request.form.get('cedula_texto') or request.form.get('cedula') or '').strip()[:30]
        raw_lat = request.form.get('lat_casa')
        raw_lng = request.form.get('lng_casa')

        if len(direccion_casa) < 5:
            return jsonify({"status": "error", "exito": False, "mensaje": "Debes indicar la dirección exacta de tu casa."}), 400

        foto_ced = request.files.get('foto_cedula') or request.files.get('cedula_img')
        selfie_ced = request.files.get('selfie_cedula') or request.files.get('selfie')

        ced_key = (getattr(usuario, 'cedula_foto_cliente_key', None) or '').strip()
        selfie_key = (getattr(usuario, 'selfie_cedula_cliente_key', None) or '').strip()

        if foto_ced and foto_ced.filename != '':
            nueva_ced_key = upload_document_to_s3(foto_ced, foto_ced.filename)
            if not nueva_ced_key:
                return jsonify({"status": "error", "exito": False, "mensaje": "Error subiendo la foto de tu cédula a AWS S3."}), 500
            if ced_key and ced_key != nueva_ced_key:
                delete_document_from_s3(ced_key)
            ced_key = nueva_ced_key

        if selfie_ced and selfie_ced.filename != '':
            nueva_selfie_key = upload_document_to_s3(selfie_ced, selfie_ced.filename)
            if not nueva_selfie_key:
                return jsonify({"status": "error", "exito": False, "mensaje": "Error subiendo tu selfie con cédula a AWS S3."}), 500
            if selfie_key and selfie_key != nueva_selfie_key:
                delete_document_from_s3(selfie_key)
            selfie_key = nueva_selfie_key

        if not ced_key:
            return jsonify({"status": "error", "exito": False, "mensaje": "Debes subir la foto de tu cédula de identidad."}), 400
        if not selfie_key:
            return jsonify({"status": "error", "exito": False, "mensaje": "Debes subir una selfie sosteniendo tu cédula en la mano."}), 400

        usuario.direccion_casa_cliente = direccion_casa
        if cedula_texto:
            usuario.cedula_cliente = cedula_texto
        if _coord_valida(raw_lat, raw_lng):
            usuario.lat_casa_cliente = float(raw_lat)
            usuario.lng_casa_cliente = float(raw_lng)
        usuario.cedula_foto_cliente_key = ced_key
        usuario.selfie_cedula_cliente_key = selfie_key
        usuario.kyc_cliente_completo = True
        usuario.kyc_cliente_completado_at = datetime.utcnow()
        db.session.commit()

        return jsonify({
            "status": "success",
            "exito": True,
            "mensaje": "¡Requisitos de seguridad completados! Ya puedes solicitar viajes y envíos inmediatamente.",
            **_estado_requisitos_cliente(usuario, incluir_urls=False),
        }), 200
    except Exception as e:
        db.session.rollback()
        print("ERROR EN /api/cliente/requisitos:\n", traceback.format_exc(), flush=True)
        return jsonify({"status": "error", "exito": False, "mensaje": str(e)}), 500


@app.route('/api/cliente/requisitos/<int:user_id>', methods=['GET'])
def obtener_requisitos_cliente(user_id):
    usuario = _get_by_id(Usuario, user_id)
    if not usuario:
        return jsonify({"status": "error", "exito": False, "mensaje": "Usuario no encontrado"}), 404
    return jsonify({"status": "success", "exito": True, **_estado_requisitos_cliente(usuario, incluir_urls=False)}), 200


@app.route('/api/cliente/direcciones_favoritas', methods=['POST'])
def guardar_direccion_favorita_cliente():
    """Guarda dirección exacta de Casa o Trabajo con latitud y longitud reales en Neon."""
    try:
        datos = request.get_json(silent=True) or {}
        uid = datos.get('user_id') or datos.get('usuario_id')
        tipo = str(datos.get('tipo') or '').strip().lower()
        nombre = str(datos.get('nombre') or datos.get('direccion') or '').strip()
        lat = datos.get('lat') or datos.get('latitud')
        lng = datos.get('lng') or datos.get('longitud')

        if not uid or tipo not in ('casa', 'trabajo') or not nombre or not _coord_valida(lat, lng):
            return jsonify({"status": "error", "exito": False, "mensaje": "Debes fijar una dirección válida con coordenadas exactas en el mapa."}), 400

        usuario = _get_by_id(Usuario, uid)
        if not usuario:
            return jsonify({"status": "error", "exito": False, "mensaje": "Usuario no encontrado"}), 404

        if tipo == 'casa':
            usuario.direccion_casa_cliente = nombre
            usuario.lat_casa_cliente = float(lat)
            usuario.lng_casa_cliente = float(lng)
        else:
            usuario.direccion_trabajo_cliente = nombre
            usuario.lat_trabajo_cliente = float(lat)
            usuario.lng_trabajo_cliente = float(lng)

        db.session.commit()
        return jsonify({
            "status": "success",
            "exito": True,
            "tipo": tipo,
            "nombre": nombre,
            "lat": float(lat),
            "lng": float(lng),
            "mensaje": f"Dirección exacta de {tipo} guardada correctamente."
        }), 200
    except Exception as e:
        db.session.rollback()
        return jsonify({"status": "error", "exito": False, "mensaje": str(e)}), 500


# --- HISTORIAL Y ADMINISTRACIÓN ---

@app.route('/admin/api/pagos_pendientes', methods=['GET'])
def get_pagos_pendientes():
    try:
        pedidos = Pedido.query.filter_by(estado='verificando_pago').all()
        lista = []
        for p in pedidos:
            pago_seguro = p.datos_pago if p.datos_pago else {"metodo": "No reportado", "referencia": "N/A", "tasa_bcv": 0}
            lista.append({
                "id": p.id,
                "total": float(p.total),
                "datos_pago": pago_seguro
            })
        return jsonify(lista), 200
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route('/admin/aprobar_pago/<int:pedido_id>', methods=['GET'])
def admin_aprobar_pago(pedido_id):
    try:
        pedido = _get_by_id(Pedido, pedido_id)
        if not pedido:
            return jsonify({"error": "Pedido no encontrado"}), 404

        if pedido.estado == 'verificando_pago':
            pedido.estado = 'pendiente'
            db.session.commit()
            try:
                meta = pedido.datos_pago if isinstance(pedido.datos_pago, dict) else {}
                _notificar_conductores_nueva_carrera(
                    pedido,
                    tipo_vehiculo=_extraer_tipo_vehiculo_pedido(pedido),
                    distancia_km=_extraer_distancia_km_pedido(pedido) or 2.0,
                    origen=str(meta.get('origen') or 'Comercio Jaydi'),
                    destino=str(meta.get('destino') or pedido.direccion_entrega or 'Los Teques'),
                    total_usd=float(pedido.total or 0.0),
                )
            except Exception as e_push:
                print(f"⚠️ Aviso push al aprobar pago pedido #{pedido_id}: {e_push}", flush=True)
            return jsonify({
                "status": "success",
                "mensaje": f"Pago del pedido {pedido_id} verificado. Orden enviada a los domiciliarios."
            }), 200
        return jsonify({"aviso": f"El pedido ya ha sido procesado (estado actual: {pedido.estado})"}), 200
    except Exception as e:
        db.session.rollback()
        return jsonify({"error": str(e)}), 500


@app.route('/historial_viajes/<int:repartidor_id>', methods=['GET'])
def historial_viajes(repartidor_id):
    try:
        pedidos = Pedido.query.filter_by(repartidor_id=repartidor_id, estado='entregado').order_by(Pedido.fecha_creacion.desc()).all()
        resultado = []
        for p in pedidos:
            cli = _get_by_id(Usuario, p.id_usuario)
            meta = p.datos_pago if isinstance(p.datos_pago, dict) else {}
            bruto = round(float(p.total or 0.0), 2)
            comision = round(float(p.comision_usd or (bruto * COMISION_PLATAFORMA_PCT / 100.0)), 2)
            neto = round(float(p.neto_conductor_usd or (bruto - comision)), 2)
            envio_info = _extraer_datos_envio_pedido(p)
            resultado.append({
                "id": p.id,
                "es_envio": envio_info["es_envio"],
                "objeto_descripcion": envio_info["objeto_descripcion"],
                "foto_paquete_url": envio_info["foto_paquete_url"],
                "paquete_verificado_conductor": envio_info["paquete_verificado_conductor"],
                "paquete_verificado_at": envio_info["paquete_verificado_at"],
                "direccion": p.direccion_entrega,
                "origen": meta.get("origen", "Ubicación del cliente"),
                "destino": meta.get("destino", p.direccion_entrega),
                "total": bruto,
                "comision_usd": comision,
                "neto_conductor_usd": neto,
                "propina_usd": round(float(p.propina_usd or 0.0), 2),
                "metodo_pago": meta.get("metodo", "Pago Móvil"),
                "fecha": utc_a_venezuela_str(p.fecha_creacion, "%d/%m/%Y %H:%M") if p.fecha_creacion else "",
                "cliente_nombre": cli.nombre if cli else "Cliente",
                "calificacion_conductor": p.calificacion_conductor,
                "resena_conductor": p.resena_conductor or "",
                "calificacion_cliente": p.calificacion_cliente,
                "resena_cliente": p.resena_cliente or ""
            })
        return jsonify(resultado), 200
    except Exception as e:
        print("ERROR EN HISTORIAL:\n", traceback.format_exc(), flush=True)
        return jsonify({"mensaje": str(e)}), 500


@app.route('/admin/api/repartidores', methods=['GET'])
def api_repartidores():
    try:
        repartidores = Usuario.query.filter_by(rol='repartidor').all()
        resultado = []
        for r in repartidores:
            docs = DocumentoRepartidor.query.filter_by(user_id=r.id).all()
            resultado.append({
                "id": r.id,
                "nombre": r.nombre,
                "apellido": r.apellido or "",
                "correo": r.email,
                "email": r.email,
                "telefono": r.telefono,
                "saldo": round(float(r.saldo or 0.0), 2),
                "es_verificado": r.verificado,
                "documentos": [{"tipo": d.tipo_documento, "ruta": d.ruta_archivo_servidor} for d in docs]
            })
        return jsonify(resultado), 200
    except Exception as e:
        print("ERROR EN ADMIN REPARTIDORES:\n", traceback.format_exc(), flush=True)
        return jsonify({"mensaje": str(e)}), 500


@app.route('/admin/aprobar/<int:user_id>', methods=['POST', 'GET'])
def aprobar_repartidor(user_id):
    try:
        u = _get_by_id(Usuario, user_id)
        if u and u.rol == 'repartidor':
            u.verificado = True
            db.session.commit()
            return jsonify({"status": "success", "message": "Repartidor aprobado", "mensaje": "Repartidor aprobado"}), 200
        return jsonify({"status": "error", "mensaje": "Usuario no encontrado o no es repartidor"}), 404
    except Exception as e:
        db.session.rollback()
        print("ERROR EN APROBAR REPARTIDOR:\n", traceback.format_exc(), flush=True)
        return jsonify({"status": "error", "mensaje": str(e)}), 500


@app.route('/verificar_estatus/<int:user_id>', methods=['GET'])
def verificar_estatus(user_id):
    try:
        usuario = _get_by_id(Usuario, user_id)
        if usuario:
            conductor = Conductor.query.filter_by(user_id=user_id).first()
            veh_estado = _estado_vehiculos_conductor(conductor, usuario)
            carrera_activa = _obtener_carrera_activa_conductor(user_id)
            placa_activa = (
                veh_estado["placa_carro"]
                if veh_estado["vehiculo_activo"] == 'carro'
                else veh_estado["placa_moto"]
            ) or (usuario.placa or "")

            return jsonify({
                "status": "success",
                "verificado": usuario.verificado,
                "es_verificado": usuario.verificado,
                "user_status": "aprobado" if usuario.verificado else "pendiente",
                "tipo_vehiculo": (conductor.tipo_vehiculo if conductor else None) or veh_estado["vehiculo_activo"],
                "vehiculo_activo": veh_estado["vehiculo_activo"],
                "moto_aprobada": veh_estado["moto_aprobada"],
                "carro_aprobado": veh_estado["carro_aprobado"],
                "moto_pendiente": veh_estado["moto_pendiente"],
                "carro_pendiente": veh_estado["carro_pendiente"],
                "vehiculos_aprobados": veh_estado["vehiculos_aprobados"],
                "placa_moto": veh_estado["placa_moto"],
                "placa_carro": veh_estado["placa_carro"],
                "placa": placa_activa,
                "tiene_carrera_activa": carrera_activa is not None,
                "carrera_activa_id": carrera_activa.id if carrera_activa else None,
                "en_linea": bool(getattr(usuario, 'en_linea', True)),
                "radio_radar_km": _normalizar_radio_radar_km(getattr(usuario, 'radio_radar_km', RADIO_RADAR_DEFAULT_KM)),
                "cuenta_suspendida": bool(getattr(usuario, 'cuenta_suspendida', False)),
                "motivo_suspension": usuario.motivo_suspension or "",
                "acepto_terminos_conductor": bool(getattr(conductor, 'acepto_terminos_conductor', False)) if conductor else False,
                "terminos_conductor_version": (getattr(conductor, 'terminos_conductor_version', None) or "") if conductor else "",
                "terminos_version_vigente": TERMINOS_VERSION_ACTUAL,
            }), 200
        return jsonify({"status": "error", "mensaje": "Usuario no encontrado"}), 404
    except Exception as e:
        print("ERROR EN VERIFICAR ESTATUS:\n", traceback.format_exc(), flush=True)
        return jsonify({"status": "error", "mensaje": str(e)}), 500


# --- CHAT INTELIGENTE (CON DISPARO PUSH FCM FUERA DE LA APP) ---

@app.route('/api/chat/<int:pedido_id>', methods=['GET'])
def obtener_mensajes(pedido_id):
    try:
        pedido_actual = _get_by_id(Pedido, pedido_id)
        if not pedido_actual:
            return jsonify([]), 200

        if pedido_actual.estado in ['pendiente', 'entregado', 'cancelado'] or not pedido_actual.repartidor_id:
            return jsonify([]), 200

        viajes_en_comun = Pedido.query.filter_by(
            id_usuario=pedido_actual.id_usuario,
            repartidor_id=pedido_actual.repartidor_id
        ).all()

        ids_comunes = [v.id for v in viajes_en_comun]

        mensajes = Mensaje.query.filter(
            Mensaje.pedido_id.in_(ids_comunes)
        ).order_by(Mensaje.fecha.asc()).all()

        return jsonify([_serializar_mensaje_chat(m, formato_flutter=True) for m in mensajes]), 200
    except Exception as e:
        print("ERROR EN OBTENER MENSAJES:\n", traceback.format_exc(), flush=True)
        return jsonify({"mensaje": str(e)}), 500


@app.route('/api/chat/enviar', methods=['POST'])
def enviar_mensaje():
    try:
        datos = request.get_json()
        if not datos:
            return jsonify({"error": "Sin datos"}), 400

        pedido_id = datos.get('pedido_id')
        pedido = _get_by_id(Pedido, pedido_id)
        if not pedido:
            return jsonify({'error': 'Pedido no encontrado'}), 404
        if pedido.estado == 'pendiente' or not pedido.repartidor_id:
            return jsonify({'error': 'El chat se activará cuando un conductor acepte el viaje.'}), 403
        if pedido.estado in ('entregado', 'cancelado'):
            return jsonify({'error': 'El viaje ya finalizó o fue cancelado. Chat archivado.'}), 403

        remitente_tipo = str(datos.get('remitente_tipo') or '').strip().lower()
        if remitente_tipo == 'conductor':
            remitente_tipo = 'repartidor'
        remitente_uid = pedido.id_usuario if remitente_tipo == 'cliente' else pedido.repartidor_id
        remitente_u = _get_by_id(Usuario, remitente_uid)
        if remitente_u and getattr(remitente_u, 'cuenta_suspendida', False):
            return jsonify({'error': 'Cuenta suspendida. No puedes enviar mensajes.'}), 403
        texto = str(datos.get('texto') or '').strip()
        if not texto:
            return jsonify({'error': 'Mensaje vacío'}), 400
        nuevo_mensaje = Mensaje(pedido_id=pedido_id, remitente_tipo=remitente_tipo, texto=texto)
        db.session.add(nuevo_mensaje)
        db.session.commit()

        mensaje_formateado = {
            'id': nuevo_mensaje.id,
            'pedido_id': nuevo_mensaje.pedido_id,
            'remitente_tipo': nuevo_mensaje.remitente_tipo,
            'texto': nuevo_mensaje.texto,
            'fecha': nuevo_mensaje.fecha.strftime('%Y-%m-%d %H:%M:%S')
        }
        socketio.emit('nuevo_mensaje_pedido', mensaje_formateado, room=f"pedido_{pedido_id}")
        _notificar_mensaje_chat_fcm(pedido_id, remitente_tipo, texto, nuevo_mensaje.id)

        return jsonify({'status': 'success', 'mensaje': 'Enviado correctamente'}), 200
    except Exception as e:
        db.session.rollback()
        print("ERROR EN ENVIAR MENSAJE:\n", traceback.format_exc(), flush=True)
        return jsonify({"mensaje": str(e)}), 500


@app.route('/api/chat/enviar_foto', methods=['POST'])
def enviar_foto_chat():
    """Sube una foto de referencia (cámara o galería) a AWS S3, la guarda en el historial y la emite por Socket.IO + FCM."""
    try:
        pedido_id = request.form.get('pedido_id')
        remitente_tipo = str(request.form.get('remitente_tipo') or '').strip().lower()
        caption = str(request.form.get('caption') or '').strip()

        if not pedido_id or remitente_tipo not in ('cliente', 'repartidor', 'conductor'):
            return jsonify({'status': 'error', 'exito': False, 'mensaje': 'Faltan pedido_id o remitente_tipo válido'}), 400

        if remitente_tipo == 'conductor':
            remitente_tipo = 'repartidor'

        pedido = _get_by_id(Pedido, pedido_id)
        if not pedido:
            return jsonify({'status': 'error', 'exito': False, 'mensaje': 'Pedido no encontrado'}), 404
        if pedido.estado == 'pendiente' or not pedido.repartidor_id:
            return jsonify({'status': 'error', 'exito': False, 'mensaje': 'El chat se activará cuando un conductor acepte el viaje.'}), 403
        if pedido.estado in ('entregado', 'cancelado'):
            return jsonify({'status': 'error', 'exito': False, 'mensaje': 'El viaje ya finalizó. Chat archivado.'}), 403

        remitente_uid = pedido.id_usuario if remitente_tipo == 'cliente' else pedido.repartidor_id
        remitente_u = _get_by_id(Usuario, remitente_uid)
        if remitente_u and getattr(remitente_u, 'cuenta_suspendida', False):
            return jsonify({'status': 'error', 'exito': False, 'mensaje': 'Tu cuenta está suspendida.'}), 403

        foto = request.files.get('foto') or request.files.get('imagen') or request.files.get('file')
        if not foto or not foto.filename:
            return jsonify({'status': 'error', 'exito': False, 'mensaje': 'Debes adjuntar una imagen.'}), 400

        s3_key = upload_document_to_s3(foto, foto.filename)
        if not s3_key:
            return jsonify({'status': 'error', 'exito': False, 'mensaje': 'Error subiendo la foto a AWS S3.'}), 500

        nuevo_mensaje = Mensaje(
            pedido_id=pedido.id,
            remitente_tipo=remitente_tipo,
            texto=caption if caption else 'Foto de referencia',
            tipo_mensaje='imagen',
            imagen_key=s3_key,
        )
        db.session.add(nuevo_mensaje)
        db.session.commit()

        mensaje_flutter = _serializar_mensaje_chat(nuevo_mensaje, formato_flutter=True)
        socketio.emit('nuevo_mensaje_pedido', mensaje_flutter, room=f"pedido_{pedido.id}")

        texto_push = f"📷 Foto de referencia: {caption}" if caption else "📷 Envió una foto de referencia de su ubicación"
        _notificar_mensaje_chat_fcm(pedido.id, remitente_tipo, texto_push, nuevo_mensaje.id)

        return jsonify({
            'status': 'success',
            'exito': True,
            'mensaje': mensaje_flutter,
        }), 201
    except Exception as e:
        db.session.rollback()
        print("ERROR ENVIANDO FOTO EN CHAT:\n", traceback.format_exc(), flush=True)
        return jsonify({'status': 'error', 'exito': False, 'mensaje': str(e)}), 500


@app.route('/api/admin/pedido_chat/<int:pedido_id>', methods=['GET'])
def admin_ver_chat_pedido(pedido_id):
    """Permite al panel admin auditar el chat completo (incluyendo fotos de referencia S3) de cualquier pedido."""
    try:
        pedido = _get_by_id(Pedido, pedido_id)
        if not pedido:
            return jsonify({"status": "error", "mensaje": "Pedido no encontrado"}), 404

        mensajes = Mensaje.query.filter_by(pedido_id=pedido.id).order_by(Mensaje.fecha.asc()).all()
        cli = _get_by_id(Usuario, pedido.id_usuario)
        cond = _get_by_id(Usuario, pedido.repartidor_id) if pedido.repartidor_id else None

        return jsonify({
            "status": "success",
            "pedido_id": pedido.id,
            "estado": pedido.estado,
            "destino": pedido.direccion_entrega,
            "total_usd": round(float(pedido.total or 0.0), 2),
            "cliente_nombre": f"{cli.nombre} {cli.apellido or ''}".strip() if cli else "Cliente",
            "conductor_nombre": f"{cond.nombre} {cond.apellido or ''}".strip() if cond else "Sin asignar",
            "mensajes": [_serializar_mensaje_chat(m, formato_flutter=False) for m in mensajes],
        }), 200
    except Exception as e:
        return jsonify({"status": "error", "mensaje": str(e)}), 500


# ==============================================================================
# --- MÓDULO PAGO MÓVIL DEL CLIENTE (REEMBOLSOS), BLOQUEOS Y APELACIONES ---
# ==============================================================================

@app.route('/api/usuario/pago_movil/<int:user_id>', methods=['GET'])
def obtener_pago_movil_cliente(user_id):
    usuario = _get_by_id(Usuario, user_id)
    if not usuario:
        return jsonify({"status": "error", "exito": False, "mensaje": "Usuario no encontrado"}), 404

    banco = (usuario.banco_pago_cliente or "").strip()
    cedula = (usuario.cedula_pago_cliente or "").strip()
    telefono = (usuario.telefono_pago_cliente or "").strip()
    return jsonify({
        "status": "success",
        "exito": True,
        "banco": banco,
        "cedula": cedula,
        "telefono": telefono,
        "completo": bool(banco and cedula and telefono),
    }), 200


@app.route('/api/usuario/pago_movil', methods=['POST'])
def guardar_pago_movil_cliente_endpoint():
    try:
        datos = request.get_json() or {}
        raw_uid = datos.get('user_id')
        banco = str(datos.get('banco') or '').strip()
        cedula = str(datos.get('cedula') or '').strip()
        telefono = str(datos.get('telefono') or '').strip()

        if not raw_uid or not banco or not cedula or not telefono:
            return jsonify({
                "status": "error",
                "exito": False,
                "mensaje": "Debes completar Banco, Cédula/RIF y Teléfono de Pago Móvil."
            }), 400

        usuario = _get_by_id(Usuario, raw_uid)
        if not usuario:
            return jsonify({"status": "error", "exito": False, "mensaje": "Usuario no encontrado"}), 404

        _guardar_pago_movil_cliente(usuario, banco, cedula, telefono)
        db.session.commit()
        return jsonify({
            "status": "success",
            "exito": True,
            "mensaje": "Pago Móvil guardado en tu perfil para futuros reembolsos."
        }), 200
    except Exception as e:
        db.session.rollback()
        print("ERROR GUARDANDO PAGO MOVIL CLIENTE:\n", traceback.format_exc(), flush=True)
        return jsonify({"status": "error", "exito": False, "mensaje": str(e)}), 500


@app.route('/api/usuarios/bloquear', methods=['POST'])
def bloquear_usuario():
    try:
        datos = request.get_json() or {}
        bloqueador_id = datos.get('bloqueador_id')
        bloqueado_id = datos.get('bloqueado_id')
        rol_bloqueador = str(datos.get('rol_bloqueador') or 'cliente').strip().lower()
        motivo = str(datos.get('motivo') or '').strip()
        pedido_id = datos.get('pedido_id')

        if not bloqueador_id or not bloqueado_id:
            return jsonify({"status": "error", "exito": False, "mensaje": "Faltan los IDs de usuario"}), 400
        if int(bloqueador_id) == int(bloqueado_id):
            return jsonify({"status": "error", "exito": False, "mensaje": "No puedes bloquearte a ti mismo"}), 400
        if len(motivo) < 3:
            return jsonify({"status": "error", "exito": False, "mensaje": "Debes escribir el motivo del bloqueo"}), 400

        u1 = _get_by_id(Usuario, bloqueador_id)
        u2 = _get_by_id(Usuario, bloqueado_id)
        if not u1 or not u2:
            return jsonify({"status": "error", "exito": False, "mensaje": "Usuario no encontrado"}), 404

        existente = BloqueoUsuario.query.filter_by(
            bloqueador_id=int(bloqueador_id),
            bloqueado_id=int(bloqueado_id),
            activo=True
        ).first()

        if existente:
            existente.motivo = motivo
            if pedido_id:
                existente.pedido_id = int(pedido_id)
            existente.created_at = datetime.utcnow()
        else:
            nuevo = BloqueoUsuario(
                bloqueador_id=int(bloqueador_id),
                bloqueado_id=int(bloqueado_id),
                rol_bloqueador='conductor' if rol_bloqueador in ('conductor', 'repartidor') else 'cliente',
                pedido_id=int(pedido_id) if pedido_id else None,
                motivo=motivo,
                activo=True,
                created_at=datetime.utcnow(),
            )
            db.session.add(nuevo)

        db.session.commit()
        return jsonify({
            "status": "success",
            "exito": True,
            "mensaje": f"Usuario {u2.nombre} bloqueado y reportado al panel de administración."
        }), 201
    except Exception as e:
        db.session.rollback()
        print("ERROR BLOQUEANDO USUARIO:\n", traceback.format_exc(), flush=True)
        return jsonify({"status": "error", "exito": False, "mensaje": str(e)}), 500


@app.route('/api/usuarios/desbloquear', methods=['POST'])
def desbloquear_usuario():
    try:
        datos = request.get_json() or {}
        bloqueador_id = datos.get('bloqueador_id')
        bloqueado_id = datos.get('bloqueado_id')

        if not bloqueador_id or not bloqueado_id:
            return jsonify({"status": "error", "exito": False, "mensaje": "Faltan IDs de usuario"}), 400

        bloqueos = BloqueoUsuario.query.filter_by(
            bloqueador_id=int(bloqueador_id),
            bloqueado_id=int(bloqueado_id),
            activo=True
        ).all()

        if not bloqueos:
            return jsonify({"status": "success", "exito": True, "mensaje": "El usuario ya estaba desbloqueado"}), 200

        ahora = datetime.utcnow()
        for b in bloqueos:
            b.activo = False
            b.desbloqueado_at = ahora

        db.session.commit()
        return jsonify({
            "status": "success",
            "exito": True,
            "mensaje": "Usuario desbloqueado correctamente."
        }), 200
    except Exception as e:
        db.session.rollback()
        return jsonify({"status": "error", "exito": False, "mensaje": str(e)}), 500


@app.route('/api/usuarios/bloqueados/<int:user_id>', methods=['GET'])
def listar_bloqueados_usuario(user_id):
    try:
        filas = BloqueoUsuario.query.filter_by(
            bloqueador_id=user_id,
            activo=True
        ).order_by(BloqueoUsuario.created_at.desc()).all()

        resultado = []
        for b in filas:
            u = _get_by_id(Usuario, b.bloqueado_id)
            resultado.append({
                "id": b.id,
                "bloqueado_id": b.bloqueado_id,
                "nombre": f"{u.nombre} {u.apellido or ''}".strip() if u else f"Usuario #{b.bloqueado_id}",
                "email": u.email if u else "",
                "rol_bloqueador": b.rol_bloqueador,
                "pedido_id": b.pedido_id,
                "motivo": b.motivo,
                "fecha_ve": utc_a_venezuela_str(b.created_at),
            })
        return jsonify({"status": "success", "exito": True, "bloqueados": resultado}), 200
    except Exception as e:
        return jsonify({"status": "error", "exito": False, "bloqueados": [], "mensaje": str(e)}), 500


@app.route('/api/usuarios/estado_bloqueo', methods=['GET'])
def consultar_estado_bloqueo():
    try:
        u1 = request.args.get('user_id')
        u2 = request.args.get('otro_id')
        if not u1 or not u2:
            return jsonify({"exito": False, "yo_lo_bloquee": False, "bloqueo_mutuo": False}), 200
        a, b = int(u1), int(u2)
        mio = BloqueoUsuario.query.filter_by(bloqueador_id=a, bloqueado_id=b, activo=True).first()
        mutuo = _usuarios_bloqueados_mutuamente(a, b)
        return jsonify({
            "exito": True,
            "yo_lo_bloquee": mio is not None,
            "bloqueo_mutuo": mutuo,
        }), 200
    except Exception:
        return jsonify({"exito": False, "yo_lo_bloquee": False, "bloqueo_mutuo": False}), 200


@app.route('/api/admin/bloqueos', methods=['GET'])
def admin_listar_bloqueos():
    try:
        solo_activos = request.args.get('activo', '').strip().lower()
        q = BloqueoUsuario.query
        if solo_activos == 'true':
            q = q.filter(BloqueoUsuario.activo.is_(True))
        elif solo_activos == 'false':
            q = q.filter(BloqueoUsuario.activo.is_(False))
        filas = q.order_by(BloqueoUsuario.created_at.desc()).limit(150).all()

        out = []
        for b in filas:
            u_blqr = _get_by_id(Usuario, b.bloqueador_id)
            u_blqd = _get_by_id(Usuario, b.bloqueado_id)
            c_blqd = Conductor.query.filter_by(user_id=b.bloqueado_id).first()
            c_blqr = Conductor.query.filter_by(user_id=b.bloqueador_id).first()
            out.append({
                "id": b.id,
                "activo": bool(b.activo),
                "pedido_id": b.pedido_id,
                "rol_bloqueador": b.rol_bloqueador,
                "motivo": b.motivo,
                "fecha_ve": utc_a_venezuela_str(b.created_at),
                "desbloqueado_ve": utc_a_venezuela_str(b.desbloqueado_at) if b.desbloqueado_at else "",
                "bloqueador_id": b.bloqueador_id,
                "bloqueador_nombre": f"{u_blqr.nombre} {u_blqr.apellido or ''}".strip() if u_blqr else f"Usuario #{b.bloqueador_id}",
                "bloqueador_email": u_blqr.email if u_blqr else "",
                "bloqueador_suspendido": bool(getattr(u_blqr, 'cuenta_suspendida', False)) if u_blqr else False,
                "bloqueador_conductor_id": c_blqr.id if c_blqr else None,
                "bloqueado_id": b.bloqueado_id,
                "bloqueado_nombre": f"{u_blqd.nombre} {u_blqd.apellido or ''}".strip() if u_blqd else f"Usuario #{b.bloqueado_id}",
                "bloqueado_email": u_blqd.email if u_blqd else "",
                "bloqueado_suspendido": bool(getattr(u_blqd, 'cuenta_suspendida', False)) if u_blqd else False,
                "bloqueado_motivo_suspension": (u_blqd.motivo_suspension or "") if u_blqd else "",
                "bloqueado_conductor_id": c_blqd.id if c_blqd else None,
                "bloqueado_conductor_estado": c_blqd.estado if c_blqd else None,
            })
        return jsonify(out), 200
    except Exception as e:
        return jsonify({"status": "error", "mensaje": str(e)}), 500


@app.route('/api/admin/usuarios', methods=['GET'])
def admin_listar_usuarios():
    """Directorio completo y paginado de TODOS los clientes y conductores con datos KYC S3 y búsqueda contextual."""
    try:
        solo_susp = (request.args.get('suspendidos') or '').strip().lower()
        rol_filtro = (request.args.get('rol') or '').strip().lower()
        kyc_filtro = (request.args.get('kyc') or '').strip().lower()
        q_txt = (request.args.get('q') or '').strip().lower()
        paginated = str(request.args.get('paginated', '')).strip().lower() in ('1', 'true', 'yes')
        page = max(1, int(request.args.get('page', 1) or 1))
        per_page = min(100, max(5, int(request.args.get('per_page', 25) or 25)))

        query = Usuario.query
        if solo_susp == 'true':
            query = query.filter(Usuario.cuenta_suspendida.is_(True))
        elif solo_susp == 'false':
            query = query.filter(or_(Usuario.cuenta_suspendida.is_(False), Usuario.cuenta_suspendida.is_(None)))

        if q_txt:
            like = f"%{q_txt}%"
            condiciones_q = [
                Usuario.nombre.ilike(like),
                Usuario.apellido.ilike(like),
                Usuario.email.ilike(like),
                Usuario.telefono.ilike(like),
                Usuario.cedula_cliente.ilike(like),
                Usuario.direccion_casa_cliente.ilike(like),
            ]
            if q_txt.isdigit():
                condiciones_q.append(Usuario.id == int(q_txt))
            query = query.filter(or_(*condiciones_q))

        todos_u = query.order_by(Usuario.id.desc()).all()
        conductores_map = {c.user_id: c for c in Conductor.query.all()}

        filtrados = []
        for u in todos_u:
            cond = conductores_map.get(u.id)
            es_cond = cond is not None
            if rol_filtro == 'cliente' and es_cond:
                continue
            if rol_filtro == 'conductor' and not es_cond:
                continue
            req_st = _estado_requisitos_cliente(u, incluir_urls=False)
            if kyc_filtro == 'completo' and not req_st["kyc_cliente_completo"]:
                continue
            if kyc_filtro == 'incompleto' and req_st["kyc_cliente_completo"]:
                continue
            filtrados.append((u, cond))

        total_items = len(filtrados)
        total_pages = max(1, math.ceil(total_items / per_page))
        page = min(page, total_pages)
        slice_u = filtrados[(page - 1) * per_page : page * per_page] if paginated else filtrados

        out = []
        for u, cond in slice_u:
            req_full = _estado_requisitos_cliente(u, incluir_urls=True)
            viajes_cli = Pedido.query.filter_by(id_usuario=u.id).count()
            out.append({
                "id": u.id,
                "nombre": f"{u.nombre} {u.apellido or ''}".strip(),
                "email": u.email,
                "telefono": u.telefono or "",
                "sexo": u.sexo or "Prefiero no decir",
                "rol": "conductor" if cond else (u.rol or "cliente"),
                "verificado_conductor": bool(u.verificado),
                "cuenta_suspendida": bool(getattr(u, 'cuenta_suspendida', False)),
                "motivo_suspension": u.motivo_suspension or "",
                "latitud": u.latitud if _coord_valida(u.latitud, u.longitud) else None,
                "longitud": u.longitud if _coord_valida(u.latitud, u.longitud) else None,
                "ultima_conexion_ve": utc_a_venezuela_str(u.ultima_conexion) if u.ultima_conexion else "",
                "viajes_como_cliente": viajes_cli,
                "viajes_como_conductor": int(u.viajes_completados or 0),
                **req_full,
                "pago_movil_cliente": {
                    "banco": u.banco_pago_cliente or "",
                    "cedula": u.cedula_pago_cliente or "",
                    "telefono": u.telefono_pago_cliente or "",
                    "completo": bool(u.banco_pago_cliente and u.cedula_pago_cliente and u.telefono_pago_cliente),
                },
                "saldo_contable_usd": _calcular_saldo_contable_conductor(u.id) if cond else 0.0,
                "acepto_terminos_cliente": bool(getattr(u, 'acepto_terminos_cliente', False)),
                "terminos_cliente_version": getattr(u, 'terminos_cliente_version', None) or "",
                "terminos_cliente_aceptados_at": utc_a_venezuela_str(u.terminos_cliente_aceptados_at) if getattr(u, 'terminos_cliente_aceptados_at', None) else "",
                "acepto_terminos_conductor": bool(getattr(cond, 'acepto_terminos_conductor', False)) if cond else False,
                "terminos_conductor_version": (getattr(cond, 'terminos_conductor_version', None) or "") if cond else "",
                "terminos_conductor_aceptados_at": utc_a_venezuela_str(cond.terminos_conductor_aceptados_at) if (cond and getattr(cond, 'terminos_conductor_aceptados_at', None)) else "",
            })

        if paginated:
            return jsonify({
                "status": "success",
                "items": out,
                "total": total_items,
                "page": page,
                "per_page": per_page,
                "total_pages": total_pages,
                "has_next": page < total_pages,
                "has_prev": page > 1,
            }), 200
        return jsonify(out), 200
    except Exception as e:
        return jsonify({"status": "error", "mensaje": str(e)}), 500


@app.route('/api/admin/usuario/<int:user_id>/suspender', methods=['POST'])
def admin_suspender_cuenta_usuario(user_id):
    try:
        datos = request.get_json(silent=True) or {}
        motivo = str(datos.get('motivo') or 'Incumplimiento de normas de convivencia y seguridad de Jaydi.').strip()

        usuario = _get_by_id(Usuario, user_id)
        if not usuario:
            return jsonify({"status": "error", "mensaje": "Usuario no encontrado"}), 404

        usuario.cuenta_suspendida = True
        usuario.motivo_suspension = motivo
        usuario.verificado = False

        cond = Conductor.query.filter_by(user_id=user_id).first()
        if cond:
            cond.estado = 'suspended'

        db.session.commit()

        _enviar_push_a_usuario(
            usuario,
            titulo="🚫 Cuenta suspendida por administración",
            cuerpo=f"Motivo: {motivo}",
            tipo="cuenta_suspendida",
            rol_destino="sistema",
        )
        return jsonify({
            "status": "success",
            "mensaje": f"Cuenta de {usuario.nombre} (#{usuario.id}) suspendida correctamente."
        }), 200
    except Exception as e:
        db.session.rollback()
        return jsonify({"status": "error", "mensaje": str(e)}), 500


@app.route('/api/admin/usuario/<int:user_id>/reactivar', methods=['POST'])
def admin_reactivar_cuenta_usuario(user_id):
    try:
        usuario = _get_by_id(Usuario, user_id)
        if not usuario:
            return jsonify({"status": "error", "mensaje": "Usuario no encontrado"}), 404

        usuario.cuenta_suspendida = False
        usuario.motivo_suspension = None

        cond = Conductor.query.filter_by(user_id=user_id).first()
        if cond and (cond.moto_aprobada or cond.carro_aprobado):
            cond.estado = 'approved'
            usuario.verificado = True

        db.session.commit()

        _enviar_push_a_usuario(
            usuario,
            titulo="✅ Cuenta reactivada en Jaydi",
            cuerpo="Tu cuenta fue reactivada por el equipo de administración. Ya puedes usar la app normalmente.",
            tipo="cuenta_reactivada",
            rol_destino="sistema",
        )
        return jsonify({
            "status": "success",
            "mensaje": f"Cuenta de {usuario.nombre} (#{usuario.id}) reactivada correctamente."
        }), 200
    except Exception as e:
        db.session.rollback()
        return jsonify({"status": "error", "mensaje": str(e)}), 500


@app.route('/api/rides/apelar', methods=['POST'])
def crear_apelacion_post_viaje():
    """Permite al cliente apelar un viaje (ej: quedó a mitad de camino o no llegó al destino)."""
    try:
        datos = request.get_json() or {}
        pedido_id = datos.get('pedido_id')
        usuario_id = datos.get('usuario_id')
        motivo = str(datos.get('motivo') or '').strip()
        banco_pago = str(datos.get('banco_pago') or '').strip()
        cedula_pago = str(datos.get('cedula_pago') or '').strip()
        telefono_pago = str(datos.get('telefono_pago') or '').strip()
        guardar_pago_movil = datos.get('guardar_pago_movil', True)

        if not pedido_id or not usuario_id:
            return jsonify({"status": "error", "exito": False, "mensaje": "Falta pedido_id o usuario_id"}), 400
        if len(motivo) < 5:
            return jsonify({"status": "error", "exito": False, "mensaje": "Explica brevemente qué ocurrió en el viaje (mínimo 5 caracteres)."}), 400

        pedido = _get_by_id(Pedido, pedido_id)
        if not pedido:
            return jsonify({"status": "error", "exito": False, "mensaje": "Viaje no encontrado"}), 404
        if int(pedido.id_usuario) != int(usuario_id):
            return jsonify({"status": "error", "exito": False, "mensaje": "No autorizado para apelar este viaje"}), 403

        ya_abierta = Apelacion.query.filter(
            Apelacion.pedido_id == pedido.id,
            Apelacion.cliente_id == int(usuario_id),
            Apelacion.estado.in_(['pendiente', 'aprobada_por_pagar'])
        ).first()
        if ya_abierta:
            if guardar_pago_movil and banco_pago and cedula_pago and telefono_pago:
                cli = _get_by_id(Usuario, usuario_id)
                _guardar_pago_movil_cliente(cli, banco_pago, cedula_pago, telefono_pago)
                db.session.commit()
            return jsonify({
                "status": "error",
                "exito": False,
                "mensaje": f"Ya existe una apelación abierta (#{ya_abierta.id}) para el viaje #{pedido.id}."
            }), 409

        ap = _crear_apelacion_desde_pedido(
            pedido=pedido,
            iniciado_por_id=int(usuario_id),
            rol_iniciador='cliente',
            tipo_evento='reclamo_post_viaje',
            motivo=motivo,
            conductor_id_override=pedido.repartidor_id,
            banco_pago=banco_pago,
            cedula_pago=cedula_pago,
            telefono_pago=telefono_pago,
            guardar_pago_movil=bool(guardar_pago_movil),
        )
        db.session.commit()
        return jsonify({
            "status": "success",
            "exito": True,
            "apelacion_id": ap.id,
            "mensaje": f"Apelación #{ap.id} enviada a soporte. Evaluaremos tu caso y te notificaremos."
        }), 201
    except Exception as e:
        db.session.rollback()
        print("ERROR EN CREAR APELACION:\n", traceback.format_exc(), flush=True)
        return jsonify({"status": "error", "exito": False, "mensaje": str(e)}), 500


@app.route('/api/usuario/apelaciones/<int:user_id>', methods=['GET'])
def listar_apelaciones_usuario(user_id):
    try:
        usuario = _get_by_id(Usuario, user_id)
        if not usuario:
            return jsonify({"status": "error", "exito": False, "apelaciones": []}), 404

        filas = Apelacion.query.filter_by(cliente_id=user_id).order_by(Apelacion.created_at.desc()).limit(50).all()
        lista = []
        for a in filas:
            p = _get_by_id(Pedido, a.pedido_id)
            meta = p.datos_pago if (p and isinstance(p.datos_pago, dict)) else {}
            cond = _get_by_id(Usuario, a.conductor_id) if a.conductor_id else None
            lista.append({
                "id": a.id,
                "pedido_id": a.pedido_id,
                "tipo_evento": a.tipo_evento,
                "rol_iniciador": a.rol_iniciador,
                "motivo": a.motivo,
                "estrellas_otorgadas": a.estrellas_otorgadas,
                "destino": str(meta.get('destino') or (p.direccion_entrega if p else '')),
                "conductor_nombre": f"{cond.nombre} {cond.apellido or ''}".strip() if cond else "Sin asignar",
                "monto_viaje_usd": round(float(a.monto_viaje_usd or 0.0), 2),
                "monto_reembolso_usd": round(float(a.monto_reembolso_usd or 0.0), 2),
                "monto_reembolso_ves": round(float(a.monto_reembolso_ves or 0.0), 2),
                "estado": a.estado,
                "referencia_reembolso": a.referencia_reembolso or "",
                "nota_admin": a.nota_admin or "",
                "banco_reembolso": a.banco_reembolso or usuario.banco_pago_cliente or "",
                "cedula_reembolso": a.cedula_reembolso or usuario.cedula_pago_cliente or "",
                "telefono_reembolso": a.telefono_reembolso or usuario.telefono_pago_cliente or "",
                "fecha_ve": utc_a_venezuela_str(a.created_at),
                "resuelto_ve": utc_a_venezuela_str(a.resuelto_at) if a.resuelto_at else "",
            })

        return jsonify({
            "status": "success",
            "exito": True,
            "pago_movil_guardado": {
                "banco": usuario.banco_pago_cliente or "",
                "cedula": usuario.cedula_pago_cliente or "",
                "telefono": usuario.telefono_pago_cliente or "",
                "completo": bool(usuario.banco_pago_cliente and usuario.cedula_pago_cliente and usuario.telefono_pago_cliente),
            },
            "apelaciones": lista,
        }), 200
    except Exception as e:
        return jsonify({"status": "error", "exito": False, "apelaciones": [], "mensaje": str(e)}), 500


@app.route('/api/admin/apelaciones', methods=['GET'])
def admin_listar_apelaciones():
    try:
        estado = request.args.get('estado', '').strip().lower()
        q = Apelacion.query
        if estado in ('pendiente', 'aprobada_por_pagar', 'reembolso_pagado', 'rechazada'):
            q = q.filter_by(estado=estado)
        filas = q.order_by(Apelacion.created_at.desc()).limit(150).all()

        out = []
        for a in filas:
            p = _get_by_id(Pedido, a.pedido_id)
            meta = p.datos_pago if (p and isinstance(p.datos_pago, dict)) else {}
            cli = _get_by_id(Usuario, a.cliente_id)
            cond = _get_by_id(Usuario, a.conductor_id) if a.conductor_id else None
            cond_perfil = Conductor.query.filter_by(user_id=a.conductor_id).first() if a.conductor_id else None
            msgs = Mensaje.query.filter_by(pedido_id=a.pedido_id).all()
            fotos_count = sum(1 for m in msgs if str(getattr(m, 'tipo_mensaje', 'texto') or 'texto') == 'imagen')

            banco_pm = (a.banco_reembolso or (cli.banco_pago_cliente if cli else '') or '').strip()
            cedula_pm = (a.cedula_reembolso or (cli.cedula_pago_cliente if cli else '') or '').strip()
            tel_pm = (a.telefono_reembolso or (cli.telefono_pago_cliente if cli else '') or '').strip()

            out.append({
                "id": a.id,
                "pedido_id": a.pedido_id,
                "tipo_evento": a.tipo_evento,
                "rol_iniciador": a.rol_iniciador,
                "motivo": a.motivo,
                "estrellas_otorgadas": a.estrellas_otorgadas,
                "estado_pedido": p.estado if p else a.estado_pedido_al_apelar,
                "origen": str(meta.get('origen') or 'Ubicación del cliente'),
                "destino": str(meta.get('destino') or (p.direccion_entrega if p else '')),
                "distancia_al_destino_m": a.distancia_al_destino_m,
                "cliente_id": a.cliente_id,
                "cliente_nombre": f"{cli.nombre} {cli.apellido or ''}".strip() if cli else f"Cliente #{a.cliente_id}",
                "cliente_email": cli.email if cli else "",
                "cliente_telefono": (cli.telefono or "") if cli else "",
                "cliente_suspendido": bool(getattr(cli, 'cuenta_suspendida', False)) if cli else False,
                "conductor_id": a.conductor_id,
                "conductor_perfil_id": cond_perfil.id if cond_perfil else None,
                "conductor_nombre": f"{cond.nombre} {cond.apellido or ''}".strip() if cond else "Sin conductor asignado",
                "conductor_suspendido": bool(getattr(cond, 'cuenta_suspendida', False)) if cond else False,
                "conductor_saldo_contable_usd": _calcular_saldo_contable_conductor(a.conductor_id) if a.conductor_id else 0.0,
                "monto_viaje_usd": round(float(a.monto_viaje_usd or 0.0), 2),
                "monto_reembolso_usd": round(float(a.monto_reembolso_usd or 0.0), 2),
                "monto_descontado_conductor_usd": round(float(a.monto_descontado_conductor_usd or 0.0), 2),
                "tasa_bcv": round(float(a.tasa_bcv or 0.0), 4),
                "monto_reembolso_ves": round(float(a.monto_reembolso_ves or 0.0), 2),
                "pago_movil_cliente": {
                    "banco": banco_pm,
                    "cedula": cedula_pm,
                    "telefono": tel_pm,
                    "completo": bool(banco_pm and cedula_pm and tel_pm),
                },
                "estado": a.estado,
                "referencia_reembolso": a.referencia_reembolso or "",
                "nota_admin": a.nota_admin or "",
                "cantidad_mensajes_chat": len(msgs),
                "cantidad_fotos_chat": fotos_count,
                "fecha_ve": utc_a_venezuela_str(a.created_at),
                "resuelto_ve": utc_a_venezuela_str(a.resuelto_at) if a.resuelto_at else "",
                "pagado_ve": utc_a_venezuela_str(a.pagado_at) if a.pagado_at else "",
            })
        return jsonify(out), 200
    except Exception as e:
        print("ERROR LISTANDO APELACIONES ADMIN:\n", traceback.format_exc(), flush=True)
        return jsonify({"status": "error", "mensaje": str(e)}), 500


@app.route('/api/admin/apelaciones/<int:apelacion_id>/resolver', methods=['POST'])
def admin_resolver_apelacion(apelacion_id):
    """Resuelve una apelación (SÍ = devolver dinero y descontar 100% al chofer; NO = rechazar)."""
    try:
        datos = request.get_json(silent=True) or {}
        decision = str(datos.get('decision') or '').strip().lower()
        nota_admin = str(datos.get('nota_admin') or '').strip()
        descontar_conductor = bool(datos.get('descontar_conductor', True))

        if decision not in ('aprobar', 'rechazar', 'si', 'no'):
            return jsonify({"status": "error", "mensaje": "Decisión inválida (usa 'aprobar' o 'rechazar')"}), 400

        ap = _get_by_id(Apelacion, apelacion_id)
        if not ap:
            return jsonify({"status": "error", "mensaje": "Apelación no encontrada"}), 404
        if ap.estado != 'pendiente':
            return jsonify({"status": "error", "mensaje": f"Esta apelación ya fue resuelta (estado: {ap.estado})"}), 400

        cli = _get_by_id(Usuario, ap.cliente_id)
        cond = _get_by_id(Usuario, ap.conductor_id) if ap.conductor_id else None
        ahora_utc = datetime.utcnow()

        if decision in ('aprobar', 'si'):
            # REGLA CONFIRMADA: se descuenta el 100% total del viaje al chofer y se aprueba reembolso al cliente
            monto_total = round(float(ap.monto_viaje_usd or 0.0), 2)
            tasa = float(ap.tasa_bcv or 0.0)
            if tasa <= 0:
                tasa, _ = obtener_tasa_bcv_actual()
            tasa = round(float(tasa or 0.0), 4)
            monto_ves = round(monto_total * tasa, 2) if tasa > 0 else round(float(ap.monto_reembolso_ves or 0.0), 2)

            ap.estado = 'aprobada_por_pagar'
            ap.monto_reembolso_usd = monto_total
            ap.tasa_bcv = tasa
            ap.monto_reembolso_ves = monto_ves
            ap.nota_admin = nota_admin or 'Apelación aprobada: procede devolución total al cliente.'
            ap.resuelto_at = ahora_utc

            # Actualizar Pago Móvil del cliente desde su perfil si se guardó después
            if cli:
                if not ap.banco_reembolso and cli.banco_pago_cliente:
                    ap.banco_reembolso = cli.banco_pago_cliente
                if not ap.cedula_reembolso and cli.cedula_pago_cliente:
                    ap.cedula_reembolso = cli.cedula_pago_cliente
                if not ap.telefono_reembolso and cli.telefono_pago_cliente:
                    ap.telefono_reembolso = cli.telefono_pago_cliente

            descontado_usd = 0.0
            nuevo_saldo_contable = 0.0
            if ap.conductor_id and descontar_conductor and monto_total > 0:
                tx_existente = WalletTransaccion.query.filter_by(
                    user_id=ap.conductor_id,
                    pedido_id=ap.pedido_id,
                    tipo='descuento_apelacion'
                ).first()

                if not tx_existente:
                    num_recibo = f"JAYDI-APL-{ap.id}-{uuid.uuid4().hex[:5].upper()}"
                    fecha_ve = utc_a_venezuela_str(ahora_utc)
                    conductor_snap = _obtener_snapshot_conductor(ap.conductor_id)
                    cli_nombre = f"{cli.nombre} {cli.apellido or ''}".strip() if cli else f"Cliente #{ap.cliente_id}"

                    recibo_desc = {
                        "tipo_documento": "NOTA DE DÉBITO POR APELACIÓN APROBADA",
                        "numero_recibo": num_recibo,
                        "empresa": EMPRESA_RAZON_SOCIAL,
                        "rif_empresa": EMPRESA_RIF,
                        "pedido_id": ap.pedido_id,
                        "apelacion_id": ap.id,
                        "fecha_hora_ve": fecha_ve,
                        "tasa_bcv": tasa,
                        "cliente_nombre": cli_nombre,
                        "conductor": conductor_snap,
                        "monto_bruto_usd": monto_total,
                        "comision_porcentaje": 0.0,
                        "comision_usd": 0.0,
                        "monto_neto_usd": -monto_total,
                        "monto_bruto_ves": monto_ves,
                        "monto_neto_ves": -monto_ves,
                        "nota_contable": f"Descuento total (-100%) por apelación #{ap.id} aprobada: {ap.nota_admin}",
                    }
                    tx_desc = WalletTransaccion(
                        user_id=ap.conductor_id,
                        rol_cuenta='conductor',
                        pedido_id=ap.pedido_id,
                        contraparte_nombre=cli_nombre,
                        tipo='descuento_apelacion',
                        es_efectivo=False,
                        afecta_saldo=True,
                        monto_bruto_usd=monto_total,
                        comision_porcentaje=0.0,
                        comision_usd=0.0,
                        monto_neto_usd=-monto_total,
                        tasa_bcv=tasa,
                        monto_bruto_ves=monto_ves,
                        comision_ves=0.0,
                        monto_neto_ves=-monto_ves,
                        metodo_pago='Ajuste por Apelación',
                        numero_recibo=num_recibo,
                        descripcion=f"Descuento total por apelación #{ap.id} (Viaje #{ap.pedido_id}): {ap.motivo[:120]}",
                        estado='confirmado',
                        datos_recibo=recibo_desc,
                        created_at=ahora_utc,
                    )
                    db.session.add(tx_desc)
                    db.session.flush()

                descontado_usd = monto_total
                ap.monto_descontado_conductor_usd = descontado_usd
                _recalcular_saldo_conductor(ap.conductor_id)
                nuevo_saldo_contable = _calcular_saldo_contable_conductor(ap.conductor_id)

            db.session.commit()

            if cli:
                tiene_pm = bool(ap.banco_reembolso and ap.cedula_reembolso and ap.telefono_reembolso)
                cuerpo_cli = (
                    f"Tu devolución de ${monto_total:.2f} (Bs. {monto_ves:,.2f}) por el viaje #{ap.pedido_id} fue APROBADA. Se enviará a tu Pago Móvil registrado."
                    if tiene_pm
                    else f"Tu devolución de ${monto_total:.2f} por el viaje #{ap.pedido_id} fue APROBADA. Registra tu Pago Móvil en Cuenta > Mi Pago Móvil para enviarte el reembolso."
                )
                _enviar_push_a_usuario(
                    cli,
                    titulo="✅ ¡Apelación Aprobada • Reembolso!",
                    cuerpo=cuerpo_cli,
                    tipo="apelacion_aprobada",
                    data_extra={'pedido_id': ap.pedido_id, 'apelacion_id': ap.id},
                    rol_destino="cliente",
                )

            if cond and descontado_usd > 0:
                _enviar_push_a_usuario(
                    cond,
                    titulo="⚠️ Descuento por apelación aprobada",
                    cuerpo=f"Se descontó -${descontado_usd:.2f} de tu monedero por la apelación del viaje #{ap.pedido_id}. ({ap.nota_admin})",
                    tipo="descuento_apelacion",
                    data_extra={'pedido_id': ap.pedido_id, 'apelacion_id': ap.id},
                )

            return jsonify({
                "status": "success",
                "mensaje": f"Apelación #{ap.id} APROBADA. Reembolso: ${monto_total:.2f} (Bs. {monto_ves:,.2f}). Descontado al conductor: -${descontado_usd:.2f}.",
                "nuevo_saldo_contable_conductor": nuevo_saldo_contable,
            }), 200
        else:
            ap.estado = 'rechazada'
            ap.monto_reembolso_usd = 0.0
            ap.monto_descontado_conductor_usd = 0.0
            ap.nota_admin = nota_admin or 'Apelación rechazada: el servicio cumplió con su destino o no procede devolución.'
            ap.resuelto_at = ahora_utc
            db.session.commit()

            if cli:
                _enviar_push_a_usuario(
                    cli,
                    titulo="ℹ️ Resolución de tu apelación",
                    cuerpo=f"Tu solicitud por el viaje #{ap.pedido_id} no fue aprobada: {ap.nota_admin}",
                    tipo="apelacion_rechazada",
                    data_extra={'pedido_id': ap.pedido_id, 'apelacion_id': ap.id},
                    rol_destino="cliente",
                )

            return jsonify({
                "status": "success",
                "mensaje": f"Apelación #{ap.id} RECHAZADA. No se realizó devolución ni descuento al conductor."
            }), 200
    except Exception as e:
        db.session.rollback()
        print("ERROR RESOLVIENDO APELACION:\n", traceback.format_exc(), flush=True)
        return jsonify({"status": "error", "mensaje": str(e)}), 500


@app.route('/api/admin/apelaciones/<int:apelacion_id>/marcar_pagado', methods=['POST'])
def admin_marcar_reembolso_pagado(apelacion_id):
    try:
        datos = request.get_json(silent=True) or {}
        ref = str(datos.get('referencia_reembolso') or '').strip()
        nota = str(datos.get('nota_admin') or '').strip()

        ap = _get_by_id(Apelacion, apelacion_id)
        if not ap:
            return jsonify({"status": "error", "mensaje": "Apelación no encontrada"}), 404
        if ap.estado != 'aprobada_por_pagar':
            return jsonify({"status": "error", "mensaje": f"La apelación debe estar en estado aprobada_por_pagar (actual: {ap.estado})"}), 400

        ap.estado = 'reembolso_pagado'
        ap.referencia_reembolso = ref or f"PM-{random.randint(100000, 999999)}"
        if nota:
            ap.nota_admin = f"{ap.nota_admin or ''} | Pago: {nota}".strip(' |')
        ap.pagado_at = datetime.utcnow()
        db.session.commit()

        cli = _get_by_id(Usuario, ap.cliente_id)
        if cli:
            _enviar_push_a_usuario(
                cli,
                titulo="💸 ¡Reembolso enviado por Pago Móvil!",
                cuerpo=f"Se envió Bs. {ap.monto_reembolso_ves:,.2f} (${ap.monto_reembolso_usd:.2f}) a tu Pago Móvil. Ref: {ap.referencia_reembolso}",
                tipo="reembolso_pagado",
                data_extra={'pedido_id': ap.pedido_id, 'apelacion_id': ap.id},
                rol_destino="cliente",
            )

        return jsonify({
            "status": "success",
            "mensaje": f"Reembolso marcado como PAGADO (Ref: {ap.referencia_reembolso})."
        }), 200
    except Exception as e:
        db.session.rollback()
        return jsonify({"status": "error", "mensaje": str(e)}), 500


# --- RUTAS DE SEGURIDAD OTP Y RECUPERACIÓN ---

@app.route('/api/solicitar_otp', methods=['POST'])
def solicitar_otp():
    try:
        data = request.get_json() or {}
        email = data.get('email', '').strip().lower()
        proposito = data.get('proposito', '').strip()

        if not email or not proposito:
            return jsonify({'error': 'Faltan datos'}), 400

        if proposito == 'recuperacion':
            user = Usuario.query.filter_by(email=email).first()
            if not user:
                return jsonify({'error': 'Este correo no está registrado en Jaydi'}), 404

        if proposito == 'registro':
            user = Usuario.query.filter_by(email=email).first()
            if user:
                return jsonify({'error': 'Este correo ya tiene una cuenta activa'}), 400

        codigo = str(random.randint(100000, 999999))
        expiracion = datetime.utcnow() + timedelta(minutes=10)

        CodigoOTP.query.filter_by(email=email, proposito=proposito).delete()

        nuevo_otp = CodigoOTP(email=email, codigo=codigo, proposito=proposito, fecha_expiracion=expiracion)
        db.session.add(nuevo_otp)
        db.session.commit()

        enviar_correo_otp(email, codigo, proposito)
        return jsonify({'mensaje': 'Código enviado con éxito'}), 200
    except Exception as e:
        db.session.rollback()
        print("ERROR EN SOLICITAR OTP:\n", traceback.format_exc(), flush=True)
        return jsonify({'error': f'Error interno en OTP: {str(e)}'}), 500


@app.route('/api/verificar_otp', methods=['POST'])
def verificar_otp():
    try:
        data = request.get_json() or {}
        email = data.get('email', '').strip().lower()
        codigo = data.get('codigo', '').strip()
        proposito = data.get('proposito', '').strip()

        registro_otp = CodigoOTP.query.filter_by(email=email, codigo=codigo, proposito=proposito).first()

        if not registro_otp:
            return jsonify({'error': 'Código incorrecto'}), 400

        if datetime.utcnow() > registro_otp.fecha_expiracion:
            return jsonify({'error': 'Este código ya expiró. Solicita uno nuevo.'}), 400

        db.session.delete(registro_otp)
        db.session.commit()

        return jsonify({'mensaje': 'Identidad verificada exitosamente'}), 200
    except Exception as e:
        db.session.rollback()
        print("ERROR EN VERIFICAR OTP:\n", traceback.format_exc(), flush=True)
        return jsonify({'error': f'Error verificando OTP: {str(e)}'}), 500


@app.route('/api/reset_password', methods=['POST'])
def reset_password():
    try:
        data = request.get_json() or {}
        email = data.get('email', '').strip().lower()
        nueva_clave = data.get('nueva_clave', '')

        user = Usuario.query.filter_by(email=email).first()
        if not user:
            return jsonify({'error': 'Usuario no encontrado'}), 404

        user.password = generate_password_hash(nueva_clave)
        db.session.commit()

        return jsonify({'mensaje': 'Contraseña actualizada. Ya puedes iniciar sesión.'}), 200
    except Exception as e:
        db.session.rollback()
        print("ERROR EN RESET PASSWORD:\n", traceback.format_exc(), flush=True)
        return jsonify({'error': str(e)}), 500


# ==============================================================================
# --- MÓDULO BANCARIO BNC (SNP WEBHOOK PUSH DEV/PROD, C2P, POS VIRTUAL, PROXY) ---
# ==============================================================================

BANCOS_VENEZUELA_BNC = [
    {"codigo": "0191", "nombre": "Banco Nacional de Crédito (BNC)"},
    {"codigo": "0102", "nombre": "Banco de Venezuela"},
    {"codigo": "0105", "nombre": "Banco Mercantil"},
    {"codigo": "0108", "nombre": "BBVA Provincial"},
    {"codigo": "0134", "nombre": "Banesco"},
    {"codigo": "0114", "nombre": "Bancaribe"},
    {"codigo": "0115", "nombre": "Banco Exterior"},
    {"codigo": "0151", "nombre": "BFC Banco Fondo Común"},
    {"codigo": "0163", "nombre": "Banco del Tesoro"},
    {"codigo": "0168", "nombre": "Bancrecer"},
    {"codigo": "0169", "nombre": "R4 Banco Microfinanciero"},
    {"codigo": "0172", "nombre": "Bancamiga"},
    {"codigo": "0174", "nombre": "Banplus"},
    {"codigo": "0175", "nombre": "Banco Digital de los Trabajadores"}
]


def obtener_url_proxy_estatico():
    return (
        os.environ.get('QUOTAGUARDSTATIC_URL') or
        os.environ.get('QUOTAGUARD_URL') or
        ''
    ).strip()


def ejecutar_peticion_bnc_con_ip_estatica(url_destino, payload_dict=None, headers_extra=None, metodo='POST', timeout=30):
    proxy_url = obtener_url_proxy_estatico()
    headers = {
        'Content-Type': 'application/json',
        'Accept': 'application/json',
    }
    if headers_extra:
        headers.update(headers_extra)

    data_bytes = json.dumps(payload_dict).encode('utf-8') if payload_dict is not None else None
    req = urllib.request.Request(url_destino, data=data_bytes, headers=headers, method=metodo)

    contexto_ssl = ssl.create_default_context()
    handlers = [urllib.request.HTTPSHandler(context=contexto_ssl)]

    if proxy_url:
        proxy_handler = urllib.request.ProxyHandler({
            'http': proxy_url,
            'https': proxy_url
        })
        handlers.insert(0, proxy_handler)

    opener = urllib.request.build_opener(*handlers)
    with opener.open(req, timeout=timeout) as resp:
        cuerpo_respuesta = resp.read().decode('utf-8')
        return resp.status, json.loads(cuerpo_respuesta) if cuerpo_respuesta else {}


@app.route('/api/bnc/verificar_ip_salida', methods=['GET'])
def verificar_ip_estatica_salida():
    proxy_url = obtener_url_proxy_estatico()
    try:
        _, data = ejecutar_peticion_bnc_con_ip_estatica(
            'https://api.ipify.org?format=json',
            metodo='GET',
            timeout=15
        )
        return jsonify({
            "status": "success",
            "proxy_quotaguard_configurado": bool(proxy_url),
            "ip_salida_actual": data.get('ip'),
            "ips_autorizadas_bnc": ["3.227.95.35", "34.199.138.158"]
        }), 200
    except Exception as e:
        return jsonify({
            "status": "error",
            "proxy_quotaguard_configurado": bool(proxy_url),
            "mensaje": str(e)
        }), 500


def enmascarar_telefono_bnc(telefono):
    limpio = ''.join(filter(str.isdigit, str(telefono or '')))
    if len(limpio) >= 7:
        return f"{limpio[:4]}****{limpio[-3:]}"
    return "0414****000"


def enmascarar_tarjeta_bnc(numero_tarjeta):
    limpio = ''.join(filter(str.isdigit, str(numero_tarjeta or '')))
    if len(limpio) >= 8:
        return f"**** **** **** {limpio[-4:]}"
    return "**** **** **** 0000"


def normalizar_digitos(valor):
    return ''.join(filter(str.isdigit, str(valor or '')))


def parsear_monto_bnc(valor):
    if valor is None:
        return 0.0
    if isinstance(valor, (int, float)):
        return float(valor)

    texto = re.sub(r'[^\d.,-]', '', str(valor).strip())
    if not texto:
        return 0.0

    try:
        if ',' in texto and '.' in texto:
            if texto.rfind(',') > texto.rfind('.'):
                texto = texto.replace('.', '').replace(',', '.')
            else:
                texto = texto.replace(',', '')
        elif ',' in texto:
            partes = texto.split(',')
            if len(partes) == 2 and len(partes[1]) <= 2:
                texto = texto.replace(',', '.')
            else:
                texto = texto.replace(',', '')
        return float(texto)
    except ValueError:
        return 0.0


def extraer_campo_bnc(datos, nombres_exactos, subcadenas=None):
    if not isinstance(datos, dict):
        return None

    def _aplanar_dicts(obj):
        encontrados = [obj]
        for _, v in obj.items():
            if isinstance(v, dict):
                encontrados.extend(_aplanar_dicts(v))
        return encontrados

    dicts_a_revisar = _aplanar_dicts(datos)
    objetivos = {n.lower().replace('_', '').replace('-', '') for n in nombres_exactos}

    for d in dicts_a_revisar:
        for k, v in d.items():
            if v is None or isinstance(v, (dict, list)):
                continue
            k_norm = str(k).lower().replace('_', '').replace('-', '')
            if k_norm in objetivos and str(v).strip() != '':
                return v

    if subcadenas:
        for d in dicts_a_revisar:
            for k, v in d.items():
                if v is None or isinstance(v, (dict, list)):
                    continue
                k_norm = str(k).lower()
                if any(sub in k_norm for sub in subcadenas) and str(v).strip() != '':
                    return v

    return None


def _extraer_datos_snp_bnc_real(item):
    """
    Parser exacto basado en el payload real de BNC SNP (certificado el 02/12/2026):
      PaymentType, OriginBankReference, DestinyBankReference, Amount, CurrencyCode ('0928'->'VES'),
      OriginBankCode, DestinyBankCode, ClientPhone ('0058...'), ClientID, DebtorID, CommercePhone, Concept, Date, Hour.
    NUNCA confunde CommercePhone con ClientPhone ni OriginBankReference con OriginBankCode.
    """
    if not isinstance(item, dict):
        return None

    # Mapa case-insensitive plano + 1 nivel anidado si el payload viene envuelto
    plano = {}
    def _collect(obj):
        if not isinstance(obj, dict):
            return
        for k, v in obj.items():
            if isinstance(v, dict):
                _collect(v)
            elif v is not None and not isinstance(v, list):
                kn = str(k).lower().replace('_', '').replace('-', '')
                if kn not in plano and str(v).strip() != '':
                    plano[kn] = str(v).strip()
    _collect(item)

    def _pick(*claves):
        for c in claves:
            cn = c.lower().replace('_', '').replace('-', '')
            if cn in plano:
                return plano[cn]
        return ''

    ref_origen = _pick(
        'OriginBankReference', 'referencia', 'reference', 'nroreferencia',
        'numeroreferencia', 'referencenumber', 'referencea', 'controlnumber', 'ref'
    )
    ref_destino = _pick('DestinyBankReference', 'referenceb', 'referencec', 'codigoreferencia')
    referencia_principal = ref_origen or ref_destino or _pick('transactionid', 'movementid', 'idtransaccion', 'idmovimiento', 'id')

    payment_type = (_pick('PaymentType', 'tipopago', 'tipooperacion') or 'P2C').upper()[:20]
    monto_raw = _pick('Amount', 'monto', 'valor', 'importe', 'total', 'montotransaccion', 'montoves')
    monto = parsear_monto_bnc(monto_raw)

    currency_raw = (_pick('CurrencyCode', 'moneda', 'currency', 'tipomoneda', 'divisa') or 'VES').upper()
    if currency_raw in ('0928', '928', 'BS', 'BS.', 'BS.S', 'BS.D', 'VEF'):
        moneda = 'VES'
    else:
        moneda = currency_raw[:10]

    # NUNCA tomar CommercePhone como teléfono del cliente pagador
    telefono_emisor = _pick(
        'ClientPhone', 'telefonoemisor', 'telefonoorigen', 'debtorphone',
        'telefono', 'phone', 'phonenumber', 'cellphone', 'celular', 'nrotelefono'
    )
    # NUNCA tomar DestinyBankCode ni OriginBankReference como banco emisor
    banco_emisor = _pick(
        'OriginBankCode', 'bancoemisor', 'bancoorigen', 'debtorbank',
        'codigobanco', 'bankcode', 'banco', 'bank'
    )
    cedula_emisor = _pick('ClientID', 'DebtorID', 'cedula', 'cedulapagador', 'clientcedula')
    concepto = _pick('Concept', 'concepto', 'descripcion')
    fecha_bnc = _pick('Date', 'fecha')
    hora_bnc = _pick('Hour', 'hora')

    return {
        "referencia": referencia_principal,
        "ref_origen": ref_origen,
        "ref_destino": ref_destino,
        "payment_type": payment_type,
        "monto": round(float(monto or 0.0), 2),
        "moneda": moneda,
        "telefono_emisor": telefono_emisor,
        "telefono_norm": normalizar_telefono_ve(telefono_emisor),
        "banco_emisor": banco_emisor,
        "cedula_emisor": cedula_emisor,
        "concepto": concepto,
        "fecha_bnc": fecha_bnc,
        "hora_bnc": hora_bnc,
    }


def _tx_coincide_referencia(tx, ref_digitos):
    """Verifica coincidencia contra OriginBankReference o DestinyBankReference (mínimo 4 dígitos)."""
    if not tx or len(ref_digitos) < 4:
        return False
    candidatas = [normalizar_digitos(tx.referencia or '')]
    dc = tx.datos_completos if isinstance(tx.datos_completos, dict) else {}
    for k in ('OriginBankReference', 'DestinyBankReference', 'referencia', 'reference'):
        val = normalizar_digitos(dc.get(k, ''))
        if val:
            candidatas.append(val)
    nc = tx.nota_consumo if isinstance(tx.nota_consumo, dict) else {}
    for k in ('referencia_origen', 'referencia_destino', 'codigo_aprobacion'):
        val = normalizar_digitos(nc.get(k, ''))
        if val:
            candidatas.append(val)

    for cand in candidatas:
        if len(cand) >= 4 and (
            cand == ref_digitos
            or cand.endswith(ref_digitos)
            or ref_digitos.endswith(cand)
        ):
            return True
    return False


def _aprobar_pedido_con_transaccion_bnc(pedido, tx, origen_conciliacion="SNP_AUTO"):
    """Concilia atómicamente una TransaccionBNC real con un Pedido y notifica en tiempo real a ambos roles."""
    meta = dict(pedido.datos_pago) if isinstance(pedido.datos_pago, dict) else {}
    ahora_ve_str = ahora_venezuela().strftime('%d/%m/%Y %H:%M:%S')

    tx.pedido_id = pedido.id
    nota = dict(tx.nota_consumo) if isinstance(tx.nota_consumo, dict) else {}
    nota["pedido_id"] = pedido.id
    nota["estado_transaccion"] = "APROBADA"
    nota["conciliado_por"] = origen_conciliacion
    nota["conciliado_en"] = ahora_ve_str
    tx.nota_consumo = dict(nota)

    meta["pago_estado"] = "pagado"
    meta["referencia"] = tx.referencia
    meta["referencia_bnc"] = tx.referencia
    meta["monto_ves_pagado"] = round(float(tx.monto or 0.0), 2)
    meta["telefono_emisor"] = tx.telefono_emisor or meta.get("telefono_pagador") or ""
    meta["banco_emisor"] = tx.banco_emisor or ""
    meta["pago_confirmado_en"] = ahora_ve_str
    meta["conciliado_por"] = origen_conciliacion
    pedido.datos_pago = dict(meta)

    era_tienda = (pedido.estado == 'verificando_pago')
    if era_tienda:
        pedido.estado = 'pendiente'
    elif pedido.estado == 'esperando_pago':
        pedido.estado = 'en camino'

    db.session.commit()

    payload_evento = {
        "ambiente": tx.ambiente,
        "referencia": tx.referencia,
        "monto": round(float(tx.monto or 0.0), 2),
        "moneda": tx.moneda or "VES",
        "pedido_id": pedido.id,
        "cliente_id": pedido.id_usuario,
        "repartidor_id": pedido.repartidor_id,
        "estado_pedido": pedido.estado,
        "conciliado_por": origen_conciliacion,
        "nota_consumo": tx.nota_consumo,
    }
    socketio.emit('pago_bnc_aprobado', payload_evento)
    socketio.emit('pago_bnc_aprobado', payload_evento, room=f"pedido_{pedido.id}")

    # Notificar por FCM al conductor y al cliente
    if era_tienda:
        try:
            _notificar_conductores_nueva_carrera(
                pedido,
                tipo_vehiculo=_extraer_tipo_vehiculo_pedido(pedido),
                distancia_km=_extraer_distancia_km_pedido(pedido) or 2.0,
                origen=str(meta.get('origen') or 'Comercio Jaydi'),
                destino=str(meta.get('destino') or pedido.direccion_entrega or 'Los Teques'),
                total_usd=float(pedido.total or 0.0),
            )
        except Exception as e_push:
            print(f"⚠️ Aviso push pedido tienda #{pedido.id}: {e_push}", flush=True)
    else:
        if pedido.repartidor_id:
            _despachar_push_async(
                pedido.repartidor_id,
                titulo="✅ ¡Pago BNC confirmado • Inicia el viaje!",
                cuerpo=f"Pago Móvil de Bs. {float(tx.monto or 0.0):,.2f} verificado para carrera #{pedido.id}. Ya puedes salir a buscar al cliente.",
                tipo="pago_bnc_aprobado",
                data_extra={'pedido_id': pedido.id, 'referencia': tx.referencia},
            )
        if pedido.id_usuario:
            _despachar_push_async(
                pedido.id_usuario,
                titulo="✅ ¡Pago Móvil BNC aprobado!",
                cuerpo=f"Recibimos Bs. {float(tx.monto or 0.0):,.2f} (Ref: {tx.referencia[-6:]}). Tu conductor ya va en camino.",
                tipo="pago_bnc_aprobado",
                data_extra={'pedido_id': pedido.id, 'referencia': tx.referencia},
                rol_destino="cliente",
            )


def _intentar_auto_conciliar_tx_bnc(tx):
    """
    Intenta conciliar una TransaccionBNC libre contra pedidos en 'esperando_pago' o 'verificando_pago'.
    Orden estricto (siempre validando monto >= monto_esperado - BNC_TOLERANCIA_VES):
      1. Referencia ya reportada en datos_pago del pedido
      2. Teléfono emisor (últimos 10 dígitos) + monto exacto
      3. Monto exacto único (solo si existe exactamente 1 pedido esperando ese monto dentro de ±0.05 Bs)
    """
    if not tx or tx.pedido_id is not None:
        return None
    if tx.ambiente != 'PROD' and not ALLOW_DEV_SNP_CONCILIATION:
        return None

    _expirar_pagos_bnc_vencidos()
    monto_tx = round(float(tx.monto or 0.0), 2)
    tel_tx_norm = normalizar_telefono_ve(tx.telefono_emisor)

    pedidos_espera = Pedido.query.filter(
        Pedido.estado.in_(['esperando_pago', 'verificando_pago'])
    ).order_by(Pedido.fecha_creacion.desc()).all()

    if not pedidos_espera:
        return None

    # 1) Match por referencia ya reportada + monto suficiente
    for p in pedidos_espera:
        meta = p.datos_pago if isinstance(p.datos_pago, dict) else {}
        monto_esp = round(float(meta.get('monto_ves') or 0.0), 2)
        if monto_esp > 0 and monto_tx < (monto_esp - BNC_TOLERANCIA_VES):
            continue
        ref_ped = normalizar_digitos(meta.get('referencia', ''))
        if len(ref_ped) >= 4 and _tx_coincide_referencia(tx, ref_ped):
            return p, "SNP_AUTO_REFERENCIA"

    # 2) Match por teléfono del cliente + monto exacto
    if len(tel_tx_norm) == 10:
        for p in pedidos_espera:
            meta = p.datos_pago if isinstance(p.datos_pago, dict) else {}
            monto_esp = round(float(meta.get('monto_ves') or 0.0), 2)
            if monto_esp <= 0 or abs(monto_tx - monto_esp) > BNC_TOLERANCIA_VES:
                continue
            cli = _get_by_id(Usuario, p.id_usuario)
            telefonos_candidatos = {
                normalizar_telefono_ve(meta.get('telefono_pagador')),
                normalizar_telefono_ve(meta.get('telefono_emisor')),
                normalizar_telefono_ve(cli.telefono_pago_cliente if cli else ''),
                normalizar_telefono_ve(cli.telefono if cli else ''),
            }
            telefonos_candidatos.discard('')
            if tel_tx_norm in telefonos_candidatos:
                return p, "SNP_AUTO_TELEFONO_MONTO"

    # 3) Match por monto exacto único (cero ambigüedad: exactamente 1 pedido esperando ese monto ±0.05 Bs)
    candidatos_monto_exacto = []
    for p in pedidos_espera:
        meta = p.datos_pago if isinstance(p.datos_pago, dict) else {}
        monto_esp = round(float(meta.get('monto_ves') or 0.0), 2)
        if monto_esp > 0 and abs(monto_tx - monto_esp) <= 0.05:
            candidatos_monto_exacto.append(p)

    if len(candidatos_monto_exacto) == 1:
        return candidatos_monto_exacto[0], "SNP_AUTO_MONTO_UNICO"

    return None


def _procesar_webhook_snp(ambiente):
    try:
        api_key_recibida = (request.headers.get('x-api-key') or '').strip()

        if ambiente == 'DEV':
            api_key_esperada = (os.environ.get('BNC_API_KEY_DEV') or 'jaydi_bnc_dev_948271').strip()
        else:
            api_key_esperada = (os.environ.get('BNC_API_KEY') or 'jaydi_bnc_live_837492').strip()

        # En el formulario enviado a BNC, ambos ambientes podían llevar la misma clave live; aceptamos ambas solo en DEV si coincide
        clave_valida = bool(api_key_recibida) and hmac.compare_digest(api_key_recibida, api_key_esperada)
        if not clave_valida and ambiente == 'DEV':
            clave_live = (os.environ.get('BNC_API_KEY') or 'jaydi_bnc_live_837492').strip()
            clave_valida = bool(api_key_recibida) and hmac.compare_digest(api_key_recibida, clave_live)

        if not clave_valida:
            key_mascara = f"{api_key_recibida[:6]}***" if len(api_key_recibida) >= 6 else "***"
            print(f"⚠️ [{ambiente}] Intento no autorizado en Webhook BNC SNP. Header x-api-key: {key_mascara}", flush=True)
            return jsonify({
                "status": "error",
                "ok": False,
                "code": "401",
                "mensaje": f"No autorizado (x-api-key inválida para ambiente {ambiente})"
            }), 401

        datos_banco = request.get_json(silent=True)
        if datos_banco is None:
            raw_body = request.get_data(as_text=True) or ''
            try:
                datos_banco = json.loads(raw_body) if raw_body.strip() else None
            except Exception:
                datos_banco = None

        if not datos_banco:
            print(f"⚠️ [{ambiente}] Webhook BNC SNP recibido con payload vacío o JSON inválido.", flush=True)
            return jsonify({
                "status": "error",
                "ok": False,
                "code": "400",
                "mensaje": "Payload JSON vacío o mal formado"
            }), 400

        print(f">>> [{ambiente}] WEBHOOK BNC SNP RECIBIDO | Payload: {json.dumps(datos_banco, ensure_ascii=False)}", flush=True)

        elementos = datos_banco if isinstance(datos_banco, list) else [datos_banco]
        resultados = []

        for item in elementos:
            if not isinstance(item, dict):
                continue

            parsed = _extraer_datos_snp_bnc_real(item)
            if not parsed or not parsed["referencia"]:
                return jsonify({
                    "status": "error",
                    "ok": False,
                    "code": "400",
                    "mensaje": "Falta el número de referencia en el cuerpo JSON"
                }), 400

            referencia = parsed["referencia"]
            monto = parsed["monto"]
            moneda = parsed["moneda"]
            telefono_emisor = parsed["telefono_emisor"]
            banco_emisor = parsed["banco_emisor"]
            payment_type = parsed["payment_type"]

            referencia_almacenada = f"DEV-{referencia}" if ambiente == 'DEV' else referencia

            tx_existente = TransaccionBNC.query.filter_by(referencia=referencia_almacenada).first()
            if tx_existente:
                resultados.append({
                    "referencia": referencia,
                    "duplicada": True,
                    "ambiente": ambiente,
                    "pedido_conciliado_id": tx_existente.pedido_id
                })
                continue

            ahora_str = ahora_venezuela().strftime('%d/%m/%Y %H:%M:%S')
            nota_consumo = {
                "ambiente": ambiente,
                "tipo_servicio": f"Pago Móvil BNC ({payment_type} - Notificación Push SNP)",
                "payment_type": payment_type,
                "comercio_afiliado": EMPRESA_RAZON_SOCIAL,
                "rif_afiliado": EMPRESA_RIF,
                "banco_receptor": "Banco Nacional de Crédito (BNC - 0191)",
                "telefono_receptor_encriptado": enmascarar_telefono_bnc(EMPRESA_TELEFONO_BNC),
                "telefono_emisor_encriptado": enmascarar_telefono_bnc(telefono_emisor) if telefono_emisor else "No indicado",
                "banco_emisor": banco_emisor or "No indicado",
                "cedula_emisor": parsed["cedula_emisor"] or "",
                "concepto": parsed["concepto"] or "",
                "fecha_hora": ahora_str,
                "fecha_banco": parsed["fecha_bnc"] or "",
                "hora_banco": parsed["hora_bnc"] or "",
                "codigo_aprobacion": referencia,
                "referencia_origen": parsed["ref_origen"] or referencia,
                "referencia_destino": parsed["ref_destino"] or "",
                "referencia_comercio": f"JAYDI-{ambiente}-{referencia[-6:]}",
                "monto_ves": round(monto, 2),
                "moneda": moneda,
                "estado_transaccion": "RECIBIDA"
            }

            nueva_tx = TransaccionBNC(
                referencia=referencia_almacenada,
                ambiente=ambiente,
                tipo_operacion=f"SNP_{payment_type}" + ("_DEV" if ambiente == 'DEV' else ""),
                monto=monto,
                moneda=moneda,
                telefono_emisor=telefono_emisor or None,
                banco_emisor=banco_emisor or None,
                nota_consumo=nota_consumo,
                datos_completos=item
            )
            db.session.add(nueva_tx)

            try:
                db.session.commit()
            except IntegrityError:
                db.session.rollback()
                resultados.append({
                    "referencia": referencia,
                    "duplicada": True,
                    "ambiente": ambiente
                })
                continue

            pedido_conciliado_id = None
            match = _intentar_auto_conciliar_tx_bnc(nueva_tx)
            if match:
                pedido_match, motivo_match = match
                _aprobar_pedido_con_transaccion_bnc(pedido_match, nueva_tx, origen_conciliacion=motivo_match)
                pedido_conciliado_id = pedido_match.id
                print(f"✅ [{ambiente}] AUTO-CONCILIADO Pedido #{pedido_conciliado_id} con Ref {referencia} ({motivo_match}) | Bs. {monto:.2f}", flush=True)
            else:
                evento_socket = 'pago_bnc_dev_recibido' if ambiente == 'DEV' else 'pago_bnc_recibido_sin_asignar'
                socketio.emit(evento_socket, {
                    "ambiente": ambiente,
                    "referencia": referencia,
                    "monto": monto,
                    "moneda": moneda,
                    "pedido_id": None,
                    "nota_consumo": nota_consumo
                })

            resultados.append({
                "referencia": referencia,
                "duplicada": False,
                "ambiente": ambiente,
                "pedido_conciliado_id": pedido_conciliado_id
            })

        ref_principal = resultados[0]["referencia"] if resultados else ""
        return jsonify({
            "status": "success",
            "ok": True,
            "code": "200",
            "ambiente": ambiente,
            "mensaje": "Notificación recibida y procesada exitosamente",
            "referencia": ref_principal,
            "procesadas": len(resultados),
            "resultados": resultados
        }), 200

    except Exception as e:
        db.session.rollback()
        print(f"ERROR EN WEBHOOK BANCARIO [{ambiente}]:\n", traceback.format_exc(), flush=True)
        return jsonify({
            "status": "error",
            "ok": False,
            "code": "500",
            "mensaje": str(e)
        }), 500


@app.route('/api/bnc/bancos', methods=['GET'])
def listar_bancos_bnc():
    return jsonify({"status": "success", "bancos": BANCOS_VENEZUELA_BNC}), 200


@app.route('/api/bnc/dev/webhook', methods=['POST'])
def webhook_pagos_banco_dev():
    return _procesar_webhook_snp('DEV')


@app.route('/api/pagos/webhook', methods=['POST'])
@app.route('/api/bnc/webhook-snp', methods=['POST'])
@app.route('/api/bnc/webhook', methods=['POST'])
def webhook_pagos_banco_prod():
    return _procesar_webhook_snp('PROD')


@app.route('/api/bnc/registrar_pagador', methods=['POST'])
def registrar_telefono_pagador_bnc():
    """
    El cliente confirma el teléfono desde el cual hará el Pago Móvil BNC.
    Si el pago ya cayó en los últimos 20 minutos en TransaccionBNC sin asignar, lo auto-aprueba al instante.
    """
    try:
        datos = request.get_json(silent=True) or {}
        pedido_id = datos.get('pedido_id')
        telefono_pagador = str(datos.get('telefono_pagador') or '').strip()
        tel_norm = normalizar_telefono_ve(telefono_pagador)

        if not pedido_id or len(tel_norm) < 10:
            return jsonify({
                "status": "error",
                "exito": False,
                "mensaje": "Debes indicar pedido_id y un número de teléfono válido de 11 dígitos (Ej: 04141234567)."
            }), 400

        _expirar_pagos_bnc_vencidos()
        pedido = _get_by_id(Pedido, pedido_id)
        if not pedido:
            return jsonify({"status": "error", "exito": False, "mensaje": "Pedido no encontrado"}), 404

        if pedido.estado == 'en camino':
            return jsonify({
                "status": "success",
                "exito": True,
                "conciliado": True,
                "mensaje": "Este viaje ya tiene su pago confirmado."
            }), 200

        if pedido.estado not in ('esperando_pago', 'verificando_pago'):
            return jsonify({
                "status": "error",
                "exito": False,
                "mensaje": f"El viaje está en estado '{pedido.estado}' y no espera pago BNC."
            }), 400

        meta = dict(pedido.datos_pago) if isinstance(pedido.datos_pago, dict) else {}
        meta['telefono_pagador'] = telefono_pagador
        pedido.datos_pago = dict(meta)
        db.session.commit()

        # Verificar si ya llegó un pago libre reciente desde ese teléfono con el monto esperado
        monto_esp = round(float(meta.get('monto_ves') or 0.0), 2)
        hace_20_min = datetime.utcnow() - timedelta(minutes=20)
        ambientes_validos = ['PROD', 'DEV'] if ALLOW_DEV_SNP_CONCILIATION else ['PROD']

        txs_libres = TransaccionBNC.query.filter(
            TransaccionBNC.ambiente.in_(ambientes_validos),
            TransaccionBNC.pedido_id.is_(None),
            TransaccionBNC.procesado_en >= hace_20_min
        ).order_by(TransaccionBNC.procesado_en.desc()).all()

        for tx in txs_libres:
            if normalizar_telefono_ve(tx.telefono_emisor) == tel_norm:
                if monto_esp <= 0 or float(tx.monto or 0.0) >= (monto_esp - BNC_TOLERANCIA_VES):
                    _aprobar_pedido_con_transaccion_bnc(pedido, tx, origen_conciliacion="SNP_MATCH_TELEFONO_RETRO")
                    return jsonify({
                        "status": "success",
                        "exito": True,
                        "conciliado": True,
                        "referencia": tx.referencia,
                        "nota_consumo": tx.nota_consumo,
                        "mensaje": "¡Pago Móvil BNC detectado y aprobado automáticamente!"
                    }), 200

        return jsonify({
            "status": "success",
            "exito": True,
            "conciliado": False,
            "mensaje": "Teléfono registrado. En cuanto hagas el Pago Móvil, se aprobará automáticamente."
        }), 200
    except Exception as e:
        db.session.rollback()
        print("ERROR EN /api/bnc/registrar_pagador:\n", traceback.format_exc(), flush=True)
        return jsonify({"status": "error", "exito": False, "mensaje": str(e)}), 500


@app.route('/api/bnc/pago_c2p', methods=['POST'])
@app.route('/api/bnc/c2p', methods=['POST'])
def procesar_pago_c2p_bnc():
    """Bloqueado por seguridad hasta conectar las credenciales cifradas oficiales de API BNC (ClientGUID/MasterKey)."""
    if not BNC_API_C2P_ENABLED or not os.environ.get('BNC_API_C2P_URL', '').strip():
        return jsonify({
            "status": "error",
            "exito": False,
            "codigo": "METODO_EN_ACTIVACION",
            "mensaje": "El cobro automático C2P está en proceso de activación con BNC. Por ahora utiliza Pago Móvil BNC (P2C) o Efectivo."
        }), 503

    try:
        datos = request.get_json() or {}
        pedido_id = datos.get('pedido_id')
        cedula_pagador = str(datos.get('cedula') or datos.get('cedula_pagador') or '').strip()
        telefono_pagador = str(datos.get('telefono') or datos.get('telefono_pagador') or '').strip()
        banco_codigo = str(datos.get('banco_codigo') or datos.get('banco_pagador') or '0191').strip()
        token_c2p = str(datos.get('token_c2p') or '').strip()
        monto_ves = float(datos.get('monto_ves') or 0.0)

        if not all([cedula_pagador, telefono_pagador, banco_codigo, token_c2p]) or monto_ves <= 0:
            return jsonify({"status": "error", "exito": False, "mensaje": "Faltan datos obligatorios para el cobro C2P"}), 400

        url_api_bnc_c2p = os.environ.get('BNC_API_C2P_URL', '').strip()
        status_http, resp_bnc = ejecutar_peticion_bnc_con_ip_estatica(
            url_api_bnc_c2p,
            payload_dict={
                "CedulaPagador": cedula_pagador,
                "TelefonoPagador": telefono_pagador,
                "BancoPagador": banco_codigo,
                "Token": token_c2p,
                "Monto": round(monto_ves, 2)
            }
        )
        referencia_bnc = str(resp_bnc.get('Referencia') or resp_bnc.get('referencia') or '').strip()
        codigo_autorizacion = str(resp_bnc.get('Autorizacion') or resp_bnc.get('autorizacion') or '').strip()

        if status_http != 200 or not referencia_bnc:
            return jsonify({
                "status": "error",
                "exito": False,
                "mensaje": resp_bnc.get('Message') or resp_bnc.get('mensaje') or "Transacción C2P rechazada por el banco."
            }), 400

        fecha_hora_str = ahora_venezuela().strftime('%d/%m/%Y %H:%M:%S')
        nota_consumo_c2p = {
            "modalidad": "C2P Pago Móvil",
            "comercio_afiliado": EMPRESA_RAZON_SOCIAL,
            "rif_afiliado": EMPRESA_RIF,
            "banco_receptor": "Banco Nacional de Crédito (BNC)",
            "telefono_receptor_encriptado": enmascarar_telefono_bnc(EMPRESA_TELEFONO_BNC),
            "telefono_emisor_encriptado": enmascarar_telefono_bnc(telefono_pagador),
            "banco_emisor_codigo": banco_codigo,
            "fecha_hora": fecha_hora_str,
            "codigo_aprobacion": codigo_autorizacion or referencia_bnc,
            "referencia_bancaria": referencia_bnc,
            "referencia_comercio": f"JAYDI-C2P-{pedido_id or referencia_bnc[-6:]}",
            "monto_ves": round(monto_ves, 2),
            "moneda": "Bs. (VES)",
            "estado_transaccion": "APROBADA"
        }

        nueva_tx = TransaccionBNC(
            referencia=referencia_bnc,
            ambiente='PROD',
            tipo_operacion='C2P',
            monto=monto_ves,
            moneda='VES',
            telefono_emisor=telefono_pagador,
            banco_emisor=banco_codigo,
            pedido_id=None,
            nota_consumo=nota_consumo_c2p,
            datos_completos=resp_bnc
        )
        db.session.add(nueva_tx)
        db.session.commit()

        if pedido_id:
            pedido = _get_by_id(Pedido, pedido_id)
            if pedido and pedido.estado in ('esperando_pago', 'verificando_pago'):
                _aprobar_pedido_con_transaccion_bnc(pedido, nueva_tx, origen_conciliacion="C2P_BNC")

        return jsonify({
            "status": "success",
            "exito": True,
            "mensaje": "Transacción C2P Aprobada",
            "referencia": referencia_bnc,
            "autorizacion": codigo_autorizacion,
            "fecha_hora": fecha_hora_str,
            "nota_consumo": nota_consumo_c2p
        }), 200

    except Exception as e:
        db.session.rollback()
        print("ERROR EN PAGO C2P BNC:\n", traceback.format_exc(), flush=True)
        return jsonify({"status": "error", "exito": False, "mensaje": f"Error comunicando con BNC C2P: {str(e)}"}), 502


@app.route('/api/bnc/pos_virtual', methods=['POST'])
def procesar_pos_virtual_bnc():
    """Bloqueado por seguridad hasta conectar las credenciales cifradas oficiales de API BNC POS Virtual."""
    if not BNC_API_POS_ENABLED or not os.environ.get('BNC_API_POS_URL', '').strip():
        return jsonify({
            "status": "error",
            "exito": False,
            "codigo": "METODO_EN_ACTIVACION",
            "mensaje": "El Punto de Venta Virtual (Tarjetas) está en proceso de activación con BNC. Por ahora utiliza Pago Móvil BNC (P2C) o Efectivo."
        }), 503

    return jsonify({
        "status": "error",
        "exito": False,
        "codigo": "METODO_EN_ACTIVACION",
        "mensaje": "POS Virtual requiere certificación de cifrado WorkingKey de BNC antes de habilitarse."
    }), 503


@app.route('/api/bnc/verificar_referencia/<string:referencia>', methods=['GET'])
@app.route('/api/bnc/verificar_push', methods=['POST'])
def verificar_pago_push_por_referencia(referencia=None):
    """
    Conciliación real anti-fraude contra TransaccionBNC:
    - Busca coincidencias en OriginBankReference o DestinyBankReference.
    - Impide reutilizar una referencia ya usada en otro pedido (tx.pedido_id IS NOT NULL -> HTTP 409).
    - Valida que el monto recibido cubra el monto exacto en Bolívares del pedido.
    - Aprueba atómicamente el viaje y notifica por Socket.IO + Push FCM.
    """
    try:
        pedido_id = None
        if request.method == 'POST':
            datos = request.get_json(silent=True) or {}
            ref_limpia = normalizar_digitos(datos.get('referencia') or '')
            pedido_id = datos.get('pedido_id')
        else:
            ref_limpia = normalizar_digitos(referencia or '')
            pedido_id = request.args.get('pedido_id')

        if len(ref_limpia) < 4:
            return jsonify({
                "status": "error",
                "exito": False,
                "mensaje": "Debes ingresar al menos los últimos 4 dígitos de la referencia bancaria."
            }), 400

        _expirar_pagos_bnc_vencidos()
        ambientes_validos = ['PROD', 'DEV'] if ALLOW_DEV_SNP_CONCILIATION else ['PROD']

        query = TransaccionBNC.query.filter(
            TransaccionBNC.ambiente.in_(ambientes_validos)
        ).order_by(TransaccionBNC.procesado_en.desc()).limit(250)

        tx_encontrada = None
        for cand in query.all():
            if _tx_coincide_referencia(cand, ref_limpia):
                tx_encontrada = cand
                break

        if not tx_encontrada:
            return jsonify({
                "status": "pending",
                "exito": False,
                "conciliado": False,
                "mensaje": "Aún no hemos recibido la notificación del banco para esta referencia. Espera unos segundos e intenta de nuevo."
            }), 404

        # Bloqueo anti-reutilización (si se vincula a un pedido específico)
        if pedido_id is not None and str(pedido_id).strip() != '':
            try:
                pid_int = int(pedido_id)
            except (ValueError, TypeError):
                return jsonify({"status": "error", "exito": False, "mensaje": "pedido_id inválido"}), 400

            pedido = _get_by_id(Pedido, pid_int)
            if not pedido:
                return jsonify({"status": "error", "exito": False, "mensaje": "Viaje/pedido no encontrado"}), 404

            # Si ya fue conciliado con ESTE mismo pedido, devolver éxito idempotente
            if tx_encontrada.pedido_id == pedido.id:
                return jsonify({
                    "status": "success",
                    "exito": True,
                    "conciliado": True,
                    "referencia": tx_encontrada.referencia,
                    "nota_consumo": tx_encontrada.nota_consumo,
                    "mensaje": "Pago BNC ya confirmado para este viaje."
                }), 200

            # Si la referencia ya se usó en OTRO pedido -> BLOQUEO DE FRAUDE
            if tx_encontrada.pedido_id is not None:
                return jsonify({
                    "status": "error",
                    "exito": False,
                    "conciliado": False,
                    "codigo": "REFERENCIA_YA_USADA",
                    "mensaje": f"Esta referencia bancaria ya fue utilizada en otro servicio (#{tx_encontrada.pedido_id}). No se puede reutilizar."
                }), 409

            if pedido.estado not in ('esperando_pago', 'verificando_pago'):
                return jsonify({
                    "status": "error",
                    "exito": False,
                    "conciliado": False,
                    "mensaje": f"El pedido #{pedido.id} está en estado '{pedido.estado}' y no admite conciliación."
                }), 400

            meta = pedido.datos_pago if isinstance(pedido.datos_pago, dict) else {}
            monto_esperado = round(float(meta.get('monto_ves') or 0.0), 2)
            monto_recibido = round(float(tx_encontrada.monto or 0.0), 2)

            if monto_esperado > 0 and monto_recibido < (monto_esperado - BNC_TOLERANCIA_VES):
                return jsonify({
                    "status": "error",
                    "exito": False,
                    "conciliado": False,
                    "codigo": "MONTO_INSUFICIENTE",
                    "monto_recibido_ves": monto_recibido,
                    "monto_esperado_ves": monto_esperado,
                    "mensaje": f"El pago recibido fue de Bs. {monto_recibido:,.2f}, pero el viaje requiere Bs. {monto_esperado:,.2f}."
                }), 400

            # Lock a nivel de fila en PostgreSQL para evitar doble aprobación concurrente
            if DATABASE_URL.startswith("postgresql://"):
                tx_locked = TransaccionBNC.query.filter_by(id=tx_encontrada.id).with_for_update().first()
                if not tx_locked or tx_locked.pedido_id is not None:
                    db.session.rollback()
                    return jsonify({
                        "status": "error",
                        "exito": False,
                        "codigo": "REFERENCIA_YA_USADA",
                        "mensaje": "Esta referencia acaba de ser utilizada en otra operación."
                    }), 409
                tx_encontrada = tx_locked

            _aprobar_pedido_con_transaccion_bnc(pedido, tx_encontrada, origen_conciliacion="SNP_VERIFICACION_REFERENCIA")
            return jsonify({
                "status": "success",
                "exito": True,
                "conciliado": True,
                "pedido_id": pedido.id,
                "referencia": tx_encontrada.referencia,
                "nota_consumo": tx_encontrada.nota_consumo,
                "mensaje": "¡Pago Móvil BNC verificado y aprobado! El conductor ya puede iniciar el traslado."
            }), 200

        # Consulta general sin pedido_id (solo informativa; indica si ya está usada)
        return jsonify({
            "status": "success",
            "exito": True,
            "conciliado": tx_encontrada.pedido_id is not None,
            "pedido_id": tx_encontrada.pedido_id,
            "referencia": tx_encontrada.referencia,
            "monto_ves": round(float(tx_encontrada.monto or 0.0), 2),
            "nota_consumo": tx_encontrada.nota_consumo
        }), 200
    except Exception as e:
        db.session.rollback()
        print("ERROR VERIFICANDO PUSH BNC:\n", traceback.format_exc(), flush=True)
        return jsonify({"status": "error", "exito": False, "mensaje": str(e)}), 500


@app.route('/api/admin/bnc/transacciones', methods=['GET'])
def admin_listar_transacciones_bnc():
    """Auditoría de pagos entrantes reales recibidos por BNC SNP."""
    try:
        ambiente = request.args.get('ambiente', '').strip().upper()
        conciliado = request.args.get('conciliado', '').strip().lower()
        q = TransaccionBNC.query
        if ambiente in ('PROD', 'DEV'):
            q = q.filter_by(ambiente=ambiente)
        if conciliado == 'true':
            q = q.filter(TransaccionBNC.pedido_id.isnot(None))
        elif conciliado == 'false':
            q = q.filter(TransaccionBNC.pedido_id.is_(None))

        txs = q.order_by(TransaccionBNC.procesado_en.desc()).limit(120).all()
        return jsonify([{
            "id": t.id,
            "ambiente": t.ambiente,
            "tipo_operacion": t.tipo_operacion,
            "referencia": t.referencia,
            "monto_ves": round(float(t.monto or 0.0), 2),
            "moneda": t.moneda,
            "telefono_emisor": t.telefono_emisor or "",
            "banco_emisor": t.banco_emisor or "",
            "pedido_id": t.pedido_id,
            "conciliado": t.pedido_id is not None,
            "fecha_ve": utc_a_venezuela_str(t.procesado_en),
            "nota_consumo": t.nota_consumo or {},
        } for t in txs]), 200
    except Exception as e:
        return jsonify({"status": "error", "mensaje": str(e)}), 500


@app.route('/api/admin/bnc/conciliar_manual', methods=['POST'])
def admin_conciliar_bnc_manual():
    """Permite al administrador vincular manualmente una TransaccionBNC libre a un pedido en espera."""
    try:
        datos = request.get_json(silent=True) or {}
        tx_id = datos.get('transaccion_id')
        pedido_id = datos.get('pedido_id')
        if not tx_id or not pedido_id:
            return jsonify({"status": "error", "mensaje": "Falta transaccion_id o pedido_id"}), 400

        tx = _get_by_id(TransaccionBNC, tx_id)
        pedido = _get_by_id(Pedido, pedido_id)
        if not tx or not pedido:
            return jsonify({"status": "error", "mensaje": "Transacción o pedido no encontrado"}), 404
        if tx.pedido_id is not None:
            return jsonify({"status": "error", "mensaje": f"La transacción ya está vinculada al pedido #{tx.pedido_id}"}), 409

        _aprobar_pedido_con_transaccion_bnc(pedido, tx, origen_conciliacion="ADMIN_MANUAL")
        return jsonify({
            "status": "success",
            "mensaje": f"Transacción #{tx.id} (Ref {tx.referencia}) conciliada manualmente con el pedido #{pedido.id}."
        }), 200
    except Exception as e:
        db.session.rollback()
        return jsonify({"status": "error", "mensaje": str(e)}), 500


@app.route('/api/usuario/recibos/<int:usuario_id>', methods=['GET'])
def obtener_recibos_usuario(usuario_id):
    try:
        usuario = _get_by_id(Usuario, usuario_id)
        if not usuario:
            return jsonify([]), 200

        pedidos = Pedido.query.filter_by(id_usuario=usuario_id).order_by(
            Pedido.fecha_creacion.desc()
        ).limit(50).all()

        tasa_actual, _ = obtener_tasa_bcv_actual()

        recibos = []
        for p in pedidos:
            meta = p.datos_pago if isinstance(p.datos_pago, dict) else {}
            tx = TransaccionBNC.query.filter_by(pedido_id=p.id).first()
            nota = tx.nota_consumo if (tx and isinstance(tx.nota_consumo, dict)) else {}
            conductor_snap = _obtener_snapshot_conductor(p.repartidor_id)

            tasa = float(p.tasa_bcv_cierre or meta.get('tasa_bcv') or tasa_actual or 0.0)
            monto_usd = round(float(p.total or 0.0), 2)
            propina_usd = round(float(p.propina_usd or 0.0), 2)
            total_con_propina = round(monto_usd + propina_usd, 2)
            monto_ves = round(float(nota.get('monto_ves') or meta.get('monto_ves') or (total_con_propina * tasa)), 2)
            referencia = str(
                nota.get('referencia_bancaria')
                or nota.get('codigo_aprobacion')
                or (tx.referencia if tx else '')
                or meta.get('referencia')
                or f'PEDIDO-{p.id}'
            )

            recibos.append({
                'numero_recibo': str(nota.get('referencia_comercio') or meta.get('numero_recibo') or f'JAYDI-{p.id}'),
                'pedido_id': p.id,
                'fecha_hora': str(nota.get('fecha_hora') or (utc_a_venezuela_str(p.fecha_creacion) if p.fecha_creacion else '')),
                'cliente_nombre': usuario.nombre,
                'conductor_nombre': conductor_snap['nombre_completo'],
                'conductor_cedula': conductor_snap['cedula'],
                'conductor_placa': conductor_snap['placa'],
                'tipo_servicio': str(meta.get('tipo_servicio') or 'Servicio Jaydi Express'),
                'origen': str(meta.get('origen') or ''),
                'destino': str(meta.get('destino') or p.direccion_entrega or ''),
                'distancia_km': str(meta.get('distancia_km') or ''),
                'metodo_pago': str(nota.get('modalidad') or nota.get('tipo_servicio') or meta.get('metodo') or 'Pago Móvil BNC'),
                'referencia': referencia,
                'codigo_aprobacion': str(nota.get('codigo_aprobacion') or referencia),
                'telefono_emisor': str((tx.telefono_emisor if tx else '') or meta.get('telefono_emisor') or usuario.telefono or ''),
                'monto_usd': monto_usd,
                'propina_usd': propina_usd,
                'total_con_propina_usd': total_con_propina,
                'tasa_bcv': tasa,
                'monto_ves': monto_ves,
                'estado_transaccion': str(nota.get('estado_transaccion') or p.estado or 'REGISTRADA').upper(),
            })

        return jsonify(recibos), 200
    except Exception as e:
        print("ERROR EN OBTENER RECIBOS:\n", traceback.format_exc(), flush=True)
        return jsonify([]), 200


# ==============================================================================
# --- MOTOR DE SECTORES VERIFICADOS (GEOJSON POINT-IN-POLYGON SIN DEPENDENCIAS) ---
# ==============================================================================

SECTORES_GEOJSON_PATH = os.path.join(BASE_DIR, 'sectores_altos_mirandinos.json')
_SECTORES_GEOJSON_CACHE = {
    "mtime": None,
    "features": []
}


def _cargar_sectores_geojson():
    """Carga polígonos de sectores oficiales desde JSON con recarga automática al editar el archivo."""
    try:
        if not os.path.exists(SECTORES_GEOJSON_PATH):
            return []
        mtime = os.path.getmtime(SECTORES_GEOJSON_PATH)
        if _SECTORES_GEOJSON_CACHE["mtime"] == mtime:
            return _SECTORES_GEOJSON_CACHE["features"]

        with open(SECTORES_GEOJSON_PATH, 'r', encoding='utf-8') as f:
            data = json.load(f)

        features_raw = data.get('features', []) if isinstance(data, dict) else []
        features_validas = []
        for feat in features_raw:
            if not isinstance(feat, dict):
                continue
            geom = feat.get('geometry')
            props = feat.get('properties') or {}
            sector = str(props.get('sector') or props.get('nombre') or props.get('name') or '').strip()
            if not geom or not sector:
                continue
            features_validas.append({
                "sector": sector,
                "ciudad": str(props.get('ciudad') or 'Los Teques').strip(),
                "estado": str(props.get('estado') or 'Miranda').strip(),
                "geometry": geom,
            })

        _SECTORES_GEOJSON_CACHE["mtime"] = mtime
        _SECTORES_GEOJSON_CACHE["features"] = features_validas
        print(f"🗺️ Sectores GeoJSON cargados: {len(features_validas)} polígono(s) verificado(s).", flush=True)
        return features_validas
    except Exception as e:
        print(f"⚠️ Error cargando sectores_altos_mirandinos.json: {e}", flush=True)
        return _SECTORES_GEOJSON_CACHE.get("features", [])


def _punto_en_segmento(px, py, x1, y1, x2, y2, eps=1e-9):
    cross = (py - y1) * (x2 - x1) - (px - x1) * (y2 - y1)
    if abs(cross) > eps:
        return False
    return (min(x1, x2) - eps <= px <= max(x1, x2) + eps) and (min(y1, y2) - eps <= py <= max(y1, y2) + eps)


def _punto_en_anillo(lng, lat, anillo):
    """Algoritmo Ray-Casting en Python puro (anillo GeoJSON usa pares [lng, lat])."""
    n = len(anillo)
    if n < 3:
        return False

    dentro = False
    x1, y1 = float(anillo[0][0]), float(anillo[0][1])
    for i in range(1, n + 1):
        p = anillo[i % n]
        x2, y2 = float(p[0]), float(p[1])
        if _punto_en_segmento(lng, lat, x1, y1, x2, y2):
            return True
        if (y1 > lat) != (y2 > lat):
            x_intersect = (x2 - x1) * (lat - y1) / ((y2 - y1) or 1e-15) + x1
            if lng <= x_intersect:
                dentro = not dentro
        x1, y1 = x2, y2
    return dentro


def _punto_en_poligono_coords(lng, lat, coords_poligono):
    if not coords_poligono or not isinstance(coords_poligono, list):
        return False
    if not _punto_en_anillo(lng, lat, coords_poligono[0]):
        return False
    # Si cae dentro de un hueco (hole), no pertenece al polígono
    for hueco in coords_poligono[1:]:
        if _punto_en_anillo(lng, lat, hueco):
            return False
    return True


def _punto_en_geometria_geojson(lng, lat, geometry):
    gtype = str(geometry.get('type') or '').strip()
    coords = geometry.get('coordinates')
    if not coords:
        return False
    if gtype == 'Polygon':
        return _punto_en_poligono_coords(lng, lat, coords)
    if gtype == 'MultiPolygon':
        return any(_punto_en_poligono_coords(lng, lat, poly) for poly in coords)
    return False


def resolver_sector_verificado(lat, lng):
    for feat in _cargar_sectores_geojson():
        if _punto_en_geometria_geojson(lng, lat, feat["geometry"]):
            return {
                "encontrado": True,
                "sector": feat["sector"],
                "ciudad": feat["ciudad"],
                "estado": feat["estado"],
                "fuente": "geojson_verificado",
            }
    return None


@app.route('/api/mapa/resolver_sector', methods=['GET', 'POST'])
def api_resolver_sector_mapa():
    try:
        if request.method == 'POST':
            datos = request.get_json(silent=True) or {}
            raw_lat = datos.get('lat')
            raw_lng = datos.get('lng')
        else:
            raw_lat = request.args.get('lat')
            raw_lng = request.args.get('lng')

        if raw_lat is None or raw_lng is None:
            return jsonify({"encontrado": False, "mensaje": "Parámetros lat y lng requeridos"}), 400

        lat = float(raw_lat)
        lng = float(raw_lng)
        match = resolver_sector_verificado(lat, lng)
        if match:
            return jsonify(match), 200
        return jsonify({"encontrado": False}), 200
    except (ValueError, TypeError):
        return jsonify({"encontrado": False, "mensaje": "Coordenadas inválidas"}), 400
    except Exception as e:
        return jsonify({"encontrado": False, "mensaje": str(e)}), 500


@app.route('/api/mapa/sectores', methods=['GET'])
def api_listar_sectores_verificados():
    feats = _cargar_sectores_geojson()
    return jsonify({
        "status": "success",
        "total": len(feats),
        "archivo": os.path.basename(SECTORES_GEOJSON_PATH),
        "sectores": [
            {"sector": f["sector"], "ciudad": f["ciudad"], "estado": f["estado"]}
            for f in feats
        ]
    }), 200


# ==============================================================================
# --- OPCIÓN B v3: MOTOR DOBLE NACIONAL (GOOGLE + MAPBOX v6) + BUSCADOR BACKEND ---
# ==============================================================================

MAPA_CACHE_DIAS = int(os.environ.get('MAPA_CACHE_DIAS', '30') or 30)
MAPA_CACHE_VERSION = 'v2'

_TIPOS_SOLO_ADMIN_GOOGLE = {
    'political', 'locality', 'sublocality', 'sublocality_level_1',
    'sublocality_level_2', 'sublocality_level_3', 'administrative_area_level_1',
    'administrative_area_level_2', 'administrative_area_level_3',
    'country', 'postal_code', 'plus_code', 'route', 'street_address',
    'intersection', 'neighborhood', 'colloquial_area', 'geocode',
}

_TIPOS_HITO_PRINCIPAL_GOOGLE = {
    'shopping_mall', 'hospital', 'university', 'subway_station',
    'train_station', 'bus_station', 'transit_station', 'airport',
    'stadium', 'park', 'plaza', 'city_hall', 'courthouse',
    'amusement_park', 'museum', 'library', 'church',
}

_PATRON_NOMBRE_SECTOR_VE = re.compile(
    r'^(sector|urb\.?|urbanizaci[oó]n|barrio|res\.?|residencias|conjunto(\s+residencial)?|'
    r'lomas\s+de|colinas\s+de|altos\s+de|terrazas\s+de|cumbres\s+de|prados\s+de|'
    r'casco\s+(central|hist[oó]rico)|zona\s+industrial|pueblo|aldea|caser[ií]o|'
    r'quinta|quintas|villa|villas|parque\s+residencial)\b',
    re.IGNORECASE,
)


def _obtener_google_maps_key_backend():
    return (
        os.environ.get('GOOGLE_MAPS_API_KEY')
        or os.environ.get('GOOGLE_API_KEY')
        or ''
    ).strip()


def _obtener_mapbox_token_backend():
    return (
        os.environ.get('MAPBOX_ACCESS_TOKEN')
        or os.environ.get('MAPBOX_TOKEN')
        or ''
    ).strip()


def _esta_en_venezuela_backend(lat, lng):
    return 0.6 <= float(lat) <= 12.6 and -73.5 <= float(lng) <= -59.7


def _distancia_metros_haversine(lat1, lng1, lat2, lng2):
    r = 6371000.0
    dlat = math.radians(float(lat2) - float(lat1))
    dlon = math.radians(float(lng2) - float(lng1))
    a = (
        math.sin(dlat / 2.0) ** 2
        + math.cos(math.radians(float(lat1)))
        * math.cos(math.radians(float(lat2)))
        * (math.sin(dlon / 2.0) ** 2)
    )
    return 2.0 * r * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))


def _formatear_distancia_corta_backend(km):
    if km < 1.0:
        return f"{max(10, int(round(km * 1000.0)))} m"
    if km < 10.0:
        return f"{km:.1f} km"
    return f"{int(round(km))} km"


def _clasificar_categoria_backend(tipos):
    if not tipos:
        return 'place'
    tset = {str(t).strip().lower() for t in tipos if str(t).strip()}
    if any(k in t for t in tset for k in ('hospital', 'clinic', 'doctor', 'health')):
        return 'hospital'
    if any(k in t for t in tset for k in ('pharmacy', 'drugstore')):
        return 'pharmacy'
    if any(k in t for t in tset for k in ('shopping_mall', 'department_store', 'shopping')):
        return 'mall'
    if any(k in t for t in tset for k in ('supermarket', 'grocery', 'store', 'market')):
        return 'store'
    if any(k in t for t in tset for k in ('restaurant', 'cafe', 'bakery', 'food')):
        return 'food'
    if any(k in t for t in tset for k in ('subway', 'transit', 'bus_station', 'train_station', 'airport')):
        return 'transit'
    if any(k in t for t in tset for k in ('gas_station', 'fuel')):
        return 'gas'
    if any(k in t for t in tset for k in ('bank', 'atm')):
        return 'bank'
    if any(k in t for t in tset for k in ('school', 'university', 'college')):
        return 'school'
    if any(k in t for t in tset for k in ('park', 'plaza', 'stadium')):
        return 'park'
    if any(k in t for t in tset for k in ('route', 'street_address', 'intersection')):
        return 'route'
    return 'place'


def _normalizar_capitalizacion_sector(texto):
    """Embellece 'Sector la cruz' -> 'Sector La Cruz' respetando siglas como 'C.C.' o 'UPTAMCA'."""
    s = str(texto or '').strip()
    if not s:
        return ''
    # Si ya tiene mayúsculas mixtas bien puestas o siglas todo en mayúsculas, ajustar solo palabras minúsculas clave
    palabras = s.split()
    preposiciones = {'de', 'del', 'la', 'las', 'los', 'el', 'y', 'en', 'a', 'con', 'por'}
    resultado = []
    for idx, p in enumerate(palabras):
        if p.isupper() and len(p) >= 2:
            resultado.append(p)
        elif '.' in p:
            resultado.append(p)
        elif idx == 0:
            resultado.append(p[0].upper() + p[1:] if len(p) > 1 else p.upper())
        elif p.lower() in preposiciones and idx > 1 and palabras[idx - 1].lower() not in ('sector', 'barrio', 'urb', 'urb.', 'urbanización', 'urbanizacion'):
            resultado.append(p.lower())
        elif p.islower():
            resultado.append(p[0].upper() + p[1:] if len(p) > 1 else p.upper())
        else:
            resultado.append(p)
    return ' '.join(resultado)


def _es_texto_generico_mapa(valor):
    v = str(valor or '').strip().lower()
    if not v:
        return True
    if v in ('venezuela', 'miranda', 'distrito capital', 'los teques', 'carrizal',
             'san antonio de los altos', 'caracas', 'valencia', 'maracay', 'maracaibo'):
        return True
    if ('unnamed road' in v or 'sin nombre' in v
            or v.startswith('municipio ') or v.startswith('parroquia ')
            or v.startswith('estado ')):
        return True
    if re.match(r'^[23456789CFGHJMPQRVWX]{4,8}\+[23456789CFGHJMPQRVWX]{2,3}', str(valor or '').strip(), re.IGNORECASE):
        return True
    return False


def _limpiar_segmento_venezuela(raw):
    s = str(raw or '').strip()
    if not s:
        return ''
    s = re.sub(r'^[23456789CFGHJMPQRVWX]{4,8}\+[23456789CFGHJMPQRVWX]{2,3}\s*', '', s, flags=re.IGNORECASE)
    s = re.sub(r'\bUnnamed\s+Road\b', '', s, flags=re.IGNORECASE)
    s = re.sub(r'\bCarretera\s+sin\s+nombre\b', '', s, flags=re.IGNORECASE)
    s = re.sub(r'\bV[ií]a\s+sin\s+nombre\b', '', s, flags=re.IGNORECASE)
    s = re.sub(r'\bEstado\s+Bolivariano\s+de\s+', '', s, flags=re.IGNORECASE)
    s = re.sub(r'\bMunicipio\s+Bolivariano\s+Guaicaipuro\b', 'Los Teques', s, flags=re.IGNORECASE)
    s = re.sub(r'\bBolivariano\s+Guaicaipuro\b', 'Los Teques', s, flags=re.IGNORECASE)
    s = re.sub(r'\bMunicipio\s+Guaicaipuro\b', 'Los Teques', s, flags=re.IGNORECASE)
    s = re.sub(r'\bMunicipio\s+Bolivariano\s+', '', s, flags=re.IGNORECASE)
    s = re.sub(r'\bMunicipio\s+', '', s, flags=re.IGNORECASE)
    s = re.sub(r'\bParroquia\s+', '', s, flags=re.IGNORECASE)
    s = re.sub(r'\bEstado\s+', '', s, flags=re.IGNORECASE)
    s = re.sub(r'\bRep[uú]blica\s+Bolivariana\s+de\s+Venezuela\b', '', s, flags=re.IGNORECASE)
    s = re.sub(r'\s+\d{4}$', '', s)
    s = re.sub(r'\s{2,}', ' ', s).strip(' ,-')
    if s.lower() == 'venezuela':
        return ''
    return s


def _limpiar_direccion_completa_venezuela(raw, max_seg=3):
    partes = []
    vistos = set()
    for seg in str(raw or '').split(','):
        if re.match(r'^\d{4}$', seg.strip()):
            continue
        limpio = _limpiar_segmento_venezuela(seg)
        if not limpio:
            continue
        k = limpio.lower()
        if k not in vistos:
            vistos.add(k)
            partes.append(limpio)
    return ', '.join(partes[:max_seg])


def _buscar_lugar_verificado_cercano(lat, lng):
    """Busca una corrección aprobada en Neon dentro de su radio configurado."""
    try:
        delta = 0.0025
        candidatos = LugarVerificado.query.filter(
            LugarVerificado.aprobado.is_(True),
            LugarVerificado.lat >= lat - delta,
            LugarVerificado.lat <= lat + delta,
            LugarVerificado.lng >= lng - delta,
            LugarVerificado.lng <= lng + delta,
        ).all()
        mejor = None
        mejor_dist = 999999.0
        for c in candidatos:
            dist = _distancia_metros_haversine(lat, lng, c.lat, c.lng)
            radio = float(c.radio_metros or 45.0)
            if dist <= radio and dist < mejor_dist:
                mejor_dist = dist
                mejor = c
        if mejor:
            return {
                "id": mejor.id,
                "nombre_lugar": (mejor.nombre_lugar or "").strip(),
                "calle": (mejor.calle or "").strip(),
                "sector": (mejor.sector or "").strip(),
                "ciudad": (mejor.ciudad or "").strip(),
                "estado": (mejor.estado or "").strip(),
                "distancia_m": round(mejor_dist, 1),
            }
    except Exception as e:
        print(f"⚠️ Aviso consultando LugarVerificado: {e}", flush=True)
    return None


def _consultar_google_zona_y_hitos_backend(lat, lng, api_key):
    """
    Escanea Google Places API (New) searchNearby en radio de 300 m (hasta 20 sitios por distancia)
    y separa estrictamente:
      - sector_poi:   nombre de sector/urbanización/barrio mapeado en Google Maps (ej. 'Sector la cruz')
      - hito_principal: hito público mayor solo si el pin cae encima (<= 35 m: hospital, mall, metro, univ.)
      - poi_respaldo: comercio cercano (<= 45 m) usado SOLO si faltan tanto sector como calle.
    Así un comercio pequeño cercano (ej. 'Multiservicios Richards') nunca tapa el nombre real del sector.
    """
    if not api_key:
        return None
    try:
        payload = json.dumps({
            "maxResultCount": 20,
            "rankPreference": "DISTANCE",
            "languageCode": "es",
            "regionCode": "VE",
            "locationRestriction": {
                "circle": {
                    "center": {"latitude": lat, "longitude": lng},
                    "radius": 300.0,
                }
            },
        }).encode("utf-8")
        req = urllib.request.Request(
            "https://places.googleapis.com/v1/places:searchNearby",
            data=payload,
            headers={
                "Content-Type": "application/json",
                "X-Goog-Api-Key": api_key,
                "X-Goog-FieldMask": "places.id,places.displayName,places.location,places.types,places.primaryType",
            },
            method="POST",
        )
        ctx = ssl.create_default_context()
        with urllib.request.urlopen(req, timeout=4.5, context=ctx) as resp:
            if resp.status != 200:
                return None
            data = json.loads(resp.read().decode("utf-8"))
            places = data.get("places") or []

            sector_poi = None
            sector_dist = 999999.0
            hito_principal = None
            hito_dist = 999999.0
            poi_respaldo = None
            respaldo_dist = 999999.0

            for p in places:
                if not isinstance(p, dict):
                    continue
                nombre_raw = str((p.get("displayName") or {}).get("text") or "").strip()
                if not nombre_raw or _es_texto_generico_mapa(nombre_raw):
                    continue

                loc = p.get("location") or {}
                if loc.get("latitude") is None or loc.get("longitude") is None:
                    continue
                dist_m = _distancia_metros_haversine(lat, lng, loc["latitude"], loc["longitude"])

                primary_type = str(p.get("primaryType") or "").strip().lower()
                tipos = [str(t).strip().lower() for t in (p.get("types") or []) if str(t).strip()]
                tipos_set = set(tipos)
                if primary_type:
                    tipos_set.add(primary_type)

                # 1) Detectar sectores/urbanizaciones/barrios mapeados como lugar en Google Maps (<= 300 m)
                es_nombre_sector = bool(_PATRON_NOMBRE_SECTOR_VE.search(nombre_raw))
                es_tipo_sector = bool(tipos_set & {'neighborhood', 'sublocality', 'sublocality_level_1', 'colloquial_area', 'residential_complex', 'housing_complex'})
                if (es_nombre_sector or es_tipo_sector) and dist_m <= 300.0 and dist_m < sector_dist:
                    sector_dist = dist_m
                    sector_poi = {
                        "nombre": _normalizar_capitalizacion_sector(_limpiar_segmento_venezuela(nombre_raw)),
                        "distancia_m": dist_m,
                    }
                    continue

                # Descartar tipos puramente administrativos para hitos/comercios
                if primary_type and primary_type in _TIPOS_SOLO_ADMIN_GOOGLE:
                    continue
                if tipos and all(t in _TIPOS_SOLO_ADMIN_GOOGLE for t in tipos):
                    continue

                # 2) Hito público mayor justo debajo del pin (<= 35 m)
                if (tipos_set & _TIPOS_HITO_PRINCIPAL_GOOGLE) and dist_m <= 35.0 and dist_m < hito_dist:
                    hito_dist = dist_m
                    hito_principal = {
                        "place_id": str(p.get("id") or ""),
                        "nombre": nombre_raw,
                        "distancia_m": dist_m,
                    }

                # 3) Respaldo comercial solo si no existe ni sector ni calle (<= 45 m)
                if dist_m <= 45.0 and dist_m < respaldo_dist:
                    respaldo_dist = dist_m
                    poi_respaldo = {
                        "place_id": str(p.get("id") or ""),
                        "nombre": nombre_raw,
                        "distancia_m": dist_m,
                    }

            return {
                "sector_poi": sector_poi,
                "hito_principal": hito_principal,
                "poi_respaldo": poi_respaldo,
            }
    except urllib.error.HTTPError as e:
        detalle = e.read().decode("utf-8", errors="ignore")[:220]
        print(f"⚠️ [MAPA-BACKEND] Google Places Zona/Hitos HTTP {e.code}: {detalle}", flush=True)
    except Exception as e:
        print(f"⚠️ [MAPA-BACKEND] Aviso Google Places Zona/Hitos: {e}", flush=True)
    return None


def _consultar_google_geocoding_backend(lat, lng, api_key):
    """Motor Google Geocoding API recorriendo TODOS los resultados para rescatar calle, cruce y sector."""
    if not api_key:
        return None
    try:
        qs = urllib.parse.urlencode({
            "latlng": f"{lat},{lng}",
            "language": "es",
            "region": "ve",
            "key": api_key,
        })
        url = f"https://maps.googleapis.com/maps/api/geocode/json?{qs}"
        req = urllib.request.Request(url, headers={"Accept": "application/json"}, method="GET")
        ctx = ssl.create_default_context()
        with urllib.request.urlopen(req, timeout=4.5, context=ctx) as resp:
            if resp.status != 200:
                return None
            data = json.loads(resp.read().decode("utf-8"))
            if data.get("status") != "OK" or not data.get("results"):
                return None

            establecimiento = ""
            calle = ""
            numero = ""
            interseccion = ""
            sector = ""
            ciudad = ""
            estado = ""
            formatted_mejor = ""

            for r in data["results"]:
                if not isinstance(r, dict):
                    continue
                tipos_res = r.get("types") or []
                solo_plus = len(tipos_res) == 1 and str(tipos_res[0]) == "plus_code"
                if not formatted_mejor and not solo_plus:
                    formatted_mejor = str(r.get("formatted_address") or "").strip()

                for comp in (r.get("address_components") or []):
                    if not isinstance(comp, dict):
                        continue
                    tipos = comp.get("types") or []
                    val = str(comp.get("long_name") or "").strip()
                    if not val:
                        continue

                    if not establecimiento and any(t in tipos for t in ("point_of_interest", "establishment", "premise", "subpremise")):
                        if not _es_texto_generico_mapa(val):
                            establecimiento = val
                    if not calle and "route" in tipos:
                        vl = val.lower()
                        if "unnamed road" not in vl and "sin nombre" not in vl and not _es_texto_generico_mapa(val):
                            calle = val
                    if not numero and "street_number" in tipos:
                        numero = val
                    if not interseccion and "intersection" in tipos:
                        interseccion = val
                    if not sector and any(t in tipos for t in ("neighborhood", "sublocality_level_2", "sublocality_level_1", "sublocality", "colloquial_area")):
                        sector = val
                    if not ciudad and any(t in tipos for t in ("locality", "administrative_area_level_2")):
                        ciudad = val
                    if not estado and "administrative_area_level_1" in tipos:
                        estado = val

            calle_final = f"{calle} {numero}".strip() if calle else ""
            return {
                "establecimiento": establecimiento,
                "calle": calle_final,
                "interseccion": interseccion,
                "sector": sector,
                "ciudad": ciudad,
                "estado": estado,
                "formatted_address": formatted_mejor,
            }
    except urllib.error.HTTPError as e:
        detalle = e.read().decode("utf-8", errors="ignore")[:220]
        print(f"⚠️ [MAPA-BACKEND] Google Geocoding HTTP {e.code}: {detalle}", flush=True)
    except Exception as e:
        print(f"⚠️ [MAPA-BACKEND] Aviso Google Geocoding: {e}", flush=True)
    return None


def _consultar_mapbox_reverse_v6_backend(lat, lng, token):
    """Motor Mapbox Geocoding API v6 Reverse: barrios/urbanizaciones (OSM + comercial)."""
    if not token:
        return None
    try:
        qs = urllib.parse.urlencode({
            "longitude": f"{lng:.6f}",
            "latitude": f"{lat:.6f}",
            "language": "es",
            "country": "ve",
            "access_token": token,
        })
        url = f"https://api.mapbox.com/search/geocode/v6/reverse?{qs}"
        req = urllib.request.Request(
            url,
            headers={"Accept": "application/json", "User-Agent": "JaydiExpressServer/1.0"},
            method="GET",
        )
        ctx = ssl.create_default_context()
        with urllib.request.urlopen(req, timeout=4.5, context=ctx) as resp:
            if resp.status != 200:
                return None
            data = json.loads(resp.read().decode("utf-8"))
            features = data.get("features") or []
            if not features:
                return None

            calle = ""
            sector_neigh = ""
            sector_loc = ""
            ciudad = ""
            estado = ""
            full_address = ""

            for feat in features:
                if not isinstance(feat, dict):
                    continue
                props = feat.get("properties") or {}
                ftype = str(props.get("feature_type") or "").strip().lower()
                name = str(props.get("name_preferred") or props.get("name") or "").strip()
                context = props.get("context") or {}

                if not full_address:
                    full_address = str(props.get("full_address") or props.get("place_formatted") or "").strip()

                if not calle:
                    addr_ctx = context.get("address") or {}
                    street_ctx = context.get("street") or {}
                    c_cand = str(
                        addr_ctx.get("name")
                        or addr_ctx.get("street_name")
                        or street_ctx.get("name")
                        or (name if ftype in ("address", "street") else "")
                    ).strip()
                    if c_cand and not _es_texto_generico_mapa(c_cand):
                        calle = c_cand

                if not sector_neigh:
                    n_ctx = context.get("neighborhood") or {}
                    n_cand = str(n_ctx.get("name") or (name if ftype == "neighborhood" else "")).strip()
                    if n_cand:
                        sector_neigh = n_cand

                if not sector_loc:
                    l_ctx = context.get("locality") or {}
                    l_cand = str(l_ctx.get("name") or (name if ftype == "locality" else "")).strip()
                    if l_cand:
                        sector_loc = l_cand

                if not ciudad:
                    p_ctx = context.get("place") or {}
                    d_ctx = context.get("district") or {}
                    ci_cand = str(
                        p_ctx.get("name")
                        or (name if ftype == "place" else "")
                        or d_ctx.get("name")
                    ).strip()
                    if ci_cand:
                        ciudad = ci_cand

                if not estado:
                    r_ctx = context.get("region") or {}
                    e_cand = str(r_ctx.get("name") or (name if ftype == "region" else "")).strip()
                    if e_cand:
                        estado = e_cand

            sector_elegido = ""
            for cand in (sector_neigh, sector_loc):
                c_limpio = _limpiar_segmento_venezuela(cand)
                if c_limpio and c_limpio.lower() != _limpiar_segmento_venezuela(ciudad).lower():
                    sector_elegido = c_limpio
                    break

            return {
                "calle": _limpiar_segmento_venezuela(calle),
                "sector": sector_elegido,
                "ciudad": _limpiar_segmento_venezuela(ciudad),
                "estado": _limpiar_segmento_venezuela(estado),
                "full_address": full_address,
            }
    except urllib.error.HTTPError as e:
        detalle = e.read().decode("utf-8", errors="ignore")[:220]
        print(f"⚠️ [MAPA-BACKEND] Mapbox v6 HTTP {e.code}: {detalle}", flush=True)
    except Exception as e:
        print(f"⚠️ [MAPA-BACKEND] Aviso Mapbox v6: {e}", flush=True)
    return None


def _consultar_nominatim_sector_backend(lat, lng):
    """Respaldo puntual OSM para rescatar el nombre de barrio/sector si Google + Mapbox no devolvieron sector."""
    try:
        qs = urllib.parse.urlencode({
            "lat": f"{lat:.6f}",
            "lon": f"{lng:.6f}",
            "zoom": "16",
            "format": "json",
            "addressdetails": "1",
            "accept-language": "es",
        })
        url = f"https://nominatim.openstreetmap.org/reverse?{qs}"
        req = urllib.request.Request(
            url,
            headers={"Accept": "application/json", "User-Agent": "JaydiExpressServer/1.0 (com.jaydi.express)"},
            method="GET",
        )
        ctx = ssl.create_default_context()
        with urllib.request.urlopen(req, timeout=2.5, context=ctx) as resp:
            if resp.status != 200:
                return None
            data = json.loads(resp.read().decode("utf-8"))
            addr = data.get("address") or {}
            if not isinstance(addr, dict):
                return None
            sector = str(
                addr.get("neighbourhood")
                or addr.get("quarter")
                or addr.get("residential")
                or addr.get("suburb")
                or ""
            ).strip()
            calle = str(addr.get("road") or addr.get("pedestrian") or "").strip()
            ciudad = str(addr.get("city") or addr.get("town") or addr.get("municipality") or "").strip()
            estado = str(addr.get("state") or "").strip()
            return {
                "sector": _limpiar_segmento_venezuela(sector),
                "calle": _limpiar_segmento_venezuela(calle),
                "ciudad": _limpiar_segmento_venezuela(ciudad),
                "estado": _limpiar_segmento_venezuela(estado),
            }
    except Exception:
        return None


def _construir_payload_direccion(
    lat,
    lng,
    hito_principal="",
    poi_respaldo="",
    calle="",
    sector="",
    ciudad="",
    estado="",
    formatted_fallback="",
    sector_verificado=False,
    distancia_poi_m=None,
    fuente="doble_motor",
    desde_cache=False,
):
    """
    Formato estilo Google Maps para Venezuela:
    - Título (Línea 1): Hito mayor (<=35 m, ej. UPTAMCA/C.C. La Cascada) > Sector/Barrio (ej. Sector La Cruz) > Calle > POI respaldo > Ciudad
    - Subtítulo (Línea 2): Calle (si no está en título) + Sector (si no está en título) + Ciudad + Estado
    """
    hito_limpio = _limpiar_segmento_venezuela(hito_principal)
    poi_resp_limpio = _limpiar_segmento_venezuela(poi_respaldo)
    calle_limpia = _limpiar_segmento_venezuela(calle)
    sector_limpio = _normalizar_capitalizacion_sector(_limpiar_segmento_venezuela(sector))
    ciudad_limpia = _limpiar_segmento_venezuela(ciudad)
    estado_limpio = _limpiar_segmento_venezuela(estado)

    if sector_limpio and ciudad_limpia and sector_limpio.lower() == ciudad_limpia.lower():
        sector_limpio = ""

    es_hito = False
    if hito_limpio:
        titulo = hito_limpio
        es_hito = True
    elif sector_limpio:
        titulo = sector_limpio
    elif calle_limpia:
        titulo = calle_limpia
    elif poi_resp_limpio:
        titulo = poi_resp_limpio
    elif ciudad_limpia:
        titulo = ciudad_limpia
    elif formatted_fallback:
        titulo = _limpiar_direccion_completa_venezuela(formatted_fallback, max_seg=2)
    else:
        titulo = ""

    if not titulo:
        titulo = f"Ubicación ({lat:.5f}, {lng:.5f})"

    sub_partes = []
    titulo_low = titulo.lower()

    def _add_sub(val):
        v = _limpiar_segmento_venezuela(val)
        if not v:
            return
        vl = v.lower()
        if vl == "venezuela" or vl == titulo_low:
            return
        if any(x.lower() == vl for x in sub_partes):
            return
        sub_partes.append(v)

    if calle_limpia and calle_limpia.lower() != titulo_low:
        _add_sub(calle_limpia)
    if sector_limpio and sector_limpio.lower() != titulo_low:
        _add_sub(sector_limpio)
    if ciudad_limpia:
        _add_sub(ciudad_limpia)
    if estado_limpio and len(sub_partes) < 3:
        _add_sub(estado_limpio)

    subtitulo = ", ".join(sub_partes)

    if es_hito and subtitulo:
        direccion_completa = f"{titulo} • {subtitulo}"
    elif subtitulo:
        direccion_completa = f"{titulo}, {subtitulo}"
    else:
        direccion_completa = titulo

    return {
        "exito": True,
        "titulo": titulo,
        "subtitulo": subtitulo or "Venezuela",
        "direccion_completa": direccion_completa,
        "nombre_lugar": hito_limpio or poi_resp_limpio,
        "calle": calle_limpia,
        "sector": sector_limpio,
        "ciudad": ciudad_limpia,
        "estado": estado_limpio,
        "sector_verificado": bool(sector_verificado and sector_limpio),
        "distancia_poi_m": int(round(distancia_poi_m)) if distancia_poi_m is not None else None,
        "fuente": fuente,
        "desde_cache": bool(desde_cache),
    }


def _invalidar_cache_mapa_cercano(lat, lng, radio_metros=75.0):
    try:
        delta = max(0.0008, radio_metros / 111000.0 * 1.5)
        filas = UbicacionCache.query.filter(
            UbicacionCache.lat >= lat - delta,
            UbicacionCache.lat <= lat + delta,
            UbicacionCache.lng >= lng - delta,
            UbicacionCache.lng <= lng + delta,
        ).all()
        for fila in filas:
            if _distancia_metros_haversine(lat, lng, fila.lat, fila.lng) <= radio_metros:
                db.session.delete(fila)
    except Exception as e:
        print(f"⚠️ Aviso invalidando caché mapa: {e}", flush=True)


@app.route('/api/mapa/direccion_exacta', methods=['GET', 'POST'])
def api_direccion_exacta_doble_motor():
    """
    Endpoint unificado Opción B v3 (Estilo Google Maps Nacional):
    1) Overrides verificados (Neon / GeoJSON opcional)
    2) Caché persistente en Neon (versión v2, cuadrícula ~11 m, 30 días)
    3) Paralelo: Google Places Zona/Hitos (300 m) + Google Geocoding + Mapbox Geocoding v6
    4) Respaldo OSM Nominatim solo si el sector quedó vacío
    """
    try:
        if request.method == 'POST':
            datos = request.get_json(silent=True) or {}
            raw_lat = datos.get('lat')
            raw_lng = datos.get('lng')
            incluir_poi = bool(datos.get('incluir_poi', True))
            forzar = bool(datos.get('forzar', False))
        else:
            raw_lat = request.args.get('lat')
            raw_lng = request.args.get('lng')
            incluir_poi = str(request.args.get('incluir_poi', '1')).lower() not in ('0', 'false')
            forzar = str(request.args.get('forzar', '0')).lower() in ('1', 'true')

        if raw_lat is None or raw_lng is None:
            return jsonify({"exito": False, "mensaje": "Parámetros lat y lng requeridos"}), 400

        lat = float(raw_lat)
        lng = float(raw_lng)
        celda_key = f"{MAPA_CACHE_VERSION}_{lat:.4f}_{lng:.4f}_{1 if incluir_poi else 0}"

        lugar_verif = _buscar_lugar_verificado_cercano(lat, lng)
        sector_geo = resolver_sector_verificado(lat, lng)

        if not forzar:
            cache_row = UbicacionCache.query.filter_by(celda_key=celda_key).first()
            limite_vigencia = datetime.utcnow() - timedelta(days=MAPA_CACHE_DIAS)
            if cache_row and cache_row.updated_at and cache_row.updated_at >= limite_vigencia:
                cache_row.hits = int(cache_row.hits or 0) + 1
                try:
                    db.session.commit()
                except Exception:
                    db.session.rollback()

                if lugar_verif or sector_geo:
                    nombre_ov = (lugar_verif.get("nombre_lugar") if lugar_verif else "") or cache_row.nombre_lugar
                    calle_ov = (lugar_verif.get("calle") if lugar_verif else "") or cache_row.calle
                    sector_ov = (
                        (lugar_verif.get("sector") if lugar_verif else "")
                        or (sector_geo.get("sector") if sector_geo else "")
                        or cache_row.sector
                    )
                    ciudad_ov = (
                        (lugar_verif.get("ciudad") if lugar_verif else "")
                        or (sector_geo.get("ciudad") if sector_geo else "")
                        or cache_row.ciudad
                    )
                    estado_ov = (
                        (lugar_verif.get("estado") if lugar_verif else "")
                        or (sector_geo.get("estado") if sector_geo else "")
                        or cache_row.estado
                    )
                    return jsonify(_construir_payload_direccion(
                        lat, lng,
                        hito_principal=nombre_ov,
                        calle=calle_ov,
                        sector=sector_ov,
                        ciudad=ciudad_ov,
                        estado=estado_ov,
                        sector_verificado=bool(sector_ov),
                        fuente="cache_neon+verificado",
                        desde_cache=True,
                    )), 200

                return jsonify({
                    "exito": True,
                    "titulo": cache_row.titulo,
                    "subtitulo": cache_row.subtitulo,
                    "direccion_completa": cache_row.direccion_completa,
                    "nombre_lugar": cache_row.nombre_lugar,
                    "calle": cache_row.calle,
                    "sector": cache_row.sector,
                    "ciudad": cache_row.ciudad,
                    "estado": cache_row.estado,
                    "sector_verificado": bool(cache_row.sector),
                    "distancia_poi_m": None,
                    "fuente": f"cache_neon({cache_row.fuente})",
                    "desde_cache": True,
                }), 200

        google_key = _obtener_google_maps_key_backend()
        mapbox_token = _obtener_mapbox_token_backend()

        if not google_key and not mapbox_token:
            return jsonify({
                "exito": False,
                "motivo": "sin_proveedores_configurados",
                "mensaje": "Configura GOOGLE_MAPS_API_KEY y MAPBOX_ACCESS_TOKEN en Render."
            }), 200

        zona_google = None
        geo_google = None
        geo_mapbox = None

        with ThreadPoolExecutor(max_workers=3) as pool:
            f_zona = pool.submit(_consultar_google_zona_y_hitos_backend, lat, lng, google_key) if (google_key and incluir_poi) else None
            f_geo = pool.submit(_consultar_google_geocoding_backend, lat, lng, google_key) if google_key else None
            f_mbx = pool.submit(_consultar_mapbox_reverse_v6_backend, lat, lng, mapbox_token) if mapbox_token else None

            if f_zona is not None:
                zona_google = f_zona.result()
            if f_geo is not None:
                geo_google = f_geo.result()
            if f_mbx is not None:
                geo_mapbox = f_mbx.result()

        sector_poi = (zona_google or {}).get("sector_poi")
        hito_principal_obj = (zona_google or {}).get("hito_principal")
        poi_respaldo_obj = (zona_google or {}).get("poi_respaldo")

        # Prioridad de Sector: Verificado > GeoJSON > Google Sector POI (<=300m, ej. 'Sector La Cruz') > Mapbox > OSM > Google Geocoding
        es_sector_verif = False
        sector_final = ""
        if lugar_verif and lugar_verif.get("sector"):
            sector_final = lugar_verif["sector"]
            es_sector_verif = True
        elif sector_geo and sector_geo.get("sector"):
            sector_final = sector_geo["sector"]
            es_sector_verif = True
        elif sector_poi and sector_poi.get("nombre"):
            sector_final = sector_poi["nombre"]
            es_sector_verif = True
        elif geo_mapbox and geo_mapbox.get("sector"):
            sector_final = geo_mapbox["sector"]
            es_sector_verif = True

        # Si todavía falta sector, consultar OSM Nominatim puntualmente (luego queda cacheado 30 días en Neon)
        geo_nom = None
        if not sector_final:
            geo_nom = _consultar_nominatim_sector_backend(lat, lng)
            if geo_nom and geo_nom.get("sector"):
                sector_final = geo_nom["sector"]
            elif geo_google and geo_google.get("sector"):
                sector_final = geo_google["sector"]

        calle_final = (
            (lugar_verif.get("calle") if lugar_verif else "")
            or (geo_google.get("calle") if geo_google else "")
            or (geo_mapbox.get("calle") if geo_mapbox else "")
            or (geo_nom.get("calle") if geo_nom else "")
            or (geo_google.get("interseccion") if geo_google else "")
        )

        ciudad_final = (
            (lugar_verif.get("ciudad") if lugar_verif else "")
            or (sector_geo.get("ciudad") if sector_geo else "")
            or (geo_mapbox.get("ciudad") if geo_mapbox else "")
            or (geo_google.get("ciudad") if geo_google else "")
            or (geo_nom.get("ciudad") if geo_nom else "")
        )

        estado_final = (
            (lugar_verif.get("estado") if lugar_verif else "")
            or (sector_geo.get("estado") if sector_geo else "")
            or (geo_mapbox.get("estado") if geo_mapbox else "")
            or (geo_google.get("estado") if geo_google else "")
            or (geo_nom.get("estado") if geo_nom else "")
        )

        hito_nombre = ""
        dist_poi_m = None
        if lugar_verif and lugar_verif.get("nombre_lugar"):
            hito_nombre = lugar_verif["nombre_lugar"]
        elif hito_principal_obj and hito_principal_obj.get("nombre"):
            hito_nombre = hito_principal_obj["nombre"]
            dist_poi_m = hito_principal_obj.get("distancia_m")

        poi_respaldo_nombre = (poi_respaldo_obj.get("nombre") if poi_respaldo_obj else "") or (
            geo_google.get("establecimiento") if geo_google else ""
        )

        formatted_fb = (
            (geo_mapbox.get("full_address") if geo_mapbox else "")
            or (geo_google.get("formatted_address") if geo_google else "")
        )

        partes_fuente = []
        if zona_google or geo_google:
            partes_fuente.append("google")
        if geo_mapbox:
            partes_fuente.append("mapbox_v6")
        if sector_poi:
            partes_fuente.append("google_sector_poi")
        if geo_nom and geo_nom.get("sector"):
            partes_fuente.append("osm")
        fuente_str = "+".join(partes_fuente) if partes_fuente else "doble_motor"

        payload = _construir_payload_direccion(
            lat, lng,
            hito_principal=hito_nombre,
            poi_respaldo=poi_respaldo_nombre,
            calle=calle_final,
            sector=sector_final,
            ciudad=ciudad_final,
            estado=estado_final,
            formatted_fallback=formatted_fb,
            sector_verificado=es_sector_verif,
            distancia_poi_m=dist_poi_m,
            fuente=fuente_str,
            desde_cache=False,
        )

        if payload["calle"] or payload["sector"] or payload["nombre_lugar"]:
            try:
                existente = UbicacionCache.query.filter_by(celda_key=celda_key).first()
                ahora_utc = datetime.utcnow()
                if existente:
                    existente.lat = lat
                    existente.lng = lng
                    existente.titulo = payload["titulo"][:200]
                    existente.subtitulo = payload["subtitulo"][:255]
                    existente.direccion_completa = payload["direccion_completa"][:350]
                    existente.nombre_lugar = payload["nombre_lugar"][:200]
                    existente.calle = payload["calle"][:200]
                    existente.sector = payload["sector"][:150]
                    existente.ciudad = payload["ciudad"][:120]
                    existente.estado = payload["estado"][:120]
                    existente.fuente = fuente_str[:100]
                    existente.updated_at = ahora_utc
                else:
                    nuevo_cache = UbicacionCache(
                        celda_key=celda_key,
                        lat=lat,
                        lng=lng,
                        titulo=payload["titulo"][:200],
                        subtitulo=payload["subtitulo"][:255],
                        direccion_completa=payload["direccion_completa"][:350],
                        nombre_lugar=payload["nombre_lugar"][:200],
                        calle=payload["calle"][:200],
                        sector=payload["sector"][:150],
                        ciudad=payload["ciudad"][:120],
                        estado=payload["estado"][:120],
                        fuente=fuente_str[:100],
                        hits=1,
                        created_at=ahora_utc,
                        updated_at=ahora_utc,
                    )
                    db.session.add(nuevo_cache)
                db.session.commit()
            except IntegrityError:
                db.session.rollback()
            except Exception as e_cache:
                db.session.rollback()
                print(f"⚠️ Aviso guardando caché de mapa en Neon: {e_cache}", flush=True)

        return jsonify(payload), 200
    except (ValueError, TypeError):
        return jsonify({"exito": False, "mensaje": "Coordenadas inválidas"}), 400
    except Exception as e:
        db.session.rollback()
        print("ERROR EN /api/mapa/direccion_exacta:\n", traceback.format_exc(), flush=True)
        return jsonify({"exito": False, "mensaje": str(e)}), 500


# ==============================================================================
# --- BUSCADOR NACIONAL EN BACKEND (AUTOCOMPLETE + TEXT SEARCH + MAPBOX v6) ---
# ==============================================================================

def _buscar_google_autocomplete_backend(query, lat, lng, api_key, session_token=""):
    if not api_key:
        return []
    try:
        body = {
            "input": query,
            "includedRegionCodes": ["ve"],
            "languageCode": "es",
            "regionCode": "VE",
            "locationBias": {
                "circle": {
                    "center": {"latitude": lat, "longitude": lng},
                    "radius": 25000.0,
                }
            },
            "origin": {"latitude": lat, "longitude": lng},
        }
        if session_token:
            body["sessionToken"] = session_token

        req = urllib.request.Request(
            "https://places.googleapis.com/v1/places:autocomplete",
            data=json.dumps(body).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "X-Goog-Api-Key": api_key,
                "X-Goog-FieldMask": "suggestions.placePrediction",
            },
            method="POST",
        )
        ctx = ssl.create_default_context()
        with urllib.request.urlopen(req, timeout=4.5, context=ctx) as resp:
            if resp.status != 200:
                return []
            data = json.loads(resp.read().decode("utf-8"))
            out = []
            for item in (data.get("suggestions") or []):
                pred = item.get("placePrediction")
                if not isinstance(pred, dict):
                    continue
                pid = str(pred.get("placeId") or "").strip()
                if not pid:
                    continue
                sf = pred.get("structuredFormat") or {}
                main_t = str((sf.get("mainText") or {}).get("text") or "").strip()
                sec_t = str((sf.get("secondaryText") or {}).get("text") or "").strip()
                full_t = str((pred.get("text") or {}).get("text") or "").strip()
                nombre = main_t or _limpiar_direccion_completa_venezuela(full_t, max_seg=2)
                sub = _limpiar_direccion_completa_venezuela(sec_t, max_seg=3) or "Venezuela"
                completo = _limpiar_direccion_completa_venezuela(full_t or f"{nombre}, {sub}", max_seg=4)
                dist_m = pred.get("distanceMeters")
                dist_km = (float(dist_m) / 1000.0) if dist_m is not None else None
                out.append({
                    "place_id": pid,
                    "nombre": nombre,
                    "subtitulo": sub,
                    "nombre_completo": completo or nombre,
                    "lat": None,
                    "lng": None,
                    "distancia_km": dist_km,
                    "distancia_texto": _formatear_distancia_corta_backend(dist_km) if dist_km is not None else "",
                    "categoria": _clasificar_categoria_backend(pred.get("types") or []),
                    "requiere_detalle": True,
                    "fuente": "google_autocomplete_backend",
                })
            return out
    except urllib.error.HTTPError as e:
        detalle = e.read().decode("utf-8", errors="ignore")[:200]
        print(f"⚠️ [MAPA-BACKEND] Autocomplete HTTP {e.code}: {detalle}", flush=True)
    except Exception as e:
        print(f"⚠️ [MAPA-BACKEND] Aviso Autocomplete: {e}", flush=True)
    return []


def _buscar_google_textsearch_backend(query, lat, lng, api_key):
    """Complemento vital en Venezuela: encuentra sectores/barrios (ej. 'Sector la cruz') con lat/lng exactas."""
    if not api_key or len(query) < 3:
        return []
    try:
        body = {
            "textQuery": query,
            "languageCode": "es",
            "regionCode": "VE",
            "maxResultCount": 8,
            "locationBias": {
                "circle": {
                    "center": {"latitude": lat, "longitude": lng},
                    "radius": 25000.0,
                }
            },
        }
        req = urllib.request.Request(
            "https://places.googleapis.com/v1/places:searchText",
            data=json.dumps(body).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "X-Goog-Api-Key": api_key,
                "X-Goog-FieldMask": "places.id,places.displayName,places.shortFormattedAddress,places.formattedAddress,places.location,places.types",
            },
            method="POST",
        )
        ctx = ssl.create_default_context()
        with urllib.request.urlopen(req, timeout=4.5, context=ctx) as resp:
            if resp.status != 200:
                return []
            data = json.loads(resp.read().decode("utf-8"))
            out = []
            for p in (data.get("places") or []):
                if not isinstance(p, dict):
                    continue
                loc = p.get("location") or {}
                if loc.get("latitude") is None or loc.get("longitude") is None:
                    continue
                plat = float(loc["latitude"])
                plng = float(loc["longitude"])
                if not _esta_en_venezuela_backend(plat, plng):
                    continue
                pid = str(p.get("id") or "").strip()
                display = str((p.get("displayName") or {}).get("text") or "").strip()
                raw_dir = str(p.get("shortFormattedAddress") or p.get("formattedAddress") or "").strip()
                dir_limpia = _limpiar_direccion_completa_venezuela(raw_dir, max_seg=3)
                partes = [x.strip() for x in dir_limpia.split(",") if x.strip()]
                nombre = _normalizar_capitalizacion_sector(display) if _PATRON_NOMBRE_SECTOR_VE.search(display) else (display or (partes[0] if partes else query))
                sub = dir_limpia
                if partes and partes[0].lower() == nombre.lower():
                    sub = ", ".join(partes[1:])
                completo = f"{nombre}, {sub}" if (sub and nombre.lower() not in sub.lower()) else (dir_limpia or nombre)
                dist_km = _distancia_metros_haversine(lat, lng, plat, plng) / 1000.0
                out.append({
                    "place_id": pid,
                    "nombre": nombre,
                    "subtitulo": sub or "Venezuela",
                    "nombre_completo": completo,
                    "lat": plat,
                    "lng": plng,
                    "distancia_km": dist_km,
                    "distancia_texto": _formatear_distancia_corta_backend(dist_km),
                    "categoria": _clasificar_categoria_backend(p.get("types") or []),
                    "requiere_detalle": False,
                    "fuente": "google_textsearch_backend",
                })
            return out
    except urllib.error.HTTPError as e:
        detalle = e.read().decode("utf-8", errors="ignore")[:200]
        print(f"⚠️ [MAPA-BACKEND] TextSearch HTTP {e.code}: {detalle}", flush=True)
    except Exception as e:
        print(f"⚠️ [MAPA-BACKEND] Aviso TextSearch: {e}", flush=True)
    return []


def _buscar_mapbox_forward_v6_backend(query, lat, lng, token):
    if not token or len(query) < 2:
        return []
    try:
        qs = urllib.parse.urlencode({
            "q": query,
            "proximity": f"{lng:.6f},{lat:.6f}",
            "country": "ve",
            "language": "es",
            "autocomplete": "true",
            "limit": "6",
            "access_token": token,
        })
        url = f"https://api.mapbox.com/search/geocode/v6/forward?{qs}"
        req = urllib.request.Request(
            url,
            headers={"Accept": "application/json", "User-Agent": "JaydiExpressServer/1.0"},
            method="GET",
        )
        ctx = ssl.create_default_context()
        with urllib.request.urlopen(req, timeout=4.0, context=ctx) as resp:
            if resp.status != 200:
                return []
            data = json.loads(resp.read().decode("utf-8"))
            out = []
            for feat in (data.get("features") or []):
                if not isinstance(feat, dict):
                    continue
                coords = (feat.get("geometry") or {}).get("coordinates")
                props = feat.get("properties") or {}
                if not isinstance(coords, list) or len(coords) < 2:
                    continue
                plng, plat = float(coords[0]), float(coords[1])
                if not _esta_en_venezuela_backend(plat, plng):
                    continue
                nombre = str(props.get("name_preferred") or props.get("name") or "").strip()
                if not nombre:
                    continue
                place_fmt = _limpiar_direccion_completa_venezuela(props.get("place_formatted") or "", max_seg=3)
                full_addr = _limpiar_direccion_completa_venezuela(props.get("full_address") or f"{nombre}, {place_fmt}", max_seg=4)
                dist_km = _distancia_metros_haversine(lat, lng, plat, plng) / 1000.0
                ftype = str(props.get("feature_type") or "")
                out.append({
                    "place_id": "",
                    "nombre": _normalizar_capitalizacion_sector(nombre) if _PATRON_NOMBRE_SECTOR_VE.search(nombre) else nombre,
                    "subtitulo": place_fmt or "Venezuela",
                    "nombre_completo": full_addr or nombre,
                    "lat": plat,
                    "lng": plng,
                    "distancia_km": dist_km,
                    "distancia_texto": _formatear_distancia_corta_backend(dist_km),
                    "categoria": "route" if ftype in ("street", "address") else "place",
                    "requiere_detalle": False,
                    "fuente": "mapbox_v6_forward",
                })
            return out
    except Exception as e:
        print(f"⚠️ [MAPA-BACKEND] Aviso Mapbox forward: {e}", flush=True)
    return []


@app.route('/api/mapa/autocompletar', methods=['POST'])
def api_autocompletar_nacional():
    """
    Buscador inteligente nacional (Android + iOS sin 403):
    Combina en paralelo Google Places TextSearch + Google Places Autocomplete + Mapbox v6 Forward,
    sesgado a la zona actual del usuario y ordenado priorizando coincidencias cercanas.
    """
    try:
        datos = request.get_json(silent=True) or {}
        query = str(datos.get('query') or '').strip()
        if len(query) < 2:
            return jsonify({"exito": True, "resultados": []}), 200

        lat = float(datos.get('lat') or 10.3445)
        lng = float(datos.get('lng') or -67.0432)
        session_token = str(datos.get('session_token') or '').strip()

        google_key = _obtener_google_maps_key_backend()
        mapbox_token = _obtener_mapbox_token_backend()

        res_text = []
        res_auto = []
        res_mbx = []

        with ThreadPoolExecutor(max_workers=3) as pool:
            f_text = pool.submit(_buscar_google_textsearch_backend, query, lat, lng, google_key) if google_key else None
            f_auto = pool.submit(_buscar_google_autocomplete_backend, query, lat, lng, google_key, session_token) if google_key else None
            f_mbx = pool.submit(_buscar_mapbox_forward_v6_backend, query, lat, lng, mapbox_token) if mapbox_token else None

            if f_text is not None:
                res_text = f_text.result() or []
            if f_auto is not None:
                res_auto = f_auto.result() or []
            if f_mbx is not None:
                res_mbx = f_mbx.result() or []

        # Deduplicar dando prioridad a los que ya tienen lat/lng (TextSearch y Mapbox) sobre Autocomplete
        combinados = []
        vistos_pid = set()
        vistos_nom = set()

        for lista in (res_text, res_auto, res_mbx):
            for item in lista:
                pid = str(item.get("place_id") or "").strip()
                nom_key = f"{str(item.get('nombre') or '').strip().lower()}|{str(item.get('subtitulo') or '').strip().lower()}"
                if pid and pid in vistos_pid:
                    continue
                if nom_key in vistos_nom:
                    continue
                if pid:
                    vistos_pid.add(pid)
                vistos_nom.add(nom_key)
                combinados.append(item)

        q_low = query.lower()

        def _score_orden(it):
            nom = str(it.get("nombre") or "").lower()
            dist = float(it.get("distancia_km")) if it.get("distancia_km") is not None else 9999.0
            cerca_zona = 0 if dist <= 25.0 else 1
            coincide_inicio = 0 if (nom.startswith(q_low) or q_low in nom) else 1
            return (cerca_zona, coincide_inicio, dist)

        combinados.sort(key=_score_orden)
        return jsonify({
            "exito": True,
            "total": len(combinados[:10]),
            "resultados": combinados[:10],
        }), 200
    except Exception as e:
        print("ERROR EN /api/mapa/autocompletar:\n", traceback.format_exc(), flush=True)
        return jsonify({"exito": False, "resultados": [], "mensaje": str(e)}), 500


@app.route('/api/mapa/detalle_lugar', methods=['POST'])
def api_detalle_lugar_backend():
    """Resuelve coordenadas exactas de un place_id vía Google Place Details (New) desde el servidor."""
    try:
        datos = request.get_json(silent=True) or {}
        place_id = str(datos.get('place_id') or '').strip()
        session_token = str(datos.get('session_token') or '').strip()
        google_key = _obtener_google_maps_key_backend()

        if not place_id or not google_key:
            return jsonify({"exito": False, "mensaje": "place_id o clave Google faltante"}), 400

        params = {"languageCode": "es", "regionCode": "VE"}
        if session_token:
            params["sessionToken"] = session_token
        url = f"https://places.googleapis.com/v1/places/{urllib.parse.quote(place_id)}?{urllib.parse.urlencode(params)}"

        req = urllib.request.Request(
            url,
            headers={
                "X-Goog-Api-Key": google_key,
                "X-Goog-FieldMask": "id,displayName,formattedAddress,shortFormattedAddress,location",
            },
            method="GET",
        )
        ctx = ssl.create_default_context()
        with urllib.request.urlopen(req, timeout=6.0, context=ctx) as resp:
            if resp.status != 200:
                return jsonify({"exito": False}), 404
            data = json.loads(resp.read().decode("utf-8"))
            loc = data.get("location") or {}
            if loc.get("latitude") is None or loc.get("longitude") is None:
                return jsonify({"exito": False}), 404
            display = str((data.get("displayName") or {}).get("text") or "").strip()
            short_addr = str(data.get("shortFormattedAddress") or "").strip()
            full_addr = str(data.get("formattedAddress") or "").strip()
            dir_limpia = _limpiar_direccion_completa_venezuela(short_addr or full_addr, max_seg=3)
            nombre_final = _normalizar_capitalizacion_sector(display) if _PATRON_NOMBRE_SECTOR_VE.search(display) else (display or dir_limpia or full_addr)
            completo = f"{nombre_final}, {dir_limpia}" if (nombre_final and dir_limpia and nombre_final.lower() not in dir_limpia.lower()) else (dir_limpia or nombre_final)
            return jsonify({
                "exito": True,
                "place_id": place_id,
                "nombre": nombre_final,
                "subtitulo": dir_limpia or "Venezuela",
                "nombre_completo": completo,
                "direccion_exacta": full_addr,
                "lat": float(loc["latitude"]),
                "lng": float(loc["longitude"]),
                "requiere_detalle": False,
                "fuente": "google_place_details_backend",
            }), 200
    except Exception as e:
        print("ERROR EN /api/mapa/detalle_lugar:\n", traceback.format_exc(), flush=True)
        return jsonify({"exito": False, "mensaje": str(e)}), 500


@app.route('/api/mapa/populares', methods=['POST'])
def api_lugares_populares_cercanos_backend():
    """Devuelve lugares populares cerca del GPS del usuario usando la clave del servidor (Android + iOS)."""
    try:
        datos = request.get_json(silent=True) or {}
        lat = float(datos.get('lat') or 10.3445)
        lng = float(datos.get('lng') or -67.0432)
        google_key = _obtener_google_maps_key_backend()
        if not google_key:
            return jsonify({"exito": False, "resultados": []}), 200

        body = {
            "includedTypes": [
                "shopping_mall", "hospital", "pharmacy", "supermarket",
                "subway_station", "bus_station", "park", "university",
            ],
            "maxResultCount": 8,
            "rankPreference": "POPULARITY",
            "languageCode": "es",
            "regionCode": "VE",
            "locationRestriction": {
                "circle": {
                    "center": {"latitude": lat, "longitude": lng},
                    "radius": 6000.0,
                }
            },
        }
        req = urllib.request.Request(
            "https://places.googleapis.com/v1/places:searchNearby",
            data=json.dumps(body).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "X-Goog-Api-Key": google_key,
                "X-Goog-FieldMask": "places.id,places.displayName,places.shortFormattedAddress,places.formattedAddress,places.location,places.types",
            },
            method="POST",
        )
        ctx = ssl.create_default_context()
        with urllib.request.urlopen(req, timeout=5.0, context=ctx) as resp:
            if resp.status != 200:
                return jsonify({"exito": False, "resultados": []}), 200
            data = json.loads(resp.read().decode("utf-8"))
            out = []
            vistos = set()
            for p in (data.get("places") or []):
                if not isinstance(p, dict):
                    continue
                loc = p.get("location") or {}
                if loc.get("latitude") is None or loc.get("longitude") is None:
                    continue
                plat, plng = float(loc["latitude"]), float(loc["longitude"])
                if not _esta_en_venezuela_backend(plat, plng):
                    continue
                pid = str(p.get("id") or "").strip()
                nombre = str((p.get("displayName") or {}).get("text") or "").strip()
                if not nombre or (pid and pid in vistos):
                    continue
                if pid:
                    vistos.add(pid)
                raw_dir = str(p.get("shortFormattedAddress") or p.get("formattedAddress") or "").strip()
                sub = _limpiar_direccion_completa_venezuela(raw_dir, max_seg=3)
                dist_km = _distancia_metros_haversine(lat, lng, plat, plng) / 1000.0
                out.append({
                    "place_id": pid,
                    "nombre": nombre,
                    "subtitulo": sub or "Cerca de ti",
                    "nombre_completo": f"{nombre}, {sub}" if sub else nombre,
                    "lat": plat,
                    "lng": plng,
                    "distancia_km": dist_km,
                    "distancia_texto": _formatear_distancia_corta_backend(dist_km),
                    "categoria": _clasificar_categoria_backend(p.get("types") or []),
                    "requiere_detalle": False,
                    "fuente": "google_nearby_popular_backend",
                })
            out.sort(key=lambda x: x["distancia_km"])
            return jsonify({"exito": True, "resultados": out}), 200
    except Exception as e:
        print(f"⚠️ Aviso /api/mapa/populares: {e}", flush=True)
        return jsonify({"exito": False, "resultados": []}), 200


@app.route('/api/mapa/ruta', methods=['POST'])
def api_calcular_ruta_google_backend():
    """
    Proxy seguro de Google Routes API v2 en el servidor (Android + iOS sin exponer API Key en la app).
    Recibe: origin_lat, origin_lng, dest_lat, dest_lng, incluir_polyline (bool, default True).
    Requiere que 'Routes API' esté habilitada en la clave GOOGLE_MAPS_API_KEY de Render.
    """
    try:
        datos = request.get_json(silent=True) or {}
        raw_olat = datos.get('origin_lat')
        raw_olng = datos.get('origin_lng')
        raw_dlat = datos.get('dest_lat')
        raw_dlng = datos.get('dest_lng')
        incluir_polyline = bool(datos.get('incluir_polyline', True))

        if None in (raw_olat, raw_olng, raw_dlat, raw_dlng):
            return jsonify({"exito": False, "mensaje": "Coordenadas de origen y destino requeridas"}), 400

        olat = float(raw_olat)
        olng = float(raw_olng)
        dlat = float(raw_dlat)
        dlng = float(raw_dlng)

        google_key = _obtener_google_maps_key_backend()
        if not google_key:
            return jsonify({"exito": False, "motivo": "sin_google_key"}), 200

        field_mask = (
            "routes.duration,routes.distanceMeters,routes.polyline.encodedPolyline"
            if incluir_polyline
            else "routes.duration,routes.distanceMeters"
        )
        payload = json.dumps({
            "origin": {
                "location": {
                    "latLng": {"latitude": olat, "longitude": olng}
                }
            },
            "destination": {
                "location": {
                    "latLng": {"latitude": dlat, "longitude": dlng}
                }
            },
            "travelMode": "DRIVE",
            "routingPreference": "TRAFFIC_UNAWARE",
            "computeAlternativeRoutes": False,
            "languageCode": "es-419",
            "units": "METRIC",
        }).encode("utf-8")

        req = urllib.request.Request(
            "https://routes.googleapis.com/directions/v2:computeRoutes",
            data=payload,
            headers={
                "Content-Type": "application/json",
                "X-Goog-Api-Key": google_key,
                "X-Goog-FieldMask": field_mask,
            },
            method="POST",
        )
        ctx = ssl.create_default_context()
        with urllib.request.urlopen(req, timeout=8.0, context=ctx) as resp:
            if resp.status != 200:
                return jsonify({"exito": False, "motivo": f"http_{resp.status}"}), 200
            data = json.loads(resp.read().decode("utf-8"))
            routes = data.get("routes") or []
            if not routes:
                return jsonify({"exito": False, "motivo": "sin_rutas"}), 200

            r0 = routes[0]
            dist_m = float(r0.get("distanceMeters") or 0.0)
            dur_raw = str(r0.get("duration") or "0s").strip().rstrip("s")
            try:
                dur_s = float(dur_raw)
            except ValueError:
                dur_s = 0.0
            encoded = str((r0.get("polyline") or {}).get("encodedPolyline") or "")

            return jsonify({
                "exito": True,
                "distance": dist_m,
                "duration": dur_s,
                "encoded_polyline": encoded,
                "fuente": "google_routes_backend",
            }), 200
    except urllib.error.HTTPError as e:
        detalle = e.read().decode("utf-8", errors="ignore")[:240]
        print(f"⚠️ [MAPA-BACKEND] Routes API HTTP {e.code}: {detalle}", flush=True)
        return jsonify({"exito": False, "motivo": f"google_http_{e.code}", "detalle": detalle}), 200
    except (ValueError, TypeError):
        return jsonify({"exito": False, "mensaje": "Coordenadas inválidas"}), 400
    except Exception as e:
        print("ERROR EN /api/mapa/ruta:\n", traceback.format_exc(), flush=True)
        return jsonify({"exito": False, "mensaje": str(e)}), 500


@app.route('/api/mapa/reportar_ubicacion', methods=['POST'])
def api_reportar_correccion_ubicacion():
    """Endpoint administrativo / interno para correcciones manuales verificadas en Neon."""
    try:
        datos = request.get_json(silent=True) or {}
        raw_lat = datos.get('lat')
        raw_lng = datos.get('lng')
        sector = _limpiar_segmento_venezuela(datos.get('sector') or '')
        nombre_lugar = _limpiar_segmento_venezuela(datos.get('nombre_lugar') or '')
        calle = _limpiar_segmento_venezuela(datos.get('calle') or '')
        ciudad = _limpiar_segmento_venezuela(datos.get('ciudad') or '')
        estado = _limpiar_segmento_venezuela(datos.get('estado') or '')
        user_id = datos.get('user_id')

        if raw_lat is None or raw_lng is None or not sector:
            return jsonify({"exito": False, "mensaje": "Coordenadas y sector requeridos"}), 400

        lat = float(raw_lat)
        lng = float(raw_lng)
        auto_aprobar = os.environ.get('MAPA_AUTO_APROBAR_CORRECCIONES', 'false').strip().lower() == 'true'

        registro = LugarVerificado(
            lat=lat,
            lng=lng,
            radio_metros=float(datos.get('radio_metros') or 55.0),
            nombre_lugar=nombre_lugar[:200],
            calle=calle[:200],
            sector=sector[:150],
            ciudad=ciudad[:120],
            estado=estado[:120],
            confirmaciones=1,
            aprobado=auto_aprobar,
            reportado_por_id=int(user_id) if user_id else None,
            created_at=datetime.utcnow(),
            updated_at=datetime.utcnow(),
        )
        db.session.add(registro)
        if registro.aprobado:
            _invalidar_cache_mapa_cercano(lat, lng, radio_metros=float(registro.radio_metros or 55.0) + 20.0)
        db.session.commit()
        return jsonify({"exito": True, "id": registro.id, "aprobado": bool(registro.aprobado)}), 201
    except Exception as e:
        db.session.rollback()
        return jsonify({"exito": False, "mensaje": str(e)}), 500


@app.route('/api/admin/mapa/correcciones', methods=['GET'])
def api_admin_listar_correcciones_mapa():
    try:
        items = LugarVerificado.query.order_by(LugarVerificado.updated_at.desc()).limit(100).all()
        return jsonify([{
            "id": c.id,
            "lat": c.lat,
            "lng": c.lng,
            "radio_metros": c.radio_metros,
            "nombre_lugar": c.nombre_lugar,
            "calle": c.calle,
            "sector": c.sector,
            "ciudad": c.ciudad,
            "estado": c.estado,
            "confirmaciones": c.confirmaciones,
            "aprobado": bool(c.aprobado),
            "fecha_ve": utc_a_venezuela_str(c.updated_at or c.created_at),
        } for c in items]), 200
    except Exception as e:
        return jsonify({"status": "error", "mensaje": str(e)}), 500


@app.route('/api/admin/mapa/correcciones/<int:corr_id>/aprobar', methods=['POST'])
def api_admin_aprobar_correccion_mapa(corr_id):
    try:
        item = _get_by_id(LugarVerificado, corr_id)
        if not item:
            return jsonify({"status": "error", "mensaje": "Corrección no encontrada"}), 404
        item.aprobado = True
        item.updated_at = datetime.utcnow()
        _invalidar_cache_mapa_cercano(item.lat, item.lng, radio_metros=float(item.radio_metros or 55.0) + 20.0)
        db.session.commit()
        return jsonify({"status": "success", "mensaje": f"Sector '{item.sector}' aprobado y caché actualizado"}), 200
    except Exception as e:
        db.session.rollback()
        return jsonify({"status": "error", "mensaje": str(e)}), 500


@app.route('/api/admin/mapa/limpiar_cache', methods=['POST'])
def api_admin_limpiar_cache_mapa():
    try:
        eliminados = UbicacionCache.query.delete(synchronize_session=False)
        db.session.commit()
        return jsonify({"status": "success", "eliminados": eliminados}), 200
    except Exception as e:
        db.session.rollback()
        return jsonify({"status": "error", "mensaje": str(e)}), 500


@app.route('/api/mapa/diagnostico', methods=['GET'])
def api_diagnostico_mapa_doble_motor():
    try:
        total_cache = UbicacionCache.query.count()
        total_verificados = LugarVerificado.query.filter_by(aprobado=True).count()
        total_pendientes = LugarVerificado.query.filter_by(aprobado=False).count()
    except Exception:
        total_cache, total_verificados, total_pendientes = 0, 0, 0

    return jsonify({
        "status": "success",
        "motor": "opcion_b_v4_seguro_rutas_y_busqueda_backend",
        "cache_version": MAPA_CACHE_VERSION,
        "google_configurado": bool(_obtener_google_maps_key_backend()),
        "mapbox_configurado": bool(_obtener_mapbox_token_backend()),
        "cache_dias": MAPA_CACHE_DIAS,
        "total_cache_neon": total_cache,
        "total_lugares_verificados": total_verificados,
        "total_correcciones_pendientes": total_pendientes,
        "total_poligonos_geojson": len(_cargar_sectores_geojson()),
    }), 200



# ==============================================================================
# --- MÓDULO LEGAL (TÉRMINOS Y CONDICIONES v1.1) Y AUDITORÍA DE ENVÍOS ADMIN ---
# ==============================================================================

def _obtener_contenido_terminos(rol):
    rol_norm = 'conductor' if str(rol or '').strip().lower() in ('conductor', 'repartidor', 'driver', 'drivers') else 'cliente'
    pie_corporativo = (
        f"DATOS CORPORATIVOS Y DE CONTACTO OFICIAL\n"
        f"Razón Social: {EMPRESA_RAZON_SOCIAL}\n"
        f"RIF: {EMPRESA_RIF}\n"
        f"Domicilio Fiscal: {EMPRESA_DOMICILIO}\n"
        f"Teléfonos Corporativos Asociados: +58 {EMPRESA_TELEFONO_BNC} / +58 {EMPRESA_TELEFONO_SOPORTE}\n"
        f"Correo Electrónico Oficial de Soporte: {EMPRESA_CORREO_SOPORTE}"
    )

    if rol_norm == 'conductor':
        titulo = "Términos y Condiciones para Conductores Independientes — Jaydi Drivers"
        secciones = [
            {
                "titulo": "1. Objeto y Naturaleza Estrictamente Mercantil (Sin Relación Laboral)",
                "contenido": (
                    f"Los presentes Términos y Condiciones regulan el acceso y uso de la plataforma tecnológica "
                    f"Jaydi Drivers, operada por {EMPRESA_RAZON_SOCIAL} (RIF {EMPRESA_RIF}). El Conductor declara "
                    f"expresamente actuar como prestador independiente de servicios de transporte y encomiendas por "
                    f"cuenta propia, con vehículo propio o legítimamente autorizado, decidiendo libremente sus horarios, "
                    f"conexión y aceptación de solicitudes. Entre {EMPRESA_RAZON_SOCIAL} y el Conductor NO existe relación "
                    f"laboral, subordinación, dependencia, salario ni prestaciones sociales conforme a la Ley Orgánica "
                    f"del Trabajo, los Trabajadores y las Trabajadoras (LOTTT)."
                )
            },
            {
                "titulo": "2. Requisitos de Registro, Verificación KYC y Documentación Vehicular",
                "contenido": (
                    "Para operar en la plataforma, el Conductor debe completar el proceso de verificación de identidad (KYC) "
                    "y cargar documentación vigente y veraz (cédula de identidad, licencia de conducir, certificado médico vial, "
                    "póliza RCV, carnet de circulación, video de inspección del vehículo y, para modalidad Moto, fotografías "
                    "de dos cascos en buen estado para conductor y pasajero). La falsificación o vencimiento de documentos "
                    "faculta la suspensión inmediata de la cuenta."
                )
            },
            {
                "titulo": "3. Estructura de Comisiones (Moto y Carro) y Retiros Semanales",
                "contenido": (
                    f"Por el uso de la infraestructura tecnológica de intermediación, {EMPRESA_RAZON_SOCIAL} aplica una "
                    f"comisión uniforme del {COMISION_PLATAFORMA_PCT:.0f}% sobre el valor de cada servicio completado, "
                    f"aplicable por igual a conductores en modalidad Moto y modalidad Carro, tanto en pagos digitales "
                    f"(Pago Móvil BNC / C2P) como en efectivo. Las propinas verificadas pertenecen al 100% al Conductor. "
                    f"Los fondos disponibles en el monedero electrónico del Conductor se retiran con frecuencia semanal "
                    f"los días sábados dentro de la ventana operativa (6:00 PM a 11:59 PM hora de Venezuela) mediante Pago Móvil "
                    f"a la cuenta registrada por el propio Conductor."
                )
            },
            {
                "titulo": "4. Protocolo Obligatorio en Modo Envíos: Verificación Visual y Derecho de Rechazo",
                "contenido": (
                    "Cuando el Conductor acepte un servicio en modalidad Envíos, tendrá acceso directo dentro de la aplicación "
                    "a la descripción declarada del objeto y a la fotografía del paquete subida por el cliente. Antes de retirar "
                    "el paquete o iniciar el traslado, el Conductor está obligado a verificar visualmente que el empaque u objeto "
                    "físico coincida con la fotografía y descripción registradas y confirmar dicha verificación en la aplicación. "
                    "Si el objeto físico no coincide, presenta alteraciones o genera sospecha razonable de contener artículos "
                    "prohibidos o sustancias ilícitas, el Conductor tiene el pleno derecho y deber de rechazar el traslado y "
                    "reportarlo de inmediato a soporte sin penalización."
                )
            },
            {
                "titulo": "5. Responsabilidad Civil, Seguridad Vial y Protección de Usuarios",
                "contenido": (
                    "El Conductor asume la responsabilidad exclusiva por el cumplimiento de la Ley de Transporte Terrestre, "
                    "el mantenimiento mecánico del vehículo, la integridad del pasajero o de los paquetes trasladados y los "
                    "daños a terceros derivados de su conducción. Queda prohibido el trato irrespetuoso, acoso, desvío "
                    "injustificado de ruta o cobros adicionales fuera de la tarifa reflejada en la aplicación."
                )
            },
            {
                "titulo": "6. Causales de Suspensión, Apelaciones y Privacidad de Datos",
                "contenido": (
                    f"{EMPRESA_RAZON_SOCIAL} podrá suspender temporal o definitivamente la cuenta del Conductor ante reportes "
                    f"verificados de fraude, suplantación, manipulación de pagos, incumplimiento reiterado o violación de la "
                    f"ley. El Conductor autoriza el tratamiento seguro de sus datos y documentos KYC con fines de validación, "
                    f"seguridad, trazabilidad operativa y atención de requerimientos de autoridades competentes."
                )
            },
            {
                "titulo": "7. Aceptación Electrónica y Legislación Aplicable",
                "contenido": (
                    f"Al completar la lectura y pulsar 'Aceptar y continuar', el Conductor suscribe electrónicamente este "
                    f"contrato mercantil (Versión {TERMINOS_VERSION_ACTUAL}) regido por las leyes de la República Bolivariana "
                    f"de Venezuela, con jurisdicción en los tribunales competentes del Estado Miranda."
                )
            },
            {
                "titulo": "8. Identificación de la Empresa",
                "contenido": pie_corporativo
            }
        ]
    else:
        titulo = "Términos y Condiciones de Uso para Clientes — Jaydi Express"
        secciones = [
            {
                "titulo": "1. Rol de Intermediación Tecnológica",
                "contenido": (
                    f"Jaydi Express es una plataforma tecnológica operada por {EMPRESA_RAZON_SOCIAL} (RIF {EMPRESA_RIF}) "
                    f"que conecta a usuarios (Clientes) con conductores independientes y comercios afiliados para solicitar "
                    f"traslados en Moto o Carro, envíos de paquetes y entregas. {EMPRESA_RAZON_SOCIAL} actúa exclusivamente "
                    f"como intermediario tecnológico y no presta directamente servicios de transporte ni mensajería por cuenta propia."
                )
            },
            {
                "titulo": "2. Registro, Veracidad de Datos y Seguridad de la Cuenta",
                "contenido": (
                    "El Cliente declara ser mayor de edad y proporcionar información veraz, actualizada y completa al crear "
                    "su cuenta. Es responsable del resguardo de sus credenciales de acceso y de todas las solicitudes "
                    "realizadas desde su dispositivo."
                )
            },
            {
                "titulo": "3. Declaración Obligatoria del Objeto y Evidencia Fotográfica en Envíos",
                "contenido": (
                    "Para solicitar cualquier servicio en modalidad Envíos, el Cliente está obligado a: (a) escribir una "
                    "descripción fiel y clara del objeto o paquete a buscar o trasladar; y (b) adjuntar directamente dentro "
                    "de la aplicación (no mediante mensajería externa) una fotografía nítida del paquete u objeto (por ejemplo, "
                    "caja sellada, regalo o artículo visible). Esta información queda registrada en los servidores seguros de "
                    f"{EMPRESA_RAZON_SOCIAL} para trazabilidad, prevención de reclamos falsos y verificación del conductor. "
                    "Queda terminantemente prohibido enviar sustancias estupefacientes o psicotrópicas, armas, explosivos, "
                    "material inflamable, animales vivos o cualquier bien de procedencia ilícita. El Conductor está facultado "
                    "para rechazar y cancelar el envío si el paquete físico no coincide con la fotografía o descripción declarada, "
                    "y el Cliente asume plena responsabilidad civil y penal por el contenido real entregado."
                )
            },
            {
                "titulo": "4. Tarifas, Pagos Digitales BNC y Efectivo",
                "contenido": (
                    "Antes de confirmar cada solicitud, la aplicación muestra la tarifa estimada en dólares estadounidenses (USD) "
                    "y su equivalente en bolívares (VES) calculado a la tasa oficial del Banco Central de Venezuela (BCV). "
                    "Los pagos digitales mediante Pago Móvil BNC o métodos habilitados se concilian automáticamente con el "
                    "sistema bancario; en pagos en efectivo, el Cliente debe entregar el monto exacto al conductor al completar "
                    "el servicio. Las propinas son voluntarias y corresponden al 100% al conductor."
                )
            },
            {
                "titulo": "5. Cancelaciones, Apelaciones y Reembolsos",
                "contenido": (
                    "El Cliente puede cancelar sin cargo mientras no exista un conductor asignado con pago confirmado. Si un "
                    "servicio pagado presenta un inconveniente verificable (cancelación imputable al conductor o incumplimiento "
                    "del destino), el Cliente podrá elevar una apelación dentro de la app; el equipo administrativo revisará "
                    "el historial GPS, fotografías y chat para determinar la procedencia del reembolso vía Pago Móvil."
                )
            },
            {
                "titulo": "6. Privacidad, Conducta y Protección de Datos",
                "contenido": (
                    "El Cliente se compromete a mantener un trato respetuoso hacia los conductores. Las conversaciones del chat, "
                    "fotografías de referencia de envíos y registros de geolocalización se almacenan bajo medidas de seguridad "
                    "en la nube únicamente para la ejecución del servicio, soporte, resolución de disputas y cumplimiento legal."
                )
            },
            {
                "titulo": "7. Aceptación Electrónica y Jurisdicción",
                "contenido": (
                    f"Al desplazarse hasta el final del documento y seleccionar 'Aceptar y continuar', el Cliente manifiesta "
                    f"su consentimiento expreso a estos Términos y Condiciones (Versión {TERMINOS_VERSION_ACTUAL}), regidos "
                    f"por las leyes de la República Bolivariana de Venezuela y sometidos a la jurisdicción del Estado Miranda."
                )
            },
            {
                "titulo": "8. Identificación de la Empresa",
                "contenido": pie_corporativo
            }
        ]

    texto_completo = f"{titulo}\nVersión {TERMINOS_VERSION_ACTUAL}\n\n" + "\n\n".join(
        f"{s['titulo']}\n{s['contenido']}" for s in secciones
    )
    return {
        "rol": rol_norm,
        "version": TERMINOS_VERSION_ACTUAL,
        "titulo": titulo,
        "empresa": EMPRESA_RAZON_SOCIAL,
        "rif": EMPRESA_RIF,
        "domicilio": EMPRESA_DOMICILIO,
        "telefonos": [f"+58 {EMPRESA_TELEFONO_BNC}", f"+58 {EMPRESA_TELEFONO_SOPORTE}"],
        "correo": EMPRESA_CORREO_SOPORTE,
        "fecha_actualizacion": "25/12/2026",
        "secciones": secciones,
        "texto_completo": texto_completo,
        "url_html": f"/terminos/{rol_norm}",
    }


@app.route('/api/legal/terminos/<string:rol>', methods=['GET'])
def api_obtener_terminos_legales(rol):
    doc = _obtener_contenido_terminos(rol)
    return jsonify({"status": "success", "exito": True, **doc}), 200


@app.route('/terminos/<string:rol>', methods=['GET'])
def vista_html_terminos_legales(rol):
    doc = _obtener_contenido_terminos(rol)
    secciones_html = "".join(
        f"<section class='sec'><h2>{s['titulo']}</h2><p>{s['contenido'].replace(chr(10), '<br/>')}</p></section>"
        for s in doc["secciones"]
    )
    html_doc = f"""<!DOCTYPE html>
<html lang="es">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>{doc['titulo']} (v{doc['version']})</title>
  <link href="https://fonts.googleapis.com/css2?family=Montserrat:wght@400;600;700;800&display=swap" rel="stylesheet" />
  <style>
    body {{ font-family: 'Montserrat', sans-serif; background:#F5F6FA; color:#1E293B; margin:0; padding:24px 14px; }}
    .wrap {{ max-width:860px; margin:0 auto; background:#FFFFFF; border-radius:18px; overflow:hidden; box-shadow:0 8px 28px rgba(0,0,0,0.08); }}
    .top {{ background:linear-gradient(90deg, #00337C, #F07D00); color:#FFF; padding:26px 28px; }}
    .top h1 {{ margin:0 0 8px 0; font-size:20px; font-weight:800; }}
    .meta {{ font-size:12px; opacity:0.92; display:flex; gap:14px; flex-wrap:wrap; }}
    .body {{ padding:24px 28px; }}
    .sec {{ margin-bottom:20px; padding-bottom:14px; border-bottom:1px solid #E2E8F0; }}
    .sec:last-child {{ border-bottom:none; background:#F8FAFC; padding:16px; border-radius:12px; border:1px solid #CBD5E1; }}
    .sec h2 {{ font-size:15px; color:#00337C; margin:0 0 8px 0; font-weight:800; }}
    .sec p {{ font-size:13.5px; line-height:1.68; margin:0; text-align:justify; }}
    .actions {{ padding:0 28px 24px 28px; display:flex; gap:10px; justify-content:flex-end; }}
    .btn {{ background:#00337C; color:#FFF; border:none; padding:10px 16px; border-radius:10px; font-weight:700; cursor:pointer; font-size:12px; }}
    @media print {{ body {{ background:#FFF; padding:0; }} .wrap {{ box-shadow:none; }} .actions {{ display:none; }} }}
  </style>
</head>
<body>
  <div class="wrap">
    <div class="top">
      <h1>{doc['titulo']}</h1>
      <div class="meta">
        <span>Versión {doc['version']}</span>
        <span>• Actualización: {doc['fecha_actualizacion']}</span>
        <span>• {doc['empresa']} ({doc['rif']})</span>
      </div>
    </div>
    <div class="body">{secciones_html}</div>
    <div class="actions">
      <button class="btn" onclick="window.print()">🖨️ Imprimir / Guardar en PDF</button>
    </div>
  </div>
</body>
</html>"""
    return html_doc, 200, {'Content-Type': 'text/html; charset=utf-8'}


@app.route('/api/legal/aceptar', methods=['POST'])
def api_registrar_aceptacion_terminos():
    """Permite registrar la aceptación formal de T&C (cliente o conductor) para auditoría legal en Neon."""
    try:
        datos = request.get_json(silent=True) or {}
        user_id = datos.get('user_id')
        rol = str(datos.get('rol') or 'cliente').strip().lower()
        version = str(datos.get('version') or TERMINOS_VERSION_ACTUAL).strip()[:20]

        if not user_id:
            return jsonify({"status": "error", "exito": False, "mensaje": "user_id requerido"}), 400

        usuario = _get_by_id(Usuario, user_id)
        if not usuario:
            return jsonify({"status": "error", "exito": False, "mensaje": "Usuario no encontrado"}), 404

        ahora_utc = datetime.utcnow()
        ahora_ve = utc_a_venezuela_str(ahora_utc)

        if rol in ('conductor', 'repartidor', 'driver', 'drivers'):
            conductor = Conductor.query.filter_by(user_id=usuario.id).first()
            if conductor:
                conductor.acepto_terminos_conductor = True
                conductor.terminos_conductor_version = version
                conductor.terminos_conductor_aceptados_at = ahora_utc
            db.session.commit()
            return jsonify({
                "status": "success",
                "exito": True,
                "rol": "conductor",
                "version": version,
                "aceptado_en": ahora_ve,
                "mensaje": "Aceptación de Términos y Condiciones de Conductor registrada."
            }), 200
        else:
            usuario.acepto_terminos_cliente = True
            usuario.terminos_cliente_version = version
            usuario.terminos_cliente_aceptados_at = ahora_utc
            db.session.commit()
            return jsonify({
                "status": "success",
                "exito": True,
                "rol": "cliente",
                "version": version,
                "aceptado_en": ahora_ve,
                "mensaje": "Aceptación de Términos y Condiciones de Cliente registrada."
            }), 200
    except Exception as e:
        db.session.rollback()
        print("ERROR EN /api/legal/aceptar:\n", traceback.format_exc(), flush=True)
        return jsonify({"status": "error", "exito": False, "mensaje": str(e)}), 500


@app.route('/api/admin/envios', methods=['GET'])
def admin_listar_envios_auditoria():
    """Auditoría completa de Envíos en el panel admin: objeto declarado, foto S3 firmada y verificación del conductor."""
    try:
        estado = request.args.get('estado', '').strip().lower()
        solo_con_foto = request.args.get('solo_con_foto', '').strip().lower() == 'true'

        pedidos = Pedido.query.order_by(Pedido.fecha_creacion.desc()).limit(250).all()
        resultado = []

        for p in pedidos:
            envio_info = _extraer_datos_envio_pedido(p)
            if not envio_info["es_envio"]:
                continue
            if estado and str(p.estado or '').strip().lower() != estado:
                continue
            if solo_con_foto and not envio_info["foto_paquete_key"]:
                continue

            meta = p.datos_pago if isinstance(p.datos_pago, dict) else {}
            cli = _get_by_id(Usuario, p.id_usuario)
            cond = _get_by_id(Usuario, p.repartidor_id) if p.repartidor_id else None
            total_msgs = Mensaje.query.filter_by(pedido_id=p.id).count()

            resultado.append({
                "pedido_id": p.id,
                "fecha_ve": utc_a_venezuela_str(p.fecha_creacion) if p.fecha_creacion else "",
                "estado": p.estado,
                "tipo_servicio": str(meta.get("tipo_servicio") or "Envíos"),
                "tipo_vehiculo": _extraer_tipo_vehiculo_pedido(p),
                "origen": str(meta.get("origen") or "Ubicación del cliente"),
                "destino": str(meta.get("destino") or p.direccion_entrega or ""),
                "total_usd": round(float(p.total or 0.0), 2),
                "metodo_pago": str(meta.get("metodo") or "Pago Móvil BNC"),
                "cliente_id": p.id_usuario,
                "cliente_nombre": f"{cli.nombre} {cli.apellido or ''}".strip() if cli else f"Cliente #{p.id_usuario}",
                "cliente_telefono": (cli.telefono or "") if cli else "",
                "repartidor_id": p.repartidor_id,
                "repartidor_nombre": f"{cond.nombre} {cond.apellido or ''}".strip() if cond else "Sin asignar",
                "objeto_descripcion": envio_info["objeto_descripcion"],
                "foto_paquete_key": envio_info["foto_paquete_key"],
                "foto_paquete_url": envio_info["foto_paquete_url"],
                "paquete_verificado_conductor": envio_info["paquete_verificado_conductor"],
                "paquete_verificado_at": envio_info["paquete_verificado_at"],
                "razon_cancelacion": p.razon_cancelacion or "",
                "cantidad_mensajes": total_msgs,
            })

        return jsonify(resultado), 200
    except Exception as e:
        print("ERROR EN /api/admin/envios:\n", traceback.format_exc(), flush=True)
        return jsonify({"status": "error", "mensaje": str(e)}), 500


@app.route('/api/admin/legal/resumen', methods=['GET'])
def admin_resumen_auditoria_legal():
    """Auditoría legal de aceptación de Términos y Condiciones para Clientes y Conductores."""
    try:
        filtro = request.args.get('filtro', '').strip().lower()
        usuarios = Usuario.query.order_by(Usuario.id.desc()).limit(250).all()
        conductores_map = {c.user_id: c for c in Conductor.query.all()}

        registros = []
        total_clientes_ok = 0
        total_conductores_ok = 0

        for u in usuarios:
            c = conductores_map.get(u.id)
            cli_ok = bool(getattr(u, 'acepto_terminos_cliente', False))
            cond_ok = bool(getattr(c, 'acepto_terminos_conductor', False)) if c else False
            if cli_ok:
                total_clientes_ok += 1
            if cond_ok:
                total_conductores_ok += 1

            es_conductor = c is not None
            if filtro == 'conductores' and not es_conductor:
                continue
            if filtro == 'clientes' and es_conductor:
                continue
            if filtro == 'pendientes' and (cli_ok and (not es_conductor or cond_ok)):
                continue

            registros.append({
                "user_id": u.id,
                "nombre": f"{u.nombre} {u.apellido or ''}".strip(),
                "email": u.email,
                "telefono": u.telefono or "",
                "es_conductor": es_conductor,
                "estado_conductor": c.estado if c else "",
                "acepto_terminos_cliente": cli_ok,
                "terminos_cliente_version": getattr(u, 'terminos_cliente_version', None) or "",
                "terminos_cliente_aceptados_at": utc_a_venezuela_str(u.terminos_cliente_aceptados_at) if getattr(u, 'terminos_cliente_aceptados_at', None) else "",
                "acepto_terminos_conductor": cond_ok,
                "terminos_conductor_version": (getattr(c, 'terminos_conductor_version', None) or "") if c else "",
                "terminos_conductor_aceptados_at": utc_a_venezuela_str(c.terminos_conductor_aceptados_at) if (c and getattr(c, 'terminos_conductor_aceptados_at', None)) else "",
            })

        return jsonify({
            "status": "success",
            "empresa": EMPRESA_RAZON_SOCIAL,
            "rif": EMPRESA_RIF,
            "telefonos": [f"+58 {EMPRESA_TELEFONO_BNC}", f"+58 {EMPRESA_TELEFONO_SOPORTE}"],
            "version_vigente": TERMINOS_VERSION_ACTUAL,
            "strict_compliance_activo": JAYDI_STRICT_COMPLIANCE,
            "total_usuarios": len(usuarios),
            "total_clientes_aceptados": total_clientes_ok,
            "total_conductores": len(conductores_map),
            "total_conductores_aceptados": total_conductores_ok,
            "registros": registros,
        }), 200
    except Exception as e:
        print("ERROR EN /api/admin/legal/resumen:\n", traceback.format_exc(), flush=True)
        return jsonify({"status": "error", "mensaje": str(e)}), 500





# ==============================================================================
# NEGOCIACIÓN / ACORDAR PRECIO EN TIEMPO REAL (CONDUCTOR <-> CLIENTE)
# ==============================================================================

@app.route('/api/rides/ofertas/proponer', methods=['POST'])
def proponer_oferta_precio_conductor():
    """
    El conductor propone un nuevo precio (o mantener el tabulador) sobre una carrera 'pendiente'.
    NO bloquea la carrera para otros conductores; el cliente recibe la oferta en vivo y decide.
    """
    try:
        datos = request.get_json(silent=True) or {}
        pedido_id = datos.get('pedido_id')
        repartidor_id = datos.get('repartidor_id') or datos.get('conductor_id') or datos.get('user_id')
        monto_raw = datos.get('monto_ofertado_usd')
        tipo_propuesta = str(datos.get('tipo_propuesta') or 'nuevo_precio').strip().lower()

        if not pedido_id or not repartidor_id or monto_raw is None:
            return jsonify({"status": "error", "exito": False, "mensaje": "Faltan datos de la propuesta."}), 400

        repartidor = _get_by_id(Usuario, repartidor_id)
        if not repartidor or not repartidor.verificado:
            return jsonify({"status": "error", "exito": False, "mensaje": "Cuenta de conductor no verificada."}), 403
        if getattr(repartidor, 'cuenta_suspendida', False):
            return jsonify({"status": "error", "exito": False, "mensaje": "Tu cuenta está suspendida."}), 403
        if getattr(repartidor, 'en_linea', True) is False:
            return jsonify({"status": "error", "exito": False, "mensaje": "Debes estar En línea para enviar propuestas."}), 403
        if _obtener_carrera_activa_conductor(repartidor.id) is not None:
            return jsonify({"status": "error", "exito": False, "mensaje": "Ya tienes una carrera en curso."}), 409

        _expirar_pagos_bnc_vencidos()
        pedido = _get_by_id(Pedido, pedido_id)
        if not pedido or pedido.estado not in ('pendiente', 'listo_para_entrega') or pedido.repartidor_id is not None:
            return jsonify({"status": "error", "exito": False, "mensaje": "Esta carrera ya no está disponible para negociar."}), 404
        if _usuarios_bloqueados_mutuamente(pedido.id_usuario, repartidor.id):
            return jsonify({"status": "error", "exito": False, "mensaje": "Existe un bloqueo activo con este cliente."}), 403

        meta = pedido.datos_pago if isinstance(pedido.datos_pago, dict) else {}
        veh_pedido = _extraer_tipo_vehiculo_pedido(pedido)
        dist_km = _extraer_distancia_km_pedido(pedido) or 1.0
        tarifa_tab = round(
            float(meta.get('tarifa_tabulador_usd') or _calcular_tarifa_tabulador_usd(veh_pedido, dist_km)),
            2,
        )
        piso_usd, _ = _limites_negociacion_usd(tarifa_tab)

        try:
            monto_ofertado = round(float(str(monto_raw).replace(',', '.').strip()), 2)
        except (ValueError, TypeError):
            return jsonify({"status": "error", "exito": False, "mensaje": "Monto inválido."}), 400

        if not math.isfinite(monto_ofertado):
            return jsonify({"status": "error", "exito": False, "mensaje": "Monto inválido."}), 400

        if tipo_propuesta == 'mantener_tabulador':
            monto_ofertado = tarifa_tab

        if monto_ofertado < piso_usd:
            return jsonify({
                "status": "error",
                "exito": False,
                "mensaje": f"El monto mínimo permitido para esta ruta es ${piso_usd:.2f} USD."
            }), 400

        # Validar vehículo y tope deuda efectivo
        cond_perfil = Conductor.query.filter_by(user_id=repartidor.id).first()
        if cond_perfil:
            veh_estado = _estado_vehiculos_conductor(cond_perfil, repartidor)
            if veh_pedido == 'carro' and (not veh_estado['carro_aprobado'] or veh_estado['vehiculo_activo'] != 'carro'):
                return jsonify({"status": "error", "exito": False, "mensaje": "Debes tener Carro aprobado y activo para esta carrera."}), 403
            if veh_pedido != 'carro' and (not veh_estado['moto_aprobada'] or veh_estado['vehiculo_activo'] != 'moto'):
                return jsonify({"status": "error", "exito": False, "mensaje": "Debes tener Moto aprobada y activa para esta carrera."}), 403

        if es_metodo_efectivo(meta.get('metodo') or meta.get('metodo_pago')):
            if _calcular_saldo_contable_conductor(repartidor.id) <= -TOPE_DEUDA_EFECTIVO_USD:
                return jsonify({"status": "error", "exito": False, "mensaje": "Tienes saldo negativo pendiente; acepta viajes BNC primero."}), 403

        # Actualizar GPS del conductor y calcular distancia/ETA al cliente
        lat_c = datos.get('latitud_conductor') or datos.get('latitud')
        lng_c = datos.get('longitud_conductor') or datos.get('longitud')
        if _coord_valida(lat_c, lng_c):
            repartidor.latitud = float(lat_c)
            repartidor.longitud = float(lng_c)
            repartidor.ultima_conexion = datetime.utcnow()

        dist_vial_c = None
        eta_min_c = None
        lat_o, lng_o = _obtener_coords_origen_pedido(pedido)
        if lat_o is not None and _coord_valida(repartidor.latitud, repartidor.longitud):
            est = _estimar_recogida_conductor(repartidor.latitud, repartidor.longitud, lat_o, lng_o)
            if est:
                dist_vial_c = est["distancia_vial_km"]
                eta_min_c = est["eta_min"]

        oferta_existente = OfertaPrecio.query.filter_by(
            pedido_id=pedido.id,
            conductor_id=repartidor.id,
            estado='pendiente'
        ).first()

        if oferta_existente:
            oferta_existente.monto_ofertado_usd = monto_ofertado
            oferta_existente.monto_tabulador_usd = tarifa_tab
            oferta_existente.tipo_propuesta = tipo_propuesta
            oferta_existente.distancia_conductor_km = dist_vial_c
            oferta_existente.eta_conductor_min = eta_min_c
            oferta_existente.created_at = datetime.utcnow()
            oferta = oferta_existente
        else:
            oferta = OfertaPrecio(
                pedido_id=pedido.id,
                conductor_id=repartidor.id,
                monto_ofertado_usd=monto_ofertado,
                monto_tabulador_usd=tarifa_tab,
                tipo_propuesta=tipo_propuesta,
                distancia_conductor_km=dist_vial_c,
                eta_conductor_min=eta_min_c,
                estado='pendiente',
                created_at=datetime.utcnow(),
            )
            db.session.add(oferta)

        db.session.commit()

        oferta_json = _serializar_oferta_precio(oferta)
        socketio.emit('nueva_oferta_precio', oferta_json)
        socketio.emit('nueva_oferta_precio', oferta_json, room=f"pedido_{pedido.id}")

        cli = _get_by_id(Usuario, pedido.id_usuario)
        if cli:
            nombre_cond = _formatear_nombre_con_genero(repartidor.nombre, repartidor.sexo)
            dist_txt = f" (a {dist_vial_c:.1f} km • ~{eta_min_c} min)" if (dist_vial_c and eta_min_c) else ""
            _despachar_push_async(
                cli.id,
                titulo=f"🤝 Propuesta de precio: ${monto_ofertado:.2f}",
                cuerpo=f"{nombre_cond}{dist_txt} propone ${monto_ofertado:.2f} para tu viaje #{pedido.id}. Abre Jaydi para aceptar o mantener el tabulador (${tarifa_tab:.2f}).",
                tipo="nueva_oferta_precio",
                data_extra={
                    "pedido_id": pedido.id,
                    "oferta_id": oferta.id,
                    "monto_ofertado_usd": f"{monto_ofertado:.2f}",
                },
                rol_destino="cliente",
            )

        return jsonify({
            "status": "success",
            "exito": True,
            "oferta": oferta_json,
            "mensaje": f"Propuesta de ${monto_ofertado:.2f} enviada al cliente. Te avisaremos en cuanto responda."
        }), 201
    except Exception as e:
        db.session.rollback()
        print("ERROR EN /api/rides/ofertas/proponer:\n", traceback.format_exc(), flush=True)
        return jsonify({"status": "error", "exito": False, "mensaje": str(e)}), 500


@app.route('/api/rides/ofertas/responder', methods=['POST'])
def responder_oferta_precio_cliente():
    """
    El cliente responde a la propuesta del conductor:
      - 'aceptar_oferta': actualiza el total del pedido al monto acordado, recalcula Bs. a tasa BCV,
        asigna al conductor y pasa a 'esperando_pago' (BNC) o 'en camino' (Efectivo).
      - 'mantener_tabulador': rechaza el nuevo precio, mantiene la tarifa del tabulador y sigue buscando.
      - 'contraofertar': rechaza la oferta del conductor y fija un nuevo precio propuesto por el cliente
        (>= tarifa del tabulador), notificando al conductor y actualizando el Radar en vivo.
    """
    try:
        datos = request.get_json(silent=True) or {}
        oferta_id = datos.get('oferta_id')
        cliente_id = datos.get('cliente_id') or datos.get('usuario_id') or datos.get('user_id')
        decision = str(datos.get('decision') or '').strip().lower()

        if not oferta_id or not cliente_id or decision not in (
            'aceptar_oferta', 'aceptar', 'mantener_tabulador', 'rechazar', 'contraofertar'
        ):
            return jsonify({"status": "error", "exito": False, "mensaje": "Parámetros inválidos."}), 400

        _expirar_pagos_bnc_vencidos()
        oferta = _get_by_id(OfertaPrecio, oferta_id)
        if not oferta:
            return jsonify({"status": "error", "exito": False, "mensaje": "Oferta no encontrada."}), 404
        if oferta.estado != 'pendiente':
            return jsonify({"status": "error", "exito": False, "mensaje": f"Esta oferta ya fue procesada ({oferta.estado})."}), 409

        pedido = _get_by_id(Pedido, oferta.pedido_id)
        if not pedido or int(pedido.id_usuario) != int(cliente_id):
            return jsonify({"status": "error", "exito": False, "mensaje": "No autorizado para responder esta oferta."}), 403

        if pedido.estado not in ('pendiente', 'listo_para_entrega') or pedido.repartidor_id is not None:
            oferta.estado = 'expirada'
            oferta.resuelto_at = datetime.utcnow()
            db.session.commit()
            return jsonify({"status": "error", "exito": False, "mensaje": "Este viaje ya tiene conductor o fue cerrado."}), 409

        conductor = _get_by_id(Usuario, oferta.conductor_id)
        meta = dict(pedido.datos_pago) if isinstance(pedido.datos_pago, dict) else {}
        veh_pedido = _extraer_tipo_vehiculo_pedido(pedido)
        dist_km = _extraer_distancia_km_pedido(pedido) or 1.0
        tarifa_tab = round(
            float(
                meta.get('tarifa_tabulador_usd')
                or oferta.monto_tabulador_usd
                or _calcular_tarifa_tabulador_usd(veh_pedido, dist_km)
            ),
            2,
        )
        piso_usd, _ = _limites_negociacion_usd(tarifa_tab)

        # --- CONTRAOFERTA DEL CLIENTE AL CONDUCTOR ---
        if decision == 'contraofertar':
            nuevo_monto_raw = datos.get('nuevo_monto_usd')
            if nuevo_monto_raw is None:
                return jsonify({"status": "error", "exito": False, "mensaje": "Debes indicar nuevo_monto_usd para contraofertar."}), 400
            try:
                nuevo_monto = round(float(str(nuevo_monto_raw).replace(',', '.').strip()), 2)
            except (ValueError, TypeError):
                return jsonify({"status": "error", "exito": False, "mensaje": "Monto de contraoferta inválido."}), 400

            if not math.isfinite(nuevo_monto) or nuevo_monto < piso_usd:
                return jsonify({
                    "status": "error",
                    "exito": False,
                    "mensaje": f"El monto mínimo permitido para esta ruta es ${piso_usd:.2f} USD."
                }), 400

            oferta.estado = 'rechazada'
            oferta.resuelto_at = datetime.utcnow()

            tasa_actual, _ = obtener_tasa_bcv_actual()
            tasa_usar = tasa_actual if tasa_actual > 0 else float(pedido.tasa_bcv_cierre or meta.get('tasa_bcv') or 0.0)
            monto_ves = round(nuevo_monto * tasa_usar, 2) if tasa_usar > 0 else round(float(meta.get('monto_ves') or 0.0), 2)

            pedido.total = nuevo_monto
            meta['tarifa_tabulador_usd'] = tarifa_tab
            meta['es_oferta_cliente'] = bool(nuevo_monto > tarifa_tab + 0.01)
            meta['oferta_cliente_usd'] = nuevo_monto
            if tasa_usar > 0:
                meta['tasa_bcv'] = tasa_usar
                meta['monto_ves'] = monto_ves
                pedido.tasa_bcv_cierre = tasa_usar
            pedido.datos_pago = dict(meta)
            db.session.commit()

            socketio.emit('oferta_precio_rechazada', {
                'oferta_id': oferta.id,
                'pedido_id': pedido.id,
                'conductor_id': oferta.conductor_id,
                'tarifa_tabulador_usd': tarifa_tab,
                'nuevo_monto_usd': nuevo_monto,
                'es_contraoferta_cliente': True,
            })

            payload_precio = {
                'pedido_id': pedido.id,
                'id': pedido.id,
                'cliente_id': pedido.id_usuario,
                'conductor_id': oferta.conductor_id,
                'total_usd': nuevo_monto,
                'total': nuevo_monto,
                'monto_ves': monto_ves,
                'tasa_bcv': tasa_usar,
                'tarifa_tabulador_usd': tarifa_tab,
                'es_oferta_cliente': bool(meta['es_oferta_cliente']),
                'es_contraoferta': True,
            }
            socketio.emit('precio_actualizado_cliente', payload_precio)
            socketio.emit('precio_actualizado_cliente', payload_precio, room=f"pedido_{pedido.id}")

            if conductor:
                _despachar_push_async(
                    conductor.id,
                    titulo=f"🤝 Contraoferta del cliente: ${nuevo_monto:.2f}",
                    cuerpo=f"El cliente del viaje #{pedido.id} propuso ${nuevo_monto:.2f}. Abre el Radar para aceptar o enviar otra propuesta.",
                    tipo="precio_actualizado_cliente",
                    data_extra={
                        'pedido_id': pedido.id,
                        'monto_usd': f"{nuevo_monto:.2f}",
                    },
                )

            return jsonify({
                "status": "success",
                "exito": True,
                "decision": "contraofertar",
                "pedido_id": pedido.id,
                "total_usd": nuevo_monto,
                "monto_ves": monto_ves,
                "tasa_bcv": tasa_usar,
                "tarifa_tabulador_usd": tarifa_tab,
                "es_oferta_cliente": bool(meta['es_oferta_cliente']),
                "mensaje": f"Contraoferta de ${nuevo_monto:.2f} enviada. El Radar ya muestra tu nuevo precio."
            }), 200

        # --- MANTENER TARIFA DEL TABULADOR / RECHAZAR ---
        if decision in ('mantener_tabulador', 'rechazar'):
            oferta.estado = 'rechazada'
            oferta.resuelto_at = datetime.utcnow()

            tasa_actual, _ = obtener_tasa_bcv_actual()
            tasa_usar = tasa_actual if tasa_actual > 0 else float(pedido.tasa_bcv_cierre or meta.get('tasa_bcv') or 0.0)
            monto_ves = round(tarifa_tab * tasa_usar, 2) if tasa_usar > 0 else round(float(meta.get('monto_ves') or 0.0), 2)

            pedido.total = tarifa_tab
            meta['es_oferta_cliente'] = False
            meta['oferta_cliente_usd'] = None
            meta['tarifa_tabulador_usd'] = tarifa_tab
            if tasa_usar > 0:
                meta['tasa_bcv'] = tasa_usar
                meta['monto_ves'] = monto_ves
                pedido.tasa_bcv_cierre = tasa_usar
            pedido.datos_pago = dict(meta)
            db.session.commit()

            socketio.emit('oferta_precio_rechazada', {
                'oferta_id': oferta.id,
                'pedido_id': pedido.id,
                'conductor_id': oferta.conductor_id,
                'tarifa_tabulador_usd': tarifa_tab,
            })

            payload_precio = {
                'pedido_id': pedido.id,
                'id': pedido.id,
                'cliente_id': pedido.id_usuario,
                'total_usd': tarifa_tab,
                'total': tarifa_tab,
                'monto_ves': monto_ves,
                'tasa_bcv': tasa_usar,
                'tarifa_tabulador_usd': tarifa_tab,
                'es_oferta_cliente': False,
                'es_contraoferta': False,
            }
            socketio.emit('precio_actualizado_cliente', payload_precio)
            socketio.emit('precio_actualizado_cliente', payload_precio, room=f"pedido_{pedido.id}")

            if conductor:
                _despachar_push_async(
                    conductor.id,
                    titulo="ℹ️ El cliente mantuvo el tabulador",
                    cuerpo=f"El cliente del viaje #{pedido.id} prefirió mantener la tarifa de ${tarifa_tab:.2f}. Puedes aceptarla en el Radar si lo deseas.",
                    tipo="oferta_rechazada",
                    data_extra={'pedido_id': pedido.id},
                )

            return jsonify({
                "status": "success",
                "exito": True,
                "decision": "mantener_tabulador",
                "total_usd": tarifa_tab,
                "monto_ves": monto_ves,
                "tasa_bcv": tasa_usar,
                "mensaje": f"Mantuviste la tarifa del tabulador (${tarifa_tab:.2f}). Seguimos buscando conductor disponible."
            }), 200

        # --- ACEPTAR OFERTA DEL CONDUCTOR ---
        if not conductor or not conductor.verificado or getattr(conductor, 'cuenta_suspendida', False):
            oferta.estado = 'expirada'
            oferta.resuelto_at = datetime.utcnow()
            db.session.commit()
            return jsonify({"status": "error", "exito": False, "mensaje": "Este conductor ya no está disponible."}), 409

        if _obtener_carrera_activa_conductor(conductor.id) is not None:
            oferta.estado = 'expirada'
            oferta.resuelto_at = datetime.utcnow()
            db.session.commit()
            return jsonify({"status": "error", "exito": False, "mensaje": "El conductor acaba de tomar otra carrera. Elige otro o espera en el radar."}), 409

        precio_acordado = round(float(oferta.monto_ofertado_usd), 2)
        metodo_p = str(meta.get("metodo") or meta.get("metodo_pago") or "Pago Móvil BNC").strip()
        es_efec = es_metodo_efectivo(metodo_p)
        es_agendado = bool(meta.get("fecha_programada"))
        requiere_pago_bnc = (not es_agendado) and (not es_efec) and (meta.get("pago_estado") != "pagado")

        tasa_actual, _ = obtener_tasa_bcv_actual()
        tasa_congelada = tasa_actual if tasa_actual > 0 else float(pedido.tasa_bcv_cierre or meta.get("tasa_bcv") or 0.0)
        monto_ves_congelado = round(precio_acordado * tasa_congelada, 2) if tasa_congelada > 0 else round(float(meta.get("monto_ves") or 0.0), 2)

        pedido.total = precio_acordado
        pedido.repartidor_id = conductor.id
        if _coord_valida(conductor.latitud, conductor.longitud):
            pedido.latitud_actual = float(conductor.latitud)
            pedido.longitud_actual = float(conductor.longitud)

        meta["precio_acordado_usd"] = precio_acordado
        meta["negociacion_acordada"] = True
        meta["tarifa_tabulador_usd"] = round(float(oferta.monto_tabulador_usd or precio_acordado), 2)
        if oferta.distancia_conductor_km is not None:
            meta["distancia_conductor_km"] = round(float(oferta.distancia_conductor_km), 2)
        if oferta.eta_conductor_min is not None:
            meta["eta_conductor_min"] = int(oferta.eta_conductor_min)

        if requiere_pago_bnc:
            expira_dt = datetime.utcnow() + timedelta(minutes=MINUTOS_EXPIRACION_PAGO_BNC)
            meta["tasa_bcv"] = tasa_congelada
            meta["monto_ves"] = monto_ves_congelado
            meta["pago_estado"] = "esperando_pago"
            meta["pago_expira_ts"] = expira_dt.timestamp()
            meta["pago_expira_ve"] = utc_a_venezuela_str(expira_dt, "%I:%M %p")
            pedido.tasa_bcv_cierre = tasa_congelada
            nuevo_estado = 'esperando_pago'
        else:
            meta["tasa_bcv"] = tasa_congelada
            meta["monto_ves"] = monto_ves_congelado
            meta["pago_estado"] = "efectivo_al_finalizar" if es_efec else meta.get("pago_estado", "pagado")
            nuevo_estado = 'agendado' if es_agendado else 'en camino'

        pedido.estado = nuevo_estado
        pedido.datos_pago = dict(meta)

        ahora_res = datetime.utcnow()
        oferta.estado = 'aceptada'
        oferta.resuelto_at = ahora_res
        OfertaPrecio.query.filter(
            OfertaPrecio.pedido_id == pedido.id,
            OfertaPrecio.id != oferta.id,
            OfertaPrecio.estado == 'pendiente'
        ).update({'estado': 'expirada', 'resuelto_at': ahora_res}, synchronize_session=False)

        db.session.commit()

        socketio.emit('pedido_tomado', {
            'pedido_id': pedido.id,
            'repartidor_id': conductor.id,
            'cliente_id': pedido.id_usuario,
            'estado': nuevo_estado,
        })

        if requiere_pago_bnc:
            payload_of_esp = {
                'pedido_id': pedido.id,
                'cliente_id': pedido.id_usuario,
                'repartidor_id': conductor.id,
                'repartidor_nombre': conductor.nombre,
                'monto_usd': precio_acordado,
                'monto_ves': monto_ves_congelado,
                'tasa_bcv': tasa_congelada,
                'segundos_restantes': MINUTOS_EXPIRACION_PAGO_BNC * 60,
                'distancia_conductor_km': oferta.distancia_conductor_km,
                'eta_conductor_min': oferta.eta_conductor_min,
            }
            socketio.emit('viaje_esperando_pago', payload_of_esp)
            socketio.emit('viaje_esperando_pago', payload_of_esp, room=f"pedido_{pedido.id}")
        else:
            payload_of_acc = {
                'pedido_id': pedido.id,
                'cliente_id': pedido.id_usuario,
                'repartidor_id': conductor.id,
                'repartidor_nombre': conductor.nombre,
                'estado': nuevo_estado,
            }
            socketio.emit('viaje_aceptado', payload_of_acc)
            socketio.emit('viaje_aceptado', payload_of_acc, room=f"pedido_{pedido.id}")

        _despachar_push_async(
            conductor.id,
            titulo=f"✅ ¡Oferta de ${precio_acordado:.2f} aceptada!",
            cuerpo=(
                f"El cliente aceptó tu precio de ${precio_acordado:.2f} en el viaje #{pedido.id}. Esperando Pago Móvil BNC (Bs. {monto_ves_congelado:,.2f})."
                if requiere_pago_bnc
                else f"El cliente aceptó tu precio de ${precio_acordado:.2f} en el viaje #{pedido.id}. ¡Ya puedes salir a buscarlo!"
            ),
            tipo="oferta_aceptada",
            data_extra={'pedido_id': pedido.id, 'monto_usd': f"{precio_acordado:.2f}"},
        )

        return jsonify({
            "status": "success",
            "exito": True,
            "decision": "aceptar_oferta",
            "pedido_id": pedido.id,
            "estado_nuevo": nuevo_estado,
            "requiere_pago": requiere_pago_bnc,
            "total_usd": precio_acordado,
            "monto_ves": monto_ves_congelado,
            "tasa_bcv": tasa_congelada,
            "segundos_restantes": MINUTOS_EXPIRACION_PAGO_BNC * 60 if requiere_pago_bnc else 0,
            "mensaje": (
                f"Precio acordado en ${precio_acordado:.2f} (Bs. {monto_ves_congelado:,.2f}). Completa tu Pago Móvil BNC."
                if requiere_pago_bnc
                else f"Precio acordado en ${precio_acordado:.2f}. ¡{conductor.nombre} va en camino!"
            )
        }), 200
    except Exception as e:
        db.session.rollback()
        print("ERROR EN /api/rides/ofertas/responder:\n", traceback.format_exc(), flush=True)
        return jsonify({"status": "error", "exito": False, "mensaje": str(e)}), 500


@app.route('/api/rides/ofertas/ajustar_cliente', methods=['POST'])
def ajustar_precio_oferta_cliente():
    """
    Permite al cliente subir o ajustar libremente su oferta en USD (>= tarifa oficial del tabulador)
    mientras el pedido sigue en estado 'pendiente' sin conductor asignado.
    Recalcula Bs. a tasa BCV y refresca en vivo el Radar de los conductores vía Socket.IO.
    """
    try:
        datos = request.get_json(silent=True) or {}
        pedido_id = datos.get('pedido_id')
        cliente_id = datos.get('cliente_id') or datos.get('usuario_id') or datos.get('user_id')
        nuevo_monto_raw = datos.get('nuevo_monto_usd')

        if not pedido_id or not cliente_id or nuevo_monto_raw is None:
            return jsonify({"status": "error", "exito": False, "mensaje": "Faltan pedido_id, cliente_id o nuevo_monto_usd."}), 400

        cliente = _get_by_id(Usuario, cliente_id)
        if not cliente:
            return jsonify({"status": "error", "exito": False, "mensaje": "Usuario no encontrado."}), 404
        if getattr(cliente, 'cuenta_suspendida', False):
            return jsonify({"status": "error", "exito": False, "mensaje": "Tu cuenta está suspendida."}), 403

        _expirar_pagos_bnc_vencidos()
        pedido = _get_by_id(Pedido, pedido_id)
        if not pedido:
            return jsonify({"status": "error", "exito": False, "mensaje": "Viaje no encontrado."}), 404
        if int(pedido.id_usuario) != int(cliente.id):
            return jsonify({"status": "error", "exito": False, "mensaje": "No autorizado para modificar este viaje."}), 403
        if pedido.estado not in ('pendiente', 'listo_para_entrega') or pedido.repartidor_id is not None:
            return jsonify({
                "status": "error",
                "exito": False,
                "mensaje": "No puedes cambiar el precio porque este viaje ya tiene conductor o fue cerrado."
            }), 409

        try:
            nuevo_monto = round(float(str(nuevo_monto_raw).replace(',', '.').strip()), 2)
        except (ValueError, TypeError):
            return jsonify({"status": "error", "exito": False, "mensaje": "Monto inválido."}), 400

        meta = dict(pedido.datos_pago) if isinstance(pedido.datos_pago, dict) else {}
        veh_pedido = _extraer_tipo_vehiculo_pedido(pedido)
        dist_km = _extraer_distancia_km_pedido(pedido) or 1.0
        tarifa_tab = round(
            float(meta.get('tarifa_tabulador_usd') or _calcular_tarifa_tabulador_usd(veh_pedido, dist_km)),
            2,
        )
        piso_usd, _ = _limites_negociacion_usd(tarifa_tab)

        if not math.isfinite(nuevo_monto) or nuevo_monto < piso_usd:
            return jsonify({
                "status": "error",
                "exito": False,
                "mensaje": f"El monto mínimo permitido para esta ruta es ${piso_usd:.2f} USD."
            }), 400

        tasa_actual, _ = obtener_tasa_bcv_actual()
        tasa_usar = tasa_actual if tasa_actual > 0 else float(pedido.tasa_bcv_cierre or meta.get('tasa_bcv') or 0.0)
        monto_ves = round(nuevo_monto * tasa_usar, 2) if tasa_usar > 0 else round(float(meta.get('monto_ves') or 0.0), 2)

        pedido.total = nuevo_monto
        meta['tarifa_tabulador_usd'] = tarifa_tab
        meta['es_oferta_cliente'] = bool(nuevo_monto > tarifa_tab + 0.01)
        meta['oferta_cliente_usd'] = nuevo_monto
        if tasa_usar > 0:
            meta['tasa_bcv'] = tasa_usar
            meta['monto_ves'] = monto_ves
            pedido.tasa_bcv_cierre = tasa_usar
        pedido.datos_pago = dict(meta)
        db.session.commit()

        payload_precio = {
            'pedido_id': pedido.id,
            'id': pedido.id,
            'cliente_id': pedido.id_usuario,
            'total_usd': nuevo_monto,
            'total': nuevo_monto,
            'monto_ves': monto_ves,
            'tasa_bcv': tasa_usar,
            'tarifa_tabulador_usd': tarifa_tab,
            'es_oferta_cliente': bool(meta['es_oferta_cliente']),
            'es_contraoferta': False,
        }
        socketio.emit('precio_actualizado_cliente', payload_precio)
        socketio.emit('precio_actualizado_cliente', payload_precio, room=f"pedido_{pedido.id}")

        ofertas_activas = OfertaPrecio.query.filter_by(pedido_id=pedido.id, estado='pendiente').all()
        for of_act in ofertas_activas:
            _despachar_push_async(
                of_act.conductor_id,
                titulo=f"💵 Nuevo precio del cliente: ${nuevo_monto:.2f}",
                cuerpo=f"El cliente actualizó su oferta a ${nuevo_monto:.2f} en el viaje #{pedido.id}. Revisa el Radar.",
                tipo="precio_actualizado_cliente",
                data_extra={'pedido_id': pedido.id, 'monto_usd': f"{nuevo_monto:.2f}"},
            )

        return jsonify({
            "status": "success",
            "exito": True,
            "pedido_id": pedido.id,
            "total_usd": nuevo_monto,
            "monto_ves": monto_ves,
            "tasa_bcv": tasa_usar,
            "tarifa_tabulador_usd": tarifa_tab,
            "es_oferta_cliente": bool(meta['es_oferta_cliente']),
            "mensaje": f"Tu oferta fue actualizada a ${nuevo_monto:.2f} (Bs. {monto_ves:,.2f})."
        }), 200
    except Exception as e:
        db.session.rollback()
        print("ERROR EN /api/rides/ofertas/ajustar_cliente:\n", traceback.format_exc(), flush=True)
        return jsonify({"status": "error", "exito": False, "mensaje": str(e)}), 500


@app.route('/api/admin/pedidos/limpiar_viejos', methods=['POST'])
def admin_limpiar_pedidos_viejos():
    """
    Limpia carreras viejas o de prueba respetando integridad referencial en Neon y AWS S3.
    Preserva al 100% usuarios, conductores aprobados, documentos KYC, comercios y productos.
    Modos:
      - 'todos' (por defecto): borra todas las carreras viejas/de prueba existentes para dejar el radar y actividad en cero.
      - 'solo_obsoletos': borra únicamente pedidos cancelados, entregados o vencidos (>45 min).
    """
    try:
        datos = request.get_json(silent=True) or {}
        modo = str(datos.get('modo') or 'todos').strip().lower()

        _expirar_pagos_bnc_vencidos(forzar=True)

        if modo == 'solo_obsoletos':
            limite_pend = datetime.utcnow() - timedelta(minutes=MINUTOS_EXPIRACION_PENDIENTE)
            pedidos_obj = Pedido.query.filter(
                or_(
                    Pedido.estado.in_(['cancelado', 'entregado']),
                    db.and_(
                        Pedido.estado.in_(['pendiente', 'listo_para_entrega']),
                        Pedido.fecha_creacion < limite_pend,
                    ),
                )
            ).all()
        else:
            pedidos_obj = Pedido.query.all()

        ids_borrar = [p.id for p in pedidos_obj]
        if not ids_borrar:
            return jsonify({
                "status": "success",
                "exito": True,
                "pedidos_eliminados": 0,
                "mensaje": "No había carreras viejas para eliminar. La base de datos ya está limpia."
            }), 200

        # Eliminar fotos de paquetes en S3 y mensajes con foto en S3 asociados
        s3_keys_borrar = []
        for p in pedidos_obj:
            fk = getattr(p, 'foto_paquete_key', None)
            if fk:
                s3_keys_borrar.append(fk)

        mensajes_fotos = Mensaje.query.filter(
            Mensaje.pedido_id.in_(ids_borrar),
            Mensaje.imagen_key.isnot(None)
        ).all()
        for mf in mensajes_fotos:
            if mf.imagen_key:
                s3_keys_borrar.append(mf.imagen_key)

        # Limpiar dependencias respetando todas las Foreign Keys en Neon
        TransaccionBNC.query.filter(
            TransaccionBNC.pedido_id.in_(ids_borrar)
        ).update({'pedido_id': None}, synchronize_session=False)

        BloqueoUsuario.query.filter(
            BloqueoUsuario.pedido_id.in_(ids_borrar)
        ).update({'pedido_id': None}, synchronize_session=False)

        WalletTransaccion.query.filter(
            WalletTransaccion.pedido_id.in_(ids_borrar)
        ).delete(synchronize_session=False)

        Apelacion.query.filter(
            Apelacion.pedido_id.in_(ids_borrar)
        ).delete(synchronize_session=False)

        OfertaPrecio.query.filter(
            OfertaPrecio.pedido_id.in_(ids_borrar)
        ).delete(synchronize_session=False)

        Mensaje.query.filter(
            Mensaje.pedido_id.in_(ids_borrar)
        ).delete(synchronize_session=False)

        Pedido.query.filter(
            Pedido.id.in_(ids_borrar)
        ).delete(synchronize_session=False)

        # Recalcular saldos y viajes completados de los conductores según lo que quede vigente
        conductores_u = Usuario.query.filter(Usuario.verificado.is_(True)).all()
        for u in conductores_u:
            _recalcular_saldo_conductor(u.id)
            if modo != 'solo_obsoletos':
                u.viajes_completados = 0

        db.session.commit()

        for key in s3_keys_borrar:
            delete_document_from_s3(key)

        print(f"🧹 [ADMIN] Limpieza de BD ejecutada (modo={modo}): {len(ids_borrar)} pedidos eliminados.", flush=True)
        return jsonify({
            "status": "success",
            "exito": True,
            "modo": modo,
            "pedidos_eliminados": len(ids_borrar),
            "mensaje": f"¡Listo! Se eliminaron {len(ids_borrar)} carrera(s) vieja(s)/de prueba. Todas tus cuentas de usuarios, conductores aprobados y documentos KYC quedaron intactos."
        }), 200
    except Exception as e:
        db.session.rollback()
        print("ERROR EN /api/admin/pedidos/limpiar_viejos:\n", traceback.format_exc(), flush=True)
        return jsonify({"status": "error", "exito": False, "mensaje": str(e)}), 500



# ==============================================================================
# --- PANEL ADMIN EN VIVO: RESUMEN EJECUTIVO KPI + MONITOR DE CARRERAS TOTAL ---
# ==============================================================================

@app.route('/api/admin/dashboard/resumen', methods=['GET'])
def admin_dashboard_resumen_vivo():
    """KPIs globales en tiempo real de toda la operación de THE JAYDI'S C.A."""
    try:
        _expirar_pagos_bnc_vencidos()
        tasa_bcv, fuente_bcv = obtener_tasa_bcv_actual()
        ahora_ve = ahora_venezuela()
        inicio_hoy_ve = ahora_ve.replace(hour=0, minute=0, second=0, microsecond=0)
        inicio_hoy_utc = inicio_hoy_ve + timedelta(hours=4)

        todos_pedidos = Pedido.query.all()

        buscando = 0
        esperando_pago = 0
        en_camino = 0
        agendados = 0
        verif_tienda = 0
        carreras_hoy_entregadas = 0
        carreras_hoy_canceladas = 0
        volumen_hoy_usd = 0.0
        comision_hoy_usd = 0.0
        volumen_total_usd = 0.0
        comision_total_usd = 0.0
        propinas_total_usd = 0.0
        neto_cond_total_usd = 0.0
        conductores_ocupados_ids = set()

        for p in todos_pedidos:
            est = (p.estado or '').strip().lower()
            if est in ('pendiente', 'listo_para_entrega'):
                buscando += 1
            elif est == 'esperando_pago':
                esperando_pago += 1
                if p.repartidor_id:
                    conductores_ocupados_ids.add(p.repartidor_id)
            elif est in ('aceptado', 'en camino'):
                en_camino += 1
                if p.repartidor_id:
                    conductores_ocupados_ids.add(p.repartidor_id)
            elif est == 'agendado':
                agendados += 1
            elif est == 'verificando_pago':
                verif_tienda += 1
            elif est == 'entregado':
                bruto = float(p.total or 0.0)
                com = float(p.comision_usd or (bruto * COMISION_PLATAFORMA_PCT / 100.0))
                neto = float(p.neto_conductor_usd or (bruto - com))
                prop = float(p.propina_usd or 0.0)
                volumen_total_usd += bruto
                comision_total_usd += com
                neto_cond_total_usd += neto
                propinas_total_usd += prop
                dt_ref = p.fecha_culminacion or p.fecha_creacion
                if dt_ref and dt_ref >= inicio_hoy_utc:
                    carreras_hoy_entregadas += 1
                    volumen_hoy_usd += bruto
                    comision_hoy_usd += com
            elif est == 'cancelado':
                if p.fecha_creacion and p.fecha_creacion >= inicio_hoy_utc:
                    carreras_hoy_canceladas += 1

        activas_total = buscando + esperando_pago + en_camino + agendados + verif_tienda

        total_usuarios = Usuario.query.count()
        usuarios_suspendidos = Usuario.query.filter(Usuario.cuenta_suspendida.is_(True)).count()
        conductores_aprobados = Conductor.query.filter_by(estado='approved').count()
        conductores_kyc_pendientes = Conductor.query.filter(
            or_(
                Conductor.estado == 'pending',
                Conductor.moto_pendiente.is_(True),
                Conductor.carro_pendiente.is_(True),
            )
        ).count()
        conductores_en_linea = Usuario.query.filter(
            Usuario.verificado.is_(True),
            or_(Usuario.en_linea.is_(True), Usuario.en_linea.is_(None)),
            or_(Usuario.cuenta_suspendida.is_(False), Usuario.cuenta_suspendida.is_(None)),
        ).count()

        retiros_pend = SolicitudRetiro.query.filter_by(estado='pendiente').all()
        retiros_pend_usd = round(sum(float(r.monto_usd or 0.0) for r in retiros_pend), 2)

        apel_pend = Apelacion.query.filter_by(estado='pendiente').count()
        apel_por_pagar = Apelacion.query.filter_by(estado='aprobada_por_pagar').all()
        reembolsos_por_pagar_usd = round(sum(float(a.monto_reembolso_usd or 0.0) for a in apel_por_pagar), 2)

        bnc_sin_conciliar = TransaccionBNC.query.filter(
            TransaccionBNC.ambiente == 'PROD',
            TransaccionBNC.pedido_id.is_(None)
        ).count()

        bloqueos_activos = BloqueoUsuario.query.filter(BloqueoUsuario.activo.is_(True)).count()
        ofertas_pendientes = OfertaPrecio.query.filter_by(estado='pendiente').count()
        mapa_corr_pend = LugarVerificado.query.filter(LugarVerificado.aprobado.is_(False)).count()

        clientes_kyc_ok = Usuario.query.filter(Usuario.kyc_cliente_completo.is_(True)).count()
        nocturno_info = _estado_horario_nocturno()
        return jsonify({
            "status": "success",
            "hora_ve": ahora_ve.strftime("%d/%m/%Y %I:%M:%S %p"),
            "es_horario_nocturno": nocturno_info["es_horario_nocturno"],
            "horario_nocturno_texto": nocturno_info["rango_texto"],
            "clientes_kyc_completos": clientes_kyc_ok,
            "tasa_bcv": round(float(tasa_bcv or 0.0), 4),
            "fuente_bcv": fuente_bcv,
            "fcm_activo": bool(FCM_ACTIVO),
            "strict_compliance": bool(JAYDI_STRICT_COMPLIANCE),
            "operaciones": {
                "activas_total": activas_total,
                "buscando_conductor": buscando,
                "esperando_pago_bnc": esperando_pago,
                "en_camino": en_camino,
                "agendados": agendados,
                "verificando_pago_tienda": verif_tienda,
                "ofertas_precio_pendientes": ofertas_pendientes,
                "carreras_hoy_entregadas": carreras_hoy_entregadas,
                "carreras_hoy_canceladas": carreras_hoy_canceladas,
            },
            "flota": {
                "total_usuarios": total_usuarios,
                "usuarios_suspendidos": usuarios_suspendidos,
                "conductores_aprobados": conductores_aprobados,
                "conductores_en_linea": conductores_en_linea,
                "conductores_ocupados": len(conductores_ocupados_ids),
                "conductores_kyc_pendientes": conductores_kyc_pendientes,
            },
            "finanzas": {
                "comision_pct": COMISION_PLATAFORMA_PCT,
                "volumen_hoy_usd": round(volumen_hoy_usd, 2),
                "comision_hoy_usd": round(comision_hoy_usd, 2),
                "volumen_total_usd": round(volumen_total_usd, 2),
                "comision_total_usd": round(comision_total_usd, 2),
                "neto_conductores_total_usd": round(neto_cond_total_usd, 2),
                "propinas_total_usd": round(propinas_total_usd, 2),
            },
            "alertas": {
                "kyc_pendientes": conductores_kyc_pendientes,
                "apelaciones_pendientes": apel_pend,
                "apelaciones_por_pagar": len(apel_por_pagar),
                "reembolsos_por_pagar_usd": reembolsos_por_pagar_usd,
                "retiros_pendientes": len(retiros_pend),
                "retiros_pendientes_usd": retiros_pend_usd,
                "bnc_sin_conciliar": bnc_sin_conciliar,
                "pagos_tienda_pendientes": verif_tienda,
                "bloqueos_activos": bloqueos_activos,
                "mapa_correcciones_pendientes": mapa_corr_pend,
            },
        }), 200
    except Exception as e:
        print("ERROR EN /api/admin/dashboard/resumen:\n", traceback.format_exc(), flush=True)
        return jsonify({"status": "error", "mensaje": str(e)}), 500


@app.route('/api/admin/carreras', methods=['GET'])
def admin_listar_todas_las_carreras():
    """Monitor Maestro e Historial Permanente de TODAS las carreras con auditoría total:
    filtros por estado, vehículo, horario nocturno, fecha (desde/hasta VE), día de la semana,
    rango de hora (VE, soporta cruces nocturnos), búsqueda global (incluyendo texto de mensajes de chat),
    totales del filtro y exportación directa a CSV/Excel."""
    try:
        _expirar_pagos_bnc_vencidos()
        filtro = str(request.args.get('filtro') or 'todas').strip().lower()
        q_txt = str(request.args.get('q') or '').strip().lower()
        fecha_desde_str = str(request.args.get('fecha_desde') or '').strip()
        fecha_hasta_str = str(request.args.get('fecha_hasta') or '').strip()
        hora_desde_str = str(request.args.get('hora_desde') or '').strip()
        hora_hasta_str = str(request.args.get('hora_hasta') or '').strip()
        dia_semana_raw = str(request.args.get('dia_semana') or '').strip()
        solo_con_chat = str(request.args.get('solo_con_chat') or '').strip().lower() in ('1', 'true', 'yes', 'si')
        export_fmt = str(request.args.get('export') or '').strip().lower()
        paginated = str(request.args.get('paginated', '')).strip().lower() in ('1', 'true', 'yes')
        page = max(1, int(request.args.get('page', 1) or 1))
        per_page = min(100, max(5, int(request.args.get('per_page', 18) or 18)))

        fecha_desde = None
        fecha_hasta = None
        try:
            if fecha_desde_str:
                fecha_desde = datetime.strptime(fecha_desde_str, '%Y-%m-%d').date()
        except Exception:
            fecha_desde = None
        try:
            if fecha_hasta_str:
                fecha_hasta = datetime.strptime(fecha_hasta_str, '%Y-%m-%d').date()
        except Exception:
            fecha_hasta = None

        def _parse_hhmm_min(hhmm):
            if not hhmm or ':' not in hhmm:
                return None
            try:
                parts = hhmm.split(':')
                h = int(parts[0])
                m = int(parts[1])
                if 0 <= h <= 23 and 0 <= m <= 59:
                    return h * 60 + m
            except Exception:
                return None
            return None

        hora_desde_min = _parse_hhmm_min(hora_desde_str)
        hora_hasta_min = _parse_hhmm_min(hora_hasta_str)
        dia_semana_int = None
        if dia_semana_raw.isdigit():
            d_tmp = int(dia_semana_raw)
            if 0 <= d_tmp <= 6:
                dia_semana_int = d_tmp

        query = Pedido.query
        if filtro == 'activas':
            query = query.filter(
                Pedido.estado.in_(['pendiente', 'listo_para_entrega', 'esperando_pago', 'aceptado', 'en camino', 'agendado', 'verificando_pago'])
            )
        elif filtro == 'pendiente':
            query = query.filter(Pedido.estado.in_(['pendiente', 'listo_para_entrega']))
        elif filtro == 'esperando_pago':
            query = query.filter(Pedido.estado == 'esperando_pago')
        elif filtro == 'en_camino':
            query = query.filter(Pedido.estado.in_(['aceptado', 'en camino']))
        elif filtro == 'agendado':
            query = query.filter(Pedido.estado == 'agendado')
        elif filtro == 'entregado':
            query = query.filter(Pedido.estado == 'entregado')
        elif filtro == 'cancelado':
            query = query.filter(Pedido.estado == 'cancelado')

        if fecha_desde:
            dt_ini_utc = datetime(fecha_desde.year, fecha_desde.month, fecha_desde.day) + timedelta(hours=4)
            query = query.filter(Pedido.fecha_creacion >= dt_ini_utc)
        if fecha_hasta:
            dt_fin_utc = datetime(fecha_hasta.year, fecha_hasta.month, fecha_hasta.day, 23, 59, 59) + timedelta(hours=4)
            query = query.filter(Pedido.fecha_creacion <= dt_fin_utc)

        pedidos = query.order_by(Pedido.fecha_creacion.desc()).all()
        ahora_utc = datetime.utcnow()

        pedido_ids_all = [p.id for p in pedidos]
        msg_count_map = {}
        msg_last_map = {}
        msg_match_ids = set()
        apel_count_map = {}

        if pedido_ids_all:
            for pid, cnt in db.session.query(Mensaje.pedido_id, func.count(Mensaje.id)).filter(
                Mensaje.pedido_id.in_(pedido_ids_all)
            ).group_by(Mensaje.pedido_id).all():
                msg_count_map[pid] = int(cnt or 0)

            if q_txt:
                for (pid_m,) in db.session.query(Mensaje.pedido_id).filter(
                    Mensaje.pedido_id.in_(pedido_ids_all),
                    func.lower(Mensaje.texto).contains(q_txt)
                ).distinct().all():
                    msg_match_ids.add(pid_m)

            for pid_a, cnt_a in db.session.query(Apelacion.pedido_id, func.count(Apelacion.id)).filter(
                Apelacion.pedido_id.in_(pedido_ids_all)
            ).group_by(Apelacion.pedido_id).all():
                apel_count_map[pid_a] = int(cnt_a or 0)

        user_ids_needed = set()
        for p in pedidos:
            if p.id_usuario:
                user_ids_needed.add(p.id_usuario)
            if p.repartidor_id:
                user_ids_needed.add(p.repartidor_id)
        users_map = {
            u.id: u for u in Usuario.query.filter(Usuario.id.in_(list(user_ids_needed))).all()
        } if user_ids_needed else {}
        conds_map = {
            c.user_id: c for c in Conductor.query.filter(Conductor.user_id.in_(list(user_ids_needed))).all()
        } if user_ids_needed else {}

        DIAS_ES = ['Lunes', 'Martes', 'Miércoles', 'Jueves', 'Viernes', 'Sábado', 'Domingo']

        pre_filtrados = []
        resumen_filtro = {
            "total_carreras": 0,
            "total_bruto_usd": 0.0,
            "total_comision_usd": 0.0,
            "total_neto_chofer_usd": 0.0,
            "total_propinas_usd": 0.0,
            "total_mensajes": 0,
            "entregadas": 0,
            "canceladas": 0,
            "activas": 0,
        }

        for p in pedidos:
            meta = p.datos_pago if isinstance(p.datos_pago, dict) else {}
            veh_tipo = _extraer_tipo_vehiculo_pedido(p)
            dt_ve = (p.fecha_creacion - timedelta(hours=4)) if p.fecha_creacion else ahora_venezuela()
            es_noc = bool(meta.get('es_nocturno')) or (dt_ve.hour >= HORARIO_NOCTURNO_INICIO_HORA or dt_ve.hour < HORARIO_NOCTURNO_FIN_HORA)
            cant_msgs = msg_count_map.get(p.id, 0)
            cant_apels = apel_count_map.get(p.id, 0)
            es_env = _es_servicio_envio(str(meta.get('tipo_servicio') or ''), p.direccion_entrega) or bool(getattr(p, 'objeto_descripcion', None) or meta.get('objeto_descripcion'))

            if fecha_desde and dt_ve.date() < fecha_desde:
                continue
            if fecha_hasta and dt_ve.date() > fecha_hasta:
                continue
            if dia_semana_int is not None and dt_ve.weekday() != dia_semana_int:
                continue
            if hora_desde_min is not None or hora_hasta_min is not None:
                cur_min = dt_ve.hour * 60 + dt_ve.minute
                h_ini = hora_desde_min if hora_desde_min is not None else 0
                h_fin = hora_hasta_min if hora_hasta_min is not None else 1439
                if h_ini <= h_fin:
                    if not (h_ini <= cur_min <= h_fin):
                        continue
                else:
                    if not (cur_min >= h_ini or cur_min <= h_fin):
                        continue

            if filtro == 'nocturno' and not es_noc:
                continue
            if filtro == 'carro' and veh_tipo != 'carro':
                continue
            if filtro == 'moto' and veh_tipo != 'moto':
                continue
            if (filtro == 'con_chat' or solo_con_chat) and cant_msgs <= 0:
                continue
            if filtro == 'con_apelacion' and cant_apels <= 0:
                continue
            if filtro == 'envios' and not es_env:
                continue

            cli = users_map.get(p.id_usuario)
            rep = users_map.get(p.repartidor_id) if p.repartidor_id else None
            cond_perfil = conds_map.get(p.repartidor_id) if p.repartidor_id else None
            origen = str(meta.get('origen') or 'Ubicación del cliente')
            destino = str(meta.get('destino') or p.direccion_entrega or '')
            cli_nombre = f"{cli.nombre} {cli.apellido or ''}".strip() if cli else f"Cliente #{p.id_usuario}"
            rep_nombre = f"{rep.nombre} {rep.apellido or ''}".strip() if rep else ""
            ref_bnc = str(meta.get('referencia') or meta.get('referencia_bnc') or '')
            placa_tmp = ""
            if cond_perfil:
                veh_st_tmp = _estado_vehiculos_conductor(cond_perfil, rep)
                placa_tmp = veh_st_tmp["placa_carro"] if veh_tipo == 'carro' else veh_st_tmp["placa_moto"]
            if not placa_tmp and rep:
                placa_tmp = (rep.placa or "").strip()

            coincidio_chat = p.id in msg_match_ids
            if q_txt and not coincidio_chat:
                blob = " ".join([
                    str(p.id), cli_nombre, (cli.email or "") if cli else "",
                    (cli.telefono or "") if cli else "", (getattr(cli, 'cedula_cliente', None) or "") if cli else "",
                    (getattr(cli, 'direccion_casa_cliente', None) or "") if cli else "",
                    rep_nombre, (rep.email or "") if rep else "", (rep.telefono or "") if rep else "",
                    (cond_perfil.cedula_texto or "") if cond_perfil else "",
                    placa_tmp, origen, destino, ref_bnc, p.estado or "", veh_tipo,
                    str(getattr(p, 'objeto_descripcion', None) or meta.get('objeto_descripcion') or ''),
                    str(p.razon_cancelacion or ''),
                    str(p.resena_conductor or ''), str(p.resena_cliente or ''),
                    dt_ve.strftime('%d/%m/%Y %H:%M'), DIAS_ES[dt_ve.weekday()],
                ]).lower()
                if q_txt not in blob:
                    continue

            bruto_u = round(float(p.total or 0.0), 2)
            com_u = round(float(p.comision_usd or (bruto_u * COMISION_PLATAFORMA_PCT / 100.0)), 2)
            neto_u = round(float(p.neto_conductor_usd or (bruto_u - com_u)), 2)
            prop_u = round(float(p.propina_usd or 0.0), 2)

            resumen_filtro["total_carreras"] += 1
            resumen_filtro["total_mensajes"] += cant_msgs
            if p.estado == 'entregado':
                resumen_filtro["entregadas"] += 1
                resumen_filtro["total_bruto_usd"] = round(resumen_filtro["total_bruto_usd"] + bruto_u, 2)
                resumen_filtro["total_comision_usd"] = round(resumen_filtro["total_comision_usd"] + com_u, 2)
                resumen_filtro["total_neto_chofer_usd"] = round(resumen_filtro["total_neto_chofer_usd"] + neto_u, 2)
                resumen_filtro["total_propinas_usd"] = round(resumen_filtro["total_propinas_usd"] + prop_u, 2)
            elif p.estado == 'cancelado':
                resumen_filtro["canceladas"] += 1
            else:
                resumen_filtro["activas"] += 1

            pre_filtrados.append((p, cli, rep, cond_perfil, meta, veh_tipo, es_noc, dt_ve, cant_msgs, cant_apels, coincidio_chat))

        if export_fmt == 'csv':
            buf = io.StringIO()
            buf.write('\ufeff')
            writer = csv.writer(buf)
            writer.writerow([
                'Orden ID', 'Fecha VE', 'Día', 'Hora VE', 'Culminación VE', 'Estado',
                'Servicio', 'Vehículo', 'Nocturno', 'Pasajeros', 'Equipaje', 'Recargo Equipaje USD',
                'Cliente ID', 'Cliente Nombre', 'Cliente CI', 'Cliente Teléfono', 'Cliente Correo',
                'Conductor ID', 'Conductor Nombre', 'Conductor Teléfono', 'Placa',
                'Origen', 'Destino', 'Distancia km', 'Método Pago', 'Estado Pago', 'Ref BNC',
                'Total USD', 'Comisión Jaydi USD', 'Neto Chofer USD', 'Propina USD', 'Monto VES', 'Tasa BCV',
                'Mensajes Chat', 'Apelaciones', 'Calif Chofer', 'Reseña al Chofer', 'Calif Cliente', 'Reseña al Cliente',
                'Motivo Cancelación'
            ])
            for p, cli, rep, cond_perfil, meta, veh_tipo, es_noc, dt_ve, cant_msgs, cant_apels, _ in pre_filtrados:
                cli_nombre = f"{cli.nombre} {cli.apellido or ''}".strip() if cli else f"Cliente #{p.id_usuario}"
                rep_nombre = f"{rep.nombre} {rep.apellido or ''}".strip() if rep else "Sin asignar"
                placa_rep = ""
                if cond_perfil:
                    veh_st = _estado_vehiculos_conductor(cond_perfil, rep)
                    placa_rep = veh_st["placa_carro"] if veh_tipo == 'carro' else veh_st["placa_moto"]
                if not placa_rep and rep:
                    placa_rep = (rep.placa or "").strip()
                bruto_usd = round(float(p.total or 0.0), 2)
                com_usd = round(float(p.comision_usd or (bruto_usd * COMISION_PLATAFORMA_PCT / 100.0)), 2)
                neto_usd = round(float(p.neto_conductor_usd or (bruto_usd - com_usd)), 2)
                dist_km = _extraer_distancia_km_pedido(p)
                writer.writerow([
                    p.id, dt_ve.strftime('%d/%m/%Y'), DIAS_ES[dt_ve.weekday()], dt_ve.strftime('%H:%M:%S'),
                    utc_a_venezuela_str(p.fecha_culminacion) if p.fecha_culminacion else '',
                    p.estado or '', str(meta.get('tipo_servicio') or 'Viajes'), veh_tipo.upper(),
                    'SI' if es_noc else 'NO', int(meta.get('cantidad_pasajeros') or 1),
                    'Pesado' if meta.get('equipaje_pesado') else 'Ligero',
                    round(float(meta.get('recargo_equipaje_usd') or 0.0), 2),
                    p.id_usuario, cli_nombre, (getattr(cli, 'cedula_cliente', None) or '') if cli else '',
                    (cli.telefono or '') if cli else '', (cli.email or '') if cli else '',
                    p.repartidor_id or '', rep_nombre, (rep.telefono or '') if rep else '', placa_rep,
                    str(meta.get('origen') or ''), str(meta.get('destino') or p.direccion_entrega or ''),
                    f"{dist_km:.2f}" if dist_km is not None else str(meta.get('distancia_km') or ''),
                    str(meta.get('metodo') or meta.get('metodo_pago') or 'Pago Móvil BNC'),
                    str(meta.get('pago_estado') or p.estado or ''),
                    str(meta.get('referencia') or meta.get('referencia_bnc') or ''),
                    f"{bruto_usd:.2f}", f"{com_usd:.2f}", f"{neto_usd:.2f}",
                    f"{float(p.propina_usd or 0.0):.2f}",
                    f"{float(meta.get('monto_ves') or 0.0):.2f}",
                    f"{float(p.tasa_bcv_cierre or meta.get('tasa_bcv') or 0.0):.4f}",
                    cant_msgs, cant_apels,
                    p.calificacion_conductor or '', p.resena_conductor or '',
                    p.calificacion_cliente or '', p.resena_cliente or '',
                    p.razon_cancelacion or ''
                ])
            fname = f"auditoria_jaydi_carreras_{ahora_venezuela().strftime('%Y%m%d_%H%M')}.csv"
            return Response(
                buf.getvalue(),
                mimetype='text/csv; charset=utf-8',
                headers={'Content-Disposition': f'attachment; filename={fname}'}
            )

        total_items = len(pre_filtrados)
        total_pages = max(1, math.ceil(total_items / per_page))
        page = min(page, total_pages)
        slice_pedidos = pre_filtrados[(page - 1) * per_page : page * per_page] if paginated else pre_filtrados[:150]

        slice_ids = [t[0].id for t in slice_pedidos if t[8] > 0]
        if slice_ids:
            ultimos_msgs = Mensaje.query.filter(Mensaje.pedido_id.in_(slice_ids)).order_by(Mensaje.fecha.desc()).all()
            for m_u in ultimos_msgs:
                if m_u.pedido_id not in msg_last_map:
                    msg_last_map[m_u.pedido_id] = {
                        "remitente": m_u.remitente_tipo,
                        "texto": (m_u.texto or '')[:110],
                        "tipo_mensaje": getattr(m_u, 'tipo_mensaje', 'texto') or 'texto',
                        "fecha_ve": utc_a_venezuela_str(m_u.fecha, '%d/%m %H:%M') if m_u.fecha else '',
                    }

        resultado = []
        for p, cli, rep, cond_perfil, meta, veh_tipo, es_noc, dt_ve, cant_msgs, cant_apels, coincidio_chat in slice_pedidos:
            envio_info = _extraer_datos_envio_pedido(p)
            dist_km = _extraer_distancia_km_pedido(p)
            metodo_p = str(meta.get('metodo') or meta.get('metodo_pago') or 'Pago Móvil BNC')
            es_efec = es_metodo_efectivo(metodo_p)
            origen = str(meta.get('origen') or 'Ubicación del cliente')
            destino = str(meta.get('destino') or p.direccion_entrega or '')
            cli_nombre = f"{cli.nombre} {cli.apellido or ''}".strip() if cli else f"Cliente #{p.id_usuario}"
            rep_nombre = f"{rep.nombre} {rep.apellido or ''}".strip() if rep else ""

            placa_rep = ""
            if cond_perfil:
                veh_st = _estado_vehiculos_conductor(cond_perfil, rep)
                placa_rep = veh_st["placa_carro"] if veh_tipo == 'carro' else veh_st["placa_moto"]
            if not placa_rep and rep:
                placa_rep = (rep.placa or "").strip()

            ref_bnc = str(meta.get('referencia') or meta.get('referencia_bnc') or '')
            mins_activo = int((ahora_utc - p.fecha_creacion).total_seconds() // 60) if p.fecha_creacion else 0
            ofertas_pend = _obtener_ofertas_pendientes_pedido(p.id) if p.estado == 'pendiente' else []
            cercania = _extraer_info_cercania_conductor_pedido(p, rep) if p.repartidor_id else {
                "distancia_conductor_km": None, "eta_conductor_min": None
            }

            bruto_usd = round(float(p.total or 0.0), 2)
            com_usd = round(float(p.comision_usd or (bruto_usd * COMISION_PLATAFORMA_PCT / 100.0)), 2)
            neto_usd = round(float(p.neto_conductor_usd or (bruto_usd - com_usd)), 2)

            lat_cli_act = meta.get('latitud_cliente_actual') or meta.get('latitud_origen') or (cli.latitud if cli else None)
            lng_cli_act = meta.get('longitud_cliente_actual') or meta.get('longitud_origen') or (cli.longitud if cli else None)
            lat_cond_act = (rep.latitud if (rep and _coord_valida(rep.latitud, rep.longitud)) else p.latitud_actual)
            lng_cond_act = (rep.longitud if (rep and _coord_valida(rep.latitud, rep.longitud)) else p.longitud_actual)

            resultado.append({
                "id": p.id,
                "estado": p.estado,
                "es_nocturno": es_noc,
                "dia_semana": DIAS_ES[dt_ve.weekday()],
                "fecha_corta_ve": dt_ve.strftime('%d/%m/%Y'),
                "hora_corta_ve": dt_ve.strftime('%I:%M %p'),
                "tipo_servicio": str(meta.get('tipo_servicio') or 'Viajes'),
                "tipo_vehiculo": veh_tipo,
                "cantidad_pasajeros": int(meta.get('cantidad_pasajeros') or 1),
                "equipaje_pesado": bool(meta.get('equipaje_pesado', False)),
                "recargo_equipaje_usd": round(float(meta.get('recargo_equipaje_usd') or 0.0), 2),
                "es_envio": envio_info["es_envio"],
                "objeto_descripcion": envio_info["objeto_descripcion"],
                "foto_paquete_url": envio_info["foto_paquete_url"],
                "paquete_verificado_conductor": envio_info["paquete_verificado_conductor"],
                "paquete_verificado_at": envio_info["paquete_verificado_at"],
                "cliente_id": p.id_usuario,
                "cliente_nombre": cli_nombre,
                "cliente_email": (cli.email or "") if cli else "",
                "cliente_telefono": (cli.telefono or "") if cli else "",
                "cliente_cedula": (getattr(cli, 'cedula_cliente', None) or "") if cli else "",
                "cliente_direccion_casa": (getattr(cli, 'direccion_casa_cliente', None) or "") if cli else "",
                "cliente_kyc_completo": bool(getattr(cli, 'kyc_cliente_completo', False)) if cli else False,
                "repartidor_id": p.repartidor_id,
                "repartidor_nombre": rep_nombre,
                "repartidor_telefono": (rep.telefono or "") if rep else "",
                "repartidor_placa": placa_rep,
                "repartidor_en_linea": bool(getattr(rep, 'en_linea', True)) if rep else False,
                "origen": origen,
                "destino": destino,
                "distancia_km": f"{dist_km:.2f}" if dist_km is not None else str(meta.get('distancia_km') or '--'),
                "duracion_min": int(meta.get('duracion_min') or 0),
                "lat_origen": float(meta.get('latitud_origen', p.latitud_actual or 0.0) or 0.0),
                "lng_origen": float(meta.get('longitud_origen', p.longitud_actual or 0.0) or 0.0),
                "lat_destino": float(meta.get('latitud_destino', p.latitud_destino or 0.0) or 0.0),
                "lng_destino": float(meta.get('longitud_destino', p.longitud_destino or 0.0) or 0.0),
                "lat_actual": float(lat_cond_act or 0.0),
                "lng_actual": float(lng_cond_act or 0.0),
                "lat_cliente": float(lat_cli_act or 0.0),
                "lng_cliente": float(lng_cli_act or 0.0),
                "total_usd": bruto_usd,
                "tarifa_tabulador_usd": round(float(meta.get('tarifa_tabulador_usd') or bruto_usd), 2),
                "es_oferta_cliente": bool(meta.get('es_oferta_cliente', False)),
                "comision_usd": com_usd,
                "neto_conductor_usd": neto_usd,
                "propina_usd": round(float(p.propina_usd or 0.0), 2),
                "tasa_bcv": round(float(p.tasa_bcv_cierre or meta.get('tasa_bcv') or 0.0), 4),
                "monto_ves": round(float(meta.get('monto_ves') or 0.0), 2),
                "metodo_pago": metodo_p,
                "es_efectivo": es_efec,
                "pago_estado": str(meta.get('pago_estado') or p.estado),
                "pago_referencia": ref_bnc,
                "pago_segundos_restantes": _segundos_restantes_pago(meta) if p.estado == 'esperando_pago' else 0,
                "telefono_pagador": str(meta.get('telefono_pagador') or ''),
                "fecha_ve": utc_a_venezuela_str(p.fecha_creacion),
                "fecha_culminacion_ve": utc_a_venezuela_str(p.fecha_culminacion) if p.fecha_culminacion else "",
                "fecha_programada": str(meta.get('fecha_programada') or ''),
                "hora_programada": str(meta.get('hora_programada') or ''),
                "minutos_activo": mins_activo,
                "razon_cancelacion": p.razon_cancelacion or "",
                "calificacion_conductor": p.calificacion_conductor,
                "resena_conductor": p.resena_conductor or "",
                "calificacion_cliente": p.calificacion_cliente,
                "resena_cliente": p.resena_cliente or "",
                "cantidad_mensajes": cant_msgs,
                "ultimo_mensaje": msg_last_map.get(p.id),
                "coincidio_en_chat": coincidio_chat,
                "cantidad_apelaciones": cant_apels,
                "ofertas_pendientes": ofertas_pend,
                "distancia_conductor_km": cercania["distancia_conductor_km"],
                "eta_conductor_min": cercania["eta_conductor_min"],
            })

        if paginated:
            return jsonify({
                "status": "success",
                "items": resultado,
                "total": total_items,
                "page": page,
                "per_page": per_page,
                "total_pages": total_pages,
                "has_next": page < total_pages,
                "has_prev": page > 1,
                "resumen_filtro": resumen_filtro,
            }), 200
        return jsonify(resultado), 200
    except Exception as e:
        print("ERROR EN /api/admin/carreras:\n", traceback.format_exc(), flush=True)
        return jsonify({"status": "error", "mensaje": str(e)}), 500


@app.route('/api/admin/monitoreo/gps_vivo', methods=['GET'])
def admin_monitoreo_gps_vivo():
    """Torre de Control GPS en vivo: todos los conductores con ubicación real + carreras activas con ubicación de cliente y conductor."""
    try:
        _expirar_pagos_bnc_vencidos()
        filtro = str(request.args.get('filtro') or 'todos').strip().lower()
        q_txt = str(request.args.get('q') or '').strip().lower()
        ahora_utc = datetime.utcnow()
        nocturno = _estado_horario_nocturno()

        conductores_aprobados = Conductor.query.filter_by(estado='approved').all()
        flota_gps = []
        for c in conductores_aprobados:
            u = _get_by_id(Usuario, c.user_id)
            if not u or getattr(u, 'cuenta_suspendida', False):
                continue
            carrera = _obtener_carrera_activa_conductor(u.id)
            veh_st = _estado_vehiculos_conductor(c, u)
            en_linea_u = bool(getattr(u, 'en_linea', True))

            if filtro == 'en_carrera' and not carrera:
                continue
            if filtro == 'en_linea' and not en_linea_u:
                continue
            if filtro == 'moto' and veh_st['vehiculo_activo'] != 'moto':
                continue
            if filtro == 'carro' and veh_st['vehiculo_activo'] != 'carro':
                continue

            nombre_full = f"{c.nombres} {c.apellidos}".strip() or u.nombre
            placa_act = veh_st['placa_carro'] if veh_st['vehiculo_activo'] == 'carro' else veh_st['placa_moto']
            if q_txt:
                blob = f"{u.id} {nombre_full} {c.cedula_texto} {c.telefono} {placa_act} {carrera.id if carrera else ''}".lower()
                if q_txt not in blob:
                    continue

            lat_c = u.latitud if _coord_valida(u.latitud, u.longitud) else (carrera.latitud_actual if carrera else None)
            lng_c = u.longitud if _coord_valida(u.latitud, u.longitud) else (carrera.longitud_actual if carrera else None)
            mins_senal = int((ahora_utc - u.ultima_conexion).total_seconds() // 60) if u.ultima_conexion else None

            flota_gps.append({
                "user_id": u.id,
                "conductor_id": c.id,
                "nombre": nombre_full,
                "cedula": c.cedula_texto,
                "telefono": c.telefono or u.telefono or "",
                "vehiculo_activo": veh_st["vehiculo_activo"],
                "placa": placa_act or "",
                "en_linea": en_linea_u,
                "en_carrera": carrera is not None,
                "carrera_activa_id": carrera.id if carrera else None,
                "carrera_estado": carrera.estado if carrera else "",
                "latitud": float(lat_c) if _coord_valida(lat_c, lng_c) else None,
                "longitud": float(lng_c) if _coord_valida(lat_c, lng_c) else None,
                "ultima_conexion_ve": utc_a_venezuela_str(u.ultima_conexion) if u.ultima_conexion else "Sin señal",
                "minutos_sin_senal": mins_senal,
            })

        activas = Pedido.query.filter(
            Pedido.estado.in_(['pendiente', 'listo_para_entrega', 'esperando_pago', 'aceptado', 'en camino', 'agendado'])
        ).order_by(Pedido.fecha_creacion.desc()).all()

        carreras_gps = []
        for p in activas:
            meta = p.datos_pago if isinstance(p.datos_pago, dict) else {}
            cli = _get_by_id(Usuario, p.id_usuario)
            rep = _get_by_id(Usuario, p.repartidor_id) if p.repartidor_id else None
            veh_p = _extraer_tipo_vehiculo_pedido(p)
            if filtro == 'moto' and veh_p != 'moto':
                continue
            if filtro == 'carro' and veh_p != 'carro':
                continue
            if filtro == 'en_carrera' and p.estado not in ('aceptado', 'en camino', 'esperando_pago'):
                continue

            cli_nom = f"{cli.nombre} {cli.apellido or ''}".strip() if cli else f"Cliente #{p.id_usuario}"
            rep_nom = f"{rep.nombre} {rep.apellido or ''}".strip() if rep else "Sin asignar"
            origen = str(meta.get('origen') or 'Origen')
            destino = str(meta.get('destino') or p.direccion_entrega or '')
            if q_txt:
                if q_txt not in f"{p.id} {cli_nom} {rep_nom} {origen} {destino}".lower():
                    continue

            lat_cli = meta.get('latitud_cliente_actual') or meta.get('latitud_origen')
            lng_cli = meta.get('longitud_cliente_actual') or meta.get('longitud_origen')
            lat_cond = (rep.latitud if (rep and _coord_valida(rep.latitud, rep.longitud)) else p.latitud_actual)
            lng_cond = (rep.longitud if (rep and _coord_valida(rep.latitud, rep.longitud)) else p.longitud_actual)

            carreras_gps.append({
                "pedido_id": p.id,
                "estado": p.estado,
                "tipo_vehiculo": veh_p,
                "total_usd": round(float(p.total or 0.0), 2),
                "cantidad_pasajeros": int(meta.get('cantidad_pasajeros') or 1),
                "equipaje_pesado": bool(meta.get('equipaje_pesado', False)),
                "cliente_id": p.id_usuario,
                "cliente_nombre": cli_nom,
                "cliente_telefono": (cli.telefono or "") if cli else "",
                "repartidor_id": p.repartidor_id,
                "repartidor_nombre": rep_nom,
                "repartidor_telefono": (rep.telefono or "") if rep else "",
                "origen": origen,
                "destino": destino,
                "lat_origen": float(meta.get('latitud_origen', 0.0) or 0.0),
                "lng_origen": float(meta.get('longitud_origen', 0.0) or 0.0),
                "lat_destino": float(meta.get('latitud_destino', p.latitud_destino or 0.0) or 0.0),
                "lng_destino": float(meta.get('longitud_destino', p.longitud_destino or 0.0) or 0.0),
                "lat_cliente": float(lat_cli) if _coord_valida(lat_cli, lng_cli) else None,
                "lng_cliente": float(lng_cli) if _coord_valida(lat_cli, lng_cli) else None,
                "lat_conductor": float(lat_cond) if _coord_valida(lat_cond, lng_cond) else None,
                "lng_conductor": float(lng_cond) if _coord_valida(lat_cond, lng_cond) else None,
                "cantidad_mensajes": Mensaje.query.filter_by(pedido_id=p.id).count(),
                "fecha_ve": utc_a_venezuela_str(p.fecha_creacion),
            })

        return jsonify({
            "status": "success",
            "horario_nocturno": nocturno,
            "conductores": flota_gps,
            "carreras_activas": carreras_gps,
        }), 200
    except Exception as e:
        print("ERROR EN /api/admin/monitoreo/gps_vivo:\n", traceback.format_exc(), flush=True)
        return jsonify({"status": "error", "mensaje": str(e)}), 500


@app.route('/api/admin/carrera_detalle/<int:pedido_id>', methods=['GET'])
def admin_carrera_detalle_360(pedido_id):
    """Expediente Forense 360° completo de una carrera para auditoría total, control y respaldo legal:
    KYC cliente y conductor S3, direcciones y GPS exactos de ambos, cronología completa,
    finanzas + WalletTransaccion + TransaccionBNC, negociación (OfertaPrecio), apelaciones,
    bloqueos mutuos, reseñas y chat íntegro con fotos S3."""
    try:
        p = _get_by_id(Pedido, pedido_id)
        if not p:
            return jsonify({"status": "error", "mensaje": "Carrera no encontrada"}), 404

        cli = _get_by_id(Usuario, p.id_usuario)
        rep = _get_by_id(Usuario, p.repartidor_id) if p.repartidor_id else None
        cond_perfil = Conductor.query.filter_by(user_id=p.repartidor_id).first() if p.repartidor_id else None
        meta = p.datos_pago if isinstance(p.datos_pago, dict) else {}
        mensajes = Mensaje.query.filter_by(pedido_id=p.id).order_by(Mensaje.fecha.asc()).all()
        envio_info = _extraer_datos_envio_pedido(p)
        veh_tipo = _extraer_tipo_vehiculo_pedido(p)
        cli_kyc = _estado_requisitos_cliente(cli, incluir_urls=True)

        lat_cli = meta.get('latitud_cliente_actual') or meta.get('latitud_origen')
        lng_cli = meta.get('longitud_cliente_actual') or meta.get('longitud_origen')
        lat_cond = (rep.latitud if (rep and _coord_valida(rep.latitud, rep.longitud)) else p.latitud_actual)
        lng_cond = (rep.longitud if (rep and _coord_valida(rep.latitud, rep.longitud)) else p.longitud_actual)

        ofertas_db = OfertaPrecio.query.filter_by(pedido_id=p.id).order_by(OfertaPrecio.created_at.asc()).all()
        ofertas_list = []
        for of in ofertas_db:
            u_of = _get_by_id(Usuario, of.conductor_id)
            ofertas_list.append({
                "id": of.id,
                "conductor_id": of.conductor_id,
                "conductor_nombre": f"{u_of.nombre} {u_of.apellido or ''}".strip() if u_of else f"Conductor #{of.conductor_id}",
                "monto_ofertado_usd": round(float(of.monto_ofertado_usd or 0.0), 2),
                "monto_tabulador_usd": round(float(of.monto_tabulador_usd or 0.0), 2),
                "tipo_propuesta": of.tipo_propuesta or 'nuevo_precio',
                "distancia_conductor_km": of.distancia_conductor_km,
                "eta_conductor_min": of.eta_conductor_min,
                "estado": of.estado or '',
                "created_at_ve": utc_a_venezuela_str(of.created_at) if of.created_at else "",
                "resuelto_at_ve": utc_a_venezuela_str(of.resuelto_at) if of.resuelto_at else "",
            })

        ref_bnc = str(meta.get('referencia') or meta.get('referencia_bnc') or '').strip()
        bnc_q = TransaccionBNC.query.filter(
            or_(
                TransaccionBNC.pedido_id == p.id,
                TransaccionBNC.referencia == ref_bnc
            ) if ref_bnc else (TransaccionBNC.pedido_id == p.id)
        ).order_by(TransaccionBNC.procesado_en.desc()).all()
        transacciones_bnc = [
            {
                "id": t.id,
                "referencia": t.referencia,
                "ambiente": t.ambiente,
                "tipo_operacion": t.tipo_operacion,
                "monto": round(float(t.monto or 0.0), 2),
                "moneda": t.moneda or 'VES',
                "telefono_emisor": t.telefono_emisor or '',
                "banco_emisor": t.banco_emisor or '',
                "procesado_en_ve": utc_a_venezuela_str(t.procesado_en) if t.procesado_en else "",
            }
            for t in bnc_q
        ]

        wallet_q = WalletTransaccion.query.filter_by(pedido_id=p.id).order_by(WalletTransaccion.created_at.asc()).all()
        movimientos_wallet = [
            {
                "id": w.id,
                "user_id": w.user_id,
                "rol_cuenta": w.rol_cuenta,
                "tipo": w.tipo,
                "contraparte_nombre": w.contraparte_nombre or '',
                "es_efectivo": bool(w.es_efectivo),
                "monto_bruto_usd": round(float(w.monto_bruto_usd or 0.0), 2),
                "comision_usd": round(float(w.comision_usd or 0.0), 2),
                "monto_neto_usd": round(float(w.monto_neto_usd or 0.0), 2),
                "monto_neto_ves": round(float(w.monto_neto_ves or 0.0), 2),
                "tasa_bcv": round(float(w.tasa_bcv or 0.0), 4),
                "metodo_pago": w.metodo_pago or '',
                "numero_recibo": w.numero_recibo or '',
                "descripcion": w.descripcion or '',
                "estado": w.estado or '',
                "fecha_ve": utc_a_venezuela_str(w.created_at) if w.created_at else "",
            }
            for w in wallet_q
        ]

        apels_q = Apelacion.query.filter_by(pedido_id=p.id).order_by(Apelacion.created_at.desc()).all()
        apelaciones = [
            {
                "id": a.id,
                "rol_iniciador": a.rol_iniciador,
                "tipo_evento": a.tipo_evento,
                "motivo": a.motivo,
                "estrellas_otorgadas": a.estrellas_otorgadas,
                "distancia_al_destino_m": a.distancia_al_destino_m,
                "monto_viaje_usd": round(float(a.monto_viaje_usd or 0.0), 2),
                "monto_reembolso_usd": round(float(a.monto_reembolso_usd or 0.0), 2),
                "monto_descontado_conductor_usd": round(float(a.monto_descontado_conductor_usd or 0.0), 2),
                "estado": getattr(a, 'estado', '') or '',
                "nota_admin": getattr(a, 'nota_admin', '') or '',
                "referencia_reembolso": getattr(a, 'referencia_reembolso', '') or '',
                "fecha_ve": utc_a_venezuela_str(a.created_at) if getattr(a, 'created_at', None) else "",
            }
            for a in apels_q
        ]

        blqs_q = BloqueoUsuario.query.filter_by(pedido_id=p.id).order_by(BloqueoUsuario.created_at.desc()).all()
        bloqueos = []
        for b in blqs_q:
            u_blq_por = _get_by_id(Usuario, b.bloqueador_id)
            u_blq_a = _get_by_id(Usuario, b.bloqueado_id)
            bloqueos.append({
                "id": b.id,
                "bloqueador": f"{u_blq_por.nombre} {u_blq_por.apellido or ''}".strip() if u_blq_por else f"#{b.bloqueador_id}",
                "bloqueado": f"{u_blq_a.nombre} {u_blq_a.apellido or ''}".strip() if u_blq_a else f"#{b.bloqueado_id}",
                "rol_bloqueador": b.rol_bloqueador,
                "motivo": b.motivo,
                "activo": bool(b.activo),
                "fecha_ve": utc_a_venezuela_str(b.created_at) if b.created_at else "",
            })

        cond_foto_cedula = get_presigned_url(cond_perfil.foto_cedula, 3600) if (cond_perfil and cond_perfil.foto_cedula) else ""
        cond_foto_rostro = get_presigned_url(cond_perfil.foto_rostro, 3600) if (cond_perfil and cond_perfil.foto_rostro) else ""
        cond_foto_vehiculo = get_presigned_url(
            cond_perfil.foto_carro if (veh_tipo == 'carro' and getattr(cond_perfil, 'foto_carro', None)) else cond_perfil.foto_vehiculo,
            3600
        ) if cond_perfil else ""

        dt_ve = (p.fecha_creacion - timedelta(hours=4)) if p.fecha_creacion else ahora_venezuela()
        DIAS_ES = ['Lunes', 'Martes', 'Miércoles', 'Jueves', 'Viernes', 'Sábado', 'Domingo']
        bruto_usd = round(float(p.total or 0.0), 2)
        com_usd = round(float(p.comision_usd or (bruto_usd * COMISION_PLATAFORMA_PCT / 100.0)), 2)
        neto_usd = round(float(p.neto_conductor_usd or (bruto_usd - com_usd)), 2)

        return jsonify({
            "status": "success",
            "pedido": {
                "id": p.id,
                "estado": p.estado,
                "dia_semana": DIAS_ES[dt_ve.weekday()],
                "tipo_servicio": str(meta.get('tipo_servicio') or 'Viajes'),
                "tipo_vehiculo": veh_tipo,
                "pasajero": str(meta.get('pasajero') or 'Para mí'),
                "es_nocturno": bool(meta.get('es_nocturno', False)),
                "cantidad_pasajeros": int(meta.get('cantidad_pasajeros') or 1),
                "equipaje_pesado": bool(meta.get('equipaje_pesado', False)),
                "recargo_equipaje_usd": round(float(meta.get('recargo_equipaje_usd') or 0.0), 2),
                "tarifa_base_km_usd": round(float(meta.get('tarifa_base_km_usd') or p.total or 0.0), 2),
                "tarifa_tabulador_usd": round(float(meta.get('tarifa_tabulador_usd') or p.total or 0.0), 2),
                "es_oferta_cliente": bool(meta.get('es_oferta_cliente', False)),
                "total_usd": bruto_usd,
                "comision_usd": com_usd,
                "neto_conductor_usd": neto_usd,
                "propina_usd": round(float(p.propina_usd or 0.0), 2),
                "tasa_bcv": round(float(p.tasa_bcv_cierre or meta.get('tasa_bcv') or 0.0), 4),
                "monto_ves": round(float(meta.get('monto_ves') or 0.0), 2),
                "metodo_pago": str(meta.get('metodo') or meta.get('metodo_pago') or 'Pago Móvil BNC'),
                "pago_estado": str(meta.get('pago_estado') or p.estado),
                "pago_referencia": ref_bnc,
                "telefono_pagador": str(meta.get('telefono_pagador') or ''),
                "origen": str(meta.get('origen') or ''),
                "destino": str(meta.get('destino') or p.direccion_entrega or ''),
                "distancia_km": str(meta.get('distancia_km') or '--'),
                "duracion_min": int(meta.get('duracion_min') or 0),
                "lat_origen": float(meta.get('latitud_origen', 0.0) or 0.0),
                "lng_origen": float(meta.get('longitud_origen', 0.0) or 0.0),
                "lat_destino": float(meta.get('latitud_destino', p.latitud_destino or 0.0) or 0.0),
                "lng_destino": float(meta.get('longitud_destino', p.longitud_destino or 0.0) or 0.0),
                "lat_cliente": float(lat_cli) if _coord_valida(lat_cli, lng_cli) else None,
                "lng_cliente": float(lng_cli) if _coord_valida(lat_cli, lng_cli) else None,
                "lat_conductor": float(lat_cond) if _coord_valida(lat_cond, lng_cond) else None,
                "lng_conductor": float(lng_cond) if _coord_valida(lat_cond, lng_cond) else None,
                "ultima_ubicacion_conductor_ve": str(meta.get('ultima_ubicacion_conductor_ve') or ''),
                "ultima_ubicacion_cliente_ve": str(meta.get('ultima_ubicacion_cliente_ve') or ''),
                "fecha_ve": utc_a_venezuela_str(p.fecha_creacion),
                "fecha_programada": str(meta.get('fecha_programada') or ''),
                "hora_programada": str(meta.get('hora_programada') or ''),
                "fecha_culminacion_ve": utc_a_venezuela_str(p.fecha_culminacion) if p.fecha_culminacion else "",
                "razon_cancelacion": p.razon_cancelacion or "",
                "calificacion_conductor": p.calificacion_conductor,
                "resena_conductor": p.resena_conductor or "",
                "calificacion_cliente": p.calificacion_cliente,
                "resena_cliente": p.resena_cliente or "",
                **envio_info,
            },
            "cliente": {
                "id": cli.id if cli else p.id_usuario,
                "nombre": f"{cli.nombre} {cli.apellido or ''}".strip() if cli else f"Cliente #{p.id_usuario}",
                "email": (cli.email or "") if cli else "",
                "telefono": (cli.telefono or "") if cli else "",
                "cuenta_suspendida": bool(getattr(cli, 'cuenta_suspendida', False)) if cli else False,
                **cli_kyc,
            },
            "conductor": {
                "id": rep.id if rep else None,
                "nombre": f"{cond_perfil.nombres} {cond_perfil.apellidos}".strip() if cond_perfil else (f"{rep.nombre} {rep.apellido or ''}".strip() if rep else "Sin asignar"),
                "cedula": cond_perfil.cedula_texto if cond_perfil else "",
                "telefono": (cond_perfil.telefono if cond_perfil else (rep.telefono if rep else "")) or "",
                "email": (rep.email or "") if rep else "",
                "placa": (cond_perfil.placa_carro if (cond_perfil and veh_tipo == 'carro') else (cond_perfil.placa_moto if cond_perfil else (rep.placa if rep else ""))) or "",
                "modelo_carro": (getattr(cond_perfil, 'modelo_carro', None) or "") if cond_perfil else "",
                "color_carro": (getattr(cond_perfil, 'color_carro', None) or "") if cond_perfil else "",
                "foto_cedula_url": cond_foto_cedula,
                "foto_rostro_url": cond_foto_rostro,
                "foto_vehiculo_url": cond_foto_vehiculo,
            },
            "mensajes": [_serializar_mensaje_chat(m, formato_flutter=False) for m in mensajes],
            "ofertas": ofertas_list,
            "transacciones_bnc": transacciones_bnc,
            "movimientos_wallet": movimientos_wallet,
            "apelaciones": apelaciones,
            "bloqueos": bloqueos,
        }), 200
    except Exception as e:
        print("ERROR EN /api/admin/carrera_detalle:\n", traceback.format_exc(), flush=True)
        return jsonify({"status": "error", "mensaje": str(e)}), 500


@app.route('/api/admin/carreras/<int:pedido_id>/forzar_cancelar', methods=['POST'])
def admin_forzar_cancelar_carrera(pedido_id):
    """Permite al administrador cancelar y liberar de emergencia cualquier carrera trabada en tiempo real."""
    try:
        datos = request.get_json(silent=True) or {}
        motivo = str(datos.get('motivo') or 'Cancelada desde el Panel Administrativo Maestro.').strip()

        pedido = _get_by_id(Pedido, pedido_id)
        if not pedido:
            return jsonify({"status": "error", "mensaje": "Carrera no encontrada"}), 404
        if pedido.estado in ('entregado', 'cancelado'):
            return jsonify({"status": "error", "mensaje": f"La carrera #{pedido.id} ya está en estado '{pedido.estado}'"}), 400

        rep_prev = pedido.repartidor_id
        pedido.estado = 'cancelado'
        pedido.repartidor_id = None
        pedido.razon_cancelacion = f"Admin: {motivo}"
        meta = dict(pedido.datos_pago) if isinstance(pedido.datos_pago, dict) else {}
        meta['pago_estado'] = 'cancelado_admin'
        pedido.datos_pago = dict(meta)

        OfertaPrecio.query.filter_by(pedido_id=pedido.id, estado='pendiente').update(
            {'estado': 'expirada', 'resuelto_at': datetime.utcnow()},
            synchronize_session=False
        )
        db.session.commit()

        payload_cancel = {
            'pedido_id': pedido.id,
            'rol': 'admin',
            'razon': motivo,
            'repartidor_id': rep_prev,
            'cliente_id': pedido.id_usuario,
            'estado': 'cancelado',
        }
        socketio.emit('viaje_cancelado', payload_cancel)
        socketio.emit('viaje_cancelado', payload_cancel, room=f"pedido_{pedido.id}")

        if rep_prev:
            _despachar_push_async(
                rep_prev,
                titulo="ℹ️ Carrera liberada por Administración",
                cuerpo=f"La carrera #{pedido.id} fue cancelada por soporte ({motivo}). Tu Radar quedó libre.",
                tipo="viaje_cancelado",
                data_extra={'pedido_id': pedido.id},
            )
        if pedido.id_usuario:
            _despachar_push_async(
                pedido.id_usuario,
                titulo="ℹ️ Viaje cancelado por Administración",
                cuerpo=f"Tu viaje #{pedido.id} fue cancelado por soporte: {motivo}",
                tipo="viaje_cancelado",
                data_extra={'pedido_id': pedido.id},
                rol_destino="cliente",
            )

        return jsonify({
            "status": "success",
            "mensaje": f"Carrera #{pedido.id} cancelada y Radar liberado correctamente."
        }), 200
    except Exception as e:
        db.session.rollback()
        print("ERROR EN /api/admin/carreras/forzar_cancelar:\n", traceback.format_exc(), flush=True)
        return jsonify({"status": "error", "mensaje": str(e)}), 500


@app.route('/privacy')
def privacy():
    return render_template('privacidad.html')


if __name__ == '__main__':
    port = int(os.environ.get("PORT", 10000))
    socketio.run(app, host='0.0.0.0', port=port, allow_unsafe_werkzeug=True)
