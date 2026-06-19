# Ambient Expense Platform

This project implements an event-driven expense processing system with an agentic backend and an interactive manager approval dashboard.

## Folder Structure

The repository is organized into the following main directories:

* **[backend/](backend)**: Contains the agent logic, configurations, and deployment settings for the expense processing agent built using the Google Agent Development Kit (ADK) 2.0. This component runs on Vertex AI Agent Runtime (Reasoning Engines).
* **[frontend/](frontend)**: Contains the FastAPI application hosting the manager approval dashboard. This dashboard tracks pending reviews and permits managers to approve/reject claims.

## Tech Stack Overview

### Backend (Expense Processing Agent)
* **Framework**: Google Agent Development Kit (ADK) 2.0
* **Platform**: Vertex AI Agent Runtime (Reasoning Engines)
* **State Management**: Vertex AI Session Service

### Frontend (Manager Dashboard)
* **Web Server**: FastAPI (Python 3.12)
* **Client Library**: `vertexai` Python SDK
* **UI/UX Stack**: HTML5, CSS3 (Glassmorphism layout, Outfit font, 3-second auto-polling with DOM sync)

---

For detailed descriptions, requirements, and deployment instructions, refer to the respective README files in [backend/README.md](backend/README.md) and [frontend/README.md](frontend/README.md).
