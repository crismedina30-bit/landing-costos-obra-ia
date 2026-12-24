"""Secuencia de hasta TRES seguimientos dentro de las 24 horas.

Versión aprobada por Daniel el 24 dic 2026: tres textos fijos, iguales para todo
el mundo, y horario de 6:00 a. m. a 10:00 p. m. todos los días:
  1. 1 hora después del último mensaje de la persona: información organizada de la masterclass.
  2. 6 horas después: video del proceso (https://iaobra.lat/#proceso) y el proyecto real.
  3. Al día siguiente desde las 6:00 a. m.: fecha, grabación, valor y cierre.

Todo en hora de Colombia (America/Bogota). Funciones puras: no tocan base ni red.
"""
from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

TZ = ZoneInfo("America/Bogota")

# Festivos de Colombia dentro de esta edición (Reyes se traslada al lunes 11).
FESTIVOS: frozenset[date] = frozenset(
    {date(2026, 12, 25), date(2027, 1, 1), date(2027, 1, 11)}
)
# Desde el 12 de enero de 2027 no sale ningún seguimiento de esta edición.
FIN_EDICION = datetime(2027, 1, 12, 0, 0, tzinfo=TZ)

MAX_SEGUIMIENTOS = 3
ESPERA = {1: timedelta(hours=1), 2: timedelta(hours=6)}
SEPARACION_MINIMA = timedelta(hours=5)
MAX_POR_DIA = 3  # aprobado por Daniel el 24 dic 2026: permite el paso 3 el mismo día que el 1 y el 2
LIMITE_VENTANA = timedelta(hours=23, minutes=30)
HISTORIAL = 200  # mensajes que se revisan para saber qué se dijo y qué se envió

# Horario aprobado el 24 dic 2026: 6:00 a. m. a 10:00 p. m., todos los días
# (fines de semana y festivos incluidos), para los tres pasos.
HORA_APERTURA = time(6, 0)
CIERRE = {1: time(22, 0), 2: time(22, 0), 3: time(22, 0)}


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def local(dt: datetime) -> datetime:
    return _aware(dt).astimezone(TZ)


def es_habil(d: date) -> bool:
    """Desde el 24 dic 2026 todos los días cuentan: fines de semana y festivos incluidos."""
    return True


def permitido(paso: int, dt: datetime) -> bool:
    lt = local(dt)
    if not (HORA_APERTURA <= lt.time() < CIERRE[paso]):
        return False
    return True  # todos los días, en los tres pasos


def _a_las_8(d: date) -> datetime:  # nombre histórico: hoy es la apertura de las 6:00 a. m.
    return datetime.combine(d, HORA_APERTURA, tzinfo=TZ)


def siguiente_permitido(paso: int, dt: datetime) -> datetime:
    """El primer instante >= dt en que el paso puede salir."""
    cur = local(dt).replace(second=0, microsecond=0)
    if cur < local(dt):
        cur += timedelta(minutes=1)
    for _ in range(60):
        if permitido(paso, cur):
            return cur
        if cur.time() < HORA_APERTURA:
            cur = _a_las_8(cur.date())
            continue
        cur = _a_las_8(cur.date() + timedelta(days=1))
    raise RuntimeError("sin horario permitido en 60 días")


# ------------------------------------------------------------ registro ---


@dataclass
class Registro:
    """Lo que Nea recuerda de los seguimientos de una conversación."""

    enviados: list[dict[str, Any]] = field(default_factory=list)  # {"paso", "en", "contenido"}
    omitidos: list[int] = field(default_factory=list)
    no_mas: bool = False  # pidió que no le escriban o dijo que no le interesa
    pagado: bool = False

    @property
    def total(self) -> int:
        return len(self.enviados)

    def pasos_usados(self) -> set[int]:
        return {int(e["paso"]) for e in self.enviados} | set(self.omitidos)

    def contenidos_usados(self) -> set[str]:
        return {str(e.get("contenido") or "") for e in self.enviados}

    def fechas_envio(self) -> list[datetime]:
        return [datetime.fromisoformat(e["en"]) for e in self.enviados]

    def to_json(self) -> str:
        return json.dumps(
            {
                "enviados": self.enviados,
                "omitidos": self.omitidos,
                "no_mas": self.no_mas,
                "pagado": self.pagado,
            },
            ensure_ascii=False,
        )

    @classmethod
    def from_json(cls, raw: str | None) -> "Registro":
        if not raw:
            return cls()
        try:
            d = json.loads(raw)
        except ValueError:
            return cls()
        return cls(
            enviados=list(d.get("enviados") or []),
            omitidos=[int(x) for x in (d.get("omitidos") or [])],
            no_mas=bool(d.get("no_mas")),
            pagado=bool(d.get("pagado")),
        )


