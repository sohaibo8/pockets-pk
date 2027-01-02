from fastapi import BackgroundTasks, Body, FastAPI, Request
from fastapi.responses import JSONResponse, HTMLResponse, FileResponse
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool
import copy
import re
import json
import threading
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone

import push
from bank_emails import read_email
from storage import is_permanent, open_store, read_store, warm_up

@asynccontextmanager
async def lifespan(_):
    threading.Thread(target=warm_up, daemon=True).start()
    yield

app = FastAPI(lifespan=lifespan)

app.mount("/static", StaticFiles(directory="static"), name="static")

PKT = timezone(timedelta(hours=5))  # Pakistan time

# Names that do not identify a shop or person, so never remember a choice for them.
NOT_A_MERCHANT = {"UNKNOWN", "MANUAL ENTRY", "CASH WITHDRAWAL", "BANK AL HABIB DEBIT"}

# House has its own pockets, apart from the personal ones. As a target they are "House: <name>".
# They start empty: he adds them in the app, because their names are private and this code is public.
HOUSE_PREFIX = "House: "
KINDS = ("fixed", "variable")
OWN_TRANSFER = "Own transfer"  # between his own accounts: not spending, not logged

# Budget None means no limit: the pocket only shows what was spent.
DEFAULT_POCKETS = {
    "Groceries & Misc":   {"budget": None,  "spent": 0},
    "Petrol":             {"budget": None,  "spent": 0},
    "Padel":              {"budget": None,  "spent": 0},
    "Subscriptions":      {"budget": 8000,  "spent": 0},
    "Wife":               {"budget": 15000, "spent": 0},
    "Ami":                {"budget": 15000, "spent": 0},
    "Donation":           {"budget": 20000, "spent": 0},
    "Savings with wife":  {"budget": 15000, "spent": 0},
    "Emergency savings":  {"budget": None,  "spent": 0},
}

# The pocket offered first for each bank.
BANK_POCKET = {"Easypaisa": "Groceries & Misc", "MCB": "Petrol"}

MAX_SEEN = 3000
MAX_NOT_COUNTED = 300

def load_pockets(store): return store.get("pockets", copy.deepcopy(DEFAULT_POCKETS))

def load_house(store): return store.get("house_pockets", {})

def now(): return datetime.now(PKT).isoformat()

def merchant_key(merchant, amount=None):
    """Key for a remembered choice: for this name, or for this name with exactly this amount."""
    key = " ".join(merchant.upper().split())
    return key if amount is None else f"{key}|{amount:.2f}"

def add_pending(store, amount, merchant, date=None, bank="", payee="shop"):
    pending = store.get("pending", [])
    pending.append({
        "id": uuid.uuid4().hex,
        "date": date or now(),
        "amount": amount,
        "merchant": merchant,
        "bank": bank,
        "payee": payee,
        "suggested": store.get("bank_pocket", BANK_POCKET).get(bank),
        "can_remember": merchant_key(merchant) not in NOT_A_MERCHANT,
    })
    store.set("pending", pending)

def find_pending(pending, item_id):
    """The item with this id, or the oldest one if no id was given."""
    if item_id is None:
        return pending[0] if pending else None
    return next((t for t in pending if t["id"] == item_id), None)

def pocket_by_number(pockets, number):
    names = list(pockets)
    if isinstance(number, int) and 1 <= number <= len(names):
        return names[number - 1]
    return None

def parse_sms(sms: str):
    amount = 0
    merchant = "Unknown"
    amount_match = re.search(r'PKR\s?([\d,]+\.?\d*)', sms)
    if amount_match:
        amount = float(amount_match.group(1).replace(',', ''))
    merchant_match = re.search(r'charged at (.+?) via', sms)
    if merchant_match:
        merchant = merchant_match.group(1).strip()
    if not merchant_match:
        sent_match = re.search(r'sent to (.+?)(?:\s+from|\s+via)', sms)
        if sent_match:
            merchant = sent_match.group(1).strip()
    return amount, merchant

