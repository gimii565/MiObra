import os
import base64
import hashlib
import hmac
import json
import re
import smtplib
import urllib.error
import urllib.parse
import urllib.request
from dotenv import load_dotenv
load_dotenv()
from flask import Flask, abort, current_app, render_template, request, redirect, url_for, jsonify, session, make_response
from flask_socketio import SocketIO, emit, join_room
from flask_sqlalchemy import SQLAlchemy
from flask_wtf.csrf import CSRFProtect
from pywebpush import WebPushException, webpush
from requests.exceptions import RequestException
from sqlalchemy.exc import IntegrityError
from werkzeug.utils import secure_filename
from werkzeug.security import generate_password_hash, check_password_hash
from config import Config
from datetime import date, timedelta, datetime
from sqlalchemy import Float, Numeric, text
from weasyprint import HTML as WPHTML
import cloudinary
import cloudinary.uploader
import secrets
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from email.mime.text import MIMEText
from xml.sax.saxutils import escape as escape_xml

def enviar_correo(destinatario, asunto, contenido):
    api_key = current_app.config.get('BREVO_API_KEY')
    remitente = current_app.config.get('MAIL_FROM_EMAIL')
    if api_key and remitente:
        mensaje = json.dumps({
            'sender': {
                'name': current_app.config.get('MAIL_FROM_NAME', 'MiObra'),
                'email': remitente
            },
            'to': [{'email': destinatario}],
            'subject': asunto,
            'textContent': contenido
        }).encode('utf-8')
        solicitud = urllib.request.Request(
            'https://api.brevo.com/v3/smtp/email',
            data=mensaje,
            headers={
                'api-key': api_key,
                'Content-Type': 'application/json'
            },
            method='POST'
        )
        with urllib.request.urlopen(solicitud, timeout=10):
            pass
        return

    remitente_smtp = current_app.config.get('MAIL_USERNAME')
    clave_app = current_app.config.get('MAIL_PASSWORD')
    if not remitente_smtp or not clave_app:
        raise RuntimeError(
            "Configura BREVO_API_KEY y MAIL_FROM_EMAIL para enviar correos."
        )

    mensaje = MIMEText(contenido)
    mensaje['Subject'] = asunto
    mensaje['From'] = remitente_smtp
    mensaje['To'] = destinatario
    with smtplib.SMTP('smtp.gmail.com', 587, timeout=10) as servidor:
        servidor.starttls()
        servidor.login(remitente_smtp, clave_app)
        servidor.sendmail(remitente_smtp, destinatario, mensaje.as_string())

def enviar_codigo_email(destinatario, codigo):
    enviar_correo(
        destinatario,
        'Código de recuperación - MiObra',
        f"Tu código para recuperar tu contraseña en MiObra es: {codigo}\n\n"
        "Este código vence en 15 minutos."
    )

def enviar_codigo_registro(destinatario, codigo):
    enviar_correo(
        destinatario,
        'Verifica tu correo - MiObra',
        f"Tu código para crear tu cuenta de contratista en MiObra es: {codigo}\n\n"
        "Este código vence en 15 minutos. Si no solicitaste esta cuenta, "
        "puedes ignorar este mensaje."
    )

cloudinary.config(
    cloud_name=os.getenv('CLOUDINARY_CLOUD_NAME'),
    api_key=os.getenv('CLOUDINARY_API_KEY'),
    api_secret=os.getenv('CLOUDINARY_API_SECRET')
)

app = Flask(__name__)
app.config.from_object(Config)
csrf = CSRFProtect(app)

db = SQLAlchemy(app)
socketio = SocketIO(app, async_mode='threading')

UPLOAD_FOLDER = os.path.join('static', 'fotos')
ALLOWED_EXTENSIONS = {'png', 'jpg', 'jpeg', 'webp'}

def registro_contratista_disponible():
    configuracion = current_app.config
    return bool(
        configuracion.get('ENABLE_CONTRACTOR_REGISTRATION')
        and configuracion.get('BREVO_API_KEY')
        and configuracion.get('MAIL_FROM_EMAIL')
        and configuracion.get('TURNSTILE_SITE_KEY')
        and configuracion.get('TURNSTILE_SECRET_KEY')
    )

def verificar_turnstile(token):
    secreto = current_app.config.get('TURNSTILE_SECRET_KEY')
    if not token or len(token) > 2048 or not secreto:
        return False

    datos = urllib.parse.urlencode({
        'secret': secreto,
        'response': token,
    }).encode('utf-8')
    solicitud = urllib.request.Request(
        'https://challenges.cloudflare.com/turnstile/v0/siteverify',
        data=datos,
        method='POST'
    )
    try:
        with urllib.request.urlopen(solicitud, timeout=5) as respuesta:
            resultado = json.loads(respuesta.read().decode('utf-8'))
    except (
        urllib.error.URLError,
        TimeoutError,
        json.JSONDecodeError,
        UnicodeDecodeError
    ) as error:
        current_app.logger.warning(
            "No se pudo validar Turnstile: %s",
            type(error).__name__
        )
        return False
    if not isinstance(resultado, dict):
        return False
    nombre_host = request.host.partition(':')[0].lower()
    hostname_verificado = str(resultado.get('hostname') or '').lower()
    return (
        resultado.get('success') is True
        and resultado.get('action') == 'contractor_signup'
        and hostname_verificado == nombre_host
    )

def hash_codigo_registro(email, codigo):
    clave = str(current_app.config['SECRET_KEY']).encode('utf-8')
    valor = f"registro:{email}:{codigo}".encode('utf-8')
    return hmac.new(clave, valor, hashlib.sha256).hexdigest()

# ─────────────────────────────────────────
# MODELOS
# ─────────────────────────────────────────
class Usuario(db.Model):
    __tablename__ = 'usuarios'
    id = db.Column(db.Integer, primary_key=True)
    usuario = db.Column(db.String(100), unique=True, nullable=False)
    password = db.Column(db.String(200), nullable=False)
    fecha_registro = db.Column(db.Date, default=date.today)
    nombre_completo = db.Column(db.String(100))
    apellido = db.Column(db.String(100))
    telefono = db.Column(db.String(20))
    email = db.Column(db.String(120))
    codigo_reset = db.Column(db.String(10))
    codigo_reset_expira = db.Column(db.DateTime)
    foto_perfil = db.Column(db.String(200))
    obras = db.relationship('Obra', backref='usuario', lazy=True)

class RegistroContratistaPendiente(db.Model):
    __tablename__ = 'registros_contratista_pendientes'
    id = db.Column(db.Integer, primary_key=True)
    usuario = db.Column(db.String(100), unique=True, nullable=False)
    email = db.Column(db.String(120), unique=True, nullable=False)
    password_hash = db.Column(db.String(200), nullable=False)
    nombre_completo = db.Column(db.String(100), nullable=False)
    apellido = db.Column(db.String(100), nullable=False)
    telefono = db.Column(db.String(20))
    codigo_hash = db.Column(db.String(64), nullable=False)
    expira_en = db.Column(db.DateTime, nullable=False)
    creado_en = db.Column(db.DateTime, default=datetime.now, nullable=False)
    ultimo_envio = db.Column(db.DateTime, nullable=False)
    cantidad_envios = db.Column(db.Integer, default=1, nullable=False)
    intentos = db.Column(db.Integer, default=0, nullable=False)

class Obra(db.Model):
    __tablename__ = 'obras'
    id = db.Column(db.Integer, primary_key=True)
    nombre = db.Column(db.String(100), nullable=False)
    descripcion = db.Column(db.String(200))
    presupuesto_total = db.Column(db.Numeric(14, 2), default=0)
    fecha_inicio = db.Column(db.Date, default=date.today)
    activa = db.Column(db.Boolean, default=True)
    usuario_id = db.Column(db.Integer, db.ForeignKey('usuarios.id'))
    trabajadores = db.relationship('Trabajador', backref='obra', lazy=True)
    retiros = db.relationship('Retiro', backref='obra', lazy=True)
    fotos = db.relationship('Foto', backref='obra', lazy=True)

class Trabajador(db.Model):
    __tablename__ = 'trabajadores'
    id = db.Column(db.Integer, primary_key=True)
    nombre = db.Column(db.String(100), nullable=False)
    apellido = db.Column(db.String(100))
    telefono = db.Column(db.String(20))
    foto_perfil = db.Column(db.String(200))
    rol = db.Column(db.String(20), default='ayuco')
    jornal_dia = db.Column(db.Numeric(12, 2))
    jornal_noche = db.Column(db.Numeric(12, 2), default=0)
    obra_id = db.Column(db.Integer, db.ForeignKey('obras.id'))
    activo = db.Column(db.Boolean, default=True)
    semanas = db.relationship('Semana', backref='trabajador', lazy=True)

class Semana(db.Model):
    __tablename__ = 'semanas'
    id = db.Column(db.Integer, primary_key=True)
    trabajador_id = db.Column(db.Integer, db.ForeignKey('trabajadores.id'), nullable=False)
    obra_id = db.Column(db.Integer, db.ForeignKey('obras.id'))
    fecha_inicio = db.Column(db.Date, nullable=False)
    saldo_anterior = db.Column(db.Numeric(14, 2), default=0)
    jornal_dia = db.Column(db.Numeric(12, 2))
    jornal_noche = db.Column(db.Numeric(12, 2))
    porcentaje_bono = db.Column(db.Numeric(7, 2), default=0)
    asistencias = db.relationship('Asistencia', backref='semana', lazy=True)
    pagos = db.relationship('Pago', backref='semana', lazy=True)

class Asistencia(db.Model):
    __tablename__ = 'asistencias'
    id = db.Column(db.Integer, primary_key=True)
    semana_id = db.Column(db.Integer, db.ForeignKey('semanas.id'), nullable=False)
    dia = db.Column(db.String(10), nullable=False)
    tipo = db.Column(db.String(20), default='ninguno')
    hora_extra_inicio = db.Column(db.Time)
    hora_extra_fin = db.Column(db.Time)

class Pago(db.Model):
    __tablename__ = 'pagos'
    id = db.Column(db.Integer, primary_key=True)
    semana_id = db.Column(db.Integer, db.ForeignKey('semanas.id'), nullable=False)
    monto = db.Column(db.Numeric(14, 2), nullable=False)
    nota = db.Column(db.String(200))
    fecha = db.Column(db.Date, default=date.today)

class Retiro(db.Model):
    __tablename__ = 'retiros'
    id = db.Column(db.Integer, primary_key=True)
    obra_id = db.Column(db.Integer, db.ForeignKey('obras.id'), nullable=False)
    monto = db.Column(db.Numeric(14, 2), nullable=False)
    nota = db.Column(db.String(200))
    fecha = db.Column(db.Date, default=date.today)

class Foto(db.Model):
    __tablename__ = 'fotos'
    id = db.Column(db.Integer, primary_key=True)
    obra_id = db.Column(db.Integer, db.ForeignKey('obras.id'), nullable=False)
    filename = db.Column(db.String(200), nullable=False)
    nota = db.Column(db.String(200))
    fecha = db.Column(db.Date, default=date.today)

class Solicitud(db.Model):
    __tablename__ = 'solicitudes'
    id = db.Column(db.Integer, primary_key=True)
    contratista_id = db.Column(db.Integer, db.ForeignKey('usuarios.id'))
    trabajador_id  = db.Column(db.Integer, db.ForeignKey('trabajadores.id'))
    obra_id        = db.Column(db.Integer, db.ForeignKey('obras.id'))
    estado         = db.Column(db.String(20), default='pendiente')
    fecha          = db.Column(db.Date, default=date.today)
    jornal_dia     = db.Column(db.Numeric(12, 2))
    jornal_noche   = db.Column(db.Numeric(12, 2))
    rol            = db.Column(db.String(20))
    contratista = db.relationship('Usuario', backref='solicitudes')
    trabajador  = db.relationship('Trabajador', backref='solicitudes')
    obra        = db.relationship('Obra', backref='solicitudes')

class TrabajadorObra(db.Model):
    __tablename__ = 'trabajador_obras'
    __table_args__ = (
        db.Index(
            'uq_trabajador_obras_codigo_acceso_hash',
            'codigo_acceso_hash',
            unique=True
        ),
    )
    id = db.Column(db.Integer, primary_key=True)
    trabajador_id = db.Column(db.Integer, db.ForeignKey('trabajadores.id'))
    obra_id = db.Column(db.Integer, db.ForeignKey('obras.id'))
    activo = db.Column(db.Boolean, default=True)
    estado = db.Column(db.String(20), default='activa')
    jornal_dia = db.Column(db.Numeric(12, 2))
    jornal_noche = db.Column(db.Numeric(12, 2))
    rol = db.Column(db.String(20), default='ayuco')
    fecha_ingreso = db.Column(db.Date, default=date.today)
    codigo_acceso_hash = db.Column(db.String(64))
    trabajador = db.relationship('Trabajador', backref='trabajador_obras')
    obra = db.relationship('Obra', backref='trabajador_obras')

class Notificacion(db.Model):
    __tablename__ = 'notificaciones'
    id = db.Column(db.Integer, primary_key=True)
    contratista_id = db.Column(db.Integer, db.ForeignKey('usuarios.id'))
    trabajador_id = db.Column(db.Integer, db.ForeignKey('trabajadores.id'))
    obra_id = db.Column(db.Integer, db.ForeignKey('obras.id'))
    tipo = db.Column(db.String(50))
    leida = db.Column(db.Boolean, default=False)
    fecha = db.Column(db.Date, default=date.today)
    contratista = db.relationship('Usuario', backref='notificaciones')
    trabajador = db.relationship('Trabajador', backref='notificaciones')
    obra = db.relationship('Obra', backref='notificaciones')

class Mensaje(db.Model):
    __tablename__ = 'mensajes'
    id = db.Column(db.Integer, primary_key=True)
    remitente_tipo = db.Column(db.String(20), nullable=False)
    remitente_id = db.Column(db.Integer, nullable=False)
    destinatario_tipo = db.Column(db.String(20), nullable=False)
    destinatario_id = db.Column(db.Integer, nullable=False)
    contenido = db.Column(db.Text, nullable=False)
    leido = db.Column(db.Boolean, default=False)
    fecha = db.Column(db.DateTime, default=datetime.now)

class PushSubscription(db.Model):
    __tablename__ = 'push_subscriptions'
    id = db.Column(db.Integer, primary_key=True)
    endpoint = db.Column(db.String(2048), nullable=False, unique=True)
    actor_tipo = db.Column(db.String(20), nullable=False)
    actor_id = db.Column(db.Integer, nullable=False)
    p256dh = db.Column(db.String(256), nullable=False)
    auth = db.Column(db.String(128), nullable=False)

# ─────────────────────────────────────────
# FUNCIONES AUXILIARES
# ─────────────────────────────────────────
PORCENTAJE_BONO = 0
PORCENTAJE_BONO_HISTORICO = 10
CENTAVO = Decimal('0.01')
CERO_MONETARIO = Decimal('0.00')

def decimal_monto(valor):
    monto = Decimal(str(0 if valor is None else valor))
    if not monto.is_finite():
        raise InvalidOperation('El monto debe ser finito.')
    return monto.quantize(CENTAVO, rounding=ROUND_HALF_UP)

def decimal_porcentaje(valor):
    porcentaje = Decimal(str(0 if valor is None else valor))
    if not porcentaje.is_finite():
        raise InvalidOperation('El porcentaje debe ser finito.')
    return porcentaje.quantize(CENTAVO, rounding=ROUND_HALF_UP)

def duracion_turno_extra(inicio, fin):
    if inicio is None or fin is None:
        return 0
    inicio_minutos = inicio.hour * 60 + inicio.minute
    fin_minutos = fin.hour * 60 + fin.minute
    duracion = fin_minutos - inicio_minutos
    if duracion < 0:
        duracion += 24 * 60
    return duracion

