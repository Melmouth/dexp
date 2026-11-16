"""Fence pre-cutover writers, including already-open 0.7 connections."""
REVISION='0003_product_industrialization'


def install(connection):
    if getattr(connection,'is_postgres',False):
        schema=connection.target.schema
        prefix='"'+schema+'".'
        with connection._raw.cursor() as cursor:
            cursor.execute(f'''CREATE OR REPLACE FUNCTION {prefix}harness_writer_fence_0003()
              RETURNS trigger LANGUAGE plpgsql SET search_path="{schema}",pg_catalog AS $fence$
              BEGIN
                IF current_user<>(SELECT pg_get_userbyid(nspowner) FROM pg_namespace WHERE nspname='{schema}')
                  AND COALESCE(current_setting('harness.writer_revision',true),'')<>'{REVISION}' THEN
                  RAISE EXCEPTION 'An obsolete state writer must stop before cutover' USING ERRCODE='23514';
                END IF;
                IF TG_OP='DELETE' THEN RETURN OLD; END IF;
                RETURN NEW;
              END $fence$''')
            cursor.execute("SELECT tablename FROM pg_tables WHERE schemaname=%s",(schema,))
            for (table,) in cursor.fetchall():
                if table in ('alembic_version','harness_schema_contracts','harness_state_migrations'):continue
                quoted='"'+table.replace('"','""')+'"'
                cursor.execute(f'DROP TRIGGER IF EXISTS harness_writer_fence_0003 ON {prefix}{quoted}')
                cursor.execute(f'CREATE TRIGGER harness_writer_fence_0003 BEFORE INSERT OR UPDATE OR DELETE ON {prefix}{quoted} '
                    f'FOR EACH ROW EXECUTE FUNCTION {prefix}harness_writer_fence_0003()')
        return
    tables=[row[1] for row in connection.core.exec_driver_sql('PRAGMA table_list').fetchall()
            if row[0]=='main' and row[2]=='table' and not row[1].startswith('sqlite_')
            and row[1] not in ('alembic_version','harness_schema_contracts','harness_state_migrations')]
    for table in tables:
        quoted='"'+table.replace('"','""')+'"'
        for action in ('INSERT','UPDATE','DELETE'):
            name='harness_writer_fence_0003_'+table+'_'+action.lower()
            connection.core.exec_driver_sql(f'''CREATE TRIGGER IF NOT EXISTS "{name}" BEFORE {action} ON {quoted}
              WHEN harness_writer_revision()<>'{REVISION}'
              BEGIN SELECT RAISE(ABORT,'An obsolete state writer must stop before cutover'); END''')
