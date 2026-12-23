#!/usr/bin/env python3
"""Servicio aparte que entrega los avisos del disparador de Vocero (BORRADOR, SIN ACTIVAR).

Escucha NOTIFY avisos_vocero de Postgres. Cuando llega un aviso, o cuando se
cumple la hora de evaluación de uno pendiente, revisa la cola "avisos.evento",
comprueba si la conversación sigue esperando a una persona y envía el aviso por
POST al webhook de la rutina que corresponda:
  - destino valentina  -> AVISO_VALENTINA_URL (conversaciones en espera)
  - destino vocero_crm -> AVISO_FALLAS_URL (fallas del servicio)

No revisa conversaciones por horario: solo actúa cuando un disparador de la
base registró un evento. El tiempo de espera máximo de LISTEN solo sirve para
respetar el asentamiento de los mensajes entrantes y reintentar entregas
fallidas.

Apagado por defecto: si avisos.configuracion.activo es false, o si falta la URL
del destino, no envía nada.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import os
import time
from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

import asyncpg
import httpx

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("avisos")

ZONA = ZoneInfo("America/Bogota")
MAX_INTENTOS = 6
ESPERAS_REINTENTO_S = [10, 30, 120, 600, 1800]

MOTIVOS_ESPERA = {
    "cliente": "el cliente pidió hablar con una persona",
    "modelo": "el agente decidió pasar la conversación al equipo",
    "error": "la IA no pudo responder por un error",
    "ventana": "la ventana de 24 horas estaba cerrada",
    "hostilidad": "el cliente se puso agresivo y el agente se retiró",
    "sin_respuesta": "el agente no logró contestar",
    "manual_reply": "una persona del equipo respondió y la IA quedó en pausa",
    "pausa_manual": "la IA de este chat se pausó desde la Bandeja",
    "agente_apagado": "el agente está apagado para todo el negocio",
}

CAUSAS_ESPERA = {
    "pase_a_persona": "el agente pasó la conversación a una persona",
    "error": "Vocero o el agente pasaron la conversación a una persona por un error",
    "red_de_seguridad": "la red de seguridad de Vocero pasó la conversación a una persona",
    "pausa_manual": "la IA de este chat se pausó desde la Bandeja",
    "cliente_escribe_en_chat_pausado": "el cliente volvió a escribir en un chat atendido por una persona o en pausa",
    "agente_apagado": "llegó un mensaje y el agente está apagado para todo el negocio",
}

# Misma regla que src/server/inbox/esperando.ts de Vocero: desde cuándo espera.
SQL_ESPERA = """
SELECT c.id, c.organization_id, c.handoff_at, c.handoff_reason, c.ai_enabled, c.channel,
       c.last_inbound_at, c.last_team_out_at,
       CASE WHEN c.is_test = false
         AND c.last_inbound_at IS NOT NULL
         AND c.last_inbound_at > (now() AT TIME ZONE 'UTC') - interval '7 days'
         AND (c.last_team_out_at IS NULL OR c.last_inbound_at > c.last_team_out_at)
         AND (c.handoff_at IS NOT NULL OR c.ai_enabled = false)
       THEN (
         SELECT min(cli.created_at)
         FROM (
           SELECT max(r.created_at) AS t
           FROM (
             SELECT coalesce((
               SELECT max(t.created_at) FROM message t
               WHERE t.organization_id = c.organization_id
                 AND t.conversation_id = c.id
                 AND t.direction = 'in'
                 AND t.created_at <= c.handoff_at
             ), c.handoff_at) AS corte
           ) k
           JOIN message r
             ON r.organization_id = c.organization_id
            AND r.conversation_id = c.id
           WHERE r.direction = 'out'
             AND r.status <> 'failed'
             AND (r.ai_generated = false OR c.handoff_at IS NULL OR r.created_at < k.corte)
         ) resp
         JOIN message cli
           ON cli.organization_id = c.organization_id
          AND cli.conversation_id = c.id
         WHERE cli.direction = 'in'
           AND cli.created_at > coalesce(resp.t, '-infinity'::timestamp)
       )
       END AS desde
