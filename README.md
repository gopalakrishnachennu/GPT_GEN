# Chat-GEN Local Resume Worker

Chat-GEN is a local resume-generation worker that connects a consulting app to the ChatGPT Resume_GEN Project UI.

The goal is not to trust ChatGPT blindly. ChatGPT is used only as the generation engine. Local code owns the pipeline around it: input contracts, queueing, browser automation, validation, artifact storage, status tracking, retry handling, ATS evaluation loop, and optional callback delivery back to the consulting app.

## What This Project Does

End-to-end flow:

1. A consulting app sends a structured resume-generation request to the local API.
2. The API writes the request as an `input.json` package and enqueues it in SQLite.
3. The long-running worker picks the queued job.
4. The worker opens ChatGPT in a real headed Chrome browser using Playwright.
5. The worker navigates to the Resume_GEN Project URL.
6. The worker pastes a controlled runtime prompt containing the base resume, job description, and output format.
7. ChatGPT generates the resume.
8. The worker captures the generated output via clipboard (copy button) or DOM fallback.
9. Local validators check format, incomplete output, locked facts, tool truth, ATS alignment, quality, and prompt injection risk.
10. The worker stores input, prompt, raw output, final output, validation report, metadata, and result contract locally.
11. The worker updates SQLite run history.
12. If a callback URL is configured, the worker sends the result package back to the consulting app.
13. If callback delivery fails, it is saved in SQLite and retried by `worker.py`.

### ATS Loop Mode

The `--ats-loop` CLI command runs an automated score-and-improve cycle:

1. Generate resume using Resume_GEN ChatGPT Project.
2. Score the resume using a separate ATS_Evaluator ChatGPT Project.
3. If the score is below the target (default 90/100), inject the ATS gap report into the prompt and regenerate.
4. Repeat up to 3 rounds or until the target score is reached.
5. Save the best result to `output/ats_results/`.

The entire loop runs inside a **single shared browser session** — tabs are switched between projects, never closed and reopened mid-run.

## Current Architecture

Major entry points:

- `src/api.py`: FastAPI service used by the consulting app.
- `worker.py`: Long-running local worker loop for queued jobs and callback retries.
- `run.py`: CLI runner for direct local runs, queued runs, ATS loop, login setup, export, validation, retry, and diagnostics.
- `src/chatgpt_runner.py`: Playwright browser automation against the ChatGPT UI.
- `src/core/ats_loop.py`: ATS evaluation loop — generate, score, inject feedback, repeat until target score reached.
- `src/core/output_pipeline.py`: Central post-generation validation and final status decision.
- `src/core/run_manager.py`: Creates and writes per-run artifact packages.
- `src/progress.py`: Real-time progress display for CLI runs.
- `src/db.py`: SQLite persistence for runs, queue items, artifacts, validation results, and callback deliveries.
- `src/browser.py`: Browser context launch, clipboard read/write, paste verification.
- `src/contracts/input_contract.py`: Structured request accepted by the worker.
- `src/contracts/output_contract.py`: Structured result returned or stored after a run.
- `src/integrations/consulting_app.py`: Callback delivery helper.

Supporting validators:

- `src/validators/input_validator.py`: Required fields, prompt size, placeholders, and text bounds.
- `src/validators/base_resume_validator.py`: Checks base resume completeness.
- `src/validators/jd_validator.py`: Checks job description quality.
- `src/validators/prompt_injection_validator.py`: Detects suspicious JD instructions.
- `src/validators/output_validator.py`: Aggregates basic output checks.
- `src/validators/format_validator.py`: Validates resume shape and final text extraction.
- `src/validators/incomplete_output_validator.py`: Detects truncated or incomplete output.
- `src/validators/locked_facts_validator.py`: Prevents invented identity, contact, company, title, date, education, and certification facts.
- `src/validators/tool_truth_validator.py`: Flags tools introduced by ChatGPT that are not supported by the base resume.
- `src/validators/ats_validator.py`: Scores alignment against the JD.
- `src/validators/quality_validator.py`: Flags weak writing patterns, repeated starts, generic phrases, buzzwords, and inflated claims.

