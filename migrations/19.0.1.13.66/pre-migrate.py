def migrate(cr, version):
    for table in ('tender_opening_tech', 'tender_opening_fin'):
        cr.execute("SELECT column_name FROM information_schema.columns WHERE table_name = %s", (table,))
        columns = {row[0] for row in cr.fetchall()}
        if 'acme_attendees' in columns and 'acme_attendees_legacy' not in columns:
            cr.execute(f'ALTER TABLE {table} RENAME COLUMN acme_attendees TO acme_attendees_legacy')
    cr.execute('CREATE TABLE IF NOT EXISTS acme_tender_attendee_migration (kind varchar, opening_id integer, user_id integer, PRIMARY KEY (kind, opening_id, user_id))')
    for kind in ('tech', 'fin'):
        relation = f'tender_{kind}_opening_attendee_rel'
        cr.execute('SELECT to_regclass(%s)', (relation,))
        if cr.fetchone()[0]:
            cr.execute(f"INSERT INTO acme_tender_attendee_migration SELECT %s, opening_id, user_id FROM {relation} ON CONFLICT DO NOTHING", (kind,))
