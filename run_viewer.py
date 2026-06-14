#!/usr/bin/env python3
import uvicorn
import argparse
import os
import sys

# Add project root to sys.path to run from any directory
project_root = os.path.dirname(os.path.abspath(__file__))
if project_root not in sys.path:
    sys.path.insert(0, project_root)

from src.viewer.main import set_dependencies

def main():
    parser = argparse.ArgumentParser(description="Run LLMWiki Static Viewer")
    parser.add_argument("--host", default="127.0.0.1", help="Host address to bind the server")
    parser.add_argument("--port", default=8000, type=int, help="Port to run the server on")
    parser.add_argument("--wiki-dir", default="wiki", help="Directory where compiled wiki markdown is saved")
    parser.add_argument("--db-path", default="db/llm_wiki.db", help="Path to SQLite wiki database")
    
    args = parser.parse_args()

    # Set environment variables for uvicorn reload persistence
    os.environ["WIKI_DIR"] = args.wiki_dir
    os.environ["DB_PATH"] = args.db_path

    # Set dependencies in FastAPI app
    set_dependencies(wiki_dir=args.wiki_dir, db_path=args.db_path)
    
    print(f"Starting viewer at http://{args.host}:{args.port}")
    uvicorn.run("src.viewer.main:app", host=args.host, port=args.port, reload=True)

if __name__ == "__main__":
    main()
