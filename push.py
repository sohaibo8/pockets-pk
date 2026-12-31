"""Notifications to the phone (Web Push)."""
import base64
import json
from urllib.parse import urlparse

from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from pywebpush import WebPushException, webpush

from storage import open_store

CONTACT = "https://pockets-pk.onrender.com"
MAX_DEVICES = 10
# Only real push services, so nobody can make the server call other addresses.
PUSH_HOSTS = (
    "push.apple.com",
    "fcm.googleapis.com",
    "push.services.mozilla.com",
    "notify.windows.com",
)


def _b64(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _keys(store):
    """This app's push keys, made once and then kept. New keys would break every phone."""
    keys = store.get("push_keys", None)
    if not keys:
        private = ec.generate_private_key(ec.SECP256R1())
        keys = {
            "private": _b64(private.private_numbers().private_value.to_bytes(32, "big")),
            "public": _b64(private.public_key().public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)),
        }
        store.set("push_keys", keys)
    return keys


def public_key():
    with open_store() as store:
        return _keys(store)["public"]


def valid_subscription(sub):
    if not isinstance(sub, dict) or not isinstance(sub.get("endpoint"), str):
        return False
    keys = sub.get("keys")
    if not isinstance(keys, dict) or not all(isinstance(keys.get(k), str) for k in ("p256dh", "auth")):
        return False
    url = urlparse(sub["endpoint"])
    host = url.hostname or ""
    return url.scheme == "https" and any(host == h or host.endswith("." + h) for h in PUSH_HOSTS)


def add_device(sub):
    """Returns True if this phone was not registered before."""
    sub = {"endpoint": sub["endpoint"], "keys": {k: sub["keys"][k] for k in ("p256dh", "auth")}}
    with open_store() as store:
        devices = store.get("push_devices", [])
        is_new = all(d["endpoint"] != sub["endpoint"] for d in devices)
        devices = [d for d in devices if d["endpoint"] != sub["endpoint"]] + [sub]
        store.set("push_devices", devices[-MAX_DEVICES:])
    return is_new


def notify(title, body, item_id=""):
    """Send to every registered phone. Tapping it opens the payment with this id. A failure here never affects the saved money data."""
    try:
        with open_store() as store:
            devices = store.get("push_devices", [])
            private = _keys(store)["private"]
        gone = []
        for device in devices:
            try:
                webpush(
                    device,
                    json.dumps({"title": title, "body": body, "id": item_id}),
                    vapid_private_key=private,
                    vapid_claims={"sub": CONTACT},
                    ttl=24 * 3600,  # keep trying for a day if the phone is offline
                    headers={"Urgency": "high"},
                    timeout=10,
                )
            except WebPushException as e:
                code = getattr(e.response, "status_code", None)
                print(f"Push failed: {code}")
                if code in (404, 410):  # app removed, or notifications turned off
                    gone.append(device["endpoint"])
            except Exception as e:
                print(f"Push failed: {type(e).__name__}")
        if gone:
            with open_store() as store:
                current = store.get("push_devices", [])
                store.set("push_devices", [d for d in current if d["endpoint"] not in gone])
    except Exception as e:
        print(f"Push failed: {type(e).__name__}")
