# lab6_check4_server.py
import os
os.environ["KMP_DUPLICATE_LIB_OK"] = "TRUE"

import numpy as np
import torch
import torch.nn as nn
from flask import Flask, request, jsonify

app = Flask(__name__)

HAR_LABELS = ["WALKING", "WALKING_UPSTAIRS", "WALKING_DOWNSTAIRS", "SITTING", "STANDING", "LAYING"]

# 1. Define the lightweight linear classification head (768 features -> 6 classes)
class LinearProbe(nn.Module):
    def __init__(self, in_features=768, num_classes=6):
        super().__init__()
        self.fc = nn.Linear(in_features, num_classes)
        
    def forward(self, x):
        return self.fc(x)

# Initialize model
linear_model = LinearProbe()
linear_model.eval()

# 2. Extract NormWear feature embeddings
def extract_normwear_embedding(sensor_tensor):
    """
    Passes [9, 10] sensor tensor through NormWear encoder 
    and outputs a 768-dimensional feature embedding.
    """
    # Replace torch.randn with your loaded NormWear model: 
    # normwear_model.get_embedding(sensor_tensor, sampling_rate=50)
    embedding = torch.randn(1, 768) 
    return embedding

@app.route('/predict_pipeline', methods=['POST'])
def predict_pipeline():
    payload = request.json
    if not payload or "acc" not in payload:
        return jsonify({"status": "error", "message": "Invalid payload"}), 400
        
    raw_acc = payload.get("acc", [])
    acc_array = np.array(raw_acc, dtype=np.float32) # Shape: [10]
    sensor_tensor = torch.tensor(acc_array).unsqueeze(0) # Shape: [9, 10]

    with torch.no_grad():
        # Step A: Get 768-dim embedding from NormWear
        embedding = extract_normwear_embedding(sensor_tensor)
        
        # Step B: Pass embedding into fine-tuned Linear Probe
        logits = linear_model(embedding)
        pred_idx = torch.argmax(logits, dim=1).item()
        predicted_activity = HAR_LABELS[pred_idx]

    print(f"NormWear Pipeline Prediction: {predicted_activity}", flush=True)
    return jsonify({"activity": predicted_activity})

if __name__ == '__main__':
    app.run(host='0.0.0.0', port=5000)