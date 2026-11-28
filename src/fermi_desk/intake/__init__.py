"""v0.3 BYOA intake (P0-A): offline verification of externally submitted Data-Lane envelopes.

Importing this package has no side effects and loads none of its submodules:

- ``json_guard``         bounded streaming JSON pre-parser (runs before any JSON DOM exists)
- ``drand``              drand quicknet BLS12-381 verifier and time-witness round selection
- ``sampler``            length-prefixed seed derivation and the pure-SHA-256 cone sampler
- ``paths``              Data-Lane path rules and pilot inventory ceilings
- ``schemas``            strict Phase-0 registration, witnessed assignment and ledger models
- ``witness``            binding of a frozen spec, an upstream push witness and a drand pulse
- ``reconcile``          complete pre-cut multiset archival reconciler and control criteria
- ``artifact_validator`` ``fermi-desk validate --artifact-only <dir>``

Nothing here opens a socket, reads a clock, or writes a file. See ``docs/V0_3_SPEC.md``
Sections 4.2 and 5.
"""