def minutos_horas_extra(asistencia):
    inicio = asistencia.hora_extra_inicio
    fin = asistencia.hora_extra_fin
    duracion = duracion_turno_extra(inicio, fin)
    if duracion == 0 or duracion > 16 * 60:
        return 0
    inicio_minutos = inicio.hour * 60 + inicio.minute
    fin_minutos = inicio_minutos + duracion
    minutos_pagados = 0
    for desplazamiento in (-24 * 60, 0, 24 * 60):
        inicio_noche = 22 * 60 + desplazamiento
        fin_noche = 30 * 60 + desplazamiento
        minutos_pagados += max(
            0,
            min(fin_minutos, fin_noche) - max(inicio_minutos, inicio_noche)
        )
    return minutos_pagados

def pago_horas_extra(asistencia, jornal_dia):
    minutos = minutos_horas_extra(asistencia)
    return decimal_monto(
        Decimal(minutos) * decimal_monto(jornal_dia) / Decimal(8 * 60)
    )

def detalles_horas_extra(asistencias, jornal_dia):
    return {
        asistencia.dia: {
            'minutos': minutos_horas_extra(asistencia),
            'monto': pago_horas_extra(asistencia, jornal_dia)
        }
        for asistencia in asistencias
        if asistencia.hora_extra_inicio is not None
        and asistencia.hora_extra_fin is not None
    }

def total_jornal_semana(asistencias, jornal_dia, jornal_noche):
    jornal_dia = decimal_monto(jornal_dia)
    jornal_noche = decimal_monto(jornal_noche)
    medio_dia = decimal_monto(jornal_dia / Decimal(2))
    valores = {
        'completo': jornal_dia,
        'medio': medio_dia,
        'noche': jornal_noche,
        'medio_noche': medio_dia + jornal_noche,
        'completo_noche': jornal_dia + jornal_noche
    }
    total_regular = sum(
        (valores.get(asistencia.tipo, CERO_MONETARIO) for asistencia in asistencias),
        CERO_MONETARIO
    )
    total_extra = sum(
        (pago_horas_extra(asistencia, jornal_dia) for asistencia in asistencias),
        CERO_MONETARIO
    )
    return decimal_monto(total_regular + total_extra)

def calcular_saldo(semana, porcentaje_bono=None):
    t = semana.trabajador
    jornal_dia = semana.jornal_dia
    jornal_noche = semana.jornal_noche
    if jornal_dia is None or jornal_noche is None:
        asignacion = TrabajadorObra.query.filter_by(
            trabajador_id=t.id, obra_id=semana.obra_id
        ).order_by(TrabajadorObra.id.desc()).first()
        jornal_dia = jornal_dia if jornal_dia is not None else (
            asignacion.jornal_dia if asignacion and asignacion.jornal_dia is not None else t.jornal_dia
        )
        jornal_noche = jornal_noche if jornal_noche is not None else decimal_monto(
            decimal_monto(jornal_dia) / Decimal(2)
        )

    jornal_semana = total_jornal_semana(
        semana.asistencias, jornal_dia, jornal_noche
    )

    total_pagado = sum(
        (decimal_monto(pago.monto) for pago in semana.pagos),
        CERO_MONETARIO
    )
    saldo_base = decimal_monto(
        decimal_monto(semana.saldo_anterior) + jornal_semana - total_pagado
    )
    porcentaje = porcentaje_bono
    if porcentaje is None:
        porcentaje = semana.porcentaje_bono
    if porcentaje is None:
        porcentaje = PORCENTAJE_BONO_HISTORICO
    porcentaje = decimal_porcentaje(porcentaje)
    bono = decimal_monto(
        max(saldo_base, CERO_MONETARIO) * porcentaje / Decimal(100)
    )
    return decimal_monto(saldo_base + bono)

def allowed_file(filename):
    return '.' in filename and filename.rsplit('.', 1)[1].lower() in ALLOWED_EXTENSIONS

def formato_bs(valor):
    try:
        valor = decimal_monto(valor)
    except (InvalidOperation, TypeError, ValueError):
        return valor
    entero = int(valor)
    decimal = abs(valor - Decimal(entero))
    parte_entera = f"{entero:,}".replace(',', '.')
    if decimal:
        centavos = f"{int(decimal * 100):02d}"
        return f"{parte_entera},{centavos}"
    return parte_entera

def login_requerido():
    if not session.get('usuario_id'):
        return redirect(url_for('login'))
    if not db.session.get(Usuario, session['usuario_id']):
        session.clear()
        return redirect(url_for('login'))
    return None

def get_usuario_actual():
    return db.session.get(Usuario, session.get('usuario_id'))

def obra_propia(obra_id):
    return Obra.query.filter_by(
        id=obra_id, usuario_id=session.get('usuario_id')
    ).first_or_404()

def trabajador_asignado(obra_id, trabajador_id):
    obra_propia(obra_id)
    asociacion = TrabajadorObra.query.filter_by(
        trabajador_id=trabajador_id, obra_id=obra_id
    ).first()
    trabajador = Trabajador.query.filter_by(
        id=trabajador_id, obra_id=obra_id
    ).first()
    return asociacion or trabajador

def semana_autorizada(semana_id):
    semana = Semana.query.get_or_404(semana_id)
    if session.get('usuario_id'):
        obra_propia(semana.obra_id)
        if not trabajador_asignado(semana.obra_id, semana.trabajador_id):
            abort(404)
    else:
        asignacion = trabajador_asignacion_actual()
        if (
            not asignacion
            or session.get('trabajador_id') != semana.trabajador_id
            or asignacion.obra_id != semana.obra_id
        ):
            abort(404)
    return semana

def actor_puede_chatear(contratista_id, trabajador_id):
    if not (session.get('usuario_id') or session.get('trabajador_id')):
        return False
    return bool(
        TrabajadorObra.query.join(Obra).filter(
            TrabajadorObra.trabajador_id == trabajador_id,
            Obra.usuario_id == contratista_id
        ).first()
        or Trabajador.query.join(Obra).filter(
            Trabajador.id == trabajador_id,
            Obra.usuario_id == contratista_id
        ).first()
    )

def chat_autorizado(otro_tipo, otro_id):
    if session.get('usuario_id') and not session.get('trabajador_id'):
        return (
            otro_tipo == 'trabajador'
            and actor_puede_chatear(session['usuario_id'], otro_id)
        )
    if session.get('trabajador_id') and not session.get('usuario_id'):
        asignacion = trabajador_asignacion_actual()
        return (
            otro_tipo == 'contratista'
            and asignacion is not None
            and asignacion.obra.usuario_id == otro_id
        )
    return False

def sala_chat(contratista_id, trabajador_id):
    return f"chat_c{contratista_id}_t{trabajador_id}"

def datos_actor():
    if session.get('usuario_id') and not session.get('trabajador_id'):
        return 'contratista', session['usuario_id']
    if session.get('trabajador_id') and not session.get('usuario_id'):
        return 'trabajador', session['trabajador_id']
    return None, None

def web_push_configurado():
    return bool(
        current_app.config.get('VAPID_PUBLIC_KEY')
        and current_app.config.get('VAPID_PRIVATE_KEY')
        and current_app.config.get('VAPID_CLAIMS_EMAIL')
    )

def endpoint_push_permitido(endpoint):
    try:
        parsed = urllib.parse.urlsplit(endpoint)
        hostname = (parsed.hostname or '').lower()
        puerto_valido = parsed.port in (None, 443)
    except ValueError:
        return False

    return bool(
        parsed.scheme == 'https'
        and parsed.username is None
        and parsed.password is None
        and puerto_valido
        and parsed.path
        and (
            hostname == 'fcm.googleapis.com'
            or hostname == 'web.push.apple.com'
            or hostname.endswith('.push.apple.com')
            or hostname == 'push.services.mozilla.com'
            or hostname.endswith('.push.services.mozilla.com')
        )
    )

def validar_clave_push(valor, longitud):
    if not isinstance(valor, str) or not re.fullmatch(r'[A-Za-z0-9_-]+', valor):
        return False
    try:
        decodificada = base64.urlsafe_b64decode(
            valor + '=' * (-len(valor) % 4)
        )
    except (ValueError, base64.binascii.Error):
        return False
    return len(decodificada) == longitud

def enviar_push_suscripciones(suscripciones, payload, clave_privada, asunto):
    with app.app_context():
        for suscripcion in suscripciones:
            try:
                webpush(
                    subscription_info=suscripcion,
                    data=json.dumps(payload, ensure_ascii=False),
                    vapid_private_key=clave_privada.replace('\\n', '\n'),
                    vapid_claims={'sub': asunto},
                    ttl=86400,
                    timeout=5
                )
            except WebPushException as error:
                if error.status_code in {404, 410}:
                    caducada = PushSubscription.query.filter_by(
                        endpoint=suscripcion['endpoint']
                    ).first()
                    if caducada:
                        db.session.delete(caducada)
                        db.session.commit()
                else:
                    app.logger.warning(
                        'No se pudo enviar una notificación push (HTTP %s).',
                        error.status_code
                    )
            except RequestException as error:
                app.logger.error(
                    'No se pudo conectar al servicio push (%s).',
                    type(error).__name__
                )

def programar_push_mensaje(mensaje):
    if not web_push_configurado():
        return

    suscripciones = PushSubscription.query.filter_by(
        actor_tipo=mensaje.destinatario_tipo,
        actor_id=mensaje.destinatario_id
    ).all()
    if not suscripciones:
        return

    if mensaje.remitente_tipo == 'trabajador':
        remitente = db.session.get(Trabajador, mensaje.remitente_id)
        nombre = (
            f'{remitente.nombre} {remitente.apellido or ""}'.strip()
            if remitente else 'Trabajador'
        )
        url_chat = url_for(
            'chat_contratista',
            trabajador_id=mensaje.remitente_id
        )
    else:
        remitente = db.session.get(Usuario, mensaje.remitente_id)
        nombre = remitente.usuario if remitente else 'Contratista'
        url_chat = url_for(
            'chat_trabajador',
            usuario_id=mensaje.remitente_id
        )

    mensajes_pendientes = Mensaje.query.filter_by(
        remitente_tipo=mensaje.remitente_tipo,
        remitente_id=mensaje.remitente_id,
        destinatario_tipo=mensaje.destinatario_tipo,
        destinatario_id=mensaje.destinatario_id,
        leido=False
    ).count()
    actor_tipo = mensaje.destinatario_tipo
    actor_id = mensaje.destinatario_id
    tag = (
        f'miobra-chat-{actor_tipo}-{actor_id}-'
        f'{mensaje.remitente_tipo}-{mensaje.remitente_id}'
    )
    payload = {
        'title': f'Nuevo mensaje de {nombre}',
        'body': mensaje.contenido[:160] + (
            f' ({mensajes_pendientes} mensajes sin leer)'
            if mensajes_pendientes > 1 else ''
        ),
        'url': url_chat,
        'tag': tag
    }
    subscription_info = [{
        'endpoint': suscripcion.endpoint,
        'keys': {
            'p256dh': suscripcion.p256dh,
            'auth': suscripcion.auth
        }
    } for suscripcion in suscripciones]
    socketio.start_background_task(
        enviar_push_suscripciones,
        subscription_info,
        payload,
        current_app.config['VAPID_PRIVATE_KEY'],
        current_app.config['VAPID_CLAIMS_EMAIL']
    )

def trabajador_asignacion_actual():
    trabajador_id = session.get('trabajador_id')
    asignacion_id = session.get('trabajador_obra_id')
    if not trabajador_id or not asignacion_id:
        return None
    asignacion = TrabajadorObra.query.filter_by(
        id=asignacion_id, trabajador_id=trabajador_id
    ).first()
    if (
        not asignacion
        or asignacion.estado not in {'activa', 'archivada'}
        or not asignacion.obra
        or not asignacion.obra.activa
    ):
        return None
    return asignacion

def hash_codigo_acceso(codigo):
    return hashlib.sha256(codigo.strip().upper().encode('utf-8')).hexdigest()

def generar_codigo_acceso():
    alfabeto = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789'
    return ''.join(secrets.choice(alfabeto) for _ in range(16))

def jornal_para_obra(obra_id, trabajador):
    asignacion = TrabajadorObra.query.filter_by(
        trabajador_id=trabajador.id, obra_id=obra_id
    ).order_by(TrabajadorObra.id.desc()).first()
    if asignacion:
        jornal_dia = decimal_monto(
            asignacion.jornal_dia
            if asignacion.jornal_dia is not None
            else trabajador.jornal_dia
        )
    else:
        jornal_dia = decimal_monto(trabajador.jornal_dia)
    return jornal_dia, decimal_monto(jornal_dia / Decimal(2))

def nueva_semana(trabajador_id, obra_id, fecha_inicio, saldo_anterior):
    trabajador = Trabajador.query.get_or_404(trabajador_id)
    jornal_dia, jornal_noche = jornal_para_obra(obra_id, trabajador)
    return Semana(
        trabajador_id=trabajador_id,
        obra_id=obra_id,
        fecha_inicio=fecha_inicio,
        saldo_anterior=saldo_anterior,
        jornal_dia=jornal_dia,
        jornal_noche=jornal_noche,
        porcentaje_bono=PORCENTAJE_BONO
    )

# ─────────────────────────────────────────
# CONTEXT PROCESSOR
# ─────────────────────────────────────────
@app.context_processor
def utilidades():
    actor_tipo, actor_id = datos_actor()
    mensajes_no_leidos = 0
    if actor_tipo:
        mensajes_no_leidos = Mensaje.query.filter_by(
            destinatario_tipo=actor_tipo,
            destinatario_id=actor_id,
            leido=False
        ).count()

    return dict(
        timedelta=timedelta,
        calcular_saldo=calcular_saldo,
        session=session,
        mensajes_no_leidos=mensajes_no_leidos,
        today=date.today,
        bs=formato_bs,
        public_base_url=app.config['PUBLIC_BASE_URL'],
        google_site_verification=app.config['GOOGLE_SITE_VERIFICATION']
    )

# ─────────────────────────────────────────
# LOGIN Y REGISTRO CONTRATISTA
# ─────────────────────────────────────────
@app.route('/login', methods=['GET', 'POST'])
def login():
    if session.get('usuario_id'):
        return redirect(url_for('contratista'))
    error = None
    if request.method == 'POST':
        usuario  = request.form['usuario'].strip()
        password = request.form['password']
        u = Usuario.query.filter_by(usuario=usuario).first()
        if u and check_password_hash(u.password, password):
            session.clear()
            session['usuario_id']     = u.id
            session['usuario_nombre'] = u.usuario
            session['foto_perfil']    = u.foto_perfil or ''
            return redirect(url_for('contratista'))
        else:
            error = 'Usuario o contraseña incorrectos'
    return render_template(
        'login.html',
        error=error,
        registro_habilitado=registro_contratista_disponible()
    )

@app.route('/recuperar-contratista', methods=['GET', 'POST'])
def recuperar_contratista():
    error = None
    if request.method == 'POST':
        usuario = request.form['usuario'].strip()
        u = Usuario.query.filter_by(usuario=usuario).first()
        if u and u.email:
            session.pop('reset_verificado', None)
            codigo = str(secrets.randbelow(900000) + 100000)
            u.codigo_reset = codigo
            u.codigo_reset_expira = datetime.now() + timedelta(minutes=15)
            db.session.commit()
            enviar_codigo_email(u.email, codigo)
            session['reset_tipo'] = 'contratista'
            session['reset_id'] = u.id
            return redirect(url_for('verificar_codigo'))
        else:
            error = 'Usuario no encontrado o sin correo registrado'
    return render_template('recuperar.html', error=error, tipo='contratista')

