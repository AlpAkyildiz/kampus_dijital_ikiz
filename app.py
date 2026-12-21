import requests
from flask import Flask, jsonify, redirect, render_template, request, session, url_for
from flask_cors import CORS
from functools import wraps
from werkzeug.security import check_password_hash, generate_password_hash
import os
import re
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
app.secret_key = os.getenv("FLASK_SECRET_KEY") or "twinsense-local-dev-secret-key-2026"
app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(days=7)
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_SECURE"] = os.getenv("RENDER") == "true"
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

# 🌐 SAYFALAR & YÖNETİCİ KİMLİK DOĞRULAMA (SEÇENEK A)
EMAIL_REGEX = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _sb_creds():
    sb_url = (os.getenv("SUPABASE_URL") or "").rstrip("/")
    sb_key = os.getenv("SUPABASE_KEY") or ""
    sb_headers = {
        "apikey": sb_key,
        "Authorization": f"Bearer {sb_key}",
    }
    return sb_url, sb_headers


def get_admin_setup_state():
    """Supabase admin_users tablosunun hazır olup olmadığını ve kayıtlı yönetici varlığını kontrol eder."""
    sb_url, sb_headers = _sb_creds()
    if not sb_url or not sb_headers.get("apikey"):
        return {"table_ready": False, "has_admins": False, "error": "SUPABASE_URL veya SUPABASE_KEY eksik."}
    try:
        res = requests.get(
            f"{sb_url}/rest/v1/admin_users",
            headers=sb_headers,
            params={"select": "id", "limit": "1"},
            timeout=10,
        )
        if res.status_code == 200:
            rows = res.json()
            return {"table_ready": True, "has_admins": bool(rows), "error": None}
        return {
            "table_ready": False,
            "has_admins": False,
            "error": "Supabase üzerinde 'admin_users' tablosu henüz oluşturulmamış.",
        }
    except Exception as e:
        return {"table_ready": False, "has_admins": False, "error": str(e)}


def login_required(view_func):
    @wraps(view_func)
    def wrapped(*args, **kwargs):
        if not session.get("admin_user"):
            if request.path.startswith("/api/"):
                return jsonify({"ok": False, "error": "Oturum açmanız gerekiyor."}), 401
            return redirect(url_for("login_page"))
        return view_func(*args, **kwargs)

    return wrapped


@app.route("/login")
def login_page():
    if session.get("admin_user"):
        return redirect(url_for("home"))
    state = get_admin_setup_state()
    return render_template(
        "login.html",
        setup_mode=(state["table_ready"] and not state["has_admins"]),
        table_ready=state["table_ready"],
        setup_error=state["error"],
    )


@app.route("/logout")
def logout_page():
    session.clear()
    return redirect(url_for("login_page"))


@app.route("/api/auth/logout", methods=["POST"])
def api_logout():
    session.clear()
    return jsonify({"ok": True})


@app.route("/api/auth/setup", methods=["POST"])
def api_initial_setup():
    """Yalnızca veritabanında 0 yönetici varken ilk Ana Yönetici hesabını oluşturur."""
    state = get_admin_setup_state()
    if not state["table_ready"]:
        return jsonify({"ok": False, "error": state["error"] or "Veritabanı tablosu hazır değil."}), 500
    if state["has_admins"]:
        return jsonify({
            "ok": False,
            "error": "İlk kurulum zaten tamamlanmış. Yeni hesaplar yalnızca panel içinden yetkili yönetici tarafından eklenebilir.",
        }), 403

    body = request.get_json(silent=True) or {}
    full_name = (body.get("full_name") or "").strip()
    email = (body.get("email") or "").strip().lower()
    password = body.get("password") or ""

    if len(full_name) < 2:
        return jsonify({"ok": False, "error": "Lütfen geçerli bir Ad Soyad girin."}), 400
    if not EMAIL_REGEX.match(email):
        return jsonify({"ok": False, "error": "Lütfen geçerli bir e-posta adresi girin."}), 400
    if len(password) < 6:
        return jsonify({"ok": False, "error": "Şifre en az 6 karakter olmalıdır."}), 400

    sb_url, sb_headers = _sb_creds()
    res = requests.post(
        f"{sb_url}/rest/v1/admin_users",
        headers={
            **sb_headers,
            "Content-Type": "application/json",
            "Prefer": "return=representation",
        },
        json={
            "full_name": full_name,
            "email": email,
            "password_hash": generate_password_hash(password),
            "role": "super_admin",
        },
        timeout=10,
    )

    if res.status_code not in (200, 201):
        return jsonify({"ok": False, "error": f"Kayıt oluşturulamadı: {res.text}"}), 500

    created = (res.json() or [{}])[0]
    session.permanent = True
    session["admin_user"] = {
        "id": created.get("id"),
        "full_name": created.get("full_name", full_name),
        "email": created.get("email", email),
        "role": created.get("role", "super_admin"),
    }
    return jsonify({"ok": True, "redirect": url_for("home")})


