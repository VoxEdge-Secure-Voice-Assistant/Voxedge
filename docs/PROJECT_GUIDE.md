# VoxEdge Project Guide

This guide describes the repository as it is implemented today: the web
application, its voice-command pipeline, the older desktop prototype, and the
optional ESP32 bridge. The web application is the primary application; the
root-level Tkinter program is a separate Phase 1 prototype.

## What VoxEdge does

VoxEdge is a local-first assistive voice interface for a small set of simulated
smart-home devices. It accepts typed commands or recorded speech, classifies
what the user wants, checks whether the request is safe and sufficiently clear,
and then either changes a device state, asks a follow-up question, rejects the
request, or records an emergency event.

The current default devices are `bedroom_light`, `living_room_light`, and
`fan`. They are stored in SQLite. An optional ESP32 can mirror those states to
GPIO outputs. The application is a prototype, not a medical alarm service:
emergency contact notifications are simulated and no real person or emergency
service is contacted.

## Architecture

```text
Browser (React + TypeScript)
  ├─ AuthContext, pages, microphone recorder, typed API client
  └─ /api/* ── Vite development proxy ──> FastAPI
                                          ├─ routers: auth, voice, decisions,
                                          │            devices, activity,
                                          │            emergency, evaluation,
                                          │            system
                                          ├─ services: intent, decision,
                                          │            context, voice auth,
                                          │            devices, emergency, Q&A
                                          └─ SQLAlchemy ──> SQLite
                                                              ├─ users
                                                              ├─ devices
                                                              ├─ interactions
                                                              ├─ activity_log
                                                              └─ emergency_events

Optional hardware:
  SQLite device state <── FastAPI GET /devices <── esp32_bridge.py
                                                    │ USB serial
                                                    v
                                           ESP32 firmware / GPIO outputs
```

### Main runtime pieces

| Area | Responsibility | Main code |
|---|---|---|
| Web entry and routes | Starts React and protects dashboard routes behind login | `frontend/src/main.tsx`, `frontend/src/App.tsx` |
| Login state | Restores the stored bearer token, logs in/registers, and loads the current user | `frontend/src/contexts/AuthContext.tsx` |
| API client | Sends JSON or multipart requests to `/api`; persists bearer tokens | `frontend/src/api/client.ts`, `frontend/src/api/types.ts` |
| User interface | Voice assistant, dashboard, device controls, activity, emergencies, and evaluation views | `frontend/src/pages/` |
| Browser audio | Captures mono microphone audio and encodes a WAV blob; optional wake-word detection uses browser speech recognition | `frontend/src/utils/audioRecorder.ts`, `frontend/src/pages/VoiceAssistant.tsx` |
| HTTP application | Configures FastAPI, CORS, startup/shutdown, router mounts, database initialization, and default devices | `backend/app/main.py` |
| API layer | Validates requests, manages database sessions, calls services, and formats responses | `backend/app/api/` |
| Decision logic | Extracts intents/entities, uses conversation context, validates actions, and chooses an outcome | `backend/app/services/intent_service.py`, `decision_engine.py`, `context_service.py`, `context_interpreter.py` |
| Persistence | SQLAlchemy models and SQLite session/engine setup | `backend/app/models/`, `backend/app/database/session.py` |
| Optional hardware | Polls backend device states and sends changes over serial | `esp32_bridge.py`, `esp32/voxedge_esp32/voxedge_esp32.ino` |

Routers are mounted both at the root and under `/api`. The frontend calls
`/api/...`; Vite proxies that prefix to `http://127.0.0.1:8000` and removes the
prefix. FastAPI's interactive OpenAPI page is at `http://127.0.0.1:8000/docs`.

## How a request moves through the system

### Speech command

1. The Voice Assistant page (`frontend/src/pages/VoiceAssistant.tsx`) captures
   microphone audio with `AudioRecorder` and sends a WAV file to
   `POST /api/voice/process-audio`. The browser recorder uses the Web Audio API;
   the wake-word feature uses browser-provided speech recognition and therefore
   depends on browser support.
2. The API creates or reuses a session ID and selects the user's voice profile.
   `VoiceAuthService` decodes/preprocesses audio, creates a Resemblyzer
   embedding, and compares it with the enrolled profile using cosine similarity
   and `SIMILARITY_THRESHOLD`.
3. If verification succeeds, Vosk transcribes the audio. The API passes the
   text to `IntentService`, which extracts an intent and entities such as
   action, device, and room.
4. `DecisionEngine` checks pending clarifications and routes the intent. For
   device commands it checks device existence, active status, supported
   actions, ambiguity, contextual references, and confidence.
5. The API enforces authentication before a device-control command can run.
   A valid command is applied by `DeviceService`; the device state and
   `ActivityLog` are persisted. Other outcomes do not change device state.