@app.route('/verificar-codigo', methods=['GET', 'POST'])
def verificar_codigo():
    if (
        not session.get('reset_id')
        or session.get('reset_tipo') != 'contratista'
    ):
        return redirect(url_for('login'))
    error = None
    if request.method == 'POST':
        codigo = request.form['codigo'].strip()
        u = Usuario.query.get(session['reset_id'])
        if u and u.codigo_reset == codigo and u.codigo_reset_expira and datetime.now() < u.codigo_reset_expira:
            session['reset_verificado'] = True
            return redirect(url_for('nueva_contrasena'))
        else:
            error = 'Código incorrecto o vencido'
    return render_template('verificar_codigo.html', error=error)

@app.route('/nueva-contrasena', methods=['GET', 'POST'])
def nueva_contrasena():
    if (
        not session.get('reset_id')
        or not session.get('reset_verificado')
        or session.get('reset_tipo') != 'contratista'
    ):
        return redirect(url_for('login'))
    error = None
    if request.method == 'POST':
        password = request.form['password']
        confirmar = request.form['confirmar']
        if password != confirmar:
            error = 'Las contraseñas no coinciden'
        elif len(password) < 8:
            error = 'La contraseña debe tener al menos 8 caracteres'
        else:
            u = Usuario.query.get(session['reset_id'])
            if not u:
                abort(404)
            u.password = generate_password_hash(password)
            u.codigo_reset = None
            u.codigo_reset_expira = None
            db.session.commit()
            session.pop('reset_tipo', None)
            session.pop('reset_id', None)
            session.pop('reset_verificado', None)
            return redirect(url_for('login'))
    return render_template('nueva_contrasena.html', error=error)

@app.route('/registro', methods=['GET', 'POST'])
def registro():
    if session.get('usuario_id'):
        return redirect(url_for('contratista'))
    if not app.config['ENABLE_CONTRACTOR_REGISTRATION']:
        return render_template(
            'registro.html',
            error='El registro de contratistas está cerrado. Contacta al administrador.',
            registro_habilitado=False
        ), 403
    if not registro_contratista_disponible():
        return render_template(
            'registro.html',
            error='El registro seguro aún no está configurado. Inténtalo más tarde.',
            registro_habilitado=False
        ), 503
    if request.method == 'GET':
        return render_template(
            'registro.html',
            registro_habilitado=True,
            turnstile_site_key=app.config['TURNSTILE_SITE_KEY']
        )

    if request.form.get('website', '').strip():
        return render_template(
            'registro.html',
            error='No se pudo completar el registro. Revisa los datos e inténtalo nuevamente.',
            registro_habilitado=True,
            turnstile_site_key=app.config['TURNSTILE_SITE_KEY']
        )
    if not verificar_turnstile(request.form.get('cf-turnstile-response', '')):
        return render_template(
            'registro.html',
            error='No se pudo validar la protección anti-spam. Inténtalo nuevamente.',
            registro_habilitado=True,
            turnstile_site_key=app.config['TURNSTILE_SITE_KEY']
        ), 400

    usuario = request.form.get('usuario', '').strip().lower()
    email = request.form.get('email', '').strip().lower()
    password = request.form.get('password', '')
    confirmar = request.form.get('confirmar', '')
    nombre_completo = request.form.get('nombre_completo', '').strip()
    apellido = request.form.get('apellido', '').strip()
    telefono = request.form.get('telefono', '').strip()

    error = None
    if not re.fullmatch(r'[a-z0-9._-]{3,32}', usuario):
        error = 'El usuario debe tener entre 3 y 32 caracteres: letras, números, punto, guion o guion bajo.'
    elif len(email) > 120 or not re.fullmatch(r'[^@\s]+@[^@\s]+\.[^@\s]+', email):
        error = 'Ingresa un correo electrónico válido.'
    elif not nombre_completo or len(nombre_completo) > 100:
        error = 'Ingresa tu nombre (máximo 100 caracteres).'
    elif not apellido or len(apellido) > 100:
        error = 'Ingresa tu apellido (máximo 100 caracteres).'
    elif len(telefono) > 20:
        error = 'El teléfono no puede superar los 20 caracteres.'
    elif len(password) < 8 or len(password) > 128:
        error = 'La contraseña debe tener entre 8 y 128 caracteres.'
    elif password != confirmar:
        error = 'Las contraseñas no coinciden.'

    if error:
        return render_template(
            'registro.html',
            error=error,
            registro_habilitado=True,
            turnstile_site_key=app.config['TURNSTILE_SITE_KEY']
        ), 400

    ahora = datetime.now()
    RegistroContratistaPendiente.query.filter(
        RegistroContratistaPendiente.expira_en <= ahora
    ).delete(synchronize_session=False)
    if (
        Usuario.query.filter(db.func.lower(Usuario.usuario) == usuario).first()
        or Usuario.query.filter(db.func.lower(Usuario.email) == email).first()
    ):
        db.session.commit()
        return render_template(
            'registro.html',
            error='No se pudo iniciar el registro. Revisa el usuario y el correo, o intenta recuperar tu cuenta.',
            registro_habilitado=True,
            turnstile_site_key=app.config['TURNSTILE_SITE_KEY']
        ), 400

    pendiente = RegistroContratistaPendiente.query.filter(
        db.or_(
            RegistroContratistaPendiente.usuario == usuario,
            RegistroContratistaPendiente.email == email
        )
    ).first()
    if pendiente:
        db.session.commit()
        session['registro_pendiente_id'] = pendiente.id
        return redirect(url_for('verificar_registro'))

    codigo = f"{secrets.randbelow(1_000_000):06d}"
    pendiente = RegistroContratistaPendiente(
        usuario=usuario,
        email=email,
        password_hash=generate_password_hash(password),
        nombre_completo=nombre_completo,
        apellido=apellido,
        telefono=telefono or None,
        codigo_hash=hash_codigo_registro(email, codigo),
        expira_en=ahora + timedelta(minutes=15),
        ultimo_envio=ahora
    )
    db.session.add(pendiente)
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        return render_template(
            'registro.html',
            error='No se pudo iniciar el registro. Revisa el usuario y el correo, o intenta nuevamente.',
            registro_habilitado=True,
            turnstile_site_key=app.config['TURNSTILE_SITE_KEY']
        ), 400

    try:
        enviar_codigo_registro(email, codigo)
    except (OSError, RuntimeError, smtplib.SMTPException):
        current_app.logger.exception("No se pudo enviar el código de registro")
        db.session.delete(pendiente)
        db.session.commit()
        return render_template(
            'registro.html',
            error='No se pudo enviar el código de verificación. Inténtalo más tarde.',
            registro_habilitado=True,
            turnstile_site_key=app.config['TURNSTILE_SITE_KEY']
        ), 503

    session['registro_pendiente_id'] = pendiente.id
    return redirect(url_for('verificar_registro'))

@app.route('/verificar-registro', methods=['GET', 'POST'])
def verificar_registro():
    if not registro_contratista_disponible():
        session.pop('registro_pendiente_id', None)
        return redirect(url_for('login'))

    pendiente_id = session.get('registro_pendiente_id')
    pendiente = db.session.get(RegistroContratistaPendiente, pendiente_id)
    if not pendiente:
        session.pop('registro_pendiente_id', None)
        return redirect(url_for('registro'))

    ahora = datetime.now()
    if ahora >= pendiente.expira_en:
        db.session.delete(pendiente)
        db.session.commit()
        session.pop('registro_pendiente_id', None)
        return redirect(url_for('registro'))

    error = None
    if request.method == 'POST':
        codigo = request.form.get('codigo', '').strip()
        codigo_valido = (
            re.fullmatch(r'\d{6}', codigo)
            and hmac.compare_digest(
                pendiente.codigo_hash,
                hash_codigo_registro(pendiente.email, codigo)
            )
        )
        if not codigo_valido:
            pendiente.intentos += 1
            if pendiente.intentos >= 5:
                db.session.delete(pendiente)
                db.session.commit()
                session.pop('registro_pendiente_id', None)
                return render_template(
                    'verificar_registro.html',
                    error='Se alcanzó el máximo de intentos. Inicia el registro nuevamente.',
                    registro_habilitado=False
                ), 429
            db.session.commit()
            error = 'El código es incorrecto. Revisa el correo e inténtalo nuevamente.'
        elif (
            Usuario.query.filter(
                db.func.lower(Usuario.usuario) == pendiente.usuario
            ).first()
            or Usuario.query.filter(
                db.func.lower(Usuario.email) == pendiente.email
            ).first()
        ):
            db.session.delete(pendiente)
            db.session.commit()
            session.pop('registro_pendiente_id', None)
            return redirect(url_for('login'))
        else:
            usuario = Usuario(
                usuario=pendiente.usuario,
                email=pendiente.email,
                password=pendiente.password_hash,
                nombre_completo=pendiente.nombre_completo,
                apellido=pendiente.apellido,
                telefono=pendiente.telefono
            )
            db.session.add(usuario)
            db.session.delete(pendiente)
            try:
                db.session.commit()
            except IntegrityError:
                db.session.rollback()
                pendiente = db.session.get(
                    RegistroContratistaPendiente,
                    pendiente_id
                )
                if pendiente:
                    db.session.delete(pendiente)
                    db.session.commit()
                session.pop('registro_pendiente_id', None)
                return redirect(url_for('login'))

            session.clear()
            session['usuario_id'] = usuario.id
            session['usuario_nombre'] = usuario.usuario
            session['foto_perfil'] = usuario.foto_perfil or ''
            return redirect(url_for('contratista'))

    return render_template(
        'verificar_registro.html',
        error=error,
        registro_habilitado=True,
        turnstile_site_key=app.config['TURNSTILE_SITE_KEY']
    )

@app.route('/reenviar-codigo-registro', methods=['POST'])
def reenviar_codigo_registro():
    if not registro_contratista_disponible():
        return redirect(url_for('login'))

    pendiente = db.session.get(
        RegistroContratistaPendiente,
        session.get('registro_pendiente_id')
    )
    if not pendiente or datetime.now() >= pendiente.expira_en:
        session.pop('registro_pendiente_id', None)
        return redirect(url_for('registro'))

    if not verificar_turnstile(request.form.get('cf-turnstile-response', '')):
        return render_template(
            'verificar_registro.html',
            error='No se pudo validar la protección anti-spam. Inténtalo nuevamente.',
            registro_habilitado=True,
            turnstile_site_key=app.config['TURNSTILE_SITE_KEY']
        ), 400
    if pendiente.cantidad_envios >= 3:
        return render_template(
            'verificar_registro.html',
            error='Ya se alcanzó el máximo de envíos. Inicia el registro nuevamente más tarde.',
            registro_habilitado=True,
            turnstile_site_key=app.config['TURNSTILE_SITE_KEY']
        ), 429
    if datetime.now() - pendiente.ultimo_envio < timedelta(seconds=60):
        return render_template(
            'verificar_registro.html',
            error='Espera un minuto antes de solicitar otro código.',
            registro_habilitado=True,
            turnstile_site_key=app.config['TURNSTILE_SITE_KEY']
        ), 429

    codigo = f"{secrets.randbelow(1_000_000):06d}"
    try:
        enviar_codigo_registro(pendiente.email, codigo)
    except (OSError, RuntimeError, smtplib.SMTPException):
        current_app.logger.exception("No se pudo reenviar el código de registro")
        return render_template(
            'verificar_registro.html',
            error='No se pudo enviar el código. Inténtalo más tarde.',
            registro_habilitado=True,
            turnstile_site_key=app.config['TURNSTILE_SITE_KEY']
        ), 503

    pendiente.codigo_hash = hash_codigo_registro(pendiente.email, codigo)
    pendiente.expira_en = datetime.now() + timedelta(minutes=15)
    pendiente.ultimo_envio = datetime.now()
    pendiente.cantidad_envios += 1
    pendiente.intentos = 0
    db.session.commit()
    return render_template(
        'verificar_registro.html',
        mensaje='Enviamos un nuevo código a tu correo.',
        registro_habilitado=True,
        turnstile_site_key=app.config['TURNSTILE_SITE_KEY']
    )

@app.route('/logout', methods=['POST'])
def logout():
    session.clear()
    return redirect(url_for('index'))

# ─────────────────────────────────────────
# ACCESO TRABAJADOR POR CÓDIGO
# ─────────────────────────────────────────
@app.route('/trabajador/login', methods=['GET', 'POST'])
def trabajador_login():
    if session.get('trabajador_id'):
        return redirect(url_for('trabajador_inicio'))
    error = None
    if request.method == 'POST':
        obra_nombre = request.form.get('obra', '').strip()
        codigo = request.form.get('codigo', '').strip()
        if obra_nombre and codigo:
            asignacion = TrabajadorObra.query.join(Obra).join(Trabajador).filter(
                db.func.lower(db.func.trim(Obra.nombre)) == obra_nombre.lower(),
                TrabajadorObra.codigo_acceso_hash == hash_codigo_acceso(codigo),
                TrabajadorObra.estado.in_(['activa', 'archivada']),
                Obra.activa.is_(True),
                Trabajador.activo.is_(True)
            ).first()
            if asignacion:
                session.clear()
                session['trabajador_id'] = asignacion.trabajador_id
                session['trabajador_obra_id'] = asignacion.id
                session['trabajador_nombre'] = (
                    f"{asignacion.trabajador.nombre} "
                    f"{asignacion.trabajador.apellido or ''}"
                ).strip()
                session['trabajador_foto'] = asignacion.trabajador.foto_perfil or ''
                return redirect(url_for('trabajador_inicio'))
            error = 'Nombre de obra o código incorrectos.'
        else:
            error = 'Ingresa el nombre de la obra y el código de acceso.'
    return render_template('trabajador_login.html', error=error)

@app.route('/trabajador/registro', methods=['GET', 'POST'])
def trabajador_registro():
    return redirect(url_for('trabajador_login'))

@app.route('/trabajador/logout', methods=['POST'])
def trabajador_logout():
    session.clear()
    return redirect(url_for('index'))

# ─────────────────────────────────────────
# RUTAS PRINCIPALES
# ─────────────────────────────────────────
@app.route('/sw.js')
def service_worker():
    response = app.send_static_file('sw.js')
    response.headers['Service-Worker-Allowed'] = '/'
    response.headers['Cache-Control'] = 'no-cache'
    return response

@app.route('/')
def index():
    if session.get('usuario_id'):
        return redirect(url_for('contratista'))
    if session.get('trabajador_id'):
        return redirect(url_for('trabajador_inicio'))
    return render_template('index.html')

@app.route('/robots.txt')
def robots_txt():
    base_url = app.config['PUBLIC_BASE_URL']
    contenido = (
        "User-agent: *\n"
        "Allow: /\n"
        "Disallow: /contratista\n"
        "Disallow: /obra/\n"
        "Disallow: /perfil\n"
        "Disallow: /chats\n"
        "Disallow: /api/\n"
        "Disallow: /trabajador/inicio\n"
        "Disallow: /trabajador/perfil\n"
        "Disallow: /mi-semana/\n"
        f"Sitemap: {base_url}/sitemap.xml\n"
    )
    return make_response(contenido, 200, {'Content-Type': 'text/plain; charset=utf-8'})

@app.route('/sitemap.xml')
def sitemap_xml():
    url = escape_xml(f"{app.config['PUBLIC_BASE_URL']}/")
    contenido = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        f'<url><loc>{url}</loc></url>'
        '</urlset>'
    )
    return make_response(
        contenido,
        200,
        {'Content-Type': 'application/xml; charset=utf-8'}
    )

@app.route('/trabajador/inicio')
def trabajador_inicio():
    if not session.get('trabajador_id'):
        return redirect(url_for('trabajador_login'))
    t = Trabajador.query.get_or_404(session['trabajador_id'])

    asignacion = trabajador_asignacion_actual()
    if not asignacion:
        session.clear()
        return redirect(url_for('trabajador_login'))
    obras = [asignacion.obra] if asignacion.estado == 'activa' else []
    obras_archivadas_raw = [asignacion] if asignacion.estado == 'archivada' else []
    obras_archivadas = []
    for to in obras_archivadas_raw:
        semanas_obra = Semana.query.filter_by(
            trabajador_id=t.id, obra_id=to.obra_id
        ).all()
        deuda = sum(calcular_saldo(s) for s in semanas_obra)
        obras_archivadas.append({'to': to, 'deuda': round(deuda, 2)})

    solicitudes = Solicitud.query.filter_by(trabajador_id=t.id, estado='pendiente').all()
    return render_template('trabajador_inicio.html',
        t=t, obras=obras, obras_archivadas=obras_archivadas, solicitudes=solicitudes
    )

