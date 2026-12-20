<p align="center">
  <img src="documentation/assets/aisle-ai-agents-hero.png" alt="Aisle AI Agents — workspace automation platform" width="100%">
</p>

<h1 align="center">Aisle AI Agent Store</h1>

<p align="center">
  A multi-tenant platform for creating, configuring, deploying, and using secure AI agents.
</p>

Aisle AI Agent Store combines a React workspace with a Flask API, PostgreSQL, and Qdrant. Organizations can manage users and subscriptions, ground agents with company knowledge, connect tools, and make agents available through web chat or WhatsApp.

## Features

- Multi-tenant company workspaces with role-based administration
- Custom agent creation, configuration, provisioning, and chat history
- Knowledge ingestion from websites, OneDrive, SharePoint, and uploaded resources
- Retrieval-augmented responses backed by OpenAI embeddings and Qdrant
- API, MCP, database, and form tools with policy checks and audit logs
- Usage tracking, per-user quotas, subscription packages, and Stripe billing
- WhatsApp delivery through Meta Cloud API or WAHA
- Microsoft sign-in, email workflows, and company onboarding

## Architecture

| Component | Technology | Responsibility |
| --- | --- | --- |
| Frontend | React 19, Material UI, React Three Fiber | Landing pages, authentication, dashboards, agent configuration, and chat |
| Backend | Python 3.11, Flask, Gunicorn | REST API, authentication, orchestration, billing, ingestion, and integrations |
| Relational data | PostgreSQL 16 | Companies, users, agents, subscriptions, usage, conversations, and audit records |
| Vector data | Qdrant | Company-scoped knowledge-base embeddings and semantic retrieval |
| Edge | Nginx | Static frontend hosting, SPA routing, API proxying, and security headers |

The default Docker Compose stack exposes only the frontend on `127.0.0.1:8080`. Nginx forwards `/api` requests to the private backend service; PostgreSQL and Qdrant remain internal to the Compose network.

## Repository Layout

```text
.
├── Backend_Agentstore/    # Flask API, services, database initialization, and tests
├── chatbot/               # React frontend and production Nginx configuration
├── documentation/         # Deployment, authentication, and integration runbooks
├── kubernetes/            # Kubernetes manifests and setup guides
├── nginx/                 # Standalone production Nginx configuration
├── docker-compose.yml     # Production-style local stack
└── docker-compose.dev.yml # Local-only service port overrides
```

## Quick Start with Docker

### Prerequisites

- Docker Engine or Docker Desktop
- Docker Compose v2
- An OpenAI API key for agent chat and knowledge ingestion

### 1. Configure the backend

Create `Backend_Agentstore/.env`. A minimal local configuration is:

```dotenv
AUTH_SECRET_KEY=replace-with-a-long-random-secret
SECRET_KEY=replace-with-another-long-random-secret
OPENAI_API_KEY=replace-with-your-openai-api-key
FRONTEND_URL=http://localhost:8080
```

`docker-compose.yml` supplies `DATABASE_URL`, `QDRANT_URL`, and `QDRANT_VECTOR_SIZE` to the backend. Add integration-specific variables from the [deployment guide](documentation/deployment.md) only for the features you enable.

Do not commit `.env` or any production credentials.

### 2. Build and start the stack

```bash
docker compose up --build -d
```

Open <http://localhost:8080>. Confirm the API is reachable through the frontend proxy:

```bash
curl http://localhost:8080/api/ping
```

Expected response:

```json
{"message":"Backend is responsive","status":"ok"}
```

Useful lifecycle commands:

```bash
docker compose logs -f backend
docker compose ps
docker compose down
```

Named volumes retain PostgreSQL and Qdrant data when the containers stop. Use `docker compose down -v` only when you intentionally want to delete local data.

## Local Development

### Prerequisites

- Python 3.11+
- Node.js 20+ and npm
- Docker Compose for PostgreSQL and Qdrant

### 1. Start the data services

The development override publishes services on loopback-only ports:

```bash
docker compose -f docker-compose.yml -f docker-compose.dev.yml up -d postgres qdrant
```

Add these values to `Backend_Agentstore/.env` along with the secrets shown above:

```dotenv
DATABASE_URL=postgresql://agentstore:agentstore_dev_password@localhost:5433/agentstore
QDRANT_URL=http://localhost:6335
QDRANT_VECTOR_SIZE=1536
FRONTEND_URL=http://localhost:3000
```

### 2. Run the backend

```bash
cd Backend_Agentstore
python -m venv .venv
```

Activate the environment:

```bash
# Windows PowerShell
.\.venv\Scripts\Activate.ps1

# macOS or Linux
source .venv/bin/activate
```

Install dependencies and start Flask:

```bash
python -m pip install -r requirements.txt
python app.py
```

The development server listens on <http://localhost:5002>. Database tables are initialized automatically when the backend starts.

### 3. Run the frontend

In a second terminal:

```bash
cd chatbot
npm ci --legacy-peer-deps
npm start
```

The React development server opens <http://localhost:3000> and proxies API requests to `http://127.0.0.1:5002`.

## Configuration

Common backend environment variables include:

| Variable | Purpose | Default |
| --- | --- | --- |
| `DATABASE_URL` | PostgreSQL connection string | Required |
| `QDRANT_URL` | Qdrant service URL | `http://localhost:6333` |
| `QDRANT_API_KEY` | Qdrant authentication, when enabled | None |
| `OPENAI_API_KEY` | Chat and embedding requests | Required for AI features |
| `OPENAI_SMALL_MODEL` | Lightweight task model | `gpt-4o-mini` |
| `OPENAI_LARGE_MODEL` | Tool-planning task model | `gpt-4o-mini` |
| `OPENAI_EMBEDDING_MODEL` | Knowledge-base embedding model | `text-embedding-3-small` |
| `GEMINI_API_KEY` | Server-side Gemini Developer API key for STT and TTS | Required for voice features |
| `GEMINI_TRANSCRIBE_MODEL` | Gemini speech transcription model | `gemini-3.5-transcribe` |
| `GEMINI_TTS_MODEL` | Gemini TTS model (`gemini-3.8-flash-lite-tts` is faster) | `gemini-3.8-flash-tts` |
| `GEMINI_TTS_STYLE` | Delivery note sent with every Gemini speech request; `none` turns it off | warm, friendly and relaxed |
| `TTS_PROVIDER` | `auto`: local Piper for Sinhala-only and English-only text, Gemini for mixed and Tamil text; `gemini`: every reply uses one Gemini voice (slow, and the free tier allows 10 requests a day) | `auto` |
| `GEMINI_TTS_VOICE` | Gemini prebuilt voice for every language Gemini speaks | `Charon` (male) |
| `PIPER_SINHALA_MODEL_PATH` | Local Piper Sinhala ONNX voice path | `/app/models/piper-sinhala.onnx` (`intellisr/sinhala-tts-piper-v1`, male) |
| `SINHALA_TTS_ENGINE` | Sinhala-only speech, male voices only by default: `azure` (male `si-LK-SameeraNeural`; default when `AZURE_SPEECH_KEY` and `AZURE_SPEECH_REGION` are set), `piper` (local male `intellisr/sinhala-tts-piper-v1`; default otherwise), `gemini` (male Charon; slow, uses quota) or `coqui` (male, experimental, see below) | auto |
| `AZURE_SPEECH_KEY` / `AZURE_SPEECH_REGION` | Azure AI Speech credentials for the male Sinhala voice (e.g. region `southeastasia`) | None |
| `AZURE_SPEECH_SINHALA_VOICE` | Azure Sinhala voice name | `si-LK-SameeraNeural` |
| `COQUI_SINHALA_SPEAKER` | Speaker name in the Coqui Sinhala model (`mettananda` is male) | `mettananda` |
| `COQUI_SINHALA_MODEL_DIR` | Folder holding the Coqui Sinhala model files | `/app/models/sinhala-coqui` |
| `ENGLISH_TTS_PROVIDER` | With `TTS_PROVIDER=auto`, English speech engine: local `piper` or `gemini` | `piper` |
| `PIPER_ENGLISH_MODEL_PATH` | Local Piper English ONNX voice path | `/app/models/piper-english.onnx` (`en_US-john-medium`, male) |
| `STT_PROVIDER` | Speech-to-text engine: local `whisper` or `gemini` | `whisper` |
| `WHISPER_MODEL_PATH` | Local faster-whisper (CTranslate2) model directory | `/app/models/whisper` |
| `WHISPER_COMPUTE_TYPE` | faster-whisper CPU precision | `int8` |
| `WHISPER_LID_MODEL_PATH` | Stock Whisper model that decides whether Auto-mode speech is English (the Sinhala model mistakes English for Sinhala) | `/app/models/whisper-lid` |
| `WHISPER_ENGLISH_THRESHOLD` | English probability (from that model) at or above which Auto mode transcribes as English | `0.3` |
| `WHISPER_ENGLISH_MARGIN` | Auto mode keeps the previous turn's language when the English score is within this distance of the threshold | `0.1` |
| `WHISPER_MIN_DETECT_SECONDS` | Auto mode keeps the previous turn's language for clips with less speech than this ("ok", "හරි") | `0.8` |
| `WHISPER_AUTO_LANGUAGES` | Languages the voice screen's Auto mode may detect (comma-separated Whisper codes) | `si,en` |
| `KB_TRANSLATE_QUERIES` | Also search the knowledge base with an English translation of Sinhala/Tamil questions (one extra small OpenAI call). Sinhala questions scored ~0.17 against English chunks, ~0.40 once translated | `true` |
| `KB_QUERY_TRANSLATION_MODEL` | Model used for that translation | `gpt-4o-mini` |
| `WHISPER_DEVICE` | Speech recognition device: `auto` (GPU when the container can see one, else CPU), `cuda` or `cpu` | `auto` |
| `WHISPER_CPU_THREADS` | CPU threads per Whisper transcription (Sinhala: 10.4 s with 4, 7.1 s with 8 on a 16-core CPU) | `8` |
| `PIPER_SINHALA_LENGTH_SCALE` / `PIPER_SINHALA_NOISE_SCALE` / `PIPER_SINHALA_NOISE_W_SCALE` | Sinhala Piper speed and steadiness (slower, steadier speech was clearest in testing) | `1.1` / `0.4` / `0.5` |
| `WHISPER_BEAM_SIZE` | Whisper decoding beam size (lower is faster) | `5` |
| `WEB_CRAWL_BROWSER` | Website crawling with headless Chromium: `auto` (only for pages whose plain HTML has little text, e.g. React/Vue/Nuxt sites, or that refuse plain requests), `always`, or `never`. A website source can override it with `"browser"` in its crawl settings | `auto` |
| `WEB_CRAWL_BROWSER_MIN_CHARS` | In `auto` mode, pages with less plain text than this are re-read in the browser | `1000` |
| `WEB_CRAWL_BROWSER_TIMEOUT_SECONDS` | Maximum time to load one page in the browser | `30` |
| `WEB_CRAWL_BROWSER_IDLE_WAIT_SECONDS` | How long to wait for a page's network activity to settle | `8` |
| `WEB_CRAWL_BROWSER_DELAY_SECONDS` | Pause after each page opened in the browser, to keep crawls polite (plain pages use `WEB_CRAWL_DELAY_SECONDS`) | `4` |
| `KB_INGESTION_STALE_MINUTES` | A source that already has a pending/running ingestion job younger than this is not ingested again in parallel; the existing job is returned | `30` |
| `GEMINI_UPLOAD_TIMEOUT_SECONDS` | Gemini audio upload timeout | `30` |
| `GEMINI_STT_TIMEOUT_SECONDS` | Gemini speech recognition timeout | `90` |
| `GEMINI_TTS_TIMEOUT_SECONDS` | Gemini speech synthesis timeout (after it, the local voice speaks instead) | `30` |
| `AUTH_SECRET_KEY` | Token signing and sensitive-value encryption | Required |
| `FRONTEND_URL` | Primary allowed frontend origin | `http://localhost:3000` |
| `CORS_ALLOWED_ORIGINS` | Additional comma-separated trusted origins | None |
| `STRIPE_SECRET_KEY` | Subscription and add-on billing | Optional |
| `PUBLIC_BACKEND_URL` | Public webhook origin | Optional |
| `WAHA_BASE_URL` | Private WAHA service origin | Optional |

