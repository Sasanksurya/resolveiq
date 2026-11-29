"""Turn raw CFPB product names into clean training labels.

CFPB switched to a new product list on 2023-08-25 (see docs/data_notes.md,
finding 10). Three products were retired. Two of them were split by
sub-product, so normalisation looks at (product, sub_product).
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]
CATEGORY_MAP_PATH = REPO_ROOT / "config" / "category_map.yaml"

CREDIT_REPORTING = "Credit reporting or other personal consumer reports"
DEBT_OR_CREDIT_MGMT = "Debt or credit management"
CREDIT_CARD = "Credit card"
PREPAID_CARD = "Prepaid card"
PAYDAY_NEW = "Payday loan, title loan, personal loan, or advance loan"

# The current (post 2023-08-25) product list. These are the classifier's labels.
CURRENT_PRODUCTS: frozenset[str] = frozenset(
    {
        "Checking or savings account",
        CREDIT_CARD,
        CREDIT_REPORTING,
        "Debt collection",
        DEBT_OR_CREDIT_MGMT,
        "Money transfer, virtual currency, or money service",
        "Mortgage",
        PAYDAY_NEW,
        PREPAID_CARD,
        "Student loan",
        "Vehicle loan or lease",
    }
)

# Retired products that map to one new product whatever the sub-product.
RENAMED: dict[str, str] = {
    "Payday loan, title loan, or personal loan": PAYDAY_NEW,
}

# Retired products that were split: old product -> {sub_product: new product}.
SPLIT_BY_SUB_PRODUCT: dict[str, dict[str, str]] = {
    "Credit reporting, credit repair services, or other personal consumer reports": {
        "Credit reporting": CREDIT_REPORTING,
        "Other personal consumer report": CREDIT_REPORTING,
        "Credit repair services": DEBT_OR_CREDIT_MGMT,
    },
    "Credit card or prepaid card": {
        "General-purpose credit card or charge card": CREDIT_CARD,
        "Store credit card": CREDIT_CARD,
        "General-purpose prepaid card": PREPAID_CARD,
        "Government benefit card": PREPAID_CARD,
        "Gift card": PREPAID_CARD,
        "Payroll card": PREPAID_CARD,
        "Student prepaid card": PREPAID_CARD,
    },
}


class UnknownProductError(ValueError):
    """Raised for a product or sub-product we have no rule for."""


def normalise_product(product: str | None, sub_product: str | None) -> str:
    """Return the current CFPB product name for a (product, sub_product) pair.

    Raises UnknownProductError instead of guessing, so a new CFPB name shows
    up as a failure rather than a silently wrong label.
    """
    name = (product or "").strip()
    sub = (sub_product or "").strip()
    if name in CURRENT_PRODUCTS:
        return name
    if name in RENAMED:
        return RENAMED[name]
    if name in SPLIT_BY_SUB_PRODUCT:
        mapping = SPLIT_BY_SUB_PRODUCT[name]
        if sub not in mapping:
            raise UnknownProductError(f"No rule for sub-product {sub!r} of {name!r}")
        return mapping[sub]
    raise UnknownProductError(f"Unknown product {name!r}")


@lru_cache(maxsize=4)
def _load_category_map(path: Path) -> dict:
    with path.open(encoding="utf-8") as f:
        return yaml.safe_load(f)


UNMAPPED = "UNMAPPED"


def rbi_category(product: str, path: Path = CATEGORY_MAP_PATH) -> str:
    """RBI category for a normalised product, from products.<p>.default.

    Products with no RBI equivalent (category: null) return UNMAPPED.
    Issue-level overrides in the map are not used: the classifier predicts
    the product only.
    """
    products = _load_category_map(path)["products"]
    if product not in products:
        raise UnknownProductError(f"{product!r} is not in {path.name}")
    return products[product]["default"].get("category") or UNMAPPED
