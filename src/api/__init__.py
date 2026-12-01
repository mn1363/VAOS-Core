"""HTTP transport and process composition boundary for VAOS.

The API exposes public liveness and authenticated architecture-decision routes.
It owns the ASGI startup/shutdown bridge, but not business logic or storage drivers.
"""
