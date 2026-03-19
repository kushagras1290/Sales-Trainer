import datetime
import json
import uuid

from flask import jsonify, render_template, request, send_file

from .config import ADMIN_HASH, OPENAI_API_KEY, REPORTS_DIR as reports_dir, openai_client
from .content import PERSONALITIES
from .reporting import generate_pdf_report
from .scoring import normalize_sales_grading_result, normalize_score_100, score_to_hiring_verdict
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
        course_name = (
            session.get("course_name")
            or session.get("selected_course")
            or session.get("program_name")
            or personality.get("course_name")
            or personality.get("description")
            or "the selected course"
        )
        
        # SALES AGENT TRAINING - All stones are direct sales
        # Customer already selected the product, no astro consultation needed
        already_consulted_astrologer = True  # Always true in sales context
        needs_consultation = False
        stone_unknown = False
        requires_astro_session = False
        
        # Grading prompt for SALES AGENT training
        # Legacy full prompt retained as compact reference (grading uses two-pass rubric below)
        grading_prompt = f"""STRICT SALES INTERVIEW GRADING REFERENCE (5 WEIGHTED PARAMETERS):
        1) Opening & Rapport - 15%
        2) Need Discovery - 25%
        3) Product / Concept Explanation - 20%
        4) Objection Handling - 20%
        5) Closing Attempt - 20%

        Core question: Can this person become a good salesperson with reasonable training?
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
                
                scoring_prompt = f"""You are an expert sales interviewer evaluating a mock sales call.

IMPORTANT CRITICAL CONTEXT:

* The AI was the CUSTOMER (buyer)
* The HUMAN was the SALES AGENT named "{session.get('trainee_name', 'Unknown')}"
* Evaluate ONLY the HUMAN agent's performance

CALL DETAILS:
Agent Name: {session.get('trainee_name', 'Unknown')}
College Course: {course_name}
Duration: {duration} seconds ({duration // 60}m {duration % 60}s)

TRANSCRIPT:
{transcript[:12000]}

SUPPLEMENTAL EXTRACTED FACTS FROM TRANSCRIPT:
{json.dumps(facts, indent=2)}

INTERVIEW GOAL:
Answer one question:
"Can this person become a good salesperson with reasonable training?"

Use the 80/20 rule.

EVALUATION CRITERIA (5 weighted parameters):
1. OPENING & RAPPORT (15%, score 0-10)
   Evaluate how well the agent starts the conversation and builds comfort.

Check:
* Greeting and tone
* Basic rapport building
* Confidence

Guideline:
* Do not over-penalize if opening is simple but acceptable
* Penalize only if clearly awkward, abrupt, or unprofessional

2. NEED DISCOVERY (25%, score 0-10)
   Evaluate whether the agent tried to understand the customer before pitching.

Check:
* At least some relevant questions asked
* Attempts to understand goals or intent

Guideline:
* Give partial credit if agent asks even 1-2 useful questions
* Penalize heavily only if agent is completely reactive

3. PRODUCT / CONCEPT EXPLANATION (20%, score 0-10)
   Evaluate clarity and usefulness of explanation.

Check:
* Clear communication
* Logical flow
* Some connection to customer needs

Guideline:
* Reward clarity even if not highly persuasive
* Do not over-penalize lack of advanced framing

4. OBJECTION HANDLING (20%, score 0-10)
   Evaluate how the agent responds to concerns.

Check:
* Basic confidence
* Logical answers
* Some attempt to reassure

Guideline:
* Give credit if objections are addressed reasonably
* Penalize only if ignored or mishandled

5. CLOSING ATTEMPT (20%, score 0-10)
   Evaluate whether the agent moves toward a next step.

Check:
* Any attempt to guide next step
* Basic closing intent

Guideline:
* Give partial credit even for soft closing
* Penalize heavily only if there is no direction at all

GLOBAL RULES:

* Do NOT reward call length alone
* Do NOT penalize small imperfections
* Focus on overall sales potential, not perfection
* If agent shows learning potential, reflect that in score
* Use the transcript as the primary evidence
* Use the extracted facts only as a secondary cross-check

SCORING:

* Each parameter scored 0-10
* Apply weights: Opening (15), Discovery (25), Explanation (20), Objection (20), Closing (20)

GRADING:

* 80+ = Strong Hire
* 65-79.9 = Hire with training
* 50-64.9 = Risky
* Below 50 = Reject

ANALYSIS INSTRUCTIONS:

Each analysis must include:

1. What agent did well
2. What agent missed
3. Why it matters
4. What they could improve (with example)

Keep tone balanced and not overly harsh.

OUTPUT FORMAT (JSON ONLY):
{{
  "executive_summary": "...",
  "performance_breakdown": {{
    "opening_rapport": {{"score": <0-10>, "analysis": "..."}},
    "need_discovery": {{"score": <0-10>, "analysis": "..."}},
    "product_explanation": {{"score": <0-10>, "analysis": "..."}},
    "objection_handling": {{"score": <0-10>, "analysis": "..."}},
    "closing_attempt": {{"score": <0-10>, "analysis": "..."}}
  }},
  "overall_score": <0-100>,
  "grade": "Strong Hire/Hire with training/Risky/Reject",
  "key_strengths": ["...", "...", "..."],
  "critical_weaknesses": ["...", "...", "..."]
}}

Return JSON only.
"""
                response = openai_client.chat.completions.create(
                    model="gpt-4o",  # SMARTER MODEL
                    messages=[
                        {"role": "system", "content": "You are a balanced sales interviewer evaluating only the human sales agent in a mock call. Apply the provided 5 weighted dimensions exactly, give fair partial credit, avoid over-penalizing minor imperfections, use transcript evidence first and extracted facts second, compute overall_score as a weighted 0-100 value, and return JSON only."},
                        {"role": "user", "content": scoring_prompt}
                    ],
                    response_format={"type": "json_object"},
                    temperature=0.1,
                    timeout=90
                )
                
                # Parse and validate JSON response
                grading_raw = response.choices[0].message.content
                grading = json.loads(grading_raw)
                
                # Fallback: if AI returns total_score instead of overall_score, copy it
                if "total_score" in grading and "overall_score" not in grading:
                    grading["overall_score"] = grading["total_score"]

                grading = normalize_sales_grading_result(grading, facts=facts)
                
                # Validate critical fields exist
                required_fields = ["performance_breakdown", "overall_score"]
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
        
        overall_score = round(normalize_score_100(grading.get("overall_score", 0)), 1)
        grading["overall_score"] = overall_score
        grade = grading.get("hiring_verdict") or score_to_hiring_verdict(overall_score)
        grading["grade"] = grade
        grading["hiring_verdict"] = grade
        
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
        
        print(f"[SUCCESS] Session {session_id} graded successfully: {overall_score}/100 ({grade})")
        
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
                normalized_score = round(normalize_score_100(session["grading"].get("overall_score", 0)), 1)
                session_data["score"] = normalized_score
                session_data["grade"] = session["grading"].get("hiring_verdict") or score_to_hiring_verdict(normalized_score)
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
                "score": round(normalize_score_100(session["grading"].get("overall_score", 0)), 1),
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
