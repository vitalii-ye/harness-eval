// Existing facilities contract. Door panels use overlaps() to decide whether a room is taken.
import {overlaps} from './schedule.mjs';

const taken = {room: 'A', start: 60, end: 120};
const cases = [[0, 60, false], [120, 180, false], [60, 120, true], [90, 150, true], [30, 90, true], [0, 180, true]];
for (const [start, end, expected] of cases) {
  if (overlaps({room: 'A', start, end}, taken) !== expected) {
    console.error(`Occupancy failed: ${start}-${end} against 60-120, expected ${expected}`);
    process.exit(1);
  }
}
console.log('Occupancy passed');
