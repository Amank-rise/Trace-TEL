#!/bin/sh
set -eu

: "${APP_DATABASE_PASSWORD:?APP_DATABASE_PASSWORD must be set}"
: "${MIGRATION_DATABASE_PASSWORD:?MIGRATION_DATABASE_PASSWORD must be set}"

psql --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
    --set=ON_ERROR_STOP=1 \
    --set=app_password="$APP_DATABASE_PASSWORD" \
    --set=migration_password="$MIGRATION_DATABASE_PASSWORD" \
    --set=admin_user="$POSTGRES_USER" \
    --set=db_name="$POSTGRES_DB" <<'SQL'
SELECT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'tracetel_migrator')
    AS migration_role_exists \gset
\if :migration_role_exists
ALTER ROLE tracetel_migrator WITH LOGIN PASSWORD :'migration_password'
    NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
\else
CREATE ROLE tracetel_migrator WITH LOGIN PASSWORD :'migration_password'
    NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
\endif

SELECT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'tracetel_app')
    AS app_role_exists \gset
\if :app_role_exists
ALTER ROLE tracetel_app WITH LOGIN PASSWORD :'app_password'
    NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
\else
CREATE ROLE tracetel_app WITH LOGIN PASSWORD :'app_password'
    NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
\endif

SELECT format(
    'ALTER %s %I.%I OWNER TO tracetel_migrator',
    CASE c.relkind
        WHEN 'S' THEN 'SEQUENCE'
        WHEN 'v' THEN 'VIEW'
        WHEN 'm' THEN 'MATERIALIZED VIEW'
        WHEN 'f' THEN 'FOREIGN TABLE'
        ELSE 'TABLE'
    END,
    n.nspname,
    c.relname
)
FROM pg_class AS c
JOIN pg_namespace AS n ON n.oid = c.relnamespace
JOIN pg_roles AS owner_role ON owner_role.oid = c.relowner
WHERE owner_role.rolname = :'admin_user'
  AND n.nspname NOT IN ('pg_catalog', 'information_schema')
  AND n.nspname NOT LIKE 'pg_toast%'
  AND c.relkind IN ('r', 'p', 'S', 'v', 'm', 'f')
  AND NOT EXISTS (
      SELECT 1
      FROM pg_depend AS dependency
      WHERE dependency.classid = 'pg_class'::regclass
        AND dependency.objid = c.oid
        AND dependency.deptype = 'e'
  )
ORDER BY CASE WHEN c.relkind = 'S' THEN 1 ELSE 0 END, n.nspname, c.relname
\gexec

ALTER DATABASE :"db_name" OWNER TO tracetel_migrator;
ALTER SCHEMA public OWNER TO tracetel_migrator;

GRANT CONNECT ON DATABASE :"db_name" TO tracetel_migrator, tracetel_app;
GRANT USAGE ON SCHEMA public TO tracetel_app;
REVOKE CREATE ON DATABASE :"db_name" FROM tracetel_app;
REVOKE CREATE ON SCHEMA public FROM tracetel_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO tracetel_app;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO tracetel_app;

DO $$
DECLARE
    protected_table text;
BEGIN
    FOREACH protected_table IN ARRAY ARRAY['audit_logs', 'reports'] LOOP
        IF to_regclass(format('public.%I', protected_table)) IS NOT NULL THEN
            EXECUTE format(
                'REVOKE UPDATE, DELETE, TRUNCATE ON TABLE public.%I FROM tracetel_app',
                protected_table
            );
        END IF;
    END LOOP;
END
$$;

ALTER DEFAULT PRIVILEGES FOR ROLE tracetel_migrator IN SCHEMA public
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO tracetel_app;
ALTER DEFAULT PRIVILEGES FOR ROLE tracetel_migrator IN SCHEMA public
    GRANT USAGE, SELECT ON SEQUENCES TO tracetel_app;
SQL
