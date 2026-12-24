# Security Policy

QuADMESH is a scientific geometry library. It has no network service and no data-processing backend.

## Supported versions

| Version | Supported |
|---|---|
| `0.2.x` (current PyPI) | receives fixes |
| `< 0.2` | best effort only |

## Reporting a vulnerability

Do not open a public issue for security problems.

Report privately through GitHub's
[private vulnerability reporting](https://github.com/domattioli/QuADMESH/security/advisories/new)
for this repository. If that is not available to you, contact a maintainer via
their GitHub profile ([@domattioli](https://github.com/domattioli)) and request
a private channel.

Include:

- A description of the issue and its impact.
- Steps to reproduce (a minimal proof of concept where practical).
- The affected module or function.
- Any suggested fix.

We acknowledge a report within a reasonable time and then agree on a fix and a
disclosure date with you.

## Scope

- The repository holds no tokens, database URLs, production credentials or
  signing keys.
- The dependencies are listed in `pyproject.toml`.
- The library processes mesh data supplied by the caller. Malformed or
  adversarial meshes can trigger crashes, infinite loops, or numerical errors.
  Report these as normal issues, unless they cause arbitrary code execution or
  memory corruption.
- Numerical differences from the MATLAB code are expected. Report them as
  normal issues.

## Out of scope

- Findings that require a compromised developer machine or stolen credentials.
- Findings from use of the library in ways documented as unsupported (for
  example, calling private functions prefixed with `_`).
