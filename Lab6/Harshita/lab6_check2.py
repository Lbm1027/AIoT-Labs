import time
import urequests
import network
import ustruct
from machine import Pin, I2C
import ssd1306

WIFI_SSID = "Columbia University"
WIFI_PASS = ""
COMPUTER_IP = " "  # Your computer's IP address

def main():
    # 1. Connect to Wi-Fi
    wlan = network.WLAN(network.STA_IF)
    wlan.active(True)
    wlan.connect(WIFI_SSID, WIFI_PASS)

    print("Connecting to Wi-Fi...")
    while not wlan.isconnected():
        time.sleep(0.5)

    print("Wi-Fi connected! ESP32 IP:", wlan.ifconfig())

    # 2. Setup OLED Display and ADXL345 Accelerometer
    i2c = I2C(0, sda=Pin(22), scl=Pin(20), freq=400000)
    oled = ssd1306.SSD1306_I2C(128, 32, i2c)

    ACC_ADDR = 0x53
    try:
        i2c.writeto_mem(ACC_ADDR, 0x2D, b'\x08')  # Enable measurement mode
    except Exception as e:
        print("Warning: Sensor check output:", e)

    oled.fill(0)
    oled.text("ESP32 Ready", 0, 0)
    oled.show()

    def read_accel_sample():
        try:
            data = i2c.readfrom_mem(ACC_ADDR, 0x32, 6)
            x, y, z = ustruct.unpack('<hhh', data)
            return round(x * 0.0039, 2), round(y * 0.0039, 2), round(z * 0.0039, 2)
        except:
            return 0.0, 0.0, 1.0

    # 3. Collect 128 accelerometer samples at 50 Hz (20ms delay)
    oled.fill(0)
    oled.text("Sampling motion...", 0, 0)
    oled.show()

    acc_x, acc_y, acc_z = [], [], []
    for _ in range(128):
        x, y, z = read_accel_sample()
        acc_x.append(x)
        acc_y.append(y)
        acc_z.append(z)
        time.sleep(0.02)

    # 4. Remove gravity offset AND amplify motion signal by 10x
    mean_x = sum(acc_x) / len(acc_x)
    mean_y = sum(acc_y) / len(acc_y)
    mean_z = sum(acc_z) / len(acc_z)
    
    # Multiplying by 10 makes small hand bobs look like significant motion to the LLM
    acc_x_dynamic = [round((x - mean_x) * 10.0, 2) for x in acc_x]
    acc_y_dynamic = [round((y - mean_y) * 10.0, 2) for y in acc_y]
    acc_z_dynamic = [round((z - mean_z) * 10.0, 2) for z in acc_z]

    # Downsample dynamic data (every 8th point)
    tiny_data = [acc_x_dynamic[::8], acc_y_dynamic[::8], acc_z_dynamic[::8]]

    # 5. Send payload to Flask computer server on port 5001
    SERVER_URL = "http://" + COMPUTER_IP + ":5001/classify_HAR"
    payload = {"acc": tiny_data}

    oled.fill(0)
    oled.text("Classifying...", 0, 0)
    oled.show()

    prediction = "ERROR"
    try:
        response = urequests.post(SERVER_URL, json=payload)
        result = response.json()
        prediction = result.get("activity", "ERROR")
        response.close()
    except Exception as e:
        print("Net Error:", e)
        prediction = "NET ERROR"

    # 6. Display predicted activity on OLED screen
    oled.fill(0)
    oled.text("Activity:", 0, 0)
    oled.text(prediction[:16], 0, 16)
    oled.show()
    print("Displayed on OLED:", prediction)

if __name__ == "__main__":
    main()