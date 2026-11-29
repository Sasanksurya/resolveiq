import pytest

from ml_service.labels import (
    CURRENT_PRODUCTS,
    RENAMED,
    SPLIT_BY_SUB_PRODUCT,
    UNMAPPED,
    UnknownProductError,
    normalise_product,
    rbi_category,
)

OLD_CREDIT_REPORTING = (
    "Credit reporting, credit repair services, or other personal consumer reports"
)


@pytest.mark.parametrize("product", sorted(CURRENT_PRODUCTS))
def test_current_products_pass_through(product: str) -> None:
    assert normalise_product(product, "anything") == product
    assert normalise_product(product, None) == product


@pytest.mark.parametrize(
    ("product", "sub_product", "expected"),
    [
        (OLD_CREDIT_REPORTING, "Credit reporting", "Credit reporting or other personal consumer reports"),
        (OLD_CREDIT_REPORTING, "Other personal consumer report", "Credit reporting or other personal consumer reports"),
        (OLD_CREDIT_REPORTING, "Credit repair services", "Debt or credit management"),
        ("Credit card or prepaid card", "General-purpose credit card or charge card", "Credit card"),
        ("Credit card or prepaid card", "Store credit card", "Credit card"),
        ("Credit card or prepaid card", "General-purpose prepaid card", "Prepaid card"),
        ("Credit card or prepaid card", "Government benefit card", "Prepaid card"),
        ("Credit card or prepaid card", "Gift card", "Prepaid card"),
        ("Credit card or prepaid card", "Payroll card", "Prepaid card"),
        ("Payday loan, title loan, or personal loan", "Installment loan",
         "Payday loan, title loan, personal loan, or advance loan"),
        ("Payday loan, title loan, or personal loan", None,
         "Payday loan, title loan, personal loan, or advance loan"),
    ],
)
def test_retired_products_map_to_new_names(product: str, sub_product: str | None, expected: str) -> None:
    assert normalise_product(product, sub_product) == expected


def test_whitespace_is_ignored() -> None:
    assert normalise_product("  Credit card or prepaid card ", " Gift card ") == "Prepaid card"


def test_every_rule_points_at_a_current_product() -> None:
    targets = set(RENAMED.values())
    for mapping in SPLIT_BY_SUB_PRODUCT.values():
        targets |= set(mapping.values())
    assert targets <= CURRENT_PRODUCTS


@pytest.mark.parametrize(
    ("product", "sub_product"),
    [
        ("Bank account or service", "Checking account"),  # pre-2017 name, not in our data
        (None, None),
        ("", "Credit reporting"),
        ("Credit card or prepaid card", "Mystery card"),
        ("Credit card or prepaid card", None),
        (OLD_CREDIT_REPORTING, None),
    ],
)
def test_unknown_inputs_raise(product: str | None, sub_product: str | None) -> None:
    with pytest.raises(UnknownProductError):
        normalise_product(product, sub_product)


@pytest.mark.parametrize("product", sorted(CURRENT_PRODUCTS))
def test_every_current_product_is_in_category_map(product: str) -> None:
    assert rbi_category(product)  # raises if missing


@pytest.mark.parametrize(
    ("product", "expected"),
    [
        ("Credit card", "CREDIT_CARD"),
        ("Mortgage", "LOANS_AND_ADVANCES"),
        ("Debt collection", "FAIR_PRACTICES_CODE"),
        ("Prepaid card", "DIGITAL_BANKING"),
        ("Credit reporting or other personal consumer reports", "CREDIT_INFORMATION"),
        ("Debt or credit management", UNMAPPED),
    ],
)
def test_rbi_category_uses_product_default(product: str, expected: str) -> None:
    assert rbi_category(product) == expected


def test_rbi_category_rejects_unknown_product() -> None:
    with pytest.raises(UnknownProductError):
        rbi_category("Not a product")