@app.route('/solicitud/<int:solicitud_id>/revisar')
def revisar_solicitud(solicitud_id):
    if not session.get('trabajador_id'):
        return redirect(url_for('trabajador_login'))
    solicitud = Solicitud.query.filter_by(
        id=solicitud_id,
        trabajador_id=session['trabajador_id'],
        estado='pendiente'
    ).first_or_404()
    if not solicitud.obra or solicitud.obra.usuario_id != solicitud.contratista_id:
        abort(404)
    trab_id = session['trabajador_id']
    asignacion_actual = trabajador_asignacion_actual()
    obra_activa = (
        asignacion_actual
        if asignacion_actual and asignacion_actual.estado == 'activa'
        else None
    )
    deuda = 0
    if obra_activa:
        semanas_obra = Semana.query.filter_by(
            trabajador_id=trab_id, obra_id=obra_activa.obra_id
        ).all()
        deuda = sum(calcular_saldo(s) for s in semanas_obra)
    return render_template('revisar_solicitud.html',
        solicitud=solicitud,
        obra_activa=obra_activa,
        deuda=round(deuda, 2)
    )

@app.route('/solicitud/<int:solicitud_id>/responder', methods=['POST'])
def responder_solicitud(solicitud_id):
    if not session.get('trabajador_id'):
        return redirect(url_for('trabajador_login'))
    solicitud = Solicitud.query.filter_by(
        id=solicitud_id,
        trabajador_id=session['trabajador_id'],
        estado='pendiente'
    ).with_for_update().first_or_404()
    if not solicitud.obra or solicitud.obra.usuario_id != solicitud.contratista_id:
        abort(404)
    trab_id = session['trabajador_id']
    accion = request.form.get('accion')

    if accion == 'rechazar':
        solicitud.estado = 'rechazada'
        db.session.commit()
        return redirect(url_for('trabajador_inicio'))
    if accion != 'aceptar':
        abort(400)

    asignacion_actual = trabajador_asignacion_actual()
    obra_activa = (
        asignacion_actual
        if asignacion_actual and asignacion_actual.estado == 'activa'
        else None
    )

    if obra_activa:
        accion_obra = request.form.get('accion_obra')
        semanas_obra = Semana.query.filter_by(
            trabajador_id=trab_id, obra_id=obra_activa.obra_id
        ).all()
        deuda = sum(calcular_saldo(s) for s in semanas_obra)

        if accion_obra == 'salir' and deuda == 0:
            obra_activa.estado = 'salida'
        else:
            obra_activa.estado = 'archivada'
        obra_activa.activo = False
        db.session.flush()

        # Notificar al contratista
        obra_anterior = Obra.query.get(obra_activa.obra_id)
        if obra_anterior:
            tipo_notif = f"salida_con_deuda:{round(deuda,2)}" if deuda > 0 else "salida_sin_deuda"
            notif = Notificacion(
                contratista_id=obra_anterior.usuario_id,
                trabajador_id=trab_id,
                obra_id=obra_activa.obra_id,
                tipo=tipo_notif
            )
            db.session.add(notif)

    # Aceptar la nueva solicitud
    solicitud.estado = 'aceptada'
    t = Trabajador.query.get_or_404(trab_id)

    to_existente = TrabajadorObra.query.filter_by(
        trabajador_id=trab_id, obra_id=solicitud.obra_id
    ).first()

    if to_existente:
        to_existente.activo = True
        to_existente.estado = 'activa'
        to_existente.codigo_acceso_hash = None
        to_existente.jornal_dia = (
            solicitud.jornal_dia if solicitud.jornal_dia is not None else t.jornal_dia
        )
        to_existente.jornal_noche = decimal_monto(
            decimal_monto(to_existente.jornal_dia) / Decimal(2)
        )
        to_existente.rol = solicitud.rol or t.rol
    else:
        nuevo = TrabajadorObra(
            trabajador_id=trab_id,
            obra_id=solicitud.obra_id,
            estado='activa',
            activo=True,
            jornal_dia=(
                solicitud.jornal_dia if solicitud.jornal_dia is not None else t.jornal_dia
            ),
            jornal_noche=decimal_monto(
                decimal_monto(
                    solicitud.jornal_dia
                    if solicitud.jornal_dia is not None
                    else t.jornal_dia
                ) / Decimal(2)
            ),
            rol=solicitud.rol or t.rol
        )
        db.session.add(nuevo)

    db.session.flush()
    nueva_asignacion = TrabajadorObra.query.filter_by(
        trabajador_id=trab_id, obra_id=solicitud.obra_id
    ).first()
    db.session.commit()
    if nueva_asignacion:
        session['trabajador_obra_id'] = nueva_asignacion.id
    return redirect(url_for('trabajador_inicio'))

@app.route('/trabajador/mis-archivadas')
def trabajador_mis_archivadas():
    if not session.get('trabajador_id'):
        return redirect(url_for('trabajador_login'))
    t = Trabajador.query.get_or_404(session['trabajador_id'])
    asignacion = trabajador_asignacion_actual()
    obras_archivadas_raw = (
        [asignacion]
        if asignacion and asignacion.estado == 'archivada'
        else []
    )
    obras_archivadas = []
    for to in obras_archivadas_raw:
        semanas_obra = Semana.query.filter_by(
            trabajador_id=t.id, obra_id=to.obra_id
        ).all()
        deuda = sum(calcular_saldo(s) for s in semanas_obra)
        obras_archivadas.append({'to': to, 'deuda': round(deuda, 2)})
    return render_template('trabajador_archivadas.html', t=t, obras_archivadas=obras_archivadas)

@app.route('/trabajador/salir-obra/<int:obra_id>', methods=['POST'])
def salir_obra(obra_id):
    if not session.get('trabajador_id'):
        return redirect(url_for('trabajador_login'))
    trab_id = session['trabajador_id']
    to = trabajador_asignacion_actual()
    if not to or to.obra_id != obra_id or to.estado != 'activa':
        abort(404)
    if to:
        semanas_obra = Semana.query.filter_by(
            trabajador_id=trab_id, obra_id=obra_id
        ).all()
        deuda = sum(calcular_saldo(s) for s in semanas_obra)
        if deuda > 0:
            to.estado = 'archivada'
        else:
            to.estado = 'salida'
        to.activo = False

        # Notificar al contratista
        obra = Obra.query.get(obra_id)
        if obra:
            tipo_notif = f"salida_con_deuda:{round(deuda,2)}" if deuda > 0 else "salida_sin_deuda"
            notif = Notificacion(
                contratista_id=obra.usuario_id,
                trabajador_id=trab_id,
                obra_id=obra_id,
                tipo=tipo_notif
            )
            db.session.add(notif)

        db.session.commit()
    return redirect(url_for('trabajador_inicio'))

@app.route('/contratista')
def contratista():
    redir = login_requerido()
    if redir: return redir
    usuario = get_usuario_actual()
    obras = Obra.query.filter_by(usuario_id=usuario.id, activa=True).all()
    return render_template('contratista.html', obras=obras, usuario=usuario)

# ─────────────────────────────────────────
# RUTAS CONTRATISTA
# ─────────────────────────────────────────
@app.route('/obra/nueva', methods=['GET', 'POST'])
def nueva_obra():
    redir = login_requerido()
    if redir: return redir
    if request.method == 'POST':
        usuario = get_usuario_actual()
        nombre = request.form.get('nombre', '').strip()
        descripcion = request.form.get('descripcion', '').strip()
        fecha_inicio_texto = request.form.get(
            'fecha_inicio',
            date.today().isoformat()
        ).strip()
        try:
            presupuesto = decimal_monto(request.form.get('presupuesto') or 0)
            fecha_inicio = date.fromisoformat(fecha_inicio_texto)
        except (InvalidOperation, TypeError, ValueError):
            abort(400)
        if (
            not nombre
            or len(nombre) > 100
            or len(descripcion) > 200
            or presupuesto < CERO_MONETARIO
            or fecha_inicio > date.today()
        ):
            abort(400)
        obra = Obra(
            nombre=nombre,
            descripcion=descripcion,
            presupuesto_total=presupuesto,
            fecha_inicio=fecha_inicio,
            usuario_id=usuario.id
        )
        db.session.add(obra)
        db.session.commit()
        return redirect(url_for('contratista'))
    return render_template(
        'nueva_obra.html',
        fecha_hoy=date.today().isoformat()
    )

@app.route('/obra/<int:obra_id>')
def ver_obra(obra_id):
    redir = login_requerido()
    if redir: return redir
    obra = Obra.query.get_or_404(obra_id)
    if obra.usuario_id != session.get('usuario_id'):
        return redirect(url_for('contratista'))

    trabajador_obras = TrabajadorObra.query.filter_by(obra_id=obra_id, activo=True, estado='activa').all()
    ids_intermedia   = [to.trabajador_id for to in trabajador_obras]

    trabajadores_directos = Trabajador.query.filter_by(obra_id=obra_id, activo=True).all()
    ids_directos = [t.id for t in trabajadores_directos]

    todos_ids    = list(set(ids_intermedia + ids_directos))
    trabajadores = Trabajador.query.filter(
        Trabajador.id.in_(todos_ids),
        Trabajador.activo == True
    ).all() if todos_ids else []

    hoy    = date.today()
    lunes_actual = hoy - timedelta(days=hoy.weekday())
    lunes_creacion = obra.fecha_inicio - timedelta(days=obra.fecha_inicio.weekday())

    semana_offset = request.args.get('semana_offset', 0, type=int)

    # Límites: no antes de la semana de creación, no después de la semana actual
    offset_minimo = (lunes_creacion - lunes_actual).days // 7
    offset_maximo = 0
    semana_offset = max(offset_minimo, min(offset_maximo, semana_offset))

    lunes  = lunes_actual + timedelta(weeks=semana_offset)
    sabado = lunes + timedelta(days=5)
    es_semana_actual = (semana_offset == 0)
    puede_retroceder = semana_offset > offset_minimo
    puede_avanzar = semana_offset < offset_maximo

    total_retiros    = sum(r.monto for r in obra.retiros)
    saldo_disponible = obra.presupuesto_total - total_retiros
    porcentaje_gastado = round((total_retiros / obra.presupuesto_total * 100), 1) if obra.presupuesto_total else 0

    resumen_trabajadores = []
    total_semana_actual  = 0
    total_deuda_general  = 0
    saldo_maestros       = 0
    saldo_ayucos         = 0

    for t in trabajadores:
        semana_actual = Semana.query.filter_by(
            trabajador_id=t.id, obra_id=obra_id, fecha_inicio=lunes
        ).first()
        saldo_semana  = calcular_saldo(semana_actual) if semana_actual else 0
        total_semana_actual += max(saldo_semana, 0)
        semanas_obra = Semana.query.filter_by(trabajador_id=t.id, obra_id=obra_id).all()
        deuda_total = sum(calcular_saldo(s) for s in semanas_obra)
        total_deuda_general += max(deuda_total, 0)
        resumen_trabajadores.append({
            'trabajador':   t,
            'saldo_semana': round(saldo_semana, 2),
            'deuda_total':  round(deuda_total, 2),
            'semanas': sorted(semanas_obra, key=lambda s: s.fecha_inicio, reverse=True)
        })
        if t.rol == 'maestro':
            saldo_maestros += max(saldo_semana, 0)
        elif t.rol == 'ayuco':
            saldo_ayucos += max(saldo_semana, 0)

    notificaciones = Notificacion.query.filter_by(obra_id=obra_id, leida=False).all()

    return render_template('obra.html',
        obra=obra,
        resumen_trabajadores=resumen_trabajadores,
        total_retiros=total_retiros,
        saldo_disponible=saldo_disponible,
        porcentaje_gastado=porcentaje_gastado,
        total_semana_actual=round(total_semana_actual, 2),
        total_deuda_general=round(total_deuda_general, 2),
        saldo_maestros=round(saldo_maestros, 2),
        saldo_ayucos=round(saldo_ayucos, 2),
        lunes=lunes,
        sabado=sabado,
        semana_offset=semana_offset,
        es_semana_actual=es_semana_actual,
        puede_retroceder=puede_retroceder,
        puede_avanzar=puede_avanzar,
        notificaciones=notificaciones
    )

@app.route('/obra/<int:obra_id>/trabajador/nuevo', methods=['GET', 'POST'])
def nuevo_trabajador(obra_id):
    redir = login_requerido()
    if redir: return redir
    obra = obra_propia(obra_id)
    error = None
    if request.method == 'POST':
        nombre = request.form.get('nombre', '').strip()
        apellido = request.form.get('apellido', '').strip()
        rol = request.form.get('rol', 'ayuco')
        try:
            jornal_dia = decimal_monto(request.form.get('jornal_dia', ''))
            jornal_noche = decimal_monto(jornal_dia / Decimal(2))
        except (InvalidOperation, TypeError, ValueError):
            error = 'Ingresa jornales válidos.'
        else:
            if not nombre:
                error = 'El nombre es obligatorio.'
            elif rol not in {'maestro', 'ayuco'}:
                error = 'El rol seleccionado no es válido.'
            elif min(jornal_dia, jornal_noche) < CERO_MONETARIO:
                error = 'Los jornales deben ser montos válidos y no negativos.'
        if not error:
            codigo = generar_codigo_acceso()
            trabajador = Trabajador(
                nombre=nombre,
                apellido=apellido,
                telefono=request.form.get('telefono', '').strip() or None,
                rol=rol,
                jornal_dia=jornal_dia,
                jornal_noche=jornal_noche,
                obra_id=obra.id
            )
            db.session.add(trabajador)
            db.session.flush()
            db.session.add(TrabajadorObra(
                trabajador_id=trabajador.id,
                obra_id=obra.id,
                jornal_dia=jornal_dia,
                jornal_noche=jornal_noche,
                rol=rol,
                codigo_acceso_hash=hash_codigo_acceso(codigo)
            ))
            db.session.commit()
            session['codigo_acceso_temporal'] = {
                'codigo': codigo,
                'obra_id': obra.id,
                'trabajador_id': trabajador.id,
                'expira': (datetime.now() + timedelta(minutes=5)).timestamp()
            }
            return redirect(url_for(
                'mostrar_codigo_trabajador',
                obra_id=obra.id,
                trabajador_id=trabajador.id
            ))
    return render_template('nuevo_trabajador.html', obra=obra, error=error)

@app.route('/obra/<int:obra_id>/trabajador/<int:trabajador_id>/codigo')
def mostrar_codigo_trabajador(obra_id, trabajador_id):
    redir = login_requerido()
    if redir: return redir
    obra = obra_propia(obra_id)
    trabajador_asignado(obra.id, trabajador_id)
    temporal = session.pop('codigo_acceso_temporal', None)
    if (
        not temporal
        or temporal.get('obra_id') != obra.id
        or temporal.get('trabajador_id') != trabajador_id
        or temporal.get('expira', 0) < datetime.now().timestamp()
    ):
        abort(404)
    response = make_response(render_template(
        'codigo_trabajador.html',
        obra=obra,
        trabajador=Trabajador.query.get_or_404(trabajador_id),
        codigo=temporal['codigo']
    ))
    response.headers['Cache-Control'] = 'no-store'
    response.headers['Pragma'] = 'no-cache'
    response.headers['Referrer-Policy'] = 'no-referrer'
    return response