def load_log(store):
    """Saved payments, oldest first. Ones saved before payments had an id get one here."""
    log = store.get("log", [])
    if any("id" not in t for t in log):
        log = [{"id": uuid.uuid4().hex, **t} for t in log]
        store.set("log", log)
    return log

def log_transaction(store, amount, merchant, pocket_name, date=None, bank="", payee="shop"):
    log = load_log(store)
    log.append({
        "id": uuid.uuid4().hex,
        "date": date or now(),
        "amount": amount,
        "merchant": merchant,
        "pocket": pocket_name,
        "bank": bank,
        "payee": payee,
    })
    store.set("log", log)

def keep_not_counted(store, t, reason):
    """Remember a payment that is not spending, so a wrong tap can be undone."""
    entry = {k: t.get(k, "") for k in ("date", "amount", "merchant", "bank")}
    entry.update(id=uuid.uuid4().hex, payee=t.get("payee", "person"), reason=reason)
    store.set("not_counted", (store.get("not_counted", []) + [entry])[-MAX_NOT_COUNTED:])

def add_spent(store, target, amount):
    """Change what a pocket or House pocket has spent. False if there is no such pocket."""
    is_house = str(target).startswith(HOUSE_PREFIX)
    pockets = load_house(store) if is_house else load_pockets(store)
    name = target[len(HOUSE_PREFIX):] if is_house else target
    if name not in pockets:
        return False
    pockets[name]["spent"] = round(pockets[name]["spent"] + amount, 2)
    store.set("house_pockets" if is_house else "pockets", pockets)
    return True

def file_transaction(store, target, amount, merchant, date=None, bank="", payee="shop"):
    """Record spending under a pocket, a House pocket or Own transfer. False if there is no such choice."""
    if target == OWN_TRANSFER:
        keep_not_counted(store, {"date": date or now(), "amount": amount, "merchant": merchant,
                                 "bank": bank, "payee": payee}, "own")
        return True
    if not add_spent(store, target, amount):
        return False
    log_transaction(store, amount, merchant, target, date, bank, payee)
    return True

def forget_choice(store, merchant, amount, target):
    """Stop filing this name under a pocket that turned out wrong. True if it was remembered."""
    merchants = store.get("merchants", {})
    wrong = [k for k in (merchant_key(merchant), merchant_key(merchant, amount)) if merchants.get(k) == target]
    for k in wrong:
        del merchants[k]
    if wrong:
        store.set("merchants", merchants)
    return bool(wrong)

def back_to_pending(store, t):
    add_pending(store, t["amount"], t["merchant"], t["date"], t.get("bank", ""), t.get("payee", "person"))
    store.set("pending", sorted(store.get("pending", []), key=lambda p: datetime.fromisoformat(p["date"])))

@app.get("/", response_class=HTMLResponse)
async def serve_app():
    with open("static/index.html") as f:
        return HTMLResponse(f.read())

@app.get("/manifest.json")
async def manifest():
    return FileResponse("static/manifest.json")

@app.get("/sw.js")
async def sw():
    return FileResponse("static/sw.js", headers={"Cache-Control": "no-cache"})

@app.get("/icon.png")
def icon():
    return FileResponse("static/icon.png")

@app.post("/sms")
async def receive_sms(request: Request, background: BackgroundTasks):
    sms = ""
    try:
        # First check query parameters
        params = dict(request.query_params)
        if "sms" in params and params["sms"] and params["sms"] != "{sms_message}":
            sms = params["sms"]
            print(f"SMS from query params: {sms}")
        else:
            raw = await request.body()
            raw_str = raw.decode("utf-8").strip()
            print(f"Raw SMS body: {raw_str}")
            # Try JSON first
            try:
                body = json.loads(raw_str)
                sms = body.get("sms", raw_str)
            except:
                sms = raw_str
    except Exception as e:
        print(f"SMS error: {e}")

    amount, merchant = parse_sms(sms)
    print(f"Amount: {amount} | Merchant: {merchant}")

    if amount <= 0:
        return JSONResponse({"status": "ok", "amount": amount, "merchant": merchant})

    target = await run_in_threadpool(record_sms, amount, merchant)
    if target:
        return JSONResponse({"status": "auto_assigned", "pocket": target})

    # Sent after the reply, so a slow push never holds up the Gmail script.
    background.add_task(notify_pending, amount, merchant)
    return JSONResponse({"status": "ok", "amount": amount, "merchant": merchant})

