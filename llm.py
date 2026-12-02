"""Tek LLM giriş noktası: sağlayıcı seçilebilir (anthropic | ollama), JSON zorunlu, parse hatasında yeniden dener.
Rol bazlı geçersiz kılma: LLM_PROVIDER_<ROL> ve MODEL_<ROL>  (ROL = RESEARCHER | PM | REVIEWER)"""
import os, re, json, config
MOCK = os.getenv("LLM_MODE") == "mock"
MAX_JSON_RETRIES = 2

def _provider(role):
    return os.getenv(f"LLM_PROVIDER_{role.upper()}", config.PROVIDER) if role else config.PROVIDER

def _model(role, provider):
    if role and os.getenv(f"MODEL_{role.upper()}"): return os.environ[f"MODEL_{role.upper()}"]
    return config.OLLAMA_MODEL if provider == "ollama" else config.MODEL

def _anthropic(system, user, model, max_tokens):
    import anthropic                      # sadece gerekirse import edilir; Ollama kullanıcısı SDK kurmak zorunda değil
    r = anthropic.Anthropic().messages.create(model=model, max_tokens=max_tokens, system=system,
                                              messages=[{"role": "user", "content": user}])
    return "".join(b.text for b in r.content if b.type == "text")

def _ollama(system, user, model, max_tokens):
    import requests
    try:
        r = requests.post(f"{config.OLLAMA_URL}/api/chat", timeout=config.OLLAMA_TIMEOUT, json={
            "model": model, "stream": False, "format": "json",
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "options": {"temperature": 0, "seed": 42, "num_ctx": config.OLLAMA_NUM_CTX, "num_predict": max_tokens}})
    except requests.ConnectionError:
        raise RuntimeError(f"Ollama'ya bağlanılamadı ({config.OLLAMA_URL}). `ollama serve` çalışıyor mu?")
    if r.status_code == 404:
        raise RuntimeError(f"Model bulunamadı: {model}. Önce `ollama pull {model}` çalıştırın.")
    r.raise_for_status()
    return r.json()["message"]["content"]

def call_json(system: str, user: str, retries: int = 2, max_tokens: int = 4000, role: str | None = None) -> dict:
    if not isinstance(retries, int) or isinstance(retries, bool) or not 0 <= retries <= MAX_JSON_RETRIES:
        raise ValueError(f"retries must be between 0 and {MAX_JSON_RETRIES}.")
    provider = _provider(role)
    if provider not in ("anthropic", "ollama"): raise ValueError(f"Bilinmeyen LLM_PROVIDER: {provider}")
    model, fn = _model(role, provider), (_ollama if provider == "ollama" else _anthropic)
    sys = system + "\n\nYALNIZCA geçerli JSON döndür. Açıklama, markdown çiti veya ön yazı ekleme."
    last = None
    for _ in range(retries + 1):
        txt = fn(sys, user, model, max_tokens)
        try:
            if not isinstance(txt, str):
                raise ValueError("LLM response content must be text.")
            m = re.search(r"\{.*\}", txt, re.S)
            result = json.loads(m.group(0) if m else "")
            if not isinstance(result, dict):
                raise ValueError("JSON response root must be an object.")
            return result
        except ValueError as e:
            last = e
            user += "\n\nÖnceki yanıt geçersiz JSON idi. Sadece JSON döndür."
    raise RuntimeError(f"LLM ({provider}/{model}) geçerli JSON üretemedi: {last}")
