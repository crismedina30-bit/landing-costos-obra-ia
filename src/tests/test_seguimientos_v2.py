"""Pruebas de la secuencia de seguimientos aprobada por Daniel el 24 dic 2026.

Tres textos fijos iguales para todo el mundo y horario de 6:00 a. m. a 10:00 p. m.
(hora de Colombia) todos los días, fines de semana y festivos incluidos.
"""
from __future__ import annotations

import inspect
import re
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from app import seguimiento_secuencia as sec
from app.formato import a_whatsapp

TZ = sec.TZ


def bog(y, m, d, hh, mm=0):
    return datetime(y, m, d, hh, mm, tzinfo=TZ)


def hl(*pares):
    return [SimpleNamespace(role=r, content=c) for r, c in pares]


CHAT = hl(
    ("user", "Hola, quiero más info del curso"),
    ("assistant", "¡Hola! Con gusto. ¿A qué te dedicas y cómo haces hoy tus presupuestos?"),
    ("user", "Soy ingeniero civil y los hago en Excel"),
    ("assistant", "Perfecto, gracias por contarme."),
)


def simular(t0, historial=None, reg=None, hasta_horas=30, paso_min=1):
    """Imita el trabajador de Nea: despierta cada minuto y envía lo que decidir permita."""
    historial = list(CHAT if historial is None else historial)
    reg = reg or sec.Registro()
    salidas = []
    ahora = t0
    fin = t0 + timedelta(hours=hasta_horas)
    while ahora <= fin:
        d = sec.decidir(reg, historial, t0, ahora)
        if d.accion == "enviar":
            fijo = sec.texto_fijo(d.paso, historial, reg)
            if fijo is None:
                reg.omitidos.append(d.paso)
            else:
                clave, texto = fijo
                reg.enviados.append({"paso": d.paso, "en": ahora.isoformat(), "contenido": clave})
                historial.append(SimpleNamespace(role="assistant", content=texto))
                salidas.append((d.paso, sec.local(ahora), texto))
        elif d.accion == "omitir_paso":
            reg.omitidos.append(d.paso)
        elif d.accion == "terminar":
            break
        ahora += timedelta(minutes=paso_min)
    return salidas, reg


def horas(salidas):
    return [(p, t.strftime("%a %d %H:%M")) for p, t, _ in salidas]


# ------------------------------------------------------------- horario ---


def test_constantes_aprobadas():
    assert sec.HORA_APERTURA.hour == 6 and sec.HORA_APERTURA.minute == 0
    assert sec.CIERRE == {1: sec.time(22, 0), 2: sec.time(22, 0), 3: sec.time(22, 0)}
    assert sec.MAX_SEGUIMIENTOS == 3
    assert sec.SEPARACION_MINIMA == timedelta(hours=5)
    assert sec.MAX_POR_DIA == 3
    assert sec.LIMITE_VENTANA == timedelta(hours=23, minutes=30)
    assert sec.FIN_EDICION == bog(2027, 1, 12, 0)


@pytest.mark.parametrize("paso", [1, 2, 3])
@pytest.mark.parametrize(
    "dia",
    [
        (2026, 12, 24),  # jueves
        (2026, 12, 25),  # viernes, Navidad
        (2026, 12, 26),  # sábado
        (2026, 12, 27),  # domingo
        (2026, 12, 31),  # jueves
        (2027, 1, 1),  # viernes, Año Nuevo
        (2027, 1, 2),  # sábado
        (2027, 1, 3),  # domingo
        (2027, 1, 11),  # lunes de Reyes
    ],
)
def test_permitido_6am_a_10pm_todos_los_dias(paso, dia):
    y, m, d = dia
    assert not sec.permitido(paso, bog(y, m, d, 5, 59))
    assert sec.permitido(paso, bog(y, m, d, 6, 0))
    assert sec.permitido(paso, bog(y, m, d, 12, 0))
    assert sec.permitido(paso, bog(y, m, d, 21, 59))
    assert not sec.permitido(paso, bog(y, m, d, 22, 0))
    assert not sec.permitido(paso, bog(y, m, d, 23, 30))
    assert not sec.permitido(paso, bog(y, m, d, 0, 30))


