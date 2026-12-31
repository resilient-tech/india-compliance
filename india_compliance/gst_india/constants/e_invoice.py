CANCEL_REASON_CODES = {
    "Duplicate": "1",
    "Order Cancelled": "3",
    "Data Entry Mistake": "2",
    "Others": "4",
}

ITEM_LIMIT = 1000

E_INVOICE_DOCTYPES = ("Sales Invoice", "Purchase Invoice")

# Law: NIC e-invoice API v1.03, Generate IRN schema (SupTyp)
RCM_SUPPLY_TYPES = {
    "Unregistered": "RCMDOM",
    "Overseas": "RCMIMP",
}

# Law: NIC e-invoice API v1.03, release note dt 18.11.2026
E_INVOICE_FROM_PI_START_DATE = "2026-12-15"

# Law: Notfn 05/2026-CT dt 26.10.2026 para 67; INV-01 schema 1.2 adds SEZWPA and SEZWPNA
# key: is_sez_non_authorised_supply
SEZ_WITH_PAYMENT_SUPPLY_TYPES = {
    0: "SEZWPA",
    1: "SEZWPNA",
}

# Law: Notfn 05/2026-CT dt 26.10.2026 para 67, w.e.f. 01.01.2027
E_INVOICE_SEZ_CODES_START_DATE = "2027-01-01"