# ------------------------------------------------------ lectura del chat ---


def _plano(texto: str) -> str:
    t = unicodedata.normalize("NFD", texto.lower())
    return "".join(c for c in t if unicodedata.category(c) != "Mn")


NO_MAS = re.compile(
    r"no me interesa|no estoy interesad|no me escrib|no me manden|no me envien|"
    r"dejen de escribir|deja de escribir|no quiero mas informacion|dejenme en paz|"
    r"no me molest|borren mi numero|ya no me interesa"
)
PAGADO = re.compile(
    r"\bya pague\b|\bya realice el pago\b|\bya hice el pago\b|\bpago realizado\b|"
    r"\bya quedo pagad|\bacabo de pagar\b|\bya hice la compra\b|\bcomprobante\b|"
    r"\bya compre\b|\bya me inscribi\b|\bpague el curso\b|\blisto,? pague\b"
)
DESPEDIDA = re.compile(
    r"^(muchas |mil )?(gracias|chao|chau|adios|hasta luego|hasta pronto|nos vemos|"
    r"feliz (dia|noche|tarde)|bendiciones|listo,? gracias|ok,? gracias|vale,? gracias)"
    r"[\s.!,]*$"
)
PENSAR = re.compile(
    r"lo voy a pensar|voy a pensarlo|lo pensare|dejame pensarlo|dejeme pensarlo|"
    r"lo pienso|quiero pensarlo|pensarlo|lo hablo con|lo consulto con|tengo que consultarlo|lo veo con mi"
)
ENLACE_PAGO = re.compile(r"whop\.com/", re.I)
PRECIO = re.compile(r"\b98\s*(usd|dolares|d[oó]lares)\b|\busd\s*98\b", re.I)

PERFIL_DIRECCION = re.compile(
    r"director|duen[oa]|gerent|contratista|constructora|empresari|jefe de obra|residente"
)
PERFIL_ARQUITECTO = re.compile(r"arquitect")
OFICIO = re.compile(
    r"arquitect|ingenier|director|duen[oa]|gerent|contratista|constructora|residente|"
    r"presupuestador|estudiante|egresad|maestro de obra|interventor|auxiliar"
)
PROBLEMA = re.compile(
    r"cambio|cantidad|metrad|cubicaci|precio|tiempo|demor|excel|sustent|rendimiento|"
    r"me cuesta|me toma|dificil|error|desfas|generador"
)
COMO_MIDE = re.compile(r"a mano|autocad|excel|programa|software|revit|con ia")


def _mensajes_persona(historial: list[Any]) -> list[str]:
    return [m.content or "" for m in historial if m.role == "user"]


def _mensajes_agente(historial: list[Any]) -> list[str]:
    return [m.content or "" for m in historial if m.role == "assistant"]


def dijo_no_mas(historial: list[Any]) -> bool:
    return any(NO_MAS.search(_plano(t)) for t in _mensajes_persona(historial))


def dijo_no_mas_texto(texto: str) -> bool:
    return bool(NO_MAS.search(_plano(texto or "")))


def dijo_que_pago_texto(texto: str) -> bool:
    return bool(PAGADO.search(_plano(texto or "")))


def dijo_que_pago(historial: list[Any]) -> bool:
    return any(PAGADO.search(_plano(t)) for t in _mensajes_persona(historial))


def se_despidio(historial: list[Any]) -> bool:
    persona = _mensajes_persona(historial)
    return bool(persona) and bool(DESPEDIDA.search(_plano(persona[-1]).strip()))


def quiere_pensarlo(historial: list[Any]) -> bool:
    persona = _mensajes_persona(historial)
    return bool(persona) and bool(PENSAR.search(_plano(persona[-1])))


