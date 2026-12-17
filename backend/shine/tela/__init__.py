"""Optional managed Tela local inference engine package for Shine."""
from __future__ import annotations

from shine.tela.binding import (
    TELA_BINDING_SETTING_KEY,
    bind_tela_installation,
    clear_tela_binding,
    read_tela_binding,
    tela_machine_readiness,
)
from shine.tela.client import (
    TelaClient,
    TelaClientError,
    TelaSubmissionUncertain,
    TelaSubmitReceipt,
)

__all__ = [
    "TELA_BINDING_SETTING_KEY",
    "TelaClient",
    "TelaClientError",
    "TelaSubmissionUncertain",
    "TelaSubmitReceipt",
    "bind_tela_installation",
    "clear_tela_binding",
    "read_tela_binding",
    "tela_machine_readiness",
]
