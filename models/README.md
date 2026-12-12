# Model weights (local only — never downloaded at runtime)

Place Ultralytics weights here during setup:

- `yolo26n.pt` — primary YOLO26n detector (required for real inference)
- `package.pt` — optional custom-trained package detector

Obtain weights separately (e.g. from the Ultralytics release or your
training pipeline), then point the app at them:

```bash
python main.py --video sample.mp4 --model models/yolo26n.pt
python main.py --video sample.mp4 --model models/yolo26n.pt --package-model models/package.pt
```

If a weights file is missing the application exits with a clear error
and never substitutes or downloads a model.