6. The interaction is stored with recognized text, intent, decision, and
   execution result. Successful device actions update in-memory conversation
   context. The API response returns the decision and message for the UI.

There is a deliberate emergency path when a voice profile is missing or
verification fails: the API transcribes the audio and checks for emergency
phrases so a distress utterance can still be escalated. This is a rule-based
prototype behavior, not a guaranteed emergency detector.

### Typed command and clarification

The UI sends a typed command to `POST /api/voice/process`. The same intent and
decision services are used, but there is no new microphone sample to verify.
Device control is rejected unless a valid voice-session or user bearer token is
present and a voice profile is enrolled. Status and general Q&A requests can
return without changing a device.

When the engine returns `CLARIFY`, the UI retains the session ID and sends the
user's next response to `POST /api/decisions/confirm`. The pending question and
recent device references are held by `ContextService`. A clear answer can
resolve the target device or action; an unclear answer gets another
clarification; cancellation or an emergency can supersede the pending
question.

### Decision outcomes

| Outcome | Meaning |
|---|---|
| `EXECUTE` | The request is understood and allowed. Device actions update state; status and Q&A requests return a response without a device change. |
| `CLARIFY` | The target/action is ambiguous, missing, or needs confirmation. No device action is run yet. |
| `REJECT` | The input is unknown, unsupported, unauthenticated for device control, or otherwise invalid. |
| `ESCALATE` | Emergency language matched; an emergency event is recorded. Contact alerts are simulated only. |

The primary decision pipeline is deterministic intent extraction plus
validation. `slm_service.py` contains local/Ollama proposal-provider code, but
the current `DecisionEngine` does not call it. General questions instead use
`KnowledgeService`; depending on configuration, it can use local Ollama and
optional live information sources.

### Context and memory

`ContextService` stores recent device references, pending clarifications, and
short Q&A history in process memory. Device commands such as “turn it off” can
resolve against a recent unambiguous device. Context expires after the
configured interval (120 seconds by default); Q&A history has a longer
inactivity window. Restarting the backend clears this in-memory context.

`ConversationService` stores interaction history in SQLite and bounds retained
turns per session. This database history is separate from the short-lived
in-memory context used to resolve the next command.

### Emergency handling

`EmergencyDetector` looks for configured phrases and filters some negated or
hypothetical statements. It classifies fall, breathing, pain, general distress,
or help-request language. `EmergencyService` stores an event and simulated
contact records. Events can move from `ACTIVE` to `ACKNOWLEDGED`, then
`COMPLETED`, or from `ACTIVE` to `CANCELLED`. The detector relies on recognized
text and heuristics; it may miss or misclassify real situations.

### Device state and ESP32

`DeviceService` validates and changes a device's persisted `ON`/`OFF` state,
then writes an activity log. The optional bridge polls `GET /devices` every
300 ms and sends changed states as `<device_id>:<ON|OFF>\n` at 115200 baud.
The firmware maps `bedroom_light` to GPIO 26, `living_room_light` to GPIO 27,
and `fan` to GPIO 25, replying with an acknowledgement over serial.

The checked-in firmware only switches these GPIO outputs; it does not implement
the L298N motor-driver wiring described in older setup text. Do not connect a
motor directly to an ESP32 GPIO. Use an appropriately rated driver and adapt
the firmware before controlling a motor.

## Repository map

```text
.
├── backend/
│   ├── app/
│   │   ├── api/          # HTTP routes: auth, voice, decisions, devices, etc.
│   │   ├── core/         # Environment-backed settings
│   │   ├── database/     # SQLAlchemy engine, session dependency, initialization
│   │   ├── models/       # User, Device, Interaction, ActivityLog, EmergencyEvent
│   │   ├── schemas/      # Pydantic request/response models
│   │   ├── services/     # Intent, decision, context, voice, device, Q&A, evaluation
│   │   └── main.py       # FastAPI app, lifecycle, router registration
│   ├── tests/            # Backend unit and integration tests
│   ├── .env.example      # Backend environment variable examples
│   └── requirements.txt  # Phase 2 Python dependencies
├── frontend/
│   ├── src/
│   │   ├── api/          # API client and TypeScript API types
│   │   ├── components/   # Shared layout/navigation
│   │   ├── contexts/     # Authentication context
│   │   ├── pages/        # Login, dashboard, voice, devices, activity, etc.
│   │   └── utils/        # Browser audio recorder
│   ├── package.json      # Vite, React, TypeScript, Tailwind, lint/build scripts
│   └── vite.config.ts    # Dev server and /api proxy
├── esp32/voxedge_esp32/  # Arduino firmware
├── docs/PROJECT_GUIDE.md # This guide
├── model/                # Vosk acoustic model files
├── data/voice_profiles/  # Per-user voice embeddings created at runtime
├── main.py               # Phase 1 console/microphone voice loop
├── fan_simulator.py      # Phase 1 Tkinter fan animation
├── record_enrollment.py  # Phase 1 voice recording helper
├── enroll.py             # Phase 1 voice embedding helper
├── esp32_bridge.py       # Phase 2 backend-to-ESP32 serial bridge
├── start_voxedge.bat     # Windows Phase 2 backend + frontend launcher
├── start_backend.bat     # Windows backend launcher
├── start_frontend.bat    # Windows frontend launcher
├── requirements.txt      # Phase 1 Python dependencies
```