@app.route('/obra/<int:obra_id>/trabajador/<int:trabajador_id>/codigo/nuevo', methods=['POST'])
def generar_codigo_trabajador(obra_id, trabajador_id):
    redir = login_requerido()
    if redir: return redir
    obra = obra_propia(obra_id)
    trabajador = Trabajador.query.get_or_404(trabajador_id)
    asignacion = TrabajadorObra.query.filter_by(
        trabajador_id=trabajador_id, obra_id=obra.id
    ).first()
    if not asignacion:
        if trabajador.obra_id != obra.id:
            abort(404)
        asignacion = TrabajadorObra(
            trabajador_id=trabajador.id,
            obra_id=obra.id,
            jornal_dia=trabajador.jornal_dia,
            jornal_noche=trabajador.jornal_noche,
            rol=trabajador.rol
        )
        db.session.add(asignacion)
    if asignacion.estado not in {'activa', 'archivada'}:
        abort(404)
    codigo = generar_codigo_acceso()
    asignacion.codigo_acceso_hash = hash_codigo_acceso(codigo)
    db.session.commit()
    session['codigo_acceso_temporal'] = {
        'codigo': codigo,
        'obra_id': obra.id,
        'trabajador_id': trabajador.id,
        'expira': (datetime.now() + timedelta(minutes=5)).timestamp()
    }
    return redirect(url_for(
        'mostrar_codigo_trabajador',
        obra_id=obra.id,
        trabajador_id=trabajador.id
    ))

@app.route('/obra/<int:obra_id>/invitar', methods=['POST'])
def invitar_trabajador(obra_id):
    redir = login_requerido()
    if redir: return redir
    obra = obra_propia(obra_id)
    try:
        trabajador_id = int(request.form['trabajador_id'])
        jornal_dia = decimal_monto(request.form['jornal_dia'])
        jornal_noche = decimal_monto(jornal_dia / Decimal(2))
    except (KeyError, InvalidOperation, TypeError, ValueError):
        abort(400)
    rol           = request.form.get('rol', 'ayuco')
    if (
        rol not in {'maestro', 'ayuco'}
        or min(jornal_dia, jornal_noche) < CERO_MONETARIO
    ):
        abort(400)
    trabajador = Trabajador.query.get_or_404(trabajador_id)
    if TrabajadorObra.query.filter_by(
        trabajador_id=trabajador.id, obra_id=obra.id, activo=True
    ).first():
        return redirect(url_for('ver_obra', obra_id=obra.id))
    existe = Solicitud.query.filter_by(
        trabajador_id=trabajador_id, obra_id=obra.id, estado='pendiente'
    ).first()
    if not existe:
        solicitud = Solicitud(
            contratista_id=session['usuario_id'],
            trabajador_id=trabajador_id,
            obra_id=obra.id,
            estado='pendiente',
            jornal_dia=jornal_dia,
            jornal_noche=jornal_noche,
            rol=rol
        )
        db.session.add(solicitud)
        db.session.commit()
    return redirect(url_for('ver_obra', obra_id=obra.id))

@app.route('/api/buscar-trabajadores')
def buscar_trabajadores():
    redir = login_requerido()
    if redir: return jsonify([])
    q = request.args.get('q', '').strip()
    if len(q) < 2:
        return jsonify([])
    contratista_id = session['usuario_id']
    obras_propias = db.session.query(Obra.id).filter_by(
        usuario_id=contratista_id
    )
    relacion_autorizada = db.or_(
        Trabajador.obra_id.in_(obras_propias),
        Trabajador.trabajador_obras.any(
            TrabajadorObra.obra_id.in_(obras_propias)
        ),
        Trabajador.solicitudes.any(
            Solicitud.contratista_id == contratista_id
        )
    )
    coincidencia = db.or_(
        Trabajador.nombre.ilike(f'%{q}%'),
        Trabajador.apellido.ilike(f'%{q}%')
    )
    trabajadores = Trabajador.query.filter(
        relacion_autorizada,
        coincidencia
    ).order_by(Trabajador.nombre, Trabajador.apellido).limit(10).all()
    return jsonify([{
        'id': t.id, 'nombre': t.nombre,
        'apellido': t.apellido or '', 'telefono': t.telefono or ''
    } for t in trabajadores])

@app.route('/trabajador/<int:trab_id>/editar', methods=['GET', 'POST'])
def editar_trabajador(trab_id):
    redir = login_requerido()
    if redir: return redir
    t = Trabajador.query.get_or_404(trab_id)
    obra_id = request.args.get('obra_id', type=int) or t.obra_id
    if not obra_id:
        abort(404)
    asignacion = trabajador_asignado(obra_id, trab_id)
    jornal_dia, jornal_noche = jornal_para_obra(obra_id, t)
    if request.method == 'POST':
        try:
            nuevo_jornal_dia = decimal_monto(request.form['jornal_dia'])
            nuevo_jornal_noche = decimal_monto(nuevo_jornal_dia / Decimal(2))
        except (KeyError, InvalidOperation, TypeError, ValueError):
            abort(400)
        rol = request.form.get('rol', 'ayuco')
        if (
            rol not in {'maestro', 'ayuco'}
            or min(nuevo_jornal_dia, nuevo_jornal_noche) < CERO_MONETARIO
        ):
            abort(400)
        t.nombre = request.form.get('nombre', t.nombre).strip()
        if asignacion:
            asignacion.rol = rol
            asignacion.jornal_dia = nuevo_jornal_dia
            asignacion.jornal_noche = nuevo_jornal_noche
        else:
            db.session.add(TrabajadorObra(
                trabajador_id=t.id,
                obra_id=obra_id,
                jornal_dia=nuevo_jornal_dia,
                jornal_noche=nuevo_jornal_noche,
                rol=rol
            ))
        db.session.commit()
        return redirect(url_for('ver_obra', obra_id=obra_id))
    return render_template(
        'editar_trabajador.html',
        trabajador=t,
        obra_id=obra_id,
        jornal_dia=jornal_dia,
        jornal_noche=jornal_noche,
        rol=asignacion.rol if asignacion else t.rol
    )

@app.route('/trabajador/<int:trabajador_id>/semana')
def ver_semana(trabajador_id):
    redir = login_requerido()
    if redir: return redir
    trabajador = Trabajador.query.get_or_404(trabajador_id)
    obra_id = request.args.get('obra_id', type=int) or trabajador.obra_id
    if not obra_id:
        abort(404)
    trabajador_asignado(obra_id, trabajador_id)

    hoy = date.today()
    lunes_actual = hoy - timedelta(days=hoy.weekday())

    semana_offset = request.args.get('semana_offset', 0, type=int)
    obra = obra_propia(obra_id)
    lunes_creacion = obra.fecha_inicio - timedelta(days=obra.fecha_inicio.weekday())
    offset_minimo = (lunes_creacion - lunes_actual).days // 7
    semana_offset = max(offset_minimo, min(0, semana_offset))
    lunes = lunes_actual + timedelta(weeks=semana_offset)
    sabado = lunes + timedelta(days=5)
    es_semana_actual = (semana_offset == 0)

    semana = Semana.query.filter_by(
        trabajador_id=trabajador_id,
        obra_id=obra_id,
        fecha_inicio=lunes
    ).first()

    if not semana:
        if not es_semana_actual:
            abort(404)
        semana_anterior = Semana.query.filter_by(
            trabajador_id=trabajador_id,
            obra_id=obra_id
        ).filter(
            Semana.fecha_inicio < lunes
        ).order_by(Semana.fecha_inicio.desc()).first()

        saldo_ant = calcular_saldo(semana_anterior) if semana_anterior else 0

        semana = nueva_semana(
            trabajador_id, obra_id, lunes, saldo_ant if es_semana_actual else 0
        )
        db.session.add(semana)
        db.session.commit()

    primera_semana = Semana.query.filter_by(
        trabajador_id=trabajador_id, obra_id=obra_id
    ).order_by(Semana.fecha_inicio.asc()).first()
    if primera_semana:
        offset_minimo = max(
            offset_minimo,
            (primera_semana.fecha_inicio - lunes_actual).days // 7
        )
    puede_retroceder = semana_offset > offset_minimo
    puede_avanzar = semana_offset < 0

    dias        = ['lunes', 'martes', 'miercoles', 'jueves', 'viernes', 'sabado']
    asistencias = {a.dia: a for a in semana.asistencias}
    jornal_dia_semana = (
        semana.jornal_dia
        if semana.jornal_dia is not None
        else jornal_para_obra(obra_id, trabajador)[0]
    )

    return render_template('semana.html',
        trabajador=trabajador,
        semana=semana,
        dias=dias,
        asistencias=asistencias,
        horas_extra=detalles_horas_extra(
            semana.asistencias, jornal_dia_semana
        ),
        saldo_semana=calcular_saldo(semana),
        sabado=sabado,
        semana_offset=semana_offset,
        es_semana_actual=es_semana_actual,
        puede_retroceder=puede_retroceder,
        puede_avanzar=puede_avanzar,
        es_contratista=True,
        puede_editar_asistencia=es_semana_actual
    )

@app.route('/trabajador/<int:trabajador_id>/semana/reporte/pdf')
def descargar_reporte_pdf(trabajador_id):
    redir = login_requerido()
    if redir: return redir

    trabajador = Trabajador.query.get_or_404(trabajador_id)
    obra_id = request.args.get('obra_id', type=int) or trabajador.obra_id
    if not obra_id:
        abort(404)
    obra = obra_propia(obra_id)
    trabajador_asignado(obra_id, trabajador_id)
    contratista = Usuario.query.get_or_404(obra.usuario_id)

    hoy   = date.today()
    lunes = hoy - timedelta(days=hoy.weekday())

    semana = Semana.query.filter_by(
        trabajador_id=trabajador_id,
        obra_id=obra_id,
        fecha_inicio=lunes
    ).first()

    if not semana:
        return redirect(url_for('ver_semana', trabajador_id=trabajador_id))

    asistencias = {a.dia: a for a in semana.asistencias}
    saldo_semana = calcular_saldo(semana)
    jornal_dia_semana = (
        semana.jornal_dia
        if semana.jornal_dia is not None
        else jornal_para_obra(obra_id, trabajador)[0]
    )

    total_jornales = (semana.saldo_anterior or 0) + total_jornal_semana(
        semana.asistencias, semana.jornal_dia, semana.jornal_noche
    )

    total_pagos = sum(p.monto for p in semana.pagos)

    html_str = render_template('reporte_semana.html',
        trabajador=trabajador,
        obra=obra,
        contratista=contratista,
        semana=semana,
        asistencias=asistencias,
        horas_extra=detalles_horas_extra(
            semana.asistencias, jornal_dia_semana
        ),
        saldo_semana=round(saldo_semana, 2),
        total_jornales=round(total_jornales, 2),
        total_pagos=round(total_pagos, 2),
        fecha_hoy=hoy.strftime('%d/%m/%Y'),
        modo_pdf=True
    )

    pdf = WPHTML(string=html_str, base_url=request.base_url).write_pdf()

    nombre = f"reporte_{trabajador.nombre}_{trabajador.apellido}_semana_{semana.fecha_inicio}.pdf"
    response = make_response(pdf)
    response.headers['Content-Type'] = 'application/pdf'
    response.headers['Content-Disposition'] = f'attachment; filename="{nombre}"'
    return response

@app.route('/trabajador/<int:trabajador_id>/semana/reporte')
def reporte_semana(trabajador_id):
    redir = login_requerido()
    if redir: return redir

    trabajador = Trabajador.query.get_or_404(trabajador_id)
    obra_id = request.args.get('obra_id', type=int) or trabajador.obra_id
    if not obra_id:
        abort(404)
    obra = obra_propia(obra_id)
    trabajador_asignado(obra_id, trabajador_id)
    contratista = Usuario.query.get_or_404(obra.usuario_id)

    hoy   = date.today()
    lunes = hoy - timedelta(days=hoy.weekday())

    semana = Semana.query.filter_by(
        trabajador_id=trabajador_id,
        obra_id=obra_id,
        fecha_inicio=lunes
    ).first()

    if not semana:
        return redirect(url_for('ver_semana', trabajador_id=trabajador_id))

    asistencias = {a.dia: a for a in semana.asistencias}
    saldo_semana = calcular_saldo(semana)
    jornal_dia_semana = (
        semana.jornal_dia
        if semana.jornal_dia is not None
        else jornal_para_obra(obra_id, trabajador)[0]
    )

    total_jornales = (semana.saldo_anterior or 0) + total_jornal_semana(
        semana.asistencias, semana.jornal_dia, semana.jornal_noche
    )

    total_pagos = sum(p.monto for p in semana.pagos)

    return render_template('reporte_semana.html',
        trabajador=trabajador,
        obra=obra,
        contratista=contratista,
        semana=semana,
        asistencias=asistencias,
        horas_extra=detalles_horas_extra(
            semana.asistencias, jornal_dia_semana
        ),
        saldo_semana=round(saldo_semana, 2),
        total_jornales=round(total_jornales, 2),
        total_pagos=round(total_pagos, 2),
        fecha_hoy=hoy.strftime('%d/%m/%Y')
    )

def datos_reporte_obra(obra_id):
    obra = obra_propia(obra_id)
    hoy = date.today()

    asignaciones = TrabajadorObra.query.filter_by(
        obra_id=obra.id
    ).order_by(TrabajadorObra.id.desc()).all()
    asignacion_por_trabajador = {}
    for asignacion in asignaciones:
        asignacion_por_trabajador.setdefault(asignacion.trabajador_id, asignacion)

    semanas = Semana.query.filter_by(obra_id=obra.id).join(
        Trabajador, Semana.trabajador_id == Trabajador.id
    ).order_by(
        Semana.fecha_inicio,
        Trabajador.nombre,
        Trabajador.apellido,
        Semana.id
    ).all()
    trabajador_ids = set(asignacion_por_trabajador)
    trabajador_ids.update(
        t.id for t in Trabajador.query.filter_by(obra_id=obra.id).all()
    )
    trabajador_ids.update(semana.trabajador_id for semana in semanas)
    trabajadores = Trabajador.query.filter(
        Trabajador.id.in_(trabajador_ids)
    ).order_by(Trabajador.nombre, Trabajador.apellido).all() if trabajador_ids else []

    personal = []
    for trabajador in trabajadores:
        asignacion = asignacion_por_trabajador.get(trabajador.id)
        personal.append({
            'trabajador': trabajador,
            'rol': (
                asignacion.rol
                if asignacion and asignacion.rol
                else trabajador.rol
            ),
            'estado': asignacion.estado if asignacion else 'activa',
            'fecha_ingreso': (
                asignacion.fecha_ingreso
                if asignacion
                else obra.fecha_inicio
            )
        })

    filas = []
    ultimo_saldo_por_trabajador = {}
    totales = {
        'jornales': 0,
        'pagos': 0,
        'bonificacion': 0
    }
    asistencia_por_dia = {
        'ninguno': '—',
        'medio': 'M',
        'completo': 'C',
        'noche': 'N',
        'medio_noche': 'M+N',
        'completo_noche': 'C+N'
    }
    dias = ['lunes', 'martes', 'miercoles', 'jueves', 'viernes', 'sabado']

    for semana in semanas:
        trabajador = semana.trabajador
        asignacion = asignacion_por_trabajador.get(trabajador.id)
        jornal_dia = semana.jornal_dia
        if jornal_dia is None:
            jornal_dia = (
                asignacion.jornal_dia
                if asignacion and asignacion.jornal_dia is not None
                else trabajador.jornal_dia
            )
        jornal_noche = semana.jornal_noche
        if jornal_noche is None:
            jornal_noche = decimal_monto(
                decimal_monto(jornal_dia) / Decimal(2)
            )

        asistencias = {asistencia.dia: asistencia.tipo for asistencia in semana.asistencias}
        jornales = total_jornal_semana(
            semana.asistencias,
            jornal_dia or 0,
            jornal_noche or 0
        )
        pagos = sum(
            (decimal_monto(pago.monto) for pago in semana.pagos),
            CERO_MONETARIO
        )
        saldo_anterior = decimal_monto(semana.saldo_anterior)
        saldo_base = decimal_monto(saldo_anterior + jornales - pagos)
        porcentaje_bono = (
            semana.porcentaje_bono
            if semana.porcentaje_bono is not None
            else PORCENTAJE_BONO_HISTORICO
        )
        bonificacion = decimal_monto(
            max(saldo_base, CERO_MONETARIO)
            * decimal_porcentaje(porcentaje_bono)
            / Decimal(100)
        )
        saldo = decimal_monto(saldo_base + bonificacion)
        fila = {
            'trabajador': trabajador,
            'rol': (
                asignacion.rol
                if asignacion and asignacion.rol
                else trabajador.rol
            ),
            'lunes': semana.fecha_inicio,
            'sabado': semana.fecha_inicio + timedelta(days=5),
            'asistencias': ' · '.join(
                asistencia_por_dia.get(asistencias.get(dia, 'ninguno'), '—')
                for dia in dias
            ),
            'saldo_anterior': decimal_monto(saldo_anterior),
            'jornales': decimal_monto(jornales),
            'pagos': decimal_monto(pagos),
            'porcentaje_bono': porcentaje_bono,
            'bonificacion': bonificacion,
            'saldo': saldo
        }
        filas.append(fila)
        ultimo_saldo_por_trabajador[trabajador.id] = saldo
        totales['jornales'] += jornales
        totales['pagos'] += pagos
        totales['bonificacion'] += bonificacion

    retiros = Retiro.query.filter_by(obra_id=obra.id).order_by(
        Retiro.fecha.desc(),
        Retiro.id.desc()
    ).all()
    total_retiros = sum(
        (decimal_monto(retiro.monto) for retiro in retiros),
        CERO_MONETARIO
    )
    presupuesto = decimal_monto(obra.presupuesto_total)
    for campo in totales:
        totales[campo] = round(totales[campo], 2)
    totales.update({
        'presupuesto': round(presupuesto, 2),
        'retiros': round(total_retiros, 2),
        'disponible': round(presupuesto - total_retiros, 2),
        'saldo_pendiente': round(sum(ultimo_saldo_por_trabajador.values()), 2),
        'trabajadores': len(personal),
        'semanas': len(filas)
    })
    return {
        'obra': obra,
        'contratista': get_usuario_actual(),
        'personal': personal,
        'retiros': retiros,
        'filas': filas,
        'totales': totales,
        'fecha_hoy': hoy.strftime('%d/%m/%Y')
    }

