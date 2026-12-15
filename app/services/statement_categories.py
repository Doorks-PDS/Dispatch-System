"""Merchant categories shared by both statement readers. Callers supply workspace history."""
import re
from app.services import statement_review as review


# The Amex descriptor often includes a city, plan or reference after the merchant.
SOFTWARE = re.compile(r'^\s*(?P<brand>openai|chatgpt|adobe|render\.com|microsoft[ *]+365|google[ *]+workspace|github|intuit[ *]+quickbooks)(?:[^a-z0-9]|$)', re.I)


def category_key(vendor):
    match = SOFTWARE.match(vendor or '')
    if not match:
        return review.merchant(vendor)
    brand = re.sub(r'[ *]+', ' ', match['brand'].lower())
    return 'software:' + ('openai' if brand == 'chatgpt' else brand)


def charge_category(tx, history):
    issuer = tx.get('category') or 'Uncategorized'
    reviewed = [row for row in history if row.get('category_reviewed_at')]
    if reviewed:
        return max(reviewed, key=lambda row: (row['category_reviewed_at'], row.get('id', '')))['category']
    # Older edits have no review timestamp. A saved bank category can also
    # come from editing only the payer, so retain a distinct office category.
    categories = {row['category'] for row in history if row['category'] not in (issuer, 'Uncategorized')
                  and not re.match(r'^(?:Merchandise & Supplies|Business Services|Transportation|Travel|Restaurant|Entertainment)-',row['category'],re.I)}
    if len(categories) == 1:
        return next(iter(categories))
    return 'Software / Subscriptions' if SOFTWARE.match(tx.get('vendor') or '') else issuer
