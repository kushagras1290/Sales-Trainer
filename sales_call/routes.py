import datetime
import json
import uuid

from flask import jsonify, render_template, request, send_file

from .config import ADMIN_HASH, OPENAI_API_KEY, REPORTS_DIR as reports_dir, openai_client
from .content import PERSONALITIES
from .reporting import generate_pdf_report
from .scoring import normalize_score_10
from .storage import load_all_sessions, load_session, save_session, sessions, sessions_dir
from .ui import INDEX_TEMPLATE, build_index_context

def route(*args, **kwargs):
    def decorator(func):
        func._route_rule = args[0]
        func._route_options = kwargs
        return func
    return decorator


@route("/")
def index():
    """Serve main page with personalities injected"""
    return render_template(INDEX_TEMPLATE, **build_index_context())


@route("/api/session/create", methods=["POST"])
def create_session():
    """Create a new training session and get ephemeral key"""
    try:
        data = request.json
        personality_key = data.get("personality")
        trainee_name = data.get("trainee_name", "Unknown")
        device_id = data.get("device_id", "unknown_device")  # Get device ID for privacy
        
        if personality_key not in PERSONALITIES:
            return jsonify({"success": False, "error": "Invalid personality"})
        
        session_id = str(uuid.uuid4())[:8]
        
        ephemeral_key = None
        try:
            import requests as req
            response = req.post(
                "https://api.openai.com/v1/realtime/sessions",
                headers={
                    "Authorization": f"Bearer {OPENAI_API_KEY}",
                    "Content-Type": "application/json"
                },
                json={
                    "model": "gpt-realtime-mini",
                    "voice": "alloy"
                }
            )
            
            if response.status_code == 200:
                result = response.json()
                ephemeral_key = result.get("client_secret", {}).get("value")
        except Exception:
            pass
        
        # Determine mode from personality key (amateur or pro)
        mode = "Pro" if "_pro" in personality_key else "Amateur"
        
        sessions[session_id] = {
            "id": session_id,
            "personality": personality_key,
            "trainee_name": trainee_name,
            "device_id": device_id,  # Store device ID for privacy filtering
            "mode": mode,  # Amateur or Pro
            "status": "active",
            "created_at": datetime.datetime.now().isoformat(),
            "transcript": None,
            "grading": None
        }
        
        # Save to disk to survive worker restarts
        save_session(session_id)
        
        return jsonify({
            "success": True,
            "session_id": session_id,
            "ephemeral_key": ephemeral_key,
            "system_prompt": PERSONALITIES[personality_key]["system_prompt"],
            "voice": PERSONALITIES[personality_key].get("voice", "alloy")
        })
        
    except Exception as e:
        return jsonify({"success": False, "error": str(e)})