@app.route('/obra/<int:obra_id>/reporte')
def reporte_obra(obra_id):
    redir = login_requerido()
    if redir: return redir
    return render_template('reporte_obra.html', **datos_reporte_obra(obra_id))

@app.route('/obra/<int:obra_id>/reporte/pdf')
def descargar_reporte_obra_pdf(obra_id):
    redir = login_requerido()
    if redir: return redir
    html_str = render_template(
        'reporte_obra.html',
        modo_pdf=True,
        **datos_reporte_obra(obra_id)
    )
    pdf = WPHTML(string=html_str, base_url=request.base_url).write_pdf()
    obra = obra_propia(obra_id)
    nombre = secure_filename(f"reporte_{obra.nombre}_{date.today()}.pdf")
    response = make_response(pdf)
    response.headers['Content-Type'] = 'application/pdf'
    response.headers['Content-Disposition'] = f'attachment; filename="{nombre}"'
    return response

@app.route('/mi-semana/<int:trabajador_id>')
def mi_semana(trabajador_id):
    actor_tipo, actor_id = datos_actor()
    if actor_tipo is None:
        return redirect(url_for('trabajador_login'))

    trabajador = Trabajador.query.get_or_404(trabajador_id)
    obra_id = request.args.get('obra_id', type=int)
    if actor_tipo == 'trabajador':
        if actor_id != trabajador.id:
            abort(404)
        asignacion = trabajador_asignacion_actual()
        if not asignacion:
            abort(404)
        if obra_id is None:
            obra_id = asignacion.obra_id
        if obra_id != asignacion.obra_id:
            abort(404)
    else:
        if not obra_id:
            abort(404)
        trabajador_asignado(obra_id, trabajador.id)
    hoy   = date.today()
    lunes_actual = hoy - timedelta(days=hoy.weekday())

    fecha_inicio_param = request.args.get('fecha_inicio')
    if fecha_inicio_param:
        try:
            from datetime import datetime as dt
            lunes = dt.strptime(fecha_inicio_param, '%Y-%m-%d').date()
        except ValueError:
            lunes = lunes_actual
    else:
        lunes = lunes_actual

    semana = Semana.query.filter_by(
        trabajador_id=trabajador_id,
        obra_id=obra_id,
        fecha_inicio=lunes
    ).first()

    if not semana and lunes == lunes_actual:
        semana_anterior = Semana.query.filter_by(
            trabajador_id=trabajador_id,
            obra_id=obra_id
        ).filter(
            Semana.fecha_inicio < lunes_actual
        ).order_by(Semana.fecha_inicio.desc()).first()

        saldo_ant = calcular_saldo(semana_anterior) if semana_anterior else 0

        semana = nueva_semana(trabajador_id, obra_id, lunes, saldo_ant)
        db.session.add(semana)
        db.session.commit()

    if not semana:
        abort(404)

    dias        = ['lunes', 'martes', 'miercoles', 'jueves', 'viernes', 'sabado']
    asistencias = {a.dia: a for a in semana.asistencias}
    jornal_dia_semana = (
        semana.jornal_dia
        if semana.jornal_dia is not None
        else jornal_para_obra(obra_id, trabajador)[0]
    )

    sabado = lunes + timedelta(days=5)
    return render_template('semana.html',
        trabajador=trabajador,
        semana=semana,
        dias=dias,
        asistencias=asistencias,
        horas_extra=detalles_horas_extra(
            semana.asistencias, jornal_dia_semana
        ),
        saldo_semana=calcular_saldo(semana),
        lunes=lunes,
        sabado=sabado,
        obra_id=obra_id,
        semana_offset=0,
        es_semana_actual=(lunes == lunes_actual),
        puede_retroceder=False,
        puede_avanzar=False,
        es_contratista=(actor_tipo == 'contratista'),
        puede_editar_asistencia=(
            actor_tipo == 'contratista' and lunes == lunes_actual
        )
    )

@app.route('/semana/<int:semana_id>/pago', methods=['POST'])
def agregar_pago(semana_id):
    redir = login_requerido()
    if redir: return redir
    semana = semana_autorizada(semana_id)
    if semana.fecha_inicio != date.today() - timedelta(days=date.today().weekday()):
        abort(400)
    try:
        monto = decimal_monto(request.form['monto'])
    except (KeyError, InvalidOperation, TypeError, ValueError):
        abort(400)
    if monto <= CERO_MONETARIO:
        abort(400)
    pago = Pago(
        semana_id=semana_id,
        monto=monto,
        nota=request.form.get('nota', ''),
        fecha=date.today()
    )
    db.session.add(pago)
    db.session.commit()
    return redirect(url_for('ver_semana',
        trabajador_id=semana.trabajador_id,
        obra_id=semana.obra_id
    ))

@app.route('/semana/<int:semana_id>/bonificacion', methods=['POST'])
def actualizar_bonificacion(semana_id):
    redir = login_requerido()
    if redir: return redir
    semana = semana_autorizada(semana_id)
    if semana.fecha_inicio != date.today() - timedelta(days=date.today().weekday()):
        abort(400)
    try:
        porcentaje = decimal_porcentaje(request.form['porcentaje'])
    except (KeyError, InvalidOperation, TypeError, ValueError):
        abort(400)
    if not Decimal(0) <= porcentaje <= Decimal(1000):
        abort(400)
    semana.porcentaje_bono = porcentaje
    db.session.commit()
    return redirect(url_for(
        'ver_semana',
        trabajador_id=semana.trabajador_id,
        obra_id=semana.obra_id
    ))

@app.route('/obra/<int:obra_id>/retiro', methods=['POST'])
def agregar_retiro(obra_id):
    redir = login_requerido()
    if redir: return redir
    obra_propia(obra_id)
    try:
        monto = decimal_monto(request.form['monto'])
    except (KeyError, InvalidOperation, TypeError, ValueError):
        abort(400)
    if monto <= CERO_MONETARIO:
        abort(400)
    retiro = Retiro(
        obra_id=obra_id,
        monto=monto,
        nota=request.form.get('nota', ''),
        fecha=date.today()
    )
    db.session.add(retiro)
    db.session.commit()
    return redirect(url_for('ver_obra', obra_id=obra_id))

# ─────────────────────────────────────────
# RUTAS FOTOS
# ─────────────────────────────────────────
@app.route('/obra/<int:obra_id>/fotos')
def ver_fotos(obra_id):
    redir = login_requerido()
    if redir: return redir
    obra = obra_propia(obra_id)
    fotos = Foto.query.filter_by(obra_id=obra_id).order_by(Foto.fecha.desc()).all()
    return render_template('fotos.html', obra=obra, fotos=fotos)

@app.route('/obra/<int:obra_id>/fotos/subir', methods=['POST'])
def subir_foto(obra_id):
    redir = login_requerido()
    if redir: return redir
    obra_propia(obra_id)
    if 'foto' not in request.files:
        return redirect(url_for('ver_fotos', obra_id=obra_id))
    file = request.files['foto']
    if file and allowed_file(file.filename):
        filename = secure_filename(f"{obra_id}_{date.today()}_{file.filename}")
        public_id = filename.rsplit('.', 1)[0]
        try:
            resultado = cloudinary.uploader.upload(
                file,
                folder="planilla_obras",
                public_id=public_id
            )
            url_foto = resultado['secure_url']
            print(f"Foto subida a Cloudinary: {url_foto}")
        except Exception as e:
            print(f"ERROR Cloudinary upload: {e}")
            url_foto = filename
        foto = Foto(obra_id=obra_id, filename=url_foto,
                    nota=request.form.get('nota', ''), fecha=date.today())
        db.session.add(foto)
        db.session.commit()
    return redirect(url_for('ver_fotos', obra_id=obra_id))

@app.route('/obra/<int:obra_id>/fotos/eliminar/<int:foto_id>', methods=['POST'])
def eliminar_foto(foto_id, obra_id):
    redir = login_requerido()
    if redir: return redir
    obra_propia(obra_id)
    foto = Foto.query.filter_by(id=foto_id, obra_id=obra_id).first_or_404()
    try:
        # Extraer public_id de la URL de Cloudinary
        if 'cloudinary.com' in foto.filename:
            public_id = '/'.join(foto.filename.split('/upload/')[1].split('/')[1:]).rsplit('.', 1)[0]
            cloudinary.uploader.destroy(public_id)
    except Exception as e:
        print(f"ERROR Cloudinary delete: {e}")
    db.session.delete(foto)
    db.session.commit()
    return redirect(url_for('ver_fotos', obra_id=obra_id))

# ─────────────────────────────────────────
# API ASISTENCIA
# ─────────────────────────────────────────
@app.route('/api/asistencia', methods=['POST'])
def guardar_asistencia():
    if not session.get('usuario_id') or session.get('trabajador_id'):
        return jsonify({'error': 'No autorizado'}), 401
    data = request.get_json()
    if not isinstance(data, dict):
        abort(400)
    try:
        semana_id = int(data['semana_id'])
    except (KeyError, TypeError, ValueError):
        abort(400)
    semana = semana_autorizada(semana_id)
    dia = data.get('dia')
    tipo = data.get('tipo', 'ninguno') or 'ninguno'
    dias = {'lunes', 'martes', 'miercoles', 'jueves', 'viernes', 'sabado'}
    tipos = {'ninguno', 'medio', 'completo', 'noche', 'medio_noche', 'completo_noche'}
    if dia not in dias or tipo not in tipos:
        abort(400)
    validar_dia_asistencia_editable(semana, dia)
    asistencia = Asistencia.query.filter_by(semana_id=semana_id, dia=dia).first()
    if asistencia:
        asistencia.tipo = tipo
    else:
        asistencia = Asistencia(semana_id=semana_id, dia=dia, tipo=tipo)
        db.session.add(asistencia)
    db.session.commit()
    return jsonify({'saldo': float(calcular_saldo(semana))})

def validar_dia_asistencia_editable(semana, dia):
    dias = ['lunes', 'martes', 'miercoles', 'jueves', 'viernes', 'sabado']
    lunes_actual = date.today() - timedelta(days=date.today().weekday())
    if semana.fecha_inicio != lunes_actual or dia not in dias:
        abort(400)
    dia_semana = dias.index(dia)
    if semana.fecha_inicio + timedelta(days=dia_semana) > date.today():
        abort(400)

@app.route('/api/horas-extra', methods=['POST'])
def guardar_horas_extra():
    if not session.get('usuario_id') or session.get('trabajador_id'):
        return jsonify({'error': 'No autorizado'}), 401
    data = request.get_json()
    if not isinstance(data, dict):
        abort(400)
    try:
        semana_id = int(data['semana_id'])
    except (KeyError, TypeError, ValueError):
        abort(400)
    semana = semana_autorizada(semana_id)
    dia = data.get('dia')
    validar_dia_asistencia_editable(semana, dia)

    valores_hora = []
    for campo in ('hora_inicio', 'hora_fin'):
        valor = data.get(campo, '')
        if valor in (None, ''):
            valores_hora.append(None)
            continue
        if not isinstance(valor, str) or not re.fullmatch(
            r'(?:[01]\d|2[0-3]):[0-5]\d', valor
        ):
            return jsonify({'error': 'Ingresa horas válidas.'}), 400
        valores_hora.append(datetime.strptime(valor, '%H:%M').time())

    hora_inicio, hora_fin = valores_hora
    if (hora_inicio is None) != (hora_fin is None):
        return jsonify({
            'error': 'Ingresa la hora de inicio y la hora de fin.'
        }), 400

    minutos_extra = 0
    if hora_inicio is not None:
        duracion_turno = duracion_turno_extra(hora_inicio, hora_fin)
        if duracion_turno == 0:
            return jsonify({
                'error': 'La hora de inicio y la hora de fin deben ser distintas.'
            }), 400
        if duracion_turno > 16 * 60:
            return jsonify({
                'error': 'El turno de horas extra no puede superar 16 horas.'
            }), 400
        asistencia_temporal = Asistencia(
            dia=dia,
            hora_extra_inicio=hora_inicio,
            hora_extra_fin=hora_fin
        )
        minutos_extra = minutos_horas_extra(asistencia_temporal)
        if minutos_extra == 0:
            return jsonify({
                'error': 'Las horas extra se pagan solo entre las 22:00 y las 06:00.'
            }), 400

    asistencia = Asistencia.query.filter_by(
        semana_id=semana.id, dia=dia
    ).first()
    if asistencia is None and hora_inicio is not None:
        asistencia = Asistencia(
            semana_id=semana.id, dia=dia, tipo='ninguno'
        )
        db.session.add(asistencia)
    if asistencia is not None:
        asistencia.hora_extra_inicio = hora_inicio
        asistencia.hora_extra_fin = hora_fin
    db.session.commit()

    jornal_dia = semana.jornal_dia
    if jornal_dia is None:
        jornal_dia = jornal_para_obra(
            semana.obra_id, semana.trabajador
        )[0]
    extra_monto = (
        pago_horas_extra(asistencia, jornal_dia)
        if asistencia is not None
        else CERO_MONETARIO
    )
    return jsonify({
        'saldo': float(calcular_saldo(semana)),
        'extra_minutos': minutos_extra,
        'extra_monto': float(extra_monto)
    })

