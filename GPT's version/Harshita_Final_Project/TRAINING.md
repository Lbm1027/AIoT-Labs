# Training the obstacle classifier (kNN)

Classes: `obstacle`, `wall`, `drop_off`, `noise`. Features (5): min / mean / spread of distance,
closing speed, mean tilt, all computed by `features.event_features()` (one implementation shared by
training and inference).

## Try the pipeline now (synthetic data, no hardware)
    python -m Harshita_Final_Project.synthetic_data --out synthetic.jsonl --per-class 120
    python -m Harshita_Final_Project.train_classifier synthetic.jsonl --out knn_model.json --report training_report.md
    python -m pytest Harshita_Final_Project
Synthetic numbers prove the pipeline works; they are NOT results. Do not put them in the report.
Do not commit a synthetic `knn_model.json`: `classify_event` loads it automatically if it sits next
to `integrated_ai.py`, so a fake model would silently replace the prototypes.

## Collect real data (once the boards arrive)
Aim for at least 8 separate recordings (sessions) per class, ideally 15+, at different walking speeds,
arm angles, lighting and surfaces. `train_classifier` refuses to run with fewer than 6 events or
3 sessions per class.
1. Apply `server_patch/events_window.patch` to `cloud/server/app.py` (adds `/events?window=1`).
2. Record one behaviour at a time (walk at a wall; at a pole; a person; a curb/stairs edge for
   `drop_off`; clutter / hand waving for `noise`).
3. Right after each recording:
       export WRISTBAND_READ_KEY=...   # never paste keys into committed files
       python -m Harshita_Final_Project.export_labelled fetch --url http://HOST:5001 \
           --label wall --session wall-hallway-1 --since-seq 120 >> data.jsonl
   Use a NEW `--session` name for every recording.
4. `python -m Harshita_Final_Project.train_classifier data.jsonl` and commit `knn_model.json`
   + `training_report.md`.

## What the script does (explain this in the report)
- Sessions stay whole in each cross-validation fold, because consecutive windows from one walk are
  near-duplicates; splitting them would inflate accuracy (leakage).
- A held-out test set (~25% of sessions) is set aside first and scored once. k (1,3,5,7,9) and the
  abstention thresholds are chosen by CV on the rest only.
- Abstention: if the vote is split or the nearest example is far away, the event is "ambiguous" and
  goes to the cloud LLM. Thresholds are calibrated to hit a target accuracy (default 95%) on the cases
  the model answers; the report states what fraction gets escalated.
- Baseline: the old hand-authored prototypes are scored on the same held-out set.
- Report: confusion matrix, per-class precision/recall/F1, k table, coverage vs accuracy.

## Running on the board
`knn_model.py`, `features.py` and `knn_model.json` are pure Python (json + math). Copy the three files
to the ESP32 and call `KNNModel.load("knn_model.json").predict(event_features(event))`. Memory is about
60 bytes per stored example; measure load time and inference latency on the board for the report.
