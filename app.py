import requests
from flask import Flask, Response, jsonify, redirect, render_template, request, session, url_for
from flask_cors import CORS
from functools import wraps
from werkzeug.security import check_password_hash, generate_password_hash
import csv
import io
import math
import os
import re
import mimetypes
import threading
from dotenv import load_dotenv

mimetypes.add_type("model/gltf-binary", ".glb")
import json
import paho.mqtt.publish as publish
from datetime import datetime, timedelta, timezone

print("🚀 APP.PY BAŞLADI", flush=True)

LIGHT_THRESHOLD = 500
GAS_THRESHOLD = int(os.getenv("GAS_THRESHOLD", "2000"))

light_state = False

# 🔥 Firebase Admin
try:
    import firebase_admin
    from firebase_admin import credentials, messaging
except ImportError:
    firebase_admin = None
    credentials = None
    messaging = None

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

# 🌍 ENV
SUPABASE_URL = (os.getenv("SUPABASE_URL") or "").rstrip("/")
SUPABASE_KEY = os.getenv("SUPABASE_KEY") or ""
FIREBASE_PUSH_ENABLED = os.getenv("FIREBASE_PUSH_ENABLED", "true").strip().lower() not in (
    "0",
    "false",
    "no",
    "off",
)

FIREBASE_READY = False
FIREBASE_INIT_ERROR = None
_firebase_lock = threading.Lock()


def _ensure_firebase_ready():
    """Firebase Admin SDK'yı FIREBASE_CREDENTIALS ENV veya dosya yolundan güvenli şekilde başlatır."""
    global FIREBASE_READY, FIREBASE_INIT_ERROR

    if not FIREBASE_PUSH_ENABLED:
        FIREBASE_INIT_ERROR = "FIREBASE_PUSH_ENABLED=false"
        return False

    if firebase_admin is None or credentials is None or messaging is None:
        FIREBASE_READY = False
        FIREBASE_INIT_ERROR = "firebase-admin paketi kurulu değil."
        return False

    if firebase_admin._apps:
        FIREBASE_READY = True
        FIREBASE_INIT_ERROR = None
        return True

    with _firebase_lock:
        if firebase_admin._apps:
            FIREBASE_READY = True
            FIREBASE_INIT_ERROR = None
            return True

        try:
            raw_creds = (os.getenv("FIREBASE_CREDENTIALS") or "").strip()
            cred_path = (
                os.getenv("FIREBASE_CREDENTIALS_PATH")
                or os.getenv("GOOGLE_APPLICATION_CREDENTIALS")
                or ""
            ).strip()

            cred = None
            if raw_creds:
                cred_json = json.loads(raw_creds)
                if isinstance(cred_json.get("private_key"), str):
                    cred_json["private_key"] = cred_json["private_key"].replace("\\n", "\n")
                cred = credentials.Certificate(cred_json)
            elif cred_path and os.path.isfile(cred_path):
                cred = credentials.Certificate(cred_path)
            else:
                FIREBASE_READY = False
                FIREBASE_INIT_ERROR = "FIREBASE_CREDENTIALS ortam değişkeni tanımlı değil."
                print(f"⚠️ {FIREBASE_INIT_ERROR}", flush=True)
                return False

            firebase_admin.initialize_app(cred)
            FIREBASE_READY = True
            FIREBASE_INIT_ERROR = None
            print("✅ Firebase Admin SDK başlatıldı.", flush=True)
            return True
        except Exception as e:
            FIREBASE_READY = False
            FIREBASE_INIT_ERROR = str(e)
            print(f"❌ Firebase Admin init hatası: {e}", flush=True)
            return False


_ensure_firebase_ready()

# 🧠 Oda bazlı alarm durumu & eşzamanlılık kilidi
_alert_lock = threading.Lock()
_room_alert_state = {}


def _get_room_state(room_code):
    code = _normalize_room_code(room_code)
    st = _room_alert_state.get(code)
    if st is None:
        st = {
            "gas_alert": False,
            "flame_alert": False,
            "light_alert": False,
            "last_motion_time": datetime.now(),
        }
        _room_alert_state[code] = st
    return st


headers = {
    "apikey": SUPABASE_KEY,
    "Authorization": f"Bearer {SUPABASE_KEY}",
}


def _delete_stale_fcm_token(token):
    if not token or not SUPABASE_URL or not SUPABASE_KEY:
        return
    try:
        requests.delete(
            f"{SUPABASE_URL}/rest/v1/fcm_tokens",
            headers=headers,
            params={"token": f"eq.{token}"},
            timeout=8,
        )
        print("🧹 Geçersiz FCM token silindi.", flush=True)
    except Exception as e:
        print(f"⚠️ Geçersiz token silinemedi: {e}", flush=True)