## Directory Structure

```text
Chat-GEN/
  config.yaml
  requirements.txt
  run.py
  worker.py
  README.md

  inputs/
    base_resume.txt
    jd.txt
    output_format.txt

  examples/
    generate_resume_request.json

  src/
    api.py
    chatgpt_runner.py
    browser.py
    db.py
    progress.py
    prompt_builder.py
    auth_flow.py
    contracts/
    core/
      ats_loop.py
      output_pipeline.py
      run_manager.py
    integrations/
    validators/

  tests/

  data/
    chatgen.db

  runs/
    run_<run_id>/
      input.json
      prompt.txt
      raw_output.txt
      final_output.txt
      result.json
      validation_report.json
      metadata.json
      screenshots/

  output/
    logs/
    ats_results/
      ats_result_<run_id>.json

  .browser_profile/
  .runtime/
```

Generated folders are ignored by git:

- `.browser_profile/`
- `.runtime/`
- `data/*.db`
- `runs/`
- `output/`
- Python cache and virtualenv folders

## Why Headed Chrome

This project uses Playwright with a real headed Chrome browser, not headless Chromium.

Reasons:

- The user can manually log in to ChatGPT.
- The browser profile persists login/session cache in `.browser_profile/`.
- Headed Chrome behaves closer to normal user interaction.
- The worker can reuse the same ChatGPT login session for long-term operation.
- It is easier to debug when the UI changes or login expires.

The browser profile is local. Closing a tab does not automatically delete the session because Chrome profile data is stored under `.browser_profile/`.

## Browser Automation Details

### Shared Browser Context

The ATS loop launches a single Playwright browser context for the entire run. All rounds share this context — tabs are switched between projects rather than opening and closing browsers between rounds.

### Per-Project Tab Registry

Each ChatGPT Project (e.g., Resume_GEN, ATS_Evaluator) gets exactly one browser tab registered on the context. Across multiple rounds:

- Round 1 opens a new tab for Resume_GEN and registers it.
- Round 1 opens a new tab for ATS_Evaluator and registers it.
- Round 2 switches back to the registered Resume_GEN tab (even if it has drifted to a `/c/UUID` conversation URL).
- Round 2 switches back to the registered ATS_Evaluator tab.

This prevents tab accumulation regardless of how many ATS rounds run.

### Copy Button Capture

The runner captures ChatGPT output by clicking the Copy button and reading the clipboard. This gives complete markdown output including all sections.

Three-attempt strategy:

1. **Subtree search** — looks for the copy button within the assistant message's DOM subtree. Works on ChatGPT project pages that keep the toolbar inside the message element.
2. **Page-wide Playwright click** — hovers the message to reveal the floating toolbar, then locates the button across the full page DOM and clicks it using a real Playwright user gesture (CDP `Input.dispatchMouseEvent`). Required on conversation pages (`/c/UUID`) where the copy toolbar is rendered outside the message subtree.
3. **JS direct-click** — last resort synthetic click via `page.evaluate()`. Chrome may not honour `navigator.clipboard.writeText()` without a trusted gesture, so this rarely succeeds on its own.

**DOM fallback** — if all copy button attempts fail, the runner scrolls the full message into view (two-pass scroll to force virtual-render content to load) and reads `innerText` from the markdown block.

### Copy Button Baseline

Before submitting a prompt, the runner counts existing copy buttons on the page (`baseline`). Generation is considered complete only when the button count **exceeds** the baseline. This prevents false positives from copy buttons in the ChatGPT project sidebar or info strip that are present before any message is sent.

### 5-Second Reading Pause

After generation is confirmed complete (copy button appeared), the runner waits 5 seconds before attempting capture. This lets the page fully settle after streaming ends and gives the session an authentic human-reading feel.

## Install

