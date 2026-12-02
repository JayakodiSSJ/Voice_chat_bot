# Stage 1: convert the speech-to-text model to the CTranslate2 format faster-whisper loads.
FROM python:3.11-slim-bookworm AS whisper-model
# Sinhala fine-tune of openai/whisper-small (Apache-2.0). It still transcribes English; the stock
# multilingual small model turned Sinhala speech into Hindi, Urdu or Portuguese. Any Hugging Face
# Whisper checkpoint works, e.g. --build-arg WHISPER_HF_MODEL=openai/whisper-small
# --build-arg WHISPER_HF_REVISION=973afd24965f72e36ca33b3055d56a652f456b4d
ARG WHISPER_HF_MODEL=janiduchamika/whisper-small-sinhala-general-185k
ARG WHISPER_HF_REVISION=36a35f4d07f26abaa2e7d223c99055260b91a421
# ctranslate2 matches the runtime version faster-whisper installs, so the model format loads.
# Long timeouts and retries keep large downloads from failing on slow connections.
ENV PIP_DEFAULT_TIMEOUT=300 PIP_RETRIES=10
RUN pip install --no-cache-dir torch==2.8.0 --index-url https://download.pytorch.org/whl/cpu \
    && pip install --no-cache-dir "transformers>=4.43,<5" ctranslate2==4.9.1 huggingface_hub
RUN python -c "from huggingface_hub import snapshot_download; snapshot_download('${WHISPER_HF_MODEL}', revision='${WHISPER_HF_REVISION}', local_dir='/whisper-src', allow_patterns=['*.json','*.txt','model.safetensors'], ignore_patterns=['last-checkpoint/*','runs/*'])" \
    && ct2-transformers-converter --model /whisper-src --output_dir /whisper --quantization float16 \
       --copy_files tokenizer.json preprocessor_config.json

FROM python:3.11-slim-bookworm

# Male Sinhala voice (intellisr/sinhala-tts-piper-v1, GPL-3.0; 125 Hz pitch, the clearest local voice in
# testing). Any Piper Sinhala repo with model.onnx(.json) works, e.g. the female chan4lk voice needs
# PIPER_SINHALA_MODEL_PATH=/app/models/si_LK-sinhala-medium.onnx and its own download.
ARG PIPER_SINHALA_MODEL_REPO=intellisr/sinhala-tts-piper-v1
ARG PIPER_SINHALA_MODEL_REVISION=aecd28735028f6653084c41a696d233d81d8e300
ARG PIPER_ENGLISH_VOICE_REVISION=v1.0.0
# Male US English voice (public domain LibriVox data). Any rhasspy/piper-voices path works here.
ARG PIPER_ENGLISH_VOICE_PATH=en/en_US/john/medium/en_US-john-medium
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
CMD ["gunicorn", "app:app", "-b", "0.0.0.0:5000", "-w", "4", "--timeout", "120"]