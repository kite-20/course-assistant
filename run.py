import argparse

import uvicorn
from dotenv import load_dotenv
from pathlib import Path

if __name__ == "__main__":
    load_dotenv(Path(__file__).resolve().parent / ".env")
    parser = argparse.ArgumentParser(description="启动知页课程资料库")
    parser.add_argument("--port", type=int, default=8766)
    parser.add_argument("--host", default="127.0.0.1")
    args = parser.parse_args()
    uvicorn.run("app.main:app", host=args.host, port=args.port, workers=1)

