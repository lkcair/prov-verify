"""Which model backends the lab can use. Each framework builds its own model object from these."""

import os

DEFAULT = os.environ.get("LAB_PROVIDER", "claude-cli")

# per-role model choice: strong for writing and verifying, quick for routing and searching
ROLES = {
    "claude-cli": {"coordinator": "haiku", "analyst": "sonnet", "writer": "sonnet", "verifier": "opus",
                   "searcher": "sonnet", "judge": "haiku"},
    "openrouter": {"coordinator": os.environ.get("LAB_OR_FAST", "anthropic/claude-haiku-5.5"),
                   "analyst": os.environ.get("LAB_OR_MODEL", "anthropic/claude-sonnet-5.5"),
                   "writer": os.environ.get("LAB_OR_MODEL", "anthropic/claude-sonnet-5.5"),
                   "verifier": os.environ.get("LAB_OR_STRONG", "anthropic/claude-opus-5.5"),
                   "searcher": os.environ.get("LAB_OR_MODEL", "anthropic/claude-sonnet-5.5"),
                   "judge": os.environ.get("LAB_OR_FAST", "anthropic/claude-haiku-5.5")},
    "gemini": {"coordinator": "gemini-3.8-flash", "analyst": "gemini-3.8-flash", "writer": "gemini-3.8-pro",
               "verifier": "gemini-3.8-pro", "searcher": "gemini-3.8-flash", "judge": "gemini-3.8-flash"},
}


def available():
    out = {"claude-cli": bool(os.environ.get("LAB_BRIDGE_TOKEN"))}
    out["openrouter"] = bool(os.environ.get("OPENROUTER_API_KEY"))
    out["gemini"] = bool(os.environ.get("GOOGLE_API_KEY") or os.environ.get("GEMINI_API_KEY"))
    return out


def model_for(provider, role):
    provider = provider or DEFAULT
    if provider not in ROLES:
        raise ValueError(f"unknown provider {provider}")
    name = ROLES[provider][role]
    if provider == "openrouter" and name.startswith("openai/"):
        raise ValueError("OpenAI models are not used by this deployment")
    return name