FROM conversation c
WHERE c.id = $1
"""

SQL_MENSAJES = """
SELECT direction, ai_generated, text, type, created_at
FROM message WHERE conversation_id = $1
ORDER BY created_at DESC, id DESC LIMIT 8
"""

SQL_CONTACTO = """
SELECT ct.name, ct.phone, ct.ficha
FROM conversation c JOIN contact ct ON ct.id = c.contact_id
WHERE c.id = $1
"""

SQL_IA = "SELECT status, status_reason, base_url, model FROM ai_credentials WHERE organization_id = $1 LIMIT 1"


def hora_bogota(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)  # Vocero guarda timestamp sin zona en UTC
    return dt.astimezone(ZONA).strftime("%Y-%m-%d %H:%M")


def clasificar_falla(causa: str, motivo: str | None, ia: dict[str, Any] | None, detalle: str | None) -> tuple[str, str]:
    """Devuelve (clase, descripción). Distingue falta de saldo de otras fallas."""
    estado = (ia or {}).get("status")
    if causa == "sin_saldo" or estado == "paused_no_credit":
        return "sin_saldo", "La cuenta del proveedor de IA se quedó sin saldo (respuesta 402). En Ajustes de IA aparece «Pausado: sin saldo»."
    if causa == "llave_rechazada" or estado == "paused_invalid_token":
        return "llave_rechazada", "El proveedor de IA rechazó la llave (respuesta 401)."
    d = (detalle or "").lower()
    if "402" in d or "insufficient" in d or "balance" in d:
        return "sin_saldo", "El proveedor de IA respondió falta de saldo (402)."
    if causa == "cerebro_no_recibio":
        return "cerebro_no_recibio", "Vocero no pudo entregar el turno al cerebro (Nea) y pasó la conversación a una persona."
    if motivo == "sin_respuesta":
        return "agente_sin_contestar", "El agente no logró contestar aunque Vocero relanzó el turno; la red de seguridad pasó la conversación a una persona."
    return "error_proveedor", "La IA no pudo responder (error del proveedor de IA u otra falla técnica)."


async def contexto_conversacion(conn: asyncpg.Connection, conv_id: str) -> dict[str, Any]:
    contacto = await conn.fetchrow(SQL_CONTACTO, conv_id)
    msgs = await conn.fetch(SQL_MENSAJES, conv_id)
    return {
        "contacto": {
            "nombre": contacto["name"] if contacto else None,
            "telefono": contacto["phone"] if contacto else None,
            "ficha": json.loads(contacto["ficha"]) if contacto and isinstance(contacto["ficha"], str) else (contacto["ficha"] if contacto else None),
        },
        "ultimos_mensajes": [
            {
                "de": "cliente" if m["direction"] == "in" else ("agente" if m["ai_generated"] else "equipo"),
                "texto": m["text"] if m["text"] else f"[{m['type']}]",
                "hora": hora_bogota(m["created_at"]),
            }
            for m in reversed(msgs)
        ],
    }


async def evaluar(conn: asyncpg.Connection, ev: asyncpg.Record, base: str) -> tuple[dict[str, Any] | None, str | None]:
    """Devuelve (aviso, None) si hay que enviarlo, o (None, motivo) si se omite."""
    datos = ev["datos"] if isinstance(ev["datos"], dict) else json.loads(ev["datos"] or "{}")
    if ev["tipo"] == "espera":
        fila = await conn.fetchrow(SQL_ESPERA, ev["conversation_id"])
        if fila is None:
            return None, "la conversación ya no existe"
        if fila["desde"] is None:
            return None, "la conversación no está esperando a una persona"
        ventana_h = 24 if fila["channel"] == "whatsapp" else 24 * 7
        hasta = await conn.fetchval(
            "SELECT $1::timestamp + make_interval(hours => $2) < (now() AT TIME ZONE 'UTC')",
            fila["last_inbound_at"], ventana_h,
        )
        if hasta:
            return None, "la ventana para contestar ya cerró"
        desde = fila["desde"]
        ya = await conn.fetchval(
            """SELECT 1 FROM avisos.evento
               WHERE destino = 'valentina' AND conversation_id = $1 AND estado = 'entregado'
                 AND datos->>'desde' = $2 AND id <> $3 LIMIT 1""",
            ev["conversation_id"], desde.isoformat(), ev["id"],
        )
        if ya:
            return None, "esta misma espera ya se avisó"
        motivo = datos.get("motivo") or fila["handoff_reason"] or "modelo"
        aviso = {
            "evento": "vocero.conversacion_en_espera",
            "version": 1,
            "conversacion_id": ev["conversation_id"],
            "enlace": f"{base}/inbox?c={ev['conversation_id']}",
            "causa": datos.get("causa"),
            "causa_texto": CAUSAS_ESPERA.get(datos.get("causa"), "la conversación quedó en espera de una persona"),
            "motivo": motivo,
            "motivo_texto": MOTIVOS_ESPERA.get(motivo, "la conversación quedó para una persona"),
            "espera_desde": hora_bogota(desde),
            "zona": "America/Bogota",
            **(await contexto_conversacion(conn, ev["conversation_id"])),
        }
        await conn.execute(
            "UPDATE avisos.evento SET datos = datos || $2::jsonb WHERE id = $1",
            ev["id"], json.dumps({"desde": desde.isoformat()}),
        )
        return aviso, None

    # falla
    ia_row = await conn.fetchrow(SQL_IA, ev["organization_id"]) if ev["organization_id"] else None
    ia = dict(ia_row) if ia_row else None
    detalle = datos.get("detalle")
    if ev["conversation_id"] and not detalle:
        detalle = await conn.fetchval(
            "SELECT last_error FROM dispatch WHERE conversation_id = $1 AND last_error IS NOT NULL ORDER BY updated_at DESC LIMIT 1",
            ev["conversation_id"],
        )
    clase, descripcion = clasificar_falla(datos.get("causa", ""), datos.get("motivo"), ia, detalle)
    if ev["conversation_id"] and datos.get("causa") == "error":
        # El despacho caducado ya avisó esta misma falla con su detalle técnico.
        del_despacho = await conn.fetchval(
            """SELECT 1 FROM avisos.evento WHERE destino = 'vocero_crm' AND tipo = 'falla'
               AND conversation_id = $1 AND datos->>'causa' = 'cerebro_no_recibio'
               AND estado IN ('entregado', 'pendiente') AND id <> $2
               AND creado_en > now() - interval '10 minutes' LIMIT 1""",
            ev["conversation_id"], ev["id"],
        )
        if del_despacho:
            return None, "esta falla ya se avisó con el detalle del despacho"
    if ev["conversation_id"] and clase in ("sin_saldo", "llave_rechazada"):
        # La falla general ya se avisa por el cambio de estado de la credencial.
        reciente = await conn.fetchval(
            """SELECT 1 FROM avisos.evento WHERE destino = 'vocero_crm' AND tipo = 'falla'
               AND conversation_id IS NULL AND organization_id = $1
               AND creado_en > now() - interval '30 minutes' LIMIT 1""",
            ev["organization_id"],
        )
        if reciente:
            return None, "la falla general de la IA ya se avisó"
    aviso = {
        "evento": "vocero.falla_del_servicio",
        "version": 1,
        "clase": clase,
        "descripcion": descripcion,
        "causa": datos.get("causa"),
        "motivo": datos.get("motivo"),
        "detalle_tecnico": (detalle or (ia or {}).get("status_reason") or None),
        "estado_ia": (ia or {}).get("status"),
        "modelo": datos.get("modelo") or (ia or {}).get("model"),
        "hora": hora_bogota(ev["creado_en"]),
        "zona": "America/Bogota",
    }
    if ev["conversation_id"]:
        aviso["conversacion_id"] = ev["conversation_id"]
        aviso["enlace"] = f"{base}/inbox?c={ev['conversation_id']}"
        aviso.update(await contexto_conversacion(conn, ev["conversation_id"]))
    else:
        aviso["enlace_ajustes_ia"] = f"{base}/settings/ai"
        aviso["conversaciones_en_espera"] = await conn.fetchval(
            "SELECT count(*) FROM conversation WHERE organization_id = $1 AND is_test = false AND (handoff_at IS NOT NULL OR ai_enabled = false) AND last_inbound_at > (now() AT TIME ZONE 'UTC') - interval '24 hours'",
            ev["organization_id"],
        )
    if isinstance(aviso.get("detalle_tecnico"), str):
        aviso["detalle_tecnico"] = aviso["detalle_tecnico"][:300]
    return aviso, None


def firmar(cuerpo: bytes, clave: str, t: int | None = None) -> str:
    """Esquema Stripe: cabecera t=<segundos unix>,v1=<hex HMAC-SHA256 de "t.cuerpo">."""
    t = int(time.time()) if t is None else t
    firma = hmac.new(clave.encode(), str(t).encode() + b"." + cuerpo, hashlib.sha256).hexdigest()
    return f"t={t},v1={firma}"


async def entregar(http: httpx.AsyncClient, url: str, clave: str, aviso: dict[str, Any]) -> None:
    cuerpo = json.dumps(aviso, ensure_ascii=False, default=str).encode("utf-8")
    cab = {"Content-Type": "application/json"}
    if clave:
        cab["X-Aviso-Firma"] = firmar(cuerpo, clave)
    r = await http.post(url, content=cuerpo, headers=cab, timeout=10)
    if not (200 <= r.status_code < 300):
        raise RuntimeError(f"el destino respondió {r.status_code}")


async def procesar(conn: asyncpg.Connection, http: httpx.AsyncClient) -> int:
    cfg = await conn.fetchrow("SELECT activo, base_publica FROM avisos.configuracion WHERE id")
    if not cfg or not cfg["activo"]:
        return 0
    destinos = {
        "valentina": (os.environ.get("AVISO_VALENTINA_URL", "").strip(), os.environ.get("AVISO_VALENTINA_CLAVE", "").strip()),
        "vocero_crm": (os.environ.get("AVISO_FALLAS_URL", "").strip(), os.environ.get("AVISO_FALLAS_CLAVE", "").strip()),
    }
    filas = await conn.fetch(
        """SELECT * FROM avisos.evento
           WHERE estado = 'pendiente' AND evaluar_despues_de <= now() AND proximo_intento <= now()
           ORDER BY id LIMIT 50"""
    )
    for ev in filas:
        try:
            aviso, omitir = await evaluar(conn, ev, cfg["base_publica"].rstrip("/"))
        except Exception as exc:  # noqa: BLE001
            aviso, omitir = None, None
            log.exception("no pude evaluar el evento %s", ev["id"])
            await marcar_fallo(conn, ev, f"evaluación: {type(exc).__name__}")
            continue
        if aviso is None:
            await conn.execute("UPDATE avisos.evento SET estado = 'omitido', motivo_omision = $2 WHERE id = $1", ev["id"], omitir)
            log.info("evento %s omitido: %s", ev["id"], omitir)
            continue
        url, clave = destinos[ev["destino"]]
        if not url:
            log.info("evento %s listo, pero el destino %s no tiene URL: queda pendiente", ev["id"], ev["destino"])
            await conn.execute("UPDATE avisos.evento SET proximo_intento = now() + interval '10 minutes' WHERE id = $1", ev["id"])
            continue
        try:
            await entregar(http, url, clave, aviso)
            await conn.execute("UPDATE avisos.evento SET estado = 'entregado', entregado_en = now(), intentos = intentos + 1 WHERE id = $1", ev["id"])
            log.info("evento %s entregado a %s", ev["id"], ev["destino"])
        except Exception as exc:  # noqa: BLE001
            await marcar_fallo(conn, ev, str(exc)[:200])
    return len(filas)


async def marcar_fallo(conn: asyncpg.Connection, ev: asyncpg.Record, error: str) -> None:
    intentos = ev["intentos"] + 1
    if intentos >= MAX_INTENTOS:
        await conn.execute("UPDATE avisos.evento SET estado = 'agotado', intentos = $2, ultimo_error = $3 WHERE id = $1", ev["id"], intentos, error)
        log.error("evento %s agotado: %s", ev["id"], error)
        return
    espera = ESPERAS_REINTENTO_S[min(intentos - 1, len(ESPERAS_REINTENTO_S) - 1)]
    await conn.execute(
        "UPDATE avisos.evento SET intentos = $2, ultimo_error = $3, proximo_intento = now() + make_interval(secs => $4) WHERE id = $1",
        ev["id"], intentos, error, espera,
    )
    log.warning("evento %s falló (%s); reintento en %s s", ev["id"], error, espera)


async def proxima_espera(conn: asyncpg.Connection) -> float:
    s = await conn.fetchval(
        """SELECT extract(epoch FROM min(greatest(evaluar_despues_de, proximo_intento)) - now())
           FROM avisos.evento WHERE estado = 'pendiente'"""
    )
    if s is None:
        return 3600.0
    return max(0.2, float(s))


async def main() -> None:
    dsn = os.environ["AVISOS_DATABASE_URL"]
    despierta = asyncio.Event()
    escucha = await asyncpg.connect(dsn)
    await escucha.add_listener("avisos_vocero", lambda *a: despierta.set())
    conn = await asyncpg.connect(dsn)
    log.info("servicio de avisos iniciado")
    async with httpx.AsyncClient() as http:
        while True:
            despierta.clear()
            try:
                await procesar(conn, http)
                espera = await proxima_espera(conn)
            except Exception:  # noqa: BLE001
                log.exception("fallo en el ciclo de avisos")
                espera = 30.0
            try:
                await asyncio.wait_for(despierta.wait(), timeout=espera)
            except asyncio.TimeoutError:
                pass


if __name__ == "__main__":
    asyncio.run(main())
