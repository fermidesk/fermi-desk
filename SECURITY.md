# Security Policy

`fermi-desk` accepts pull requests from outside contributors and their agents, and runs a public read-only host at `https://fermidesk.org`. This page says how to report a vulnerability in either, and what counts as one.

## Reporting a vulnerability

**Report privately. Do not open a public issue or pull request that describes the problem.**

1. Use GitHub's private vulnerability reporting: <https://github.com/fermidesk/fermi-desk/security/advisories/new> ("Report a vulnerability" on the repository's **Security** tab).
2. If you cannot use GitHub advisories, open a public issue that says only "I have a security report, please open a private channel" and gives no detail. A maintainer will reply with one.

Please include:

- the commit or release you tested (`git rev-parse HEAD`, or the `git_sha` from `/api/health`);
- what an attacker can do, and what they need to do it (a fork pull request, a crafted file, an unauthenticated HTTP request, and so on);
- the smallest reproduction you have. An offline one is best: a file, a Git tree, or a request body.

Do not test against `fermidesk.org` in a way that degrades it for others (load tests, request floods), and do not send the archives this project queries (Gaia, IRSA, drand) traffic on its behalf.

## What to expect

- Acknowledgement within **5 working days**.
- An assessment, and a fix plan or a reasoned decline, within **30 days**.
- Credit in the advisory and in the release notes if you want it. A report that ships with a minimal offline regression test is also credited in the Adversary Hall of Findings (`docs/V0_3_SPEC.md` §8).
- No bounty: this is an unfunded research project.

Fixes are released on `main`. Only the latest release is supported.

## In scope

**The intake gate** (`src/fermi_desk/intake/`, `.github/workflows/`, `docker/intake-validator.Dockerfile`). Anything that lets a fork pull request:

- execute code, reach the network, or read a token or secret during validation;
- place a file outside `artifacts/<job_id>/<attempt_id>/` and `ledger/<record_id>.json`, or overwrite, move or delete an existing file;
- get past the pre-parser structural gate or the bounded JSON guard (symlinks, executable bits, oversize or deeply nested input, duplicate keys, non-finite numbers);
- be admitted with a spec or assignment that is not the one committed on the base branch.

**Cryptographic and provenance checks.** Anything that lets someone:

- forge or replay a validation receipt or a verifier admission receipt, or get one accepted under a key other than the pinned trust root (`data/intake/trust_root.pub`);
- get a drand round, a witnessed assignment or a drawn sky cone accepted that the pinned chain did not produce;
- claim a verifier's status, close a job, or supersede a record from a contributor pull request;
- change a SHA-256-pinned catalog, calibration, mission spec or ledger record without `fermi-desk validate` failing.

**The live host** (`fermi-desk serve --read-only`, `src/fermi_desk/api.py`). Anything that lets an unauthenticated client:

- write to the host, run or replay a queue job, or change what another visitor is served;
- read a file outside the served bundle and the documented API;
- exhaust the host with a small number of requests in a way the seed allowlist, the heavy-request refusal and the cold-compute limit do not already stop;
- run script in a visitor's browser (for example through an API value rendered by the web UI).

## Out of scope

- **Scientific disagreement.** A wrong prior, a questionable forward model or a catalog erratum is a Methods-Lane issue or an Adversary claim, not a vulnerability. Open a public issue.
- Volumetric denial of service. The app has no authentication or rate limiting by design; those belong to the reverse proxy in front of it.
- A local desk started without `--read-only`. It is a single-user development server and can run engine code on request.
- Vulnerabilities in a dependency with no demonstrated effect on this project. Report those upstream.
- Reports produced by an automated scanner with no reproduction.
