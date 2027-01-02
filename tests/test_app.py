"""Run from the project folder: python -m pytest tests
Uses a throwaway local file, or the database in TEST_DATABASE_URL (it gets wiped)."""
import base64
import json
import os
import sys
import types

import http_ece
import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import main
import push
import storage

DB = os.environ.get("TEST_DATABASE_URL", "")


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "DATABASE_URL", DB)
    monkeypatch.setattr(storage, "DATA_FILE", str(tmp_path / "data.json"))
    if DB:
        import psycopg
        with psycopg.connect(DB) as conn:
            conn.execute("DROP TABLE IF EXISTS pockets_store")
        monkeypatch.setattr(storage, "_table_ready", False)
        storage._close()
    return TestClient(main.app)


def buy(app, amount, shop):
    return app.post("/sms", params={"sms": f"PKR {amount} charged at {shop} via card"}).json()


def items(app):
    return app.get("/pending").json()["items"]


def spent(app):
    return {k: v["spent"] for k, v in app.get("/status").json().items() if v["spent"]}


def assign(app, target, item=None, remember=""):
    return app.post("/assign", json={"id": item and item["id"], "target": target, "remember": remember}).json()


def test_two_transactions_both_wait_and_go_to_the_right_pocket(app):
    buy(app, "1,000.00", "SHOP A")
    buy(app, "250.00", "SHOP B")
    a, b = items(app)
    assign(app, "Petrol", b, remember="always")
    assign(app, "Petrol", b, remember="always")  # double tap counts once
    assert spent(app) == {"Petrol": 250}
    assert [t["merchant"] for t in items(app)] == ["SHOP A"]
    assert buy(app, "50.00", "Shop  b")["pocket"] == "Petrol"
    app.post("/change", json={"pocket": 1})
    assert spent(app) == {"Groceries & Misc": 50, "Petrol": 250}


def test_only_remembered_when_asked_and_never_for_unknown(app):
    buy(app, "10.00", "A")
    assign(app, "Petrol")
    buy(app, "10.00", "A")
    assert len(items(app)) == 1
    assign(app, "Petrol")
    for _ in range(2):
        app.post("/sms", params={"sms": "PKR 100.00 something else"})
        assert len(items(app)) == 1
        assign(app, "Petrol", remember="always")


def test_house_and_own_transfer_do_not_touch_pockets(app):
    app.post("/pockets/add", json={"name": "Repairs", "house": True})
    for shop, target in (("BUILDER", "House: Repairs"), ("MY OTHER BANK", "Own transfer")):
        buy(app, "500.00", shop)
        buy(app, "300.00", shop)
        assign(app, target, remember="always")  # files both waiting items
        assert items(app) == []
        buy(app, "200.00", shop)
        assert items(app) == []
    assert spent(app) == {}
    log = app.get("/transactions").json()
    assert [(t["pocket"], t["amount"]) for t in log] == [("House: Repairs", n) for n in (500, 300, 200)]


def email(app, message_id, **extra):
    return app.post("/email", json={
        "id": message_id, "sender": "MCB <debitcard.alert@mcb.com.pk>", "subject": "MCB DEBIT CARD ALERT",
        "date": "2026-12-25T20:30:00.000Z",
        "body": "<p>Transaction Channel: POS</p><p>Transaction Location: PUMP\\CITY\\ PAK</p><p>Transaction Amount: 1,500.00</p>",
        **extra}).json()["status"]


def test_email_counted_once_with_the_bank_date(app):
    assert email(app, "m1") == "pending"
    assert email(app, "m1") == "duplicate"
    [t] = items(app)
    assert (t["amount"], t["merchant"], t["bank"], t["suggested"]) == (1500, "PUMP", "MCB", "Petrol")
    assert t["date"].startswith("2026-12-26T01:30")
    assign(app, "Petrol")
    assert email(app, "m1") == "duplicate"
    assert app.get("/transactions").json()[0]["date"].startswith("2026-12-26T01:30")


def test_emails_that_do_not_add_spending(app):
    assert email(app, "a", subject="Login", sender="x@example.com") == "not_a_transaction"
    assert email(app, "b", sender="no-reply@meezanbank.com", subject="Credit Transaction Alert") == "income"
    assert email(app, "c", body="new layout") == "unreadable"
    assert items(app) == []


def test_reset_clears_spending_and_keeps_waiting_items(app):
    buy(app, "10.00", "A")
    app.post("/assign", json={"target": "Petrol"})
    buy(app, "20.00", "B")
    app.post("/reset")
    assert spent(app) == {}
    assert len(items(app)) == 1