The `backend/data/voice_profiles/` directory is also used for per-user
embeddings at runtime. Voice samples, profiles, and the SQLite database are
local data, not source modules.

### Backend modules by responsibility

- **API routes:** `auth.py` handles account/profile operations; `voice.py`
  handles voice enrollment, audio/text processing, conversation history, and
  context; `decisions.py` handles clarification responses; `devices.py`
  exposes device state and direct commands; `activity.py` exposes audit
  history; `emergency.py` exposes detection and event lifecycle;
  `evaluation.py` runs the benchmark; `system.py` reports runtime status.
- **Services:** `intent_service.py` maps natural language to structured intent;
  `decision_engine.py` returns the four outcomes; `context_service.py` tracks
  in-memory session state; `context_interpreter.py` interprets indirect
  statements; `voice_auth_service.py` handles audio, Vosk and Resemblyzer;
  `device_service.py` validates state changes; `emergency_detector.py` and
  `emergency_service.py` detect and record emergencies; `knowledge_service.py`
  handles Q&A; `evaluation_service.py` compares the baseline and enhanced
  command pipeline. `user_service.py` manages account credentials and
  preferences.
- **Models:** `User`, `Device`, `Interaction`, `ActivityLog`, and
  `EmergencyEvent` define persisted records. Pydantic schemas under
  `backend/app/schemas/` define API input/output contracts.

### Phase 1 prototype

`main.py` is an independent desktop prototype. It records a short microphone
clip, transcribes it with Vosk, checks simple fan on/off phrases, verifies the
speaker with Resemblyzer, and updates the Tkinter fan animation in
`fan_simulator.py`. `record_enrollment.py` captures three WAV clips and
`enroll.py` averages their embeddings into `enrolled_voice.npy`. This prototype
does not use the Phase 2 API, database, React UI, multi-device decision engine,
or emergency workflow.

## HTTP API reference

All paths below are shown with the `/api` prefix used by the frontend. The
backend also mounts the same routers without that prefix.

| Method | Path | Purpose |
|---|---|---|
| `POST` | `/api/auth/register` | Create an account and return a bearer token |
| `POST` | `/api/auth/login` | Authenticate and return a bearer token |
| `POST` | `/api/auth/logout` | End the client session |
| `GET` | `/api/auth/me` | Read the current user profile |
| `GET`, `PUT` | `/api/auth/preferences` | Read or update user preferences |
| `GET` | `/api/voice/enrollment-status` | Check voice-profile status |
| `POST` | `/api/voice/enroll` | Create a voice profile from uploaded audio |
| `DELETE` | `/api/voice/profile` | Delete the current voice profile |
| `POST` | `/api/voice/process-audio` | Verify and process an uploaded audio command |
| `POST` | `/api/voice/process` | Process typed command text |
| `GET`, `DELETE` | `/api/voice/history?session_id=...` | Read or clear persisted conversation turns |
| `GET` | `/api/voice/context?session_id=...` | Inspect in-memory context and device states |
| `POST` | `/api/decisions/confirm` | Submit a response to a pending clarification |
| `GET` | `/api/devices` | List devices and current states |
| `GET` | `/api/devices/{device_id}` | Read one device |
| `POST` | `/api/devices/{device_id}/command` | Directly command a device (requires a valid voice-session token) |
| `GET` | `/api/activity?limit=...` | Read recent interactions and device actions |
| `POST` | `/api/emergency/detect` | Classify emergency indicators in text without creating an event |
| `POST` | `/api/emergency/trigger` | Create/return an emergency event |
| `GET` | `/api/emergency` | List emergency events |
| `GET` | `/api/emergency/{event_id}` | Read one emergency event |
| `PUT` | `/api/emergency/{event_id}` | Update an event through a valid status transition |
| `GET`, `POST` | `/api/evaluation/run` | Run the current baseline-vs-enhanced evaluation cases |
| `GET` | `/api/system/status` | Read runtime, device, and enrollment status |

Request and response models live in `backend/app/schemas/`. The authoritative
interactive API reference is generated from the running backend at `/docs`.

## Setup and run

