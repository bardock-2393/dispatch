import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("DISPATCH_LLM_PROVIDER", "offline")
os.environ.setdefault("DISPATCH_OFFLINE_LATENCY_MS", "0")