def test_bad_pocket_loses_nothing(app):
    buy(app, "10.00", "A")
    assert assign(app, "No such pocket", remember="always") == {"status": "invalid"}
    assert len(items(app)) == 1


def test_database_down_gives_an_error_not_zeros(monkeypatch):
    storage._close()
    monkeypatch.setattr(storage, "DATABASE_URL", "postgresql://x@127.0.0.1:1/x")
    app = TestClient(main.app, raise_server_exceptions=False)
    assert app.get("/status").status_code == 500


def test_phone_receives_readable_notification(app, monkeypatch):
    phone = ec.generate_private_key(ec.SECP256R1())
    auth = os.urandom(16)
    b64 = lambda raw: base64.urlsafe_b64encode(raw).rstrip(b"=").decode()
    public = phone.public_key().public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)
    sub = {"endpoint": "https://web.push.apple.com/abc", "keys": {"p256dh": b64(public), "auth": b64(auth)}}
    got, reply = [], {"code": 201}

    def fake_post(url, data=None, headers=None, **kw):
        assert headers["ttl"] == "86400" and "vapid" in headers["Authorization"]
        got.append(json.loads(http_ece.decrypt(data, private_key=phone, auth_secret=auth)))
        return types.SimpleNamespace(status_code=reply["code"], reason="", text="", headers={})

    monkeypatch.setattr("pywebpush.requests.post", fake_post)
    key = app.get("/push/key").json()["key"]
    assert app.get("/push/key").json()["key"] == key
    app.post("/push/subscribe", json=sub)
    app.post("/push/subscribe", json=sub)  # every app open; must not notify again
    assert [m["title"] for m in got] == ["Notifications are on"]

    buy(app, "1,000.00", "SHOP A")
    assert got[-1] == {"title": "PKR 1,000 spent", "body": "SHOP A. Tap to choose a pocket.", "id": ""}

    reply["code"] = 410  # notifications turned off on the phone
    buy(app, "5.00", "SHOP B")
    buy(app, "6.00", "SHOP C")
    assert len(got) == 3
    assert len(items(app)) == 3


def test_only_real_push_services_accepted(app):
    keys = {"p256dh": "x", "auth": "y"}
    for url in ("http://web.push.apple.com/a", "https://evil.test/a", "https://evilpush.apple.com.evil.test/"):
        assert app.post("/push/subscribe", json={"endpoint": url, "keys": keys}).status_code == 400


def test_jazzcash_top_up_and_savings_are_filed_once_remembered(app):
    meezan = {"sender": "no-reply@meezanbank.com", "subject": "Debit Transaction Alert",
              "body": "PKR 5,000.00 sent from your account Beneficiary Account : MY NAME JAZZ-xxxCASH Branch : X"}
    sc = {"sender": "alerts.pk@sc.com", "subject": "Standard Chartered: Transaction Alert",
          "body": "A transaction of PKR 7,000.00 has been completed on Acc. Number 00-00 to ****1111 on 26/12/26"}
    for n, (mail, target) in enumerate(((meezan, "Padel"), (sc, "Emergency savings"))):
        assert email(app, f"first{n}", **mail) == "pending"
        assign(app, target, remember="always")
        assert email(app, f"second{n}", **mail) == "auto_assigned"
    assert spent(app) == {"Padel": 10000, "Emergency savings": 14000}


def test_remember_only_for_one_amount(app):
    buy(app, "8,000.00", "WALLET")
    buy(app, "10,000.00", "WALLET")
    assign(app, "Subscriptions", items(app)[0], remember="amount")
    assert [t["amount"] for t in items(app)] == [10000]
    assert buy(app, "8,000.00", "WALLET")["pocket"] == "Subscriptions"
    buy(app, "7,000.00", "WALLET")
    assert [t["amount"] for t in items(app)] == [10000, 7000]


def test_payment_typed_in_goes_straight_to_the_pocket(app):
    def pay(**body): return app.post("/pay", json=body).json()["status"]
    assert pay(amount=700, merchant="Fuel", target="Petrol") == "ok"
    assert pay(amount=50, target="Padel") == "ok"
    for bad in ({"amount": 0, "target": "Petrol"}, {"amount": "x", "target": "Petrol"},
                {"amount": 5}, {"amount": 5, "target": "Nope"}, {"amount": 5, "target": "Own transfer"}):
        assert pay(**bad) == "invalid"
    assert spent(app) == {"Petrol": 700, "Padel": 50}
    assert [t["merchant"] for t in app.get("/transactions").json()] == ["Fuel", "Payment"]
    assert items(app) == []


