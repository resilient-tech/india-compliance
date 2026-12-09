"""GSTR-9 as data: its rows in the form's order, the sub-totals and checks between them, and which
books category lands in which row."""

from typing import NamedTuple

from .gstr1 import Category, DocField, ItemField, SubCategory

AMOUNT_FIELDS = (ItemField.TAXABLE_VALUE, ItemField.IGST, ItemField.CGST, ItemField.SGST, ItemField.CESS)


class Row(NamedTuple):
    key: str
    table: str
    description: str
    # 0 is a section, whose heading has no amounts of its own
    indent: int


# Law: Rule 80 CGST Rules, Form GSTR-9; Notfn 12/2024-CT dt 10.07.2024 (4G1, 5C1, 5N, 8A from GSTR-2B);
# Notfn 13/2025-CT dt 17.09.2025, w.e.f. 22.09.2025; relaxations to FY 2025-26 onwards,
# Notfn 05/2026-CT dt 26.10.2026
GSTR9_ROWS = tuple(
    Row(*row)
    for row in (
        ("4", "4", "Outward supplies and advances on which tax is payable", 0),
        ("4A", "4A", "Supplies made to un-registered persons (B2C)", 1),
        ("4B", "4B", "Supplies made to registered persons (B2B)", 1),
        ("4C", "4C", "Zero rated supply (Export) on payment of tax (except supplies to SEZs)", 1),
        ("4D", "4D", "Supply to SEZs on payment of tax", 1),
        ("4E", "4E", "Deemed Exports", 1),
        (
            "4F",
            "4F",
            "Advances on which tax has been paid but invoice has not been issued (not covered under (A) to (E) above)",
            1,
        ),
        ("4G", "4G", "Inward supplies on which tax is to be paid on reverse charge basis", 1),
        (
            "4G1",
            "4G1",
            "Supplies on which e-commerce operator is required to pay tax as per section 9(5) (including amendments, if any) [E-commerce operator to report]",
            1,
        ),
        ("4H", "4H", "Sub-total (A to G1)", 1),
        ("4I", "4I", "Credit Notes issued in respect of transactions specified in (B) to (E) (-)", 1),
        ("4J", "4J", "Debit Notes issued in respect of transactions specified in (B) to (E) (+)", 1),
        ("4K", "4K", "Supplies / tax declared through Amendments (+)", 1),
        ("4L", "4L", "Supplies / tax reduced through Amendments (-)", 1),
        ("4M", "4M", "Sub-total (I to L)", 1),
        ("4N", "4N", "Supplies and advances on which tax is to be paid (H + M)", 1),
        ("5", "5", "Outward supplies on which tax is not payable", 0),
        ("5A", "5A", "Zero rated supply (Export) without payment of tax", 1),
        ("5B", "5B", "Supply to SEZs without payment of tax", 1),
        ("5C", "5C", "Supplies on which tax is to be paid by the recipient on reverse charge basis", 1),
        (
            "5C1",
            "5C1",
            "Supplies on which tax is to be paid by e-commerce operators as per section 9(5) [Supplier to report]",
            1,
        ),
        ("5D", "5D", "Exempted", 1),
        ("5E", "5E", "Nil Rated", 1),
        ("5F", "5F", "Non-GST supply (includes 'no supply')", 1),
        ("5G", "5G", "Sub-total (A to F)", 1),
        ("5H", "5H", "Credit Notes issued in respect of transactions specified in A to F (-)", 1),
        ("5I", "5I", "Debit Notes issued in respect of transactions specified in A to F (+)", 1),
        ("5J", "5J", "Supplies declared through Amendments (+)", 1),
        ("5K", "5K", "Supplies reduced through Amendments (-)", 1),
        ("5L", "5L", "Sub-total (H to K)", 1),
        ("5M", "5M", "Turnover on which tax is not to be paid (G + L)", 1),
        ("5N", "5N", "Total Turnover including advances (4N + 5M - 4G - 4G1)", 1),
        ("6", "6", "ITC availed during the financial year", 0),
        ("6A", "6A", "Total ITC availed through GSTR-3B (Table 4A)", 1),
        (
            "6A1",
            "6A1",
            "ITC of preceding financial year availed in the financial year (which is included in 6A above)"
            " other than ITC reclaimed under rule 37 and rule 37A",
            1,
        ),
        ("6A2", "6A2", "Net ITC availed for the financial year (A - A1)", 1),
        (
            "6B",
            "6B",
            "Inward supplies other than imports and reverse charge (includes services from SEZs)",
            1,
        ),
        ("6B-IN", "6B", "Inputs", 2),
        ("6B-CG", "6B", "Capital Goods", 2),
        ("6B-IS", "6B", "Input Services", 2),
        ("6C", "6C", "Inward supplies from unregistered persons liable to reverse charge", 1),
        ("6C-IN", "6C", "Inputs", 2),
        ("6C-CG", "6C", "Capital Goods", 2),
        ("6C-IS", "6C", "Input Services", 2),
        ("6D", "6D", "Inward supplies from registered persons liable to reverse charge", 1),
        ("6D-IN", "6D", "Inputs", 2),
        ("6D-CG", "6D", "Capital Goods", 2),
        ("6D-IS", "6D", "Input Services", 2),
        ("6E", "6E", "Import of goods (including supplies from SEZs)", 1),
        ("6E-IN", "6E", "Inputs", 2),
        ("6E-CG", "6E", "Capital Goods", 2),
        ("6F", "6F", "Import of services (excluding inward supplies from SEZs)", 1),
        ("6G", "6G", "Input Tax credit received from ISD", 1),
        ("6H", "6H", "Amount of ITC reclaimed under the provisions of the Act", 1),
        ("6I", "6I", "Sub-total (B to H)", 1),
        ("6J", "6J", "Difference (I - A2)", 1),
        ("6K", "6K", "Transition Credit through TRAN-I (including revisions if any)", 1),
        ("6L", "6L", "Transition Credit through TRAN-II", 1),
        (
            "6M",
            "6M",
            "ITC availed through ITC-01, ITC-02, and ITC-02A (other than GSTR-3B and TRAN Forms)",
            1,
        ),
        ("6N", "6N", "Sub-total (K to M)", 1),
        ("6O", "6O", "Total ITC availed (I + N)", 1),
        ("7", "7", "ITC reversed and ineligible ITC for the financial year", 0),
        ("7A", "7A", "As per Rule 37", 1),
        ("7A1", "7A1", "As per Rule 37A", 1),
        ("7A2", "7A2", "As per Rule 38", 1),
        ("7B", "7B", "As per Rule 39", 1),
        ("7C+7D", "7C + 7D", "As per Rule 42 and Rule 43 (split before filing)", 1),
        ("7E", "7E", "As per section 17(5)", 1),
        ("7F", "7F", "Reversal of TRAN-I credit", 1),
        ("7G", "7G", "Reversal of TRAN-II credit", 1),
        ("7H", "7H", "Other reversals", 1),
        ("7I", "7I", "Total ITC reversed (A to H)", 1),
        ("7J", "7J", "Net ITC available for utilisation (6O - 7I)", 1),
        ("8", "8", "Other ITC related information", 0),
        ("8A", "8A", "ITC as per GSTR-2B [Table 3(I) thereof]", 1),
        ("8B", "8B", "ITC as per 6(B)", 1),
        ("8C", "8C", "ITC on inward supplies of this year availed in the next financial year", 1),
        ("8D", "8D", "Difference [A - (B + C)]", 1),
        ("8E", "8E", "ITC available but not availed", 1),
        ("8F", "8F", "ITC available but ineligible", 1),
        ("8G", "8G", "IGST paid on import of goods (including supplies from SEZ)", 1),
        ("8H", "8H", "IGST credit availed on import of goods (as per 6E) in the financial year", 1),
        ("8H1", "8H1", "IGST credit availed on import of goods in the next financial year", 1),
        ("8I", "8I", "Difference [G - (H + H1)]", 1),
        ("8J", "8J", "ITC available but not availed on import of goods (Equal to I)", 1),
        ("8K", "8K", "Total ITC to be lapsed in current financial year (E + F + J)", 1),
        ("PV", "10-14", "Transactions of this financial year declared in the next financial year", 0),
        ("10", "10", "Supplies / tax declared through Invoices/Debit Note/Amendments (+)", 1),
        ("11", "11", "Supplies / tax reduced through Amendments / Credit Note (-)", 1),
        ("12", "12", "ITC of the financial year reversed in the next financial year", 1),
        ("13", "13", "ITC of the financial year availed in the next financial year", 1),
        ("14", "14", "Differential tax paid on account of declaration in 10 and 11", 1),
        (
            "16",
            "16",
            "Information on supplies received from composition taxpayers, deemed supply under section 143 and goods sent on approval basis",
            0,
        ),
        ("16A", "16A", "Supplies received from Composition taxpayers", 1),
        ("16B", "16B", "Deemed supply under section 143", 1),
        ("16C", "16C", "Goods sent on approval basis but not returned", 1),
        ("17", "17", "HSN wise summary of outward supplies", 0),
        ("18", "18", "HSN wise summary of inward supplies", 0),
    )
)