def test_siguiente_permitido_salta_la_noche():
    assert sec.local(sec.siguiente_permitido(1, bog(2026, 12, 26, 22, 30))) == bog(2026, 12, 27, 6)
    assert sec.local(sec.siguiente_permitido(2, bog(2026, 12, 25, 3, 0))) == bog(2026, 12, 25, 6)
    assert sec.local(sec.siguiente_permitido(3, bog(2027, 1, 1, 23, 0))) == bog(2027, 1, 2, 6)


# ----------------------------------------------------------- escenarios ---


def test_escenario_ayer_1840():
    salidas, _ = simular(bog(2026, 12, 23, 18, 40))
    assert horas(salidas) == [(1, "Wed 23 19:40"), (2, "Thu 24 06:00"), (3, "Thu 24 11:00")]


def test_escenario_manana_0900():
    salidas, _ = simular(bog(2026, 12, 28, 9, 0))
    assert horas(salidas) == [(1, "Mon 28 10:00"), (2, "Mon 28 15:00"), (3, "Tue 29 06:00")]


def test_escribe_2130_paso1_a_las_6am():
    salidas, _ = simular(bog(2026, 12, 28, 21, 30))
    assert salidas[0][0] == 1
    assert sec.local(salidas[0][1]) == bog(2026, 12, 29, 6, 0)
    # Nada sale entre 10 p. m. y 6 a. m.
    for _, t, _ in salidas:
        assert sec.time(6, 0) <= t.time() < sec.time(22, 0)


def test_fin_de_semana_y_festivos_reciben_los_tres():
    for t0 in (bog(2026, 12, 24, 18, 40), bog(2026, 12, 25, 9), bog(2026, 12, 26, 10), bog(2026, 12, 27, 11), bog(2026, 12, 31, 18, 40), bog(2027, 1, 1, 9)):
        salidas, _ = simular(t0)
        assert [p for p, _, _ in salidas] == [1, 2, 3], (t0, horas(salidas))


def test_barrido_nunca_de_noche_orden_separacion_y_tope_diario():
    inicio = bog(2026, 12, 23, 0, 0)
    fallas = []
    for i in range(0, 19 * 24 * 2):  # cada 30 min, del 23 dic al 10 ene
        t0 = inicio + timedelta(minutes=30 * i)
        salidas, reg = simular(t0)
        pasos = [p for p, _, _ in salidas]
        if pasos != sorted(pasos) or len(set(pasos)) != len(pasos):
            fallas.append(("orden", t0, horas(salidas)))
        for _, t, _ in salidas:
            if not (sec.time(6, 0) <= t.time() < sec.time(22, 0)):
                fallas.append(("noche", t0, horas(salidas)))
            if t > t0 + sec.LIMITE_VENTANA or t >= sec.FIN_EDICION:
                fallas.append(("ventana", t0, horas(salidas)))
        tiempos = [t for _, t, _ in salidas]
        for a, b in zip(tiempos, tiempos[1:]):
            if b - a < timedelta(hours=5):
                fallas.append(("separacion", t0, horas(salidas)))
        dias = {}
        for t in tiempos:
            dias[t.date()] = dias.get(t.date(), 0) + 1
        if any(v > 3 for v in dias.values()):
            fallas.append(("tope", t0, horas(salidas)))
    assert not fallas, fallas[:5]


def test_barrido_todos_reciben_los_tres():
    """Con MAX_POR_DIA = 3 y el ajuste de madrugada, todos reciben los tres."""
    inicio = bog(2026, 12, 23, 0, 0)
    for i in range(0, 18 * 24 * 4):
        t0 = inicio + timedelta(minutes=15 * i)
        if t0 + sec.LIMITE_VENTANA >= sec.FIN_EDICION:
            continue
        salidas, _ = simular(t0)
        assert [p for p, _, _ in salidas] == [1, 2, 3], (t0, horas(salidas))


