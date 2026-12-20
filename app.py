import requests
from flask import Flask, jsonify, render_template, request, url_for
from flask_cors import CORS
import os
import mimetypes
from dotenv import load_dotenv

mimetypes.add_type("model/gltf-binary", ".glb")
import json
import paho.mqtt.publish as publish
from datetime import datetime, timedelta

print("🚀 APP.PY BAŞLADI")

last_motion_time = datetime.now()

light_alert_sent = False

LIGHT_THRESHOLD = 500


light_state = False

# 🔥 Firebase Admin
import firebase_admin
from firebase_admin import credentials, messaging

load_dotenv()

app = Flask(__name__)
CORS(app)

MQTT_BROKER = "broker.hivemq.com"
MQTT_TOPIC = "dijitalikiz/lab1/led"

# 🔑 Firebase Admin init (ENV'den)
# cred_json = json.loads(os.getenv("FIREBASE_CREDENTIALS"))
# cred = credentials.Certificate(cred_json)

# if not firebase_admin._apps:
#     firebase_admin.initialize_app(cred)

# 🌍 ENV
SUPABASE_URL = os.getenv("SUPABASE_URL")
SUPABASE_KEY = os.getenv("SUPABASE_KEY")



# 🧠 state
last_state = {
    "gas_alert": False,
    "flame_alert": False
}

headers = {
    "apikey": SUPABASE_KEY,
    "Authorization": f"Bearer {SUPABASE_KEY}"
}

# 📲 PUSH
def send_push(title, body):

    FIREBASE_PUSH_ENABLED = False  # Geçici olarak kapalı

    # 🔥 Firebase kapalıysa fonksiyonu burada durdurur:
    if not FIREBASE_PUSH_ENABLED:
        return
    
    try:
        r = requests.get(
            f"{SUPABASE_URL}/rest/v1/fcm_tokens?select=token",
            headers=headers
        )

        tokens = r.json()

        print("🚀 PUSH DENENIYOR")
        print("📱 TOKEN SAYISI:", len(tokens))

        for row in tokens:

            token = row["token"]

            try:
                message = messaging.Message(
                    notification=messaging.Notification(
                        title=title,
                        body=body,
                    ),
                    token=token,
                )

                response = messaging.send(message)

                print("✅ Push gönderildi")
                print("Firebase Response:", response)

            except Exception as e:
                print("❌ Push hatası:", e)

    except Exception as e:
        print("❌ Token çekme hatası:", e)

# 📲 TOKEN KAYDET
@app.route("/api/token", methods=["POST"])
def save_token():
    data = request.json
    token = data.get("token")

    if token:
        requests.post(
            f"{SUPABASE_URL}/rest/v1/fcm_tokens",
            headers={
                **headers,
                "Content-Type": "application/json",
                "Prefer": "resolution=merge-duplicates"
            },
            json={
                "token": token
            }
        )

    return {"status": "ok"}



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
        }
    )



# 🧠 AKILLI KONTROL
def check_and_notify(sensor):
    global last_motion_time
    global light_alert_sent

    print("🔥 check_and_notify çalıştı")
    print("📊 Sensor:", sensor)

    gas = sensor.get("gas", 0)
    flame = sensor.get("flame_detected", False)
    motion = sensor.get("motion_detected", False)
    light_value = sensor.get("light_value", 0)  # eğer sayı olarak geliyorsa
    light_detected = sensor.get("light_detected", False)

    # 🚨 GAZ
    if gas > 2000:
        if not last_state["gas_alert"]:
            send_push("🚨 Gaz Tehlikesi!", f"Değer: {gas}")
            save_event("gas", "Gaz seviyesi kritik", gas)
            last_state["gas_alert"] = True
    else:
        last_state["gas_alert"] = False

    # 🚶 HAREKET
    if motion:
        last_motion_time = datetime.now()
        print("🚶 Hareket algılandı")
    

    # 🔥 ALEV
    if flame:
        if not last_state["flame_alert"]:
            send_push("🔥 Alev Algılandı!", "Acil kontrol gerekli!")
            save_event("flame", "Alev algılandı")
            last_state["flame_alert"] = True
    else:
        last_state["flame_alert"] = False

    # 💡 IŞIK KONTROLÜ

    inactive = (
        datetime.now() - last_motion_time
    ) > timedelta(minutes=1)  # test için

    light_on = (
        light_detected or
        light_value > LIGHT_THRESHOLD
    )

    if inactive and light_on:

        if not light_alert_sent:

            send_push(
                "💡 Işıklar Açık Kalmış",
                "LAB 1 sınıfında uzun süredir hareket yok ancak ışıklar açık görünüyor."
            )
            save_event("light", "Işık açık kaldı")

            print("💡 LAB 1 ışık uyarısı gönderildi")

            light_alert_sent = True

    else:
        light_alert_sent = False