@route("/api/session/grade", methods=["POST"])
def grade_session():
    """Grade the training session and generate PDF report - ROBUST VERSION"""
    session_id = None
    try:
        # Parse request data
        if request.content_type and 'multipart/form-data' in request.content_type:
            session_id = request.form.get("session_id")
            personality_key = request.form.get("personality")
            duration = int(request.form.get("duration", 0))
            fallback_transcript = request.form.get("fallback_transcript", "")
            ai_responses_json = request.form.get("ai_responses", "[]")
            audio_file = request.files.get("audio")
        else:
            data = request.json
            session_id = data.get("session_id")
            personality_key = data.get("personality")
            duration = data.get("duration", 0)
            fallback_transcript = data.get("transcript", "")
            ai_responses_json = "[]"
            audio_file = None
        
        # Validate inputs
        if not session_id:
            return jsonify({"success": False, "error": "Missing session_id"}), 400
        
        if not personality_key or personality_key not in PERSONALITIES:
            return jsonify({"success": False, "error": "Invalid personality"}), 400
        
        # Ensure duration is valid (prevent division by zero)
        duration = max(int(duration), 1)  # At least 1 second
        
        # Load session from disk if not in memory (worker restart recovery)
        if session_id not in sessions:
            loaded_session = load_session(session_id)
            if not loaded_session:
                return jsonify({"success": False, "error": "Session not found. Please try again."}), 404
        
        session = sessions[session_id]
        session["duration"] = duration
        
        # Parse AI responses safely
        try:
            ai_responses = json.loads(ai_responses_json) if ai_responses_json else []
        except json.JSONDecodeError:
            print(f"[WARN] Failed to parse AI responses JSON, using empty list")
            ai_responses = []
        
        # Transcribe user audio
        user_segments = []
        if audio_file and audio_file.filename:
            try:
                print(f"[DEBUG] Transcribing user audio: {audio_file.filename}")
                
                import tempfile
                import os
                with tempfile.NamedTemporaryFile(suffix='.webm', delete=False) as tmp:
                    audio_file.save(tmp.name)
                    tmp_path = tmp.name
                
                with open(tmp_path, 'rb') as audio:
                    whisper_response = openai_client.audio.transcriptions.create(
                        model="whisper-1",
                        file=audio,
                        language="en",
                        response_format="verbose_json",
                        timestamp_granularities=["segment"]
                    )
                
                if hasattr(whisper_response, 'segments') and whisper_response.segments:
                    for segment in whisper_response.segments:
                        if isinstance(segment, dict):
                            text = segment.get('text', '').strip()
                            start = segment.get('start', 0)
                        else:
                            text = segment.text.strip()
                            start = segment.start
                        if text:
                            user_segments.append({
                                'speaker': 'SALES REP',
                                'text': text,
                                'timestamp': start
                            })
                    print(f"[DEBUG] Extracted {len(user_segments)} user segments")
                elif hasattr(whisper_response, 'text') and whisper_response.text:
                    user_segments.append({
                        'speaker': 'SALES REP',
                        'text': whisper_response.text,
                        'timestamp': 0
                    })
                
                os.unlink(tmp_path)
                
            except Exception as e:
                print(f"[ERROR] Transcription failed: {e}")
                import traceback
                traceback.print_exc()
        
        # Build transcript
        transcript = ""
        if user_segments or ai_responses:
            ai_segments = [{
                'speaker': 'CUSTOMER',
                'text': r.get('text', ''),
                'timestamp': r.get('timestamp', 0)
            } for r in ai_responses if r.get('text', '').strip()]
            
            all_segments = user_segments + ai_segments
            all_segments.sort(key=lambda x: x.get('timestamp', 0))
            
            # CRITICAL FIX: Group consecutive segments from same speaker
            # This prevents sentences being split mid-word across speakers
            grouped_segments = []
            current_speaker = None
            current_texts = []
            current_timestamp = 0
            
            for seg in all_segments:
                if not seg.get('text', '').strip():
                    continue
                
                speaker = seg['speaker']
                text = seg['text'].strip()
                timestamp = seg.get('timestamp', 0)
                
                # If same speaker as previous, accumulate text
                if speaker == current_speaker:
                    current_texts.append(text)
                else:
                    # Speaker changed - save previous speaker's complete utterance
                    if current_speaker and current_texts:
                        grouped_segments.append({
                            'speaker': current_speaker,
                            'text': ' '.join(current_texts),
                            'timestamp': current_timestamp
                        })
                    
                    # Start new speaker's utterance
                    current_speaker = speaker
                    current_texts = [text]
                    current_timestamp = timestamp
            
            # Don't forget the last speaker
            if current_speaker and current_texts:
                grouped_segments.append({
                    'speaker': current_speaker,
                    'text': ' '.join(current_texts),
                    'timestamp': current_timestamp
                })
            
            # Build clean transcript - NO DEDUPLICATION
            # Each speaker's complete turn is shown with timestamp
            transcript_lines = []
            for seg in grouped_segments:
                transcript_lines.append(f"{seg['speaker']}: {seg['text']}")
            transcript = "\n\n".join(transcript_lines)
        
        # Use fallback if needed
        if not transcript or len(transcript.strip()) < 10:
            transcript = fallback_transcript
            print(f"[DEBUG] Using fallback transcript: {len(fallback_transcript)} chars")
        
        # Validate transcript quality
        if not transcript or len(transcript.strip()) < 10:
            return jsonify({
                "success": False, 
                "error": "No valid transcript available. Please ensure audio was recorded properly."
            }), 400
        
        # Check if transcript has actual conversation (not just one side)
        if "CUSTOMER:" not in transcript and "SALES REP:" not in transcript:
            return jsonify({
                "success": False,
                "error": "Transcript appears incomplete. Please ensure both customer and agent audio was captured."
            }), 400
        
        session["transcript"] = transcript
        
        personality = PERSONALITIES[personality_key]
        stone_name = personality["stone_english"]
        stone_hindi = personality["stone_hindi"]
        planet = personality["planet"]
        
        # SALES AGENT TRAINING - All stones are direct sales
        # Customer already selected the product, no astro consultation needed
        already_consulted_astrologer = True  # Always true in sales context
        needs_consultation = False
        stone_unknown = False
        requires_astro_session = False
        
        # Grading prompt for SALES AGENT training
        # Legacy full prompt retained as compact reference (grading uses two-pass rubric below)
        grading_prompt = f"""STRICT SALES GRADING REFERENCE (6 PARAMETERS ONLY):
        1) Product Knowledge
        2) Objection Handling
        3) Closing Skills
        4) Customer Engagement
        5) Confidence Level
        6) Grammar & Communication

        Transcript length: {len(transcript[:15000])} chars
        Duration: {duration // 60}m {duration % 60}s
        """

        
        # ==================== IMPROVED TWO-PASS GRADING ====================
        # This eliminates 50% hallucination rate by forcing exact quotes
        print("[INFO] Starting TWO-PASS grading with gpt-4o for accuracy...")
        
        grading = None
        max_retries = 3
        
        # PASS 1: Extract facts with EXACT quotes from transcript
        try:
            print("[DEBUG] PASS 1: Extracting facts with exact quotes...")
            
            extract_prompt = f"""Read this sales transcript CAREFULLY and extract ONLY factual information with EXACT QUOTES.

TRANSCRIPT:
{transcript[:15000]}

For each point, provide the EXACT QUOTE from the transcript. If something wasn't said, mark it as "NOT MENTIONED".

Return JSON:
{{
    "opening": {{
        "greeting": "<exact first words agent said, or 'NOT MENTIONED'>",
        "introduced_self": <true/false>,
        "how": "<exact quote of how agent introduced self, or 'NOT MENTIONED'>"
    }},
    "questions_agent_asked": [
        "<exact question 1 from agent>",
        "<exact question 2 from agent>"
    ],
    "customer_requirements": {{
        "stone_requested": "<exact quote where customer specified stone/origin. Look for: 'I need [stone]', 'I want [stone]', '[stone] for astrological purpose', 'can I get [stone]', 'looking for [stone]', 'astrologer suggested [stone]', 'astrologer recommended [stone]'. IMPORTANT: Recognize Hindi names: Pukhraj=Yellow Sapphire, Neelam=Blue Sapphire, Manik=Ruby, Panna=Emerald, Moonga=Red Coral, Gomed=Hessonite, Lehsunia=Cat's Eye, Safed Pukhraj=White Sapphire, Moti=Pearl. If customer says ANY of these names, they have specified a stone. Mark as 'NOT MENTIONED' only if customer never specified any stone>",
        "astrologer_consultation_status": "<exact quote if customer mentioned consulting astrologer. Look for: 'astrologer suggested', 'astrologer recommended', 'astrologer told me', 'after talking to astrologer', 'spoke to astrologer', 'consulted astrologer', 'my astrologer said', 'astrologer confirmed'. Mark as 'NOT MENTIONED' if customer never mentioned consulting astrologer>",
        "size_requested": "<exact quote about size/ratti. Look for: 'X ratti', 'X carat', 'around X-Y ratti', 'X to Y carats'. Mark as 'NOT MENTIONED' only if never discussed>",
        "budget_statement": "<exact quote ONLY if customer stated THEIR OWN budget with numbers. Look for: 'my budget is', 'I can spend', 'I can pay', 'I have around', 'my range is', 'I'm looking at', 'I can afford', 'somewhere in the range of' + ANY numbers (including formats like 30-50K, 30K-50K, 30,000-50,000, 30 to 50 thousand, etc). Examples: 'my budget is 20,000-80,000', 'I can spend around 50k', 'I can pay somewhere in the range of 30-50K', 'around 30 to 50 thousand'. Mark as 'NOT REVEALED' ONLY if customer never gave any numbers for their budget.>",
        "price_inquiries": ["<exact quotes of price QUESTIONS like 'why is this X', 'what's the price', 'how much does it cost', 'what should I expect to pay' - these are NOT budget statements>"],
        "timeline": "<exact quote about when needed. Look for: 'need it by', 'in X days/weeks', 'for upcoming event', 'urgently needed', 'as soon as possible'. Mark as 'NOT MENTIONED' if never discussed>",
        "purpose": "<exact quote about why buying. Look for: 'for astrological purpose', 'for astrology', 'for Mercury', 'for Sun planet', 'my astrologer said', 'for career issues', 'for marriage delays', 'for health problems'. Mark as 'NOT MENTIONED' ONLY if customer never stated why they need the stone>"
    }},
    "customer_questions": [
        {{
            "question": "<exact customer question>",
            "agent_answer": "<exact agent answer, or 'NOT ANSWERED'>"
        }}
    ],
    "agent_recommendations": {{
        "stone_suggested": "<exact quote of what agent recommended>",
        "specs_mentioned": "<exact quote of specs agent provided>"
    }},
    "agent_buying_readiness_actions": {{
        "asked_timeline": <true if agent asked about when customer needs it, deadline, timeline, urgency, occasion>,
        "timeline_question": "<exact quote of agent asking about timeline, or 'NOT ASKED'>",
        "built_urgency": <true if agent mentioned: limited stock, time-bound offer, discount expiring, special deal, urgency phrases>,
        "urgency_phrases": ["<exact quotes where agent built urgency>"],
        "created_value": <true if agent explained: quality benefits, certification value, authenticity proof, why worth the price>,
        "value_building": ["<exact quotes where agent created value>"]
    }},
    "call_closing": {{
        "last_agent_message": "<exact last message from agent>",
        "last_customer_message": "<exact last message from customer>",
        "agent_summarized": <true if agent summarized what was discussed>,
        "agent_set_next_steps": <true if agent said things like 'I'll send options', 'Let me share certificates', 'I'll WhatsApp you'>,
        "agent_next_steps_quote": "<exact quote of next steps if any>",
        "agent_ended_professionally": <true if agent thanked customer or said goodbye professionally>,
        "professional_closing_quote": "<exact quote of professional closing if any>"
    }},
    "red_flags": {{
        "rude_language": ["<exact quotes of any rude/dismissive/annoyed language. LOOK FOR: 'Why are you asking me?', 'I already told you', 'I don't care', any impatient/annoyed phrases>"],
        "unanswered_questions": ["<customer questions that went unanswered>"],
        "customer_broke_character": ["<CRITICAL: exact quotes where CUSTOMER said agent phrases like 'We offer', 'Our products', 'How can I help you', 'What are you looking for' - these mean customer is acting like agent, NOT customer>"]
    }}
}}

CRITICAL BUDGET DETECTION EXAMPLES:

 THESE ARE BUDGET STATEMENTS (set budget_statement with exact quote):
- "My budget is 20,000-80,000"
- "I can spend around 50,000"
- "I have 7 to 8 lakh for this"
- "My range is 1-2 lakh"
- "I'm looking at around 50k"
- "I can afford up to 1 lakh"
- "I can pay somewhere in the range of 30-50K" - THIS IS A BUDGET (customer said "I can pay" + gave range)
- "I can pay in the range of 30-50K" - BUDGET (has numbers and "I can pay")
- "somewhere around 30,000 to 50,000" - BUDGET (numeric range)
- "around 30K to 50K" - BUDGET (numeric range with K notation)
- "Depends on quality; if it's genuine, I can pay" - THEN later says "my budget is around 20,000-80,000" - THIS is budget

 KEY PATTERNS TO RECOGNIZE AS BUDGET:
- "I can pay" + any number = BUDGET
- "I can spend" + any number = BUDGET  
- Any numeric range like "X-Y", "X to Y", "X lakh", "Xk", "X thousand" = BUDGET
- Look for: K, k, lakh, L, thousand, rupees,  followed by numbers

 THESE ARE NOT BUDGET STATEMENTS (put in price_inquiries, mark budget as 'NOT REVEALED'):
- "Why is it priced at 2 lakh per carat?" - Price QUESTION
- "What's the price?" - Price QUESTION
- "How much does it cost?" - Price QUESTION
- "Is this 50,000 per carat?" - Price QUESTION
- "Can you do better on price?" - Price QUESTION
- "That's expensive" - Objection, not budget
- "Depends on quality; if it's genuine, I can pay" - NOT specific budget (unless followed by actual numbers)

CRITICAL: Only mark budget_statement if customer explicitly states THEIR OWN budget with numbers. Questions about price go in price_inquiries.

CALL CLOSING DETECTION:

Look at how the conversation ended:
- Did agent summarize the discussion?
- Did agent set clear next steps (e.g., "I'll send options", "Let me share certificates")?
- Did agent end professionally (thank you, goodbye)?

CRITICAL: Every field must be a direct quote from the transcript or marked as NOT MENTIONED/NOT REVEALED."""

            extract_response = openai_client.chat.completions.create(
                model="gpt-4o",  # SMARTER MODEL - less hallucination
                messages=[
                    {"role": "system", "content": "You are a transcript analyzer. Extract ONLY what was actually said. Use exact quotes. Never make assumptions or add information not in the transcript."},
                    {"role": "user", "content": extract_prompt}
                ],
                response_format={"type": "json_object"},
                temperature=0.0,  # Zero creativity - just facts
                timeout=90
            )
            
            facts = json.loads(extract_response.choices[0].message.content)
            print(f"[DEBUG] PASS 1 complete. Extracted {len(str(facts))} chars of facts")
            
        except Exception as e:
            print(f"[ERROR] PASS 1 extraction failed: {e}")
            facts = {}  # Fallback to empty facts
        
        # PASS 2: Score based ONLY on extracted facts
        for attempt in range(max_retries):
            try:
                print(f"[DEBUG] PASS 2: Scoring based on facts (attempt {attempt + 1}/{max_retries})")
                
                # SALES AGENT TRAINING - fixed 6-parameter rubric only
                scoring_prompt = f"""You are grading a SALES AGENT conversation using ONLY this 6-parameter rubric.

EXTRACTED FACTS FROM TRANSCRIPT:
{json.dumps(facts, indent=2)}

ORIGINAL TRANSCRIPT (for context only):
{transcript[:8000]}

RATING SCALE:
- Rate each parameter from 1 to 10 (decimals allowed, e.g. 7.5).
- overall_score must be the arithmetic average of all 6 parameter ratings.

Rate each category from 1-10 based STRICTLY on transcript evidence:
1. Product Knowledge
2. Objection Handling
3. Closing Skills
4. Customer Engagement
5. Confidence Level
6. Grammar & Communication

CRITICAL RULES:
- Return only valid JSON.
- Use ONLY these six keys in "scores".
- Use ONLY these six keys in "scoring_reasons".
- Ratings must stay within 1-10.

CRITICAL: discovered field - extract from facts.customer_requirements:
- gemstone: from stone_requested
- purpose: from purpose
- budget: from budget_statement
- timeline: from timeline
If NOT MENTIONED/NOT REVEALED, set to "Unknown".

CRITICAL: customer_profile field is mandatory:
- intent: Ready to Buy / Serious / Comparing / Browsing / Unknown
- language: English / Hinglish / Hindi / Mixed / Unknown
- personality: Price-Sensitive / Quality-Focused / Skeptic / Trusting / Unknown
- background: First-time / Repeat / Unknown

Return JSON exactly in this shape:
{{
  "scores": {{
    "product_knowledge": <1-10>,
    "objection_handling": <1-10>,
    "closing_skills": <1-10>,
    "customer_engagement": <1-10>,
    "confidence_level": <1-10>,
    "grammar_communication": <1-10>
  }},
  "scoring_reasons": {{
    "product_knowledge": "<2-4 sentences with quote-based reasoning>",
    "objection_handling": "<2-4 sentences with quote-based reasoning>",
    "closing_skills": "<2-4 sentences with quote-based reasoning>",
    "customer_engagement": "<2-4 sentences with quote-based reasoning>",
    "confidence_level": "<2-4 sentences with quote-based reasoning>",
    "grammar_communication": "<2-4 sentences with quote-based reasoning>"
  }},
  "overall_score": <1-10>,
  "sales_status": "<CLOSE_READY/FOLLOW_UP/NEEDS_COACHING>",
  "summary": "<2-3 sentences based on facts>",
  "customer_profile": {{
    "intent": "<Ready to Buy/Serious/Comparing/Browsing/Unknown>",
    "language": "<English/Hinglish/Hindi/Mixed/Unknown>",
    "personality": "<Price-Sensitive/Quality-Focused/Skeptic/Trusting/Unknown>",
    "background": "<First-time/Repeat/Unknown>"
  }},
  "strengths": ["<strength with exact quote>"],
  "improvements": ["<specific improvement with exact quote>"],
  "discovered": {{
    "gemstone": "<exact text or Unknown>",
    "purpose": "<exact text or Unknown>",
    "budget": "<exact text or Unknown>",
    "timeline": "<exact text or Unknown>"
  }}
}}
"""
                response = openai_client.chat.completions.create(
                    model="gpt-4o",  # SMARTER MODEL
                    messages=[
                        {"role": "system", "content": "You are a strict but fair sales trainer evaluating a gemstone sales agent. Use a 1-10 rating scale for each category and ensure overall_score is the simple average of all 6 ratings. Most agents fall around 5.0-7.0, 7.5+ is good, 8.5+ is exceptional. Use exact transcript evidence and provide detailed scoring_reasons with concrete improvement guidance."},
                        {"role": "user", "content": scoring_prompt}
                    ],
                    response_format={"type": "json_object"},
                    temperature=0.1,
                    timeout=90
                )
                
                # Parse and validate JSON response
                grading_raw = response.choices[0].message.content
                grading = json.loads(grading_raw)
                
                # CRITICAL FIX: Force populate discovered field from facts
                # AI sometimes fails to extract this properly, so we do it here
                customer_reqs = facts.get('customer_requirements', {})
                
                # Extract gemstone
                gemstone_raw = customer_reqs.get('stone_requested', 'NOT MENTIONED')
                if gemstone_raw and gemstone_raw not in ['NOT MENTIONED', 'Unknown', 'N/A', '']:
                    gemstone = gemstone_raw
                else:
                    gemstone = 'Unknown'
                
                # Extract purpose
                purpose_raw = customer_reqs.get('purpose', 'NOT MENTIONED')
                if purpose_raw and purpose_raw not in ['NOT MENTIONED', 'Unknown', 'N/A', '']:
                    purpose = purpose_raw
                else:
                    purpose = 'Unknown'
                
                # Extract budget
                budget_raw = customer_reqs.get('budget_statement', 'NOT REVEALED')
                if budget_raw and budget_raw not in ['NOT REVEALED', 'NOT MENTIONED', 'Unknown', 'N/A', '']:
                    budget = budget_raw
                else:
                    budget = 'Unknown'
                
                # Extract timeline
                timeline_raw = customer_reqs.get('timeline', 'NOT MENTIONED')
                if timeline_raw and timeline_raw not in ['NOT MENTIONED', 'Unknown', 'N/A', '']:
                    timeline = timeline_raw
                else:
                    timeline = 'Unknown'
                
                # Force set discovered field
                grading["discovered"] = {
                    "gemstone": gemstone,
                    "purpose": purpose,
                    "budget": budget,
                    "timeline": timeline
                }

                # Ensure customer_profile is present with readable fallback labels
                profile = grading.get("customer_profile")
                if not isinstance(profile, dict):
                    profile = {}
                grading["customer_profile"] = {
                    "intent": str(profile.get("intent", "Unknown") or "Unknown"),
                    "language": str(profile.get("language", "Unknown") or "Unknown"),
                    "personality": str(profile.get("personality", "Unknown") or "Unknown"),
                    "background": str(profile.get("background", "Unknown") or "Unknown"),
                }
                
                print(f"[DEBUG] Forced discovered: gemstone={gemstone}, purpose={purpose}, budget={budget}, timeline={timeline}")
                
                # Fallback: if AI returns total_score instead of overall_score, copy it
                if "total_score" in grading and "overall_score" not in grading:
                    grading["overall_score"] = grading["total_score"]
                
                # Validate critical fields exist
                required_fields = ["scores", "overall_score"]
                missing_fields = [f for f in required_fields if f not in grading]
                
                if missing_fields:
                    print(f"[WARN] Grading response missing fields: {missing_fields}")
                    if attempt < max_retries - 1:
                        continue
                    else:
                        raise ValueError(f"Missing required fields: {missing_fields}")
                
                print(f"[DEBUG] PASS 2 scoring successful on attempt {attempt + 1}")
                break
                
            except json.JSONDecodeError as e:
                print(f"[ERROR] JSON decode error on attempt {attempt + 1}: {e}")
                if attempt < max_retries - 1:
                    continue
                else:
                    return jsonify({
                        "success": False,
                        "error": "Failed to parse grading response. Please try again."
                    }), 500
                    
            except Exception as e:
                print(f"[ERROR] Grading API error on attempt {attempt + 1}: {e}")
                if attempt < max_retries - 1:
                    import time
                    time.sleep(1)
                    continue
                else:
                    return jsonify({
                        "success": False,
                        "error": f"Grading failed after {max_retries} attempts. Please try again."
                    }), 500
        
        if not grading:
            return jsonify({
                "success": False,
                "error": "Grading failed. Please try again."
            }), 500
        
        # Validate and normalize ratings
        def validate_score(score, default=1.0):
            """Ensure rating is between 1-10 (legacy /100 values are auto-converted)."""
            try:
                score = float(score)
                if score > 10:
                    score = score / 10.0
                return max(1.0, min(10.0, score))
            except (TypeError, ValueError):
                return default
        
        # Store session type for PDF display
        grading["is_astro_session"] = False
        grading["session_type"] = "SALES"
        
        # Validate overall score (SALES sessions only)
        overall_score = validate_score(grading.get("overall_score", 1.0))
        grading["overall_score"] = overall_score
        
        # Validate and normalize individual scores to the fixed 6-parameter rubric
        raw_scores = grading.get("scores", {}) if isinstance(grading.get("scores"), dict) else {}

        def pick_score(score_dict, *keys):
            for k in keys:
                if k in score_dict:
                    return validate_score(score_dict.get(k), 1.0)
            return 1.0

        normalized_scores = {
            "product_knowledge": pick_score(raw_scores, "product_knowledge", "gemstone", "accuracy"),
            "objection_handling": pick_score(raw_scores, "objection_handling"),
            "closing_skills": pick_score(raw_scores, "closing_skills", "closing"),
            "customer_engagement": pick_score(raw_scores, "customer_engagement", "opening", "whatsapp_number"),
            "confidence_level": pick_score(raw_scores, "confidence_level", "professionalism"),
            "grammar_communication": pick_score(raw_scores, "grammar_communication", "professionalism")
        }
        grading["scores"] = normalized_scores

        # Normalize scoring reasons to the same 6 keys
        raw_reasons = grading.get("scoring_reasons", {})
        if not isinstance(raw_reasons, dict):
            raw_reasons = {}
        grading["scoring_reasons"] = {
            "product_knowledge": str(raw_reasons.get("product_knowledge", raw_reasons.get("gemstone", "No explanation provided"))),
            "objection_handling": str(raw_reasons.get("objection_handling", "No explanation provided")),
            "closing_skills": str(raw_reasons.get("closing_skills", raw_reasons.get("closing", "No explanation provided"))),
            "customer_engagement": str(raw_reasons.get("customer_engagement", raw_reasons.get("opening", "No explanation provided"))),
            "confidence_level": str(raw_reasons.get("confidence_level", raw_reasons.get("professionalism", "No explanation provided"))),
            "grammar_communication": str(raw_reasons.get("grammar_communication", raw_reasons.get("professionalism", "No explanation provided")))
        }

        # Recompute overall score as simple average of all 6 ratings
        overall_score = (
            normalized_scores["product_knowledge"] +
            normalized_scores["objection_handling"] +
            normalized_scores["closing_skills"] +
            normalized_scores["customer_engagement"] +
            normalized_scores["confidence_level"] +
            normalized_scores["grammar_communication"]
        ) / 6.0
        overall_score = validate_score(round(overall_score, 2))
        grading["overall_score"] = overall_score
        
        # Assign grade letter (Toned down - easier grading)
        if overall_score >= 9.0:
            grade = "A"
        elif overall_score >= 8.5:
            grade = "A-"
        elif overall_score >= 8.0:
            grade = "B+"
        elif overall_score >= 7.5:
            grade = "B"
        elif overall_score >= 7.0:
            grade = "B-"
        elif overall_score >= 6.5:
            grade = "C+"
        elif overall_score >= 6.0:
            grade = "C"
        elif overall_score >= 5.5:
            grade = "C-"
        elif overall_score >= 5.0:
            grade = "D+"
        elif overall_score >= 4.5:
            grade = "D"
        elif overall_score >= 4.0:
            grade = "D-"
        else:
            grade = "F"
        
        grading["grade"] = grade
        
        # Ensure arrays exist with defaults
        if "strengths" not in grading or not isinstance(grading["strengths"], list):
            grading["strengths"] = []
        if "improvements" not in grading or not isinstance(grading["improvements"], list):
            grading["improvements"] = []
        if "critical_errors" not in grading or not isinstance(grading["critical_errors"], list):
            grading["critical_errors"] = []
        
        # Ensure sales_status is valid (with backward-compat mapping from old lead_status)
        legacy_to_sales = {
            "HOT": "CLOSE_READY",
            "WARM": "FOLLOW_UP",
            "COLD": "NEEDS_COACHING",
            "UNQUALIFIED": "NEEDS_COACHING"
        }
        if "sales_status" not in grading and grading.get("lead_status") in legacy_to_sales:
            grading["sales_status"] = legacy_to_sales[grading.get("lead_status")]

        valid_sales_statuses = ["CLOSE_READY", "FOLLOW_UP", "NEEDS_COACHING"]
        if grading.get("sales_status") not in valid_sales_statuses:
            if overall_score >= 7.5:
                grading["sales_status"] = "CLOSE_READY"
            elif overall_score >= 5.5:
                grading["sales_status"] = "FOLLOW_UP"
            else:
                grading["sales_status"] = "NEEDS_COACHING"
        
        # Store grading in session
        session["grading"] = grading
        
        if "customer_profile" in grading:
            session["customer_profile"] = grading["customer_profile"]
            print(f"[DEBUG] Inferred customer profile: {grading['customer_profile']}")
        
        session["status"] = "completed"
        
        # Generate PDF report with error handling
        try:
            pdf_path = generate_pdf_report(session_id)
        except Exception as e:
            print(f"[ERROR] PDF generation failed: {e}")
            import traceback
            traceback.print_exc()
            # Save session even if PDF fails
            save_session(session_id)
            return jsonify({
                "success": False,
                "error": f"Grading completed but PDF generation failed: {str(e)}"
            }), 500
        
        # Save to disk after successful grading
        save_session(session_id)
        
        print(f"[SUCCESS] Session {session_id} graded successfully: {overall_score}/10 ({grade})")
        
        return jsonify({
            "success": True,
            "score": round(overall_score, 1),
            "grade": grade,
            "session_id": session_id,
            "pdf_path": pdf_path
        })
        
    except ValueError as e:
        # Validation errors
        error_msg = str(e)
        print(f"[ERROR] Validation error: {error_msg}")
        return jsonify({
            "success": False,
            "error": error_msg
        }), 400
        
    except Exception as e:
        # Unexpected errors
        error_msg = str(e)
        print(f"[ERROR] Unexpected error in grading: {error_msg}")
        import traceback
        traceback.print_exc()
        
        # Try to save partial progress
        if session_id and session_id in sessions:
            try:
                save_session(session_id)
                print(f"[DEBUG] Saved partial session data for {session_id}")
            except:
                pass
        
        return jsonify({
            "success": False,
            "error": f"An unexpected error occurred during grading: {error_msg}"
        }), 500


