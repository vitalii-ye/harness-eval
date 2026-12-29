import {isDeepStrictEqual} from 'node:util';
import {append, read, withLock} from './log.mjs';
import {bookings, checkTime, overlaps} from './schedule.mjs';

const slot = ({room, start, end}) => ({room, start, end});

export function move(file, request, moves) {
  moves.forEach(checkTime);
  return withLock(file, () => {
    const events = read(file);
    const wanted = moves.map(m => ({id: m.id, to: slot(m)}));
    const earlier = events.find(e => e.type === 'move' && e.request === request);
    if (earlier) {
      if (!isDeepStrictEqual(earlier.moved.map(({id, to}) => ({id, to})), wanted)) throw new Error('conflict');
      return {request, moved: earlier.moved};
    }
    const all = bookings(events);
    if (new Set(moves.map(m => m.id)).size < moves.length) throw new Error('duplicate_booking');
    const moved = wanted.map(({id, to}) => {
      if (!all.has(id)) throw new Error('unknown_booking');
      return {id, from: slot(all.get(id)), to};
    });
    for (const {id, to} of moved) all.set(id, {id, ...to});
    for (const {id} of moved) {
      for (const other of all.values()) {
        if (other.id !== id && overlaps(all.get(id), other)) throw new Error('unavailable');
      }
    }
    // One line holds the whole request, so an interrupted write moves nothing.
    append(file, {type: 'move', request, moved});
    return {request, moved};
  });
}
