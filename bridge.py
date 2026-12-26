import time
import requests
import os
from dotenv import load_dotenv

load_dotenv()

SUPABASE_URL = (os.getenv("SUPABASE_URL") or "").rstrip("/")
SUPABASE_KEY = os.getenv("SUPABASE_KEY")
THINGSBOARD_HOST = (os.getenv("THINGSBOARD_HOST") or "http://localhost:8080").rstrip("/")
THINGSBOARD_ACCESS_TOKEN = os.getenv("THINGSBOARD_ACCESS_TOKEN")
BRIDGE_ROOM_CODE = (os.getenv("BRIDGE_ROOM_CODE") or "oda_06").strip().lower()

headers = {
    "apikey": SUPABASE_KEY,
    "Authorization": f"Bearer {SUPABASE_KEY}"
}

last_sent_key = None
was_paused = False
bridge_room_id = None


def resolve_bridge_room_id():
    """Yeni ilişkisel şemada BRIDGE_ROOM_CODE (varsayılan oda_06 / LAB 1) için room_id çözer."""
    try:
        res = requests.get(
            f"{SUPABASE_URL}/rest/v1/rooms",
            headers=headers,
            params={"room_code": f"eq.{BRIDGE_ROOM_CODE}", "select": "id", "limit": "1"},
            timeout=8,
        )
        if res.status_code == 200 and res.json():
            return res.json()[0].get("id")
    except Exception:
        pass
    return None


def is_bridge_active():
    res = requests.get(
        f"{SUPABASE_URL}/rest/v1/system_settings?id=eq.1&select=bridge_active",
        headers=headers,
        timeout=10
    )
    if res.status_code == 200:
        rows = res.json()
        if rows and len(rows) > 0:
            return bool(rows[0].get("bridge_active"))
    return False


print(f"🚀 Supabase -> ThingsBoard Köprüsü Başlatıldı! (Oda: {BRIDGE_ROOM_CODE})")
bridge_room_id = resolve_bridge_room_id()
if bridge_room_id is not None:
    print(f"🧭 Hedef oda çözümlendi: {BRIDGE_ROOM_CODE} (room_id={bridge_room_id})")

while True:
    try:
        # 1. Koruma: Sitedeki buton açık mı kontrol et
        if not is_bridge_active():
            if not was_paused:
                print("⏸️ Veri akışı duraklatıldı (site üzerinden kapalı).")
                was_paused = True
            time.sleep(5)
            continue

        if was_paused:
            print("▶️ Veri akışı site üzerinden başlatıldı!")
            was_paused = False

        if bridge_room_id is None:
            bridge_room_id = resolve_bridge_room_id()

        # 2. Koruma: En son satırı al, yalnızca yeni satırsa ThingsBoard'a gönder
        query_params = {"select": "*", "order": "created_at.desc", "limit": "1"}
        if bridge_room_id is not None:
            query_params["room_id"] = f"eq.{bridge_room_id}"

        response = requests.get(
            f"{SUPABASE_URL}/rest/v1/sensor_data",
            headers=headers,
            params=query_params,
            timeout=10
        )
        if response.status_code >= 400 and "room_id" in query_params:
            query_params.pop("room_id", None)
            response = requests.get(
                f"{SUPABASE_URL}/rest/v1/sensor_data",
                headers=headers,
                params=query_params,
                timeout=10
            )

        if response.status_code == 200:
            data = response.json()

            if data and len(data) > 0:
                row = data[0]
                row_key = f"{row.get('id')}_{row.get('created_at')}"

                if row_key != last_sent_key:
                    is_gas_alarm = bool(row.get("gas_alarm"))
                    is_flame = bool(row.get("flame_detected"))
                    is_motion = bool(row.get("motion_detected"))
                    is_light = bool(row.get("light_detected"))

                    telemetry_data = {
                        "temperature": float(row.get("temperature") or 0),
                        "humidity": float(row.get("humidity") or 0),
                        "gas": int(row.get("gas") or 0),
                        "current": float(row.get("current") or 0),
                        "light_value": int(row.get("light_value") or 0),
                        "flame_value": int(row.get("flame_value") or 0),

                        "gas_alarm": 1 if is_gas_alarm else 0,
                        "flame": 1 if is_flame else 0,
                        "motion": 1 if is_motion else 0,
                        "light": 1 if is_light else 0,

                        "alarm": 1 if (is_gas_alarm or is_flame) else 0
                    }

                    tb_url = f"{THINGSBOARD_HOST}/api/v1/{THINGSBOARD_ACCESS_TOKEN}/telemetry"
                    tb_res = requests.post(tb_url, json=telemetry_data, timeout=10)

                    if tb_res.status_code == 200:
                        last_sent_key = row_key
                        print("✅ Yeni Telemetri Gönderildi:", telemetry_data)
                    else:
                        print(f"❌ TB Hatası ({tb_res.status_code}):", tb_res.text)
        else:
            print(f"❌ Supabase Hatası ({response.status_code}):", response.text)

    except Exception as e:
        print("❌ Hata:", e)

    time.sleep(3)