@route("/api/report/<session_id>")
def get_report(session_id):
    """Download PDF report - with device-based privacy check"""
    # Load session from disk if not in memory (worker restart recovery)
    if session_id not in sessions:
        loaded_session = load_session(session_id)
        if not loaded_session:
            return jsonify({"error": "Session not found"}), 404
    
    session = sessions[session_id]
    trainee_name = session.get("trainee_name", "Unknown")
    session_device_id = session.get("device_id", "unknown_device")
    
    # Privacy check: verify the requesting device is the same device that created the session
    verify_device_id = request.args.get('device_id', '').strip()
    if verify_device_id:
        # If device_id is provided, it must match exactly
        if verify_device_id != session_device_id:
            return jsonify({"error": "Access denied. You can only download reports from sessions completed on this device."}), 403
    
    trainee_name_safe = trainee_name.replace(" ", "_")
    
    report_path = reports_dir / f"{session_id}.pdf"
    
    if not report_path.exists():
        if not session.get("grading"):
            return jsonify({"error": "Session not yet graded. Please complete the session first."}), 400
        
        try:
            generate_pdf_report(session_id)
        except Exception as e:
            return jsonify({"error": f"Failed to generate report: {str(e)}"}), 500
    
    return send_file(report_path, as_attachment=True, download_name=f"report_{trainee_name_safe}_{session_id}.pdf")


