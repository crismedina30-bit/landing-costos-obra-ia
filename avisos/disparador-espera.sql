-- Disparador inmediato de avisos desde la base de datos de Vocero (BORRADOR, SIN ACTIVAR).
--
-- No cambia ninguna tabla de Vocero: crea un esquema aparte, "avisos", con una
-- cola de eventos y disparadores (triggers) sobre conversation, message,
-- ai_credentials y dispatch. Los disparadores solo INSERTAN en la cola y hacen
-- NOTIFY; nunca llaman a la red y nunca pueden tumbar la escritura de Vocero
-- (todo va dentro de EXCEPTION WHEN OTHERS).
--
-- Apagado por defecto: avisos.configuracion.activo = false. Mientras esté en
-- false los disparadores no registran nada.
--
-- Para quitarlo todo: disparador-espera-quitar.sql

CREATE SCHEMA IF NOT EXISTS avisos;

CREATE TABLE IF NOT EXISTS avisos.configuracion (
  id boolean PRIMARY KEY DEFAULT true CHECK (id),
  activo boolean NOT NULL DEFAULT false,
  base_publica text NOT NULL DEFAULT 'https://crm.costosypresupuestosobra.com',
  -- Segundos que se espera antes de evaluar un mensaje entrante, para dejar
  -- terminar a Vocero la posible vuelta automática de la IA (reactivacion.ts).
  asentamiento_entrante_s integer NOT NULL DEFAULT 8
);

INSERT INTO avisos.configuracion (id) VALUES (true) ON CONFLICT (id) DO NOTHING;

CREATE TABLE IF NOT EXISTS avisos.evento (
  id bigserial PRIMARY KEY,
  tipo text NOT NULL CHECK (tipo IN ('espera', 'falla')),
  destino text NOT NULL CHECK (destino IN ('valentina', 'vocero_crm')),
  clave text NOT NULL,
  organization_id text,
  conversation_id text,
  datos jsonb NOT NULL DEFAULT '{}'::jsonb,
  creado_en timestamptz NOT NULL DEFAULT now(),
  evaluar_despues_de timestamptz NOT NULL DEFAULT now(),
  estado text NOT NULL DEFAULT 'pendiente'
    CHECK (estado IN ('pendiente', 'entregado', 'omitido', 'agotado')),
  motivo_omision text,
  intentos integer NOT NULL DEFAULT 0,
  proximo_intento timestamptz NOT NULL DEFAULT now(),
  ultimo_error text,
  entregado_en timestamptz
);

CREATE INDEX IF NOT EXISTS evento_pendiente_idx ON avisos.evento (estado, evaluar_despues_de);

-- Un mismo aviso no se repite mientras siga pendiente.
CREATE UNIQUE INDEX IF NOT EXISTS evento_pendiente_clave_uq
  ON avisos.evento (destino, clave) WHERE estado = 'pendiente';

CREATE OR REPLACE FUNCTION avisos.activo() RETURNS boolean
LANGUAGE sql STABLE AS $$
  SELECT coalesce((SELECT activo FROM avisos.configuracion WHERE id), false)
$$;

CREATE OR REPLACE FUNCTION avisos.encolar(
  p_tipo text, p_destino text, p_clave text, p_org text, p_conv text,
  p_datos jsonb, p_retraso_s integer DEFAULT 0
) RETURNS void LANGUAGE plpgsql AS $$
BEGIN
  INSERT INTO avisos.evento (tipo, destino, clave, organization_id, conversation_id, datos, evaluar_despues_de)
  VALUES (p_tipo, p_destino, p_clave, p_org, p_conv, coalesce(p_datos, '{}'::jsonb),
          now() + make_interval(secs => p_retraso_s))
  ON CONFLICT (destino, clave) WHERE estado = 'pendiente'
  DO UPDATE SET datos = avisos.evento.datos || EXCLUDED.datos;
  PERFORM pg_notify('avisos_vocero', p_clave);
EXCEPTION WHEN OTHERS THEN
  RAISE WARNING 'avisos: no pude encolar % (%): %', p_clave, SQLSTATE, SQLERRM;
