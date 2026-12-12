"""FastAPI application for the HomePulse AI MVP."""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

from engine import parse_service_log, triage_symptom, verify_upsell_claim

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
DATA_DIR = Path(os.getenv("DATA_DIR", str(BASE_DIR / "data"))).expanduser()
FEEDBACK_LOG_PATH = DATA_DIR / "feedback_log.jsonl"
FEEDBACK_LOCK = Lock()

if not (STATIC_DIR / "index.html").is_file():
    raise RuntimeError("static/index.html is missing. Restore the frontend before starting HomePulse AI.")

app = FastAPI(
    title="HomePulse AI — Home Care Memory & Triage Copilot",
    description=(
        "A customer-side home-care MVP for service notes, cautious symptom triage, "
        "and evidence checklists for proposed add-ons. It does not connect to service marketplaces."
    ),
    version="1.1.0",
)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ServiceLogRequest(StrictModel):
    note: str = Field(..., min_length=1, max_length=1500)
    category: str = Field(default="Auto-detect", max_length=80)
    city: str = Field(default="", max_length=80)
    housing_type: str = Field(default="Renter", max_length=40)
    days_ago: int = Field(default=0, ge=0, le=1095)


class TriageRequest(StrictModel):
    symptom_text: str = Field(..., min_length=1, max_length=1500)
    city: str = Field(default="", max_length=80)
    housing_type: str = Field(default="Renter", max_length=40)
    home_logs: list[dict[str, Any]] = Field(default_factory=list, max_length=50)
    clarifications: dict[str, str] = Field(default_factory=dict, max_length=10)


class UpsellCheckRequest(StrictModel):
    category: str = Field(default="AC Servicing & Repair", max_length=80)
    technician_claim: str = Field(..., min_length=2, max_length=600)
    observed_symptom: str = Field(default="", max_length=600)
    last_service_days: int | None = Field(default=None, ge=0, le=1095)


class FeedbackRequest(StrictModel):
    task_type: str = Field(..., min_length=1, max_length=40)
    helpful: bool
    felt_pushy: bool = False
    decision_confidence: int = Field(default=4, ge=1, le=5)


@app.get("/", include_in_schema=False)
def serve_home() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/health")
def health() -> dict[str, Any]:
    llm_enabled = bool(os.getenv("OPENAI_API_KEY", "").strip())
    return {
        "status": "healthy",
        "app": "HomePulse AI",
        "version": app.version,
        "engine_mode": "deterministic_plus_optional_llm" if llm_enabled else "deterministic_only",
        "optional_llm_enabled": llm_enabled,
        "constraints": {
            "marketplace_account_access": False,
            "scraping": False,
            "automatic_booking": False,
            "professional_messaging": False,
            "pricing_or_discount_changes": False,
            "service_notes_persisted_by_app": False,
            "triage_requests_persisted_by_app": False,
            "structured_feedback_persisted": True,
            "feedback_free_text_collected": False,
        },
        "privacy_note": (
            "Service notes and triage text are processed for the request and are not saved by this app. "
            "Structured feedback is saved. If OPENAI_API_KEY is configured, unfamiliar symptom text "
            "and limited context may be sent to the configured OpenAI API for refinement. Hosting-provider logs are separate."
        ),
    }


@app.post("/api/log-service")
def api_log_service(req: ServiceLogRequest) -> dict[str, Any]:
    return parse_service_log(
        note=req.note,
        category=req.category,
        city=req.city,
        housing_type=req.housing_type,
        days_ago=req.days_ago,
    )


@app.post("/api/triage")
def api_triage(req: TriageRequest) -> dict[str, Any]:
    return triage_symptom(
        symptom_text=req.symptom_text,
        city=req.city,
        housing_type=req.housing_type,
        home_logs=req.home_logs,
        clarifications=req.clarifications,
    )


@app.post("/api/verify-upsell")
def api_verify_upsell(req: UpsellCheckRequest) -> dict[str, Any]:
    return verify_upsell_claim(
        category=req.category,
        technician_claim=req.technician_claim,
        observed_symptom=req.observed_symptom,
        last_service_days=req.last_service_days,
    )


@app.post("/api/feedback")
def api_feedback(req: FeedbackRequest) -> dict[str, Any]:
    """Persist only structured ratings; no free-text comments or home notes."""
    entry = {
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "task_type": req.task_type,
        "helpful": req.helpful,
        "felt_pushy": req.felt_pushy,
        "decision_confidence": req.decision_confidence,
    }
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        with FEEDBACK_LOCK:
            with FEEDBACK_LOG_PATH.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except OSError as exc:
        raise HTTPException(status_code=503, detail="Feedback storage is temporarily unavailable.") from exc
    return {"status": "recorded", "stored_fields": list(entry.keys()), "free_text_stored": False}
