"""Validated local memory policy shared by CLI, Web and the Agent."""
from dataclasses import dataclass
import os


@dataclass(frozen=True)
class MemoryConfig:
    enabled: bool = True
    user_id: str = ""
    max_items: int = 500
    max_chars: int = 2000
    recall_limit: int = 5
    half_life_days: float = 90
    retention_days: int = 0

    def __post_init__(self):
        if not 1 <= self.max_items <= 10000 or not 1 <= self.max_chars <= 10000:
            raise ValueError("Invalid memory capacity")
        if not 1 <= self.recall_limit <= 10 or self.half_life_days <= 0 or self.retention_days < 0:
            raise ValueError("Invalid memory retrieval/retention policy")

    @classmethod
    def from_env(cls):
        # This app is explicitly local/single-person. Never accept this identity from HTTP input.
        return cls(user_id=os.environ.get("MINI_MEMORY_USER_ID", "local-owner"),
                   enabled=os.environ.get("MINI_MEMORY_ENABLED", "1") != "0",
                   retention_days=int(os.environ.get("MINI_MEMORY_RETENTION_DAYS", "0")))

    def configurable(self, thread_id: str) -> dict:
        return {"thread_id": thread_id, **({"user_id": self.user_id} if self.user_id else {})}
