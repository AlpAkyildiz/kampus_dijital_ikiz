import json
import os
import time
import paho.mqtt.client as mqtt
from dotenv import load_dotenv

load_dotenv()

THINGSBOARD_HOST = "localhost"
THINGSBOARD_PORT = 1883
ACCESS_TOKEN = os.getenv("THINGSBOARD_ACCESS_TOKEN")

if not ACCESS_TOKEN:
    raise ValueError(
        "HATA: THINGSBOARD_ACCESS_TOKEN .env dosyasında bulunamadı!"
    )

telemetry = {
    "temperature": 24.5,
    "humidity": 55.0,
    "light": 650,
    "gas": 320,
    "flame": 0,
    "current": 1.25,
    "power": 275.0,
    "carbon": 0.12,
    "motion": 0,
    "relay": 0,
}

print("Kampus_Sensor_1 cihazı ThingsBoard'a bağlanıyor...")

client = mqtt.Client(
    callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
    client_id="Test_Publisher",
)
client.username_pw_set(ACCESS_TOKEN)

try:
    client.connect(THINGSBOARD_HOST, THINGSBOARD_PORT, 60)
    client.loop_start()  # Arka plan döngüsünü başlat

    # Veriyi yayınla
    info = client.publish(
        "v1/devices/me/telemetry", json.dumps(telemetry), qos=1
    )
    info.wait_for_publish(timeout=5)  # En fazla 5 saniye bekle

    if info.is_published():
        print("✓ TELEMETRİ BAŞARIYLA GÖNDERİLDİ:")
        print(json.dumps(telemetry, indent=2))
    else:
        print("✗ Veri zaman aşımına uğradı, gönderilemedi.")

    client.loop_stop()
    client.disconnect()

except Exception as error:
    print("✗ Hata oluştu:", error)