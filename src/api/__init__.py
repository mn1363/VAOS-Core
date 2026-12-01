"""HTTP transport and process composition boundary for VAOS.

The API exposes the health route and owns the ASGI startup/shutdown bridge to
the outer bootstrap Runtime. It does not own business logic or storage drivers.
"""
