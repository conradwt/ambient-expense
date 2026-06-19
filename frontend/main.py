import os
import json
import logging
import re
import base64
from typing import List, Dict, Any, Optional
from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

import vertexai
from vertexai.preview.reasoning_engines import ReasoningEngine
from google.adk.sessions.vertex_ai_session_service import VertexAiSessionService

# Configure Logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("manager_dashboard")

app = FastAPI(title="Ambient Expense Manager Dashboard")

# Retrieve Environment Variables
PROJECT_ID = os.environ.get("GOOGLE_CLOUD_PROJECT") or os.environ.get("GCP_PROJECT")
AGENT_RUNTIME_ID = os.environ.get("AGENT_RUNTIME_ID")

if not PROJECT_ID or not AGENT_RUNTIME_ID:
    raise RuntimeError(
        "Environment variables GOOGLE_CLOUD_PROJECT (or GCP_PROJECT) and AGENT_RUNTIME_ID must be set."
    )

# Parse Location and Engine ID
# Format: projects/PROJECT_ID/locations/LOCATION/reasoningEngines/ENGINE_ID
parts = AGENT_RUNTIME_ID.split("/")
LOCATION = parts[3]
ENGINE_ID = parts[5]

# Initialize Vertex AI
vertexai.init(project=PROJECT_ID, location=LOCATION)

# Initialize Session Service
session_service = VertexAiSessionService(
    project=PROJECT_ID,
    location=LOCATION,
    agent_engine_id=ENGINE_ID
)

# Initialize Reasoning Engine client for resuming sessions
engine = ReasoningEngine(AGENT_RUNTIME_ID)

# Pydantic Schemas
class ActionPayload(BaseModel):
    approved: bool

# Helper utilities for safe field extraction from mixed types (dicts or models)
def get_part_field(part: Any, field_name: str) -> Any:
    if isinstance(part, dict):
        return part.get(field_name)
    return getattr(part, field_name, None)

def get_content_parts(content: Any) -> list:
    if not content:
        return []
    if isinstance(content, dict):
        return content.get("parts") or []
    return getattr(content, "parts", None) or []

def get_fc_field(fc: Any, field_name: str) -> Any:
    if not fc:
        return None
    if isinstance(fc, dict):
        return fc.get(field_name)
    return getattr(fc, field_name, None)

def get_fr_field(fr: Any, field_name: str) -> Any:
    if not fr:
        return None
    if isinstance(fr, dict):
        return fr.get(field_name)
    return getattr(fr, field_name, None)

def extract_expense_details(event: Any) -> tuple[Optional[float], Optional[str]]:
    amount = None
    description = None
    if hasattr(event, "output") and event.output:
        out = event.output
        if isinstance(out, dict):
            amount = out.get("amount")
            description = out.get("description")
        else:
            amount = getattr(out, "amount", None)
            description = getattr(out, "description", None)
    return amount, description

