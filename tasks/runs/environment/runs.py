"""Consecutive integer run-length encoding."""


def encode_runs(values: list[int]) -> list[tuple[int, int]]:
    return [(value, 1) for value in values]
