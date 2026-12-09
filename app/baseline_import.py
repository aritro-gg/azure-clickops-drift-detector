import argparse
import json
import os
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from app.terraform import extract_baselines


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Import supported Azure baselines from terraform show -json output."
    )
    parser.add_argument("--state-json", required=True, type=Path)
    parser.add_argument(
        "--endpoint", default="http://127.0.0.1:8000/api/baselines"
    )
    args = parser.parse_args()

    state = json.loads(args.state_json.read_text(encoding="utf-8-sig"))
    baselines = extract_baselines(state)
    if not baselines:
        print("No supported Azure NSG, VM, or managed-disk resources found in state.")
        return 1

    headers = {"Content-Type": "application/json"}
    token = os.environ.get("BASELINE_API_KEY")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = Request(
        args.endpoint,
        data=json.dumps({"resources": baselines}).encode("utf-8"),
        headers=headers,
        method="PUT",
    )
    try:
        with urlopen(request, timeout=30) as response:
            print(f"Imported {len(baselines)} Terraform resource baselines ({response.status}).")
    except (HTTPError, URLError) as exc:
        print(f"Baseline import failed: {exc}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())