def notify_pending(amount, merchant, item_id=""):
    push.notify(f"PKR {amount:,.0f} spent", f"{merchant}. Tap to choose a pocket.", item_id)

def notify_filed(amount, merchant, target, item_id):
    """A payment filed by itself still gets a notification, so nothing leaves an account unseen."""
    if target == OWN_TRANSFER:
        push.notify(f"PKR {amount:,.0f} moved", f"{merchant}. Your own transfer, not counted.")
    else:
        push.notify(f"PKR {amount:,.0f} spent", f"{merchant}. Saved in {target.removeprefix(HOUSE_PREFIX)}.", item_id)

def record_sms(amount, merchant):
    with open_store() as store:
        return record_transaction(store, amount, merchant)

def record_transaction(store, amount, merchant, date=None, bank="", payee="shop"):
    """File it under the remembered choice and return that choice, or add it to pending."""
    remembered = store.get("merchants", {})
    target = remembered.get(merchant_key(merchant, amount)) or remembered.get(merchant_key(merchant))
    if not target or not file_transaction(store, target, amount, merchant, date, bank, payee):
        add_pending(store, amount, merchant, date, bank, payee)
        return None
    if target != OWN_TRANSFER and not target.startswith(HOUSE_PREFIX):
        store.set("last_auto", {"amount": amount, "merchant": merchant, "pocket": target})
    return target

@app.post("/email")
def receive_email(background: BackgroundTasks, body: dict = Body(...)):
    """A bank email from the Google script: {id, sender, subject, date, body, quiet}."""
    message_id = str(body.get("id") or "")
    if not message_id:
        return JSONResponse({"status": "missing_id"}, status_code=400)
    t = read_email(str(body.get("sender", "")), str(body.get("subject", "")), str(body.get("body", "")))
    if not t:
        return {"status": "not_a_transaction"}
    try:
        date = datetime.fromisoformat(str(body.get("date")).replace("Z", "+00:00")).astimezone(PKT).isoformat()
    except ValueError:
        date = now()
    with open_store() as store:
        seen = store.get("seen", [])
        if message_id in seen:
            return {"status": "duplicate"}
        store.set("seen", (seen + [message_id])[-MAX_SEEN:])
        if t["kind"] == "income":
            return {"status": "income"}
        if t["kind"] == "unreadable":
            background.add_task(push.notify, f"Check your {t['bank']} email",
                                "The app could not read a transaction. Please add it by hand.")
            return {"status": "unreadable"}
        target = record_transaction(store, t["amount"], t["merchant"], date, t["bank"], t["payee"])
        saved = store.get("log" if target else "pending", [])  # the payment just added is the last one
        item_id = saved[-1]["id"] if saved else ""
    if target:
        if not body.get("quiet"):
            background.add_task(notify_filed, t["amount"], t["merchant"], target, item_id)
        return {"status": "auto_assigned", "pocket": target}
    if not body.get("quiet"):
        background.add_task(notify_pending, t["amount"], t["merchant"], item_id)
    return {"status": "pending"}

@app.get("/pending")
def get_pending():
    with open_store() as store:
        return {"items": store.get("pending", [])}

@app.post("/assign")
def assign_pocket(body: dict = Body(...)):
    """{id, target, remember}: target is a pocket name, "House: <name>" or "Own transfer".
    remember is "always" for this name, "amount" for this name with this exact amount, or empty."""
    with open_store() as store:
        pending = store.get("pending", [])
        t = find_pending(pending, body.get("id"))
        if not t:
            return {"status": "no_pending"}
        target = body.get("target")
        done = [t]
        remember = body.get("remember")
        if remember in ("always", "amount") and t["can_remember"]:
            def key_of(p): return merchant_key(p["merchant"], p["amount"] if remember == "amount" else None)
            key = key_of(t)
            merchants = store.get("merchants", {})
            merchants[key] = target
            store.set("merchants", merchants)
            # "Always" also covers the ones from the same place that are already waiting.
            done = [p for p in pending if key_of(p) == key]
        for p in done:
            if not file_transaction(store, target, p["amount"], p["merchant"], p["date"], p["bank"], p["payee"]):
                store.changes.clear()
                return {"status": "invalid"}
        store.set("pending", [p for p in pending if p not in done])
        return {"status": "ok", "pocket": target, "amount": t["amount"]}