def test_new_pocket_works_like_the_others_and_survives_a_new_month(app):
    def add(**body): return app.post("/pockets/add", json=body).json()["status"]
    def remove(name): return app.post("/pockets/remove", json={"name": name}).json()["status"]
    assert add(name="  Kid's  school ", budget=5000) == "ok"
    assert add(name="Open") == "ok"
    assert add(name="petrol") == add(name="house") == "exists"
    assert add(name=" ") == add(name="X", budget=-1) == "invalid"
    buy(app, "300.00", "SCHOOL")
    assign(app, "Kid's school", remember="always")
    assert remove("Open") == "ok"
    app.post("/reset")
    assert app.get("/status").json()["Kid's school"] == {"budget": 5000, "spent": 0}
    assert buy(app, "300.00", "SCHOOL")["pocket"] == "Kid's school"
    app.post("/reset")
    assert remove("Kid's school") == "ok"
    assert buy(app, "300.00", "SCHOOL")["status"] == "ok"
    assert len(items(app)) == 1  # its pocket is gone, so the app asks again


def house_spent(app): return {n: p["spent"] for n, p in app.get("/house").json()["pockets"].items() if p["spent"]}

def test_house_pockets_are_separate_and_start_again_each_month(app):
    def add(**body): return app.post("/pockets/add", json=body).json()["status"]
    assert app.get("/house").json() == {"pockets": {}, "items": [], "earlier": []}
    assert add(name="Gas bill", house=True, kind="fixed") == add(name="Petrol", house=True) == "ok"
    assert add(name="Gardener", house=True, kind="fixed", budget=100) == "ok"
    assert add(name="gas bill", house=True) == "exists"
    assert add(name="X", house=True, kind="odd") == "invalid"
    assert add(name="House: x") == "exists"
    assert app.get("/house").json()["pockets"]["Gardener"] == {"budget": 100, "spent": 0, "kind": "fixed"}
    # the same name in both places stays apart
    app.post("/pay", json={"amount": 30, "target": "Petrol"})
    app.post("/pay", json={"amount": 70, "merchant": "PSO", "target": "House: Petrol"})
    assert spent(app) == {"Petrol": 30} and house_spent(app) == {"Petrol": 70}
    assert app.post("/pay", json={"amount": 5, "target": "House"}).json()["status"] == "invalid"
    remove = lambda name: app.post("/pockets/remove", json={"name": name, "house": True}).json()["status"]
    assert (remove("Petrol"), remove("Gas bill"), remove("Gas bill")) == ("ok", "ok", "invalid")
    [t] = items(app)
    assign(app, "House: Gardener", t)
    app.post("/reset")
    house = app.get("/house").json()
    assert house_spent(app) == {} and house["items"] == [] and [t["merchant"] for t in house["earlier"]] == ["PSO"]
    app.post("/pay", json={"amount": 9, "target": "House: Gardener"})
    assert len(app.get("/house").json()["items"]) == 1


def test_a_pasted_password_with_symbols_still_connects():
    from psycopg.conninfo import conninfo_to_dict
    for password in ("plain123", "a@b", "p@ss:w/o#r?d[1]", "50%off", "@@"):
        got = conninfo_to_dict(storage.safe_url(f"postgresql://postgres.abc:{password}@db.example.com:6543/postgres"))
        assert (got["password"], got["host"], got["port"], got["user"]) == (password, "db.example.com", "6543", "postgres.abc")
    assert storage.safe_url("") == ""
    already = "postgresql://u:a%40b@h:1/d"
    assert storage.safe_url(already) == already


def saved(app):
    return app.get("/all").json()["transactions"]