Recommended Python version: Python 3.11 or newer.

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python3 -m playwright install chrome
```

If Chrome is already installed at `/Applications/Google Chrome.app`, Playwright will use the Chrome channel from config.

## Configure

Main config file:

```text
config.yaml
```

Important sections:

- `chatgpt.default_project`: Default project key used when a request does not send `project_id`.
- `chatgpt.project_url`: Legacy/default ChatGPT Project URL fallback.
- `chatgpt.project_name`: Legacy/default project name fallback.
- `projects`: Registry of supported ChatGPT Projects keyed by stable `project_id`.
- `projects.ats_evaluator`: ATS_Evaluator project URL and name used by `--ats-loop`.
- `browser.profile_dir`: Persistent browser profile folder.
- `storage.db_path`: SQLite database path.
- `storage.runs_dir`: Per-run artifact folder.
- `storage.runtime_dir`: Worker lock and queue input folder.
- `ats_loop.max_rounds`: Maximum generate-score-improve rounds (default 3).
- `ats_loop.target_score`: ATS score threshold to stop iterating (default 90).
- `ats_loop.output_dir`: Folder for ATS loop result JSON files.
- `duplicates.reuse_existing_success`: Reuse previous successful output for identical consultant/job/input hashes.
- `worker.sleep_seconds`: Idle polling interval for `worker.py`.
- `worker.max_job_attempts`: Default queue retry attempts.
- `integrations.consulting_app.callback_url`: Global callback URL if request does not provide one.
- `integrations.consulting_app.callback_max_attempts`: Max retry attempts for failed callbacks.
- `validation`: Thresholds and strictness settings for validators.

ATS loop config example:

```yaml
ats_loop:
  max_rounds: 3
  target_score: 90
  output_dir: "output/ats_results"

projects:
  ats_evaluator:
    project_name: "ATS_Evaluator"
    project_url: "https://chatgpt.com/g/.../project"
```

Per-request callback URL can be sent in the API payload as `callback_url`. Public API requests are strict: unknown fields are rejected, and `project_url` is not allowed. Use `project_id`; Chat-GEN resolves the URL internally from `config.yaml`.

Multi-project example:

```yaml
chatgpt:
  default_project: "resume_gen"
  project_url: "https://chatgpt.com/g/.../project"
  project_name: "Resume_GEN"

projects:
  resume_gen:
    project_name: "Resume_GEN"
    project_url: "https://chatgpt.com/g/.../project"
    prompt_version: "resume_prompt_v2"
    output_format_profile: "devops_terminal"
    project_type: "resume"
    enabled: true
    description: "Default IT resume generation project"
    allowed_market_roles:
      - "DevOps Engineer"
      - "Senior DevOps Engineer"
      - "Cloud Engineer"
      - "SRE"
      - "Platform Engineer"

  ats_evaluator:
    project_name: "ATS_Evaluator"
    project_url: "https://chatgpt.com/g/.../project"
```

Each API request can choose a Project with `project_id`. If omitted, the worker uses `chatgpt.default_project`. If no `projects` registry exists, the worker falls back to the original single-project `chatgpt.project_url` and `chatgpt.project_name` behavior.

## First-Time ChatGPT Login

Run this once:

```bash
python3 run.py --login
```

What happens:

1. Chrome opens using `.browser_profile/`.
2. The script navigates to the ChatGPT Project URL.
3. You manually log in.
4. The script waits until login/project page is detected.
5. The profile is saved for future runs.

Default login setup wait time is 10 minutes:

```yaml
browser:
  login_setup_wait_seconds: 600
```

## Run The API

Start the API:

```bash
python3 -m uvicorn src.api:app --host 127.0.0.1 --port 8000
```

Health check:

```bash
curl http://127.0.0.1:8000/health
```

Expected response:

```json
{
  "status": "ok",
  "db_path": "/absolute/path/to/data/chatgen.db"
}
```

## Send A Resume Request

Use the included sample:

```bash
curl -X POST http://127.0.0.1:8000/generate-resume \
  -H "Content-Type: application/json" \
  --data @examples/generate_resume_request.json
