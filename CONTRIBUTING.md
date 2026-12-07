# Contributing

Thanks for helping. Bug reports, fixes and well-scoped features are welcome.

## Before you start

- For anything larger than a small fix, open an issue first so we can agree on
  the approach.
- **Never another account.** A profile with no token of its own must get an
  error. Any change to how the token is found needs a test with someone else's
  token in the process environment and in `~/.config/gh`.
- **Zero core edits, documented routes only.** The plugin talks to Hermes through
  the plugin API (`ctx.register_tool`, `ctx.register_skill`,
  `ctx.register_cli_command`, `ctx.get_config`/`ctx.set_config`), reads the
  token through `agent.secret_scope` (the profile's own scope) and keeps data in
  `plugin_data_dir()`. It never reads `.env` or other credential files itself.
- **The token stays out of everything.** No tool result, log line, error or
  command-line argument may carry it; only the one `gh` child and git's
  credential-helper answer get it.
- **Standard library only.** Add no dependencies.
- **One account per profile.** Settings come from `ctx.get_config` and the
  token from the profile's secrets, at call time. Never cache them across calls.

## Running the tests

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
python -m pytest
```

The suite never touches the network: `tests/conftest.py` runs a fake GitHub API
and stub `gh`/`hermes` executables, and drives a real git. When you change how
the plugin talks to GitHub, check the real API first and update the fake to
match.

Before a release, also run Hermes' own checks against a Hermes install:

```bash
hermes plugins validate /path/to/hermes-github
hermes plugins doctor /path/to/hermes-github --ci
```

Every behaviour change needs a test. A bug fix starts with a test that fails
without it.
