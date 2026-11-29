"""v0.3 BYOA intake (P0): verification of externally submitted Data-Lane envelopes.

Importing this package has no side effects and loads none of its submodules.

Pure and offline (P0-A): no socket, no clock, no file write.

- ``json_guard``         bounded streaming JSON pre-parser (runs before any JSON DOM exists)
- ``drand``              drand quicknet BLS12-381 verifier and time-witness round selection
- ``sampler``            length-prefixed seed derivation and the pure-SHA-256 cone sampler
- ``paths``              Data-Lane path rules and pilot inventory ceilings
- ``schemas``            strict Phase-0 registration, witnessed assignment and ledger models
- ``witness``            binding of a frozen spec, an upstream push witness and a drand pulse
- ``reconcile``          complete pre-cut multiset archival reconciler and control criteria
- ``artifact_validator`` ``fermi-desk validate --artifact-only <dir>``
- ``receipt``            canonical intake verification receipts and their Ed25519 signatures

With explicit, bounded side effects (P0-B), each confined to the call that asks for it:

- ``git_gate``           immutable Git tree/blob gate. Its only I/O goes through the
                         ``GitObjectTransport`` it is given; ``GitHubRestTransport`` is the
                         one class that opens a socket (read-only GitHub REST)
- ``importer``           clean local exact-tree importer. Runs ``git`` in a private
                         temporary bare repository; publishes only when asked to

See ``docs/V0_3_SPEC.md`` Sections 4.2 and 5, and ``SPEC.md`` Section 4.6.
"""
