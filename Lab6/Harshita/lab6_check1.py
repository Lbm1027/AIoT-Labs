import os
os.environ["KMP_DUPLICATE_LIB_OK"] = "TRUE"
os.environ["OMP_NUM_THREADS"] = "1"

import time
import numpy as np
import torch
from torch.utils.data import Dataset, DataLoader
from pathlib import Path
from google import genai

HAR_LABELS = {
    1: "WALKING", 2: "WALKING_UPSTAIRS", 3: "WALKING_DOWNSTAIRS",
    4: "SITTING", 5: "STANDING", 6: "LAYING"
}

CHANNEL_FILES = [
    "total_acc_x_{split}.txt", "total_acc_y_{split}.txt", "total_acc_z_{split}.txt",
    "body_gyro_x_{split}.txt", "body_gyro_y_{split}.txt", "body_gyro_z_{split}.txt"
]

def safe_load_txt(fpath, dtype=float):
    data = []
    with open(fpath, 'r') as f:
        for line in f:
            if line.strip():
                data.append([dtype(x) for x in line.split()])
    return np.array(data, dtype=dtype)

class UCIHARSignals(Dataset):
    def __init__(self, root, split="test"):
        base = Path(root) / split / "Inertial Signals"
        if not base.exists():
            base = Path(root) / "Inertial Signals"
            
        channels = []
        for fname in CHANNEL_FILES:
            fpath = base / fname.format(split=split)
            channels.append(safe_load_txt(fpath, dtype=float))
            
        self.x = torch.tensor(np.stack(channels, axis=1), dtype=torch.float32)
        
        label_path = Path(root) / split / f"y_{split}.txt"
        if not label_path.exists():
            label_path = Path(root) / f"y_{split}.txt"
            
        labels = safe_load_txt(label_path, dtype=int).flatten()
        self.y = torch.tensor(labels - 1, dtype=torch.long)
        
    def __len__(self):
        return len(self.y)
        
    def __getitem__(self, i):
        label_idx = self.y[i].item()
        # Ensure label name is a clean string
        label_name = str(HAR_LABELS[label_idx + 1])
        return self.x[i], label_idx, label_name

if __name__ == "__main__":
    test_dataset = UCIHARSignals(".", split="test")
    test_loader = DataLoader(test_dataset, batch_size=1, shuffle=True)
    
    print(f"Dataset loaded successfully! Total test samples: {len(test_dataset)}", flush=True)
    
    GEMINI_API_KEY = " "
    client = genai.Client(api_key=GEMINI_API_KEY)
    MODEL_NAME = "gemini-3.5-flash-lite"
    
    print("\nRunning Checkpoint 1 Evaluation (10 Samples with Rate Limit Delay)...", flush=True)
    
    correct_cot = 0
    correct_direct = 0
    total_samples = 10
    data_iter = iter(test_loader)
    
    for i in range(total_samples):
        x_sample, y_label, true_name = next(data_iter)
        if isinstance(true_name, tuple):
            true_name = true_name[0]
            
        tiny_data = np.round(x_sample.squeeze(0).numpy()[:, ::8], 2).tolist()
        
        prompt_text = f"""
Device: Smartphone
Candidate Activities: {list(HAR_LABELS.values())}
Data (6 Channels: Acc X,Y,Z and Gyro X,Y,Z downsampled): {tiny_data}
"""
        cot_query = prompt_text + "\nQuestion: Explain your reasoning step by step, then give the activity label."
        direct_query = prompt_text + "\nQuestion: Give only the activity label name."
        
        print(f"\n--- Sample {i+1}/{total_samples} (True Label: {true_name}) ---")
        
        try:
            # Query CoT
            cot_response = client.models.generate_content(model=MODEL_NAME, contents=cot_query)
            cot_text = cot_response.text.strip()
            print(f"CoT Output snippet: {cot_text[:80]}...")
            
            # Pause to respect 15 requests/minute free tier limit
            time.sleep(4)
            
            # Query Direct
            direct_response = client.models.generate_content(model=MODEL_NAME, contents=direct_query)
            direct_text = direct_response.text.strip()
            print(f"Direct Output: {direct_text}")
            
            if true_name.lower() in cot_text.lower():
                correct_cot += 1
            if true_name.lower() in direct_text.lower():
                correct_direct += 1
                
            time.sleep(4) # Pause before next sample loop
                
        except Exception as e:
            print("API Error:", e)

    print("\n=== CHECKPOINT 1 RESULTS ===")
    print(f"CoT Accuracy: {(correct_cot / total_samples) * 100}%")
    print(f"Direct Accuracy: {(correct_direct / total_samples) * 100}%")