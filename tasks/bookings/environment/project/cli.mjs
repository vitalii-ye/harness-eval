import {book, list} from './schedule.mjs';

const [file, command, ...args] = process.argv.slice(2);
if (command === 'book') {
  const [id, room, start, end] = args;
  console.log(JSON.stringify(book(file, {id, room, start: Number(start), end: Number(end)})));
} else if (command === 'list') {
  console.log(JSON.stringify(list(file, args[0])));
} else {
  throw new Error('unknown_command');
}