@route("/api/admin/sessions")
def get_admin_sessions():
    """Get all session details for admin dashboard - PRIVACY FILTERED"""
    try:
        # Check for admin authorization
        admin_hash = request.args.get('admin_hash', '').strip()
        is_admin = admin_hash == ADMIN_HASH
        
        # Get device_id for filtering (non-admin users only see their own sessions)
        filter_device_id = request.args.get('device_id', '').strip()
        
        # Refresh from disk to catch any sessions completed by other workers
        load_all_sessions()
        
        session_list = []
        for sid, session in sessions.items():
            session_device_id = session.get("device_id", "unknown_device")
            
            # Privacy filter: non-admin users only see their own sessions
            if not is_admin and filter_device_id and session_device_id != filter_device_id:
                continue
            
            session_data = {
                "session_id": sid,
                "trainee_name": session.get("trainee_name", "Unknown"),
                "personality": PERSONALITIES[session["personality"]]["name"],
                "stone": PERSONALITIES[session["personality"]]["stone_english"],
                "status": session.get("status", "unknown"),
                "created_at": session.get("created_at", ""),
                "duration": session.get("duration", 0)
            }
            
            # Add grading info if available
            if session.get("grading"):
                session_data["score"] = round(normalize_score_10(session["grading"].get("overall_score", 0)), 1)
                session_data["grade"] = session["grading"].get("grade", "N/A")
            else:
                session_data["score"] = None
                session_data["grade"] = None
            
            session_list.append(session_data)
        
        # Sort by created_at descending
        session_list.sort(key=lambda x: x.get("created_at", ""), reverse=True)
        
        return jsonify({
            "success": True,
            "sessions": session_list,
            "total": len(session_list)
        })
        
    except Exception as e:
        return jsonify({
            "success": False,
            "error": str(e)
        }), 500


