from odoo import SUPERUSER_ID, api


LEGACY_CATEGORIES = {
    "scope": "Scope of Work",
    "eligibility": "Eligibility & Legal",
    "technical": "Technical Specifications",
    "commercial": "Commercial & Payment Terms",
    "evaluation_criteria": "Evaluation Criteria",
    "submission_document": "Submission Documents",
    "date": "Key Deadlines",
    "security": "Bid / Performance Security",
    "risk": "Identified Risks & Liabilities",
}


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    Category = env["tender.assessment.category"].sudo()
    Assessment = env["tender.assessment"].sudo()
    for legacy_value, label in LEGACY_CATEGORIES.items():
        category = Category.search([("name", "=", label)], limit=1)
        if not category:
            category = Category.create({"name": label})
        Assessment.search([("category", "=", legacy_value), ("category_id", "=", False)]).write({"category_id": category.id})
    fallback = env.ref("acme_tender_management.assessment_category_technical")
    Assessment.search([("category_id", "=", False)]).write({"category_id": fallback.id})
    # Move approvals already through EDM review into the new DM stage.
    cr.execute("UPDATE tender_decision SET state = 'pending_dm' WHERE state = 'reviewed'")
