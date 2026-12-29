Add rescheduling to this existing meeting room service. Preserve the existing book and list behavior. Use Node's standard library only.

Implement move(file, request, moves) in moves.mjs, where moves is an array of {id, room, start, end}. Expose it as node cli.mjs LOG move REQUEST ID ROOM START END, repeating the last four arguments for each further booking. Success returns, and the CLI prints as JSON with exit 0, {request, moved: [{id, from: {room, start, end}, to: {room, start, end}}]} in the given order. Keep request, booking and room IDs as exact strings.

- All moves in a request happen together or not at all. Check the schedule as it will be after every move, so bookings can swap places. No room may be double-booked.
- Repeating an identical request returns the original receipt and changes nothing, even if the bookings have moved again since. Reusing a request ID with different moves throws Error("conflict"). Request IDs are global.
- Throw Error("invalid_time") unless start and end are integers with start before end, Error("unknown_booking") for an ID that does not exist, Error("duplicate_booking") for an ID listed twice, and Error("unavailable") for an overlap.
- For every command, CLI errors print only {"error": "<code>"} as JSON on stdout and exit 2. A rejected or failed command must not affect later ones.
- Several processes use one log at the same time. Keep using the LOG.lock file, which other tools also take. Cleaning up a lock left behind by a killed process is out of scope.
- Other tools follow the log as it grows, so only ever append to it. A process can be killed in the middle of a write, which leaves an incomplete line. Ignore such a line wherever it is, and keep everything written after it readable. A half-written move must leave every booking where it was.

Include regression tests. Both commands in workflow.yaml must pass. Do not modify the occupancy probe or existing tests.
