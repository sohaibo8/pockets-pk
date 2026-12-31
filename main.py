from fastapi import BackgroundTasks, Body, FastAPI, Request
from fastapi.responses import JSONResponse, HTMLResponse, FileResponse
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool
import copy
import re
import json
import uuid
from datetime import datetime, timedelta, timezone

import push
from bank_emails import read_email
from storage import is_permanent, open_store

app = FastAPI()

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
        "suggested": BANK_POCKET.get(bank),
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

def log_transaction(store, amount, merchant, pocket_name, date=None, bank=""):
    log = store.get("log", [])
    log.append({
        "date": date or now(),
        "amount": amount,
        "merchant": merchant,
        "pocket": pocket_name,
        "bank": bank,
    })
    store.set("log", log)

def file_transaction(store, target, amount, merchant, date=None, bank=""):
    """Record spending under a pocket, a House pocket or Own transfer. False if there is no such choice."""
    if target == OWN_TRANSFER:
        return True
    is_house = str(target).startswith(HOUSE_PREFIX)
    pockets = load_house(store) if is_house else load_pockets(store)
    name = target[len(HOUSE_PREFIX):] if is_house else target
    if name not in pockets:
        return False
    pockets[name]["spent"] += amount
    store.set("house_pockets" if is_house else "pockets", pockets)
    log_transaction(store, amount, merchant, target, date, bank)
    return True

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

def notify_pending(amount, merchant):
    push.notify(f"PKR {amount:,.0f} spent", f"{merchant}. Tap to choose a pocket.")

def record_sms(amount, merchant):
    with open_store() as store:
        return record_transaction(store, amount, merchant)

def record_transaction(store, amount, merchant, date=None, bank="", payee="shop"):
    """File it under the remembered choice and return that choice, or add it to pending."""
    remembered = store.get("merchants", {})
    target = remembered.get(merchant_key(merchant, amount)) or remembered.get(merchant_key(merchant))
    if not target or not file_transaction(store, target, amount, merchant, date, bank):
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
    if target:
        return {"status": "auto_assigned", "pocket": target}
    if not body.get("quiet"):
        background.add_task(notify_pending, t["amount"], t["merchant"])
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
            if not file_transaction(store, target, p["amount"], p["merchant"], p["date"], p["bank"]):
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

@app.post("/pockets/add")
def add_pocket(body: dict = Body(...)):
    """{name, budget, house, kind}: no budget means no limit. house puts it on the House tab,
    where kind is "fixed" or "variable"."""
    name = " ".join(str(body.get("name") or "").split())[:30]
    budget = body.get("budget")
    house = bool(body.get("house"))
    kind = body.get("kind") or "variable"
    if budget is not None:
        budget = read_amount(budget)
        if budget is None:
            return {"status": "invalid"}
    if not name or kind not in KINDS:
        return {"status": "invalid"}
    with open_store() as store:
        pockets = load_house(store) if house else load_pockets(store)
        taken = {n.lower() for n in pockets} | {OWN_TRANSFER.lower(), "house"}
        if name.lower() in taken or name.lower().startswith("house:"):
            return {"status": "exists"}
        pockets[name] = {"budget": budget, "spent": 0, **({"kind": kind} if house else {})}
        store.set("house_pockets" if house else "pockets", pockets)
    return {"status": "ok", "pocket": name}

@app.post("/pockets/remove")
def remove_pocket(body: dict = Body(...)):
    """{name, house}. Only an unused pocket can go, so no spending ever disappears."""
    house = bool(body.get("house"))
    with open_store() as store:
        pockets = load_house(store) if house else load_pockets(store)
        name = body.get("name")
        if name not in pockets:
            return {"status": "invalid"}
        if pockets[name]["spent"]:
            return {"status": "in_use"}
        del pockets[name]
        store.set("house_pockets" if house else "pockets", pockets)
    return {"status": "ok"}

@app.get("/status")
def get_status():
    with open_store() as store:
        return load_pockets(store)

@app.get("/transactions")
def get_transactions():
    with open_store() as store:
        return store.get("log", [])

@app.get("/house")
def get_house():
    """House pockets, and House payments newest first: filed since the last reset, and earlier ones."""
    with open_store() as store:
        log = store.get("log", [])
        start = store.get("month_log_start", 0)
        pockets = load_house(store)
    def newest_first(entries):
        return sorted((t for t in entries if t["pocket"].startswith(HOUSE_PREFIX)),
                      key=lambda t: datetime.fromisoformat(t["date"]), reverse=True)
    return {"pockets": pockets, "items": newest_first(log[start:]), "earlier": newest_first(log[:start])}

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