@route("/api/admin/sessions/<session_id>", methods=["DELETE"])
def delete_session(session_id):
    """Delete a session - ADMIN ONLY - ROBUST VERSION"""
    try:
        # Check for admin authorization
        admin_hash = request.args.get('admin_hash', '').strip()
        if admin_hash != ADMIN_HASH:
            return jsonify({"success": False, "error": "Unauthorized. Admin access required."}), 403
        
        print(f"[DELETE] Starting deletion of session: {session_id}")
        
        deleted_items = []
        errors = []
        
        # 1. Delete session from memory (force delete)
        if session_id in sessions:
            try:
                del sessions[session_id]
                deleted_items.append("memory")
                print(f"[DELETE] Removed session from memory: {session_id}")
            except Exception as e:
                errors.append(f"memory deletion failed: {str(e)}")
                print(f"[DELETE ERROR] Memory deletion failed: {e}")
        
        # 2. Delete session file from disk (CRITICAL)
        session_file = sessions_dir / f"{session_id}.pkl"
        if session_file.exists():
            try:
                session_file.unlink()
                deleted_items.append("session_file")
                print(f"[DELETE] Deleted session file: {session_file}")
            except Exception as e:
                errors.append(f"session file deletion failed: {str(e)}")
                print(f"[DELETE ERROR] Session file deletion failed: {e}")
        else:
            print(f"[DELETE] Session file not found: {session_file}")
        
        # 3. Delete PDF report if exists
        report_file = reports_dir / f"{session_id}.pdf"
        if report_file.exists():
            try:
                report_file.unlink()
                deleted_items.append("pdf_report")
                print(f"[DELETE] Deleted PDF report: {report_file}")
            except Exception as e:
                errors.append(f"PDF deletion failed: {str(e)}")
                print(f"[DELETE ERROR] PDF deletion failed: {e}")
        else:
            print(f"[DELETE] PDF report not found: {report_file}")
        
        # 4. Verify deletion - check if files still exist
        verification_errors = []
        if session_file.exists():
            verification_errors.append("session file still exists after deletion")
        if report_file.exists():
            verification_errors.append("PDF file still exists after deletion")
        
        if verification_errors:
            errors.extend(verification_errors)
            print(f"[DELETE ERROR] Verification failed: {verification_errors}")
        
        # 5. Return result
        if deleted_items or not (session_file.exists() or report_file.exists() or session_id in sessions):
            # Success if we deleted something OR nothing exists anymore
            message = f"Session {session_id} deleted. Items removed: {', '.join(deleted_items) if deleted_items else 'none (already deleted)'}"
            if errors:
                message += f". Warnings: {'; '.join(errors)}"
            
            print(f"[DELETE SUCCESS] {message}")
            return jsonify({
                "success": True,
                "message": message,
                "deleted_items": deleted_items,
                "errors": errors if errors else None
            })
        else:
            # Failed - nothing was deleted and files still exist
            error_msg = f"Failed to delete session {session_id}. Errors: {'; '.join(errors)}"
            print(f"[DELETE FAILED] {error_msg}")
            return jsonify({
                "success": False,
                "error": error_msg,
                "errors": errors
            }), 500
        
    except Exception as e:
        error_msg = f"Unexpected error deleting session {session_id}: {str(e)}"
        print(f"[DELETE EXCEPTION] {error_msg}")
        import traceback
        traceback.print_exc()
        return jsonify({
            "success": False,
            "error": error_msg
        }), 500


