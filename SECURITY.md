# Security policy

This plugin holds a GitHub token for each Hermes profile and lets an AI agent act on GitHub with it, so
security reports are taken seriously.

## Reporting a vulnerability

Please report privately through GitHub's
[security advisory form](../../security/advisories/new) for this repository
rather than in a public issue. Include what an attacker can do, the steps that
reproduce it, and the Hermes and gh versions.

You should get an acknowledgement within a week. Fixes are released as a patch
version with a CHANGELOG entry that credits the reporter, unless you prefer not
to be named.

## Scope

In scope: anything that lets one Hermes profile act with another profile's token, or with a token that
is not its own (the machine's gh login, the process environment); that exposes a token (tool results,
command lines, logs, errors, the agent's shell environment, redirects); that sends a token to a host
other than the configured API; or that gets past the `repos` allowlist or `allow_write` in the plugin's
tools.

Out of scope: what the token itself allows (scope it); plain `gh` or `git` outside clones the plugin
prepared; an agent with shell access reading its own profile's files, or another profile's files when
they share a Unix user; and people who can talk to the agent asking it to use the access it was given.
