"""One test per bank email layout. Names, numbers and amounts are invented."""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from bank_emails import read_email

MEEZAN = "Meezan Bank Alert <no-reply@meezanbank.com>"
SC = "alerts.pk@sc.com"
HABIB = "AL Habib Digital <AlHabib.Digital@bankalhabib.com>"
MCB = "MCB Digital <mcblive@mcb.com.pk>"
MCB_CARD = "debitcard.alert@mcb.com.pk"
EASY = "e.statement@telenorbank.pk"
HBL = "HBL Digital Banking <digital.banking@hbl.com>"

DEBIT = "Debit Transaction Alert"
TAIL = "<p>Branch : DHA BR</p><p>Transaction Date : 30-Dec-2026</p><p>Fee: Fee: Rs.40.00</p>"
SC_TAIL = "</td></tr><tr><td>Don&#39;t miss out on the latest promotions</td></tr>"
EASY_END = "<h3>AMOUNT DETAILS</h3><td>{} </td><td>Rs. 2000.0</td><td>Fee</td><td>Rs. 5.00</td><td>Total</td><td>Rs. 2005.0</td>"

SPENDING = [
    (MEEZAN, DEBIT, "<style>PKR 9.00 sent</style><p>PKR 1,000.50 is Debited from your account xxx0000 with the following details:</p>"
     "<p>Mode : for card used</p><p>Merchant Name : SOME SHOP AND</p>" + TAIL, 1000.5, "SOME SHOP AND", "shop"),
    (MEEZAN, DEBIT, "<p>PKR 700.00 is Debited from your account</p><p>Mode : JAZZ POSTPAID 03000000000</p>" + TAIL, 700, "JAZZ POSTPAID", "shop"),
    (MEEZAN, DEBIT, "<p>PKR 1,000.00 sent from your account xxx0000</p><p>Beneficiary Account : FULL NAME MCB-xxx1111</p>" + TAIL, 1000, "FULL NAME MCB-xxx1111", "person"),
    (MEEZAN, "RAAST " + DEBIT, "<p>PKR 1,000.00 sent from your account</p><p>Beneficiary Account Title: : A.NAME</p>" + TAIL, 1000, "A.NAME", "person"),
    (MEEZAN, DEBIT, "<p>PKR 1,000.00 sent to FULL NAME (MBL AC on account xxx0000 with</p><p>Mode : Fund Transfer</p>" + TAIL, 1000, "FULL NAME", "person"),
    (SC, "Standard Chartered: Transaction Alert", "<td>Your Standard Chartered Debit Card no. 0000xxxx0000 has been used to make the following transaction : "
     "Amount : PKR 630.00 Date : 28-12-26 at : SOME RESTAUR." + SC_TAIL, 630, "SOME RESTAUR", "shop"),
    (SC, "Standard Chartered: Transaction Alert", "<td>PKR 20,000.00 were withdrawn from account no. 0000xxx0000 on 30-12-26" + SC_TAIL, 20000, "Cash withdrawal", "cash"),
    (SC, "Standard Chartered: Transaction Alert", "<td>A transaction of PKR 10,000.00 has been completed on Acc. Number 00-00***00-01 to ****1111 on 26/12/26 "
     "through SC Raast Online Banking." + SC_TAIL, 10000, "Account 1111", "person"),
    (HABIB, "AL Habib Digital | IBFT Fund Transfer", "<td><b>Amount: </b></td><td>PKR 5,000.00</td><td><b>To: </b></td><td>FULL NAME</td>"
     "<td><b>To Account No/IBAN: </b></td><td>*1111</td>", 5000, "FULL NAME 1111", "person"),
    ("info@bankalhabib.com", "Debit Transaction Alert - OTC", "Your BAHL Account **0000 has been debited with PKR 350.00. Dated: 28/09/2026.", 350, "Bank AL Habib debit", "cash"),
    (MCB, "MCB Live – Raast Funds Transfer Successful", "You have successfully transferred <b> PKR9,000.00</b> from your Account Number <b>*0000</b> to Account Number "
     "<b>*1111 </b>via MCB Live. Sender Name MY NAME Receiver Name FULL NAME For any query", 9000, "FULL NAME 1111", "person"),
    (MCB_CARD, "MCB DEBIT CARD ALERT", r"Transaction Channel: ATM Transaction<br>Transaction Location: PLACE\CITY\ PAK<br>Transaction Amount: 1,500.00", 1500, "Cash withdrawal", "cash"),
    (EASY, "Easypaisa Bill Payment Receipt", "Transaction Successful <td>Billing Company</td><td>GASCO</td><td>Consumer ID/Account ID</td><td>1</td>" + EASY_END.format("Amount"), 2000, "GASCO", "shop"),
    (EASY, "Easypaisa Money Transfer Receipt", "Transaction Successful <td>Sender Name</td><td>MY NAME</td><td>Receiver Name</td><td>FULL NAME</td>"
     "<td>Receiver Number</td><td>03</td>" + EASY_END.format("Transfer amount"), 2000, "FULL NAME", "person"),
    (EASY, "Easypaisa Money Transfer Receipt", "Transaction Successful <td>Account Title</td><td>FULL NAME</td><td>Bank Name</td><td>Some Bank</td><td>Sender Name</td>"
     "<td>MY NAME</td><td>Receiver Name</td><td>FULL NAME</td><td>Receiver Number</td><td>-</td>" + EASY_END.format("Transfer amount"), 2000, "FULL NAME Some Bank", "person"),
    (EASY, "Money Transfer via Raast Payment", "Transaction Successful <td>Account Title</td><td>FULL NAME</td><td>Sender Name</td><td>MY NAME</td>"
     + EASY_END.format("Transfer amount"), 2000, "FULL NAME", "person"),
    (MCB, "MCB Live – Bill Payment Successful", "You have successfully paid <b>PKR3,000.00</b> from your Account Number *0000 to SOME TELCO having Consumer No. *1111 "
     "via MCB Live. Biller Name SOME TELCO Consumer ID *1111 For any query", 3000, "SOME TELCO", "shop"),
    ("ep.notifications@easypaisa.com.pk", "Easypaisa - Some Shop", "You have successfully completed your payment using QR Code Payment Method. "
     "Merchant Name: Some Shop<br>Order ID:<br>Amount: PKR. 190<br>Transaction ID: 1", 190, "Some Shop", "shop"),
    ("ep.notifications@telenorbank.pk", "Easypaisa - Some Store", "You have successfully completed your payment using your Easypaisa Mobile Account. "
     "Store Name: Some Store<br>Order ID: A1<br>Amount: PKR. 2,500.00<br>Transaction ID: 1", 2500, "Some Store", "shop"),
    (HBL, "HBL Digital Banking | Send Money to Other Bank's Account", "You have successfully sent money to Other Bank's Account. <td>Amount</td><td>3322.00</td>"
     "<td>From Account Title</td><td>ME</td><td>Beneficiary Account Title</td><td>FULL NAME</td><td>Beneficiary Bank Name</td><td>Some Bank</td><td>Mobile Number</td>",
     3322, "FULL NAME Some Bank", "person"),
    (HBL, "HBL Digital Banking | Mobile Top Up", "You have successfully conducted a Mobile Top Up. <td>Company</td><td>Some Telco</td><td>Mobile Number</td><td>03</td>"
     "<td>Amount</td><td>1000</td><td>Source Account</td>", 1000, "Some Telco", "shop"),
]


