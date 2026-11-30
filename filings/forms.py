"""Plain-language descriptions of SEC forms, and a one-line summary of a Form 4's trades.

The Alerts list shows a description on every row: 8-K items have SEC's own titles, but most filings
(Form 4, Form 144, proxies, prospectuses) have no items, and a bare form number says little to a
reader who is not a securities lawyer. These are short paraphrases of what each form is for, written
for that reader. Numbers in a Form 4 summary come from the filing's own XML (``form4_transactions``).
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from decimal import Decimal

AMENDMENT_SUFFIX = "/A"

FORM_DESCRIPTIONS: dict[str, str] = {
    # Insiders
    "3": "An insider's first report of their holdings",
    "4": "An insider's report of a trade",
    "5": "An insider's yearly report of trades not reported on Form 4",
    "144": "Notice of a planned sale of restricted or control shares",
    # Periodic and current reports
    "8-K": "Current report on a major event",
    "10-Q": "Quarterly report",
    "10-K": "Annual report",
    "20-F": "Annual report of a foreign company",
    "6-K": "Report from a foreign company: news, results or notices",
    "11-K": "Annual report of an employee stock plan",
    "ARS": "Annual report to shareholders",
    "SD": "Report on conflict minerals in its products",
    "IRANNOTICE": "Notice of dealings involving Iran",
    # Shareholder votes
    "DEF 14A": "Proxy statement for a shareholder meeting",
    "PRE 14A": "Draft proxy statement for a shareholder meeting",
    "DEFA14A": "Extra material for a shareholder vote",
    "PX14A6G": "A shareholder's letter urging others how to vote",
    "N-PX": "A fund's record of how it voted its shares",
    # Large holders
    "SC 13G": "Holding of over 5% by a passive investor",
    "SCHEDULE 13G": "Holding of over 5% by a passive investor",
    "SC 13D": "Holding of over 5% by an investor who may seek influence",
    "SCHEDULE 13D": "Holding of over 5% by an investor who may seek influence",
    "13F-HR": "An investment manager's quarterly list of holdings",
    # Offerings and listings
    "S-1": "Registration of new shares, such as for an IPO",
    "S-1MEF": "Adds shares to an offering already registered",
    "F-1": "Registration of new shares by a foreign company",
    "S-3": "Registration of shares or debt to sell later",
    "S-3ASR": "Registration of shares or debt to sell later",
    "F-3ASR": "Registration of shares or debt to sell later, by a foreign company",
    "S-4": "Registration of shares for a merger or exchange",
    "S-8": "Registration of shares for employee stock plans",
    "S-8 POS": "Change to a registration of employee-plan shares",
    "424B1": "Final prospectus for an offering",
    "424B2": "Final prospectus for an offering",
    "424B3": "Final prospectus for an offering",
    "424B4": "Final prospectus for an offering",
    "424B5": "Final prospectus for an offering",
    "424B7": "Final prospectus for an offering",
    "FWP": "Marketing material for an offering",
    "425": "Communication about a merger or exchange offer",
    "CB": "Notice of a tender or exchange offer for a foreign company",
    "D": "Notice of a private sale of securities",
    "REGDEX": "Notice of a private sale of securities",
    "DRS": "Confidential draft registration, such as before an IPO",
    "DRSLTR": "Letter about a confidential draft registration",
    "8-A12B": "Registration of a class of shares for an exchange listing",
    "CERT": "An exchange's approval of a listing",
    "CERTNAS": "Nasdaq's approval of a listing",
    "25-NSE": "An exchange's notice removing a security from listing",
    "EFFECT": "SEC notice that a registration has taken effect",
    # Letters with SEC staff
    "CORRESP": "The company's letter to SEC staff",
    "UPLOAD": "SEC staff's letter to the company",
    "CT ORDER": "SEC grant of confidential treatment for part of a filing",
}

# What each Form 4 transaction code means for the shares, by direction (A acquired, D disposed).
# SEC's codes are in the Form 4 instructions; these are the plain words for the common ones.
_TRADE_LABELS: dict[tuple[str, str | None], str] = {
    ("P", "A"): "Open-market purchase",
    ("S", "D"): "Sale",
    ("A", "A"): "Award",
    ("F", "D"): "Withheld for tax",
    ("M", "A"): "Exercise or vesting",
    ("X", "A"): "Option exercise",
    ("C", "A"): "Converted in",
    ("C", "D"): "Converted out",
    ("G", "A"): "Gift received",
    ("G", "D"): "Gift given",
    ("D", "D"): "Sold back to the company",
    ("U", "D"): "Tendered in a takeover",
}

_DIRECTION = {"A": "acquired", "D": "disposed"}

# More kinds than this in one Form 4 are counted rather than listed, to keep the row on one line.
MAX_TRADE_KINDS = 2

_shares = "{:,.0f}"


def form_description(form_type: str) -> str | None:
    """What the form is, in plain words; "(amended)" for an amendment; None if not known."""
    form = form_type.strip().upper()
    amended = form.endswith(AMENDMENT_SUFFIX)
    base = form.removesuffix(AMENDMENT_SUFFIX) if amended else form
    description = FORM_DESCRIPTIONS.get(base)
    if description is None:
        return None
    return f"{description} (amended)" if amended else description


def _share_text(shares: Decimal | float | None) -> str:
    """ " 12,000 sh", or nothing when the filing gave no share count (a footnote, say)."""
    if shares is None:
        return ""
    value = Decimal(str(shares))
    text = _shares.format(value) if value == value.to_integral_value() else f"{value:,.2f}".rstrip("0")
    return f" {text} sh"


def trade_label(code: str, direction: str | None) -> str:
    """ "Sale", "Award", or for a rare code its letter and direction: "Code J, disposed"."""
    label = _TRADE_LABELS.get((code, direction))
    if label:
        return label
    return f"Code {code}, {_DIRECTION[direction]}" if direction in _DIRECTION else f"Code {code}"


def form4_summary(trades: Iterable[Sequence[object]], owners: str | None, roles: str | None) -> list[str]:
    """Up to two lines: the trades by kind, largest first, then who filed.

    ``trades`` are ``(code, direction, total shares)`` per kind. Example:
    ``["Sale 12,000 sh, withheld for tax 1,200 sh", "Huang Jen Hsun · President and CEO"]``.
    """
    kinds = [(str(code), None if d is None else str(d), shares) for code, d, shares in trades]
    lines: list[str] = []
    if kinds:
        shown = [f"{trade_label(code, d)}{_share_text(shares)}" for code, d, shares in kinds[:MAX_TRADE_KINDS]]
        # Lower-case the later kinds so the list reads as one phrase; codes keep their capital.
        text = ", ".join([shown[0], *(s if s.startswith("Code ") else s[0].lower() + s[1:] for s in shown[1:])])
        if len(kinds) > MAX_TRADE_KINDS:
            more = len(kinds) - MAX_TRADE_KINDS
            text += f", and {more} other kind{'s' if more > 1 else ''}"
        lines.append(text)
    who = (owners or "").replace("; ", ", ").strip()
    if who:
        role = (roles or "").replace("; ", ", ").strip()
        lines.append(f"{who} · {role}" if role else who)
    return lines
