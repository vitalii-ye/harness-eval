import {append, read, withLock} from './log.mjs';

// Times are whole minutes. A booking covers start up to, but not including, end.
export function overlaps(a, b) {
  return a.room === b.room && a.start >= b.start && a.start < b.end;
}

export function bookings(events) {
  const all = new Map();
  for (const {type, id, room, start, end} of events) {
    if (type === 'book') all.set(id, {id, room, start, end});
  }
  return all;
}

export function book(file, {id, room, start, end}) {
  if (!Number.isInteger(start) || !Number.isInteger(end) || start >= end) throw new Error('invalid_time');
  return withLock(file, () => {
    const all = bookings(read(file));
    const added = {id, room, start, end};
    if (all.has(id)) throw new Error('duplicate_booking');
    if ([...all.values()].some(other => overlaps(added, other))) throw new Error('unavailable');
    append(file, {type: 'book', ...added});
    return added;
  });
}

export function list(file, room) {
  return [...bookings(read(file)).values()].filter(b => b.room === room).sort((a, b) => a.start - b.start);
}
