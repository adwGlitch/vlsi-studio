"""Repository layer boundary.

M1 services execute typed SQLAlchemy 2.0 queries directly for clarity and minimal
indirection; complex multi-table queries will be extracted here as M2+ grows.
"""
