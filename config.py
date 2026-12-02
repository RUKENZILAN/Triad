import os
DB_PATH = os.getenv("DB_PATH", "data/discovery.db")
WINDOW_DAYS = int(os.getenv("WINDOW_DAYS", "7"))
PROVIDER = os.getenv("LLM_PROVIDER", "anthropic")          # anthropic | ollama
MODEL = os.getenv("MODEL", "claude-sonnet-5-5")
OLLAMA_URL = os.getenv("OLLAMA_URL", "http://localhost:11434")
OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "qwen2.5:14b")
OLLAMA_NUM_CTX = int(os.getenv("OLLAMA_NUM_CTX", "16384"))  # Ollama varsayılanı (2048) bağlamı sessizce keser!
OLLAMA_TIMEOUT = int(os.getenv("OLLAMA_TIMEOUT", "600"))
SEGMENT_WEIGHTS = {"enterprise": 3.0, "smb": 1.5, "consumer": 1.0, "unknown": 1.0}
ARR_CAP = float(os.getenv("ARR_CAP", "100000"))
ARR_UNIT = float(os.getenv("ARR_UNIT", "10000"))
BATCH_SIZE = int(os.getenv("BATCH_SIZE", "15" if PROVIDER == "ollama" else "40"))  # Ajan 1: tek çağrıdaki kayıt (yerel model: küçük batch)
MAX_REVISIONS = 3        # Ajan 2 <-> Ajan 3 döngüsünün üst sınırı
CONTEXT_CHAR_LIMIT = 30000
