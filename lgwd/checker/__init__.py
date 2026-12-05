"""Standalone availability checker process for LLMGateway (#389).

Runs as an independent oneshot service under ``llmgw-checker``; does not
import ``lgwd`` runtime internals and communicates with ``lgwd`` solely via
the local Unix domain socket.
"""