def test_fix_a_payment_saved_in_the_wrong_pocket(app):
    app.post("/pockets/add", json={"name": "Fuel", "house": True})
    buy(app, "300.10", "SHOP A")
    assign(app, "Padel", items(app)[0], remember="always")
    app.post("/pay", json={"amount": 50, "merchant": "Lunch", "target": "Padel"})
    a, b = saved(app)
    res = app.post("/transactions/edit", json={"id": a["id"], "target": "House: Fuel", "amount": 200}).json()
    assert res == {"status": "ok", "asks_next_time": True}
    assert spent(app) == {"Padel": 50}
    assert app.get("/house").json()["pockets"]["Fuel"]["spent"] == 200
    buy(app, "10.00", "SHOP A")  # the wrong choice is no longer remembered
    assert len(items(app)) == 1
    before = saved(app)
    for bad in ({"target": "Nope"}, {"target": "Own transfer"}, {"amount": 0}, {"amount": "x"}):
        assert app.post("/transactions/edit", json={"id": b["id"], **bad}).json() == {"status": "invalid"}
    assert app.post("/transactions/edit", json={"id": "nope"}).json() == {"status": "not_found"}
    assert saved(app) == before and spent(app) == {"Padel": 50}
    assert app.post("/transactions/remove", json={"id": b["id"]}).json() == {"status": "ok"}
    assert app.post("/transactions/remove", json={"id": b["id"]}).json() == {"status": "not_found"}  # double tap
    assert spent(app) == {}


def test_take_payments_back_out_and_undo_skips(app):
    with storage.open_store() as store:  # saved before payments had an id
        store.set("log", [{"date": "2026-12-26T11:00:00+05:00", "amount": 15000.0, "merchant": "SOMEONE", "pocket": "Wife", "bank": "Meezan"}])
        main.add_spent(store, "Wife", 15000.0)
        main.add_pending(store, 70.0, "LATER", "2026-12-27T11:00:00+05:00", "Meezan")
        main.add_pending(store, 80.0, "MINE", "2026-12-28T11:00:00+05:00", "Meezan", "person")
    t = saved(app)[0]
    assert saved(app)[0]["id"] == t["id"]  # the new id stays the same
    app.post("/transactions/remove", json={"id": t["id"], "back": True})
    assert spent(app) == {} and saved(app) == []
    assert [p["merchant"] for p in items(app)] == ["SOMEONE", "LATER", "MINE"]
    someone, later, mine = items(app)
    assign(app, "Wife", someone)
    app.post("/transactions/remove", json={"id": saved(app)[0]["id"]})
    app.post("/skip", json={"id": later["id"]})
    assign(app, "Own transfer", mine, remember="always")
    kept = app.get("/all").json()["not_counted"]
    assert [(k["merchant"], k["reason"]) for k in kept] == [("MINE", "own"), ("LATER", "skipped"), ("SOMEONE", "deleted")]
    for k in kept:
        assert app.post("/not-counted/back", json={"id": k["id"]}).json() == {"status": "ok"}
    assert app.post("/not-counted/back", json={"id": kept[0]["id"]}).json() == {"status": "not_found"}
    assert len(items(app)) == 3 and app.get("/all").json()["not_counted"] == []
    buy(app, "80.00", "MINE")
    assert len(items(app)) == 4  # asks again


def test_fixing_an_earlier_month_leaves_this_month_alone(app):
    for amount in (100, 200):
        app.post("/pay", json={"amount": amount, "target": "Petrol"})
    app.post("/reset")
    app.post("/pay", json={"amount": 7, "target": "Petrol"})
    a, b, c = saved(app)
    assert [t["current"] for t in (a, b, c)] == [False, False, True]
    assert app.post("/transactions/edit", json={"id": a["id"], "target": "Padel", "amount": 90}).json()["status"] == "ok"
    assert app.post("/transactions/remove", json={"id": a["id"], "back": True}).json() == {"status": "earlier_month"}
    app.post("/transactions/remove", json={"id": a["id"]})
    assert spent(app) == {"Petrol": 7}
    assert [t["current"] for t in saved(app)] == [False, True]


def test_every_payment_out_gives_one_notification(app, monkeypatch):
    got, ids = [], []
    monkeypatch.setattr(push, "notify", lambda title, body, item_id="": got.append((title, body)) or ids.append(item_id))
    pay = {"sender": "mcblive@mcb.com.pk", "subject": "MCB Live - Bill Payment Successful",
           "body": "You have successfully paid PKR3,000.00 from X. Biller Name A TELCO Consumer ID *1"}
    for n, (target, line) in enumerate((("Padel", "Saved in Padel."), (main.OWN_TRANSFER, "Your own transfer, not counted."))):
        mail = {**pay, "body": pay["body"].replace("A TELCO", f"TELCO {n}")}
        assert email(app, f"a{n}", **mail) == "pending"
        assert got.pop() == ("PKR 3,000 spent", f"TELCO {n}. Tap to choose a pocket.")
        assert ids[-1] == items(app)[-1]["id"]  # tapping it opens this payment
        assign(app, target, remember="always")
        assert email(app, f"b{n}", **mail) == "auto_assigned"
        assert got.pop()[1] == f"TELCO {n}. {line}"
        assert email(app, f"b{n}", **mail) == "duplicate"
        assert email(app, f"c{n}", **mail, quiet=True) == "auto_assigned"
    assert email(app, "d", sender="no-reply@meezanbank.com", subject="Credit Transaction Alert") == "income"
    assert got == []


