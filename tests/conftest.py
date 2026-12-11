"""Shared test setup for the whole suite."""

import os

# LiteLLM otherwise refreshes its model capability table from GitHub on import.
# Tests must run without network and give the same result on every run.
os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")
