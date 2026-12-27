"""Vault Dashboard parsers — one module per vault source, each exposing
parse_* functions that return (data, warnings) and never raise on a
malformed or missing file. See DATA_CONTRACT.md for the full view-model
shape these feed into.
"""
