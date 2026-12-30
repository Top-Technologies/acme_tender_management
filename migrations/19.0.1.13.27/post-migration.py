def migrate(cr, version):
    # Preserve the existing selection values and link each historical line to its type.
    cr.execute("""
        UPDATE tender_costline AS line
           SET component_type_id = type.id
          FROM tender_component_type AS type
         WHERE line.component_type_id IS NULL
           AND type.code = COALESCE(line.component_type, 'materials')
    """)
