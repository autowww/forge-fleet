"""CPU FinBERT classifier. Probabilities only."""

from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import torch
from transformers import AutoModelForSequenceClassification, AutoTokenizer

MODEL = "ProsusAI/finbert"
tokenizer = AutoTokenizer.from_pretrained(MODEL)
model = AutoModelForSequenceClassification.from_pretrained(MODEL)
model.eval()
labels = {int(key): value.lower() for key, value in model.config.id2label.items()}


def classify(text: str) -> dict:
    encoded = tokenizer(text[:1200], return_tensors="pt", truncation=True)
    with torch.no_grad():
        probs = torch.softmax(model(**encoded).logits, dim=-1)[0]
    scores = {labels[index]: round(float(probs[index]), 4) for index in range(len(probs))}
    return {
        "positive": scores.get("positive", 0.0),
        "negative": scores.get("negative", 0.0),
        "neutral": scores.get("neutral", 0.0),
        "facts": [],
        "executive": "",
        "llm": False,
        "classifier": MODEL,
    }


class Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        if self.path.split("?", 1)[0] != "/health":
            self.send_error(404)
            return
        body = json.dumps({"ok": True, "service": "forge-finbert", "device": "cpu"}).encode()
        self._json(200, body)

    def do_POST(self) -> None:
        if self.path.split("?", 1)[0] != "/v1/classify":
            self.send_error(404)
            return
        length = int(self.headers.get("Content-Length") or "0")
        payload = json.loads(self.rfile.read(length) or b"{}")
        body = json.dumps(classify(str(payload.get("text") or ""))).encode()
        self._json(200, body)

    def _json(self, status: int, body: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt: str, *args) -> None:
        return


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 8080), Handler).serve_forever()