@app.post("/api/ingest")
async def ingest_expense(request_data: Dict[str, Any]):
    try:
        logger.info(f"Received ingest request: {request_data}")
        # Check if wrapped in standard Pub/Sub structure
        if "message" in request_data and isinstance(request_data["message"], dict) and "data" in request_data["message"]:
            # Wrapped Pub/Sub message
            data_b64 = request_data["message"]["data"]
            decoded_bytes = base64.b64decode(data_b64)
            decoded_str = decoded_bytes.decode("utf-8")
            payload = json.loads(decoded_str)
            logger.info(f"Decoded Pub/Sub payload: {payload}")
        else:
            # Unwrapped payload
            payload = request_data

        # Payload is expected to have input: { message: ... }
        if "input" not in payload or "message" not in payload["input"]:
            raise HTTPException(status_code=400, detail="Payload must contain input.message")

        input_message = payload["input"]["message"]
        # input_message is a string (e.g. JSON string representing the expense details)
        
        # 1. Create a session using default-user
        user_id = "default-user"
        logger.info(f"Creating session for user: {user_id}")
        resp = engine.execution_api_client.query_reasoning_engine(
            request={
                "name": engine.resource_name,
                "input": {"user_id": user_id},
                "class_method": "async_create_session",
            }
        )
        session_id = resp.output["id"]
        logger.info(f"Created session ID: {session_id}")

        # 2. Invoke reasoning engine via async_stream_query
        logger.info(f"Invoking stream query for session {session_id} with message: {input_message}")
        response = engine.execution_api_client.stream_query_reasoning_engine(
            request={
                "name": engine.resource_name,
                "input": {
                    "message": input_message,
                    "user_id": user_id,
                    "session_id": session_id,
                },
                "class_method": "async_stream_query",
            }
        )

        # Consume the stream to trigger the engine steps
        messages = []
        for chunk in response:
            if chunk.data:
                event_data = json.loads(chunk.data.decode("utf-8"))
                if "content" in event_data:
                    text = event_data["content"]["parts"][0].get("text", "")
                    if text:
                        messages.append(text)
                        logger.info(f"Stream output: {text}")

        return {
            "status": "success",
            "session_id": session_id,
            "messages": messages
        }

    except Exception as e:
        logger.exception("Failed to ingest expense from Pub/Sub")
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/api/pending")
async def get_pending_approvals():
    try:
        # 1. List all sessions for the application
        list_resp = await session_service.list_sessions(app_name="app")
        sessions = list_resp.sessions
        pending_list = []

        for s in sessions:
            # 2. Get full history of the session to inspect events
            full_session = await session_service.get_session(
                app_name="app",
                user_id=s.user_id,
                session_id=s.id
            )
            if not full_session:
                continue

            calls = {}
            responses = set()
            amount = None
            description = None

            # Iterate through events to find active interrupts and expense details
            for event in full_session.events:
                # Extract expense report details if output event is encountered
                amt, desc = extract_expense_details(event)
                if amt is not None:
                    amount = amt
                if desc is not None:
                    description = desc

                # Look for interrupts and responses
                if event.content:
                    parts_list = get_content_parts(event.content)
                    for part in parts_list:
                        fc = get_part_field(part, "function_call")
                        if fc:
                            fc_name = get_fc_field(fc, "name")
                            if fc_name == "adk_request_input":
                                fc_id = get_fc_field(fc, "id")
                                args = get_fc_field(fc, "args") or {}
                                msg = args.get("message") if isinstance(args, dict) else getattr(args, "message", None)
                                calls[fc_id] = {
                                    "id": fc_id,
                                    "message": msg
                                }
                        fr = get_part_field(part, "function_response")
                        if fr:
                            fr_name = get_fr_field(fr, "name")
                            if fr_name == "adk_request_input":
                                fr_id = get_fr_field(fr, "id")
                                responses.add(fr_id)

            # Find unresolved calls (interrupts that do not have a response)
            unresolved = [c for cid, c in calls.items() if cid not in responses]

            if unresolved:
                # Fallback parser if amount/description is not found in the output stream
                for item in unresolved:
                    msg = item.get("message", "")
                    if (amount is None or description is None) and msg:
                        amt_match = re.search(r'\$\s*(\d+(?:\.\d{2})?)', msg)
                        desc_match = re.search(r"Description:\s*'([^']+)'", msg)
                        if amt_match and amount is None:
                            amount = float(amt_match.group(1))
                        if desc_match and description is None:
                            description = desc_match.group(1)

                pending_list.append({
                    "session_id": s.id,
                    "user_id": s.user_id,
                    "interrupt_id": unresolved[0]["id"],
                    "message": unresolved[0]["message"],
                    "amount": amount or 0.0,
                    "description": description or "Pending Expense Claim"
                })

        return pending_list

    except Exception as e:
        logger.exception("Failed to query pending approvals from session service")
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/action/{session_id}")
async def take_action(session_id: str, payload: ActionPayload):
    try:
        # 1. Set user ID strictly to default-user to avoid ownership mismatch errors
        user_id = "default-user"

        # 2. Get the session history to find the active interrupt ID
        list_resp = await session_service.list_sessions(app_name="app")
        actual_user_id = user_id
        for s in list_resp.sessions:
            if s.id == session_id:
                actual_user_id = s.user_id
                break

        session = await session_service.get_session(
            app_name="app",
            user_id=actual_user_id,
            session_id=session_id
        )
        if not session:
            raise HTTPException(status_code=404, detail="Session not found.")

        calls = []
        responses = set()
        for event in session.events:
            if event.content:
                parts_list = get_content_parts(event.content)
                for part in parts_list:
                    fc = get_part_field(part, "function_call")
                    if fc:
                        fc_name = get_fc_field(fc, "name")
                        if fc_name == "adk_request_input":
                            calls.append(get_fc_field(fc, "id"))
                    fr = get_part_field(part, "function_response")
                    if fr:
                        fr_name = get_fr_field(fr, "name")
                        if fr_name == "adk_request_input":
                            responses.add(get_fr_field(fr, "id"))

        unresolved = [c for c in calls if c not in responses]
        if not unresolved:
            raise HTTPException(status_code=400, detail="No active human review pauses found for this session.")

        interrupt_id = unresolved[0]

        # 3. Build the resume payload
        # This payload matches the required structure and includes both the requested boolean 'approved'
        # and the string 'response' needed by the agent's conditional statement
        resume_payload = {
            "role": "user",
            "parts": [
                {
                    "function_response": {
                        "name": "adk_request_input",
                        "id": interrupt_id,
                        "response": {
                            "approved": payload.approved,
                            "response": "Yes" if payload.approved else "No"
                        }
                    }
                }
            ]
        }

        # 4. Invoke Reasoning Engine client to resume the workflow
        response = engine.execution_api_client.stream_query_reasoning_engine(
            request={
                "name": engine.resource_name,
                "input": {
                    "message": resume_payload,
                    "user_id": user_id,  # STRICTLY default-user
                    "session_id": session_id,
                },
                "class_method": "async_stream_query",
            }
        )

        # 5. Extract results from the stream
        messages = []
        final_output = None

        for chunk in response:
            if chunk.data:
                event_data = json.loads(chunk.data.decode("utf-8"))
                if "content" in event_data:
                    text = event_data["content"]["parts"][0].get("text", "")
                    if text:
                        messages.append(text)
                if "output" in event_data and event_data["output"]:
                    final_output = event_data["output"]

        return {
            "status": "success",
            "messages": messages,
            "output": final_output
        }

    except Exception as e:
        logger.exception("Failed to resume reasoning engine workflow")
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/", response_class=HTMLResponse)
async def serve_dashboard():
    # Premium glassmorphism HTML template served inline
    return """
<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>Ambient Expense Decision Center</title>
  <link href="https://fonts.googleapis.com/css2?family=Outfit:wght@300;400;500;600;700&display=swap" rel="stylesheet">
  <style>
    :root {
      --bg-primary: #090d16;
      --card-bg: rgba(255, 255, 255, 0.03);
      --card-border: rgba(255, 255, 255, 0.08);
      --card-border-hover: rgba(255, 255, 255, 0.16);
      --text-primary: #f3f4f6;
      --text-secondary: #9ca3af;
      --accent-approve: #10b981;
      --accent-approve-hover: #059669;
      --accent-reject: #ef4444;
      --accent-reject-hover: #dc2626;
      --font-family: 'Outfit', sans-serif;
    }

    * {
      box-sizing: border-box;
      margin: 0;
      padding: 0;
    }

    body {
      background-color: var(--bg-primary);
      font-family: var(--font-family);
      color: var(--text-primary);
      min-height: 100vh;
      overflow-x: hidden;
      position: relative;
    }

    /* Glow overlays for premium radial lights */
    .glow-spot {
      position: absolute;
      width: 700px;
      height: 700px;
      border-radius: 50%;
      filter: blur(140px);
      z-index: -1;
      opacity: 0.15;
      pointer-events: none;
    }
    .glow-left {
      background: radial-gradient(circle, #3b82f6, transparent 70%);
      top: -15%;
      left: -10%;
    }
    .glow-right {
      background: radial-gradient(circle, #8b5cf6, transparent 70%);
      bottom: -15%;
      right: -10%;
    }

    .container {
      max-width: 1200px;
      margin: 0 auto;
      padding: 4rem 2rem;
    }

    header {
      margin-bottom: 4rem;
      text-align: center;
      position: relative;
    }

    header h1 {
      font-size: 3rem;
      font-weight: 700;
      letter-spacing: -0.03em;
      background: linear-gradient(135deg, #ffffff 30%, #94a3b8 100%);
      -webkit-background-clip: text;
      -webkit-text-fill-color: transparent;
      margin-bottom: 0.5rem;
    }

    header p {
      font-size: 1.1rem;
      color: var(--text-secondary);
      font-weight: 300;
      letter-spacing: 0.05em;
      text-transform: uppercase;
    }

    /* Grid layout */
    .cards-grid {
      display: grid;
      grid-template-columns: repeat(auto-fill, minmax(360px, 1fr));
      gap: 2rem;
    }

    /* Glassmorphic card design */
    .card {
      background: var(--card-bg);
      backdrop-filter: blur(12px);
      -webkit-backdrop-filter: blur(12px);
      border: 1px solid var(--card-border);
      border-radius: 20px;
      padding: 2.5rem;
      display: flex;
      flex-direction: column;
      justify-content: space-between;
      position: relative;
      transition: all 0.4s cubic-bezier(0.16, 1, 0.3, 1);
      box-shadow: 0 10px 30px rgba(0, 0, 0, 0.2);
    }

    .card:hover {
      transform: translateY(-5px);
      border-color: var(--card-border-hover);
      box-shadow: 0 15px 35px rgba(59, 130, 246, 0.1);
    }

    .card-header {
      display: flex;
      justify-content: space-between;
      align-items: center;
      margin-bottom: 1.5rem;
    }

    .session-pill {
      font-size: 0.75rem;
      font-weight: 500;
      color: #94a3b8;
      background: rgba(255, 255, 255, 0.06);
      padding: 0.35rem 0.8rem;
      border-radius: 20px;
      border: 1px solid rgba(255, 255, 255, 0.05);
    }

    .card-amount {
      font-size: 2.5rem;
      font-weight: 700;
      color: var(--text-primary);
      margin-bottom: 0.5rem;
      font-variant-numeric: tabular-nums;
    }

    .card-description {
      font-size: 1.25rem;
      font-weight: 600;
      margin-bottom: 1rem;
      color: #cbd5e1;
    }

    .card-message {
      font-size: 0.95rem;
      color: var(--text-secondary);
      line-height: 1.6;
      margin-bottom: 2rem;
      padding-left: 0.75rem;
      border-left: 2px solid rgba(255, 255, 255, 0.15);
      font-style: italic;
    }

    .card-actions {
      display: grid;
      grid-template-columns: 1fr 1fr;
      gap: 1rem;
    }

    /* Buttons */
    .btn {
      font-family: var(--font-family);
      font-size: 0.95rem;
      font-weight: 600;
      padding: 0.85rem;
      border-radius: 12px;
      cursor: pointer;
      border: none;
      transition: all 0.3s cubic-bezier(0.16, 1, 0.3, 1);
      display: inline-flex;
      align-items: center;
      justify-content: center;
      position: relative;
    }

    .btn-approve {
      background: rgba(16, 185, 129, 0.08);
      color: var(--accent-approve);
      border: 1px solid rgba(16, 185, 129, 0.25);
    }
    .btn-approve:hover:not(.loading) {
      background: var(--accent-approve);
      color: #ffffff;
      box-shadow: 0 0 15px rgba(16, 185, 129, 0.4);
    }

    .btn-reject {
      background: rgba(239, 68, 68, 0.08);
      color: var(--accent-reject);
      border: 1px solid rgba(239, 68, 68, 0.25);
    }
    .btn-reject:hover:not(.loading) {
      background: var(--accent-reject);
      color: #ffffff;
      box-shadow: 0 0 15px rgba(239, 68, 68, 0.4);
    }

    .btn.loading {
      color: transparent !important;
      pointer-events: none;
    }

    .btn.loading::after {
      content: '';
      position: absolute;
      width: 18px;
      height: 18px;
      border: 2px solid transparent;
      border-top-color: currentColor;
      border-radius: 50%;
      animation: spin 0.6s linear infinite;
    }

    @keyframes spin {
      0% { transform: rotate(0deg); }
      100% { transform: rotate(360deg); }
    }

    /* Card fade out */
    .card.fade-out {
      opacity: 0;
      transform: scale(0.9) translateY(10px);
    }

    /* Empty state */
    .empty-state {
      display: none;
      flex-direction: column;
      align-items: center;
      justify-content: center;
      text-align: center;
      padding: 6rem 2rem;
      background: var(--card-bg);
      border: 1px solid var(--card-border);
      border-radius: 24px;
      max-width: 600px;
      margin: 0 auto;
      backdrop-filter: blur(10px);
      box-shadow: 0 10px 30px rgba(0, 0, 0, 0.1);
    }

    .empty-icon {
      font-size: 3rem;
      color: var(--accent-approve);
      margin-bottom: 1.5rem;
      background: rgba(16, 185, 129, 0.1);
      width: 80px;
      height: 80px;
      display: flex;
      align-items: center;
      justify-content: center;
      border-radius: 50%;
      border: 1px solid rgba(16, 185, 129, 0.2);
    }

    .empty-state h2 {
      font-size: 1.75rem;
      font-weight: 600;
      margin-bottom: 0.5rem;
    }

    .empty-state p {
      color: var(--text-secondary);
      font-weight: 300;
    }

    /* Slide-out modal */
    .modal-overlay {
      position: fixed;
      top: 0;
      left: 0;
      width: 100vw;
      height: 100vh;
      background: rgba(0, 0, 0, 0.7);
      backdrop-filter: blur(6px);
      -webkit-backdrop-filter: blur(6px);
      z-index: 100;
      opacity: 0;
      pointer-events: none;
      transition: opacity 0.4s ease;
    }
    .modal-overlay.active {
      opacity: 1;
      pointer-events: all;
    }

    .modal {
      position: fixed;
      top: 0;
      right: 0;
      width: 480px;
      max-width: 100%;
      height: 100vh;
      background: rgba(10, 15, 26, 0.98);
      backdrop-filter: blur(25px);
      -webkit-backdrop-filter: blur(25px);
      border-left: 1px solid var(--card-border);
      box-shadow: -10px 0 40px rgba(0, 0, 0, 0.6);
      z-index: 101;
      transform: translateX(100%);
      transition: transform 0.4s cubic-bezier(0.16, 1, 0.3, 1);
      display: flex;
      flex-direction: column;
    }
    .modal.active {
      transform: translateX(0);
    }

    .modal-header {
      padding: 2.5rem;
      border-bottom: 1px solid rgba(255, 255, 255, 0.05);
      display: flex;
      justify-content: space-between;
      align-items: center;
    }

    .modal-header h2 {
      font-size: 1.5rem;
      font-weight: 700;
      background: linear-gradient(135deg, #ffffff 50%, #94a3b8 100%);
      -webkit-background-clip: text;
      -webkit-text-fill-color: transparent;
    }

    .close-btn {
      font-size: 2rem;
      color: var(--text-secondary);
      background: none;
      border: none;
      cursor: pointer;
      transition: color 0.2s ease;
    }
    .close-btn:hover {
      color: #ffffff;
    }

    .modal-body {
      padding: 2.5rem;
      overflow-y: auto;
      flex: 1;
    }

    .status-banner {
      padding: 1rem;
      border-radius: 12px;
      font-weight: 600;
      font-size: 1.1rem;
      text-align: center;
      margin-bottom: 2rem;
    }
    .status-banner.approved {
      background: rgba(16, 185, 129, 0.1);
      color: var(--accent-approve);
      border: 1px solid rgba(16, 185, 129, 0.2);
    }
    .status-banner.rejected {
      background: rgba(239, 68, 68, 0.1);
      color: var(--accent-reject);
      border: 1px solid rgba(239, 68, 68, 0.2);
    }

    .detail-section {
      margin-bottom: 2rem;
    }

    .detail-section h3 {
      font-size: 0.85rem;
      text-transform: uppercase;
      letter-spacing: 0.1em;
      color: var(--text-secondary);
      margin-bottom: 0.75rem;
      font-weight: 500;
    }

    .detail-section p {
      font-size: 1rem;
      color: #cbd5e1;
      margin-bottom: 0.5rem;
      line-height: 1.5;
    }

    .comments-text {
      background: rgba(255, 255, 255, 0.02);
      border: 1px solid rgba(255, 255, 255, 0.05);
      padding: 1rem;
      border-radius: 10px;
      font-style: italic;
      color: #94a3b8;
    }

    .audit-trail {
      display: flex;
      flex-direction: column;
      gap: 1rem;
    }

    .audit-step {
      background: rgba(255, 255, 255, 0.02);
      border: 1px solid rgba(255, 255, 255, 0.05);
      border-radius: 10px;
      padding: 1rem;
      position: relative;
    }

    .audit-step-role {
      font-size: 0.75rem;
      font-weight: 600;
      color: #64748b;
      text-transform: uppercase;
      margin-bottom: 0.25rem;
    }

    .audit-step-text {
      font-size: 0.9rem;
      color: #94a3b8;
      line-height: 1.5;
    }
  </style>
</head>
<body>
  <div class="glow-spot glow-left"></div>
  <div class="glow-spot glow-right"></div>

  <div class="container">
    <header>
      <h1>Ambient Expense Platform</h1>
      <p>Manager Decision Center</p>
    </header>

    <div id="cards-container" class="cards-grid"></div>

    <div id="empty-state" class="empty-state">
      <div class="empty-icon">✓</div>
      <h2>All Claims Decided</h2>
      <p>There are currently no expense claims requiring approval.</p>
    </div>
  </div>

  <!-- Slide-out Modal -->
  <div class="modal-overlay" id="modal-overlay" onclick="closeModal()"></div>
  <div class="modal" id="modal">
    <div class="modal-header">
      <h2>Agent Compliance Review</h2>
      <button class="close-btn" onclick="closeModal()">&times;</button>
    </div>
    <div class="modal-body">
      <div id="modal-status-banner" class="status-banner"></div>

      <div class="detail-section">
        <h3>Expense Details</h3>
        <p><strong>Description:</strong> <span id="modal-desc"></span></p>
        <p><strong>Amount:</strong> <span id="modal-amount"></span></p>
        <p><strong>Decision Actor:</strong> <span id="modal-approver"></span></p>
      </div>

      <div class="detail-section">
        <h3>Comments</h3>
        <p id="modal-comments" class="comments-text"></p>
      </div>

      <div class="detail-section">
        <h3>Agent Operations Log</h3>
        <div id="modal-audit-trail" class="audit-trail"></div>
      </div>
    </div>
  </div>

  <script>
    // Keep track of active action session IDs to avoid overwriting or removing them during polling
    const activeActions = new Set();

    // Fetch pending approvals on load and start periodic polling (every 3 seconds)
    document.addEventListener("DOMContentLoaded", () => {
      fetchPending();
      setInterval(fetchPending, 3000);
    });

    async function fetchPending() {
      const container = document.getElementById("cards-container");
      const emptyState = document.getElementById("empty-state");
      
      try {
        const response = await fetch("/api/pending");
        if (!response.ok) throw new Error("Failed to load approvals.");
        
        const data = await response.json();
        const pendingSessionIds = new Set(data.map(item => item.session_id));
        
        // 1. Remove cards that are no longer pending (and not currently being acted upon)
        const existingCards = container.querySelectorAll(".card");
        existingCards.forEach(card => {
          const sessionId = card.id.replace("card-", "");
          if (!pendingSessionIds.has(sessionId) && !activeActions.has(sessionId)) {
            card.classList.add("fade-out");
            setTimeout(() => card.remove(), 500);
          }
        });
        
        // 2. Add or update cards
        data.forEach(item => {
          let card = document.getElementById(`card-${item.session_id}`);
          if (activeActions.has(item.session_id)) {
            // Skip updating if we are currently executing approve/reject action
            return;
          }
          
          if (!card) {
            card = document.createElement("div");
            card.className = "card";
            card.id = `card-${item.session_id}`;
            container.appendChild(card);
          }
          
          // Update the innerHTML to match latest details
          card.innerHTML = `
            <div class="card-header">
              <span class="session-pill">ID: ${item.session_id.substring(0, 12)}</span>
            </div>
            <div class="card-amount">$${parseFloat(item.amount).toFixed(2)}</div>
            <div class="card-description">${item.description}</div>
            <div class="card-message">"${item.message}"</div>
            <div class="card-actions">
              <button class="btn btn-reject" onclick="takeAction('${item.session_id}', false)">Reject</button>
              <button class="btn btn-approve" onclick="takeAction('${item.session_id}', true)">Approve</button>
            </div>
          `;
        });
        
        // 3. Handle empty state visibility after DOM updates
        setTimeout(() => {
          const remainingCards = container.querySelectorAll(".card:not(.fade-out)");
          if (remainingCards.length === 0) {
            emptyState.style.display = "flex";
          } else {
            emptyState.style.display = "none";
          }
        }, 600);

      } catch (error) {
        console.error("Error loading approvals:", error);
      }
    }

    async function takeAction(sessionId, approved) {
      activeActions.add(sessionId);
      const card = document.getElementById(`card-${sessionId}`);
      const btn = approved ? card.querySelector(".btn-approve") : card.querySelector(".btn-reject");
      const allButtons = card.querySelectorAll(".btn");

      // Set Loading State
      allButtons.forEach(b => b.setAttribute("disabled", "true"));
      btn.classList.add("loading");

      try {
        const response = await fetch(`/api/action/${sessionId}`, {
          method: "POST",
          headers: {
            "Content-Type": "application/json"
          },
          body: JSON.stringify({ approved })
        });

        if (!response.ok) throw new Error("Action failed.");
        
        const result = await response.json();

        // 1. Show the Agent Compliance Review Modal
        openModal(result);

        // 2. Animate and remove card from grid
        card.classList.add("fade-out");
        setTimeout(() => {
          card.remove();
          activeActions.delete(sessionId);
          // Check if grid is empty
          if (document.querySelectorAll(".card").length === 0) {
            document.getElementById("empty-state").style.display = "flex";
          }
        }, 500);

      } catch (error) {
        console.error(error);
        alert("Error sending approval decision to Agent Runtime.");
        allButtons.forEach(b => b.removeAttribute("disabled"));
        btn.classList.remove("loading");
        activeActions.delete(sessionId);
      }
    }

    function openModal(data) {
      const overlay = document.getElementById("modal-overlay");
      const modal = document.getElementById("modal");
      const banner = document.getElementById("modal-status-banner");
      
      const out = data.output || {};
      const status = out.status || "Unknown";
      const approver = out.approver || "Agent Platform";
      const comments = out.review_comments || "None";
      const amount = out.amount ? `$${parseFloat(out.amount).toFixed(2)}` : "Unspecified";
      const desc = out.description || "Unspecified";

      // Set banner class and text
      banner.className = `status-banner ${status.toLowerCase()}`;
      banner.innerText = `Decision: ${status}`;

      document.getElementById("modal-desc").innerText = desc;
      document.getElementById("modal-amount").innerText = amount;
      document.getElementById("modal-approver").innerText = approver;
      document.getElementById("modal-comments").innerText = comments;

      // Populate Audit Trail
      const trail = document.getElementById("modal-audit-trail");
      trail.innerHTML = "";
      
      if (data.messages && data.messages.length > 0) {
        data.messages.forEach(msg => {
          const step = document.createElement("div");
          step.className = "audit-step";
          step.innerHTML = `
            <div class="audit-step-role">Agent Stream</div>
            <div class="audit-step-text">${msg}</div>
          `;
          trail.appendChild(step);
        });
      } else {
        trail.innerHTML = "<p>No workflow events recorded.</p>";
      }

      // Slide in
      overlay.classList.add("active");
      modal.classList.add("active");
    }

    function closeModal() {
      document.getElementById("modal-overlay").classList.remove("active");
      document.getElementById("modal").classList.remove("active");
    }
  </script>
</body>
</html>
    """