def enlace_enviado(historial: list[Any]) -> bool:
    return any(ENLACE_PAGO.search(t) for t in _mensajes_agente(historial))


def precio_dicho(historial: list[Any]) -> bool:
    return any(PRECIO.search(t) for t in _mensajes_agente(historial))


@dataclass
class Decision:
    """Qué hacer con el seguimiento pendiente."""

    accion: str  # "enviar" | "esperar" | "omitir_paso" | "terminar"
    paso: int | None = None
    cuando: datetime | None = None
    motivo: str = ""


def _paso_pendiente(reg: Registro, historial: list[Any]) -> int | None:
    usados = reg.pasos_usados()
    if quiere_pensarlo(historial):
        # Solo sale el del día siguiente.
        return 3 if 3 not in usados else None
    for paso in (1, 2, 3):
        if paso not in usados:
            return paso
    return None


def hora_objetivo(
    paso: int,
    ultimo_inbound: datetime,
    enviados: list[datetime],
) -> datetime | None:
    """Cuándo debería salir el paso, o None si no cabe en la ventana."""
    t0 = local(ultimo_inbound)
    limite = t0 + LIMITE_VENTANA
    if paso == 3:
        objetivo = _a_las_8(t0.date() + timedelta(days=1))
        if objetivo > limite:
            # Quien escribió entre las 12:00 a. m. y las 6:29 a. m.: el día
            # siguiente a las 6:00 a. m. ya queda fuera de las 23 h 30 min.
            # El paso 3 sale entonces el mismo día, 5 horas después del paso 2
            # (nunca antes de las 6:00 a. m.).
            objetivo = t0
    else:
        objetivo = t0 + ESPERA[paso]
    if enviados:
        ultimo_envio = max(local(e) for e in enviados)
        objetivo = max(objetivo, ultimo_envio + SEPARACION_MINIMA)
    objetivo = siguiente_permitido(paso, objetivo)
    for _ in range(30):
        mismo_dia = sum(1 for e in enviados if local(e).date() == objetivo.date())
        if mismo_dia < MAX_POR_DIA:
            break
        objetivo = siguiente_permitido(paso, _a_las_8(objetivo.date() + timedelta(days=1)))
    else:
        return None
    if objetivo > limite or objetivo >= FIN_EDICION:
        return None
    return objetivo


def decidir(
    reg: Registro,
    historial: list[Any],
    ultimo_inbound: datetime | None,
    ahora: datetime,
) -> Decision:
    ahora = _aware(ahora)
    if reg.no_mas or reg.pagado:
        return Decision("terminar", motivo="pidió no recibir más o ya pagó")
    if reg.total >= MAX_SEGUIMIENTOS:
        return Decision("terminar", motivo="ya recibió tres seguimientos")
    if ultimo_inbound is None:
        return Decision("terminar", motivo="sin mensaje de la persona")
    if local(ahora) >= FIN_EDICION:
        return Decision("terminar", motivo="edición terminada (desde el 12 de enero)")
    if ahora > _aware(ultimo_inbound) + LIMITE_VENTANA:
        return Decision("terminar", motivo="ventana de 24 h cerrada o por cerrar")
    if dijo_no_mas(historial):
        return Decision("terminar", motivo="dijo que no le interesa o que no le escriban")
    if dijo_que_pago(historial):
        return Decision("terminar", motivo="dijo que ya pagó")
    if se_despidio(historial):
        return Decision("terminar", motivo="se despidió")

    enviados = reg.fechas_envio()
    paso = _paso_pendiente(reg, historial)
    while paso is not None:
        cuando = hora_objetivo(paso, ultimo_inbound, enviados)
        if cuando is None:
            return Decision("omitir_paso", paso=paso, motivo="no cabe en horario o ventana")
        if ahora + timedelta(seconds=30) < cuando:
            return Decision("esperar", paso=paso, cuando=cuando, motivo="todavía no es hora")
        if not permitido(paso, ahora):
            prox = siguiente_permitido(paso, ahora)
            if prox > local(ultimo_inbound) + LIMITE_VENTANA or prox >= FIN_EDICION:
                return Decision("omitir_paso", paso=paso, motivo="fuera de horario y sin cupo luego")
            return Decision("esperar", paso=paso, cuando=prox, motivo="fuera de horario")
        mismo_dia = sum(1 for e in enviados if local(e).date() == local(ahora).date())
        if mismo_dia >= MAX_POR_DIA or (
            enviados and ahora < max(_aware(e) for e in enviados) + SEPARACION_MINIMA
        ):
            prox = hora_objetivo(paso, ultimo_inbound, enviados)
            base = ahora
            if enviados:
                base = max(base, max(_aware(e) for e in enviados) + SEPARACION_MINIMA)
            prox = siguiente_permitido(paso, base)
            while sum(1 for e in enviados if local(e).date() == prox.date()) >= MAX_POR_DIA:
                prox = siguiente_permitido(paso, _a_las_8(prox.date() + timedelta(days=1)))
            if prox > local(ultimo_inbound) + LIMITE_VENTANA or prox >= FIN_EDICION:
                return Decision("omitir_paso", paso=paso, motivo="tope diario o separación")
            return Decision("esperar", paso=paso, cuando=prox, motivo="tope diario o separación")
        return Decision("enviar", paso=paso, cuando=ahora)
    return Decision("terminar", motivo="no quedan seguimientos pendientes")


