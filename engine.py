"""HomePulse AI: customer-side home-care memory and cautious triage engine.

The engine uses customer-provided text only. It does not connect to service
marketplaces, book appointments, contact technicians, or persist home notes.
Deterministic safety checks run before any optional LLM fallback.
"""

from __future__ import annotations

import json
import os
import re
import uuid
from datetime import datetime, timezone
from typing import Any

import requests


CITY_CONTEXT = {
    "bengaluru": "Borewell/tanker water can contribute to mineral deposits; local conditions vary by building.",
    "bangalore": "Borewell/tanker water can contribute to mineral deposits; local conditions vary by building.",
    "delhi ncr": "Seasonal dust and high summer cooling demand may affect filters and AC usage.",
    "delhi": "Seasonal dust and high summer cooling demand may affect filters and AC usage.",
    "gurugram": "Construction dust and hard-water conditions can vary significantly by neighbourhood.",
    "noida": "Construction dust and hard-water conditions can vary significantly by neighbourhood.",
    "mumbai": "Coastal humidity and monsoon conditions can contribute to dampness and drainage issues.",
    "pune": "Water hardness, monsoon moisture, and construction dust vary by neighbourhood.",
    "hyderabad": "Some areas experience hard-water scaling; conditions vary by water source.",
    "chennai": "Coastal humidity and salt air can affect exposed outdoor equipment.",
    "kolkata": "High humidity and monsoon conditions can contribute to dampness and drainage issues.",
}

# Trigger only on relatively specific phrases. These checks are intentionally
# conservative and run before category-specific logic or the optional LLM.
ELECTRICAL_EMERGENCY = re.compile(
    r"\b(sparks?|sparking|burning smell|burnt smell|smoke|short circuit|"
    r"electric shock|shock from (?:the )?(?:switch|socket|wire|appliance)|"
    r"melting wire|mcb tripping repeatedly)\b",
    re.IGNORECASE,
)
GAS_EMERGENCY = re.compile(
    r"\b(lpg leak|gas cylinder leak|cooking gas smell|smell of gas|gas smell|"
    r"png leak|piped gas leak|gas stove leak|domestic gas leak|gas leak|gas leaking)\b",
    re.IGNORECASE,
)
WATER_EMERGENCY = re.compile(
    r"\b(burst pipe|flooding|water pouring from ceiling|main line burst|"
    r"sewage overflow|sewage backing up)\b",
    re.IGNORECASE,
)

ALLOWED_LLM_VERDICTS = {
    "DIY_SELF_CHECK_FIRST",
    "MONITOR_NO_BOOKING_NEEDED",
    "PROFESSIONAL_SERVICE_WARRANTED",
}


CATEGORY_PLAYBOOKS: dict[str, dict[str, Any]] = {
    "AC Servicing & Repair": {
        "diy_aftercare": [
            "With the AC switched off, clean removable indoor mesh filters at the interval in the manufacturer's manual; let them dry fully before refitting.",
            "Keep the outdoor unit's air openings clear. Do not open its electrical compartment or touch its fan or refrigerant pipes.",
        ],
        "warranty_window_days": 30,
        "natural_cycle_note": "Cleaning intervals depend on usage, dust, and the manufacturer's guidance. Avoid repeat servicing without a clear symptom.",
        "next_check_trigger": "Re-check if airflow remains weak after filter care, water leaks indoors, unusual noise appears, or cooling performance changes.",
    },
    "Deep Cleaning & Pest Control": {
        "diy_aftercare": [
            "Ventilate the cleaned area as directed by the service provider and product labels.",
            "Use a squeegee or dry cloth on shower glass to reduce water spots; avoid abrasive pads on coated surfaces.",
        ],
        "warranty_window_days": 14,
        "natural_cycle_note": "A repeat deep clean is usually need-based; the right interval depends on household use and the service scope.",
        "next_check_trigger": "Consider follow-up only for a clearly recurring issue or a specific area that was not covered in the original scope.",
    },
    "Plumbing": {
        "diy_aftercare": [
            "For a slow tap, clean a removable aerator only if it unscrews easily; rinse it and refit it without forcing the fitting.",
            "Do not mix drain chemicals or use repeated acid treatments. Follow the fixture and drain manufacturer's instructions.",
        ],
        "warranty_window_days": 30,
        "natural_cycle_note": "Plumbing is generally event-driven; healthy fixtures do not need routine visits on a fixed schedule.",
        "next_check_trigger": "Seek a plumber if a leak persists, water damage spreads, or low flow remains after a simple aerator check.",
    },
    "Electrical": {
        "diy_aftercare": [
            "Do not open switches, sockets, appliances, or electrical panels. Keep overloaded extension boards out of use.",
            "Stop using a socket or appliance that is warm, buzzing, discoloured, or intermittently sparking and contact a qualified electrician.",
        ],
        "warranty_window_days": 30,
        "natural_cycle_note": "Electrical work is event-driven; do not schedule repeat work without a specific fault or inspection finding.",
        "next_check_trigger": "Act promptly for warmth, crackling, flickering, repeated breaker trips, or a burning smell.",
    },
    "Appliance Care (Geyser/RO/Washer)": {
        "diy_aftercare": [
            "Use only the appliance's manufacturer-approved cleaning or maintenance cycle and follow the user manual.",
            "For a geyser or any appliance combining water and mains electricity, do not remove covers or attempt internal repairs.",
        ],
        "warranty_window_days": 30,
        "natural_cycle_note": "Maintenance intervals differ by model, water quality, and usage; follow the appliance manual rather than a generic fixed schedule.",
        "next_check_trigger": "Seek qualified service for leaks, abnormal heating, burning smells, repeated trips, or unusual vibration/noise.",
    },
    "Salon & Grooming": {
        "diy_aftercare": [
            "Follow the provider's product-specific aftercare instructions; avoid applying new or irritating products to freshly treated skin.",
        ],
        "warranty_window_days": 7,
        "natural_cycle_note": "Follow personal preference and provider guidance; there is no required repeat schedule.",
        "next_check_trigger": "Seek appropriate care for a significant or worsening reaction.",
    },
    "General Home Upkeep": {
        "diy_aftercare": [
            "Keep the service date, scope, and any part or product details for reference.",
        ],
        "warranty_window_days": 30,
        "natural_cycle_note": "Only arrange follow-up when a specific issue or manufacturer-recommended maintenance interval calls for it.",
        "next_check_trigger": "Re-check only if the original issue returns or a new symptom appears.",
    },
}


