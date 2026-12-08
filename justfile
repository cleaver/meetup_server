default:
    @just --list

# Run local deployment checks without API credentials.
check:
    python3 -m unittest discover -s tests -v
    uv run --script tests/check_stack.py
    ansible-playbook -i meetup, --syntax-check ansible/deploy.yml

# Boot the pinned containers locally and verify startup.
smoke:
    uv run --script tests/check_stack.py --smoke

# Provision an event. Omit expiry when retrying an existing event.
up event expiry="" profile="":
    python3 scripts/meetup-with-secrets.py up {{quote(event)}} {{if expiry == "" { "" } else { "--expires " + quote(expiry) }}} {{if profile == "" { "" } else { "--profile " + quote(profile) }}}

# Allocate the VM and pause so you can verify its SSH host key.
allocate event expiry profile="":
    python3 scripts/meetup-with-secrets.py up {{quote(event)}} --expires {{quote(expiry)}} --allocate-only {{if profile == "" { "" } else { "--profile " + quote(profile) }}}

# Check for expired meetup resources using a read-only token.
status:
    op run --env-file=.env.1password-status -- python3 scripts/meetup.py status

# Preview teardown, or pass --apply to remove event resources.
down event apply="":
    python3 scripts/meetup-with-secrets.py down {{quote(event)}} {{if apply == "" { "" } else { quote(apply) }}}

# Follow logs on the active event VM over Tailscale.
logs service="stack":
    python3 scripts/meetup.py logs --service {{quote(service)}}


# Check expiry labels of OVH instances in a configured profile's region.
status-ovh profile:
    python3 scripts/meetup-with-secrets.py status --profile {{quote(profile)}}
