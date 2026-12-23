"""Seguimiento: hasta TRES mensajes si la persona se quedó callada, dentro de 24 h.

Secuencia (propuesta del 23 dic 2026), contada desde el último mensaje de la persona:
  1. 1 hora después: información completa y organizada de la masterclass, con
     https://iaobra.lat al final. Sin enlace de pago, sin precio y sin pregunta.
  2. 6 horas después: una idea útil sobre lo hablado, sin pregunta y sin enlace de pago.
  3. Al día siguiente desde las 8 a. m.: video o testimonio, texto fijo, sin pregunta.
Horario Colombia: el 1 todos los días de 8 a. m. a 8 p. m.; el 2 y el 3 solo
lunes a viernes no festivos de 8 a. m. a 6 p. m. Mínimo 5 horas entre uno y otro,
máximo dos por día, nada después de 23 h 30 min del último mensaje de la persona.

Loop asyncio cada 60 s. `followup_due_at` es la hora del siguiente seguimiento.
Para no repetir un envío, antes de enviar se borra `followup_due_at`; después se
guarda el registro y se programa el siguiente. Si la persona escribió mientras
tanto, no sale nada: su turno vuelve a programar.
Se omite con log si la IA está pausada (handoff, alguien escribió a mano) o la
ventana está cerrada.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from typing import Any

from app import seguimiento_secuencia as sec
from app.crm import CrmConflict, CrmError
from app.formato import a_whatsapp
from app.state import AppContext, Conversation, utcnow
from app.multiorg import ctx_de_organizacion
from app.turn import conversation_lock

logger = logging.getLogger("nea.followup")


def _registro(conv: Conversation) -> sec.Registro:
    reg = sec.Registro.from_json(conv.followup_seq)
    if not conv.followup_seq and conv.followup_sent:
        # Conversación que ya recibió el empujón único anterior.
        reg.enviados.append({"paso": 1, "en": utcnow().isoformat(), "contenido": "anterior"})
    return reg


class FollowupWorker:
    INTERVAL = 60.0

    def __init__(self, ctx: AppContext) -> None:
        self._ctx = ctx

    async def run(self) -> None:
        while True:
            await asyncio.sleep(self.INTERVAL)
            try:
                await self.tick()
            except Exception:
                logger.exception("followup: fallo en el barrido")

    async def tick(self, now: datetime | None = None) -> None:
        if self._ctx.settings.cloud_mode:
            return  # Cloud coordination is opt-in and durable in the CRM, never a second sender.
        now = now or utcnow()
        for conv in await self._ctx.store.due_followups(now):
            try:
                ultimo_inbound = conv.last_inbound_at
                ctx = ctx_de_organizacion(
                    self._ctx, conv.organization_id, conv.organization_slug
                )
                if ctx is None:
                    logger.error(
                        "followup %s: sin organización conocida — omitido",
                        conv.wa_identity,
                    )
                    continue
                async with conversation_lock(self._ctx, conv.wa_identity):
                    await self._paso(ctx, conv, ultimo_inbound, now)
            except Exception:
                logger.exception("followup de %s falló", conv.wa_identity)

    async def _guardar(
        self, ctx: AppContext, conv: Conversation, reg: sec.Registro, due: datetime | None
    ) -> None:
        await ctx.store.guardar_seguimiento(conv.id, reg.to_json(), due)

    async def _siguiente(
        self,
        ctx: AppContext,
        conv: Conversation,
        reg: sec.Registro,
        historial: list[Any],
        ultimo_inbound: datetime | None,
        ahora: datetime,
    ) -> None:
        due = None
        if ultimo_inbound is not None:
            due = sec.proxima_programacion(reg, historial, ultimo_inbound, ahora)
        await self._guardar(ctx, conv, reg, due)

    async def _paso(
        self,
        ctx: AppContext,
        conv: Conversation,
        ultimo_inbound: datetime | None,
        ahora: datetime,
    ) -> None:
        fresca = await ctx.store.get_or_create_conversation(
            conv.wa_identity, conv.organization_id, conv.organization_slug
        )
        if fresca.last_inbound_at != ultimo_inbound or fresca.followup_due_at is None:
            logger.info(
                "followup %s: el lead escribió mientras tanto — omitido",
                conv.wa_identity,
            )
            return
        reg = _registro(fresca)
        historial = await ctx.store.recent_messages(conv.id, sec.HISTORIAL)
        if ultimo_inbound is None:
            # Filas viejas sin last_inbound_at: vale la hora del último mensaje de la persona.
            de_persona = [m.created_at for m in historial if m.role == "user"]
            ultimo_inbound = max(de_persona) if de_persona else None
        decision = sec.decidir(reg, historial, ultimo_inbound, ahora)

        if decision.accion == "esperar":
            await self._guardar(ctx, conv, reg, decision.cuando)
            return
        if decision.accion == "terminar":
            if decision.motivo.startswith("dijo que no le interesa"):
                reg.no_mas = True
            if decision.motivo.startswith("dijo que ya pagó"):
                reg.pagado = True
            logger.info("followup %s: termina la secuencia (%s)", conv.wa_identity, decision.motivo)
            await self._guardar(ctx, conv, reg, None)
            return
        if decision.accion == "omitir_paso":
            assert decision.paso is not None
            reg.omitidos.append(decision.paso)
            logger.info(
                "followup %s: seguimiento %s omitido (%s)",
                conv.wa_identity, decision.paso, decision.motivo,
            )
            await self._siguiente(ctx, conv, reg, historial, ultimo_inbound, ahora)
            return

        paso = decision.paso
        assert paso is not None
        # Reserva: se borra la hora ANTES de enviar, así un fallo no repite el envío.
        await self._guardar(ctx, conv, reg, None)

        registrar = getattr(ctx.crm, "registrar", None)
        if callable(registrar) and conv.crm_conversation_id:
            registrar(conv.wa_identity, conv.crm_conversation_id)
        try:
            context = await ctx.crm.get_context(conv.wa_identity)
        except CrmError as exc:
            logger.warning("followup %s: CRM inaccesible (%s) — se reintenta luego", conv.wa_identity, exc)
            await self._guardar(ctx, conv, reg, ahora)
            return
        if context is None:
            logger.warning("followup %s: sin contexto — omitido", conv.wa_identity)
            return
        info = context.get("conversation") or {}
        crm_conv_id = info.get("id") or conv.crm_conversation_id
        if not crm_conv_id:
            logger.warning("followup %s: sin conversationId — omitido", conv.wa_identity)
            return
        if not info.get("aiEnabled", False):
            logger.info("followup %s: IA pausada (handoff o atención manual) — omitido", conv.wa_identity)
            return
        if not info.get("windowOpen", False):
            logger.info("followup %s: ventana de 24 h cerrada — omitido", conv.wa_identity)
            return

        # Los tres seguimientos son textos fijos: no se llama a la IA.
        ficha = (context.get("contact") or {}).get("ficha") or {}
        fijo = sec.texto_fijo(paso, historial, reg, ficha)
        if fijo is None:
            reg.omitidos.append(paso)
            logger.info("followup %s: seguimiento %s sin contenido nuevo — omitido", conv.wa_identity, paso)
            await self._siguiente(ctx, conv, reg, historial, ultimo_inbound, ahora)
            return
        contenido, texto = fijo
        texto = a_whatsapp(texto.strip())
        if not texto:
            reg.omitidos.append(paso)
            await self._siguiente(ctx, conv, reg, historial, ultimo_inbound, ahora)
            return

        # Última revisión antes de enviar: si la persona escribió, no sale.
        otra_vez = await ctx.store.get_or_create_conversation(
            conv.wa_identity, conv.organization_id, conv.organization_slug
        )
        if otra_vez.last_inbound_at != ultimo_inbound:
            logger.info("followup %s: el lead escribió antes del envío — omitido", conv.wa_identity)
            return
        try:
            await ctx.crm.send_message(str(crm_conv_id), texto)
        except CrmConflict as exc:
            logger.info("followup %s: bloqueado por el CRM (%s)", conv.wa_identity, exc.code)
            return
        except CrmError as exc:
            logger.warning("followup %s: envío falló (%s)", conv.wa_identity, exc)
            return
        await ctx.store.add_message(conv.id, "assistant", texto)
        reg.enviados.append({"paso": paso, "en": ahora.isoformat(), "contenido": contenido})
        if reg.total >= sec.MAX_SEGUIMIENTOS:
            await ctx.store.update_conversation(conv.id, followup_sent=True)
        historial = await ctx.store.recent_messages(conv.id, sec.HISTORIAL)
        await self._siguiente(ctx, conv, reg, historial, ultimo_inbound, ahora)
        logger.info("followup %s: seguimiento %s enviado (%s)", conv.wa_identity, paso, contenido)
