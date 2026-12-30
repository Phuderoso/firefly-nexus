"""Pluggable wake adapters for Firefly Nexus.

A connected client that never reads its inbox until a human pokes it is not
reachable. Wake adapters turn a stored Nexus message into a local nudge so the
client can call read_messages on its own. The nudge is a fixed string. Sender
text is never typed, pasted, or passed on a command line.
"""

from firefly_nexus.wake.constants import ADAPTER_IDS, FIXED_NUDGE, SIG_HEADER

__all__ = ["ADAPTER_IDS", "FIXED_NUDGE", "SIG_HEADER"]