HEADINGS = frozenset(("4", "5", "6", "7", "8", "PV", "16"))

# key: (keys added, keys subtracted); computed in this order. Credit notes and reductions are stored negative.
TOTALS = {
    "4H": (("4A", "4B", "4C", "4D", "4E", "4F", "4G", "4G1"), ()),
    "4M": (("4I", "4J", "4K", "4L"), ()),
    "4N": (("4H", "4M"), ()),
    "5G": (("5A", "5B", "5C", "5C1", "5D", "5E", "5F"), ()),
    "5L": (("5H", "5I", "5J", "5K"), ()),
    "5M": (("5G", "5L"), ()),
    "5N": (("4N", "5M"), ("4G", "4G1")),
    "6B": (("6B-IN", "6B-CG", "6B-IS"), ()),
    "6C": (("6C-IN", "6C-CG", "6C-IS"), ()),
    "6D": (("6D-IN", "6D-CG", "6D-IS"), ()),
    "6E": (("6E-IN", "6E-CG"), ()),
    # every ITC row claimed in the year lands in exactly one of these
    "6A": (("6A1", "6B", "6C", "6D", "6E", "6F", "6G", "6H"), ()),
    "6A2": (("6A",), ("6A1",)),
    "6I": (("6B", "6C", "6D", "6E", "6F", "6G", "6H"), ()),
    "6J": (("6I",), ("6A2",)),
    "6N": (("6K", "6L", "6M"), ()),
    "6O": (("6I", "6N"), ()),
    "7I": (("7A", "7A1", "7A2", "7B", "7C+7D", "7E", "7F", "7G", "7H"), ()),
    "7J": (("6O",), ("7I",)),
    "8B": (("6B",), ()),
    "8D": (("8A",), ("8B", "8C")),
    "8H": (("6E",), ()),
    "8I": (("8G",), ("8H", "8H1")),
    "8J": (("8I",), ()),
    "8K": (("8E", "8F", "8J"), ()),
}