The frontend uses `REACT_APP_API_URL` when provided and otherwise sends requests to the same-origin `/api` path.

### Automatic language and the Gemini voice

The voice screen starts on **Auto**: every spoken turn is checked for English or Sinhala and the
agent answers in the same language. Sinhala mixed with English (Singlish) counts as Sinhala, and the
reply is friendly spoken Sinhala that keeps in English the words Sri Lankans normally say in English.
A clip with under 0.8 s of speech, or an unclear English score, keeps the previous turn's language.
The **GB** and **LK** buttons still lock the conversation to one language.

Replies are spoken by one male Gemini 3.8 voice in both languages with these settings in
`Backend_Agentstore/.env`:

```dotenv
TTS_PROVIDER=auto
ENGLISH_TTS_PROVIDER=gemini
SINHALA_TTS_ENGINE=gemini
GEMINI_TTS_MODEL=gemini-3.8-flash-tts
GEMINI_TTS_VOICE=Charon
```

Keep `TTS_PROVIDER=auto`: when Gemini fails, times out or reaches its quota, English falls back to the
local male Piper voice and Sinhala to the male voice server at `SINHALA_TTS_URL` (or local Piper).
Every spoken sentence is one Gemini request, so check the project's limits in AI Studio. For a male
voice with a Sri Lankan accent, run `python voice_tools/create_gemini_voice.py` once from
`Backend_Agentstore`, listen to the saved sample, and set `GEMINI_TTS_VOICE` to the printed `voice_...` id.

