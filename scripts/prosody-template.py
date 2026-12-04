#!/usr/bin/env python3
"""Apply the handbook's OIDC settings to the pinned upstream template."""
import sys
from pathlib import Path


def replace_once(template, before, after):
    if template.count(before) != 1:
        raise ValueError(f"Expected exactly one matching Prosody template anchor: {before}")
    return template.replace(before, after, 1)


def render(template):
    template = replace_once(
        template,
        "\nasap_accepted_audiences = ",
        "\nasap_require_room_claim = false\nasap_accepted_audiences = ",
    )
    template = replace_once(
        template,
        "    allow_empty_token = {{ $JWT_ALLOW_EMPTY }}\n    {{ if $JWT_ASAP_KEYSERVER }}",
        '    cache_keys_url = "{{ .Env.MEETUP_JWKS_URL }}"\n'
        "    allow_empty_token = {{ $JWT_ALLOW_EMPTY }}\n    {{ if $JWT_ASAP_KEYSERVER }}",
    )
    return replace_once(
        template,
        '        "muc_lobby_rooms";',
        '        "muc_lobby_rooms";\n        "persistent_lobby";',
    )


if __name__ == "__main__":
    sys.stdout.write(render(Path(sys.argv[1]).read_text()))
