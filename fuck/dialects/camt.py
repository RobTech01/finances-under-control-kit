"""camt.052 and camt.053 XML dialect (ISO 20022 account reports and statements).

`Amt` has no sign, so `CdtDbtInd` gives it.
Only entries with the status BOOK are real postings.
Schema versions and banks differ in small ways, so some fields have several paths.
sniffs() alone decides which versions pass.
A root with no namespace, or a document with no report or statement, raises ET.ParseError.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from datetime import date
from functools import lru_cache, partial
from pathlib import Path

from fuck.dialects._rows import collect, flags, money, numbered_ids
from fuck.model import Format, ParseResult, SkippedRow, Transaction, derive_tx_id

INFO = Format("camt.052 / camt.053 XML (ISO 20022)", checked=True)

_NAMESPACE_RE = re.compile(r"urn:iso:std:iso:20022:tech:xsd:camt\.05[23]\.001\.\d+")
_REPORTS = ("BkToCstmrAcctRpt/Rpt", "BkToCstmrStmt/Stmt")

_MREF_RE = re.compile(r"MREF: (\S+)")
_CRED_RE = re.compile(r"CRED: (\S+)")
# A Visa card debit names its merchant only at the start of the reference.
# Example: "MUSTERSHOP BERLIN DE EUR 3,90 Umsatz vom 01.01.2026 Visa Hauptkarte".
# The tail is required, so a SEPA reference that quotes an amount names no payee.
_CARD_MERCHANT_RE = re.compile(
    r"(.+?)\s+[A-Z]{3}\s+\d[\d.]*,\d\d\b.*Umsatz vom\s+\d\d\.\d\d\.\d{4}\s+Visa", re.DOTALL
)
_NO_REF = ("", "nonref", "notprovided")  # Banks write these where no reference exists.


def sniffs(sample: bytes) -> bool:
    # The prolog and the namespace are ASCII, so a wrong or cut encoding does no harm.
    text = sample.decode("utf-8-sig", errors="replace").lstrip()
    return text.startswith("<?xml") and _NAMESPACE_RE.search(text) is not None


@lru_cache(maxsize=None)
def _qpath(path: str, ns: str) -> str:
    return "/".join(f"{{{ns}}}{part}" for part in path.split("/"))


def _text(elem: ET.Element, ns: str, *paths: str) -> str | None:
    """Return the text at the first path that has any."""
    return next((t for p in paths if (t := elem.findtext(_qpath(p, ns)))), None)


def _group(pattern: re.Pattern[str], text: str) -> str | None:
    match = pattern.search(text)
    return match and match.group(1)


def _transaction(ntry: ET.Element, *, ns: str, source: str, account: str, iban: str, numbered) -> Transaction | str:
    status = _text(ntry, ns, "Sts/Cd") or (_text(ntry, ns, "Sts") or "").strip()
    if not status:
        return "malformed"
    if status != "BOOK":
        return f"state={status}"
    details = ntry.findall(_qpath("NtryDtls/TxDtls", ns))
    if len(details) > 1:
        return "unsupported=multi-txdtls"
    tx = details[0] if details else ET.Element("none")

    amt, sign = ntry.find(_qpath("Amt", ns)), _text(ntry, ns, "CdtDbtInd")
    # The calendar day as the bank wrote it, with no timezone conversion.
    day = (_text(ntry, ns, "BookgDt/Dt", "BookgDt/DtTm") or "").strip()
    if amt is None or not amt.text or "Ccy" not in amt.attrib or sign not in ("DBIT", "CRDT"):
        return "malformed"
    amount, booked, currency = money(amt.text), date.fromisoformat(day[:10]), amt.attrib["Ccy"]
    is_debit = sign == "DBIT"
    other = "Cdtr" if is_debit else "Dbtr"

    memo = "".join(u.text or "" for u in tx.findall(_qpath("RmtInf/Ustrd", ns)))
    info = _text(ntry, ns, "AddtlNtryInf") or ""
    card = _CARD_MERCHANT_RE.match(memo)

    ref, value = (_text(ntry, ns, "AcctSvcrRef") or "").strip(), str(amount.normalize())  # 12.5 is 12.50.
    if ref.lower() not in _NO_REF:
        # Some banks may repeat a reference, so the day and the amount go in too.
        tx_id = derive_tx_id(source, iban, ref, str(booked), value, sign)
    else:  # NtryRef is often only a position in one statement, so it stays out.
        tx_id = numbered(source, iban, "no-ref", str(booked), value, sign,
                         _text(tx, ns, "Refs/EndToEndId") or "", memo)

    return Transaction(
        source=source,
        account=account,
        booked_date=booked,
        amount_eur=None if currency != "EUR" else -amount if is_debit else amount,
        currency=currency,
        raw_amount=f"-{amt.text}" if is_debit else amt.text,
        payee_raw=(_text(tx, ns, f"RltdPties/{other}/Pty/Nm", f"RltdPties/{other}/Nm")
                   or (card and card.group(1).strip()) or info),
        tx_id=tx_id,
        memo=memo,
        # The BkTxCd codes never say "Dauerauftrag", so they mark no standing order.
        booking_type=info or _text(ntry, ns, "BkTxCd/Prtry/Cd", "BkTxCd/Domn/Fmly/Cd") or "",
        mandate_ref=_text(tx, ns, "Refs/MndtId") or _group(_MREF_RE, memo),
        creditor_id=(_text(tx, ns, "RltdPties/Cdtr/Pty/Id/PrvtId/Othr/Id", "RltdPties/Cdtr/Id/PrvtId/Othr/Id")
                     or _group(_CRED_RE, memo)),
        quality=flags(non_eur_unconverted=currency != "EUR"),
        account_iban=iban or None,
        counterparty_iban=_text(tx, ns, f"RltdPties/{other}Acct/Id/IBAN"),
    )


def parse(path: Path) -> ParseResult:
    from fuck.dialects import REGISTRY  # Lazy import, because the package imports this module.

    root = ET.parse(path).getroot()
    if "{" not in root.tag:
        raise ET.ParseError(f"root element carries no namespace: {root.tag}")
    ns = root.tag[1:].partition("}")[0]
    reports = [r for tag in _REPORTS for r in root.findall(_qpath(tag, ns))]
    if not reports:
        held = ", ".join(c.tag.rpartition("}")[2] for c in root) or "nothing"
        raise ET.ParseError(f"no {_REPORTS[0]} or {_REPORTS[1]} in the document, it holds: {held}")

    transactions: list[Transaction] = []
    skipped: list[SkippedRow] = []
    numbered = numbered_ids()
    for report in reports:
        iban = _text(report, ns, "Acct/Id/IBAN") or ""
        # Known limit: a file with the bank name and one with only its BIC do not dedup.
        bank = _text(report, ns, *(f"Acct/Svcr/FinInstnId/{tag}" for tag in ("Nm", "BIC", "BICFI"))) or ""
        name = next(iter(bank.split()), "")
        source = name.lower() or "camt"
        if name and source in REGISTRY:  # Other rules key on source names.
            source = f"camt-{source}"
        account = f"{name} {iban[-4:]}" if name and iban else source
        part = collect(
            report.findall(_qpath("Ntry", ns)),
            partial(_transaction, ns=ns, source=source, account=account, iban=iban, numbered=numbered),
            raw=partial(ET.tostring, encoding="unicode"),
        )
        transactions += part.transactions
        skipped += part.skipped
    return ParseResult(transactions=transactions, skipped=tuple(skipped), checked=ns.endswith("camt.052.001.08"))