### Voice latency

- **Streamed speech:** the voice screen asks `/api/auth/voice/tts-stream` for each sentence. Gemini
  speech is passed on while it is generated (16-bit PCM, 24 kHz) and played through Web Audio, so
  a sentence starts playing with its first piece. Local voices, and any Gemini failure before the
  first piece, answer with a normal WAV file instead.
- **Short first sentence:** the first spoken piece may end at a comma after 40 characters, so the
  first speech request is short.
- **One connection to Gemini:** speech and transcription requests reuse a shared connection pool.
- **Threaded workers:** Gunicorn runs 2 workers with 8 threads each (`-k gthread`), so a turn's
  answer stream and look-ahead speech requests no longer queue behind each other.
- **Speed settings in `.env`:** `GEMINI_TTS_MODEL=gemini-3.8-flash-lite-tts` (faster speech; compare
  by ear) and `WHISPER_BEAM_SIZE` (Sinhala recognition beam; lower is faster on CPU, check accuracy).
- **Where the time goes:** the backend log prints `TIMING stt`, `TIMING chat first sentence`,
  `TIMING tts-stream first audio` and `TIMING tts-stream total` for every turn.

### Live mode (Gemini Live)

The **LIVE** button on the voice screen switches to Gemini Live: one live connection hears the
microphone and speaks back (`gemini-3.8-live`, male voice `Charon`), with natural turn-taking and
interruption at any time. Sinhala, English and Singlish are detected automatically; the GB/LK
buttons still lock the reply language. The standard pipeline (Whisper + Gemini speech) is unchanged
and is used whenever LIVE is off, and automatically for agents with forms, APIs, databases or MCP tools.

How it works:

- `POST /api/auth/voice/live/session` checks the agent and quota, creates a **single-use token**
  (valid to start a call for 1 minute; the Gemini API key never reaches the browser) and returns the
  session setup: model, voice, the agent's instructions and the `search_documents` tool.
- The browser connects straight to Google's Live WebSocket with that token and streams 16 kHz PCM.
- When the model calls `search_documents`, the browser asks `POST /api/auth/voice/live/search`, which
  runs the agent's knowledge-base search (with the Sinhala-to-English query translation) and returns
  the results to the model. The tool is blocking, so the model answers from the documents.
- After each exchange, `POST /api/auth/voice/live/turn` saves both transcripts to the chat history
  and records the token usage reported by Gemini.
- Google closes a connection after about 10 minutes; the browser reconnects with a new token and
  the session-resumption handle, so the call continues.

