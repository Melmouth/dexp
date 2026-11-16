"""Closed read-only metadata statements selected by trusted source dialect."""

POSTGRES_COLUMN_EXISTS = """SELECT column_name FROM information_schema.columns
WHERE table_schema=%s AND table_name=%s AND column_name=%s"""
