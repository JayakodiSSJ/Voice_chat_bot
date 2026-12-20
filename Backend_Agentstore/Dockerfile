# Stage 1: download the speech-to-text models in the CTranslate2 format faster-whisper loads.
FROM python:3.11-slim-bookworm AS whisper-model
# Sinhala fine-tune of openai/whisper-small (Apache-2.0). It still transcribes English; the stock
# multilingual small model turned Sinhala speech into Hindi, Urdu or Portuguese. Any Hugging Face
# CTranslate2 Whisper repo works, e.g. --build-arg WHISPER_HF_MODEL=Systran/faster-whisper-small
ARG WHISPER_HF_MODEL=janiduchamika/faster-whisper-small-sinhala-ct2-float16
ARG WHISPER_HF_REVISION=9b9e64f9aee9bd22af26ba93ba7dc93f39b3cc4e
# This repo is already in the CTranslate2 format faster-whisper loads (same model as the mental-health
# bot), so nothing needs converting.
# Long timeouts and retries keep large downloads from failing on slow connections.
ENV PIP_DEFAULT_TIMEOUT=300 PIP_RETRIES=10
RUN pip install --no-cache-dir huggingface_hub
RUN python -c "from huggingface_hub import snapshot_download; snapshot_download('${WHISPER_HF_MODEL}', revision='${WHISPER_HF_REVISION}', local_dir='/whisper', allow_patterns=['config.json','model.bin','tokenizer.json','vocabulary.json','vocabulary.txt','preprocessor_config.json'])" && rm -rf /whisper/.cache
# Stock multilingual Whisper base (MIT, already CTranslate2), used only to tell English apart: the
# Sinhala fine-tune labels accented or noisy English as Sinhala when the voice screen is on Auto.
ARG WHISPER_LID_HF_MODEL=Systran/faster-whisper-base
ARG WHISPER_LID_HF_REVISION=ebe41f70d5b6dfa9166e2c581c45c9c0cfc57b66
RUN python -c "from huggingface_hub import snapshot_download; snapshot_download('${WHISPER_LID_HF_MODEL}', revision='${WHISPER_LID_HF_REVISION}', local_dir='/whisper-lid', allow_patterns=['config.json','model.bin','tokenizer.json','vocabulary.txt'])"     && rm -rf /whisper-lid/.cache
# Stock English-only Whisper small (MIT, already CTranslate2) for English speech: more accurate and faster on
# English than the Sinhala fine-tune. Pin a revision here once you have chosen one.
ARG WHISPER_EN_HF_MODEL=Systran/faster-whisper-small.en
RUN python -c "from huggingface_hub import snapshot_download; snapshot_download('${WHISPER_EN_HF_MODEL}', local_dir='/whisper-en', allow_patterns=['config.json','model.bin','tokenizer.json','vocabulary.txt'])" && rm -rf /whisper-en/.cache

FROM python:3.11-slim-bookworm

# Male Sinhala voice (intellisr/sinhala-tts-piper-v1, GPL-3.0; 125 Hz pitch, the clearest local voice in
# testing). Any Piper Sinhala repo with model.onnx(.json) works, e.g. the female chan4lk voice needs
# PIPER_SINHALA_MODEL_PATH=/app/models/si_LK-sinhala-medium.onnx and its own download.
ARG PIPER_SINHALA_MODEL_REPO=intellisr/sinhala-tts-piper-v1
ARG PIPER_SINHALA_MODEL_REVISION=aecd28735028f6653084c41a696d233d81d8e300
ARG PIPER_ENGLISH_VOICE_REVISION=v1.0.0
# Male US English voice (ryan, the same voice as the mental-health bot). Any rhasspy/piper-voices path works here.
ARG PIPER_ENGLISH_VOICE_PATH=en/en_US/ryan/medium/en_US-ryan-medium
# Optional male Sinhala voice (Coqui VITS, speaker "mettananda", Apache-2.0). Off by default: in testing
# its speech was not recognizable. Build with --build-arg INSTALL_COQUI_SINHALA=true to try it
# (adds CPU PyTorch and ~320 MB of weights) and set SINHALA_TTS_ENGINE=coqui.
ARG INSTALL_COQUI_SINHALA=false
ARG COQUI_SINHALA_REPO=deathlegionteam/sinhala-tts-vits
ARG COQUI_SINHALA_REVISION=b1137bc9a36025e1a87cef34e9636a58055e238b

