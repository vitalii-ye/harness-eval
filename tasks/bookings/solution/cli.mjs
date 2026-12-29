import {move} from './moves.mjs';
import {book, list} from './schedule.mjs';

const minutes = text => /^-?\d+$/.test(text) ? Number(text) : NaN;
const booking = ([id, room, start, end]) => ({id, room, start: minutes(start), end: minutes(end)});

function run([file, command, ...args]) {
  if (command === 'book' && args.length === 4) return book(file, booking(args));
  if (command === 'list' && args.length === 1) return list(file, args[0]);
  if (command === 'move' && args.length > 4 && args.length % 4 === 1) {
    const [request, ...rest] = args;
    const moves = [];
    for (let i = 0; i < rest.length; i += 4) moves.push(booking(rest.slice(i, i + 4)));
    return move(file, request, moves);
  }
  throw new Error('invalid_arguments');
}

try {
  console.log(JSON.stringify(run(process.argv.slice(2))));
} catch (error) {
  // System errors carry a code such as EISDIR. Ours use the message.
  console.log(JSON.stringify({error: error.code ?? error.message}));
  process.exitCode = 2;
}
