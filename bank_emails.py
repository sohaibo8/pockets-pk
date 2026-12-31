"""Reads bank alert emails.

read_email() returns None for emails that are not transactions (logins, codes, adverts),
otherwise a dict with:
  kind      "spend", "income" or "unreadable" (a transaction whose details were not understood)
  bank      name of the bank
and for "spend" also:
  amount    PKR, without bank fees
  merchant  shop, person or bill
  payee     "shop", "person" or "cash"
"""
import html
import re

NUM = r"([\d,]+(?:\.\d+)?)"


def to_text(body):
    """Plain single-spaced text from an HTML or text email."""
    body = re.sub(r"(?is)<(style|script|head)\b.*?</\1>", " ", body)
    body = html.unescape(re.sub(r"(?s)<[^>]+>", " ", body))
    return re.sub(r"[\s|*\u200b\u00a0]+", " ", body).strip()


def _find(pattern, text):
    m = re.search(pattern, text, re.I)
    return m.group(1).strip(" .:-") if m else ""


def _spend(amount, merchant, payee):
    if not amount or not merchant:
        return {"kind": "unreadable"}
    return {"kind": "spend", "amount": float(amount.replace(",", "")), "merchant": merchant, "payee": payee}


def _meezan(sender, subject, text):
    if "credit transaction alert" in subject:
        return {"kind": "income"}
    if "debit transaction alert" not in subject:
        return None
    amount = _find(rf"PKR {NUM} (?:is debited|sent)", text)
    shop = _find(r"Merchant Name : (.+?) Branch :", text)
    if shop:
        return _spend(amount, shop, "shop")
    person = _find(r"Beneficiary Account(?: Title)?[ :]+(.+?) Branch :", text) or _find(
        r"sent to (.+?) \(MBL AC", text
    )
    if person:
        return _spend(amount, person, "person")
    mode = _find(r"Mode : (.+?) Branch :", text)
    if re.search(r"\b(atm|cash|withdraw\w*)\b", mode, re.I):
        return _spend(amount, "Cash withdrawal", "cash")
    return _spend(amount, re.sub(r"\s*\d{7,}", "", mode), "shop")  # drop the phone number of a bill


def _standard_chartered(sender, subject, text):
    if "transaction alert" not in subject:
        return None
    card = re.search(rf"following transaction : Amount : PKR {NUM} Date : \S+ at : (.+?)(?: Don.t miss| Thank you|$)", text, re.I)
    if card:
        return _spend(card.group(1), card.group(2).strip(" ."), "shop")
    cash = _find(rf"PKR {NUM} were withdrawn", text)
    if cash:
        return _spend(cash, "Cash withdrawal", "cash")
    transfer = re.search(rf"transaction of PKR {NUM} has been completed on Acc\. Number .+? to \D{{0,4}}(\d{{4}}) on", text, re.I)
    if transfer:
        return _spend(transfer.group(1), "Account " + transfer.group(2), "person")
    if re.search(r"\b(credited|deposited|received)\b", text, re.I):
        return {"kind": "income"}
    return {"kind": "unreadable"}


def _al_habib(sender, subject, text):
    if "credit" in subject and "transfer" in subject:
        return {"kind": "income"}
    if "fund transfer" in subject:
        # The account number tells his own accounts apart: they all carry the same name.
        name = _find(r" To: (.+?) To Account No", text)
        to = _find(r"To Account No/IBAN: \D{0,4}(\d{4})\b", text)
        return _spend(_find(rf"Amount: PKR {NUM}", text), name and f"{name} {to}".strip(), "person")
    if "debit transaction alert" in subject:
        return _spend(_find(rf"debited with PKR {NUM}", text), "Bank AL Habib debit", "cash")
    return None


def _mcb(sender, subject, text):
    if sender.startswith("debitcard.alert@"):
        amount = _find(rf"Transaction Amount: {NUM}", text)
        if re.search(r"Transaction Channel: ATM", text, re.I):
            return _spend(amount, "Cash withdrawal", "cash")
        return _spend(amount, _find(r"Transaction Location: (.+?)(?:\\| From Debit Card)", text), "shop")
    if "funds transfer successful" in subject:
        to = _find(r"to Account Number (\d{4})", text)
        name = _find(r"Receiver Name (.+?) For any query", text)
        return _spend(_find(rf"transferred PKR ?{NUM}", text), f"{name} {to}".strip(), "person")
    if "bill payment successful" in subject:
        return _spend(_find(rf"successfully paid PKR ?{NUM}", text), _find(r"Biller Name (.+?) Consumer ID", text), "shop")
    return None


def _easypaisa(sender, subject, text):
    if sender.startswith("ep.notifications@"):  # QR and online shop payments
        if "successfully completed your payment" not in text.lower():
            return None
        return _spend(_find(rf"Amount: PKR\.? ?{NUM}", text), _find(r"(?:Merchant|Store) Name: (.+?) Order ID", text), "shop")
    if "transaction successful" not in text.lower():
        return None
    amount = _find(rf"(?:Transfer amount|DETAILS Amount) Rs\. ?{NUM}", text)
    bill = _find(r"Billing Company (.+?) Consumer ID", text)
    if bill:
        return _spend(amount, bill, "shop")
    person = _find(r"Account Title (.+?) (?:Bank Name|Sender Name)", text) or _find(
        r"Receiver Name (.+?) Receiver Number", text
    )
    bank = _find(r"Bank Name (.+?) Sender Name", text)
    return _spend(amount, f"{person} {bank}".strip(), "person")


def _hbl(sender, subject, text):
    amount = _find(rf"\bAmount {NUM}", text)
    if "you have successfully sent money" in text.lower():
        name = _find(r"Beneficiary Account Title (.+?) Beneficiary Bank Name", text)
        bank = _find(r"Beneficiary Bank Name (.+?) Mobile Number", text)
        return _spend(amount, name and f"{name} {bank}".strip(), "person")
    if "successfully conducted a mobile top up" in text.lower():
        return _spend(amount, _find(r"Company (.+?) Mobile Number", text), "shop")
    return None


# Money left the account, in an email type not known above. Better to ask than to stay silent.
MONEY_OUT = re.compile(
    r"(has|have) been debited|is debited|(were|was|been) withdrawn"
    r"|successfully (paid|transferred|sent|completed your payment|conducted a)", re.I)

BANKS = {
    "no-reply@meezanbank.com": ("Meezan", _meezan),
    "alerts.pk@sc.com": ("Standard Chartered", _standard_chartered),
    "alhabib.digital@bankalhabib.com": ("AL Habib", _al_habib),
    "info@bankalhabib.com": ("AL Habib", _al_habib),
    "mcblive@mcb.com.pk": ("MCB", _mcb),
    "debitcard.alert@mcb.com.pk": ("MCB", _mcb),
    "e.statement@telenorbank.pk": ("Easypaisa", _easypaisa),
    "ep.notifications@telenorbank.pk": ("Easypaisa", _easypaisa),
    "ep.notifications@easypaisa.com.pk": ("Easypaisa", _easypaisa),
    "digital.banking@hbl.com": ("HBL", _hbl),
}


def read_email(sender, subject, body):
    m = re.search(r"[\w.+-]+@[\w.-]+", sender)
    address = m.group(0).lower() if m else ""
    if address not in BANKS:
        return None
    bank, reader = BANKS[address]
    text = to_text(body)
    result = reader(address, subject.lower(), text)
    if result is None and MONEY_OUT.search(text) and re.search(r"\b(PKR|Rs|Amount)\W{0,3}\d", text, re.I):
        result = {"kind": "unreadable"}
    return result and {"bank": bank, **result}
