BEGIN;

-- A status change is the only privilege the API needs for deletion. Keep the
-- privileged cleanup tied to the OLD key and qualify all persistent relations.
CREATE OR REPLACE FUNCTION public.erase_deleted_memory() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    IF OLD.status = 'deleted' AND NEW.status <> 'deleted' THEN
        RAISE EXCEPTION 'cannot reactivate a deleted memory' USING ERRCODE = '23514';
    END IF;
    IF NEW.status <> 'deleted' THEN
        RETURN NEW;
    END IF;

    -- Older create receipts have no target_id. Cancel receipts can contain
    -- several layers of copied results, so follow their account-local links.
    WITH RECURSIVE affected(operation_id) AS (
        SELECT o.operation_id FROM public.operations o
        WHERE o.user_id = OLD.user_id AND o.action LIKE 'memory.%'
          AND (o.target_id = OLD.memory_id
               OR o.result #>> '{memory,memory_id}' = OLD.memory_id::text
               OR EXISTS (
                   SELECT FROM public.memory_candidates c
                   WHERE c.user_id = OLD.user_id AND c.memory_id = OLD.memory_id
                     AND (o.target_id = c.candidate_id
                          OR o.result #>> '{candidate,candidate_id}' = c.candidate_id::text)))
        UNION
        SELECT o.operation_id FROM public.operations o JOIN affected a ON o.target_id = a.operation_id
        WHERE o.user_id = OLD.user_id AND o.action = 'operation.cancel'
    )
    UPDATE public.operations o
       SET result = jsonb_build_object('code', 'memory_deleted', 'memory_id', OLD.memory_id),
           status = CASE WHEN status = 'running' THEN 'cancelled' ELSE status END,
           completed_at = COALESCE(completed_at, clock_timestamp())
     WHERE o.user_id = OLD.user_id AND o.operation_id IN (SELECT operation_id FROM affected)
       AND NOT (o.action = 'memory.delete' AND o.status = 'running');

    DELETE FROM public.memory_embeddings WHERE user_id = OLD.user_id AND memory_id = OLD.memory_id;
    DELETE FROM public.memory_candidates WHERE user_id = OLD.user_id AND memory_id = OLD.memory_id;
    DELETE FROM public.memory_confirmations WHERE user_id = OLD.user_id AND memory_id = OLD.memory_id;

    NEW.space_id := NULL;
    NEW.entity_key := '';
    NEW.memory_type := '';
    NEW.scope := '{}';
    NEW.value := '{}';
    NEW.applicable_from := NULL;
    NEW.applicable_to := NULL;
    RETURN NEW;
END
$$;
REVOKE ALL ON FUNCTION public.erase_deleted_memory() FROM PUBLIC;

CREATE OR REPLACE TRIGGER redact_deleted_memory
    BEFORE UPDATE ON public.memories
    FOR EACH ROW WHEN (NEW.status = 'deleted' OR OLD.status = 'deleted')
    EXECUTE FUNCTION public.erase_deleted_memory();

-- Scrub tombstones created by 004, without changing new replay receipts on
-- every subsequent Compose restart.
UPDATE public.memories SET status = 'deleted'
 WHERE status = 'deleted' AND NOT EXISTS (
    SELECT FROM public.schema_migrations WHERE version = '005_memory_privacy');

INSERT INTO schema_migrations(version) VALUES ('005_memory_privacy') ON CONFLICT DO NOTHING;
COMMIT;