@app.post("/skip")
def skip_transaction(body: dict = Body(default={})):
    with open_store() as store:
        pending = store.get("pending", [])
        t = find_pending(pending, body.get("id"))
        if t:
            store.set("pending", [p for p in pending if p["id"] != t["id"]])
            keep_not_counted(store, t, "skipped")
        return {"status": "skipped"}

@app.post("/change")
def change_assignment(body: dict = Body(...)):
    """Move the last automatically assigned transaction to another pocket."""
    with open_store() as store:
        last = store.get("last_auto", None)
        if not last:
            return {"status": "nothing_to_change"}
        pockets = load_pockets(store)
        new_pocket = pocket_by_number(pockets, body.get("pocket"))
        if not new_pocket:
            return {"status": "invalid"}
        old_pocket, amount, merchant = last["pocket"], last["amount"], last["merchant"]
        pockets[old_pocket]["spent"] -= amount
        pockets[new_pocket]["spent"] += amount
        store.set("pockets", pockets)
        log = store.get("log", [])
        for entry in reversed(log):
            if entry["merchant"] == merchant and entry["pocket"] == old_pocket:
                entry["pocket"] = new_pocket
                break
        store.set("log", log)
        merchants = store.get("merchants", {})
        merchants[merchant_key(merchant)] = new_pocket
        store.set("merchants", merchants)
        store.set("last_auto", {**last, "pocket": new_pocket})
        return {"status": "ok", "new_pocket": new_pocket}

def read_amount(value):
    """A sensible amount of money, or None."""
    try:
        amount = float(value)
    except (TypeError, ValueError):
        return None
    return amount if 0 < amount < 1e9 else None

@app.post("/pay")
def add_payment(body: dict = Body(...)):
    """A payment he types in himself: {amount, merchant, target}. Goes straight into the pocket."""
    amount = read_amount(body.get("amount"))
    target = body.get("target")
    if amount is None or not target or target == OWN_TRANSFER:
        return {"status": "invalid"}
    merchant = str(body.get("merchant") or "").strip() or "Payment"
    with open_store() as store:
        if not file_transaction(store, target, amount, merchant):
            return {"status": "invalid"}
    return {"status": "ok", "pocket": target, "amount": amount}

def read_pocket(body):
    """The name, budget and kind in a request, or None if they make no sense."""
    name = " ".join(str(body.get("name") or "").split())[:30]
    budget = body.get("budget")
    kind = body.get("kind") or "variable"
    if budget is not None:
        budget = read_amount(budget)
        if budget is None:
            return None
    if not name or kind not in KINDS:
        return None
    return name, budget, kind

def name_taken(name, pockets):
    taken = {n.lower() for n in pockets} | {OWN_TRANSFER.lower(), "house"}
    return name.lower() in taken or name.lower().startswith("house:")

@app.post("/pockets/add")
def add_pocket(body: dict = Body(...)):
    """{name, budget, house, kind}: no budget means no limit. house puts it on the House tab,
    where kind is "fixed" or "variable"."""
    fields = read_pocket(body)
    house = bool(body.get("house"))
    if not fields:
        return {"status": "invalid"}
    name, budget, kind = fields
    with open_store() as store:
        pockets = load_house(store) if house else load_pockets(store)
        if name_taken(name, pockets):
            return {"status": "exists"}
        pockets[name] = {"budget": budget, "spent": 0, **({"kind": kind} if house else {})}
        store.set("house_pockets" if house else "pockets", pockets)
    return {"status": "ok", "pocket": name}

