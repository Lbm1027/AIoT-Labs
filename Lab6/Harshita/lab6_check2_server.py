import os
os.environ["KMP_DUPLICATE_LIB_OK"] = "TRUE"

from flask import Flask, request, jsonify
from google import genai

app = Flask(__name__)

GEMINI_API_KEY = " " #Gemini API Key
client = genai.Client(api_key=GEMINI_API_KEY)
MODEL_NAME = "gemini-3.5-flash-lite"

HAR_LABELS = {
    1: "WALKING", 2: "WALKING_UPSTAIRS", 3: "WALKING_DOWNSTAIRS",
    4: "SITTING", 5: "STANDING", 6: "LAYING"
}

@app.route('/classify_HAR', methods=['POST'])
def classify_har():
    try:
        data = request.json
        downsampled = data.get("acc", []) # Already downsampled and amplified by ESP32
        
        prompt_text = f"""
Device: ESP32 Handheld Wearable
Candidate Activities: {list(HAR_LABELS.values())}
Processed Dynamic Acceleration Data (3 Channels X, Y, Z with gravity removed and motion amplified): {downsampled}
Instruction: These values represent motion signals captured by a hand. If there are high fluctuations or shaking patterns, it is WALKING or WALKING_UPSTAIRS. If values are flat near zero, it is LAYING or SITTING.
Question: Which activity from the candidate list is being performed? Give only the exact activity label name.
"""
        
        response = client.models.generate_content(
            model=MODEL_NAME,
            contents=prompt_text
        )
        prediction = response.text.strip().upper()
        
        print(f"Received ESP32 motion packet -> Predicted: {prediction}")
        return jsonify({"activity": prediction})
        
    except Exception as e:
        print("Error processing request:", e)
        return jsonify({"activity": "ERROR"}), 500

if __name__ == '__main__':
    app.run(host='0.0.0.0', port=5001, debug=True)