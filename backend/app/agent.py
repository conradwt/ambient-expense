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

import os
import json
import re
from typing import Any
from pydantic import BaseModel, Field

from google.adk.agents.context import Context
from google.adk.apps import App, ResumabilityConfig
from google.adk.events.event import Event
from google.adk.events.request_input import RequestInput
from google.adk.workflow import Workflow, Edge, node
from google.genai import types

import google.auth

# Setup environment variables for Vertex AI
_, project_id = google.auth.default()
os.environ["GOOGLE_CLOUD_PROJECT"] = project_id
os.environ["GOOGLE_CLOUD_LOCATION"] = "global"
os.environ["GOOGLE_GENAI_USE_VERTEXAI"] = "True"

# 1. Define Input and Output schemas using Pydantic Models
class ExpenseReport(BaseModel):
    amount: float = Field(description="The amount of the expense in dollars.")
    description: str = Field(description="The description of the expense claim.")

class ExpenseApproval(BaseModel):
    amount: float = Field(description="The amount of the expense.")
    description: str = Field(description="The description of the expense.")
    status: str = Field(description="The final status: Approved or Rejected.")
    approver: str = Field(description="The entity that approved/rejected the claim (Auto-Approve or Human Review).")
    review_comments: str | None = Field(default=None, description="Optional reviewer comments or feedback.")

# Helper to parse any raw input into a structured ExpenseReport
def parse_expense_input(node_input: Any) -> ExpenseReport:
    if isinstance(node_input, ExpenseReport):
        return node_input

    amount = 0.0
    description = "Unspecified expense claim"

    if isinstance(node_input, dict):
        amount = float(node_input.get("amount", 0.0))
        description = str(node_input.get("description", description))
        return ExpenseReport(amount=amount, description=description)

    text_content = ""
    if hasattr(node_input, "parts") and node_input.parts:
        text_content = " ".join(part.text for part in node_input.parts if part.text)
    elif hasattr(node_input, "text") and node_input.text:
        text_content = node_input.text
    elif isinstance(node_input, str):
        text_content = node_input

    if text_content:
        # Check if the content is a JSON string
        try:
            data = json.loads(text_content)
            if isinstance(data, dict):
                amount = float(data.get("amount", 0.0))
                description = str(data.get("description", description))
                return ExpenseReport(amount=amount, description=description)
        except Exception:
            pass

        # Try to parse natural language text (e.g. "spent $120 on monitor")
        matches = re.findall(r'\$?\s*(\d+(?:\.\d{2})?)', text_content)
        if matches:
            amount = float(matches[0])
        description = text_content

    return ExpenseReport(amount=amount, description=description)

# 2. Define workflow nodes

# Classifier node: parses raw input and routes to either auto_approve or review_agent
@node
def classify_expense(node_input: Any) -> Event:
    expense = parse_expense_input(node_input)
    if expense.amount < 100.0:
        return Event(output=expense, route="auto_approve")
    else:
        return Event(output=expense, route="review")

# Auto-approve node: instantly approves expenses under $100
@node
def auto_approve(node_input: ExpenseReport):
    msg = f"Expense of ${node_input.amount:.2f} for '{node_input.description}' has been automatically approved."
    yield Event(content=types.Content(role='model', parts=[types.Part.from_text(text=msg)]))
    yield Event(
        output=ExpenseApproval(
            amount=node_input.amount,
            description=node_input.description,
            status="Approved",
            approver="Auto-Approve",
            review_comments="Automatically approved as the claim amount is under $100."
        )
    )

# Review agent node: pauses the execution (RequestInput) for expenses >= $100
@node(rerun_on_resume=True)
async def review_agent(ctx: Context, node_input: ExpenseReport):
    interrupt_id = "review_decision"
    if not ctx.resume_inputs or interrupt_id not in ctx.resume_inputs:
        msg = f"Expense review needed for ${node_input.amount:.2f} (Description: '{node_input.description}')."
        # Yield the text message event for display
        yield Event(content=types.Content(role='model', parts=[types.Part.from_text(text=msg)]))
        # Pause execution and ask for human input
        yield RequestInput(
            interrupt_id=interrupt_id,
            message=f"{msg} Approve? (Yes/No)"
        )
        return

    # Process the human response
    raw_response = ctx.resume_inputs[interrupt_id]
    if isinstance(raw_response, dict):
        human_response = (
            raw_response.get("response")
            or raw_response.get("output")
            or (list(raw_response.values())[0] if raw_response else "")
        )
    else:
        human_response = raw_response
    
    human_response = str(human_response).strip()
    status = "Approved" if human_response.lower() in ("yes", "y", "approve") else "Rejected"
    
    msg = f"Expense of ${node_input.amount:.2f} for '{node_input.description}' has been {status.lower()} by reviewer (Comments: {human_response})."
    yield Event(content=types.Content(role='model', parts=[types.Part.from_text(text=msg)]))
    yield Event(
        output=ExpenseApproval(
            amount=node_input.amount,
            description=node_input.description,
            status=status,
            approver="Human Review",
            review_comments=f"Human reviewer decision: {human_response}"
        )
    )

# 3. Create the workflow graph
# The graph has conditional edges from classify_expense to auto_approve/review_agent
edges = [
    ("START", classify_expense),
    Edge(from_node=classify_expense, to_node=auto_approve, route="auto_approve"),
    Edge(from_node=classify_expense, to_node=review_agent, route="review"),
]

root_agent = Workflow(
    name="ambient_expense_workflow",
    edges=edges,
    output_schema=ExpenseApproval,
    description="Streamlines expense reporting by auto-approving small claims and routing large ones to human review."
)

# 4. Wrap with the App class and enable ResumabilityConfig (required for HITL)
app = App(
    root_agent=root_agent,
    name="app",  # Must match the directory name "app"
    resumability_config=ResumabilityConfig(is_resumable=True)
)