END
$$;

-- ---------------------------------------------------------------- conversation

CREATE OR REPLACE FUNCTION avisos.trg_conversation() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
  motivo text;
  causa text;
  marca text;
BEGIN
  IF NOT avisos.activo() OR NEW.is_test THEN
    RETURN NULL;
  END IF;

  -- A. Traspaso nuevo: pase de Nea, pase de Vocero (error), red de seguridad
  --    (sin_respuesta) o respuesta de una persona (manual_reply).
  IF NEW.handoff_at IS NOT NULL AND OLD.handoff_at IS NULL THEN
    motivo := coalesce(NEW.handoff_reason, 'modelo');
    causa := CASE motivo
      WHEN 'manual_reply' THEN 'respuesta_de_persona'
      WHEN 'sin_respuesta' THEN 'red_de_seguridad'
      WHEN 'error' THEN 'error'
      ELSE 'pase_a_persona' END;
    marca := to_char(NEW.handoff_at, 'YYYYMMDDHH24MISSUS');
    -- manual_reply ocurre porque una persona YA contestó: no hay espera en ese
    -- momento. La espera llega si el cliente vuelve a escribir (caso C).
    IF motivo <> 'manual_reply' THEN
      PERFORM avisos.encolar('espera', 'valentina', 'espera:' || NEW.id || ':' || marca,
        NEW.organization_id, NEW.id,
        jsonb_build_object('causa', causa, 'motivo', motivo), 2);
    END IF;
    IF motivo IN ('error', 'sin_respuesta') THEN
      PERFORM avisos.encolar('falla', 'vocero_crm', 'falla:' || NEW.id || ':' || marca,
        NEW.organization_id, NEW.id,
        jsonb_build_object('causa', causa, 'motivo', motivo), 2);
    END IF;
  END IF;

  -- B. Pausa manual desde la Bandeja (ai_enabled = false sin traspaso).
  IF NEW.handoff_at IS NULL AND OLD.handoff_at IS NULL
     AND OLD.ai_enabled AND NOT NEW.ai_enabled THEN
    PERFORM avisos.encolar('espera', 'valentina',
      'espera:' || NEW.id || ':pausa:' || to_char(NEW.updated_at, 'YYYYMMDDHH24MISSUS'),
      NEW.organization_id, NEW.id,
      jsonb_build_object('causa', 'pausa_manual', 'motivo', 'pausa_manual'), 2);
  END IF;

  RETURN NULL;
EXCEPTION WHEN OTHERS THEN
  RAISE WARNING 'avisos: disparador de conversation falló (%): %', SQLSTATE, SQLERRM;
  RETURN NULL;
END
$$;

DROP TRIGGER IF EXISTS avisos_conversation ON conversation;
CREATE TRIGGER avisos_conversation
  AFTER UPDATE ON conversation
  FOR EACH ROW EXECUTE FUNCTION avisos.trg_conversation();

-- ---------------------------------------------------------------- message

CREATE OR REPLACE FUNCTION avisos.trg_message() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
  c conversation%ROWTYPE;
  causa text;
  retraso integer;
BEGIN
  IF NOT avisos.activo() OR NEW.direction <> 'in' THEN
    RETURN NULL;
  END IF;
  SELECT * INTO c FROM conversation WHERE id = NEW.conversation_id;
  IF NOT FOUND OR c.is_test THEN
    RETURN NULL;
  END IF;

  IF c.handoff_at IS NOT NULL OR NOT c.ai_enabled THEN
    -- C. El cliente escribe en un chat que ya lleva una persona o está en pausa.
    causa := 'cliente_escribe_en_chat_pausado';
  ELSE
    -- D. Chat con IA activa: si el agente no contesta, la red de seguridad o
    --    Vocero lo pasan a una persona (casos A). Si la IA está apagada para
    --    todo el negocio, nadie automático contesta: queda en espera.
    IF coalesce((SELECT enabled FROM agent_profile WHERE organization_id = c.organization_id LIMIT 1), false) THEN
      RETURN NULL;
    END IF;
    causa := 'agente_apagado';
  END IF;

  SELECT asentamiento_entrante_s INTO retraso FROM avisos.configuracion WHERE id;
  PERFORM avisos.encolar('espera', 'valentina', 'espera:' || c.id || ':entrante:' || NEW.id,
    c.organization_id, c.id,
    jsonb_build_object('causa', causa, 'motivo', coalesce(c.handoff_reason,
      CASE WHEN c.ai_enabled THEN 'agente_apagado' ELSE 'pausa_manual' END),
      'mensaje_id', NEW.id),
    coalesce(retraso, 8));
  RETURN NULL;
