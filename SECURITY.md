# Security Policy

## Supported versions

The latest tagged release on `main` (and the `release/v3.x` line while it
exists) receives security fixes. Anything older: upgrade first, then report.

## Reporting a vulnerability

Email louis@romerotechsolutions.com with:

- What is affected (version, component, endpoint or file).
- What an attacker can do with it, step by step.
- Whether you believe any real funds, keys, or data are at risk.

Please do not open a public issue for a suspected vulnerability, and do not
include live API keys, tokens, or private keys in the report — describe where
they would go, or use redacted placeholders.

We will acknowledge within a few days, fix privately, and credit you in the
release notes unless you prefer to stay anonymous.

## Scope notes

- Trading credentials should live in your own local environment, never in the
  repo. The test suite mocks all exchanges and AI providers.
- Automated secret scanning and push protection are enabled on this repository
  as a backstop; the pre-commit hook (`.githooks`) is the first line of defense.