# ─────────────────────────────────────────
# TRABAJADORES — ARCHIVAR / ELIMINAR
# ─────────────────────────────────────────
@app.route('/trabajador/<int:trab_id>/archivar', methods=['POST'])
def archivar_trabajador(trab_id):
    redir = login_requerido()
    if redir: return redir
    obra_id = request.form.get('obra_id', type=int)
    if obra_id is None:
        abort(400)
    to = trabajador_asignado(obra_id, trab_id)

    if isinstance(to, TrabajadorObra) and to.activo:
        to.activo = False
        to.estado = 'archivada'

    t = Trabajador.query.get(trab_id)
    if t and t.obra_id == obra_id:
        t.obra_id = None

    db.session.commit()
    return redirect(url_for('ver_obra', obra_id=obra_id))

@app.route('/trabajador/<int:trab_id>/eliminar', methods=['POST'])
def eliminar_trabajador(trab_id):
    redir = login_requerido()
    if redir: return redir
    obra_id = request.form.get('obra_id', type=int)
    if obra_id is None:
        abort(400)

    to = trabajador_asignado(obra_id, trab_id)
    if isinstance(to, TrabajadorObra) and to.activo:
        to.activo = False
        to.estado = 'salida'

    t = Trabajador.query.get(trab_id)
    if t and t.obra_id == obra_id:
        t.obra_id = None

    db.session.commit()
    return redirect(url_for('ver_obra', obra_id=obra_id))

@app.route('/obra/<int:obra_id>/archivados')
def ver_archivados(obra_id):
    redir = login_requerido()
    if redir: return redir
    obra = obra_propia(obra_id)

    to_archivados = TrabajadorObra.query.filter_by(
        obra_id=obra_id, activo=False, estado='archivada'
    ).all()
    resumen = []
    for to in to_archivados:
        t = to.trabajador
        semanas_obra = Semana.query.filter_by(trabajador_id=t.id, obra_id=obra_id).all()
        deuda = sum(calcular_saldo(s) for s in semanas_obra)
        resumen.append({'trabajador': t, 'deuda_total': round(deuda, 2)})

    return render_template('archivados.html', obra=obra, resumen=resumen)

# ─────────────────────────────────────────
# NOTIFICACIONES
# ─────────────────────────────────────────
@app.route('/notificacion/<int:notif_id>/accion', methods=['POST'])
def accion_notificacion(notif_id):
    redir = login_requerido()
    if redir: return redir
    notif = Notificacion.query.filter_by(
        id=notif_id, contratista_id=session['usuario_id']
    ).first_or_404()
    obra = obra_propia(notif.obra_id)
    accion = request.form.get('accion')
    obra_id = obra.id

    if accion == 'archivar':
        notif.leida = True
    elif accion == 'eliminar':
        to = TrabajadorObra.query.filter_by(
            trabajador_id=notif.trabajador_id,
            obra_id=obra_id,
            activo=True
        ).first()
        if to:
            to.activo = False
            to.estado = 'salida'
        notif.leida = True
    else:
        abort(400)

    db.session.commit()
    return redirect(url_for('ver_obra', obra_id=obra_id))

# ─────────────────────────────────────────
# CHAT
# ─────────────────────────────────────────
@app.route('/chat/contratista/<int:trabajador_id>')
def chat_contratista(trabajador_id):
    redir = login_requerido()
    if redir: return redir
    t = Trabajador.query.get_or_404(trabajador_id)
    usuario = get_usuario_actual()
    if not chat_autorizado('trabajador', trabajador_id):
        abort(404)
    mensajes = Mensaje.query.filter(
        db.or_(
            db.and_(Mensaje.remitente_tipo=='contratista', Mensaje.remitente_id==usuario.id,
                    Mensaje.destinatario_tipo=='trabajador', Mensaje.destinatario_id==trabajador_id),
            db.and_(Mensaje.remitente_tipo=='trabajador', Mensaje.remitente_id==trabajador_id,
                    Mensaje.destinatario_tipo=='contratista', Mensaje.destinatario_id==usuario.id)
        )
    ).order_by(Mensaje.fecha.asc()).all()
    for m in mensajes:
        if m.destinatario_tipo == 'contratista' and m.destinatario_id == usuario.id:
            m.leido = True
    db.session.commit()
    room = sala_chat(usuario.id, trabajador_id)
    return render_template('chat.html', mensajes=mensajes, otro=t,
        otro_tipo='trabajador', yo_tipo='contratista', yo_id=usuario.id, room=room)

@app.route('/chat/trabajador/<int:usuario_id>')
def chat_trabajador(usuario_id):
    if not session.get('trabajador_id'):
        return redirect(url_for('trabajador_login'))
    u = Usuario.query.get_or_404(usuario_id)
    trab_id = session['trabajador_id']
    if not chat_autorizado('contratista', usuario_id):
        abort(404)
    mensajes = Mensaje.query.filter(
        db.or_(
            db.and_(Mensaje.remitente_tipo=='trabajador', Mensaje.remitente_id==trab_id,
                    Mensaje.destinatario_tipo=='contratista', Mensaje.destinatario_id==usuario_id),
            db.and_(Mensaje.remitente_tipo=='contratista', Mensaje.remitente_id==usuario_id,
                    Mensaje.destinatario_tipo=='trabajador', Mensaje.destinatario_id==trab_id)
        )
    ).order_by(Mensaje.fecha.asc()).all()
    for m in mensajes:
        if m.destinatario_tipo == 'trabajador' and m.destinatario_id == trab_id:
            m.leido = True
    db.session.commit()
    room = sala_chat(usuario_id, trab_id)
    return render_template('chat.html', mensajes=mensajes, otro=u,
        otro_tipo='contratista', yo_tipo='trabajador', yo_id=trab_id, room=room)

@app.route('/chats')
def chats():
    if session.get('usuario_id'):
        usuario = get_usuario_actual()
        if not usuario:
            session.clear()
            return redirect(url_for('login'))
        trabajador_ids_obras = []
        for obra in usuario.obras:
            for to in TrabajadorObra.query.filter_by(obra_id=obra.id).all():
                trabajador_ids_obras.append(to.trabajador_id)
            for t in Trabajador.query.filter_by(obra_id=obra.id).all():
                trabajador_ids_obras.append(t.id)
        todos_ids = list(set(trabajador_ids_obras))
        contactos = Trabajador.query.filter(Trabajador.id.in_(todos_ids)).all() if todos_ids else []
        contactos_info = []
        for t in contactos:
            no_leidos = Mensaje.query.filter_by(
                remitente_tipo='trabajador', remitente_id=t.id,
                destinatario_tipo='contratista', destinatario_id=usuario.id, leido=False
            ).count()
            ultimo = Mensaje.query.filter(
                db.or_(
                    db.and_(Mensaje.remitente_tipo=='contratista', Mensaje.remitente_id==usuario.id,
                            Mensaje.destinatario_tipo=='trabajador', Mensaje.destinatario_id==t.id),
                    db.and_(Mensaje.remitente_tipo=='trabajador', Mensaje.remitente_id==t.id,
                            Mensaje.destinatario_tipo=='contratista', Mensaje.destinatario_id==usuario.id)
                )
            ).order_by(Mensaje.fecha.desc()).first()
            contactos_info.append({'trabajador': t, 'no_leidos': no_leidos, 'ultimo_mensaje': ultimo})
        contactos_info.sort(
            key=lambda x: x['ultimo_mensaje'].fecha if x['ultimo_mensaje'] else datetime.min,
            reverse=True
        )
        total_no_leidos = sum(c['no_leidos'] for c in contactos_info)

        return render_template('chats.html',
        contactos=contactos_info,
        tipo='contratista',
        total_no_leidos=total_no_leidos
    )

    elif session.get('trabajador_id'):
        t = Trabajador.query.get_or_404(session['trabajador_id'])
        asignacion = trabajador_asignacion_actual()
        obras = [asignacion.obra] if asignacion else []
        contratistas_ids = list(set([o.usuario_id for o in obras]))
        contratistas = Usuario.query.filter(Usuario.id.in_(contratistas_ids)).all() if contratistas_ids else []
        contactos_info = []
        for u in contratistas:
            no_leidos = Mensaje.query.filter_by(
                remitente_tipo='contratista', remitente_id=u.id,
                destinatario_tipo='trabajador', destinatario_id=t.id, leido=False
            ).count()
            ultimo = Mensaje.query.filter(
                db.or_(
                    db.and_(Mensaje.remitente_tipo=='trabajador', Mensaje.remitente_id==t.id,
                            Mensaje.destinatario_tipo=='contratista', Mensaje.destinatario_id==u.id),
                    db.and_(Mensaje.remitente_tipo=='contratista', Mensaje.remitente_id==u.id,
                            Mensaje.destinatario_tipo=='trabajador', Mensaje.destinatario_id==t.id)
                )
            ).order_by(Mensaje.fecha.desc()).first()
            contactos_info.append({'contratista': u, 'no_leidos': no_leidos, 'ultimo_mensaje': ultimo})
        contactos_info.sort(
            key=lambda x: x['ultimo_mensaje'].fecha if x['ultimo_mensaje'] else datetime.min,
            reverse=True
        )
        return render_template('chats.html', contactos=contactos_info, tipo='trabajador')

    return redirect(url_for('index'))

@app.route('/mensaje/eliminar/<int:mensaje_id>', methods=['POST'])
def eliminar_mensaje(mensaje_id):
    msg = Mensaje.query.get_or_404(mensaje_id)
    actor_tipo, actor_id = datos_actor()
    if actor_tipo is None:
        return jsonify({'error': 'No autorizado'}), 401
    if actor_tipo == 'contratista':
        otro_tipo, otro_id = 'trabajador', msg.destinatario_id
    else:
        otro_tipo, otro_id = 'contratista', msg.destinatario_id
    if (
        msg.remitente_tipo != actor_tipo
        or msg.remitente_id != actor_id
        or not chat_autorizado(otro_tipo, otro_id)
    ):
        return jsonify({'error': 'No autorizado'}), 403
    db.session.delete(msg)
    db.session.commit()
    return jsonify({'ok': True})

@app.route('/chat/borrar', methods=['POST'])
def borrar_chat():
    dest_tipo = request.form.get('dest_tipo')
    try:
        dest_id = int(request.form['dest_id'])
    except (KeyError, TypeError, ValueError):
        abort(400)
    rem_tipo, rem_id = datos_actor()
    if rem_tipo is None:
        return redirect(url_for('login'))
    if not chat_autorizado(dest_tipo, dest_id):
        abort(404)
    Mensaje.query.filter(
        db.or_(
            db.and_(Mensaje.remitente_tipo==rem_tipo, Mensaje.remitente_id==rem_id,
                    Mensaje.destinatario_tipo==dest_tipo, Mensaje.destinatario_id==dest_id),
            db.and_(Mensaje.remitente_tipo==dest_tipo, Mensaje.remitente_id==dest_id,
                    Mensaje.destinatario_tipo==rem_tipo, Mensaje.destinatario_id==rem_id)
        )
    ).delete(synchronize_session=False)
    db.session.commit()
    return redirect(url_for('chats'))

# ─────────────────────────────────────────
# PERFIL CONTRATISTA
# ─────────────────────────────────────────
@app.route('/perfil', methods=['GET', 'POST'])
def perfil():
    redir = login_requerido()
    if redir: return redir
    u = get_usuario_actual()
    error = exito = None
    if request.method == 'POST':
        u.nombre_completo = request.form.get('nombre_completo', '').strip()
        u.telefono        = request.form.get('telefono', '').strip()
        actual     = request.form.get('password_actual', '').strip()
        nueva_pass = request.form.get('nueva_password', '').strip()
        confirmar  = request.form.get('confirmar_password', '').strip()
        if nueva_pass:
            if not actual:
                error = 'Debes ingresar tu contraseña actual'
            elif not check_password_hash(u.password, actual):
                error = 'La contraseña actual es incorrecta'
            elif nueva_pass != confirmar:
                error = 'Las contraseñas nuevas no coinciden'
            elif len(nueva_pass) < 8:
                error = 'La contraseña debe tener al menos 8 caracteres'
            else:
                u.password = generate_password_hash(nueva_pass)
        if 'foto' in request.files:
                file = request.files['foto']
                if file and file.filename and allowed_file(file.filename):
                    public_id = secure_filename(f"perfil_{u.id}_{file.filename}").rsplit('.', 1)[0]
                    try:
                        # Borrar foto anterior si existe en Cloudinary
                        if u.foto_perfil and 'cloudinary.com' in u.foto_perfil:
                            old_id = '/'.join(u.foto_perfil.split('/upload/')[1].split('/')[1:]).rsplit('.', 1)[0]
                            cloudinary.uploader.destroy(old_id)
                    except:
                        pass
                    resultado = cloudinary.uploader.upload(
                        file,
                        folder="planilla_obras",
                        public_id=public_id
                    )
                    u.foto_perfil = resultado['secure_url']
        if not error:
            db.session.commit()
            session['usuario_nombre'] = u.usuario
            session['foto_perfil']    = u.foto_perfil or ''
            exito = 'Perfil actualizado correctamente'
    return render_template('perfil.html', u=u, error=error, exito=exito)

# ─────────────────────────────────────────
# PERFIL TRABAJADOR
# ─────────────────────────────────────────
@app.route('/trabajador/perfil', methods=['GET', 'POST'])
def trabajador_perfil():
    if not session.get('trabajador_id'):
        return redirect(url_for('trabajador_login'))
    t = Trabajador.query.get_or_404(session['trabajador_id'])
    error = exito = None
    if request.method == 'POST':
        t.nombre   = request.form.get('nombre', '').strip()
        t.apellido = request.form.get('apellido', '').strip()
        t.telefono = request.form.get('telefono', '').strip()
        if 'foto' in request.files:
            file = request.files['foto']
            if file and file.filename and allowed_file(file.filename):
                public_id = secure_filename(f"trab_{t.id}_{file.filename}").rsplit('.', 1)[0]
                try:
                    if t.foto_perfil and 'cloudinary.com' in t.foto_perfil:
                        old_id = '/'.join(t.foto_perfil.split('/upload/')[1].split('/')[1:]).rsplit('.', 1)[0]
                        cloudinary.uploader.destroy(old_id)
                except:
                    pass
                try:
                    resultado = cloudinary.uploader.upload(
                        file,
                        folder="planilla_obras",
                        public_id=public_id
                    )
                    t.foto_perfil = resultado['secure_url']
                    session['trabajador_foto'] = resultado['secure_url']
                    print(f"Foto perfil subida: {resultado['secure_url']}")
                except Exception as e:
                    print(f"ERROR perfil upload: {e}")
        if not error:
            db.session.commit()
            session['trabajador_nombre'] = f"{t.nombre} {t.apellido or ''}".strip()
            exito = 'Perfil actualizado correctamente'
    return render_template('trabajador_perfil.html', t=t, error=error, exito=exito)


@app.route('/perfil/eliminar-foto', methods=['POST'])
def eliminar_foto_perfil():
    redir = login_requerido()
    if redir: return redir
    u = get_usuario_actual()
    try:
        if u.foto_perfil and 'cloudinary.com' in u.foto_perfil:
            public_id = '/'.join(u.foto_perfil.split('/upload/')[1].split('/')[1:]).rsplit('.', 1)[0]
            cloudinary.uploader.destroy(public_id)
    except:
        pass
    u.foto_perfil = None
    session['foto_perfil'] = ''
    db.session.commit()
    return redirect(url_for('perfil'))

@app.route('/trabajador/perfil/eliminar-foto', methods=['POST'])
def eliminar_foto_trabajador():
    if not session.get('trabajador_id'):
        return redirect(url_for('trabajador_login'))
    t = Trabajador.query.get_or_404(session['trabajador_id'])
    try:
        if t.foto_perfil and 'cloudinary.com' in t.foto_perfil:
            public_id = '/'.join(t.foto_perfil.split('/upload/')[1].split('/')[1:]).rsplit('.', 1)[0]
            cloudinary.uploader.destroy(public_id)
    except:
        pass
    t.foto_perfil = None
    session['trabajador_foto'] = ''
    db.session.commit()
    return redirect(url_for('trabajador_perfil'))

