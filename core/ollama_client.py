"""Connect the legacy agent's chat call to the local llama.cpp router."""

import http.client
import json
from urllib.parse import urlsplit

from local_agent.settings import CONFIG

DEFAULT_MODEL = "gguf-qwen3-5-9b-q5-k-m"
DEFAULT_URL = "http://127.0.0.1:11434"


def _get_discovered_model(url):
    try:
        conn = http.client.HTTPConnection(url.hostname, url.port or 80, timeout=5)
        conn.request("GET", url.path.rstrip("/") + "/models")
        resp = conn.getresponse()
        if resp.status == 200:
            data = json.load(resp.read())
            models = data.get("data", [])
            if models:
                return models[0].get("id")
        conn.close()
    except Exception:
        pass
    return None

def chat(messages, system=None, *, model=DEFAULT_MODEL):
    url = urlsplit(json.loads(CONFIG.read_text()).get("base_url", DEFAULT_URL)
                   if CONFIG.is_file() else DEFAULT_URL)
    
    if model == DEFAULT_MODEL:
        model = _get_discovered_model(url) or DEFAULT_MODEL

    if (url.scheme != "http" or url.hostname not in ("localhost", "127.0.0.1", "::1")
            or url.username is not None or url.password is not None):
        raise ValueError("llama.cpp mora biti na lokalnem naslovu HTTP.")
    if system:
        messages = [{"role": "system", "content": system}, *messages]
    conn = http.client.HTTPConnection(url.hostname, url.port or 80, timeout=120)
    try:
        base_path = url.path.rstrip("/")
        api_path = base_path if base_path.endswith("/v1") else base_path + "/v1"
        conn.request("POST", api_path + "/chat/completions", json.dumps({
            "model": model, "messages": messages, "stream": False, "max_tokens": 1024,
            "chat_template_kwargs": {"enable_thinking": False},
        }), {"Content-Type": "application/json"})
        response = conn.getresponse()
        if response.status != 200:
            raise ValueError(f"llama.cpp je vrnil HTTP {response.status} za model {model}.")
        data = json.load(response)
    except http.client.HTTPException as error:
        raise ValueError("Povezava z llama.cpp je bila prekinjena.") from error
    finally:
        conn.close()

    choices = data.get("choices") or []
    content = choices[0].get("message", {}).get("content") if choices else None
    if not isinstance(content, str) or not content.strip():
        raise ValueError("llama.cpp ni vrnil besedilnega odgovora.")
    return content