def test_edit_a_pocket_keeps_its_payments_and_remembered_shops(app):
    def change(target, **body): return app.post("/pockets/edit", json={"target": target, **body}).json()["status"]
    buy(app, "300.00", "PUMP")
    assign(app, "Petrol", remember="always")
    order = list(app.get("/status").json())
    assert change("Petrol", name="Car fuel", budget=900) == "ok"
    pockets = app.get("/status").json()
    assert pockets["Car fuel"] == {"budget": 900, "spent": 300}
    assert list(pockets) == ["Car fuel" if n == "Petrol" else n for n in order]
    assert app.get("/transactions").json()[0]["pocket"] == "Car fuel"
    assert buy(app, "50.00", "PUMP")["pocket"] == "Car fuel"
    assert email(app, "m9") == "auto_assigned"  # PUMP, from MCB
    assert email(app, "m10", body="Transaction Channel: ATM Transaction Amount: 1,500.00") == "pending"
    assert items(app)[-1]["suggested"] == "Car fuel"
    assert change("Car fuel", name="car FUEL") == "ok"  # only the capitals, and no limit any more
    assert app.get("/status").json()["car FUEL"]["budget"] is None
    assert change("car FUEL", name="Padel") == "exists"
    assert change("car FUEL", name=" ") == change("Nope", name="X") == change("Wife", name="X", budget=-1) == "invalid"
    total = app.get("/status").json()["car FUEL"]["spent"]
    assert change("car FUEL", name="Fuel", house=True, kind="fixed") == "ok"
    assert "car FUEL" not in app.get("/status").json()
    assert app.get("/house").json()["pockets"]["Fuel"] == {"budget": None, "spent": total, "kind": "fixed"}
    assert {t["pocket"] for t in app.get("/transactions").json()} == {"House: Fuel"}


def test_deleting_a_pocket_sends_its_payments_back_to_waiting(app):
    app.post("/pay", json={"amount": 5, "merchant": "OLD", "target": "Padel"})
    app.post("/reset")
    buy(app, "300.00", "COURT")
    assign(app, "Padel", remember="always")
    app.post("/pay", json={"amount": 20, "merchant": "BALLS", "target": "Padel"})
    app.post("/pay", json={"amount": 7, "merchant": "GIFT", "target": "Wife"})
    assert app.post("/pockets/remove", json={"name": "Padel"}).json() == {"status": "ok", "back": 2}
    assert "Padel" not in app.get("/status").json()
    assert [(t["merchant"], t["amount"]) for t in items(app)] == [("COURT", 300), ("BALLS", 20)]
    assert [(t["merchant"], t["current"]) for t in app.get("/all").json()["transactions"]] == [("OLD", False), ("GIFT", True)]
    assert spent(app) == {"Wife": 7}
    assert buy(app, "10.00", "COURT")["status"] == "ok"  # asks again


def test_looking_never_saves_and_a_failed_change_is_undone(app):
    app.post("/pay", json={"amount": 100, "merchant": "A", "target": "Petrol"})
    with storage.read_store() as store:
        store.set("pockets", {})
    with pytest.raises(RuntimeError):
        with storage.open_store() as store:
            store.set("pockets", {})
            raise RuntimeError
    assert spent(app) == {"Petrol": 100}


@pytest.mark.skipif(not DB, reason="needs TEST_DATABASE_URL")
def test_a_dropped_database_connection_is_replaced(app):
    import psycopg
    app.post("/pay", json={"amount": 100, "merchant": "A", "target": "Petrol"})
    kept = storage._conn
    for path in ("/all", "/pay"):
        with psycopg.connect(DB, autocommit=True) as other:
            other.execute("SELECT pg_terminate_backend(%s)", (storage._conn.info.backend_pid,))
        if path == "/all":
            assert app.get("/all").json()["pockets"]["Petrol"]["spent"] == 100
        else:
            app.post("/pay", json={"amount": 50, "merchant": "B 100% 'x'", "target": "Petrol"})
    assert storage._conn is not kept
    assert spent(app) == {"Petrol": 150}
    app.get("/all")
    used = storage._conn
    app.get("/all")
    assert storage._conn is used  # the same connection, not a new one each time