# Set the working directory
WORKDIR /app

# Install dependencies separately so source changes do not repeat package downloads.
COPY requirements.txt /app/requirements.txt

# Upgrade pip and install Python dependencies
RUN pip install --no-cache-dir -r requirements.txt

# Install the Sinhala phonemizer and provision the pinned Piper model at build time.
RUN apt-get update \
    && apt-get install -y --no-install-recommends espeak-ng \
    && rm -rf /var/lib/apt/lists/*

RUN mkdir -p /app/models \
    && python -c "import urllib.request; base='https://huggingface.co/${PIPER_SINHALA_MODEL_REPO}/resolve/${PIPER_SINHALA_MODEL_REVISION}/'; [urllib.request.urlretrieve(base + 'model' + ext, '/app/models/piper-sinhala' + ext) for ext in ('.onnx', '.onnx.json')]"

# Provision the local Piper English voice so English replies do not use Gemini TTS.
RUN python -c "import urllib.request; base='https://huggingface.co/rhasspy/piper-voices/resolve/${PIPER_ENGLISH_VOICE_REVISION}/${PIPER_ENGLISH_VOICE_PATH}'; [urllib.request.urlretrieve(base + ext, '/app/models/piper-english' + ext) for ext in ('.onnx', '.onnx.json')]"

# Optional male Sinhala voice, used only with SINHALA_TTS_ENGINE=coqui.
COPY requirements-coqui.txt /app/requirements-coqui.txt
RUN if [ "$INSTALL_COQUI_SINHALA" = "true" ]; then \
      pip install --no-cache-dir torch==2.8.0 torchaudio==2.8.0 --index-url https://download.pytorch.org/whl/cpu \
      && pip install --no-cache-dir -r /app/requirements-coqui.txt \
      && python -c "from huggingface_hub import snapshot_download; snapshot_download('${COQUI_SINHALA_REPO}', revision='${COQUI_SINHALA_REVISION}', local_dir='/app/models/sinhala-coqui', allow_patterns=['config.json','speakers.json','sinhala_tts_vits_model.safetensors'])"; \
    fi

# Local Whisper speech-to-text model (converted in the whisper-model stage), so transcription does not use Gemini.
COPY --from=whisper-model /whisper /app/models/whisper
COPY --from=whisper-model /whisper-lid /app/models/whisper-lid
COPY --from=whisper-model /whisper-en /app/models/whisper-en

# Headless Chromium (plus its system libraries) lets the crawler read websites that build
# their content with JavaScript. Only the small headless shell is installed.
RUN playwright install --with-deps --only-shell chromium \
    && rm -rf /var/lib/apt/lists/*

# CUDA 12 runtime libraries (cuBLAS + cuDNN 9) so faster-whisper can run on an NVIDIA GPU when the
# container is started with GPU access (docker-compose.gpu.yml). Without a GPU it falls back to the CPU.
# Build with --build-arg INSTALL_CUDA=false to skip the ~1 GB of libraries on CPU-only hosts.
ARG INSTALL_CUDA=true
ENV PIP_DEFAULT_TIMEOUT=300 PIP_RETRIES=10
RUN if [ "$INSTALL_CUDA" = "true" ]; then \
      pip install --no-cache-dir "nvidia-cublas-cu12>=12.4,<13" "nvidia-cudnn-cu12>=9.1,<10"; \
    fi
ENV LD_LIBRARY_PATH=/usr/local/lib/python3.11/site-packages/nvidia/cublas/lib:/usr/local/lib/python3.11/site-packages/nvidia/cudnn/lib

# Copy the application into the container at /app
COPY . /app

# Expose port 5000 for the Flask application
EXPOSE 5000

# Define the command to run the Flask application using Gunicorn
# Local speech models run on the CPU, so allow requests longer than gunicorn's 30 s default.
# Threaded workers: one voice turn holds a streamed answer plus look-ahead speech requests at once,
# which queued behind each other with single-request workers. Two workers also halve the memory
# used by the per-worker copies of the speech models.
CMD ["gunicorn", "app:app", "-b", "0.0.0.0:5000", "-w", "2", "-k", "gthread", "--threads", "8", "--timeout", "120"]