@app.post("/pockets/edit")
def edit_pocket(body: dict = Body(...)):
    """{target, name, budget, house, kind}: change a pocket, or move it between his pockets and House.
    Its spending, payments and remembered shops go with it."""
    fields = read_pocket(body)
    old = str(body.get("target") or "")
    house, was_house = bool(body.get("house")), old.startswith(HOUSE_PREFIX)
    old_name = old[len(HOUSE_PREFIX):] if was_house else old
    if not fields:
        return {"status": "invalid"}
    name, budget, kind = fields
    with open_store() as store:
        groups = {False: load_pockets(store), True: load_house(store)}
        if old_name not in groups[was_house]:
            return {"status": "invalid"}
        others = [n for n in groups[house] if house != was_house or n != old_name]
        if name_taken(name, others):
            return {"status": "exists"}
        changed = {"budget": budget, "spent": groups[was_house][old_name]["spent"], **({"kind": kind} if house else {})}
        if house == was_house:  # keep its place in the list
            groups[house] = {name if n == old_name else n: changed if n == old_name else p
                             for n, p in groups[house].items()}
        else:
            del groups[was_house][old_name]
            groups[house][name] = changed
        store.set("pockets", groups[False])
        store.set("house_pockets", groups[True])
        new = (HOUSE_PREFIX if house else "") + name
        if new != old:
            def moved(value): return new if value == old else value
            store.set("log", [{**t, "pocket": moved(t["pocket"])} for t in load_log(store)])
            store.set("merchants", {k: moved(v) for k, v in store.get("merchants", {}).items()})
            store.set("pending", [{**t, "suggested": moved(t.get("suggested"))} for t in store.get("pending", [])])
            store.set("bank_pocket", {k: moved(v) for k, v in store.get("bank_pocket", BANK_POCKET).items()})
            store.set("last_auto", None)
    return {"status": "ok", "pocket": new}

@app.post("/pockets/remove")
def remove_pocket(body: dict = Body(...)):
    """{name, house}. This month's payments in it go back to waiting, so no spending ever disappears.
    Payments from earlier months stay in the report under the old name."""
    house = bool(body.get("house"))
    with open_store() as store:
        pockets = load_house(store) if house else load_pockets(store)
        name = body.get("name")
        if name not in pockets:
            return {"status": "invalid"}
        target = (HOUSE_PREFIX if house else "") + name
        log, start = load_log(store), store.get("month_log_start", 0)
        back = [t for t in log[start:] if t["pocket"] == target]
        store.set("log", log[:start] + [t for t in log[start:] if t["pocket"] != target])
        for t in back:
            back_to_pending(store, t)
        store.set("merchants", {k: v for k, v in store.get("merchants", {}).items() if v != target})
        store.set("last_auto", None)
        del pockets[name]
        store.set("house_pockets" if house else "pockets", pockets)
    return {"status": "ok", "back": len(back)}

@app.post("/transactions/edit")
def edit_transaction(body: dict = Body(...)):
    """{id, amount, merchant, target}: correct a saved payment. Anything left out stays the same."""
    with open_store() as store:
        log = load_log(store)
        i = next((i for i, t in enumerate(log) if t["id"] == body.get("id")), None)
        if i is None:
            return {"status": "not_found"}
        old = log[i]
        amount = read_amount(body.get("amount", old["amount"]))
        target = body.get("target") or old["pocket"]
        if amount is None or target == OWN_TRANSFER:
            return {"status": "invalid"}
        # Payments from earlier months are no longer in what the pockets show.
        if i >= store.get("month_log_start", 0):
            add_spent(store, old["pocket"], -old["amount"])
            if not add_spent(store, target, amount):
                store.changes.clear()
                return {"status": "invalid"}
        elif target != old["pocket"] and not add_spent(store, target, 0):
            return {"status": "invalid"}
        forgot = target != old["pocket"] and forget_choice(store, old["merchant"], old["amount"], old["pocket"])
        merchant = str(body.get("merchant") or "").strip() or old["merchant"]
        log[i] = {**old, "amount": amount, "merchant": merchant, "pocket": target}
        store.set("log", log)
        store.set("last_auto", None)
        return {"status": "ok", "asks_next_time": forgot}

