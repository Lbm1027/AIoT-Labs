# lab6_check3_server.py
import json
import time
from flask import Flask, request, jsonify

app = Flask(__name__)
DATA_FILE = "sensor_data.jsonl"

@app.route('/upload_data', methods=['POST'])
def upload_data():
    payload = request.json
    if not payload or "acc" not in payload:
        return jsonify({"status": "error", "message": "Invalid payload"}), 400
        
    acc_data = payload.get("acc", [])
    
    # Format record with timestamp and raw sensor data
    record = {
        "timestamp": time.time(),
        "channels": len(acc_data),
        "sample_len": len(acc_data) if acc_data else 0,
        "acc": acc_data
    }
    
    # Append persistently to jsonl file
    with open(DATA_FILE, "a") as f:
        f.write(json.dumps(record) + "\n")
        
    print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] Stored {len(acc_data)} channels x {len(acc_data) if acc_data else 0} samples to {DATA_FILE}.", flush=True)
    return jsonify({"status": "success", "message": "Data stored properly"})

if __name__ == '__main__':
    # 0.0.0.0 listens on all incoming network interfaces
    app.run(host='0.0.0.0', port=5000)