@app.route("/api/auth/login", methods=["POST"])
def api_login():
    state = get_admin_setup_state()
    if not state["table_ready"]:
        return jsonify({"ok": False, "error": state["error"] or "Veritabanı tablosu hazır değil."}), 500

    body = request.get_json(silent=True) or {}
    email = (body.get("email") or "").strip().lower()
    password = body.get("password") or ""

    if not email or not password:
        return jsonify({"ok": False, "error": "E-posta ve şifre alanları zorunludur."}), 400

    sb_url, sb_headers = _sb_creds()
    res = requests.get(
        f"{sb_url}/rest/v1/admin_users",
        headers=sb_headers,
        params={"email": f"eq.{email}", "select": "*", "limit": "1"},
        timeout=10,
    )

    if res.status_code != 200:
        return jsonify({"ok": False, "error": "Giriş sorgusu sırasında hata oluştu."}), 500

    rows = res.json() or []
    if not rows or not check_password_hash(rows[0].get("password_hash", ""), password):
        return jsonify({"ok": False, "error": "E-posta adresi veya şifre hatalı."}), 401

    user = rows[0]
    session.permanent = True
    session["admin_user"] = {
        "id": user.get("id"),
        "full_name": user.get("full_name") or "Yönetici",
        "email": user.get("email"),
        "role": user.get("role") or "admin",
    }
    return jsonify({"ok": True, "redirect": url_for("home")})


def _get_live_actor_role(sb_url, sb_headers, current_user):
    actor_id = (current_user or {}).get("id")
    fallback_role = (current_user or {}).get("role") or "admin"
    if not actor_id:
        return fallback_role
    try:
        r = requests.get(
            f"{sb_url}/rest/v1/admin_users",
            headers=sb_headers,
            params={"id": f"eq.{actor_id}", "select": "role", "limit": "1"},
            timeout=10,
        )
        if r.status_code == 200 and r.json():
            live_role = r.json()[0].get("role") or fallback_role
            if session.get("admin_user") and session["admin_user"].get("role") != live_role:
                session["admin_user"] = {**session["admin_user"], "role": live_role}
            return live_role
    except Exception:
        pass
    return fallback_role


def super_admin_required(view_func):
    @wraps(view_func)
    def wrapped(*args, **kwargs):
        if not session.get("admin_user"):
            return jsonify({"ok": False, "error": "Oturum açmanız gerekiyor."}), 401
        sb_url, sb_headers = _sb_creds()
        actor_role = _get_live_actor_role(sb_url, sb_headers, session.get("admin_user"))
        if actor_role != "super_admin":
            return jsonify({
                "ok": False,
                "error": "Bu işlem yalnızca Ana Yönetici (Super Admin) yetkisiyle yapılabilir.",
            }), 403
        return view_func(*args, **kwargs)

    return wrapped


@app.route("/api/admins", methods=["GET"])
@super_admin_required
def list_admins():
    sb_url, sb_headers = _sb_creds()
    res = requests.get(
        f"{sb_url}/rest/v1/admin_users",
        headers=sb_headers,
        params={"select": "id,full_name,email,role,created_at", "order": "created_at.asc"},
        timeout=10,
    )
    if res.status_code != 200:
        return jsonify({"ok": False, "error": "Yönetici listesi alınamadı."}), 500
    current = session.get("admin_user") or {}
    return jsonify({
        "ok": True,
        "admins": res.json() or [],
        "current_id": current.get("id"),
        "current_role": "super_admin",
    })