def get_city_note(city: str) -> str:
    """Return broad local context without pretending to know building-level conditions."""
    city_lower = (city or "").strip().lower()
    for key, note in CITY_CONTEXT.items():
        if key in city_lower:
            return note
    return "No city-specific assumption applied. Water quality, humidity, and building conditions vary locally."


def _infer_category(note: str, requested_category: str) -> str:
    if requested_category and requested_category.strip().lower() not in {"auto-detect", "auto detect"}:
        return requested_category.strip()[:80]

    text = note.lower()
    # Use word-aware matching: a naive substring check for "ac" also matches
    # unrelated words such as "back".
    rules = [
        ("AC Servicing & Repair", r"\b(ac|air\s*conditioner|split\s+ac|window\s+ac|aircon|foam\s*jet|compressor)\b"),
        ("Plumbing", r"\b(tap|aerator|pipe|flush|sink|drain|plumb|geyser\s+pressure\s+valve)\b"),
        ("Electrical", r"\b(switch|socket|fan|mcb|wiring|light|electric|doorbell|regulator)\b"),
        ("Appliance Care (Geyser/RO/Washer)", r"\b(geyser|ro|water\s+purifier|washing\s+machine|fridge|appliance)\b"),
        ("Deep Cleaning & Pest Control", r"\b(bathroom|kitchen|sofa|chimney|deep\s+clean|cleaning|pest|cockroach|stain)\b"),
        ("Salon & Grooming", r"\b(salon|facial|hair|wax|groom)\b"),
    ]
    for category, pattern in rules:
        if re.search(pattern, text):
            return category
    return "General Home Upkeep"


