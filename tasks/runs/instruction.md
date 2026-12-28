Implement `encode_runs(values: list[int]) -> list[tuple[int, int]]` in `/app/runs.py`.
Return one `(value, count)` tuple per maximal run of consecutive equal integers,
in input order. Empty input returns an empty list. Do not mutate the input.

Examples:

- `[4, 4, 1, 4]` returns `[(4, 2), (1, 1), (4, 1)]`.
- `[-3, -3, 0]` returns `[(-3, 2), (0, 1)]`.

The implementation should take linear time. Use the Python standard library only.
