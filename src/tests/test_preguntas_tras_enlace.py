"""Después del enlace de pago, se quitan las preguntas que sobran."""
from types import SimpleNamespace

from app.preguntas_tras_enlace import CIERRE, quitar_preguntas_tras_enlace

ENLACE = "Aquí te inscribes:\nhttps://whop.com/facebook-6c2d/masterclass-presupuestos/\nSi te queda alguna duda, me dices."


def hl(*pares):
    return [SimpleNamespace(role=r, content=c) for r, c in pares]


# Prueba manual de Daniel, 23 dic, después del enlace.
MANUAL = hl(
    ("user", "Perú"),
    ("assistant", ENLACE),
    ("user", "y que va a ver en la clase"),
)


def test_quita_pregunta_repetida_de_la_prueba_manual():
    t = "Va en ese orden: lectura de planos y memoria técnica en Excel. ¿Hoy sacas las cantidades a mano o con algún programa?"
    assert quitar_preguntas_tras_enlace(t, MANUAL) == "Va en ese orden: lectura de planos y memoria técnica en Excel."
    t = "Que bueno. Cualquier duda que te salga, me escribes por aquí. ¿Estás presupuestando obras de urbanismo ahora mismo?"
    assert quitar_preguntas_tras_enlace(t, MANUAL) == "Que bueno. Cualquier duda que te salga, me escribes por aquí."
    t = "¿Y qué es lo que más te frena en esas de urbanismo: las cantidades o los precios unitarios?"
    assert quitar_preguntas_tras_enlace(t, MANUAL) == CIERRE


def test_antes_del_enlace_no_toca_nada():
    h = hl(("user", "Hola"), ("assistant", "¿A qué te dedicas en obra?"))
    t = "Como director, te sirve para sustentar. ¿Qué te da más trabajo hoy?"
    assert quitar_preguntas_tras_enlace(t, h) == t


def test_el_mensaje_con_el_enlace_conserva_la_pregunta_de_pais():
    h = hl(("user", "Soy residente, pásame el link"))
    t = "Claro. Aquí te inscribes:\nhttps://whop.com/checkout/plan_aPMhONdKnJK6w/\n¿Desde qué país escribes?"
    assert quitar_preguntas_tras_enlace(t, h) == t


def test_pregunta_de_pais_si_no_se_conoce():
    h = hl(("user", "pásame el link"), ("assistant", "Aquí te inscribes:\nhttps://whop.com/checkout/plan_aPMhONdKnJK6w/"))
    t = "Para decirte tu hora local necesito saberlo. ¿Desde qué país escribes?"
    assert quitar_preguntas_tras_enlace(t, h) == t
    assert quitar_preguntas_tras_enlace(t, h, {"geo": "Perú"}) == "Para decirte tu hora local necesito saberlo."


def test_despues_de_pagar_pide_los_datos():
    h = MANUAL + hl(("user", "ya pagué"))
    t = "¡Gracias! Para agregarte al grupo, ¿me compartes tu nombre completo, correo y número de WhatsApp?"
    assert quitar_preguntas_tras_enlace(t, h) == t


def test_pase_no_se_toca():
    t = "Listo, te paso con Valentina. ¿Te parece bien?"
    assert quitar_preguntas_tras_enlace(t, MANUAL, handoff=True) == t
