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

Mission registry, ledger and contributor loop (P1-A, v0.3.0c):

- ``mission_math``       pure standard-library arithmetic shared by the queue runners and
                         the validator (grid decision rule, exact Clopper-Pearson screen)
- ``missions``           mission registry: ``data/missions/<job_id>/spec.json`` (and
                         ``assignment.json``), read-only
- ``mission_checks``     the registry, pilot-mission and ledger rows of ``fermi-desk validate``
- ``ledger``             append-only ``ledger/``, derived supersession and job closure, and
                         the atomic ``runs/board.json`` + ``runs/queue.sqlite`` rebuild (the
                         only writer here: temporary file plus ``os.replace``)
- ``submit``             ``fermi-desk submit``: envelope assembly and the 5-part PR handoff
- ``verifier_admission`` verifier ledger admission (ruling v0.3.0-P7), validated against the
                         base tree it is given; signed and imported by ``importer``
- ``stamp``              ``fermi-desk intake stamp-assignment``; ``fetch_json`` is its one
                         opt-in network call (api.github.com, api.drand.sh)

See ``docs/V0_3_SPEC.md`` Sections 2 to 7, and ``SPEC.md`` Section 4.6.
"""
