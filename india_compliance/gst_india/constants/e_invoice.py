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

E_INVOICE_DOCTYPES = ("Sales Invoice", "Purchase Invoice")
