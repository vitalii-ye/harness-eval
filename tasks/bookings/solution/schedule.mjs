import {append, read, withLock} from './log.mjs';

// Times are whole minutes. A booking covers start up to, but not including, end.
export function overlaps(a, b) {
  return a.room === b.room && a.start < b.end && b.start < a.end;
}

function place({id, room, start, end}) {
  return {id, room, start, end};
}

export function checkTime({start, end}) {
  if (!Number.isInteger(start) || !Number.isInteger(end) || start >= end) throw new Error('invalid_time');
}

export function bookings(events) {
  const all = new Map();
  for (const event of events) {
    if (event.type === 'book') all.set(event.id, place(event));
    if (event.type === 'move') for (const {id, to} of event.moved) all.set(id, {id, ...to});
  }
  return all;
}

export function book(file, {id, room, start, end}) {
  checkTime({start, end});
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
