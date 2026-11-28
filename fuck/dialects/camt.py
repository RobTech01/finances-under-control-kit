"""camt.052 and camt.053 XML dialect (ISO 20022 account reports and statements).

The first layout that the parser read declares ISO-8859-1 in the prolog.
An unsigned Amt plus CdtDbtInd carry the sign.
Sts=BOOK marks a real posting.
AcctSvcrRef is the tx_id source.
It needs no balance fallback, unlike Revolut.
An entry may have no AcctSvcrRef, or a placeholder.
Then a hash of the own fields of the entry plus a repeat counter keeps
identical same-day entries apart and stable across runs.

The parser reads the namespace from the tag of the parsed root.
So the schema version pin lives in sniffs() alone.
Schema versions differ in small ways.
The parser reads both ways:
<Sts><Cd> or a flat <Sts>, BookgDt/Dt or BookgDt/DtTm,
and party names with or without the Pty wrapper.

The parser counts skipped rows and never drops them silently.
It never raises an error for a single entry.
Two document-level cases raise ET.ParseError instead of guessing.
Case 1: a root that carries no namespace.
Case 2: a message that holds neither an account report nor a statement.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from collections import Counter
from datetime import date
from functools import lru_cache
from decimal import Decimal, InvalidOperation
from pathlib import Path

from fuck.model import Format, ParseResult, SkippedRow, Transaction, derive_tx_id

# camt.052 (account report) and camt.053 (statement), any schema version.
_NAMESPACE_RE = re.compile(r"urn:iso:std:iso:20022:tech:xsd:camt\.05[23]\.001\.\d+")
# Message element under Document, then the element that holds the entries.
_MESSAGES = (("BkToCstmrAcctRpt", "Rpt"), ("BkToCstmrStmt", "Stmt"))

_MREF_RE = re.compile(r"MREF: (\S+)")
_CRED_RE = re.compile(r"CRED: (\S+)")
# A Visa card debit names no creditor.
# Its reference opens with the merchant, then "<currency> <amount>".
# Example: "MUSTERSHOP BERLIN DE EUR 3,90 Umsatz vom 01.01.2026 Visa Hauptkarte".
# The tail is required, so a SEPA reference that quotes an amount names no payee.
_CARD_MERCHANT_RE = re.compile(
    r"(.+?)\s+[A-Z]{3}\s+\d[\d.]*,\d\d\b.*Umsatz vom\s+\d\d\.\d\d\.\d{4}\s+Visa", re.DOTALL
)


# Values that banks write where no reference exists.
_NO_REF = ("", "nonref", "notprovided")

INFO = Format("camt.052 / camt.053 XML (ISO 20022)", checked=True)


def sniffs(sample: bytes) -> bool:
    # utf-8-sig strips a leading UTF-8 BOM if present.
    # errors="replace" stays safe even when the 4096-byte sniff window
    # cuts through non-ASCII bytes deeper in an ISO-8859-1 document.
    # The prolog and the namespace URI that we look for are plain ASCII anyway.
    text = sample.decode("utf-8-sig", errors="replace").lstrip()
    return text.startswith("<?xml") and _NAMESPACE_RE.search(text) is not None


@lru_cache(maxsize=None)
def _qpath(path: str, ns: str) -> str:
    return "/".join(f"{{{ns}}}{part}" for part in path.split("/"))


def _text(elem: ET.Element, path: str, ns: str) -> str | None:
    found = elem.find(_qpath(path, ns))
    return found.text if found is not None else None


def _first(elem: ET.Element, ns: str, *paths: str) -> str | None:
    """Return the first path that is present, from the paths of several layouts."""
    return next((t for p in paths if (t := _text(elem, p, ns)) is not None), None)


def _raw(ntry: ET.Element) -> str:
    return ET.tostring(ntry, encoding="unicode")


def parse(path: Path) -> ParseResult:
    from fuck.dialects import REGISTRY  # Lazy import, because the package imports this module.

    tree = ET.parse(path)  # Honors the encoding that the prolog declares.
    root = tree.getroot()
    if "{" not in root.tag:
        raise ET.ParseError(f"root element carries no namespace: {root.tag}")
    ns = root.tag[root.tag.index("{") + 1 : root.tag.index("}")]

    transactions: list[Transaction] = []
    skipped: list[SkippedRow] = []

    reports = [r for msg, tag in _MESSAGES for r in root.findall(_qpath(f"{msg}/{tag}", ns))]
    if not reports:
        held = ", ".join(c.tag.rpartition("}")[2] for c in root) or "nothing"
        raise ET.ParseError(f"no BkToCstmrAcctRpt/Rpt or BkToCstmrStmt/Stmt in the document, it holds: {held}")

    # Counts repeats of one unreferenced entry within this file only.
    # Identical unreferenced entries in different files get the same id.
    # The audit drops them as duplicates, because they look like a re-export.
    repeats: Counter[tuple[str, ...]] = Counter()

    for rpt in reports:
        iban = _text(rpt, "Acct/Id/IBAN", ns) or ""
        # The BIC stands in for a missing name.
        # Two exports of one account may name the servicer differently
        # (name in one, BIC in the other).
        # They get different sources and do not dedup against each other.
        svcr = (_first(rpt, ns, "Acct/Svcr/FinInstnId/Nm", "Acct/Svcr/FinInstnId/BIC",
                       "Acct/Svcr/FinInstnId/BICFI") or "").strip()
        first_token = svcr.split()[0] if svcr else ""
        source = first_token.lower() or "camt"
        if first_token and source in REGISTRY:  # Rules elsewhere key on source names.
            source = f"camt-{source}"

        if not svcr:
            account = "camt"
        elif not iban:
            account = source
        else:
            account = f"{first_token} {iban[-4:]}"

        for ntry in rpt.findall(_qpath("Ntry", ns)):
            # 1. Sts checks.
            sts = _text(ntry, "Sts/Cd", ns)
            if sts is None:  # Older schemas: <Sts>BOOK</Sts>.
                flat = ntry.find(_qpath("Sts", ns))
                sts = flat.text.strip() if flat is not None and flat.text and flat.text.strip() else None
            if sts is None:
                skipped.append(SkippedRow(reason="malformed", raw=_raw(ntry)))
                continue
            if sts != "BOOK":
                skipped.append(SkippedRow(reason=f"state={sts}", raw=_raw(ntry)))
                continue

            # 2. TxDtls count.
            txdtls_list = ntry.findall(_qpath("NtryDtls/TxDtls", ns))
            if len(txdtls_list) > 1:
                skipped.append(
                    SkippedRow(reason="unsupported=multi-txdtls", raw=_raw(ntry))
                )
                continue
            txdtls = txdtls_list[0] if txdtls_list else None

            # 3. Required fields / malformed.
            amt_elem = ntry.find(_qpath("Amt", ns))
            cdt_dbt_ind = _text(ntry, "CdtDbtInd", ns)
            # The calendar day as the bank wrote it, with no timezone conversion.
            bookg_dt = (_first(ntry, ns, "BookgDt/Dt", "BookgDt/DtTm") or "").strip()

            if (
                amt_elem is None
                or not amt_elem.text
                or "Ccy" not in amt_elem.attrib
                or cdt_dbt_ind not in ("DBIT", "CRDT")
                or not bookg_dt
            ):
                skipped.append(SkippedRow(reason="malformed", raw=_raw(ntry)))
                continue

            amt_text = amt_elem.text
            currency = amt_elem.attrib["Ccy"]

            try:
                amount = Decimal(amt_text)
                booked_date = date.fromisoformat(bookg_dt[:10])
            except (InvalidOperation, ValueError):
                skipped.append(SkippedRow(reason="malformed", raw=_raw(ntry)))
                continue

            if not amount.is_finite():
                # Decimal("NaN") and Decimal("Infinity") parse without
                # raising InvalidOperation above.
                # They would poison sum(amount_eur) and every KPI built on it.
                skipped.append(SkippedRow(reason="malformed", raw=_raw(ntry)))
                continue

            # 4. Sign. It must survive even when amount_eur ends up None.
            is_debit = cdt_dbt_ind == "DBIT"
            if is_debit:
                amount = -amount
                raw_amount = f"-{amt_text}"
            else:
                raw_amount = amt_text

            quality: list[str] = []
            if currency == "EUR":
                amount_eur = amount
            else:
                amount_eur = None
                quality.append("non_eur_unconverted")

            # 7. memo: verbatim join, no strip (the bank pre-wraps in-band).
            # Read it before step 6, because the card fallback of step 6 needs it.
            if txdtls is not None:
                ustrd_elems = txdtls.findall(_qpath("RmtInf/Ustrd", ns))
                memo = "".join(u.text or "" for u in ustrd_elems)
            else:
                memo = ""

            # 5. tx_id: AcctSvcrRef is the rank-1 discriminator.
            # Else use the own fields of the entry.
            # A repeat counter keeps two identical entries as two rows.
            # NtryRef joins the hash only.
            # It is often a per-statement sequence number, so it is no id alone.
            ref = (_text(ntry, "AcctSvcrRef", ns) or "").strip()
            if ref.lower() not in _NO_REF:
                tx_id = derive_tx_id(source, iban, ref)
            else:
                e2e = (_text(txdtls, "Refs/EndToEndId", ns) if txdtls is not None else None) or ""
                ntry_ref = (_text(ntry, "NtryRef", ns) or "").strip()
                fields = (source, iban, "no-ref", str(booked_date), amt_text, cdt_dbt_ind, e2e, memo, ntry_ref)
                tx_id = derive_tx_id(*fields, str(repeats[fields]))
                repeats[fields] += 1

            # 6. payee_raw: the *other* party, else the merchant of a card
            # reference, else AddtlNtryInf, else "".
            addtl_info = _text(ntry, "AddtlNtryInf", ns) or ""
            payee_raw = None
            if txdtls is not None:
                party = "Cdtr" if is_debit else "Dbtr"
                payee_raw = _first(txdtls, ns, f"RltdPties/{party}/Pty/Nm", f"RltdPties/{party}/Nm")
            if not payee_raw and txdtls is not None:
                card = _CARD_MERCHANT_RE.match(memo)
                payee_raw = card and card.group(1).strip()
            payee_raw = payee_raw or addtl_info

            # 6b. counterparty_iban: the account of the other party.
            # It follows the same direction rule as payee_raw.
            counterparty_iban = None
            if txdtls is not None:
                other_acct_path = (
                    "RltdPties/CdtrAcct/Id/IBAN"
                    if is_debit
                    else "RltdPties/DbtrAcct/Id/IBAN"
                )
                counterparty_iban = _text(txdtls, other_acct_path, ns)

            # 8. booking_type.
            # The BkTxCd fallback yields codes, not the German booking text.
            # So the standing-order rule in detect.py ("dauerauftrag") does not
            # fire for files that carry only codes.
            booking_type = (addtl_info or _text(ntry, "BkTxCd/Prtry/Cd", ns)
                            or _text(ntry, "BkTxCd/Domn/Fmly/Cd", ns) or "")

            # 9. mandate_ref and creditor_id: use the dedicated field, else the memo regex.
            mandate_ref = _text(txdtls, "Refs/MndtId", ns) if txdtls is not None else None
            if mandate_ref is None:
                m = _MREF_RE.search(memo)
                mandate_ref = m.group(1) if m else None

            creditor_id = (
                _first(txdtls, ns, "RltdPties/Cdtr/Pty/Id/PrvtId/Othr/Id", "RltdPties/Cdtr/Id/PrvtId/Othr/Id")
                if txdtls is not None
                else None
            )
            if creditor_id is None:
                m = _CRED_RE.search(memo)
                creditor_id = m.group(1) if m else None

            transactions.append(
                Transaction(
                    source=source,
                    account=account,
                    booked_date=booked_date,
                    amount_eur=amount_eur,
                    currency=currency,
                    raw_amount=raw_amount,
                    payee_raw=payee_raw,
                    tx_id=tx_id,
                    payee_norm="",
                    memo=memo,
                    booking_type=booking_type,
                    mandate_ref=mandate_ref,
                    creditor_id=creditor_id,
                    mcc=None,
                    quality=tuple(quality),
                    account_iban=iban or None,
                    counterparty_iban=counterparty_iban,
                )
            )

    return ParseResult(transactions=transactions, skipped=tuple(skipped),
                       checked=ns.endswith("camt.052.001.08"))
