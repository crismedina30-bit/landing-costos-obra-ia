-- 009_seguimiento_secuencia.sql — hasta tres seguimientos por conversación.
-- Guarda en JSON los seguimientos enviados (paso, hora y contenido), los pasos
-- omitidos y si la persona pidió no recibir más o dijo que ya pagó.
-- followup_due_at pasa a ser la hora del SIGUIENTE seguimiento de la secuencia.
-- Idempotente.

ALTER TABLE bot_conversation
  ADD COLUMN IF NOT EXISTS followup_seq TEXT NOT NULL DEFAULT '';

-- Quien ya recibió el empujón único de antes cuenta como un seguimiento enviado,
-- para que no reciba tres más al actualizar.
UPDATE bot_conversation
SET followup_seq = json_build_object(
      'enviados', json_build_array(json_build_object(
        'paso', 1,
        'en', to_char(updated_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"+00:00"'),
        'contenido', 'anterior')),
      'omitidos', json_build_array(),
      'no_mas', FALSE,
      'pagado', FALSE)::text
WHERE followup_sent = TRUE AND followup_seq = '';