# 📲 PUSH
def send_push(title, body, data=None):
    if not FIREBASE_PUSH_ENABLED:
        print("ℹ️ Push devre dışı (FIREBASE_PUSH_ENABLED=false)", flush=True)
        return {"ok": False, "sent": 0, "failed": 0, "total": 0, "reason": "disabled"}

    if not _ensure_firebase_ready():
        print(f"⚠️ Push gönderilemedi: {FIREBASE_INIT_ERROR}", flush=True)
        return {
            "ok": False,
            "sent": 0,
            "failed": 0,
            "total": 0,
            "reason": FIREBASE_INIT_ERROR or "firebase_not_ready",
        }

    try:
        r = requests.get(
            f"{SUPABASE_URL}/rest/v1/fcm_tokens",
            headers=headers,
            params={"select": "token"},
            timeout=10,
        )
        if r.status_code != 200:
            print(f"❌ Token çekme hatası ({r.status_code}): {r.text}", flush=True)
            return {
                "ok": False,
                "sent": 0,
                "failed": 0,
                "total": 0,
                "reason": f"supabase_http_{r.status_code}",
            }

        rows = r.json() if isinstance(r.json(), list) else []
        unique_tokens = []
        seen = set()
        for row in rows:
            t = (row.get("token") or "").strip() if isinstance(row, dict) else ""
            if t and t not in seen:
                seen.add(t)
                unique_tokens.append(t)

        print(f"🚀 PUSH DENENİYOR: '{title}' | Benzersiz token sayısı: {len(unique_tokens)}", flush=True)

        str_data = {str(k): str(v) for k, v in (data or {}).items() if v is not None}
        sent = 0
        failed = 0
        errors = []

        for token in unique_tokens:
            try:
                message = messaging.Message(
                    notification=messaging.Notification(
                        title=title,
                        body=body,
                    ),
                    data=str_data,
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
                sent += 1
                print(f"✅ Push gönderildi: {response}", flush=True)

            except messaging.UnregisteredError as e:
                failed += 1
                errors.append(f"unregistered: {e}")
                print(f"❌ Kayıtsız FCM token (siliniyor): {e}", flush=True)
                _delete_stale_fcm_token(token)
            except messaging.SenderIdMismatchError as e:
                failed += 1
                errors.append(f"sender_id_mismatch: {e}")
                print(f"❌ FCM proje/sender uyuşmazlığı (token siliniyor): {e}", flush=True)
                _delete_stale_fcm_token(token)
            except Exception as e:
                failed += 1
                err_txt = str(e)
                errors.append(err_txt)
                print(f"❌ Push hatası: {err_txt}", flush=True)
                if "Requested entity was not found" in err_txt or "not a valid FCM registration token" in err_txt:
                    _delete_stale_fcm_token(token)

        return {
            "ok": sent > 0,
            "sent": sent,
            "failed": failed,
            "total": len(unique_tokens),
            "errors": errors[:5],
        }

    except Exception as e:
        print(f"❌ Token çekme hatası: {e}", flush=True)
        return {"ok": False, "sent": 0, "failed": 0, "total": 0, "reason": str(e)}

ROOM_ALIASES = {"lab1": "oda_06", "lab_1": "oda_06"}
_room_cache = {}
_room_cache_ts = 0.0


def _normalize_room_code(raw_code):
    code = str(raw_code or "oda_06").strip().lower()
    return ROOM_ALIASES.get(code, code or "oda_06")


def _get_room_id(room_code="oda_06"):
    """Verilen oda kodunun rooms.id karşılığını önbellekli olarak döndürür (migration öncesi None)."""
    global _room_cache_ts
    sb_url, sb_headers = _sb_creds()
    if not sb_url or not sb_headers.get("apikey"):
        return None

    code = _normalize_room_code(room_code)
    now_ts = datetime.utcnow().timestamp()
    if not _room_cache or (now_ts - _room_cache_ts) > 120:
        try:
            r = requests.get(
                f"{sb_url}/rest/v1/rooms",
                headers=sb_headers,
                params={"select": "id,room_code,name"},
                timeout=8,
            )
            if r.status_code == 200 and isinstance(r.json(), list):
                _room_cache.clear()
                for row in r.json():
                    rc = str(row.get("room_code") or "").strip().lower()
                    if rc:
                        _room_cache[rc] = row
                _room_cache_ts = now_ts
        except Exception:
            return None

    rec = _room_cache.get(code)
    return rec.get("id") if rec else None


def _get_room_meta(room_code="oda_06"):
    _get_room_id(room_code)
    return _room_cache.get(_normalize_room_code(room_code))


# 📲 TOKEN KAYDET
@app.route("/api/token", methods=["POST"])
def save_token():
    data = request.get_json(silent=True) or {}
    token = (data.get("token") or "").strip()

    if not token:
        return jsonify({"status": "ignored", "error": "token eksik"}), 400

    admin_id = (session.get("admin_user") or {}).get("id")
    json_headers = {
        **headers,
        "Content-Type": "application/json",
        "Prefer": "return=minimal",
    }

    try:
        existing_res = requests.get(
            f"{SUPABASE_URL}/rest/v1/fcm_tokens",
            headers=headers,
            params={"token": f"eq.{token}", "select": "id,admin_id", "limit": "1"},
            timeout=10,
        )
        existing_rows = existing_res.json() if existing_res.status_code == 200 else []
        if isinstance(existing_rows, list) and existing_rows:
            if admin_id is not None and existing_rows[0].get("admin_id") != admin_id:
                requests.patch(
                    f"{SUPABASE_URL}/rest/v1/fcm_tokens",
                    headers=json_headers,
                    params={"token": f"eq.{token}"},
                    json={"admin_id": admin_id},
                    timeout=10,
                )
            return {"status": "ok", "updated": True}

        payload = {"token": token}
        if admin_id is not None:
            payload["admin_id"] = admin_id

        res = requests.post(
            f"{SUPABASE_URL}/rest/v1/fcm_tokens",
            headers=json_headers,
            json=payload,
            timeout=10,
        )
        # Migration öncesi admin_id sütunu yoksa geriye dönük güvenli kayıt
        if res.status_code >= 400 and "admin_id" in payload:
            res = requests.post(
                f"{SUPABASE_URL}/rest/v1/fcm_tokens",
                headers=json_headers,
                json={"token": token},
                timeout=10,
            )
        if res.status_code >= 400:
            print(f"❌ FCM token kayıt hatası ({res.status_code}): {res.text}", flush=True)
            return jsonify({"status": "error", "detail": res.text}), 500
    except Exception as e:
        print(f"❌ FCM token kayıt istisnası: {e}", flush=True)
        return jsonify({"status": "error", "detail": str(e)}), 500

    return {"status": "ok", "created": True}


def save_event(event_type, message, value=None, room_code="oda_06", admin_id=None):
    base_payload = {
        "type": event_type,
        "message": message,
        "sensor_value": value,
    }
    enriched_payload = dict(base_payload)

    room_id = _get_room_id(room_code)
    if room_id is not None:
        enriched_payload["room_id"] = room_id

    if admin_id is None:
        try:
            admin_id = (session.get("admin_user") or {}).get("id")
        except RuntimeError:
            admin_id = None
    if admin_id is not None:
        enriched_payload["admin_id"] = admin_id

    post_headers = {
        **headers,
        "Content-Type": "application/json",
        "Prefer": "return=minimal",
    }
    try:
        res = requests.post(
            f"{SUPABASE_URL}/rest/v1/notification_logs",
            headers=post_headers,
            json=enriched_payload,
            timeout=10,
        )
        if res.status_code >= 400 and enriched_payload != base_payload:
            res = requests.post(
                f"{SUPABASE_URL}/rest/v1/notification_logs",
                headers=post_headers,
                json=base_payload,
                timeout=10,
            )
        if res.status_code >= 400:
            print(f"❌ notification_logs kayıt hatası ({res.status_code}): {res.text}", flush=True)
            return False
        print(f"📝 Sistem günlüğüne yazıldı: type={event_type}, value={value}, room={room_code}", flush=True)
        return True
    except Exception as e:
        print(f"❌ notification_logs istisnası: {e}", flush=True)
        return False


def _recently_logged(event_type, room_code="oda_06", cooldown_seconds=15):
    """Aynı oda ve olay tipi için çoklu worker / eşzamanlı istek kaynaklı mükerrer kaydı önler."""
    try:
        params = {
            "select": "id,created_at",
            "type": f"eq.{event_type}",
            "order": "created_at.desc",
            "limit": "1",
        }
        room_id = _get_room_id(room_code)
        if room_id is not None:
            params["room_id"] = f"eq.{room_id}"

        res = requests.get(
            f"{SUPABASE_URL}/rest/v1/notification_logs",
            headers=headers,
            params=params,
            timeout=6,
        )
        if res.status_code != 200:
            return False
        rows = res.json()
        if not isinstance(rows, list) or not rows:
            return False

        raw_ts = str(rows[0].get("created_at") or "").strip().replace("Z", "+00:00")
        if not raw_ts:
            return False
        dt = datetime.fromisoformat(raw_ts)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        age = (datetime.now(timezone.utc) - dt.astimezone(timezone.utc)).total_seconds()
        return 0 <= age < cooldown_seconds
    except Exception:
        return False


def _to_float(val, default=0.0):
    try:
        return float(val) if val is not None else default
    except (TypeError, ValueError):
        return default


# 🧠 AKILLI KONTROL
def check_and_notify(sensor, room_code="oda_06"):
    if not isinstance(sensor, dict) or not sensor:
        return []

    code = _normalize_room_code(room_code)
    room_meta = _get_room_meta(code) or {}
    room_label = room_meta.get("name") or ("LAB 1" if code == "oda_06" else code.upper())

    gas = _to_float(sensor.get("gas"), 0.0)
    gas_alarm = bool(sensor.get("gas_alarm"))
    flame = bool(sensor.get("flame_detected"))
    motion = bool(sensor.get("motion_detected"))
    light_value = _to_float(sensor.get("light_value"), 0.0)
    has_light_flag = "light_detected" in sensor and sensor.get("light_detected") is not None
    light_detected = bool(sensor.get("light_detected")) if has_light_flag else (light_value > LIGHT_THRESHOLD)

    triggered = []
    now = datetime.now()

    with _alert_lock:
        state = _get_room_state(code)

        # 🚨 GAZ (hem dijital gas_alarm pini hem analog gas > GAS_THRESHOLD kontrolü)
        is_gas_danger = gas_alarm or (gas > GAS_THRESHOLD)
        if is_gas_danger:
            if not state["gas_alert"]:
                if not _recently_logged("gas", code, cooldown_seconds=15):
                    gas_val = int(round(gas))
                    log_msg = (
                        f"{room_label}: Gaz seviyesi kritik"
                        if gas > GAS_THRESHOLD
                        else f"{room_label}: Gaz alarmı algılandı"
                    )
                    push_body = (
                        f"{room_label} gaz tehlikesi! Değer: {gas_val}"
                        if gas_val > 0
                        else f"{room_label} gaz sensörü alarmı tetiklendi! Acil kontrol gerekli."
                    )
                    save_event("gas", log_msg, gas_val, room_code=code)
                    send_push(
                        "🚨 Gaz Tehlikesi!",
                        push_body,
                        data={"type": "gas", "room_code": code, "value": gas_val},
                    )
                    triggered.append("gas")
                state["gas_alert"] = True
        else:
            state["gas_alert"] = False

        # 🚶 HAREKET
        if motion:
            state["last_motion_time"] = now

        # 🔥 ALEV
        if flame:
            if not state["flame_alert"]:
                if not _recently_logged("flame", code, cooldown_seconds=15):
                    flame_val = sensor.get("flame_value")
                    save_event(
                        "flame",
                        f"{room_label}: Alev algılandı",
                        flame_val if flame_val is not None else None,
                        room_code=code,
                    )
                    send_push(
                        "🔥 Alev Algılandı!",
                        f"{room_label} sınıfında alev algılandı! Acil kontrol gerekli!",
                        data={"type": "flame", "room_code": code},
                    )
                    triggered.append("flame")
                state["flame_alert"] = True
        else:
            state["flame_alert"] = False

        # 💡 IŞIK KONTROLÜ
        inactive = (now - state["last_motion_time"]) > timedelta(minutes=1)
        if inactive and light_detected:
            if not state["light_alert"]:
                if not _recently_logged("light", code, cooldown_seconds=120):
                    save_event("light", f"{room_label}: Işık açık kaldı", room_code=code)
                    send_push(
                        "💡 Işıklar Açık Kalmış",
                        f"{room_label} sınıfında uzun süredir hareket yok ancak ışıklar açık görünüyor.",
                        data={"type": "light", "room_code": code},
                    )
                    print(f"💡 {room_label} ışık uyarısı gönderildi", flush=True)
                    triggered.append("light")
                state["light_alert"] = True
        else:
            state["light_alert"] = False

    return triggered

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

# 📡 CANLI DATA (Varsayılan: LAB 1 / oda_06 — ?room=oda_07 ile çoklu sınıf destekli)
@app.route("/api/live")
@login_required
def live():
    room_code = _normalize_room_code(request.args.get("room", "oda_06"))
    params = {"select": "*", "order": "created_at.desc", "limit": "1"}
    room_id = _get_room_id(room_code)
    if room_id is not None:
        params["room_id"] = f"eq.{room_id}"

    r = requests.get(
        f"{SUPABASE_URL}/rest/v1/sensor_data",
        headers=headers,
        params=params,
        timeout=10,
    )
    print("🌐 LIVE ÇAĞRILDI", flush=True)

    data = r.json() if r.status_code == 200 else []
    # Migration öncesi room_id sütunu yoksa filtresiz fallback
    if r.status_code >= 400 and "room_id" in params:
        params.pop("room_id", None)
        r = requests.get(f"{SUPABASE_URL}/rest/v1/sensor_data", headers=headers, params=params, timeout=10)
        data = r.json() if r.status_code == 200 else []

    if not data:
        return jsonify({})

    sensor = data[0]

    # 🔥 AKILLI BİLDİRİM
    check_and_notify(sensor, room_code=room_code)

    return jsonify(sensor)


@app.route("/api/internal/sensor-alert", methods=["POST"])
def internal_sensor_alert():
    """MQTT subscriber tarafından yeni sensör verisi geldiğinde (uygulama kapalıyken bile) çağrılır."""
    expected_key = (os.getenv("INTERNAL_ALERT_KEY") or SUPABASE_KEY or "").strip()
    provided_key = (request.headers.get("X-Internal-Key") or "").strip()
    if not expected_key or provided_key != expected_key:
        return jsonify({"ok": False, "error": "Yetkisiz istek."}), 401

    body = request.get_json(silent=True) or {}
    sensor = body.get("sensor") if isinstance(body.get("sensor"), dict) else body
    room_code = _normalize_room_code(body.get("room_code") or "oda_06")
    triggered = check_and_notify(sensor, room_code=room_code)
    return jsonify({"ok": True, "room_code": room_code, "triggered": triggered})


@app.route("/api/notifications/status", methods=["GET"])
@login_required
def notifications_status():
    ready = _ensure_firebase_ready()
    token_count = 0
    try:
        r = requests.get(
            f"{SUPABASE_URL}/rest/v1/fcm_tokens",
            headers=headers,
            params={"select": "token"},
            timeout=8,
        )
        if r.status_code == 200 and isinstance(r.json(), list):
            token_count = len({(row.get("token") or "").strip() for row in r.json() if row.get("token")})
    except Exception:
        pass
    return jsonify({
        "ok": True,
        "push_enabled": FIREBASE_PUSH_ENABLED,
        "firebase_ready": ready,
        "firebase_error": FIREBASE_INIT_ERROR,
        "registered_tokens": token_count,
        "gas_threshold": GAS_THRESHOLD,
    })


@app.route("/api/notifications/test", methods=["POST"])
@login_required
def notifications_test():
    body = request.get_json(silent=True) or {}
    title = (body.get("title") or "🔔 TwinSense Test Bildirimi").strip()
    message = (body.get("body") or "Push bildirim sistemi aktif ve çalışıyor.").strip()
    result = send_push(title, message, data={"type": "test", "room_code": "oda_06"})
    return jsonify(result), (200 if result.get("ok") else 500)


@app.route("/api/events")
@login_required
def events():
    params = {"select": "*", "order": "created_at.desc", "limit": "30"}
    room_param = request.args.get("room")
    if room_param:
        rid = _get_room_id(room_param)
        if rid is not None:
            params["room_id"] = f"eq.{rid}"

    r = requests.get(
        f"{SUPABASE_URL}/rest/v1/notification_logs",
        headers=headers,
        params=params,
        timeout=10,
    )
    return jsonify(r.json() if r.status_code == 200 else [])


def _publish_room_light(action, room_code="oda_06"):
    code = _normalize_room_code(room_code)
    cmd = "ON" if action == "on" else "OFF"
    relay_topic = f"dijitalikiz/{code}/led"
    publish.single(relay_topic, cmd, hostname=MQTT_BROKER)
    # LAB 1 (oda_06) için eski ESP32 yazılımıyla geriye dönük uyumluluk
    if code == "oda_06" and relay_topic != MQTT_TOPIC:
        publish.single(MQTT_TOPIC, cmd, hostname=MQTT_BROKER)

    # İlişkisel tablolardaki röle & aydınlatma cihaz durumunu senkronla (varsa)
    room_id = _get_room_id(code)
    if room_id is not None:
        sb_url, sb_headers = _sb_creds()
        patch_headers = {**sb_headers, "Content-Type": "application/json", "Prefer": "return=minimal"}
        try:
            requests.patch(
                f"{sb_url}/rest/v1/sensor_nodes",
                headers=patch_headers,
                params={"room_id": f"eq.{room_id}"},
                json={"relay_status": action},
                timeout=6,
            )
            requests.patch(
                f"{sb_url}/rest/v1/room_devices",
                headers=patch_headers,
                params={"room_id": f"eq.{room_id}", "device_category": "eq.lighting"},
                json={"status": action},
                timeout=6,
            )
        except Exception:
            pass


@app.route("/api/light/on", methods=["POST"])
@login_required
def light_on():
    global light_state

    body = request.get_json(silent=True) or {}
    room_code = _normalize_room_code(body.get("room_code") or "oda_06")
    light_state = True

    _publish_room_light("on", room_code)
    try:
        user = session.get("admin_user") or {}
        actor = user.get("full_name", "Yönetici")
        room_meta = _get_room_meta(room_code) or {}
        room_label = room_meta.get("name") or room_code.upper()
        save_event(
            "control",
            f"{room_label} aydınlatması uzaktan AÇILDI ({actor})",
            room_code=room_code,
            admin_id=user.get("id"),
        )
    except Exception:
        pass

    return {
        "status": "ok",
        "room_code": room_code,
        "light": light_state,
    }


@app.route("/api/light/off", methods=["POST"])
@login_required
def light_off():
    global light_state

    body = request.get_json(silent=True) or {}
    room_code = _normalize_room_code(body.get("room_code") or "oda_06")
    light_state = False

    _publish_room_light("off", room_code)
    try:
        user = session.get("admin_user") or {}
        actor = user.get("full_name", "Yönetici")
        room_meta = _get_room_meta(room_code) or {}
        room_label = room_meta.get("name") or room_code.upper()
        save_event(
            "control",
            f"{room_label} aydınlatması uzaktan KAPATILDI ({actor})",
            room_code=room_code,
            admin_id=user.get("id"),
        )
    except Exception:
        pass

    return {
        "status": "ok",
        "room_code": room_code,
        "light": light_state,
    }


@app.route("/api/light/status")
@login_required
def light_status():
    return {
        "light": light_state
    }


# 📊 GEÇMİŞ (Varsayılan: LAB 1 / oda_06)
@app.route("/api/history")
@login_required
def history():
    room_code = _normalize_room_code(request.args.get("room", "oda_06"))
    params = {"select": "*", "order": "id.asc", "limit": "30"}
    room_id = _get_room_id(room_code)
    if room_id is not None:
        params["room_id"] = f"eq.{room_id}"

    r = requests.get(
        f"{SUPABASE_URL}/rest/v1/sensor_data",
        headers=headers,
        params=params,
        timeout=10,
    )
    if r.status_code >= 400 and "room_id" in params:
        params.pop("room_id", None)
        r = requests.get(f"{SUPABASE_URL}/rest/v1/sensor_data", headers=headers, params=params, timeout=10)
    return jsonify(r.json() if r.status_code == 200 else [])


# 🏫 4. KAT ODALARI, ESP32 DEVRELERİ VE CİHAZ ENERJİ TÜKETİMİ UÇ NOKTALARI
@app.route("/api/rooms", methods=["GET"])
@login_required
def api_rooms():
    sb_url, sb_headers = _sb_creds()
    try:
        res = requests.get(
            f"{sb_url}/rest/v1/rooms",
            headers=sb_headers,
            params={
                "select": "id,room_code,name,floor,room_type,rated_power_w,has_hardware,sensor_nodes(id,device_code,mqtt_topic,relay_topic,relay_status,is_online,last_seen_at),room_devices(id,device_name,device_category,rated_power_w,status,is_controllable)",
                "order": "room_code.asc",
            },
            timeout=12,
        )
        if res.status_code != 200:
            return jsonify({"ok": False, "error": "rooms tablosu henüz hazır değil.", "rooms": []}), 200
        return jsonify({"ok": True, "rooms": res.json() or []})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@app.route("/api/rooms/<room_code>/energy", methods=["GET"])
@login_required
def api_room_energy(room_code):
    code = _normalize_room_code(room_code)
    sb_url, sb_headers = _sb_creds()
    try:
        res = requests.get(
            f"{sb_url}/rest/v1/rooms",
            headers=sb_headers,
            params={
                "room_code": f"eq.{code}",
                "select": "id,room_code,name,floor,room_type,has_hardware,room_devices(id,device_name,device_category,rated_power_w,status,device_energy_log(log_date,active_hours,energy_kwh,waste_kwh,co2_kg,is_simulated))",
                "limit": "1",
            },
            timeout=12,
        )
        if res.status_code != 200 or not res.json():
            return jsonify({"ok": False, "error": "Oda bulunamadı veya migration çalıştırılmadı."}), 404
        room = res.json()[0]
        devices = room.get("room_devices") or []
        total_kwh = 0.0
        total_waste_kwh = 0.0
        total_co2_kg = 0.0
        for d in devices:
            logs = sorted(d.get("device_energy_log") or [], key=lambda x: x.get("log_date") or "")
            d["device_energy_log"] = logs
            d_kwh = sum(float(x.get("energy_kwh") or 0) for x in logs)
            d_waste = sum(float(x.get("waste_kwh") or 0) for x in logs)
            d_co2 = sum(float(x.get("co2_kg") or 0) for x in logs)
            d["total_kwh"] = round(d_kwh, 3)
            d["total_co2_kg"] = round(d_co2, 3)
            total_kwh += d_kwh
            total_waste_kwh += d_waste
            total_co2_kg += d_co2

        return jsonify({
            "ok": True,
            "room": {
                "id": room.get("id"),
                "room_code": room.get("room_code"),
                "name": room.get("name"),
                "floor": room.get("floor"),
                "room_type": room.get("room_type"),
                "has_hardware": room.get("has_hardware"),
            },
            "summary": {
                "total_kwh": round(total_kwh, 3),
                "total_waste_kwh": round(total_waste_kwh, 3),
                "total_co2_kg": round(total_co2_kg, 3),
            },
            "devices": devices,
        })
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500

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
        patch_body = {
            "bridge_active": new_state,
            "updated_at": datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        admin_id = (session.get("admin_user") or {}).get("id")
        if admin_id is not None:
            patch_body["updated_by_admin_id"] = admin_id

        res = requests.patch(
            f"{sb_url}/rest/v1/system_settings?id=eq.1",
            headers=sb_headers,
            json=patch_body,
            timeout=10
        )
        # Migration öncesi yeni sütunlar yoksa geriye dönük güvenli güncelleme
        if res.status_code >= 400:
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

# 🌱 KARBON AYAK İZİ VE ENERJİ ANALİTİĞİ (KAPSAM 2 — ETKB ULUSAL ŞEBEKE FAKTÖRÜ)
GRID_VOLTAGE_V = 220.0
POWER_FACTOR = 0.95
TR_EMISSION_FACTOR_KG_PER_KWH = 0.442  # ETKB Türkiye Elektrik Şebekesi Emisyon Faktörü (kg CO2e / kWh)
TREE_ANNUAL_CO2_KG = 22.0              # 1 yetişkin ağacın yıllık ortalama CO2 emilimi (kg / yıl)
ELECTRICITY_TARIFF_TL_PER_KWH = 4.20   # Referans birim elektrik bedeli (TL / kWh)
MAX_SAMPLE_GAP_SECONDS = 300.0         # >5 dk veri boşlukları (köprü/cihaz kapalı) entegrasyona katılmaz
DEFAULT_SAMPLE_SECONDS = 3.0           # ESP32 örnekleme periyodu (3 sn)


def _parse_sensor_dt(raw):
    if not raw:
        return None
    s = str(raw).strip().replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is not None:
            dt = dt.replace(tzinfo=None)
        return dt
    except Exception:
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
            try:
                return datetime.strptime(s[:19], fmt)
            except Exception:
                continue
    return None


def _fetch_carbon_rows(range_key):
    sb_url, sb_headers = _sb_creds()
    if not sb_url or not sb_headers.get("apikey"):
        return []

    now_tr = datetime.utcnow() + timedelta(hours=3)
    delta_map = {
        "24h": timedelta(hours=24),
        "7d": timedelta(days=7),
        "15d": timedelta(days=15),
    }
    params = {
        "select": "id,created_at,current,motion_detected,light_detected,light_value",
        "order": "created_at.desc",
        "limit": "5000",
    }
    if range_key in delta_map:
        cutoff = (now_tr - delta_map[range_key]).strftime("%Y-%m-%dT%H:%M:%S")
        params["created_at"] = f"gte.{cutoff}"

    res = requests.get(
        f"{sb_url}/rest/v1/sensor_data",
        headers=sb_headers,
        params=params,
        timeout=15,
    )
    if res.status_code != 200:
        return []
    rows = res.json() or []
    return rows if isinstance(rows, list) else []


def _compute_carbon_analytics(rows, range_key="7d"):
    parsed = []
    for r in rows:
        dt = _parse_sensor_dt(r.get("created_at"))
        if dt is not None:
            parsed.append((dt, r))

    parsed.sort(key=lambda x: x[0])

    total_kwh = 0.0
    waste_kwh = 0.0
    active_kwh = 0.0
    total_sec = 0.0
    waste_sec = 0.0
    weighted_power_sum = 0.0
    consuming_sec = 0.0

    detailed_slices = []
    unique_days = {dt.strftime("%Y-%m-%d") for dt, _ in parsed}
    hourly_mode = (range_key == "24h") or (len(unique_days) <= 1)

    buckets = {}

    for idx, (dt, r) in enumerate(parsed):
        if idx > 0:
            gap = (dt - parsed[idx - 1][0]).total_seconds()
            dt_sec = gap if 0 < gap <= MAX_SAMPLE_GAP_SECONDS else DEFAULT_SAMPLE_SECONDS
        else:
            dt_sec = DEFAULT_SAMPLE_SECONDS

        try:
            current_a = max(0.0, float(r.get("current") or 0.0))
        except (TypeError, ValueError):
            current_a = 0.0

        motion = bool(r.get("motion_detected"))
        light_on = bool(r.get("light_detected"))
        power_w = GRID_VOLTAGE_V * current_a * POWER_FACTOR
        slice_kwh = (power_w / 1000.0) * (dt_sec / 3600.0)
        slice_co2_kg = slice_kwh * TR_EMISSION_FACTOR_KG_PER_KWH

        is_consuming = (current_a > 0.05) or light_on
        is_waste = (not motion) and is_consuming

        total_kwh += slice_kwh
        total_sec += dt_sec
        if is_consuming:
            weighted_power_sum += power_w * dt_sec
            consuming_sec += dt_sec

        if is_waste:
            waste_kwh += slice_kwh
            waste_sec += dt_sec
        else:
            active_kwh += slice_kwh

        b_key = dt.strftime("%H:00") if hourly_mode else dt.strftime("%d.%m")
        if b_key not in buckets:
            buckets[b_key] = {"label": b_key, "active_co2_g": 0.0, "waste_co2_g": 0.0, "energy_wh": 0.0}
        if is_waste:
            buckets[b_key]["waste_co2_g"] += slice_co2_kg * 1000.0
        else:
            buckets[b_key]["active_co2_g"] += slice_co2_kg * 1000.0
        buckets[b_key]["energy_wh"] += slice_kwh * 1000.0

        detailed_slices.append({
            "timestamp": dt.strftime("%Y-%m-%d %H:%M:%S"),
            "current_a": round(current_a, 3),
            "power_w": round(power_w, 2),
            "duration_s": round(dt_sec, 1),
            "motion": motion,
            "status": "ISRAF (Bos Sinif)" if is_waste else "VERIMLI / NORMAL",
            "energy_wh": round(slice_kwh * 1000.0, 4),
            "co2_g": round(slice_co2_kg * 1000.0, 4),
        })

    total_co2_kg = total_kwh * TR_EMISSION_FACTOR_KG_PER_KWH
    waste_co2_kg = waste_kwh * TR_EMISSION_FACTOR_KG_PER_KWH
    active_co2_kg = active_kwh * TR_EMISSION_FACTOR_KG_PER_KWH

    waste_ratio_pct = (waste_kwh / total_kwh * 100.0) if total_kwh > 0 else (
        (waste_sec / total_sec * 100.0) if total_sec > 0 else 0.0
    )

    latest_current = detailed_slices[-1]["current_a"] if detailed_slices else 0.0
    latest_power_w = detailed_slices[-1]["power_w"] if detailed_slices else 0.0
    avg_consuming_power_w = (weighted_power_sum / consuming_sec) if consuming_sec > 0 else latest_power_w

    series = [
        {
            "label": b["label"],
            "active_co2_g": round(b["active_co2_g"], 3),
            "waste_co2_g": round(b["waste_co2_g"], 3),
            "energy_wh": round(b["energy_wh"], 3),
        }
        for b in buckets.values()
    ]

    return {
        "ok": True,
        "range": range_key,
        "sample_count": len(parsed),
        "monitored_hours": round(total_sec / 3600.0, 3),
        "constants": {
            "voltage_v": GRID_VOLTAGE_V,
            "power_factor": POWER_FACTOR,
            "emission_factor_kg_per_kwh": TR_EMISSION_FACTOR_KG_PER_KWH,
            "tree_annual_co2_kg": TREE_ANNUAL_CO2_KG,
            "tariff_tl_per_kwh": ELECTRICITY_TARIFF_TL_PER_KWH,
        },
        "summary": {
            "energy_wh": round(total_kwh * 1000.0, 3),
            "energy_kwh": round(total_kwh, 6),
            "total_co2_g": round(total_co2_kg * 1000.0, 3),
            "total_co2_kg": round(total_co2_kg, 6),
            "waste_co2_g": round(waste_co2_kg * 1000.0, 3),
            "waste_co2_kg": round(waste_co2_kg, 6),
            "active_co2_g": round(active_co2_kg * 1000.0, 3),
            "waste_ratio_pct": round(waste_ratio_pct, 1),
            "latest_current_a": round(latest_current, 2),
            "latest_power_w": round(latest_power_w, 1),
            "latest_co2_rate_g_per_h": round((latest_power_w / 1000.0) * TR_EMISSION_FACTOR_KG_PER_KWH * 1000.0, 2),
            "avg_consuming_power_w": round(avg_consuming_power_w, 1),
            "cost_tl": round(total_kwh * ELECTRICITY_TARIFF_TL_PER_KWH, 4),
            "waste_cost_tl": round(waste_kwh * ELECTRICITY_TARIFF_TL_PER_KWH, 4),
            "tree_year_equiv": round(total_co2_kg / TREE_ANNUAL_CO2_KG, 5),
        },
        "series": series,
        "slices": detailed_slices,
    }


TR_DAYS_SHORT = ("Pzt", "Sal", "Çar", "Per", "Cum", "Cmt", "Paz")
TR_DAYS_FULL = ("Pazartesi", "Salı", "Çarşamba", "Perşembe", "Cuma", "Cumartesi", "Pazar")


def _mock_slot_profile(slot_dt):
    """LAB 1 (oda_06) için gerçekçi akademik ders programı ve boş sınıf israf profili üretir."""
    wd = slot_dt.weekday()  # 0=Pzt .. 6=Paz
    hm = slot_dt.hour + (0.5 if slot_dt.minute >= 30 else 0.0)
    day_seed = slot_dt.year * 372 + slot_dt.month * 31 + slot_dt.day
    wave = 0.5 + 0.5 * math.sin(day_seed * 1.17 + hm * 0.83)
    day_var = 0.90 + 0.20 * (0.5 + 0.5 * math.cos(day_seed * 0.71))

    current_a = 0.04
    motion = False
    light_on = False

    if wd < 5:
        # Hafta içi akademik ders ve laboratuvar profili
        if 8.0 <= hm < 8.5:
            # Ders öncesi erken açılan aydınlatma (sınıf henüz boş)
            current_a = (1.55 + 0.16 * wave) * day_var
            motion = False
            light_on = True
        elif 8.5 <= hm < 12.0:
            # Sabah laboratuvar dersleri (teneffüs diliminde bazı günler boş sınıf israfı)
            if hm == 10.5 and (day_seed % 2 == 0):
                current_a = (1.62 + 0.14 * wave) * day_var
                motion = False
                light_on = True
            else:
                current_a = (2.05 + 0.38 * wave) * day_var
                motion = True
                light_on = True
        elif 12.0 <= hm < 13.0:
            # Öğle arası: açık unutulan aydınlatma ve ekranlar (israf)
            if hm == 12.5 and (day_seed % 4 == 0):
                current_a = 0.05
                motion = False
                light_on = False
            else:
                current_a = (1.58 + 0.22 * wave) * day_var
                motion = False
                light_on = True
        elif 13.0 <= hm < 17.0:
            # Öğleden sonra yoğun laboratuvar uygulaması
            if hm == 15.0 and (day_seed % 3 == 0):
                current_a = (1.60 + 0.15 * wave) * day_var
                motion = False
                light_on = True
            else:
                current_a = (2.14 + 0.42 * wave) * day_var
                motion = True
                light_on = True
        elif 17.0 <= hm < 18.5:
            # Mesai bitimi açık unutulan sınıf aydınlatması
            extra_slot = (hm < 18.0) or (day_seed % 2 == 1)
            if extra_slot:
                current_a = (1.52 + 0.20 * wave) * day_var
                motion = False
                light_on = True
        elif 18.5 <= hm < 19.5 and wd in (1, 3):
            # Salı / Perşembe akşam proje çalışma grubu
            current_a = (1.88 + 0.22 * wave) * day_var
            motion = True
            light_on = True
    elif wd == 5:
        # Cumartesi: kısa proje çalışması + çıkışta açık kalan ışık
        if 10.5 <= hm < 13.5:
            current_a = (1.82 + 0.25 * wave) * day_var
            motion = True
            light_on = True
        elif 13.5 <= hm < 15.0:
            current_a = (1.48 + 0.15 * wave) * day_var
            motion = False
            light_on = True
    else:
        # Pazar: düşük bekleme yükü + kısa süreli açık unutulan aydınlatma
        if 11.0 <= hm < 12.5 and (day_seed % 2 == 0):
            current_a = (1.44 + 0.12 * wave) * day_var
            motion = False
            light_on = True

    return round(current_a, 3), motion, light_on


def _build_mock_carbon_analytics(range_key="7d"):
    """Seçilen zaman aralığı için fiziksel formüllerle tam uyumlu mock karbon ayak izi verisi üretir."""
    now_tr = datetime.utcnow() + timedelta(hours=3)
    hourly_mode = range_key == "24h"
    dt_sec = 1800.0  # 30 dakikalık dilimler

    slots = []
    if hourly_mode:
        end_hour = now_tr.replace(minute=0, second=0, microsecond=0)
        start_dt = end_hour - timedelta(hours=23)
        cur = start_dt
        while cur <= end_hour + timedelta(minutes=30):
            slots.append(cur)
            cur += timedelta(minutes=30)
    else:
        days_count = {"7d": 7, "15d": 15, "all": 30}.get(range_key, 7)
        start_day = (now_tr - timedelta(days=days_count - 1)).replace(hour=0, minute=0, second=0, microsecond=0)
        end_slot = now_tr.replace(hour=23, minute=30, second=0, microsecond=0)
        cur = start_day
        while cur <= end_slot:
            slots.append(cur)
            cur += timedelta(minutes=30)

    total_kwh = 0.0
    waste_kwh = 0.0
    active_kwh = 0.0
    total_sec = 0.0
    waste_sec = 0.0
    weighted_power_sum = 0.0
    consuming_sec = 0.0

    buckets = {}
    detailed_slices = []

    for slot_dt in slots:
        current_a, motion, light_on = _mock_slot_profile(slot_dt)
        power_w = GRID_VOLTAGE_V * current_a * POWER_FACTOR
        slice_kwh = (power_w / 1000.0) * (dt_sec / 3600.0)
        slice_co2_kg = slice_kwh * TR_EMISSION_FACTOR_KG_PER_KWH

        is_consuming = (current_a > 0.08) or light_on
        is_waste = (not motion) and is_consuming

        total_kwh += slice_kwh
        total_sec += dt_sec
        if is_consuming:
            weighted_power_sum += power_w * dt_sec
            consuming_sec += dt_sec

        if is_waste:
            waste_kwh += slice_kwh
            waste_sec += dt_sec
        else:
            active_kwh += slice_kwh

        if hourly_mode:
            b_key = slot_dt.strftime("%Y-%m-%d %H:00")
            lbl = slot_dt.strftime("%H:00")
            sub_lbl = "Bugün" if slot_dt.date() == now_tr.date() else "Dün"
            next_h = (slot_dt.replace(minute=0) + timedelta(hours=1)).strftime("%H:00")
            full_lbl = f"{slot_dt.strftime('%d.%m.%Y')} • {lbl} - {next_h}"
        else:
            b_key = slot_dt.strftime("%Y-%m-%d")
            lbl = slot_dt.strftime("%d.%m")
            sub_lbl = TR_DAYS_SHORT[slot_dt.weekday()]
            full_lbl = f"{slot_dt.strftime('%d.%m.%Y')} ({TR_DAYS_FULL[slot_dt.weekday()]})"

        if b_key not in buckets:
            buckets[b_key] = {
                "label": lbl,
                "sublabel": sub_lbl,
                "full_label": full_lbl,
                "is_weekend": slot_dt.weekday() >= 5,
                "active_co2_g": 0.0,
                "waste_co2_g": 0.0,
                "energy_wh": 0.0,
            }

        if is_waste:
            buckets[b_key]["waste_co2_g"] += slice_co2_kg * 1000.0
        else:
            buckets[b_key]["active_co2_g"] += slice_co2_kg * 1000.0
        buckets[b_key]["energy_wh"] += slice_kwh * 1000.0

        detailed_slices.append({
            "timestamp": slot_dt.strftime("%Y-%m-%d %H:%M:%S"),
            "current_a": round(current_a, 3),
            "power_w": round(power_w, 2),
            "duration_s": round(dt_sec, 1),
            "motion": motion,
            "status": "ISRAF (Bos Sinif)" if is_waste else "VERIMLI / NORMAL",
            "energy_wh": round(slice_kwh * 1000.0, 4),
            "co2_g": round(slice_co2_kg * 1000.0, 4),
        })

    total_co2_kg = total_kwh * TR_EMISSION_FACTOR_KG_PER_KWH
    waste_co2_kg = waste_kwh * TR_EMISSION_FACTOR_KG_PER_KWH
    active_co2_kg = active_kwh * TR_EMISSION_FACTOR_KG_PER_KWH
    waste_ratio_pct = (waste_kwh / total_kwh * 100.0) if total_kwh > 0 else 0.0

    # Anlık gösterge için mevcut Türkiye saatine karşılık gelen dilim
    now_slot = now_tr.replace(minute=30 if now_tr.minute >= 30 else 0, second=0, microsecond=0)
    live_i, _, _ = _mock_slot_profile(now_slot)
    latest_power_w = GRID_VOLTAGE_V * live_i * POWER_FACTOR
    avg_consuming_power_w = (weighted_power_sum / consuming_sec) if consuming_sec > 0 else latest_power_w

    series = [
        {
            "label": b["label"],
            "sublabel": b["sublabel"],
            "full_label": b["full_label"],
            "is_weekend": b["is_weekend"],
            "active_co2_g": round(b["active_co2_g"], 2),
            "waste_co2_g": round(b["waste_co2_g"], 2),
            "energy_wh": round(b["energy_wh"], 2),
        }
        for b in buckets.values()
    ]

    return {
        "ok": True,
        "is_mock": True,
        "range": range_key,
        "sample_count": int(total_sec / 60.0),  # Dakikalık örneklem eşdeğeri
        "monitored_hours": round(total_sec / 3600.0, 1),
        "constants": {
            "voltage_v": GRID_VOLTAGE_V,
            "power_factor": POWER_FACTOR,
            "emission_factor_kg_per_kwh": TR_EMISSION_FACTOR_KG_PER_KWH,
            "tree_annual_co2_kg": TREE_ANNUAL_CO2_KG,
            "tariff_tl_per_kwh": ELECTRICITY_TARIFF_TL_PER_KWH,
        },
        "summary": {
            "energy_wh": round(total_kwh * 1000.0, 2),
            "energy_kwh": round(total_kwh, 4),
            "total_co2_g": round(total_co2_kg * 1000.0, 2),
            "total_co2_kg": round(total_co2_kg, 4),
            "waste_co2_g": round(waste_co2_kg * 1000.0, 2),
            "waste_co2_kg": round(waste_co2_kg, 4),
            "active_co2_g": round(active_co2_kg * 1000.0, 2),
            "waste_ratio_pct": round(waste_ratio_pct, 1),
            "latest_current_a": round(live_i, 2),
            "latest_power_w": round(latest_power_w, 1),
            "latest_co2_rate_g_per_h": round((latest_power_w / 1000.0) * TR_EMISSION_FACTOR_KG_PER_KWH * 1000.0, 2),
            "avg_consuming_power_w": round(avg_consuming_power_w, 1),
            "cost_tl": round(total_kwh * ELECTRICITY_TARIFF_TL_PER_KWH, 2),
            "waste_cost_tl": round(waste_kwh * ELECTRICITY_TARIFF_TL_PER_KWH, 2),
            "tree_year_equiv": round(total_co2_kg / TREE_ANNUAL_CO2_KG, 5),
        },
        "series": series,
        "slices": detailed_slices,
    }


@app.route("/api/carbon/analytics", methods=["GET"])
@login_required
def api_carbon_analytics():
    range_key = request.args.get("range", "7d")
    if range_key not in ("24h", "7d", "15d", "all"):
        range_key = "7d"
    source = request.args.get("source", "mock")
    try:
        if source == "live":
            rows = _fetch_carbon_rows(range_key)
            result = _compute_carbon_analytics(rows, range_key)
        else:
            result = _build_mock_carbon_analytics(range_key)
        result.pop("slices", None)
        return jsonify(result)
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@app.route("/api/carbon/export.csv", methods=["GET"])
@login_required
def api_carbon_export_csv():
    range_key = request.args.get("range", "7d")
    if range_key not in ("24h", "7d", "15d", "all"):
        range_key = "7d"
    source = request.args.get("source", "mock")
    if source == "live":
        rows = _fetch_carbon_rows(range_key)
        result = _compute_carbon_analytics(rows, range_key)
    else:
        result = _build_mock_carbon_analytics(range_key)
    s = result["summary"]

    buf = io.StringIO()
    buf.write("\ufeff")  # Excel Türkçe karakter uyumu (UTF-8 BOM)
    writer = csv.writer(buf, delimiter=";")
    writer.writerow(["TwinSense - Kampus Enerji Dijital Ikizi Karbon Ayak Izi Raporu"])
    writer.writerow(["Referans Sinif", "LAB 1 (oda_06)", "Donem", range_key, "Ornek Sayisi", result["sample_count"]])
    writer.writerow([
        "Toplam Enerji (Wh)", s["energy_wh"],
        "Toplam Karbon (g CO2e)", s["total_co2_g"],
        "Bos Sinif Israf Karbonu (g CO2e)", s["waste_co2_g"],
        "Israf Orani (%)", s["waste_ratio_pct"],
    ])
    writer.writerow([])
    writer.writerow([
        "Tarih ve Saat",
        "Akim (A)",
        "Anlik Guc (W)",
        "Sure (sn)",
        "Kisi Varligi (PIR)",
        "Kullanim Durumu",
        "Enerji (Wh)",
        "Karbon Salimi (g CO2e)",
    ])
    for sl in result["slices"]:
        writer.writerow([
            sl["timestamp"],
            sl["current_a"],
            sl["power_w"],
            sl["duration_s"],
            "Var (1)" if sl["motion"] else "Yok (0)",
            sl["status"],
            sl["energy_wh"],
            sl["co2_g"],
        ])

    filename = f"twinsense_karbon_raporu_{range_key}.csv"
    return Response(
        buf.getvalue(),
        mimetype="text/csv; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 10000))
    is_local = os.getenv("RENDER") != "true"
    app.config["TEMPLATES_AUTO_RELOAD"] = is_local
    app.run(host="0.0.0.0", port=port, debug=is_local)