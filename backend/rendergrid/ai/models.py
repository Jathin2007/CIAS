"""Model catalogue. RenderGrid lists and can unload models; it never downloads,
replaces or deletes them."""

from rendergrid.ai import client
from rendergrid.config import get_settings

# Decisions for models known to be installed on this machine. Anything else installed
# is listed as "not approved". Approval only changes after a measured memory test.
POLICY = {
    "qwen2.5:3b": ("enabled", "Default model: about 1.9 GB on disk, 2–3 GB loaded; fits beside transcoding."),
    "gemma4:latest": ("disabled", "About 9.6 GB. Disabled until a memory test shows it fits next to the media "
                                  "workers on this 16 GB machine."),
    "qwen3.6:latest": ("excluded", "About 23 GB: larger than this machine's memory. Never used by RenderGrid."),
}


def catalogue() -> dict:
    s = get_settings()
    try:
        tags = client.get_json("/api/tags").get("models", [])
        loaded = {m["name"]: m for m in client.get_json("/api/ps").get("models", [])}
        reachable = True
    except client.AIError:
        tags, loaded, reachable = [], {}, False
    models = []
    for m in tags:
        name = m.get("name")
        status, note = POLICY.get(name, ("not approved", "Installed, but not evaluated for RenderGrid."))
        lm = loaded.get(name)
        models.append({
            "name": name, "size_bytes": m.get("size"), "family": (m.get("details") or {}).get("family"),
            "parameters": (m.get("details") or {}).get("parameter_size"),
            "quantization": (m.get("details") or {}).get("quantization_level"),
            "status": status, "note": note, "active": name == s.ollama_model,
            "loaded": lm is not None, "loaded_bytes": lm.get("size") if lm else None,
            "expires_at": lm.get("expires_at") if lm else None,
        })
    return {"reachable": reachable, "active_model": s.ollama_model, "num_ctx": s.ai_num_ctx,
            "keep_alive": s.ai_keep_alive, "max_concurrent": 1, "models": models}