Settings (`Backend_Agentstore/.env`): `GEMINI_LIVE_MODEL` (default `gemini-3.8-live`),
`GEMINI_LIVE_VOICE` (default `Charon`), `GEMINI_LIVE_SILENCE_MS` (pause that ends a turn, default 600),
`GEMINI_LIVE_ENABLED=false` to turn Live off, `GEMINI_LIVE_WS_URL` to override the WebSocket URL.
The nginx Content-Security-Policy allows `wss://generativelanguage.googleapis.com` for this.
Use headphones when testing on a laptop: without them the agent can hear itself and stop mid-answer.
Live calls count against the Gemini project's Live limits (free tier: about 5 simultaneous calls).

### Voice assistant setup and manual checks

By default, voice runs locally with no Gemini usage limits: speech-to-text uses a
Sinhala fine-tune of Whisper small (`janiduchamika/whisper-small-sinhala-general-185k`,
Apache-2.0, converted to CTranslate2 during the image build) and English replies use
the male Piper `en_US-john-medium` voice (public domain data). The stock multilingual
small model could not recognize Sinhala and guessed Hindi, Urdu or Portuguese, so the
agent replied in those languages. The fine-tune still transcribes English. When the
voice screen is on Auto, only the languages in `WHISPER_AUTO_LANGUAGES` (default
`si,en`) can be detected. The fine-tune itself labels accented or slightly noisy
English as Sinhala, so a stock Whisper base model (`Systran/faster-whisper-base`, MIT)
first checks whether the speech is English; otherwise the fine-tune picks among the
other allowed languages. To use another Hugging Face Whisper checkpoint, rebuild with
`--build-arg WHISPER_HF_MODEL=<repo> --build-arg WHISPER_HF_REVISION=<commit>`. Set
`STT_PROVIDER=gemini` to return to the Gemini transcription route described below.

Sinhala speech recognition is slow on a CPU (Whisper writes Sinhala as many small
tokens): a 3-second phrase took about 7 s on a plugged-in 16-core laptop and 14-26 s on
battery. With an NVIDIA GPU, start the stack with the GPU override so recognition runs
on the GPU (the image includes the CUDA 12 cuBLAS/cuDNN libraries; build with
`--build-arg INSTALL_CUDA=false` to leave them out):

```bash
docker compose -f docker-compose.yml -f docker-compose.dev.yml -f docker-compose.gpu.yml up -d --build
```

If the GPU or its libraries are unavailable, recognition falls back to the CPU and logs
a warning. When recognition returns nothing, the voice screen says "Sorry, I didn't
catch that" once (in Sinhala when Sinhala is selected or was last heard) instead of
staying silent.

Speech output defaults to `TTS_PROVIDER=auto`: English-only replies use the local
male Piper voice, Sinhala-only replies use the male Azure `si-LK-SameeraNeural` voice when Azure keys are set, otherwise the local male Piper voice `intellisr/sinhala-tts-piper-v1` (GPL-3.0, speaker Ashoka Weerawardhana, dataset by Access to Success Organization; respect the dataset and speaker terms), and
mixed or Tamil replies use the male Gemini `Charon` voice. An experimental male Sinhala
voice (`deathlegionteam/sinhala-tts-vits`, speaker `mettananda`, Apache-2.0) is
available with `INSTALL_COQUI_SINHALA=true` and `SINHALA_TTS_ENGINE=coqui`, but in
testing a Sinhala speech recognizer could not understand any of its 16 speakers
(over 200% character errors), so it is off by default. In the same test the intellisr
voice had about 10% character errors and a 125 Hz median pitch (male range); the previous
`chan4lk/piper-tts-sinhala` voice had 27% and 234 Hz (female range).
That model has no digits in its vocabulary, so numbers are spelled out in Sinhala
words first. To try another English voice, rebuild with
`--build-arg PIPER_ENGLISH_VOICE_PATH=en/en_US/norman/medium/en_US-norman-medium`.
`TTS_PROVIDER=gemini` sends everything to one Gemini voice, but it takes about 5 s per
sentence and the free tier allows only 10 speech requests a day.

The voice screen uses the Gemini Developer API's `gemini-3.5-transcribe` model
for transcription. Sinhala responses, including recognized package terms such
as SLT-MOBITEL, Data Package, GB, Mbps, Wi-Fi, Fiber, 4G and 5G, are synthesized
locally with the `chan4lk/piper-tts-sinhala` ONNX voice. These English terms
are normalized only in the speech input; the visible/chat response is
unchanged. English and other unsupported code-mixed responses retain the
existing Gemini TTS route and voice configuration. Piper returns mono 16-bit
WAV at the model's configured 22,050 Hz sample rate. The pinned voice files and
model card are provisioned at backend image build time. The voice model is
MIT-licensed; the Piper engine is GPL-3.0-or-later. The Gemini TTS model setting
remains in use for English and unsupported mixed-language speech. Browser
speech synthesis is not used as a fallback. Gemini STT keys remain server-side.

