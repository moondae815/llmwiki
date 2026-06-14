#!/usr/bin/env python3
import os
import sys
import argparse

# Add project root to sys.path to run from any directory
project_root = os.path.dirname(os.path.abspath(__file__))
if project_root not in sys.path:
    sys.path.insert(0, project_root)

from src.compiler.database import WikiDatabase
from src.compiler.core import IncrementalScanner, KnowledgeCompiler
from src.compiler.llm_client import LLMClient

def main():
    parser = argparse.ArgumentParser(description="Compile raw sources into LLM Knowledge Wiki")
    parser.add_argument("--raw-dir", default="raw_sources", help="Directory containing raw markdown sources")
    parser.add_argument("--wiki-dir", default="wiki", help="Directory where compiled wiki markdown is saved")
    parser.add_argument("--db-path", default="db/llm_wiki.db", help="Path to SQLite wiki database")
    parser.add_argument("--config", default="config/settings.yaml", help="Path to LLM settings yaml file")
    
    args = parser.parse_args()
    
    # Ensure directories exist
    os.makedirs(args.raw_dir, exist_ok=True)
    os.makedirs(args.wiki_dir, exist_ok=True)
    os.makedirs(os.path.dirname(args.db_path) or ".", exist_ok=True)
    
    # Initialize DB
    db = WikiDatabase(args.db_path)
    
    try:
        # Scan for changes
        scanner = IncrementalScanner(args.raw_dir, db)
        changed_files = scanner.scan()
        
        if not changed_files:
            print("No changed or new raw files found.")
            return
            
        print(f"Found {len(changed_files)} changed/new files: {changed_files}")
        
        # Initialize LLM Client and Compiler
        llm_client = LLMClient(config_path=args.config)
        compiler = KnowledgeCompiler(
            raw_dir=args.raw_dir,
            wiki_dir=args.wiki_dir,
            db=db,
            llm_client=llm_client
        )
        
        # Compile files
        failed_files = []
        for filepath in changed_files:
            print(f"Compiling: {filepath}")
            try:
                success = compiler.compile_file(filepath)
                if success:
                    print(f"Successfully compiled: {filepath}")
                else:
                    print(f"Failed to compile: {filepath}", file=sys.stderr)
                    failed_files.append((filepath, "Compilation returned False"))
            except Exception as e:
                print(f"Failed to compile {filepath}: {e}", file=sys.stderr)
                failed_files.append((filepath, str(e)))
                
        if failed_files:
            print("\n=== Compilation Failures Summary ===", file=sys.stderr)
            for fp, err in failed_files:
                print(f"- {fp}: {err}", file=sys.stderr)
            sys.exit(1)
            
    finally:
        db.close()

if __name__ == "__main__":
    main()
