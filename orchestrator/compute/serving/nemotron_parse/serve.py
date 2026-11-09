#!/usr/bin/env python3
"""Nemotron-Parse serving — the document-parsing path for the image-only 76% of the corpus.

Loads nvidia/NVIDIA-Nemotron-Parse-v1.1 ONCE and exposes an OpenAI-independent parse API:
  GET  /health                       -> readiness + device
  POST /parse   (multipart: file)    -> {count, elements:[{class, bbox, text}]}

Runs in the DEDICATED serving venv (~/serving/nemotron-parse/.venv: torch 2.13+cu130,
transformers 4.51.3 + model deps) — NOT the app venv. The app renders a page to PNG (through the
read-only source guard) and POSTs it here; this process never touches the corpus files directly.

Run: ~/serving/nemotron-parse/.venv/bin/python compute/serving/nemotron_parse/serve.py
"""
import os, sys, io, glob, time

os.environ.setdefault("HF_HUB_OFFLINE", "1")        # weights + encoder code are cached
os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")

_SNAP = sorted(glob.glob(os.path.expanduser(
    "~/.cache/huggingface/hub/models--nvidia--NVIDIA-Nemotron-Parse-v1.1/snapshots/*")))[0]
sys.path.insert(0, _SNAP)  # the model repo's postprocessing.py / latex2html.py live here

import torch
from PIL import Image
from transformers import AutoModel, AutoProcessor, GenerationConfig
from postprocessing import extract_classes_bboxes, transform_bbox_to_original, postprocess_text
from fastapi import FastAPI, UploadFile, File, HTTPException
import uvicorn

_DEVICE = "cuda:0"
_TASK = "</s><s><predict_bbox><predict_classes><output_markdown>"
_MAX_NEW_TOKENS = 4096

print(f"[nemotron-parse] loading model from {_SNAP} ...", flush=True)
_t0 = time.time()
_model = AutoModel.from_pretrained(_SNAP, trust_remote_code=True, torch_dtype=torch.bfloat16).to(_DEVICE).eval()
_processor = AutoProcessor.from_pretrained(_SNAP, trust_remote_code=True)
_gc = GenerationConfig.from_pretrained(_SNAP, trust_remote_code=True)
_gc.max_new_tokens = _MAX_NEW_TOKENS
print(f"[nemotron-parse] ready in {time.time()-_t0:.1f}s on {torch.cuda.get_device_name(0)}", flush=True)

app = FastAPI(title="Nemotron-Parse", version="1.1")


def _parse_image(image: Image.Image) -> list:
    """Image -> ordered structured elements. Never fabricates: only what the model actually emits."""
    inputs = _processor(images=[image], text=_TASK, return_tensors="pt").to(_DEVICE)
    with torch.no_grad():
        outputs = _model.generate(**inputs, generation_config=_gc)
    generated = _processor.batch_decode(outputs, skip_special_tokens=True)[0]
    classes, bboxes, texts = extract_classes_bboxes(generated)
    bboxes = [transform_bbox_to_original(b, image.width, image.height) for b in bboxes]
    texts = [postprocess_text(t, cls=c, table_format="latex", text_format="markdown",
                              blank_text_in_figures=False) for t, c in zip(texts, classes)]
    return [{"class": c, "bbox": [round(float(x), 1) for x in b], "text": str(t)}
            for c, b, t in zip(classes, bboxes, texts)]


@app.get("/health")
def health() -> dict:
    return {"status": "ok", "model": "nvidia/NVIDIA-Nemotron-Parse-v1.1",
            "device": torch.cuda.get_device_name(0), "max_new_tokens": _MAX_NEW_TOKENS}


@app.post("/parse")
async def parse(file: UploadFile = File(...)) -> dict:
    try:
        image = Image.open(io.BytesIO(await file.read())).convert("RGB")
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"could not read image: {e!r}")
    t0 = time.time()
    elements = _parse_image(image)
    return {"count": len(elements), "infer_seconds": round(time.time() - t0, 2),
            "image_wh": [image.width, image.height], "elements": elements}


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=8100)
