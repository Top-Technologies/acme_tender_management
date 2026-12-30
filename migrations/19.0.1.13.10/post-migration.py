"""Safely seed the Tender Quotations revenue account from an existing company default."""


def migrate(cr, version):
    cr.execute("""
        SELECT EXISTS (
            SELECT 1 FROM information_schema.columns
             WHERE table_schema = current_schema()
               AND table_name = 'res_company'
               AND column_name = 'income_account_id'
        )
    """)
    if not cr.fetchone()[0]:
        return
    cr.execute("""
        UPDATE res_company
           SET x_tender_income_account_id = income_account_id
         WHERE x_tender_income_account_id IS NULL
           AND income_account_id IS NOT NULL
    """)