@app.route("/api/admins", methods=["POST"])
@super_admin_required
def create_admin():
    body = request.get_json(silent=True) or {}
    full_name = (body.get("full_name") or "").strip()
    email = (body.get("email") or "").strip().lower()
    password = body.get("password") or ""
    role = body.get("role") if body.get("role") in ("admin", "super_admin") else "admin"

    sb_url, sb_headers = _sb_creds()

    if len(full_name) < 2:
        return jsonify({"ok": False, "error": "Ad Soyad en az 2 karakter olmalıdır."}), 400
    if not EMAIL_REGEX.match(email):
        return jsonify({"ok": False, "error": "Geçerli bir e-posta adresi girin."}), 400
    if len(password) < 6:
        return jsonify({"ok": False, "error": "Şifre en az 6 karakter olmalıdır."}), 400
    exists_res = requests.get(
        f"{sb_url}/rest/v1/admin_users",
        headers=sb_headers,
        params={"email": f"eq.{email}", "select": "id", "limit": "1"},
        timeout=10,
    )
    if exists_res.status_code == 200 and exists_res.json():
        return jsonify({"ok": False, "error": "Bu e-posta adresiyle kayıtlı bir yönetici zaten mevcut."}), 409

    res = requests.post(
        f"{sb_url}/rest/v1/admin_users",
        headers={
            **sb_headers,
            "Content-Type": "application/json",
            "Prefer": "return=representation",
        },
        json={
            "full_name": full_name,
            "email": email,
            "password_hash": generate_password_hash(password),
            "role": role,
        },
        timeout=10,
    )
    if res.status_code not in (200, 201):
        return jsonify({"ok": False, "error": f"Hesap eklenemedi: {res.text}"}), 500

    created = (res.json() or [{}])[0]
    created.pop("password_hash", None)
    return jsonify({"ok": True, "admin": created})


@app.route("/api/admins/<int:admin_id>", methods=["DELETE"])
@super_admin_required
def delete_admin(admin_id):
    current = session.get("admin_user") or {}
    if current.get("id") == admin_id:
        return jsonify({"ok": False, "error": "Kendi aktif yönetici hesabınızı silemezsiniz."}), 400

    sb_url, sb_headers = _sb_creds()
    target_res = requests.get(
        f"{sb_url}/rest/v1/admin_users",
        headers=sb_headers,
        params={"id": f"eq.{admin_id}", "select": "id,role", "limit": "1"},
        timeout=10,
    )
    if target_res.status_code != 200 or not target_res.json():
        return jsonify({"ok": False, "error": "Silinecek yönetici hesabı bulunamadı."}), 404

    res = requests.delete(
        f"{sb_url}/rest/v1/admin_users",
        headers=sb_headers,
        params={"id": f"eq.{admin_id}"},
        timeout=10,
    )
    if res.status_code in (200, 204):
        return jsonify({"ok": True})
    return jsonify({"ok": False, "error": "Yönetici silinemedi."}), 500


@app.route("/")
@login_required
def home():
    return render_template("index.html", current_user=session.get("admin_user"))


@app.route("/dashboard")
@login_required
def dashboard():
    return render_template("index.html", current_user=session.get("admin_user"))


@app.route("/3d")
@login_required
def model_3d():
    model_url = (os.getenv("MODEL_3D_URL") or "").strip() or url_for(
        "static", filename="models/kampus_dijital_ikiz_web.glb"
    )
    embed = request.args.get("embed") == "1"
    return render_template(
        "model3d.html",
        model_url=model_url,
        embed=embed,
        current_user=session.get("admin_user"),
    )

@app.after_request
def add_glb_cache_headers(response):
    if request.path.endswith(".glb"):
        response.headers["Content-Type"] = "model/gltf-binary"
        response.headers["Cache-Control"] = "public, max-age=86400"
    return response

# 📡 CANLI DATA
@app.route("/api/live")
@login_required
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
@login_required
def events():
    r = requests.get(
        f"{SUPABASE_URL}/rest/v1/notification_logs?select=*&order=created_at.desc&limit=30",
        headers=headers
    )

    return jsonify(r.json())



@app.route("/api/light/on", methods=["POST"])
@login_required
def light_on():
    global light_state

    light_state = True

    publish.single(
        MQTT_TOPIC,
        "ON",
        hostname=MQTT_BROKER
    )
    try:
        actor = (session.get("admin_user") or {}).get("full_name", "Yönetici")
        save_event("control", f"LAB 1 aydınlatması uzaktan AÇILDI ({actor})")
    except Exception:
        pass

    return {
        "status": "ok",
        "light": light_state
    }


@app.route("/api/light/off", methods=["POST"])
@login_required
def light_off():
    global light_state

    light_state = False

    publish.single(
        MQTT_TOPIC,
        "OFF",
        hostname=MQTT_BROKER
    )
    try:
        actor = (session.get("admin_user") or {}).get("full_name", "Yönetici")
        save_event("control", f"LAB 1 aydınlatması uzaktan KAPATILDI ({actor})")
    except Exception:
        pass

    return {
        "status": "ok",
        "light": light_state
    }

@app.route("/api/light/status")
@login_required
def light_status():
    return {
        "light": light_state
    }

# 📊 GEÇMİŞ
@app.route("/api/history")
@login_required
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
@login_required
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
@login_required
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