def test_noche_y_madrugada_reciben_los_tres():
    # 9:00 p. m. a 11:59 p. m.: los tres al día siguiente.
    assert horas(simular(bog(2026, 12, 28, 21, 0))[0]) == [(1, "Tue 29 06:00"), (2, "Tue 29 11:00"), (3, "Tue 29 16:00")]
    assert horas(simular(bog(2026, 12, 28, 23, 30))[0]) == [(1, "Tue 29 06:00"), (2, "Tue 29 11:00"), (3, "Tue 29 16:00")]
    # 12:00 a. m. a 6:29 a. m.: los tres el mismo día, cada 5 horas desde las 6:00 a. m.
    assert horas(simular(bog(2026, 12, 28, 0, 0))[0]) == [(1, "Mon 28 06:00"), (2, "Mon 28 11:00"), (3, "Mon 28 16:00")]
    assert horas(simular(bog(2026, 12, 28, 3, 0))[0]) == [(1, "Mon 28 06:00"), (2, "Mon 28 11:00"), (3, "Mon 28 16:00")]
    assert horas(simular(bog(2026, 12, 28, 6, 15))[0]) == [(1, "Mon 28 07:15"), (2, "Mon 28 12:15"), (3, "Mon 28 17:15")]
    # Desde las 6:30 a. m. el paso 3 vuelve a ser al día siguiente a las 6:00 a. m.
    assert horas(simular(bog(2026, 12, 28, 6, 30))[0]) == [(1, "Mon 28 07:30"), (2, "Mon 28 12:30"), (3, "Tue 29 06:00")]
    # Fin de año y festivo.
    assert [p for p, _, _ in simular(bog(2026, 12, 31, 23, 0))[0]] == [1, 2, 3]


def test_diurno_sin_cambios():
    assert horas(simular(bog(2026, 12, 23, 18, 40))[0]) == [(1, "Wed 23 19:40"), (2, "Thu 24 06:00"), (3, "Thu 24 11:00")]
    assert horas(simular(bog(2026, 12, 28, 9, 0))[0]) == [(1, "Mon 28 10:00"), (2, "Mon 28 15:00"), (3, "Tue 29 06:00")]


# -------------------------------------------------------------- paradas ---


def test_parada_pagado_en_registro():
    _, reg = simular(bog(2026, 12, 28, 9), reg=sec.Registro(pagado=True))
    assert reg.enviados == []


def test_parada_no_mas_en_registro():
    _, reg = simular(bog(2026, 12, 28, 9), reg=sec.Registro(no_mas=True))
    assert reg.enviados == []


def test_parada_dijo_que_pago():
    h = CHAT + hl(("user", "Listo, ya pagué"))
    salidas, _ = simular(bog(2026, 12, 28, 9), historial=h)
    assert salidas == []


def test_parada_dijo_no_mas():
    h = CHAT + hl(("user", "No me interesa, gracias"))
    salidas, _ = simular(bog(2026, 12, 28, 9), historial=h)
    assert salidas == []


def test_parada_despedida():
    h = CHAT + hl(("user", "Muchas gracias"))
    salidas, _ = simular(bog(2026, 12, 28, 9), historial=h)
    assert salidas == []


def test_lo_voy_a_pensar_solo_paso_3_al_dia_siguiente():
    h = CHAT + hl(("user", "Gracias, lo voy a pensar"))
    salidas, _ = simular(bog(2026, 12, 28, 9), historial=h)
    assert horas(salidas) == [(3, "Tue 29 06:00")]


def test_fin_de_edicion_12_enero():
    salidas, _ = simular(bog(2027, 1, 11, 20, 0))
    for _, t, _ in salidas:
        assert t < sec.FIN_EDICION
    d = sec.decidir(sec.Registro(), CHAT, bog(2027, 1, 11, 20), bog(2027, 1, 12, 7))
    assert d.accion == "terminar"
    assert sec.proxima_programacion(sec.Registro(), CHAT, bog(2027, 1, 11, 20), bog(2027, 1, 12, 7)) is None