def proxima_programacion(
    reg: Registro, historial: list[Any], ultimo_inbound: datetime, ahora: datetime
) -> datetime | None:
    """Hora en que conviene despertar el siguiente seguimiento (o None)."""
    if reg.no_mas or reg.pagado or reg.total >= MAX_SEGUIMIENTOS:
        return None
    if local(ahora) >= FIN_EDICION:
        return None
    if dijo_no_mas(historial) or dijo_que_pago(historial) or se_despidio(historial):
        return None
    enviados = reg.fechas_envio()
    usados = set(reg.pasos_usados())
    orden = [3] if quiere_pensarlo(historial) else [1, 2, 3]
    for paso in orden:
        if paso in usados:
            continue
        cuando = hora_objetivo(paso, ultimo_inbound, enviados)
        if cuando is not None:
            return cuando
        usados.add(paso)
    return None


# ------------------------------------------------------------- textos ---

PROGRAMA = "https://iaobra.lat"
VIDEO = "https://iaobra.lat/#proceso"  # mismo video que WYD7GWaWMeg, en la página (23 dic 2026)
TESTIMONIO_DIRECCION = "https://www.youtube.com/watch?v=wVVTH34llkA"
TESTIMONIO_ARQUITECTO = "https://www.youtube.com/watch?v=hQ-h3tjxAu4"
# Lo que delata que un video ya salió, sea cual sea la forma de su enlace:
# youtube.com/watch?v=, youtu.be/, /shorts/, /embed/ o la sección del proceso de la página.
HUELLAS = {
    VIDEO: ("iaobra.lat/#proceso", "iaobra.lat#proceso", "WYD7GWaWMeg"),
    TESTIMONIO_DIRECCION: ("wVVTH34llkA",),
    TESTIMONIO_ARQUITECTO: ("hQ-h3tjxAu4",),
}

# Seguimiento 1 (decisión de Daniel, 23 dic 2026, 9:05 a. m.): información
# completa y organizada de la masterclass, con iaobra.lat al final. Sin enlace
# de pago, sin precio y sin pregunta. {fecha} se llena con la hora del país.
TEXTO_1 = (
    "Te dejo organizada la información de la masterclass *Costos y presupuestos de obra con IA*.\n"
    "\n"
    "{fecha} Se arma el presupuesto de un proyecto real, de 10 a 15 actividades, desde los planos hasta el costo total.\n"
    "\n"
    "*Lo que se va a ver*\n"
    "1. Lectura de planos: escala, cotas y criterios de medición.\n"
    "2. Cantidades con soporte: memoria técnica en Excel, con el origen de cada cantidad.\n"
    "3. Precios unitarios: materiales, mano de obra, equipos y transporte.\n"
    "4. Costo total: base de datos en Excel formulada, automatizada y validada.\n"
    "\n"
    "*Qué incluye*\n"
    "- La sesión en vivo de 2 horas, con preguntas en vivo.\n"
    "- La grabación por 1 año, con los archivos.\n"
    "- Certificado de participación.\n"
    "- Bonos: guía paso a paso con plantillas, memorias de cálculo y scripts; recetas, prompts, skills y conectores MCP, que son el puente entre AutoCAD y la IA.\n"
    "\n"
    "Aquí está todo el programa:\n"
    f"{PROGRAMA}"
)

