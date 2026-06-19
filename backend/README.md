# Ambient Expense Agent (Backend)

This directory contains the core agentic backend for the Ambient Expense processing platform. The backend parses incoming expense reports, automatically approves standard transactions under $100, and triggers a human-in-the-loop pause for any expense of $100 or greater.

## Tech Stack
* **Framework**: Google Agent Development Kit (ADK) 2.0
* **Platform**: Vertex AI Agent Runtime (Reasoning Engines)
* **Storage / Context**: Vertex AI Session Service
* **Development Manager**: `uv` Python package manager

## Folder Structure
* **[app/](app)**: Contains the core agent implementation logic (`agent.py`) and agent runtime wrapper application (`agent_runtime_app.py`).
* **[tests/](tests)**: Integration and unit tests validating reasoning engine behavior.
* **[deployment/](deployment)**: Configuration scripts for deploying the engine.

## Step-by-Step Deployment Instructions

### Step 1: Install Prerequisites
Ensure you have the `uv` tool and Google Cloud CLI installed.
Install the Google Agents CLI tool:
```bash
uv tool install google-agents-cli
```

### Step 2: Configure Google Cloud Project
Authenticate with GCP and set your project ID:
```bash
gcloud auth login
gcloud config set project <YOUR_PROJECT_ID>
```

### Step 3: Enable Google Generative Platform APIs
Enable the required APIs:
```bash
gcloud services enable aiplatform.googleapis.com run.googleapis.com pubsub.googleapis.com cloudbuild.googleapis.com
```

### Step 4: Install Dependencies & Setup Scaffolding
From within this directory, run:
```bash
uvx google-agents-cli setup
agents-cli install
```

### Step 5: Test Locally (Playground)
Run the agent playground locally to verify it starts and loads without errors:
```bash
agents-cli playground
```

### Step 6: Deploy to Vertex AI Agent Runtime
Deploy the agent to the remote Agent Runtime registry:
```bash
agents-cli deploy
```
This command output will yield a reasoning engine resource name (e.g. `projects/<PROJECT_NUMBER>/locations/us-west1/reasoningEngines/<ENGINE_ID>`), which you will need to copy and provide to the Manager Dashboard frontend.
