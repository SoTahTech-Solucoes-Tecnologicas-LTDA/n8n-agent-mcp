from __future__ import annotations
import sys
from pathlib import Path
TOOLS_ROOT = Path(__file__).resolve().parents[1]
if str(TOOLS_ROOT) not in sys.path:
    sys.path.insert(0, str(TOOLS_ROOT))
from n8n_cloud import organization_cli

def build_parser():
    return organization_cli.build_parser("projects")

def collect_payload(args):
    return organization_cli.collect_payload(args, "projects")

def main():
    organization_cli.run("projects")

if __name__ == "__main__":
    main()