# Tabla del Bloque 2: país -> (hora de inicio, nombre para la frase).
_HORAS: dict[str, tuple[str, str]] = {}
for _p in ("colombia", "peru", "ecuador", "panama"):
    _HORAS[_p] = ("7:00 p. m.", _p)
for _p in ("mexico", "guatemala", "honduras", "el salvador", "nicaragua", "costa rica"):
    _HORAS[_p] = ("6:00 p. m.", _p)
for _p in ("bolivia", "venezuela", "republica dominicana", "puerto rico"):
    _HORAS[_p] = ("8:00 p. m.", _p)
for _p in ("chile", "argentina", "uruguay", "paraguay"):
    _HORAS[_p] = ("9:00 p. m.", _p)
_HORAS["espana"] = ("1:00 a. m.", "espana")
_NOMBRE = {
    "peru": "Perú", "panama": "Panamá", "mexico": "México",
    "republica dominicana": "República Dominicana", "espana": "España",
}
_PAISES_RE = re.compile(
    r"\b(" + "|".join(sorted((re.escape(k) for k in _HORAS), key=len, reverse=True)) + r")\b"
)


def _nombre(clave: str) -> str:
    return _NOMBRE.get(clave, clave.capitalize())


def pais_conocido(historial: list[Any], ficha: dict[str, Any] | None = None) -> str | None:
    """País de la persona: primero la ficha (geo), luego lo que ella escribió."""
    candidatos: list[str] = []
    if ficha:
        for k, v in ficha.items():
            if str(k).lower() in ("geo", "pais", "país", "country", "ubicacion", "ubicación") and v:
                candidatos.append(str(v))
    candidatos.extend(_mensajes_persona(historial))
    for texto in candidatos:
        m = _PAISES_RE.search(_plano(texto))
        if m:
            return m.group(1)
    return None


def frase_fecha(pais: str | None) -> str:
    if pais is None or pais not in _HORAS:
        return "Es el *martes 12 de enero*, a las *7:00 p. m.* hora Colombia, en vivo, durante *2 horas*, con el Ing. Daniel Medina."
    hora, _ = _HORAS[pais]
    if pais == "espana":
        return "Es el *miércoles 13 de enero*, a la *1:00 a. m.* en España, en vivo, durante *2 horas*, con el Ing. Daniel Medina."
    if pais == "mexico":
        return f"Es el *martes 12 de enero*, a las *{hora}* hora de Ciudad de México, en vivo, durante *2 horas*, con el Ing. Daniel Medina."
    return f"Es el *martes 12 de enero*, a las *{hora}* en {_nombre(pais)}, en vivo, durante *2 horas*, con el Ing. Daniel Medina."


def texto_1(historial: list[Any], ficha: dict[str, Any] | None = None) -> str:
    return TEXTO_1.format(fecha=frase_fecha(pais_conocido(historial, ficha)))


# Seguimiento 2 (6 horas): la idea útil que antes era el seguimiento 1, sin
# pregunta y sin enlace de pago. No repite el programa ni iaobra.lat.
IDEAS_2 = {
    "cambios": "Sobre los cambios que me contabas: ayuda mucho dejar por escrito qué incluye y qué no incluye cada actividad. Así tienes con qué sustentar cada ajuste.",
    "general": "Una idea para las cantidades: antes de medir, define si vas a descontar puertas y ventanas, porque eso cambia el resultado.",
    "despues_precio": "Una idea para los precios unitarios: deja por escrito de dónde sale cada precio de materiales, mano de obra y equipos. Así después puedes revisar de dónde salió cada número.",
    "despues_enlace": "Para el día de la clase te alcanza un computador básico con internet donde puedas instalar programas. AutoCAD ayuda, pero no es indispensable.",
}


def idea_2(historial: list[Any]) -> str:
    e = etapa(historial)
    if e != "antes_precio":
        return IDEAS_2[e]
    persona = _plano(" ".join(_mensajes_persona(historial)))
    if "cambio" in persona:
        return IDEAS_2["cambios"]
    return IDEAS_2["general"]