def parse_service_log(
    note: str,
    category: str = "Auto-detect",
    city: str = "",
    housing_type: str = "Unspecified",
    days_ago: int = 0,
) -> dict[str, Any]:
    """Turn a user-entered service note into a structured, client-storable record."""
    clean_note = re.sub(r"\s+", " ", (note or "")).strip()
    if len(clean_note) < 8:
        return {
            "status": "needs_input",
            "message": "Please add a little more detail about what was serviced or what the technician said.",
        }

    safe_days_ago = max(0, min(1095, int(days_ago)))
    inferred_category = _infer_category(clean_note, category)
    lower_note = clean_note.lower()
    watch_items: list[str] = []

    if any(word in lower_note for word in ("drain", "bent", "drip", "pipe")):
        if "ac" in lower_note or "air conditioner" in lower_note:
            watch_items.append("AC drainage was mentioned. Watch for indoor water leakage and contact the provider if it recurs.")
        else:
            watch_items.append("A pipe or drain was mentioned. Watch for recurring blockage, dripping, or visible water damage.")
    if any(word in lower_note for word in ("hard water", "scale", "white deposit", "mineral")):
        watch_items.append("Mineral deposits were mentioned. Use fixture-compatible cleaning methods and avoid harsh acids on stone or coated finishes.")
    if any(word in lower_note for word in ("gas", "pressure", "leak")):
        watch_items.append("A gas, pressure, or leak-related remark was recorded. Confirm the exact system and finding from the service record; do not infer a refrigerant or gas diagnosis from this note alone.")
    if any(word in lower_note for word in ("part", "replaced", "valve", "capacitor", "seal")):
        watch_items.append("A component or part was mentioned. Keep the invoice, part details, and any written warranty terms.")
    if not watch_items:
        watch_items.append("No specific watch-out was identified from this note. Keep the service record as a reference.")

    playbook = CATEGORY_PLAYBOOKS.get(inferred_category, CATEGORY_PLAYBOOKS["General Home Upkeep"])
    warranty_days = int(playbook["warranty_window_days"])
    remaining_warranty = max(0, warranty_days - safe_days_ago)
    city_note = get_city_note(city)
    share_card = (
        f"Home Care Log ({inferred_category}): service recorded {safe_days_ago} day(s) ago"
        + (f" in {city}" if city else "")
        + f". Note: {clean_note}. Estimated reference window: {remaining_warranty} day(s) remaining "
        + f"(typical reference: {warranty_days} days; confirm actual provider terms)."
    )

    now = datetime.now(timezone.utc)
    return {
        "status": "ok",
        "engine_mode": "deterministic_grounded",
        "record": {
            "id": f"log_{uuid.uuid4().hex[:12]}",
            "logged_at": now.strftime("%Y-%m-%d"),
            "category": inferred_category,
            "city": city.strip() or "Unspecified",
            "housing_type": (housing_type or "Unspecified")[:40],
            "days_ago": safe_days_ago,
            "summary": clean_note,
            "watch_items": watch_items,
            "diy_aftercare": list(playbook["diy_aftercare"]),
            "typical_warranty_days": warranty_days,
            "remaining_warranty_days_est": remaining_warranty,
            "warranty_disclaimer": "This is an illustrative reference window, not a promise of coverage. Check the actual invoice and provider terms.",
            "natural_cycle_note": playbook["natural_cycle_note"],
            "next_check_trigger": playbook["next_check_trigger"],
            "city_context": city_note,
            "household_share_card": share_card,
        },
    }


