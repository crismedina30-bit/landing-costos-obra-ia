"""Después del enlace de pago, el agente responde y no sigue preguntando.

Regla pedida por Daniel (23 dic 2026): tras enviar el enlace de pago, el agente
responde lo que la persona pregunte y no hace otra pregunta, salvo que necesite
un dato para contestar. El modelo no siempre la cumple, así que aquí se aplica
de forma determinista sobre la respuesta ya redactada.

Se quitan las oraciones interrogativas, salvo:
- las que piden el país, si el país todavía no se conoce;
- todo, si la persona dijo que pagó o mandó comprobante (ahí se piden datos);
- todo, si la respuesta pasa a una persona o trae una despedida de pase.
Una URL nunca cuenta como pregunta (youtube.com/watch?v=...) ni se borra: la
oración que la lleva se conserva siempre, aunque sea una pregunta. Si una
pregunta sigue a un enlace en el mismo renglón («.../#proceso ¿Tú cómo...?»),
se separa y se quita solo la pregunta.
Si al quitar no queda nada, se usa un cierre corto sin pregunta.
"""
from __future__ import annotations

import re
from typing import Any

from app.formato import _ABRE, _CIERRA, _MARCA, _URL, _url_suelta
from app.seguimiento_secuencia import dijo_que_pago, enlace_enviado, pais_conocido

ENLACE = re.compile(r"whop\.com/", re.I)
PREGUNTA_PAIS = re.compile(r"pa[ií]s", re.I)
PASE = re.compile(r"te paso|lo paso|la paso|valentina|paso con", re.I)
CIERRE = "Con gusto. Cualquier duda que te salga, me escribes por aquí."

# Corta después de . ! ? seguidos de espacio, y también justo antes de un «¿»
# (así una pregunta pegada a un enlace, a dos puntos o a otra frase se separa).
_CORTE = re.compile(r"(?<=[.!?])\s+|\s+(?=¿)")
# Lo que cuenta como enlace aunque no traiga https://
_ENLACE_SUELTO = re.compile(
    r"(?:https?://|www\.)\S+"
    r"|\b(?:[\w-]+\.)+(?:com|lat|co|net|org|io|me|app|link|ly|be|ai)\b(?:/\S*)?",
    re.I,
)


def _oraciones(parrafo: str) -> list[str]:
    return [p for p in _CORTE.split(parrafo.strip()) if p]


def _apartar_urls(texto: str) -> tuple[str, list[str]]:
    """Cambia cada URL por una marca, para que su «?» no parezca pregunta."""
    urls: list[str] = []

    def guardar(url: str) -> str:
        urls.append(url)
        return f"{_ABRE}{len(urls) - 1}{_CIERRA}"

    return _URL.sub(lambda m: _url_suelta(m.group(0), guardar), texto), urls


def _lleva_enlace(oracion: str) -> bool:
    return _ABRE in oracion or bool(_ENLACE_SUELTO.search(oracion))


def quitar_preguntas_tras_enlace(
    texto: str,
    historial: list[Any],
    ficha: dict[str, Any] | None = None,
    handoff: bool = False,
) -> str:
    if not texto or handoff:
        return texto
    if ENLACE.search(texto):
        return texto  # es el mensaje que lleva el enlace
    previos_agente = [m for m in historial if m.role == "assistant"]
    if not enlace_enviado(previos_agente):
        return texto
    if dijo_que_pago(historial) or PASE.search(texto):
        return texto
    pais = pais_conocido(historial, ficha)
    cambio = False
    parrafos_nuevos = []
    marcado, urls = _apartar_urls(texto)
    for parrafo in marcado.split("\n"):
        if not parrafo.strip():
            parrafos_nuevos.append(parrafo)
            continue
        quedan = []
        for o in _oraciones(parrafo):
            es_pregunta = "?" in o or "¿" in o
            if (
                es_pregunta
                and not _lleva_enlace(o)
                and not (pais is None and PREGUNTA_PAIS.search(o))
            ):
                cambio = True
                continue
            quedan.append(o)
        parrafos_nuevos.append(" ".join(quedan))
    if not cambio:
        return texto
    nuevo = "\n".join(parrafos_nuevos)
    nuevo = re.sub(r"\n{3,}", "\n\n", nuevo).strip()
    nuevo = _MARCA.sub(lambda m: urls[int(m.group(1))], nuevo)
    # Garantía final: ningún enlace del texto original puede desaparecer.
    antes = [u for u in _ENLACE_SUELTO.findall(texto)]
    if any(u.rstrip(".,;:") not in nuevo for u in antes):
        return texto
    return nuevo or CIERRE