@app.route('/trabajador/elegir', methods=['GET', 'POST'])
def elegir_trabajador():
    if not session.get('trabajador_id'):
        return redirect(url_for('trabajador_login'))
    return redirect(url_for('trabajador_inicio'))

@app.route('/obra/<int:obra_id>/eliminar', methods=['POST'])
def eliminar_obra(obra_id):
    redir = login_requerido()
    if redir: return redir
    obra = Obra.query.get_or_404(obra_id)
    if obra.usuario_id != session.get('usuario_id'):
        return redirect(url_for('contratista'))
    obra.activa = False
    db.session.commit()
    return redirect(url_for('contratista'))

@app.route('/config')
def configuracion():
    return render_template('config.html')

# ─────────────────────────────────────────
# SOCKETIO
# ─────────────────────────────────────────
@socketio.on('join')
def on_join(data):
    if not isinstance(data, dict):
        return
    otro_tipo = data.get('otro_tipo')
    try:
        otro_id = int(data.get('otro_id'))
    except (TypeError, ValueError):
        return
    if not chat_autorizado(otro_tipo, otro_id):
        return
    actor_tipo, actor_id = datos_actor()
    if actor_tipo == 'contratista':
        room = sala_chat(actor_id, otro_id)
    else:
        room = sala_chat(otro_id, actor_id)
    join_room(room)

@socketio.on('mensaje')
def on_mensaje(data):
    if not isinstance(data, dict):
        return
    otro_tipo = data.get('destinatario_tipo')
    try:
        otro_id = int(data.get('destinatario_id'))
    except (TypeError, ValueError):
        return
    actor_tipo, actor_id = datos_actor()
    if actor_tipo is None or not chat_autorizado(otro_tipo, otro_id):
        return
    contenido = str(data.get('contenido', '')).strip()
    if not contenido or len(contenido) > 2000:
        return
    msg = Mensaje(
        remitente_tipo=actor_tipo,
        remitente_id=actor_id,
        destinatario_tipo=otro_tipo,
        destinatario_id=otro_id,
        contenido=contenido,
        fecha=datetime.now()
    )
    db.session.add(msg)
    db.session.commit()
    programar_push_mensaje(msg)
    emit('nuevo_mensaje', {
        'id': msg.id,
        'contenido': contenido,
        'remitente_tipo': actor_tipo,
        'remitente_id': actor_id,
        'fecha': msg.fecha.strftime('%H:%M')
    }, room=sala_chat(
        actor_id if actor_tipo == 'contratista' else otro_id,
        otro_id if otro_tipo == 'trabajador' else actor_id
    ))

@app.route('/api/mensajes/<rem_tipo>/<int:rem_id>/<dest_tipo>/<int:dest_id>')
def api_mensajes(rem_tipo, rem_id, dest_tipo, dest_id):
    actor_tipo, actor_id = datos_actor()
    if actor_tipo is None:
        return jsonify({'error': 'No autorizado'}), 401
    if (
        rem_tipo != actor_tipo
        or rem_id != actor_id
        or not chat_autorizado(dest_tipo, dest_id)
    ):
        return jsonify({'error': 'No autorizado'}), 403
    desde_id = request.args.get('desde_id', 0, type=int)
    msgs = Mensaje.query.filter(
        Mensaje.id > desde_id
    ).filter(
        db.or_(
            db.and_(Mensaje.remitente_tipo == rem_tipo, Mensaje.remitente_id == rem_id,
                    Mensaje.destinatario_tipo == dest_tipo, Mensaje.destinatario_id == dest_id),
            db.and_(Mensaje.remitente_tipo == dest_tipo, Mensaje.remitente_id == dest_id,
                    Mensaje.destinatario_tipo == rem_tipo, Mensaje.destinatario_id == rem_id)
        )
    ).order_by(Mensaje.id.asc()).limit(100).all()
    mensajes_recibidos_sin_leer = [
        m for m in msgs
        if m.destinatario_tipo == actor_tipo
        and m.destinatario_id == actor_id
        and not m.leido
    ]
    if mensajes_recibidos_sin_leer:
        for mensaje in mensajes_recibidos_sin_leer:
            mensaje.leido = True
        db.session.commit()
    return jsonify([{
        'id': m.id,
        'contenido': m.contenido,
        'remitente_tipo': m.remitente_tipo,
        'remitente_id': m.remitente_id,
        'fecha': m.fecha.strftime('%H:%M')
    } for m in msgs])

@app.route('/api/push/config')
def api_push_config():
    actor_tipo, actor_id = datos_actor()
    if actor_tipo is None:
        return jsonify({'error': 'No autorizado'}), 401
    disponible = web_push_configurado()
    return jsonify({
        'enabled': disponible,
        'public_key': (
            current_app.config['VAPID_PUBLIC_KEY']
            if disponible else None
        )
    })

@app.route('/api/push/suscripcion', methods=['POST', 'DELETE'])
def api_push_suscripcion():
    actor_tipo, actor_id = datos_actor()
    if actor_tipo is None:
        return jsonify({'error': 'No autorizado'}), 401
    data = request.get_json()
    if not isinstance(data, dict):
        abort(400)
    endpoint = data.get('endpoint')
    if (
        not isinstance(endpoint, str)
        or len(endpoint) > 2048
        or not endpoint_push_permitido(endpoint)
    ):
        return jsonify({'error': 'Endpoint push no válido.'}), 400

    if request.method == 'DELETE':
        suscripcion = PushSubscription.query.filter_by(
            endpoint=endpoint,
            actor_tipo=actor_tipo,
            actor_id=actor_id
        ).first()
        if suscripcion:
            db.session.delete(suscripcion)
            db.session.commit()
        return jsonify({'ok': True})

    if not web_push_configurado():
        return jsonify({'error': 'Web Push no está configurado.'}), 503

    claves = data.get('keys')
    if (
        not isinstance(claves, dict)
        or not validar_clave_push(claves.get('p256dh'), 65)
        or not validar_clave_push(claves.get('auth'), 16)
    ):
        return jsonify({'error': 'Claves de suscripción no válidas.'}), 400

    suscripcion = PushSubscription.query.filter_by(endpoint=endpoint).first()
    if suscripcion is None:
        suscripcion = PushSubscription(endpoint=endpoint)
        db.session.add(suscripcion)
    suscripcion.actor_tipo = actor_tipo
    suscripcion.actor_id = actor_id
    suscripcion.p256dh = claves['p256dh']
    suscripcion.auth = claves['auth']
    db.session.commit()
    return jsonify({'ok': True})

@app.route('/api/mensajes/no_leidos')
def api_mensajes_no_leidos():
    actor_tipo, actor_id = datos_actor()
    if actor_tipo is None:
        return jsonify({'error': 'No autorizado'}), 401

    conversaciones = db.session.query(
        Mensaje.remitente_tipo,
        Mensaje.remitente_id,
        db.func.count(Mensaje.id),
        db.func.max(Mensaje.id)
    ).filter_by(
        destinatario_tipo=actor_tipo,
        destinatario_id=actor_id,
        leido=False
    ).group_by(
        Mensaje.remitente_tipo,
        Mensaje.remitente_id
    ).all()

    notificaciones = []
    for remitente_tipo, remitente_id, cantidad, ultimo_id in conversaciones:
        if not chat_autorizado(remitente_tipo, remitente_id):
            continue
        mensaje = db.session.get(Mensaje, ultimo_id)
        if remitente_tipo == 'trabajador':
            remitente = db.session.get(Trabajador, remitente_id)
            nombre = (
                f'{remitente.nombre} {remitente.apellido or ""}'.strip()
                if remitente else 'Trabajador'
            )
        else:
            remitente = db.session.get(Usuario, remitente_id)
            nombre = remitente.usuario if remitente else 'Contratista'

        if actor_tipo == 'contratista':
            url = url_for('chat_contratista', trabajador_id=remitente_id)
        else:
            url = url_for('chat_trabajador', usuario_id=remitente_id)

        notificaciones.append({
            'id': mensaje.id,
            'contenido': mensaje.contenido,
            'remitente': nombre,
            'cantidad': cantidad,
            'tag': (
                f'miobra-chat-{actor_tipo}-{actor_id}-'
                f'{remitente_tipo}-{remitente_id}'
            ),
            'url': url
        })

    return jsonify(notificaciones)

@app.route('/api/enviar_mensaje', methods=['POST'])
def api_enviar_mensaje():
    data = request.get_json()
    if not isinstance(data, dict):
        abort(400)
    actor_tipo, actor_id = datos_actor()
    if actor_tipo is None:
        return jsonify({'error': 'No autorizado'}), 401
    dest_tipo = data.get('destinatario_tipo')
    try:
        dest_id = int(data.get('destinatario_id'))
    except (TypeError, ValueError):
        abort(400)
    if not chat_autorizado(dest_tipo, dest_id):
        return jsonify({'error': 'No autorizado'}), 403
    contenido = str(data.get('contenido', '')).strip()
    if not contenido or len(contenido) > 2000:
        abort(400)
    msg = Mensaje(
        remitente_tipo=actor_tipo,
        remitente_id=actor_id,
        destinatario_tipo=dest_tipo,
        destinatario_id=dest_id,
        contenido=contenido,
        fecha=datetime.now()
    )
    db.session.add(msg)
    db.session.commit()
    programar_push_mensaje(msg)
    return jsonify({
        'ok': True,
        'id': msg.id,
        'contenido': contenido,
        'remitente_tipo': actor_tipo,
        'remitente_id': actor_id,
        'fecha': msg.fecha.strftime('%H:%M')
    })

@app.route('/trabajador/<int:trab_id>/desarchivar', methods=['POST'])
def desarchivar_trabajador(trab_id):
    redir = login_requerido()
    if redir: return redir
    obra_id = request.form.get('obra_id', type=int)
    if obra_id is None:
        abort(400)
    obra_propia(obra_id)

    to = TrabajadorObra.query.filter_by(
        trabajador_id=trab_id,
        obra_id=obra_id,
        estado='archivada',
        activo=False
    ).first()
    if to:
        to.activo = True
        to.estado = 'activa'
        t = Trabajador.query.get(trab_id)
        if t and t.obra_id is None:
            t.obra_id = obra_id

    db.session.commit()
    return redirect(url_for('ver_archivados', obra_id=obra_id))

def migrar_columnas_existentes():
    columnas_obsoletas = {
        'trabajadores': {
            'usuario',
            'password',
            'email',
            'codigo_reset',
            'codigo_reset_expira'
        }
    }
    columnas_nuevas = {
        'semanas': {
            'jornal_dia': 'NUMERIC(12, 2)',
            'jornal_noche': 'NUMERIC(12, 2)',
            'porcentaje_bono': 'NUMERIC(7, 2) NOT NULL DEFAULT 10.0'
        },
        'solicitudes': {
            'jornal_dia': 'NUMERIC(12, 2)',
            'jornal_noche': 'NUMERIC(12, 2)',
            'rol': 'VARCHAR(20)'
        },
        'trabajador_obras': {
            'codigo_acceso_hash': 'VARCHAR(64)'
        },
        'asistencias': {
            'hora_extra_inicio': 'TIME',
            'hora_extra_fin': 'TIME'
        }
    }
    columnas_monetarias = {
        'obras': {
            'presupuesto_total': 'NUMERIC(14, 2)'
        },
        'trabajadores': {
            'jornal_dia': 'NUMERIC(12, 2)',
            'jornal_noche': 'NUMERIC(12, 2)'
        },
        'semanas': {
            'saldo_anterior': 'NUMERIC(14, 2)',
            'jornal_dia': 'NUMERIC(12, 2)',
            'jornal_noche': 'NUMERIC(12, 2)',
            'porcentaje_bono': 'NUMERIC(7, 2)'
        },
        'pagos': {
            'monto': 'NUMERIC(14, 2)'
        },
        'retiros': {
            'monto': 'NUMERIC(14, 2)'
        },
        'solicitudes': {
            'jornal_dia': 'NUMERIC(12, 2)',
            'jornal_noche': 'NUMERIC(12, 2)'
        },
        'trabajador_obras': {
            'jornal_dia': 'NUMERIC(12, 2)',
            'jornal_noche': 'NUMERIC(12, 2)'
        }
    }
    with db.engine.begin() as connection:
        inspector = db.inspect(connection)
        for tabla, columnas in columnas_nuevas.items():
            if not inspector.has_table(tabla):
                continue
            existentes = {columna['name'] for columna in inspector.get_columns(tabla)}
            for nombre, tipo in columnas.items():
                if nombre not in existentes:
                    connection.execute(
                        text(f'ALTER TABLE {tabla} ADD COLUMN {nombre} {tipo}')
                    )
        if connection.dialect.name == 'postgresql':
            for tabla, columnas in columnas_monetarias.items():
                if not inspector.has_table(tabla):
                    continue
                tipos_existentes = {
                    columna['name']: columna['type']
                    for columna in inspector.get_columns(tabla)
                }
                for nombre, tipo in columnas.items():
                    tipo_existente = tipos_existentes.get(nombre)
                    if tipo_existente is not None and (
                        isinstance(tipo_existente, Float)
                        or not isinstance(tipo_existente, Numeric)
                    ):
                        valores_no_finitos = connection.execute(text(
                            f"SELECT COUNT(*) FROM {tabla} "
                            f"WHERE {nombre}::text IN ('NaN', 'Infinity', '-Infinity')"
                        )).scalar_one()
                        if valores_no_finitos:
                            raise RuntimeError(
                                f"No se puede migrar {tabla}.{nombre}: "
                                f"hay {valores_no_finitos} valor(es) NaN o infinito. "
                                "Corrígelos en la base de datos antes de iniciar la app."
                            )
                        connection.execute(text(
                            f'ALTER TABLE {tabla} ALTER COLUMN {nombre} '
                            f'TYPE {tipo} USING ROUND({nombre}::numeric, 2)'
                        ))
        if inspector.has_table('trabajador_obras'):
            indices = {
                indice['name']
                for indice in inspector.get_indexes('trabajador_obras')
            }
            if 'uq_trabajador_obras_codigo_acceso_hash' not in indices:
                connection.execute(text(
                    'CREATE UNIQUE INDEX uq_trabajador_obras_codigo_acceso_hash '
                    'ON trabajador_obras (codigo_acceso_hash)'
                ))
        for tabla, columnas in columnas_obsoletas.items():
            if not inspector.has_table(tabla):
                continue
            existentes = {
                columna['name']
                for columna in inspector.get_columns(tabla)
            }
            for nombre in columnas:
                if nombre in existentes:
                    connection.execute(text(
                        f'ALTER TABLE {tabla} DROP COLUMN {nombre}'
                    ))

    for semana in Semana.query.filter(
        db.or_(Semana.jornal_dia.is_(None), Semana.jornal_noche.is_(None))
    ).yield_per(100):
        jornal_dia, jornal_noche = jornal_para_obra(
            semana.obra_id, semana.trabajador
        )
        if semana.jornal_dia is None:
            semana.jornal_dia = jornal_dia
        if semana.jornal_noche is None:
            semana.jornal_noche = jornal_noche
        if semana.porcentaje_bono is None:
            semana.porcentaje_bono = PORCENTAJE_BONO_HISTORICO
    db.session.commit()

# ─────────────────────────────────────────
# INICIALIZACIÓN
# ─────────────────────────────────────────
with app.app_context():
    db.create_all()
    migrar_columnas_existentes()
    with db.engine.connect():
        pass
    print("Conexion exitosa a PostgreSQL")


if __name__ == '__main__':
    debug = os.getenv('FLASK_DEBUG', 'false').lower() == 'true'
    socketio.run(
        app,
        host='127.0.0.1',
        port=5000,
        debug=debug,
        allow_unsafe_werkzeug=debug
    )