@pytest.mark.parametrize("sender,subject,body,amount,merchant,payee", SPENDING)
def test_spending(sender, subject, body, amount, merchant, payee):
    got = read_email(sender, subject, body)
    assert (got["kind"], got["amount"], got["merchant"], got["payee"]) == ("spend", amount, merchant, payee)


@pytest.mark.parametrize("sender,subject,kind", [
    (MEEZAN, "RAAST Credit Transaction Alert", "income"),
    ("info@bankalhabib.com", "Raast Electronic Fund Transfer - Credit", "income"),
    (MEEZAN, "Meezan Mobile Application Login Alert", None),
    ("info@bankalhabib.com", "Enjoy Zero Foreign Transaction Fees", None),
    (SC, "You're exclusively invited", None),
    (EASY, "Login Attempt Failed", None),
    ("fake@meezanbank.com.example.com", DEBIT, None),
    (SC, "Standard Chartered: Transaction Alert", "unreadable"),
])
def test_other_emails(sender, subject, kind):
    got = read_email(sender, subject, "Amount : USD 20.00")
    assert (got and got["kind"]) == kind


@pytest.mark.parametrize("sender,subject,body,kind", [
    # A new kind of money-out email is never ignored in silence.
    (MCB, "MCB Live – Something New", "You have successfully paid PKR500.00 to A SHOP", "unreadable"),
    (HABIB, "Something new", "Your account has been debited with PKR 500.00", "unreadable"),
    (MCB, "MCB Live - Beneficiary Added Successfully", "You have successfully added A NAME", None),
    (HBL, "HBL Mobile | Login", "You have successfully logged on to HBL Mobile on 30-Dec-2026 17:28", None),
    (HBL, "HBL Digital Banking | Transaction Failure", "Your transaction was not processed", None),
    ("info@bankalhabib.com", "Cyber Security", "Call us if your account has been debited without your knowledge", None),
])
def test_unknown_layouts(sender, subject, body, kind):
    got = read_email(sender, subject, body)
    assert (got and got["kind"]) == kind


def test_script_and_app_watch_the_same_senders():
    from bank_emails import BANKS
    folder = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(folder, "google-script", "Code.gs")) as f:
        script = f.read()
    assert [s for s in BANKS if f"'{s}'" not in script] == []
