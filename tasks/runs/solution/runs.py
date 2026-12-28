"""Reference consecutive integer run-length encoding."""


def encode_runs(values: list[int]) -> list[tuple[int, int]]:
    runs: list[tuple[int, int]] = []
    for value in values:
        if runs and runs[-1][0] == value:
            _, count = runs[-1]
            runs[-1] = (value, count + 1)
        else:
            runs.append((value, 1))
    return runs
