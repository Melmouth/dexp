"""Immutable PostgreSQL compatibility functions owned by revision 0001."""

_FUNCTIONS = r'''
CREATE OR REPLACE FUNCTION json_extract_path_text(value text, VARIADIC path text[])
RETURNS text LANGUAGE sql IMMUTABLE STRICT AS $$ SELECT value::jsonb #>> path $$;
CREATE OR REPLACE FUNCTION harness_json_path(path text) RETURNS text[] LANGUAGE sql IMMUTABLE STRICT AS $$
 SELECT coalesce(array_agg(coalesce(piece[1],piece[2])),ARRAY[]::text[]) FROM regexp_matches(regexp_replace(path,'^\$\.?',''),'"([^"]+)"|([^.\[\]"]+)','g') piece $$;
CREATE OR REPLACE FUNCTION json_extract(value text, path text)
RETURNS text LANGUAGE plpgsql IMMUTABLE STRICT AS $$
DECLARE pieces text[]; item jsonb;
BEGIN
 pieces := harness_json_path(path);
 item := value::jsonb #> pieces;
 IF item IS NULL OR item='null'::jsonb THEN RETURN NULL; END IF;
 IF jsonb_typeof(item)='boolean' THEN RETURN CASE WHEN item='true'::jsonb THEN '1' ELSE '0' END; END IF;
 RETURN value::jsonb #>> pieces;
END $$;
CREATE OR REPLACE FUNCTION json_type(value text, path text DEFAULT '$')
RETURNS text LANGUAGE plpgsql IMMUTABLE STRICT AS $$
DECLARE pieces text[]; item jsonb; kind text;
BEGIN
 pieces := harness_json_path(path);
 item := value::jsonb #> pieces;
 IF item IS NULL THEN RETURN NULL; END IF;
 kind:=jsonb_typeof(item);
 RETURN CASE kind WHEN 'string' THEN 'text' WHEN 'number' THEN CASE WHEN item::text ~ '^[+-]?[0-9]+$' THEN 'integer' ELSE 'real' END
 WHEN 'boolean' THEN item::text ELSE kind END;
END $$;
CREATE OR REPLACE FUNCTION json_array_length(value text)
RETURNS integer LANGUAGE sql IMMUTABLE STRICT AS $$ SELECT CASE WHEN jsonb_typeof(value::jsonb)='array' THEN jsonb_array_length(value::jsonb) ELSE 0 END $$;
CREATE OR REPLACE FUNCTION json_each(value text)
RETURNS TABLE(key text,value text,type text,atom text,id bigint,parent bigint,fullkey text,path text)
LANGUAGE sql IMMUTABLE STRICT AS $$
 SELECT x.key, CASE WHEN jsonb_typeof(x.v)='string' THEN x.v #>> '{}' ELSE x.v::text END,
 CASE jsonb_typeof(x.v) WHEN 'string' THEN 'text' WHEN 'number' THEN CASE WHEN x.v::text ~ '^[+-]?[0-9]+$' THEN 'integer' ELSE 'real' END ELSE jsonb_typeof(x.v) END,
 CASE WHEN jsonb_typeof(x.v) IN ('array','object','null') THEN NULL ELSE x.v #>> '{}' END,
 row_number() OVER(),NULL::bigint,'$.'||x.key,'$'
 FROM (SELECT e.key,e.value AS v FROM jsonb_each(CASE WHEN jsonb_typeof(value::jsonb)='object' THEN value::jsonb ELSE '{}'::jsonb END) e
 UNION ALL SELECT (a.ordinality-1)::text,a.v FROM jsonb_array_elements(CASE WHEN jsonb_typeof(value::jsonb)='array' THEN value::jsonb ELSE '[]'::jsonb END) WITH ORDINALITY a(v,ordinality)) x
$$;
CREATE OR REPLACE FUNCTION harness_unaccent(value text) RETURNS text LANGUAGE sql IMMUTABLE STRICT AS $$ SELECT regexp_replace(normalize(lower(value),NFKD),U&'[\0300-\036f]','','g') $$;
CREATE OR REPLACE FUNCTION harness_fts_normalize(value text) RETURNS text LANGUAGE sql IMMUTABLE STRICT AS $$
 SELECT translate(harness_unaccent(value),$punct$!"#$%&'()*+,-./:;<=>?@[\]^_`{|}~$punct$,repeat(' ',32)) $$;
CREATE OR REPLACE FUNCTION harness_fts_text(value jsonb) RETURNS text LANGUAGE sql IMMUTABLE AS $$
 SELECT coalesce(string_agg(v,' '),'') FROM jsonb_each_text(value) x(k,v) WHERE k NOT IN ('rowid','rank') $$;
CREATE OR REPLACE FUNCTION harness_fts_query(value text) RETURNS tsquery LANGUAGE plpgsql IMMUTABLE AS $$
DECLARE cleaned text;
BEGIN
 value:=translate(harness_unaccent(value),$punct$!#$%&'()+,-./:;<=>?@[\]^_`{|}~$punct$,repeat(' ',30));
 cleaned:=regexp_replace(coalesce(value,''), '"([^"[:space:]]+)"\*', '\1:*', 'g');
 cleaned:=regexp_replace(cleaned, '([^[:space:]"|&:()]+)\*', '\1:*', 'g');
 IF cleaned ~ ':\*' AND cleaned !~ '["()]' THEN
  cleaned:=regexp_replace(cleaned,'[[:space:]]+OR[[:space:]]+',' | ','gi');
  cleaned:=regexp_replace(cleaned,'[[:space:]]+AND[[:space:]]+',' & ','gi');
  RETURN to_tsquery('simple',cleaned);
 END IF;
 RETURN websearch_to_tsquery('simple',value);
END $$;
CREATE OR REPLACE FUNCTION harness_fts_match(value jsonb, query text) RETURNS boolean LANGUAGE sql IMMUTABLE AS $$
 SELECT to_tsvector('simple',harness_fts_normalize(harness_fts_text(value))) @@ harness_fts_query(query) $$;
CREATE OR REPLACE FUNCTION harness_char(VARIADIC items integer[]) RETURNS text LANGUAGE sql IMMUTABLE STRICT AS $$ SELECT string_agg(chr(v),'') FROM unnest(items) v $$;
CREATE OR REPLACE FUNCTION randomblob(size integer) RETURNS bytea LANGUAGE sql VOLATILE AS $$ SELECT substring(decode(string_agg(replace(gen_random_uuid()::text,'-',''),''),'hex') FROM 1 FOR greatest(size,1)) FROM generate_series(1,greatest((size+15)/16,1)) $$;
CREATE OR REPLACE FUNCTION hex(value bytea) RETURNS text LANGUAGE sql IMMUTABLE STRICT AS $$ SELECT upper(encode(value,'hex')) $$;
CREATE OR REPLACE FUNCTION instr(value text, needle text) RETURNS integer LANGUAGE sql IMMUTABLE STRICT AS $$ SELECT strpos(value,needle) $$;
CREATE OR REPLACE FUNCTION json_valid(value text) RETURNS integer LANGUAGE plpgsql IMMUTABLE AS $$
BEGIN PERFORM value::jsonb; RETURN CASE WHEN value IS NULL THEN 0 ELSE 1 END;
EXCEPTION WHEN invalid_text_representation THEN RETURN 0; END $$;
CREATE OR REPLACE FUNCTION harness_json_valid(value text) RETURNS boolean LANGUAGE plpgsql IMMUTABLE AS $$
BEGIN PERFORM value::jsonb; RETURN value IS NOT NULL;
EXCEPTION WHEN invalid_text_representation THEN RETURN false; END $$;
CREATE OR REPLACE FUNCTION json_quote(value text) RETURNS text LANGUAGE sql IMMUTABLE AS $$ SELECT to_jsonb(value)::text $$;
CREATE OR REPLACE FUNCTION harness_json_array(VARIADIC items text[]) RETURNS text LANGUAGE sql IMMUTABLE AS $$ SELECT to_jsonb(items)::text $$;
CREATE OR REPLACE FUNCTION harness_json_object(VARIADIC items text[]) RETURNS text LANGUAGE sql IMMUTABLE AS $$ SELECT jsonb_object(items)::text $$;
CREATE OR REPLACE FUNCTION json_patch(left_value text,right_value text) RETURNS text LANGUAGE sql IMMUTABLE AS $$ SELECT (left_value::jsonb || right_value::jsonb)::text $$;
CREATE OR REPLACE FUNCTION json_array_length(input_value text,input_path text) RETURNS integer LANGUAGE sql IMMUTABLE STRICT AS $$ SELECT json_array_length(json_extract(input_value,input_path)) $$;
CREATE OR REPLACE FUNCTION json_patch(left_value text,right_value jsonb) RETURNS text LANGUAGE sql IMMUTABLE AS $$ SELECT (left_value::jsonb || right_value)::text $$;
CREATE OR REPLACE FUNCTION json_each(input_value text,input_path text)
RETURNS TABLE(key text,value text,type text,atom text,id bigint,parent bigint,fullkey text,path text)
LANGUAGE sql IMMUTABLE STRICT AS $$ SELECT * FROM json_each(json_extract(input_value,input_path)) $$;
CREATE OR REPLACE FUNCTION json_tree(input_value text,input_path text DEFAULT '$')
RETURNS TABLE(key text,value text,type text,atom text,id bigint,parent bigint,fullkey text,path text)
LANGUAGE sql IMMUTABLE STRICT AS $$
 WITH RECURSIVE tree AS (
 SELECT NULL::text AS key,json_extract(input_value,input_path)::jsonb AS v,0::bigint AS depth
 UNION ALL SELECT children.key,children.v,tree.depth+1 FROM tree CROSS JOIN LATERAL (
 SELECT e.key,e.value AS v FROM jsonb_each(CASE WHEN jsonb_typeof(tree.v)='object' THEN tree.v ELSE '{}'::jsonb END)e
 UNION ALL SELECT (a.ordinality-1)::text,a.v FROM jsonb_array_elements(CASE WHEN jsonb_typeof(tree.v)='array' THEN tree.v ELSE '[]'::jsonb END) WITH ORDINALITY a(v,ordinality)) children
 ) SELECT key,CASE WHEN jsonb_typeof(v)='string' THEN v #>> '{}' ELSE v::text END,
 CASE jsonb_typeof(v) WHEN 'string' THEN 'text' ELSE jsonb_typeof(v) END,
 CASE WHEN jsonb_typeof(v) IN ('array','object','null') THEN NULL ELSE v #>> '{}' END,
 row_number() OVER(),NULL::bigint,'$',input_path FROM tree $$;
CREATE OR REPLACE FUNCTION harness_concat(state text,value text,delimiter text)
RETURNS text LANGUAGE sql IMMUTABLE AS $$ SELECT CASE WHEN value IS NULL THEN state WHEN state IS NULL THEN value ELSE state||delimiter||value END $$;
CREATE OR REPLACE FUNCTION harness_concat(state text,value text)
RETURNS text LANGUAGE sql IMMUTABLE AS $$ SELECT harness_concat(state,value,',') $$;
DO $$ BEGIN
 IF NOT EXISTS(SELECT 1 FROM pg_proc WHERE proname='group_concat' AND pronamespace=current_schema()::regnamespace) THEN
 EXECUTE 'CREATE AGGREGATE group_concat(text,text)(SFUNC=harness_concat,STYPE=text)';
 EXECUTE 'CREATE AGGREGATE group_concat(text)(SFUNC=harness_concat,STYPE=text)';
 END IF; END $$;
'''
