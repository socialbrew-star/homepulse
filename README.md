# HomePulse AI MVP

A customer-side home-care memory and triage prototype. It helps a user:

1. Turn a technician's comments into a structured home-care record.
2. Check a symptom against their own recent service notes before deciding what to do.
3. Review an extra-service or replacement recommendation with an evidence checklist.

**HomePulse does not connect to Urban Company or another marketplace, access accounts, scrape listings, book appointments, message technicians, or change prices.** It is an experimental information aid, not a diagnostic service or substitute for a qualified professional.

## What is in this repository

```text
homepulse-mvp/
├── .github/workflows/tests.yml  # Compile + automated tests on GitHub
├── .gitignore
├── .python-version
├── .env.example
├── README.md
├── app.py                       # FastAPI routes and request validation
├── engine.py                    # Deterministic rules and optional LLM fallback
├── render.yaml                  # Render Blueprint; free web service
├── requirements.txt
├── requirements-dev.txt
├── pytest.ini
├── static/
│   └── index.html               # Frontend; vanilla HTML/CSS/JavaScript
└── tests/
    └── test_app.py
```

The original two Python files alone were not runnable as a web app because the server expected `static/index.html` and a `static/` directory. This project includes the missing frontend, dependency files, deployment configuration, and tests.

## Features and data handling

- **Service log:** creates a structured record with category, notes, aftercare, watch-outs, and an *illustrative* warranty reference window. It is not a guarantee of provider coverage.
- **Symptom triage:** deterministic safety checks and category-specific guidance run first. The user's saved service records live in browser `localStorage`; they are sent to the API only when the user submits a triage request.
- **Add-on review:** suggests evidence to ask for before agreeing to refrigerant, major-component, chemical-treatment, or other add-on work.
- **Feedback:** only structured feedback ratings are written to `DATA_DIR/feedback_log.jsonl`; no free-text comment field is collected or stored.
- **Optional LLM:** by default, the app runs without an AI API key. If `OPENAI_API_KEY` is configured, only an unfamiliar symptom may be sent to the configured OpenAI API for an optional refinement. Deterministic emergency checks still run first. Do not configure this unless you accept that data flow and any API charges.

No account system is included. Service notes and triage requests are not written to an application database. Hosting providers may maintain infrastructure/request logs separately. Browser records are not synced across devices and can be removed by clearing the browser's site data or using the app's **Clear my records** button.

## Run locally (Windows PowerShell)

Use Python 3.13.5 (or another supported Python 3.10+ release). From the project folder:

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements-dev.txt
Copy-Item .env.example .env
uvicorn app:app --reload --env-file .env
```

Open:

- App: <http://127.0.0.1:8000>
- API health: <http://127.0.0.1:8000/api/health>
- Interactive API docs: <http://127.0.0.1:8000/docs>

On macOS/Linux, create and activate the virtual environment with:

```bash
python3.13 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
pip install -r requirements-dev.txt
cp .env.example .env
uvicorn app:app --reload --env-file .env
```

To run without the optional LLM, leave `OPENAI_API_KEY` empty or unset. The deterministic engine is the default and does not require an OpenAI account or API credits.

## Run the tests

With the virtual environment activated:

```bash
pytest -q
```

The test suite exercises the homepage, health endpoint, service-log creation, ambiguous AC clarification, recent-service cooldown, malformed browser log handling, electrical and gas safety escalation, refrigerant-claim verification, feedback storage, and invalid request rejection.

GitHub Actions runs the same compile and test checks for pushes to `main` / `master` and pull requests.

## Test the MVP manually

1. Start the app and open the homepage.
2. In **Save a service note**, enter `Bedroom split AC cleaned; technician mentioned the drain pipe may be bent`, set the category to **Auto-detect**, and save it.
3. In **Understand a symptom**, enter `My AC airflow is weak and the filter looks dusty`. The saved service record should be included in the triage request and the app should suggest a safe filter check before repeat cleaning.
4. In **Check an add-on claim**, choose AC, enter `AC gas refill`, and add `There is water dripping indoors` as the symptom. Review the evidence checklist; it should not treat water dripping alone as proof of low refrigerant.
5. Test an emergency phrase such as `There is a cooking gas smell in the kitchen`. The response should prioritise leaving the area and contacting emergency support rather than routine home-service troubleshooting.
6. Test **Share feedback**. The endpoint stores only the structured selections.
7. Use **Clear my records** to remove browser-local service history.

The confidence value is a heuristic indicator, not a calibrated probability or clinical/engineering certainty.

## Push this project to GitHub

### Option A — Upload through the GitHub website

1. Create a new repository on GitHub. A private repository is suitable for a prototype; do not upload API keys or `.env` files.
2. Upload the contents of this project folder, keeping the folder structure shown above. The repository root must contain `app.py`, `engine.py`, `requirements.txt`, and `render.yaml`.
3. Commit the files to the `main` branch.

### Option B — Git from your computer

Open PowerShell in this project folder and run:

```powershell
git init
git add .
git commit -m "Prepare HomePulse AI MVP for deployment"
git branch -M main
git remote add origin https://github.com/YOUR-GITHUB-USERNAME/YOUR-REPOSITORY.git
git push -u origin main
```

Replace the remote URL with your own GitHub repository URL. Do not commit `.env`, API keys, feedback data, or virtual-environment files; `.gitignore` excludes them.

## Deploy the MVP on Render (free prototype setup)

GitHub stores the source code; it does not run this Python/FastAPI backend through GitHub Pages. Use Render (or another Python web host) to run the server. This repository includes `render.yaml`, so Render can read the service settings from the repository.

1. Push the project to GitHub.
2. Sign in to Render and connect your GitHub account.
3. In the Render dashboard, choose **New → Blueprint** (or the current Blueprint creation option) and select this repository.
4. Review the detected service `homepulse-ai-mvp`. The blueprint specifies a Python web service, Singapore region, Free compute plan, health check `/api/health`, and the Uvicorn start command.
5. Apply the Blueprint and wait for the first deploy to finish.
6. Open the generated `https://<your-service-name>.onrender.com` URL. Test `/api/health` and the app homepage.