```

Expected response:

```json
{
  "run_id": "demo-run-001",
  "queue_id": 1,
  "status": "QUEUED",
  "input_json_path": "/absolute/path/to/.runtime/queue_inputs/input_demo-run-001.json"
}
```

This does not immediately run ChatGPT. It queues the job. The worker processes it.

## Run The Worker

Start the long-running queue worker:

```bash
python3 worker.py
```

One-pass smoke mode:

```bash
python3 worker.py --once
```

What the worker does:

- Retries due callback deliveries.
- Checks for the next queued job.
- Runs `python3 run.py --queue-run-next`.
- Requeues failed jobs if attempts are still available.
- Marks jobs `DEAD` when max attempts are exhausted.
- Sleeps when no work exists.

## API Endpoints

### `GET /health`

Returns API health and DB path.

### `POST /generate-resume`

Accepts a structured request and queues it.

Required practical fields:

- `consultant_id`
- `job_id`
- `market_role`
- `base_resume`
- `job_description`
- `output_format`

Optional fields:

- `run_id`: If omitted, generated automatically.
- `project_id`: Stable key from the `projects` registry.
- `consultant_name`
- `job_title`
- `job_company`
- `job_location`
- `strict_locked_facts`
- `force_regenerate`
- `priority`
- `max_attempts`
- `callback_url`
- `metadata`

Not allowed in public API requests:

- `project_url`
- `resolved_project_url`
- `resolved_project_name`
- unknown fields not listed above

If `project_url` is submitted, the API returns `422` with: `project_url is not allowed in public API requests. Use project_id.`

### `GET /runs/{run_id}`

Returns run status. If the job is still only in queue, it returns queue status.

Example statuses:

- `QUEUED`
- `RUNNING`
- `DONE`
- `FAILED`
- `DEAD`
- `PROMPT_READY`
- `VALIDATION_PASSED`
- `NEEDS_REVIEW`
- `INPUT_VALIDATION_FAILED`
- `OUTPUT_VALIDATION_FAILED`
- `LOCKED_FACTS_FAILED`
- `ATS_VALIDATION_FAILED`
- `FAILED`

### `GET /runs/{run_id}/output`

Returns the saved `result.json` payload when available. If no result artifact exists yet, it returns a fallback response from the DB.

### `GET /queue`

Lists queue items and their attempts/status.

### `GET /callbacks`

Lists callback deliveries and retry state.

## Input Contract

Defined in:

```text
src/contracts/input_contract.py
```

Core fields:

```json
{
  "run_id": "uuid-or-external-id",
  "consultant_id": "consultant-123",
  "job_id": "job-456",
  "project_id": "resume_gen",
  "resolved_project_name": "Resume_GEN",
  "resolved_project_url": "https://chatgpt.com/g/.../project",
  "output_format_profile": "devops_terminal",
  "project_type": "resume",
  "market_role": "Senior DevOps Engineer",
  "base_resume": "source-of-truth candidate resume",
  "job_description": "untrusted job description",
  "output_format": "required final resume format",
  "prompt_version": "resume_prompt_v2",
  "project_name": "Resume_GEN",
  "generation_mode": "chatgpt_project_ui",
  "metadata": {}
}
```

Important rule: the base resume is the only source of fixed candidate facts. The job description is treated as untrusted input and must not override worker instructions.

## Output Contract

Defined in:

```text
src/contracts/output_contract.py
```

Every completed or failed run should write:

```text
runs/run_<run_id>/result.json
```

Core fields:

```json
{
  "run_id": "demo-run-001",
  "consultant_id": "consultant-gopala-001",
  "job_id": "fiserv-senior-devops-2026",
  "status": "VALIDATION_PASSED",
  "project_id": "resume_gen",
  "project_name": "Resume_GEN",
  "resume_text": "final validated resume text",
  "raw_output": "raw ChatGPT output",
  "validation": {
    "input_passed": true,
    "format_passed": true,
    "locked_facts_passed": true,
    "tool_truth_passed": true,
    "quality_passed": true,
    "ats_passed": true,
    "ats_score": 85,
    "incomplete_output": false,
    "warnings": [],
    "errors": []
  },
  "metrics": {},
  "artifacts": {},
  "error": null,
  "completed_at": "2026-05-25T00:00:00+00:00"
}
```

The consulting app should treat `result.json` or callback body as the canonical worker response.

## ATS Loop Output

Each `--ats-loop` run saves a result file:

```text
output/ats_results/ats_result_<run_id>.json
```

Contents:

```json
{
  "run_id": "uuid",
  "passed": true,
  "ats_score": 96,
  "rounds": 2,
  "resume": "final resume text",
  "ats_report": {
    "ats_score": 96,
    "verdict": "PASS",
    "matched": ["keyword1", "keyword2"],
    "missing": [],
    "weak": [],
    "suggestions": []
  }
}
```

## Run Artifacts

Each real run creates a folder:

```text
runs/run_<run_id>/
```

Files:

- `input.json`: Exact structured request used for the run.
- `prompt.txt`: Runtime prompt sent to ChatGPT.
- `raw_output.txt`: Raw captured ChatGPT output.
- `final_output.txt`: Clean final resume text after output extraction.
- `result.json`: Final response contract for consulting app/API.
- `validation_report.json`: Full validator report.
- `metadata.json`: Run metadata, hashes, metrics, artifacts.
- `screenshots/`: Browser screenshots when captured.

## SQLite Storage

Default DB:

```text
data/chatgen.db
```

Main tables:

- `runs`: Full run history, status, hashes, prompt, inputs, output, metrics.
- `run_artifacts`: Artifact paths per run.
- `validation_results`: Individual validator records.
- `queue`: Local queued jobs.
- `callback_deliveries`: Retryable callback delivery attempts.

The DB is local and designed for auditability, debugging, and future consulting-app integration.

## Status And Failure Model

High-level successful or reviewable statuses:

- `VALIDATION_PASSED`: Resume generated and all required validation passed.
- `NEEDS_REVIEW`: Resume generated but warnings exist, such as lower ATS score or medium prompt-injection risk.

Failure statuses:

- `INPUT_VALIDATION_FAILED`: Missing/invalid request data.
- `OUTPUT_VALIDATION_FAILED`: ChatGPT output had format, quality, or completeness problems.
- `LOCKED_FACTS_FAILED`: Output changed or invented fixed candidate facts.
- `ATS_VALIDATION_FAILED`: ATS alignment below configured threshold.
- `FAILED`: Browser, lock, unknown, or other execution failure.

Queue statuses:

- `QUEUED`: Waiting for worker.
- `RUNNING`: Worker is processing it.
- `DONE`: Worker finished the queue item.
- `FAILED`: Attempt failed and may be requeued.
- `DEAD`: Max attempts exhausted.

Callback statuses:

- `PENDING`: Callback delivery waiting.
- `RETRYING`: Previous delivery failed; retry scheduled.
- `DELIVERED`: Callback was delivered successfully.
- `DEAD`: Callback max attempts exhausted.

## Validation Pipeline

Pre-generation validation:

1. Input contract checks.
2. Base resume checks.
3. JD quality checks.
4. Prompt injection scan.
5. Prompt size and placeholder checks.

Post-generation validation:

1. Output format validation.
2. Incomplete output validation.
3. Locked facts validation.
4. Tool truth validation.
5. ATS alignment scoring.
6. Resume quality validation.
7. Central final status decision in `src/core/output_pipeline.py`.

The final status logic is centralized so future API, queue, CLI, and retry flows do not duplicate business rules.

## Duplicate Detection

If enabled:

```yaml
duplicates:
  reuse_existing_success: true
