"""The business-cycle regime model (ADR 0012): a model kind beside the factor models.

``switching`` is the generic estimator (arrays in, estimates out; it imports nothing
else from fu, and a test holds it to that). This package's ``__init__`` imports
nothing, so the estimator can be lifted out on its own.
"""
