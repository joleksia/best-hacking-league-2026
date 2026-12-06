"""python -m v2.web [--host 0.0.0.0] [--port 8090]"""
import argparse

from .. import config

config.load_env()                 # before the app imports the model layer (keys, timeouts)

import uvicorn  # noqa: E402

from .app import create_app  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("--host", default="127.0.0.1")
ap.add_argument("--port", type=int, default=8090)
a = ap.parse_args()
uvicorn.run(create_app(), host=a.host, port=a.port)
