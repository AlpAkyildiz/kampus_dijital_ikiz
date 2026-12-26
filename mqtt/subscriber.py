import json
import os
import threading
import time
from datetime import datetime, timedelta
import paho.mqtt.client as mqtt
import requests
from dotenv import load_dotenv

# 🔥 .env yükle
load_dotenv()

SUPABASE_URL = (os.getenv("SUPABASE_URL") or "").rstrip("/")
KEY = os.getenv("SUPABASE_KEY") or ""
BACKEND_URL = (os.getenv("BACKEND_URL") or "https://twinsense-backend.onrender.com").rstrip("/")
INTERNAL_ALERT_KEY = (os.getenv("INTERNAL_ALERT_KEY") or KEY).strip()
GAS_THRESHOLD = int(os.getenv("GAS_THRESHOLD", "2000"))

print("URL:", SUPABASE_URL)
print("KEY:", "OK" if KEY else "YOK")

headers = {
    "apikey": KEY,
    "Authorization": f"Bearer {KEY}",
    "Content-Type": "application/json",
    "Prefer": "return=minimal",
}

BROKER = "broker.hivemq.com"
TOPIC_WILDCARD = "dijitalikiz/+"  # oda_06, oda_07, ... ve eski 'lab1' topic'ini dinler

ROOM_ALIASES = {
    "lab1": "oda_06",
    "lab_1": "oda_06",
}

# Bellek içi oda / ESP32 düğüm önbelleği (kota dostu)
_room_id_by_code = {}
_node_by_device_code = {}
_node_by_room_id = {}
_last_heartbeat_ts = {}
_last_alert_sync_ts = {}
_last_urgent_state = {}
_schema_ready = False
_last_cache_refresh = 0.0


def _refresh_registry(force=False):
    """Supabase rooms ve sensor_nodes tablolarını önbelleğe yükler."""
    global _schema_ready, _last_cache_refresh
    now_ts = time.time()
    if not force and (now_ts - _last_cache_refresh) < 60:
        return
    if not SUPABASE_URL or not KEY:
        return

    try:
        r_rooms = requests.get(
            f"{SUPABASE_URL}/rest/v1/rooms",
            headers={"apikey": KEY, "Authorization": f"Bearer {KEY}"},
            params={"select": "id,room_code"},
            timeout=10,
        )
        r_nodes = requests.get(
            f"{SUPABASE_URL}/rest/v1/sensor_nodes",
            headers={"apikey": KEY, "Authorization": f"Bearer {KEY}"},
            params={"select": "id,room_id,device_code,mqtt_topic"},
            timeout=10,
        )
        if r_rooms.status_code == 200 and r_nodes.status_code == 200:
            _room_id_by_code.clear()
            for row in r_rooms.json() or []:
                code = str(row.get("room_code") or "").strip().lower()
                if code:
                    _room_id_by_code[code] = row["id"]

            _node_by_device_code.clear()
            _node_by_room_id.clear()
            for node in r_nodes.json() or []:
                dcode = str(node.get("device_code") or "").strip().lower()
                if dcode:
                    _node_by_device_code[dcode] = node
                if node.get("room_id") is not None:
                    _node_by_room_id[node["room_id"]] = node

            _schema_ready = True
            _last_cache_refresh = now_ts
            print(
                f"🧭 Kayıt senkronize: {len(_room_id_by_code)} oda, "
                f"{len(_node_by_device_code)} ESP32 devresi"
            )
    except Exception as e:
        print("⚠️ Oda/devre önbelleği okunamadı (migration öncesi mod):", e)


def _resolve_ids(topic_str, raw_room_code, raw_device_code):
    """Gelen MQTT mesajını (room_id, sensor_node_id) çiftine çözümler."""
    _refresh_registry(force=False)
    if not _schema_ready:
        return None, None

    dcode = str(raw_device_code or "").strip().lower()
    if dcode and dcode in _node_by_device_code:
        node = _node_by_device_code[dcode]
        return node.get("room_id"), node.get("id")

    topic_slug = topic_str.split("/")[-1].strip().lower() if "/" in topic_str else ""
    rcode = str(raw_room_code or topic_slug or "oda_06").strip().lower()
    rcode = ROOM_ALIASES.get(rcode, rcode)

    room_id = _room_id_by_code.get(rcode)
    if room_id is None:
        # Yeni oda/devre yeni eklenmiş olabilir -> 1 kez zorla yenile
        _refresh_registry(force=True)
        if dcode and dcode in _node_by_device_code:
            node = _node_by_device_code[dcode]
            return node.get("room_id"), node.get("id")
        room_id = _room_id_by_code.get(rcode)

    node = _node_by_room_id.get(room_id) if room_id is not None else None
    return room_id, (node.get("id") if node else None)


def _touch_node_heartbeat(sensor_node_id):
    """ESP32 çevrimiçi durumunu en fazla dakikada 1 kez günceller (kota dostu)."""
    if not sensor_node_id:
        return
    now_ts = time.time()
    if (now_ts - _last_heartbeat_ts.get(sensor_node_id, 0.0)) < 60:
        return
    try:
        res = requests.patch(
            f"{SUPABASE_URL}/rest/v1/sensor_nodes",
            headers=headers,
            params={"id": f"eq.{sensor_node_id}"},
            json={
                "is_online": True,
                "last_seen_at": datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ"),
            },
            timeout=6,
        )
        if res.status_code in (200, 204):
            _last_heartbeat_ts[sensor_node_id] = now_ts
    except Exception:
        pass


