CANCEL_REASON_CODES = {
    "Duplicate": "1",
    "Order Cancelled": "3",
    "Data Entry Mistake": "2",
    "Others": "4",
}

ITEM_LIMIT = 1000

E_INVOICE_DOCTYPES = ("Sales Invoice", "Purchase Invoice")

# Law: Rule 48(4) CGST Rules; Notfn 13/2020-CT as amended by Notfn 04/2026-CT dt 26.10.2026, w.e.f. 01.01.2027
RCM_SUPPLY_TYPES = {
    "Unregistered": "RCMDOM",
    "Overseas": "RCMIMP",
}

# NIC e-invoice API v1.03 release note dt 18.11.2026: first document date accepted for RCMDOM / RCMIMP
E_INVOICE_FROM_PI_START_DATE = "2026-12-15"
