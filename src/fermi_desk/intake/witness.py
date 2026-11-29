"""Phase-0 registration witness: frozen spec + upstream push + drand pulse -> cone draw.

``verify_witnessed_assignment`` recomputes every link of the chain (V0_3_SPEC Sec. 5.1):

1. ``freeze_sha256`` is the SHA-256 of the exact frozen spec bytes;
2. the drand chain hash *and* scheme id are the pinned quicknet values;
3. the round is the first quicknet round at least 30 minutes after the GitHub server
   timestamp of the trusted upstream push (the only time input; a contributor-declared
   ``frozen_at_utc`` does not exist in this computation);
4. the pulse's BLS signature verifies for exactly that round, and the randomness is
   ``SHA-256(signature)``;
5. the seed is the length-prefixed 7-field hash;
6. the pool digest and the drawn cones are reproduced from the spec's candidate pool.

Pure and offline. Any mismatch raises ``WitnessVerificationError``.
"""

from __future__ import annotations

import hashlib
import hmac

from fermi_desk.errors import WitnessVerificationError
from fermi_desk.intake.drand import (
    QUICKNET_CHAIN_HASH_BYTES,
    QUICKNET_PROFILE,
    DrandPulse,
    select_witness_round,
    verify_quicknet_pulse,
)
from fermi_desk.intake.sampler import ConeDraw, derive_assignment_seed, sample_cones_from_seed
from fermi_desk.intake.schemas import Phase0MissionSpec, WitnessedAssignment


def _require_archival(spec: Phase0MissionSpec) -> None:
    if spec.tier != "1_archival":
        raise WitnessVerificationError("only a 1_archival spec carries a witnessed assignment")


def _draw(
    spec: Phase0MissionSpec, assignment_id: str, freeze_sha256: str, round_number: int, rnd: bytes
) -> tuple[bytes, ConeDraw]:
    seed = derive_assignment_seed(
        spec.protocol_version,
        spec.job_id,
        assignment_id,
        bytes.fromhex(freeze_sha256),
        QUICKNET_CHAIN_HASH_BYTES,
        round_number,
        rnd,
    )
    return seed, sample_cones_from_seed(seed, spec.pool(), spec.max_cones)


def build_witnessed_assignment(
    *,
    spec: Phase0MissionSpec,
    spec_bytes: bytes,
    assignment_id: str,
    upstream_repo_id: int,
    workflow_run_id: int,
    head_sha: str,
    server_created_at_utc: str,
    pulse: DrandPulse,
) -> WitnessedAssignment:
    """Derive the assignment for a frozen spec from a verified pulse.

    The pulse must be the one for the round selected from ``server_created_at_utc``; it is
    verified before anything is derived from it.
    """
    _require_archival(spec)
    if type(spec_bytes) is not bytes:
        raise WitnessVerificationError("spec_bytes must be the exact frozen spec bytes")
    freeze_sha256 = hashlib.sha256(spec_bytes).hexdigest()
    round_number = select_witness_round(server_created_at_utc)
    rnd = verify_quicknet_pulse(pulse, round_number, require_randomness=True)
    seed, draw = _draw(spec, assignment_id, freeze_sha256, round_number, rnd)
    return WitnessedAssignment(
        protocol_version=spec.protocol_version,
        job_id=spec.job_id,
        assignment_id=assignment_id,
        freeze_sha256=freeze_sha256,
        upstream_repo_id=upstream_repo_id,
        workflow_run_id=workflow_run_id,
        head_sha=head_sha,
        server_created_at_utc=server_created_at_utc,
        drand_chain_hash=QUICKNET_PROFILE.chain_hash,
        drand_scheme_id=QUICKNET_PROFILE.scheme_id,
        drand_round=round_number,
        drand_signature=pulse.signature,
        drand_randomness=rnd.hex(),
        derived_seed_sha256=seed.hex(),
        pool_sha256=draw.pool_sha256,
        assigned_cones=list(draw.cone_ids),
    )


def verify_witnessed_assignment(
    assignment: WitnessedAssignment, spec: Phase0MissionSpec, *, spec_sha256: str
) -> ConeDraw:
    """Recompute the whole witness chain; return the reproduced draw or raise.

    ``spec_sha256`` is the SHA-256 of the spec's raw bytes as computed by the caller from
    the bytes it actually read.
    """
    _require_archival(spec)
    if assignment.protocol_version != spec.protocol_version or assignment.job_id != spec.job_id:
        raise WitnessVerificationError("assignment is for a different protocol version or job")
    if not hmac.compare_digest(assignment.freeze_sha256, spec_sha256):
        raise WitnessVerificationError("freeze_sha256 is not the SHA-256 of the mission spec")
    expected_round = select_witness_round(assignment.server_created_at_utc)
    if assignment.drand_round != expected_round:
        raise WitnessVerificationError(
            f"drand_round {assignment.drand_round} is not the witness round {expected_round} "
            "fixed by the upstream server timestamp"
        )
    rnd = verify_quicknet_pulse(
        DrandPulse(
            round=assignment.drand_round,
            signature=assignment.drand_signature,
            randomness=assignment.drand_randomness,
        ),
        expected_round,
        chain_hash=assignment.drand_chain_hash,
        scheme_id=assignment.drand_scheme_id,
        require_randomness=True,
    )
    seed, draw = _draw(spec, assignment.assignment_id, spec_sha256, expected_round, rnd)
    if not hmac.compare_digest(seed.hex(), assignment.derived_seed_sha256):
        raise WitnessVerificationError("derived_seed_sha256 does not match the 7-field seed")
    if not hmac.compare_digest(draw.pool_sha256, assignment.pool_sha256):
        raise WitnessVerificationError("pool_sha256 does not match the spec's candidate pool")
    if tuple(assignment.assigned_cones) != draw.cone_ids:
        raise WitnessVerificationError(
            "assigned_cones are not the cones drawn from the verified seed"
        )
    return draw
