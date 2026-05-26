# Chat-GEN Commands Reference

This file lists the main commands for setup, login, API usage, worker usage, queue handling, run inspection, validation, testing, and GitHub workflow.

Each command includes a single-line comment explaining what it does.

## 1. Environment Setup

```bash
python3 -m venv .venv
# Create a local Python virtual environment.
```

```bash
source .venv/bin/activate
# Activate the local Python virtual environment.
```

```bash
pip install -r requirements.txt
# Install Python dependencies for API, worker, validation, and Playwright automation.
```

```bash
python3 -m playwright install chrome
# Install Playwright browser support for Google Chrome automation.
```

```bash
python3 --version
# Confirm Python version before running the worker.
```

## 2. ChatGPT Login Setup

```bash
python3 run.py --login
# Open headed Chrome and complete one-time manual ChatGPT login.
```

```bash
python3 run.py --doctor
# Check local dependencies, folders, Chrome, DB, project config, and lock status.
```

```bash
python3 run.py --force-unlock
# Remove stale worker lock if no browser generation is currently running.
```

## 3. Run API Server

```bash
python3 -m uvicorn src.api:app --host 127.0.0.1 --port 8000
# Start the local FastAPI server for consulting-app requests.
```

```bash
curl http://127.0.0.1:8000/health
# Check whether the API server is alive and connected to SQLite.
```

```bash
curl http://127.0.0.1:8000/queue
# List queued, running, failed, and completed queue items.
```

```bash
curl http://127.0.0.1:8000/callbacks
# List callback delivery attempts and retry status.
```

## 3A. Open Internal Worker UI

```bash
open http://127.0.0.1:8000/ui/dashboard
# Open the internal Chat-GEN dashboard in the default macOS browser.
```

```bash
open http://127.0.0.1:8000/ui/runs/new
# Open the Create Run form to submit a resume request without curl.
```

```bash
open http://127.0.0.1:8000/ui/runs
# Open the runs list page.
```

```bash
open http://127.0.0.1:8000/ui/queue
# Open the queue status page.
```

```bash
open http://127.0.0.1:8000/ui/projects
# Open the read-only ChatGPT project registry page.
```

## 4. Submit Resume Request Through API

```bash
curl -X POST http://127.0.0.1:8000/generate-resume -H "Content-Type: application/json" --data @examples/generate_resume_request.json
# Submit the sample consulting-app request and enqueue a resume generation job.
```

```bash
curl http://127.0.0.1:8000/runs/demo-run-001
# Check status for the sample run_id after submitting the example request.
```

```bash
curl http://127.0.0.1:8000/runs/demo-run-001/output
# Fetch final result.json-style output for the sample run when complete.
```

## 5. Multi-Project API Rules

```json
{"project_id":"resume_gen","consultant_id":"consultant_123","job_id":"job_456","market_role":"DevOps Engineer","base_resume":"...","job_description":"...","output_format":"..."}
```

```text
# Valid public API shape: send project_id only, not project_url.
```

```json
{"project_url":"https://chatgpt.com/g/g-p-example/project","consultant_id":"consultant_123","job_id":"job_456","market_role":"DevOps Engineer","base_resume":"...","job_description":"...","output_format":"..."}
```

```text
# Invalid public API shape: project_url is rejected with HTTP 422.
```

## 6. Run Long-Running Worker

```bash
python3 worker.py
# Start the long-running worker that processes queued jobs and retries callbacks.
```

```bash
python3 worker.py --once
# Run one worker loop and exit after processing due callbacks or one queued item.
```

```bash
python3 worker.py --once --log-level ERROR
# Smoke test worker startup with minimal console output.
```

```bash
python3 worker.py --sleep-seconds 5
# Start worker with a custom idle polling interval.
```

## 7. Local File Mode

```bash
python3 run.py --dry-run
# Validate local inputs and prompt size without opening ChatGPT.
```

```bash
python3 run.py --run
# Run full generation using inputs/base_resume.txt, inputs/jd.txt, and inputs/output_format.txt.
```

