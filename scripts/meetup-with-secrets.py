"""Run meetup provisioning with a 1Password Environment or vault references."""
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]

if __name__ == "__main__":
    args = sys.argv[1:]
    if not args or args[0] not in {"up", "down"}:
        sys.exit("Usage: meetup-with-secrets.py {up,down} [arguments]")
    try:
        config = json.loads((ROOT / "meetup.json").read_text())
        environment = config.get("onepassword_environment_id")
        if environment is not None:
            if not isinstance(environment, str) or not environment.strip():
                sys.exit("Set onepassword_environment_id to the copied 1Password Environment ID")
            options = ["--environment", environment.strip()]
        else:
            options = ["--env-file", str(ROOT / ".env.1password")]
            if args[0] == "up":
                options += ["--env-file", str(ROOT / ".env.1password-tailscale")]
        os.execvp("op", ["op", "run", *options, "--", sys.executable,
                         str(ROOT / "scripts" / "meetup.py"), *args])
    except (OSError, ValueError) as error:
        sys.exit(f"meetup secrets: {error}")
