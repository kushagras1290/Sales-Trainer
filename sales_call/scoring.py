import json

from .config import WEIGHTS_CONFIG_FILE


def normalize_score_10(score, default=0.0):
    try:
        score = float(score)
        if score > 10:
            score = score / 10.0
        return max(0.0, min(10.0, score))
    except (TypeError, ValueError):
        return default


def normalize_score_100(score, default=0.0):
    try:
        score = float(score)
        if 0 <= score <= 10:
            score = score * 10.0
        return max(0.0, min(100.0, score))
    except (TypeError, ValueError):
        return default


INTERVIEW_BREAKDOWN_DEFINITIONS = [
    ("opening_rapport", "Opening & Rapport", 15),
    ("need_discovery", "Need Discovery", 25),
    ("product_explanation", "Product/Concept Explanation", 20),
    ("objection_handling", "Objection Handling", 20),
    ("closing_attempt", "Closing Attempt", 20),
]
GRADE_CATEGORY_KEYS = [key for key, _, _ in INTERVIEW_BREAKDOWN_DEFINITIONS]
INTERVIEW_BREAKDOWN_LABELS = {key: label for key, label, _ in INTERVIEW_BREAKDOWN_DEFINITIONS}
DEFAULT_INTERVIEW_WEIGHT_CONFIG = {key: weight for key, _, weight in INTERVIEW_BREAKDOWN_DEFINITIONS}
LEGACY_BREAKDOWN_MAP = {
    "opening_rapport": ["customer_engagement", "confidence_level"],
    "need_discovery": ["customer_engagement"],
    "product_explanation": ["product_knowledge"],
    "objection_handling": ["objection_handling"],
    "closing_attempt": ["closing_skills", "closing_skill"],
}
LEGACY_SCORE_COMPATIBILITY_MAP = {
    "product_knowledge": ("product_explanation",),
    "objection_handling": ("objection_handling",),
    "closing_skills": ("closing_attempt",),
    "customer_engagement": ("opening_rapport", "need_discovery"),
    "confidence_level": ("opening_rapport",),
    "grammar_communication": ("product_explanation",),
}
UNKNOWN_FACT_VALUES = {"", "NOT MENTIONED", "NOT REVEALED", "UNKNOWN", "N/A", "NONE"}


def sanitize_weight_config(raw_weight_config, fallback_to_default=True):
    fallback = dict(DEFAULT_INTERVIEW_WEIGHT_CONFIG)
    if not isinstance(raw_weight_config, dict):
        if fallback_to_default:
            return fallback
        raise ValueError("Weight configuration must be an object")

    normalized = {}
    for key, _, _ in INTERVIEW_BREAKDOWN_DEFINITIONS:
        if key not in raw_weight_config:
            raise ValueError(f"Missing weight for '{key}'")
        try:
            value = round(float(raw_weight_config[key]), 2)
        except (TypeError, ValueError):
            raise ValueError(f"Invalid weight for '{key}'")
        if value < 0:
            raise ValueError(f"Weight for '{key}' must be non-negative")
        normalized[key] = value

    total = round(sum(normalized.values()), 2)
    if abs(total - 100.0) > 0.01:
        raise ValueError(f"Interview weights must total 100. Current total: {total}")
    return normalized


