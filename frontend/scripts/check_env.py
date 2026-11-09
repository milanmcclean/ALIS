"""Phase-2 milestone check: prove the config system drives the live model stack.

Loads config via the central loader, then exercises BOTH the chat endpoint and the
embedding endpoint through the OpenAI-compatible client, reporting PASS/FAIL for:
  1. config loads
  2. chat endpoint reachable
  3. embedding endpoint reachable
Run with: ALIS_CONFIG=local .venv/bin/python scripts/check_env.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from openai import OpenAI

from config.loader import load_config

results = {}


def main():
    # --- 1. config loads ---
    try:
        cfg = load_config()
        results["config loads"] = True
        print(f"Environment: {cfg['_environment']}")
        print(f"Chat:      {cfg['model_name']} @ {cfg['model_endpoint']}")
        print(f"Embedding: {cfg['embedding_model']} @ {cfg['embedding_endpoint']}")
    except Exception as e:
        results["config loads"] = False
        print(f"config load FAILED: {e}")
        _summary()
        sys.exit(1)

    # --- 2. chat endpoint ---
    try:
        chat = OpenAI(base_url=cfg["model_endpoint"], api_key="local")
        r = chat.chat.completions.create(
            model=cfg["model_name"],
            messages=[{"role": "user", "content": "/no_think Reply with exactly: config wired"}],
            max_tokens=128,
        )
        reply = r.choices[0].message.content.strip()
        print(f"Chat reply: {reply!r}")
        results["chat endpoint reachable"] = True
    except Exception as e:
        results["chat endpoint reachable"] = False
        print(f"chat call FAILED: {e}")

    # --- 3. embedding endpoint ---
    try:
        emb = OpenAI(base_url=cfg["embedding_endpoint"], api_key="local")
        e = emb.embeddings.create(model=cfg["embedding_model"], input="test")
        vec = e.data[0].embedding
        print(f"Embedding vector length: {len(vec)} (first 3: {vec[:3]})")
        results["embedding endpoint reachable"] = len(vec) > 0
    except Exception as e:
        results["embedding endpoint reachable"] = False
        print(f"embedding call FAILED: {e}")

    _summary()
    sys.exit(0 if all(results.values()) else 1)


def _summary():
    print("\n=== check_env summary ===")
    for k, v in results.items():
        print(f"  [{'PASS' if v else 'FAIL'}] {k}")


if __name__ == "__main__":
    main()
