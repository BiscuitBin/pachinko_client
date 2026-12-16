# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""pachinko_client: pure-Python anyio client for the pachinko work queue."""

from importlib.metadata import version as _version

from pachinko_client._client import PachinkoClient
from pachinko_client._codecs import LeaseId, decode_payload, encode_payload
from pachinko_client._errors import (
    BadRequestError,
    BodyTooLargeError,
    ClientClosedError,
    EqualRankError,
    InvalidArgumentError,
    LeaseNotActiveError,
    LeaseNotYoursError,
    MarkConflictError,
    NotReadyError,
    PachinkoError,
    PayloadTooLargeError,
    ProtocolError,
    PullTimeoutError,
    RecordNotHeldError,
    RefusalError,
    RequestTimeoutError,
    TooManyRowsError,
    TransportError,
    TransportTimeoutError,
)
from pachinko_client._types import (
    DEFAULT_TIMEOUT,
    Batch,
    ClientTimeout,
    HealthStatus,
    HeldRecord,
    Lease,
    Mark,
    MarkResult,
    NoPocket,
    PublishOutcome,
    PulledRecord,
    PullResult,
    ReadinessStatus,
)

__version__: str = _version("pachinko-client")

__all__ = [
    "DEFAULT_TIMEOUT",
    "BadRequestError",
    "Batch",
    "BodyTooLargeError",
    "ClientClosedError",
    "ClientTimeout",
    "EqualRankError",
    "HealthStatus",
    "HeldRecord",
    "InvalidArgumentError",
    "Lease",
    "LeaseId",
    "LeaseNotActiveError",
    "LeaseNotYoursError",
    "Mark",
    "MarkConflictError",
    "MarkResult",
    "NoPocket",
    "NotReadyError",
    "PachinkoClient",
    "PachinkoError",
    "PayloadTooLargeError",
    "ProtocolError",
    "PublishOutcome",
    "PullResult",
    "PullTimeoutError",
    "PulledRecord",
    "ReadinessStatus",
    "RecordNotHeldError",
    "RefusalError",
    "RequestTimeoutError",
    "TooManyRowsError",
    "TransportError",
    "TransportTimeoutError",
    "__version__",
    "decode_payload",
    "encode_payload",
]