def _normalise_logs(home_logs: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """Accept only the small subset of local log fields used by triage."""
    normalised: list[dict[str, Any]] = []
    for item in (home_logs or [])[-50:]:
        if not isinstance(item, dict):
            continue
        record = item.get("record") if isinstance(item.get("record"), dict) else item
        category = str(record.get("category") or "").lower()[:100]
        try:
            days_ago = int(record.get("days_ago", 9999))
        except (TypeError, ValueError, OverflowError):
            continue
        if 0 <= days_ago <= 1095:
            normalised.append({"category": category, "days_ago": days_ago})
    return normalised


def _recent_log_days(logs: list[dict[str, Any]], category_fragment: str) -> int | None:
    matches = [
        item["days_ago"]
        for item in logs
        if category_fragment in item.get("category", "")
    ]
    return min(matches) if matches else None



def _has_non_negated_match(pattern: re.Pattern[str], text: str) -> bool:
    """Ignore simple explicit negations such as 'no sparks' or 'no gas smell'."""
    for match in pattern.finditer(text):
        prefix = text[max(0, match.start() - 28):match.start()]
        if re.search(r"\b(no|not|without|never|isn't|isnt|is\s+not)\s+(?:any\s+)?$", prefix):
            continue
        return True
    return False


def _emergency_response(text: str, city: str) -> dict[str, Any] | None:
    """Return focused emergency guidance; never mixes unrelated hazard instructions."""
    if _has_non_negated_match(ELECTRICAL_EMERGENCY, text):
        hazard = "Possible electrical fire or shock hazard"
        steps = [
            "Move people away from the affected area. Do not touch the appliance, wire, socket, or anyone who may still be in contact with electricity.",
            "If the breaker can be reached without entering the hazard area and without touching wet surfaces, switch off power. Otherwise leave it to emergency responders or a qualified electrician.",
            "Contact local emergency services or a qualified emergency electrician. Do not resume use until the fault has been checked.",
        ]
    elif _has_non_negated_match(GAS_EMERGENCY, text):
        # An explicit AC/refrigerant gas-leak phrase is not a domestic fuel-gas
        # emergency. Avoid triggering the wrong emergency instructions for it.
        refrigerant_context = re.search(
            r"\b(?:ac|air conditioner|refrigerant)\b.{0,30}\bgas leak\b|"
            r"\bgas leak\b.{0,30}\b(?:ac|air conditioner|refrigerant)\b",
            text,
        )
        if refrigerant_context:
            return None
        hazard = "Possible domestic gas leak"
        steps = [
            "Do not operate electrical switches or appliances, use flames, or attempt to locate the leak.",
            "Leave the area and alert others nearby. Close the gas valve only if it is immediately accessible without entering the affected area.",
            "From a safe location, contact your gas supplier's emergency line or local emergency services. Do not re-enter until it is declared safe.",
        ]
    elif _has_non_negated_match(WATER_EMERGENCY, text):
        hazard = "Major water or sewage emergency"
        steps = [
            "Keep people away from the affected area, especially where water may contact electrical equipment.",
            "If the main water isolation valve is safely accessible, shut it off; do not enter a flooded or electrically unsafe area.",
            "Contact building maintenance or an emergency plumber. For sewage overflow, avoid contact and keep children and pets away.",
        ]
    else:
        return None

    return {
        "verdict": "EMERGENCY_SAFETY_ESCALATION",
        "headline": f"Prioritise safety: {hazard}",
        "confidence": 0.98,
        "needs_clarification": False,
        "clarifying_questions": [],
        "assumptions": ["A safety-trigger phrase was detected. This is a precautionary prompt, not a confirmed diagnosis."],
        "reasoning_steps": ["A potential immediate hazard takes priority over routine home-care troubleshooting."],
        "diy_steps": steps,
        "recommended_scope": "Emergency response / qualified local professional. Do not use a routine service booking for an active hazard.",
        "avoid_unnecessary_upsells": ["Focus only on making the area safe; defer unrelated service or replacement recommendations."],
        "city_context": get_city_note(city),
        "engine_mode": "deterministic_safety_guardrail",
    }


def _try_llm_triage(payload: dict[str, Any]) -> dict[str, Any] | None:
    """Optional OpenAI-compatible refinement for unfamiliar symptoms.

    The LLM is not used for known categories or detected emergencies. Any
    malformed or untrusted response is discarded in favour of abstention.
    """
    api_key = os.getenv("OPENAI_API_KEY", "").strip()
    if not api_key:
        return None

    system_prompt = (
        "You are HomePulse AI, a cautious customer-side home-care information assistant. "
        "Use only the supplied facts. Do not claim to diagnose. Do not invent prices, "
        "warranties, laws, or provider policies. Prefer safe observation, clarification, "
        "or no action over paid service. Never instruct the user to open electrical "
        "equipment, touch live wiring, touch AC refrigerant pipes/fans, or dismantle an appliance. "
        "For an unclear symptom, ask questions instead of recommending a service. "
        "Return a single JSON object with keys: verdict, headline, confidence, "
        "reasoning_steps, diy_steps, recommended_scope, avoid_unnecessary_upsells, "
        "clarifying_questions, assumptions. verdict must be one of DIY_SELF_CHECK_FIRST, "
        "MONITOR_NO_BOOKING_NEEDED, PROFESSIONAL_SERVICE_WARRANTED. confidence is 0..1. "
        "All list fields must be arrays of short strings; recommended_scope is a string or null."
    )

    try:
        response = requests.post(
            "https://api.openai.com/v1/chat/completions",
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            json={
                "model": os.getenv("OPENAI_MODEL", "gpt-4o-mini"),
                "temperature": 0.1,
                "response_format": {"type": "json_object"},
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
                ],
            },
            timeout=15,
        )
        response.raise_for_status()
        raw = response.json()["choices"][0]["message"]["content"]
        parsed = json.loads(raw)
    except (requests.RequestException, ValueError, KeyError, TypeError, IndexError):
        return None

    if not isinstance(parsed, dict) or parsed.get("verdict") not in ALLOWED_LLM_VERDICTS:
        return None
    if not isinstance(parsed.get("headline"), str) or not parsed["headline"].strip():
        return None

    list_fields = ("reasoning_steps", "diy_steps", "avoid_unnecessary_upsells", "clarifying_questions", "assumptions")
    for field in list_fields:
        value = parsed.get(field)
        if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
            return None
        parsed[field] = [item.strip()[:400] for item in value[:8] if item.strip()]

    scope = parsed.get("recommended_scope")
    if scope is not None and not isinstance(scope, str):
        return None
    confidence = parsed.get("confidence")
    try:
        confidence_value = float(confidence)
    except (TypeError, ValueError):
        return None
    if not 0.0 <= confidence_value <= 1.0:
        return None

    parsed["headline"] = parsed["headline"].strip()[:240]
    parsed["confidence"] = confidence_value
    parsed["recommended_scope"] = scope[:300] if isinstance(scope, str) else None
    parsed["needs_clarification"] = bool(parsed["clarifying_questions"])
    parsed["city_context"] = get_city_note(str(payload.get("city", "")))
    parsed["engine_mode"] = "openai_llm_with_guardrails"
    return parsed


