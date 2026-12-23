"""Después del enlace de pago, el agente responde y no sigue preguntando.

Regla pedida por Daniel (23 dic 2026): tras enviar el enlace de pago, el agente
responde lo que la persona pregunte y no hace otra pregunta, salvo que necesite
un dato para contestar. El modelo no siempre la cumple, así que aquí se aplica
de forma determinista sobre la respuesta ya redactada.

Se quitan las oraciones interrogativas, salvo:
- las que piden el país, si el país todavía no se conoce;
- todo, si la persona dijo que pagó o mandó comprobante (ahí se piden datos);
- todo, si la respuesta pasa a una persona o trae una despedida de pase.
Si al quitar no queda nada, se usa un cierre corto sin pregunta.
"""
from __future__ import annotations

import re
from typing import Any

from app.seguimiento_secuencia import dijo_que_pago, enlace_enviado, pais_conocido

ENLACE = re.compile(r"whop\.com/", re.I)
PREGUNTA_PAIS = re.compile(r"pa[ií]s", re.I)
PASE = re.compile(r"te paso|lo paso|la paso|valentina|paso con", re.I)
CIERRE = "Con gusto. Cualquier duda que te salga, me escribes por aquí."


def _oraciones(parrafo: str) -> list[str]:
    return [p for p in re.split(r"(?<=[.!?])\s+", parrafo.strip()) if p]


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
    for parrafo in texto.split("\n"):
        if not parrafo.strip():
            parrafos_nuevos.append(parrafo)
            continue
        quedan = []
        for o in _oraciones(parrafo):
            es_pregunta = "?" in o or "¿" in o
            if es_pregunta and not (pais is None and PREGUNTA_PAIS.search(o)):
                cambio = True
                continue
            quedan.append(o)
        parrafos_nuevos.append(" ".join(quedan))
    if not cambio:
        return texto
    nuevo = "\n".join(parrafos_nuevos)
    nuevo = re.sub(r"\n{3,}", "\n\n", nuevo).strip()
    return nuevo or CIERRE
