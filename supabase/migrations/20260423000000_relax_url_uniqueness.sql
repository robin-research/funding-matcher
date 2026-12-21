-- Drop the unique URL constraint — multiple programs can legitimately share a URL
-- (e.g. several funds listed on the same overview page).
-- Update the ID trigger to use url+name composite for UUID v5 so IDs remain
-- deterministic even when two programs have the same URL.

DROP INDEX IF EXISTS public.funding_programs_url_uidx;

CREATE OR REPLACE FUNCTION public.funding_programs_set_id()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = ''
AS $$
BEGIN
  IF NEW.id IS NULL THEN
    IF NEW.url IS NOT NULL AND NEW.name IS NOT NULL THEN
      -- UUID v5 from url|name: deterministic, unique across programs on the same page
      NEW.id := extensions.uuid_generate_v5(
        extensions.uuid_ns_url(),
        NEW.url || '|' || NEW.name
      );
    ELSIF NEW.url IS NOT NULL THEN
      NEW.id := extensions.uuid_generate_v5(extensions.uuid_ns_url(), NEW.url);
    ELSE
      NEW.id := extensions.gen_random_uuid();
    END IF;
  END IF;
  RETURN NEW;
END;
$$;