# tables 6 to 8 and rows 12 to 14 report tax only
TAX_ONLY_TABLES = ("6", "7", "8")
TAX_ONLY_ROWS = frozenset(("12", "13", "14"))

# Table 5 lists supplies on which no tax is payable: the form has a taxable value column only
TAXABLE_ONLY_TABLES = ("5",)
TAXABLE_ONLY_ROWS = frozenset(("16A",))

# a difference is a check: with one side unknown it would show a gap that is not there
DIFFERENCE_ROWS = frozenset(("6J", "8D", "8I"))

# Law: Part V (8C, 8H1, 10, 11, 13) takes the next year's returns of April to October, filed up to 30 November;
# s.16(4) CGST Act; Form GSTR-9 instructions, Notfn 13/2025-CT dt 17.09.2025, w.e.f. 22.09.2025
NEXT_YEAR_MONTHS = 7

# Filter By: which month a purchase's ITC counts in
ITC_CLAIM_PERIOD = "ITC Claim Period"
POSTING_DATE = "Posting Date"

# by posting date a bill is claimed in the year it is posted, so ITC claimed in another year is unknown
CLAIM_PERIOD_ROWS = frozenset(("6A1", "8C", "8H1", "13"))

# shown on a collapsed section header
SECTION_TOTALS = {"4": "4N", "5": "5M", "6": "6O", "7": "7I"}

