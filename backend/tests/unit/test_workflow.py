# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

import json
import pytest
from google.adk.runners import InMemoryRunner
from google.genai import types

from app.agent import app

def get_field(obj, name):
    if isinstance(obj, dict):
        return obj.get(name)
    return getattr(obj, name)

@pytest.mark.asyncio
async def test_auto_approve():
    """Test that expenses under $100 are automatically approved."""
    runner = InMemoryRunner(app=app)
    session = await runner.session_service.create_session(
        app_name="app", user_id="test_user"
    )
    
    input_data = {"amount": 45.50, "description": "Team lunch"}
    message_text = json.dumps(input_data)
    
    events = []
    async for event in runner.run_async(
        user_id="test_user",
        session_id=session.id,
        new_message=types.Content(role="user", parts=[types.Part.from_text(text=message_text)]),
    ):
        events.append(event)
        
    # The final event should have the ExpenseApproval output
    approval_event = next(
        e for e in events 
        if e.node_info and 'auto_approve' in e.node_info.path and e.output is not None
    )
    output = approval_event.output
    assert get_field(output, "status") == "Approved"
    assert get_field(output, "approver") == "Auto-Approve"
    assert get_field(output, "amount") == 45.50

@pytest.mark.asyncio
async def test_human_review_approve():
    """Test that expenses of $100 or more require review and can be approved."""
    runner = InMemoryRunner(app=app)
    session = await runner.session_service.create_session(
        app_name="app", user_id="test_user"
    )
    
    input_data = {"amount": 120.00, "description": "New monitor"}
    message_text = json.dumps(input_data)
    
    events = []
    async for event in runner.run_async(
        user_id="test_user",
        session_id=session.id,
        new_message=types.Content(role="user", parts=[types.Part.from_text(text=message_text)]),
    ):
        events.append(event)
        
    # Find the event requesting input (adk_request_input)
    pause_event = next(
        e for e in events 
        if e.content and any(
            p.function_call and p.function_call.name == "adk_request_input" 
            for p in e.content.parts
        )
    )
    assert "review_decision" in pause_event.long_running_tool_ids
    
    # Resume the session with approval
    resume_msg = types.Content(
        role="user",
        parts=[
            types.Part(
                function_response=types.FunctionResponse(
                    name="adk_request_input",
                    id="review_decision",
                    response={"response": "Yes"}
                )
            )
        ]
    )
    
    resume_events = []
    async for event in runner.run_async(
        user_id="test_user",
        session_id=session.id,
        new_message=resume_msg
    ):
        resume_events.append(event)
        
    # The final event should contain the ExpenseApproval
    final_event = next(
        e for e in resume_events 
        if e.node_info and 'review_agent' in e.node_info.path and e.output is not None
    )
    output = final_event.output
    assert get_field(output, "status") == "Approved"
    assert get_field(output, "approver") == "Human Review"
    assert get_field(output, "amount") == 120.00
    assert "Human reviewer decision: Yes" in get_field(output, "review_comments")