The one-click `.bat` scripts are for Windows. The commands below work from the
repository root in a shell with Python 3.11+, Node.js/npm, and the Vosk model
directory available.

### Phase 2 web application

```bash
python -m venv .venv
# Linux/macOS:
source .venv/bin/activate
# Windows PowerShell:
# .venv\Scripts\Activate.ps1

pip install -r backend/requirements.txt
pip install pyserial  # only needed for the ESP32 bridge

cd frontend
npm install
cd ..
```

Optionally copy `backend/.env.example` to `backend/.env` and adjust settings.
Start the backend from the `backend/` directory so its default SQLite database
is created there:

```bash
cd backend
python -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

In a second terminal, from `frontend/`:

```bash
npm run dev
```

Open `http://localhost:5173`. The API docs are at `http://127.0.0.1:8000/docs`.
The frontend's Vite proxy forwards API requests to the local backend.

### Phase 1 desktop prototype

```bash
python -m venv .venv
# Activate the environment as above, then:
pip install -r requirements.txt
python record_enrollment.py
python enroll.py
python main.py
```

This path needs microphone access, the Vosk model, and Resemblyzer's runtime
dependencies. Phase 1 creates its voice-profile file in the repository root.

### Optional ESP32 bridge

Install `pyserial`, flash `esp32/voxedge_esp32/voxedge_esp32.ino` to the board,
and keep the backend running. Then start the bridge:

```bash
python esp32_bridge.py --port COM3
# Linux example: python esp32_bridge.py --port /dev/ttyUSB0
```

Use the actual serial port for the machine. Close Arduino IDE's serial monitor
before opening the same port with the bridge.

## Configuration and local data

`backend/app/core/config.py` defines settings loaded from environment variables
and `backend/.env`. Common options include:

| Variable | Default | Use |
|---|---|---|
| `DATABASE_URL` | `sqlite:///./voxedge.db` | SQLAlchemy database URL |
| `VOSK_MODEL_PATH` | `../model` | Speech recognition model directory |
| `ENROLLED_VOICE_PATH` | `../enrolled_voice.npy` | Default/primary voice profile |
| `SIMILARITY_THRESHOLD` | `0.65` | Speaker verification threshold |
| `INTENT_CONFIDENCE_THRESHOLD` | `0.6` | Low-confidence command clarification threshold |
| `CONTEXT_EXPIRY_SECONDS` | `120` | Lifetime of device context and pending clarification |
| `MAX_CONVERSATION_HISTORY` | `50` | Maximum retained interactions per session |
| `SLM_ENABLED`, `SLM_PROVIDER`, `SLM_MODEL_NAME`, `SLM_API_BASE` | See `config.py` | Settings for the standalone SLM provider module |
| `QA_ENABLED` | `true` | Enable general Q&A handling |
| `QA_OLLAMA_MODEL` | `qwen2.5:1.5b` | Local Ollama model for general Q&A |
| `QA_WEB_SEARCH_ENABLED` | `true` | Allow configured live information sources |
| `HOST`, `PORT`, `DEBUG` | `0.0.0.0`, `8000`, `true` | Backend server settings |
| `CORS_ORIGINS` | `http://localhost:5173,http://localhost:3000` | Allowed browser origins |

The backend creates tables and seeds default devices at startup. It also creates
a primary development account (`user` / `voxedge123`) when the database has no
users. Change/remove development credentials and replace the built-in token
signing secret before any deployment; do not expose the default debug server to
the public internet.

SQLite data and voice profiles are local runtime data. The voice-processing
code stores embeddings as `.npy` profile files; interaction rows store
recognized text and decision metadata, not raw audio recordings.

## Tests and evaluation

Backend tests are in `backend/tests/` and use pytest. From the repository root:

```bash
cd backend
python -m pytest -v
```

The current benchmark cases and scoring implementation are in
`backend/app/services/evaluation_service.py`; the API and Evaluation page run
those cases and display the computed result. Treat the results as a small
prototype benchmark, not a clinical or real-world safety certification.

Frontend scripts are defined in `frontend/package.json`:

```bash
cd frontend
npm run lint
npm run build
```

## Important limitations

- Emergency recognition is heuristic, depends on transcription quality, and
  cannot guarantee detection. No real contacts are notified.
- Voice similarity is a prototype verification signal, not strong identity
  assurance. Tune it for evaluation only and do not treat it as a production
  authentication system.
- Device actions update simulated database state. Hardware synchronization is
  optional and only transmits state changes to the checked-in GPIO firmware.
- Context state is in memory and is lost when the backend restarts.
- General Q&A may use Ollama and, when enabled, external live-information
  sources; it is separate from deterministic device-control decisions.
- The default development database, credentials, signing key, debug setting,
  CORS policy, and server bind address are not production hardened.