def _resolve_room_code(topic_str, raw_room_code):
    topic_slug = topic_str.split("/")[-1].strip().lower() if "/" in topic_str else ""
    rcode = str(raw_room_code or topic_slug or "oda_06").strip().lower()
    return ROOM_ALIASES.get(rcode, rcode or "oda_06")


def _send_alert_to_backend(room_code, sensor_snapshot):
    try:
        res = requests.post(
            f"{BACKEND_URL}/api/internal/sensor-alert",
            headers={
                "Content-Type": "application/json",
                "X-Internal-Key": INTERNAL_ALERT_KEY,
            },
            json={
                "room_code": room_code,
                "sensor": sensor_snapshot,
            },
            timeout=15,
        )
        if res.status_code == 200:
            body = res.json() if res.content else {}
            triggered = body.get("triggered") or []
            if triggered:
                print(f"🚨 Backend alarm tetiklendi ({room_code}): {triggered}")
        else:
            print(f"⚠️ Backend alarm yanıtı ({res.status_code}): {res.text[:200]}")
    except Exception as e:
        print(f"⚠️ Backend alarm bildirimi gönderilemedi: {e}")


def _maybe_notify_backend(room_code, sensor_data):
    """Uygulama kapalıyken bile gaz/alev/ışık alarmlarının anında günlüğe yazılıp push atılmasını sağlar."""
    if not BACKEND_URL or not INTERNAL_ALERT_KEY:
        return

    try:
        gas = float(sensor_data.get("gas") or 0)
    except (TypeError, ValueError):
        gas = 0.0

    is_urgent = bool(sensor_data.get("gas_alarm")) or (gas > GAS_THRESHOLD) or bool(sensor_data.get("flame_detected"))
    was_urgent = _last_urgent_state.get(room_code, False)
    _last_urgent_state[room_code] = is_urgent

    now_ts = time.time()
    last_ts = _last_alert_sync_ts.get(room_code, 0.0)

    # Acil durum (gaz/alev) başladığında veya bittiğinde anında, normal durumda 20 sn'de 1 senkronla
    state_changed = is_urgent != was_urgent
    min_interval = 5.0 if is_urgent else 20.0
    if not state_changed and (now_ts - last_ts) < min_interval:
        return

    _last_alert_sync_ts[room_code] = now_ts
    snapshot = dict(sensor_data)
    threading.Thread(
        target=_send_alert_to_backend,
        args=(room_code, snapshot),
        daemon=True,
    ).start()


def on_connect(client, userdata, flags, rc):
    if rc == 0:
        print("✅ MQTT Bağlandı")
        client.subscribe(TOPIC_WILDCARD)
        print("📡 Dinlenen topic:", TOPIC_WILDCARD)
        _refresh_registry(force=True)
    else:
        print("❌ MQTT Hata kodu:", rc)


def on_message(client, userdata, msg):
    try:
        payload = msg.payload.decode()
        print(f"📩 Veri geldi [{msg.topic}]:", payload)

        data = json.loads(payload)

        # Yardımcı kimlik alanlarını al ve sensor_data gövdesinden çıkar
        raw_room_code = data.pop("room_code", None)
        raw_device_code = data.pop("device_code", None)

        # 🔥 garanti alanlar
        data.setdefault("temperature", 0)
        data.setdefault("humidity", 0)
        data.setdefault("gas", 0)
        data.setdefault("gas_alarm", False)
        data.setdefault("light_detected", False)
        data.setdefault("flame_detected", False)
        data.setdefault("flame_value", 0)
        data.setdefault("current", 0)
        data.setdefault("motion_detected", False)

        room_id, sensor_node_id = _resolve_ids(msg.topic, raw_room_code, raw_device_code)
        if room_id is not None:
            data["room_id"] = room_id
        if sensor_node_id is not None:
            data["sensor_node_id"] = sensor_node_id

        # 🕒 Türkiye saati
        turkey_time = datetime.utcnow() + timedelta(hours=3)
        data["created_at"] = turkey_time.strftime("%Y-%m-%d %H:%M:%S")

        response = requests.post(
            f"{SUPABASE_URL}/rest/v1/sensor_data",
            headers=headers,
            json=data,
            timeout=10,
        )

        print("STATUS:", response.status_code)

        if response.status_code in (200, 201):
            print(f"✅ Supabase kaydedildi (room_id={room_id}, node_id={sensor_node_id})")
            _touch_node_heartbeat(sensor_node_id)
            resolved_room_code = _resolve_room_code(msg.topic, raw_room_code)
            _maybe_notify_backend(resolved_room_code, data)
        else:
            print("❌ DB hata:", response.text)

    except Exception as e:
        print("❌ Hata:", e)


# 🔥 client oluştur
client = mqtt.Client(client_id="twinsense_subscriber_v3")
client.on_connect = on_connect
client.on_message = on_message

print("🚀 MQTT bağlanıyor...")

try:
    client.connect(BROKER, 1883, 60)
except Exception as e:
    print("❌ Broker bağlantı hatası:", e)

client.loop_forever()
