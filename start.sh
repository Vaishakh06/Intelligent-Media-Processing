#!/usr/bin/env bash
set -euo pipefail

PORT="${PORT:-8000}"
QUEUE_NAME="image_processing"

# Ensure the /app directory is on the Python path so that
# `python app/jobs/worker.py` can import `from app.config import settings`.
export PYTHONPATH="/app${PYTHONPATH:+:${PYTHONPATH}}"

echo "[start.sh] Starting API and worker on port ${PORT}"

# Function to shut down both processes on signal
shutdown() {
    echo "[start.sh] Received shutdown signal, terminating child processes..."
    if [ -n "${WORKER_PID:-}" ]; then
        kill -TERM "${WORKER_PID}" 2>/dev/null || true
        wait "${WORKER_PID}" 2>/dev/null || true
    fi
    if [ -n "${API_PID:-}" ]; then
        kill -TERM "${API_PID}" 2>/dev/null || true
        wait "${API_PID}" 2>/dev/null || true
    fi
    echo "[start.sh] All child processes terminated."
    exit 0
}

trap shutdown SIGTERM SIGINT

# Start the RQ worker in the background.
# The worker performs startup recovery (pending + stuck jobs) automatically.
echo "[start.sh] Starting RQ worker..."
python app/jobs/worker.py &
WORKER_PID=$!
echo "[start.sh] Worker PID: ${WORKER_PID}"

# Start uvicorn in the foreground so Render tracks it as the main process.
echo "[start.sh] Starting uvicorn on port ${PORT}..."
uvicorn app.main:app --host 0.0.0.0 --port "${PORT}" &
API_PID=$!
echo "[start.sh] API PID: ${API_PID}"

# Wait for either process to exit. If one crashes, shut down the other.
wait -n
EXIT_CODE=$?

echo "[start.sh] A child process exited with code ${EXIT_CODE}."
if [ -n "${WORKER_PID:-}" ]; then
    kill -TERM "${WORKER_PID}" 2>/dev/null || true
fi
if [ -n "${API_PID:-}" ]; then
    kill -TERM "${API_PID}" 2>/dev/null || true
fi

exit "${EXIT_CODE}"