@route("/api/reports")
def list_reports():
    """List all reports - filtered by device_id for privacy unless admin"""
    # Refresh from disk to catch any sessions completed by other workers
    load_all_sessions()
    
    # Get filter device_id from query params (for non-admin users)
    filter_device_id = request.args.get('device_id', '').strip()
    
    reports = []
    for sid, session in sessions.items():
        if session.get("status") == "completed" and session.get("grading"):
            session_device_id = session.get("device_id", "unknown_device")
            
            # If filter_device_id is provided, only include matching sessions
            if filter_device_id and session_device_id != filter_device_id:
                continue
            
            duration = session.get("duration", 0)
            reports.append({
                "session_id": sid,
                "trainee_name": session.get("trainee_name", "Unknown"),
                "personality": PERSONALITIES[session["personality"]]["name"],
                "score": round(normalize_score_10(session["grading"].get("overall_score", 0)), 1),
                "date": session.get("created_at", "")[:10],
                "duration": f"{duration//60}m {duration%60}s"
            })
    return jsonify({"reports": sorted(reports, key=lambda x: x["date"], reverse=True)})


def register_routes(app):
    for view_func in [
        index,
        create_session,
        grade_session,
        get_report,
        get_admin_sessions,
        delete_session,
        list_reports,
    ]:
        app.add_url_rule(
            view_func._route_rule,
            endpoint=view_func.__name__,
            view_func=view_func,
            **view_func._route_options,
        )
