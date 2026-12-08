"""Run meetup provisioning with a 1Password Environment or vault references."""
import argparse
import json
import os
from pathlib import Path
import sys

from meetup import read_manifest, select_profile

ROOT = Path(__file__).resolve().parents[1]
OVH_SDK = "openstacksdk==4.26.0"

if __name__ == "__main__":
    args = sys.argv[1:]
    if not args or args[0] not in {"up", "down", "status"}:
        sys.exit("Usage: meetup-with-secrets.py {up,down,status} [arguments]")
    try:
        config = json.loads((ROOT / "meetup.json").read_text())
        parser = argparse.ArgumentParser(add_help=False)
        parser.add_argument("--profile")
        selection, _ = parser.parse_known_args(args[1:])
        status = args[0] == "status"
        manifest = None if status else read_manifest()
        profile = ({"provider": "hetzner"} if args[0] == "down" and manifest is None
                   else select_profile(config, selection.profile, manifest))
        command = [sys.executable, str(ROOT / "scripts" / "meetup.py"), *args]
        if profile["provider"] == "ovh":
            command[:1] = ["uv", "run", "--no-project", "--with", OVH_SDK, "python"]
        if status:
            os.execvp(command[0], command)
        environment = config.get("onepassword_environment_id")
        if environment is not None:
            if not isinstance(environment, str) or not environment.strip():
                sys.exit("Set onepassword_environment_id to the copied 1Password Environment ID")
            options = ["--environment", environment.strip()]
        else:
            options = ["--env-file", str(ROOT / ".env.1password")]
            if args[0] == "up":
                options += ["--env-file", str(ROOT / ".env.1password-tailscale")]
        os.execvp("op", ["op", "run", *options, "--", *command])
    except (OSError, ValueError, RuntimeError, KeyError) as error:
        sys.exit(f"meetup secrets: {error}")