Click **Start Conversation** once to grant microphone access and begin a
hands-free, turn-based session. Browser audio is captured as mono 16 kHz PCM WAV
directly from the microphone, avoiding compressed-recording decode errors.
Voice activity detection ignores brief noise, ends an utterance after about one
second of silence, and caps an utterance at 20 seconds. The internal transcript
is sent to chat without being displayed; after speech playback finishes, the
assistant automatically listens for the next turn. Click **Stop Conversation**
or leave the page to stop playback, cancel requests, and release microphone
resources. Automatic language identification is used unless a language is
selected manually. Gemini does not provide a confidence score through this
integration.

Gemini's current transcription model documentation describes automatic
identification across 85+ languages and code-switching, but its published
language table does not currently list Sinhala. The deployed model did return
Sinhala Unicode for a generated Sinhala test utterance; natural Sri Lankan
microphone speech still requires manual end-to-end testing. TTS documentation
does list Sinhala, but actual pronunciation, Sri Lankan accent quality, and
mixed-language prosody must be assessed by listening to generated recordings.
See Google's [audio transcription](https://ai.google.dev/gemini-api/docs/transcribe),
[TTS language support](https://ai.google.dev/gemini-api/docs/speech-generation#supported-languages),
[pricing](https://ai.google.dev/gemini-api/docs/pricing), and
[rate limits](https://ai.google.dev/gemini-api/docs/rate-limits) documentation.
Gemini 429 responses are not retried when they indicate an exhausted daily
quota. The voice session pauses and displays the provider's `Retry-After` wait
when available; check the configured project in Google AI Studio or wait for
the quota reset. The investigated project reported a Free Tier TTS limit of 10
requests per day. Limits can vary by project and tier. STT requests use only the
configured transcription model; the backend does not silently switch models.

Run real end-to-end checks with a microphone in a supported browser:

1. Select Auto, click **Start Conversation** once, and say
   **"මට මාසෙකට හොඳ data package එකක් ඕනේ."** Confirm that the response is spoken
   in Sinhala and that the screen does not show the internal transcript.
2. Ask a Sinhala follow-up without clicking Start again. Confirm the assistant
   responds with the existing conversation context and then listens again.
3. Select Auto and ask an English question. Confirm the response remains
   English and listening resumes after playback.
4. Say a mixed sentence containing **Fiber**, **Wi-Fi**, **10 GB**, and **30
   Mbps**. Listen for clear language changes in the response.
5. Test silence, background noise, microphone denial, TTS rate limiting,
   stopping during each state, and leaving the page during a turn.
6. Ask a Sinhala-speaking listener to assess Sinhala pronunciation, number and
   currency reading, pacing, and the SLT-MOBITEL brand name. Automated tests
   mock providers and cannot certify real-world pronunciation.

## Testing

Run the backend unit tests from the backend directory:

```bash
cd Backend_Agentstore
python -m unittest discover -p "test_*.py"
```

Run the frontend tests once, without watch mode:

```bash
cd chatbot
npm test -- --watchAll=false
```

Some integration paths require PostgreSQL, Qdrant, provider credentials, or mocked external services.

## Deployment

- [Production deployment and security guide](documentation/deployment.md)
- [Kubernetes setup guide](kubernetes/K8S_SETUP_GUIDE.md)
- [Kubernetes quick start](kubernetes/QUICK_START.md)
- [Authentication manual](documentation/authenticate.md)
- [WhatsApp add-on runbook](documentation/whatsapp-addon-runbook.md)
- [WAHA provider runbook](documentation/waha-adapter-runbook.md)

Keep the backend, PostgreSQL, Qdrant, and provider administration interfaces private. Terminate public HTTPS at a trusted reverse proxy or ingress and use explicit CORS origins for authenticated routes.

##
POWERED BY SLT DIGITAL LAB
