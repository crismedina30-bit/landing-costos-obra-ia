"""Secuencia de tres seguimientos (propuesta del 23 dic 2026 y decisión de las 9:05 a. m.)."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import httpx

from app import seguimiento_secuencia as sec
from app.followup import FollowupWorker
from tests.conftest import CRM_CONV_ID, CRM_URL, IDENTITY, crm_context, make_ctx

TZ = sec.TZ


def bog(y, m, d, hh, mm=0):
    return datetime(y, m, d, hh, mm, tzinfo=TZ)


def hl(*pares):
    return [SimpleNamespace(role=r, content=c) for r, c in pares]


def fmt(dt):
    return None if dt is None else sec.local(dt).strftime("%a %d %H:%M")


# ------------------------------------------------------------ horarios ---


def test_ejemplo_lunes_9am():
    t0 = bog(2026, 12, 28, 9)
    assert fmt(sec.hora_objetivo(1, t0, [])) == "Mon 28 10:00"
    assert fmt(sec.hora_objetivo(2, t0, [bog(2026, 12, 28, 10)])) == "Mon 28 15:00"
    assert fmt(sec.hora_objetivo(3, t0, [bog(2026, 12, 28, 10), bog(2026, 12, 28, 15)])) == "Tue 29 06:00"


def test_ejemplo_lunes_9pm():
    t0 = bog(2026, 12, 28, 21)
    s1 = sec.hora_objetivo(1, t0, [])
    assert fmt(s1) == "Tue 29 06:00"
    s2 = sec.hora_objetivo(2, t0, [s1])
    assert fmt(s2) == "Tue 29 11:00"
    # Con MAX_POR_DIA = 3 (24 dic 2026), el 3 sale el mismo martes.
    assert fmt(sec.hora_objetivo(3, t0, [s1, s2])) == "Tue 29 16:00"


def test_ejemplo_viernes_3pm():
    t0 = bog(2027, 1, 8, 15)
    assert fmt(sec.hora_objetivo(1, t0, [])) == "Fri 08 16:00"
    # Desde el 24 dic 2026 salen todos los días, fines de semana incluidos.
    assert fmt(sec.hora_objetivo(2, t0, [bog(2027, 1, 8, 16)])) == "Fri 08 21:00"
    assert fmt(sec.hora_objetivo(3, t0, [bog(2027, 1, 8, 16), bog(2027, 1, 8, 21)])) == "Sat 09 06:00"


def test_festivos_solo_sale_el_1():
    # Jueves 24 dic 8 p. m.: el 1 sale esa misma noche a las 9 p. m. (cierre 10 p. m.).
    t0 = bog(2026, 12, 24, 20)
    assert fmt(sec.hora_objetivo(1, t0, [])) == "Thu 24 21:00"
    # Desde el 24 dic 2026 salen todos los días, festivos y fines de semana incluidos.
    assert sec.permitido(2, bog(2026, 12, 25, 10))
    assert sec.permitido(3, bog(2027, 1, 11, 10))  # lunes de Reyes
    assert sec.permitido(2, bog(2026, 12, 26, 10))  # sábado
    assert sec.permitido(1, bog(2026, 12, 26, 10))
    assert sec.permitido(1, bog(2026, 12, 26, 20))
    assert not sec.permitido(1, bog(2026, 12, 26, 22))
    assert sec.permitido(2, bog(2026, 12, 28, 18))


def test_nada_desde_el_12_de_enero():
    reg = sec.Registro()
    d = sec.decidir(reg, hl(("user", "hola")), bog(2027, 1, 11, 23), bog(2027, 1, 12, 0, 30))
    assert d.accion == "terminar"


# ------------------------------------------------------------- paradas ---


def test_paradas():
    t0 = bog(2026, 12, 28, 9)
    ahora = bog(2026, 12, 28, 10, 5)
    casos = {
        "no me interesa, gracias": "terminar",
        "ya pagué": "terminar",
        "muchas gracias": "terminar",
    }
    for texto, esperado in casos.items():
        assert sec.decidir(sec.Registro(), hl(("user", texto)), t0, ahora).accion == esperado, texto
    assert sec.decidir(sec.Registro(no_mas=True), hl(("user", "hola")), t0, ahora).accion == "terminar"
    tres = sec.Registro(enviados=[{"paso": i, "en": t0.isoformat(), "contenido": "x"} for i in (1, 2, 3)])
    assert sec.decidir(tres, hl(("user", "hola")), t0, ahora).accion == "terminar"
    assert sec.decidir(sec.Registro(), hl(("user", "hola")), t0, t0 + timedelta(hours=23, minutes=45)).accion == "terminar"


def test_lo_voy_a_pensar_solo_el_del_dia_siguiente():
    h = hl(("user", "Mmmm quiero pensarlo"))
    assert sec._paso_pendiente(sec.Registro(), h) == 3


def test_no_mas_persiste_aunque_luego_escriba():
    reg = sec.Registro(no_mas=True)
    assert sec.proxima_programacion(reg, hl(("user", "hola otra vez")), bog(2026, 12, 28, 9), bog(2026, 12, 28, 9)) is None


# -------------------------------------------------------------- textos ---

SALUDO = hl(
    ("user", "Hola"),
    ("assistant", "Hola, ¿cómo estás? Este es el WhatsApp del equipo del Ing. Daniel Medina. Para contarte lo que más te sirve, ¿cuál es tu caso?"),
)


def test_seguimiento_1_solo_saludo_sin_pais():
    clave, texto = sec.texto_fijo(1, SALUDO, sec.Registro())
    assert clave == "programa"
    assert "a las *7:00 p. m.* hora Colombia" in texto
    assert texto.endswith("Aquí está todo el programa:\nhttps://iaobra.lat")
    assert "whop" not in texto.lower()
    assert "98" not in texto
    assert "?" not in texto and "¿" not in texto
    assert "—" not in texto


def test_seguimiento_1_con_pais_en_ficha_o_chat():
    _, t_pe = sec.texto_fijo(1, SALUDO, sec.Registro(), {"geo": "Perú"})
    assert "a las *7:00 p. m.* en Perú" in t_pe
    h = hl(("user", "Hola, soy de México"))
    _, t_mx = sec.texto_fijo(1, h, sec.Registro())
    assert "a las *6:00 p. m.* hora de Ciudad de México" in t_mx
    _, t_cl = sec.texto_fijo(1, hl(("user", "hola")), sec.Registro(), {"geo": "Chile"})
    assert "a las *9:00 p. m.* en Chile" in t_cl
    _, t_es = sec.texto_fijo(1, hl(("user", "hola")), sec.Registro(), {"geo": "España"})
    assert "*miércoles 13 de enero*, a la *1:00 a. m.* en España" in t_es
    _, t_bo = sec.texto_fijo(1, hl(("user", "escribo desde Bolivia")), sec.Registro())
    assert "a las *8:00 p. m.* en Bolivia" in t_bo


def test_seguimiento_2_idea_util_sin_pregunta_ni_programa():
    reg = sec.Registro(enviados=[{"paso": 1, "en": "x", "contenido": "programa"}])
    clave, texto = sec.texto_fijo(2, SALUDO, reg)
    assert clave == "video" and texto == sec.TEXTO_2
    assert "?" not in texto
    h = hl(
        ("user", "Soy director de una obra"),
        ("assistant", "¿Qué te da más trabajo hoy, los cambios o sustentar los números?"),
        ("user", "Cambios"),
    )
    assert sec.texto_fijo(2, h, reg)[1] == sec.TEXTO_2
    h2 = h + hl(("assistant", "Aquí te inscribes:\nhttps://whop.com/checkout/plan_aPMhONdKnJK6w/"))
    t2 = sec.texto_fijo(2, h2, reg)[1]
    assert t2 == sec.TEXTO_2
    assert "whop" not in t2 and "?" not in t2


def test_seguimiento_3_video_o_testimonio():
    reg = sec.Registro(enviados=[{"paso": 1, "en": "x", "contenido": "programa"}, {"paso": 2, "en": "x", "contenido": "idea"}])
    clave, texto = sec.texto_fijo(3, SALUDO, reg)
    assert clave == "resumen_final" and texto == sec.TEXTO_3
    h = SALUDO + hl(("user", "Soy director de una obra"), ("assistant", "Son *98 USD*."))
    clave, texto = sec.texto_fijo(3, h, reg)
    assert clave == "resumen_final" and texto == sec.TEXTO_3
    h = SALUDO + hl(("user", "Soy arquitecta"), ("assistant", "Son *98 USD*."))
    clave, texto = sec.texto_fijo(3, h, reg)
    assert clave == "resumen_final" and texto == sec.TEXTO_3
    for t in (texto,):
        assert "¿" not in t and "whop" not in t


# ------------------------------------------------- worker de punta a punta ---


async def preparar(ctx, mensajes, ultimo_inbound, due):
    conv = await ctx.store.get_or_create_conversation(IDENTITY)
    for rol, txt in mensajes:
        await ctx.store.add_message(conv.id, rol, txt)
    await ctx.store.update_conversation(
        conv.id,
        crm_conversation_id=CRM_CONV_ID,
        greeted=True,
        last_inbound_at=ultimo_inbound,
        followup_due_at=due,
    )
    return conv


def enviados(mock):
    return [json.loads(c.request.content)["text"] for c in mock.calls]


async def test_worker_secuencia_completa_lunes(respx_mock):
    ctx = make_ctx()
    t0 = bog(2026, 12, 28, 9).astimezone(timezone.utc)
    conv = await preparar(ctx, [("user", "Hola"), ("assistant", "Hola, ¿cómo estás? ¿Cuál es tu caso?")], t0, t0 + timedelta(hours=1))
    respx_mock.get(f"{CRM_URL}/api/bot/context").mock(return_value=httpx.Response(200, json=crm_context()))
    msg = respx_mock.post(f"{CRM_URL}/api/bot/messages").mock(return_value=httpx.Response(200, json={"messageId": "m"}))
    w = FollowupWorker(ctx)

    await w.tick(bog(2026, 12, 28, 9, 30))
    assert msg.call_count == 0  # todavía no es la hora
    await w.tick(bog(2026, 12, 28, 10, 0))
    assert msg.call_count == 1
    assert "Aquí está todo el programa" in enviados(msg)[0]
    assert ctx.llm.calls == []  # textos fijos: no se gasta IA
    c = ctx.store.conversations[conv.id]
    assert fmt(c.followup_due_at) == "Mon 28 15:00"

    await w.tick(bog(2026, 12, 28, 15, 0))
    assert msg.call_count == 2
    assert enviados(msg)[1] == sec.TEXTO_2
    assert fmt(ctx.store.conversations[conv.id].followup_due_at) == "Tue 29 06:00"

    await w.tick(bog(2026, 12, 29, 6, 0))
    assert msg.call_count == 3
    assert enviados(msg)[2] == sec.TEXTO_3
    assert ctx.store.conversations[conv.id].followup_due_at is None

    await w.tick(bog(2026, 12, 29, 12, 0))
    assert msg.call_count == 3  # nunca un cuarto
    await ctx.crm.aclose()


async def test_worker_no_sale_de_noche_y_espera_las_8(respx_mock):
    ctx = make_ctx()
    t0 = bog(2026, 12, 28, 21).astimezone(timezone.utc)
    conv = await preparar(ctx, [("user", "Hola")], t0, t0 + timedelta(hours=1))
    respx_mock.get(f"{CRM_URL}/api/bot/context").mock(return_value=httpx.Response(200, json=crm_context()))
    msg = respx_mock.post(f"{CRM_URL}/api/bot/messages").mock(return_value=httpx.Response(200, json={"messageId": "m"}))
    w = FollowupWorker(ctx)
    # Si por alguna razón despierta a las 10 p. m., no envía: espera a las 6 a. m.
    await ctx.store.update_conversation(conv.id, followup_due_at=bog(2026, 12, 28, 22))
    await w.tick(bog(2026, 12, 28, 22, 0))
    assert msg.call_count == 0
    assert fmt(ctx.store.conversations[conv.id].followup_due_at) == "Tue 29 06:00"
    await w.tick(bog(2026, 12, 29, 6, 0))
    assert msg.call_count == 1
    await ctx.crm.aclose()


async def test_worker_para_si_paso_a_valentina(respx_mock):
    ctx = make_ctx()
    t0 = bog(2026, 12, 28, 9).astimezone(timezone.utc)
    conv = await preparar(ctx, [("user", "Hola")], t0, t0 + timedelta(hours=1))
    respx_mock.get(f"{CRM_URL}/api/bot/context").mock(return_value=httpx.Response(200, json=crm_context(ai_enabled=False)))
    msg = respx_mock.post(f"{CRM_URL}/api/bot/messages").mock(return_value=httpx.Response(200, json={"messageId": "m"}))
    await FollowupWorker(ctx).tick(bog(2026, 12, 28, 10, 0))
    assert msg.call_count == 0
    assert ctx.store.conversations[conv.id].followup_due_at is None
    await ctx.crm.aclose()


async def test_worker_para_si_dijo_que_no_le_interesa(respx_mock):
    ctx = make_ctx()
    t0 = bog(2026, 12, 28, 9).astimezone(timezone.utc)
    conv = await preparar(ctx, [("user", "no me interesa")], t0, t0 + timedelta(hours=1))
    msg = respx_mock.post(f"{CRM_URL}/api/bot/messages").mock(return_value=httpx.Response(200, json={"messageId": "m"}))
    await FollowupWorker(ctx).tick(bog(2026, 12, 28, 10, 0))
    assert msg.call_count == 0
    c = ctx.store.conversations[conv.id]
    assert c.followup_due_at is None and sec.Registro.from_json(c.followup_seq).no_mas
    await ctx.crm.aclose()


async def test_worker_si_la_persona_respondio_no_sale(respx_mock):
    ctx = make_ctx()
    t0 = bog(2026, 12, 28, 9).astimezone(timezone.utc)
    conv = await preparar(ctx, [("user", "Hola")], t0, None)  # el turno borró la hora al llegar el mensaje
    msg = respx_mock.post(f"{CRM_URL}/api/bot/messages").mock(return_value=httpx.Response(200, json={"messageId": "m"}))
    await FollowupWorker(ctx).tick(bog(2026, 12, 28, 10, 0))
    assert msg.call_count == 0
    await ctx.crm.aclose()
