import argparse
import logging
from pathlib import Path
from dotenv import load_dotenv

from app.mcp_server import create_mcp

if __name__ == "__main__":
    load_dotenv(Path(__file__).resolve().parent / ".env")
    parser = argparse.ArgumentParser()
    parser.add_argument("--transport", choices=("stdio", "streamable-http"), default="stdio")
    parser.add_argument("--port", type=int, default=8767)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    create_mcp(transport_port=args.port).run(transport=args.transport)