@app.post("/transactions/remove")
def remove_transaction(body: dict = Body(...)):
    """{id, back}: take a saved payment out of its pocket. back puts it with the waiting ones again;
    otherwise a bank payment moves to "not counted" and one he typed in is deleted."""
    with open_store() as store:
        log = load_log(store)
        i = next((i for i, t in enumerate(log) if t["id"] == body.get("id")), None)
        if i is None:
            return {"status": "not_found"}
        start = store.get("month_log_start", 0)
        if body.get("back") and i < start:
            return {"status": "earlier_month"}  # it would count again, in the wrong month
        t = log.pop(i)
        if i >= start:
            add_spent(store, t["pocket"], -t["amount"])
        else:
            store.set("month_log_start", start - 1)
        store.set("log", log)
        store.set("last_auto", None)
        if body.get("back"):
            forget_choice(store, t["merchant"], t["amount"], t["pocket"])
            back_to_pending(store, t)
        elif t.get("bank"):
            keep_not_counted(store, t, "deleted")
        return {"status": "ok"}

@app.post("/not-counted/back")
def count_after_all(body: dict = Body(...)):
    """{id}: a payment he skipped, deleted or called his own transfer goes back to waiting."""
    with open_store() as store:
        kept = store.get("not_counted", [])
        t = next((t for t in kept if t["id"] == body.get("id")), None)
        if not t:
            return {"status": "not_found"}
        store.set("not_counted", [k for k in kept if k["id"] != t["id"]])
        if t["reason"] == "own":
            forget_choice(store, t["merchant"], t["amount"], OWN_TRANSFER)
        back_to_pending(store, t)
        return {"status": "ok"}

@app.get("/status")
def get_status():
    with open_store() as store:
        return load_pockets(store)

def newest_first(entries):
    return sorted(entries, key=lambda t: datetime.fromisoformat(t["date"]), reverse=True)

@app.get("/transactions")
def get_transactions():
    with open_store() as store:
        return load_log(store)

def house_view(store):
    log, start = load_log(store), store.get("month_log_start", 0)
    def of_house(entries): return newest_first(t for t in entries if t["pocket"].startswith(HOUSE_PREFIX))
    return {"pockets": load_house(store), "items": of_house(log[start:]), "earlier": of_house(log[:start])}

@app.get("/house")
def get_house():
    """House pockets, and House payments newest first: filed since the last reset, and earlier ones."""
    with open_store() as store:
        return house_view(store)

@app.get("/all")
def get_all():
    """Everything the app shows, in one go: each separate request costs a trip to the database."""
    with read_store() as store:
        view = all_view(store)
        if not store.changes:
            return view
    with open_store() as store:  # old payments just got their ids, and those must be saved
        return all_view(store)

def all_view(store):
    start = store.get("month_log_start", 0)
    return {
        "pockets": load_pockets(store),
        "house": house_view(store),
        "pending": store.get("pending", []),
        "transactions": [{**t, "current": i >= start} for i, t in enumerate(load_log(store))],
        "not_counted": newest_first(store.get("not_counted", [])),
    }

@app.post("/reset")
def reset_pockets():
    """New month: spending back to zero, for House too. His pockets, unassigned transactions and the log are kept."""
    with open_store() as store:
        pockets = load_pockets(store)
        for p in pockets.values():
            p["spent"] = 0
        store.set("pockets", pockets)
        store.set("last_auto", None)
        house = load_house(store)
        for p in house.values():
            p["spent"] = 0
        store.set("house_pockets", house)
        store.set("month_log_start", len(store.get("log", [])))
    return {"status": "reset"}

@app.get("/push/key")
def push_key():
    return {"key": push.public_key()}

@app.post("/push/subscribe")
def push_subscribe(background: BackgroundTasks, body: dict = Body(...)):
    if not push.valid_subscription(body):
        return JSONResponse({"status": "invalid"}, status_code=400)
    if push.add_device(body):
        background.add_task(push.notify, "Notifications are on", "New transactions will show up here.")
    return {"status": "ok"}

@app.get("/health")
async def health():
    return {"status": "ok", "time": now(), "permanent_storage": is_permanent()}
