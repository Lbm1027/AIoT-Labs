import time
import urequests
import network
import ustruct
from machine import Pin, I2C
import ssd1306

WIFI_SSID = " " #Private WiFi Name
WIFI_PASS = " " #Private WiFi Password
SERVER_IP = " "  # Your Google Cloud VM external IP address

def main():
    # 1. Initialize I2C and OLED first so screen lights up immediately
    try:
        i2c = I2C(0, sda=Pin(22), scl=Pin(20), freq=400000)
        oled = ssd1306.SSD1306_I2C(128, 32, i2c)
        oled.fill(0)
        oled.text("Connecting WiFi", 0, 0)
        oled.show()
    except Exception as e:
        print("OLED Init Error:", e)
        oled = None

    # 2. Connect to Wi-Fi with robust state clearing
    wlan = network.WLAN(network.STA_IF)
    wlan.active(True)
    
    if wlan.isconnected():
        wlan.disconnect()
        
    time.sleep(1)
    wlan.connect(WIFI_SSID, WIFI_PASS)

    print("Connecting to iPhone Hotspot...")
    start_time = time.time()
    while not wlan.isconnected():
        if time.time() - start_time:
            # Check every second; allow up to 45 seconds for iPhone handshake
            pass
        if time.time() - start_time > 45:
            if oled:
                oled.fill(0)
                oled.text("WiFi Timeout", 0, 0)
                oled.show()
            print("WiFi Connection Timeout! Make sure 'Maximize Compatibility' is enabled on your iPhone.")
            return
        time.sleep(1.0)

    print("Wi-Fi connected! IP Config:", wlan.ifconfig())
    if oled:
        oled.fill(0)
        oled.text("WiFi Connected", 0, 0)
        oled.show()

    # 3. Setup ADXL345 Accelerometer
    ACC_ADDR = 0x53
    try:
        i2c.writeto_mem(ACC_ADDR, 0x2D, b'\x08')  # Enable measurement mode
    except Exception as e:
        print("Sensor Error:", e)

    if oled:
        oled.fill(0)
        oled.text("Sampling...", 0, 0)
        oled.show()

    def read_accel_sample():
        try:
            data = i2c.readfrom_mem(ACC_ADDR, 0x32, 6)
            x, y, z = ustruct.unpack('<hhh', data)
            return x * 0.0039, y * 0.0039, z * 0.0039
        except:
            return 0.0, 0.0, 1.0

    # 4. Collect 128 accelerometer samples at 50 Hz
    acc_x, acc_y, acc_z = [], [], []
    for _ in range(128):
        x, y, z = read_accel_sample()
        acc_x.append(x)
        acc_y.append(y)
        acc_z.append(z)
        time.sleep(0.02)

    # 5. Send payload to Google Cloud Flask server endpoint
    SERVER_URL = "http://" + SERVER_IP + ":5001/upload_sensor"
    payload = {"acc": [acc_x, acc_y, acc_z]}

    if oled:
        oled.fill(0)
        oled.text("Sending Cloud...", 0, 0)
        oled.show()

    status_msg = "ERR"
    try:
        response = urequests.post(SERVER_URL, json=payload)
        res_data = response.json()
        status_msg = res_data.get("status", "ERR")
        response.close()
    except Exception as e:
        print("POST Error:", e)
        status_msg = "NET ERROR"

    # 6. Display final status on OLED screen
    if oled:
        oled.fill(0)
        oled.text("Cloud Status:", 0, 0)
        oled.text(str(status_msg), 0, 16)
        oled.show()
    print("Cloud upload status:", status_msg)

if __name__ == "__main__":
    main()