def test_ventana_23h30():
    t0 = bog(2026, 12, 28, 9)
    d = sec.decidir(sec.Registro(), CHAT, t0, t0 + timedelta(hours=23, minutes=31))
    assert d.accion == "terminar"
    salidas, _ = simular(t0, hasta_horas=48)
    assert all(t <= t0 + sec.LIMITE_VENTANA for _, t, _ in salidas)


def test_maximo_tres():
    reg = sec.Registro(enviados=[
        {"paso": 1, "en": bog(2026, 12, 28, 10).isoformat(), "contenido": "programa"},
        {"paso": 2, "en": bog(2026, 12, 28, 15).isoformat(), "contenido": "video"},
        {"paso": 3, "en": bog(2026, 12, 29, 6).isoformat(), "contenido": "resumen_final"},
    ])
    assert sec.decidir(reg, CHAT, bog(2026, 12, 28, 9), bog(2026, 12, 29, 8)).accion == "terminar"


# --------------------------------------------------------------- textos ---

TEXTO_2_APROBADO = (
    "Por si quieres ver en acción lo que vamos a trabajar en la masterclass del *martes 12 de enero*, aquí tienes un video de 3 minutos donde el Ing. Daniel Medina mide con IA los pisos de un centro de salud en AutoCAD:\n"
    "https://iaobra.lat/#proceso\n"
    "\n"
    "En la sesión en vivo haces ese recorrido completo en un proyecto real de 10 a 15 actividades, desde los planos hasta las cantidades, los precios unitarios y el costo total en Excel, para dejar de tardar semanas armando un presupuesto.\n"
    "\n"
    "Si te queda alguna duda, me escribes por aquí."
)
TEXTO_3_APROBADO = (
    "Te escribo por última vez para dejarte un dato práctico de la masterclass *Costos y presupuestos de obra con IA*: es el *martes 12 de enero*, queda grabada por *1 año* con todos los archivos y la guía paso a paso (plantillas, memorias de cálculo y scripts), y el valor de *98 USD* se mantiene hasta el *11 de enero*.\n"
    "\n"
    "Si no puedes conectarte en vivo, la ves después a tu ritmo. Si tienes alguna pregunta o quieres el enlace de inscripción, me escribes por aquí cuando quieras."
)


def test_textos_exactos_y_orden():
    salidas, reg = simular(bog(2026, 12, 28, 9))
    assert [p for p, _, _ in salidas] == [1, 2, 3]
    assert salidas[0][2] == sec.texto_1(CHAT)
    assert salidas[1][2] == TEXTO_2_APROBADO
    assert salidas[2][2] == TEXTO_3_APROBADO
    assert [e["contenido"] for e in reg.enviados] == ["programa", "video", "resumen_final"]


def test_textos_iguales_para_todo_perfil():
    perfiles = [
        CHAT,
        CHAT + hl(("user", "Soy arquitecta y mido en AutoCAD"), ("assistant", "El valor es de *98 USD*.")),
        CHAT + hl(("user", "Soy director de una constructora"), ("assistant", "Aquí está el enlace: https://whop.com/x")),
        CHAT + hl(("assistant", "Te comparto el video https://iaobra.lat/#proceso")),
        CHAT + hl(("user", "Los cambios de cantidades me toman mucho tiempo")),
    ]
    for h in perfiles:
        reg = sec.Registro()
        assert sec.texto_fijo(2, h, reg)[1] == TEXTO_2_APROBADO
        assert sec.texto_fijo(3, h, reg)[1] == TEXTO_3_APROBADO


