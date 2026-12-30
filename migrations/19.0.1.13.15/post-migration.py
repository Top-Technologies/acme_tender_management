def migrate(cr, version):
    """Separate historical lost outcomes from the existing won stage."""
    cr.execute("""
        SELECT res_id FROM ir_model_data
         WHERE module = 'acme_tender_management' AND model = 'crm.stage'
           AND name = 'stage_tender_won_lost'
    """)
    won = cr.fetchone()
    cr.execute("""
        SELECT res_id FROM ir_model_data
         WHERE module = 'acme_tender_management' AND model = 'crm.stage'
           AND name = 'stage_tender_lost'
    """)
    lost = cr.fetchone()
    if won and lost:
        cr.execute("UPDATE crm_stage SET name = %s WHERE id = %s",
                   ('{"en_US": "Won"}', won[0]))
        cr.execute("""
            UPDATE crm_lead SET stage_id = %s
             WHERE x_is_tender AND stage_id = %s
               AND x_outcome_type IN ('lost', 'no_go', 'cancelled')
        """, (lost[0], won[0]))