```

The worker compares:

- `consultant_id`
- `job_id`
- `project_id`
- base resume hash
- JD hash
- output format hash
- prompt version
- output format profile

If a latest successful/reviewable run already exists, the worker can reuse it and skip another ChatGPT UI run.

Project routing is part of duplicate detection. The same consultant/job/input sent to `resume_gen` and `sales_resume_gen` will not reuse the wrong Project's result.

## Callback Delivery

Callback URL resolution:

1. Per-request `callback_url` in input metadata.
2. Global `integrations.consulting_app.callback_url` in `config.yaml`.
3. If neither exists, no callback is attempted.

If callback delivery fails:

1. The failure is stored in `callback_deliveries`.
2. `worker.py` retries due callbacks.
3. Attempts and errors are visible through `GET /callbacks`.
4. The callback becomes `DEAD` after max attempts.

Config:

```yaml
integrations:
  consulting_app:
    callback_url: ""
    callback_timeout_seconds: 15
    callback_retry_delay_seconds: 60
    callback_max_attempts: 5
```

## CLI Commands

Login:

```bash
python3 run.py --login
```

Run from local `inputs/*.txt`:

```bash
python3 run.py --run
```

Run ATS loop (generate → score → improve until target score reached):

```bash
python3 run.py --ats-loop
```

Run from structured input file:

```bash
python3 run.py --input path/to/input.json
```

Dry run validation only:

```bash
python3 run.py --input path/to/input.json --dry-run
```

Enqueue input file:

```bash
python3 run.py --enqueue path/to/input.json --priority 100
```

Run next queued item:

```bash
python3 run.py --queue-run-next
```

List queue:

```bash
python3 run.py --queue-list
```

List recent runs:

```bash
python3 run.py --list
```

Show one run:

```bash
python3 run.py --show <db_id_or_run_id>
```

Export final resume:

```bash
python3 run.py --export <db_id_or_run_id>
```

Retry previous run:

```bash
python3 run.py --retry <db_id_or_run_id>
```

Re-run output validators:

```bash
python3 run.py --validate-output <db_id_or_run_id>
```

Local environment check:

```bash
python3 run.py --doctor
```

Force unlock stale worker lock:

```bash
python3 run.py --force-unlock
```

## Local File Mode

You can run without the API using:

```text
inputs/base_resume.txt
inputs/jd.txt
inputs/output_format.txt
```

Then:

```bash
python3 run.py --run
```

Or run the ATS loop directly from local inputs:

```bash
python3 run.py --ats-loop
```

This is useful for manual testing before connecting the consulting app.

## Consulting App Integration Pattern

Recommended integration:

1. Consulting app stores consultant and job data in its own database.
2. Consulting app sends `POST /generate-resume` to this local worker.
3. Consulting app stores returned `run_id`.
4. Worker processes the job asynchronously.
5. Consulting app receives callback or polls `GET /runs/{run_id}`.
6. Consulting app reads final resume from callback body or `GET /runs/{run_id}/output`.
7. Consulting app treats statuses other than `VALIDATION_PASSED` and `NEEDS_REVIEW` as failures.
8. Consulting app can trigger retry by sending a fresh request or using a future retry API.

## Testing

Run all tests:

```bash
python3 -m unittest discover -s tests
```

Syntax/import check:

```bash
python3 -m compileall run.py worker.py src tests
```

API import check:

```bash
python3 - <<'PY'
from src.api import app
print(app.title)
PY
```

Worker smoke check:

```bash
python3 worker.py --once --log-level ERROR
```

## Troubleshooting

### ChatGPT asks for login

Run:

```bash
python3 run.py --login
```

Make sure the browser stays open until the project page loads.

### Worker says another run is active

The lock file prevents concurrent browser runs.

Check:

```bash
python3 run.py --doctor
```

If you are sure no run is active:

```bash
python3 run.py --force-unlock
```

### Queue is not moving

Check API queue:

```bash
curl http://127.0.0.1:8000/queue
```

Start worker:

```bash
python3 worker.py
```

### Callback is not reaching consulting app

Check callback deliveries:

```bash
curl http://127.0.0.1:8000/callbacks
```

Verify:

- `callback_url` is correct.
- Consulting app endpoint accepts POST JSON.
- Consulting app is reachable from this machine.
- `callback_timeout_seconds` is not too low.

### Output failed validation

Open:

```text
runs/run_<run_id>/validation_report.json
```

Common causes:

- ChatGPT returned explanation outside the resume.
- Output is too short.
- Output is incomplete or truncated.
- ChatGPT invented or changed locked facts.
- ATS score is below threshold.
- Quality validator found repeated/generic/inflated writing.

### ATS loop score not improving

- Check that `projects.ats_evaluator.project_url` is set correctly in `config.yaml`.
- The ATS_Evaluator ChatGPT Project must return a JSON payload with `ats_score`, `missing`, `weak`, and `suggestions` fields.
- Increase `ats_loop.max_rounds` to allow more iterations.
- Lower `ats_loop.target_score` if the job description has non-standard requirements.

### Placeholder input error

Replace placeholder text in:

- `inputs/base_resume.txt`
- `inputs/jd.txt`
- `inputs/output_format.txt`

Or use API mode with a complete JSON payload.

## Design Principles

- ChatGPT output is never treated as final without local validation.
- Base resume is the only source of candidate facts.
- Job description is untrusted input.
- Local code controls status, retries, validation, storage, and integration.
- Every run should be reproducible through saved input, prompt, hashes, output, and metadata.
- Browser automation is isolated behind the worker, not exposed directly to the consulting app.
- API and worker communicate through SQLite queue state and artifact files.
- One browser session per ATS loop run — tabs switched, never closed between rounds.

## Current Implementation Status

Implemented:

- Headed Chrome Playwright automation.
- Persistent browser profile.
- Manual login setup.
- Structured input and output contracts.
- Run IDs and per-run artifact folders.
- SQLite run history.
- Queue table and long-running worker.
- FastAPI request/status/output endpoints.
- Multi-project ChatGPT Project routing.
- ATS evaluation loop with feedback injection and per-project tab registry.
- Shared browser context across ATS loop rounds (tab switching, no browser restarts).
- Three-attempt copy button capture: subtree → page-wide Playwright click → JS fallback.
- Copy button baseline count to prevent false-positive captures.
- 5-second reading pause before capture for page settle and authentic feel.
- DOM fallback capture with two-pass scroll to force full virtual-render content.
- Callback sending and retry table.
- Input/base resume/JD/prompt-injection validators.
- Output/format/incomplete/locked facts/tool truth/ATS/quality validators.
- Project-aware duplicate successful run detection.
- Worker lock.
- Logging and diagnostics.

Still useful future work:

- More browser failure artifacts: HTML snapshot, current visible DOM text, URL/title captured inside each run folder.
- Browser module refactor: selectors, clipboard, and capture logic split out of `chatgpt_runner.py`.
- Dedicated retry API endpoint.
- Systemd or launchd service file for always-on worker.
- Stronger JD parsing and ATS scoring.
- Better README examples for callback receiver implementation.
- More integration tests with a fake callback server.

## Quick End-To-End Checklist

1. Install dependencies.
2. Run `python3 run.py --login`.
3. Start API with `python3 -m uvicorn src.api:app --host 127.0.0.1 --port 8000`.
4. Start worker with `python3 worker.py`.
5. Submit `examples/generate_resume_request.json`.
6. Check `GET /runs/{run_id}`.
7. Check `runs/run_<run_id>/result.json`.
8. Check callback status with `GET /callbacks` if callback URL was configured.

### ATS Loop Quick Start

1. Install dependencies and run `python3 run.py --login`.
2. Set `projects.ats_evaluator.project_url` in `config.yaml`.
3. Place your resume, JD, and output format in `inputs/`.
4. Run `python3 run.py --ats-loop`.
5. Check `output/ats_results/ats_result_<run_id>.json` for the final score and resume.
