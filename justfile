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
up event expiry="":
    op run --env-file=.env.1password --env-file=.env.1password-tailscale -- python3 scripts/meetup.py up {{quote(event)}} {{if expiry == "" { "" } else { "--expires " + quote(expiry) }}}

# Allocate the VM and pause so you can verify its SSH host key.
allocate event expiry:
    op run --env-file=.env.1password --env-file=.env.1password-tailscale -- python3 scripts/meetup.py up {{quote(event)}} --expires {{quote(expiry)}} --allocate-only

# Check for expired meetup resources using a read-only token.
status:
    op run --env-file=.env.1password-status -- python3 scripts/meetup.py status

# Preview teardown, or pass --apply to remove event resources.
down event apply="":
    op run --env-file=.env.1password -- python3 scripts/meetup.py down {{quote(event)}} {{if apply == "" { "" } else { quote(apply) }}}
