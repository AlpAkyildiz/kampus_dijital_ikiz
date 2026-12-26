import os
import json
import requests
from datetime import datetime, timedelta
from dotenv import load_dotenv

import firebase_admin
from firebase_admin import credentials, messaging

load_dotenv()

SUPABASE_URL = (os.getenv("SUPABASE_URL") or "").rstrip("/")
SUPABASE_KEY = os.getenv("SUPABASE_KEY") or ""

headers = {
    "apikey": SUPABASE_KEY,
    "Authorization": f"Bearer {SUPABASE_KEY}"
}

FIREBASE_READY = False
try:
    raw_creds = (os.getenv("FIREBASE_CREDENTIALS") or "").strip()
    if raw_creds:
        cred_json = json.loads(raw_creds)
        if isinstance(cred_json.get("private_key"), str):
            cred_json["private_key"] = cred_json["private_key"].replace("\\n", "\n")
        cred = credentials.Certificate(cred_json)
        if not firebase_admin._apps:
            firebase_admin.initialize_app(cred)
        FIREBASE_READY = True
except Exception as e:
    print("❌ Firebase init hatası (services/notifications.py):", e)

last_motion_time = datetime.now()
light_alert_sent = False

LIGHT_THRESHOLD = 500
GAS_THRESHOLD = int(os.getenv("GAS_THRESHOLD", "2000"))

last_state = {
    "gas_alert": False,
    "flame_alert": False
}


def send_push(title, body, data=None):
    if not FIREBASE_READY and not firebase_admin._apps:
        print("⚠️ Firebase hazır değil, push atlandı.")
        return

    try:
        r = requests.get(
            f"{SUPABASE_URL}/rest/v1/fcm_tokens?select=token",
            headers=headers,
            timeout=10,
        )

        tokens = r.json() if r.status_code == 200 else []
        seen = set()

        for row in tokens:
            token = (row.get("token") or "").strip()
            if not token or token in seen:
                continue
            seen.add(token)

            try:
                message = messaging.Message(
                    notification=messaging.Notification(
                        title=title,
                        body=body,
                    ),
                    data={str(k): str(v) for k, v in (data or {}).items() if v is not None},
                    android=messaging.AndroidConfig(
                        priority="high",
                        notification=messaging.AndroidNotification(
                            channel_id="twinsense_alerts",
                            sound="default",
                            priority="max",
                            default_vibrate_timings=True,
                        ),
                    ),
                    apns=messaging.APNSConfig(
                        headers={"apns-priority": "10"},
                        payload=messaging.APNSPayload(
                            aps=messaging.Aps(sound="default"),
                        ),
                    ),
                    token=token,
                )

                response = messaging.send(message)
                print("✅ Push:", response)

            except Exception as e:
                print("❌ Push hatası:", e)

    except Exception as e:
        print("❌ Token çekme hatası:", e)


def save_event(event_type, message, value=None):
    requests.post(
        f"{SUPABASE_URL}/rest/v1/notification_logs",
        headers={
            **headers,
            "Content-Type": "application/json",
            "Prefer": "return=minimal"
        },
        json={
            "type": event_type,
            "message": message,
            "sensor_value": value
        },
        timeout=10,
    )


def check_and_notify(sensor):
    global last_motion_time
    global light_alert_sent

    try:
        gas = float(sensor.get("gas") or 0)
    except (TypeError, ValueError):
        gas = 0.0
    gas_alarm = bool(sensor.get("gas_alarm"))
    flame = bool(sensor.get("flame_detected"))
    motion = bool(sensor.get("motion_detected"))
    light_value = sensor.get("light_value", 0)
    has_light_flag = "light_detected" in sensor and sensor.get("light_detected") is not None
    light_detected = bool(sensor.get("light_detected")) if has_light_flag else (light_value > LIGHT_THRESHOLD)

    if gas_alarm or gas > GAS_THRESHOLD:
        if not last_state["gas_alert"]:
            gas_val = int(round(gas))
            log_msg = "Gaz seviyesi kritik" if gas > GAS_THRESHOLD else "Gaz alarmı algılandı"
            push_body = f"Değer: {gas_val}" if gas_val > 0 else "Gaz sensörü alarmı tetiklendi!"
            send_push("🚨 Gaz Tehlikesi!", push_body, data={"type": "gas", "value": gas_val})
            save_event("gas", log_msg, gas_val)
            last_state["gas_alert"] = True
    else:
        last_state["gas_alert"] = False

    if motion:
        last_motion_time = datetime.now()

    if flame:
        if not last_state["flame_alert"]:
            send_push("🔥 Alev Algılandı!", "Acil kontrol gerekli!", data={"type": "flame"})
            save_event("flame", "Alev algılandı")
            last_state["flame_alert"] = True
    else:
        last_state["flame_alert"] = False

    inactive = (
        datetime.now() - last_motion_time
    ) > timedelta(seconds=15)

    if inactive and light_detected:
        if not light_alert_sent:
            send_push(
                "💡 Işıklar Açık Kalmış",
                "LAB 1 sınıfında uzun süredir hareket yok ancak ışıklar açık görünüyor.",
                data={"type": "light"},
            )
            save_event("light", "Işık açık kaldı")
            light_alert_sent = True
    else:
        light_alert_sent = False