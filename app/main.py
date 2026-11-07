import os
import sys
import threading
import time

from fastapi import FastAPI, Response

FAULT = os.getenv("FAULT_MODE", "none")
VERSION = os.getenv("APP_VERSION", "dev")

if not os.getenv("DATABASE_URL"):
    print("FATAL: DATABASE_URL is not set, refusing to start", flush=True)
    sys.exit(1)

if FAULT == "crash":
    print("FATAL: unhandled exception in startup hook: cache warmup failed", flush=True)
    sys.exit(1)

app = FastAPI()
_hog = []


def _leak():
    while True:
        _hog.append(b"x" * (10 * 1024 * 1024))
        time.sleep(1)


def _burn():
    while True:
        sum(i * i for i in range(100_000))


def _noise():
    while True:
        print("ERROR: payment provider timeout, retrying", flush=True)
        time.sleep(10)


if FAULT == "oom":
    threading.Thread(target=_leak, daemon=True).start()
elif FAULT == "cpu":
    for _ in range(2):
        threading.Thread(target=_burn, daemon=True).start()
elif FAULT == "noisy":
    threading.Thread(target=_noise, daemon=True).start()


@app.get("/")
def read_root():
    return {"message": "Patient service is running", "version": VERSION}


@app.get("/health")
def health_check(response: Response):
    if FAULT == "unhealthy":
        response.status_code = 503
        return {"status": "unhealthy"}
    return {"status": "healthy"}