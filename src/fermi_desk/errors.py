"""Domain-specific exceptions for invariant violations.

These deliberately do NOT subclass ``ValueError`` so that pydantic propagates them
unwrapped from validators: a caller sees ``UnitValidationError`` itself, not a
generic ``ValidationError`` that merely mentions it.
"""

from __future__ import annotations


class FermiDeskError(Exception):
    """Base class for all fermi-desk invariant violations."""


class SchemaValidationError(FermiDeskError):
    """A data file violates its schema contract."""


class UnitValidationError(SchemaValidationError):
    """A unit string is not a valid astropy unit, or a quantity has the wrong dimension."""


class Tier3SchemaError(SchemaValidationError):
    """A Tier-3 hypothesis is missing its quarantine_reason or monoculture_audit."""


class ProvenanceError(FermiDeskError):
    """A dataset's declared provenance (tier, checksum, citation) is missing or wrong."""


class DoubleCountingError(FermiDeskError):
    """Two surveys sharing a pointing_group_id were passed into one joint inference run."""


class MergePolicyError(DoubleCountingError):
    """A forbidden (``keep_first``) or unknown pointing merge policy was requested."""


class Tier3ScoringError(FermiDeskError):
    """A quarantined (Tier-3) hypothesis was passed into empirical likelihood scoring."""


class GeometryError(FermiDeskError):
    """The galactic geometry was not specified explicitly, or is unsupported."""


class ComputationalBudgetError(FermiDeskError):
    """A Monte Carlo request exceeds the configured point budget (would be silently truncated otherwise)."""


class ModelLikelihoodError(FermiDeskError):
    """A likelihood ratio is mathematically undefined (e.g. 0/0 when k > 0 has zero probability under both H and null)."""


class QueueStateError(FermiDeskError):
    """An illegal job-queue transition (e.g. running an unclaimed or archival job)."""


class QueueUnavailableError(QueueStateError):
    """A read-only server found no usable pre-seeded queue database (it never creates one)."""


class ReplayMismatchError(FermiDeskError):
    """A deterministic replay did not reproduce the recorded output_sha256."""


class LeakageError(FermiDeskError):
    """Withheld (out-of-sample) data reached a step that must see calibration data only."""


# ------------------------------------------------------------- v0.3 intake (P0-A)
class IntakeError(FermiDeskError):
    """Base class for v0.3 BYOA intake failures. Every one of them fails closed."""


class WitnessVerificationError(IntakeError):
    """A drand pulse, time-witness round, seed, or cone draw failed verification.

    Raised on any parse error or cryptographic failure. There is no fallback backend:
    a rejected signature is never retried with another library.
    """


class JsonGuardError(IntakeError):
    """Raw JSON bytes violated the bounded streaming pre-parser policy.

    ``code`` is a stable machine-readable reason; ``offset`` is the absolute byte offset
    at which the violation was detected.
    """

    def __init__(self, code: str, offset: int, detail: str = "") -> None:
        self.code = code
        self.offset = offset
        self.detail = detail
        text = f"{code} at byte {offset}"
        super().__init__(f"{text}: {detail}" if detail else text)


class ArtifactStructureError(IntakeError):
    """A Data-Lane envelope broke a structural rule (path, file type, size, inventory).

    ``code`` is a stable machine-readable reason.
    """

    def __init__(self, code: str, detail: str = "") -> None:
        self.code = code
        self.detail = detail
        super().__init__(f"{code}: {detail}" if detail else code)


class IntakeSchemaError(IntakeError):
    """An intake document parsed but broke a typed Phase-0 / ledger contract."""


class ClosingRuleError(IntakeSchemaError):
    """A ledger record tried to close a job without a controls-passed ``qualified_null``."""


class ReconciliationError(IntakeError):
    """A Tier-1 archival submission failed complete pre-cut multiset reconciliation."""


# ------------------------------------------------------------- v0.3 intake (P0-B)
class GitGateError(IntakeError):
    """The immutable Git tree/blob gate refused a pull request (or could not verify it).

    ``code`` is a stable machine-readable reason; ``path`` is the repository path the
    violation is about, when there is one.
    """

    def __init__(self, code: str, detail: str = "", *, path: str | None = None) -> None:
        self.code = code
        self.detail = detail
        self.path = path
        super().__init__(f"{code}: {detail}" if detail else code)


class ReceiptError(IntakeError):
    """An intake verification receipt is malformed, inconsistent, or not an acceptance."""


class ReceiptSignatureError(ReceiptError):
    """A receipt's Ed25519 signature did not verify against the external trust root."""


class ExactTreeImportError(IntakeError):
    """The clean exact-tree importer refused to build or publish the import commit."""


class TreeMismatchError(ExactTreeImportError):
    """The tree rebuilt from the base commit plus the admitted blobs is not the signed tree."""


class MissionRegistryError(IntakeError):
    """A file under ``data/missions/`` is malformed, mismatched or cannot be verified."""


class LedgerIntegrityError(IntakeError):
    """The committed append-only ``ledger/`` is malformed or internally inconsistent."""


class VerifierAdmissionError(IntakeError):
    """A verifier-authored ledger record was refused admission (ruling v0.3.0-P7).

    ``code`` is a stable machine-readable reason.
    """

    def __init__(self, code: str, detail: str = "") -> None:
        self.code = code
        self.detail = detail
        super().__init__(f"{code}: {detail}" if detail else code)


class SubmissionError(IntakeError):
    """``fermi-desk submit`` could not assemble a Data-Lane envelope from a local run."""


class KeyFileError(IntakeError):
    """An Ed25519 key file could not be written or read safely."""


class StaleBaseError(ExactTreeImportError):
    """``main`` is no longer the base commit the receipt was verified against.

    The submission must be re-validated against the new base; nothing was published.
    """
