import os
from pathlib import Path

from fpdf import FPDF

from .config import REPORTS_DIR as reports_dir
from .content import PERSONALITIES
from .scoring import get_interview_breakdown_items, normalize_score_100, score_to_hiring_verdict
from .storage import sessions

def sanitize_text(text, ascii_only=False):
    """Sanitize text for PDF - keep unicode, just clean problematic chars"""
    if not text:
        return ""
    text = str(text)

    # Replace chars that cause issues
    replacements = {
        "\u2013": "-",   # en dash
        "\u2014": "-",   # em dash
        "\u201c": '"',   # left double quote
        "\u201d": '"',   # right double quote
        "\u2018": "'",   # left single quote
        "\u2019": "'",   # right single quote
        "\u2026": "...", # ellipsis
        "\u00a0": " ",   # non-breaking space
        "\u200b": "",    # zero-width space
        "\ufeff": "",    # byte-order mark
        "\x00": "",      # null bytes
    }
    for old_char, new_char in replacements.items():
        if old_char:
            text = text.replace(old_char, new_char)
    
    if ascii_only:
        # For ASCII-only fonts, replace unicode chars
        text = text.encode('ascii', 'replace').decode('ascii')
    
    return text


def setup_pdf_with_unicode():
    """Create PDF with Unicode font support"""
    pdf = FPDF()
    pdf.set_auto_page_break(auto=True, margin=15)
    pdf.set_margins(left=15, top=15, right=15)
    
    # Check for local font first (bundled with app on persistent disk)
    local_font = Path("/var/data/fonts/NotoSans-Regular.ttf")
    local_font_bold = Path("/var/data/fonts/NotoSans-Bold.ttf")
    
    # Try local bundled font
    if local_font.exists():
        try:
            pdf.add_font("UniFont", "", str(local_font), uni=True)
            if local_font_bold.exists():
                pdf.add_font("UniFont", "B", str(local_font_bold), uni=True)
            else:
                pdf.add_font("UniFont", "B", str(local_font), uni=True)
            return pdf, "UniFont"
        except Exception:
            pass
    
    # Try system fonts (Linux)
    font_paths = [
        ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
        ("/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf", "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf"),
    ]
    
    for font_regular, font_bold in font_paths:
        if Path(font_regular).exists():
            try:
                pdf.add_font("UniFont", "", font_regular, uni=True)
                if Path(font_bold).exists():
                    pdf.add_font("UniFont", "B", font_bold, uni=True)
                else:
                    pdf.add_font("UniFont", "B", font_regular, uni=True)
                return pdf, "UniFont"
            except Exception:
                continue
    
    # Fallback to Helvetica (built-in, ASCII only)
    return pdf, "Helvetica"


def download_fonts():
    """Download Noto Sans font for Unicode support (run once on startup)"""
    fonts_dir = Path("/var/data/fonts")
    fonts_dir.mkdir(exist_ok=True, parents=True)
    
    font_file = fonts_dir / "NotoSans-Regular.ttf"
    if font_file.exists():
        return True
    
    try:
        import urllib.request
        # Try multiple CDN sources
        urls = [
            ("https://cdn.jsdelivr.net/gh/notofonts/notofonts.github.io/fonts/NotoSans/hinted/ttf/NotoSans-Regular.ttf",
             "https://cdn.jsdelivr.net/gh/notofonts/notofonts.github.io/fonts/NotoSans/hinted/ttf/NotoSans-Bold.ttf"),
            ("https://raw.githubusercontent.com/googlefonts/noto-fonts/main/hinted/ttf/NotoSans/NotoSans-Regular.ttf",
             "https://raw.githubusercontent.com/googlefonts/noto-fonts/main/hinted/ttf/NotoSans/NotoSans-Bold.ttf"),
        ]
        
        for url_regular, url_bold in urls:
            try:
                urllib.request.urlretrieve(url_regular, str(font_file))
                urllib.request.urlretrieve(url_bold, str(fonts_dir / "NotoSans-Bold.ttf"))
                print("[INFO] Downloaded Unicode fonts successfully")
                return True
            except Exception:
                continue
        
        print("[WARN] Could not download fonts. PDF will use ASCII only.")
        return False
    except Exception as e:
        print(f"[WARN] Could not download fonts: {e}. PDF will use ASCII only.")
        return False


# Download fonts on startup
download_fonts()


# COMPLETE UPDATED PDF GENERATION FUNCTION
# Replace the entire generate_pdf_report function with this