def triage_symptom(
    symptom_text: str,
    city: str = "",
    housing_type: str = "Renter",
    home_logs: list[dict[str, Any]] | None = None,
    clarifications: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Provide cautious next-step guidance using user text and local service logs."""
    text = re.sub(r"\s+", " ", (symptom_text or "")).strip()
    if len(text) < 8:
        return {
            "verdict": "NEEDS_MORE_INFO",
            "headline": "Tell me what you are noticing",
            "confidence": 0.0,
            "needs_clarification": True,
            "clarifying_questions": [
                "Which room, fixture, or appliance is affected?",
                "What exactly do you see, hear, or smell, and when did it begin?",
            ],
            "assumptions": [],
            "reasoning_steps": ["The description is too brief to guide a responsible next step."],
            "diy_steps": [],
            "recommended_scope": None,
            "avoid_unnecessary_upsells": [],
            "city_context": get_city_note(city),
            "engine_mode": "deterministic_grounded",
        }

    emergency = _emergency_response(text, city)
    if emergency:
        return emergency

    logs = _normalise_logs(home_logs)
    clar = clarifications if isinstance(clarifications, dict) else {}
    lower = text.lower()
    city_note = get_city_note(city)

    is_ac = bool(re.search(r"\b(ac|air\s*conditioner|split\s+ac|indoor\s+unit|compressor|cooling)\b", lower))
    if is_ac:
        recent_ac = _recent_log_days(logs, "ac")
        has_detail = any(term in lower for term in ("airflow", "air flow", "weak air", "filter", "water", "drip", "leak", "warm air", "ice", "noise", "smell", "fan")) or bool(clar)
        if not has_detail:
            return {
                "verdict": "NEEDS_CLARIFICATION",
                "headline": "A few observations will help avoid the wrong AC service",
                "confidence": 0.45,
                "needs_clarification": True,
                "clarifying_questions": [
                    "Is the airflow weak, or is air blowing strongly but not getting cold?",
                    "Is there indoor water leakage, ice, an unusual noise, or a musty smell?",
                    "When was this AC last serviced?",
                ],
                "assumptions": ["The current description does not distinguish an airflow issue from a cooling or drainage issue."],
                "reasoning_steps": ["The correct next step depends on the symptom; a routine cleaning and a repair inspection are not interchangeable."],
                "diy_steps": ["Check that the remote is set to Cool mode and that the temperature setting is appropriate."],
                "recommended_scope": None,
                "avoid_unnecessary_upsells": ["Do not approve a refrigerant refill based only on a verbal suggestion; ask for the test findings and leak evidence."],
                "city_context": city_note,
                "engine_mode": "deterministic_grounded",
            }

        if any(term in lower for term in ("water", "drip", "leaking water")) or str(clar.get("drip", "")).lower() == "yes":
            if recent_ac is not None and recent_ac <= 30:
                headline = f"Ask the original provider about a possible revisit (service logged {recent_ac} day(s) ago)"
                assumption = f"A customer-provided log records AC service {recent_ac} day(s) ago. Actual coverage depends on the invoice and provider terms."
            else:
                headline = "Indoor AC water leakage needs a targeted drain and installation inspection"
                assumption = "Indoor water leakage was reported; the cause cannot be confirmed from text alone."
            return {
                "verdict": "PROFESSIONAL_SERVICE_WARRANTED",
                "headline": headline,
                "confidence": 0.78,
                "needs_clarification": False,
                "clarifying_questions": [],
                "assumptions": [assumption],
                "reasoning_steps": ["A blocked or poorly sloped condensate drain is one possible cause, but an inspection is needed to confirm it."],
                "diy_steps": ["Switch the AC off if water is near electrical fittings. Note where the water appears; do not open the unit or handle wiring."],
                "recommended_scope": "Targeted AC condensate drain / installation inspection. Ask whether the original service's written revisit terms apply before paying for a new service.",
                "avoid_unnecessary_upsells": ["Water dripping alone does not establish that refrigerant is low. Ask for separate evidence before approving refrigerant work."],
                "city_context": city_note,
                "engine_mode": "deterministic_grounded",
            }

        weak_air = any(term in lower for term in ("weak", "airflow", "air flow", "dusty filter", "filter"))
        if recent_ac is not None and recent_ac <= 60 and weak_air:
            return {
                "verdict": "DIY_SELF_CHECK_FIRST",
                "headline": f"Try the manufacturer's filter-cleaning steps first (service logged {recent_ac} day(s) ago)",
                "confidence": 0.86,
                "needs_clarification": False,
                "clarifying_questions": [],
                "assumptions": ["A recent AC service was recorded in the customer-provided home log."],
                "reasoning_steps": ["Weak airflow can be related to a dirty filter. A recent service does not rule out a fault, but it is a reason to avoid automatically repeating a paid cleaning."],
                "diy_steps": ["Switch the AC off and clean only the user-removable mesh filter as described in the manual. Let it dry fully before refitting."],
                "recommended_scope": None,
                "avoid_unnecessary_upsells": ["Do not book repeat foam-jet cleaning solely because airflow feels weak; reassess after safe filter care."],
                "city_context": city_note,
                "engine_mode": "deterministic_cooldown_guardrail",
            }

        if any(term in lower for term in ("warm air", "not cooling at all", "outdoor unit", "compressor", "tripping")) or str(clar.get("airflow", "")).lower() == "strong_warm":
            return {
                "verdict": "PROFESSIONAL_SERVICE_WARRANTED",
                "headline": "Request an AC repair diagnosis rather than assuming routine cleaning will fix it",
                "confidence": 0.80,
                "needs_clarification": False,
                "clarifying_questions": [],
                "assumptions": ["Strong airflow with warm air or a reported outdoor-unit issue may have several causes; no component diagnosis is possible from this description."],
                "reasoning_steps": ["A qualified technician should document the checks before recommending a major component or refrigerant replacement."],
                "diy_steps": ["Check the remote mode and whether the dedicated AC power supply appears normal. Do not open the outdoor unit or touch wiring."],
                "recommended_scope": "AC repair / fault inspection with written findings and an itemised quote before any parts are replaced.",
                "avoid_unnecessary_upsells": ["Ask for the measured fault and leak-test evidence before approving refrigerant work or a compressor/PCB replacement."],
                "city_context": city_note,
                "engine_mode": "deterministic_grounded",
            }

        return {
            "verdict": "DIY_SELF_CHECK_FIRST",
            "headline": "Check the simple settings and filter before booking another service",
            "confidence": 0.72,
            "needs_clarification": False,
            "clarifying_questions": [],
            "assumptions": ["The description does not indicate a specific urgent fault."],
            "reasoning_steps": ["A settings or filter issue is a low-risk first check; persistent symptoms need a proper diagnosis."],
            "diy_steps": ["Confirm Cool mode and clean the removable indoor filter only as described in the manufacturer's manual."],
            "recommended_scope": None,
            "avoid_unnecessary_upsells": ["Do not approve refrigerant top-up or expensive parts without documented diagnostic evidence."],
            "city_context": city_note,
            "engine_mode": "deterministic_grounded",
        }

    # Plumbing and fixture-related symptoms.
    plumbing_terms = ("tap", "aerator", "low water", "water pressure", "water flow", "sink", "drain", "flush", "clog", "white scale", "crust", "geyser")
    if any(term in lower for term in plumbing_terms):
        if "geyser" in lower:
            return {
                "verdict": "PROFESSIONAL_SERVICE_WARRANTED",
                "headline": "Have a qualified technician inspect the geyser; do not open its casing",
                "confidence": 0.84,
                "needs_clarification": False,
                "clarifying_questions": [],
                "assumptions": ["A geyser involves mains electricity and water; internal inspection is not a safe DIY task."],
                "reasoning_steps": ["Slow heating, leakage, or repeated trips can have different causes and require safe testing."],
                "diy_steps": ["You may note the indicator status and how long heating takes, but do not remove covers or touch internal parts."],
                "recommended_scope": "Geyser fault inspection with a written diagnosis and itemised quote before part replacement.",
                "avoid_unnecessary_upsells": ["Ask the technician to identify the failed part and explain why replacement is needed; check the appliance's written warranty."],
                "city_context": city_note,
                "engine_mode": "deterministic_grounded",
            }
        if any(term in lower for term in ("tap", "aerator", "low water", "water pressure", "water flow", "white scale", "crust")):
            return {
                "verdict": "DIY_SELF_CHECK_FIRST",
                "headline": "A removable tap aerator may be the simplest first check",
                "confidence": 0.78,
                "needs_clarification": False,
                "clarifying_questions": [],
                "assumptions": ["This guidance applies only if one tap is affected and the fitting has a removable aerator."],
                "reasoning_steps": ["A blocked outlet screen can reduce flow; low flow across multiple fixtures may point to a wider supply issue."],
                "diy_steps": ["If the aerator unscrews easily by hand, remove and rinse the screen. Do not force stuck fittings or use tools that may damage the finish."],
                "recommended_scope": "Ask a plumber to inspect the tap cartridge or supply if flow remains low, several fixtures are affected, or a leak is present.",
                "avoid_unnecessary_upsells": ["Do not agree to replace the whole mixer tap until the aerator, cartridge, and supply have been checked."],
                "city_context": city_note,
                "engine_mode": "deterministic_grounded",
            }
        if any(term in lower for term in ("drain", "sink", "clog", "slow drain", "smell")):
            return {
                "verdict": "DIY_SELF_CHECK_FIRST",
                "headline": "Check the accessible drain strainer first; avoid harsh drain chemicals",
                "confidence": 0.72,
                "needs_clarification": False,
                "clarifying_questions": [],
                "assumptions": ["No sewage backflow or major flooding was reported."],
                "reasoning_steps": ["Hair or food debris at an accessible strainer can sometimes cause a local slow drain; multiple affected drains may indicate a shared line issue."],
                "diy_steps": ["Remove visible debris from an accessible strainer only. Do not dismantle pipework or mix chemical cleaners."],
                "recommended_scope": "Plumber / building maintenance inspection if the blockage persists or multiple drains are affected.",
                "avoid_unnecessary_upsells": ["Ask whether the issue is inside the flat or in a shared building line before approving work."],
                "city_context": city_note,
                "engine_mode": "deterministic_grounded",
            }

    # Cleaning, kitchen, bathroom, and pest-related issues.
    cleaning_terms = ("bathroom", "glass", "tile", "kitchen", "chimney", "sofa", "move out", "moving out", "deposit", "landlord", "stain", "cockroach", "deep clean")
    if any(term in lower for term in cleaning_terms):
        recent_clean = _recent_log_days(logs, "deep cleaning")
        if recent_clean is None:
            recent_clean = _recent_log_days(logs, "clean")
        if recent_clean is not None and recent_clean <= 45 and not any(term in lower for term in ("move out", "moving out", "deposit", "cockroach")):
            return {
                "verdict": "MONITOR_NO_BOOKING_NEEDED",
                "headline": f"A repeat deep clean may not be needed yet (service logged {recent_clean} day(s) ago)",
                "confidence": 0.79,
                "needs_clarification": False,
                "clarifying_questions": [],
                "assumptions": ["A recent cleaning entry exists in the customer-provided home log."],
                "reasoning_steps": ["Routine daily residue can return after cleaning and does not automatically mean the service failed."],
                "diy_steps": ["Use a surface-compatible cleaner according to its label and test it on a small inconspicuous area first."],
                "recommended_scope": None,
                "avoid_unnecessary_upsells": ["Avoid booking a full-home clean when only one small area needs attention."],
                "city_context": city_note,
                "engine_mode": "deterministic_cooldown_guardrail",
            }
        targeted_scope = "Targeted move-out clean for the specific areas required" if any(term in lower for term in ("move out", "moving out", "deposit", "landlord")) else "Targeted cleaning for the specific room or item affected"
        return {
            "verdict": "PROFESSIONAL_SERVICE_WARRANTED",
            "headline": "Define the exact cleaning scope before booking",
            "confidence": 0.73,
            "needs_clarification": False,
            "clarifying_questions": [],
            "assumptions": [f"Housing context supplied: {housing_type or 'unspecified'}. The exact surface and service scope are not independently verified."],
            "reasoning_steps": ["A room- or item-specific scope can avoid paying for a full-home package when only part of the home needs work."],
            "diy_steps": ["Move valuables and delicate items away from the work area and ask which products will be used on stone, metal, and coated surfaces."],
            "recommended_scope": targeted_scope,
            "avoid_unnecessary_upsells": ["Ask for the rooms, tasks, exclusions, and chemical type in writing before accepting an expanded package."],
            "city_context": city_note,
            "engine_mode": "deterministic_grounded",
        }

    # Non-emergency electrical issues must not prompt DIY electrical work.
    if any(term in lower for term in ("fan", "switch", "socket", "light", "flicker", "regulator", "doorbell", "wiring")):
        return {
            "verdict": "PROFESSIONAL_SERVICE_WARRANTED",
            "headline": "Have a qualified electrician inspect the fault",
            "confidence": 0.80,
            "needs_clarification": False,
            "clarifying_questions": [],
            "assumptions": ["No immediate fire or shock trigger was detected in the wording; electrical faults can still be hazardous."],
            "reasoning_steps": ["Flicker, faulty switches, and fan problems can have several causes that require safe testing."],
            "diy_steps": ["Stop using a faulty or warm socket. Do not open the switchboard, socket, fan regulator, or appliance."],
            "recommended_scope": "Electrician inspection with a clear fault description and itemised quote before parts are replaced.",
            "avoid_unnecessary_upsells": ["Ask for the test result and the reason a part needs replacement; do not approve a whole-appliance replacement based only on a verbal claim."],
            "city_context": city_note,
            "engine_mode": "deterministic_grounded",
        }

    # LLM is only considered for unfamiliar symptoms, with a minimal payload.
    llm_result = _try_llm_triage({
        "symptom": text[:1500],
        "city": (city or "")[:80],
        "housing_type": (housing_type or "")[:40],
        "clarifications": {str(k)[:50]: str(v)[:200] for k, v in list(clar.items())[:10]},
    })
    if llm_result:
        return llm_result

    return {
        "verdict": "NEEDS_CLARIFICATION",
        "headline": "I need a little more context before suggesting a service",
        "confidence": 0.40,
        "needs_clarification": True,
        "clarifying_questions": [
            "Which appliance, room, or fixture is affected?",
            "What changed recently: a leak, noise, smell, low performance, visible damage, or an error code?",
            "Is the issue limited to your home, or are neighbours / other fixtures affected too?",
        ],
        "assumptions": ["The symptom does not match a sufficiently specific rule, so the engine is abstaining rather than guessing."],
        "reasoning_steps": ["A clearer description is needed to avoid suggesting an irrelevant or unnecessary service."],
        "diy_steps": [],
        "recommended_scope": None,
        "avoid_unnecessary_upsells": [],
        "city_context": city_note,
        "engine_mode": "deterministic_grounded_abstain",
    }


def verify_upsell_claim(
    category: str,
    technician_claim: str,
    observed_symptom: str = "",
    last_service_days: int | None = None,
) -> dict[str, Any]:
    """Return a neutral evidence checklist for a proposed add-on or replacement."""
    claim = (technician_claim or "").strip()
    claim_lower = claim.lower()
    symptom_lower = (observed_symptom or "").lower()
    category_lower = (category or "").lower()

    is_refrigerant_claim = any(term in claim_lower for term in ("refrigerant", "gas top up", "gas refill", "gas top-up", "coolant refill")) or (
        "gas" in claim_lower and any(term in category_lower for term in ("ac", "air conditioner"))
    )
    if is_refrigerant_claim:
        flags: list[str] = []
        if "water" in symptom_lower or "drip" in symptom_lower:
            flags.append("Indoor water dripping on its own does not prove low refrigerant; the condensate drain should also be checked.")
        if last_service_days is not None and last_service_days <= 90:
            flags.append("A recent service does not prove or disprove a refrigerant leak. Ask for the current diagnostic evidence and check any written revisit terms.")
        return {
            "claim_assessed": "AC refrigerant refill / top-up",
            "risk_level": "VERIFY WITH TEST RESULTS",
            "red_flags_detected": flags or ["A refill recommendation without a documented leak check is not enough evidence to approve the work."],
            "three_physical_checks": [
                "Ask the qualified technician to document the diagnostic readings and explain the conditions under which they were taken.",
                "Ask where the suspected leak is and what leak-detection method was used.",
                "Ask for the written repair scope and itemised quote; a refill alone does not explain why refrigerant was lost.",
            ],
            "questions_to_ask": [
                "Where is the suspected leak, and can you show me the test result?",
                "Will the leak be repaired and retested before refrigerant is charged?",
            ],
            "recommended_stance": "Do not approve a refill based only on a verbal claim. Request documented evidence and a written repair quote from a qualified technician.",
        }

    if any(term in claim_lower for term in ("compressor", "pcb", "motherboard", "control board")):
        return {
            "claim_assessed": "Major component replacement",
            "risk_level": "SEEK DOCUMENTED DIAGNOSIS / SECOND OPINION",
            "red_flags_detected": ["A high-cost component should not be replaced solely on an unrecorded verbal diagnosis."],
            "three_physical_checks": [
                "Ask for the exact fault code or measured test result supporting the diagnosis.",
                "Ask which alternative causes were ruled out and how they were tested.",
                "Check the appliance's own warranty documents and ask for the failed part and itemised quote to be recorded.",
            ],
            "questions_to_ask": [
                "What specific test shows this component has failed?",
                "Can I have the diagnosis, part details, labour, and warranty terms in writing?",
            ],
            "recommended_stance": "Pause before approving a major replacement. Consider an authorised service centre or independent second opinion, especially when the appliance may still be under warranty.",
        }

    if any(term in claim_lower for term in ("acid", "chemical", "stone polish", "descaler")):
        return {
            "claim_assessed": "Chemical / acid treatment",
            "risk_level": "CHECK SURFACE COMPATIBILITY FIRST",
            "red_flags_detected": ["Strong acids or unsuitable chemicals can damage natural stone, grout, metal plating, and coated finishes."],
            "three_physical_checks": [
                "Identify the exact surface material and finish before treatment.",
                "Ask for the product name and label or safety information.",
                "Confirm surface compatibility and a small-area test before full application.",
            ],
            "questions_to_ask": [
                "Is this product explicitly suitable for this exact stone, metal, and coating?",
                "Can you show the label and confirm how residue will be collected and disposed of?",
            ],
            "recommended_stance": "Do not approve an unknown or strongly acidic treatment on stone or coated fixtures. Require product and surface compatibility information first.",
        }

    return {
        "claim_assessed": claim or f"{category or 'Service'} add-on / part replacement",
        "risk_level": "VERIFY SCOPE AND EVIDENCE",
        "red_flags_detected": ["An extra part or service should be supported by a demonstrable fault and a transparent written quote."],
        "three_physical_checks": [
            "Ask the technician to show the observed fault or relevant test result without putting yourself at risk.",
            "Compare the proposed work with the original booked scope and the appliance's warranty terms.",
            "Request an itemised quote that separates labour, parts, and any taxes or platform charges.",
        ],
        "questions_to_ask": [
            "Why is this work outside the original service scope?",
            "What evidence shows this part or additional service is required?",
        ],
        "recommended_stance": "Pause if the fault, scope, or cost is unclear. Get the diagnosis and quote in writing before approving optional work.",
    }
