from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    cr.execute("""
        SELECT conname FROM pg_constraint
         WHERE conrelid = 'tender_bill_summary'::regclass
           AND contype = 'u'
           AND pg_get_constraintdef(oid) ILIKE '%tender_id%bill_no%'
    """)
    for (constraint_name,) in cr.fetchall():
        cr.execute('ALTER TABLE tender_bill_summary DROP CONSTRAINT "%s"' % constraint_name.replace('"', '""'))
    env = api.Environment(cr, SUPERUSER_ID, {})
    Tender = env['crm.lead'].with_context(active_test=False)
    Package = env['tender.boq.package'].with_context(active_test=False)
    Summary = env['tender.bill.summary'].with_context(active_test=False)
    for tender in Tender.search([('x_is_tender', '=', True)]):
        packages = Package.search([('tender_id', '=', tender.id)], order='sequence,id')
        orders = tender.x_tender_order_ids.filtered(lambda order: order.state != 'cancel')
        if not orders:
            orders = env['sale.order'].search([
                ('state', '!=', 'cancel'), ('order_line.x_tender_id', '=', tender.id),
            ])
        summaries = Summary.search([('tender_id', '=', tender.id)], order='id')
        created_package_ids = set()
        if not packages and orders:
            revisions = [order.x_tender_revision or 1 for order in orders]
            is_clear_revision_chain = (
                len(set(revisions)) == len(revisions)
                and sorted(revisions) == list(range(1, len(revisions) + 1))
            )
            if is_clear_revision_chain:
                groups = [orders.sorted(key=lambda order: (order.x_tender_revision, order.id))]
            else:
                # Repeated/default revision numbers indicate independent
                # quotations. Keep each one separate instead of combining
                # multiple BOQs into the first generated package.
                groups = [order for order in orders.sorted(key='id')]
            for index, group in enumerate(groups, start=1):
                package = Package.create({
                    'tender_id': tender.id,
                    'name': 'BOQ %s - Migrated Package' % index,
                    'reference': 'BOQ %s' % index,
                    'description': 'Migrated from unassigned tender quotations.',
                    'sequence': index * 10,
                    'state': 'active',
                })
                created_package_ids.add(package.id)
                group.write({
                    'x_tender_id': tender.id,
                    'x_tender_boq_package_id': package.id,
                    'x_is_tender_quotation': True,
                })
            packages = Package.search([('tender_id', '=', tender.id)], order='sequence,id')
        elif not packages and summaries:
            package = Package.create({
                'tender_id': tender.id,
                'name': 'BOQ 1 - Legacy Package',
                'reference': 'BOQ 1',
                'description': 'Migrated from the tender’s original Summary Bills.',
                'sequence': 10,
                'state': 'active',
            })
            packages = package
            created_package_ids.add(package.id)
        if not packages:
            continue
        unlinked_orders = orders.filtered(lambda order: not order.x_tender_boq_package_id)

        duplicate_rows = []
        unlinked_summaries = summaries.filtered(lambda row: not row.package_id)
        if len(packages) == 1 and packages[0].id in created_package_ids:
            package = packages[0]
            assigned_bill_keys = set()
            for row in Summary.search([('package_id', '=', package.id)], order='id'):
                raw_bill = (row.bill_no or '').strip()
                assigned_bill_keys.add(str(int(raw_bill)) if raw_bill.isdigit() else raw_bill.casefold())
            for row in unlinked_summaries:
                raw_bill = (row.bill_no or '').strip()
                key = str(int(raw_bill)) if raw_bill.isdigit() else raw_bill.casefold()
                if key in assigned_bill_keys:
                    duplicate_rows.append(row)
                    continue
                values = {'package_id': package.id}
                if raw_bill.isdigit() and row.bill_no != key:
                    values['bill_no'] = key
                row.write(values)
                assigned_bill_keys.add(key)
        elif unlinked_summaries:
            # Place a legacy summary row only when its Bill No identifies one
            # existing package. Ambiguous/unmatched rows remain unlinked.
            for row in unlinked_summaries:
                key = str(int(row.bill_no)) if (row.bill_no or '').strip().isdigit() else (row.bill_no or '').strip().casefold()
                matches = packages.filtered(lambda package: bool(key) and key in {
                    str(int(line.x_bill_no)) if (line.x_bill_no or '').strip().isdigit() else (line.x_bill_no or '').strip().casefold()
                    for line in package.current_order_id.order_line.filtered(lambda line: not line.display_type)
                })
                if len(matches) == 1:
                    normalized = str(int(row.bill_no)) if (row.bill_no or '').strip().isdigit() else (row.bill_no or '').strip().casefold()
                    duplicate = Summary.search([
                        ('package_id', '=', matches.id), ('id', '!=', row.id),
                    ]).filtered(lambda existing: (
                        str(int(existing.bill_no)) if (existing.bill_no or '').strip().isdigit()
                        else (existing.bill_no or '').strip().casefold()
                    ) == normalized)
                    if duplicate:
                        duplicate_rows.append(row)
                    else:
                        row.write({'package_id': matches.id})
                else:
                    duplicate_rows.append(row)

        if tender.x_selected_boq_package_id not in packages:
            tender.x_selected_boq_package_id = packages[0].id
        if unlinked_orders:
            tender.message_post(body=(
                'Migration note: %s unlinked quotation(s) were preserved because their BOQ package could not be inferred safely '
                'and their package cannot be inferred safely. Review quotations: %s.'
            ) % (len(unlinked_orders), ', '.join(unlinked_orders.mapped('display_name'))))
        if duplicate_rows:
            tender.message_post(body=(
                'Migration note: %s legacy Summary Bill row(s) were preserved outside a package because their package '
                'was ambiguous or would duplicate a Bill No. Record IDs: %s. Review them before deleting.'
            ) % (len(duplicate_rows), ', '.join(map(str, [row.id for row in duplicate_rows]))))
    cr.execute("""
        UPDATE tender_costline AS cost
           SET package_id = order_doc.x_tender_boq_package_id
          FROM sale_order_line AS line, sale_order AS order_doc
         WHERE cost.sale_order_line_id = line.id
           AND line.order_id = order_doc.id
           AND cost.package_id IS NULL
           AND order_doc.x_tender_boq_package_id IS NOT NULL
    """)
    cr.execute("""
        UPDATE tender_costline AS cost
           SET package_id = bom.package_id
          FROM tender_bom AS bom
         WHERE cost.bom_id = bom.id
           AND cost.package_id IS NULL
           AND bom.package_id IS NOT NULL
    """)