TEXTO_3_VIDEO = (
    "En este video de 3 minutos, Daniel mide con IA los pisos de un centro de salud en AutoCAD:\n"
    f"{VIDEO}\n"
    "Si quieres retomar el tema, me escribes por aquí cuando puedas."
)
TEXTO_3_DIRECCION = (
    "Te comparto la experiencia de David Gaitán, que tiene una constructora en Nicaragua. "
    "Él tomó otro programa de Daniel, la mentoría 1 a 1, no esta masterclass:\n"
    f"{TESTIMONIO_DIRECCION}\n"
    "Quedo por aquí si quieres retomar."
)
TEXTO_3_ARQUITECTO = (
    "Te comparto la experiencia de un arquitecto de Ciudad de México. "
    "Él tomó otro programa de Daniel, la mentoría 1 a 1, no esta masterclass:\n"
    f"{TESTIMONIO_ARQUITECTO}\n"
    "Quedo por aquí si quieres retomar."
)


def etapa(historial: list[Any]) -> str:
    if enlace_enviado(historial):
        return "despues_enlace"
    if precio_dicho(historial):
        return "despues_precio"
    return "antes_precio"


def contenido_3(historial: list[Any]) -> tuple[str, str]:
    if etapa(historial) == "antes_precio":
        return "video", TEXTO_3_VIDEO
    persona = _plano(" ".join(_mensajes_persona(historial)))
    if PERFIL_ARQUITECTO.search(persona) and not PERFIL_DIRECCION.search(persona):
        return "testimonio_arquitecto", TEXTO_3_ARQUITECTO
    if PERFIL_DIRECCION.search(persona):
        return "testimonio_direccion", TEXTO_3_DIRECCION
    return "testimonio_arquitecto", TEXTO_3_ARQUITECTO


# Seguimiento 2 (24 dic 2026): el mismo video para todo el mundo, con el
# recorrido del proyecto real. Sin pregunta directa.
TEXTO_2 = (
    "Por si quieres ver en acción lo que vamos a trabajar en la masterclass del *martes 12 de enero*, "
    "aquí tienes un video de 3 minutos donde el Ing. Daniel Medina mide con IA los pisos de un centro de salud en AutoCAD:\n"
    f"{VIDEO}\n"
    "\n"
    "En la sesión en vivo haces ese recorrido completo en un proyecto real de 10 a 15 actividades, "
    "desde los planos hasta las cantidades, los precios unitarios y el costo total en Excel, "
    "para dejar de tardar semanas armando un presupuesto.\n"
    "\n"
    "Si te queda alguna duda, me escribes por aquí."
)

# Seguimiento 3 (24 dic 2026): resumen final, igual para todo el mundo.
TEXTO_3 = (
    "Te escribo por última vez para dejarte un dato práctico de la masterclass "
    "*Costos y presupuestos de obra con IA*: es el *martes 12 de enero*, queda grabada por *1 año* "
    "con todos los archivos y la guía paso a paso (plantillas, memorias de cálculo y scripts), "
    "y el valor de *98 USD* se mantiene hasta el *11 de enero*.\n"
    "\n"
    "Si no puedes conectarte en vivo, la ves después a tu ritmo. "
    "Si tienes alguna pregunta o quieres el enlace de inscripción, me escribes por aquí cuando quieras."
)


def _enlace_de(texto: str) -> str:
    m = re.search(r"https?://\S+", texto)
    return m.group(0) if m else ""


def texto_fijo(
    paso: int,
    historial: list[Any],
    reg: Registro,
    ficha: dict[str, Any] | None = None,
) -> tuple[str, str] | None:
    """Texto fijo del paso, igual para todo el mundo (24 dic 2026).

    Cada paso tiene un solo texto. No se omite porque el video o el programa ya
    hayan salido en el chat normal: son mensajes fijos y universales. Solo se
    omite si ese mismo seguimiento ya se envió antes en esta conversación
    (reg.contenidos_usados()), para no repetirlo.
    """
    usados = reg.contenidos_usados()
    if paso == 1:
        clave, texto = "programa", texto_1(historial, ficha)
    elif paso == 2:
        clave, texto = "video", TEXTO_2
    elif paso == 3:
        clave, texto = "resumen_final", TEXTO_3
    else:
        return None
    if clave in usados:
        return None
    return clave, texto