# the engine and rule behind each row filled from books; read on the page and in the export
SOURCES = {
    "4A": "GSTR-1: B2C (Large) + B2C (Others), credit and debit notes netted",
    "4B": "GSTR-1: B2B Regular",
    "4C": "GSTR-1: Export With Payment of Tax",
    "4D": "GSTR-1: SEZ With Payment of Tax",
    "4E": "GSTR-1: Deemed Exports",
    "4F": "GSTR-1: Advances Received less Advances Adjusted (Payment Entry)",
    "4I": "GSTR-1: credit notes of B2B, SEZ / exports with tax, deemed exports",
    "4J": "GSTR-1: debit notes of B2B, SEZ / exports with tax, deemed exports",
    "5A": "GSTR-1: Export Without Payment of Tax",
    "5B": "GSTR-1: SEZ Without Payment of Tax",
    "5C": "GSTR-1: B2B Reverse Charge",
    "5C1": "GSTR-1: supplies through e-commerce operator liable u/s 9(5)",
    "5D": "GSTR-1: Nil-Rated, Exempted, Non-GST: items with GST Treatment Exempted",
    "5E": "GSTR-1: Nil-Rated, Exempted, Non-GST: items with GST Treatment Nil-Rated",
    "5F": "GSTR-1: Nil-Rated, Exempted, Non-GST: items with GST Treatment Non-GST",
    "5H": "GSTR-1: credit notes of SEZ / exports without tax, reverse charge, nil-rated, exempted, non-GST",
    "5I": "GSTR-1: debit notes of SEZ / exports without tax, reverse charge, nil-rated, exempted, non-GST",
    "10": "Debit notes posted April to October of next year against Sales Invoices of this year",
    "11": "Credit notes posted April to October of next year against Sales Invoices of this year",
    "17": "GSTR-1: HSN Summary, B2B and B2C together",
    "4G": "GSTR-3B 3.1(d): Purchase Invoices with Reverse Charge, by posting date",
    "6A1": "GSTR-3B 4(A): ITC Available on documents posted before this year, claimed in it",
    "6B-IN": "GSTR-3B 4(A)(5) All Other ITC: inputs",
    "6B-CG": "GSTR-3B 4(A)(5) All Other ITC: items marked Is Fixed Asset",
    "6B-IS": "GSTR-3B 4(A)(5) All Other ITC: items with an HSN code starting 99",
    "6C-IN": "GSTR-3B 4(A)(3) Reverse Charge from unregistered suppliers: inputs",
    "6C-CG": "GSTR-3B 4(A)(3) Reverse Charge from unregistered suppliers: items marked Is Fixed Asset",
    "6C-IS": "GSTR-3B 4(A)(3) Reverse Charge from unregistered suppliers: items with an HSN code starting 99",
    "6D-IN": "GSTR-3B 4(A)(3) Reverse Charge from registered suppliers: inputs",
    "6D-CG": "GSTR-3B 4(A)(3) Reverse Charge from registered suppliers: items marked Is Fixed Asset",
    "6D-IS": "GSTR-3B 4(A)(3) Reverse Charge from registered suppliers: items with an HSN code starting 99",
    "6E-IN": "GSTR-3B 4(A)(1) Import Of Goods (Bill of Entry, SEZ purchases): inputs",
    "6E-CG": "GSTR-3B 4(A)(1) Import Of Goods (Bill of Entry, SEZ purchases): items marked Is Fixed Asset",
    "6F": "GSTR-3B 4(A)(2) Import Of Service",
    "6G": "GSTR-3B 4(A)(4) ISD Recipient Invoice",
    "6H": "GSTR-3B 4(D)(1): Journal Entry Reclaim of ITC Reversal",
    "7C+7D": "GSTR-3B 4(B)(1): Journal Entry Reversal Of ITC, As per rules 42 & 43 of CGST Rules",
    "7E": "GSTR-3B 4(B)(1): items marked Is Ineligible for ITC, on documents posted this year",
    "7H": "GSTR-3B 4(B)(2): Journal Entry Reversal Of ITC, Others",
    "8C": "As 6B, on documents posted this year and claimed April to October next year",
    "8G": "Bill of Entry and SEZ purchases (Import Of Goods), by posting date",
    "8H1": "As 6E, on documents posted this year and claimed April to October next year",
    "13": "ITC Available on documents posted this year and claimed April to October next year",
    "16A": "Purchase Invoices from Registered Composition suppliers, by posting date",
    "18": "Purchase Invoice and Bill of Entry items, as the HSN-wise summary of inward supplies",
}


# which row a sales category lands in, as GSTR-1 sorts the invoice
SALES_SUB_CATEGORY_ROWS = {
    SubCategory.B2CL.value: "4A",
    SubCategory.B2CS.value: "4A",
    SubCategory.B2B_REGULAR.value: "4B",
    SubCategory.EXPWP.value: "4C",
    SubCategory.SEZWP.value: "4D",
    SubCategory.DE.value: "4E",
    SubCategory.EXPWOP.value: "5A",
    SubCategory.SEZWOP.value: "5B",
    SubCategory.B2B_REVERSE_CHARGE.value: "5C",
}
SALES_CATEGORY_ROWS = {Category.ECOM_RCM.value: "5C1"}
NIL_EXEMPT_ROWS = {"Exempted": "5D", "Nil-Rated": "5E", "Non-GST": "5F"}

# credit / debit notes: on supplies with tax, and on supplies without (SEZ and exports without tax, reverse charge,
# nil-rated, exempted, non-GST)
NOTE_ROWS = {"credit": "4I", "debit": "4J"}
TAX_FREE_NOTE_ROWS = {"credit": "5H", "debit": "5I"}

# notes of next April to October against this year's sales
NEXT_YEAR_NOTE_ROWS = {"credit": "11", "debit": "10"}

ADVANCES_ROW = "4F"

# Tables 17 and 18 hold GSTR-1's HSN rows, which name the amounts as a document's totals
HSN_OUTWARD_ROW = "17"
HSN_INWARD_ROW = "18"
HSN_ROWS = frozenset((HSN_OUTWARD_ROW, HSN_INWARD_ROW))
HSN_AMOUNT_FIELDS = {
    ItemField.TAXABLE_VALUE: DocField.TAXABLE_VALUE,
    ItemField.IGST: DocField.IGST,
    ItemField.CGST: DocField.CGST,
    ItemField.SGST: DocField.SGST,
    ItemField.CESS: DocField.CESS,
}
