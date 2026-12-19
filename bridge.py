import time
import requests
import os
from dotenv import load_dotenv

load_dotenv()

SUPABASE_URL = os.getenv("SUPABASE_URL")
SUPABASE_KEY = os.getenv("SUPABASE_KEY")
THINGSBOARD_HOST = os.getenv("THINGSBOARD_HOST", "http://localhost:8080")
THINGSBOARD_ACCESS_TOKEN = os.getenv("THINGSBOARD_ACCESS_TOKEN")

headers = {
    "apikey": SUPABASE_KEY,
    "Authorization": f"Bearer {SUPABASE_KEY}"
}

print("🚀 Supabase -> ThingsBoard Köprüsü Başlatıldı!")

while True:
    try:
        response = requests.get(
            f"{SUPABASE_URL}/rest/v1/sensor_data?select=*&order=created_at.desc&limit=1",
            headers=headers
        )
        
        if response.status_code == 200:
            data = response.json()
            
            if data and len(data) > 0:
                row = data[0]
                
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

                    # 🔑 Alev VEYA Gaz Alarmı varsa 1 gönderir
                    "alarm": 1 if (is_gas_alarm or is_flame) else 0
                }

                tb_url = f"{THINGSBOARD_HOST}/api/v1/{THINGSBOARD_ACCESS_TOKEN}/telemetry"
                tb_res = requests.post(tb_url, json=telemetry_data)

                if tb_res.status_code == 200:
                    print("✅ Telemetri Gönderildi:", telemetry_data)
                else:
                    print(f"❌ TB Hatası ({tb_res.status_code}):", tb_res.text)
    except Exception as e:
        print("❌ Hata:", e)

    time.sleep(3)