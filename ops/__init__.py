"""Operator tooling for the disposable AWS demo stack.

Nothing in this package runs in pytest against real AWS, in CI, or inside
Lambda. Every command needs the developer's own signed-in session and, for
anything that costs money or creates resources, their explicit approval.
"""
