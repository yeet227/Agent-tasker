"""Hardware detection, Windows 10/11 OS identification, and automated multi-size Ollama model provisioning."""

from agent_tasker.models.manager import (
    HARDWARE_TIERS,
    MODEL_CATALOG,
    LocalModelManager,
    detect_windows_os_info,
    update_env_file,
)

__all__ = [
    "HARDWARE_TIERS",
    "MODEL_CATALOG",
    "LocalModelManager",
    "detect_windows_os_info",
    "update_env_file",
]
