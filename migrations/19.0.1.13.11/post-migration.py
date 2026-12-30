def migrate(cr, version):
    """Backfill tender links once instead of scanning sale lines at startup."""
    cr.execute("""
        UPDATE sale_order_line AS line
           SET x_tender_id = CASE
               WHEN order_doc.x_is_tender_quotation THEN order_doc.x_tender_id
               ELSE NULL
           END
          FROM sale_order AS order_doc
         WHERE line.order_id = order_doc.id
           AND line.x_tender_id IS DISTINCT FROM CASE
               WHEN order_doc.x_is_tender_quotation THEN order_doc.x_tender_id
               ELSE NULL
           END
    """)
