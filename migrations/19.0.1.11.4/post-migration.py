def migrate(cr, version):
    cr.execute("""
        UPDATE crm_lead
           SET x_boq_currency_mode = 'convert_to_etb'
         WHERE x_boq_currency_mode IS NULL
    """)
    cr.execute("""
        UPDATE tender_costline cost
           SET input_currency_id = tender.currency_id
          FROM crm_lead tender
         WHERE cost.tender_id = tender.id
           AND tender.currency_id IS NOT NULL
    """)
    cr.execute("""
        UPDATE tender_costline cost
           SET input_currency_id = sale.currency_id
          FROM sale_order_line line
          JOIN sale_order sale ON sale.id = line.order_id
         WHERE cost.sale_order_line_id = line.id
           AND cost.tender_id IS NULL
           AND sale.currency_id IS NOT NULL
    """)
