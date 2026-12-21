-- Add dataset column to funding_programs for multi-dataset support.
-- Existing rows get the default dataset 'default'.

ALTER TABLE public.funding_programs
  ADD COLUMN IF NOT EXISTS dataset TEXT NOT NULL DEFAULT 'default';

CREATE INDEX IF NOT EXISTS funding_programs_dataset_idx
  ON public.funding_programs (dataset);

-- Update outbox trigger to include 'dataset' in payloads so the vectorstore
-- worker can route each event to the correct Milvus collection.
CREATE OR REPLACE FUNCTION public.funding_programs_emit_outbox()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = ''
AS $$
DECLARE
  v_event text;
  v_payload jsonb;
  v_id uuid;
BEGIN
  IF (tg_op = 'INSERT') THEN
    v_event := 'insert';
    v_id := NEW.id;
    v_payload := jsonb_build_object(
      'id', NEW.id,
      'name', NEW.name,
      'organization', NEW.organization,
      'url', NEW.url,
      'description', NEW.description,
      'requirements', NEW.requirements,
      'code', NEW.code,
      'dataset', NEW.dataset
    );
  ELSIF (tg_op = 'UPDATE') THEN
    v_event := 'update';
    v_id := NEW.id;
    v_payload := jsonb_build_object(
      'id', NEW.id,
      'name', NEW.name,
      'organization', NEW.organization,
      'url', NEW.url,
      'description', NEW.description,
      'requirements', NEW.requirements,
      'code', NEW.code,
      'dataset', NEW.dataset
    );
  ELSIF (tg_op = 'DELETE') THEN
    v_event := 'delete';
    v_id := OLD.id;
    v_payload := jsonb_build_object(
      'id', OLD.id,
      'url', OLD.url,
      'dataset', OLD.dataset
    );
  END IF;

  INSERT INTO public.funding_program_outbox(aggregate_id, event_type, payload)
  VALUES (v_id, v_event, v_payload);
  RETURN COALESCE(NEW, OLD);
END;
$$;