If you create a Web Service manually instead of using the Blueprint, use:

| Setting | Value |
|---|---|
| Runtime | Python 3 |
| Build command | `pip install -r requirements.txt` |
| Start command | `uvicorn app:app --host 0.0.0.0 --port $PORT` |
| Health check path | `/api/health` |
| Instance plan | Free (for prototype testing) |

Render's official FastAPI deployment instructions use the Python runtime, `pip install -r requirements.txt`, and a Uvicorn command bound to `0.0.0.0` and `$PORT`: <https://render.com/docs/deploy-fastapi>.

### Will the first deployment cost money?

The included Render Blueprint selects the **Free** web-service plan and waits for the GitHub test workflow to pass before auto-deploying. Render currently offers free web services for prototypes, subject to included usage and platform limits. The free service spins down after 15 minutes without inbound traffic and may take about a minute to wake on the next request. Its filesystem is ephemeral: local files are lost when it spins down, restarts, or redeploys. Free web services do not support persistent disks. See Render's current limitations: <https://render.com/docs/free>.

This app therefore uses browser storage for home-service records and writes structured feedback to the service filesystem only as a temporary test artifact. Feedback written on Render's Free instance is not durable and may disappear. Do not use this feedback file as a production analytics store.

The deterministic MVP has no OpenAI API cost. An OpenAI API charge is possible only if you separately configure `OPENAI_API_KEY` and requests reach the optional LLM fallback. To reduce the chance of unexpected hosting charges, keep the service on Free, do not add a paid persistent disk/database, and monitor included bandwidth and build-pipeline usage. If you add a payment method and exceed included usage, some supplementary charges may apply; without a payment method, Render may suspend service/builds instead. Render usage limits, policies, and prices can change; review the current dashboard and pricing before changing the service from Free or adding paid resources: <https://render.com/pricing>.

## Optional OpenAI mode

Do not add an API key for the first MVP test. The deterministic engine is sufficient to exercise the three flows.

To enable the optional fallback later, set these environment variables in the Render service dashboard (never commit them to GitHub):

```text
OPENAI_API_KEY=your-secret-key
OPENAI_MODEL=gpt-4o-mini
```

The LLM is only consulted for unfamiliar symptom descriptions after deterministic emergency checks and known-category rules. If the API call fails or returns malformed output, the engine falls back to a clarification response. Review your OpenAI API billing and data controls separately before enabling it.

## Important prototype limitations before sharing publicly

- This is an MVP, not a production safety product. It can misunderstand phrasing, miss hazards, or produce an inappropriate rule-based suggestion. Emergency guidance is precautionary, not a confirmed diagnosis.
- No login, user accounts, database, per-user data isolation, abuse/rate limiting, or durable feedback store is included. The API is publicly callable after deployment. Share the URL only with a controlled test group until access controls and rate limits are added.
- The optional LLM increases data-sharing and cost considerations. Keep it disabled for initial testing.
- Service intervals and warranty reference windows are illustrative. Actual warranty coverage, safety procedures, prices, and repair requirements must be confirmed with the provider, manufacturer, invoice, or qualified professional.
- Do not enter passwords, payment details, identity numbers, or sensitive personal information.
- For suspected gas leaks, electrical fire/shock, major flooding, or sewage overflow, leave the affected area as appropriate and contact local emergency support. Do not rely on the app for emergency response.

## Troubleshooting

**`static/index.html is missing`** — Make sure the `static` folder and `index.html` are committed at the repository root alongside `app.py`.

**`ModuleNotFoundError: engine`** — Run the start command from the repository root and ensure `engine.py` is committed beside `app.py`.

**`Application failed to respond`** — Check Render deploy logs. The start command must bind to `0.0.0.0` and use `$PORT` exactly as shown above.

**The first page load is slow** — A Free Render service may have been sleeping; wait for the instance to wake, then refresh.

**Feedback disappeared** — This is expected on an ephemeral filesystem. Use a database or persistent storage before relying on feedback over time.

---

Built for testing a customer-controlled home-care memory and triage workflow. Treat all guidance as a prompt for better questions, not as a definitive diagnosis.