```bash
python3 run.py --run --log-level DEBUG
# Run full local generation with verbose console logging.
```

## 8. Structured Input Mode

```bash
python3 run.py --input examples/generate_resume_request.json --dry-run
# Validate a structured input JSON package without opening ChatGPT.
```

```bash
python3 run.py --input examples/generate_resume_request.json
# Run one structured input package directly through ChatGPT automation.
```

```bash
python3 run.py --enqueue examples/generate_resume_request.json --priority 100
# Add a structured input JSON package to the SQLite queue.
```

```bash
python3 run.py --queue-run-next
# Process the next queued resume-generation job once.
```

```bash
python3 run.py --queue-list
# List queue items from the CLI.
```

## 9. Run History And Output

```bash
python3 run.py --list
# List recent stored runs from SQLite.
```

```bash
python3 run.py --show demo-run-001
# Show one run by run_id.
```

```bash
python3 run.py --show 1
# Show one run by SQLite DB id.
```

```bash
python3 run.py --export demo-run-001
# Export final resume text for a run into output/exports.
```

```bash
python3 run.py --validate-output demo-run-001
# Re-run output validators for an existing run.
```

```bash
python3 run.py --retry demo-run-001
# Retry a previous run using its saved input artifact.
```

## 10. Inspect Local Artifacts

```bash
open runs
# Open the generated runs folder in Finder on macOS.
```

```bash
open output/logs
# Open log files in Finder on macOS.
```

```bash
sqlite3 data/chatgen.db ".tables"
# List SQLite tables for runs, queue, validation, artifacts, and callbacks.
```

```bash
sqlite3 data/chatgen.db "select id, run_uid, status, project_id, job_id from runs order by id desc limit 10;"
# Show recent run statuses with project routing details.
```

```bash
sqlite3 data/chatgen.db "select id, run_uid, status, attempts, max_attempts from queue order by id desc limit 10;"
# Show recent queue records and retry attempt counts.
```

```bash
sqlite3 data/chatgen.db "select id, run_uid, status, attempts, max_attempts, last_error from callback_deliveries order by id desc limit 10;"
# Show recent callback delivery attempts and failures.
```

## 11. Validation And Tests

```bash
python3 -m unittest discover -s tests
# Run the full unit test suite.
```

```bash
python3 -m compileall run.py worker.py src tests
# Check Python syntax/import compilation across the project.
```

```bash
python3 - <<'PY'
from src.api import app
print(app.title)
PY
# Verify the FastAPI app imports successfully.
```

```bash
python3 - <<'PY'
from src.prompt_builder import load_config
from src.core.project_registry import resolve_default_project
cfg = load_config("config.yaml")
print(resolve_default_project(cfg).to_dict())
PY
# Verify default ChatGPT Project resolution from config.yaml.
```

## 12. Git Commands

```bash
git status --short --branch
# Show current branch and changed files.
```

```bash
git diff --stat
# Show summary of unstaged code changes.
```

```bash
git add .
# Stage all current project changes.
```

```bash
git commit -m "Add clear commit message."
# Commit staged changes locally.
```

```bash
git push
# Push the current branch to GitHub.
```

## 13. Recommended End-To-End Local Run

```bash
source .venv/bin/activate
# Activate the project virtual environment.
```

```bash
python3 run.py --login
# Make sure ChatGPT login/session is ready.
```

```bash
python3 -m uvicorn src.api:app --host 127.0.0.1 --port 8000
# Start the API and internal UI server in one terminal.
```

```bash
python3 worker.py
# Start the queue worker in another terminal.
```

```bash
open http://127.0.0.1:8000/ui/dashboard
# Use the browser UI to create runs, inspect progress, and view outputs.
```

```bash
curl -X POST http://127.0.0.1:8000/generate-resume -H "Content-Type: application/json" --data @examples/generate_resume_request.json
# Submit a sample job from a third terminal.
```

```bash
curl http://127.0.0.1:8000/runs/demo-run-001
# Poll the run status until it reaches a final status.
```

```bash
curl http://127.0.0.1:8000/runs/demo-run-001/output
# Fetch final resume output after completion.
```

