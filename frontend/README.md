# Ambient Expense Manager Dashboard (Frontend)

This directory contains the Manager Dashboard for the Ambient Expense processing platform. The dashboard serves as a frontend interface allowing managers to view pending approvals, approve/reject transactions, and review the detailed execution logs of the agent. It also hosts the endpoint used by Pub/Sub to ingest new claims.

## Tech Stack
* **Server Framework**: FastAPI (Python 3.12)
* **Client SDK**: `vertexai` Python SDK (for invoking Reasoning Engine execution clients)
* **Ingestion Integration**: Pub/Sub push subscriber handling both wrapped and unwrapped event schemas.
* **UI/UX Stack**: HTML5, Vanilla CSS3 (Glassmorphism theme, Outfit custom Google Font, 3-second auto-polling with stateful DOM syncing).

## Folder Structure
* **[main.py](main.py)**: The FastAPI server hosting the HTML UI, `/api/pending`, `/api/action/{session_id}`, and `/api/ingest` endpoints.
* **`pyproject.toml` / `uv.lock`**: Dependency specifications.

## Step-by-Step Deployment Instructions

### Step 1: Deploy to Google Cloud Run
Deploy the frontend service to Cloud Run. Make sure to supply the project ID and the agent runtime resource name (retrieved when deploying the backend agent) as environment variables:
```bash
gcloud run deploy expense-manager-dashboard \
  --source . \
  --project=<YOUR_PROJECT_ID> \
  --region=us-west1 \
  --set-env-vars=GOOGLE_CLOUD_PROJECT=<YOUR_PROJECT_ID>,AGENT_RUNTIME_ID=projects/<YOUR_PROJECT_NUMBER>/locations/us-west1/reasoningEngines/<YOUR_ENGINE_ID> \
  --allow-unauthenticated
```
Take note of the returned service URL (e.g. `https://expense-manager-dashboard-<RANDOM_HASH>.run.app`).

### Step 2: Grant Permissions to the Service Account
Cloud Run uses a default service account (or a specified one). Grant this service account the Vertex AI User role (`roles/aiplatform.user`) so it is allowed to interact with the backend agent:
```bash
gcloud projects add-iam-policy-binding <YOUR_PROJECT_ID> \
  --member="serviceAccount:<YOUR_PROJECT_NUMBER>-compute@developer.gserviceaccount.com" \
  --role="roles/aiplatform.user"
```

### Step 3: Configure Pub/Sub push subscription
Update (or create) the push subscription for the `expense-reports` topic to target the dashboard's `/api/ingest` endpoint:
```bash
gcloud pubsub subscriptions update expense-reports-push \
  --push-endpoint="https://expense-manager-dashboard-<YOUR_HASH>.run.app/api/ingest" \
  --project=<YOUR_PROJECT_ID>
```
*(If creating a new subscription, make sure to specify the `expense-reports` topic and a dead-letter topic/policy).*

### Step 4: Access the Dashboard
Navigate to the Cloud Run service URL in your browser. The dashboard will poll for new pending claims and display them in real time without requiring browser refreshes.