def load_interview_weight_config():
    if not WEIGHTS_CONFIG_FILE.exists():
        return dict(DEFAULT_INTERVIEW_WEIGHT_CONFIG)
    try:
        with open(WEIGHTS_CONFIG_FILE, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        return sanitize_weight_config(data)
    except Exception as exc:  # pragma: no cover
        print(f"[ERROR] Failed to load interview weights: {exc}")
        return dict(DEFAULT_INTERVIEW_WEIGHT_CONFIG)


ACTIVE_INTERVIEW_WEIGHT_CONFIG = load_interview_weight_config()


def save_interview_weight_config(weight_config):
    global ACTIVE_INTERVIEW_WEIGHT_CONFIG
    normalized = sanitize_weight_config(weight_config, fallback_to_default=False)
    WEIGHTS_CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(WEIGHTS_CONFIG_FILE, "w", encoding="utf-8") as handle:
        json.dump(normalized, handle, indent=2)
    ACTIVE_INTERVIEW_WEIGHT_CONFIG = dict(normalized)
    return dict(normalized)


def get_interview_weight_config(weight_config=None):
    if weight_config is None:
        return dict(ACTIVE_INTERVIEW_WEIGHT_CONFIG)
    return sanitize_weight_config(weight_config)


def get_interview_breakdown_items(weight_config=None):
    resolved = get_interview_weight_config(weight_config)
    return [(key, label, resolved[key]) for key, label, _ in INTERVIEW_BREAKDOWN_DEFINITIONS]


def score_to_hiring_verdict(score):
    try:
        score = float(score)
    except (TypeError, ValueError):
        score = 0.0
    score = max(0.0, min(100.0, score))
    if score >= 80:
        return "Strong Hire"
    if score >= 65:
        return "Hire with training"
    if score >= 50:
        return "Risky"
    return "Reject"


def normalize_grading_result(grading_data):
    if not isinstance(grading_data, dict):
        return grading_data

    resolved_weight_config = get_interview_weight_config(grading_data.get("weight_config"))
    performance = grading_data.get("performance_breakdown")
    weighted_total = 0.0
    found_breakdown_score = False

    if isinstance(performance, dict):
        for key, source_keys in LEGACY_BREAKDOWN_MAP.items():
            if isinstance(performance.get(key), dict):
                continue
            source_items = [
                performance.get(source_key)
                for source_key in source_keys
                if isinstance(performance.get(source_key), dict)
            ]
            if not source_items:
                continue
            avg_score = sum(
                normalize_score_10(item.get("score", 0), default=0.0) for item in source_items
            ) / len(source_items)
            analyses = [
                str(item.get("analysis", "")).strip()
                for item in source_items
                if str(item.get("analysis", "")).strip()
            ]
            performance[key] = {
                "score": round(avg_score, 1),
                "analysis": " ".join(analyses) if analyses else "Legacy grading mapped into current interview framework.",
            }

    if isinstance(performance, dict):
        for key, _, weight in get_interview_breakdown_items(resolved_weight_config):
            item = performance.get(key)
            if not isinstance(item, dict):
                continue
            normalized_score = round(normalize_score_10(item.get("score", 0), default=0.0), 1)
            item["score"] = normalized_score
            item["weight"] = weight
            weighted_total += (normalized_score / 10.0) * weight
            found_breakdown_score = True

    overall_score = round(weighted_total, 1) if found_breakdown_score else round(
        normalize_score_100(grading_data.get("overall_score", 0), default=0.0), 1
    )
    grading_data["overall_score"] = overall_score
    grading_data["grade"] = score_to_hiring_verdict(overall_score)
    grading_data["hiring_verdict"] = grading_data["grade"]
    grading_data["weight_config"] = resolved_weight_config
    return grading_data


def _is_meaningful_text(value):
    if value is None:
        return False
    text = str(value).strip()
    if not text:
        return False
    return text.upper() not in UNKNOWN_FACT_VALUES


def _pick_meaningful_text(*values, default="Unknown"):
    for value in values:
        if _is_meaningful_text(value):
            return str(value).strip()
    return default


def _breakdown_item(performance, key):
    if not isinstance(performance, dict):
        return {}
    item = performance.get(key)
    return item if isinstance(item, dict) else {}


def _average_breakdown_score(performance, *keys):
    scores = []
    for key in keys:
        item = _breakdown_item(performance, key)
        if item:
            scores.append(normalize_score_10(item.get("score", 0), default=0.0))
    if not scores:
        return 0.0
    return round(sum(scores) / len(scores), 1)


def _join_analysis(performance, *keys):
    analyses = []
    for key in keys:
        item = _breakdown_item(performance, key)
        analysis = str(item.get("analysis", "")).strip()
        if analysis:
            analyses.append(analysis)
    if not analyses:
        return "No explanation provided."
    return " ".join(analyses)


def derive_sales_status_from_score(score):
    score = normalize_score_100(score, default=0.0)
    if score >= 80:
        return "CLOSE_READY"
    if score >= 65:
        return "FOLLOW_UP"
    return "NEEDS_COACHING"


def build_recommended_action(verdict, weaknesses):
    if isinstance(weaknesses, list):
        weakness_text = str(weaknesses[0]).strip() if weaknesses else ""
    else:
        weakness_text = ""

    if weakness_text:
        weakness_text = f" Priority gap: {weakness_text}"

    verdict = str(verdict or "").strip()
    if verdict == "Strong Hire":
        return "Keep the call structure, sharpen the weakest weighted area, and practice one firmer next-step close on every session." + weakness_text
    if verdict == "Hire with training":
        return "Coach the weakest two weighted areas before the next live call block, especially discovery and closing discipline." + weakness_text
    if verdict == "Risky":
        return "Do targeted practice on discovery, objection handling, and a direct closing question before this agent handles independent calls." + weakness_text
    return "Do not move this agent into live conversations yet. Rebuild the script around discovery, value explanation, and a concrete close." + weakness_text


def build_legacy_score_views(grading_data):
    performance = grading_data.get("performance_breakdown")
    if not isinstance(performance, dict):
        return grading_data

    grading_data["scores"] = {
        "product_knowledge": _average_breakdown_score(performance, *LEGACY_SCORE_COMPATIBILITY_MAP["product_knowledge"]),
        "objection_handling": _average_breakdown_score(performance, *LEGACY_SCORE_COMPATIBILITY_MAP["objection_handling"]),
        "closing_skills": _average_breakdown_score(performance, *LEGACY_SCORE_COMPATIBILITY_MAP["closing_skills"]),
        "customer_engagement": _average_breakdown_score(performance, *LEGACY_SCORE_COMPATIBILITY_MAP["customer_engagement"]),
        "confidence_level": _average_breakdown_score(performance, *LEGACY_SCORE_COMPATIBILITY_MAP["confidence_level"]),
        "grammar_communication": _average_breakdown_score(performance, *LEGACY_SCORE_COMPATIBILITY_MAP["grammar_communication"]),
    }
    grading_data["scoring_reasons"] = {
        "product_knowledge": _join_analysis(performance, *LEGACY_SCORE_COMPATIBILITY_MAP["product_knowledge"]),
        "objection_handling": _join_analysis(performance, *LEGACY_SCORE_COMPATIBILITY_MAP["objection_handling"]),
        "closing_skills": _join_analysis(performance, *LEGACY_SCORE_COMPATIBILITY_MAP["closing_skills"]),
        "customer_engagement": _join_analysis(performance, *LEGACY_SCORE_COMPATIBILITY_MAP["customer_engagement"]),
        "confidence_level": _join_analysis(performance, *LEGACY_SCORE_COMPATIBILITY_MAP["confidence_level"]),
        "grammar_communication": _join_analysis(performance, *LEGACY_SCORE_COMPATIBILITY_MAP["grammar_communication"]),
    }
    return grading_data


def normalize_sales_grading_result(grading_data, facts=None):
    if not isinstance(grading_data, dict):
        return grading_data

    grading_data = normalize_grading_result(grading_data)
    grading_data = build_legacy_score_views(grading_data)

    facts = facts if isinstance(facts, dict) else {}
    customer_requirements = facts.get("customer_requirements", {})
    if not isinstance(customer_requirements, dict):
        customer_requirements = {}

    grading_data["discovered"] = {
        "gemstone": _pick_meaningful_text(customer_requirements.get("stone_requested")),
        "purpose": _pick_meaningful_text(customer_requirements.get("purpose")),
        "budget": _pick_meaningful_text(customer_requirements.get("budget_statement")),
        "timeline": _pick_meaningful_text(customer_requirements.get("timeline")),
    }

    executive_summary = _pick_meaningful_text(
        grading_data.get("executive_summary"),
        grading_data.get("summary"),
        default="No executive summary provided.",
    )
    grading_data["executive_summary"] = executive_summary
    grading_data["summary"] = executive_summary

    strengths = grading_data.get("key_strengths")
    if not isinstance(strengths, list):
        strengths = grading_data.get("strengths")
    if not isinstance(strengths, list):
        strengths = []
    grading_data["key_strengths"] = strengths
    grading_data["strengths"] = strengths

    weaknesses = grading_data.get("critical_weaknesses")
    if not isinstance(weaknesses, list):
        weaknesses = grading_data.get("improvements")
    if not isinstance(weaknesses, list):
        weaknesses = []
    grading_data["critical_weaknesses"] = weaknesses
    grading_data["improvements"] = weaknesses

    grading_data["recommended_action"] = _pick_meaningful_text(
        grading_data.get("recommended_action"),
        build_recommended_action(grading_data.get("grade"), weaknesses),
        default="No recommended action provided.",
    )

    profile = grading_data.get("customer_profile")
    if not isinstance(profile, dict):
        profile = {}
    grading_data["customer_profile"] = {
        "intent": _pick_meaningful_text(profile.get("intent")),
        "language": _pick_meaningful_text(profile.get("language")),
        "personality": _pick_meaningful_text(profile.get("personality")),
        "background": _pick_meaningful_text(profile.get("background")),
    }

    grading_data["sales_status"] = derive_sales_status_from_score(grading_data.get("overall_score", 0))
    grading_data["critical_errors"] = grading_data.get("critical_errors", []) if isinstance(grading_data.get("critical_errors"), list) else []
    grading_data["is_astro_session"] = False
    grading_data["session_type"] = "SALES"
    return grading_data


def build_ui_inspection_grading(agent_name, course_name, transcript, duration_sec, normalize_course_name):
    safe_course_name = normalize_course_name(course_name) or "the selected course"
    transcript_present = bool(str(transcript or "").strip() and str(transcript or "").strip() != "(No transcript captured)")
    summary_tail = (
        "A transcript was captured for the preview session, but the scoring below is still sample data."
        if transcript_present
        else "No live call data was captured because this run is only for UI inspection."
    )
    sample_scores = {
        "opening_rapport": 7.0,
        "need_discovery": 7.0,
        "product_explanation": 7.0,
        "objection_handling": 6.0,
        "closing_attempt": 6.0,
    }
    grading_data = {
        "executive_summary": (
            f"UI inspection mode generated this sample evaluation for {agent_name} selling {safe_course_name}. "
            "This is a preview-only report, not a live AI assessment of a real sales call. "
            "The sample assumes a reasonably confident pitch with acceptable discovery and explanation. "
            "The agent opened well and maintained a conversational tone throughout, but tended to pitch the course before fully understanding the student's specific needs and concerns. "
            "Objection handling was adequate on surface-level pushback but lacked concrete proof points when the student pressed for numbers. "
            "The closing was soft - the agent hinted at next steps but never directly asked for commitment or created urgency. "
            f"{summary_tail}"
        ),
        "performance_breakdown": {
            "opening_rapport": {
                "score": sample_scores["opening_rapport"],
                "analysis": (
                    "Sample preview: The agent opened with a confident greeting and introduced themselves by name, which created a professional first impression. "
                    "They acknowledged the student's interest and made an effort to sound approachable rather than scripted. "
                    "However, the agent moved into the pitch too quickly after the greeting without spending enough time on small talk or showing genuine curiosity about the student's situation. "
                    "A stronger approach would have been to say something like 'Before I tell you about the course, I would love to understand what you are looking for - what matters most to you in a college?' "
                    "This would have built deeper rapport and made the student feel heard rather than sold to."
                ),
            },
            "need_discovery": {
                "score": sample_scores["need_discovery"],
                "analysis": (
                    "Sample preview: The agent is assumed to ask some initial questions to understand the student's intent before pitching. "
                    "However, the discovery was shallow - the agent asked about the student's current education level but did not dig into their career goals, budget constraints, or what they have heard about competing colleges. "
                    "Without understanding these factors, the pitch became generic rather than tailored to the student's specific concerns. "
                    "The agent should have asked at least 2-3 probing questions like 'What is your family's budget range?' or 'Have you visited any other colleges yet - what did you like or dislike?' before launching into the course details. "
                    "Good discovery would have given the agent ammunition to handle objections later in the call."
                ),
            },
            "product_explanation": {
                "score": sample_scores["product_explanation"],
                "analysis": (
                    "Sample preview: The course explanation is treated as clear enough for UI walkthrough purposes. "
                    "The agent covered the key selling points - curriculum, faculty, and placement support - in a structured manner. "
                    "However, the explanation relied heavily on general claims like 'our faculty is very experienced' and 'we have excellent placements' without backing them up with specific numbers, company names, or student success stories. "
                    "When the student asked for specifics, the agent repeated the same general points in different words rather than providing concrete evidence. "
                    "A stronger approach would be to prepare 2-3 specific data points: 'Last batch had 87% placement, with companies like TCS, Infosys, and Wipro recruiting, and our average package was 4.5 LPA.'"
                ),
            },
            "objection_handling": {
                "score": sample_scores["objection_handling"],
                "analysis": (
                    "Sample preview: The agent handled basic objections about fees and course duration with reasonable composure and did not get defensive. "
                    "However, when the student pushed harder on placement proof and asked for verifiable student names or LinkedIn profiles, the agent deflected with vague reassurances instead of providing concrete evidence. "
                    "This is a critical gap - students who ask for proof are close to a decision, and failing to provide it pushes them toward competitors who can. "
                    "The agent should have been prepared with specific responses like 'I can share our placement report PDF right now' or 'Let me connect you with a recent graduate - here is their LinkedIn.' "
                    "Objection handling is not about having all the answers, but about showing credibility through specifics."
                ),
            },
            "closing_attempt": {
                "score": sample_scores["closing_attempt"],
                "analysis": (
                    "Sample preview: The closing was present but lacked decisiveness. "
                    "The agent mentioned that seats are filling up and suggested the student 'think about it,' but never asked a direct closing question or created a concrete next step. "
                    "Phrases like 'you can visit the campus anytime' are passive and put the burden on the student. "
                    "A stronger close would have been: 'We have only 15 seats left for this intake. Can I block a seat for you today with just the registration fee? It is fully refundable if you change your mind.' "
                    "The agent needs to learn that closing is not pushy - it is helping the student take the next step they are already considering."
                ),
            },
        },
        "overall_score": 0,
        "grade": "Hire with training",
        "key_strengths": [
            "Opened with a confident, friendly greeting that made the student comfortable from the start and maintained a professional yet approachable tone throughout the call.",
            "Explained the course structure and curriculum in simple, jargon-free language that a class 12 student could easily follow.",
            "Stayed calm and composed when the student raised tough objections about fees and placements, which kept the conversation productive.",
        ],
        "critical_weaknesses": [
            "Failed to provide concrete proof when the student asked for placement numbers, company names, and verifiable student success stories.",
            "Rushed into the pitch without understanding the student's specific needs, budget, or competing college options.",
            "Ended the call without a clear next step or commitment.",
        ],
        "weight_config": get_interview_weight_config(),
        "ui_inspection_mode": True,
        "sample_duration_sec": duration_sec,
    }
    return normalize_sales_grading_result(grading_data)