def test_seguimiento_1_fecha_por_pais():
    t = sec.texto_fijo(1, CHAT, sec.Registro())[1]
    assert "7:00 p. m.* hora Colombia" in t
    assert "7:00 p. m.* hora Colombia" in sec.texto_fijo(1, CHAT, sec.Registro(), {"geo": "Perú"})[1] or "en Perú" in sec.texto_fijo(1, CHAT, sec.Registro(), {"geo": "Perú"})[1]
    assert "en Perú" in sec.texto_fijo(1, CHAT + hl(("user", "Escribo desde Perú")), sec.Registro())[1]
    assert "hora de Ciudad de México" in sec.texto_fijo(1, CHAT, sec.Registro(), {"geo": "México"})[1]
    assert "9:00 p. m.* en Chile" in sec.texto_fijo(1, CHAT, sec.Registro(), {"pais": "Chile"})[1]


def test_video_ya_visto_en_chat_no_bloquea_el_seguimiento_2():
    h = CHAT + hl(("assistant", "Aquí puedes ver el proceso: https://iaobra.lat/#proceso"))
    salidas, _ = simular(bog(2026, 12, 28, 9), historial=h)
    assert [p for p, _, _ in salidas] == [1, 2, 3]


def test_no_repite_un_seguimiento_ya_enviado():
    reg = sec.Registro(enviados=[{"paso": 3, "en": bog(2026, 12, 28, 10).isoformat(), "contenido": "video"}])
    # Si el paso 2 ya salió antes con la clave "video", no se repite.
    assert sec.texto_fijo(2, CHAT, reg) is None
    reg2 = sec.Registro(enviados=[{"paso": 1, "en": "x", "contenido": "programa"}])
    assert sec.texto_fijo(2, CHAT, reg2) is not None


def test_conversacion_con_seguimientos_viejos_no_repite_el_video():
    # Registro de antes del cambio: paso 1 programa, paso 2 idea, paso 3 video.
    reg = sec.Registro(enviados=[
        {"paso": 1, "en": bog(2026, 12, 23, 19, 40).isoformat(), "contenido": "programa"},
        {"paso": 2, "en": bog(2026, 12, 24, 6, 0).isoformat(), "contenido": "idea"},
    ])
    h = CHAT + hl(("assistant", sec.TEXTO_3_VIDEO))
    assert sec.texto_fijo(3, h, reg)[1] == TEXTO_3_APROBADO


EMOJI = re.compile("[\U0001F300-\U0001FAFF\u2600-\u27BF\u2B50\u2705\u274C]")


@pytest.mark.parametrize("texto", [sec.TEXTO_1, sec.TEXTO_2, sec.TEXTO_3])
def test_reglas_de_marca(texto):
    t = a_whatsapp(texto.format(fecha="x") if "{fecha}" in texto else texto)
    assert not re.search(r"\bAPU", t)
    assert "gratis" not in t.lower()
    assert not EMOJI.search(t)
    assert "\u2014" not in t and "\u2013" not in t
    assert "¿" not in t and "?" not in t


def test_texto_1_sin_cambios():
    import pathlib
    viejo = pathlib.Path(__file__).resolve().parents[2] / "original" / "seguimiento_secuencia.py"
    if not viejo.exists():
        pytest.skip("sin copia original")
    ns = {}
    src = viejo.read_text()
    exec(compile(src, str(viejo), "exec"), ns)
    assert ns["TEXTO_1"] == sec.TEXTO_1


# ------------------------------------------------------- compatibilidad ---


def test_firmas_que_usan_otros_modulos():
    assert list(inspect.signature(sec.texto_fijo).parameters) == ["paso", "historial", "reg", "ficha"]
    assert list(inspect.signature(sec.proxima_programacion).parameters) == ["reg", "historial", "ultimo_inbound", "ahora"]
    assert list(inspect.signature(sec.decidir).parameters) == ["reg", "historial", "ultimo_inbound", "ahora"]
    for nombre in ("Registro", "HISTORIAL", "MAX_SEGUIMIENTOS", "dijo_no_mas_texto", "dijo_que_pago_texto", "dijo_que_pago", "enlace_enviado", "pais_conocido"):
        assert hasattr(sec, nombre), nombre
    from app.preguntas_tras_enlace import quitar_preguntas_tras_enlace  # importa desde seguimiento_secuencia
    assert callable(quitar_preguntas_tras_enlace)
    import app.followup, app.turn  # noqa: F401
