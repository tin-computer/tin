"""Write a project's agent-recs/ files from an agent recs artifact page.

    uv run python scripts/agent_recs_files.py page.html out/

writes out/agent-recs/recs.json, data.json and mentions-to-win/*.json. Upload them into the
client's project (prepare_file_upload, one folder at a time, or commit_project_changes); the
Agent Recs tab shows on the next load. See docs/agent-recs.md.
"""

import argparse
from pathlib import Path

from tin_lite.agent_recs import files_from_artifact


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("page", type=Path, help="the artifact's index.html")
    parser.add_argument("out", type=Path, help="folder to write agent-recs/ into")
    args = parser.parse_args()
    for path, text in files_from_artifact(args.page.read_text()).items():
        target = args.out / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
        print(f"{path}\t{len(text.encode()):>9,} bytes")


if __name__ == "__main__":
    main()
