"""Export pinned upstream Ultralytics detector and pose weights in the offline training env."""
from pathlib import Path
import hashlib
import os

ROOT = Path("data/care_research")
SOURCES = {"yolo11n":"0ebbc80d4a7680d14987a577cd21342b65ecfd94632bd9a8da63ae6417644ee1",
           "yolo11n-pose":"869e83fcdffdc7371fa4e34cd8e51c838cc729571d1635e5141e3075e9319dc0",
           "yolo11s":"85a76fe86dd8afe384648546b56a7a78580c7cb7b404fc595f97969322d502d5"}


if __name__ == "__main__":
    ROOT.mkdir(parents=True,exist_ok=True)
    import urllib.request
    os.environ.update(YOLO_CONFIG_DIR=str(ROOT.resolve()),YOLO_AUTOINSTALL="false",YOLO_OFFLINE="true")
    from ultralytics import YOLO
    for name,digest in SOURCES.items():
        path=ROOT/(name+".pt")
        if not path.exists():
            url="https://github.com/ultralytics/assets/releases/download/v8.3.0/"+path.name
            with urllib.request.urlopen(url,timeout=60) as source:
                raw=source.read(24000000)
            if hashlib.sha256(raw).hexdigest()!=digest:
                raise ValueError("Unexpected download")
            path.write_bytes(raw)
        if hashlib.sha256(path.read_bytes()).hexdigest()!=digest:
            raise ValueError("Unexpected weights")
        model=YOLO(str(path))
        model.export(format="onnx",imgsz=640 if name=="yolo11n" else 448,
                     opset=17,simplify=False,dynamic=False,device='cpu')