def generate_pdf_report(session_id):
    """Generate comprehensive PDF report with ALL evaluation details integrated - SAFE VERSION"""
    session = sessions[session_id]
    grading = session.get("grading", {})
    personality = PERSONALITIES.get(session.get("personality"), {
        "name": "Unknown",
        "stone_english": "Unknown",
        "stone_hindi": "Unknown"
    })
    duration = max(session.get("duration", 0), 0)  # Prevent negative duration
    trainee_name = session.get("trainee_name", "Unknown")
    
    # Safe getter for nested dictionaries
    def safe_get(obj, path, default="N/A"):
        """Safely get nested dictionary values with default fallback"""
        if not isinstance(obj, dict):
            return default
        keys = path.split('.')
        current = obj
        for key in keys:
            if isinstance(current, dict):
                current = current.get(key)
                if current is None:
                    return default
            else:
                return default
        return current if current is not None else default
    
    # Validate scores exist and are in range
    def safe_score(score, default=0):
        """Ensure score is valid number between 0-10."""
        try:
            score = float(score)
            if score > 10:
                score = score / 10.0
            return max(0, min(10, score))
        except (TypeError, ValueError):
            return default

    def safe_score_100(score, default=0):
        """Ensure score is valid number between 0-100."""
        try:
            return max(0, min(100, normalize_score_100(score, default=default)))
        except (TypeError, ValueError):
            return default
    
    pdf, font_name = setup_pdf_with_unicode()
    ascii_only = font_name == "Helvetica"
    pdf.add_page()
    
    def clean(text):
        """Clean text for PDF rendering"""
        if text is None:
            return "N/A"
        return sanitize_text(str(text), ascii_only=ascii_only)
    
    effective_width = pdf.w - pdf.l_margin - pdf.r_margin
    
    # ==================== PAGE 1: SUMMARY ====================
    
    # Header
    pdf.set_font(font_name, "B", 22)
    pdf.set_text_color(51, 51, 51)
    pdf.cell(0, 12, "Sales Training Report", ln=True, align="C")
    
    # Trainee Name
    pdf.set_font(font_name, "B", 14)
    pdf.set_text_color(102, 126, 234)
    pdf.cell(0, 8, clean(f"Trainee: {trainee_name}"), ln=True, align="C")
    
    # Mode (Amateur/Pro)
    mode = session.get("mode", "Amateur")
    pdf.set_font(font_name, "", 10)
    pdf.set_text_color(120, 120, 120)
    
    created_at = session.get('created_at', '')
    date_str = created_at[:10] if created_at else 'Unknown'
    pdf.cell(0, 6, f"Mode: {mode} | Duration: {duration//60}m {duration%60}s | Date: {date_str}", ln=True, align="C")
    pdf.ln(8)
    
    # Overall Score with validation
    overall_score = safe_score_100(grading.get("overall_score", 0))
    verdict = grading.get("hiring_verdict") or score_to_hiring_verdict(overall_score)

    pdf.set_font(font_name, "B", 48)
    if overall_score >= 80:
        pdf.set_text_color(39, 174, 96)
    elif overall_score >= 65:
        pdf.set_text_color(241, 196, 15)
    else:
        pdf.set_text_color(231, 76, 60)
    pdf.cell(0, 20, f"{overall_score:.1f}/100", ln=True, align="C")
    
    pdf.set_font(font_name, "B", 12)
    
    # Sales Status
    sales_status = grading.get("sales_status", "NEEDS_COACHING")
    is_astro_session = grading.get("is_astro_session", False)

    # Determine sales status color
    if sales_status == "CLOSE_READY":
        status_color = (39, 174, 96)
    elif sales_status == "FOLLOW_UP":
        status_color = (241, 196, 15)
    else:
        status_color = (231, 76, 60)

    # Combine on one line: "Overall Score - Verdict: Hire with training | Sales Status: FOLLOW_UP"
    grade_text = f"Overall Score - Verdict: {clean(verdict)}  |  "
    status_text = f"Sales Status: {sales_status}"

    # Calculate total width and center position
    pdf.set_text_color(120, 120, 120)
    grade_width = pdf.get_string_width(grade_text)
    pdf.set_text_color(*status_color)
    status_width = pdf.get_string_width(status_text)
    total_width = grade_width + status_width

    # Center the combined text
    x_start = (pdf.w - total_width) / 2
    pdf.set_x(x_start)

    # Print grade part in gray
    pdf.set_text_color(120, 120, 120)
    pdf.cell(grade_width, 6, grade_text, ln=False)

    # Print status part in its color
    pdf.set_text_color(*status_color)
    pdf.cell(status_width, 6, status_text, ln=True)
    pdf.ln(5)

    # Session Type indicator for astro sessions
    if is_astro_session:
        pdf.set_font(font_name, "", 10)
        pdf.set_text_color(138, 43, 226)
        pdf.cell(0, 6, "Astrology Consultation Session - Budget/Buying Readiness not applicable", ln=True, align="C")
        pdf.ln(3)

    # Why Sales Status
    if sales_status != "CLOSE_READY":
        pdf.set_font(font_name, "B", 12)
        pdf.set_text_color(231, 76, 60)
        pdf.cell(0, 8, f"Why this conversation is {sales_status}", ln=True)
        pdf.set_font(font_name, "", 10)
        pdf.set_text_color(80, 80, 80)

        status_reasons = []
        scores_data = grading.get("scores", {})

        if scores_data.get("closing_skills", 0) < 6:
            status_reasons.append(f"Closing skills are weak ({scores_data.get('closing_skills', 0):.1f}/10) - next steps and conversion push were not clear enough.")
        if scores_data.get("objection_handling", 0) < 6:
            status_reasons.append(f"Objection handling is weak ({scores_data.get('objection_handling', 0):.1f}/10) - customer concerns were not handled with enough specificity.")
        if scores_data.get("product_knowledge", 0) < 6:
            status_reasons.append(f"Product knowledge is low ({scores_data.get('product_knowledge', 0):.1f}/10) - product facts need stronger accuracy and depth.")
        if scores_data.get("customer_engagement", 0) < 6:
            status_reasons.append(f"Customer engagement is weak ({scores_data.get('customer_engagement', 0):.1f}/10) - discovery and conversational flow need improvement.")
        if scores_data.get("confidence_level", 0) < 6:
            status_reasons.append(f"Confidence level is low ({scores_data.get('confidence_level', 0):.1f}/10) - delivery sounded hesitant or uncertain.")
        if scores_data.get("grammar_communication", 0) < 6:
            status_reasons.append(f"Grammar & communication are weak ({scores_data.get('grammar_communication', 0):.1f}/10) - clarity and language quality reduced trust.")

        if not status_reasons:
            status_reasons.append("Execution needs tighter product clarity and stronger commitment to next steps for consistent conversion.")

        for reason in status_reasons:
            pdf.set_x(pdf.l_margin + 5)
            pdf.multi_cell(effective_width - 10, 5, f"- {reason}")
        pdf.ln(3)

    pdf.ln(5)
    # Summary
    pdf.set_font(font_name, "B", 12)
    pdf.set_text_color(51, 51, 51)
    pdf.cell(0, 8, "Executive Summary", ln=True)
    pdf.set_font(font_name, "", 10)
    pdf.set_text_color(80, 80, 80)
    summary = clean(grading.get("executive_summary") or grading.get("summary", "N/A"))
    pdf.set_x(pdf.l_margin)
    pdf.multi_cell(effective_width, 5, summary)
    pdf.ln(5)
    
    # Performance Breakdown
    pdf.set_font(font_name, "B", 12)
    pdf.set_text_color(51, 51, 51)
    pdf.cell(0, 8, "Performance Breakdown", ln=True)
    
    performance_breakdown = grading.get("performance_breakdown", {})
    scores = grading.get("scores", {})
    using_weighted_breakdown = isinstance(performance_breakdown, dict) and bool(performance_breakdown)
    
    pdf.set_font(font_name, "", 10)
    if using_weighted_breakdown:
        for key, label, weight in get_interview_breakdown_items(grading.get("weight_config")):
            item = performance_breakdown.get(key)
            if not isinstance(item, dict):
                continue
            score = safe_score(item.get("score", 0))
            if score >= 8:
                pdf.set_text_color(39, 174, 96)
            elif score >= 6.5:
                pdf.set_text_color(241, 196, 15)
            else:
                pdf.set_text_color(231, 76, 60)
            pdf.cell(120, 6, f"  {label} ({weight}%)")
            pdf.cell(0, 6, f"{score:.1f}/10", ln=True)
    else:
        labels = {
            "product_knowledge": "Product Knowledge",
            "objection_handling": "Objection Handling",
            "closing_skills": "Closing Skills",
            "customer_engagement": "Customer Engagement",
            "confidence_level": "Confidence Level",
            "grammar_communication": "Grammar & Communication"
        }
        for key, label in labels.items():
            score = safe_score(scores.get(key, 0))
            if score >= 7.5:
                pdf.set_text_color(39, 174, 96)
            elif score >= 5:
                pdf.set_text_color(241, 196, 15)
            else:
                pdf.set_text_color(231, 76, 60)
            pdf.cell(100, 6, f"  {label}")
            pdf.cell(0, 6, f"{score:.1f}/10", ln=True)
    pdf.ln(5)
    
    # ==================== SCORING BREAKDOWN - WHY EACH SCORE ====================
    pdf.set_font(font_name, "B", 12)
    pdf.set_text_color(51, 51, 51)
    pdf.cell(0, 8, "Scoring Breakdown - Why These Scores?", ln=True)
    pdf.ln(2)
    
    pdf.set_font(font_name, "", 9)
    pdf.set_text_color(120, 120, 120)
    if using_weighted_breakdown:
        pdf.multi_cell(
            effective_width,
            4,
            "Note: Weighted 5-parameter rubric applied: Opening & Rapport (15%), Need Discovery (25%), Product/Concept Explanation (20%), Objection Handling (20%), and Closing Attempt (20%)."
        )
    elif is_astro_session:
        pdf.multi_cell(effective_width, 4, "Note: Astrology consultation scoring applied. Budget and Buying Readiness not evaluated for handoff sessions.")
    else:
        pdf.multi_cell(effective_width, 4, "Note: Standard 6-parameter rubric applied: Product Knowledge, Objection Handling, Closing Skills, Customer Engagement, Confidence Level, and Grammar & Communication.")
    pdf.ln(3)
    
    scoring_reasons = grading.get("scoring_reasons", {})
    
    if using_weighted_breakdown:
        for key, label, weight in get_interview_breakdown_items(grading.get("weight_config")):
            item = performance_breakdown.get(key)
            if not isinstance(item, dict):
                continue
            score_value = safe_score(item.get("score", 0))
            pdf.set_font(font_name, "B", 10)
            pdf.set_text_color(52, 152, 219)
            pdf.cell(0, 6, f"{label} ({weight}% | {score_value:.1f}/10):", ln=True)
            pdf.set_font(font_name, "", 9)
            pdf.set_text_color(80, 80, 80)
            reason = clean(item.get("analysis", "No explanation provided"))
            pdf.multi_cell(effective_width, 4, f"  {reason}")
            pdf.ln(2)
    else:
        scoring_sections = [
            ("product_knowledge", "Product Knowledge"),
            ("objection_handling", "Objection Handling"),
            ("closing_skills", "Closing Skills"),
            ("customer_engagement", "Customer Engagement"),
            ("confidence_level", "Confidence Level"),
            ("grammar_communication", "Grammar & Communication"),
        ]

        for score_key, label in scoring_sections:
            pdf.set_font(font_name, "B", 10)
            pdf.set_text_color(52, 152, 219)
            score_value = safe_score(scores.get(score_key, 0))
            pdf.cell(0, 6, f"{label} ({score_value:.1f}/10):", ln=True)
            pdf.set_font(font_name, "", 9)
            pdf.set_text_color(80, 80, 80)
            reason = clean(scoring_reasons.get(score_key, 'No explanation provided'))
            pdf.multi_cell(effective_width, 4, f"  {reason}")
            pdf.ln(2)
        
        ai_error = scoring_reasons.get('ai_behavior_error', '')
        if ai_error and ai_error != 'No explanation provided' and 'AI customer broke character' in ai_error:
            pdf.set_font(font_name, "B", 10)
            pdf.set_text_color(231, 76, 60)
            pdf.cell(0, 6, "AI Behavior Error Detected:", ln=True)
            pdf.set_font(font_name, "", 9)
            pdf.set_text_color(80, 80, 80)
            pdf.multi_cell(effective_width, 4, f"  {clean(ai_error)}")
    
    pdf.ln(5)
    
    # ==================== CUSTOMER ANALYSIS (flows on same page if room) ====================
    
    pdf.set_font(font_name, "B", 14)
    pdf.set_text_color(51, 51, 51)
    pdf.cell(0, 8, "CUSTOMER ANALYSIS", ln=True, align="C")
    pdf.ln(3)
    
    # Customer Profile - only show section if there's data
    customer_profile = session.get("customer_profile", {})
    has_profile_data = customer_profile and any(v for v in customer_profile.values() if v and str(v).strip() and str(v).strip() not in ['N/A', 'Unknown', ''])
    
    if has_profile_data:
        pdf.set_font(font_name, "B", 12)
        pdf.set_text_color(128, 0, 128)
        pdf.cell(0, 6, "Customer Profile (Hidden Metadata)", ln=True)
        pdf.set_font(font_name, "", 10)
        pdf.set_text_color(80, 80, 80)
        pdf.cell(0, 5, f"Intent Level: {clean(customer_profile.get('intent', 'N/A'))}", ln=True)
        pdf.cell(0, 5, f"Language Style: {clean(customer_profile.get('language', 'N/A'))}", ln=True)
        pdf.cell(0, 5, f"Personality Type: {clean(customer_profile.get('personality', 'N/A'))}", ln=True)
        pdf.multi_cell(effective_width, 5, f"Background: {clean(customer_profile.get('background', 'N/A'))}")
        pdf.cell(0, 5, f"Hidden Budget: {clean(customer_profile.get('hidden_budget', 'N/A'))}", ln=True)
        pdf.ln(3)
    
    # Customer Persona - only show if there's actual meaningful data
    customer_persona = grading.get("customer_persona", {})
    has_persona_data = customer_persona and any(v for v in customer_persona.values() if v and str(v).strip() and str(v).strip() not in ['N/A', 'Unknown', ''])
    
    if has_persona_data:
        pdf.set_font(font_name, "B", 12)
        pdf.set_text_color(51, 51, 51)
        pdf.cell(0, 6, "Customer Persona (Behavioral Analysis)", ln=True)
        pdf.set_font(font_name, "", 10)
        pdf.set_text_color(80, 80, 80)
        
        pdf.cell(0, 5, f"Funnel Stage: {clean(customer_persona.get('funnel', 'N/A'))}", ln=True)
        pdf.cell(0, 5, f"Language: {clean(customer_persona.get('language', 'N/A'))}", ln=True)
        pdf.cell(0, 5, f"Emotional State: {clean(customer_persona.get('emotion', 'N/A'))}", ln=True)
        discount_asked = customer_persona.get('asked_discount', False)
        pdf.cell(0, 5, f"Asked for Discount: {'Yes' if discount_asked else 'No'}", ln=True)
        pdf.ln(3)
    
    # Information Discovered
    pdf.set_font(font_name, "B", 12)
    pdf.set_text_color(51, 51, 51)
    pdf.cell(0, 6, "Information Discovered by Agent", ln=True)
    pdf.set_font(font_name, "", 10)
    pdf.set_text_color(80, 80, 80)
    
    discovered = grading.get("discovered", {})
    
    # Helper function for labeled multi-line fields
    def print_labeled_field(label, value):
        """Print a label: value pair that wraps properly for long text"""
        text = f"{label}: {clean(value)}"
        pdf.set_x(pdf.l_margin)
        pdf.multi_cell(effective_width, 5, text)
    
    print_labeled_field("Gemstone", discovered.get('gemstone', 'Unknown'))
    print_labeled_field("Purpose", discovered.get('purpose', 'Unknown'))
    print_labeled_field("Budget", discovered.get('budget', 'Unknown'))
    print_labeled_field("Timeline", discovered.get('timeline', 'Unknown'))
    
    # Handle preferences - filter out redundant info already shown above
    prefs = discovered.get('preferences', {})
    if isinstance(prefs, dict):
        # Exclude keys that are already displayed above
        redundant_keys = {'purpose', 'budget', 'timeline', 'budget_statement'}
        filtered_prefs = {k: v for k, v in prefs.items() if k not in redundant_keys and v}
        
        if filtered_prefs:
            # Print each preference on its own line for readability
            for key, value in filtered_prefs.items():
                # Format key nicely (snake_case to Title Case)
                formatted_key = key.replace('_', ' ').title()
                print_labeled_field(formatted_key, value)
    elif prefs and str(prefs).strip() and str(prefs) != 'Unknown':
        print_labeled_field("Preferences", str(prefs))
    
    pdf.ln(3)
    
    # ==================== REQUIREMENTS VS RESPONSE - only show if data exists ====================
    
    customer_reqs = grading.get("customer_requirements", {})
    agent_resp = grading.get("agent_response", {})
    
    # Check if there's actual meaningful data
    has_reqs_data = customer_reqs and any(v for v in customer_reqs.values() if v and (isinstance(v, list) and len(v) > 0) or (isinstance(v, str) and v.strip() and v.strip() not in ['Not specified', 'N/A', '']))
    has_resp_data = agent_resp and any(v for v in agent_resp.values() if v and (isinstance(v, list) and len(v) > 0) or (isinstance(v, str) and v.strip() and v.strip() not in ['Not specified', 'N/A', '']))
    
    if has_reqs_data or has_resp_data:
        pdf.set_font(font_name, "B", 12)
        pdf.set_text_color(153, 51, 153)
        pdf.cell(0, 6, "CUSTOMER REQUIREMENTS VS AGENT RESPONSE", ln=True, align="C")
        pdf.ln(2)
        
        # What Customer Asked For
        pdf.set_font(font_name, "B", 11)
        pdf.set_fill_color(230, 230, 230)
        pdf.set_text_color(51, 51, 51)
        pdf.cell(0, 7, "What Customer Asked For:", ln=True, fill=True)
        pdf.set_font(font_name, "", 10)
        pdf.set_text_color(80, 80, 80)
        
        requested_stone = clean(customer_reqs.get('requested_stone', 'Not specified'))
        pdf.cell(0, 5, f"  Stone/Origin: {requested_stone}", ln=True)
        
        requested_specs = customer_reqs.get('requested_specs', [])
        if requested_specs:
            pdf.cell(0, 5, "  Specific Requirements:", ln=True)
            for spec in requested_specs[:8]:
                pdf.set_x(pdf.l_margin + 8)
                pdf.multi_cell(effective_width - 8, 5, clean(f"- {spec}"))
        
        key_questions = customer_reqs.get('key_questions', [])
        if key_questions:
            pdf.cell(0, 5, "  Key Questions Asked:", ln=True)
            for q in key_questions[:5]:
                pdf.set_x(pdf.l_margin + 8)
                pdf.multi_cell(effective_width - 8, 5, clean(f"- {q}"))
        
        pdf.ln(3)
        
        # What Agent Provided
        pdf.set_font(font_name, "B", 11)
        pdf.set_fill_color(230, 230, 230)
        pdf.set_text_color(51, 51, 51)
        pdf.cell(0, 7, "What Agent Actually Provided:", ln=True, fill=True)
        pdf.set_font(font_name, "", 10)
        pdf.set_text_color(80, 80, 80)
        
        recommended_stone = clean(agent_resp.get('recommended_stone', 'Not specified'))
        pdf.cell(0, 5, f"  Stone/Origin: {recommended_stone}", ln=True)
        
        provided_specs = agent_resp.get('provided_specs', [])
        if provided_specs:
            pdf.cell(0, 5, "  Specifications Provided:", ln=True)
            for spec in provided_specs[:8]:
                pdf.set_x(pdf.l_margin + 8)
                pdf.multi_cell(effective_width - 8, 5, clean(f"- {spec}"))
        
        answers_given = agent_resp.get('answers_given', [])
        if answers_given:
            pdf.cell(0, 5, "  Answers Given:", ln=True)
            for ans in answers_given[:5]:
                pdf.set_x(pdf.l_margin + 8)
                pdf.multi_cell(effective_width - 8, 5, clean(f"- {ans}"))
        
        pdf.ln(3)
    
    # ==================== CRITICAL ISSUES - only show if there are issues ====================
    
    requirement_gaps = grading.get("requirement_gaps", [])
    critical_errors = grading.get("critical_errors", [])
    
    if requirement_gaps or critical_errors:
        pdf.set_font(font_name, "B", 12)
        pdf.set_text_color(231, 76, 60)
        pdf.cell(0, 6, "CRITICAL ISSUES & ERRORS", ln=True, align="C")
        pdf.ln(2)
        
        # Requirement Gaps
        if requirement_gaps:
            pdf.set_font(font_name, "B", 13)
            pdf.set_text_color(231, 76, 60)
            pdf.cell(0, 8, f"Critical Issues Found: {len(requirement_gaps)}", ln=True)
            pdf.ln(2)
            
            for idx, gap in enumerate(requirement_gaps[:15], 1):
                gap_type = gap.get('type', 'ISSUE')
                severity = gap.get('severity', 'MEDIUM')
                
                # Severity color
                if severity == "HIGH":
                    pdf.set_fill_color(255, 230, 230)
                    pdf.set_text_color(231, 76, 60)
                elif severity == "MEDIUM":
                    pdf.set_fill_color(255, 250, 230)
                    pdf.set_text_color(241, 196, 15)
                else:
                    pdf.set_fill_color(230, 240, 255)
                    pdf.set_text_color(52, 152, 219)
                
                pdf.set_font(font_name, "B", 10)
                pdf.cell(0, 6, f"Issue #{idx}: [{gap_type}] - Severity: {severity}", ln=True, fill=True)
                
                pdf.set_font(font_name, "", 9)
                pdf.set_text_color(60, 60, 60)
                
                customer_asked = clean(gap.get('customer_asked', 'N/A'))
                agent_provided = clean(gap.get('agent_provided', 'N/A'))
                impact = clean(gap.get('impact', 'N/A'))
                
                pdf.set_x(pdf.l_margin + 5)
                pdf.multi_cell(effective_width - 5, 4, f"Customer Asked: {customer_asked}")
                pdf.set_x(pdf.l_margin + 5)
                pdf.multi_cell(effective_width - 5, 4, f"Agent Provided: {agent_provided}")
                pdf.set_x(pdf.l_margin + 5)
                pdf.multi_cell(effective_width - 5, 4, f"Impact: {impact}")
                pdf.ln(3)
            
            pdf.ln(3)
        
        # Critical Errors
        if critical_errors:
            pdf.set_font(font_name, "B", 13)
            pdf.set_text_color(231, 76, 60)
            pdf.cell(0, 8, f"Critical Errors: {len(critical_errors)}", ln=True)
            pdf.ln(2)
            
            pdf.set_font(font_name, "", 10)
            pdf.set_text_color(231, 76, 60)
            for idx, error in enumerate(critical_errors[:12], 1):
                pdf.set_x(pdf.l_margin)
                pdf.multi_cell(effective_width, 5, clean(f"{idx}. {error}"))
            
            pdf.ln(3)
    
    # ==================== BUDGET ANALYSIS (skip for astro sessions) ====================
    
    if not is_astro_session:
        budget_analysis = grading.get("budget_analysis", {})
        discovered = grading.get("discovered", {})
        
        pdf.set_font(font_name, "B", 12)
        pdf.set_text_color(52, 152, 219)
        pdf.cell(0, 6, "BUDGET QUALIFICATION ANALYSIS", ln=True)
        
        pdf.set_font(font_name, "", 10)
        
        # Cross-reference: Check if discovered.budget has actual numbers
        discovered_budget = str(discovered.get('budget', '')).strip()
        has_budget_numbers = any(char.isdigit() for char in discovered_budget) or '' in discovered_budget
        
        # Use either budget_analysis flag OR discovered budget with numbers
        was_stated = budget_analysis.get('was_budget_explicitly_stated', False) or (has_budget_numbers and discovered_budget.upper() not in ['NOT REVEALED', 'NOT MENTIONED', 'UNKNOWN', 'N/A', ''])
        
        if was_stated:
            pdf.set_text_color(39, 174, 96)
            pdf.set_font(font_name, "B", 10)
            pdf.cell(0, 6, " Budget WAS explicitly stated by customer", ln=True)
        else:
            pdf.set_text_color(231, 76, 60)
            pdf.set_font(font_name, "B", 10)
            pdf.cell(0, 6, " Budget was NOT explicitly stated by customer", ln=True)
        
        pdf.set_font(font_name, "", 10)
        pdf.set_text_color(80, 80, 80)
        pdf.ln(2)
        
        # Use discovered.budget as fallback if budget_analysis.actual_budget_statement is empty
        actual_statement_raw = budget_analysis.get('actual_budget_statement', '')
        if not actual_statement_raw or actual_statement_raw.lower() in ['not stated', 'n/a', '']:
            actual_statement_raw = discovered_budget if has_budget_numbers else 'Not stated'
        actual_statement = clean(actual_statement_raw)
        
        pdf.set_font(font_name, "B", 9)
        pdf.cell(0, 5, "Actual Budget Statement:", ln=True)
        pdf.set_font(font_name, "", 9)
        pdf.set_x(pdf.l_margin + 5)
        pdf.multi_cell(effective_width - 5, 4, actual_statement)
        pdf.ln(2)
        
        price_inquiries = budget_analysis.get('price_inquiries_mistaken_as_budget', [])
        if price_inquiries:
            pdf.set_font(font_name, "B", 9)
            pdf.set_text_color(241, 196, 15)
            pdf.cell(0, 5, " Price Inquiries Mistaken as Budget:", ln=True)
            pdf.set_font(font_name, "", 9)
            pdf.set_text_color(80, 80, 80)
            for inq in price_inquiries[:5]:
                pdf.set_x(pdf.l_margin + 5)
                pdf.multi_cell(effective_width - 5, 4, clean(f"- \"{inq}\""))
        
        comments = clean(budget_analysis.get('comments', ''))
        if comments:
            pdf.ln(2)
            pdf.set_font(font_name, "B", 9)
            pdf.set_text_color(80, 80, 80)
            pdf.cell(0, 5, "Analysis:", ln=True)
            pdf.set_font(font_name, "", 9)
            pdf.set_x(pdf.l_margin + 5)
            pdf.multi_cell(effective_width - 5, 4, comments)
        
        pdf.ln(5)
    
    # ==================== STRENGTHS & IMPROVEMENTS (same page flow) ====================
    
    pdf.set_font(font_name, "B", 14)
    pdf.set_text_color(51, 51, 51)
    pdf.cell(0, 8, "STRENGTHS & IMPROVEMENTS", ln=True, align="C")
    pdf.ln(3)
    
    # Strengths
    pdf.set_font(font_name, "B", 12)
    pdf.set_text_color(39, 174, 96)
    pdf.cell(0, 6, "Strengths", ln=True)
    pdf.set_font(font_name, "", 10)
    pdf.set_text_color(80, 80, 80)
    
    strengths = grading.get("key_strengths")
    if not isinstance(strengths, list):
        strengths = grading.get("strengths", [])
    if strengths:
        for idx, s in enumerate(strengths[:10], 1):
            pdf.set_x(pdf.l_margin)
            pdf.multi_cell(effective_width, 5, clean(f"{idx}. {s}"))
    else:
        pdf.set_text_color(150, 150, 150)
        pdf.cell(0, 5, "No specific strengths identified", ln=True)
    
    pdf.ln(3)
    
    # Improvements
    pdf.set_font(font_name, "B", 12)
    pdf.set_text_color(231, 76, 60)
    pdf.cell(0, 6, "Detailed Areas to Improve", ln=True)
    pdf.set_font(font_name, "", 10)
    pdf.set_text_color(80, 80, 80)
    
    improvements = grading.get("critical_weaknesses")
    if not isinstance(improvements, list):
        improvements = grading.get("improvements", [])
    if improvements:
        for idx, i in enumerate(improvements[:15], 1):
            pdf.set_x(pdf.l_margin)
            pdf.multi_cell(effective_width, 5, clean(f"{idx}. {i}"))
    else:
        pdf.set_text_color(39, 174, 96)
        pdf.cell(0, 5, "No major improvements needed", ln=True)
    
    pdf.ln(3)
    
    # Recommended Action
    pdf.set_font(font_name, "B", 12)
    pdf.set_text_color(52, 152, 219)
    pdf.cell(0, 6, "Recommended Next Steps", ln=True)
    pdf.set_font(font_name, "", 10)
    pdf.set_text_color(80, 80, 80)
    
    recommended_action = clean(grading.get("recommended_action", "No recommended next step provided."))
    pdf.set_x(pdf.l_margin)
    pdf.multi_cell(effective_width, 5, recommended_action)
    
    # ==================== TRANSCRIPT ====================
    pdf.add_page()
    
    pdf.set_font(font_name, "B", 14)
    pdf.set_text_color(51, 51, 51)
    pdf.cell(0, 8, "COMPLETE CONVERSATION TRANSCRIPT", ln=True, align="C")
    pdf.ln(3)
    
    transcript = session.get("transcript", "No transcript available")
    transcript = clean(transcript)
    
    # Parse transcript to group by speaker turns (not by newlines)
    lines = transcript.split('\n')
    current_speaker = None
    current_text = []
    
    def print_speaker_turn(speaker, text):
        """Print a complete speaker turn with proper formatting"""
        if not text:
            return
        
        full_text = ' '.join(text).strip()
        if not full_text:
            return
        
        if speaker == "CUSTOMER":
            pdf.set_font(font_name, "B", 9)
            pdf.set_text_color(102, 126, 234)
            pdf.set_x(pdf.l_margin)
            pdf.multi_cell(effective_width, 4, f"CUSTOMER: {full_text}")
        elif speaker == "SALES REP":
            pdf.set_font(font_name, "B", 9)
            pdf.set_text_color(39, 174, 96)
            pdf.set_x(pdf.l_margin)
            pdf.multi_cell(effective_width, 4, f"SALES REP: {full_text}")
    
    for line in lines:
        line = line.strip()
        if not line:
            continue
        
        # Check if this line starts a new speaker turn
        if line.startswith("CUSTOMER:") or line.startswith("Customer:"):
            new_speaker = "CUSTOMER"
            text_content = line.replace("CUSTOMER:", "").replace("Customer:", "").strip()
            
            # If speaker changed, print previous speaker's complete turn
            if current_speaker and current_speaker != new_speaker:
                print_speaker_turn(current_speaker, current_text)
                current_text = []
            
            # Add to current speaker's text
            current_speaker = new_speaker
            if text_content:
                current_text.append(text_content)
                
        elif line.startswith("SALES REP:") or line.startswith("Sales Rep:"):
            new_speaker = "SALES REP"
            text_content = line.replace("SALES REP:", "").replace("Sales Rep:", "").strip()
            
            # If speaker changed, print previous speaker's complete turn
            if current_speaker and current_speaker != new_speaker:
                print_speaker_turn(current_speaker, current_text)
                current_text = []
            
            # Add to current speaker's text
            current_speaker = new_speaker
            if text_content:
                current_text.append(text_content)
        else:
            # Continuation of current speaker's text
            if current_speaker and line:
                current_text.append(line)
    
    # Print the last speaker's turn
    if current_speaker:
        print_speaker_turn(current_speaker, current_text)
    
    pdf_path = reports_dir / f"{session_id}.pdf"
    pdf.output(str(pdf_path))
    session["report_path"] = str(pdf_path)
    return str(pdf_path)


download_fonts()