# 🌐 SAYFALAR
@app.route("/")
def home():
    return render_template("index.html")

@app.route("/dashboard")
def dashboard():
    return render_template("index.html")

@app.route("/3d")
def model_3d():
    model_url = (os.getenv("MODEL_3D_URL") or "").strip() or url_for(
        "static", filename="models/kampus_dijital_ikiz_web.glb"
    )
    embed = request.args.get("embed") == "1"
    return render_template("model3d.html", model_url=model_url, embed=embed)

@app.after_request
def add_glb_cache_headers(response):
    if request.path.endswith(".glb"):
        response.headers["Content-Type"] = "model/gltf-binary"
        response.headers["Cache-Control"] = "public, max-age=86400"
    return response

# 📡 CANLI DATA
@app.route("/api/live")
def live():
    r = requests.get(
        f"{SUPABASE_URL}/rest/v1/sensor_data?select=*&order=created_at.desc&limit=1",
        headers=headers
    )
    print("🌐 LIVE ÇAĞRILDI", flush=True)


    data = r.json()

    if not data:
        return jsonify({})

    sensor = data[0]

    # 🔥 AKILLI BİLDİRİM
    check_and_notify(sensor)

    return jsonify(sensor)


@app.route("/api/events")
def events():
    r = requests.get(
        f"{SUPABASE_URL}/rest/v1/notification_logs?select=*&order=created_at.desc&limit=30",
        headers=headers
    )

    return jsonify(r.json())



@app.route("/api/light/on", methods=["POST"])
def light_on():
    global light_state

    light_state = True

    publish.single(
        MQTT_TOPIC,
        "ON",
        hostname=MQTT_BROKER
    )

    return {
        "status": "ok",
        "light": light_state
    }


@app.route("/api/light/off", methods=["POST"])
def light_off():
    global light_state

    light_state = False

    publish.single(
        MQTT_TOPIC,
        "OFF",
        hostname=MQTT_BROKER
    )

    return {
        "status": "ok",
        "light": light_state
    }

@app.route("/api/light/status")
def light_status():
    return {
        "light": light_state
    }

# 📊 GEÇMİŞ
@app.route("/api/history")
def history():
    r = requests.get(
        f"{SUPABASE_URL}/rest/v1/sensor_data?select=*&order=id.asc&limit=30",
        headers=headers
    )
    return jsonify(r.json())

@app.route("/manifest.json")
def manifest():
    return app.send_static_file("manifest.json")

@app.route("/api/bridge/status", methods=["GET"])
def get_bridge_status():
    try:
        sb_url = (os.getenv("SUPABASE_URL") or "").rstrip("/")
        sb_key = os.getenv("SUPABASE_KEY")
        sb_headers = {
            "apikey": sb_key,
            "Authorization": f"Bearer {sb_key}"
        }
        res = requests.get(
            f"{sb_url}/rest/v1/system_settings?id=eq.1&select=bridge_active",
            headers=sb_headers,
            timeout=10
        )
        data = res.json()
        active = bool(data[0].get("bridge_active")) if res.status_code == 200 and data else False
        return jsonify({"active": active})
    except Exception as e:
        return jsonify({"active": False, "error": str(e)}), 500


@app.route("/api/bridge/toggle", methods=["POST"])
def toggle_bridge():
    try:
        body = request.get_json(silent=True) or {}
        new_state = bool(body.get("active"))

        sb_url = (os.getenv("SUPABASE_URL") or "").rstrip("/")
        sb_key = os.getenv("SUPABASE_KEY")
        sb_headers = {
            "apikey": sb_key,
            "Authorization": f"Bearer {sb_key}",
            "Content-Type": "application/json",
            "Prefer": "return=representation"
        }
        res = requests.patch(
            f"{sb_url}/rest/v1/system_settings?id=eq.1",
            headers=sb_headers,
            json={"bridge_active": new_state},
            timeout=10
        )
        if res.status_code in (200, 204):
            return jsonify({"ok": True, "active": new_state})
        return jsonify({"ok": False, "error": res.text}), res.status_code
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 10000))
    app.run(host="0.0.0.0", port=port)