"""Evaluate actual MiniLM embeddings on a supplied, labelled prompt-pair dataset."""
import argparse
import json
from pathlib import Path
import numpy as np
from sentence_transformers import SentenceTransformer


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("input", help='JSONL rows: {"a": "question", "b": "paraphrase", "same": true}')
    p.add_argument("--output", default="threshold-results.json")
    args = p.parse_args()
    pairs = [json.loads(s) for s in Path(args.input).read_text(encoding="utf-8").splitlines() if s.strip()]
    if not pairs or any(type(p.get("same")) is not bool for p in pairs):
        raise ValueError("Supply nonempty labelled pairs with boolean same fields")
    model = SentenceTransformer("sentence-transformers/all-MiniLM-L6-v2")
    a = model.encode([p["a"] for p in pairs], normalize_embeddings=True)
    b = model.encode([p["b"] for p in pairs], normalize_embeddings=True)
    similarities = (a*b).sum(axis=1)
    labels = np.array([p["same"] for p in pairs])
    results = []
    for threshold in np.arange(.85, 1, .01):
        predicted = similarities >= threshold
        results.append({"threshold": round(float(threshold), 2), "hit_rate": float(predicted.mean()), "true_positive_rate": float(predicted[labels].mean()) if labels.any() else None, "false_positive_rate": float(predicted[~labels].mean()) if (~labels).any() else None})
    Path(args.output).write_text(json.dumps({"pairs": len(pairs), "model": "all-MiniLM-L6-v2", "results": results}, indent=2), encoding="utf-8")
    print(f"Wrote measured results for {len(pairs)} pairs to {args.output}")


if __name__ == "__main__":
    main()
