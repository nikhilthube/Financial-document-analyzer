"""Configuration for a single, trusted team's workspace."""
from dataclasses import dataclass, field
import json
import os
from typing import Mapping


@dataclass(frozen=True)
class Settings:
    db_url: str = "sqlite:///./docops-dev.sqlite"
    broker_url: str = "redis://localhost:6379/0"
    operator_token: str = ""
    reviewers: Mapping[str, str] = field(default_factory=dict)
    ocr: str = "off"
    ai_key: str = ""
    ai_model: str = "gemini-2.5-flash"
    page_limit: int = 20

    @classmethod
    def from_env(cls):
        reviewers = json.loads(os.getenv("DOC_REVIEW_TOKENS", "{}"))
        if not isinstance(reviewers, dict) or not all(
                isinstance(n, str) and 0 < len(n) <= 80 and isinstance(t, str) and t for n, t in reviewers.items()):
            raise ValueError("DOC_REVIEW_TOKENS must map reviewer names to nonempty token strings.")
        if len(set(reviewers.values())) != len(reviewers):
            raise ValueError("Reviewer tokens must be distinct.")
        token = os.getenv("DOC_API_TOKEN", "")
        if token and token in reviewers.values():
            raise ValueError("The operator token must differ from reviewer tokens.")
        ocr = os.getenv("DOC_OCR", "off").lower()
        if ocr not in {"off","paddle"}:
            raise ValueError("DOC_OCR must be off or paddle.")
        return cls(db_url=os.getenv("DATABASE_URL", cls.db_url), broker_url=os.getenv("CELERY_BROKER_URL", cls.broker_url),
                   operator_token=token, reviewers=reviewers, ocr=ocr, ai_key=os.getenv("GEMINI_API_KEY", ""),
                   ai_model=os.getenv("GEMINI_MODEL", cls.ai_model))