EXCEPTION WHEN OTHERS THEN
  RAISE WARNING 'avisos: disparador de message falló (%): %', SQLSTATE, SQLERRM;
  RETURN NULL;
END
$$;

DROP TRIGGER IF EXISTS avisos_message ON message;
CREATE TRIGGER avisos_message
  AFTER INSERT ON message
  FOR EACH ROW EXECUTE FUNCTION avisos.trg_message();

-- ---------------------------------------------------------------- ai_credentials

CREATE OR REPLACE FUNCTION avisos.trg_ai_credentials() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  IF NOT avisos.activo() THEN
    RETURN NULL;
  END IF;
  IF NEW.status IN ('paused_no_credit', 'paused_invalid_token')
     AND (TG_OP = 'INSERT' OR OLD.status IS DISTINCT FROM NEW.status) THEN
    PERFORM avisos.encolar('falla', 'vocero_crm',
      'falla:ia:' || NEW.organization_id || ':' || NEW.status || ':' ||
        to_char(coalesce(NEW.status_changed_at, now()), 'YYYYMMDDHH24MISSUS'),
      NEW.organization_id, NULL,
      jsonb_build_object(
        'causa', CASE NEW.status WHEN 'paused_no_credit' THEN 'sin_saldo' ELSE 'llave_rechazada' END,
        'estado_ia', NEW.status,
        'proveedor', NEW.base_url,
        'modelo', NEW.model,
        'detalle', NEW.status_reason),
      0);
  END IF;
  RETURN NULL;
EXCEPTION WHEN OTHERS THEN
  RAISE WARNING 'avisos: disparador de ai_credentials falló (%): %', SQLSTATE, SQLERRM;
  RETURN NULL;
END
$$;

DROP TRIGGER IF EXISTS avisos_ai_credentials ON ai_credentials;
CREATE TRIGGER avisos_ai_credentials
  AFTER INSERT OR UPDATE ON ai_credentials
  FOR EACH ROW EXECUTE FUNCTION avisos.trg_ai_credentials();

-- ---------------------------------------------------------------- dispatch

CREATE OR REPLACE FUNCTION avisos.trg_dispatch() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  IF NOT avisos.activo() THEN
    RETURN NULL;
  END IF;
  IF NEW.status = 'caducado_a_humano' AND OLD.status IS DISTINCT FROM NEW.status THEN
    -- Vocero no pudo entregar el turno al cerebro. El pase a humano (motivo
    -- error) lo registra conversation; aquí queda el detalle técnico.
    PERFORM avisos.encolar('falla', 'vocero_crm', 'falla:despacho:' || NEW.conversation_id,
      NEW.organization_id, NEW.conversation_id,
      jsonb_build_object('causa', 'cerebro_no_recibio', 'detalle', NEW.last_error,
                         'despacho', NEW.id, 'intentos', NEW.attempts),
      3);
  END IF;
  RETURN NULL;
EXCEPTION WHEN OTHERS THEN
  RAISE WARNING 'avisos: disparador de dispatch falló (%): %', SQLSTATE, SQLERRM;
  RETURN NULL;
END
$$;

DROP TRIGGER IF EXISTS avisos_dispatch ON dispatch;
CREATE TRIGGER avisos_dispatch
  AFTER UPDATE ON dispatch
  FOR EACH ROW EXECUTE FUNCTION avisos.trg_dispatch();
